from __future__ import annotations

import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from backend import patience


class Slow(patience.Asker):
    PAUSE = 0.1
    LONG_PAUSE = 0.2
    QUICK = 0.1


class Asking(unittest.TestCase):
    """What a web server does with its questions is set for each test: how long the small one and the others take."""

    LIMIT = 0.6

    def setUp(self):
        self.small = self.others = 0.0
        self.asked, self.open = [], threading.Event()
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.asked.append(self.path)
                wait = test.small if self.path == patience.Asker.SMALL else test.others
                if wait is None:
                    test.open.wait(20)
                else:
                    time.sleep(wait)
                body = self.path.encode()
                try:
                    self.send_response(404 if self.path == "/no" else 200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.open.set)
        self.asker = Slow(f"http://127.0.0.1:{server.server_port}", self.LIMIT)

    def ask(self, path):
        """The answer or the error, and how long it took."""
        began = time.monotonic()
        try:
            answer = self.asker.ask(path)
        except OSError as exc:
            answer = exc
        return answer, time.monotonic() - began

    def until(self, true, seconds=5.0):
        end = time.monotonic() + seconds
        while not true() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(true())

    def test_one_that_hangs_is_waited_for_once(self):
        self.small = self.others = None
        answer, took = self.ask("/one")
        self.assertIsInstance(answer, patience.NoAnswer)
        self.assertLess(took, 3 * self.LIMIT)
        for _ in range(20):
            answer, took = self.ask("/two")
            self.assertIsInstance(answer, patience.NoAnswer)
            self.assertLess(took, 0.2)
        self.assertNotIn("/two", self.asked)

    def test_it_is_asked_again_when_it_is_back(self):
        self.small = self.others = None
        self.ask("/one")
        self.small = self.others = 0.0
        self.until(lambda: not self.asker.silent)
        self.assertEqual(self.ask("/two")[0], b"/two")

    def test_whoever_waits_is_let_go(self):
        self.small = self.others = None
        took = {}
        first = threading.Thread(target=lambda: self.ask("/one"))
        first.start()
        time.sleep(self.LIMIT * 0.7)
        later = threading.Thread(target=lambda: took.update(two=self.ask("/two")[1]))
        later.start()
        first.join(5), later.join(5)
        self.assertLess(took["two"], self.LIMIT)

    def test_a_slow_one_is_not_cut_off(self):
        self.small = self.others = self.LIMIT * 0.7
        for number in range(5):
            self.assertEqual(self.ask(f"/{number}")[0], f"/{number}".encode())
        self.assertEqual(self.asker.silent, "")

    def test_one_heavy_question_does_not_stop_the_others(self):
        self.others = None
        self.assertIsInstance(self.ask("/heavy")[0], patience.NoAnswer)
        self.assertEqual(self.asker.silent, "")
        self.others = 0.0
        self.assertEqual(self.ask("/light")[0], b"/light")

    def test_the_same_question_is_asked_once(self):
        self.others = 0.3
        found = []
        threads = [threading.Thread(target=lambda: found.append(self.ask("/same")[0])) for _ in range(8)]
        [thread.start() for thread in threads]
        [thread.join(5) for thread in threads]
        self.assertEqual((found, self.asked.count("/same")), ([b"/same"] * 8, 1))

    def without_threads(self, *names):
        """For a moment the server starts no thread with one of these names."""
        start = threading.Thread.start

        def refuse(thread):
            if thread.name in names:
                raise RuntimeError("can't start new thread")
            start(thread)

        return mock.patch.object(threading.Thread, "start", refuse)

    def test_a_server_without_a_process_left_is_no_end(self):
        """Prometheus was never asked again after such a moment, until somebody restarted D-aquila."""
        with self.without_threads("question"):
            self.assertIsInstance(self.ask("/one")[0], patience.NoAnswer)
        self.assertEqual(self.ask("/one")[0], b"/one")
        self.small = self.others = None
        with self.without_threads("question-again", "question-small"):
            self.assertIsInstance(self.ask("/two")[0], patience.NoAnswer)
            self.assertIsInstance(self.ask("/two")[0], patience.NoAnswer)
            self.assertTrue(self.asker.silent)
        self.small = self.others = 0.0
        self.assertIsInstance(self.ask("/two")[0], patience.NoAnswer)
        self.until(lambda: not self.asker.silent)
        self.assertEqual(self.ask("/two")[0], b"/two")
        self.others = self.LIMIT * 0.7  # And the small question goes out again, too.
        self.assertEqual(self.ask("/three")[0], b"/three")
        self.assertIn(patience.Asker.SMALL, self.asked)
        self.assertFalse(self.asker._testing)

    def test_a_quick_no_is_an_answer(self):
        self.assertEqual(self.ask("/no")[0].code, 404)
        away = Slow("http://127.0.0.1:1", self.LIMIT)
        for _ in range(3):
            with self.assertRaises(OSError) as caught:
                away.ask("/one")
            self.assertNotIsInstance(caught.exception, patience.NoAnswer)
        self.assertEqual((self.asker.silent, away.silent), ("", ""))


if __name__ == "__main__":
    unittest.main()
