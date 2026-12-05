"""Owner-thread revalidation for the existing Core task broker (#8658)."""
from threading import Event, get_ident, local


class DossierTaskGuard:
    def __init__(self, idle_add, *, timeout=1.0):
        self._idle_add = idle_add
        self._timeout = timeout
        self._owner = get_ident()
        self._cancelled = Event()
        self._worker = local()

    def cancel(self):
        self._cancelled.set()

    def run(self, control, work):
        self._worker.control = control
        try:
            return work()
        finally:
            del self._worker.control

    def check(self, owner_check):
        if self._cancelled.is_set():
            return False
        control = getattr(self._worker, "control", None)
        if control is not None and control.cancelled():
            return False
        if get_ident() == self._owner:
            return owner_check() is True
        if control is None:
            return False
        done = Event()
        result = [False]

        def deliver():
            try:
                if (not done.is_set() and not self._cancelled.is_set()
                        and not control.cancelled() and get_ident() == self._owner):
                    result[0] = owner_check() is True
            except Exception:
                result[0] = False
            finally:
                done.set()
            return False

        try:
            self._idle_add(deliver)
            if not done.wait(self._timeout):
                done.set()
                return False
        except Exception:
            return False
        return result[0] and not self._cancelled.is_set() and not control.cancelled()
