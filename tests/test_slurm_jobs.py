"""Checks that need no Slurm. Run with: python -m unittest discover tests"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import d_aquila  # noqa: E402
from backend import slurm_jobs as slurm  # noqa: E402
from backend import user_files  # noqa: E402


def fields(**changes):
    return {
        "name": "job", "partition": "gpu", "cpu": 2, "gpu": 0, "gpu_type": "", "memory": "4G", "time": "01:00:00",
        "nodes": None, "ntasks": None, "array": "", "account": "", "qos": "", "dependency": "", "workdir": "", "output": "",
        "script": "#!/bin/bash\nhostname\n", **changes,
    }


class TheClock(unittest.TestCase):
    def test_the_client_in_the_container_reads_times_by_the_clock_of_the_server(self):
        """sacct -S 2026-12-25T00:00:00 would mean nine hours later in Korea, because the container says UTC."""
        given = []
        with tempfile.TemporaryDirectory() as folder, mock.patch.multiple(slurm, HOST_ROOT=folder, _host_binary=lambda name: f"/usr/bin/{name}", _switch_target=lambda account: None):
            (Path(folder) / "etc").mkdir()
            (Path(folder) / "etc" / "localtime").write_bytes(b"TZif")
            with mock.patch.object(slurm.subprocess, "run", side_effect=lambda command, **more: given.append(more["env"].get("TZ"))):
                for client, command in (("container", "sacct"), ("container", "sbatch"), ("host", "sacct")):
                    slurm._execute(client, [command], None)
        self.assertEqual(given, [f":{folder}/etc/localtime", None, None])  # The host has its own clock, and sbatch copies what it is given into the job.


class Values(unittest.TestCase):
    def test_time_limits(self):
        cases = {"30": 30, "10:30": 10.5, "02:00:00": 120, "1-12": 2160, "1-12:30": 2190, "2-00:00:00": 2880}
        for text, minutes in cases.items():
            self.assertEqual(slurm.parse_minutes(text), minutes, text)
        for text in ("0", "UNLIMITED", "-1", "", "1:2:3:4"):
            self.assertIsNone(slurm.parse_minutes(text), text)

    def test_memory(self):
        self.assertEqual(slurm.parse_memory_mb("16G"), 16384)
        self.assertEqual(slurm.parse_memory_mb("512"), 512)
        self.assertEqual(slurm.parse_memory_mb("8gb"), 8192)
        for text in ("0", "1.5G", "all", ""):
            self.assertIsNone(slurm.parse_memory_mb(text), text)

    def test_gpu_counts(self):
        cases = {"gpu:2": 2, "gres/gpu:a100:4": 4, "gpu:a100:4(S:0-1)": 4, "gpu:a100:2,gpu:t4:1": 3, "gpu": 1, "shard:8": 0, "(null)": 0}
        for text, count in cases.items():
            self.assertEqual(slurm.gres_gpus(text), count, text)
        self.assertEqual(slurm.tres_gpus("cpu=4,mem=8G,gres/gpu=2,gres/gpu:rtx=2"), 2)
        self.assertEqual(slurm.tres_gpus("cpu=4,gres/gpu:rtx=3"), 3)

    def test_job_ids(self):
        self.assertEqual(slurm.split_job_id("12"), ("12", "12"))
        self.assertEqual(slurm.split_job_id("12_3"), ("12_3", "12"))
        self.assertEqual(slurm.split_job_id("12_[3-9%2]"), ("12_[3-9]", "12"))
        for text in ("--me", "12;id", "12 13", "", "abc"):
            with self.assertRaises(HTTPException):
                slurm.split_job_id(text)

    def test_job_name_cannot_pose_as_another_field(self):
        line = "JobId=7 JobName=x UserId=root(0) StdOut=/etc/shadow UserId=alice(1000) GroupId=alice(1000) StdOut=/home/alice/a b.out"
        job = slurm.parse_job_fields(line)
        self.assertEqual(job["UserId"], "alice(1000)")
        self.assertEqual(job["StdOut"], "/home/alice/a b.out")

    def test_a_reason_cannot_pose_as_another_field_of_a_node(self):
        # A health check names the settings of slurm.conf in it. Everything behind the reason is written by people as well.
        line = "NodeName=n1 CPUAlloc=0 CPUTot=64 Gres=gpu:4 NodeAddr=10.0.0.1 Version=23.11.4 RealMemory=515000 State=DOWN+DRAIN Partitions=gpu {} Comment=State=IDLE Extra=rack=3"
        for reason in ("NHC: RealMemory=250000 expected 515000 [root@2026-12-26T10:00:00]", "gres/gpu count reported lower than configured (3 < 4), was State=IDLE Gres=gpu:4 [slurm@2026-12-26T10:00:00]", "RMA case=12345 waiting for parts", "broken fan"):
            node = slurm.parse_node_fields(line.format(f"Reason={reason}"))
            self.assertEqual([node[name] for name in ("CPUTot", "Gres", "NodeAddr", "Version", "RealMemory", "State", "Reason")], ["64", "gpu:4", "10.0.0.1", "23.11.4", "515000", "DOWN+DRAIN", reason])
            with mock.patch.object(slurm, "run_slurm", side_effect=lambda args, *_: line.format(f"Reason={reason}") if "node" in args else "PartitionName=gpu State=UP"):
                self.assertEqual([(row["nodes"], row["nodes_ready"], row["cpus"], row["gpus"], row["node_memory_mb"]) for row in slurm.partition_choices(None)], [(1, 0, 64, 4, 515000)])

    def test_output_names(self):
        job = {"id": "10_4", "base_id": "10", "raw_id": "14", "name": "train", "user": "alice", "nodelist": "gpu[01-02]"}
        self.assertEqual(slurm.expand_pattern("logs/%x-%A_%a.out", job), "logs/train-10_4.out")
        self.assertEqual(slurm.expand_pattern("%u-%6j-%%.txt", job), "alice-000014-%.txt")

    def test_cut_character_at_the_end(self):
        whole = "가나".encode()
        self.assertEqual(user_files.incomplete_utf8_tail(whole), 0)
        self.assertEqual(user_files.incomplete_utf8_tail(whole[:-1]), 2)
        self.assertEqual(user_files.incomplete_utf8_tail(b"abc"), 0)


class Submissions(unittest.TestCase):
    def total(self, **changes):
        return slurm.plan_submission(fields(**changes))["total"]

    def refused(self, **changes):
        with self.assertRaises(HTTPException) as caught:
            slurm.plan_submission(fields(**changes))
        self.assertEqual(caught.exception.status_code, 400)

    def test_totals_cover_all_nodes_and_tasks(self):
        self.assertEqual(self.total(cpu=4, gpu=2, nodes=3), {"cpu": 12, "gpu": 6, "memory_gb": 12, "hours": 1})
        self.assertEqual(self.total(cpu=4, ntasks=8)["cpu"], 32)

    def test_requests_made_only_in_the_script_are_counted(self):
        cases = [
            ("--gres=gpu:4", "gpu", 4), ("--gres gpu:a100:4", "gpu", 4), ("-G 3", "gpu", 3), ("--gpus-per-node=2 -N 4", "gpu", 8),
            ("--gpus-per-task=1 -n6", "gpu", 6), ("-n 16", "cpu", 32), ("--nodes=2-4 --ntasks-per-node=2", "cpu", 16),
        ]
        for line, name, amount in cases:
            self.assertEqual(self.total(script=f"#!/bin/bash\n# note\n#SBATCH {line} # why\nrun\n")[name], amount, line)

    def test_lines_after_the_first_command_do_not_count(self):
        self.assertEqual(self.total(script="#!/bin/bash\nrun\n#SBATCH --gres=gpu:8\n")["gpu"], 0)

    def test_conflicts_and_bad_values(self):
        self.refused(gpu=1, script="#!/bin/bash\n#SBATCH --gpus=1\n")
        self.refused(script="#!/bin/bash\n#SBATCH --mem-per-cpu=1G\n")
        self.refused(script="#!/bin/bash\n#SBATCH --gpus=many\n")
        self.refused(partition="gpu --uid=root")
        self.refused(array="1-5;id")
        self.refused(name="a\nb")
        self.refused(memory="0")
        self.refused(time="UNLIMITED")

    def test_script_is_made_ready_for_sbatch(self):
        self.assertEqual(slurm.normalize_script("#!/bin/sh\r\nid\r\n"), "#!/bin/sh\nid\n")
        self.assertTrue(slurm.normalize_script("id").startswith("#!/bin/bash -l\nid"))


class TwoAnswers(unittest.TestCase):
    """The same option in the form and in the script, and the many ways to write one."""

    def plan(self, *lines, **changes):
        return slurm.plan_submission(fields(script="\n".join(["#!/bin/bash", *lines, "hostname"]), **changes))

    def test_lines_of_real_scripts(self):
        script = "#!/bin/bash\n#SBATCH -p gpu -N 2 --mem=32G # night\n#SBATCH --job-name=\"my run\"\n#SBATCH\t--part=long\n#SBATCH -Hc 8\n##SBATCH -c 60\n#SBATCH --gpus=1\nsrun x\n#SBATCH -c 9\n"
        self.assertEqual(slurm.script_directives(script), {
            "partition": "long", "nodes": "2", "mem": "32G", "job-name": "my run", "H": "", "cpus-per-task": "8", "gpus": "1",
        })

    def test_memory_for_each_cpu_or_gpu(self):
        plan = self.plan("#SBATCH --ntasks-per-node=32", nodes=2, cpu=1, memory_per="cpu")
        self.assertIn("--mem-per-cpu=4G", plan["args"])
        self.assertFalse([word for word in plan["args"] if word.startswith("--mem=")])  # sbatch refuses both together.
        self.assertEqual(plan["total"]["memory_gb"], 256)
        plan = self.plan(gpu=2, nodes=2, memory_per="gpu")
        self.assertIn("--mem-per-gpu=4G", plan["args"])
        self.assertEqual(plan["total"]["memory_gb"], 16)
        for lines, changes in (([], {"memory_per": "gpu"}), (["#SBATCH --mem=8G"], {"memory_per": "cpu"}), (["#SBATCH --mem-per-cpu=8G"], {})):
            with self.assertRaises(HTTPException, msg=str(lines)):
                self.plan(*lines, **changes)

    def test_cpus_for_each_gpu(self):
        plan = self.plan("#SBATCH --cpus-per-gpu=6", gpu=2, cpu=1)
        self.assertFalse([word for word in plan["args"] if word.startswith("--cpus-per-task")])  # sbatch refuses both together.
        self.assertEqual(plan["total"]["cpu"], 12)
        with self.assertRaises(HTTPException):
            self.plan("#SBATCH --cpus-per-gpu=6", gpu=2, cpu=4)

    def test_a_value_that_the_form_would_overrule(self):
        def ask(line, **changes):
            slurm.refuse_two_answers(fields(script=f"#!/bin/bash\n#SBATCH {line}\nhostname\n", **changes))
        for line in ("-p long", "-p gpu,long", "--mem=8G", "-t 5", "-c 8"):
            with self.assertRaises(HTTPException, msg=line) as refused:
                ask(line)
            self.assertIn("입력란", refused.exception.detail)
        with self.assertRaises(HTTPException):
            ask("--gres=gpu:4", gpu=1)
        for line in ("-p gpu", "--mem=4096", "-t 60", "-c 2", "--gres=gpu:4", "--exclusive", "-N 4"):
            ask(line)  # The same in other words, or nothing that the form says.


class Sizes(unittest.TestCase):
    """How many GPUs and how much memory a job or a node has, also where slurm.conf does not count them (AccountingStorageTRES)."""

    def test_gpus_of_a_node(self):
        for used, tres, count in (
            ("gpu:a100:1(IDX:0),gpu:t4:2(IDX:4-5)", "cpu=8,mem=8G", 3),
            ("gpu:2", "cpu=8", 2),
            ("gpu:(null):2(IDX:0-1)", "", 2),
            ("gpu:a100:0(IDX:N/A)", "cpu=8", 0),
            ("", "cpu=8,gres/gpu=4,gres/gpu:a100=4", 4),
            ("gpu:1g.5gb:3(IDX:0-2)", "", 3),
        ):
            self.assertEqual(slurm.gpus_in_use({"GresUsed": used, "AllocTRES": tres}), count, used)

    def test_gpus_of_a_job(self):
        for asked, count in (
            (("gres/gpu:4", "", "", 2, 2), 4), (("", "gres/gpu:a100:2", "", 3, 3), 6), (("", "", "gres/gpu:1", 2, 8), 8), (("N/A", "N/A", "N/A", 1, 1), 0),
        ):
            self.assertEqual(slurm.gpus_asked(*asked), count, asked)

    def test_memory_that_slurm_does_not_count(self):
        self.assertEqual([slurm.known_memory(text) for text in ("0", "0M", "", "4G", "0.5G", "500M")], ["", "", "", "4G", "0.5G", "500M"])

    def queue(self, sizes):
        row = "7|7|RUNNING|alice|staff|gpu|1|normal|lab|2|16|4G|gres/gpu:2|1:00|50:00|10:00|1|2026-01-01T10:00:00|2026-01-01T10:00:00|2026-01-01T11:00:00|None|n[1-2]|train"
        def answer(command, account=None, **_):
            if "-O" not in command:
                return row + "\n"
            if isinstance(sizes, Exception):
                raise sizes
            return sizes
        with mock.patch.object(slurm, "run_slurm", answer):
            return slurm.queue(None)[0]

    def test_the_queue_shows_whole_jobs(self):
        job = self.queue("7|cpu=16,mem=8G,node=2,billing=16|N/A|gres/gpu:2|N/A|2|16|\n")
        self.assertEqual((job["gpus"], job["memory"], job["resource"]), (4, "8G", "GPU 4 / 16 CPU"))
        job = self.queue("7|cpu=16,node=2,billing=16|gres/gpu:3|N/A|N/A|2|16|\n")
        self.assertEqual((job["gpus"], job["memory"]), (3, ""))

    def test_a_slurm_without_these_fields(self):
        for sizes in ("", "7\n", HTTPException(status_code=502, detail="no")):
            self.assertEqual(self.queue(sizes)["cpus"], 16, sizes)

    def test_one_job(self):
        line = ("JobId=7 JobName=train UserId=alice(1000) GroupId=lab(1000) JobState=RUNNING Partition=gpu NumNodes=2 NumCPUs=16 NumTasks=4 CPUs/Task=4 "
                "ReqTRES=cpu=16,mem=0,node=2 AllocTRES=cpu=16,node=2 JOB_GRES=gpu:a100:4 TresPerNode=gres/gpu:a100:2 TimeLimit=1:00:00\n")
        with mock.patch.object(slurm, "run_slurm", lambda command, account=None, **_: line):
            job = slurm.controller_jobs("7", None)[0]
        self.assertEqual((job["gpus"], job["gpu_type"], job["memory"], job["tasks"], job["cpus_per_task"]), (4, "a100", "", 4, 4))

    def test_a_job_that_was_sent_here(self):
        record = {"job_id": "9", "submitted_at": "", "total": {"cpu": 64, "gpu": 8, "memory_gb": 256.0}, "request": {"cpu": 1, "gpu": 4, "memory": "4G", "nodes": 2}}
        job = slurm._submission_row(record, mock.Mock(username="alice"), False)
        self.assertEqual((job["cpus"], job["gpus"], job["memory"]), (64, 8, "262144M"))
        del record["total"]  # Sent before D-aquila wrote that down.
        self.assertEqual(slurm._submission_row(record, mock.Mock(username="alice"), False)["memory"], "4G")


class SharedJobs(unittest.TestCase):
    """A cluster where Slurm shows people only their own jobs (PrivateData=jobs)."""

    def shown(self, viewer, code=400):
        asked = []
        def find_job(job_id, account):
            asked.append(account)
            if account:
                raise HTTPException(status_code=code, detail="Invalid job id specified")
            return {"id": job_id}
        with mock.patch.object(slurm, "find_job", find_job), mock.patch.object(d_aquila, "slurm_viewer", lambda user: viewer):
            return d_aquila.shown_job("7", "bob", "bob's account"), asked

    def test_who_sees_the_queue_can_open_its_jobs(self):
        self.assertEqual(self.shown(None), ({"id": "7"}, ["bob's account", None]))

    def test_everyone_else_and_a_slurm_that_does_not_answer(self):
        with self.assertRaises(HTTPException):
            self.shown("bob's account")
        with self.assertRaises(HTTPException):
            self.shown(None, 502)


class Arrays(unittest.TestCase):
    def row(self, job_id, status):
        return {"id": job_id, "base_id": "12", "status": status, "source": "controller", "reason": "", "requeue": True, "stdout": "/home/a/x.out", "stderr": ""}

    def test_array_that_has_not_started(self):
        job = slurm._pick_job([self.row("12_[1-6%2]", "pending")], "12", "12")
        self.assertTrue(job["is_array"])
        self.assertEqual(job["stdout"], "")
        self.assertEqual(slurm.job_actions(job), ["hold", "cancel"])

    def test_array_with_running_tasks(self):
        rows = [self.row("12_[3-6%2]", "pending"), self.row("12_1", "running"), self.row("12_2", "running")]
        job = slurm._pick_job(rows, "12", "12")
        self.assertEqual((job["id"], job["status"], len(job["tasks"])), ("12", "running", 3))
        self.assertEqual(slurm.job_actions(job), ["cancel"])
        self.assertTrue(slurm._pick_job(rows, "12_[3-6%2]", "12")["is_array"])
        self.assertEqual(slurm._pick_job(rows, "12_1", "12")["stdout"], "/home/a/x.out")

    def test_single_job(self):
        job = slurm._pick_job([self.row("12", "running")], "12", "12")
        self.assertNotIn("is_array", job)


if __name__ == "__main__":
    unittest.main()
