"""A lock between processes. The operating system gives it back when the holder ends, however that happens."""

import os
import time

POLL_SECONDS = 0.05


def acquire(path, seconds, give_up=lambda: False):
    """An open file holding the lock until it is closed or this process ends. None while another process has it."""
    handle = open(path, "a+b")
    deadline = time.monotonic() + seconds
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() >= deadline or give_up():
                handle.close()
                return None
            time.sleep(POLL_SECONDS)
