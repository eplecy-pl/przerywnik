from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.update_dialog import UpdateDialog


class UpdateDialogRecoveryTests(unittest.TestCase):
    def test_failed_handoff_resumes_exactly_once_without_replaying_an_old_timer(self) -> None:
        now = [100.0]
        engine = TimerEngine(clock=lambda: now[0])
        engine.start_work(20)
        now[0] += 2.75
        dialog = object.__new__(UpdateDialog)
        dialog.previous_timer = engine.snapshot()
        engine.stop()
        dialog.app = SimpleNamespace(
            timer_engine=engine, _updating=True,
            _sync_status_buttons=mock.Mock(), _update_time_displays=mock.Mock(),
        )
        dialog.action = mock.Mock()
        dialog.cancel_button = mock.Mock()
        now[0] += 12
        dialog._restore()
        self.assertEqual(engine.state, TimerState.WORKING)
        self.assertEqual(engine.snapshot().remaining_seconds, 17.25)
        self.assertFalse(dialog.app._updating)
        self.assertIsNone(dialog.previous_timer)
        now[0] += 3.5
        dialog._restore()  # A later download error must not replay the snapshot.
        self.assertEqual(engine.snapshot().remaining_seconds, 13.75)


@unittest.skipUnless(os.name == "nt", "real Tk geometry smoke requires Windows")
class RealTkUpdateDialogLayoutTests(unittest.TestCase):
    def test_long_notes_keep_manual_and_later_buttons_visible_at_100_and_200_percent(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        qa_root = repo_root / ".runtime" / "tests"
        qa_root.mkdir(parents=True, exist_ok=True)
        script = textwrap.dedent(
            r'''
            import json, os, socket, sys
            from pathlib import Path

            scale = float(sys.argv[1])
            repo_root = Path(sys.argv[2]).resolve()
            sys.path.insert(0, str(repo_root))
            try:
                import customtkinter as ctk
                import tkinter
                from types import SimpleNamespace
                from breakkeeper.update_checker import UpdateInfo
                import breakkeeper.update_dialog as update_dialog
                ctk.set_widget_scaling(scale)
                socket.socket.connect = lambda *a, **k: (_ for _ in ()).throw(
                    AssertionError("network connect attempted")
                )
                socket.create_connection = lambda *a, **k: (_ for _ in ()).throw(
                    AssertionError("network attempted")
                )
                root = ctk.CTk()
                root.attributes("-alpha", 0.0)
                root.geometry("1x1+0+0")
                opened = []
                app = SimpleNamespace(root=root, _closing=False, _open_link_safe=opened.append)
                info = UpdateInfo(
                    version="1.0.0-beta.10", channel="beta", severity="recommended",
                    published_at="", release_notes=("Poprawki dzialania.\n" * 100)[:1200],
                    download_url="https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup-1.0.0-beta.10.exe",
                    sha256="a" * 64, min_supported_version="0.0.0", package_type="installer",
                    release_pack_id="przerywnik-beta-windows-x64-1.0.0-beta.10", size_bytes=1234,
                )
                update_dialog.load_publishers = lambda: ()
                dialog = update_dialog.UpdateDialog(app, info)
                dialog.window.attributes("-alpha", 0.0)
                dialog.window.geometry(f"{round(500 * scale)}x{round(420 * scale)}+30+30")
                root.update_idletasks()
                root.update()
                dialog.window.update_idletasks()
                root.update()

                def descendants(widget):
                    result = []
                    for child in widget.winfo_children():
                        result.append(child)
                        result.extend(descendants(child))
                    return result

                def bounds(widget):
                    return (
                        widget.winfo_rootx() - dialog.window.winfo_rootx(),
                        widget.winfo_rooty() - dialog.window.winfo_rooty(),
                        widget.winfo_width(), widget.winfo_height(),
                    )

                buttons = [widget for widget in descendants(dialog.window)
                           if isinstance(widget, ctk.CTkButton)
                           and widget not in (dialog.action, dialog.cancel_button)]
                assert len(buttons) == 1, f"expected one manual-download button, got {len(buttons)}"
                manual = buttons[0]
                width, height = dialog.window.winfo_width(), dialog.window.winfo_height()
                assert dialog.window.winfo_ismapped(), "dialog must be mapped for geometry checks"
                assert width >= 500 and height >= 420, (width, height)
                for label, button in (("manual", manual), ("later", dialog.cancel_button)):
                    x, y, w, h = bounds(button)
                    assert button.winfo_ismapped(), f"{label} button is not mapped"
                    assert w > 0 and h > 0, (label, w, h)
                    assert x >= 0 and y >= 0 and x + w <= width and y + h <= height, (
                        label, bounds(button), width, height,
                    )
                assert dialog.action.cget("state") == "disabled", "in-app action must remain disabled without publisher policy"
                manual.invoke()
                expected = info.download_url
                assert opened == [expected], (opened, expected)
                print(json.dumps({"scale": scale, "size": [width, height],
                                  "manual": bounds(manual), "later": bounds(dialog.cancel_button),
                                  "manual_url_exact": opened[0] == expected}, ensure_ascii=False))
            except tkinter.TclError as exc:
                if "root" not in locals():
                    print(json.dumps({"skip": "Tk unavailable: " + str(exc)}))
                    raise SystemExit(77)
                raise
            finally:
                if "root" in locals():
                    root.destroy()
            '''
        )

        for scale in (1.0, 2.0):
            # TEST_TEMP_OK: the framework owns this unique directory under
            # the resolved application test root; no existing profile is used.
            with self.subTest(scale=scale), tempfile.TemporaryDirectory(
                prefix="update-dialog-layout-", dir=qa_root
            ) as temp_dir:
                isolated = Path(temp_dir)
                env = os.environ.copy()
                for key in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
                    value = isolated / key.lower()
                    value.mkdir(parents=True, exist_ok=True)
                    env[key] = str(value)
                result = subprocess.run(
                    [sys.executable, "-B", "-c", script, str(scale), str(repo_root)],
                    cwd=repo_root, env=env, capture_output=True, text=True, timeout=45,
                )
                if result.returncode == 77:
                    self.skipTest(result.stdout.strip() or "Tk display unavailable")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                payload = json.loads(result.stdout.strip().splitlines()[-1])
                self.assertEqual(payload["scale"], scale)
                self.assertTrue(payload["manual_url_exact"])


if __name__ == "__main__":
    unittest.main()
