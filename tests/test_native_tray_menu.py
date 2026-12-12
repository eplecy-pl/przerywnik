from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from breakkeeper import native_tray as tray
from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.ui import BreakEnforcerApp


@unittest.skipUnless(sys.platform.startswith("win"), "Win32 menu backend")
class NativeTrayMenuTests(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.CreatePopupMenu.return_value = 301
        self.api.SetTimer.return_value = 1
        self.api.TrackPopupMenu.return_value = 0
        self.api.SetMenuItemInfoW.return_value = True
        self.patcher = patch.object(tray, "user32", self.api)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.snapshot = ("Przepracowano 00:01", "Pozostało 29:59")
        self.action = Mock()
        self.icon = tray.Icon("test", Image.new("RGBA", (2, 2)), "test", tray.Menu(
            tray.MenuItem(lambda _: self.snapshot[0], None, enabled=False),
            tray.MenuItem(lambda _: self.snapshot[1], None, enabled=False),
            tray.Menu.SEPARATOR,
            tray.MenuItem("Otwórz", self.action, default=True)))
        self.icon._hwnd = 101

    def test_open_menu_updates_only_changed_strings_and_repaints_existing_popup(self):
        updates = []

        def set_info(popup, command_id, by_position, pointer):
            info = ctypes.cast(pointer, ctypes.POINTER(tray.MENUITEMINFOW)).contents
            updates.append((popup, command_id, by_position, info.fMask, info.dwTypeData))
            return True

        def track(*args):
            self.assertEqual(self.icon._active_popup, 301)
            self.api.SetTimer.assert_called_once_with(101, tray.MENU_TIMER_ID, 1000, None)
            self.icon._window_proc(101, tray.WM_ENTERIDLE, tray.MSGF_MENU, 401)
            self.icon._window_proc(101, tray.WM_TIMER, tray.MENU_TIMER_ID, 0)
            self.assertEqual(updates, [])
            self.snapshot = ("Przepracowano 00:02", "Pozostało 29:58")
            self.icon._window_proc(101, tray.WM_TIMER, tray.MENU_TIMER_ID, 0)
            self.api.DestroyMenu.assert_not_called()
            return 1004  # Unknown IDs cannot invoke an action.

        self.api.SetMenuItemInfoW.side_effect = set_info
        self.api.TrackPopupMenu.side_effect = track
        self.icon._show_menu((20, 30))
        self.assertEqual(updates, [
            (301, 1001, False, tray.MIIM_STRING, "Przepracowano 00:02"),
            (301, 1002, False, tray.MIIM_STRING, "Pozostało 29:58")])
        self.api.RedrawWindow.assert_called_once_with(
            401, None, None, tray.RDW_INVALIDATE | tray.RDW_UPDATENOW)
        self.api.CreatePopupMenu.assert_called_once()
        self.api.DestroyMenu.assert_called_once_with(301)
        self.api.KillTimer.assert_called_once_with(101, tray.MENU_TIMER_ID)
        self.assertFalse(self.icon._menu_timer_running)
        self.assertIsNone(self.icon._active_popup)
        self.action.assert_not_called()

    def test_update_menu_posts_only_while_open_and_never_calls_labels_on_caller(self):
        callback = Mock(return_value="status")
        self.icon.menu = tray.Menu(tray.MenuItem(callback, None, enabled=False))
        self.icon.update_menu()
        self.api.PostMessageW.assert_not_called()
        self.api.SetTimer.assert_not_called()

        def track(*args):
            callback.reset_mock()
            self.icon.update_menu()
            self.api.PostMessageW.assert_called_with(101, tray.WM_UPDATE_MENU, 0, 0)
            callback.assert_not_called()
            self.icon._window_proc(101, tray.WM_UPDATE_MENU, 0, 0)
            callback.assert_called_once()
            return 0

        self.api.TrackPopupMenu.side_effect = track
        self.icon._show_menu((0, 0))
        callback.reset_mock()
        self.api.PostMessageW.reset_mock()
        self.icon.update_menu()
        self.icon._window_proc(101, tray.WM_TIMER, tray.MENU_TIMER_ID, 0)
        self.icon._window_proc(101, tray.WM_UPDATE_MENU, 0, 0)
        self.api.PostMessageW.assert_not_called()
        callback.assert_not_called()

    def test_action_runs_after_timer_and_menu_are_released(self):
        self.api.TrackPopupMenu.return_value = 1003

        def action(*args):
            self.api.KillTimer.assert_called_once()
            self.api.DestroyMenu.assert_called_once()
            self.assertIsNone(self.icon._active_popup)

        self.action.side_effect = action
        self.icon._show_menu((0, 0))
        self.action.assert_called_once()

    def test_track_failure_releases_timer_popup_and_snapshot(self):
        self.api.TrackPopupMenu.side_effect = RuntimeError("test")
        with self.assertRaises(RuntimeError):
            self.icon._show_menu((0, 0))
        self.api.KillTimer.assert_called_once()
        self.api.DestroyMenu.assert_called_once_with(301)
        self.assertEqual(self.icon._menu_labels, {})
        self.assertIsNone(self.icon._popup_window)
        self.assertIsNone(self.icon._active_popup)

    def test_close_ends_modal_menu_before_destroying_owner(self):
        def track(*args):
            self.icon._window_proc(101, tray.WM_CLOSE, 0, 0)
            self.api.EndMenu.assert_called_once()
            self.api.KillTimer.assert_called_once()
            self.api.DestroyWindow.assert_not_called()
            self.snapshot = ("late", "late")
            self.icon._window_proc(101, tray.WM_TIMER, tray.MENU_TIMER_ID, 0)
            self.api.SetMenuItemInfoW.assert_not_called()
            return 1003

        self.api.TrackPopupMenu.side_effect = track
        self.icon._show_menu((0, 0))
        self.api.PostMessageW.assert_called_with(101, tray.WM_CLOSE, 0, 0)
        self.icon._window_proc(101, tray.WM_CLOSE, 0, 0)
        self.api.DestroyWindow.assert_called_once_with(101)
        self.action.assert_not_called()
        self.api.KillTimer.assert_called_once()

    def test_failed_timer_still_allows_open_action_and_cleanup(self):
        self.api.SetTimer.return_value = 0
        self.api.TrackPopupMenu.return_value = 1003
        with self.assertLogs(tray.__name__, level="WARNING"):
            self.icon._show_menu((0, 0))
        self.api.KillTimer.assert_not_called()
        self.api.DestroyMenu.assert_called_once()
        self.action.assert_called_once()

    def test_static_menu_never_starts_timer(self):
        self.icon.menu = tray.Menu(tray.MenuItem("Otwórz", self.action))
        self.icon._show_menu((0, 0))
        self.api.SetTimer.assert_not_called()
        self.api.KillTimer.assert_not_called()

    def test_structure_change_closes_popup_and_blocks_old_action(self):
        replacement_action = Mock()

        def track(*args):
            self.icon.menu = tray.Menu(tray.MenuItem("Nowa akcja", replacement_action))
            self.icon._window_proc(101, tray.WM_UPDATE_MENU, 0, 0)
            return 1003

        self.api.TrackPopupMenu.side_effect = track
        self.icon._show_menu((0, 0))
        self.action.assert_not_called()
        self.api.EndMenu.assert_called_once()
        replacement_action.assert_not_called()
        self.api.AppendMenuW.reset_mock()
        self.api.TrackPopupMenu.side_effect = None
        self.api.TrackPopupMenu.return_value = 1001
        self.icon._show_menu((0, 0))
        self.api.AppendMenuW.assert_called_once_with(301, tray.MF_STRING, 1001, "Nowa akcja")
        replacement_action.assert_called_once()

    def test_same_semantic_structure_allows_recreated_callbacks(self):
        def track(*args):
            self.icon.menu = tray.Menu(
                tray.MenuItem(lambda _: self.snapshot[0], None, enabled=False),
                tray.MenuItem(lambda _: self.snapshot[1], None, enabled=False),
                tray.Menu.SEPARATOR,
                tray.MenuItem("Otwórz", lambda *_: None, default=True))
            self.icon._window_proc(101, tray.WM_UPDATE_MENU, 0, 0)
            self.api.EndMenu.assert_not_called()
            return 1003

        self.api.TrackPopupMenu.side_effect = track
        self.icon._show_menu((0, 0))
        self.action.assert_called_once()

    def test_state_key_change_closes_same_structure_and_blocks_old_action(self):
        self.icon.menu.state_key = "WORK"

        def track(*args):
            self.icon.menu = tray.Menu(*self.icon.menu.items, state_key="BREAK_ACTIVE")
            self.icon.update_menu()
            self.icon._window_proc(101, tray.WM_UPDATE_MENU, 0, 0)
            self.api.EndMenu.assert_called_once()
            self.assertFalse(self.icon._menu_timer_running)
            return 1003

        self.api.TrackPopupMenu.side_effect = track
        self.icon._show_menu((0, 0))
        self.action.assert_not_called()

    def test_transition_after_selection_still_blocks_obsolete_action(self):
        def track(*args):
            self.icon.menu.state_key = "STOP"
            return 1003  # Return before WM_UPDATE_MENU can be processed.

        self.api.TrackPopupMenu.side_effect = track
        self.icon._show_menu((0, 0))
        self.action.assert_not_called()

    def test_stop_before_opening_creates_no_menu_or_timer(self):
        self.icon.stop()
        self.api.PostMessageW.assert_called_once_with(101, tray.WM_CLOSE, 0, 0)
        self.icon._show_menu((0, 0))
        self.api.CreatePopupMenu.assert_not_called()
        self.api.SetTimer.assert_not_called()

    def test_failed_label_or_native_update_preserves_previous_text_and_other_rows(self):
        def track(*args):
            self.icon._menu_labels[1001][0].text = Mock(side_effect=RuntimeError("label"))
            self.snapshot = ("ignored", "new remaining")
            self.api.SetMenuItemInfoW.return_value = False
            with self.assertLogs(tray.__name__, level="ERROR"):
                self.icon._window_proc(101, tray.WM_TIMER, tray.MENU_TIMER_ID, 0)
            self.assertEqual(self.icon._menu_labels[1002][1], "Pozostało 29:59")
            self.api.SetMenuItemInfoW.return_value = True
            with self.assertLogs(tray.__name__, level="ERROR"):
                self.icon._window_proc(101, tray.WM_TIMER, tray.MENU_TIMER_ID, 0)
            self.assertEqual(self.icon._menu_labels[1002][1], "new remaining")
            return 0

        self.api.TrackPopupMenu.side_effect = track
        self.icon._show_menu((0, 0))
        self.api.DestroyMenu.assert_called_once()


@unittest.skipUnless(
    sys.platform.startswith("win") and os.environ.get("PRZERYWNIK_NATIVE_TRAY_TEST") == "1",
    "Opt-in Windows popup: set PRZERYWNIK_NATIVE_TRAY_TEST=1; run without other GUI tests",
)
class NativeTrayPopupAcceptanceTests(unittest.TestCase):
    def test_actual_hmenu_contains_state_actions_and_live_countdown(self):
        """Read our real HMENU; stub only popup display and window/timer calls."""
        api = ctypes.WinDLL("user32", use_last_error=True)
        api.GetMenuItemCount.argtypes = [tray.wintypes.HMENU]
        api.GetMenuItemCount.restype = ctypes.c_int
        api.GetMenuStringW.argtypes = [tray.wintypes.HMENU, tray.wintypes.UINT,
                                      tray.wintypes.LPWSTR, ctypes.c_int, tray.wintypes.UINT]
        api.GetMenuStringW.restype = ctypes.c_int
        api.GetMenuState.argtypes = [tray.wintypes.HMENU, tray.wintypes.UINT, tray.wintypes.UINT]
        api.GetMenuState.restype = tray.wintypes.UINT
        by_position = 0x400
        expected = {
            TimerState.STOPPED: ["Pokaż panel", None, "Rozpocznij pracę", None, "Zamknij aplikację"],
            TimerState.WORKING: ["Pokaż panel", None, "Zrób przerwę teraz", "Wstrzymaj pracę", "Zatrzymaj i wyzeruj licznik", "Do przerwy: 02:05", None, "Zamknij aplikację"],
            TimerState.MANUAL_PAUSED: ["Pokaż panel", None, "Kontynuuj pracę", "Zatrzymaj i wyzeruj licznik", None, "Zamknij aplikację"],
            TimerState.BREAK_ACTIVE: ["Pokaż panel", None, "Wróć do przerwy", "Zatrzymaj i wyzeruj licznik", None, "Zamknij aplikację"],
            TimerState.BREAK_READY: ["Pokaż panel", None, "Wróć do pracy", "Zatrzymaj i wyzeruj licznik", None, "Zamknij aplikację"],
        }
        for state, labels in expected.items():
            with self.subTest(state=state):
                app = BreakEnforcerApp.__new__(BreakEnforcerApp)
                app.timer_engine = TimerEngine(lambda: 100)
                app.timer_engine.state = state
                app.is_running = state != TimerState.STOPPED
                app.is_break = state in (TimerState.BREAK_ACTIVE, TimerState.BREAK_READY)
                app._break_ready_to_return = state == TimerState.BREAK_READY
                app.work_time_left, app.break_time_left = 125, 20
                app.root = Mock()
                app._publish_tray_snapshot()
                icon = tray.Icon("test", Image.new("RGBA", (2, 2)), "test", app._build_tray_menu())
                icon._hwnd = 101
                bridge = Mock(wraps=tray.user32)
                bridge.SetForegroundWindow.return_value = True
                bridge.SetTimer.return_value = 1
                bridge.KillTimer.return_value = True
                bridge.PostMessageW.return_value = True

                def read_rows(popup):
                    rows = []
                    for pos in range(api.GetMenuItemCount(popup)):
                        flags = api.GetMenuState(popup, pos, by_position)
                        text = ctypes.create_unicode_buffer(256)
                        api.GetMenuStringW(popup, pos, text, len(text), by_position)
                        rows.append((None if flags & tray.MF_SEPARATOR else text.value,
                                     bool(flags & tray.MF_GRAYED)))
                    return rows

                def track(popup, *_args):
                    rows = read_rows(popup)
                    self.assertEqual([row[0] for row in rows], labels)
                    self.assertTrue(all(disabled for text, disabled in rows if text is None))
                    self.assertEqual([text for text, disabled in rows if text is not None and disabled],
                                     ["Do przerwy: 02:05"] if state == TimerState.WORKING else [])
                    if state == TimerState.WORKING:
                        app.work_time_left = 124
                        app._publish_tray_snapshot()
                        icon._window_proc(101, tray.WM_TIMER, tray.MENU_TIMER_ID, 0)
                        updated = read_rows(popup)
                        self.assertEqual(updated[5], ("Do przerwy: 02:04", True))
                        self.assertEqual(updated[:5] + updated[6:], rows[:5] + rows[6:])
                    return 0

                bridge.TrackPopupMenu.side_effect = track
                with patch.object(tray, "user32", bridge):
                    icon._show_menu((0, 0))
                bridge.DestroyMenu.assert_called_once()
                self.assertIsNone(icon._active_popup)
                self.assertFalse(icon._menu_timer_running)

    def test_real_modal_popup_refreshes_and_stops_timer_on_close(self):
        self._run_popup_probe(transition=False)

    def test_real_state_transition_closes_modal_popup_and_stops_timer(self):
        self._run_popup_probe(transition=True)

    def _run_popup_probe(self, *, transition):
        """Own Icon/popup only; no Tk, user profile, mouse or keyboard input."""
        api = ctypes.WinDLL("user32", use_last_error=True)
        api.GetMenuStringW.argtypes = [tray.wintypes.HMENU, tray.wintypes.UINT,
                                      tray.wintypes.LPWSTR, ctypes.c_int, tray.wintypes.UINT]
        api.GetMenuStringW.restype = ctypes.c_int
        api.GetMenuState.argtypes = [tray.wintypes.HMENU, tray.wintypes.UINT, tray.wintypes.UINT]
        api.GetMenuState.restype = tray.wintypes.UINT
        api.GetClassNameW.argtypes = [tray.wintypes.HWND, tray.wintypes.LPWSTR, ctypes.c_int]
        api.GetClassNameW.restype = ctypes.c_int
        open_message = tray.WM_APP + 190
        done = threading.Event()
        errors = []
        observed = []
        closed_state = []
        transition_seen = []
        old_action = Mock()
        # One reference assignment changes both rows; only the owning tray
        # thread accesses this isolated test snapshot.
        snapshot = ("Przepracowano 00:00", "Pozostało 30:00")

        class ProbeIcon(tray.Icon):
            def _refresh_menu_labels(self):
                nonlocal snapshot
                try:
                    step = len(observed) + 1
                    snapshot = (f"Przepracowano 00:{step:02d}", f"Pozostało 29:{60 - step:02d}")
                    super()._refresh_menu_labels()
                    if self._menu_invalidated:
                        transition_seen.append((self.menu.state_key, self._menu_timer_running))
                        return
                    labels = []
                    for command_id in (1001, 1002):
                        text = ctypes.create_unicode_buffer(128)
                        if not api.GetMenuStringW(self._active_popup, command_id, text, len(text), 0):
                            raise ctypes.WinError(ctypes.get_last_error())
                        labels.append(text.value)
                    class_name = ctypes.create_unicode_buffer(64)
                    api.GetClassNameW(self._popup_window, class_name, len(class_name))
                    observed.append({
                        "labels": tuple(labels), "expected": snapshot,
                        "popup": self._active_popup, "window_class": class_name.value,
                        "disabled": tuple(bool(api.GetMenuState(self._active_popup, item, 0)
                                               & tray.MF_GRAYED) for item in (1001, 1002)),
                        "timer": self._menu_timer_running, "at": time.monotonic(),
                    })
                    if len(observed) >= 3:
                        tray.user32.EndMenu()
                    elif transition:
                        # Keep the same items to prove state_key is sufficient.
                        # update_menu posts to this owner's real modal loop;
                        # its WM_UPDATE_MENU, not this timer, ends the popup.
                        self.menu = tray.Menu(*self.menu.items, state_key="BREAK_ACTIVE")
                        self.update_menu()
                except BaseException as error:
                    errors.append(error)
                    tray.user32.EndMenu()

            def _window_proc(self, hwnd, message, wparam, lparam):
                if message == open_message:
                    try:
                        self._show_menu((100, 100))
                        closed_state.append((self._active_popup, self._popup_window,
                                             self._menu_timer_running, dict(self._menu_labels)))
                    except BaseException as error:
                        errors.append(error)
                    finally:
                        done.set()
                    return 0
                return super()._window_proc(hwnd, message, wparam, lparam)

        icon = ProbeIcon("PrzerywnikNativeTrayTest", Image.new("RGBA", (32, 32), "#397d51"),
                         "Przerywnik: izolowany test menu", tray.Menu(
                             tray.MenuItem(lambda _: snapshot[0], None, enabled=False),
                             tray.MenuItem(lambda _: snapshot[1], None, enabled=False),
                             tray.MenuItem("Test", old_action), state_key="WORK"))

        def run_icon():
            try:
                icon.run()
            except BaseException as error:
                errors.append(error)
                done.set()

        thread = threading.Thread(target=run_icon, name="native-tray-test", daemon=True)
        thread.start()
        try:
            self.assertTrue(icon.ready_event.wait(5), "Own tray window did not initialize")
            self.assertIsNotNone(icon._hwnd, str(errors))
            self.assertTrue(tray.user32.PostMessageW(icon._hwnd, open_message, 0, 0))
            self.assertTrue(done.wait(8), "Own popup did not close after timer ticks/state transition")
            self.assertEqual(errors, [])
            expected_ticks = 1 if transition else 3
            self.assertEqual(len(observed), expected_ticks)
            self.assertEqual(transition_seen, [("BREAK_ACTIVE", False)] if transition else [])
            old_action.assert_not_called()
            self.assertEqual(closed_state, [(None, None, False, {})])
            self.assertEqual(len({row["popup"] for row in observed}), 1)
            for row in observed:
                self.assertEqual(row["labels"], row["expected"])
                self.assertEqual(row["disabled"], (True, True))
                self.assertEqual(row["window_class"], "#32768")
                self.assertTrue(row["timer"])
            if not transition:
                self.assertGreaterEqual(observed[-1]["at"] - observed[0]["at"], 1.5)
            # Leave the real owner's message loop running past another tick:
            # a leaked timer or late update must not execute refresh callbacks.
            threading.Event().wait(1.2)
            self.assertEqual(len(observed), expected_ticks)
            self.assertEqual(transition_seen, [("BREAK_ACTIVE", False)] if transition else [])
            self.assertFalse(icon._menu_timer_running)
        finally:
            icon.stop()
            thread.join(5)
            self.assertFalse(thread.is_alive(), "Own tray window/thread did not stop")
