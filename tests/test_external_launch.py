from __future__ import annotations

import threading
import unittest
from unittest import mock

from breakkeeper import external_launch as launch


class FakeFunction:
    def __init__(self, callback):
        self.callback = callback
        self.argtypes = self.restype = None
    def __call__(self, *args):
        return self.callback(*args)


class FakeKernel:
    def __init__(self, directory):
        self.directory = directory
        self.calls = []
        self.GetDllDirectoryW = FakeFunction(self.get)
        self.SetDllDirectoryW = FakeFunction(self.set)
    def get(self, size, buffer):
        if self.directory is None:
            return 0
        required = len(self.directory) + 1
        if size < required:
            return required
        buffer.value = self.directory
        return len(self.directory)
    def set(self, value):
        self.calls.append(value)
        self.directory = value
        return 1


class ExternalLaunchTests(unittest.TestCase):
    def frozen(self, kernel):
        stack = __import__("contextlib").ExitStack()
        stack.enter_context(mock.patch.object(launch.sys, "platform", "win32"))
        stack.enter_context(mock.patch.object(launch.sys, "frozen", True, create=True))
        stack.enter_context(mock.patch.object(launch, "_kernel32", return_value=kernel))
        return stack

    def test_restores_exact_unicode_directory_on_success_and_exception(self):
        for fail in (False, True):
            kernel = FakeKernel("F:\\aplikacja żółć\\_MEI123")
            original = kernel.directory
            with self.frozen(kernel):
                try:
                    with launch.external_launch_environment():
                        self.assertIsNone(kernel.directory)
                        if fail:
                            raise ValueError("launch failed")
                except ValueError:
                    self.assertTrue(fail)
            self.assertEqual(kernel.calls, [None, original])
            self.assertEqual(kernel.directory, original)

    def test_empty_or_nested_context_does_not_change_state(self):
        kernel = FakeKernel(None)
        with self.frozen(kernel), launch.external_launch_environment():
            pass
        self.assertEqual(kernel.calls, [])
        kernel = FakeKernel("original")
        with self.frozen(kernel), launch.external_launch_environment():
            with launch.external_launch_environment():
                self.assertIsNone(kernel.directory)
        self.assertEqual(kernel.calls, [None, "original"])

    def test_unfrozen_and_non_windows_are_noops(self):
        for platform, frozen in (("win32", False), ("linux", True)):
            with mock.patch.object(launch.sys, "platform", platform), \
                 mock.patch.object(launch.sys, "frozen", frozen, create=True), \
                 mock.patch.object(launch, "_kernel32") as kernel:
                with launch.external_launch_environment():
                    pass
                kernel.assert_not_called()

    def test_contexts_serialize_threads(self):
        kernel = FakeKernel("original")
        entered = threading.Event()
        release = threading.Event()
        second_entered = threading.Event()
        def first():
            with launch.external_launch_environment():
                entered.set()
                release.wait(2)
        def second():
            entered.wait(2)
            with launch.external_launch_environment():
                second_entered.set()
        with self.frozen(kernel):
            a = threading.Thread(target=first)
            b = threading.Thread(target=second)
            a.start(); b.start()
            self.assertTrue(entered.wait(2))
            self.assertFalse(second_entered.wait(0.1))
            release.set()
            a.join(2); b.join(2)
        self.assertTrue(second_entered.is_set())
        self.assertEqual(kernel.calls, [None, "original", None, "original"])


if __name__ == "__main__":
    unittest.main()
