"""Real controls, private profile and fake timer clock; no five-minute sleep."""
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase, mock

import customtkinter as ctk

from breakkeeper import ui
from breakkeeper.timer_engine import TimerState
from test_status_panel import status_app
from test_settings_viewport import settle


@contextmanager
def break_session(app, size=(1920, 1080)):
    original = ui.tk.Toplevel.__init__
    def safe_window(window, *args, **kwargs):
        original(window, *args, **kwargs)
        window.withdraw()
        attributes = window.attributes
        window.attributes = lambda *args: attributes('-topmost', False) if args == ('-topmost', True) else attributes(*args)
        window.grab_set = lambda: None
        window.focus_force = lambda: None
    monitor = SimpleNamespace(width=size[0], height=size[1], x=0, y=0, is_primary=True)
    with mock.patch.object(ui.tk.Toplevel, '__init__', new=safe_window), \
            mock.patch('breakkeeper.break_view.get_safe_monitors', return_value=[monitor]), \
            mock.patch.object(app, '_schedule_break_refocus'), \
            mock.patch.object(app, '_schedule_tick'), \
            mock.patch.object(app, '_play_sound'), \
            mock.patch('breakkeeper.timer_controller.get_idle_seconds', return_value=0), \
            mock.patch('breakkeeper.timer_controller.is_foreground_window_fullscreen', return_value=False):
        try:
            yield monitor
        finally:
            app._close_break_windows()


def bounds(widget, window):
    return (widget.winfo_rootx() - window.winfo_rootx(),
            widget.winfo_rooty() - window.winfo_rooty(),
            widget.winfo_width(), widget.winfo_height())


def measure_controls(app, monitor):
    """Compare against the former single CTk button with unchanged metrics."""
    window = app.main_break_window
    window.deiconify()
    window.lower()
    settle(app.root, .1)
    metrics = ui.break_layout_metrics(monitor)
    reference = ctk.CTkButton(window, width=metrics['snooze_width'], height=metrics['snooze_height'])
    reference.place(relx=.98, rely=.025, anchor='ne')
    settle(app.root, .1)
    old_bounds = bounds(reference, window)
    reference.destroy()
    panel = app.break_action_btn
    assert bounds(panel, window) == old_bounds
    left, top, width, height = old_bounds
    controls = []
    for button in app.break_snooze_buttons:
        x, y, w, h = bounds(button, window)
        assert left <= x and y == top and x + w <= left + width and h == height
        assert button._text_label.winfo_reqwidth() <= button._text_label.winfo_width() + 1
        assert button._text_label.winfo_reqheight() <= button._text_label.winfo_height() + 1
        assert app._break_input_tag in button.bindtags()
        controls.append((x, y, w, h))
    assert controls[0][0] + controls[0][2] < controls[1][0]
    return {'old_bounds': old_bounds, 'new_bounds': bounds(panel, window), 'controls': controls}


class BreakSnoozeControlTests(TestCase):
    def test_passive_break_does_not_consume_unshown_quote_or_brand_nudge(self):
        for key in ("pass_through_break", "full_pass_through_break"):
            with self.subTest(mode=key), status_app() as app:
                app.config["behavior"][key] = True
                app.start_timer(show_choice_dialog=False)
                with mock.patch.object(app, "_select_primary_quote") as quote, \
                        mock.patch.object(app, "_select_brand_nudge") as brand, \
                        mock.patch.object(app, "_show_pass_through_break", return_value=True), \
                        mock.patch.object(app, "_show_full_passthrough_break", return_value=True), \
                        mock.patch.object(app, "_play_sound"):
                    app.trigger_break()
                quote.assert_not_called()
                brand.assert_not_called()
                self.assertIsNone(app.current_quote)
                self.assertIsNone(app.current_brand_nudge)
                app._close_break_windows()

    def test_custom_global_buttons_use_draft_preview_and_saved_runtime_values(self):
        for index, seconds in enumerate((45, 600)):
            with self.subTest(seconds=seconds), status_app() as app, break_session(app):
                app.snooze_short_var.set("45")
                app.snooze_long_var.set("10")
                before = deepcopy(app.config)
                stats = deepcopy(app.stats.snapshot())
                app.trigger_test_break()
                self.assertEqual(app._break_view_config['snooze_short_seconds'], 45)
                self.assertEqual(app._break_view_config['snooze_long_seconds'], 600)
                app.break_snooze_buttons[index].invoke()
                self.assertEqual(app.config, before)
                self.assertEqual(app.stats.snapshot(), stats)
                self.assertTrue(app.settings_dirty())
                self.assertTrue(app.save_settings())
                self.assertEqual(app.config_manager.load()['snooze_long_seconds'], 600)
                app.start_timer(show_choice_dialog=False)
                app.trigger_break()
                self.assertIn('45 s' if index == 0 else '10 min', app.break_snooze_buttons[index].cget('text'))
                app.break_snooze_buttons[index].invoke()
                self.assertEqual(app.timer_engine.remaining_seconds(), seconds)

    def test_controls_use_fixed_seconds_once_and_break_reappears_at_deadline(self):
        for index, duration in enumerate((30, 300)):
            with self.subTest(seconds=duration), status_app() as app, break_session(app):
                clock = SimpleNamespace(value=100.)
                app.timer_engine.clock = lambda: clock.value
                app.config['snooze_minutes'] = 7
                app.config['behavior']['flow_detection_enabled'] = True
                app.start_timer(show_choice_dialog=False)
                app.trigger_break()
                button = app.break_snooze_buttons[index]
                callback = button.cget('command')
                tips = [control._breakkeeper_tooltip for control in app.break_snooze_buttons]
                for tip in tips:
                    tip._schedule()
                button.invoke()
                callback()  # A queued duplicate of the same click cannot add another snooze.
                self.assertEqual(app.work_time_left, duration)
                self.assertEqual(app.timer_engine.remaining_seconds(), duration)
                self.assertEqual(app.stats.snapshot()['total_snoozes'], 1)
                self.assertEqual(app.stats.snapshot()['total_breaks_completed'], 0)
                self.assertEqual(app.stats.snapshot()['total_work_returns'], 0)
                self.assertFalse(app.is_break)
                self.assertFalse(app.break_windows)
                self.assertTrue(all(tip._after_id is None and tip._window is None for tip in tips))
                clock.value += duration - .01
                app._tick()
                self.assertFalse(app.is_break)
                clock.value += .01
                app._tick()
                self.assertTrue(app.is_break)
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_ACTIVE)
                self.assertEqual(app.stats.snapshot()['total_breaks_started'], 2)
                self.assertEqual(app.stats.snapshot()['total_snoozes'], 1)
                self.assertEqual(app.config['snooze_minutes'], 7)
                app._on_break_key('escape', True)
                self.assertEqual(app.timer_engine.remaining_seconds(), 300)
                clock.value += 300
                app._tick()
                self.assertTrue(app.is_break)  # Esc shares the fixed long deadline.
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
                self.assertEqual(app.stats.snapshot()['total_snoozes'], 2)

    def test_escape_keeps_configured_duration_and_ready_hides_both_controls(self):
        for size, scale in (((1920, 1080), 1), ((800, 600), 2)):
            with self.subTest(size=size, scale=scale), status_app(scale=scale) as app, break_session(app, size) as monitor:
                app.config['snooze_minutes'] = 7
                app.config['snooze_long_seconds'] = 420
                app.start_timer(show_choice_dialog=False)
                app.trigger_break()
                measure_controls(app, monitor)
                app._on_break_key('escape', True)
                settle(app.root, .35)
                self.assertFalse(app.is_break)
                self.assertGreaterEqual(app.timer_engine.remaining_seconds(), 419)
                self.assertLessEqual(app.timer_engine.remaining_seconds(), 420)
                self.assertEqual(app.stats.snapshot()['total_snoozes'], 1)
                app.trigger_break()
                panel, buttons = app.break_action_btn, app.break_snooze_buttons
                for button in buttons:
                    button._breakkeeper_tooltip._schedule()
                app._complete_break()
                settle(app.root, .1)
                self.assertFalse(panel.winfo_ismapped())
                self.assertTrue(all(not button.winfo_ismapped() for button in buttons))
                self.assertTrue(all(button._breakkeeper_tooltip._after_id is None for button in buttons))
                self.assertEqual(app.break_action_btn.cget('text'), 'Wracam do pracy')
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_READY)
                self.assertEqual(app.stats.snapshot()['total_snoozes'], 1)
                app._on_break_key('escape', True)
                app._on_break_key('escape', False)
                settle(app.root, app._break_double_click_ms() / 1000 + .15)
                self.assertFalse(app.is_break)
                self.assertEqual(app.timer_engine.state, TimerState.WORKING)
                self.assertEqual(app.stats.snapshot()['total_snoozes'], 1)

    def test_both_preview_buttons_restore_timer_without_stats_or_config_changes(self):
        with status_app() as app, break_session(app):
            clock = SimpleNamespace(value=100.)
            app.timer_engine.clock = lambda: clock.value
            app.start_timer(show_choice_dialog=False)
            app.timer_engine.start_work(600.25)
            app.preview_state_var.set('W trakcie')
            before_engine = app.timer_engine.snapshot()
            before_stats, before_config = app.stats.snapshot(), deepcopy(app.config)
            for index in (0, 1):
                app.trigger_test_break()
                self.assertTrue(app.is_test_break)
                app.break_snooze_buttons[index].invoke()
                self.assertFalse(app.is_break)
                self.assertEqual(app.timer_engine.snapshot(), before_engine)
                self.assertEqual(app.stats.snapshot(), before_stats)
                self.assertEqual(app.config, before_config)
            app.trigger_break()
            app.break_snooze_buttons[0].invoke()
            before_engine, before_stats = app.timer_engine.snapshot(), app.stats.snapshot()
            app.trigger_test_break()
            app.break_snooze_buttons[1].invoke()
            self.assertEqual(app.timer_engine.snapshot(), before_engine)
            self.assertEqual(app.stats.snapshot(), before_stats)
            clock.value += 30
            app._tick()
            self.assertTrue(app.is_break)  # Preview preserved the explicit deadline over Flow.
