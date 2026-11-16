import ctypes
import os
import tempfile
import unittest

from macos_grok_overlay.launch_agent import (
    QUARANTINE_ATTR,
    clear_quarantine,
    load_launch_agent,
    unload_launch_agent,
)


def _libc():
    library = ctypes.CDLL(None, use_errno=True)
    library.setxattr.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    library.setxattr.restype = ctypes.c_int
    library.getxattr.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    library.getxattr.restype = ctypes.c_ssize_t
    return library


def _set_quarantine(path):
    value = b"0083;00000000;Test;"
    result = _libc().setxattr(
        os.fsencode(path),
        QUARANTINE_ATTR.encode("ascii"),
        value,
        len(value),
        0,
        0,
    )
    if result != 0:
        raise OSError(ctypes.get_errno(), "setxattr failed")


def _has_quarantine(path):
    size = _libc().getxattr(
        os.fsencode(path),
        QUARANTINE_ATTR.encode("ascii"),
        None,
        0,
        0,
        0,
    )
    return size >= 0


class _Result:
    def __init__(self, returncode, stderr=""):
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = ""


class LaunchAgentTests(unittest.TestCase):
    def test_clear_quarantine_removes_the_attribute_macos_27_rejects(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "agent.plist")
            with open(path, "wb") as handle:
                handle.write(b"plist")
            _set_quarantine(path)
            self.assertTrue(_has_quarantine(path))
            self.assertTrue(clear_quarantine(path))
            self.assertFalse(_has_quarantine(path))
            self.assertFalse(clear_quarantine(path))

    def test_load_bootstraps_after_clearing_quarantine(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "agent.plist")
            with open(path, "wb") as handle:
                handle.write(b"plist")
            _set_quarantine(path)
            calls = []

            def runner(args):
                calls.append(list(args))
                if args[0] == "bootout":
                    return _Result(3, "not loaded")
                return _Result(0)

            ok, detail = load_launch_agent(path, runner=runner, uid=501)
            self.assertTrue(ok)
            self.assertEqual("", detail)
            self.assertFalse(_has_quarantine(path))
            self.assertEqual(
                [
                    ["bootout", "gui/501", path],
                    ["bootstrap", "gui/501", path],
                ],
                calls,
            )

    def test_load_falls_back_to_legacy_load(self):
        calls = []

        def runner(args):
            calls.append(args[0])
            if args[0] == "bootstrap":
                return _Result(5, "Bootstrap failed")
            return _Result(0)

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "agent.plist")
            with open(path, "wb") as handle:
                handle.write(b"plist")
            ok, detail = load_launch_agent(path, runner=runner, uid=501)
        self.assertTrue(ok)
        self.assertEqual("", detail)
        self.assertEqual(["bootout", "bootstrap", "load"], calls)

    def test_load_reports_both_failures(self):
        def runner(args):
            return _Result(1, f"{args[0]} failed")

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "agent.plist")
            with open(path, "wb") as handle:
                handle.write(b"plist")
            ok, detail = load_launch_agent(path, runner=runner, uid=501)
        self.assertFalse(ok)
        self.assertIn("bootstrap failed", detail)

    def test_unload_uses_bootout_then_legacy_unload(self):
        calls = []

        def runner(args):
            calls.append(args[0])
            if args[0] == "bootout":
                return _Result(5, "Bootstrap failed")
            return _Result(0)

        self.assertTrue(unload_launch_agent("/tmp/agent.plist", runner=runner, uid=501))
        self.assertEqual(["bootout", "unload"], calls)


if __name__ == "__main__":
    unittest.main()
