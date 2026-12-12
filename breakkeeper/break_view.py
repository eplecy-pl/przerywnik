from __future__ import annotations

import datetime as dt
import sys
import tkinter as tk
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path

import customtkinter as ctk
from PIL import Image, ImageTk

from . import window_placement as placement
from .accessibility import safe_break_background
from .app_paths import ASSETS_DIR
from .break_hotkey import HOTKEY_LABEL
from .content_policy import brand_material_due
from .feed_client import active_between
from .image_cache import ResizedImageCache
from .logging_utils import log_error
from .milestones import next_unseen_milestone
from .presets import effective_behavior
from .timer_engine import TimerState
from .ui_common import (
    STOP_MESSAGES,
    ToolTip,
    brand_material_kind,
    break_layout_metrics,
    get_safe_monitors,
    is_primary_monitor,
    should_fetch_remote_content,
)
from .ui_palette import COLORS, display_text


class BreakView:
    def trigger_test_break(self) -> None:
        if self.is_break or getattr(self, "_updating", False) or getattr(self, "_maintenance_busy", False) or getattr(self, "_read_only_profile", False) is True:
            self._settings_feedback("Podgląd będzie dostępny po zakończeniu przerwy lub aktualizacji.")
            return
        try:
            candidate = self._settings_candidate()
        except (ValueError, TypeError) as exc:
            self._settings_feedback(f"Popraw ustawienia przed podglądem. {exc}")
            return
        self._preview_config = deepcopy(candidate)
        self.quote_cycles_left = 3
        self._test_break_restore_running = self.is_running
        self._test_break_restore_work_time = self.work_time_left
        self._test_break_restore_engine = self.timer_engine.snapshot()
        self._test_break_restore_flow_grant = getattr(self, "_flow_grant_active", False)
        self.is_running = True
        self.is_test_break = True
        self.break_time_left = 10
        self.is_break = True
        self._preview_focus = self.root.focus_get()
        self._set_status_feedback(text="Testuję ekran przerwy przez 10 sekund.")
        self._sync_status_buttons()
        try:
            self.trigger_break(test=True)
            mode = getattr(self, "preview_state_var", None)
            if not self._pass_through_break and mode is not None and mode.get() == "Po ukończeniu":
                self._break_ready_to_return = True
                self.timer_engine.mark_break_ready()
                self._show_break_ready()
            if self.is_test_break:
                self._preview_timeout = self.root.after(10000, self._end_preview_timeout)
        except Exception as exc:
            log_error("Nie udało się otworzyć podglądu", exc)
            self._finish_preview()
            self._settings_feedback("Nie udało się wyświetlić podglądu. Zmiany pozostały w ustawieniach; spróbuj ponownie.")

    def _end_preview_timeout(self):
        self._preview_timeout = None
        if self.is_test_break:
            self._finish_preview()

    def trigger_break(self, test: bool = False) -> None:
        if getattr(self, "_close_bubble", None):
            self._close_bubble.set_hidden(True)
        if getattr(self, "overlay_windows", None):
            self._destroy_overlay(self.overlay_windows[0])
        self._clear_flow_activity()
        if not test:
            self.stats.mark_break_started()
            self._telemetry_event("break_started", stage="break")
        self.is_break = True
        self.is_test_break = test
        self._sync_status_buttons()
        self.break_time_left = self.break_time_left if test else int(
            self.config.get("break_time_seconds", int(self.config["break_time_minutes"]) * 60)
        )
        self.timer_engine.begin_break(self.break_time_left)
        if not test:
            self._status_snoozed = False
        self._update_time_displays()
        self._active_break_seconds = self.break_time_left
        self._break_auto_close = bool(effective_behavior(self.config).get("auto_close_break_screen", False))
        self._return_key_down = False
        self._space_key_down = False
        self._break_space_armed = False
        self._break_ready_to_return = False
        self._break_pointer_down = False
        self._break_pointer_armed = False
        self._escape_key_down = False
        self._break_exit_requested = False
        self._break_exit_after_id = None
        self._break_ready_elements = []
        self._break_legal_labels = []
        self._refresh_next_result()
        self.quote_cycles_left = 3
        behavior = self._break_view_config.get("behavior", {})
        full_pass_through = bool(behavior.get("full_pass_through_break", False))
        self._pass_through_break = full_pass_through or bool(behavior.get("pass_through_break", False))
        if self._pass_through_break:
            self.current_quote = None
            self.current_brand_nudge = None
        else:
            self._install_break_input_bindings()
            self.current_quote = self._select_primary_quote(test=test)
            self.current_brand_nudge = self._select_brand_nudge(test=test)
        self._rendered_brand_nudge = None
        # Zdalne komunikaty high-priority nie mogą wejść do powierzchni,
        # której użytkownik nie może swobodnie opuścić.
        self.current_high_priority = None

        if not test:
            self._play_sound("SystemExclamation")
        self.break_windows = []
        self._break_completion_labels = []
        self.main_break_window = None
        self._logo_image_refs = []
        self._background_refs = []

        if self._pass_through_break:
            self._break_auto_close = True
            if not (self._show_full_passthrough_break() if full_pass_through else self._show_pass_through_break()):
                if test:
                    raise RuntimeError("Nie można przygotować podglądu bez blokowania.")
                self._set_status_feedback(text="Nie udało się pokazać przerwy bez blokowania. Przerwa zakończy się automatycznie.")
            self.update_break_ui()
            return

        monitors = get_safe_monitors(self.root)
        for i, monitor in enumerate(monitors):
            bw = tk.Toplevel(self.root)
            bw.withdraw()
            self.break_windows.append(bw)
            bw.overrideredirect(True)
            bw.attributes("-topmost", True)
            bw.configure(bg=self._break_bg_color())
            bw.geometry(f"{monitor.width}x{monitor.height}+{monitor.x}+{monitor.y}")
            self._apply_break_background(bw, monitor)

            is_main = is_primary_monitor(monitor, i, monitors)
            if is_main:
                self._build_main_break_window(bw, monitor)
            else:
                label = tk.Label(bw, text="Przerwa - odpocznij od ekranu", fg=self._break_fg("#eeeeee"), bg=self._break_bg_color(),
                                 font=("Segoe UI", 22), wraplength=max(200, monitor.width - 80))
                label.place(relx=0.5, rely=0.5, anchor="center")
                self._break_completion_labels.append(label)
            bw._breakkeeper_monitor = monitor
            self._bind_break_refocus_tree(bw)
        self._render_legal()
        self.update_break_ui()
        # Geometry and content are complete before any display shows a break.
        for window in self.break_windows:
            window.deiconify()
        if self.main_break_window is not None:
            self.main_break_window.grab_set()
            self.main_break_window.focus_force()
        self._schedule_break_refocus(delays=(80, 250, 700))

    def _show_pass_through_break(self) -> bool:
        monitors = get_safe_monitors(self.root)
        monitor = next((item for i, item in enumerate(monitors) if is_primary_monitor(item, i, monitors)), monitors[0])
        window = tk.Toplevel(self.root)
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.geometry(f"260x78+{monitor.x + max(0, monitor.width - 280)}+{monitor.y + 20}")
        bg = self._break_bg_color()
        fg = self._break_fg("white")
        window.configure(bg=bg)
        tk.Label(window, text="Przerwa", bg=bg, fg=fg, font=("Segoe UI", 12, "bold")).pack(pady=(6, 0))
        self.break_timer_lbl = tk.Label(window, text="", bg=bg, fg=fg, font=("Consolas", 23, "bold"))
        self.break_timer_lbl.pack()
        window.update_idletasks()
        if not placement.prepare_passthrough_window(window.winfo_id()):
            window.destroy()
            self.break_timer_lbl = None
            return False
        window._breakkeeper_monitor = monitor
        self.break_windows = [window]
        self.main_break_window = window
        self.break_action_btn = None
        self.break_snooze_buttons = ()
        # Unlike wm deiconify, Tk's normal state does not request focus.
        window.state("normal")
        return True

    def _show_full_passthrough_break(self) -> bool:
        from .break_hotkey import BreakHotkey
        hotkey = BreakHotkey()
        if not hotkey.start():
            return False
        windows = []
        try:
            monitors = get_safe_monitors(self.root)
            signature = tuple((m.x, m.y, m.width, m.height) for m in monitors)
            if not signature:
                raise RuntimeError("Brak monitorów")
            bg = self._break_bg_color()
            timer_label = None
            for monitor in monitors:
                window = tk.Toplevel(self.root)
                windows.append(window)
                window.withdraw()
                window.overrideredirect(True)
                window.attributes("-topmost", True)
                window.geometry(f"{monitor.width}x{monitor.height}+0+0")
                window.configure(bg=bg)
                window._breakkeeper_monitor = monitor
                tk.Label(window, text="Przerwa", bg=bg, fg=self._break_fg("white"), font=("Segoe UI", 32, "bold")).pack(expand=True)
                if timer_label is None:
                    timer_label = tk.Label(window, text="", bg=bg, fg=self._break_fg("white"), font=("Consolas", 44, "bold"))
                    timer_label.pack()
                tk.Label(window, text=f"Aby odłożyć: {HOTKEY_LABEL}", bg=bg, fg=self._break_fg("white"), font=("Segoe UI", 16)).pack(pady=32)
            # Flush all unmapped windows together before preparing their native
            # handles. None may become visible until every monitor is ready.
            self.root.update_idletasks()
            for window, monitor in zip(windows, monitors):
                if not placement.prepare_passthrough_window(window.winfo_id()):
                    raise RuntimeError("Nie udało się przygotować okna")
                bounds = placement.Rect(monitor.x, monitor.y, monitor.x + monitor.width, monitor.y + monitor.height)
                if not placement.apply_placement(window.winfo_id(), bounds) or placement.window_rect(placement.root_window_handle(window.winfo_id())) != bounds:
                    raise RuntimeError("Nie udało się ustawić okna na monitorze")
            self.break_windows = windows
            self.main_break_window = windows[0]
            self.break_timer_lbl = timer_label
            self.break_action_btn = None
            self.break_snooze_buttons = ()
            self._full_break_hotkey = hotkey
            self._full_break_monitors = signature
            self._full_break_poll_count = 0
            for window in windows:
                window.state("normal")
            self._full_break_poll_id = self.root.after(200, self._poll_full_passthrough_break)
            return True
        except (tk.TclError, RuntimeError, OSError):
            for window in windows:
                try:
                    window.destroy()
                except tk.TclError:
                    pass
            self.break_windows = []
            self.main_break_window = None
            self.break_timer_lbl = None
            self._full_break_hotkey = None
            hotkey.stop()
            return False

    def _poll_full_passthrough_break(self) -> None:
        self._full_break_poll_id = None
        hotkey = getattr(self, "_full_break_hotkey", None)
        if not hotkey or not self.is_break:
            return
        self._full_break_poll_count = getattr(self, "_full_break_poll_count", 0) + 1
        changed = False
        if self._full_break_poll_count >= 5:
            self._full_break_poll_count = 0
            signature = tuple((m.x, m.y, m.width, m.height) for m in get_safe_monitors(self.root))
            changed = signature != self._full_break_monitors
        if not hotkey.thread.is_alive() or hotkey.consume() or changed:
            self.snooze_break()
            return
        self._full_break_poll_id = self.root.after(200, self._poll_full_passthrough_break)

    def _build_main_break_window(self, bw: tk.Toplevel, monitor) -> None:
        self.main_break_window = bw
        if not getattr(self, "_break_input_tag", None):
            self._install_break_input_bindings()
        bw._breakkeeper_monitor = monitor

        bg = self._break_bg_color()
        layout = break_layout_metrics(monitor)
        widget_scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        scale = min(max(.70, min(1.42, min(monitor.width / 1920, monitor.height / 1080))) * widget_scale,
                    monitor.height / 850, monitor.width / 950)
        compact = (monitor.height <= 720 or monitor.width <= 1000
                   or monitor.height / max(scale, .1) < 850 or monitor.width / max(scale, .1) < 1100)
        layout["compact"] = int(compact)
        layout["content_width"] = min(monitor.width - 48, round(1400 * scale))
        self._break_layout = layout
        # Native labels retain a deliberate solid reading surface while the
        # configured, already dimmed image remains visible around them.
        container = bw
        self._break_content_container = None

        def label(text, pixels, color="white", weight="normal", family="Segoe UI"):
            return tk.Label(container, text=text, bg=bg, fg=self._break_fg(color),
                            font=(family, -max(12, round(pixels * scale)), weight),
                            wraplength=layout["content_width"], justify="center")

        context = label(self._text("break_context"), 16, "#929c96")
        if not compact:
            context.place(relx=.5, rely=.14, anchor="center")
        title = label(self._text("break_title"), 70, weight="bold")
        title.place(relx=.5, rely=.245, anchor="center")
        quote_zone = tk.Frame(container, bg=bg)
        quote_height = round(monitor.height * .09)
        quote_zone.place(relx=.5, rely=.355, anchor="n", width=layout["content_width"], height=quote_height)
        self._break_quote_height = quote_height
        self.quote_lbl = tk.Label(quote_zone, text="", bg=bg, fg=self._break_fg("#d0d0d0"),
                                  font=("Segoe UI", -max(17, round(28 * scale)), "italic"),
                                  wraplength=layout["content_width"] - 24, justify="center")
        self.quote_lbl.pack(fill="x", padx=12)
        self.action_lbl = label("", 14)

        if self._break_view_config["appearance"].get("show_timer", True):
            self.break_timer_lbl = label("", 128, "#ff5555", "bold", "Consolas")
            self.break_timer_lbl.place(relx=.5, rely=.545, anchor="center")
        else:
            self.break_timer_lbl = None
        self.break_inst_lbl = label(self._text("break_instruction_active"), 24, "#44ff44", "bold")
        self.break_inst_lbl.place(relx=.5, rely=.715, anchor="center")

        material_zone = tk.Frame(container, bg=bg)
        material_zone.place(relx=.5, rely=.805, anchor="n", width=layout["content_width"],
                            height=round(monitor.height * .08))
        self.material_frame = tk.Frame(material_zone, bg=bg)
        self.material_frame.pack(fill="both", expand=True)
        self.material_body_lbl = tk.Label(self.material_frame, text="", bg=bg, fg=self._break_fg("#bfd7ca"),
                                          font=("Segoe UI", -max(15, round(18 * scale))),
                                          wraplength=layout["content_width"] - 24, justify="center")
        self.material_body_lbl.pack(fill="x", padx=12)
        self.material_link_lbl = label("", 12)
        self.legal_lbl = self._create_break_legal_label(bw, monitor)
        self.link_feedback_lbl = label("", 12, "#b8c2cc")
        self.link_feedback_lbl.place(x=24, y=monitor.height - 76, anchor="sw")
        if self._break_view_config["appearance"].get("show_space_hint", True) and not compact:
            self.space_hint_lbl = label(self._text("space_hint_default"), 14, "#929c96")
            self.space_hint_lbl.place(x=24, y=monitor.height - 52, anchor="sw")
        else:
            self.space_hint_lbl = None
        self._break_active_elements = dict(context=context, title=title, quote_slot=quote_zone,
                                            quote=self.quote_lbl, timer=self.break_timer_lbl,
                                            instruction=self.break_inst_lbl, material_slot=material_zone,
                                            feedback=self.link_feedback_lbl, hint=self.space_hint_lbl)

        self._render_current_quote()
        self._render_current_brand_nudge()
        self._render_brand_footer(bw, bg, layout)

        snooze_actions = ctk.CTkFrame(bw, width=layout["snooze_width"],
                                    height=layout["snooze_height"], fg_color="transparent",
                                    corner_radius=0)
        snooze_actions.grid_propagate(False)
        snooze_actions.grid_rowconfigure(0, weight=1)
        snooze_buttons = []
        for column, key, fallback in ((0, "snooze_short_seconds", 30), (1, "snooze_long_seconds", 300)):
            seconds = int(self._break_view_config.get(key, fallback))
            minutes, rest = divmod(seconds, 60)
            caption = (f"{minutes} min {rest} s" if rest else f"{minutes} min") if minutes else f"{seconds} s"
            snooze_actions.grid_columnconfigure(column, weight=1, uniform="snooze")
            button = ctk.CTkButton(
                snooze_actions, text=f"Jeszcze\n{caption}",
                font=("Segoe UI", layout["snooze_font"], "bold"), width=1,
                height=layout["snooze_height"], fg_color=COLORS["secondary"],
                hover_color=COLORS["action_hover"],
                command=lambda seconds=seconds: self.snooze_break(seconds),
            )
            button.grid(row=0, column=column, sticky="nsew",
                        padx=(0, 2) if column == 0 else (2, 0))
            tooltip = ("Zamyka podgląd bez zapisywania zmian." if self.is_test_break else
                       f"Odkłada tę przerwę o {caption}. Nie zalicza jej jako ukończonej.")
            button._breakkeeper_tooltip = ToolTip(button, tooltip)
            snooze_buttons.append(button)
        snooze_actions.place(relx=0.98, rely=0.025, anchor="ne")
        self.break_action_btn = snooze_actions
        self.break_snooze_buttons = tuple(snooze_buttons)
        if self.is_test_break:
            tk.Label(bw, text="Podgląd - nie zapisuje zmian", fg=self._break_fg("#dddddd"), bg=bg,
                     font=("Segoe UI", 14)).place(relx=0.02, rely=0.025, anchor="nw")


    def _bind_break_refocus_tree(self, widget: tk.Misc) -> None:
        try:
            tag = getattr(self, "_break_input_tag", None)
            if tag:
                widget.bindtags((tag, *(item for item in widget.bindtags() if item != tag)))
        except tk.TclError:
            return
        for child in widget.winfo_children():
            self._bind_break_refocus_tree(child)

    def _create_break_legal_label(self, window, monitor):
        if window is not self.main_break_window:
            return None
        scale = min(max(.70, min(1.42, min(monitor.width / 1920, monitor.height / 1080)))
                    * ctk.ScalingTracker.get_widget_scaling(self.root), monitor.height / 700)
        margin = max(16, round(24 * scale))
        label = tk.Label(window, text="", font=("Segoe UI", -max(12, round(14 * scale))),
                         fg=self._break_fg("#b8c2cc"), bg=self._break_bg_color(), justify="left",
                         wraplength=max(240, monitor.width - 2 * margin - round(190 * scale)))
        label.place(x=margin, y=monitor.height - margin, anchor="sw")
        if not hasattr(self, "_break_legal_labels"):
            self._break_legal_labels = []
        self._break_legal_labels.append(label)
        return label

    def _break_footer_logo(self, target_w: int) -> ImageTk.PhotoImage:
        logo_path = ASSETS_DIR / self.brand.logo_file
        stat = logo_path.stat()
        logo_source = (logo_path, stat.st_mtime_ns, stat.st_size)
        key = (*logo_source, target_w)
        cached = getattr(self, "_break_footer_logo_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        original = (self._header_logo_image.cget("light_image")
                    if getattr(self, "_header_logo_source", None) == logo_source
                    else None)
        with (nullcontext(original) if original is not None else Image.open(logo_path)) as pil_img:
            target_h = int(pil_img.height * (target_w / max(1, pil_img.width)))
            size = (target_w, target_h)
            if pil_img.mode in ("RGBA", "LA"):
                # Pillow's RGBA resize drops reducing_gap in its
                # internal alpha-premultiplied conversion.
                mode = {"RGBA": "RGBa", "LA": "La"}[pil_img.mode]
                resized = pil_img.convert(mode).resize(
                    size, Image.Resampling.LANCZOS, reducing_gap=3.0
                ).convert(pil_img.mode)
            else:
                resized = pil_img.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0)
        logo_img = ImageTk.PhotoImage(resized, master=self.root)
        self._break_footer_logo_cache = (key, logo_img)
        return logo_img

    def _prepare_break_assets(self) -> None:
        """Prepare configured static images without creating break windows."""
        try:
            monitors = get_safe_monitors(self.root)
            appearance = self.config["appearance"]
            if appearance.get("show_brand_footer", True):
                primary = next((monitor for i, monitor in enumerate(monitors)
                                if is_primary_monitor(monitor, i, monitors)), None)
                if primary is not None:
                    try:
                        self._break_footer_logo(break_layout_metrics(primary)["footer_logo_width"])
                    except (OSError, ValueError, tk.TclError):
                        pass  # The normal renderer can fall back to the brand name.
            path = str(appearance.get("background_image", "")).strip()
            if path:
                bg = self._break_bg_color()
                for monitor in monitors:
                    self._break_background_cache.load_resized(path, monitor.width, monitor.height,
                                                              background_color=bg)
        except (OSError, ValueError, tk.TclError):
            pass  # A break still has its ordinary lazy image and fallback path.

    def _render_brand_footer(self, bw: tk.Toplevel, bg: str, layout: dict[str, int]) -> None:
        if not self._break_view_config["appearance"].get("show_brand_footer", True):
            return
        logo_path = ASSETS_DIR / self.brand.logo_file
        footer = tk.Frame(bw, bg=bg)
        self._break_brand_footer = footer
        footer.place(relx=0.985, rely=0.985, anchor="se")
        tk.Label(footer, text=self.brand.copy("signature"), font=("Segoe UI", layout["footer_font"], "italic"), fg=self._break_fg("#b8c2cc"), bg=bg).pack(pady=(0, 4))
        if logo_path.exists():
            try:
                logo_img = self._break_footer_logo(layout["footer_logo_width"])
                self._logo_image_refs.append(logo_img)
                logo = tk.Label(footer, image=logo_img, bg=bg)
                logo.pack()
            except Exception:
                tk.Label(footer, text=self.brand.brand_name, font=("Segoe UI", layout["footer_font"]), fg=self._break_fg("#b8c2cc"), bg=bg).pack()
        else:
            tk.Label(footer, text=self.brand.brand_name, font=("Segoe UI", layout["footer_font"]), fg=self._break_fg("#b8c2cc"), bg=bg).pack()

    def _select_brand_nudge(self, test: bool = False) -> dict | None:
        if test:
            candidates = [self.current_quote.get("brand_nudge")]
            candidates.extend(self.quote_repo.brand_nudges)
            prepared = [item for nudge in candidates if isinstance(nudge, dict)
                        and (item := self._prepare_brand_nudge(nudge, 25))]
            if not prepared or int(self._break_view_config.get("brand_ad_frequency", 4)) <= 0:
                return None
            index = getattr(self, "_preview_nudge_index", -1) + 1
            self._preview_nudge_index = index
            return prepared[index % len(prepared)]
        started = max(0, int(self.stats.snapshot().get("total_breaks_started", 0)))
        if getattr(self, "_brand_nudge_break_id", None) == started:
            cached = getattr(self, "_brand_nudge_for_break", None)
            return cached if self._prepare_brand_nudge(cached, started) else None
        self._brand_nudge_break_id = started
        self._brand_nudge_for_break = None
        if not brand_material_due(started, self.config.get("brand_ad_frequency", 4)):
            return None

        quote_nudge = (self.current_quote or {}).get("brand_nudge")
        prepared = self._prepare_brand_nudge(quote_nudge, started)
        if prepared:
            self._brand_nudge_for_break = prepared
            return prepared

        for material in self.remote_materials if should_fetch_remote_content(self.config) else []:
            prepared = self._prepare_brand_nudge(self._material_to_nudge(material), started)
            if prepared:
                self._brand_nudge_for_break = prepared
                return prepared

        for _ in range(max(1, len(getattr(self.quote_repo, "brand_nudges", [])))):
            prepared = self._prepare_brand_nudge(self.quote_repo.next_brand_nudge(started), started)
            if prepared:
                self._brand_nudge_for_break = prepared
                return prepared
        return None

    def _material_to_nudge(self, material: dict) -> dict:
        if not isinstance(material, dict):
            return {}
        return {
            "id": material.get("id", ""),
            "text": material.get("text") or material.get("body") or material.get("title", ""),
            "action_text": material.get("action_text") or material.get("cta_text", ""),
            "action_link": material.get("action_link") or material.get("url", ""),
            "action_link_key": material.get("action_link_key", ""),
            "content_kind": material.get("content_kind", ""),
            "_remote_material": True,
            "active_from": material.get("active_from", ""),
            "active_to": material.get("active_to", ""),
            "utm_campaign": material.get("utm_campaign", str(material.get("id", "break_material"))),
            "min_breaks_started": material.get("min_breaks_started", 6),
            "requires_mdr": bool(material.get("requires_mdr", False)),
            "requires_educational_disclaimer": bool(material.get("requires_educational_disclaimer", False)),
        }

    def _prepare_brand_nudge(self, nudge: dict | None, breaks_started: int) -> dict | None:
        if not isinstance(nudge, dict):
            return None
        view_config = self._break_view_config
        if nudge.get("_remote_material") and (
            not should_fetch_remote_content(view_config)
            or not active_between(nudge, dt.date.today().isoformat())
        ):
            return None
        if int(nudge.get("min_breaks_started", 0) or 0) > breaks_started:
            return None
        material_kind = brand_material_kind(nudge)
        content_config = view_config.get("content", {})
        if material_kind == "promotion" and not content_config.get("promotional_materials_enabled", True):
            return None
        if material_kind == "education" and not content_config.get("educational_materials_enabled", True):
            return None
        fingerprint = " ".join(
            str(nudge.get(key, ""))
            for key in ("id", "text", "action_text", "action_link", "action_link_key")
        ).lower()
        if self._is_checklist_material(nudge) and (
            view_config["appearance"].get("checklist_received") or not view_config["appearance"].get("show_checklist")
        ):
            return None
        if ("koszulka" in fingerprint) and breaks_started < 25:
            return None

        prepared = dict(nudge)
        prepared["content_kind"] = material_kind
        link_key = str(prepared.get("action_link_key", "")).strip()
        if link_key:
            prepared["action_link"] = getattr(self.brand, link_key, "")
        if not str(prepared.get("text", "")).strip():
            return None
        return prepared

    def _select_primary_quote(self, test: bool = False) -> dict:
        if test:
            config = self._break_view_config
            candidates = [quote for quote in self.quote_repo.all_quotes(config.get("content", {}).get("tone_mode"))
                          if self._primary_quote_allowed(quote)
                          and (not quote.get("_remote_quote") or should_fetch_remote_content(config))]
            if candidates:
                index = getattr(self, "_preview_quote_index", -1) + 1
                self._preview_quote_index = index
                return candidates[index % len(candidates)]
            return {"text": "Zmień pozycję i daj oczom odpocząć."}
        self.quote_repo.remote_enabled = should_fetch_remote_content(self.config)
        started = self.stats.snapshot().get("total_breaks_started", 0)
        quote_count = max(1, len(self.quote_repo.all_quotes()))
        for _ in range(quote_count):
            quote = self.quote_repo.next_quote(None if test else started)
            if self._primary_quote_allowed(quote):
                return quote
        return {
            "text": self._text("break_context"),
            "requires_educational_disclaimer": False,
        }

    def _primary_quote_allowed(self, quote: dict) -> bool:
        view_config = self._break_view_config
        content = view_config.get("content", {})
        kind = brand_material_kind(quote)
        if kind == "promotion" and not content.get("promotional_materials_enabled", True):
            return False
        material = kind == "promotion" or any(quote.get(key) for key in (
            "action_text", "action_link", "action_link_key")) or self._is_checklist_material(quote)
        if not material:
            return True
        if int(view_config.get("brand_ad_frequency", 4)) <= 0:
            return False
        if kind == "education" and not content.get("educational_materials_enabled", True):
            return False
        appearance = view_config.get("appearance", {})
        if self._is_checklist_material(quote) and (appearance.get("checklist_received")
                                                  or not appearance.get("show_checklist", True)):
            return False
        return True

    @staticmethod
    def _is_checklist_material(item: dict) -> bool:
        if item.get("action_link_key") == "checklist_url" or item.get("material_id") == "checklista-zdrowego-biurka":
            return True
        if item.get("id") in {"materialy-eplecy-checklista-49", "checklista-zdrowego-biurka"}:
            return True
        if item.get("id") in {"biurko-monitor-01", "biurko-laptop-stanowisko-48"}:
            return bool(item.get("action_link") or item.get("action_text"))
        # Already cached legacy records may lack the explicit material marker.
        from urllib.parse import urlsplit
        try:
            link = urlsplit(str(item.get("action_link", "")))
        except ValueError:
            return False
        return link.hostname in {"eplecy.pl", "www.eplecy.pl"} and link.path.rstrip("/") == "/checklista-zdrowego-biurka"

    def _open_checklist_from_settings(self) -> None:
        # Opening the delivery page does not prove receipt. Only the existing
        # explicit user preference changes checklist_received on Save.
        self._open_link_safe(self.brand.checklist_url)

    def _remove_checklist_panel_trace(self) -> None:
        previous = getattr(self, "_checklist_received_trace", None)
        if previous is not None:
            variable, trace = previous
            variable.trace_remove("write", trace)
            self._checklist_received_trace = None

    def _render_current_quote(self) -> None:
        if not self.current_quote or not hasattr(self, "quote_lbl"):
            return
        self.quote_lbl.config(text=display_text(self.current_quote.get("text", "")))
        height = getattr(self, "_break_quote_height", None)
        if height is not None:
            self.quote_lbl.update_idletasks()
            if self.quote_lbl.winfo_reqheight() > height:
                # Never crop a remote wall of text or move the timer. Local
                # candidates are measured in the very same font and fixed slot.
                candidates = [quote for quote in self.quote_repo.all_quotes(self._break_view_config.get("content", {}).get("tone_mode"))
                              if not quote.get("_remote_quote") and self._primary_quote_allowed(quote)]
                candidates.append({"text": "Zmień pozycję i daj oczom odpocząć."})
                for quote in candidates:
                    self.quote_lbl.config(text=display_text(quote.get("text", "")))
                    self.quote_lbl.update_idletasks()
                    if self.quote_lbl.winfo_reqheight() <= height:
                        self.current_quote = quote
                        break
        if hasattr(self, "action_lbl"):
            self.action_lbl.pack_forget()
        self._render_legal()

    def _render_current_brand_nudge(self) -> None:
        self._rendered_brand_nudge = None
        if not hasattr(self, "material_frame"):
            return
        if not self.current_brand_nudge or getattr(self, "_break_layout", {}).get("compact"):
            self.material_frame.pack_forget()
            self._render_legal()
            return
        if not self.material_frame.winfo_ismapped():
            self.material_frame.pack(fill="both", expand=True)
        self._rendered_brand_nudge = self.current_brand_nudge
        self.material_body_lbl.config(text=display_text(self.current_brand_nudge.get("text", "")))
        self.material_body_lbl.update_idletasks()
        # A withdrawn top-level can still report a 1px placeholder, so use
        # the material slot's explicit geometry until the native window maps.
        slot = self.material_frame.master
        allocated = slot.winfo_height()
        if allocated <= 1 and hasattr(slot, "place_info"):
            allocated = int(slot.place_info().get("height") or 0)
        if self.material_body_lbl.winfo_reqheight() > allocated:
            self.material_frame.pack_forget()
            self._rendered_brand_nudge = None
        # Wymuszony ekran przerwy nie otwiera stron. Materiał zostaje spokojnym,
        # pasywnym kontekstem, a użytkownik zachowuje pełną kontrolę nad wyjściem.
        self.material_link_lbl.pack_forget()
        self._render_legal()

    def _render_legal(self) -> None:
        labels = list(getattr(self, "_break_legal_labels", []))
        if hasattr(self, "legal_lbl") and self.legal_lbl not in labels:
            labels.append(self.legal_lbl)
        if not labels:
            return
        disclaimers = []
        for item in (self.current_quote or {}, getattr(self, "_rendered_brand_nudge", {}) or {}):
            if item.get("requires_educational_disclaimer"):
                disclaimers.append(self.brand.copy("educational_disclaimer"))
            if item.get("requires_mdr"):
                disclaimers.append(self.brand.copy("mdr_disclaimer"))
        unique = []
        for item in disclaimers:
            if item and item not in unique:
                unique.append(item)
        for label in labels:
            label.config(text=display_text(" ".join(unique)))
        self._position_break_auxiliary()

    def _position_break_auxiliary(self) -> None:
        legal = getattr(self, "legal_lbl", None)
        window = getattr(self, "main_break_window", None)
        if legal is None or window is None or not hasattr(window, "_breakkeeper_monitor"):
            return
        if getattr(self, "_break_ready_to_return", False):
            for widget in (legal, getattr(self, "space_hint_lbl", None), getattr(self, "link_feedback_lbl", None)):
                if widget is not None:
                    widget.place_forget()
            return
        monitor = window._breakkeeper_monitor
        scale = min(max(.70, min(1.42, min(monitor.width / 1920, monitor.height / 1080)))
                    * ctk.ScalingTracker.get_widget_scaling(self.root), monitor.height / 700)
        margin = max(16, round(24 * scale))
        gap = max(8, round(8 * scale))
        footer = getattr(self, "_break_brand_footer", None)
        footer_width = 0
        if footer is not None and footer.winfo_exists() and footer.master is window:
            footer.update_idletasks()
            footer_width = footer.winfo_reqwidth() + gap
        wrap = max(100, monitor.width - 2 * margin - footer_width)
        # One bottom-left column, including after content/setting changes.
        bottom = monitor.height - margin
        widgets = [legal]
        for name in ("space_hint_lbl", "link_feedback_lbl"):
            widget = getattr(self, name, None)
            if widget is not None:
                if getattr(self, "_break_ready_to_return", False):
                    widget.place_forget()
                else:
                    widgets.append(widget)
        visible = []
        for widget in widgets:
            if widget.cget("text"):
                widget.configure(justify="left", anchor="w", wraplength=wrap)
                visible.append(widget)
            else:
                widget.place_forget()
        if visible:
            window.update_idletasks()
        for widget in visible:
            widget.place(x=margin, y=bottom, anchor="sw")
            bottom -= widget.winfo_reqheight() + gap

    def update_break_ui(self) -> None:
        if not self.is_break:
            return
        if getattr(self, "_break_ready_to_return", False):
            self._show_break_ready()
            return
        if getattr(self, "break_timer_lbl", None) is not None:
            mins = max(0, self.break_time_left) // 60
            secs = max(0, self.break_time_left) % 60
            self.break_timer_lbl.config(text=f"{mins:02d}:{secs:02d}")
        self._set_tray_title(self._tray_title_text())

    def cycle_quote(self, _event: tk.Event | None = None) -> str | None:
        if not self.is_break:
            return None
        if getattr(self, "_break_ready_to_return", False):
            return "break"
        if self.quote_cycles_left <= 0:
            messages = self.stop_messages or STOP_MESSAGES
            self.current_quote = {
                "text": messages[self.stats.snapshot().get("total_breaks_started", 0) % len(messages)],
                "requires_educational_disclaimer": False,
            }
            self.current_brand_nudge = None
            if hasattr(self, "quote_lbl"):
                self.quote_lbl.config(text=display_text(self.current_quote["text"]))
            if hasattr(self, "action_lbl"):
                self.action_lbl.pack_forget()
            self._render_current_brand_nudge()
            self._render_legal()
            return "break"
        self.quote_cycles_left -= 1
        self.current_quote = self._select_primary_quote(test=self.is_test_break)
        self.current_brand_nudge = self._select_brand_nudge(test=self.is_test_break)
        self._render_current_quote()
        self._render_current_brand_nudge()
        return "break"

    def _install_break_input_bindings(self) -> None:
        # First bindtag consumes READY input before CTk button, logo and window
        # handlers. A single tag also covers secondary monitors and child canvases.
        tag = f"PrzerywnikBreak{id(self)}"
        self._break_input_tag = tag
        self._break_input_commands = []
        bindings = {
            "<ButtonPress-1>": lambda event: self._on_break_pointer(True),
            "<ButtonRelease-1>": lambda event: self._on_break_pointer(False),
            "<KeyPress-Return>": self.on_enter_break,
            "<KeyRelease-Return>": self.on_return_key_release,
            "<KeyPress-Escape>": lambda event: self._on_break_key("escape", True),
            "<KeyRelease-Escape>": lambda event: self._on_break_key("escape", False),
            "<KeyPress-space>": lambda event: self._on_break_key("space", True),
            "<KeyRelease-space>": lambda event: self._on_break_key("space", False),
        }
        for sequence, callback in bindings.items():
            command = self.root.bind_class(tag, sequence, callback)
            self._break_input_commands.append((sequence, command))

    def _cancel_break_after(self, attribute: str) -> None:
        after_id = getattr(self, attribute, None)
        if after_id is not None:
            self.root.after_cancel(after_id)
            setattr(self, attribute, None)

    @staticmethod
    def _break_double_click_ms() -> int:
        if sys.platform == "win32":
            import ctypes
            return max(1, min(5000, int(ctypes.windll.user32.GetDoubleClickTime())))
        return 500

    def _mark_break_return_intent(self) -> None:
        self._break_exit_requested = True
        self._cancel_break_after("_break_exit_after_id")
        self._cancel_break_refocus()
        for item in getattr(self, "_break_ready_elements", []):
            item["action"].configure(text=self._text("break_ready_pending"), fg_color="#106b38")

    def _queue_break_return(self) -> None:
        self._cancel_break_after("_break_exit_after_id")
        if not getattr(self, "_break_exit_requested", False):
            return
        def finish() -> None:
            self._break_exit_after_id = None
            held = any(getattr(self, name, False) for name in (
                "_return_key_down", "_escape_key_down", "_space_key_down", "_break_pointer_down"))
            if self.is_break and self._break_ready_to_return and not held:
                self.return_to_work()
        # Keep the overlay alive through the native double-click interval, so
        # the second click cannot reach an application underneath it.
        self._break_exit_after_id = self.root.after(self._break_double_click_ms(), finish)

    def _on_break_pointer(self, pressed: bool) -> str | None:
        ready = getattr(self, "_break_ready_to_return", False)
        if pressed:
            fresh = not getattr(self, "_break_pointer_down", False)
            self._break_pointer_down = True
            self._break_pointer_armed = ready and fresh
            if ready:
                self._cancel_break_after("_break_exit_after_id")
                if fresh:
                    self._mark_break_return_intent()
        else:
            armed = getattr(self, "_break_pointer_armed", False)
            self._break_pointer_down = False
            self._break_pointer_armed = False
            if ready and (armed or getattr(self, "_break_exit_requested", False)):
                self._queue_break_return()
            elif not ready:
                self._schedule_break_refocus(delays=(80, 250))
        return "break" if ready else None

    def _on_break_key(self, key: str, pressed: bool) -> str:
        down_attr = {"return": "_return_key_down", "escape": "_escape_key_down",
                     "space": "_space_key_down"}[key]
        release_attr = {"return": "_return_release_id", "escape": "_escape_release_id",
                        "space": "_space_release_id"}[key]
        armed_attr = f"_break_{key}_armed"
        ready = getattr(self, "_break_ready_to_return", False)
        if pressed:
            self._cancel_break_after(release_attr)
            if getattr(self, down_attr, False):
                return "break"
            setattr(self, down_attr, True)
            setattr(self, armed_attr, ready)
            if ready:
                self._mark_break_return_intent()
            elif key == "escape":
                self.snooze_break()
            elif key == "space":
                self.cycle_quote()
        else:
            self._cancel_break_after(release_attr)
            def release() -> None:
                setattr(self, release_attr, None)
                setattr(self, down_attr, False)
                armed = getattr(self, armed_attr, False)
                setattr(self, armed_attr, False)
                if (armed or getattr(self, "_break_exit_requested", False)) and self.is_break and self._break_ready_to_return:
                    self._queue_break_return()
            # Tk/Windows autorepeat can produce release/press pairs. A press
            # cancels this reset, retaining the latch across the READY boundary.
            setattr(self, release_attr, self.root.after(60, release))
        return "break"

    def on_enter_break(self, _event: tk.Event | None = None) -> str:
        return self._on_break_key("return", True)

    def on_return_key_release(self, _event: tk.Event | None = None) -> str:
        return self._on_break_key("return", False)

    def _finish_preview(self) -> None:
        try:
            self._close_break_windows()
        finally:
            self.is_break = False
            self.is_test_break = False
            self._break_ready_to_return = False
            self._preview_config = None
            self.current_high_priority = None
            self.is_running = self._test_break_restore_running
            self.work_time_left = self._test_break_restore_work_time if self.is_running else 0
            if self._test_break_restore_engine is not None:
                self.timer_engine.restore(self._test_break_restore_engine)
                self.work_time_left = self.timer_engine.remaining_seconds()
                self._session_started_monotonic = self.timer_engine.clock()
                if self.timer_engine.state == TimerState.AFK_PAUSED:
                    self._afk_start_time = self._session_started_monotonic
            self._flow_grant_active = bool(getattr(self, "_test_break_restore_flow_grant", False))
            self._set_status_feedback(text="Podgląd zamknięty. Zmiany pozostały w ustawieniach.")
            self._sync_status_buttons()
            self._update_time_displays()
            focus = getattr(self, "_preview_focus", None)
            if focus is not None:
                try:
                    focus.focus_set()
                except tk.TclError:
                    pass

    def snooze_break(self, seconds: int | None = None) -> None:
        if not self.is_break:
            return
        if self.is_test_break:
            self._finish_preview()
            return
        if getattr(self, "_break_ready_to_return", False):
            self.return_to_work()
            return
        # Explicit duration choices override automatic Flow extension.
        # The existing snoozed state gates this flag across normal transitions;
        # preview returns above and preserves the interrupted countdown's policy.
        self._fixed_snooze = True
        self.stats.mark_snooze()
        self._telemetry_event("snooze", stage="break")
        self._close_break_windows()
        self.is_break = False
        self._break_ready_to_return = False
        self.current_high_priority = None
        self.work_time_left = (int(self.config.get("snooze_long_seconds", 300))
                               if seconds is None else seconds)
        self.timer_engine.start_work(self.work_time_left, reset_flow=False, preserve_worked=True)
        self._reset_notification_tracking()
        self._status_snoozed = True
        self._session_started_monotonic = self.timer_engine.clock()
        self._refresh_stats_labels()
        self._sync_status_buttons()
        self._update_time_displays()

    def _complete_break(self) -> None:
        if not self.is_break:
            return
        if self.is_test_break:
            self._finish_preview()
            return
        if getattr(self, "_break_ready_to_return", False):
            return
        # Transition before touching persistent counters: a retry must not
        # credit the same deadline twice, including after a save failure.
        self._break_ready_to_return = True
        if sys.platform == "win32":
            import ctypes
            for name, virtual_key in (("_return_key_down", 0x0D),
                                      ("_escape_key_down", 0x1B),
                                      ("_space_key_down", 0x20),
                                      ("_break_pointer_down", 0x01)):
                if ctypes.windll.user32.GetAsyncKeyState(virtual_key) & 0x8000:
                    setattr(self, name, True)
        self.break_time_left = 0
        self.timer_engine.mark_break_ready()
        break_seconds = getattr(self, "_active_break_seconds", int(self.config.get("break_time_seconds", 120)))
        self.stats.mark_break_completed(break_seconds)
        self._telemetry_event("break_completed", stage="break")
        if (getattr(self, "_quiet_system_break", False)
                or getattr(self, "_break_auto_close", effective_behavior(self.config).get("auto_close_break_screen", False))):
            self.return_to_work()
            return
        self._update_time_displays()
        self._show_break_ready()
        self._refresh_stats_labels()
        self._sync_status_buttons()

    def _show_break_ready(self) -> None:
        if getattr(self, "_break_ready_elements", []):
            return
        if getattr(self, "_break_content_container", None) is not None:
            self._break_content_container.place_forget()
        for widget in getattr(self, "_break_active_elements", {}).values():
            if widget is not None:
                widget.place_forget()
        old_action = getattr(self, "break_action_btn", None)
        self._hide_break_snooze_tooltips()
        if old_action is not None:
            old_action.place_forget()
            tooltip = getattr(old_action, "_breakkeeper_tooltip", None)
            if tooltip is not None:
                tooltip._hide()
        for label in getattr(self, "_break_completion_labels", []):
            label.place_forget()
        for label in getattr(self, "_break_legal_labels", []):
            label.place_forget()
        self._break_ready_elements = []
        for window in getattr(self, "break_windows", []):
            monitor = window._breakkeeper_monitor
            width, height = monitor.width, monitor.height
            base = max(.68, min(1.5, min(width / 1920, height / 1080)))
            bg = self._break_bg_color()
            panel = tk.Frame(window, bg=bg)
            action = ctk.CTkButton(panel, command=self._request_break_return)
            # CTk dimensions are logical; native Tk labels below use pixels.
            widget_scale = ctk.ScalingTracker.get_widget_scaling(action)
            scale = min(base * widget_scale, height / 700, width / 600)
            gap_scale = scale * (.65 if height <= 720 or width <= 1000 else 1)
            content_width = min(width - 48, round(1400 * scale))
            def label(text, size, color="white", bold=False):
                return tk.Label(panel, text=text, bg=bg, fg=self._break_fg(color),
                                font=("Segoe UI", -round(size * scale), "bold" if bold else "normal"),
                                wraplength=content_width, justify="center")
            title = label(self._text("break_ready_title"), 46, bold=True)
            action.configure(text=self._text("break_ready_action"), width=400 * scale / widget_scale,
                                  height=112 * scale / widget_scale, corner_radius=10 * scale / widget_scale,
                                  fg_color="#157f43", hover_color="#106b38", text_color="white",
                                  font=("Segoe UI", round(28 * scale / widget_scale), "bold"),
                                  )
            hint = label(self._text("break_ready_hint"), 18, "#c4cdd6")
            panel.update_idletasks()
            gap = round(48 * gap_scale)
            action_y = title.winfo_reqheight() + gap
            hint_y = action_y + action.winfo_reqheight() + gap
            panel_height = hint_y + hint.winfo_reqheight()
            panel.place(relx=.5, y=round(height * .485) - panel_height // 2,
                        anchor="n", width=content_width, height=panel_height)
            title.place(x=(content_width - title.winfo_reqwidth()) // 2, y=0)
            action.place(x=((content_width - action.winfo_reqwidth()) // 2) / widget_scale,
                         y=action_y / widget_scale)
            hint.place(x=(content_width - hint.winfo_reqwidth()) // 2, y=hint_y)
            self._break_ready_elements.append(dict(window=window, panel=panel, title=title,
                                                   action=action, hint=hint))
            self._bind_break_refocus_tree(window)
        if self._break_ready_elements:
            self.break_action_btn = self._break_ready_elements[0]["action"]
            try:
                self.break_action_btn.focus_set()
            except tk.TclError:
                pass
            self._refocus_break_window()
            self._schedule_break_refocus(delays=(250, 900))

    def _request_break_return(self) -> None:
        if self.is_break and getattr(self, "_break_ready_to_return", False):
            self._mark_break_return_intent()
            self._queue_break_return()

    def return_to_work(self) -> None:
        if not self.is_break or not getattr(self, "_break_ready_to_return", False):
            return
        if self.is_test_break:
            self._finish_preview()
            return
        self._break_ready_to_return = False
        self._quiet_system_break = False
        self._close_break_windows()
        self.is_break = False
        self.is_test_break = False
        self.current_high_priority = None
        self.is_running = True
        self.work_time_left = int(self.config["work_time_minutes"]) * 60
        self.timer_engine.start_work(self.work_time_left)
        self._session_started_monotonic = self.timer_engine.clock()
        self._reset_notification_tracking()
        self.stats.mark_work_return()
        self._status_snoozed = False
        self._telemetry_event("work_return", stage="return")
        self._refresh_stats_labels()
        self._schedule_support_prompt()
        self._sync_status_buttons()
        self._update_time_displays()
        milestone = next_unseen_milestone(self.stats.snapshot())
        if milestone:
            self._queue_milestone(milestone)
        if getattr(self, "_background_services_enabled", False):
            self._resume_notices()

    def _hide_break_snooze_tooltips(self) -> None:
        for button in getattr(self, "break_snooze_buttons", ()):
            tooltip = getattr(button, "_breakkeeper_tooltip", None)
            if tooltip is not None:
                tooltip._hide()

    def _close_break_windows(self) -> None:
        self._cancel_break_after("_preview_timeout")
        poll = getattr(self, "_full_break_poll_id", None)
        if poll is not None:
            self.root.after_cancel(poll)
            self._full_break_poll_id = None
        hotkey = getattr(self, "_full_break_hotkey", None)
        if hotkey is not None:
            hotkey.stop()
            self._full_break_hotkey = None
        self._hide_break_snooze_tooltips()
        self._cancel_break_refocus()
        for attribute in ("_return_release_id", "_escape_release_id", "_space_release_id", "_break_exit_after_id"):
            self._cancel_break_after(attribute)
        tag = getattr(self, "_break_input_tag", None)
        if tag:
            for sequence, command in getattr(self, "_break_input_commands", []):
                self.root.unbind_class(tag, sequence)
                if command:
                    self.root.deletecommand(command)
            self._break_input_tag = None
            self._break_input_commands = []
        self._break_exit_requested = False
        for bw in self.break_windows:
            try:
                if bw.winfo_exists():
                    try:
                        bw.grab_release()
                    except tk.TclError:
                        pass
                    bw.destroy()
            except tk.TclError:
                # A window may already have been destroyed by Windows/Tk.
                # Continue releasing the remaining monitors.
                pass
        self.break_windows = []
        self._pass_through_break = False
        self.main_break_window = None
        self.break_action_btn = None
        self.break_snooze_buttons = ()
        self._break_completion_labels = []
        self._break_ready_elements = []
        self._break_legal_labels = []
        self._logo_image_refs.clear()
        self._background_refs.clear()

    @property
    def _break_view_config(self) -> dict:
        return (getattr(self, "_preview_config", None) or self.config) if getattr(self, "is_test_break", False) else self.config

    def _break_bg_color(self) -> str:
        appearance = self._break_view_config["appearance"]
        background = safe_break_background(appearance.get("background_color"))
        theme = appearance.get("app_theme")
        light = theme == "light" or (theme == "system" and ctk.get_appearance_mode() == "Light")
        if (appearance.get("break_follows_theme", False) and light
                and background == "#050505" and not appearance.get("background_image")):
            return "#f4f6f4"
        return background

    def _break_fg(self, color: str) -> str:
        if self._break_bg_color() != "#f4f6f4":
            return color
        return {"#ff5555": "#ad2020", "#44ff44": "#12672c"}.get(color.lower(), "#303b34")

    def _apply_break_background(self, window: tk.Toplevel, monitor) -> None:
        path = str(self._break_view_config["appearance"].get("background_image", "")).strip()
        if not path:
            return
        image_path = Path(path)
        try:
            cache = getattr(self, "_break_background_cache", None)
            if cache is None:
                cache = ResizedImageCache()
                self._break_background_cache = cache
            image = cache.load_resized(image_path, monitor.width, monitor.height, background_color=self._break_bg_color())
            if image is None:
                return
            photo = ImageTk.PhotoImage(image)
            self._background_refs.append(photo)
            label = tk.Label(window, image=photo, borderwidth=0)
            label.place(x=0, y=0, relwidth=1, relheight=1)
        except Exception:
            pass

    # ---------- Notifications, tray, lifecycle ----------
    def _schedule_break_refocus(self, delays: tuple[int, ...] = (250, 900, 1800)) -> None:
        if (getattr(self, "_pass_through_break", False) or not getattr(self, "is_break", False) or not getattr(self, "break_windows", [])
                or getattr(self, "_break_exit_requested", False)):
            return
        if not hasattr(self, "_break_refocus_ids"):
            self._break_refocus_ids = set()
        for delay in delays:
            try:
                def refocus(token=None):
                    self._break_refocus_ids.discard(token[0])
                    if self.is_break and not getattr(self, "_break_exit_requested", False):
                        self._refocus_break_window()
                token = []
                token.append(self.root.after(delay, lambda token=token: refocus(token)))
                self._break_refocus_ids.add(token[0])
            except tk.TclError:
                break

    def _cancel_break_refocus(self) -> None:
        for after_id in getattr(self, "_break_refocus_ids", set()):
            self.root.after_cancel(after_id)
        self._break_refocus_ids = set()

    def _active_break_window(self):
        candidates = []
        if getattr(self, "main_break_window", None) is not None:
            candidates.append(self.main_break_window)
        candidates.extend(self.break_windows)
        for bw in candidates:
            try:
                if bw and bw.winfo_exists():
                    return bw
            except tk.TclError:
                continue
        return None

    def _refocus_break_window(self) -> None:
        if getattr(self, "_pass_through_break", False):
            return
        for name in ("_tray_exit_dialog", "_settings_changes_dialog"):
            dialog = getattr(self, name, None)
            if dialog is not None and dialog.winfo_exists():
                dialog.lift()
                return
        bw = self._active_break_window()
        if bw is None:
            return
        try:
            bw.attributes("-topmost", True)
            bw.lift()
            bw.focus_force()
            bw.grab_set()
        except tk.TclError:
            pass
