"""Initial wizard layout uses allocated widths and separate CTk scaling units."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase, mock

import customtkinter as ctk

from breakkeeper.config import validate_config
from breakkeeper.presets import PRESETS
from breakkeeper.ui_palette import install_theme
from breakkeeper.wizard import FirstRunWizard, wizard_window_geometry


class WizardInitialWrappingRegressionTests(TestCase):
    def test_initial_window_clamp_uses_both_scales_and_physical_work_area(self):
        for area in ((0, 0, 1366, 728), (0, 0, 800, 560), (-1366, 20, 0, 748)):
            for widget_scale in (1, 1.25, 1.5, 2):
                for window_scale in (1, 1.25, 1.5, 2):
                    with self.subTest(area=area, widget=widget_scale, window=window_scale):
                        width, height, min_width, min_height, x, y = wizard_window_geometry(area, widget_scale, window_scale)
                        self.assertLessEqual(min_width, width)
                        self.assertLessEqual(min_height, height)
                        self.assertGreaterEqual(x, area[0])
                        self.assertGreaterEqual(y, area[1])
                        self.assertLessEqual(x + round(width * window_scale) + 16, area[2])
                        self.assertLessEqual(y + round(height * window_scale) + 40, area[3])

    def test_real_tk_first_page_wrapping_all_steps_and_footer_fit(self):
        install_theme()
        root = ctk.CTk()
        root.withdraw()
        config = validate_config({})
        before = deepcopy(config)
        app = SimpleNamespace(root=root, config=config, telemetry_enabled_var=ctk.BooleanVar(value=False),
                              change_telemetry_choice=mock.Mock(), show_telemetry_preview=mock.Mock())
        wizard = None
        try:
            for theme in ("Light", "Dark"):
                ctk.set_appearance_mode(theme)
                for area in ((0, 0, 1366, 728), (0, 0, 800, 560)):
                    for widget_scale, window_scale in ((1, 1), (1.25, 1.25), (1.5, 1.5), (2, 2), (1, 2), (2, 1)):
                        ctk.set_widget_scaling(widget_scale)
                        ctk.set_window_scaling(window_scale)
                        with mock.patch.object(FirstRunWizard, "grab_set"), mock.patch.object(FirstRunWizard, "_work_area", return_value=area):
                            wizard = FirstRunWizard(app)
                        wizard.attributes("-alpha", 0)
                        wizard.lower()
                        root.update()
                        for step in (1, 2):
                            wizard.step = step
                            wizard.show_step()
                            root.update()
                            with self.subTest(theme=theme, area=area, widget=widget_scale, window=window_scale, step=step):
                                self.assertLessEqual(wizard.winfo_width() + 16, area[2] - area[0])
                                self.assertLessEqual(wizard.winfo_height() + 40, area[3] - area[1])
                                self.assertEqual(bool(wizard.back_button.winfo_manager()), step == 2)
                                for control in (wizard.footer, wizard.back_button if step == 2 else wizard.progress, wizard.next_button):
                                    x = control.winfo_rootx() - wizard.winfo_rootx()
                                    y = control.winfo_rooty() - wizard.winfo_rooty()
                                    self.assertGreaterEqual(x, 0)
                                    self.assertGreaterEqual(y, 0)
                                    self.assertLessEqual(x + control.winfo_width(), wizard.winfo_width())
                                    self.assertLessEqual(y + control.winfo_height(), wizard.winfo_height())
                                if step == 1:
                                    labels = []
                                    def visit(parent):
                                        for child in parent.winfo_children():
                                            if isinstance(child, ctk.CTkLabel):
                                                labels.append(child)
                                            elif isinstance(child, ctk.CTkFrame):
                                                visit(child)
                                    visit(wizard.container)
                                    titles = [w for w in labels if w.cget("text") in {wizard._rhythm_label(code, p) for code, p in PRESETS.items()}]
                                    self.assertEqual(len(titles), len(PRESETS))
                                    wraps = [w.cget("wraplength") for w in titles]
                                    for title in titles:
                                        cell = title.grid_info()
                                        allocated = int(title.master.grid_bbox(int(cell["column"]), int(cell["row"]))[2] / widget_scale)
                                        self.assertGreater(allocated, 250)
                                        self.assertEqual(title.cget("wraplength"), allocated - 12)
                                        description = next((w for w in title.master.winfo_children()
                                                            if isinstance(w, ctk.CTkLabel) and w is not title), None)
                                        radio = next(w for w in title.master.winfo_children()
                                                     if isinstance(w, ctk.CTkRadioButton))
                                        self.assertEqual(title.cget("anchor"), "w")
                                        if description is not None:
                                            self.assertEqual(description.cget("anchor"), "w")
                                            self.assertEqual(description.cget("justify"), "left")
                                            self.assertEqual(title.winfo_rootx(), description.winfo_rootx())
                                        self.assertLessEqual(abs(title.winfo_rooty() + title.winfo_height() / 2
                                                                 - radio.winfo_rooty() - radio.winfo_height() / 2), 1)
                                    for fraction in (1, 0):
                                        wizard.container._parent_canvas.yview_moveto(fraction)
                                        root.update()
                                        self.assertEqual([w.cget("wraplength") for w in titles], wraps)
                        wizard.destroy()
                        wizard = None
            self.assertEqual(config, before)
        finally:
            if wizard is not None and wizard.winfo_exists():
                wizard.destroy()
            for job in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", job)
            root.destroy()
            ctk.set_widget_scaling(1)
            ctk.set_window_scaling(1)

    def test_installer_choices_remain_preserved_on_final_autorun_step(self):
        install_theme()
        root = ctk.CTk()
        root.withdraw()
        config = validate_config({"onboarding": {"installer_choices_applied": True}})
        before = deepcopy(config)
        wizard = None
        try:
            with mock.patch.object(FirstRunWizard, "grab_set"):
                wizard = FirstRunWizard(SimpleNamespace(root=root, config=config))
            wizard.attributes("-alpha", 0)
            wizard.lower()
            wizard.step = 2
            wizard.show_step()
            root.update()
            texts = [w.cget("text") for w in wizard.container.winfo_children()
                     if isinstance(w, (ctk.CTkLabel, ctk.CTkCheckBox))]
            self.assertTrue(any("Zachowujemy wybór autostartu z instalatora" in text for text in texts))
            self.assertNotIn("Uruchamiaj Przerywnika razem z Windowsem", texts)
            self.assertEqual(wizard.next_button.cget("text"), "Rozpocznij pracę")
            self.assertEqual(config, before)
        finally:
            if wizard is not None and wizard.winfo_exists():
                wizard.destroy()
            for job in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", job)
            root.destroy()

    def test_native_tk_places_initial_window_in_negative_monitor_coordinates(self):
        install_theme()
        root = ctk.CTk()
        root.withdraw()
        wizard = None
        area = (-1366, 20, 0, 748)
        try:
            for scale in (1, 2):
                ctk.set_widget_scaling(scale)
                ctk.set_window_scaling(scale)
                with mock.patch.object(FirstRunWizard, "grab_set"), mock.patch.object(FirstRunWizard, "_work_area", return_value=area):
                    wizard = FirstRunWizard(SimpleNamespace(root=root, config=validate_config({})))
                wizard.attributes("-alpha", 0)
                wizard.lower()
                root.update()
                with self.subTest(scale=scale):
                    # Tk accepts '+-N' for absolute negative coordinates. A '-N'
                    # token would mean an offset from the opposite screen edge.
                    self.assertLess(wizard.winfo_rootx(), 0)
                    self.assertGreaterEqual(wizard.winfo_rootx(), area[0])
                    self.assertGreaterEqual(wizard.winfo_rooty(), area[1])
                    self.assertLessEqual(wizard.winfo_rootx() + wizard.winfo_width(), area[2])
                    self.assertLessEqual(wizard.winfo_rooty() + wizard.winfo_height(), area[3])
                wizard.destroy()
                wizard = None
        finally:
            if wizard is not None and wizard.winfo_exists():
                wizard.destroy()
            for job in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", job)
            root.destroy()
            ctk.set_widget_scaling(1)
            ctk.set_window_scaling(1)
