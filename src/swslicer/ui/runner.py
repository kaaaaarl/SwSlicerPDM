"""Background jobs: one persistent daemon thread per runner, results via queued signals.

The GUI never blocks: a job is a plain callable that runs in the runner's thread (COM is
initialised once for that thread, so SolidWorks / PDM / Outlook objects created there stay
usable for later jobs of the same runner). ``finished`` / ``failed`` and the per-job callbacks
fire on the GUI thread after the runner is idle again, so a callback may start the next job.

Connect the signals only to methods of QObjects that live in the GUI thread (bound methods),
never to free lambdas - only then does Qt queue the call into the GUI thread.
"""

from __future__ import annotations

import logging
import queue
import threading
import traceback
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal

from swslicer.core.com import com_apartment
from swslicer.core.model import Cancelled

log = logging.getLogger("swslicer.ui.runner")

CANCELLED = "abgebrochen"


class JobRunner(QObject):
    log = Signal(str)
    progress = Signal(int, int, str)
    item = Signal(str, object)            # streamed partial results: (kind, payload)
    finished = Signal(str, object)        # job name, result
    failed = Signal(str, str)             # job name, German message ("abgebrochen" when cancelled)
    busy_changed = Signal(bool)
    _done = Signal(str, bool, object, int)   # worker -> GUI thread

    def __init__(self, name: str = "worker", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self.cancel = threading.Event()
        self.current = ""
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._busy = False
        self._seq = 0
        self._pending = 0
        self._callbacks: dict[int, tuple[Callable | None, Callable | None]] = {}
        self._idle = threading.Event()
        self._idle.set()
        self._done.connect(self._on_done, Qt.ConnectionType.QueuedConnection)

    @property
    def busy(self) -> bool:
        return self._busy

    def start(self, name: str, fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
              on_fail: Callable[[str], None] | None = None, queue_if_busy: bool = False) -> bool:
        """Run ``fn`` in the worker thread. When a job is running: queue it behind (``queue_if_busy``)
        or refuse (return False, nothing started). ``on_done(result)`` / ``on_fail(message)`` run
        on the GUI thread."""
        if self._busy and not queue_if_busy:
            return False
        was_busy = self._busy
        self._busy = True
        self._pending += 1
        self.current = self.current or name
        self._idle.clear()
        self._seq += 1
        self._callbacks[self._seq] = (on_done, on_fail)
        if not was_busy:
            self.busy_changed.emit(True)
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name=f"swslicer:{self.name}", daemon=True)
            self._thread.start()
        self._queue.put((self._seq, name, fn))
        return True

    def _loop(self) -> None:
        with com_apartment():
            while True:
                job = self._queue.get()
                if job is None:
                    break
                if job[0] == "final":           # shutdown: run silently, then end the thread
                    try:
                        job[1]()
                    except Exception:
                        log.debug("final job failed", exc_info=True)
                    break
                seq, name, fn = job
                self.cancel.clear()             # Abbrechen applies to the job that runs now
                self._running = name
                try:
                    res = fn()
                except Cancelled:
                    self._done.emit(name, False, CANCELLED, seq)
                except Exception as exc:  # reported, never raised into Qt
                    log.debug("job %s failed", name, exc_info=True)
                    self.log.emit(f"FEHLER {name}: " + traceback.format_exc().strip().splitlines()[-1])
                    self._done.emit(name, False, str(exc) or exc.__class__.__name__, seq)
                else:
                    self._done.emit(name, True, res, seq)
                finally:
                    if self._queue.empty():
                        self._idle.set()

    def _on_done(self, name: str, ok: bool, payload: Any, seq: int) -> None:
        self._pending = max(0, self._pending - 1)
        self._busy = self._pending > 0
        self.current = ""
        on_done, on_fail = self._callbacks.pop(seq, (None, None))
        if not self._busy:
            self.busy_changed.emit(False)
        if ok:
            self.finished.emit(name, payload)
            if on_done is not None:
                on_done(payload)
        else:
            self.failed.emit(name, str(payload))
            if on_fail is not None:
                on_fail(str(payload))

    def check_cancel(self) -> None:
        """Raise :class:`Cancelled` inside a job when Abbrechen was pressed."""
        if self.cancel.is_set():
            raise Cancelled()

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Block until the worker finished its current job (tests / shutdown only)."""
        return self._idle.wait(timeout)

    def shutdown(self, timeout: float = 3.0, final: Callable[[], Any] | None = None) -> None:
        """Cancel the running job and end the thread; ``final`` runs in the worker thread first
        (e.g. to release COM objects that belong to it)."""
        self.cancel.set()
        if self._thread is not None and self._thread.is_alive():
            self._queue.put(("final", final) if final is not None else None)
            self._thread.join(timeout)


__all__ = ["CANCELLED", "JobRunner"]
