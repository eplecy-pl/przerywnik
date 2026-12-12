from __future__ import annotations

import queue
import threading
import tkinter as tk

import customtkinter as ctk
from PIL import Image

from . import native_tray
from .app_icon import apply_window_icon, create_app_icon
from .logging_utils import log_error
from .timer_engine import TimerState
from .ui_common import format_clock, tray_status_text
from .ui_palette import enable_keyboard_navigation
from .update_checker import is_newer_version


class TrayController:
    def _setup_tray(self) -> None:
        self._publish_tray_snapshot()
        def run_tray() -> None:
            try:
                self._last_tray_menu_key = self._tray_menu_spec[0]
                self.tray_icon = native_tray.Icon(
                    "przerywnik",
                    self._create_tray_image(),
                    self._tray_title_text(),
                    self._build_tray_menu(),
                    on_system_event=self._runtime_continuity.notify,
                )
                self.tray_icon.run()
            except Exception as exc:
                self.tray_icon = None
                log_error("Nie udało się uruchomić zasobnika systemowego", exc)
                try:
                    self.root.after(0, self._notify_tray_unavailable)
                except Exception:
                    pass

        threading.Thread(target=run_tray, daemon=True).start()

    def _build_tray_menu(self) -> native_tray.Menu:
        # Snapshot and immutable command spec are published on Tk's thread;
        # native menu callbacks never query Tk or the mutable timer engine.
        state_key, commands = self._tray_menu_spec
        items = []
        for index, (label, command) in enumerate(commands):
            if index == 1:
                items.append(native_tray.Menu.SEPARATOR)
            if command == "quit":
                if state_key[0] == TimerState.WORKING.value:
                    items.append(native_tray.MenuItem(lambda _item: self._tray_snapshot[0], None, enabled=False))
                items.append(native_tray.Menu.SEPARATOR)
            items.append(native_tray.MenuItem(
                label, lambda _icon, _item, command=command, expected=state_key:
                    self.root.after(0, self._dispatch_tray_command, expected, command),
                default=command == "panel"))
        return native_tray.Menu(*items, state_key=state_key)

    def _tray_state_key(self) -> tuple:
        return (self.timer_engine.state.value, self.is_running, self.is_break,
                bool(getattr(self, "_break_ready_to_return", False)),
                bool(getattr(self, "_quiet_system_break", False)),
                self._has_available_update(),
                getattr(self, "_tray_menu_epoch", 0))

    def _dispatch_tray_command(self, expected_state: tuple, command: str) -> None:
        # A native selection can wait in Tk's event queue after the popup closed.
        # Recheck here as well as in the backend's open-popup generation guard.
        if (getattr(self, "_closing", False) or getattr(self, "_updating", False)
                or (command != "quit" and expected_state != self._tray_state_key())):
            return
        actions = {"panel": self.show_window, "start": lambda: self.start_timer(show_choice_dialog=False),
                   "break": self.force_break_now, "pause": self.pause_work,
                   "resume": self.resume_work, "reset": self.stop_timer,
                   "update": self._open_available_update,
                   "return": self.return_to_work, "snooze": self.snooze_break, "quit": self._confirm_tray_exit}
        action = actions.get(command)
        if action:
            action()

    def _publish_tray_snapshot(self) -> None:
        # Only Tk's thread computes runtime state. Native callbacks read strings.
        key = self._tray_state_key()
        if key[:-1] != getattr(self, "_tray_last_mode", None):
            self._tray_last_mode = key[:-1]
            self._tray_menu_epoch = getattr(self, "_tray_menu_epoch", 0) + 1
            key = self._tray_state_key()
        panel = ("Pokaż panel", "panel")
        reset = ("Zatrzymaj i wyzeruj licznik", "reset")
        if not self.is_running and not self.is_break:
            commands = (panel, ("Rozpocznij pracę", "start"))
        elif self.is_break:
            break_label = "Wróć do pracy" if getattr(self, "_quiet_system_break", False) else "Wróć do przerwy"
            commands = (panel, ("Odłóż przerwę", "snooze") if getattr(self, "_pass_through_break", False)
                        else (("Wróć do pracy", "return") if self._break_ready_to_return else (break_label, "break")), reset)
        elif self.timer_engine.state == TimerState.MANUAL_PAUSED:
            commands = (panel, ("Kontynuuj pracę", "resume"), reset)
        elif self.timer_engine.state in (TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED):
            commands = (panel, ("Zrób przerwę teraz", "break"), ("Wstrzymaj pracę", "pause"), reset)
        else:
            commands = (panel, ("Zrób przerwę teraz", "break"), ("Wstrzymaj pracę", "pause"), reset)
        status = self._tray_status_text()
        self._tray_snapshot = (status, status)
        if self._has_available_update():
            commands = (*commands, ("Dostępna aktualizacja · Otwórz", "update"))
        self._tray_menu_spec = (key, (*commands, ("Zamknij aplikację", "quit")))

    def _has_available_update(self) -> bool:
        if getattr(self, "_package_update_status", None) == "packaged":
            return bool(getattr(self, "_store_update_available", False))
        info = getattr(self, "pending_update", None)
        return bool(info and is_newer_version(info.version, self.brand.app_version))

    def _open_available_update(self) -> None:
        if getattr(self, "_package_update_status", None) == "packaged":
            self._open_store()
        else:
            self._open_pending_update()

    def _tray_status_text(self) -> str:
        if not self.is_break:
            remaining = format_clock(self.work_time_left)
            if not self.is_running:
                return "Licznik zatrzymany"
            if self.timer_engine.state == TimerState.MANUAL_PAUSED:
                return f"Praca wstrzymana: {remaining}"
            if self.timer_engine.state == TimerState.AFK_PAUSED:
                return f"Bezczynność — do przerwy: {remaining}"
            if self.timer_engine.state == TimerState.FULLSCREEN_PAUSED:
                reason = "Ochrona aplikacji" if getattr(self, "_listed_app_deferred", False) else "Prezentacja"
                return f"{reason} — do przerwy: {remaining}"
            return f"Do przerwy: {remaining}"
        return tray_status_text(
            self.is_running,
            self.is_break,
            self.work_time_left,
            self.break_time_left,
            self._break_ready_to_return,
        )

    def _tray_title_text(self) -> str:
        achievement = "osiągnięcie · " if getattr(self, "pending_milestone", None) is not None else ""
        return f"Przerywnik ({achievement}{self._tray_status_text()})"

    def _refresh_tray_menu(self) -> None:
        self._publish_tray_snapshot()
        if not self.tray_icon:
            return
        key = self._tray_menu_spec[0]
        try:
            # Countdown text is read from the latest snapshot. Only changed
            # actions require a new menu and stale-command guards.
            if key != self._last_tray_menu_key:
                self.tray_icon.menu = self._build_tray_menu()
                self._last_tray_menu_key = key
            self.tray_icon.update_menu()
        except Exception as exc:
            log_error("Nie udało się odświeżyć menu zasobnika", exc)

    def _notify_tray_unavailable(self) -> None:
        if hasattr(self, "status_lbl"):
            self._set_status_feedback(text="Zasobnik systemowy niedostępny. Zostawiam panel aplikacji na ekranie.")
        if not getattr(self, "_closing", False) and hasattr(self, "root"):
            try:
                self._show_panel_positioned()
                self.root.lift()
            except (tk.TclError, AttributeError):
                pass

    def _create_tray_image(self) -> Image.Image:
        return create_app_icon(64)

    def _set_tray_title(self, title: str) -> None:
        if self.tray_icon:
            if getattr(self.tray_icon, "title", None) != title:
                self.tray_icon.title = title
            self._refresh_tray_menu()

    def minimize_to_tray(self) -> None:
        if self.tray_icon is None or not self.tray_icon.visible:
            self._notify_tray_unavailable()
            return
        self.root.withdraw()

    def show_window(self) -> None:
        if self.root.state() != "normal":
            self._show_panel_positioned()
        self.root.lift()
        self.root.focus_force()
        self._refresh_stats_labels()
        self._refresh_next_result()

    def _confirm_tray_exit(self) -> None:
        if getattr(self, "_closing", False) or getattr(self, "_updating", False):
            return
        existing = getattr(self, "_tray_exit_dialog", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        previous_focus = self.root.focus_get()
        previous_grab = self.root.grab_current()
        dialog = ctk.CTkToplevel(self.root)
        self._tray_exit_dialog = dialog
        dialog.withdraw()
        dialog.attributes("-alpha", 0)
        apply_window_icon(dialog)
        dialog.title("Przerywnik")
        dialog.geometry("440x175")
        dialog.resizable(False, False)
        if self.root.state() == "normal":
            dialog.transient(self.root)
        dialog.attributes("-topmost", True)
        dialog._center_grab_requested = True

        def finish(confirmed=False):
            if not dialog.winfo_exists():
                return
            dialog.grab_release()
            dialog.destroy()
            self._tray_exit_dialog = None
            # Returning the prior grab also preserves an active break overlay.
            for widget, action in ((previous_grab, "grab_set"), (previous_focus, "focus_set")):
                try:
                    if widget is not None and widget.winfo_exists():
                        getattr(widget, action)()
                except tk.TclError:
                    pass
            if confirmed:
                self.quit_app()

        ctk.CTkLabel(dialog, text=self._text("tray_exit_question"),
                     font=("Segoe UI", 17, "bold"), wraplength=400).pack(padx=20, pady=(24, 20))
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=20)
        buttons.grid_columnconfigure((0, 1), weight=1)
        confirm = ctk.CTkButton(buttons, text=self._text("tray_exit_confirm"),
                                height=38, command=lambda: finish(True))
        confirm.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        cancel = ctk.CTkButton(buttons, text=self._text("tray_exit_cancel"),
                               height=38, command=finish)
        cancel.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        dialog.protocol("WM_DELETE_WINDOW", finish)
        dialog.bind("<Escape>", lambda _event: finish())
        enable_keyboard_navigation(dialog)
        self._center_owned_dialog(dialog, primary=True)
        dialog.lift()
        cancel._canvas.focus_force()
        # Windows can finish activating the native toplevel after mapping it.
        # Restore the safe default only when focus landed on that toplevel,
        # never over a button the user selected.
        def default_focus(event):
            if event.widget is dialog:
                def focus_cancel():
                    if dialog.winfo_exists() and dialog.focus_get() is dialog:
                        cancel._canvas.focus_set()
                dialog.after_idle(focus_cancel)
        dialog.bind("<FocusIn>", default_focus, add="+")
