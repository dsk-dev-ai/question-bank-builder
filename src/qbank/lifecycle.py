from __future__ import annotations

import threading
import time
import weakref
from pathlib import Path

RUN_STATUSES = ("running", "completed", "failed", "cancelled")
TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")


class RunCancelled(RuntimeError):
    def __init__(
        self,
        message: str = "Run cancelled.",
        *,
        run_id: int | None = None,
        db_path: str | Path | None = None,
    ) -> None:
        super().__init__(message)
        self.run_id = run_id
        self.db_path = str(db_path) if db_path is not None else None


class ResumeValidationError(RuntimeError):
    pass


class IncompleteRunError(RuntimeError):
    def __init__(self, run_id: int, status: str, detail: str = "") -> None:
        message = (
            f"Run {run_id} is '{status}' and cannot be exported as a completed run."
        )
        if detail:
            message += f" {detail}"
        message += (
            " Resume the run to completion, or explicitly allow a partial export "
            "with its warning manifest."
        )
        super().__init__(message)
        self.run_id = run_id
        self.status = status


class CancellationToken:
    def __init__(self, parent: CancellationToken | None = None) -> None:
        self._condition = threading.Condition()
        self._cancelled = False
        self._parent = parent
        self._reason: str | None = None
        self._children: weakref.WeakSet[CancellationToken] = weakref.WeakSet()
        if parent is not None:
            parent._register_child(self)

    def _register_child(self, child: CancellationToken) -> None:
        with self._condition:
            if not self._cancelled:
                self._children.add(child)
                return
            reason = self._reason
        child.cancel(reason or "Run cancelled.")

    @property
    def reason(self) -> str | None:
        if self._cancelled:
            return self._reason
        if self._parent is not None:
            return self._parent.reason
        return None

    def is_cancelled(self) -> bool:
        return self._cancelled or (
            self._parent is not None and self._parent.is_cancelled()
        )

    def cancel(self, reason: str = "Cancelled by user.") -> None:
        with self._condition:
            if self._cancelled:
                return
            self._cancelled = True
            self._reason = reason
            children = list(self._children)
            self._condition.notify_all()
        for child in children:
            child.cancel(reason)

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled():
            raise RunCancelled(self.reason or "Run cancelled.")

    def wait(self, timeout: float | None = None) -> bool:
        with self._condition:
            if self._cancelled:
                return True
            if timeout is None:
                while not self._cancelled:
                    self._condition.wait()
                return True
            deadline = time.monotonic() + max(0.0, timeout)
            while not self._cancelled:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True
