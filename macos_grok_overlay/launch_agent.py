"""Load and unload the user LaunchAgent without the legacy launchctl verbs.

macOS 27 Golden Gate refuses to load a launchd plist that still has the
quarantine attribute. `launchctl load` / `unload` are the old interface;
`bootstrap` and `bootout` are the ones launchd accepts in the GUI domain.
"""

import ctypes
import os
import subprocess


QUARANTINE_ATTR = "com.apple.quarantine"
_LIBC = None


def _libc():
    # Python 3.15's os module no longer exposes removexattr. The attribute
    # still has to be removed or macOS 27 launchd ignores the plist.
    global _LIBC
    if _LIBC is None:
        library = ctypes.CDLL(None, use_errno=True)
        library.removexattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
        library.removexattr.restype = ctypes.c_int
        _LIBC = library
    return _LIBC


def clear_quarantine(path):
    """Drop the quarantine attribute. A missing attribute is not an error."""
    remover = getattr(os, "removexattr", None)
    if remover is not None:
        try:
            remover(path, QUARANTINE_ATTR)
        except OSError:
            return False
        return True
    result = _libc().removexattr(
        os.fsencode(path),
        QUARANTINE_ATTR.encode("ascii"),
        0,
    )
    return result == 0


def gui_domain(uid=None):
    if uid is None:
        uid = os.getuid()
    return f"gui/{uid}"


def _launchctl(args):
    return subprocess.run(
        ["launchctl", *args],
        capture_output=True,
        text=True,
    )


def _detail(result):
    return (result.stderr or result.stdout or "").strip()


def load_launch_agent(plist_path, runner=None, uid=None):
    """Bootstrap a user agent. Fall back to `load` only when bootstrap fails."""
    runner = runner or _launchctl
    clear_quarantine(plist_path)
    domain = gui_domain(uid)
    path = os.fspath(plist_path)
    # Replace a previous registration. bootout fails when nothing is loaded.
    runner(["bootout", domain, path])
    bootstrapped = runner(["bootstrap", domain, path])
    if bootstrapped.returncode == 0:
        return True, ""
    legacy = runner(["load", path])
    if legacy.returncode == 0:
        return True, ""
    detail = _detail(bootstrapped) or _detail(legacy)
    return False, detail


def unload_launch_agent(plist_path, runner=None, uid=None):
    """Boot the agent out. Fall back to `unload` for a legacy registration."""
    runner = runner or _launchctl
    domain = gui_domain(uid)
    path = os.fspath(plist_path)
    bootout = runner(["bootout", domain, path])
    if bootout.returncode == 0:
        return True
    legacy = runner(["unload", path])
    return legacy.returncode == 0
