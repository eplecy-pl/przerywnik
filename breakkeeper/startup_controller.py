from __future__ import annotations

import os
import sys
import tkinter as tk
from pathlib import Path

import customtkinter as ctk

from .app_icon import apply_window_icon
from .app_paths import is_portable_mode
from .logging_utils import log_error
from .ui_palette import COLORS
from .wizard import FirstRunWizard


class StartupController:
    def _refresh_autorun_status(self) -> None:
        if not hasattr(self, "autorun_status_lbl"):
            return
        if getattr(self, "_read_only_profile", False) is True:
            self.autorun_status_lbl.configure(text="Autostart sprawdzę po zakończeniu aktualizacji.")
            self.autorun_enable_btn.configure(state="disabled")
            self.autorun_disable_btn.configure(state="disabled")
            return
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            self.autorun_status_lbl.configure(text="Autostart tej wersji ustawisz w Ustawieniach Windows.")
            self.autorun_enable_btn.configure(text="Otwórz autostart Windows", state="normal", width=220)
            self.autorun_disable_btn.grid_remove()
            return
        self.autorun_status_lbl.configure(text=self.autorun_manager.status_text())
        if not self.autorun_manager.is_supported():
            self.autorun_enable_btn.configure(state="disabled", text="Niedostępne")
            self.autorun_disable_btn.configure(state="disabled")
            return
        if self.autorun_manager.is_current():
            self.autorun_enable_btn.configure(text="Napraw autostart", state="normal")
            self.autorun_disable_btn.configure(state="normal")
        elif self.autorun_manager.is_enabled():
            self.autorun_enable_btn.configure(text="Napraw autostart", state="normal")
            self.autorun_disable_btn.configure(state="normal")
        else:
            self.autorun_enable_btn.configure(text="Dodaj do autostartu", state="normal")
            self.autorun_disable_btn.configure(state="disabled")

    def enable_autorun(self) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            try:
                os.startfile("ms-settings:startupapps")
            except OSError:
                self._set_status_feedback(text="Otwórz Ustawienia Windows → Aplikacje → Autostart.")
            return
        from breakkeeper.autorun import (
            EXISTING_INSTALLATION_MESSAGE,
            copy_executable_for_autorun,
            is_stable_path,
        )
        
        current_exe = Path(sys.executable)
        is_frozen = getattr(sys, "frozen", False)
        
        def do_enable(exe_path=None):
            result = self.autorun_manager.enable(executable=exe_path)
            self._refresh_autorun_status()
            self._set_status_feedback(text=result.message)
            if "autorun" not in self.config:
                self.config["autorun"] = {}
            self.config["autorun"]["enabled"] = bool(result.success)
            self.config_manager.save(self.config)
            
        # Check if stabilization is needed
        if is_frozen and is_portable_mode(current_exe.parent):
            do_enable(current_exe)
        elif is_frozen and not is_stable_path(current_exe):
            dest_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Przerywnik"
            dest_exe = dest_dir / "Przerywnik.exe"
            
            # Propose stabilization
            dialog = ctk.CTkToplevel(self.root)
            dialog.withdraw()
            dialog.attributes("-alpha", 0)
            apply_window_icon(dialog)
            dialog.title("Autostart - stabilna lokalizacja")
            dialog.geometry("480x280")
            dialog.attributes("-topmost", True)
            dialog.resizable(False, False)
            dialog._center_grab_requested = True
            
            ctk.CTkLabel(dialog, text="Zapisz w stałym miejscu", font=("Segoe UI", 18, "bold")).pack(pady=(20, 8))
            msg = (
                "Uruchamiasz aplikację z pobranych lub folderu tymczasowego. "
                "Aby autostart Windows działał niezawodnie po restarcie komputera, "
                "skopiujemy Przerywnika do stałej lokalizacji:\n\n"
                f"{dest_exe}\n\n"
                "Czy chcesz zapisać Przerywnika w tym miejscu i włączyć autostart?"
            )
            ctk.CTkLabel(dialog, text=msg, font=("Segoe UI", 11), text_color=COLORS["muted"], wraplength=420, justify="left").pack(pady=(0, 16))
            
            buttons = ctk.CTkFrame(dialog, fg_color="transparent")
            buttons.pack()
            
            def copy_and_enable():
                try:
                    copy_executable_for_autorun(current_exe, dest_exe)
                    dialog.destroy()
                    do_enable(dest_exe)
                except FileExistsError:
                    self._messagebox("showwarning", "Autostart", EXISTING_INSTALLATION_MESSAGE)
                    self._set_status_feedback(text=EXISTING_INSTALLATION_MESSAGE)
                    dialog.destroy()
                except Exception as exc:
                    log_error("Nie udało się skopiować aplikacji do stabilnej lokalizacji", exc)
                    self._messagebox("showerror",
                        "Nie udało się włączyć autostartu",
                        "Aplikacja nie mogła zapisać kopii w stałym miejscu. Uruchom ją ponownie i spróbuj jeszcze raz.",
                    )
                    dialog.destroy()
                    
            ctk.CTkButton(buttons, text="Tak, zapisz i dodaj", height=38, width=160, command=copy_and_enable).pack(side="left", padx=8)
            ctk.CTkButton(buttons, text="Anuluj", height=38, width=120, fg_color=COLORS["secondary"], command=dialog.destroy).pack(side="left", padx=8)
            self._center_owned_dialog(dialog)
        else:
            # Already stable or not frozen
            do_enable()

    def disable_autorun(self) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            self.enable_autorun()
            return
        result = self.autorun_manager.disable()
        self._refresh_autorun_status()
        self._set_status_feedback(text=result.message)
        if "autorun" not in self.config:
            self.config["autorun"] = {}
        self.config["autorun"]["enabled"] = False
        self.config_manager.save(self.config)
    def _maybe_ask_autorun_first_run(self) -> None:
        if bool(self.config.get("onboarding", {}).get("completed", False)):
            return
        if self.first_run_wizard is not None:
            try:
                if self.first_run_wizard.winfo_exists():
                    return
            except tk.TclError:
                pass
        self.root.withdraw()
        self.first_run_wizard = FirstRunWizard(self)
