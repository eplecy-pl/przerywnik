import ctypes
import sys
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from breakkeeper import native_tray
from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.ui import BreakEnforcerApp


class TrayStatePolicyTests(unittest.TestCase):
    def app(self, state=TimerState.STOPPED):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.timer_engine = TimerEngine(lambda: 100)
        app.work_time_left = 125
        app.break_time_left = 20
        app._closing = False
        app._updating = False
        app.root = Mock()
        app.pending_milestone = None
        for name in ("show_window", "start_timer", "force_break_now", "pause_work", "resume_work", "stop_timer", "return_to_work", "quit_app", "_confirm_tray_exit"):
            setattr(app, name, Mock())
        self.set_state(app, state)
        return app

    def set_state(self, app, state):
        app.timer_engine.state = state
        app.is_running = state != TimerState.STOPPED
        app.is_break = state in (TimerState.BREAK_ACTIVE, TimerState.BREAK_READY)
        app._break_ready_to_return = state == TimerState.BREAK_READY
        app._publish_tray_snapshot()

    def menu_labels(self, app):
        return ["|" if item is native_tray.Menu.SEPARATOR else item.label() for item in app._build_tray_menu().items]

    def test_stopped_has_three_actions_separated_into_groups(self):
        app = self.app()
        menu = app._build_tray_menu()
        self.assertEqual(self.menu_labels(app), ["Pokaż panel", "|", "Rozpocznij pracę", "|", "Zamknij aplikację"])
        self.assertTrue(all(item.enabled and item.action is not None for item in menu.items if isinstance(item, native_tray.MenuItem)))

    def test_available_update_is_a_persistent_tray_action(self):
        app = self.app(TimerState.STOPPED)
        app._package_update_status = "packaged"
        app._store_update_available = True
        app._publish_tray_snapshot()
        self.assertIn("Dostępna aktualizacja · Otwórz", self.menu_labels(app))
        app._open_store = Mock()
        key, commands = app._tray_menu_spec
        callback = next(command for _label, command in commands if command == "update")
        app._dispatch_tray_command(key, callback)
        app._open_store.assert_called_once()

    def test_work_has_one_live_countdown_and_four_actions_without_worked_counter(self):
        app = self.app(TimerState.WORKING)
        menu = app._build_tray_menu()
        self.assertEqual(self.menu_labels(app), ["Pokaż panel", "|", "Zrób przerwę teraz", "Wstrzymaj pracę", "Zatrzymaj i wyzeruj licznik", "Do przerwy: 02:05", "|", "Zamknij aplikację"])
        self.assertEqual(sum(not item.enabled for item in menu.items if isinstance(item, native_tray.MenuItem)), 1)
        app.work_time_left = 124
        app._publish_tray_snapshot()
        self.assertEqual(menu.items[5].label(), "Do przerwy: 02:04")
        self.assertFalse(any("Przepracowano" in item.label() for item in menu.items if isinstance(item, native_tray.MenuItem)))

    def test_countdown_reuses_menu_and_state_change_updates_actions(self):
        app = self.app(TimerState.WORKING)
        app.tray_icon = Mock()
        app._last_tray_menu_key = None
        app._set_tray_title(app._tray_title_text())
        menu = app.tray_icon.menu

        app.work_time_left -= 1
        app._set_tray_title(app._tray_title_text())

        self.assertIs(app.tray_icon.menu, menu)
        self.assertIn("02:04", menu.items[5].label())
        self.set_state(app, TimerState.MANUAL_PAUSED)
        app._set_tray_title(app._tray_title_text())
        self.assertIn("Kontynuuj pracę", [item.label() for item in app.tray_icon.menu.items
                                              if item is not native_tray.Menu.SEPARATOR])

    def test_only_manual_pause_offers_explicit_continue_and_other_pauses_offer_manual_pause(self):
        for state, caption in ((TimerState.MANUAL_PAUSED, "Praca wstrzymana"),
                               (TimerState.AFK_PAUSED, "Bezczynność"),
                               (TimerState.FULLSCREEN_PAUSED, "Prezentacja")):
            app = self.app(state)
            labels = self.menu_labels(app)
            self.assertTrue(app._tray_status_text().startswith(caption))
            self.assertEqual("Kontynuuj pracę" in labels, state == TimerState.MANUAL_PAUSED)
            self.assertEqual("Wstrzymaj pracę" in labels, state != TimerState.MANUAL_PAUSED)
            self.assertIn("Zatrzymaj i wyzeruj licznik", labels)

    def test_break_active_and_ready_offer_their_distinct_commands(self):
        app = self.app(TimerState.BREAK_ACTIVE)
        self.assertIn("Wróć do przerwy", self.menu_labels(app))
        self.assertNotIn("Wróć do pracy", self.menu_labels(app))
        self.set_state(app, TimerState.BREAK_READY)
        self.assertIn("Wróć do pracy", self.menu_labels(app))
        self.assertNotIn("Wróć do przerwy", self.menu_labels(app))

    def test_commands_dispatch_on_tk_and_reset_stops_without_quitting(self):
        for state, label, method in ((TimerState.WORKING, "Wstrzymaj pracę", "pause_work"),
                                     (TimerState.MANUAL_PAUSED, "Kontynuuj pracę", "resume_work"),
                                     (TimerState.WORKING, "Zatrzymaj i wyzeruj licznik", "stop_timer"),
                                     (TimerState.STOPPED, "Rozpocznij pracę", "start_timer"),
                                     (TimerState.BREAK_READY, "Wróć do pracy", "return_to_work")):
            app = self.app(state)
            item = next(item for item in app._build_tray_menu().items if isinstance(item, native_tray.MenuItem) and item.label() == label)
            item.action(None, item)
            getattr(app, method).assert_not_called()
            delay, callback, *args = app.root.after.call_args.args
            self.assertEqual(delay, 0)
            callback(*args)
            getattr(app, method).assert_called_once()
            app.quit_app.assert_not_called()

    def test_queued_old_action_is_blocked_after_state_change_and_roundtrip(self):
        for roundtrip in (False, True):
            app = self.app(TimerState.WORKING)
            item = next(item for item in app._build_tray_menu().items if isinstance(item, native_tray.MenuItem) and item.label() == "Wstrzymaj pracę")
            item.action(None, item)
            self.set_state(app, TimerState.MANUAL_PAUSED)
            if roundtrip:
                self.set_state(app, TimerState.WORKING)
            _delay, callback, *args = app.root.after.call_args.args
            callback(*args)
            app.pause_work.assert_not_called()

    def test_every_state_has_enabled_exit_last_and_no_empty_groups(self):
        for state in TimerState:
            with self.subTest(state=state):
                app = self.app(state)
                menu = app._build_tray_menu()
                labels = self.menu_labels(app)
                self.assertEqual(labels[0], "Pokaż panel")
                self.assertEqual(labels[-1], "Zamknij aplikację")
                self.assertTrue(menu.items[-1].enabled)
                self.assertIsNotNone(menu.items[-1].action)
                self.assertNotIn(("|", "|"), tuple(zip(labels, labels[1:])))
                menu.items[-1].action(None, menu.items[-1])
                _delay, callback, *args = app.root.after.call_args.args
                callback(*args)
                app._confirm_tray_exit.assert_called_once_with()
                app.quit_app.assert_not_called()
                if app.is_break or state == TimerState.STOPPED:
                    self.assertFalse(any(not item.enabled for item in menu.items if isinstance(item, native_tray.MenuItem)))

    def test_exit_confirmation_is_not_lost_after_queued_timer_state_change(self):
        app = self.app(TimerState.WORKING)
        menu = app._build_tray_menu()
        menu.items[-1].action(None, menu.items[-1])
        self.set_state(app, TimerState.BREAK_ACTIVE)
        _delay, callback, *args = app.root.after.call_args.args
        callback(*args)
        app._confirm_tray_exit.assert_called_once_with()

    @unittest.skipUnless(sys.platform.startswith("win"), "Native Windows popup")
    def test_open_native_menu_updates_single_countdown_and_blocks_previous_mode_selection(self):
        app = self.app(TimerState.WORKING)
        api = Mock()
        api.CreatePopupMenu.return_value = 301
        api.SetTimer.return_value = 1
        updates = []

        def set_info(popup, command, _by_position, pointer):
            info = ctypes.cast(pointer, ctypes.POINTER(native_tray.MENUITEMINFOW)).contents
            updates.append((command, info.dwTypeData))
            return True

        api.SetMenuItemInfoW.side_effect = set_info
        icon = native_tray.Icon("test", Image.new("RGBA", (2, 2)), "test", app._build_tray_menu())
        icon._hwnd = 101

        def track(*_args):
            app.work_time_left = 124
            app._publish_tray_snapshot()
            icon._window_proc(101, native_tray.WM_TIMER, native_tray.MENU_TIMER_ID, 0)
            self.assertEqual(updates, [(1005, "Do przerwy: 02:04")])
            self.set_state(app, TimerState.MANUAL_PAUSED)
            icon.menu = app._build_tray_menu()
            icon._window_proc(101, native_tray.WM_UPDATE_MENU, 0, 0)
            api.EndMenu.assert_called_once()
            return 1004  # Old pause command must not get queued to Tk.

        api.TrackPopupMenu.side_effect = track
        with patch.object(native_tray, "user32", api):
            icon._show_menu((0, 0))
        app.root.after.assert_not_called()
        api.DestroyMenu.assert_called_once_with(301)


if __name__ == "__main__":
    unittest.main()
