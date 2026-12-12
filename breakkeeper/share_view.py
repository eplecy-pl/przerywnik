from __future__ import annotations

import datetime as dt
import io
import os
import queue
import shutil
import sys
import threading
import tkinter as tk
import uuid
import webbrowser
from copy import deepcopy
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from .app_paths import SHARE_DIR
from .brand_profile import BrandProfile
from .external_launch import external_launch_environment
from .logging_utils import log_error
from .milestones import next_unseen_milestone
from .share_card import (
    build_share_text,
    export_share_card,
    next_share_template,
    render_share_card,
)
from .social_share import platform_icon, share_url
from .ui_palette import COLORS, defer_owned_scrollbar_flush, navigation_focus_allowed
from .win_utils import copy_image_to_clipboard


class ShareView:
    def _stats_share_steps(self):

        social_grid = ctk.CTkFrame(self.share_actions, fg_color="transparent")
        social_grid.pack(fill="x")
        social_grid.grid_columnconfigure((0, 1), weight=1, uniform="social")
        self._social_icon_images = {}
        for idx, platform in enumerate(("Facebook", "Instagram", "X", "LinkedIn")):
            icon = platform_icon(platform)
            self._social_icon_images[platform] = ctk.CTkImage(light_image=icon, dark_image=icon, size=(30, 30))
            button = ctk.CTkButton(social_grid, text=platform, height=42, width=100, image=self._social_icon_images[platform], compound="left",
                fg_color=COLORS["secondary"], command=lambda name=platform: self._share_to_platform(name))
            button.grid(row=idx // 2, column=idx % 2, sticky="ew", padx=4, pady=2)
            self._add_tooltip(button, "Otwiera serwis w przeglądarce. Publikację potwierdzasz samodzielnie.")
        yield
        self.share_status_lbl = ctk.CTkLabel(self.share_actions, text="", font=("Segoe UI", 12), text_color=COLORS["muted"], wraplength=560)
        self.share_status_lbl.pack(fill="x", padx=4)
        self.share_textbox = ctk.CTkTextbox(self.share_actions, height=120, width=560, wrap="word")
        defer_owned_scrollbar_flush(self.share_textbox)
        self.share_textbox._textbox.configure(takefocus=lambda *_args: navigation_focus_allowed(self.share_textbox))
        self.share_textbox.pack(fill="x", padx=4, pady=(8, 0))
        self.share_textbox._textbox.bind("<<Modified>>", self._share_text_modified, add="+")
        self.share_textbox._textbox.bind("<Configure>", self._share_text_width_changed, add="+")
        self.share_textbox._textbox.edit_modified(False)
        yield
        text_actions = ctk.CTkFrame(self.share_actions, fg_color="transparent")
        text_actions.pack(fill="x", padx=4, pady=(4, 10))
        for label, command in (("Zmień tekst", self._randomize_share_text), ("Kopiuj tekst", self._copy_share_text)):
            ctk.CTkButton(text_actions, text=label, fg_color=COLORS["secondary"], command=command).pack(side="left", expand=True, fill="x", padx=2)
        self.share_preview_lbl = ctk.CTkLabel(self.share_actions, text="Przygotowuję obraz…")
        self.share_preview_lbl.pack(fill="x", padx=4)
        self.share_preview_lbl.bind("<Configure>", self._resize_share_preview, add="+")
        yield
        image_actions = ctk.CTkFrame(self.share_actions, fg_color="transparent")
        image_actions.pack(fill="x", padx=4, pady=(6, 4))
        for label, action in (("Kopiuj obraz", self._copy_share_image), ("Zapisz obraz", self._save_share_image),
                              ("Otwórz folder", lambda: self.open_share_folder(self._share_image_path.parent))):
            ctk.CTkButton(image_actions, text=label, fg_color=COLORS["secondary"], command=lambda action=action: self._queue_share_action(action)).pack(side="left", expand=True, fill="x", padx=2)
        yield
        self.share_confirm_btn = ctk.CTkButton(self.share_actions, text="Już udostępnione",
                                                fg_color=COLORS["secondary"], command=self._confirm_shared)
        if not self.config["stats"].get("share_done"):
            self.share_confirm_btn.pack(anchor="w", padx=4, pady=(12, 4))
        self._add_tooltip(self.share_confirm_btn, "Wyłącza kolejne prośby o udostępnienie na tym urządzeniu.")
        self.share_status_lbl.bind("<Configure>", lambda _event: self._wrap_label_text(self.share_status_lbl), add="+")
    def export_share_card(self) -> None:
        # Existing programmatic entry point now opens the ready-to-share view.
        if not self._main_view_ready("Statystyki"):
            self._request_prepared_view("Statystyki", callback=self.export_share_card)
            return
        self._show_stats_view("Udostępnij")

    def _share_snapshot(self):
        snapshot = deepcopy(self.stats.snapshot())
        # Export bookkeeping does not change the card and must not invalidate
        # the very image whose materialization increments this counter.
        snapshot.pop("exported_share_cards", None)
        week = dt.date.today().isocalendar()
        snapshot["_share_week_key"] = f"{week.year}-W{week.week:02d}"
        return snapshot

    def _prepare_visible_share(self) -> None:
        # Recheck at dispatch: a newer click can change the view before idle.
        if (not self._closing and self.tabview.get() == "Statystyki"
                and self.stats_view_var.get() == "Udostępnij"):
            self._start_share_prepare()

    def _start_share_prepare(self, pending=None, *, synchronous: bool = False) -> bool:
        if self._closing:
            return False
        snapshot = self._share_snapshot()
        if (getattr(self, "_share_pending_snapshot", None) is None
                and snapshot == getattr(self, "_share_ready_snapshot", None)):
            if pending is not None:
                pending()
            return True
        if self._read_only_profile:
            self.share_status_lbl.configure(text="Karta będzie dostępna po zakończeniu aktualizacji.")
            return False
        if snapshot == getattr(self, "_share_pending_snapshot", None):
            if pending is not None:
                self._share_pending_action = pending
            return False
        self._share_generation = getattr(self, "_share_generation", 0) + 1
        generation = self._share_generation
        self._share_pending_snapshot = snapshot
        if pending is not None:
            self._share_pending_action = pending
        elif not hasattr(self, "_share_pending_action"):
            self._share_pending_action = None
        self._share_stats = snapshot
        template = getattr(self, "_share_template", "default")
        try:
            share_text = build_share_text(snapshot, self.brand, template)
        except Exception as exc:
            self._share_pending_snapshot = None
            self._share_pending_action = None
            log_error("Nie udało się przygotować opisu wyniku", exc)
            self.share_status_lbl.configure(text="Nie udało się przygotować opisu. Spróbuj ponownie.")
            return False
        previous = getattr(self, "_share_generated_text", None)
        current = self.share_textbox.get("1.0", "end-1c") if previous is not None else None
        if previous is None or current == previous:
            self.share_textbox.delete("1.0", "end")
            self.share_textbox.insert("1.0", share_text)
            self._share_generated_text = share_text
        self._share_template = template
        self.share_status_lbl.configure(text="Przygotowuję aktualny obraz…")
        results = queue.SimpleQueue()
        brand = BrandProfile(deepcopy(self.brand.data))

        def worker():
            try:
                image = render_share_card(snapshot, brand)
                encoded = io.BytesIO()
                image.save(encoded, format="PNG")
                results.put((image, encoded.getvalue(), None))
            except Exception as exc:
                results.put((None, None, exc))

        if synchronous:
            worker()
            self._poll_share_prepare(generation, snapshot, results)
            return getattr(self, "_share_ready_snapshot", None) == snapshot
        threading.Thread(target=worker, daemon=True).start()
        self.root.after(40, lambda: self._poll_share_prepare(generation, snapshot, results))
        return False

    def _poll_share_prepare(self, generation, snapshot, results) -> None:
        if self._closing or generation != getattr(self, "_share_generation", 0):
            return
        try:
            image, data, error = results.get_nowait()
        except queue.Empty:
            self.root.after(40, lambda: self._poll_share_prepare(generation, snapshot, results))
            return
        self._share_pending_snapshot = None
        if error is not None:
            log_error("Nie udało się przygotować karty wyniku", error)
            self._share_pending_action = None
            self.share_status_lbl.configure(text="Nie udało się przygotować obrazu. Spróbuj ponownie.")
            return
        self._share_ready_snapshot = snapshot
        self._share_png_bytes = data
        self._share_image_path = None
        self._share_preview_pil = image
        preview_ok = self._resize_share_preview(force=True)
        self.share_status_lbl.configure(text="Obraz gotowy. Możesz zmienić opis i wybrać serwis.")
        pending = self._share_pending_action
        self._share_pending_action = None
        if pending is not None:
            self._start_share_prepare(pending)
        if preview_ok is False:
            self.share_status_lbl.configure(text=self.share_status_lbl.cget("text") +
                " Nie udało się odświeżyć podglądu. Obraz jest gotowy.")

    def _resize_share_preview(self, _event=None, *, force=False) -> bool | None:
        image = getattr(self, "_share_preview_pil", None)
        if image is None:
            return
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        width = max(1, int(self.share_preview_lbl.winfo_width() / scale))
        if width <= 1 or (not force and width == getattr(self, "_share_preview_width", None)
                          and image is getattr(self, "_share_preview_source", None)):
            return
        try:
            preview = ctk.CTkImage(light_image=image, dark_image=image,
                size=(width, max(1, round(width * image.height / image.width))))
            self.share_preview_lbl.configure(text="", image=preview)
        except (OSError, ValueError, RuntimeError, tk.TclError) as exc:
            log_error("Nie udało się odświeżyć podglądu karty", exc)
            self.share_status_lbl.configure(text="Nie udało się odświeżyć podglądu. Obraz jest gotowy.")
            return False
        self._share_preview_width = width
        self._share_preview_image = preview
        self._share_preview_source = image
        return True

    def _share_text_modified(self, _event=None) -> None:
        textbox = self.share_textbox._textbox
        if textbox.edit_modified():
            textbox.edit_modified(False)
            self._schedule_share_text_height()

    def _share_text_width_changed(self, event) -> None:
        if event.width != getattr(self, "_share_text_width", None):
            self._share_text_width = event.width
            self._schedule_share_text_height()

    def _schedule_share_text_height(self) -> None:
        if getattr(self, "_share_text_height_after", None) is None and not self._closing:
            self._share_text_height_after = self.root.after_idle(self._fit_share_text_height)

    def _fit_share_text_height(self) -> None:
        self._share_text_height_after = None
        if self._closing:
            return
        field = self.share_textbox
        textbox = field._textbox
        if textbox.winfo_width() <= 20:
            return
        pixels = textbox.count("1.0", "end", "ypixels")
        if not pixels:
            return
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        chrome = max(0, field.winfo_height() - textbox.winfo_height())
        padding = 2 * int(textbox.cget("pady"))
        height = max(96, min(320, int((pixels[0] + chrome + padding + 4) / scale + 0.999)))
        if field.cget("height") != height:
            field.configure(height=height)

    def _queue_share_action(self, action) -> None:
        def run_when_ready():
            counter_error = False
            if self._share_image_path is None:
                try:
                    SHARE_DIR.mkdir(parents=True, exist_ok=True)
                    path = SHARE_DIR / f"przerywnik-{uuid.uuid4().hex}.png"
                    path.write_bytes(self._share_png_bytes)
                    self._share_image_path = path
                except OSError as exc:
                    log_error("Nie udało się zapisać karty wyniku", exc)
                    self.share_status_lbl.configure(text="Nie udało się zapisać obrazu. Spróbuj ponownie.")
                    return
                try:
                    self.stats.mark_share_exported()
                    if getattr(self, "_background_services_enabled", False):
                        earned = next_unseen_milestone(self.stats.snapshot())
                        if earned:
                            self._queue_milestone(earned)
                    counter_error = bool(self.stats.save_error)
                except Exception as exc:
                    log_error("Nie udało się zapisać licznika kart", exc)
                    counter_error = True
            action()
            if counter_error:
                self.share_status_lbl.configure(text=self.share_status_lbl.cget("text") +
                    " Nie udało się zaktualizować licznika kart.")
        self._start_share_prepare(run_when_ready)
    def _update_share_text(self) -> None:
        text = build_share_text(self._share_stats, self.brand, self._share_template)
        self.share_textbox.configure(state="normal")
        self.share_textbox.delete("1.0", "end")
        self.share_textbox.insert("1.0", text)
        self._share_generated_text = text

    def _randomize_share_text(self) -> None:
        self._share_template = next_share_template(self._share_template)
        self._update_share_text()

    def _copy_share_text(self) -> bool:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.share_textbox.get("1.0", "end-1c"))
            self.share_status_lbl.configure(text="Opis skopiowany. Możesz wkleić go w poście.")
            return True
        except tk.TclError as exc:
            log_error("Nie udało się skopiować opisu", exc)
            self.share_status_lbl.configure(text="Nie udało się skopiować opisu. Zaznacz go i skopiuj ręcznie.")
            return False

    def _copy_share_image(self) -> None:
        try:
            copied = sys.platform == "win32" and copy_image_to_clipboard(
                self._share_image_path, owner_hwnd=self.root.winfo_id())
        except Exception as exc:
            log_error("Nie udało się skopiować obrazu", exc)
            copied = False
        self.share_status_lbl.configure(text=("Obraz skopiowany. Opis nadal znajdziesz poniżej." if copied else
            "Nie udało się skopiować obrazu. Wybierz Zapisz obraz i dodaj plik w serwisie."))

    def _save_share_image(self) -> None:
        target = filedialog.asksaveasfilename(defaultextension=".png", filetypes=[("Obraz PNG", "*.png")],
                                              initialfile="przerywnik-wynik.png")
        if not target:
            return
        try:
            if Path(target).resolve() != self._share_image_path.resolve():
                shutil.copyfile(self._share_image_path, target)
            self.share_status_lbl.configure(text="Obraz zapisany. Możesz dodać go do posta.")
        except OSError as exc:
            log_error("Nie udało się zapisać obrazu", exc)
            self.share_status_lbl.configure(text="Nie udało się zapisać obrazu. Wybierz inne miejsce i spróbuj ponownie.")

    def _confirm_shared(self):
        if self._save_notice_state(share_done=True):
            self.share_confirm_btn.pack_forget()
            self.share_status_lbl.configure(text="Dziękuję! Nie będę już przypominać o udostępnieniu.")
        else:
            self.share_status_lbl.configure(text="Nie udało się zapisać potwierdzenia.")
    def _share_to_platform(self, platform: str) -> None:
        text = self.share_textbox.get("1.0", "end-1c")
        if platform == "X" and len(text) > 280:
            if not self._messagebox("askyesno", "Długi opis na X",
                "Ten opis ma ponad 280 znaków i może przekroczyć standardowy limit X. "
                "Możesz skrócić go w polu opisu albo wylosować inny. "
                "Otworzyć X z tym opisem mimo to?", parent=self.root):
                return
        try:
            with external_launch_environment():
                opened = webbrowser.open(share_url(platform, text))
        except Exception as exc:
            log_error("Nie udało się otworzyć serwisu", exc)
            opened = False
        if not opened:
            self.share_status_lbl.configure(text="Nie udało się otworzyć przeglądarki. Skopiuj opis i zapisz obraz, a następnie otwórz serwis ręcznie.")
            return
        self.share_status_lbl.configure(text=self.ui_text["share_platform_opening"])

        def copy_image_when_ready():
            try:
                copied = sys.platform == "win32" and copy_image_to_clipboard(
                    self._share_image_path, owner_hwnd=self.root.winfo_id())
            except Exception as exc:
                log_error("Nie udało się skopiować obrazu", exc)
                copied = False
            key = "share_platform_image_ready" if copied else "share_platform_image_failed"
            self.share_status_lbl.configure(text=self.ui_text[key])

        self._queue_share_action(copy_image_when_ready)

    def open_share_folder(self, folder: Path | None = None) -> None:
        target = folder or SHARE_DIR
        target.mkdir(parents=True, exist_ok=True)
        try:
            with external_launch_environment():
                os.startfile(str(target))  # type: ignore[attr-defined]
        except Exception:
            with external_launch_environment():
                webbrowser.open(target.as_uri())
