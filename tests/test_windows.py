"""The Windows edition starts and answers. The tests run on Linux, so here everything is taken away that Windows does not have."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from backend import d_aquila


ROOT = Path(__file__).resolve().parents[1]
START = """
import asyncio, os, platform, signal, sys
import psutil, uvicorn, uvicorn.lifespan.on, uvicorn.loops.auto, uvicorn.protocols.http.auto, uvicorn.protocols.websockets.auto  # They look for themselves where they are.

class Missing:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in MODULES:
            raise ImportError(f"not on Windows: {name}")

MODULES = {"crypt", "fcntl", "grp", "httpx", "pwd", "resource", "spwd", "termios"}
platform.system = lambda: "Windows"
for name in MODULES:
    sys.modules.pop(name, None)
sys.meta_path.insert(0, Missing())
for name in ("chown", "fchown", "fork", "getloadavg", "getegid", "geteuid", "getgid", "getgroups", "getuid", "initgroups", "lchown", "setegid", "seteuid", "setgid", "setgroups", "setuid", "O_DIRECTORY", "O_NOFOLLOW"):
    if hasattr(os, name):
        delattr(os, name)
for name in ("SIGALRM", "SIGHUP", "SIGKILL", "SIGUSR1"):
    if hasattr(signal, name):
        delattr(signal, name)

from backend import d_aquila
d_aquila.hidden_subprocess_kwargs = lambda: {}  # Only the Python of Windows knows these.
uvicorn.run(d_aquila.app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
"""


@unittest.skipIf(os.name == "nt", "there it is tried by itself")
class WindowsEdition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            cls.port = free.getsockname()[1]
        shutil.copytree(ROOT / "backend", Path(folder.name) / "backend", ignore=shutil.ignore_patterns("__pycache__"))
        for page in d_aquila.PAGE_FILES:
            shutil.copy(ROOT / page, folder.name)
        settings = {key: value for key, value in os.environ.items() if not key.startswith("D_AQUILA_")}
        # The same as in windows_launcher.py.
        settings.update(D_AQUILA_AUTH_MODE="disabled", D_AQUILA_ENABLE_SUBMIT="false", D_AQUILA_HOST_SLURM_FALLBACK="false", D_AQUILA_PROMETHEUS_URL="http://127.0.0.1:1")
        cls.log = tempfile.TemporaryFile()
        cls.addClassCleanup(cls.log.close)
        cls.running = subprocess.Popen([sys.executable, "-c", START, str(cls.port)], cwd=folder.name, env=settings, stdout=cls.log, stderr=cls.log)
        cls.addClassCleanup(cls.stop)
        for _ in range(600):
            if cls.running.poll() is not None or cls.ask("/api/health")[0] == 200:
                break
            time.sleep(0.1)

    @classmethod
    def stop(cls):
        cls.running.kill()
        cls.running.wait(20)

    @classmethod
    def ask(cls, path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{cls.port}{path}", data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json", "X-Requested-With": "d-aquila"})
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                return reply.status, reply.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        except OSError:
            return 0, b""

    def said(self) -> str:
        self.log.seek(0)
        return self.log.read().decode("utf-8", "replace")[-3000:]

    def test_it_starts(self):
        self.assertIsNone(self.running.poll(), self.said())
        system = json.loads(self.ask("/api/system")[1])
        self.assertEqual(system["edition"], "windows")
        self.assertEqual([system["cpu"][name] for name in ("load1", "load5", "load15")], [None] * 3)  # Nobody counts it there. A 0 would say that nothing waits.
        self.assertRegex(system["boot_time"], r"T\d\d:\d\d:\d\d[+-]\d\d:\d\d$")  # The reader may sit in another time zone than the server.

    def test_every_screen_gets_its_answers(self):
        for path in (
            "/", "/api/admin", "/api/alert-channels", "/api/audit?limit=10", "/api/auth/me", "/api/backups", "/api/clusters/settings", "/api/gear", "/api/hardware", "/api/history?range=1h", "/api/incidents",
            "/api/inspection", "/api/live", "/api/logs?hours=1", "/api/parts", "/api/problems", "/api/report/settings", "/api/summary", "/api/targets", "/api/tls",
        ):
            with self.subTest(path):
                status, said = self.ask(path)
                self.assertEqual(status, 200, f"{said[:300]!r}\n{self.said()}")

    def test_it_asks_devices(self):
        """Nothing listens at this address, and it says so in words."""
        status, said = self.ask("/api/gear", {"was": "", "name": "sw", "address": "127.0.0.1:1", "community": "public"})
        self.assertEqual(status, 400, said[:300])
        self.assertIn("SNMP가 꺼져 있습니다", json.loads(said)["detail"])


if __name__ == "__main__":
    unittest.main()
