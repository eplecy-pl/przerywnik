import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from breakkeeper.social_share import share_url
from breakkeeper.ui import BreakEnforcerApp


class SocialShareTests(unittest.TestCase):
    def test_x_receives_exact_displayed_text_and_no_local_file(self):
        text = "Przerwy: 3\nZażółć & https://example.org/"
        url = urlsplit(share_url("X", text))
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "x.com", "/intent/tweet"))
        self.assertEqual(parse_qs(url.query), {"text": [text]})

    def test_other_platforms_receive_no_stats_in_url(self):
        for platform in ("Facebook", "Instagram", "LinkedIn"):
            with self.subTest(platform=platform):
                self.assertNotIn("secret", share_url(platform, "secret"))

    def test_randomizing_changes_only_template_and_text(self):
        app = SimpleNamespace(_share_template="default", _share_image_path=object(),
                              _update_share_text=mock.Mock())
        image = app._share_image_path
        with mock.patch("breakkeeper.share_view.next_share_template", return_value="another"):
            BreakEnforcerApp._randomize_share_text(app)
        self.assertEqual(app._share_template, "another")
        self.assertIs(app._share_image_path, image)
        app._update_share_text.assert_called_once_with()

    def test_browser_failure_is_not_reported_as_shared(self):
        status = mock.Mock()
        app = SimpleNamespace(share_textbox=mock.Mock(), share_status_lbl=status)
        app.share_textbox.get.return_value = "opis"
        with mock.patch("breakkeeper.share_view.webbrowser.open", return_value=False):
            BreakEnforcerApp._share_to_platform(app, "X")
        self.assertIn("Nie udało się", status.configure.call_args.kwargs["text"])

    def test_browser_opens_before_pending_image_for_every_platform(self):
        from breakkeeper.content_loader import load_ui_strings
        for platform in ("Facebook", "Instagram", "X", "LinkedIn"):
            with self.subTest(platform=platform):
                events = []
                pending = []
                app = SimpleNamespace(share_textbox=mock.Mock(), share_status_lbl=mock.Mock(),
                    ui_text=load_ui_strings("pl"), root=mock.Mock(), _share_image_path=Path("card.png"),
                    _queue_share_action=lambda action: (events.append("queued"), pending.append(action)))
                app.root.winfo_id.return_value = 123
                app.share_textbox.get.return_value = "opis"
                with mock.patch("breakkeeper.share_view.webbrowser.open", side_effect=lambda url: events.append(url) or True), \
                     mock.patch("breakkeeper.share_view.copy_image_to_clipboard", side_effect=lambda *a, **kw: events.append("clipboard") or True) as copy:
                    BreakEnforcerApp._share_to_platform(app, platform)
                    self.assertEqual(events, [share_url(platform, "opis"), "queued"])
                    copy.assert_not_called()
                    pending.pop()()
                    copy.assert_called_once_with(Path("card.png"), owner_hwnd=123)
                    self.assertEqual(events[-1], "clipboard")
                    status = app.share_status_lbl.configure.call_args.kwargs["text"]
                    self.assertIn("Ctrl+V", status)
                    self.assertIn("Kopiuj tekst", status)
                    self.assertIn("Zapisz obraz", status)
                    app.share_textbox.delete.assert_not_called()

    def test_image_copy_failure_has_truthful_fallback(self):
        from breakkeeper.content_loader import load_ui_strings
        pending = []
        app = SimpleNamespace(share_textbox=mock.Mock(), share_status_lbl=mock.Mock(),
            ui_text=load_ui_strings("pl"), root=mock.Mock(), _share_image_path=Path("card.png"),
            _queue_share_action=pending.append)
        app.share_textbox.get.return_value = "opis"
        with mock.patch("breakkeeper.share_view.webbrowser.open", return_value=True), \
             mock.patch("breakkeeper.share_view.copy_image_to_clipboard", return_value=False):
            BreakEnforcerApp._share_to_platform(app, "Facebook")
            pending.pop()()
        status = app.share_status_lbl.configure.call_args.kwargs["text"]
        self.assertIn("Nie udało się skopiować obrazu", status)
        self.assertIn("Zapisz obraz", status)
        self.assertIn("Kopiuj tekst", status)
        self.assertNotIn("Obraz skopiowany", status)

    def test_launch_environment_failure_is_visible_and_does_not_change_text(self):
        app = SimpleNamespace(share_textbox=mock.Mock(), share_status_lbl=mock.Mock())
        app.share_textbox.get.return_value = "zachowany opis"
        with mock.patch("breakkeeper.share_view.external_launch_environment", side_effect=OSError("synthetic launch failure")), \
                mock.patch("breakkeeper.share_view.webbrowser.open") as browser, \
                mock.patch("breakkeeper.share_view.log_error"):
            BreakEnforcerApp._share_to_platform(app, "Facebook")
        browser.assert_not_called()
        app.share_textbox.delete.assert_not_called()
        self.assertIn("Nie udało się", app.share_status_lbl.configure.call_args.kwargs["text"])

    def test_long_x_text_prompts_before_opening_and_keeps_text(self):
        app = SimpleNamespace(share_textbox=mock.Mock(), share_status_lbl=mock.Mock(), root=mock.Mock(),
                              _messagebox=mock.Mock(return_value=False))
        app.share_textbox.get.return_value = "a" * 281
        with mock.patch("breakkeeper.share_view.webbrowser.open") as browser:
            BreakEnforcerApp._share_to_platform(app, "X")
        app._messagebox.assert_called_once()
        browser.assert_not_called()
        app.share_textbox.delete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
