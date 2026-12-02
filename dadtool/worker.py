"""Shared lazy persistent JSONL subprocess worker session manager.

Keeps isolated worker subprocesses (``lrcgen_worker.py``, ``sync_probe_worker.py``,
``beat_this_worker.py``) warm across batch runs via ``--serve`` stdin/stdout JSONL
while preserving exact per-job timeouts, stderr isolation, and auto-respawn on
crashes or timeouts.
"""
from __future__ import annotations

import collections
import contextlib
import contextvars
import json
import queue
import subprocess
import sys
import threading
import time
from typing import Callable


class JsonlWorkerSession:
    """Lazy, thread-safe, auto-respawning JSONL worker subprocess client."""

    def __init__(self, *, name: str = "worker", default_timeout: int = 900) -> None:
        self.name = name
        self.default_timeout = default_timeout
        self._cmd: list[str] | None = None
        self._proc: subprocess.Popen | None = None
        self._stdout_q: queue.Queue[str | None] | None = None
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=60)
        self._err_thread: threading.Thread | None = None
        self._out_thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _tail_text(self) -> str:
        return "\n".join(self._stderr_tail)[-400:]

    def _kill_and_reset(self) -> None:
        proc = self._proc
        self._proc = None
        self._cmd = None
        self._stdout_q = None
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=3.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        for t in (self._out_thread, self._err_thread):
            if t is not None and t.is_alive():
                t.join(timeout=1.0)
        if proc is not None:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        self._out_thread = None
        self._err_thread = None

    def _spawn(self, cmd: list[str]) -> None:
        self.close()
        self._stderr_tail.clear()
        creationflags = (
            getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
            if sys.platform == "win32"
            else 0
        )
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
        stdout_q: queue.Queue[str | None] = queue.Queue()

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            try:
                while True:
                    line = proc.stderr.readline()
                    if not line:
                        break
                    self._stderr_tail.append(line.rstrip())
            except OSError:
                pass

        def _drain_stdout() -> None:
            assert proc.stdout is not None
            try:
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    stdout_q.put(line)
            except OSError:
                pass
            finally:
                stdout_q.put(None)

        err_t = threading.Thread(target=_drain_stderr, daemon=True)
        out_t = threading.Thread(target=_drain_stdout, daemon=True)
        err_t.start()
        out_t.start()

        self._proc = proc
        self._cmd = list(cmd)
        self._stdout_q = stdout_q
        self._err_thread = err_t
        self._out_thread = out_t

    def request(self, cmd: list[str], payload: dict, *, timeout: int | None = None) -> dict:
        """Send one JSON request line and return the parsed JSON response object."""
        eff_timeout = self.default_timeout if timeout is None else timeout
        line = json.dumps(payload, ensure_ascii=False) + "\n"

        with self._lock:
            if self._proc is None or self._proc.poll() is not None or self._cmd != cmd:
                self._spawn(cmd)

            try:
                assert self._proc is not None and self._proc.stdin is not None
                self._proc.stdin.write(line)
                self._proc.stdin.flush()
            except (BrokenPipeError, OSError):
                # Auto-respawn once if worker died before accepting the request.
                self._spawn(cmd)
                assert self._proc is not None and self._proc.stdin is not None
                self._proc.stdin.write(line)
                self._proc.stdin.flush()

            deadline = time.monotonic() + eff_timeout
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    tail = self._tail_text()
                    self._kill_and_reset()
                    raise TimeoutError(f"{self.name} timed out after {eff_timeout}s: {tail}")
                try:
                    assert self._stdout_q is not None
                    raw = self._stdout_q.get(timeout=rem)
                except queue.Empty as ex:
                    tail = self._tail_text()
                    self._kill_and_reset()
                    raise TimeoutError(f"{self.name} timed out after {eff_timeout}s: {tail}") from ex

                if raw is None:
                    rc = self._proc.poll() if self._proc is not None else None
                    tail = self._tail_text()
                    self._kill_and_reset()
                    raise RuntimeError(f"{self.name} failed (rc={rc}): {tail}")

                s = raw.strip()
                if not s:
                    continue
                if not s.startswith("{"):
                    self._stderr_tail.append(f"[stdout] {s}")
                    continue
                try:
                    obj = json.loads(s)
                except json.JSONDecodeError as ex:
                    self._stderr_tail.append(f"[bad-json] {s[:200]}")
                    self._kill_and_reset()
                    raise RuntimeError(f"{self.name} returned invalid JSON: {ex}") from ex
                if not isinstance(obj, dict):
                    self._kill_and_reset()
                    raise RuntimeError(f"{self.name} returned non-dict JSON: {type(obj).__name__}")
                return obj

    def close(self) -> None:
        """Gracefully close stdin so ``--serve`` exits cleanly, killing if hung."""
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                pass
        self._kill_and_reset()


@contextlib.contextmanager
def active_session(
    var: contextvars.ContextVar[JsonlWorkerSession | None],
    *,
    name: str,
    default_timeout: int = 900,
    on_exit: Callable[[], None] | None = None,
):
    """Context manager reusing an outer session in the same context, or creating a lazy one."""
    existing = var.get()
    if existing is not None:
        yield existing
        return
    sess = JsonlWorkerSession(name=name, default_timeout=default_timeout)
    tok = var.set(sess)
    try:
        yield sess
    finally:
        var.reset(tok)
        try:
            if on_exit is not None:
                on_exit()
        finally:
            sess.close()
