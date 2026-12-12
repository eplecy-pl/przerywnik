from __future__ import annotations

import datetime as dt
import math
import tkinter as tk
from copy import deepcopy

import customtkinter as ctk

try:
    import winsound
except ImportError:  # pragma: no cover - poza Windowsem
    winsound = None
from . import panel_notices
from . import window_placement as placement
from .app_icon import apply_window_icon
from .logging_utils import log_error
from .milestones import Milestone, REWARD_MILESTONES
from .timer_engine import TimerState
from .polish_inflection import break_count, rest_duration
from .stats_summary import dashboard_summary
from .ui_common import _panel_is_foreground, should_check_updates_automatically
from .ui_palette import COLORS, display_text, enable_keyboard_navigation


class NoticeController:
    def _support_panel_unmapped(self, event) -> None:
        if event.widget is self.root:
            self._hide_support_prompt()

    def _support_panel_focused(self, event) -> None:
        self._schedule_support_prompt()

    def _hide_support_prompt(self) -> None:
        card = getattr(self, "_support_prompt_card", None)
        if card is not None:
            try:
                card.destroy()
            except tk.TclError:
                pass
            self._support_prompt_card = None
        self._support_prompt_kind = None

    def _respond_support_prompt(self, url=None) -> None:
        kind = self._support_prompt_kind
        self._hide_support_prompt()
        if kind == "share" and url:
            self._show_stats_view("Udostępnij")
        elif url and self._open_link_safe(url) and kind == "star":
            self._save_notice_state(star_done=True)

    def _schedule_support_prompt(self) -> None:
        if not hasattr(self, "root") or getattr(self, "_closing", False) or getattr(self, "_support_prompt_after", None) is not None:
            return
        self._support_prompt_after = self.root.after_idle(self._show_eligible_support_prompt)

    def _show_eligible_support_prompt(self) -> None:
        self._support_prompt_after = None
        if (getattr(self, "_support_prompt_kind", None) or getattr(self, "_read_only_profile", False)
                or panel_notices.defer_for_activity(self) or not self.root.winfo_viewable()
                or float(self.root.attributes("-alpha")) < 0.9 or not _panel_is_foreground(self.root)
                or not hasattr(self, "tabview")):
            return
        stats_config = self.config.get("stats", {})
        if stats_config.get("support_prompt_dismissed", False):
            return
        main = self.tabview.get()
        if main == "Statystyki" and hasattr(self, "stats_view_var") and self.stats_view_var.get() == "Przegląd" and hasattr(self, "stats_grid") and self.stats_overview.winfo_viewable() and self.stats_scroll._parent_canvas.yview()[0] <= 0.01:
            if not stats_config.get("support_requests", True) or not panel_notices.due(stats_config, "request", 7):
                return
            if not stats_config.get("star_done") and panel_notices.due(stats_config, "star", 21):
                kind, key, threshold, parent, before = "star", "star_prompt_seen", 5, self.stats_overview, self.stats_grid
            elif not stats_config.get("share_done") and panel_notices.due(stats_config, "share", 21):
                kind, key, threshold, parent, before = "share", "share_prompt_seen", 10, self.stats_overview, self.stats_grid
            else:
                return
        elif (main == "Status" and getattr(self, "is_running", False) and self.timer_engine.state == TimerState.WORKING
              and hasattr(self, "status_scroll") and self.status_scroll.winfo_viewable() and self.status_scroll._parent_canvas.yview()[0] <= 0.01
              and not self.config.get("appearance", {}).get("checklist_received", False)
              and self.config.get("content", {}).get("educational_materials_enabled", True)):
            kind, key, threshold, parent, before = "checklist", "checklist_prompt_seen", 10, self.status_scroll, self.status_greeting_lbl
        else:
            return
        if kind == "checklist" and stats_config.get(key, False):
            return
        snapshot = self.stats.snapshot()
        if snapshot.get("total_breaks_completed", 0) < threshold or (kind == "checklist" and snapshot.get("total_work_returns", 0) < 10):
            return
        card = ctk.CTkFrame(parent, border_width=1, border_color=COLORS["border"])
        if kind == "star":
            title, text, action, url = "Przerywnik Ci pomaga?", "Gwiazdka na GitHubie pomoże innym go znaleźć.", "Zostawiam gwiazdkę", "https://github.com/eplecy-pl/przerywnik"
        elif kind == "share":
            title, text, action, url = f"Ukończone przerwy: {snapshot['total_breaks_completed']}", "Chcesz pokazać swój wynik znajomym?", "Zobacz kartę", True
        else:
            title, text, action, url = "Ściągawka do pracy przy biurku", "Zapisz się do newslettera i pobierz ściągawkę.", "Zobacz ściągawkę", "https://eplecy.pl/przerywnik/#newsletter"
        ctk.CTkLabel(card, text=title, font=("Segoe UI", 14, "bold"), anchor="w").pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(card, text=text, anchor="w", wraplength=480, justify="left").pack(fill="x", padx=12)
        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.pack(fill="x", padx=8, pady=8)
        ctk.CTkButton(actions, text=action, command=lambda: self._respond_support_prompt(url)).pack(side="left", padx=4)
        ctk.CTkButton(actions, text="Może później", fg_color=COLORS["secondary"], command=self._respond_support_prompt).pack(side="left", padx=4)
        enable_keyboard_navigation(card)
        candidate = deepcopy(self.config)
        candidate.setdefault("stats", {})[key] = True
        today = dt.date.today().isoformat()
        candidate["stats"].update(request_date=today, **{kind + "_date": today})
        try:
            self.config_manager.save(candidate)
        except (OSError, ValueError):
            card.destroy()
            return
        self.config = candidate
        self._support_prompt_card = card
        self._support_prompt_kind = kind
        card.pack(fill="x", padx=4, pady=(0, 12), before=before)

    def _save_notice_state(self, **changes):
        candidate = deepcopy(self.config)
        candidate["stats"].update(changes)
        try:
            self.config_manager.save(candidate)
        except (OSError, ValueError) as exc:
            log_error("Nie zapisano stanu powiadomień", exc)
            return False
        self.config = candidate
        return True

    def _notice_blocked(self) -> bool:
        return panel_notices.defer_for_activity(self) or bool(
            getattr(self, "_update_dialog", None)
            and self._update_dialog.exists()
        )

    def _check_notices(self) -> None:
        """Drain queued notices from the normal timer loop, throttled to 30 s."""
        if self._closing or self._read_only_profile:
            return
        active = getattr(self, "_close_bubble", None)
        if active:
            active.set_hidden(self._notice_blocked())
            return
        now = self.timer_engine.clock()
        if now < getattr(self, "_notice_next_check_at", 0):
            return
        self._notice_next_check_at = now + 30
        urgent = getattr(self, "_deferred_urgent_update", None)
        if urgent and urgent is self.pending_update and not self._notice_blocked() and not self.root.grab_current():
            self._open_update_dialog(urgent)
            return
        self._check_weekly_goal_notice()
        self._check_weekly_summary_notice()
        self._check_stalled_timer_notice(now)
        self._drain_bubbles()

    def _resume_notices(self) -> None:
        """Re-evaluate notices after the user accepts returning from a break."""
        if not getattr(self, "is_break", False):
            self._notice_next_check_at = 0
            self._check_notices()
            self._schedule_support_prompt()

    def _check_weekly_goal_notice(self) -> None:
        stats = self.config.get("stats", {})
        if not stats.get("weekly_goal_bubbles", True):
            return
        today = dt.date.today()
        week_key = f"{today.isocalendar().year}-W{today.isocalendar().week:02d}"
        if stats.get("weekly_goal_notice_key") == week_key:
            return
        try:
            snapshot = self.stats.snapshot()
            goal = self._weekly_break_goal()
            completed = dashboard_summary(snapshot, goal)["week"]["breaks_completed"]
        except (AttributeError, KeyError, TypeError, ValueError):
            return
        self._bubble_pending_weekly_goal = week_key if completed >= goal else None

    def _check_weekly_summary_notice(self) -> None:
        stats_config = self.config.get("stats", {})
        if not stats_config.get("weekly_summary_bubbles", False):
            return
        today = dt.date.today()
        previous = today - dt.timedelta(days=today.weekday() + 1)
        week_key = f"{previous.isocalendar().year}-W{previous.isocalendar().week:02d}"
        if stats_config.get("weekly_summary_notice_key") == week_key:
            return
        week = self.stats.snapshot().get("weekly", {}).get(week_key, {})
        if week:
            self._bubble_pending_weekly_summary = (
                week_key, int(week.get("breaks_completed", 0)),
                int(week.get("seconds", int(week.get("minutes", 0)) * 60)),
            )

    def _check_stalled_timer_notice(self, now: float) -> None:
        stats = self.config.get("stats", {})
        self._bubble_pending_stalled = False
        paused_at = getattr(self, "_manual_pause_since", None)
        if (not stats.get("stalled_timer_bubbles", False) or paused_at is None
                or self.timer_engine.state != TimerState.MANUAL_PAUSED
                or stats.get("stalled_notice_date") == dt.date.today().isoformat()):
            return
        self._manual_pause_since = now
        if not self._notice_blocked():
            self._pause_active_seconds += min(30, max(0, now - paused_at))
        self._bubble_pending_stalled = self._pause_active_seconds >= 1800

    def _offer_update_bubble(self):
        if not getattr(self, "_background_services_enabled", False):
            return
        self._bubble_pending_update = True
        self._drain_bubbles()

    def _queue_issue_notice(self, title: str, message: str, action: str,
                            callback, *, key: str = "issue") -> None:
        """Queue one actionable problem notice; callers own the underlying error."""
        if not self.config.get("stats", {}).get("issue_bubbles", True):
            return
        self._bubble_pending_issue = (title, message, action, callback, key)
        self._drain_bubbles()

    def _drain_bubbles(self):
        # Creating a native window flushes idle callbacks, including queued achievements.
        if getattr(self, "_opening_notice", False):
            return
        self._opening_notice = True
        try:
            self._show_next_bubble()
        finally:
            self._opening_notice = False

    def _show_next_bubble(self):
        if (self._closing or self._read_only_profile or getattr(self, "_close_bubble", None)
                or getattr(self, "_bubble_wait", None)):
            return
        def resume():
            self._bubble_wait = None
            self._drain_bubbles()

        def dismissed():
            self._close_bubble = None
            if not self._closing:
                self._bubble_wait = self.root.after(1500, resume)

        if self._notice_blocked() or self.root.grab_current():
            return
        stats = self.config["stats"]
        if getattr(self, "_bubble_pending_update", False):
            store = self._package_update_status == "packaged"
            today = dt.date.today().isoformat()
            update_due = (stats.get("update_date") != today
                          and getattr(self, "_notice_last_update_date", None) != today)
            if (stats.get("update_bubbles", True) and should_check_updates_automatically(self.config)
                    and update_due and (store or self.pending_update)):
                body = "Nowa wersja czeka w Microsoft Store." if store else f"Możesz zainstalować wersję {self.pending_update.version}."
                self._close_bubble = panel_notices.show_bubble(
                    self.root, "Przerywnik · Aktualizacja", body,
                    "Otwórz Microsoft Store" if store else "Aktualizuj",
                    self._open_store if store else self._download_pending_update, dismissed, 25)
                self._notice_last_update_date = today
                self._save_notice_state(update_date=today)
                self._bubble_pending_update = False
                return
            self._bubble_pending_update = False
        goal_key = getattr(self, "_bubble_pending_weekly_goal", None)
        if goal_key:
            if stats.get("weekly_goal_bubbles", True):
                self._close_bubble = panel_notices.show_bubble(
                    self.root, "Cel tygodniowy osiągnięty", "Świetny rytm. Odpoczynek robi różnicę.",
                    "Zobacz statystyki", self._open_weekly_stats,
                    lambda: self._notice_dismissed("weekly_goal_notice_key", goal_key))
                self._bubble_pending_weekly_goal = None
                return
            self._bubble_pending_weekly_goal = None
        summary = getattr(self, "_bubble_pending_weekly_summary", None)
        if summary:
            week_key, breaks, seconds = summary
            if stats.get("weekly_summary_bubbles", False):
                self._bubble_pending_weekly_summary = None
                self._close_bubble = panel_notices.show_bubble(
                    self.root, "Twój tydzień z Przerywnikiem",
                    f"{break_count(breaks)} · {rest_duration(seconds)} odpoczynku",
                    "Zobacz statystyki", self._open_weekly_stats,
                    lambda: self._notice_dismissed("weekly_summary_notice_key", week_key))
                return
            self._bubble_pending_weekly_summary = None
        queue = getattr(self, "_queued_achievements", [])
        if not stats.get("achievement_bubbles", True):
            queue.clear()
        if queue and not getattr(self, "_bubble_milestone", None):
            self._bubble_milestone = self.pending_milestone = queue.pop(0)
        milestone = getattr(self, "_bubble_milestone", None)
        if milestone and stats.get("achievement_bubbles", True) and self.pending_milestone is not None:
            self._bubble_milestone = None
            def reveal():
                self._open_pending_achievement(milestone)

            self._close_bubble = panel_notices.show_bubble(
                self.root, "Nowe osiągnięcie · Tak trzymaj!", milestone.title,
                "Zobacz osiągnięcie", reveal, dismissed)
            return
        elif milestone:
            self._bubble_milestone = None
        issue = getattr(self, "_bubble_pending_issue", None)
        if issue and stats.get("issue_bubbles", True):
            title, message, action, callback, key = issue
            self._bubble_pending_issue = None
            today = dt.date.today().isoformat()
            if stats.get(key + "_date") != today and getattr(self, "_notice_issue_date", None) != (key, today):
                def dismissed_issue():
                    self._close_bubble = None
                    self._notice_issue_date = (key, today)
                    self._save_notice_state(**{key + "_date": today})

                self._close_bubble = panel_notices.show_bubble(
                    self.root, title, message, action, callback, dismissed_issue)
                return
        if (getattr(self, "_bubble_pending_stalled", False) and stats.get("stalled_timer_bubbles", False)
                and self.timer_engine.state == TimerState.MANUAL_PAUSED):
            self._bubble_pending_stalled = False
            self._close_bubble = panel_notices.show_bubble(
                self.root, "Licznik jest wstrzymany", "Praca pozostaje wstrzymana.",
                "Wznów pracę", self.resume_work,
                lambda: self._notice_dismissed("stalled_notice_date", dt.date.today().isoformat()))

    def _notice_dismissed(self, key: str, value: str) -> None:
        self._close_bubble = None
        self._save_notice_state(**{key: value})
        if not self._closing:
            self.root.after(1500, self._drain_bubbles)

    def _open_weekly_stats(self) -> None:
        if not self._resolve_settings_navigation():
            return
        if self.root.state() != "normal":
            self.show_window()
        if hasattr(self, "tabview"):
            self._tab_button_intent(self.tabview, "Statystyki")
            if hasattr(self, "stats_view_var"):
                self._show_stats_view("Przegląd")

    def _open_pending_achievement(self, milestone) -> None:
        self._close_bubble = None
        self.pending_milestone = milestone
        self.show_window()
        if self._resolve_settings_navigation():
            self._present_pending_milestone()

    def _queue_milestone(self, milestone: Milestone) -> None:
        enabled = getattr(self, "_background_services_enabled", False)
        if not enabled:
            if self.pending_milestone is None:
                self.pending_milestone = milestone
                self._set_tray_title(self._tray_title_text())
            return
        snapshot = self.stats.snapshot()
        seen = self._notified_ids = getattr(self, "_notified_ids", set())
        seen.update(snapshot.get("milestone_ids_shown", ()))
        earned = set(snapshot.get("newly_unlocked_ids", ())) | {milestone.id}
        fresh = [item for item in REWARD_MILESTONES if item.id in earned and item.id not in seen]
        if not fresh:
            return
        seen.update(item.id for item in fresh)
        if not self.config["stats"].get("achievement_bubbles", True):
            return
        self._queued_achievements = getattr(self, "_queued_achievements", [])
        self._queued_achievements.extend(fresh)
        self.pending_milestone = self.pending_milestone or fresh[0]
        self._set_tray_title(self._tray_title_text())
        self.root.after_idle(self._drain_bubbles)

    def show_notification(self, seconds_left: int) -> None:
        mins, secs = divmod(seconds_left, 60)
        text = f"Przerwa za {mins} min {secs} sek" if mins else f"Przerwa za {secs} sekund"
        self._show_notification_overlay(text)

    def show_notification_custom(self, text: str, *, sound: bool = True, duration_seconds: float | None = None, expires_at: float | None = None) -> None:
        self._show_notification_overlay(text, sound=sound, duration_seconds=duration_seconds, expires_at=expires_at)

    def _show_notification_overlay(self, text: str, *, sound: bool = True, duration_seconds: float | None = None, expires_at: float | None = None) -> None:
        """One emission, prepared invisibly and copied once onto every monitor."""
        if panel_notices.defer_for_activity(self):
            # Countdown and eye-care toasts describe a moment that has passed.
            # Update and achievement notices use the durable queue above.
            return
        generation = getattr(self, "_notification_generation", 0) + 1
        self._notification_generation = generation
        if sound:
            self._play_sound("SystemAsterisk")
        for overlay in tuple(self.overlay_windows):
            self._destroy_overlay(overlay)
        areas = placement.get_work_areas()
        if not areas:
            self._set_status_feedback(text=text)
            return
        lifetime = float(self.config["notification_duration_seconds"] if duration_seconds is None else duration_seconds)
        closes_at = self.timer_engine.clock() + lifetime
        if expires_at is not None:
            closes_at = min(closes_at, expires_at)
        prepared = []
        try:
            for area in areas:
                top = tk.Toplevel(self.root)
                top.withdraw()
                prepared.append(top)
                self.overlay_windows.append(top)
                top._breakkeeper_generation = generation
                top.overrideredirect(True)
                top.attributes("-alpha", 0)
                top.attributes("-topmost", True)
                top.configure(bg=COLORS["action"][0])
                apply_window_icon(top)
                scale = max(.5, area.dpi / 96)
                label = tk.Label(top, text=display_text(text), font=("Segoe UI", -max(1, round(16 * 96 / 72 * scale)), "bold"),
                                 bg=COLORS["action"][0], fg="white", padx=round(20*scale), pady=round(10*scale),
                                 wraplength=max(100, min(round(620*scale), area.bounds.width - round(80*scale))))
                label.pack()
                top.update_idletasks()
                if generation != self._notification_generation:
                    return
                width = min(top.winfo_reqwidth(), area.bounds.width)
                height = min(top.winfo_reqheight(), area.bounds.height - 20)
                rect = placement.Rect(area.bounds.left + (area.bounds.width-width)//2, area.bounds.top+20,
                                      area.bounds.left + (area.bounds.width-width)//2 + width, area.bounds.top+20+height)
                top.geometry(f"{width}x{height}+0+0")
                top.update_idletasks()
                if not placement.prepare_notification_window(top.winfo_id()):
                    raise OSError("Cannot prepare passive notification")
                placement.apply_placement(top.winfo_id(), rect)
                top.deiconify()
                top.update_idletasks()
                if generation != self._notification_generation:
                    return
                if not placement.align_notification_window(top.winfo_id(), area):
                    raise OSError("Cannot position notification")
                top._breakkeeper_message = text
                top._breakkeeper_label = label
                top._breakkeeper_area = area
                top._breakkeeper_rect = placement.visible_window_rect(placement.root_window_handle(top.winfo_id()))
            def reveal():
                prepared[0]._breakkeeper_reveal_after_id = None
                if generation != self._notification_generation:
                    return
                try:
                    # Map/Expose events must reach Tk before its drawing idles.
                    # Draining only idles here paints the labels without pumping
                    # input, timers or a second application event loop.
                    self.root.update_idletasks()
                    if generation != self._notification_generation:
                        return
                    for window in prepared:
                        if not placement.align_notification_window(window.winfo_id(), window._breakkeeper_area):
                            raise OSError("Cannot finalize notification position")
                        window._breakkeeper_rect = placement.visible_window_rect(placement.root_window_handle(window.winfo_id()))
                    if closes_at <= self.timer_engine.clock():
                        self._destroy_overlay(prepared[0])
                        return
                    for window in prepared:
                        window.attributes("-alpha", 0.88)
                        if generation != self._notification_generation:
                            return
                    delay = max(1, math.floor((closes_at-self.timer_engine.clock())*1000))
                    prepared[0]._breakkeeper_close_after_id = prepared[0].after(
                        delay, lambda overlay=prepared[0]: self._destroy_overlay(overlay))
                except (tk.TclError, OSError):
                    if generation == self._notification_generation:
                        self._destroy_overlay(prepared[0])
                        self._set_status_feedback(text=text)
            # Return to Tk's normal window-event processing before revealing;
            # the idle is for painting, never for deciding or extending Flow.
            prepared[0]._breakkeeper_reveal_after_id = prepared[0].after_idle(reveal)
        except (tk.TclError, OSError):
            if generation == self._notification_generation:
                if prepared:
                    self._destroy_overlay(prepared[0])
                self._set_status_feedback(text=text)
        finally:
            if generation != self._notification_generation:
                for top in prepared:
                    self._destroy_overlay(top)

    def _destroy_overlay(self, overlay: tk.Toplevel) -> None:
        # Copies form one logical message; closing any current copy closes all.
        targets = tuple(self.overlay_windows) if overlay in self.overlay_windows else (overlay,)
        for target in targets:
            for attribute in ("_breakkeeper_reveal_after_id", "_breakkeeper_close_after_id"):
                callback = getattr(target, attribute, None)
                if callback is not None:
                    setattr(target, attribute, None)
                    try:
                        target.after_cancel(callback)
                    except tk.TclError:
                        pass
            try:
                self.overlay_windows.remove(target)
            except ValueError:
                pass
            try:
                if target.winfo_exists():
                    target.destroy()
            except tk.TclError:
                pass

    def _play_sound(self, alias: str) -> None:
        if not self.config.get("sound_enabled") or winsound is None:
            return
        try:
            winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            pass
