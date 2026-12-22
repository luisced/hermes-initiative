"""Private files, opened without following links."""
from contextlib import contextmanager
import os
import stat


@contextmanager
def private_dir(folder):
    """Resolve a private existing directory one component at a time."""
    if not folder.is_absolute() or '..' in folder.parts:
        raise PermissionError('path')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        for part in folder.parts[1:]:
            nxt = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise PermissionError('not_private')
        yield fd
    finally:
        os.close(fd)


def _regular(st):
    if not (stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
            and stat.S_IMODE(st.st_mode) == 0o600):
        raise PermissionError('unsafe_file')
