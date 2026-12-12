from __future__ import annotations

import json
import tkinter as tk

import customtkinter as ctk

from .app_icon import apply_window_icon
from .presets import PRESETS, effective_behavior
from .ui_common import SETTINGS_WRAP
from .ui_palette import COLORS


class PrivacyView:
    def _build_privacy_settings(self, frame) -> None:
        for _step in self._privacy_settings_steps(frame):
            pass

    def _privacy_settings_steps(self, frame):
        yield
        self.telemetry_status_lbl = ctk.CTkLabel(frame, text="", wraplength=SETTINGS_WRAP, justify="left", anchor="w")
        yield
        self.telemetry_status_lbl.pack(fill="x", pady=(4, 8))
        yield
        ctk.CTkButton(frame, text="Usuń wcześniej wysłane dane", fg_color=COLORS["secondary"], command=self.delete_telemetry_data).pack(anchor="w", pady=4)
        yield
        self._refresh_telemetry_status()
        yield

    @staticmethod
    def _feedback_choices() -> dict[str, str]:
        return {"Rytm jest w sam raz": "rhythm_ok", "Przerwy są za często": "too_often",
                "Przerwy są za rzadko": "too_rare", "Ekran przerwy wymaga poprawy": "screen",
                "Mam problem techniczny": "technical"}

    def _telemetry_dimensions(self) -> dict:
        behavior = effective_behavior(self.config)
        switches = (behavior.get("auto_close_break_screen", False), behavior.get("afk_enabled", True),
                    behavior.get("presentation_mode_enabled", True), self.config.get("sound_enabled", False),
                    bool(self.config.get("notifications_seconds_before", [])), behavior.get("eye_care_enabled", False),
                    self.config.get("appearance", {}).get("show_timer", True))
        preset = self.config.get("presets", {}).get("active", "custom")
        return {"features": sum(1 << bit for bit, value in enumerate(switches) if value),
                "preset": PRESETS[preset].telemetry if preset in PRESETS else "custom"}

    def _telemetry_event(self, event: str, **details) -> bool:
        return False

    def change_telemetry_choice(self) -> bool:
        enabled = bool(self.telemetry_enabled_var.get())
        was_enabled = self.telemetry.enabled
        success = self.telemetry.set_enabled(enabled, explicit=enabled)
        self.telemetry_enabled_var.set(self.telemetry.enabled)
        if success and enabled and not was_enabled:
            self._telemetry_event("gui_opened", stage="gui")
        self._refresh_telemetry_status()
        if not success:
            if self.telemetry.summary()["status"] == "delete_unverified":
                message = "Nie możemy potwierdzić usunięcia danych starszej zgody. Analityka pozostaje wyłączona. Ponów usunięcie; jeśli komunikat wróci, skontaktuj się z pomocą eplecy.pl."
            else:
                message = "Nie udało się utrwalić wyboru. Sprawdź status poniżej i dostęp do folderu danych. Jeśli oczekuje usunięcie danych, poczekaj na jego potwierdzenie."
            self._messagebox("showwarning", "Wybór nie został zapisany", message, parent=self.root)
        return success

    def _refresh_telemetry_status(self) -> None:
        client = getattr(self, "telemetry", None)
        if client is None or not hasattr(self, "telemetry_status_lbl"):
            return
        summary = client.summary()
        if summary["status"] == "delete_unverified":
            text = "Wysyłka wyłączona. Nie możemy potwierdzić usunięcia danych starszej zgody. Ponów usunięcie; jeśli problem wróci, skontaktuj się z pomocą eplecy.pl."
        elif summary["deletion_pending"]:
            text = "Wysyłka wyłączona. Usunięcie oczekuje na potwierdzenie serwera; ponowimy je po uzyskaniu połączenia."
        elif summary["status"] in {"storage_error", "clock_error", "delete_required"}:
            text = {"storage_error": "Problem z zapisem wyboru lub podsumowania. Sprawdź dostęp do folderu danych.",
                    "clock_error": "Podsumowania czekają na poprawną datę systemową.",
                    "delete_required": "Przed ponownym włączeniem usuń dane poprzednich zgód."}[summary["status"]]
        elif summary["enabled"]:
            text = "Diagnostyka jest nieaktywna. Zapisany wcześniej wybór pozostaje na tym urządzeniu."
        else:
            text = "Statystyki zostają na tym komputerze. Przerywnik nie wysyła podsumowań użycia."
        if summary["lost_days"]:
            text += " Niektóre starsze dni nie zostały dostarczone; nie są liczone jako zerowe użycie."
        if getattr(self, "_telemetry_status_text", None) != text:
            self.telemetry_status_lbl.configure(text=text)
            self._telemetry_status_text = text
        feedback_button = getattr(self, "telemetry_feedback_btn", None)
        try:
            if feedback_button is not None and feedback_button.winfo_exists():
                feedback_button.configure(state="normal" if summary["enabled"] else "disabled")
        except tk.TclError:
            pass

    def show_telemetry_preview(self) -> None:
        dialog = ctk.CTkToplevel(self.root)
        dialog.withdraw()
        dialog.attributes("-alpha", 0)
        apply_window_icon(dialog)
        dialog.title("Co wysyła Przerywnik")
        dialog.geometry("620x500")
        ctk.CTkLabel(dialog, text="Zebrane lokalnie podsumowania. Wysyłka dodaje losowy identyfikator zgody, tydzień i numer korekty. Nie pokazujemy tu klucza dostępu.", wraplength=560, justify="left").pack(padx=20, pady=16)
        body = ctk.CTkTextbox(dialog, wrap="word")
        body.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        body.insert("1.0", json.dumps(self.telemetry.preview(), ensure_ascii=False, indent=2))
        body.configure(state="disabled")
        ctk.CTkButton(dialog, text="Zamknij", command=dialog.destroy).pack(pady=(0, 16))
        self._center_owned_dialog(dialog)

    def delete_telemetry_data(self) -> None:
        if not self._messagebox("askyesno", "Usunąć wysłane dane?", "Wyłączymy analitykę i poprosimy serwer o usunięcie danych powiązanych z zapisanymi tutaj zgodami. Lokalne statystyki przerw pozostaną. Bez połączenia żądanie poczeka na wysłanie. Zestawień zbiorczych, których nie można już powiązać z tą zgodą, nie da się odtworzyć ani wyodrębnić.", parent=self.root, default="no"):
            return
        success = self.telemetry.delete()
        self.telemetry_enabled_var.set(self.telemetry.enabled)
        self._refresh_telemetry_status()
        if not success:
            self._messagebox("showwarning", "Nie udało się zapisać żądania", "Sprawdź dostęp do folderu danych i ponów usunięcie. Nie potwierdzamy jeszcze usunięcia na serwerze.", parent=self.root)

    def send_product_feedback(self) -> None:
        choice = self._feedback_choices().get(self.feedback_choice_var.get())
        if choice and self._telemetry_event("feedback_response", feedback=choice):
            self._messagebox("showinfo", "Dziękujemy za opinię", "Odpowiedź została dodana do małego podsumowania. Zostanie wysłana razem z nim.", parent=self.root)
