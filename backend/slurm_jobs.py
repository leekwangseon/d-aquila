"""Slurm access for D-aquila, run as the signed-in Linux user.

Every command that acts for a user runs with that user's uid and groups. Slurm and
the file system then apply their own rules, exactly as they do in a terminal.
"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from backend.accounts import HOST_ROOT, Account, host_root, process_account
from backend.mode import MODE


HOST_FALLBACK = os.getenv("D_AQUILA_HOST_SLURM_FALLBACK", "true").lower() in {"1", "true", "yes", "on"}
COMMAND_TIMEOUT = int(os.getenv("D_AQUILA_COMMAND_TIMEOUT", "10"))
SUBMISSIONS_DIR = Path(__file__).resolve().parents[1] / "generated" / "submissions"
FILE_HELPER = Path(__file__).resolve().with_name("user_files.py")

CLIENT_CACHE_SECONDS = 300
MAX_SUBMISSION_RECORDS = 500
MAX_SCRIPT_BYTES = 200_000
OUTPUT_CHUNK_BYTES = 200_000

FINISHED_STATES = {
    "boot_fail", "cancelled", "completed", "deadline", "failed", "node_fail",
    "out_of_memory", "preempted", "revoked", "timeout",
}

# The Slurm client itself could not talk to the controller. The job request was not judged.
CLIENT_FAILURE = re.compile(
    r"zero bytes were transmitted|unable to contact slurm controller|protocol authentication|"
    r"incompatible versions|error while loading shared libraries|munge|plugin|"
    r"could not establish a configuration source|connection refused|connection timed out",
    re.IGNORECASE,
)

ERROR_HINTS = [
    ("invalid partition name", "없는 파티션입니다."),
    ("invalid account or account/partition", "이 계정(account)으로는 선택한 파티션을 쓸 수 없습니다."),
    ("requested node configuration is not available", "요청한 CPU·메모리·GPU를 갖춘 노드가 없습니다. 값을 줄여 보세요."),
    ("requested time limit is invalid", "제한 시간이 이 파티션의 최대 시간을 넘습니다."),
    ("invalid generic resource", "GPU 종류나 개수가 클러스터 설정과 맞지 않습니다."),
    ("invalid qos", "사용할 수 없는 QOS입니다."),
    ("accounting/qos policy", "계정 또는 QOS 한도를 넘었습니다."),
    ("more processors requested than permitted", "한 노드에 있는 것보다 많은 CPU를 요청했습니다."),
    ("node count specification invalid", "노드 수가 파티션 한도와 맞지 않습니다."),
    ("dependency problem", "선행 작업 조건이 올바르지 않습니다."),
    ("invalid job id", "작업을 찾을 수 없습니다. 이미 끝난 작업일 수 있습니다."),
    ("already completing or completed", "이미 끝난 작업입니다."),
    ("permission denied", "이 작업을 다룰 권한이 없습니다."),
    ("unable to contact slurm controller", "Slurm 컨트롤러에 연결할 수 없습니다."),
]


def can_run_as(account: Account) -> bool:
    return os.geteuid() in {0, account.uid}


def _switch_target(account: Account | None) -> Account | None:
    """Return the account to switch to, or None when the process already has the right identity."""
    if account is None or account.uid == os.geteuid():
        return None
    if os.geteuid() != 0:
        raise HTTPException(
            status_code=503,
            detail=f"D-aquila가 root 권한으로 실행되지 않아 '{account.name}' 계정으로 Slurm을 쓸 수 없습니다.",
        )
    return account


# ---------------------------------------------------------------------------
# Slurm commands
# ---------------------------------------------------------------------------


def _host_binary(command: str) -> str | None:
    if not HOST_ROOT or not HOST_FALLBACK or os.geteuid() != 0:
        return None
    for folder in ("/usr/bin", "/usr/sbin", "/bin", "/sbin", "/usr/local/bin", "/opt/slurm/bin"):
        if os.path.lexists(f"{HOST_ROOT}{folder}/{command}"):  # A link may only lead somewhere inside the chroot.
            return f"{folder}/{command}"
    return None


def command_path(command: str) -> str | None:
    """Where a command is found, in the order of active_client()."""
    return _host_binary(command) or shutil.which(command)


def _clean_environment(account: Account | None, command: str) -> dict[str, str]:
    """Build a login-like environment. sbatch copies it into the job, so nothing of the server may leak."""
    owner = account or process_account()
    env = {
        "HOME": owner.home,
        "USER": owner.name,
        "LOGNAME": owner.name,
        "SHELL": owner.shell,
        "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin",
        "LANG": "C.UTF-8",
    }
    if command != "sbatch":
        env["SLURM_TIME_FORMAT"] = "%Y-%m-%dT%H:%M:%S%z"
        env["SLURM_BITSTR_LEN"] = "0"  # Never shorten the task list of a job array.
    if os.getenv("SLURM_CONF"):
        env["SLURM_CONF"] = os.environ["SLURM_CONF"]
    return env


def only_asks(args: list[str]) -> bool:
    """Tell the commands that read something from those that change something."""
    words = [args[0], *(word for word in args[1:] if not word.startswith("-"))]
    return args[0] in {"sinfo", "squeue", "sacct"} or args[:2] == ["scontrol", "show"] or words[:3] in (["sacctmgr", "show", "event"], ["sreport", "cluster", "utilization"])


def _execute(
    client: str,
    args: list[str],
    account: Account | None,
    input_text: str | None = None,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    if MODE.monitor and not only_asks(args):
        # The parts that would do this are not there. This holds even if one of them were forgotten.
        raise HTTPException(status_code=403, detail=f"관제 전용으로 설치된 D-aquila는 이 명령을 실행하지 않습니다: {args[0]}")
    target = _switch_target(account)
    options: dict[str, Any] = {}
    environment = _clean_environment(account, args[0])
    if client == "host":
        binary = _host_binary(args[0])
        if not binary:
            raise FileNotFoundError(args[0])
        command = [shutil.which("chroot") or "/usr/sbin/chroot"]
        if target:
            command.append(f"--userspec={target.uid}:{target.gid}")
            command.append(f"--groups={','.join(str(gid) for gid in target.groups)}")
        command += [HOST_ROOT, binary, *args[1:]]
    else:
        command = [shutil.which(args[0]) or args[0], *args[1:]]
        if HOST_ROOT and args[0] != "sbatch" and os.path.exists(f"{HOST_ROOT}/etc/localtime"):
            environment["TZ"] = f":{HOST_ROOT}/etc/localtime"  # The times in a question are by the clock of the server. That of the container usually says UTC.
        if target:
            options = {"user": target.uid, "group": target.gid, "extra_groups": list(target.groups)}
    return subprocess.run(
        command,
        check=False,
        capture_output=True,
        input=input_text if input_text is not None else "",
        encoding="utf-8",
        errors="replace",
        timeout=timeout or COMMAND_TIMEOUT,
        env=environment,
        cwd="/",
        **options,
    )


_client_cache: dict[str, Any] = {"name": None, "expires_at": 0.0}
# A controller that hangs lets every command wait to its end. After one that did, the questions fail at once for a while, and then one of them tries again.
SILENT_SECONDS = 15
_silent: dict[str, Any] = {"until": -math.inf, "why": ""}
_silent_lock = threading.Lock()


def clients() -> list[str]:
    """The Slurm clients that are there. None of them: this server has no Slurm."""
    candidates = []
    if _host_binary("sinfo"):
        candidates.append("host")
    # A container that only watches does not get the key and the settings that its own client would need.
    if shutil.which("sinfo") and not (MODE.monitor and host_root()):
        candidates.append("local")
    return candidates


def too_late(command: str) -> str:
    return f"{command} 응답이 늦어 중단했습니다."


def active_client(question: bool = False) -> str:
    """Pick the Slurm client that can reach the controller: the host's through chroot, or the local one.

    The host's client comes first. It has the right version, and it knows the names of LDAP accounts.

    Commands then run once, through a client that is known to work. Retrying sbatch
    through a second client could submit the same job twice.
    """
    if _client_cache["name"] and _client_cache["expires_at"] > time.time():
        return str(_client_cache["name"])

    if question and _silent["why"]:
        with _silent_lock:
            if time.monotonic() < _silent["until"]:
                raise HTTPException(status_code=504, detail=_silent["why"])
            _silent["until"] = time.monotonic() + COMMAND_TIMEOUT + SILENT_SECONDS  # This one tries it. The others do not wait for that.

    candidates = clients()
    if not candidates:
        raise HTTPException(status_code=503, detail="이 서버에서 Slurm 명령을 찾을 수 없습니다.")

    detail, late = "", False
    for name in candidates:
        try:
            proc = _execute(name, ["sinfo", "-h", "-o", "%P"], None)
        except subprocess.TimeoutExpired:
            late = True
            continue
        except OSError as exc:
            detail = str(exc)
            continue
        _silent["why"] = ""  # It answers, whatever it says.
        if proc.returncode == 0:
            _client_cache.update(name=name, expires_at=time.time() + CLIENT_CACHE_SECONDS)
            return name
        detail = proc.stderr.strip() or proc.stdout.strip()
    if late and not detail:
        _silent.update(until=time.monotonic() + SILENT_SECONDS, why=too_late("sinfo"))
        raise HTTPException(status_code=504, detail=_silent["why"])
    raise HTTPException(status_code=502, detail=f"Slurm 컨트롤러에 연결할 수 없습니다. ({detail[:300]})")


def explain_error(text: str) -> str:
    """Put a plain Korean reason in front of Slurm's own message."""
    message = re.sub(r"(?m)^\s*\w+(?:: (?:error|fatal)| error): ", "", text).strip()
    message = " ".join(message.split())[:500]
    lowered = message.lower()
    for needle, hint in ERROR_HINTS:
        if needle in lowered:
            return f"{hint} (Slurm: {message})"
    return f"Slurm: {message}" if message else "Slurm 명령이 실패했습니다."


def run_slurm(
    args: list[str],
    account: Account | None = None,
    input_text: str | None = None,
    timeout: int | None = None,
) -> str:
    client = active_client(only_asks(args))
    try:
        proc = _execute(client, args, account, input_text, timeout)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=f"이 서버에서 {args[0]} 명령을 찾을 수 없습니다.") from exc
    except subprocess.TimeoutExpired as exc:
        _client_cache["expires_at"] = 0.0  # Only this command, or everything? The next one asks the short question first.
        raise HTTPException(status_code=504, detail=too_late(args[0])) from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        if CLIENT_FAILURE.search(detail):
            _client_cache["expires_at"] = 0.0
            raise HTTPException(status_code=502, detail=explain_error(detail))
        raise HTTPException(status_code=400, detail=explain_error(detail))
    return proc.stdout


# ---------------------------------------------------------------------------
# Files, used with the user's own permissions
# ---------------------------------------------------------------------------


FILE_ERRORS = {
    "missing": (404, "파일이나 폴더가 없습니다"),
    "denied": (403, "권한이 없습니다"),
    "not_file": (400, "내용을 다룰 수 있는 일반 파일이 아닙니다"),
    "not_folder": (400, "폴더가 아닙니다"),
    "is_folder": (409, "같은 이름의 폴더가 있습니다"),
    "exists": (409, "같은 이름이 이미 있습니다"),
    "changed": (412, "그사이에 다른 곳에서 파일이 바뀌었습니다"),
    "not_empty": (409, "폴더가 비어 있지 않습니다"),
    "not_text": (400, "UTF-8 텍스트 파일이 아니라서 여기서 열 수 없습니다"),
    "too_big": (400, "여기서 열기에는 파일이 너무 큽니다"),
    "read_only": (403, "D-aquila가 읽기만 할 수 있는 저장소입니다. 쓰려면 관리자가 이 저장소를 쓸 수 있게 연결해야 합니다"),
    "full": (507, "저장 공간이나 할당량이 부족합니다"),
    "incomplete": (400, "파일이 끝까지 올라오지 않아 저장하지 않았습니다"),
    "other_storage": (400, "다른 저장소로는 옮길 수 없습니다. 내려받아 다시 올려 주세요"),
    "bad_path": (400, "쓸 수 없는 이름이나 경로입니다"),
    "protected": (403, "홈 폴더와 그 상위 폴더는 옮기거나 지울 수 없습니다"),
    "partial": (403, "일부만 지웠습니다. 지우지 못한 항목"),
}


def absolute_path(path: str, account: Account, base: str | None = None) -> str:
    text = path.strip()
    if any(ord(char) < 32 for char in text):
        raise HTTPException(status_code=400, detail="경로에 쓸 수 없는 문자가 있습니다.")
    if text in {"", "~"}:
        text = base or account.home
    elif text.startswith("~/"):
        text = os.path.join(account.home, text[2:])
    elif not text.startswith("/"):
        text = os.path.join(base or account.home, text)
    return os.path.normpath(text)


def file_helper_command() -> list[str]:
    return [sys.executable, "-I", str(FILE_HELPER)]


def file_request(account: Account, op: str, path: str, **options: Any) -> dict[str, Any]:
    target = _switch_target(account)
    return {
        "op": op,
        "path": path,
        "root": host_root(),
        "uid": target.uid if target else None,
        "gid": target.gid if target else None,
        "groups": list(target.groups) if target else [],
        **options,
    }


def read_file_answer(output: bytes, errors: bytes, path: str) -> dict[str, Any]:
    try:
        result = json.loads(output)
    except json.JSONDecodeError as exc:
        detail = errors.decode("utf-8", errors="replace").strip().splitlines()[-1:] or ["unknown error"]
        raise HTTPException(status_code=500, detail=f"파일 작업에 실패했습니다: {detail[0][:200]}") from exc
    if result.get("error"):
        status, message = FILE_ERRORS.get(result["error"], (502, result.get("detail") or "파일 작업에 실패했습니다"))
        named = str(result.get("path") or path).encode("utf-8", errors="replace").decode("utf-8")
        raise HTTPException(status_code=status, detail=f"{message}: {named}")
    return result


def file_operation(account: Account, op: str, path: str, timeout: int | None = None, **options: Any) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            file_helper_command(),
            check=False,
            capture_output=True,
            input=json.dumps(file_request(account, op, path, **options)).encode() + b"\n",
            timeout=timeout or COMMAND_TIMEOUT,
            env={"PATH": "/usr/bin:/bin"},
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail=f"저장소 응답이 늦어 중단했습니다: {path}") from exc
    return read_file_answer(proc.stdout, proc.stderr, path)


def list_folder(account: Account, path: str, hidden: bool = False) -> dict[str, Any]:
    folder = absolute_path(path, account)
    try:
        result = file_operation(account, "list", folder, limit=1000, hidden=hidden)
    except HTTPException as exc:
        if exc.status_code == 404 and folder == os.path.normpath(account.home):
            exc.detail = f"홈 폴더가 없습니다. 아직 만들어지지 않았거나 파일 서버에 연결되지 않았습니다: {folder}"
        raise
    parent = os.path.dirname(folder)
    return {"path": folder, "parent": parent if parent != folder else None, "home": account.home, **result}


def read_script_file(account: Account, path: str) -> dict[str, Any]:
    target = absolute_path(path, account)
    result = file_operation(account, "read", target, offset=0, limit=MAX_SCRIPT_BYTES)
    if result["binary"]:
        raise HTTPException(status_code=400, detail=f"텍스트 파일이 아닙니다: {target}")
    if result["size"] > MAX_SCRIPT_BYTES:
        raise HTTPException(status_code=400, detail=f"스크립트로 열기에는 파일이 너무 큽니다: {target}")
    return {"path": target, "folder": os.path.dirname(target), "script": result["content"]}


# ---------------------------------------------------------------------------
# Reading values
# ---------------------------------------------------------------------------


def parse_minutes(value: str) -> float | None:
    """Read a Slurm time limit. Returns None when it is not a finite, positive time."""
    match = re.fullmatch(r"(?:(\d+)-)?(\d+)(?::(\d+))?(?::(\d+))?", str(value or "").strip())
    if not match:
        return None
    days, first, second, third = (int(part) if part is not None else None for part in match.groups())
    if days is not None:  # D-H, D-H:M, D-H:M:S
        minutes = days * 1440 + first * 60 + (second or 0) + (third or 0) / 60
    elif third is not None:  # H:M:S
        minutes = first * 60 + second + third / 60
    else:  # M, M:S
        minutes = first + (second or 0) / 60
    return minutes if minutes > 0 else None


def parse_memory_mb(value: str) -> float | None:
    """Read a Slurm memory size (plain numbers are MB). Returns None for 0, which means a whole node."""
    match = re.fullmatch(r"(\d+)([kmgt]?)b?", str(value or "").strip().lower())
    if not match or int(match.group(1)) == 0:
        return None
    return int(match.group(1)) * {"k": 1 / 1024, "": 1, "m": 1, "g": 1024, "t": 1024 * 1024}[match.group(2)]


def check_size(memory: str, time: str) -> tuple[float, float]:
    """The memory in MB and the time in minutes. Zero would mean a whole node and no end, so it is refused."""
    memory_mb, minutes = parse_memory_mb(memory), parse_minutes(time)
    if memory_mb is None:
        raise HTTPException(status_code=400, detail="메모리는 16G, 512M처럼 0보다 큰 값으로 적으세요.")
    if minutes is None:
        raise HTTPException(status_code=400, detail="제한 시간은 02:00:00(2시간)이나 1-00:00:00(1일)처럼 적으세요.")
    return memory_mb, minutes


def parse_when(value: str) -> str | None:
    """Turn a Slurm time stamp into one that every browser can read."""
    text = str(value or "").strip()
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:([+-]\d\d):?(\d\d))?", text)
    if not match:
        return None
    return match.group(1) + (f"{match.group(2)}:{match.group(3)}" if match.group(2) else "")


def parse_job_fields(line: str) -> dict[str, str]:
    """Split one line of `scontrol show job -o`. The last of two equal names wins.

    A job name is free text and comes first, so it cannot pretend to be a later field.
    """
    fields: dict[str, str] = {}
    for match in re.finditer(r"(?:^|\s)([A-Za-z][\w/:]*)=(.*?)(?=\s+[A-Za-z][\w/:]*=|$)", line.strip()):
        fields[match.group(1)] = match.group(2).strip()
    return fields


def parse_node_fields(line: str) -> dict[str, str]:
    """Split one line of `scontrol show node -o`. The first of two equal names wins.

    The free texts of a node come last, so a reason like "NHC: RealMemory=250000, expected 515000" cannot pretend to be an earlier field. The reason is kept whole.
    Slurm writes "(null)" where it knows nothing, like the version of a node that never started. That is no value.
    """
    fields: dict[str, str] = {}
    for match in re.finditer(r"(?:^|\s)([A-Za-z][\w/:]*)=(.*?)(?=\s+[A-Za-z][\w/:]*=|$)", line.strip()):
        fields.setdefault(match.group(1), match.group(2).strip())
    if "Reason" in fields:
        fields["Reason"] = re.search(r"(?:^|\s)Reason=(.*?)(?=\s+(?:Comment|Extra|InstanceId|InstanceType|ReservationName)=|$)", line.strip()).group(1).strip()
    return {name: value for name, value in fields.items() if value != "(null)"}


def tres_gpus(tres: str) -> int:
    plain = re.search(r"(?:^|,)gres/gpu=(\d+)", tres or "")
    if plain:
        return int(plain.group(1))
    return sum(int(count) for count in re.findall(r"(?:^|,)gres/gpu:[^=,]+=(\d+)", tres or ""))


def gpus_in_use(node: dict[str, str]) -> int:
    """GPUs of a node that belong to jobs, from `scontrol show node -d`.

    AllocTRES names GPUs only where slurm.conf counts them (AccountingStorageTRES=gres/gpu), which needs slurmdbd. GresUsed always does.
    """
    return max(tres_gpus(node.get("AllocTRES", "")), gres_gpus(node.get("GresUsed", "")))


def gpus_asked(per_job: str, per_node: str, per_task: str, nodes: int, tasks: int) -> int:
    """GPUs of a whole job, from what was asked for it, for each of its nodes or for each of its tasks."""
    return gres_gpus(per_job) or gres_gpus(per_node) * max(nodes, 1) or gres_gpus(per_task) * max(tasks, 1)


def first_number(text: str) -> int:
    """The least number of nodes or tasks: 2 for "2-4"."""
    match = re.match(r"\d+", text or "")
    return int(match.group()) if match else 0


def tres_value(tres: str, name: str) -> str:
    match = re.search(rf"(?:^|,){re.escape(name)}=([^,]+)", tres or "")
    return match.group(1) if match else ""


def gres_gpus(gres: str) -> int:
    """Count GPUs in text such as gpu:2, gres/gpu:a100:2 or gpu:a100:4(S:0-1)."""
    total = 0
    # Slurm up to 22 writes gpu:(null):2(IDX:0-1) for cards without a type.
    for item in re.sub(r"\([^)]*\)", "", (gres or "").replace(":(null)", "")).split(","):
        match = re.match(r"(?:gres[/:])?gpu(?:[:=](\d+)|:[^:=,]+(?:[:=](\d+))?)?$", item.strip())
        if match:
            total += int(match.group(1) or match.group(2) or 1)
    return total


SLICE = re.compile(r"(?<!\d)([1-7])g\.\d+gb", re.I)  # The name of a slice says how many of the seven parts of its card it has.


def gpu_slices(gres: str) -> tuple[int, int]:
    """How many of these GPUs are only slices of a card (MIG), such as gpu:a100_3g.20gb:4, and on how many cards they fit at least. Slurm counts every slice as a GPU."""
    found = [(int(size[1]), gres_gpus(item)) for item in re.sub(r"\([^)]*\)", "", gres or "").split(",") if (size := SLICE.search(item))]
    return sum(count for _, count in found), max([math.ceil(sum(size * count for size, count in found) / 7), *(math.ceil(count / (7 // size)) for size, count in found)])


def cards_of_node(node: dict[str, str]) -> dict[str, Any]:
    """gpu_total: how many cards a node has. gpu_alloc: how many of them belong to jobs. gpu_slices: only where cards are cut, what cards_given() needs."""
    gres = node.get("Gres", "")
    total, used = gres_gpus(gres) or tres_gpus(node.get("CfgTRES", "")), gpus_in_use(node)
    slices, least = gpu_slices(gres)
    if not slices:
        return {"gpu_total": total, "gpu_alloc": used}
    whole = total - slices
    cut = min(gpu_slices(node.get("GresUsed", ""))[0], used) if whole else used
    row = {"gpu_total": whole + least, "gpu_slices": {"all": slices, "used": cut, "whole": whole, "whole_used": used - cut}}
    return {**row, "gpu_alloc": cards_given(row)}


def cards_given(row: dict[str, Any]) -> float:
    """Of 2 cards in 14 slices, of which jobs have 7, one card is in use."""
    slices = row["gpu_slices"]
    return round(slices["whole_used"] + slices["used"] * (row["gpu_total"] - slices["whole"]) / slices["all"], 2)


def gpu_types(gres: str) -> list[str]:
    return re.findall(r"gpu:([\w.\-]+)[:=]\d+", gres or "")


def clean_state(value: str) -> str:
    words = str(value or "").strip().lower().split()
    return words[0].rstrip("+") if words else "unknown"


JOB_ID = re.compile(r"(\d+)(?:_(\d+)|_\[([\d,:\-]+)(?:%\d+)?\]|\+(\d+))?")


def split_job_id(job_id: str) -> tuple[str, str]:
    """Return (the id Slurm accepts, the id of the whole job array)."""
    match = JOB_ID.fullmatch(job_id)
    if not match:
        raise HTTPException(status_code=400, detail="작업 번호가 올바르지 않습니다.")
    base, task, tasks, component = match.groups()
    if task is not None:
        return f"{base}_{task}", base
    if tasks is not None:
        return f"{base}_[{tasks}]", base
    if component is not None:
        return f"{base}+{component}", base
    return base, base


# ---------------------------------------------------------------------------
# Submitting
# ---------------------------------------------------------------------------


SHORT_OPTIONS = {
    "A": "account", "a": "array", "c": "cpus-per-task", "D": "chdir", "d": "dependency", "e": "error",
    "G": "gpus", "J": "job-name", "N": "nodes", "n": "ntasks", "o": "output", "p": "partition",
    "q": "qos", "t": "time", "w": "nodelist", "x": "exclude", "C": "constraint",
}
GPU_OPTIONS = {"gres", "gpus", "gpus-per-node", "gpus-per-task", "gpus-per-socket", "tres-per-node", "tres-per-task", "tres-per-job"}
MEMORY_OPTIONS = {"node": "mem", "cpu": "mem-per-cpu", "gpu": "mem-per-gpu"}
# Options with a field in the form. sbatch takes a shortened name as well, as long as only one option begins like that.
FORM_OPTIONS = {
    "partition", "cpus-per-task", "time", "job-name", "nodes", "ntasks", "ntasks-per-node", "array", "account", "qos", "dependency", "output", "chdir",
    "cpus-per-gpu", *MEMORY_OPTIONS.values(), *GPU_OPTIONS,
}
WITHOUT_VALUE = "HOQ"  # Short options that take none, so that another may follow in the same word: -Hp gpu


def full_name(name: str) -> str:
    longer = [option for option in FORM_OPTIONS if option.startswith(name)]
    return longer[0] if len(longer) == 1 and len(name) > 2 else name


def script_directives(script: str) -> dict[str, str]:
    """Read the #SBATCH lines that sbatch itself would read."""
    options: dict[str, str] = {}
    for line in script.splitlines()[1:]:
        text = line.strip()
        if text and not text.startswith("#"):
            break
        if not line.startswith("#SBATCH"):
            continue
        try:
            words = shlex.split(line[len("#SBATCH"):], comments=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"#SBATCH 줄의 따옴표가 맞지 않습니다: {text[:120]}") from exc
        index = 0
        while index < len(words):
            word = words[index]
            following = words[index + 1] if index + 1 < len(words) and not words[index + 1].startswith("-") else None
            index += 1
            if word.startswith("--"):
                name, separator, value = word[2:].partition("=")
                name = full_name(name)
                if not separator and following is not None:
                    value = following
                    index += 1
            elif word.startswith("-") and len(word) > 1:
                word = word[1:]
                while word[0] in WITHOUT_VALUE and len(word) > 1:
                    options[word[0]], word = "", word[1:]
                name = SHORT_OPTIONS.get(word[0], word[0])
                value = word[1:]
                if not value and following is not None:
                    value = following
                    index += 1
            else:
                continue
            options[name] = value
    return options


def _count(options: dict[str, str], name: str, default: int = 0) -> int:
    """Read a count from the script. Ranges such as 2-4 count as their upper end."""
    if name not in options:
        return default
    match = re.fullmatch(r"(?:\d+-)?(\d+)", options[name])
    if not match:
        raise HTTPException(status_code=400, detail=f"스크립트의 #SBATCH --{name}={options[name]} 값을 읽을 수 없습니다.")
    return int(match.group(1))


def _script_gpus(options: dict[str, str], nodes: int, tasks: int) -> int:
    total = 0
    for name in GPU_OPTIONS & options.keys():
        value = options[name]
        if name in {"gres", "tres-per-node", "tres-per-task", "tres-per-job"}:
            count = gres_gpus(value.replace("gres/", "").replace("gres:", ""))
        else:
            numbers = [re.fullmatch(r"(?:[^:]+:)?(\d+)", item.strip()) for item in value.split(",")]
            if not all(numbers):
                raise HTTPException(status_code=400, detail=f"스크립트의 #SBATCH --{name}={value} 값을 읽을 수 없습니다.")
            count = sum(int(number.group(1)) for number in numbers if number)
        if name in {"gres", "gpus-per-node", "tres-per-node"}:
            count *= nodes
        elif name in {"gpus-per-task", "tres-per-task"}:
            count *= tasks
        elif name == "gpus-per-socket":
            count *= nodes * 2
        total = max(total, count)
    return total


def normalize_script(script: str) -> str:
    text = script.replace("\r\n", "\n").replace("\r", "\n")
    if "\0" in text:
        raise HTTPException(status_code=400, detail="스크립트에 쓸 수 없는 문자가 있습니다.")
    if len(text.encode("utf-8")) > MAX_SCRIPT_BYTES:
        raise HTTPException(status_code=400, detail="스크립트가 너무 큽니다.")
    if not text.startswith("#!"):
        # A login shell loads /etc/profile.d, which is where `module` usually comes from.
        text = "#!/bin/bash -l\n" + text
    return text if text.endswith("\n") else text + "\n"


FIELD_RULES = {
    "partition": (r"[A-Za-z0-9_.,\-]+", "파티션"),
    "gpu_type": (r"[A-Za-z0-9_.\-]*", "GPU 종류"),
    "array": (r"(?:\d+(?:-\d+(?::\d+)?)?(?:,\d+(?:-\d+(?::\d+)?)?)*(?:%\d+)?)?", "작업 배열"),
    "account": (r"[A-Za-z0-9_.@+\-]*", "Slurm 계정"),
    "qos": (r"[A-Za-z0-9_.@+\-]*", "QOS"),
    "dependency": (r"(?:[a-z]+(?::[\d_+]+)*(?:[,?][a-z]+(?::[\d_+]+)*)*)?", "선행 작업"),
}


def plan_submission(fields: dict[str, Any]) -> dict[str, Any]:
    """Check a submission and work out what it asks for in total.

    The form wins over the script: form values go on the sbatch command line, which
    overrides #SBATCH lines. Requests that only the script makes are counted as well,
    so the submission policy sees the real size of the job.
    """
    for name, (pattern, label) in FIELD_RULES.items():
        if not re.fullmatch(pattern, str(fields.get(name) or "")):
            raise HTTPException(status_code=400, detail=f"{label} 값이 올바르지 않습니다: {fields.get(name)}")
    for name, label in (("name", "작업 이름"), ("output", "출력 파일"), ("workdir", "작업 폴더")):
        if any(ord(char) < 32 for char in str(fields.get(name) or "")):
            raise HTTPException(status_code=400, detail=f"{label}에 쓸 수 없는 문자가 있습니다.")

    memory_mb, minutes = check_size(fields["memory"], fields["time"])
    memory_per = fields.get("memory_per") or "node"

    script = normalize_script(fields["script"])
    options = script_directives(script)
    nodes = fields.get("nodes") or _count(options, "nodes", 1) or 1
    tasks = fields.get("ntasks") or _count(options, "ntasks") or nodes * (_count(options, "ntasks-per-node") or 1)
    # sbatch refuses two of these, also when one is on the command line.
    clash = sorted(({*MEMORY_OPTIONS.values()} - {MEMORY_OPTIONS[memory_per]}) & options.keys())
    if clash:
        raise HTTPException(
            status_code=400,
            detail=f"메모리를 입력란과 스크립트(#SBATCH --{clash[0]}) 두 곳에서 지정했습니다. 스크립트의 그 줄을 지우고 입력란에 적어 주세요.",
        )
    if fields["gpu"]:
        clash = sorted((GPU_OPTIONS - {"gres"}) & options.keys())
        if clash:
            raise HTTPException(
                status_code=400,
                detail=f"GPU 개수를 입력란과 스크립트(#SBATCH --{clash[0]}) 두 곳에서 지정했습니다. 한 곳만 남겨 주세요.",
            )
        gpus = fields["gpu"] * nodes
    else:
        gpus = _script_gpus(options, nodes, tasks)
    if memory_per == "gpu" and not gpus:
        raise HTTPException(status_code=400, detail="GPU를 쓰지 않는 작업입니다. 메모리를 노드당이나 CPU당으로 정해 주세요.")
    cpus = fields["cpu"] * max(tasks, nodes)
    # sbatch refuses a number of CPUs for each task beside one for each GPU. One CPU is what the form says when nobody chose anything.
    per_gpu = "cpus-per-gpu" in options
    if per_gpu and fields["cpu"] > 1:
        raise HTTPException(status_code=400, detail="CPU를 입력란과 스크립트(#SBATCH --cpus-per-gpu) 두 곳에서 지정했습니다. 입력란을 1로 두거나 스크립트의 그 줄을 지워 주세요.")
    if per_gpu:
        cpus = max(cpus, _count(options, "cpus-per-gpu") * gpus)

    args = [
        "sbatch",
        "--parsable",
        # The web server's own limits must not follow the job to the compute node.
        "--propagate=NONE",
        f"--job-name={fields['name'].strip()}",
        f"--partition={fields['partition']}",
        *([] if per_gpu else [f"--cpus-per-task={fields['cpu']}"]),
        f"--{MEMORY_OPTIONS[memory_per]}={fields['memory'].strip().upper().rstrip('B')}",
        f"--time={fields['time'].strip()}",
    ]
    if fields["gpu"]:
        kind = f"{fields['gpu_type']}:" if fields.get("gpu_type") else ""
        args.append(f"--gres=gpu:{kind}{fields['gpu']}")
    for name in ("nodes", "ntasks", "array", "account", "qos", "dependency", "output"):
        if fields.get(name):
            args.append(f"--{name}={fields[name]}")

    return {
        "args": args,
        "script": script,
        "total": {
            "cpu": cpus,
            "gpu": gpus,
            "memory_gb": memory_mb * {"node": nodes, "cpu": cpus, "gpu": gpus}[memory_per] / 1024,
            "hours": minutes / 60,
        },
    }


def refuse_two_answers(fields: dict[str, Any]) -> None:
    """The values of the form go on the command line and would overrule those of the script without a word.

    The page moves what it understands out of the script into the form. What still stands in both is a misunderstanding,
    such as a partition that the form does not offer.
    """
    options = script_directives(normalize_script(fields["script"]))
    memory_per = fields.get("memory_per") or "node"
    for name, label, value, read in (
        ("partition", "파티션", fields["partition"], str),
        ("cpus-per-task", "CPU 코어", fields["cpu"], str),
        (MEMORY_OPTIONS[memory_per], "메모리", fields["memory"], parse_memory_mb),
        ("time", "제한 시간", fields["time"], parse_minutes),
        ("nodes", "노드 수", fields.get("nodes"), str),
        ("ntasks", "태스크 수", fields.get("ntasks"), str),
        ("array", "작업 배열", fields.get("array"), str),
        ("gres", "GPU", fields["gpu"] and f"gpu:{fields['gpu_type']}:{fields['gpu']}".replace("::", ":"), str),
    ):
        if value and name in options and read(options[name].removeprefix("gres/")) != read(value):
            raise HTTPException(status_code=400, detail=f"{label} 값이 입력란({value})과 스크립트(#SBATCH --{name}={options[name][:60]})에서 서로 다릅니다. 한 곳만 남겨 주세요.")


def submit(account: Account, plan: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    workdir = absolute_path(str(fields.get("workdir") or ""), account)
    file_operation(account, "check", workdir)
    try:
        output = run_slurm([*plan["args"], f"--chdir={workdir}"], account, plan["script"], timeout=max(COMMAND_TIMEOUT, 30))
    except HTTPException as exc:
        if exc.status_code == 504:
            raise HTTPException(
                status_code=504,
                detail="제출 결과를 제때 받지 못했습니다. 이미 제출됐을 수 있으니 내 작업 목록을 먼저 확인하세요.",
            ) from exc
        raise
    match = re.search(r"(?m)^(\d+)(?:;\S+)?$", output)
    if not match:
        raise HTTPException(status_code=502, detail=f"작업 번호를 확인하지 못했습니다. 내 작업 목록을 확인하세요. ({output.strip()[:200]})")
    job_id = match.group(1)

    record: dict[str, Any] = {
        "job_id": job_id,
        "submitted_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "state": "pending",
        "total": plan["total"],
        "request": {**{key: value for key, value in fields.items() if key not in {"template_id", "language"}}, "workdir": workdir, "script": plan["script"]},
    }
    if fields.get("array"):
        # Each task has its own log, so keep the pattern and fill it in per task.
        options = script_directives(plan["script"])
        record["stdout"] = fields.get("output") or options.get("output") or "slurm-%A_%a.out"
        record["stderr"] = options.get("error") or record["stdout"]
    else:
        try:
            jobs = controller_jobs(job_id, account)
            record.update({key: jobs[0][key] for key in ("stdout", "stderr") if jobs})
        except HTTPException:
            pass  # The job is already in. Only its log path is still unknown.
    save_submission(account, record)
    return {"submitted": True, "job_id": job_id, "output": output.strip(), "workdir": workdir}


# ---------------------------------------------------------------------------
# Record of what was submitted here, for clusters without accounting
# ---------------------------------------------------------------------------


_records_lock = threading.Lock()


def _records_path(account: Account) -> Path:
    return SUBMISSIONS_DIR / f"{account.uid}.json"


def load_submissions(account: Account) -> list[dict[str, Any]]:
    """Return this user's submissions, newest first."""
    try:
        data = json.loads(_records_path(account).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    # A uid can be reused after an account is deleted.
    return data.get("records", []) if data.get("user") == account.name else []


def _write_submissions(account: Account, records: list[dict[str, Any]]) -> None:
    SUBMISSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = _records_path(account)
    temporary = path.with_suffix(".tmp")
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        json.dump({"user": account.name, "records": records[:MAX_SUBMISSION_RECORDS]}, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())  # See own_files.py.
    os.replace(temporary, path)


def save_submission(account: Account, record: dict[str, Any]) -> None:
    with _records_lock:
        _write_submissions(account, [record, *load_submissions(account)])


def find_submission(account: Account, base_id: str) -> dict[str, Any] | None:
    return next((item for item in load_submissions(account) if item.get("job_id") == base_id), None)


def jupyter_jobs(account: Account) -> set[str]:
    """Return the ids of the jobs that run JupyterLab for this user."""
    return {str(item.get("job_id")) for item in load_submissions(account) if (item.get("request") or {}).get("kind") == "jupyter"}


def last_jupyter_request(account: Account) -> dict[str, Any] | None:
    """Return what this user chose the last time they opened JupyterLab."""
    requests = (item.get("request") or {} for item in load_submissions(account))
    last = next((item for item in requests if item.get("kind") == "jupyter"), None)
    return {key: value for key, value in last.items() if key != "script"} if last else None


def last_notify_email(account: Account) -> str:
    """Return the address this user last gave for mail about a failed job."""
    requests = (item.get("request") or {} for item in load_submissions(account))
    return next((str(item["notify_email"]) for item in requests if item.get("notify_email")), "")


def remember_states(account: Account, rows: list[dict[str, Any]]) -> None:
    """Keep the last state Slurm reported, because Slurm forgets finished jobs after a few minutes."""
    seen = {row["base_id"]: row for row in rows if row["id"] == row["base_id"]}
    with _records_lock:
        records = load_submissions(account)
        changed = False
        for record in records:
            row = seen.get(record.get("job_id"))
            if row and record.get("state") != row["status"]:
                record.update(state=row["status"], start=row["start_time"], end=row["end_time"], elapsed=row["elapsed"], nodelist=row["nodelist"])
                changed = True
        if changed:
            _write_submissions(account, records)


# ---------------------------------------------------------------------------
# Queue, job detail, history
# ---------------------------------------------------------------------------


# The job name is last because it may contain the separator.
QUEUE_FORMAT = "%i|%A|%F|%T|%u|%g|%P|%q|%a|%D|%C|%m|%b|%l|%L|%M|%Q|%V|%S|%e|%r|%N|%j"


def tasks_in(job_id: str) -> int:
    """How many jobs one line of the queue stands for. The tasks of an array that wait have one line together: 7_[0-9,20-40:2%5]"""
    match = JOB_ID.fullmatch(job_id)
    count = 0
    for part in (match[3] or "").split(",") if match else ():
        tasks = re.fullmatch(r"(\d+)(?:-(\d+))?(?::(\d+))?", part)
        if tasks:
            first, last, step = tasks.groups()
            count += max(int(last or first) - int(first), 0) // max(int(step or 1), 1) + 1
    return max(count, 1)


def queue(account: Account | None, extra: list[str] | None = None, sizes: bool = True) -> list[dict[str, Any]]:
    output = run_slurm(["squeue", "-h", "-o", QUEUE_FORMAT, *(extra or [])], account)
    rows = []
    for line in output.splitlines():
        parts = [part.strip() for part in line.split("|", 22)]
        if len(parts) < 23:
            continue
        (job_id, raw_id, base_id, state, user, group, partition, qos, slurm_account, nodes, cpus, memory, tres,
         limit, left, elapsed, priority, submitted, started, ended, reason, nodelist, name) = parts
        per_node = "" if tres in {"N/A", "(null)"} else tres
        gpus = gres_gpus(per_node) * (int(nodes) if nodes.isdigit() else 1)
        rows.append(
            {
                "id": job_id,
                "raw_id": raw_id,
                "base_id": base_id,
                "array_tasks": tasks_in(job_id),
                "name": name,
                "status": clean_state(state),
                "user": user,
                "group": group,
                "partition": partition,
                "qos": qos,
                "account": slurm_account,
                "nodes": nodes,
                "nodelist": nodelist,
                "reason": "" if reason == "None" else reason,
                "cpus": int(cpus) if cpus.isdigit() else 0,
                "min_cpus": cpus,
                "gpus": gpus,
                "memory": known_memory(memory),
                "tres": per_node,
                "limit": limit,
                "time": left,
                "elapsed": elapsed,
                "priority": priority,
                "submit_time": parse_when(submitted),
                "start_time": parse_when(started),
                "end_time": parse_when(ended),
            }
        )
    whole = queue_sizes(account, extra) if sizes and rows else {}
    for row in rows:
        row.update(whole.get(row["raw_id"], {}))
        row["resource"] = f"GPU {row['gpus']} / {row['cpus']} CPU" if row["gpus"] else f"{row['cpus']} CPU"
    return rows


# How large a job is in all. The format above knows only what was asked for one node, and the memory of one node or one CPU without saying which.
SIZE_FIELDS = ("JobID", "tres-alloc", "tres-per-job", "tres-per-node", "tres-per-task", "NumNodes", "NumTasks")


def queue_sizes(account: Account | None, extra: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """GPUs and memory of whole jobs, by their number. Empty where squeue does not know these fields (before Slurm 20)."""
    try:
        output = run_slurm(["squeue", "-h", "-O", ",".join(f"{name}:|" for name in SIZE_FIELDS), *(extra or [])], account)
    except HTTPException:
        return {}
    found = {}
    for line in output.splitlines():
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != len(SIZE_FIELDS) + 1 or not parts[0].isdigit() or "=" not in parts[1]:
            continue
        job_id, tres, per_job, per_node, per_task, nodes, tasks = parts[:-1]
        gpus = tres_gpus(tres) or gpus_asked(per_job, per_node, per_task, first_number(nodes), first_number(tasks))
        # Where Slurm does not count memory it says 0 or nothing.
        found[job_id] = {"gpus": gpus, "memory": known_memory(tres_value(tres, "mem"))}
    return found


def known_memory(value: str) -> str:
    return value if re.match(r"0*\.?0*[1-9]", value or "") else ""


def _clean_path(value: str) -> str:
    return "" if value in {"(null)", "N/A", "None"} else value


def controller_jobs(job_id: str, account: Account | None) -> list[dict[str, Any]]:
    """Ask the controller about a job. It knows jobs that are waiting, running, or just finished."""
    output = run_slurm(["scontrol", "show", "job", "-d", "-o", job_id], account)
    rows = []
    for line in output.splitlines():
        item = parse_job_fields(line)
        if not item.get("JobId"):
            continue
        base = item.get("ArrayJobId", "")
        task = item.get("ArrayTaskId", "")
        tres = item.get("AllocTRES") or item.get("ReqTRES") or item.get("TRES") or ""
        if tres == "(null)":
            tres = item.get("ReqTRES", "")
        nodes, tasks = first_number(item.get("NumNodes", "")), first_number(item.get("NumTasks", ""))
        asked = [_clean_path(item.get(name, "")) for name in ("TresPerJob", "TresPerNode", "TresPerTask")]
        rows.append(
            {
                "id": f"{base}_{task}" if task.isdigit() else f"{base}_[{task}]" if base and task else item["JobId"],
                "raw_id": item["JobId"],
                "base_id": base or item["JobId"],
                "name": item.get("JobName", ""),
                "user": item.get("UserId", "").split("(")[0],
                "status": clean_state(item.get("JobState", "")),
                "reason": "" if item.get("Reason") == "None" else item.get("Reason", ""),
                "partition": item.get("Partition", ""),
                "account": _clean_path(item.get("Account", "")),
                "qos": _clean_path(item.get("QOS", "")),
                "priority": item.get("Priority", ""),
                "nodes": item.get("NumNodes", ""),
                "nodelist": _clean_path(item.get("NodeList", "")),
                "cpus": int(re.sub(r"\D.*", "", item.get("NumCPUs", "")) or 0),
                "gpus": max(tres_gpus(tres), gres_gpus(item.get("JOB_GRES", ""))) or gpus_asked(*asked, nodes, tasks),
                "gpu_type": next(iter(gpu_types(",".join(asked))), ""),
                "memory": known_memory(tres_value(tres, "mem")),
                "tasks": tasks,
                "cpus_per_task": first_number(item.get("CPUs/Task", "")),
                "limit": item.get("TimeLimit", ""),
                "elapsed": item.get("RunTime", ""),
                "submit_time": parse_when(item.get("SubmitTime", "")),
                "start_time": parse_when(item.get("StartTime", "")),
                "end_time": parse_when(item.get("EndTime", "")),
                "exit_code": item.get("ExitCode", ""),
                "dependency": _clean_path(item.get("Dependency", "")),
                "requeue": item.get("Requeue") == "1",
                "workdir": _clean_path(item.get("WorkDir", "")),
                "stdout": _clean_path(item.get("StdOut", "")),
                "stderr": _clean_path(item.get("StdErr", "")),
                "source": "controller",
            }
        )
    return rows


# The job name is last because it may contain the separator.
HISTORY_FIELDS = [
    "JobID", "JobIDRaw", "User", "State", "Partition", "Account", "QOS", "AllocCPUS", "ReqMem", "AllocTRES", "ReqTRES",
    "NNodes", "Elapsed", "Timelimit", "Submit", "Start", "End", "ExitCode", "NodeList", "WorkDir", "JobName",
]


def accounting_jobs(account: Account | None, filters: list[str]) -> list[dict[str, Any]]:
    output = run_slurm(
        ["sacct", "-X", "-n", "-P", "--delimiter=|", f"--format={','.join(HISTORY_FIELDS)}", *filters],
        account,
        timeout=max(COMMAND_TIMEOUT, 20),
    )
    rows = []
    for line in output.splitlines():
        parts = line.split("|", len(HISTORY_FIELDS) - 1)
        if len(parts) < len(HISTORY_FIELDS):
            continue
        item = dict(zip(HISTORY_FIELDS, parts))
        tres = item["AllocTRES"] or item["ReqTRES"]
        rows.append(
            {
                "id": item["JobID"],
                "raw_id": item["JobIDRaw"],
                "base_id": re.split(r"[_+]", item["JobID"])[0],
                "name": item["JobName"],
                "user": item["User"],
                "status": clean_state(item["State"]),
                "reason": "",
                "partition": item["Partition"],
                "account": item["Account"],
                "qos": item["QOS"],
                "nodes": item["NNodes"],
                "nodelist": "" if item["NodeList"] == "None assigned" else item["NodeList"],
                # A job that never started has no allocation, so show what it asked for.
                "cpus": int(item["AllocCPUS"] or 0) or int(tres_value(item["ReqTRES"], "cpu") or 0),
                "gpus": tres_gpus(tres),
                "gpu_type": next(iter(re.findall(r"gres/gpu:([^=,]+)=", item["ReqTRES"])), ""),
                "memory": known_memory(tres_value(tres, "mem") or item["ReqMem"]),
                "limit": item["Timelimit"],
                "elapsed": item["Elapsed"],
                "submit_time": parse_when(item["Submit"]),
                "start_time": parse_when(item["Start"]),
                "end_time": parse_when(item["End"]),
                "exit_code": item["ExitCode"],
                "workdir": item["WorkDir"],
                "stdout": "",
                "stderr": "",
                "source": "accounting",
            }
        )
    return rows


def _submission_row(record: dict[str, Any], account: Account, in_queue: bool) -> dict[str, Any]:
    request = record.get("request") or {}
    total = record.get("total") or {}
    state = record.get("state")
    return {
        "id": record["job_id"],
        "raw_id": record["job_id"],
        "base_id": record["job_id"],
        "name": request.get("name", ""),
        "user": account.name,
        # A job that Slurm no longer knows has ended, even if nobody saw how.
        "status": state if in_queue or state in FINISHED_STATES else "unknown",
        "reason": "",
        "partition": request.get("partition", ""),
        "account": request.get("account", ""),
        "qos": request.get("qos", ""),
        "nodes": request.get("nodes") or 1,
        "nodelist": record.get("nodelist", ""),
        "cpus": total.get("cpu") or request.get("cpu", 0),
        "gpus": total.get("gpu") or request.get("gpu", 0),
        "memory": f"{total['memory_gb'] * 1024:.0f}M" if total.get("memory_gb") else request.get("memory", ""),
        "limit": request.get("time", ""),
        "elapsed": record.get("elapsed", ""),
        "submit_time": record.get("submitted_at"),
        "start_time": record.get("start"),
        "end_time": record.get("end"),
        "exit_code": "",
        "workdir": request.get("workdir", ""),
        "stdout": record.get("stdout", ""),
        "stderr": record.get("stderr", ""),
        "source": "d-aquila",
    }


def history(account: Account, days: int) -> dict[str, Any]:
    since = (date.today() - timedelta(days=days)).isoformat()
    try:
        rows = accounting_jobs(account, [f"--user={account.name}", f"--starttime={since}"])
        source, note = "accounting", ""
    except HTTPException as exc:
        known = queue(account, ["-t", "all", f"--user={account.name}"])
        remember_states(account, known)
        in_queue = {row["base_id"] for row in known}
        rows = [
            _submission_row(record, account, record.get("job_id") in in_queue)
            for record in load_submissions(account)
            if str(record.get("submitted_at", ""))[:10] >= since
        ]
        source, note = "d-aquila", str(exc.detail)
    finished = [row for row in rows if row["status"] in FINISHED_STATES | {"requeued", "unknown"} or source == "d-aquila"]
    finished.sort(key=lambda row: str(row["end_time"] or row["submit_time"] or ""), reverse=True)
    return {"jobs": finished[:500], "total": len(finished), "source": source, "note": note, "days": days}


def _waiting_array(row: dict[str, Any]) -> dict[str, Any]:
    """Mark the row of tasks that have not started, such as 12_[3-9]. Slurm makes up an output file for it."""
    return {**row, "stdout": "", "stderr": "", "is_array": True} if "[" in row["id"] else row


def _pick_job(rows: list[dict[str, Any]], job_id: str, base: str) -> dict[str, Any]:
    """Choose the asked-for row. A whole job array becomes one entry that lists its tasks."""
    if len(rows) == 1:
        return _waiting_array(rows[0])
    numbered = sorted(rows, key=lambda row: int((re.findall(r"_\[?(\d+)", row["id"]) or ["0"])[0]))
    tasks = [{"id": row["id"], "status": row["status"]} for row in numbered[:1000]]
    if job_id != base:
        exact = next((row for row in rows if row["id"] == job_id), None)
        if exact:
            return {**_waiting_array(exact), "tasks": tasks}
    states = [row["status"] for row in rows]
    status = next((state for state in ("running", "pending") if state in states), states[0])
    first = next(row for row in rows if row["status"] == status)
    return {**first, "id": base, "raw_id": base, "stdout": "", "stderr": "", "tasks": tasks, "is_array": True}


def find_job(job_id: str, account: Account | None) -> dict[str, Any]:
    """Find one job: first in the controller, then in accounting, then in D-aquila's own record."""
    exact, base = split_job_id(job_id)
    query = base if "[" in exact else exact
    problem: HTTPException | None = None
    try:
        rows = controller_jobs(query, account)
        if rows:
            return _pick_job(rows, job_id, base)
    except HTTPException as exc:
        problem = exc
        if exc.status_code not in {400}:
            raise
    record = find_submission(account, base) if account else None
    try:
        rows = accounting_jobs(account, [f"--jobs={query}"])
    except HTTPException:
        rows = []
    if rows:
        job = _pick_job(rows, job_id, base)
        if record and not job.get("is_array"):
            job = {**job, "stdout": record.get("stdout", ""), "stderr": record.get("stderr", "")}
        return job
    if record:
        return _submission_row(record, account, in_queue=False)
    raise problem or HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")


def job_actions(job: dict[str, Any]) -> list[str]:
    status = job["status"]
    if job["source"] != "controller" or status in FINISHED_STATES:
        return []
    if job.get("is_array") and status != "pending":
        return ["cancel"]
    if status == "pending":
        return ["release" if "held" in job["reason"].lower() else "hold", "cancel"]
    if status in {"running", "suspended"}:
        return ["requeue", "cancel"] if job.get("requeue") else ["cancel"]
    return []


def job_owner(job_id: str) -> str:
    _, base = split_job_id(job_id)
    output = run_slurm(["squeue", "-h", "-t", "all", "-j", base, "-o", "%u"])
    owners = output.split()
    if not owners:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다. 이미 끝난 작업일 수 있습니다.")
    return owners[0]


def control(job_id: str, action: str, account: Account | None) -> None:
    # Slurm understands 12_[3-9], so an action on the waiting part of an array leaves its running tasks alone.
    target, _ = split_job_id(job_id)
    commands = {
        "cancel": ["scancel", target],
        "hold": ["scontrol", "hold", target],
        "release": ["scontrol", "release", target],
        "requeue": ["scontrol", "requeue", target],
    }
    if action not in commands:
        raise HTTPException(status_code=400, detail="지원하지 않는 작업 제어입니다.")
    run_slurm(commands[action], account)


def expand_pattern(pattern: str, job: dict[str, Any]) -> str:
    """Fill in the %j-style parts of an output file name."""
    task = job["id"].split("_", 1)[1] if "_" in job["id"] else ""
    values = {
        "%": "%",
        "A": job["base_id"],
        "a": task,
        "j": job["raw_id"],
        "J": job["raw_id"],
        "x": job["name"],
        "u": job["user"],
        "N": re.split(r"[,\[]", job.get("nodelist") or "")[0],
        "n": "0",
        "t": "0",
        "s": "batch",
    }

    def fill(match: re.Match[str]) -> str:
        value = str(values.get(match.group(2), match.group(0)))
        width = int(match.group(1) or 0)
        return value.zfill(width) if value.isdigit() else value

    return re.sub(r"%(\d*)([%AajJxuNnts])", fill, pattern)


def output_path(job: dict[str, Any], stream: str, account: Account) -> str:
    if job.get("is_array"):
        raise HTTPException(status_code=400, detail="작업 배열입니다. 출력을 볼 작업 번호를 고르세요.")
    path = job.get(stream) or ""
    if not path and stream == "stderr":
        path = job.get("stdout") or ""
    if not path and job.get("source") == "accounting":
        # Older accounting data has no log path, so assume sbatch's default name.
        path = "slurm-%A_%a.out" if "_" in job["id"] else "slurm-%j.out"
    if not path:
        raise HTTPException(status_code=404, detail="이 작업의 출력 파일 위치를 알 수 없습니다.")
    return absolute_path(expand_pattern(path, job), account, job.get("workdir") or None)


def read_output(job: dict[str, Any], stream: str, account: Account, offset: int) -> dict[str, Any]:
    path = output_path(job, stream, account)
    shared = stream == "stderr" and path == output_path(job, "stdout", account)
    try:
        result = file_operation(account, "read", path, offset=offset, limit=OUTPUT_CHUNK_BYTES)
    except HTTPException as exc:
        if exc.status_code == 404:
            return {"path": path, "exists": False, "shared": shared, "content": "", "size": 0, "start": 0, "next_offset": 0, "reset": False}
        raise
    return {"path": path, "exists": True, "shared": shared, **result}


def job_script(job_id: str, account: Account) -> dict[str, Any]:
    _, base = split_job_id(job_id)
    record = find_submission(account, base)
    if record:
        return {"script": record["request"]["script"], "request": record["request"], "source": "d-aquila"}
    try:
        text = run_slurm(["scontrol", "write", "batch_script", base, "-"], account)
        if text.lstrip().startswith("#!"):
            return {"script": text, "request": None, "source": "controller"}
    except HTTPException:
        pass
    try:
        text = run_slurm(["sacct", "-B", "-n", f"--jobs={base}"], account)
    except HTTPException:
        text = ""
    start = text.find("#!")
    if start >= 0:
        return {"script": text[start:], "request": None, "source": "accounting"}
    raise HTTPException(status_code=404, detail="이 작업의 스크립트가 남아 있지 않습니다.")


# ---------------------------------------------------------------------------
# Choices for the submit form
# ---------------------------------------------------------------------------


def partition_choices(account: Account | None) -> list[dict[str, Any]]:
    partitions: dict[str, dict[str, Any]] = {}
    for line in run_slurm(["scontrol", "show", "partition", "-o"], account).splitlines():
        item = parse_job_fields(line)
        if not item.get("PartitionName"):
            continue
        partitions[item["PartitionName"]] = {
            "name": item["PartitionName"],
            "default": item.get("Default") == "YES",
            "up": item.get("State", "UP") == "UP",
            "max_time": "" if item.get("MaxTime") == "UNLIMITED" else item.get("MaxTime", ""),
            "nodes": 0, "nodes_ready": 0,
            "cpus": 0, "cpus_free": 0,
            "gpus": 0, "gpus_free": 0,
            "gpu_types": [],
            "node_cpus": 0, "node_gpus": 0, "node_memory_mb": 0,
        }
    for line in run_slurm(["scontrol", "show", "node", "-d", "-o"], account).splitlines():
        item = parse_node_fields(line)
        state = item.get("State", "").upper()
        ready = not re.search(r"DOWN|DRAIN|FAIL|MAINT|NOT_RESPONDING|UNKNOWN|POWERED_DOWN|REBOOT|INVAL|\*", state)
        cpus = int(item.get("CPUTot") or 0)
        used = int(item.get("CPUAlloc") or 0)
        gpus = gres_gpus(item.get("Gres", ""))
        gpus_used = gpus_in_use(item)
        for name in item.get("Partitions", "").split(","):
            row = partitions.get(name.strip())
            if not row:
                continue
            row["nodes"] += 1
            row["cpus"] += cpus
            row["gpus"] += gpus
            row["node_cpus"] = max(row["node_cpus"], cpus)
            row["node_gpus"] = max(row["node_gpus"], gpus)
            row["node_memory_mb"] = max(row["node_memory_mb"], int(item.get("RealMemory") or 0))
            row["gpu_types"] = sorted(set(row["gpu_types"]) | set(gpu_types(item.get("Gres", ""))))
            if ready:
                row["nodes_ready"] += 1
                row["cpus_free"] += max(cpus - used, 0)
                row["gpus_free"] += max(gpus - gpus_used, 0)
    return sorted(partitions.values(), key=lambda row: (not row["default"], row["name"]))


def association_choices(account: Account) -> dict[str, list[str]]:
    """List the Slurm accounts and QOS this user may charge. Empty when accounting is off."""
    try:
        output = run_slurm(
            ["sacctmgr", "-n", "-P", "show", "associations", "where", f"user={account.name}", "format=Account,QOS"],
            account,
        )
    except HTTPException:
        return {"accounts": [], "qos": []}
    accounts: set[str] = set()
    qos: set[str] = set()
    for line in output.splitlines():
        name, _, names = line.partition("|")
        if name.strip():
            accounts.add(name.strip())
        qos.update(item.strip() for item in names.split(",") if item.strip())
    return {"accounts": sorted(accounts), "qos": sorted(qos)}
