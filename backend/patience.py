"""Questions over the web to a program that may be slow, or may hang. That is Prometheus.

One that hangs takes every question and answers none. If everybody waited for it as long as for one that works, all the
threads that draw the pages would soon stand there, and D-aquila would be gone for those as well who only want to sign in.
So when a question got no answer in its time and nobody else heard anything either, the next ones are told so at once,
and one small question is asked again and again until there is an answer.

One that is only slow is not cut off: as long as it answers anything, each question has its full time.
"""

from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request


class NoAnswer(OSError):
    """What was asked got no answer. The text says why."""


class Question:
    """One question on its way. Whoever wants to know the same in the meantime waits for the same answer."""

    def __init__(self) -> None:
        self.began = time.monotonic()
        self.done = threading.Event()
        self.body = b""
        self.error: Exception | None = None
        self.speaks = False  # The answer has begun. A long one may take its time.
        self.missed = False


class Asker:
    SMALL = "/api/v1/query?query=count(up)"
    QUICK = 1.0  # A "no" that comes so fast holds up nobody.
    PAUSE = 5.0  # Between two small questions to one that hangs.
    LONG_PAUSE = 15.0  # The same for one that answers the small question and no other.

    def __init__(self, base: str, limit: float) -> None:
        self.base, self.limit = base, limit
        self.silent = ""  # Why nobody is asked right now, "" while questions go out.
        self._lock = threading.Lock()
        self._open: dict[str, Question] = {}
        self._heard = self._heard_small = float("-inf")  # When there was an answer to a question, and to the small one.
        self._unheard: float | None = None  # When the first question began that got no answer, if there was none since.
        self._pause = self.PAUSE
        self._testing = self._trying = False

    def ask(self, path: str) -> bytes:
        """The answer. Raises HTTPError when it is an error, and another OSError when there is none."""
        with self._lock:
            if self.silent:
                self._keep_trying()
                raise NoAnswer(self.silent)
            question = self._open.get(path)
            if question is None:
                question = Question()
                try:
                    threading.Thread(target=self._work, args=(path, question), name="question", daemon=True).start()
                except RuntimeError as exc:  # The server has no process left for the moment. The next one who wants to know asks again.
                    raise NoAnswer(str(exc)) from exc
                self._open[path] = question
        if not question.done.wait(question.began + self.limit / 2 - time.monotonic()) and self._heard < question.began:
            self._test()
        question.done.wait(question.began + self.limit - time.monotonic())
        if question.speaks:
            question.done.wait(question.began + 3 * self.limit - time.monotonic())
        if not question.done.is_set():
            self._miss(question, "timed out")
            raise NoAnswer("timed out")
        if question.error:
            raise question.error
        return question.body

    def _work(self, path: str, question: Question) -> None:
        body, error = b"", None
        try:
            with urllib.request.urlopen(f"{self.base}{path}", timeout=self.limit) as answer:
                question.speaks = True
                self._hear()
                body = answer.read()
            self._hear()
        except urllib.error.HTTPError as exc:
            exc.close()
            self._hear()
            error = exc
        except Exception as exc:  # noqa: BLE001 - whatever it is, whoever asked has to hear of it.
            error = exc
            if time.monotonic() - question.began < self.QUICK:
                self._hear()  # Nobody is there, and that is known at once.
            else:
                reason = getattr(exc, "reason", exc)
                self._miss(question, "timed out" if isinstance(reason, TimeoutError) else str(reason))
        with self._lock:
            if self._open.get(path) is question:
                del self._open[path]
            if not question.done.is_set():
                question.body, question.error = body, error
                question.done.set()

    def _hear(self) -> None:
        with self._lock:
            self._heard, self._unheard, self.silent = time.monotonic(), None, ""

    def _miss(self, question: Question, why: str) -> None:
        """This one got no answer. Is it the question, or does nobody answer at all?"""
        with self._lock:
            now = time.monotonic()
            if question.missed or self._heard >= question.began:
                return
            question.missed = True
            self._unheard = min(question.began, self._unheard or question.began)
            small = self._heard_small >= question.began
            # It may be busy with this one question. After three rounds without a single answer it is not.
            if why == "timed out" and small and now - self._unheard < 2.5 * self.limit:
                return
            self.silent, self._pause = why, self.LONG_PAUSE if small else self.PAUSE
            for other in self._open.values():  # They would only wait for the same.
                other.error, other.missed = NoAnswer(why), True
                other.done.set()
            self._open.clear()
            self._keep_trying()

    def _keep_trying(self) -> None:
        """Somebody has to find out when it answers again. A server without a process left refuses that thread, so everybody who asks sees to it."""
        if not self._trying:
            try:
                threading.Thread(target=self._try_again, name="question-again", daemon=True).start()
                self._trying = True
            except RuntimeError:
                pass

    def _small(self) -> bool:
        """Whether anybody answers the small question, whatever he says."""
        began = time.monotonic()
        try:
            urllib.request.urlopen(f"{self.base}{self.SMALL}", timeout=self.limit).close()
        except urllib.error.HTTPError as exc:
            exc.close()
        except Exception:  # noqa: BLE001
            return time.monotonic() - began < self.QUICK
        return True

    def _test(self) -> None:
        def look() -> None:
            if self._small():
                self._heard_small = time.monotonic()
            self._testing = False

        with self._lock:
            if self._testing or self.silent:
                return
            self._testing = True
        try:
            threading.Thread(target=look, name="question-small", daemon=True).start()
        except RuntimeError:
            self._testing = False

    def _try_again(self) -> None:
        while True:
            time.sleep(self._pause)
            answers = bool(self.silent) and self._small()
            with self._lock:
                if answers:
                    self.silent, self._unheard, self._heard_small = "", None, time.monotonic()
                if not self.silent:
                    self._trying = False
                    return
