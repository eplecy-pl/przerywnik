"""Real widgets on simulated monitors; no physical multi-monitor/DPI claim."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase, mock
import tkinter as tk

from breakkeeper import ui
from test_status_panel import status_app
from test_settings_viewport import settle


def visible_texts(window):
    result = []
    def visit(parent):
        for child in parent.winfo_children():
            if isinstance(child, tk.Label) and child.winfo_ismapped():
                text = child.cget("text")
                if text:
                    result.append(text)
            visit(child)
    visit(window)
    return result


def check_bottom_column(app, size):
    widgets = [widget for widget in (app.legal_lbl, app.space_hint_lbl, app.link_feedback_lbl)
               if widget is not None and widget.winfo_ismapped()]
    for widget in widgets:
        assert widget.cget("justify") == "left"
        assert widget.cget("anchor") == "w"
        assert widget.winfo_y() >= 0
        assert widget.winfo_y() + widget.winfo_height() <= size[1]
        assert widget.winfo_x() == app.legal_lbl.winfo_x()
        assert widget.winfo_reqheight() <= widget.winfo_height()
        assert widget.winfo_y() >= app.break_inst_lbl.winfo_y() + app.break_inst_lbl.winfo_height()
        footer = getattr(app, "_break_brand_footer", None)
        if footer is not None and footer.winfo_exists() and footer.master is app.main_break_window:
            assert widget.winfo_rootx() + widget.winfo_width() + 7 <= footer.winfo_rootx()
    ordered = sorted(widgets, key=lambda widget: widget.winfo_y())
    for above, below in zip(ordered, ordered[1:]):
        assert above.winfo_y() + above.winfo_height() + 7 <= below.winfo_y()


def exercise_auxiliary_layout(capture=None):
    records = []
    for size, scale in (((800, 600), 1), ((800, 600), 2), ((1920, 1080), 1), ((1920, 1080), 2)):
        for minimal in (False, True):
            with status_app(scale=scale) as app:
                app.root.withdraw()
                app.config["appearance"].update(show_timer=not minimal, show_space_hint=not minimal,
                                                show_brand_footer=not minimal)
                monitors = [SimpleNamespace(width=size[0], height=size[1], x=0, y=0, is_primary=False),
                            SimpleNamespace(width=size[0], height=size[1], x=0, y=0, is_primary=True)]
                original = tk.Toplevel.__init__
                def safe_window(window, *args, **kwargs):
                    original(window, *args, **kwargs)
                    window.withdraw()
                    attributes = window.attributes
                    window.attributes = lambda *values: attributes("-topmost", False) if values == ("-topmost", True) else attributes(*values)
                    window.grab_set = lambda: None
                    window.focus_force = lambda: None
                flagged = {"text": "Zmień pozycję i spójrz w dal.",
                           "requires_educational_disclaimer": True, "requires_mdr": True}
                choices = [dict(flagged), {"text": "Spójrz w dal.", "requires_educational_disclaimer": True},
                           {"text": "Zmień pozycję.", "requires_mdr": True}, {"text": "Spójrz w dal."}]
                app.is_running = True
                with mock.patch.object(ui.tk.Toplevel, "__init__", new=safe_window), \
                        mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=monitors), \
                        mock.patch.object(app, "_schedule_break_refocus"), \
                        mock.patch.object(app, "_play_sound"), \
                        mock.patch.object(app, "_select_primary_quote", side_effect=choices), \
                        mock.patch.object(app, "_select_brand_nudge", return_value=None):
                    try:
                        app.trigger_break()
                        auxiliary, main = app.break_windows
                        # Before the first paint, auxiliary has only its central message.
                        texts_before_map = [child.cget("text") for child in auxiliary.winfo_children()
                                            if isinstance(child, tk.Label) and child.cget("text")]
                        assert texts_before_map == ["Przerwa - odpocznij od ekranu"]
                        assert len(app._break_legal_labels) == 1
                        assert app._break_legal_labels[0].master is main
                        assert app._create_break_legal_label(auxiliary, monitors[0]) is None
                        for window in app.break_windows:
                            window.deiconify()
                            window.lower()
                        settle(app.root, .2)
                        representative = size == (1920, 1080) and scale == 1 and not minimal
                        for cycle in range(5):
                            assert visible_texts(auxiliary) == ["Przerwa - odpocznij od ekranu"]
                            if app.legal_lbl.cget("text"):
                                assert app.legal_lbl.winfo_ismapped()
                            check_bottom_column(app, size)
                            if cycle == 0 and representative and capture is not None:
                                capture(main, "main-active.png")
                                capture(auxiliary, "auxiliary-active.png")
                            if cycle < 4:
                                app.cycle_quote()
                                settle(app.root)
                        # Reintroduce the long combined disclaimer before READY.
                        app.current_quote = deepcopy(flagged)
                        app._render_current_quote()
                        app._set_link_feedback("Nie udało się otworzyć linku. Spróbuj ponownie.")
                        settle(app.root)
                        assert app.brand.copy("mdr_disclaimer") in app.legal_lbl.cget("text")
                        check_bottom_column(app, size)
                        assert visible_texts(auxiliary) == ["Przerwa - odpocznij od ekranu"]
                        app._complete_break()
                        settle(app.root)
                        assert not app.legal_lbl.winfo_ismapped()
                        assert not app.link_feedback_lbl.winfo_ismapped()
                        if app.space_hint_lbl is not None:
                            assert not app.space_hint_lbl.winfo_ismapped()
                        for ready in app._break_ready_elements:
                            assert "subtitle" not in ready
                            texts = visible_texts(ready["window"])
                            assert app._text("break_ready_description") not in texts
                            assert not any("Spacja" in text for text in texts)
                            assert ready["title"].cget("text") == app._text("break_ready_title")
                            for key in ("title", "action", "hint"):
                                widget = ready[key]
                                x, y = widget.winfo_rootx() - ready["window"].winfo_rootx(), widget.winfo_rooty() - ready["window"].winfo_rooty()
                                assert x >= 0 and y >= 0 and x + widget.winfo_width() <= size[0] and y + widget.winfo_height() <= size[1]
                        if representative and capture is not None:
                            capture(main, "main-ready.png")
                            capture(auxiliary, "auxiliary-ready.png")
                        old_quote = app.current_quote
                        app.cycle_quote()
                        app._render_legal()
                        assert app.current_quote is old_quote
                        assert not app.legal_lbl.winfo_ismapped()
                        records.append({"size": size, "ctk_scale": scale,
                                        "appearance": "minimal flags" if minimal else "classic flags",
                                        "auxiliary_frames_checked": 5, "active_to_ready": True})
                    finally:
                        app._close_break_windows()
    return records


class BreakAuxiliaryLayoutTests(TestCase):
    def test_ready_preserves_established_action_hint_and_logo_positions(self):
        # Native bounds for the centered title, return action and current keyboard hint.
        cases = (
            ((1920, 1080), 1, (760, 487, 400, 112), (713, 647, 494, 31),
             (1737, 985, 154, 79), 371),
            ((800, 600), 1, (264, 267, 272, 76), (232, 364, 336, 21),
             (679, 535, 109, 56), 198),
            ((800, 600), 2, (228, 259, 343, 96), (191, 382, 418, 26),
             (679, 535, 109, 56), 174),
        )
        for size, scale, action_box, hint_box, logo_box, title_y in cases:
            with self.subTest(size=size, scale=scale), status_app(scale=scale) as app:
                app.root.withdraw()
                app.is_break = True
                app.current_quote = {"text": "Spójrz w dal."}
                app.current_brand_nudge = app._rendered_brand_nudge = None
                app._break_legal_labels = []
                app._break_completion_labels = []
                app._break_ready_elements = []
                window = tk.Toplevel(app.root)
                window.withdraw()
                window.overrideredirect(True)
                window.geometry(f"{size[0]}x{size[1]}+0+0")
                app.break_windows = [window]
                monitor = SimpleNamespace(width=size[0], height=size[1], x=0, y=0, is_primary=True)
                try:
                    app._build_main_break_window(window, monitor)
                    app._break_ready_to_return = True
                    app._show_break_ready()
                    window.deiconify()
                    window.lower()
                    settle(app.root, .1)
                    item = app._break_ready_elements[0]
                    def bounds(widget):
                        return (widget.winfo_rootx() - window.winfo_rootx(),
                                widget.winfo_rooty() - window.winfo_rooty(),
                                widget.winfo_width(), widget.winfo_height())
                    self.assertEqual(bounds(item["action"]), action_box)
                    self.assertEqual(bounds(item["hint"]), hint_box)
                    self.assertEqual(bounds(app._break_brand_footer.winfo_children()[-1]), logo_box)
                    self.assertEqual(bounds(item["title"])[1], title_y)
                    self.assertLess(bounds(item["title"])[1] + item["title"].winfo_height(), action_box[1])
                    self.assertNotIn("subtitle", item)
                finally:
                    app._close_break_windows()

    def test_real_main_and_auxiliary_from_first_frame_through_cycles_and_ready(self):
        self.assertEqual(len(exercise_auxiliary_layout()), 8)
