from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from breakkeeper.brand_profile import BrandProfile, DEFAULT_BRAND
from breakkeeper.ui import BreakEnforcerApp


class ImmediateThread:
    def __init__(self, *, target, daemon):
        self.target = target

    def start(self):
        self.target()


class EditableText:
    def __init__(self):
        self.value = ""

    def get(self, *_args):
        return self.value

    def delete(self, *_args):
        self.value = ""

    def insert(self, _index, value):
        self.value = value

    def configure(self, **_kwargs):
        pass


class SharePreparationTests(unittest.TestCase):
    def setUp(self):
        self.app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        self.app.root = Mock()
        self.app.root.after.side_effect = lambda _delay, callback: setattr(self, "poll", callback)
        self.app.stats = Mock()
        self.app.stats.snapshot.return_value = {"weekly": {}}
        self.app.stats.save_error = ""
        self.app.brand = BrandProfile(DEFAULT_BRAND.copy())
        self.app.share_status_lbl = Mock()
        self.app.share_textbox = Mock()
        self.app._resize_share_preview = Mock()
        self.app._closing = False
        self.app._read_only_profile = False

    def test_idle_preparation_only_runs_for_current_visible_share_view(self):
        app = self.app
        app.tabview = Mock()
        app.stats_view_var = Mock()
        app._start_share_prepare = Mock()
        for closing, main, sub in ((False, "Statystyki", "Przegląd"),
                                    (False, "Statystyki", "Osiągnięcia"),
                                    (False, "Status", "Udostępnij"),
                                    (True, "Statystyki", "Udostępnij")):
            app._closing = closing
            app.tabview.get.return_value = main
            app.stats_view_var.get.return_value = sub
            app._prepare_visible_share()
            app._start_share_prepare.assert_not_called()
        app._closing = False
        app.tabview.get.return_value = "Statystyki"
        app.stats_view_var.get.return_value = "Udostępnij"
        app._prepare_visible_share()
        app._start_share_prepare.assert_called_once_with()

    def test_platform_opens_before_render_and_copies_exact_png_after_poll(self):
        from breakkeeper.content_loader import load_ui_strings
        app = self.app
        app.ui_text = load_ui_strings("pl")
        app.root.winfo_id.return_value = 321
        app.share_textbox = EditableText()
        app.share_textbox.value = "Mój opis"
        app._share_generated_text = "inny tekst"
        events = []
        with TemporaryDirectory() as folder, \
             patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
             patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", side_effect=lambda *args: events.append("render") or Image.new("RGB", (10, 10), "red")), \
             patch("breakkeeper.share_view.webbrowser.open", side_effect=lambda url: events.append("browser") or True), \
             patch("breakkeeper.share_view.copy_image_to_clipboard", return_value=True) as clipboard:
            app._share_to_platform("Facebook")
            self.assertEqual(events, ["browser", "render"])
            clipboard.assert_not_called()
            self.poll()
            clipboard.assert_called_once_with(app._share_image_path, owner_hwnd=321)
            with Image.open(app._share_image_path) as image:
                self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))
            self.assertEqual(app.share_textbox.value, "Mój opis")
            self.assertIn("Ctrl+V", app.share_status_lbl.configure.call_args.kwargs["text"])

    def test_click_waits_for_result_and_uses_frozen_snapshot(self):
        action = Mock()
        image = Image.new("RGB", (20, 20))
        with TemporaryDirectory() as folder, \
             patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
             patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", return_value=image) as render:
            self.app._queue_share_action(action)
            action.assert_not_called()
            self.assertIn("_share_week_key", render.call_args.args[0])
            self.poll()
            action.assert_called_once_with()
            self.assertTrue(self.app._share_image_path.is_file())
            self.assertEqual(self.app._share_ready_snapshot, render.call_args.args[0])

    def test_closed_window_or_obsolete_generation_discards_result(self):
        for reason in ("closing", "generation"):
            with self.subTest(reason=reason), TemporaryDirectory() as folder, \
                 patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
                 patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
                 patch("breakkeeper.share_view.render_share_card", return_value=Image.new("RGB", (10, 10))):
                app = self.app
                app._closing = False
                app._share_pending_snapshot = None
                action = Mock()
                app._queue_share_action(action)
                if reason == "closing":
                    app._closing = True
                else:
                    app._share_generation += 1
                self.poll()
                action.assert_not_called()
                self.assertEqual(list(Path(folder).iterdir()), [])

    def test_background_preparation_does_not_create_a_file_until_action(self):
        with TemporaryDirectory() as folder, \
             patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
             patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", return_value=Image.new("RGB", (10, 10))):
            self.app._start_share_prepare()
            self.poll()
            self.assertEqual(list(Path(folder).iterdir()), [])
            action = Mock()
            self.app._queue_share_action(action)
            action.assert_called_once_with()
            self.assertTrue(self.app._share_image_path.is_file())

    def test_counter_tracks_only_successfully_materialized_png(self):
        app = self.app
        action = Mock()
        with TemporaryDirectory() as folder, \
             patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
             patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", return_value=Image.new("RGB", (10, 10))) as render:
            app._start_share_prepare()
            self.poll()
            app.stats.mark_share_exported.assert_not_called()
            app._queue_share_action(action)
            self.assertTrue(app._share_image_path.is_file())
            app.stats.mark_share_exported.assert_called_once_with()
            app.stats.snapshot.return_value = {"weekly": {}, "exported_share_cards": 1}
            app._queue_share_action(action)
            self.assertEqual(render.call_count, 1)
            self.assertEqual(action.call_count, 2)
            app.stats.mark_share_exported.assert_called_once_with()

    def test_pending_counter_change_does_not_restart_render(self):
        app = self.app
        app.stats.snapshot.return_value = {"weekly": {}, "exported_share_cards": 0}
        action = Mock()
        with TemporaryDirectory() as folder, \
             patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
             patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", return_value=Image.new("RGB", (10, 10))) as render:
            app._queue_share_action(action)
            app.stats.snapshot.return_value = {"weekly": {}, "exported_share_cards": 1}
            app._queue_share_action(action)
            self.poll()
            self.assertEqual(render.call_count, 1)
            action.assert_called_once_with()
            self.assertIsNone(app._share_pending_snapshot)

    def test_png_write_failure_does_not_increment_or_run_action(self):
        action = Mock()
        with TemporaryDirectory() as folder, \
             patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
             patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", return_value=Image.new("RGB", (10, 10))), \
             patch.object(Path, "write_bytes", side_effect=OSError("write failed")), \
             patch("breakkeeper.share_view.log_error"):
            self.app._queue_share_action(action)
            self.poll()
        action.assert_not_called()
        self.app.stats.mark_share_exported.assert_not_called()
        self.assertIn("Nie udało się zapisać", self.app.share_status_lbl.configure.call_args.kwargs["text"])

    def test_counter_failures_do_not_stop_action_and_remain_visible(self):
        for failure in ("exception", "save_error"):
            with self.subTest(failure=failure), TemporaryDirectory() as folder:
                app = self.app
                app._share_ready_snapshot = None
                app._share_pending_snapshot = None
                app._share_image_path = None
                app.stats.save_error = ""
                def mark():
                    if failure == "exception":
                        raise OSError("counter write failed")
                    app.stats.save_error = "counter write failed"
                app.stats.mark_share_exported.side_effect = mark
                app.share_status_lbl.cget.return_value = "Obraz skopiowany."
                action = Mock()
                with patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
                     patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
                     patch("breakkeeper.share_view.render_share_card", return_value=Image.new("RGB", (10, 10))), \
                     patch("breakkeeper.share_view.log_error"):
                    app._queue_share_action(action)
                    self.poll()
                action.assert_called_once_with()
                self.assertTrue(app._share_image_path.is_file())
                self.assertIn("licznik", app.share_status_lbl.configure.call_args.kwargs["text"])

    def test_new_snapshot_updates_preview_at_unchanged_width(self):
        app = self.app
        app._resize_share_preview = BreakEnforcerApp._resize_share_preview.__get__(app)
        app.share_preview_lbl = Mock()
        app.share_preview_lbl.winfo_width.return_value = 500
        first = Image.new("RGB", (10, 10), "red")
        second = Image.new("RGB", (10, 10), "blue")
        with patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", side_effect=[first, second]), \
             patch("breakkeeper.share_view.ctk.ScalingTracker.get_widget_scaling", return_value=1), \
             patch("breakkeeper.share_view.ctk.CTkImage") as image_factory:
            app._start_share_prepare()
            self.poll()
            app.stats.snapshot.return_value = {"weekly": {}, "total_breaks_completed": 1}
            app._start_share_prepare()
            self.poll()
        self.assertEqual(image_factory.call_count, 2)
        self.assertIs(image_factory.call_args_list[0].kwargs["light_image"], first)
        self.assertIs(image_factory.call_args_list[1].kwargs["light_image"], second)
        self.assertEqual(app.share_preview_lbl.configure.call_count, 2)

    def test_preview_failure_keeps_png_text_and_runs_pending_action(self):
        app = self.app
        app._resize_share_preview = BreakEnforcerApp._resize_share_preview.__get__(app)
        app.share_textbox = EditableText()
        app.share_preview_lbl = Mock()
        app.share_preview_lbl.winfo_width.return_value = 500
        old_preview = object()
        app._share_preview_image = old_preview
        app._share_preview_width = 420
        app.share_status_lbl.cget.return_value = "Obraz skopiowany."
        action = Mock()
        with TemporaryDirectory() as folder, \
             patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
             patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", return_value=Image.new("RGB", (10, 10), "red")), \
             patch("breakkeeper.share_view.ctk.ScalingTracker.get_widget_scaling", return_value=1), \
             patch("breakkeeper.share_view.ctk.CTkImage", side_effect=OSError("preview failed")), \
             patch("breakkeeper.share_view.log_error") as log:
            app._queue_share_action(action)
            before = app.share_textbox.value
            self.poll()
            action.assert_called_once_with()
            self.assertEqual(app.share_textbox.value, before)
            with Image.open(app._share_image_path) as image:
                self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))
            self.assertIs(app._share_preview_image, old_preview)
            self.assertEqual(app._share_preview_width, 420)
            self.assertIn("podgląd", app.share_status_lbl.configure.call_args.kwargs["text"])
            log.assert_called()

    def test_configure_preview_failure_allows_retry_at_unchanged_width(self):
        app = self.app
        app._resize_share_preview = BreakEnforcerApp._resize_share_preview.__get__(app)
        app._share_preview_pil = Image.new("RGB", (10, 10))
        app._share_preview_source = Image.new("RGB", (10, 10), "blue")
        app._share_preview_image = old_preview = object()
        app._share_preview_width = 500
        app.share_preview_lbl = Mock()
        app.share_preview_lbl.winfo_width.return_value = 500
        with patch("breakkeeper.share_view.ctk.ScalingTracker.get_widget_scaling", return_value=1), \
             patch("breakkeeper.share_view.ctk.CTkImage", side_effect=[OSError("preview failed"), object()]), \
             patch("breakkeeper.share_view.log_error") as log:
            app._resize_share_preview(Mock())
            self.assertIs(app._share_preview_image, old_preview)
            self.assertEqual(app._share_preview_width, 500)
            self.assertIn("podgląd", app.share_status_lbl.configure.call_args.kwargs["text"])
            log.assert_called()
            app._resize_share_preview(Mock())
            self.assertEqual(app._share_preview_width, 500)
            self.assertIsNot(app._share_preview_image, old_preview)
            self.assertIs(app._share_preview_source, app._share_preview_pil)

    def test_snapshot_refresh_preserves_edited_text_and_pending_action(self):
        app = self.app
        app.share_textbox = EditableText()
        action = Mock()
        callbacks = []
        app.root.after.side_effect = lambda _delay, callback: callbacks.append(callback)
        with TemporaryDirectory() as folder, \
             patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
             patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", side_effect=[Image.new("RGB", (10, 10)), Image.new("RGB", (10, 10))]):
            app._queue_share_action(action)
            app.share_textbox.value = "Mój własny opis"
            app.stats.snapshot.return_value = {"weekly": {}, "total_breaks_completed": 1}
            app._start_share_prepare()
            callbacks[0]()
            action.assert_not_called()
            callbacks[1]()
            action.assert_called_once_with()
            self.assertEqual(app.share_textbox.value, "Mój własny opis")
            self.assertEqual(app._share_ready_snapshot["total_breaks_completed"], 1)

    def test_randomized_generated_text_refreshes_for_new_snapshot(self):
        app = self.app
        app.share_textbox = EditableText()
        app.stats.snapshot.return_value = {"total_breaks_completed": 1}
        with patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", return_value=Image.new("RGB", (10, 10))), \
             patch("breakkeeper.share_view.next_share_template", return_value="alternate"), \
             patch("breakkeeper.share_view.build_share_text", side_effect=lambda snapshot, _brand, template: f"{template}:{snapshot['total_breaks_completed']}"):
            app._start_share_prepare()
            self.poll()
            app._randomize_share_text()
            self.assertEqual(app.share_textbox.value, "alternate:1")
            app.stats.snapshot.return_value = {"total_breaks_completed": 2}
            app._start_share_prepare()
            self.poll()
            self.assertEqual(app.share_textbox.value, "alternate:2")

    def test_reset_discards_pending_intent_and_old_text_and_image(self):
        app = self.app
        app.share_textbox = EditableText()
        app.share_preview_lbl = Mock()
        app.stats_view_var = Mock()
        app.stats_view_var.get.return_value = "Udostępnij"
        app._main_view_ready = Mock(return_value=True)
        app._refresh_stats_labels = Mock()
        app.stats.snapshot.return_value = {"total_breaks_completed": 5}
        app.stats.reset.side_effect = lambda: setattr(app.stats.snapshot, "return_value", {"total_breaks_completed": 0})
        callbacks = []
        app.root.after.side_effect = lambda _delay, callback: callbacks.append(callback)
        action = Mock()
        with TemporaryDirectory() as folder, \
             patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
             patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", side_effect=[Image.new("RGB", (10, 10), "red"), Image.new("RGB", (10, 10), "blue")]), \
             patch("breakkeeper.share_view.build_share_text", side_effect=lambda snapshot, _brand, template: f"{template}:{snapshot['total_breaks_completed']}"):
            app._queue_share_action(action)
            app._share_template = "alternate"
            app.reset_stats()
            callbacks[0]()
            action.assert_not_called()
            self.assertIsNone(app._share_image_path)
            self.assertIsNone(app._share_png_bytes)
            callbacks[1]()
            self.assertEqual(app.share_textbox.value, "default:0")
            app._queue_share_action(action)
            action.assert_called_once_with()
            with Image.open(app._share_image_path) as image:
                self.assertEqual(image.getpixel((0, 0)), (0, 0, 255))

    def test_failed_render_does_not_run_intent_and_allows_retry(self):
        action = Mock()
        with patch("breakkeeper.share_view.threading.Thread", ImmediateThread), \
             patch("breakkeeper.share_view.render_share_card", side_effect=ValueError("bad image")), \
             patch("breakkeeper.share_view.log_error"):
            self.app._queue_share_action(action)
            self.poll()
        action.assert_not_called()
        self.assertIsNone(self.app._share_pending_snapshot)
        self.assertIn("Spróbuj ponownie", self.app.share_status_lbl.configure.call_args.kwargs["text"])
