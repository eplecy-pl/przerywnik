"""Short-lived, non-modal notifications for the Windows tray."""
from datetime import date
import tkinter as tk

import customtkinter as ctk

from . import window_placement as placement
from .ui_palette import COLORS
from .timer_engine import TimerState


def defer_for_activity(app) -> bool:
    """Keep every nonessential notice out of breaks, presentations, and lock-away time."""
    if (getattr(app, "_closing", False) or getattr(app, "_updating", False)
            or getattr(app, "is_break", False)):
        return True
    timer = getattr(app, "timer_engine", None)
    if timer is not None and timer.state in (TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED):
        return True
    continuity = getattr(app, "_runtime_continuity", None)
    if continuity is not None and getattr(continuity, "away", False):
        return True
    protection = getattr(app, "_break_protection", None)
    if protection is not None and hasattr(app, "config"):
        try:
            if protection():
                return True
        except Exception:
            # Unknown foreground state is not a reason to interrupt someone.
            return True
    try:
        from .win_utils import get_idle_seconds
        idle = get_idle_seconds()
        if idle is None or idle >= 60:
            return True
    except Exception:
        return True
    return False


def due(stats, key, days, today=None):
    if stats.get(key + "_done"):
        return False
    try:
        last = date.fromisoformat(stats.get(key + "_date", ""))
    except (ValueError, TypeError):
        return True
    return ((today or date.today()) - last).days >= days


def show_bubble(root, heading, body, action, callback, dismissed, seconds=15):
    """Use one plain Tk surface, without a second event loop or animation timer."""
    mode = int(ctk.get_appearance_mode() == "Dark")
    bg = COLORS["surface"][mode]
    scale = ctk.ScalingTracker.get_widget_scaling(root)
    win = tk.Toplevel(root, bg=bg, borderwidth=0, highlightthickness=1,
                      highlightbackground=COLORS["border"][mode])
    win.withdraw()
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    pad = round(14 * scale)
    width = min(root.winfo_screenwidth() - 6 * pad, round(310 * scale))

    def close(activate=False):
        if not win.winfo_exists():
            return
        if timeout is not None:
            win.after_cancel(timeout)
        win.destroy()
        dismissed()
        if activate:
            callback()

    def set_hidden(hidden):
        nonlocal timeout
        if hidden and timeout is not None:
            win.after_cancel(timeout)
            timeout = None
            win.withdraw()
        elif not hidden and timeout is None:
            timeout = win.after(seconds * 1000, close)
            win.deiconify()

    close.set_hidden = set_hidden

    def label(text, size, color, bold=False):
        return tk.Label(win, text=text, bg=bg, fg=COLORS[color][mode],
                        cursor="hand2", anchor="w", justify="left", wraplength=width,
                        font=("Segoe UI", -round(size * scale), "bold" if bold else "normal"))

    cancel = tk.Button(win, text="×", command=close, relief="flat", bg=bg,
                       fg=COLORS["muted"][mode], font=("Segoe UI", -round(18 * scale)),
                       cursor="hand2", borderwidth=0, padx=6, pady=0)
    cancel.pack(side="right", anchor="n", padx=4, pady=4)
    for widget, margin in ((label(heading, 14, "accent_text", True), (pad, 2)),
                           (label(body, 15, "text"), (2, 4)),
                           (label(action + "  →", 14, "accent_text", True), (4, pad))):
        widget.pack(fill="x", padx=(pad, 0), pady=margin)
        widget.bind("<ButtonRelease-1>", lambda event: close(True))
    win.bind("<Escape>", lambda event: close())
    win.bind("<Return>", lambda event: close(True))
    win.update_idletasks()
    work = next((area.work for area in placement.get_work_areas() if area.primary), None)
    x = (work.right if work else root.winfo_screenwidth()) - win.winfo_reqwidth() - pad
    y = (work.bottom if work else root.winfo_screenheight()) - win.winfo_reqheight() - pad
    win.geometry(f"+{max(0, x)}+{max(0, y)}")
    timeout = win.after(seconds * 1000, close)
    placement.prepare_notification_window(win.winfo_id())
    win.deiconify()
    return close
