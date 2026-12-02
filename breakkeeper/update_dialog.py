"""Tk update flow; download and trust checks stay outside the event loop."""
from __future__ import annotations

import hashlib
import queue
import sys
import threading
import time
import tkinter as tk

import customtkinter as ctk

from .app_paths import INSTALL_DIR, USER_DATA_DIR
from .app_icon import apply_window_icon
from .release_signatures import ReleaseSignatureError, load_release_keys
from .release_state import ensure_current_release, verify_available_offer
from .update_checker import UpdateInfo
from .update_installer import UpdateCancelled, UpdateInstaller
from .update_security import check_setup, descriptor_from_offer, load_publishers, validate_descriptor
from .update_transaction import launch_helper, prepare_request, read_record, record_bytes, write_record
from .ui_palette import enable_keyboard_navigation
from . import window_placement as placement


def info_from_descriptor(value: dict) -> UpdateInfo:
    return UpdateInfo(value["version"], value["channel"], "optional", "", "", value["download_url"],
                      value["sha256"], "0.0.0", package_type="installer", release_pack_id=value["release_pack_id"],
                      platform=value["platform"], size_bytes=value["size_bytes"])


class UpdateDialog:
    def __init__(self, app, info: UpdateInfo):
        self.app, self.info = app, info
        self.cancel = threading.Event()
        self.messages = queue.Queue()
        self.busy = False
        self.handoff = False
        self.files = None
        self.release_proofs = None
        self.request_root = None
        self.previous_timer = None
        self.window = ctk.CTkToplevel(app.root)
        self._previous_focus = app.root.focus_get()
        self._previous_grab = app.root.grab_current()
        self.window.transient(app.root)
        self.window.withdraw()
        self.window.attributes("-alpha", 0)
        apply_window_icon(self.window)
        self.window.title("Aktualizacja Przerywnika")
        # Keep short announcements compact; the textbox scrolls long notes.
        note_lines = sum(max(1, (len(line) + 64) // 65) for line in
                         (info.release_notes or "Poprawki działania aplikacji.").splitlines())
        notes_height = min(220, max(60, note_lines * 21))
        self.window.geometry(f"560x{notes_height + 210}")
        self.window.minsize(500, 270)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.grid_columnconfigure(0, weight=1)
        self.window.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(self.window, text=f"Dostępna wersja {info.version}", font=("Segoe UI", 20, "bold")).grid(row=0, column=0, padx=20, pady=(20, 10))
        notes = ctk.CTkTextbox(self.window, height=notes_height, wrap="word", fg_color="transparent")
        self.notes = notes
        notes.insert("1.0", info.release_notes or "Poprawki działania aplikacji.")
        notes.configure(state="disabled")
        notes.grid(row=1, column=0, sticky="nsew", padx=20, pady=8)
        self.status = ctk.CTkLabel(self.window, text="", wraplength=440, justify="left")
        self.status.grid(row=2, column=0, padx=20, pady=12, sticky="ew")
        self.status.grid_remove()
        self.progress = ctk.CTkProgressBar(self.window)
        self.progress.set(0)
        self.progress.grid(row=3, column=0, sticky="ew", padx=24, pady=8)
        self.progress.grid_remove()
        actions = ctk.CTkFrame(self.window, fg_color="transparent")
        actions.grid(row=4, column=0, padx=20, pady=(0, 12), sticky="ew")
        actions.grid_columnconfigure((0, 1), weight=1)
        self.action = ctk.CTkButton(actions, text="Aktualizuj teraz", height=48, command=self.download)
        self.action.grid(row=0, column=0, pady=6)
        self.cancel_button = ctk.CTkButton(actions, text="Później", height=48, fg_color="#333333", command=self.close)
        self.cancel_button.grid(row=0, column=1, pady=6)
        self.publishers = load_publishers()
        try:
            self.release_signed = bool(load_release_keys())
        except ReleaseSignatureError:
            self.release_signed = False
        if (not self.publishers and not self.release_signed) or not getattr(sys, "frozen", False) or not info.size_bytes:
            self.action.configure(state="disabled")
            self.status.configure(text="Ta paczka nie ma jeszcze pełnej obsługi podpisanej instalacji w aplikacji. Możesz otworzyć pełny instalator z eplecy.pl i uruchomić go ręcznie.")
            self.status.grid()
            ctk.CTkButton(actions, text="Otwórz pobieranie na eplecy.pl", command=lambda: app._open_link_safe(info.download_url)).grid(row=1, column=0, columnspan=2, pady=6)
            self.window.geometry(f"560x{notes_height + 320}")
        self.window.bind("<Escape>", lambda event: self.close())
        enable_keyboard_navigation(self.window)
        self._poll_after_id = self.window.after(100, self.poll)
        if hasattr(app, "_center_owned_dialog"):
            app._center_owned_dialog(self.window)
        else:
            self.window.deiconify()
            self.window.attributes("-alpha", 1)
        monitors = placement.get_work_areas()
        parent = placement.capture_placement(app.root.winfo_id(), monitors)
        own = placement.capture_placement(self.window.winfo_id(), monitors)
        if parent is not None and own is not None:
            monitor = placement.choose_work_area(parent.rect, monitors)
            if monitor is not None:
                centered = placement.center_rect(own.rect.width, own.rect.height, parent.rect)
                placement.apply_placement(self.window.winfo_id(), placement.clamp_rect(centered, monitor.work))
        self.show()

    def exists(self) -> bool:
        try:
            return bool(self.window.winfo_exists())
        except tk.TclError:
            return False

    def show(self) -> None:
        self.window.deiconify()
        self.window.lift()
        self.window.grab_set()
        self.cancel_button.focus_set()

    def close(self) -> None:
        if self.handoff:
            return
        self.cancel.set()
        if not self.busy:
            self._destroy_window()
        else:
            self.status.configure(text="Anuluję pobieranie. Działająca aplikacja pozostaje bez zmian.")

    def _destroy_window(self) -> None:
        callback = getattr(self, "_poll_after_id", None)
        self._poll_after_id = None
        if callback is not None:
            try:
                self.window.after_cancel(callback)
            except tk.TclError:
                pass
        try:
            if self.window.grab_current() == self.window:
                self.window.grab_release()
            self.window.destroy()
            previous_grab = getattr(self, "_previous_grab", None)
            if previous_grab is not None and previous_grab.winfo_exists():
                previous_grab.grab_set()
                previous_grab.lift()
            previous_focus = getattr(self, "_previous_focus", None)
            if previous_focus is not None and previous_focus.winfo_exists():
                previous_focus.focus_force()
            elif not self.app._closing:
                self.app.root.focus_set()
        except tk.TclError:
            pass

    def download(self) -> None:
        if self.busy:
            return
        self.busy = True
        self.cancel.clear()
        self.status.grid()
        self.progress.grid()
        self.action.configure(state="disabled")
        self.cancel_button.configure(text="Anuluj pobieranie")
        self.app._telemetry_event("update_attempt", stage="download")
        def worker():
            stage = "download"
            try:
                descriptor = descriptor_from_offer(self.info, self.app.brand.app_version,
                                                   self.app.update_checker.current_channel)
                if self.release_signed:
                    self.messages.put(("status", "Przygotowuję aktualizację."))
                    next_proof = verify_available_offer(USER_DATA_DIR, self.info, self.app.brand.app_version,
                                                       self.app.update_checker.current_channel)
                    current, current_proof, recovery = ensure_current_release(
                        INSTALL_DIR / "Przerywnik.exe", USER_DATA_DIR, self.cancel)
                    self.release_proofs = {"current": current_proof, "next": next_proof}
                else:
                    current = validate_descriptor(read_record(INSTALL_DIR / "recovery.json"))
                if current["version"] != self.app.brand.app_version:
                    raise ValueError("Nieprawidłowa kopia naprawcza.")
                installer = UpdateInstaller(["eplecy.pl", "www.eplecy.pl"])
                candidate = installer.download(self.info, cancel=self.cancel,
                    progress=lambda done, total: self.messages.put(("progress", (done, total))))
                stage = "signature"
                if self.release_proofs is not None:
                    check_setup(candidate, descriptor, self.publishers, release_proof=self.release_proofs["next"])
                else:
                    check_setup(candidate, descriptor, self.publishers)
                    recovery = USER_DATA_DIR / "updates" / "recovery" / current["version"] / "Setup.exe"
                    if not recovery.exists():
                        stage = "download"
                        self.messages.put(("status", "Przygotowuję aktualizację."))
                        recovery = installer.download(info_from_descriptor(current), cancel=self.cancel)
                stage = "signature"
                if self.release_proofs is not None:
                    check_setup(recovery, current, self.publishers, release_proof=self.release_proofs["current"])
                else:
                    check_setup(recovery, current, self.publishers)
                if self.cancel.is_set():
                    raise UpdateCancelled()
                self.messages.put(("downloaded", (candidate, recovery)))
            except Exception as exc:
                self.messages.put(("error", "cancelled" if isinstance(exc, UpdateCancelled) else stage))
        threading.Thread(target=worker, daemon=True).start()

    def install(self) -> None:
        if self.handoff or not self.files:
            return
        if self.app.is_break:
            self.status.configure(text="Zakończ i potwierdź powrót z przerwy, a potem kliknij ponownie. Podgląd także musi być zamknięty.")
            return
        if not self.app._resolve_settings_before_exit():
            return
        if not self.app.stats.save(force=True):
            self.status.configure(text="Nie udało się zapisać bieżących statystyk. Najpierw napraw zapis; aplikacja pozostaje uruchomiona.")
            return
        self.previous_timer = self.app.timer_engine.snapshot()
        resume = self.previous_timer.update_resume()
        self.app.timer_engine.stop()
        self.app.is_running = False
        self.app._updating = True
        self.handoff = self.busy = True
        self.action.configure(state="disabled")
        self.cancel_button.configure(state="disabled")
        def worker():
            try:
                proof_options = {"release_proofs": self.release_proofs} if self.release_proofs is not None else {}
                root = prepare_request(self.info, *self.files, target=INSTALL_DIR, profile=USER_DATA_DIR,
                                       resume=resume, publishers=self.publishers, **proof_options)
                digest = hashlib.sha256(record_bytes(read_record(root / "request.json"))).hexdigest()
                process = launch_helper(root)
                self.messages.put(("helper", (root, process, digest)))
            except Exception:
                self.messages.put(("error", "handoff"))
        threading.Thread(target=worker, daemon=True).start()

    def _restore(self) -> None:
        if self.previous_timer is not None:
            self.app.timer_engine.restore(self.previous_timer)
            self.app.is_running = self.previous_timer.state.value != "stopped"
            self.app.work_time_left = self.app.timer_engine.remaining_seconds()
            self.app._session_started_monotonic = self.app.timer_engine.clock()
            self.app._afk_start_time = self.app.timer_engine.clock()
            self.app._sync_status_buttons()
            self.app._update_time_displays()
            self.previous_timer = None
        self.app._updating = False
        self.handoff = self.busy = False
        self.action.configure(state="normal")
        self.cancel_button.configure(state="normal", text="Zamknij")

    def poll(self) -> None:
        self._poll_after_id = None
        if not self.exists() or self.app._closing:
            return
        while not self.messages.empty():
            kind, value = self.messages.get_nowait()
            if kind == "progress":
                done, total = value
                self.progress.set(done / total if total else 0)
                self.status.configure(text=f"Pobrano {done / 1048576:.1f} z {total / 1048576:.1f} MB.")
            elif kind == "status":
                self.status.configure(text=value)
            elif kind == "downloaded":
                if self.cancel.is_set():
                    self._destroy_window()
                    return
                self.files = value
                self.busy = False
                self.app._telemetry_event("update_downloaded", stage="signature")
                self.status.configure(text="Uruchom ponownie, żeby dokończyć aktualizację.")
                self.action.configure(text="Uruchom ponownie", state="normal", command=self.install)
                self.cancel_button.configure(text="Później")
            elif kind == "helper":
                self.request_root, self.helper_process, self.request_digest = value
                self.helper_deadline = time.monotonic() + 60
            elif kind == "error":
                self._restore()
                if value == "cancelled":
                    self._destroy_window()
                    return
                self.app._telemetry_event("update_rejected", stage="setup" if value == "handoff" else value,
                                          error="setup" if value == "handoff" else "signature" if value == "signature" else "network")
                self.status.configure(text="Nie można bezpiecznie przygotować aktualizacji. Aplikacja pozostała bez zmian. Sprawdź połączenie, wolne miejsce i dostępność podpisanego instalatora oraz kopii naprawczej.")
        if self.request_root is not None:
            try:
                ready = read_record(self.request_root / "ready.json")
                valid = ready == {"nonce": self.request_root.name, "request_sha256": self.request_digest}
            except (OSError, ValueError):
                valid = False
            if valid and self.helper_process.poll() is None:
                self.app.quit_app(for_update=True)
                if self.app._closing:
                    return
                write_record(self.request_root / "cancel.json", {"nonce": self.request_root.name})
                self._restore()
                self.request_root = None
            elif time.monotonic() >= self.helper_deadline or self.helper_process.poll() is not None:
                write_record(self.request_root / "cancel.json", {"nonce": self.request_root.name})
                self.request_root = None
                self._restore()
                self.status.configure(text="Pomocnik nie potwierdził gotowości. Aktualizacja nie została rozpoczęta; aplikacja nadal działa.")
        self._poll_after_id = self.window.after(100, self.poll)
