from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def exercise_layout(output: Path | None = None) -> dict:
    """Real production widgets; generated events are tested in ready_input."""
    import ctypes
    import socket
    import tkinter as tk
    from types import SimpleNamespace
    from unittest import mock
    import customtkinter as ctk
    from PIL import ImageGrab
    from breakkeeper.ui import BreakEnforcerApp

    with mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
        app = BreakEnforcerApp(enable_tray=False, enable_background_services=False,
                               enable_runtime_callbacks=False, read_only_profile=True)
    root = app.root
    app._finish_view_build("Ustawienia")
    root.withdraw()
    for received in (False, True):
        app.checklist_received_var.set(received)
        with mock.patch.object(app, "_open_link_safe") as open_link:
            app.checklist_panel_btn.invoke()
        open_link.assert_called_once_with(app.brand.checklist_url)
        assert app.checklist_received_var.get() == received
        expected = app._text("checklist_panel_received_action" if received else "checklist_panel_action")
        assert app.checklist_panel_btn.cget("text") == expected
    records = []
    app.is_break = True
    app.is_test_break = False
    app._logo_image_refs = []
    app._background_refs = []
    app._break_legal_labels = []
    app._break_completion_labels = []
    app._set_tray_title = lambda *args: None
    app.current_brand_nudge = None
    app._rendered_brand_nudge = None
    app.quote_cycles_left = 3
    quotes = [quote for quote in app.quote_repo.local_quotes if app._primary_quote_allowed(quote)]
    short = min(quotes, key=lambda quote: len(quote["text"]))
    long = max(quotes, key=lambda quote: len(quote["text"]))

    def exercise_preview():
        from copy import deepcopy
        import hashlib
        from breakkeeper.timer_engine import TimerState
        profile = Path(os.environ["LOCALAPPDATA"])
        def disk():
            return {str(path.relative_to(profile)): hashlib.sha256(path.read_bytes()).hexdigest()
                    for path in profile.rglob("*") if path.is_file()}
        before = disk()
        stats = deepcopy(app.stats.data)
        config = deepcopy(app.config)
        clock = [100.]
        app.timer_engine.clock = lambda: clock[0]
        original_build = app._build_main_break_window
        def safe_build(window, monitor):
            window.withdraw()
            window.attributes("-topmost", False)
            window.grab_set = lambda: None
            window.focus_force = lambda: None
            original_build(window, monitor)
        monitor = SimpleNamespace(width=1366, height=768, x=0, y=0)
        app._read_only_profile = False
        checks = []
        with mock.patch.object(app, "_build_main_break_window", side_effect=safe_build), \
                mock.patch.object(app, "_schedule_break_refocus"), \
                mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=[monitor]), \
                mock.patch.object(app.quote_repo, "next_quote", side_effect=AssertionError("preview persisted rotation")), \
                mock.patch.object(app.quote_repo, "next_brand_nudge", side_effect=AssertionError("preview persisted material rotation")), \
                mock.patch.object(app.quote_repo, "set_tone", side_effect=AssertionError("preview changed tone")):
            for mode in ("W trakcie", "Po ukończeniu"):
                for state in (TimerState.WORKING, TimerState.AFK_PAUSED):
                    app.is_break = False
                    app.is_running = True
                    app.timer_engine.start_work(600.25)
                    if state == TimerState.AFK_PAUSED:
                        app.timer_engine.pause(state)
                        app._afk_start_time = clock[0]
                    saved = app.timer_engine.snapshot()
                    app.preview_state_var.set(mode)
                    app.trigger_test_break()
                    assert app.is_test_break and app.is_break, (mode, state)
                    if mode == "W trakcie":
                        seen = {app.current_quote["text"]}
                        for _ in range(2):
                            assert app.cycle_quote() == "break"
                            seen.add(app.current_quote["text"])
                        assert len(seen) > 1
                        assert app.current_brand_nudge is not None
                        app.snooze_break()
                    else:
                        assert app._break_ready_to_return
                        assert app.cycle_quote() == "break"
                        app.return_to_work()
                    assert not app.is_break and not app.is_test_break
                    assert app.timer_engine.snapshot() == saved
                    assert app.stats.data == stats
                    assert app.config == config
                    checks.append([mode, state.value])
        app._read_only_profile = True
        assert disk() == before, "preview changed synthetic profile files"
        return checks

    def rect(widget, window):
        return [widget.winfo_rootx() - window.winfo_rootx(),
                widget.winfo_rooty() - window.winfo_rooty(), widget.winfo_width(), widget.winfo_height()]

    def capture(window, name):
        if output is None:
            return
        output.mkdir(parents=True, exist_ok=True)
        root.update()
        hwnd = ctypes.windll.user32.GetAncestor(window.winfo_id(), 2)
        ctypes.windll.user32.SetWindowPos(hwnd, 1, 0, 0, window.winfo_width(), window.winfo_height(), 0x10)
        import time
        end = time.monotonic() + .2
        while time.monotonic() < end:
            root.update()
            time.sleep(.01)
        ctypes.windll.user32.RedrawWindow(hwnd, None, None, 0x185)
        ImageGrab.grab(window=hwnd).save(output / name)

    try:
        for scaling in (1., 1.25, 1.5, 2.):
            ctk.set_widget_scaling(scaling)
            for width, height in ((800, 600), (1366, 768), (1920, 1080), (2560, 1440), (3840, 2160)):
                window = tk.Toplevel(root)
                window.withdraw()
                window.overrideredirect(True)
                window.geometry(f"{width}x{height}+0+0")
                window.configure(bg=app._break_bg_color())
                window.grab_set = lambda: None
                window.focus_force = lambda: None
                app.break_windows = [window]
                app._break_ready_elements = []
                app._break_ready_to_return = False
                app.current_quote = short
                app._build_main_break_window(window, SimpleNamespace(width=width, height=height))
                window.deiconify()
                window.lower()
                root.update()
                fixed = None
                for variant, quote, material in (
                    ("short", short, None), ("long", long, None),
                    ("material", long, {"text": "Checklista Zdrowego Biurka: jedna zmiana na dziś.",
                                         "requires_educational_disclaimer": True}),
                    ("oversized-remote", {"text": "Bardzo długi zdalny tekst. " * 400,
                                          "_remote_quote": True}, None),
                ):
                    app.current_quote = quote
                    app.current_brand_nudge = material
                    app._render_current_quote()
                    app._render_current_brand_nudge()
                    app.break_time_left = 117
                    app.update_break_ui()
                    root.update()
                    elements = app._break_active_elements
                    geometry = {key: rect(elements[key], window) for key in (
                        "title", "quote_slot", "timer", "instruction", "material_slot")}
                    if fixed is None:
                        fixed = geometry
                    assert geometry == fixed, (scaling, width, variant, geometry, fixed)
                    for bounds in geometry.values():
                        x, y, w, h = bounds
                        assert x >= 0 and y >= 0 and x + w <= width and y + h <= height, bounds
                    assert app.quote_lbl.winfo_reqheight() <= app._break_quote_height
                    quote_bounds = rect(app.quote_lbl, window)
                    timer_bounds = rect(app.break_timer_lbl, window)
                    assert quote_bounds[1] + quote_bounds[3] <= timer_bounds[1], (scaling, width, quote_bounds, timer_bounds)
                    if variant == "oversized-remote":
                        assert not app.current_quote.get("_remote_quote")
                    records.append({"scaling": scaling, "size": [width, height],
                                    "variant": variant, "geometry": geometry,
                                    "space_hint": app.space_hint_lbl.cget("text") if app.space_hint_lbl else None})
                    if app.space_hint_lbl is not None:
                        assert app.space_hint_lbl.cget("text") == "Spacja: zmień myśl"
                    if variant == "long" and scaling in (1., 2.) and width in (800, 1920):
                        capture(window, f"active-{width}x{height}-{scaling}.png")
                app.current_quote = {"text": "Zmień pozycję i spójrz w dal.",
                                     "requires_educational_disclaimer": True, "requires_mdr": True}
                app._render_current_quote()
                root.update()
                legal = rect(app.legal_lbl, window)
                instruction = rect(app.break_inst_lbl, window)
                assert legal[1] >= instruction[1] + instruction[3]
                assert legal[1] + legal[3] <= height
                assert app.brand.copy("educational_disclaimer") in app.legal_lbl.cget("text")
                assert app.brand.copy("mdr_disclaimer") in app.legal_lbl.cget("text")
                if scaling == 2. and width == 800:
                    capture(window, "active-mdr-800x600-2.0.png")
                app._break_ready_to_return = True
                app._show_break_ready()
                root.update()
                ready = app._break_ready_elements[0]
                assert "subtitle" not in ready
                for key in ("title", "action", "hint"):
                    x, y, w, h = rect(ready[key], window)
                    assert x >= 0 and y >= 0 and x + w <= width and y + h <= height, (scaling, width, key, x, y, w, h)
                if scaling == 1. and width == 1920:
                    assert rect(ready["action"], window)[2:] == [400, 112]
                assert not app.break_timer_lbl.winfo_ismapped()
                assert not app.break_inst_lbl.winfo_ismapped()
                assert ready["hint"].cget("text") == app._text("break_ready_hint")
                assert "Spacja" not in ready["hint"].cget("text")
                assert not app.legal_lbl.winfo_ismapped()
                if scaling in (1., 2.) and width in (800, 1920):
                    capture(window, f"ready-{width}x{height}-{scaling}.png")
                app._close_break_windows()
                from copy import deepcopy
                saved_config = deepcopy(app.config)
                app.config["appearance"]["show_timer"] = False
                app.config["appearance"]["show_space_hint"] = False
                app.config["appearance"]["show_brand_footer"] = False
                app.config["appearance"]["show_checklist"] = False
                app.config["appearance"]["checklist_received"] = True
                app.config["content"].update(educational_materials_enabled=False,
                                              promotional_materials_enabled=False, remote_content_enabled=False)
                app.config["brand_ad_frequency"] = 0
                window = tk.Toplevel(root)
                window.withdraw()
                window.overrideredirect(True)
                window.geometry(f"{width}x{height}+0+0")
                window.configure(bg=app._break_bg_color())
                window.grab_set = lambda: None
                window.focus_force = lambda: None
                app.break_windows = [window]
                app._break_ready_to_return = False
                app._build_main_break_window(window, SimpleNamespace(width=width, height=height))
                window.deiconify()
                window.lower()
                root.update()
                assert app.break_timer_lbl is None
                assert app.space_hint_lbl is None
                assert not app._logo_image_refs
                assert app.brand.copy("mdr_disclaimer") in app.legal_lbl.cget("text")
                for key in ("title", "quote_slot", "instruction"):
                    assert rect(app._break_active_elements[key], window) == fixed[key], (
                        scaling, width, key, rect(app._break_active_elements[key], window), fixed[key])
                app._break_ready_to_return = True
                app._show_break_ready()
                root.update()
                assert app._break_ready_elements[0]["hint"].cget("text") == app._text("break_ready_hint")
                app._close_break_windows()
                app.config = saved_config
        preview_checks = exercise_preview()
        old_variable, old_trace = app._checklist_received_trace
        app.checklist_panel_btn.destroy()
        assert app._checklist_received_trace is None
        assert old_trace not in str(old_variable.trace_info())
        old_variable.set(not old_variable.get())
    finally:
        app._closing = True
        root.destroy()
    result = {"records": records, "geometry_pass": True, "windows_destroyed": True,
              "physical_mixed_dpi_monitors": "not tested", "preview_state_restored": preview_checks,
              "preview_profile_unchanged": True}
    result["4k_raster"] = "SKIP: compositor bounds; real Tk geometry covered"
    import hashlib
    app_dir = Path(__file__).resolve().parents[1]
    result["source_files_sha256"] = {
        name: hashlib.sha256((app_dir / name).read_bytes()).hexdigest()
        for name in ("breakkeeper/ui.py", "breakkeeper/content_loader.py", "content/pl/ui.json",
                     "tests/test_break_active_layout.py", "tests/test_break_ready_input.py")
    }
    result["space_hint_contract"] = "Static Spacja: zmień myśl; three changes and stop message preserved"
    result["hint_off_ready_verified"] = True
    if output:
        (output / "layout-report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


class RealTkActiveLayoutTests(unittest.TestCase):
    def test_fixed_active_and_ready_geometry_resolution_scaling_matrix(self):
        app_dir = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=app_dir / ".runtime" / "tests", prefix="break-layout-") as tmp:
            env = os.environ.copy()
            for name in ("LOCALAPPDATA", "APPDATA", "TMP", "TEMP"):
                directory = Path(tmp) / name
                directory.mkdir()
                env[name] = str(directory)
            code = "import sys;sys.path.insert(0,'tests');from test_break_active_layout import exercise_layout; r=exercise_layout(); print('LAYOUT_MATRIX_PASS',len(r['records']))"
            result = subprocess.run([sys.executable, "-B", "-c", code], cwd=app_dir, env=env,
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("LAYOUT_MATRIX_PASS 80", result.stdout)


if __name__ == "__main__":
    unittest.main()
