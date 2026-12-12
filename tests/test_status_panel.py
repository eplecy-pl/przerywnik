"""Status presents current state without altering timer behavior or old choices."""
from contextlib import contextmanager, nullcontext
import datetime as dt
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import customtkinter as ctk
from breakkeeper import APP_VERSION, ui
from breakkeeper.config import ConfigManager, validate_config, deep_merge
from breakkeeper.stats_store import StatsStore
from breakkeeper.milestones import MILESTONES
from breakkeeper.timer_engine import TimerState
from breakkeeper.update_checker import UpdateInfo


@contextmanager
def status_app(screen=(1366, 768), scale=1, theme="Light", *, prepare_settings=True,
               prepare_on_first_show=False, initial_config=None):
    """Real UI and stores on a private profile; no runtime services or network."""
    with tempfile.TemporaryDirectory(prefix="status-panel-") as directory:
        profile = Path(directory)
        manager = ConfigManager(profile / "config.yaml")
        manager.save(validate_config(deep_merge({"onboarding": {"completed": True},
                                     "appearance": {"app_theme": theme.lower(),
                                                    "panel_after_manual_start": "keep"}}, initial_config or {})))
        app = None
        callback_errors = []
        ctk.set_widget_scaling(scale)
        ctk.set_window_scaling(scale)
        startup = (nullcontext() if prepare_on_first_show else
                   mock.patch.object(ui.BreakEnforcerApp, "_prepare_initial_panel"))
        with startup, mock.patch.object(ui, "USER_DATA_DIR", profile), \
                mock.patch.object(ui, "ConfigManager", return_value=manager), \
                mock.patch.object(ui, "StatsStore", side_effect=lambda **kw: StatsStore(profile / "stats.json", **kw)), \
                mock.patch.object(ctk.CTk, "winfo_screenwidth", return_value=screen[0]), \
                mock.patch.object(ctk.CTk, "winfo_screenheight", return_value=screen[1]), \
                mock.patch("socket.socket.connect", side_effect=AssertionError("no network in Status QA")):
            try:
                app = ui.BreakEnforcerApp(enable_tray=False, enable_background_services=False,
                                          enable_runtime_callbacks=False)
                if prepare_settings:
                    app._build_settings_tab()
                app.root.report_callback_exception = lambda kind, value, _tb: callback_errors.append(f"{kind.__name__}: {value}")
                yield app
            finally:
                if app is not None:
                    app._closing = True
                    app._close_break_windows()
                    for job in app.root.tk.call("after", "info"):
                        app.root.tk.call("after", "cancel", job)
                    app.root.destroy()
                ctk.set_widget_scaling(1)
                ctk.set_window_scaling(1)
                if callback_errors:
                    raise AssertionError(f"Tk callback errors: {callback_errors}")


class StatusPanelTests(unittest.TestCase):
    def test_single_greeting_uses_real_history_without_changing_it_or_feedback(self):
        from test_settings_viewport import settle

        with status_app() as app:
            settle(app.root)
            self.assertEqual(app.status_greeting_lbl.cget("text"), "Cześć! Zrobimy dziś dobrą przerwę?")
            app.start_timer(show_choice_dialog=False)
            self.assertEqual(app.status_greeting_lbl.cget("text"), "Miłej pracy. O przerwie przypomnę.")
            app._set_status_feedback(text="Nie udało się zapisać profilu.", error=True)
            next_version = ".".join((*APP_VERSION.split(".")[:2], str(int(APP_VERSION.split("-")[0].split(".")[2]) + 1)))
            info = UpdateInfo(next_version, "stable", "recommended", "", "", "https://eplecy.pl/setup.exe", "a" * 64, "0.0.0")
            app._show_update_available(info)
            update_text = app.update_lbl.cget("text")
            before = deepcopy(app.stats.snapshot())
            message = app.status_greeting_lbl.cget("text")
            for _ in range(3):
                app._update_time_displays()
                self.assertEqual(app.status_greeting_lbl.cget("text"), message)
            self.assertEqual(app.stats.snapshot(), before)
            app.stats.mark_natural_break_completed(60)
            app._refresh_stats_labels()
            self.assertEqual(app.status_greeting_lbl.cget("text"), "Pierwsza przerwa za Tobą. Dobry początek!")
            app.stats.mark_natural_break_completed(60)
            app._refresh_stats_labels()
            self.assertEqual(app.status_greeting_lbl.cget("text"), "Małe przerwy też się liczą. Trzymaj ten rytm.")
            tomorrow = app.stats.clock() + dt.timedelta(days=1)
            with mock.patch.object(app.stats, "clock", return_value=tomorrow):
                app.stats.mark_natural_break_completed(60)
                app._refresh_stats_labels()
                self.assertEqual(app.status_greeting_lbl.cget("text"), "Miło Cię znów widzieć. Trzymaj swój rytm.")
            self.assertEqual(ui.status_message(app.stats.snapshot(), on_break=True),
                             "Ta chwila jest dla Ciebie. Odpocznij.")
            self.assertEqual(app.status_lbl.cget("text"), "Nie udało się zapisać profilu.")
            self.assertEqual(app.update_lbl.cget("text"), update_text)
            self.assertTrue(app.update_lbl.winfo_manager())
            self.assertEqual(app.force_break_btn.cget("text"), "Zrób przerwę teraz")
            self.assertEqual(app.stop_btn.cget("text"), "Zatrzymaj i wyzeruj licznik")

    def test_pending_milestone_reveals_its_title_and_body_before_acknowledgement(self):
        from test_settings_viewport import settle, rectangle, visible_rectangle

        for initial in ("Przegląd", "Do zdobycia"):
            with self.subTest(initial=initial), status_app() as app:
                # Four earned break goals put the oldest outside the collapsed
                # last-three horizon. It must still be shown if it is pending.
                for _ in range(10):
                    app.stats.mark_break_started()
                    app.stats.mark_break_completed(120)
                app._ensure_stats_tab()
                if initial == "Do zdobycia":
                    app._change_achievement_filter(initial)
                self.assertNotIn("breaks", app._achievement_expanded)
                self.assertNotIn("first_break", app._achievement_rows)
                milestone = MILESTONES[0]
                app.pending_milestone = milestone
                app._present_pending_milestone()
                self.assertNotIn(milestone.id, app.stats.snapshot()["milestone_ids_shown"])
                settle(app.root, 0.6)
                self.assertEqual(app.stats_view_var.get(), "Osiągnięcia")
                self.assertEqual(app.achievement_filter_var.get(), "Zdobyte")
                row = app._achievement_rows[milestone.id]
                title, body = row._milestone_detail_widgets
                self.assertIn(milestone.title, title.cget("text"))
                self.assertEqual(body.cget("text"), "Pierwszy odpoczynek za Tobą. Trwał 2 min.")
                for widget in (title, body):
                    self.assertEqual(visible_rectangle(widget), rectangle(widget))
                self.assertIn(milestone.id, app.stats.snapshot()["milestone_ids_shown"])
                self.assertIsNone(app.pending_milestone)

    def test_hidden_pending_milestone_is_not_acknowledged(self):
        from test_settings_viewport import settle

        with status_app() as app:
            app.stats.mark_break_started()
            app.stats.mark_break_completed(120)
            milestone = MILESTONES[0]
            app.pending_milestone = milestone
            app._ensure_stats_tab()
            app._present_pending_milestone()
            app._change_achievement_filter("Do zdobycia")
            settle(app.root, 0.4)
            self.assertIs(app.pending_milestone, milestone)
            self.assertNotIn(milestone.id, app.stats.snapshot()["milestone_ids_shown"])

    def test_start_stop_and_break_controls_have_distinct_real_effects(self):
        with status_app() as app:
            app.root.update()
            self.assertEqual(app.timer_caption_lbl.cget("text"), "Pierwsza przerwa po")
            self.assertEqual(app.time_left_lbl.cget("text"), "30:00")
            self.assertEqual(app.timer_engine.state, TimerState.STOPPED)
            self.assertEqual(app.preset_menu.cget("values"), list(ui.PRESET_LABELS.values()))
            for button in (app.start_btn, app.stop_btn, app.force_break_btn):
                self.assertTrue(button._canvas.bind("<Return>"))
                self.assertTrue(button._canvas.bind("<space>"))
            app.start_btn.invoke()
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertEqual(app.timer_caption_lbl.cget("text"), "Do przerwy")
            with mock.patch.object(app, "trigger_break") as normal_break:
                app.force_break_btn.invoke()
            normal_break.assert_called_once_with()
            app.stop_btn.invoke()
            self.assertEqual(app.timer_engine.state, TimerState.STOPPED)
            self.assertFalse(app.is_running)
            self.assertEqual(app.time_left_lbl.cget("text"), "30:00")
            app.start_btn.invoke()
            self.assertGreaterEqual(app.timer_engine.remaining_seconds(), 1799)

    def test_state_caption_is_current_without_overwriting_error_feedback(self):
        with status_app() as app:
            app.start_timer(show_choice_dialog=False)
            app._set_status_feedback(text="Nie udało się zapisać profilu.")
            for state, caption in ((TimerState.AFK_PAUSED, "Licznik czeka na Twój powrót"),
                                   (TimerState.FULLSCREEN_PAUSED, "Przerwa czeka na koniec prezentacji")):
                app.timer_engine.pause(state)
                app._update_time_displays()
                self.assertEqual(app.timer_caption_lbl.cget("text"), caption)
                self.assertEqual(app.status_lbl.cget("text"), "Nie udało się zapisać profilu.")
                app.timer_engine.resume_work()
            app._status_snoozed = True
            app._update_time_displays()
            self.assertIn("odłożona", app.timer_caption_lbl.cget("text"))
            app._status_snoozed = False
            app.timer_engine.postpone_work(5, 90)
            app._flow_grant_active = True
            app._update_time_displays()
            self.assertIn("5 s", app.timer_caption_lbl.cget("text"))
            app.is_break = True
            app.break_time_left = 63
            app.timer_engine.begin_break(63)
            app._update_time_displays()
            self.assertEqual(app.time_left_lbl.cget("text"), "01:03")
            app._break_ready_to_return = True
            app.timer_engine.mark_break_ready()
            app._update_time_displays()
            self.assertEqual(app.time_left_lbl.cget("text"), "Gotowe")
            self.assertIn("ukończona", app.timer_caption_lbl.cget("text"))
            self.assertEqual(app.status_lbl.cget("text"), "Nie udało się zapisać profilu.")

    def test_profile_save_failure_keeps_countdown_and_notice_even_with_points_off(self):
        with status_app() as app:
            app.config["gamification"]["points_enabled"] = False
            app.start_timer(show_choice_dialog=False)
            before = app.timer_engine.snapshot()
            config = deepcopy(app.config)
            with mock.patch.object(app.config_manager, "save", side_effect=PermissionError("denied")), \
                    mock.patch.object(ui, "log_error"):
                app.change_preset_from_menu(ui.PRESET_LABELS["pomodoro"])
            self.assertEqual(app.config, config)
            self.assertEqual(app.timer_engine.state, before.state)
            self.assertLessEqual(abs(app.timer_engine.remaining_seconds() - before.remaining_seconds), 1)
            app._update_time_displays()
            self.assertIn("Nie udało się zapisać", app.status_lbl.cget("text"))
            self.assertEqual(app.status_lbl.cget("text_color"), ui.COLORS["error"])
            app.stats.save_error = True
            app._refresh_storage_notice()
            self.assertTrue(app.stats_save_lbl.winfo_manager())

    def test_switching_tabs_does_not_change_geometry_timer_or_config(self):
        with status_app() as app:
            app.root.update()
            before_size = (app.root.winfo_width(), app.root.winfo_height())
            app.start_timer(show_choice_dialog=False)
            before_config = deepcopy(app.config)
            before_timer = app.timer_engine.snapshot()
            for tab in ("Statystyki", "Ustawienia", "Status"):
                app.tabview.set(tab)
                app._on_tab_selected()
                app.root.update()
                self.assertEqual((app.root.winfo_width(), app.root.winfo_height()), before_size)
                self.assertEqual(app.config, before_config)
                self.assertEqual(app.timer_engine.state, before_timer.state)
                self.assertLessEqual(abs(app.timer_engine.remaining_seconds() - before_timer.remaining_seconds), 2)
            self.assertFalse(hasattr(app, "welcome_title_lbl"))
            self.assertFalse(hasattr(app, "profile_policy_lbl"))
            self.assertFalse(hasattr(app, "milestone_lbl"))

    def test_empty_status_balances_room_and_keeps_actions_in_view(self):
        from test_settings_viewport import settle, rectangle, visible_rectangle

        with status_app(prepare_on_first_show=True) as app:
            app.root.geometry("660x820")
            settle(app.root)
            canvas = app.status_scroll._parent_canvas
            def margins():
                return (rectangle(app.status_greeting_lbl)[1] - rectangle(canvas)[1],
                        rectangle(canvas)[3] - rectangle(app._status_preset_row)[3])
            top, bottom = margins()
            if canvas.winfo_height() >= 560:
                self.assertGreater(top, bottom * .5)
            self.assertEqual(visible_rectangle(app.start_btn), rectangle(app.start_btn))
            app._tab_button_intent(app.tabview, "Status")
            settle(app.root)
            self.assertEqual(margins(), (top, bottom))
            app.start_timer(show_choice_dialog=False)
            settle(app.root)
            self.assertEqual(visible_rectangle(app.force_break_btn), rectangle(app.force_break_btn))
            self.assertLessEqual(margins()[0], top)

    def test_empty_notices_take_no_label_space(self):
        with status_app() as app:
            self.assertFalse(app.status_lbl.winfo_manager())
            self.assertFalse(app.status_feedback_host.winfo_manager())
            self.assertFalse(app.update_lbl.winfo_manager())
            self.assertFalse(app.stats_save_lbl.winfo_manager())
            app._set_status_feedback(text="Komunikat")
            self.assertTrue(app.status_lbl.winfo_manager())
            app._set_status_feedback(text="")
            self.assertFalse(app.status_lbl.winfo_manager())
            self.assertFalse(app.status_feedback_host.winfo_manager())

    def test_brand_refresh_does_not_hide_an_available_update(self):
        with status_app() as app:
            next_version = ".".join((*APP_VERSION.split(".")[:2], str(int(APP_VERSION.split("-")[0].split(".")[2]) + 1)))
            info = UpdateInfo(next_version, "stable", "recommended", "", "", "https://eplecy.pl/setup.exe", "a" * 64, "0.0.0")
            app._show_update_available(info)
            message = app.update_lbl.cget("text")
            with mock.patch.object(app, "_remote_result_is_current", return_value=True), \
                    mock.patch.object(app.brand_manager, "save"):
                app._apply_brand_profile(app.brand)
            app._update_time_displays()
            self.assertEqual(app.update_lbl.cget("text"), message)
            self.assertTrue(app.update_lbl.winfo_manager())
            self.assertIs(app.pending_update, info)

    def test_smallest_view_keeps_primary_action_and_longest_rhythm_reachable(self):
        from test_settings_viewport import rectangle, settle, visible_rectangle

        with status_app(screen=(800, 600), scale=2) as app:
            settle(app.root, 0.4)
            self.assertEqual(visible_rectangle(app.status_greeting_lbl), rectangle(app.status_greeting_lbl))
            greeting_text = app.status_greeting_lbl._label
            self.assertLessEqual(greeting_text.winfo_reqwidth(), greeting_text.winfo_width() + 1)
            self.assertEqual(visible_rectangle(app.start_btn), rectangle(app.start_btn))
            app.start_timer(show_choice_dialog=False)
            settle(app.root)
            self.assertEqual(visible_rectangle(app.force_break_btn), rectangle(app.force_break_btn))
            canvas = app.status_scroll._parent_canvas
            region = tuple(float(value) for value in canvas.cget("scrollregion").split())
            stop_offset = canvas.canvasy(app.stop_btn.winfo_rooty() - canvas.winfo_rooty())
            canvas.yview_moveto(max(0, stop_offset - 4) / region[3])
            settle(app.root)
            self.assertEqual(visible_rectangle(app.stop_btn), rectangle(app.stop_btn))
            label = ui.PRESET_LABELS["bhp_60_5"]
            app.preset_menu._dropdown_callback(label)
            settle(app.root)
            self.assertEqual(app.preset_menu_var.get(), label)
            self.assertEqual(app.config["presets"]["active"], "bhp_60_5")
            text = app.preset_menu._text_label
            self.assertLessEqual(text.winfo_reqwidth(), text.winfo_width() + 1)
            app.status_scroll._parent_canvas.yview_moveto(1)
            settle(app.root)
            self.assertEqual(visible_rectangle(app.preset_menu), rectangle(app.preset_menu))
