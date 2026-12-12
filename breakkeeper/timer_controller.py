from __future__ import annotations

import math
import time
from dataclasses import replace

from . import protected_apps
from .config import normalize_notification_times
from .milestones import next_unseen_milestone
from .presets import EYE_CARE_DESCRIPTION, effective_behavior
from .timer_engine import FlowActivity, TimerEvent, TimerState
from .ui_common import _IDLE_NOT_SAMPLED
from .win_utils import (
    get_idle_seconds,
    get_resume_clocks,
    is_foreground_window_fullscreen,
)


class TimerController:
    def toggle_timer(self) -> None:
        if self.is_running:
            self.stop_timer()
        else:
            self.start_timer()

    def start_timer(self, *, show_choice_dialog: bool = True) -> None:
        if self.is_break or self.is_running or getattr(self, "_updating", False):
            return
        self.is_running = True
        self.is_break = False
        self._session_started_monotonic = self.timer_engine.clock()
        self.work_time_left = int(self.config["work_time_minutes"]) * 60
        self.timer_engine.start_work(self.work_time_left)
        self._protection_buffer = False
        self._reset_notification_tracking()
        self._status_snoozed = False
        self._telemetry_event("timer_started", stage="timer")
        self._sync_status_buttons()
        self._update_time_displays()
        self._schedule_support_prompt()
        if show_choice_dialog:
            panel_behavior = self.config.get("appearance", {}).get("panel_after_manual_start", "ask")
            if not self.config.get("onboarding", {}).get("manual_start_intro_seen", False):
                self._show_start_choice_dialog()
            elif panel_behavior != "keep":
                self._hide_panel_after_start()
        else:
            self.started_from_autostart = False

    def pause_work(self) -> None:
        if not self.is_running or self.is_break or getattr(self, "_updating", False):
            return
        self.timer_engine.pause_work()
        self._manual_pause_since = self.timer_engine.clock()
        self._pause_active_seconds = 0
        self._clear_flow_activity(keep_grant=True)
        self.work_time_left = self.timer_engine.remaining_seconds()
        self._sync_status_buttons()
        self._update_time_displays()
        self._set_tray_title(self._tray_title_text())

    def resume_work(self) -> None:
        if (self.timer_engine.state != TimerState.MANUAL_PAUSED or not self.is_running
                or self.is_break or getattr(self, "_updating", False)):
            return
        self.timer_engine.resume_work(manual=True)
        self._manual_pause_since = None
        self._session_started_monotonic = self.timer_engine.clock()
        self._is_user_afk = False
        self._afk_start_time = None
        self._afk_last_observed_at = None
        self._is_waiting_fullscreen_exit = False
        self.work_time_left = self.timer_engine.remaining_seconds()
        self._sync_status_buttons()
        self._update_time_displays()
        self._set_tray_title(self._tray_title_text())
        self._schedule_support_prompt()

    def stop_timer(self) -> None:
        if getattr(self, "_updating", False):
            return
        self._clear_flow_activity()
        if self.is_running and not self.is_test_break:
            self._telemetry_event("stop", stage="timer")
        if self.is_break:
            self._close_break_windows()
        self.is_break = False
        self.is_test_break = False
        self._preview_config = None
        self._break_ready_to_return = False
        self.current_high_priority = None
        self.is_running = False
        self.timer_engine.stop()
        self._manual_pause_since = None
        self._protection_buffer = False
        self._quiet_system_break = False
        self._status_snoozed = False
        self._update_time_displays()
        self._set_tray_title(self._tray_title_text())
        self._sync_status_buttons()
        self._refresh_next_result()

    def force_break_now(self) -> None:
        if getattr(self, "_updating", False):
            return
        if self.is_break:
            if getattr(self, "_quiet_system_break", False):
                self._reset_after_system_return()
            else:
                self._update_time_displays()
                self._refocus_break_window()
            return
        self._protection_buffer = False
        self.is_running = True
        self.is_test_break = False
        self.work_time_left = 0
        self._update_time_displays()
        self._sync_status_buttons()
        self._set_tray_title(self._tray_title_text())
        self.trigger_break()
        self._sync_status_buttons()
    def _schedule_tick(self, delay_ms: int = 1000) -> None:
        if self._closing or self._tick_after_id is not None:
            return
        self._tick_after_id = self.root.after(delay_ms, self._tick)

    def _tick(self) -> None:
        self._tick_after_id = None
        if self._closing:
            return
        try:
            if hasattr(self, "_view_warmup_after_id"):
                self._schedule_view_warmup()
            idle_seconds = get_idle_seconds()
            idle_sampled_at = self.timer_engine.clock()
            continuity = getattr(self, "_runtime_continuity", None)
            if continuity is not None:
                monitor = getattr(self, "_sleep_clock_monitor", None)
                resume_clocks = None
                if monitor is not None:
                    resume_clocks = get_resume_clocks()
                    slept, input_return = monitor.observe(resume_clocks, idle_seconds)
                    if slept:
                        continuity.notify("sleep_clock_gap", sleep_duration=monitor.last_sleep_duration)
                    if input_return:
                        continuity.notify("input_after_sleep")
                away, reset, absence = continuity.consume_with_absence()
                if reset:
                    if monitor is not None:
                        monitor.acknowledge_return(clocks_known=resume_clocks is not None)
                    self._reset_after_system_return(absence)
                if away or reset:
                    if getattr(self, "_close_bubble", None):
                        self._close_bubble.set_hidden(True)
                    self._clear_flow_activity()
                    return
            if getattr(self, "_background_services_enabled", False):
                self._check_notices()
            self.stats.retry_pending_save()
            self._refresh_storage_notice()
            if getattr(self, "_telemetry_runtime_enabled", False) and not self.is_test_break:
                try:
                    if self.telemetry.deletion_pending:
                        self.telemetry.poll()
                except (OSError, ValueError, RuntimeError):
                    pass  # Optional measurement must never interrupt the timer.
                self._refresh_telemetry_status()
            if not hasattr(self, "_flow_activity"):
                self._flow_activity = FlowActivity()
            if self.is_running and not self.is_break:
                if (getattr(self, "_protection_buffer", False)
                        and self.timer_engine.state == TimerState.WORKING
                        and (protection := self._break_protection())):
                    self._listed_app_deferred = protection == "app"
                    self.timer_engine.pause(TimerState.FULLSCREEN_PAUSED)
                if self.timer_engine.state == TimerState.MANUAL_PAUSED:
                    self._clear_flow_activity(keep_grant=True)
                    self._update_time_displays()
                    return
                if self._handle_afk_state(idle_seconds, sampled_at=idle_sampled_at):
                    self._clear_flow_activity(keep_grant=True)
                    return
                if self._handle_fullscreen_pause():
                    self._clear_flow_activity(keep_grant=True)
                    return
                flow_active = self._flow_activity.observe(self.timer_engine.clock(), idle_seconds, sampled_at=idle_sampled_at)

                previous = self.work_time_left
                events = self.timer_engine.tick()
                self.work_time_left = self.timer_engine.remaining_seconds()
                self._update_time_displays()
                self._show_crossed_notification(previous, self.work_time_left)

                if (TimerEvent.EYE_CARE_DUE in events
                        and effective_behavior(self.config).get("eye_care_enabled", False)
                        and not self._listed_app_has_focus()):
                    self.show_notification_custom(
                        EYE_CARE_DESCRIPTION
                    )

                if TimerEvent.WORK_DUE in events:
                    if protection := self._break_protection():
                        self._listed_app_deferred = protection == "app"
                        self._is_waiting_fullscreen_exit = True
                        self.timer_engine.pause(TimerState.FULLSCREEN_PAUSED)
                        self._clear_flow_activity()
                        self.work_time_left = self.timer_engine.remaining_seconds()
                        self._update_time_displays()
                        return

                    flow_enabled = effective_behavior(self.config).get("flow_detection_enabled", True)
                    fixed_snooze = (getattr(self, "_status_snoozed", False)
                                    and getattr(self, "_fixed_snooze", False))
                    if flow_enabled and not fixed_snooze and flow_active:
                        postpone = int(effective_behavior(self.config).get("flow_postpone_seconds", 10))
                        maximum = int(effective_behavior(self.config).get("flow_max_postpone_total_seconds", 90))
                        applied = self.timer_engine.postpone_work(postpone, maximum)
                        if applied:
                            first_postponement = self.timer_engine.flow_accumulated_seconds == applied
                            self._flow_activity.consume()
                            self._flow_grant_active = True
                            self._flow_accumulated_seconds = self.timer_engine.flow_accumulated_seconds
                            if first_postponement:
                                deadline = self.timer_engine.work_deadline
                                remaining = max(0.0, deadline - self.timer_engine.clock())
                                message = (f"Przerwa odłożona o {applied} s, bo nadal pracujesz." if math.ceil(remaining) == applied else
                                           f"Przerwa przesunięta o {applied} s; pozostało {math.ceil(remaining)} s.")
                                self.show_notification_custom(message, sound=False,
                                    duration_seconds=min(6, remaining), expires_at=deadline)
                            self.work_time_left = self.timer_engine.remaining_seconds()
                            self._update_time_displays()
                            return

                    self._flow_accumulated_seconds = 0
                    self._protection_buffer = False
                    self.trigger_break()

            elif self.is_running and self.is_break:
                self._clear_flow_activity()
                events = self.timer_engine.tick()
                self._handle_break_tick(events)
            else:
                self._clear_flow_activity()
        finally:
            self._schedule_tick()

    def _reset_after_system_return(self, absence: tuple[float | None, float | None, float] | None = None) -> None:
        """Resolve the interruption on Tk's thread without reviving an old overlay."""
        self._clear_flow_activity()
        preview = self.is_test_break
        if preview:
            self._finish_preview()
        before = self.timer_engine.snapshot_before_absence(absence[0] if absence else None)
        behavior = effective_behavior(self.config)
        required = int(self.config.get("break_time_seconds", int(self.config["break_time_minutes"]) * 60))
        duration = absence[2] if absence and not preview else 0.0
        credit = behavior.get("system_break_credit_enabled", True)
        if self.is_break:
            self._close_break_windows()
        for overlay in tuple(getattr(self, "overlay_windows", ())):
            self._destroy_overlay(overlay)
        self._is_user_afk = False
        self._afk_start_time = None
        self._afk_last_observed_at = None
        self._is_waiting_fullscreen_exit = False
        self._protection_buffer = False
        self.current_high_priority = None
        self._session_started_monotonic = self.timer_engine.clock()

        if self.is_break and before.state == TimerState.BREAK_ACTIVE and credit and absence and not preview:
            remaining = max(0.0, before.remaining_seconds - duration)
            self._quiet_system_break = True
            if remaining == 0:
                self._complete_break()
                return
            self.timer_engine.restore(replace(before, remaining_seconds=remaining))
            self.break_time_left = self.timer_engine.remaining_seconds()
        else:
            self.is_break = False
            self._quiet_system_break = False
            self._break_ready_to_return = False
            self.break_time_left = 0
            if self.is_running and before.state != TimerState.MANUAL_PAUSED:
                can_credit = before.state in {TimerState.WORKING, TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED}
                if credit and can_credit and duration >= required:
                    self.stats.mark_natural_break_completed(required)
                    self._telemetry_event("natural_break_completed", stage="return")
                    self._refresh_stats_labels()
                    self._schedule_support_prompt()
                    milestone = next_unseen_milestone(self.stats.snapshot())
                    if milestone:
                        self._queue_milestone(milestone)
                mode = behavior.get("system_return_mode", "adaptive")
                keep = can_credit and absence is not None and not preview and (
                    mode == "continue" or (mode == "adaptive" and duration < required)
                )
                if keep:
                    self.timer_engine.restore(replace(
                        before, state=TimerState.WORKING, remaining_seconds=max(30.0, before.remaining_seconds),
                    ))
                else:
                    self._status_snoozed = False
                    self._fixed_snooze = False
                    self._flow_accumulated_seconds = 0
                    self._eye_care_elapsed_seconds = 0
                    self.timer_engine.restart_after_system_return(int(self.config["work_time_minutes"]) * 60)
                self.work_time_left = self.timer_engine.remaining_seconds()
                self._reset_notification_tracking(preserve_fired=keep)
            elif self.is_running:
                self.work_time_left = self.timer_engine.remaining_seconds()
            else:
                self._status_snoozed = False
                self._fixed_snooze = False
                self.timer_engine.stop()
                self._manual_pause_since = None
                self.work_time_left = 0
        self._sync_status_buttons()
        self._update_time_displays()

    def _handle_break_tick(self, events: list[TimerEvent]) -> None:
        self.break_time_left = self.timer_engine.remaining_seconds()
        self.update_break_ui()
        self._update_time_displays()
        if TimerEvent.BREAK_DUE in events:
            self._complete_break()

    def _handle_afk_state(self, idle_seconds=_IDLE_NOT_SAMPLED, *, sampled_at: float | None = None) -> bool:
        if self.timer_engine.state == TimerState.BREAK_READY:
            return True
        if not effective_behavior(self.config).get("afk_enabled", True):
            if self.timer_engine.state == TimerState.AFK_PAUSED:
                self.timer_engine.resume_work()
                self._session_started_monotonic = self.timer_engine.clock()
            self._is_user_afk = False
            self._afk_start_time = None
            self._afk_last_observed_at = None
            return False

        idle_sec = get_idle_seconds() if idle_seconds is _IDLE_NOT_SAMPLED else idle_seconds
        waiting = (self.timer_engine.state == TimerState.AFK_PAUSED or
                   (self.timer_engine.state == TimerState.FULLSCREEN_PAUSED and getattr(self, "_is_user_afk", False)))
        if (not isinstance(idle_sec, (int, float)) or isinstance(idle_sec, bool)
                or not math.isfinite(idle_sec) or idle_sec < 0):
            return waiting
        now = self.timer_engine.clock()
        observed_at = now if sampled_at is None else sampled_at
        previous_observation = getattr(self, "_afk_last_observed_at", None)
        if (not math.isfinite(now) or not math.isfinite(observed_at) or observed_at > now
                or (previous_observation is not None and observed_at < previous_observation)):
            # Unknown clock continuity cannot establish a completed natural break.
            self._afk_start_time = None
            self._afk_last_observed_at = None
            return waiting
        last_input_at = observed_at - idle_sec
        threshold_sec = int(effective_behavior(self.config).get("afk_threshold_minutes", 10)) * 60
        if idle_sec >= threshold_sec:
            if self.timer_engine.state == TimerState.FULLSCREEN_PAUSED and not getattr(self, "_is_user_afk", False):
                session_start = now if self._session_started_monotonic is None else self._session_started_monotonic
                self._afk_start_time = max(session_start, last_input_at)
            if self.timer_engine.state == TimerState.WORKING:
                session_start = now if self._session_started_monotonic is None else self._session_started_monotonic
                self._afk_start_time = max(session_start, last_input_at)
                self.timer_engine.pause(TimerState.AFK_PAUSED, effective_at=self._afk_start_time)
            self._afk_last_observed_at = observed_at
            self._is_user_afk = True
            self.work_time_left = self.timer_engine.remaining_seconds()
            self._update_time_displays()
            return True

        fullscreen_afk = self.timer_engine.state == TimerState.FULLSCREEN_PAUSED and getattr(self, "_is_user_afk", False)
        if self.timer_engine.state != TimerState.AFK_PAUSED and not fullscreen_afk:
            self._is_user_afk = False
            self._afk_last_observed_at = None
            return False

        self._is_user_afk = False
        # LASTINPUTINFO identifies the latest input, not UI processing time.
        # Earlier inputs between samples cannot be reconstructed from this API.
        away_duration = max(0.0, last_input_at - float(last_input_at if self._afk_start_time is None else self._afk_start_time))
        self._afk_start_time = None
        self._afk_last_observed_at = None
        required_break = int(self.config.get("break_time_seconds", int(self.config["break_time_minutes"]) * 60))
        if effective_behavior(self.config).get("afk_credit_enabled", True) and away_duration >= required_break:
            self.stats.mark_natural_break_completed(required_break)
            self._telemetry_event("natural_break_completed", stage="return")
            self.work_time_left = int(self.config["work_time_minutes"]) * 60
            self.timer_engine.start_work(self.work_time_left)
            self._reset_notification_tracking()
            self._status_snoozed = False
            self._fixed_snooze = False
            self._is_waiting_fullscreen_exit = False
            self._protection_buffer = False
            self._session_started_monotonic = now
            self._update_time_displays()
            self.show_notification_custom("Naturalna przerwa. Timer pracy zresetowany.")
            self._refresh_stats_labels()
            self._schedule_support_prompt()
            self._refresh_next_result()
            milestone = next_unseen_milestone(self.stats.snapshot())
            if milestone:
                self._queue_milestone(milestone)
            return True

        if fullscreen_afk:
            return False  # The existing fullscreen owner decides when to resume.
        self.timer_engine.resume_work()
        self._session_started_monotonic = self.timer_engine.clock()
        self.work_time_left = self.timer_engine.remaining_seconds()
        self._update_time_displays()
        self._schedule_support_prompt()
        return False

    def _listed_app_has_focus(self) -> bool:
        behavior = effective_behavior(self.config)
        if not behavior.get("protected_apps_enabled", True):
            return False
        disabled = behavior.get("protected_apps_disabled", [])
        enabled = {app.id for app in protected_apps.CATALOG if app.id not in disabled}
        custom = behavior.get("protected_apps_custom", [])
        return bool((enabled or custom) and protected_apps.matches(
            protected_apps.foreground_identity(), enabled, custom
        ))

    def _break_protection(self) -> str | None:
        if self._listed_app_has_focus():
            return "app"
        if effective_behavior(self.config).get("presentation_mode_enabled", True) and is_foreground_window_fullscreen():
            return "presentation"
        return None

    def _handle_fullscreen_pause(self) -> bool:
        if self.timer_engine.state != TimerState.FULLSCREEN_PAUSED:
            return False
        if protection := self._break_protection():
            self._listed_app_deferred = protection == "app" or getattr(self, "_listed_app_deferred", False)
            self.work_time_left = self.timer_engine.remaining_seconds()
            self._update_time_displays()
            return True
        behavior = effective_behavior(self.config)
        protection = behavior.get("presentation_mode_enabled", True) or behavior.get("protected_apps_enabled", True)
        self._is_waiting_fullscreen_exit = False
        remaining = self.timer_engine.remaining_seconds()
        self._protection_buffer = protection and (remaining == 0 or getattr(self, "_protection_buffer", False))
        self.timer_engine.resume_work(delay_seconds=30 if self._protection_buffer else None)
        self._session_started_monotonic = self.timer_engine.clock()
        self.work_time_left = self.timer_engine.remaining_seconds()
        if self._protection_buffer:
            self._fired_notifications = set(getattr(self, "_fired_notifications", ())) | {30}
            if getattr(self, "_listed_app_deferred", False):
                self.show_notification_custom("Przerwa za 30 s. Możesz dokończyć bieżącą czynność.", sound=False)
            else:
                self.show_notification_custom("Powrót z prezentacji. Masz 30 s na zapisanie pracy.")
        self._update_time_displays()
        self._schedule_support_prompt()
        return False

    def _reset_notification_tracking(self, *, preserve_fired: bool = False) -> None:
        """Do not replay consumed alerts when editing an ongoing work block."""
        values = tuple(normalize_notification_times(self.config.get("notifications_seconds_before", []), self.config["work_time_minutes"]))
        self._notification_signature = values
        fired = set(getattr(self, "_fired_notifications", ())) if preserve_fired else set()
        self._fired_notifications = fired | {value for value in values if value >= self.work_time_left}
        if not preserve_fired:
            self._clear_flow_activity()

    def _show_crossed_notification(self, previous: int, current: int) -> None:
        values = tuple(normalize_notification_times(self.config.get("notifications_seconds_before", []), self.config["work_time_minutes"]))
        fired = set(getattr(self, "_fired_notifications", ()))
        if getattr(self, "_notification_signature", values) != values:
            fired.update(value for value in values if value >= previous)
        self._notification_signature = values
        crossed = [value for value in values if current <= value < previous and value not in fired]
        fired.update(crossed)
        self._fired_notifications = fired
        if crossed and current > 0 and not self._listed_app_has_focus():
            self.show_notification(min(crossed))

    def _clear_flow_activity(self, *, keep_grant: bool = False) -> None:
        activity = getattr(self, "_flow_activity", None)
        if activity is not None:
            activity.reset()
        if not keep_grant:
            self._flow_grant_active = False
    def _apply_changed_work_interval(self, previous_work_seconds: int) -> None:
        self._clear_flow_activity(keep_grant=int(self.config["work_time_minutes"]) * 60 == previous_work_seconds)
        if self.is_break:
            return
        seconds = int(self.config["work_time_minutes"]) * 60
        if self.is_running:
            if not getattr(self, "_status_snoozed", False):
                self.timer_engine.change_work_interval(previous_work_seconds, seconds)
            self.work_time_left = self.timer_engine.remaining_seconds()
        else:
            self.work_time_left = seconds
        self._update_time_displays()

    # ---------- Feed / updates ----------
