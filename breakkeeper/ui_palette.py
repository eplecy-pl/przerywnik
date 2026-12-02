"""Semantic colors for readable controls and text in both appearance modes."""
import customtkinter as ctk
COLORS = {
    "background": ("#f5f7f8", "#171c23"),
    "surface": ("#ffffff", "#222a33"),
    "text": ("#17212b", "#f4f6f8"),
    "muted": ("#4b5865", "#c4cdd6"),
    "accent_text": ("#166534", "#a1edbc"),
    "action": ("#166534", "#258348"),
    "action_hover": ("#114b27", "#258348"),
    "action_text": ("#ffffff", "#ffffff"),
    "border": ("#64717e", "#98a6b5"),
    "secondary": ("#344454", "#5a758e"),
    "focus": ("#000000", "#ffffff"),
    "error": ("#a6192e", "#ffafbb"),
    "warning": ("#784900", "#ffda91"),
    "switch_off": ("#b8606b", "#a6535d"),
    "switch_on": ("#258348", "#258348"),
    "switch_thumb": ("#17212b", "#ffffff"),
}

def display_text(value):
    return str(value).replace("\u2013", "-").replace("\u2014", "-")

def install_theme():
    ctk.set_default_color_theme("blue")
    theme = ctk.ThemeManager.theme
    for name, values in theme.items():
        if not isinstance(values, dict):
            continue
        for key in ("text_color", "placeholder_text_color", "text_color_disabled"):
            if key in values:
                values[key] = COLORS["muted" if key != "text_color" else "text"]
        if "border_color" in values:
            values["border_color"] = COLORS["border"]
        if "hover_color" in values:
            values["hover_color"] = COLORS["action_hover"]
        if "progress_color" in values:
            values["progress_color"] = COLORS["action"]
    for name in ("CTk", "CTkToplevel"):
        theme[name]["fg_color"] = COLORS["background"]
    theme["CTkFrame"].update(fg_color=COLORS["surface"], top_fg_color=COLORS["surface"])
    for name in ("CTkButton", "CTkOptionMenu", "CTkComboBox"):
        theme[name].update(fg_color=COLORS["action"], text_color=COLORS["action_text"])
        if "text_color_disabled" in theme[name]:
            theme[name]["text_color_disabled"] = COLORS["action_text"]
        for key in ("button_color", "button_hover_color"):
            if key in theme[name]:
                theme[name][key] = COLORS["action_hover"]
    for name in ("CTkEntry", "CTkTextbox", "DropdownMenu"):
        theme[name]["fg_color"] = COLORS["surface"]
    for name in ("CTkCheckBox", "CTkRadioButton"):
        theme[name]["fg_color"] = COLORS["action"]
    theme["CTkProgressBar"].update(fg_color=COLORS["background"], border_width=1, border_color=COLORS["border"], progress_color=COLORS["action"])
    theme["CTkScrollbar"].update(button_color=COLORS["border"], button_hover_color=COLORS["focus"])
    theme["DropdownMenu"]["hover_color"] = ("#dce5dc", "#334637")
    theme["CTkSwitch"].update(fg_color=COLORS["switch_off"], progress_color=COLORS["switch_on"],
                            button_color=COLORS["switch_thumb"], button_hover_color=COLORS["switch_thumb"])
    for name in ("CTkSegmentedButton",):
        theme[name].update(fg_color=COLORS["secondary"], selected_color=COLORS["action"], selected_hover_color=COLORS["action_hover"], unselected_color=COLORS["secondary"], unselected_hover_color=COLORS["action_hover"], text_color=COLORS["action_text"])


def navigation_focus_allowed(widget):
    """Mapped controls behind a warmup cover are not interactive views."""
    # A takefocus command returning true overrides Tk's usual visibility test.
    # Check the original control before walking its staging ancestors.
    if not widget.winfo_viewable():
        return False
    while widget is not None:
        if getattr(widget, "_breakkeeper_prepaint_hidden", False):
            return False
        widget = getattr(widget, "master", None)
    return True


def defer_owned_scrollbar_flush(widget):
    """Let Tk paint our panel scrollbars without a reentrant idle-queue drain."""
    # Pinned CustomTkinter 6.0.0 CTkScrollbar._draw ends with an unconditional
    # canvas.update_idletasks(). It computes no subsequent geometry or color;
    # the normal Tk loop paints the already updated canvas. Change only these
    # owned canvas instances, never Tk/the vendor class or its input handlers.
    for name in ("_scrollbar", "_x_scrollbar", "_y_scrollbar"):
        scrollbar = getattr(widget, name, None)
        if isinstance(scrollbar, ctk.CTkScrollbar):
            canvas = scrollbar._canvas
            if not getattr(canvas, "_breakkeeper_deferred_idle", False):
                canvas.update_idletasks = lambda: None
                canvas._breakkeeper_deferred_idle = True


def enable_keyboard_navigation(parent):
    """CustomTkinter controls need a focusable canvas and explicit activation."""
    controls = (ctk.CTkButton, ctk.CTkCheckBox, ctk.CTkRadioButton, ctk.CTkSwitch, ctk.CTkOptionMenu)
    for widget in parent.winfo_children():
        if isinstance(widget, controls):
            if getattr(widget, "_breakkeeper_navigation_ready", False):
                continue
            widget._breakkeeper_navigation_ready = True
            canvas = widget._canvas
            canvas.configure(takefocus=lambda *_args, widget=widget: navigation_focus_allowed(widget), highlightthickness=0, highlightcolor=widget._apply_appearance_mode(COLORS["focus"]), highlightbackground=widget._apply_appearance_mode(COLORS["surface"]))
            canvas.bind("<FocusIn>", lambda _event, canvas=canvas, widget=widget: canvas.configure(highlightthickness=2, highlightcolor=widget._apply_appearance_mode(COLORS["focus"]), highlightbackground=widget._apply_appearance_mode(COLORS["surface"])))
            canvas.bind("<FocusOut>", lambda _event, canvas=canvas: canvas.configure(highlightthickness=0))
            callback = getattr(widget, "invoke", None) or getattr(widget, "toggle", None) or getattr(widget, "_open_dropdown_menu", None)
            if callback:
                def activate(_event, callback=callback):
                    callback()
                    return "break"
                canvas.bind("<Return>", activate)
                canvas.bind("<space>", activate)
        elif isinstance(widget, (ctk.CTkFrame, ctk.CTkScrollableFrame, ctk.CTkTabview, ctk.CTkSegmentedButton)):
            enable_keyboard_navigation(widget)
