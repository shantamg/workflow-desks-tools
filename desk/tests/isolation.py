'isolation'
import contextlib
import os
import pwd
import sys
import tempfile
from pathlib import Path
from unittest import mock

CHECKOUT = str(Path(__file__).resolve().parents[2])
HOMES = {Path.home()}
try:
    HOMES.add(Path(pwd.getpwuid(os.getuid()).pw_dir))
except KeyError:
    pass
LIVE = {str(path) for home in HOMES for name in (".local/state", ".config", "desks")
        for path in (home / name, (home / name).resolve())}
for name in ("XDG_STATE_HOME", "XDG_CONFIG_HOME", "DESK_ROOT"):
    if os.environ.get(name):
        LIVE.add(str(Path(os.environ[name]).resolve()))


_active = []
_STAT = os.stat
_MUTATIONS = {
    "os.mkdir": ((0, 2),), "os.remove": ((0, 1),), "os.rmdir": ((0, 1),),
    "os.rename": ((0, 2), (1, 3)), "os.link": ((0, 2), (1, 3)),
    "os.symlink": ((1, 2),), "os.chmod": ((0, 2),), "os.chown": ((0, 3),),
    "os.utime": ((0, 3),), "os.truncate": ((0, None),),
}


def fd_path(fd):
    if sys.platform == "darwin":
        import fcntl
        return os.fsdecode(fcntl.fcntl(fd, 50, bytes(1024)).split(b"\0", 1)[0])
    return os.readlink(f"/proc/self/fd/{fd}")


def inside(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def check(path, write=False, dir_fd=None):
    if not _active or path is None or isinstance(path, int):
        return
    path = os.fsdecode(path)
    if dir_fd not in (None, -1) and not os.path.isabs(path):
        path = os.path.join(fd_path(dir_fd), path)
    for normalize in (os.path.abspath, os.path.realpath):
        candidate = normalize(path)
        if not write and inside(candidate, CHECKOUT):
            continue
        if any(inside(candidate, root) for root in LIVE):
            message = f"desk tests attempted to {'write' if write else 'read'} live path {candidate}"
            _active[-1].append(message)
            raise AssertionError(message)


def audit(event, args):
    if not _active:
        return
    if event == "open":
        check(args[0], bool(args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)))
    elif event in ("os.listdir", "os.scandir", "os.chdir"):
        check(args[0])
    elif event in _MUTATIONS:
        for index, fd_index in _MUTATIONS[event]:
            check(args[index], True, None if fd_index is None else args[fd_index])


sys.addaudithook(audit)


def guarded_stat(path, *, dir_fd=None, follow_symlinks=True):
    check(path, dir_fd=dir_fd)
    return _STAT(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)


@contextlib.contextmanager
def guard():
    violations = []
    _active.append(violations)
    try:
        with mock.patch.object(os, "stat", guarded_stat):
            yield violations
    finally:
        _active.pop()


@contextlib.contextmanager
def temporary_home():


    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        home.mkdir()
        with mock.patch.dict(os.environ, {
            "HOME": str(home),

            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_STATE_HOME": str(root / "xdg-state"),
            "XDG_DATA_HOME": str(root / "xdg-data"),
            "XDG_CACHE_HOME": str(root / "xdg-cache"),
            "DESK_ROOT": str(root / "desks"),
        }):
            os.environ.pop("DESK_VERIFIER_APP_DIR", None)
            yield root
