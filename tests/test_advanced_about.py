"""About metadata and the colour draft without creating a desktop window."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase, mock

from breakkeeper.ui import BreakEnforcerApp


class AdvancedAboutTests(TestCase):
    def app(self):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.brand = SimpleNamespace(app_name="Przerywnik", app_version="1.2.3",
                                    project_url="https://example.invalid/project")
        app.root = mock.Mock()
        app.tabview = mock.Mock()
        return app

    def test_about_details_uses_current_version_and_actual_packaging_mode(self):
        app = self.app()
        for portable, description in ((True, "wersja przenośna (portable)"), (False, "instalacja Windows")):
            with self.subTest(portable=portable), mock.patch("breakkeeper.ui.is_portable_mode", return_value=portable):
                text = app._about_details()
                for value in (app.brand.app_name, app.brand.app_version, description, app.brand.project_url):
                    self.assertIn(value, text)
                self.assertIn("Strona aplikacji:", text)
                self.assertNotIn("projekt", text.lower())

    def test_cancelled_colour_picker_preserves_original_hex_without_draft_mutation(self):
        app = self.app()
        app.bg_color_var = mock.Mock(get=mock.Mock(return_value="#AABBCC"))
        with mock.patch("breakkeeper.ui.placement.centered_native_dialog", return_value=nullcontext()), \
                mock.patch("tkinter.colorchooser.askcolor", return_value=(None, None)) as picker:
            app.choose_break_color()
        self.assertEqual(picker.call_args.kwargs["color"], "#aabbcc")
        self.assertIs(picker.call_args.kwargs["parent"], app.root)
        app.bg_color_var.set.assert_not_called()

    def test_chosen_colour_changes_only_the_draft_and_invalid_input_has_safe_picker_default(self):
        app = self.app()
        app.bg_color_var = mock.Mock(get=mock.Mock(return_value="unfinished HEX"))
        app.config_manager = mock.Mock()
        with mock.patch("breakkeeper.ui.placement.centered_native_dialog", return_value=nullcontext()), \
                mock.patch("tkinter.colorchooser.askcolor", return_value=((1, 2, 3), "#010203")) as picker:
            app.choose_break_color()
        self.assertEqual(picker.call_args.kwargs["color"], "#050505")
        app.bg_color_var.set.assert_called_once_with("#010203")
        app.config_manager.save.assert_not_called()

    def test_existing_about_dialog_is_reused_without_switching_tabs(self):
        app = self.app()
        app._about_dialog = mock.Mock(winfo_exists=mock.Mock(return_value=True))
        with mock.patch("breakkeeper.ui.ctk.CTkToplevel") as create:
            app.show_about_dialog()
        create.assert_not_called()
        app._about_dialog.lift.assert_called_once()
        app.tabview.set.assert_not_called()

    def test_new_about_dialog_is_owned_centered_modal_and_keyboard_accessible(self):
        app = self.app()
        app._center_owned_dialog = mock.Mock()
        app._open_tracked_link = mock.Mock()
        dialog, project, contact, close = mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock()
        with mock.patch("breakkeeper.ui.ctk.CTkToplevel", return_value=dialog), \
                mock.patch("breakkeeper.ui.ctk.CTkLabel"), \
                mock.patch("breakkeeper.ui.ctk.CTkButton", side_effect=(project, contact, close)) as make_button, \
                mock.patch("breakkeeper.ui.apply_window_icon"):
            app.show_about_dialog()
        make_button.call_args_list[1].kwargs["command"]()
        self.assertEqual(make_button.call_args_list[0].kwargs["text"], "Otwórz stronę aplikacji")
        dialog.transient.assert_called_once_with(app.root)
        self.assertIs(dialog._center_grab_requested, True)
        app._center_owned_dialog.assert_called_once_with(dialog)
        self.assertIn("<Escape>", [call.args[0] for call in dialog.bind.call_args_list])
        for button in (project, contact, close):
            button._canvas.configure.assert_called_once_with(takefocus=True)
            self.assertEqual({call.args[0] for call in button.bind.call_args_list}, {"<Return>", "<space>"})
        close._canvas.focus_set.assert_called_once()
        app._open_tracked_link.assert_called_once_with("https://eplecy.pl/kontakt/", "about_contact")
        app.tabview.set.assert_not_called()

    def test_link_feedback_skips_destroyed_break_label_and_uses_live_status(self):
        app = self.app()
        stale = mock.Mock()
        stale.winfo_exists.return_value = False
        app.link_feedback_lbl = stale
        live = mock.Mock()
        live.winfo_exists.return_value = True
        app.status_lbl = live
        app._set_status_feedback = mock.Mock()
        app.is_break = False
        BreakEnforcerApp._set_link_feedback(app, "Otworzyłem stronę aplikacji w przeglądarce.")
        stale.config.assert_not_called()
        app._set_status_feedback.assert_called_once_with(text="Otworzyłem stronę aplikacji w przeglądarce.")
