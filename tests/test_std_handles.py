import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from lncrawl.services import logger as app_logger


class DeadStdHandlesTests(unittest.TestCase):
    """After FreeConsole a program the app starts must not inherit a dead handle.

    imageio-ffmpeg checked the bundled ffmpeg by running it with stdin
    inherited; with that handle gone Windows refused ("WinError 6"), and MKVs
    could not be added: "ffmpeg is not installed".
    """

    def test_each_dead_handle_is_pointed_at_the_null_device(self) -> None:
        kernel32 = MagicMock()
        windll = SimpleNamespace(kernel32=kernel32)
        handles = {}
        real_fstat = os.fstat

        def fstat(fd):
            if fd in (0, 2):  # stdin and stderr gone, stdout still fine
                raise OSError(9, "Bad file descriptor")
            return real_fstat(fd)

        def get_osfhandle(fd):
            handles[fd] = 1000 + fd
            return handles[fd]

        self.addCleanup(lambda: [f.close() for f in app_logger._null_handles])
        self.addCleanup(app_logger._null_handles.clear)
        with (
            patch.dict(sys.modules, {"msvcrt": SimpleNamespace(get_osfhandle=get_osfhandle)}),
            patch("ctypes.windll", windll, create=True),
            patch.object(app_logger.os, "fstat", fstat),
        ):
            app_logger._repair_std_handles()
        self.assertEqual([c.args[0] for c in kernel32.SetStdHandle.call_args_list], [-10, -12])
        self.assertEqual(
            [c.args[1] for c in kernel32.SetStdHandle.call_args_list], list(handles.values())
        )
        self.assertEqual(len(app_logger._null_handles), 2)  # kept open for the process' life

    def test_nothing_is_touched_where_the_handles_work(self) -> None:
        kernel32 = MagicMock()
        with (
            patch.dict(sys.modules, {"msvcrt": SimpleNamespace(get_osfhandle=MagicMock())}),
            patch("ctypes.windll", SimpleNamespace(kernel32=kernel32), create=True),
        ):
            app_logger._repair_std_handles()
        kernel32.SetStdHandle.assert_not_called()


class ChildWindowsTests(unittest.TestCase):
    """With no console, the programs the app starts must not each open a window."""

    def test_a_console_program_is_started_without_a_window(self) -> None:
        started = []

        def create(*args, **kwargs):
            started.append(args[5])

        winapi = SimpleNamespace(CreateProcess=create)
        with patch.dict(sys.modules, {"_winapi": winapi}):
            app_logger.hide_child_windows()
            app_logger.hide_child_windows()  # once is enough: not wrapped twice
            winapi.CreateProcess(
                "ffmpeg.exe", "ffmpeg -version", None, None, True, 0, None, None, None
            )
            # one that asks for a console of its own keeps it
            winapi.CreateProcess("x", "x", None, None, True, 0x10, None, None, None)
        self.assertEqual(started, [0x08000000, 0x10])


if __name__ == "__main__":
    unittest.main()
