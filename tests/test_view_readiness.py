"""Opt-in, serial native Tk timing; all profiles/windows belong to this test."""
from collections import defaultdict
from contextlib import ExitStack
import json
import cProfile
import pstats
import ctypes
import os
from pathlib import Path
import time
import unittest
from unittest import mock

import customtkinter as ctk
from customtkinter.windows.widgets.core_rendering.draw_engine import DrawEngine
from PIL import ImageGrab
from breakkeeper import ui
from test_status_panel import status_app


APP = Path(__file__).resolve().parents[1]
PROOF = APP / ".runtime" / "view-readiness-20261027"


def invoke_tab(tabview, name):
    tabview._segmented_button._buttons_dict[name].invoke()


def measure_views():
    phase = ["construct"]
    counts = defaultdict(lambda: defaultdict(lambda: [0, 0.0, 0.0]))
    heartbeats = defaultdict(list)
    configure = defaultdict(int)
    last_visible_configure = [time.perf_counter()]
    created = [None]
    last_beat = [None]
    atoms = []
    all_beats = []
    warm_span = [None, None]
    original_root = ctk.CTk.__init__
    root_ref = [None]
    app_ref = [None]

    def root_init(root, *args, **kwargs):
        original_root(root, *args, **kwargs)
        root_ref[0] = root
        created[0] = last_beat[0] = time.perf_counter()
        def beat():
            now = time.perf_counter()
            heartbeats[phase[0]].append(now - last_beat[0])
            all_beats.append((now, now - last_beat[0]))
            last_beat[0] = now
            root.after(5, beat)
        def resized(event):
            configure[phase[0]] += 1
            app = app_ref[0]
            path = str(event.widget)
            relevant = event.widget is root
            if app is not None:
                main = app.tabview.get()
                relevant = relevant or path.startswith(str(app._header)) or path.startswith(str(app.tabview.tab(main)))
                if main == "Statystyki" and hasattr(app, "stats_collection") and app.stats_view_var.get() != "Osiągnięcia" and path.startswith(str(app.stats_collection)):
                    relevant = False
                if main == "Ustawienia" and hasattr(app, "settings_tabs"):
                    for name in app.settings_tabs._name_list:
                        if name != app.settings_tabs.get() and path.startswith(str(app.settings_tabs.tab(name))):
                            relevant = False
            if relevant and event.widget.winfo_ismapped():
                last_visible_configure[0] = time.perf_counter()
        root.after(5, beat)
        root.bind_all("<Configure>", resized, add="+")

    def instrument(name, original):
        def timed(app, *args, **kwargs):
            part = args[0] if name == "_advance_view_part" and args else None
            builder = getattr(app, "_view_builders", {}).get(part)
            while getattr(builder, "gi_yieldfrom", None) is not None:
                builder = builder.gi_yieldfrom
            line = builder.gi_frame.f_lineno if builder is not None and builder.gi_frame is not None else 0
            start = time.perf_counter()
            if name == "_warm_view_step" and warm_span[0] is None:
                warm_span[0] = start
            profiler = cProfile.Profile() if part is not None and os.environ.get("PRZERYWNIK_PROFILE_STEPS") else None
            try:
                if profiler is not None:
                    profiler.enable()
                return original(app, *args, **kwargs)
            finally:
                if profiler is not None:
                    profiler.disable()
                    if time.perf_counter() - start > .1:
                        PROOF.mkdir(parents=True, exist_ok=True)
                        with (PROOF / f"profile-step-{line}.txt").open("w", encoding="utf-8") as output:
                            pstats.Stats(profiler, stream=output).sort_stats("cumulative").print_stats(25)
                elapsed = time.perf_counter() - start
                if part is not None:
                    atoms.append((part, line, elapsed * 1000))
                    if warm_span[1] is None and all(value in app._prepared_views for value in app._VIEW_ORDER):
                        warm_span[1] = time.perf_counter()
                row = counts[phase[0]][name]
                row[0] += 1
                row[1] += elapsed
                row[2] = max(row[2], elapsed)
        return timed

    results = {}
    with ExitStack() as patches:
        patches.enter_context(mock.patch.object(ctk.CTk, "__init__", root_init))
        for name in ("_build_settings_tab", "_build_stats_tab", "_advance_view_part", "_warm_view_step", "_refresh_responsive_layout",
                     "_refresh_vertical_layout", "_wrap_label_text", "_wrap_achievement_row",
                     "_refresh_stats_labels", "_refresh_achievement_views", "_fit_update_action_buttons"):
            if hasattr(ui.BreakEnforcerApp, name):
                patches.enter_context(mock.patch.object(ui.BreakEnforcerApp, name,
                    instrument(name, getattr(ui.BreakEnforcerApp, name))))
        with status_app(prepare_settings=False) as app:
            app_ref[0] = app
            returned = time.perf_counter()
            results["constructor_from_root_ms"] = (returned - created[0]) * 1000
            def ready(name, action=lambda: None, expected=None):
                phase[0] = name
                started = last_visible_configure[0] = time.perf_counter()
                profiler = cProfile.Profile() if os.environ.get("PRZERYWNIK_PROFILE_PHASES") else None
                if profiler is not None:
                    profiler.enable()
                action()
                largest_update = 0.0
                first_update = True
                while first_update or time.perf_counter() - started < 5:
                    first_update = False
                    before = time.perf_counter()
                    app.root.update()
                    largest_update = max(largest_update, time.perf_counter() - before)
                    selected = expected is None or app.tabview.get() == expected[0]
                    if selected and expected is not None and len(expected) > 1:
                        selected = (app.settings_tabs.get() == expected[1] if expected[0] == "Ustawienia" else app.stats_view_var.get() == expected[1])
                    if selected and time.perf_counter() - last_visible_configure[0] >= .04:
                        break
                    time.sleep(.002)
                if profiler is not None:
                    profiler.disable()
                    PROOF.mkdir(parents=True, exist_ok=True)
                    with (PROOF / f"profile-phase-{name}.txt").open("w", encoding="utf-8") as output:
                        pstats.Stats(profiler, stream=output).sort_stats("cumulative").print_stats(35)
                results[name] = {"ready_ms": (time.perf_counter() - started) * 1000,
                    "max_update_ms": largest_update * 1000,
                    "max_heartbeat_gap_ms": max(heartbeats[name], default=0) * 1000,
                    "configure_events": configure[name]}
            ready("status_ready")
            # Let requested background preparation finish while Status remains
            # selected. Monolithic idle work is still visible in heartbeat gaps.
            phase[0] = "warm_status"
            app.root.after(2000, app.root.quit)
            app.root.mainloop()
            results["warm_status"] = {"max_heartbeat_gap_ms": max(heartbeats[phase[0]], default=0) * 1000,
                "selected_tab": app.tabview.get(), "stats_ready": app._stats_tab_ready,
                "prepared_parts": sorted(getattr(app, "_prepared_views", ())),
                "heartbeat_p95_ms": sorted(heartbeats[phase[0]])[int(.95 * (len(heartbeats[phase[0]]) - 1))] * 1000}
            ready("stats_first", lambda: invoke_tab(app.tabview, "Statystyki"), ("Statystyki",))
            ready("stats_collection_first", lambda: app.stats_view_buttons["Osiągnięcia"].invoke(), ("Statystyki", "Osiągnięcia"))
            ready("settings_first", lambda: invoke_tab(app.tabview, "Ustawienia"), ("Ustawienia",))
            for name in ("Wygląd", "Zaawansowane", "Najważniejsze"):
                ready("settings_first_" + name, lambda name=name: invoke_tab(app.settings_tabs, name), ("Ustawienia", name))
            ready("status_again", lambda: invoke_tab(app.tabview, "Status"))
            ready("stats_again", lambda: invoke_tab(app.tabview, "Statystyki"))
            ready("stats_overview_warm", lambda: app._show_stats_view("Przegląd"))
            ready("stats_collection_warm", lambda: app._show_stats_view("Osiągnięcia"))
            ready("settings_again", lambda: invoke_tab(app.tabview, "Ustawienia"))
            for name in ("Wygląd", "Zaawansowane", "Najważniejsze"):
                ready("settings_again_" + name, lambda name=name: invoke_tab(app.settings_tabs, name))
            phase[0] = "idle_after_warm"
            app.root.after(1000, app.root.quit)
            cpu, wall = time.process_time(), time.perf_counter()
            app.root.mainloop()
            results[phase[0]] = {"process_cpu_seconds": time.process_time() - cpu,
                "wall_seconds": time.perf_counter() - wall,
                "max_heartbeat_gap_ms": max(heartbeats[phase[0]], default=0) * 1000,
                "pending_warmup": getattr(app, "_view_warmup_after_id", None),
                "all_parts_ready": all(part in app._prepared_views for part in app._VIEW_ORDER)}
            results["construct_first_heartbeat_ms"] = max(heartbeats["construct"], default=0) * 1000
            if all(value is not None for value in warm_span):
                gaps = sorted(gap * 1000 for timestamp, gap in all_beats if warm_span[0] <= timestamp <= warm_span[1])
                results["warmup"] = {"complete_from_root_ms": (warm_span[1] - created[0]) * 1000,
                    "elapsed_ms": (warm_span[1] - warm_span[0]) * 1000,
                    "max_heartbeat_gap_ms": max(gaps, default=0),
                    "heartbeat_p95_ms": gaps[int(.95 * (len(gaps) - 1))] if gaps else 0}
            results["methods"] = dict(counts)
            results["atomic_steps"] = {"slowest": sorted(atoms, key=lambda item: item[2], reverse=True)[:12],
                                       "p95_ms": sorted(item[2] for item in atoms)[int(.95 * (len(atoms) - 1))] if atoms else 0}
    return results


class ViewReadinessBenchmarks(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("PRZERYWNIK_BENCH_LABEL"), "Opt-in serial Tk benchmark")
    def test_measure(self):
        label = os.environ["PRZERYWNIK_BENCH_LABEL"]
        self.assertIn(label, {"baseline", "after", "after-final", "after-accepted", "after-host"})
        if label.endswith("-host"):
            self.assertEqual(DrawEngine.preferred_drawing_method, "font_shapes")
        run_id = os.environ.get("PRZERYWNIK_BENCH_RUN", "1")
        self.assertIn(run_id, {"1", "2", "3"})
        payload = {"label": label, "drawing_method": DrawEngine.preferred_drawing_method,
                   "conditions": "CPython project runtime; one fresh process/profile per run; 1366x768 emulated, scale1, Light; no services/tray/network; 5ms heartbeat; ready=40ms without mapped Configure; 2s Status warm window; serial runs",
                   "runs": [measure_views()]}
        PROOF.mkdir(parents=True, exist_ok=True)
        (PROOF / f"{label}-run{run_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        concise = [{key: value for key, value in run.items() if key != "methods"} for run in payload["runs"]]
        print("VIEW_READINESS " + json.dumps({"label": label, "runs": concise}, ensure_ascii=False))

    @unittest.skipUnless(os.environ.get("PRZERYWNIK_POST_WARM_LABEL"), "Opt-in serial post-warm first-visit timing")
    def test_first_visits_after_warm(self):
        label = os.environ["PRZERYWNIK_POST_WARM_LABEL"]
        self.assertIn(label, {"after-warm", "after-warm-host"})
        if label.endswith("-host"):
            self.assertEqual(DrawEngine.preferred_drawing_method, "font_shapes")
        run_id = os.environ.get("PRZERYWNIK_BENCH_RUN", "1")
        self.assertIn(run_id, {"1", "2", "3"})
        payload = {"label": label, "drawing_method": DrawEngine.preferred_drawing_method,
                   "conditions": "CPython project runtime; fresh process and private profile per run; 1366x768 emulated, scale1, Light; no services/tray/network; 5ms heartbeat; no secondary tab visited until every view part is prepared; first visible Configure plus 40ms quiet; serial runs",
                   "runs": [measure_first_views_after_warm()]}
        PROOF.mkdir(parents=True, exist_ok=True)
        (PROOF / f"{label}-run{run_id}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print("VIEW_READINESS_POST_WARM " + json.dumps({"label": label, "runs": payload["runs"]}, ensure_ascii=False))


def prepare_until(app, predicate, timeout=15):
    deadline = time.perf_counter() + timeout
    while not predicate() and time.perf_counter() < deadline:
        app.root.update()
        time.sleep(.002)
    if not predicate():
        raise AssertionError(f"Preparation did not complete: {app._prepared_views}")


def assert_retained_prepaint_is_safe(test_case, app):
    from breakkeeper.ui_palette import navigation_focus_allowed

    for frame, generation in app._view_prepaint.items():
        test_case.assertTrue(frame.winfo_exists())
        test_case.assertEqual(generation, app._view_warmup_generation)
        test_case.assertEqual(frame.winfo_manager(), "place")
        test_case.assertTrue(getattr(frame, "_breakkeeper_prepaint_hidden", False))
        test_case.assertFalse(navigation_focus_allowed(frame))


def measure_first_views_after_warm():
    """Measure first visits only after hidden preparation finishes in a fresh app."""
    heartbeats = []
    last_beat = [None]
    last_visible_configure = [None]
    configure_counts = defaultdict(int)
    phase = ["warmup"]
    results = {}
    with status_app(prepare_settings=False) as app:
        last_beat[0] = time.perf_counter()

        def beat():
            now = time.perf_counter()
            heartbeats.append(now - last_beat[0])
            last_beat[0] = now
            app.root.after(5, beat)

        def visible_configure(event):
            main = app.tabview.get()
            relevant = event.widget is app.root or str(event.widget).startswith(str(app._header))
            if main == "Statystyki" and hasattr(app, "stats_content"):
                active = app.stats_collection if app.stats_view_var.get() == "Osiągnięcia" else app.stats_overview
                relevant = relevant or str(event.widget).startswith(str(active))
            elif main == "Ustawienia" and hasattr(app, "settings_tabs"):
                active = app.settings_tabs.tab(app.settings_tabs.get())
                relevant = relevant or str(event.widget).startswith(str(active))
            elif main == "Status":
                relevant = relevant or str(event.widget).startswith(str(app.tabview.tab("Status")))
            if relevant and event.widget.winfo_ismapped():
                last_visible_configure[0] = time.perf_counter()
                configure_counts[phase[0]] += 1
                configure_counts[phase[0]] += 1

        app.root.after(5, beat)
        app.root.bind_all("<Configure>", visible_configure, add="+")
        app.root.update()
        warm_started = time.perf_counter()
        warm_beat_index = len(heartbeats)
        prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
        warm_completed = time.perf_counter()
        self_selection = app.tabview.get()
        if self_selection != "Status":
            raise AssertionError(f"Warmup changed the selected tab: {self_selection}")
        results["warmup"] = {
            "elapsed_ms": (warm_completed - warm_started) * 1000,
            "prepared_parts": sorted(app._prepared_views),
            "selected_tab": self_selection,
            "max_heartbeat_gap_ms": max(heartbeats[warm_beat_index:], default=0) * 1000,
            "heartbeat_p95_ms": sorted(heartbeats[warm_beat_index:])[int(.95 * (len(heartbeats[warm_beat_index:]) - 1))] * 1000 if len(heartbeats[warm_beat_index:]) > 1 else 0,
        }

        def first_ready(name, action, expected_main, expected_sub=None):
            phase[0] = name
            beat_index = len(heartbeats)
            started = time.perf_counter()
            last_visible_configure[0] = None
            visible_since = None
            action()
            max_update = 0.0
            first_update = True
            while first_update or time.perf_counter() - started < 5:
                first_update = False
                before = time.perf_counter()
                app.root.update()
                max_update = max(max_update, time.perf_counter() - before)
                selected = app.tabview.get() == expected_main
                if selected and expected_sub is not None:
                    selected = (app.settings_tabs.get() == expected_sub if expected_main == "Ustawienia"
                                else app.stats_view_var.get() == expected_sub)
                visible = False
                if selected:
                    active = (app.settings_tabs.tab(expected_sub or app.settings_tabs.get())
                              if expected_main == "Ustawienia" else
                              app.stats_collection if expected_sub == "Osiągnięcia" else app.stats_overview)
                    visible = bool(active.winfo_ismapped() and active.winfo_viewable())
                if selected and visible:
                    if visible_since is None:
                        visible_since = time.perf_counter()
                else:
                    visible_since = None
                configure_quiet = last_visible_configure[0] is None or time.perf_counter() - last_visible_configure[0] >= .04
                if visible_since is not None and time.perf_counter() - visible_since >= .04 and configure_quiet:
                    break
                time.sleep(.002)
            if not selected or not visible or visible_since is None or time.perf_counter() - visible_since < .04:
                raise AssertionError(f"First visit did not become visibly ready: {name}")
            gaps = sorted(value * 1000 for value in heartbeats[beat_index:])
            results[name] = {
                "ready_ms": (time.perf_counter() - started) * 1000,
                "max_update_ms": max_update * 1000,
                "max_heartbeat_gap_ms": max(heartbeats[beat_index:], default=0) * 1000,
                "configure_events": configure_counts[name],
                "visible_configure_seen": last_visible_configure[0] is not None,
                "visible_ready": True,
                "heartbeat_p95_ms": gaps[int(.95 * (len(gaps) - 1))] if gaps else 0,
            }

        # Do not visit any secondary view until every part is ready.
        first_ready("stats_first_after_warm", lambda: invoke_tab(app.tabview, "Statystyki"), "Statystyki")
        first_ready("stats_collection_first_after_warm", lambda: app.stats_view_buttons["Osiągnięcia"].invoke(), "Statystyki", "Osiągnięcia")
        first_ready("settings_first_after_warm", lambda: invoke_tab(app.tabview, "Ustawienia"), "Ustawienia")
        for name in ("Wygląd", "Zaawansowane", "Najważniejsze"):
            first_ready("settings_first_after_warm_" + name, lambda name=name: invoke_tab(app.settings_tabs, name), "Ustawienia", name)
        results["all_parts_ready"] = all(part in app._prepared_views for part in app._VIEW_ORDER)
        results["pending_warmup"] = getattr(app, "_view_warmup_after_id", None)
        results["max_heartbeat_gap_ms"] = max(heartbeats, default=0) * 1000
    return results


class ViewPreparationTests(unittest.TestCase):
    def test_open_statistics_prioritizes_collection_without_overriding_user_request(self):
        app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
        app.tabview = mock.Mock()
        app.tabview.get.return_value = "Statystyki"
        app._prepared_views = {"stats-overview"}
        app._view_request = None
        self.assertEqual(app._next_view_part(), "stats-collection")
        app._view_request = ("Ustawienia", "Wygląd")
        self.assertEqual(app._next_view_part(), "settings-shell")

    def test_preparation_yields_after_revealing_requested_view(self):
        app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
        app.root = mock.Mock()
        app._view_warmup_generation = 1
        app._closing = app.is_break = app._read_only_profile = False
        app._view_request = ("Statystyki", None)
        app._next_view_part = mock.Mock(side_effect=["stats-overview", "stats-collection", None])
        app._schedule_view_warmup = mock.Mock()

        def reveal(part):
            if part == "stats-overview":
                app._view_request = None
            return False

        app._advance_view_part = mock.Mock(side_effect=reveal)
        with mock.patch.object(ui.time, "perf_counter", return_value=1):
            app._warm_view_step(1)

        app._advance_view_part.assert_called_once_with("stats-overview")
        app._schedule_view_warmup.assert_called_once_with(app._VIEW_FIRST_PAINT_DELAY_MS)


    def test_main_and_settings_selectors_accept_tab_and_keyboard_activation(self):
        with status_app(prepare_settings=False) as app:
            buttons = app.tabview._segmented_button._buttons_dict
            app.root.update()
            buttons["Status"]._canvas.focus_force()
            app.root.update()
            buttons["Status"]._canvas.event_generate("<Tab>")
            app.root.update()
            self.assertIs(app.root.focus_get(), buttons["Statystyki"]._canvas)
            buttons["Statystyki"]._canvas.event_generate("<Return>")
            prepare_until(app, lambda: app.tabview.get() == "Statystyki")
            buttons["Statystyki"]._canvas.event_generate("<Tab>")
            app.root.update()
            self.assertIs(app.root.focus_get(), buttons["Ustawienia"]._canvas)
            buttons["Ustawienia"]._canvas.event_generate("<space>")
            prepare_until(app, lambda: app.tabview.get() == "Ustawienia")
            sub = app.settings_tabs._segmented_button._buttons_dict
            sub["Najważniejsze"]._canvas.focus_force()
            app.root.update()
            sub["Najważniejsze"]._canvas.event_generate("<Tab>")
            app.root.update()
            self.assertIs(app.root.focus_get(), sub["Wygląd"]._canvas)
            sub["Wygląd"]._canvas.event_generate("<Return>")
            prepare_until(app, lambda: app.settings_tabs.get() == "Wygląd")
            sub["Wygląd"]._canvas.event_generate("<Tab>")
            app.root.update()
            self.assertIs(app.root.focus_get(), sub["Zaawansowane"]._canvas)
            sub["Zaawansowane"]._canvas.event_generate("<Return>")
            prepare_until(app, lambda: app.settings_tabs.get() == "Zaawansowane")

    def test_lazy_settings_footer_keeps_tab_order_and_keyboard_activation(self):
        with status_app(prepare_settings=False) as app:
            invoke_tab(app.tabview, "Ustawienia")
            prepare_until(app, lambda: app.tabview.get() == "Ustawienia")
            invoke_tab(app.settings_tabs, "Wygląd")
            prepare_until(app, lambda: app.settings_tabs.get() == "Wygląd" and "settings-appearance" in app._prepared_views)
            preview, save = app.preview_btn._canvas, app.save_settings_btn._canvas
            self.assertEqual(str(preview.tk_focusNext()), str(save))
            for button in (app.preview_btn, app.save_settings_btn):
                canvas = button._canvas
                self.assertTrue(app.root.tk.getboolean(app.root.tk.call(canvas.cget("takefocus"), canvas._w)))
                activated = mock.Mock()
                button.configure(command=activated)
                for key in ("<Return>", "<space>"):
                    canvas.focus_force()
                    app.root.update()
                    canvas.event_generate(key)
                    app.root.update()
                    activated.assert_called_once_with()
                    activated.reset_mock()

    def test_hidden_start_and_hide_during_preparation_resume_once_on_real_map(self):
        with status_app(prepare_settings=False) as app:
            app.root.withdraw()
            app.root.update()
            self.assertFalse(app._prepared_views)
            self.assertIsNone(app._view_warmup_after_id)
            app.root.deiconify()
            prepare_until(app, lambda: "settings-basic" in app._prepared_views)
            self.assertNotIn("stats-collection", app._prepared_views)
            app.root.withdraw()
            app.root.after(50, app.root.quit)
            app.root.mainloop()
            self.assertIsNone(app._view_warmup_after_id)
            assert_retained_prepaint_is_safe(self, app)
            ready_before = app._prepared_views.copy()
            app.root.update()
            self.assertEqual(app._prepared_views, ready_before)
            app.root.deiconify()
            prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
            self.assertIsNone(app._view_warmup_after_id)
            self.assertFalse(app._view_builders)
            self.assertEqual(app.tabview.get(), "Status")

    def test_hide_restore_after_all_views_are_ready_restores_scrollable_window(self):
        with status_app(prepare_settings=False) as app:
            prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
            invoke_tab(app.tabview, "Statystyki")
            app._show_stats_view("Osiągnięcia")
            prepare_until(app, lambda: all(row.winfo_ismapped() for row in app._achievement_rows.values()))
            before = app.stats_scroll._parent_canvas.bbox("all"), app.stats_scroll._parent_canvas.yview()

            app.root.withdraw()
            app.root.update()
            self.assertFalse(app.root.winfo_viewable())
            app.root.deiconify()
            prepare_until(app, lambda: app.root.winfo_viewable()
                          and all(row.winfo_ismapped() for row in app._achievement_rows.values()))

            self.assertEqual((app.stats_scroll._parent_canvas.bbox("all"), app.stats_scroll._parent_canvas.yview()), before)
            self.assertEqual((app.tabview.get(), app.stats_view_var.get()), ("Statystyki", "Osiągnięcia"))
            self.assertIsNone(app._view_warmup_after_id)
            self.assertFalse(app._view_waiting_first_paint)
            self.assertTrue(all(part in app._prepared_views for part in app._VIEW_ORDER))

    def test_visited_tabs_remain_mapped_and_hidden_tabs_leave_keyboard_navigation(self):
        with status_app(prepare_settings=False) as app:
            prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
            for name in ("Statystyki", "Ustawienia", "Status"):
                invoke_tab(app.tabview, name)
                app.root.update()
            for name in ("Status", "Statystyki", "Ustawienia"):
                frame = app.tabview.tab(name)
                self.assertTrue(frame.winfo_ismapped(), name)
                self.assertEqual(ui.navigation_focus_allowed(frame), name == "Status")

            app.start_btn._canvas.focus_force()
            app.root.update()
            self.assertIs(app.root.focus_get(), app.start_btn._canvas)
            invoke_tab(app.tabview, "Statystyki")
            app.root.update()
            self.assertIs(app.root.focus_get(), app.tabview._segmented_button._buttons_dict["Statystyki"]._canvas)

            invoke_tab(app.tabview, "Ustawienia")
            for name in ("Wygląd", "Zaawansowane", "Najważniejsze"):
                invoke_tab(app.settings_tabs, name)
                app.root.update()
            for name in ("Najważniejsze", "Wygląd", "Zaawansowane"):
                frame = app.settings_tabs.tab(name)
                self.assertTrue(frame.winfo_ismapped(), name)
                self.assertEqual(ui.navigation_focus_allowed(frame), name == "Najważniejsze")

    def test_settings_tab_gap_and_footer_fit_at_standard_scaling(self):
        with status_app(screen=(1920, 1080), scale=1, prepare_settings=False) as app:
            app.root.geometry("660x820")
            prepare_until(app, lambda: "settings-basic" in app._prepared_views)
            invoke_tab(app.tabview, "Ustawienia")
            app.root.update()
            main = app.tabview._segmented_button
            nested = app.settings_tabs._segmented_button
            gap = nested.winfo_rooty() - (main.winfo_rooty() + main.winfo_height())
            bottom = app.root.winfo_rooty() + app.root.winfo_height()
            footer_gap = bottom - (app.save_settings_btn.winfo_rooty() + app.save_settings_btn.winfo_height())
            self.assertGreaterEqual(gap, 0)
            self.assertLessEqual(gap, 10)
            self.assertGreaterEqual(footer_gap, 0)
            self.assertLessEqual(footer_gap, 12)

    def test_stats_views_retain_state_and_only_active_view_is_mapped(self):
        with status_app(prepare_settings=False) as app:
            prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
            invoke_tab(app.tabview, "Statystyki")
            app.root.update()
            frames = {"Przegląd": app.stats_overview, "Osiągnięcia": app.stats_collection,
                      "Udostępnij": app.share_actions}
            snapshot = app.stats.snapshot()
            share_visits = 0
            self.assertEqual([name for name, frame in frames.items() if frame.winfo_ismapped()], ["Przegląd"])
            with mock.patch.object(app, "_start_share_prepare"):
                for view in ("Osiągnięcia", "Udostępnij", "Przegląd", "Udostępnij"):
                    app._show_stats_view(view)
                    app.root.update()
                    target = frames[view]
                    self.assertEqual([name for name, frame in frames.items() if frame.winfo_ismapped()], [view])
                    self.assertTrue(ui.navigation_focus_allowed(target))
                    for name, frame in frames.items():
                        if name != view:
                            self.assertFalse(ui.navigation_focus_allowed(frame))
                    self.assertLessEqual(abs(app.stats_views_host.winfo_height() - target.winfo_reqheight()), 2)
                    if view == "Udostępnij":
                        share_visits += 1
                        text = app.share_textbox._textbox
                        if share_visits == 1:
                            text.delete("1.0", "end")
                            text.insert("1.0", "Własny szkic")
                        else:
                            self.assertEqual(text.get("1.0", "end-1c"), "Własny szkic")
                            text.focus_force()
                            app.root.update()
                            app._show_stats_view("Przegląd")
                            app.root.update()
                            self.assertIs(app.root.focus_get(), app.stats_view_buttons["Przegląd"]._canvas)
            self.assertIs(frames["Osiągnięcia"], app.stats_collection)
            self.assertIs(frames["Udostępnij"], app.share_actions)
            self.assertEqual(app.stats.snapshot(), snapshot)

    def test_latest_stats_subview_request_survives_collection_warmup(self):
        with status_app(prepare_settings=False) as app:
            prepare_until(app, lambda: "stats-overview" in app._prepared_views)
            self.assertNotIn("stats-collection", app._prepared_views)
            self.assertFalse(hasattr(app, "share_textbox"))
            invoke_tab(app.tabview, "Statystyki")
            app.reset_stats()
            self.assertFalse(hasattr(app, "share_textbox"))
            with mock.patch.object(app, "_start_share_prepare"):
                app._show_stats_view("Osiągnięcia")
                app._show_stats_view("Przegląd")
                app._show_stats_view("Udostępnij")
                self.assertEqual(app.stats_view_var.get(), "Przegląd")
                prepare_until(app, lambda: app.stats_view_var.get() == "Udostępnij")
                self.assertIn("stats-share", app._prepared_views)
                prepare_until(app, lambda: "stats-collection" in app._prepared_views)
                app.root.update()
                self.assertEqual(app.stats_view_var.get(), "Udostępnij")
                self.assertIsNone(app._view_request)
                self.assertTrue(app.share_actions.winfo_ismapped())
                self.assertFalse(app.stats_overview.winfo_ismapped())
                self.assertFalse(app.stats_collection.winfo_ismapped())

    def test_programmatic_reveal_then_natural_selection_keeps_latest_tab_mapped(self):
        with status_app(prepare_settings=False) as app:
            prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))

            app._request_prepared_view("Statystyki")
            app._reveal_requested_view()
            self.assertEqual(app.tabview.get(), "Statystyki")
            self.assertIsNone(app._view_request)
            invoke_tab(app.tabview, "Ustawienia")

            def pump_after_delayed_tab_cleanup():
                app.root.after(220, app.root.quit)
                app.root.mainloop()

            pump_after_delayed_tab_cleanup()
            settings_frame = app.tabview.tab("Ustawienia")
            self.assertEqual(app.tabview.get(), "Ustawienia")
            self.assertTrue(settings_frame.winfo_ismapped())
            self.assertTrue(settings_frame.winfo_viewable())

            app._request_prepared_view("Ustawienia", "Zaawansowane")
            app._reveal_requested_view()
            self.assertEqual(app.settings_tabs.get(), "Zaawansowane")
            self.assertIsNone(app._view_request)
            invoke_tab(app.settings_tabs, "Najważniejsze")
            pump_after_delayed_tab_cleanup()
            basic_frame = app.settings_tabs.tab("Najważniejsze")
            self.assertEqual((app.tabview.get(), app.settings_tabs.get()), ("Ustawienia", "Najważniejsze"))
            self.assertTrue(basic_frame.winfo_ismapped())
            self.assertTrue(basic_frame.winfo_viewable())

    def test_early_milestone_and_export_can_be_cancelled_without_seen_or_export(self):
        from breakkeeper.milestones import MILESTONES
        with status_app(prepare_settings=False) as app, mock.patch.object(ui, "export_share_card") as export:
            app.stats.mark_break_started()
            app.stats.mark_break_completed(120)
            milestone = app.pending_milestone = MILESTONES[0]
            app._present_pending_milestone()
            self.assertEqual(app.tabview.get(), "Status")
            invoke_tab(app.tabview, "Status")
            app.export_share_card()
            export.assert_not_called()
            invoke_tab(app.tabview, "Status")
            prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
            export.assert_not_called()
            self.assertIs(app.pending_milestone, milestone)
            self.assertNotIn(milestone.id, app.stats.snapshot()["milestone_ids_shown"])
            self.assertEqual(app.tabview.get(), "Status")

    @unittest.skipUnless(os.environ.get("PRZERYWNIK_RENDER_VIEWS"), "Opt-in own-window raster acceptance")
    def test_render_views_and_collection_does_not_extend_overview_scrollregion(self):
        from test_settings_viewport import settle
        def capture(app, name):
            PROOF.mkdir(parents=True, exist_ok=True)
            ancestor = ctypes.windll.user32.GetAncestor
            ancestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            ancestor.restype = ctypes.c_void_p
            ImageGrab.grab(window=ancestor(app.root.winfo_id(), 2)).save(PROOF / name)
        for scale, theme in ((1, "Light"), (1.25, "Dark")):
            with status_app(prepare_settings=False, scale=scale, theme=theme) as app:
                prepare_until(app, lambda: "stats-overview" in app._prepared_views)
                invoke_tab(app.tabview, "Statystyki")
                settle(app.root, .1)
                canvas = app.stats_scroll._parent_canvas
                region = canvas.bbox("all")
                canvas.yview_moveto(1)
                prepare_until(app, lambda: ("stats-collection" in app._view_builders
                                             or "stats-collection" in app._prepared_views))
                prepare_until(app, lambda: len(getattr(app, "_achievement_rows", {})) >= 3)
                capture(app, f"overview-collection-staged-{theme}-{scale}.png")
                self.assertEqual(canvas.bbox("all"), region)
                prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
                self.assertEqual(canvas.bbox("all"), region)
                for main, sub, name in (("Status", None, "status"), ("Statystyki", "Przegląd", "overview"),
                        ("Statystyki", "Osiągnięcia", "collection"), ("Ustawienia", "Najważniejsze", "settings-basic"),
                        ("Ustawienia", "Zaawansowane", "settings-advanced")):
                    invoke_tab(app.tabview, main)
                    if main == "Statystyki":
                        app._show_stats_view(sub)
                    elif main == "Ustawienia":
                        invoke_tab(app.settings_tabs, sub)
                    settle(app.root, .1)
                    capture(app, f"{name}-{theme}-{scale}.png")

    def test_hidden_collection_receives_real_map_and_configure_before_selection(self):
        with status_app(prepare_settings=False) as app:
            observed = []
            def mapped(event):
                if (hasattr(app, "stats_collection") and str(event.widget).startswith(str(app.stats_collection))
                        and "stats-collection" not in app._prepared_views):
                    observed.append((str(event.widget), event.widget.winfo_width(), event.widget.winfo_height()))
            app.root.bind_all("<Map>", mapped, add="+")
            prepare_until(app, lambda: "stats-collection" in app._prepared_views)
            self.assertGreater(len(observed), 10)
            self.assertEqual(app.tabview.get(), "Status")
            row = next(iter(app._achievement_rows.values()))
            before = app.stats_collection.winfo_geometry(), row.winfo_geometry()
            self.assertGreater(row.winfo_width(), 1)
            invoke_tab(app.tabview, "Statystyki")
            app._show_stats_view("Osiągnięcia")
            app.root.update()
            self.assertEqual((app.stats_collection.winfo_geometry(), row.winfo_geometry()), before)

    def test_staged_tab_is_excluded_from_keyboard_focus_until_real_selection(self):
        from breakkeeper.ui_palette import navigation_focus_allowed

        with status_app(prepare_settings=False) as app:
            frame = app.tabview.tab("Statystyki")
            self.assertGreater(app.tabview.tab("Status").winfo_width(), 1)
            app._prime_view_frame(frame, app.tabview.tab("Status"))
            self.assertEqual(frame.winfo_manager(), "place")
            self.assertFalse(navigation_focus_allowed(frame))
            invoke_tab(app.tabview, "Statystyki")
            prepare_until(app, lambda: app.tabview.get() == "Statystyki")
            self.assertTrue(navigation_focus_allowed(frame))
            self.assertEqual(frame.winfo_manager(), "grid")

    def test_settings_adapters_keep_native_scroll_focus_and_hover_behavior(self):
        from breakkeeper.ui_palette import defer_owned_scrollbar_flush, navigation_focus_allowed

        for theme in ("Light", "Dark"):
            with self.subTest(theme=theme), status_app(screen=(800, 600), theme=theme, prepare_settings=False) as app:
                prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
                invoke_tab(app.tabview, "Ustawienia")
                invoke_tab(app.settings_tabs, "Zaawansowane")
                settings = app._settings_sections["Zaawansowane"]
                canvas = settings._parent_canvas
                scrollbar = settings._scrollbar
                scrollbar_canvas = scrollbar._canvas

                def pump(seconds=0.12):
                    deadline = time.perf_counter() + seconds
                    while time.perf_counter() < deadline:
                        app.root.update()
                        time.sleep(.003)

                pump()
                canvas.yview_moveto(0)
                pump(.04)
                start = canvas.yview()[0]
                settings.event_generate("<Enter>")
                settings.event_generate("<MouseWheel>", delta=-120)
                pump(.05)
                after_wheel = canvas.yview()[0]
                settings.event_generate("<Leave>")
                self.assertGreater(after_wheel, start)

                canvas.yview_moveto(0)
                pump(.04)
                thumb = scrollbar_canvas.bbox("scrollbar_parts")
                self.assertIsNotNone(thumb)
                thumb_x = (thumb[0] + thumb[2]) // 2
                thumb_y = (thumb[1] + thumb[3]) // 2
                start = canvas.yview()[0]
                scrollbar_canvas.event_generate("<Button-1>", x=thumb_x, y=thumb_y)
                scrollbar_canvas.event_generate("<B1-Motion>", x=thumb_x, y=thumb_y + 70, state=0x100)
                pump(.05)
                after_drag = canvas.yview()[0]
                self.assertGreater(after_drag, start)

                thumb_item = scrollbar_canvas.find_withtag("scrollbar_parts")[0]
                base_fill = scrollbar_canvas.itemcget(thumb_item, "fill")
                scrollbar_canvas.event_generate("<Enter>")
                pump(.03)
                hover_fill = scrollbar_canvas.itemcget(thumb_item, "fill")
                expected_hover = scrollbar._apply_appearance_mode(scrollbar.cget("button_hover_color"))
                self.assertEqual(hover_fill, expected_hover)
                self.assertNotEqual(hover_fill, base_fill)
                scrollbar_canvas.event_generate("<Leave>")
                pump(.03)
                self.assertEqual(scrollbar_canvas.itemcget(thumb_item, "fill"),
                                 scrollbar._apply_appearance_mode(scrollbar.cget("button_color")))

                owned_flush = scrollbar_canvas.update_idletasks
                defer_owned_scrollbar_flush(settings)
                self.assertIs(scrollbar_canvas.update_idletasks, owned_flush)
                self.assertTrue(getattr(scrollbar_canvas, "_breakkeeper_deferred_idle", False))
                self.assertTrue(getattr(app.share_textbox._y_scrollbar._canvas, "_breakkeeper_deferred_idle", False))
                share_flush = app.share_textbox._y_scrollbar._canvas.update_idletasks
                defer_owned_scrollbar_flush(app.share_textbox)
                self.assertIs(app.share_textbox._y_scrollbar._canvas.update_idletasks, share_flush)

                unrelated = ctk.CTkScrollbar(app.root, command=lambda *_args: None)
                defer_owned_scrollbar_flush(unrelated)
                self.assertFalse(getattr(unrelated._canvas, "_breakkeeper_deferred_idle", False))
                unrelated.destroy()

                invoke_tab(app.tabview, "Status")
                pump(.05)
                hidden_focus_targets = [app.share_textbox._textbox]
                hidden_focus_targets.extend(
                    control._canvas for control in app._settings_sections["Zaawansowane"].winfo_children()
                    if isinstance(control, (ctk.CTkButton, ctk.CTkSwitch, ctk.CTkOptionMenu, ctk.CTkCheckBox))
                )
                self.assertTrue(hidden_focus_targets)
                for target in hidden_focus_targets:
                    if target.winfo_viewable():
                        self.assertFalse(navigation_focus_allowed(target), str(target))
                start_widget = app.start_btn._canvas
                self.assertTrue(start_widget.winfo_viewable())
                self.assertTrue(navigation_focus_allowed(start_widget))
                paths = []
                current = start_widget
                for _ in range(120):
                    current = current.tk_focusNext()
                    path = str(current)
                    if path == str(start_widget) or path in paths:
                        break
                    paths.append(path)
                self.assertTrue(paths, "tk_focusNext did not traverse the active Status controls")
                self.assertTrue(all(str(target) not in paths for target in hidden_focus_targets),
                                [(str(target), target.winfo_ismapped(), target.winfo_viewable(),
                                  navigation_focus_allowed(target)) for target in hidden_focus_targets
                                 if str(target) in paths])

    def test_early_click_last_intent_and_independent_basic_readiness(self):
        with status_app(prepare_settings=False) as app:
            invoke_tab(app.tabview, "Statystyki")
            self.assertEqual(app.tabview.get(), "Status")
            invoke_tab(app.tabview, "Status")
            self.assertIsNone(app._view_request)
            invoke_tab(app.tabview, "Statystyki")
            invoke_tab(app.tabview, "Ustawienia")
            prepare_until(app, lambda: app.tabview.get() == "Ustawienia")
            self.assertIn("settings-basic", app._prepared_views)
            self.assertNotIn("settings-advanced", app._prepared_views)
            self.assertEqual(list(app._settings_sections), ["Najważniejsze"])
            pending = app._view_warmup_after_id
            self.assertIsNotNone(pending)
            invoke_tab(app.tabview, "Status")
            self.assertEqual(app.tabview.get(), "Status")
            self.assertNotEqual(app._view_warmup_after_id, pending)
            invoke_tab(app.tabview, "Ustawienia")
            self.assertEqual(app.tabview.get(), "Ustawienia")
            baseline = app.work_time_var.get()
            app.work_time_var.set("47")
            with mock.patch.object(app, "_ask_settings_changes", return_value="stay"):
                invoke_tab(app.settings_tabs, "Zaawansowane")
            self.assertEqual(app.settings_tabs.get(), "Najważniejsze")
            self.assertEqual(app.work_time_var.get(), "47")
            with mock.patch.object(app, "_ask_settings_changes", return_value="discard"):
                invoke_tab(app.settings_tabs, "Zaawansowane")
            self.assertEqual(app.work_time_var.get(), baseline)
            invoke_tab(app.settings_tabs, "Najważniejsze")
            self.assertIsNone(app._view_request)
            invoke_tab(app.settings_tabs, "Zaawansowane")
            invoke_tab(app.tabview, "Status")
            app.work_time_var.set("47")
            prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
            self.assertEqual(app.tabview.get(), "Status")
            self.assertEqual(app.work_time_var.get(), "47")
            self.assertTrue(app.settings_dirty())
            assert_retained_prepaint_is_safe(self, app)

    def test_pause_readonly_and_cancel_do_not_leave_scheduler_or_hide_selection(self):
        with status_app(prepare_settings=False) as app:
            app.is_break = True
            app.root.update()
            generation = app._view_warmup_generation
            app._warm_view_step(generation)
            self.assertIsNone(app._view_warmup_after_id)
            self.assertFalse(app._prepared_views)
            app.is_break = False
            app._read_only_profile = True
            app._schedule_view_warmup(0)
            self.assertIsNone(app._view_warmup_after_id)
            app._read_only_profile = False
            app._schedule_view_warmup(0)
            app._cancel_view_warmup()
            app._warm_view_step(generation)
            self.assertIsNone(app._view_warmup_after_id)
            self.assertFalse(app._prepared_views)
            frame = app.tabview.tab("Status")
            app._view_prepaint[frame] = app._view_warmup_generation
            app._release_view_prepaint()
            self.assertEqual(frame.winfo_manager(), "grid")

    def test_status_and_cheap_draft_start_immediately_then_prepare_without_side_effects(self):
        with status_app(prepare_settings=False) as app:
            self.assertFalse(hasattr(app, "settings_tabs"))
            self.assertFalse(hasattr(app, "stats_content"))
            self.assertFalse(app.settings_dirty())
            app.start_timer(show_choice_dialog=False)
            deadline = app.timer_engine._deadline
            before = app.stats.snapshot()
            draft = app._settings_form_values()
            app_bytes = app.config_manager.user_file.read_bytes()
            prepare_until(app, lambda: all(part in app._prepared_views for part in app._VIEW_ORDER))
            self.assertEqual(app.tabview.get(), "Status")
            self.assertEqual(app.settings_tabs.get(), "Najważniejsze")
            self.assertEqual(app.stats_view_var.get(), "Przegląd")
            self.assertEqual(app.stats.snapshot(), before)
            self.assertEqual(app._settings_form_values(), draft)
            self.assertFalse(app.settings_dirty())
            self.assertEqual(app.config_manager.user_file.read_bytes(), app_bytes)
            self.assertEqual(app.timer_engine._deadline, deadline)
            assert_retained_prepaint_is_safe(self, app)
            self.assertEqual(app._view_builders, {})
            self.assertIsNone(app._view_warmup_after_id)
