# Przerywnik

Przerywnik is a free Windows app that reminds you to take regular breaks from your computer. It runs in the system tray, lets you choose a work and break rhythm, postpone a break, and protect selected applications while they are in the foreground. Settings and statistics are stored locally. The app interface is currently in Polish.

[Polski](README.md) · [Website](https://eplecy.pl/przerywnik/) · [User guide in Polish](docs/INSTRUKCJA-UZYTKOWNIKA.md) · [Security](SECURITY.md)

The optional full-screen break in 1.2.1 covers the monitors while the active app keeps focus, mouse and keyboard input. Press **Ctrl+Alt+Shift+F11** to postpone the break and uncover the desktop. Setup offers light and dark themes. The app can show a one-time GitHub star invitation in Statistics after five completed breaks and a separate checklist and newsletter invitation in Status after ten. [Downloads and release notes](https://github.com/eplecy-pl/przerywnik/releases)

Examples of a full-screen break from version 1.0.8. [Countdown](docs/assets/przerywnik-ekran-przerwy-odliczanie-00-56.png) · [End of break](docs/assets/przerywnik-ekran-przerwy-zakonczona.png)

## Run from source

On Windows 10 or 11 x64, install CPython 3.14.8 x64. From the application directory in PowerShell:

```powershell
py -3.14 -m venv .runtime/venv-py3148
$przerywnikPython = ".runtime/venv-py3148/Scripts/python.exe"
& $przerywnikPython -m pip install --require-hashes -r requirements-lock.txt
./run_przerywnik.bat
```

Run `./run_tests.bat` in a Windows desktop session with Tk available. The runner uses a separate process and temporary profile. You can select modules, for example `./run_tests.bat -q test_core test_system_absence test_protected_apps`.

## Build a local Windows package

Install [Inno Setup 7](https://jrsoftware.org/isdl.php) and use the environment above:

```powershell
& $przerywnikPython -m pip install PyInstaller==6.22.3
& $przerywnikPython scripts/build_release.py --version 1.2.0-beta.1 --channel beta --build-exe --build-installer --output-dir dist/local
```

If the compiler is not found, add `--iscc-path "C:/path/to/ISCC.exe"`. Omit `--build-installer` to build the portable variant without Inno Setup. The output includes SHA-256 checksums and an SBOM. This local beta does not require the publisher's private keys and does not publish an update.

## Privacy and licence

Settings, statistics and other app data are stored on your computer. Update checks and optional online features use the network; see the [Polish user guide](docs/INSTRUKCJA-UZYTKOWNIKA.md) for the applicable controls.

The code is licensed under [GNU GPL-3.0-only](LICENSE.txt). [Trademark policy](TRADEMARKS.md) covers use of the name and marks; [third-party notices](THIRD_PARTY_NOTICES.md) list component licences. Report security issues through the private channel in [SECURITY.md](SECURITY.md).
