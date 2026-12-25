import asyncio
import contextlib
import re
import shutil
import ssl
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
import uvicorn
from fastapi import HTTPException, Request, WebSocket
from websockets.asyncio.client import connect

from backend import jupyter
from backend.accounts import Account


ALICE = Account("alice", 2001, 2001, (2001,), "/home/alice", "/bin/bash")
TOKEN = "ab" * 24


def certificate() -> str:
    with tempfile.TemporaryDirectory() as folder:
        cert = Path(folder) / "cert.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=d-aquila-jupyter",
             "-keyout", str(Path(folder) / "key.pem"), "-out", str(cert)],
            check=True, capture_output=True,
        )
        return cert.read_text()


class ScriptTests(unittest.TestCase):
    def test_values_are_filled_in(self):
        script = jupyter.job_script("module load python\r\nconda activate lab", True)
        self.assertTrue(script.startswith("#!/bin/bash -l\n"))
        self.assertIn("module load python\nconda activate lab\n", script)
        self.assertIn('[ "yes" = yes ]', script)
        self.assertNotIn("\r", script)
        self.assertIsNone(re.search(r"@[A-Z]+@", script))

    def test_text_in_the_setup_is_not_filled_in(self):
        self.assertIn("echo @INSTALL@", jupyter.job_script("echo @INSTALL@", False))

    def test_site_commands_come_first(self):
        with mock.patch.object(jupyter, "SITE_SETUP", "module load site"):
            self.assertIn("module load site\nmodule load mine", jupyter.job_script("module load mine", False))

    def test_token_never_appears_on_a_command_line(self):
        script = jupyter.job_script("", False)
        self.assertNotIn("--ServerApp.token", script)
        self.assertNotIn("--IdentityProvider.token", script)

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_bash_accepts_the_script(self):
        subprocess.run(["bash", "-n"], input=jupyter.job_script("", True).encode(), check=True)

    def test_bad_port_ranges_are_refused(self):
        for value in ("20000", "30000-20000", "80-90", "60000-70000", "a-b"):
            with mock.patch.object(jupyter, "PORTS", value), self.assertRaises(HTTPException):
                jupyter.job_script("", False)


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class TargetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.secret = f"20123\n{TOKEN}\n{certificate()}"

    def look_up(self, job, secret=None, error=None):
        read = mock.Mock(return_value={"content": self.secret if secret is None else secret}, side_effect=error)
        with mock.patch.object(jupyter.slurm_jobs, "controller_jobs", return_value=[job] if job else []), \
                mock.patch.object(jupyter.slurm_jobs, "file_operation", read), \
                mock.patch.object(jupyter, "_node_address", return_value="192.0.2.7"):
            self.read = read
            return jupyter._look_up(ALICE, "42", None)

    def state(self, *args, **kwargs):
        with self.assertRaises(jupyter.NotReady) as caught:
            self.look_up(*args, **kwargs)
        return caught.exception.state

    def test_running_session(self):
        target = self.look_up({"user": "alice", "status": "running", "nodelist": "node1"})
        self.assertEqual((target.netloc, target.token), ("192.0.2.7:20123", TOKEN))
        self.assertEqual(target.tls.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(self.read.call_args.args[:3], (ALICE, "read", "/home/alice/.d-aquila/jupyter/42/connection"))

    def test_job_of_someone_else_is_never_read(self):
        self.assertEqual(self.state({"user": "bob", "status": "running", "nodelist": "node1"}), "ended")
        self.read.assert_not_called()

    def test_states(self):
        self.assertEqual(self.state(None), "ended")
        self.assertEqual(self.state({"user": "alice", "status": "pending", "nodelist": ""}), "waiting")
        self.assertEqual(self.state({"user": "alice", "status": "completed", "nodelist": "node1"}), "ended")
        missing = HTTPException(status_code=404)
        self.assertEqual(self.state({"user": "alice", "status": "running", "nodelist": "node1"}, error=missing), "starting")

    def test_altered_connection_files_are_refused(self):
        running = {"user": "alice", "status": "running", "nodelist": "node1"}
        cert = self.secret.split("\n", 2)[2]
        for secret in ("", "22\n" + TOKEN + "\n" + cert, f"20123\nshort\n{cert}", f"20123\n{TOKEN}\nnot a certificate"):
            self.assertEqual(self.state(running, secret=secret), "unreachable", secret[:20])

    def test_job_numbers_that_are_not_numbers(self):
        for job_id in ("", "0", "../1", "1_2", "1 2", "٣", "1٣"):
            with self.assertRaises(jupyter.NotReady):
                asyncio.run(jupyter.find_target(ALICE, job_id))


class SessionTests(unittest.TestCase):
    """A session is looked up again after a failed connection and forgotten after a day."""

    def setUp(self):
        self.addCleanup(jupyter._slots.clear)
        jupyter._slots.clear()
        self.now = 1_000_000.0
        clock = mock.patch.object(jupyter.time, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.clients = []

        def look_up(account, job_id, known):
            if known:
                return known
            target = jupyter.Target("192.0.2.7", 20123, TOKEN, mock.Mock(), "secret")
            target.client = mock.Mock(aclose=mock.AsyncMock())
            self.clients.append(target.client)
            return target

        looked = mock.patch.object(jupyter, "_look_up", side_effect=look_up)
        self.looked = looked.start()
        self.addCleanup(looked.stop)

    def find(self, job_id="42"):
        return asyncio.run(jupyter.find_target(ALICE, job_id))

    def test_connection_survives_a_failure(self):
        target = self.find()
        target.checked_at = 0.0
        self.assertIs(self.find(), target)
        self.assertEqual(self.looked.call_count, 2)
        self.clients[0].aclose.assert_not_called()

    def test_answer_is_kept_for_a_moment(self):
        self.find()
        self.find()
        self.assertEqual(self.looked.call_count, 1)
        self.now += jupyter.CACHE_SECONDS + 1
        self.find()
        self.assertEqual(self.looked.call_count, 2)

    def test_old_sessions_are_closed(self):
        self.find()
        self.now += jupyter.FORGET_SECONDS + 1
        self.find("43")
        self.clients[0].aclose.assert_awaited_once()
        self.assertEqual(list(jupyter._slots), [("alice", "43")])


class ExplainTests(unittest.TestCase):
    def test_causes(self):
        def wrapped(cause):
            error = RuntimeError("All connection attempts failed")
            error.__cause__ = cause
            return jupyter._explain(error).state

        self.assertEqual(wrapped(ConnectionRefusedError()), "starting")
        self.assertEqual(wrapped(OSError("No route to host")), "unreachable")
        self.assertEqual(wrapped(ssl.SSLCertVerificationError("bad")), "unreachable")
        self.assertEqual(wrapped(ExceptionGroup("tries", [ConnectionRefusedError()])), "starting")


class NodeAddresses(unittest.TestCase):
    def test_ipv4_is_asked_for(self):
        answer = mock.Mock(stdout=b"192.0.2.9 STREAM node1\n192.0.2.9 DGRAM\n")
        with mock.patch.object(jupyter.slurm_jobs, "run_slurm", return_value="NodeName=node1 NodeAddr=node1-ib\n"), \
                mock.patch.object(jupyter.accounts, "on_server", return_value=answer) as lookup:
            self.assertEqual(jupyter._node_address("node1"), "192.0.2.9")
        self.assertEqual(lookup.call_args.args[0], ["getent", "ahostsv4", "--", "node1-ib"])


class LiveConnection(unittest.IsolatedAsyncioTestCase):
    """Kernels and terminals talk over a connection that stays open. Tried with the real web server, which has rules of its own."""

    async def asyncSetUp(self):
        target = jupyter.Target("192.0.2.7", 20123, TOKEN, None, "secret")

        async def app(scope, receive, send):
            await jupyter.pass_websocket(WebSocket(scope, receive, send), target, lambda: True)

        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_config=None))
        self.running = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.01)
        self.address = "ws://127.0.0.1:%d/" % self.server.servers[0].sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        self.server.should_exit = True
        await self.running

    @contextlib.asynccontextmanager
    async def page(self, kernel_needs=0.0, **options):
        """A page that is connected to a kernel, which comes up after a while and then talks without a pause."""
        async def talk(_):
            while True:
                yield "x" * 10_000
                await asyncio.sleep(0)

        async def kernel(*_, **__):
            await asyncio.sleep(kernel_needs)
            self.kernel = mock.MagicMock(subprotocol=None, close=mock.AsyncMock(), send=mock.AsyncMock(), __aiter__=talk)
            return self.kernel

        with mock.patch("websockets.asyncio.client.connect", kernel):
            async with connect(self.address, **options) as page:
                yield page

    async def test_a_kernel_may_need_longer_than_a_web_server_likes_to_wait(self):
        """An older uvicorn dropped a browser that was not let in within 10 seconds. Only a real wait shows that no limit came back."""
        async with self.page(kernel_needs=10.5, open_timeout=20) as page:
            self.assertEqual(len(await page.recv()), 10_000)

    async def test_a_page_closed_while_the_kernel_comes_up_is_no_error(self):
        with self.assertNoLogs("uvicorn.error", level="ERROR"):
            with self.assertRaises(TimeoutError):
                async with self.page(kernel_needs=0.4, open_timeout=0.1):
                    pass
            await asyncio.sleep(0.6)
        self.kernel.close.assert_awaited_once()  # Nobody else would ever hang up on it.

    async def test_a_page_closed_while_the_kernel_talks_is_no_error(self):
        with self.assertNoLogs("uvicorn.error", level="ERROR"):
            for _ in range(5):
                async with self.page() as page:
                    await page.recv()
                    page.transport.abort()
                await asyncio.sleep(0.05)


class LeftPage(unittest.IsolatedAsyncioTestCase):
    """A page that is closed while it still comes from the notebook server. The connection behind it must be free for the next one: there are only so many."""

    class Plain(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            request.url = request.url.copy_with(scheme="http")
            return await super().handle_async_request(request)

    async def test_the_connection_is_given_back(self):
        async def endless(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": [(b"set-cookie", b"a=b"), (b"x-kept", b"yes")]})
            for _ in range(5000):
                await send({"type": "http.response.body", "body": b"x" * 10_000, "more_body": True})

        async def stop():
            notebook.should_exit = True
            await running

        notebook = uvicorn.Server(uvicorn.Config(endless, host="127.0.0.1", port=0, lifespan="off", log_config=None))
        running = asyncio.create_task(notebook.serve())
        self.addAsyncCleanup(stop)
        while not notebook.started:
            await asyncio.sleep(0.01)
        transport, port = self.Plain(trust_env=False), notebook.servers[0].sockets[0].getsockname()[1]
        async with httpx.AsyncClient(transport=transport) as client:
            for parts in (0, 1, 3):  # How much of it had come when nobody was there any more.
                with self.subTest(parts=parts):
                    await self.leave(jupyter.Target("127.0.0.1", port, TOKEN, None, "secret", client=client), parts)
                    self.assertEqual(transport._pool.connections, [])

    async def leave(self, target, parts: int) -> None:
        gone, seen = asyncio.Event(), []

        async def receive():
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            seen.append(message)
            if len(seen) > parts:
                gone.set()
                await asyncio.sleep(5)

        scope = {"type": "http", "asgi": {"spec_version": "2.3"}, "method": "GET", "path": "/jupyter/7/lab", "query_string": b"", "headers": []}
        answer = await jupyter.pass_request(Request(scope, receive), target)
        self.assertEqual(answer.raw_headers, [(b"x-kept", b"yes")])
        await asyncio.wait_for(answer(scope, receive, send), 4)
        self.assertEqual(len(seen), parts + 1)


if __name__ == "__main__":
    unittest.main()
