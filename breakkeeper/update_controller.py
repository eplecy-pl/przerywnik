from __future__ import annotations

import json
import os
import sys
import threading

import customtkinter as ctk

from .app_paths import LOG_FILE, USER_DATA_DIR
from .endpoints import endpoint_candidates
from .logging_utils import log_error
from .ui_common import should_check_updates_automatically
from .ui_palette import COLORS
from .update_checker import (
    UpdateCheckResult,
    UpdateInfo,
    is_newer_version,
    valid_version,
)


class UpdateController:
    def _check_updates_with_fallback(self) -> UpdateCheckResult:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return UpdateCheckResult(False, error="Aktualizacje w aplikacji są niedostępne dla tej instalacji.")
        allowed_domains = self.config["content"]["allowed_domains"]
        last_result = UpdateCheckResult(False, error="Brak poprawnego manifestu aktualizacji.")
        first_valid_result: UpdateCheckResult | None = None
        for url in endpoint_candidates(
            self.config, "update_manifest_url", allowed_domains, self.brand.app_version
        ):
            result = self.update_checker.check_endpoint(url)
            last_result = result
            if result.info is not None:
                if getattr(sys, "frozen", False):
                    try:
                        from .release_signatures import load_release_keys
                        from .release_state import verify_available_offer
                        if load_release_keys():
                            verify_available_offer(USER_DATA_DIR, result.info, self.brand.app_version,
                                                   self.update_checker.current_channel)
                    except Exception as exc:
                        log_error("Nie potwierdzono podpisu oferty aktualizacji", exc)
                        last_result = UpdateCheckResult(False, error="Nie można potwierdzić podpisu aktualizacji. Spróbuj ponownie później.")
                        continue
                return result
            if result.endpoint_valid and first_valid_result is None:
                first_valid_result = result
        return first_valid_result or last_result

    def _check_store(self):
        if self._closing:
            return
        if not should_check_updates_automatically(self.config):
            self.root.after(3600000, self._check_store)
            return
        from .store_updates import check_store_update

        def result(available):
            if self._closing:
                return
            self.root.after(3600000 if available is None else 86400000, self._check_store)
            if not should_check_updates_automatically(self.config):
                return
            if available is not None:
                self._store_update_available = available
                self._refresh_update_controls()
                self._refresh_tray_menu()
            self._store_status = {True: "Jest nowa wersja.", False: "Masz aktualną wersję.",
                                  None: "Nie udało się sprawdzić aktualizacji."}[available]
            if hasattr(self, "store_status_lbl"):
                self.store_status_lbl.configure(text=self._store_status)
            if available:
                self._offer_update_bubble()
            elif available is False:
                self._bubble_pending_update = False
        check_store_update(self.root, result)

    def _open_store(self):
        from .store_updates import open_store
        if not open_store():
            self._messagebox("showerror", "Microsoft Store", "Otwórz Microsoft Store i wyszukaj Przerywnik.")

    def _start_update_loop(self) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return

        def worker() -> None:
            while not self._closing:
                if should_check_updates_automatically(self.config) and self.update_schedule.due():
                    generation = self._automatic_update_generation
                    try:
                        self.root.after(0, self._begin_update_check, generation)
                    except Exception:
                        return
                if self._wait_for_service_refresh("update_check_hours", 24,
                                                  seconds=min(3600, max(30, self.update_schedule.remaining_seconds()))):
                    return

        threading.Thread(target=worker, daemon=True).start()

    def _remember_available_release(self, release: UpdateInfo | None, generation: int | None = None) -> None:
        if generation is not None and (generation != self._automatic_update_generation or not should_check_updates_automatically(self.config)):
            return
        self._available_release = release if isinstance(release, UpdateInfo) else None
        if not hasattr(self, "portable_download_btn"):
            return
        portable = self._available_release.portable if self._available_release is not None else None
        self.portable_download_btn.configure(text="Pobierz portable ZIP" if portable else "Sprawdź portable ZIP")
        self.portable_status_lbl.configure(text=(
            f"Dostępna wersja {portable.version}, {portable.size_bytes / 1048576:.1f} MB. Rozpakuj cały folder i uruchom Przerywnik.exe. Dane portable pozostaną w tym folderze."
            if portable else "Dla tego wydania nie ma teraz potwierdzonego pliku ZIP. Pełny instalator pozostaje osobnym wariantem."
        ))

    def open_portable_download(self) -> None:
        release = getattr(self, "_available_release", None)
        if isinstance(release, UpdateInfo) and release.portable is not None:
            self._open_link_safe(release.portable.download_url)
        else:
            self.check_updates_now()

    def _refresh_update_result(self) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return
        if not hasattr(self, "update_result_lbl"):
            return
        from .update_transaction import read_record
        text = "Nie ma zapisanego wyniku aktualizacji wykonanej w aplikacji."
        try:
            result = read_record(USER_DATA_DIR / "updates" / "last-result.json")
            if (type(result.get("schema")) is int and result["schema"] == 1
                    and isinstance(result.get("version"), str) and valid_version(result["version"])
                    and result.get("status") in {"updated", "recovered"}):
                text = ("Przywrócono poprzednią wersję " if result["status"] == "recovered" else "Potwierdzono aktualizację do wersji ") + result["version"] + "."
        except (OSError, ValueError, RuntimeError):
            pass
        self.update_result_lbl.configure(text=text)

    def open_local_log(self) -> None:
        try:
            from .app_paths import _reject_reparse_path
            _reject_reparse_path(LOG_FILE)
            if not LOG_FILE.is_file():
                self._settings_feedback("Nie ma jeszcze lokalnego dziennika błędów.")
            elif sys.platform == "win32":
                os.startfile(LOG_FILE)
            else:
                self._settings_feedback(f"Lokalny dziennik: {LOG_FILE}")
        except (OSError, ValueError):
            self._settings_feedback("Nie udało się otworzyć dziennika. Spróbuj ponownie.")

    def check_updates_now(self) -> None:
        self._begin_update_check()

    def _fit_update_action_buttons(self, event) -> None:
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        width = max(1, (int(event.width / scale) - 8) // 2)
        for button in (self.check_update_btn, self.install_update_btn):
            if button.cget("width") != width:
                button.configure(width=width)

    def _begin_update_check(self, automatic_generation: int | None = None) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return
        # Both entry points run on Tk: one check/offer owner, no stale competing
        # worker result, and no update feedback in the greeting/timer area.
        if self._closing or getattr(self, "_update_check_busy", False):
            return
        if automatic_generation is not None and (
            automatic_generation != self._automatic_update_generation
            or not should_check_updates_automatically(self.config)
        ):
            return
        self._update_check_busy = True
        self._refresh_update_controls()

        def worker() -> None:
            try:
                result = self._check_updates_with_fallback()
            except Exception as exc:
                log_error("Nie udało się sprawdzić aktualizacji", exc)
                result = UpdateCheckResult(False, error="Nie udało się teraz sprawdzić aktualizacji.")
            try:
                self.update_schedule.mark_checked(result.endpoint_valid, interval_hours=int(self.config.get("update_check_hours", 24)))
            except OSError:
                pass
            if self._closing:
                return
            self.root.after(0, self._finish_update_check, result, automatic_generation)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_update_check(self, result: UpdateCheckResult, automatic_generation: int | None) -> None:
        self._update_check_busy = False
        if self._closing:
            return
        if automatic_generation is not None and (
            automatic_generation != self._automatic_update_generation
            or not should_check_updates_automatically(self.config)
        ):
            self._refresh_update_controls()
            return
        if result.endpoint_valid:
            self._remember_available_release(result.available_release)
        # A failed/new no-offer result cannot keep an outdated actionable offer.
        self.pending_update = None
        self._deferred_urgent_update = None
        if result.endpoint_valid and isinstance(result.info, UpdateInfo) and is_newer_version(result.info.version, self.brand.app_version):
            self._update_check_message = ""
            self._show_update_available(result.info)
        else:
            self._update_check_message = (
                f"Zainstalowana wersja: {self.brand.app_version}. Nie znaleziono nowszej."
                if result.endpoint_valid else "Nie udało się teraz sprawdzić aktualizacji. Spróbuj ponownie."
            )
            self._refresh_update_controls()
            if getattr(self, "tray_icon", None):
                self._refresh_tray_menu()

    def _refresh_update_controls(self) -> None:
        info = getattr(self, "pending_update", None)
        available = isinstance(info, UpdateInfo) and is_newer_version(info.version, self.brand.app_version)
        busy = getattr(self, "_update_check_busy", False)
        if hasattr(self, "check_update_btn"):
            self.check_update_btn.configure(text="Sprawdzam…" if busy else "Sprawdź aktualizację\nteraz",
                                            state="disabled" if busy else "normal")
        if hasattr(self, "install_update_btn"):
            self.install_update_btn.configure(state="normal" if available and not busy else "disabled")
        if hasattr(self, "update_settings_status_lbl"):
            self.update_settings_status_lbl.configure(text=(
                f"Dostępna wersja {info.version}." if available else
                getattr(self, "_update_check_message", "") or f"Zainstalowana wersja: {self.brand.app_version}."
            ))
        if hasattr(self, "update_lbl"):
            if available:
                self.update_lbl.configure(text=f"Dostępna aktualizacja {info.version}. Kliknij, żeby zobaczyć szczegóły.",
                                          text_color=COLORS["accent_text"], cursor="hand2")
                self.update_lbl.pack(fill="x", padx=12, pady=(6, 4))
                self.update_lbl.bind("<Button-1>", lambda _e: self._open_pending_update())
                self.update_footer.grid(row=1, column=0, sticky="ew")
            else:
                self.update_lbl.configure(text="", cursor="")
                self.update_lbl.pack_forget()
                self.update_footer.grid_forget()
        if hasattr(self, "_header_link"):
            store_available = (getattr(self, "_package_update_status", None) == "packaged"
                               and getattr(self, "_store_update_available", False))
            available = store_available or bool(
                isinstance(info, UpdateInfo) and is_newer_version(info.version, self.brand.app_version)
            )
            label = f"v{self.brand.app_version}  •" if available else f"v{self.brand.app_version}"
            if self._header_link.cget("text") != label:
                self._header_link.configure(text=label, cursor="hand2")
                command = self._open_available_update if available else lambda: self._open_tracked_link(
                    self.brand.project_url, "header_version")
                self._header_link.bind("<Button-1>", lambda _event: command())

    def _open_pending_update(self) -> None:
        info = getattr(self, "pending_update", None)
        if (isinstance(info, UpdateInfo) and is_newer_version(info.version, self.brand.app_version)
                and not getattr(self, "_update_check_busy", False)):
            self._open_update_dialog(info)

    def _download_pending_update(self) -> None:
        """A deliberate click starts a verified download, never an unattended restart."""
        previous = getattr(self, "_update_dialog", None)
        self._open_pending_update()
        dialog = getattr(self, "_update_dialog", None)
        if dialog is not None and dialog is not previous and dialog.action.cget("state") == "normal":
            dialog.action.invoke()

    def _open_update_settings(self) -> None:
        if hasattr(self, "open_settings_section"):
            self.open_settings_section("Aktualizacje")
            return
        if hasattr(self, "tabview"):
            self._tab_button_intent(self.tabview, "Ustawienia")
            if hasattr(self, "settings_tabs"):
                self._tab_button_intent(self.settings_tabs, "Zaawansowane")

    def _show_automatic_update_available(self, info: UpdateInfo, generation: int) -> None:
        if (
            self._closing
            or not should_check_updates_automatically(self.config)
            or generation != self._automatic_update_generation
        ):
            return
        self._show_update_available(info)

    def _show_update_available(self, info: UpdateInfo) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return
        if not isinstance(info, UpdateInfo) or not is_newer_version(info.version, self.brand.app_version):
            return
        self.pending_update = info
        self._update_check_message = ""
        self._refresh_update_controls()
        if getattr(self, "tray_icon", None):
            self._refresh_tray_menu()
        if info.required or info.severity == "critical":
            if self._notice_blocked() or self.root.grab_current():
                self._deferred_urgent_update = info
            else:
                self._open_update_dialog(info)
        else:
            self._offer_update_bubble()

    def _open_update_dialog(self, info: UpdateInfo) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return
        self._deferred_urgent_update = None
        from .update_dialog import UpdateDialog

        previous = getattr(self, "_update_dialog", None)
        if previous is not None and previous.exists():
            previous.show()
            return
        if self.root.state() != "normal":
            self.show_window()
        self._update_dialog = UpdateDialog(self, info)
        return

    # ---------- Break screen ----------
