"""One lock for every writer of the journal."""
from contextlib import contextmanager
import os, stat, time


def _marker(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
        raise PermissionError('worker marker')
    # The containing owner-only directory protects legacy enabled markers.
    return st.st_dev, st.st_ino, st.st_ctime_ns, path.read_bytes()


@contextmanager
def worker_lock(root, wait, current, *, allow_stopped=False):
    """Bound contention without renewing the consent or clock of a waiting worker.

    Call valid before reading a source or dispatching. A revoked worker can
    still journal a pause, but must never post. Rollback may run while paused.
    """
    import fcntl
    def epoch():
        return _marker(root/'enabled'), _marker(root/'daily-start')

    limit = time.monotonic()+wait
    before = epoch()
    path = root/'lock'
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as lock:
        held = os.fstat(lock.fileno())
        if (not stat.S_ISREG(held.st_mode) or held.st_uid != os.getuid() or
                held.st_nlink != 1 or stat.S_IMODE(held.st_mode) != 0o600):
            raise PermissionError('worker lock')

        def valid():
            try:
                return (not lock.closed and os.path.samestat(held, path.lstat()) and
                        (allow_stopped or not os.path.lexists(root/'stop')) and
                        epoch() == before and current())
            except OSError:
                return False

        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = limit - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(.1, remaining))
        yield valid
