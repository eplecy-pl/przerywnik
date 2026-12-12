"""Visible ancestor intersections defend the settings viewport at constructor size."""
from contextlib import contextmanager
from copy import deepcopy
import socket
import time
from unittest import TestCase, mock

import customtkinter as ctk
from breakkeeper.brand_profile import BrandProfile, DEFAULT_BRAND
from breakkeeper.config import validate_config
from breakkeeper.presets import apply_preset
from breakkeeper.stats_store import DEFAULT_STATS
from breakkeeper.ui import BreakEnforcerApp
from breakkeeper.ui_palette import SettingsText, navigation_focus_allowed
from breakkeeper import window_placement as placement

CASES = (((1366, 768), 1), ((1366, 768), 1.25), ((1366, 768), 1.5),
         ((1366, 768), 2), ((800, 600), 1), ((800, 600), 2))


def settle(root, seconds=0.16):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.005)


def rectangle(widget):
    x, y = widget.winfo_rootx(), widget.winfo_rooty()
    return (x, y, x + widget.winfo_width(), y + widget.winfo_height())


def visible_rectangle(widget):
    """Intersect the actual selected canvas/control with every mapped ancestor."""
    left, top, right, bottom = rectangle(widget)
    node = widget
    while node is not None:
        if not node.winfo_ismapped():
            return (0, 0, 0, 0)
        x1, y1, x2, y2 = rectangle(node)
        left, top = max(left, x1), max(top, y1)
        right, bottom = min(right, x2), min(bottom, y2)
        node = getattr(node, "master", None)
    return (left, top, max(left, right), max(top, bottom))


def scroll_control_into_view(app, frame, control):
    """Find a nested control in the real scroll region, rather than its row."""
    canvas = frame._parent_canvas
    region = tuple(float(value) for value in canvas.cget("scrollregion").split())
    offset = canvas.canvasy(control.winfo_rooty() - canvas.winfo_rooty())
    canvas.yview_moveto(max(0, offset - 4) / max(1, region[3]))
    app.root.update()


@contextmanager
def settings_app(screen, scale, theme):
    config = validate_config({"onboarding": {"completed": True},
                              "appearance": {"app_theme": theme.lower()}})
    apply_preset(config, "bhp_60_5")
    brand = deepcopy(DEFAULT_BRAND)
    brand["app_version"] = "1.0.0-beta.12"
    raw = deepcopy(DEFAULT_STATS)
    raw["newly_unlocked_ids"] = ()
    store = mock.Mock(snapshot=mock.Mock(return_value=raw), save_error=False, recovery_path=None)
    manager = mock.Mock(load=mock.Mock(return_value=config), save_error=False, recovery_path=None, read_only=True)
    manager.save = mock.Mock(side_effect=PermissionError("synthetic denied write"))
    forbidden = mock.Mock(side_effect=AssertionError("No external effects during layout QA"))
    original = ctk.CTk.__init__
    bounds = placement.Rect(0, 0, screen[0], screen[1])
    work = placement.Rect(0, 0, screen[0], screen[1] - 40)
    monitors = [placement.WorkArea("QA", bounds, work, round(96 * scale), True)]

    def hidden(root, *args, **kwargs):
        original(root, *args, **kwargs)
        root.withdraw()

    app = None
    with mock.patch.object(ctk.CTk, "__init__", hidden), mock.patch.object(ctk.CTk, "winfo_screenwidth", return_value=screen[0]), mock.patch.object(ctk.CTk, "winfo_screenheight", return_value=screen[1]), mock.patch.object(placement, "get_work_areas", return_value=monitors), mock.patch("breakkeeper.ui.ConfigManager", return_value=manager), mock.patch("breakkeeper.ui.StatsStore", return_value=store), mock.patch("breakkeeper.ui.BrandProfileManager.load", return_value=BrandProfile(brand)), mock.patch.object(socket.socket, "connect", forbidden), mock.patch("breakkeeper.ui.log_error"):
        try:
            ctk.set_widget_scaling(scale)
            ctk.set_window_scaling(scale)
            app = BreakEnforcerApp(enable_tray=False, enable_background_services=False,
                                   enable_runtime_callbacks=False, read_only_profile=True)
            app._build_settings_tab()
            app.root.attributes("-alpha", 0)
            app.root.deiconify()
            app.root.lower()
            # Select settings directly: never construct the lazy stats page.
            app._select_tab_immediately(app.tabview, "Ustawienia")
            settle(app.root, 0.7)
            if not app.root.winfo_ismapped():
                app.root.deiconify()
                settle(app.root, 0.15)
            window_state = (app.root.state(), app.root.winfo_viewable(), app.root.winfo_geometry())
            assert window_state[0] == "normal" and window_state[1], ("Settings fixture is not visible", window_state)
            assert app.root.winfo_width() > 100 and app.root.winfo_height() > 100, window_state
            yield app, config, manager, forbidden
        finally:
            if app is not None:
                app._closing = True
                for job in app.root.tk.call("after", "info"):
                    app.root.tk.call("after", "cancel", job)
                app.root.destroy()
            ctk.set_widget_scaling(1)
            ctk.set_window_scaling(1)


def set_feedback_state(app, state):
    if state == "clean":
        app._settings_feedback("")
    elif state == "dirty":
        app.sound_var.set(not app.sound_var.get())
    elif state == "error":
        app._read_only_profile = False
        try:
            assert app.save_settings() is False
        finally:
            app._read_only_profile = True
    elif state == "success":
        # Display-only successful feedback; no actual save is performed.
        app._settings_feedback("Zapisano zmiany.")
    settle(app.root)


def sections(app):
    for name, group in app._settings_nav_specs:
        app.open_settings_section(name)
        app.root.update()
        frame = app._settings_sections[group]
        panel = app._settings_nav_panels[name]
        assert panel.winfo_ismapped(), name
        assert all(not other.winfo_ismapped() for key, other in app._settings_nav_panels.items()
                   if key != name and app._settings_nav_panel_tabs[key] == group)
        yield name, frame, panel


class SettingsViewportTests(TestCase):
    def test_constructor_settings_pages_remain_visible_with_feedback(self):
        for theme in ("Light", "Dark"):
            for screen, scale in CASES:
                with settings_app(screen, scale, theme) as (app, config, manager, forbidden):
                    before = deepcopy(config)
                    self.assertFalse(hasattr(app, "stats_content"))
                    self.assertEqual(app.preview_state_menu.cget("values"), ["W trakcie", "Po ukończeniu"])
                    self.assertIn("1.0.0-beta.12", app._header_link.cget("text"))
                    for state in ("clean", "dirty", "error", "success"):
                        set_feedback_state(app, state)
                        if state in ("error", "success"):
                            self.assertTrue(app.settings_feedback_lbl.cget("text"))
                            self.assertEqual(visible_rectangle(app.settings_feedback_lbl), rectangle(app.settings_feedback_lbl))
                            self.assertGreater(app.settings_feedback_lbl.winfo_height(), 20)
                        else:
                            self.assertEqual(app.settings_feedback_lbl.cget("text"), "")
                        self.assertEqual(app.settings_dirty_lbl.cget("text"),
                                         "Masz niezapisane zmiany" if app.settings_dirty() else "")
                        for name, frame, panel in sections(app):
                            with self.subTest(theme=theme, screen=screen, scale=scale, feedback=state, page=name):
                                canvas = frame._parent_canvas
                                self.assertEqual(frame.winfo_manager(), "canvas")
                                self.assertTrue(any(canvas.type(item) == "window" and canvas.itemcget(item, "window") == str(frame) for item in canvas.find_all()))
                                left, top, right, bottom = visible_rectangle(canvas)
                                self.assertGreaterEqual(right - left, 240)
                                self.assertGreaterEqual(bottom - top, 80)
                                self.assertLessEqual(app.root.winfo_width(), screen[0])
                                self.assertLessEqual(app.root.winfo_height() + 40, screen[1])
                                if app.settings_dirty():
                                    self.assertTrue(app.settings_dirty_lbl.winfo_manager())
                                    self.assertEqual(visible_rectangle(app.settings_dirty_lbl), rectangle(app.settings_dirty_lbl))
                                else:
                                    self.assertFalse(app.settings_dirty_lbl.winfo_manager())
                                for control in (app.save_settings_btn,
                                                app._header_logo_label, app._header_title_label, app._header_link):
                                    self.assertEqual(visible_rectangle(control), rectangle(control))
                                    if isinstance(control, ctk.CTkLabel) and control.cget("text"):
                                        self.assertLessEqual(control._label.winfo_reqwidth(), control._label.winfo_width() + 1)
                                    if isinstance(control, ctk.CTkButton):
                                        self.assertLessEqual(control._text_label.winfo_reqwidth(), control._text_label.winfo_width() + 1)
                                self.assertEqual(navigation_focus_allowed(app.preview_state_menu), name == "Ekran przerwy")
                                self.assertEqual(navigation_focus_allowed(app.preview_btn), name == "Ekran przerwy")
                                if name == "Ekran przerwy":
                                    self.assertIs(app.preview_btn.master, panel)
                                    self.assertIs(app.settings_preview_options.master, panel)
                                    for control in (app.preview_state_menu, app.preview_btn):
                                        scroll_control_into_view(app, frame, control)
                                        self.assertEqual(visible_rectangle(control), rectangle(control))
                                        self.assertEqual(visible_rectangle(app.save_settings_btn), rectangle(app.save_settings_btn))
                                # Settings entries live in labelled rows. Ensure
                                # the real field is reachable, not just its row.
                                for row in panel.winfo_children():
                                    fields = [child for child in row.winfo_children() if isinstance(child, ctk.CTkEntry)]
                                    for field in fields:
                                        scroll_control_into_view(app, frame, field)
                                        self.assertEqual(visible_rectangle(field), rectangle(field))
                                        self.assertLessEqual(field.winfo_width(), row.winfo_width())
                                        for caption in row.winfo_children():
                                            if isinstance(caption, (ctk.CTkLabel, SettingsText)):
                                                self.assertLessEqual(caption._label.winfo_reqwidth(), caption._label.winfo_width() + 1)
                                canvas.yview_moveto(1)
                                app.root.update()
                                if frame.winfo_height() > canvas.winfo_height() + 1:
                                    self.assertGreater(canvas.yview()[0], 0)
                                self.assertAlmostEqual(canvas.yview()[1], 1, places=2)
                                endpoint = next(child for child in reversed(panel.winfo_children()) if child.winfo_manager())
                                end = rectangle(endpoint)
                                self.assertLessEqual(end[3], visible_rectangle(canvas)[3] + 2)
                                self.assertGreater(min(end[3], bottom) - max(end[1], top), 0)
                                controls = (ctk.CTkButton, ctk.CTkSwitch, ctk.CTkOptionMenu, ctk.CTkEntry, ctk.CTkCheckBox)
                                def visit(parent):
                                    for child in parent.winfo_children():
                                        if child.winfo_ismapped():
                                            if isinstance(child, controls):
                                                yield child
                                            elif isinstance(child, ctk.CTkFrame):
                                                yield from visit(child)
                                last_control = list(visit(panel))[-1]
                                scroll_control_into_view(app, frame, last_control)
                                self.assertEqual(visible_rectangle(last_control), rectangle(last_control))
                    self.assertEqual(config, before)
                    forbidden.assert_not_called()
                    self.assertFalse(hasattr(app, "stats_content"))

    def test_resize_and_scale_roundtrip_preserves_canvas_and_compact_padding(self):
        with settings_app((1366, 768), 1, "Light") as (app, config, manager, forbidden):
            help_text = app.settings_profile_policy_lbl
            for theme, background in (("Dark", "#222a33"), ("Light", "#ffffff")):
                ctk.set_appearance_mode(theme)
                settle(app.root)
                self.assertEqual(help_text.tk.call(help_text._w, "cget", "-bg"), background)
                self.assertEqual(help_text._label.cget("bg"), background)
            app.sound_var.set(not app.sound_var.get())
            draft = app.sound_var.get()
            for scale, window_scale, size, compact in ((1, 1, "740x620", False), (2, 2, None, True), (2, 1, "740x620", True), (1, 2, None, False), (1, 1, "740x620", False)):
                ctk.set_widget_scaling(scale)
                ctk.set_window_scaling(window_scale)
                if size is not None:
                    app.root.geometry(size)
                settle(app.root, 1.3)
                self.assertLessEqual(app.root.winfo_height() + 40, 768)
                self.assertEqual(app.sound_var.get(), draft)
                self.assertEqual(app._compact_layout, compact)
                self.assertEqual(app.gui_wrapper.winfo_rootx() - app.root.winfo_rootx(), (8 if compact else 22) * scale)
                for name, frame, panel in sections(app):
                    settle(app.root)
                    self.assertEqual(frame.winfo_manager(), "canvas")
                    bounds = visible_rectangle(frame._parent_canvas)
                    self.assertGreater(bounds[3] - bounds[1], 80)
                    self.assertEqual(visible_rectangle(app.save_settings_btn), rectangle(app.save_settings_btn))
                    if name == "Ekran przerwy":
                        for control in (app.preview_state_menu, app.preview_btn):
                            scroll_control_into_view(app, frame, control)
                            self.assertEqual(visible_rectangle(control), rectangle(control))
                    else:
                        # Cached tabs remain mapped behind the selected tab;
                        # their controls must not participate in navigation.
                        self.assertFalse(navigation_focus_allowed(app.preview_btn))
                    frame._parent_canvas.yview_moveto(1)
                    settle(app.root)
                    self.assertAlmostEqual(frame._parent_canvas.yview()[1], 1, places=2)
            self.assertFalse(hasattr(app, "stats_content"))
            forbidden.assert_not_called()


    def test_status_messages_wrap_to_actual_width_and_remain_scrollable(self):
        for theme in ("Light", "Dark"):
            with settings_app((800, 600), 2, theme) as (app, config, manager, forbidden):
                app._select_tab_immediately(app.tabview, "Status")
                settle(app.root)
                self.assertEqual(app.root.state(), "normal", app.root.winfo_geometry())
                self.assertTrue(app.root.winfo_viewable(), app.root.winfo_geometry())
                labels = (app.timer_caption_lbl, app.status_lbl, app.update_lbl, app.stats_save_lbl)
                messages = ("Przerwa czeka na koniec prezentacji.",
                            "Nie udało się zapisać profilu. Dotychczasowy timer nadal działa; spróbuj ponownie.",
                            "Dostępna aktualizacja: v1.0.0-beta.12. Kliknij, żeby zobaczyć szczegóły.",
                            "Nie udało się zapisać statystyk. Historia pozostaje w pamięci; sprawdź uprawnienia do katalogu profilu.")
                for label, message in zip(labels, messages):
                    label.configure(text=message)
                app._set_status_feedback(text=messages[1])
                app.update_lbl.pack(fill="x", padx=12, pady=(4, 0))
                app.update_footer.grid(row=1, column=0, sticky="ew")
                app.stats_save_lbl.pack(fill="x", pady=(6, 0))
                settle(app.root)
                canvas = app.status_scroll._parent_canvas
                for label in labels:
                    with self.subTest(theme=theme, label=label.cget("text")):
                        self.assertGreater(label._label.winfo_width(), 100)
                        self.assertLessEqual(label._label.winfo_reqwidth(), label._label.winfo_width() + 1)
                        self.assertLessEqual(label._label.winfo_reqheight(), label._label.winfo_height() + 1)
                        region = tuple(float(v) for v in canvas.cget("scrollregion").split())
                        offset = canvas.canvasy(label.winfo_rooty() - canvas.winfo_rooty())
                        canvas.yview_moveto(max(0, offset - 4) / region[3])
                        settle(app.root)
                        self.assertEqual(visible_rectangle(label), rectangle(label))
                app._select_tab_immediately(app.tabview, "Ustawienia")
                app.open_settings_section("Ekran przerwy")
                settle(app.root)
                frame = app._settings_sections["Wygląd"]
                panel = app._settings_nav_panels["Ekran przerwy"]
                switch = next(w for w in panel.winfo_children() if isinstance(w, ctk.CTkSwitch)
                              and w.cget("text") == "Automatycznie wracaj do pracy po przerwie")
                scroll_control_into_view(app, frame, switch)
                self.assertEqual(visible_rectangle(switch), rectangle(switch))
                forbidden.assert_not_called()

    def test_settings_named_messages_and_switch_text_fit_actual_width(self):
        for theme in ("Light", "Dark"):
            with settings_app((800, 600), 2, theme) as (app, config, manager, forbidden):
                dynamic = (app.autorun_status_lbl, app.update_settings_status_lbl,
                           app.portable_status_lbl, app.update_result_lbl, app.telemetry_status_lbl)
                for label in dynamic:
                    label.configure(text="Nie udało się zakończyć operacji. Twoje ustawienia pozostają bez zmian. Sprawdź uprawnienia do katalogu profilu i spróbuj ponownie.")
                for page, frame, panel in sections(app):
                    settle(app.root)
                    for label in (app.background_hint_lbl, app.preview_hint_lbl, *dynamic):
                        if label.master is not panel:
                            continue
                        with self.subTest(theme=theme, page=page, text=label.cget("text")):
                            self.assertLessEqual(label._label.winfo_reqwidth(), label._label.winfo_width() + 1)
                            region = tuple(float(v) for v in frame._parent_canvas.cget("scrollregion").split())
                            frame._parent_canvas.yview_moveto(max(0, label.winfo_y() - 4) / region[3])
                            settle(app.root)
                            self.assertEqual(visible_rectangle(label), rectangle(label))
                    switches = [w for w in panel.winfo_children() if isinstance(w, ctk.CTkSwitch)
                                and w.cget("text") in ("Zaliczaj bezczynność jako przerwę (AFK)", "Automatycznie sprawdzaj nowe wersje")]
                    for switch in switches:
                        region = tuple(float(v) for v in frame._parent_canvas.cget("scrollregion").split())
                        frame._parent_canvas.yview_moveto(max(0, switch.winfo_y() - 4) / region[3])
                        settle(app.root)
                        self.assertEqual(visible_rectangle(switch), rectangle(switch))
                        self.assertLessEqual(switch._text_label.winfo_reqwidth(), switch._text_label.winfo_width() + 1)
                forbidden.assert_not_called()
