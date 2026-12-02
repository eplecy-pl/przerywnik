"""Run the project suite in a child with disposable, external user directories."""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import uuid

APP = Path(__file__).resolve().parents[1]
PYTHON = APP / ".runtime" / "venv-py3148" / "Scripts" / "python.exe"
SITE_PACKAGES = APP / ".runtime" / "venv-py3148" / "Lib" / "site-packages"
REPO = next((parent for parent in APP.parents if (parent / ".git").exists()), APP)

_CHILD = """
import os
import sys
import unittest
from pathlib import Path
app = Path(sys.argv[1])
pattern = sys.argv[2]
verbosity = int(sys.argv[3])
targets = sys.argv[4:]
os.chdir(app)
suite = (unittest.defaultTestLoader.loadTestsFromNames(targets) if targets else
         unittest.defaultTestLoader.discover(start_dir='tests', pattern=pattern))
count = suite.countTestCases()
if count == 0:
    print('Nie znaleziono testów. Wynik nie jest zaliczeniem.', file=sys.stderr)
    raise SystemExit(2)
result = unittest.TextTestRunner(verbosity=verbosity).run(suite)
if result.testsRun == len(result.skipped):
    print('Wszystkie testy zostały pominięte. Wynik nie jest zaliczeniem.', file=sys.stderr)
    raise SystemExit(2)
raise SystemExit(0 if result.wasSuccessful() else 1)
"""


def _os_temp_parent() -> Path:
    if os.name != "nt":
        return Path(tempfile.gettempdir())
    # Read the OS known folder, never an inherited test override of TEMP/APPDATA.
    class GUID(ctypes.Structure):
        _fields_ = [("data", ctypes.c_ubyte * 16)]
    folder = GUID((ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID("f1b32785-6fba-4fcf-9d55-7b8e7f157091").bytes_le))
    path = ctypes.c_wchar_p()
    shell = ctypes.WinDLL("shell32")
    get_folder = shell.SHGetKnownFolderPath
    get_folder.argtypes = [ctypes.POINTER(GUID), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    get_folder.restype = ctypes.c_long
    if get_folder(ctypes.byref(folder), 0, None, ctypes.byref(path)) != 0:
        raise OSError("Nie można ustalić systemowego katalogu tymczasowego.")
    try:
        return Path(path.value) / "Temp"
    finally:
        free = ctypes.WinDLL("ole32").CoTaskMemFree
        free.argtypes = [ctypes.c_void_p]
        free(path)


def _external_plain_directory(path: Path) -> Path:
    absolute = Path(os.path.abspath(path))
    if absolute.is_relative_to(REPO) or any(part.casefold() == ".runtime" for part in absolute.parts):
        raise OSError("Testy wymagają katalogu tymczasowego poza repo i runtime.")
    for component in [*reversed(absolute.parents), absolute]:
        details = component.lstat()
        if stat.S_ISLNK(details.st_mode) or getattr(details, "st_file_attributes", 0) & 0x400:
            raise OSError("Katalog tymczasowy nie może zawierać dowiązań ani junction.")
    if not absolute.is_dir():
        raise OSError("Systemowy katalog tymczasowy nie istnieje.")
    return absolute


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Testy Przerywnika w osobnym procesie i prywatnym, tymczasowym profilu poza repo.")
    parser.add_argument("--pattern", default="test*.py", help="Wzorzec nazw testów; domyślnie wszystkie test*.py")
    parser.add_argument("-v", "--verbose", action="store_const", const=2, dest="verbosity", default=2, help="Pokaż wynik każdego testu (domyślnie)")
    parser.add_argument("-q", "--quiet", action="store_const", const=0, dest="verbosity", help="Pokaż końcowy wynik unittest")
    parser.add_argument("tests", nargs="*", help="Opcjonalne moduły, klasy lub metody, np. tests.test_release_signatures.ReleaseSignaturesTests.test_roundtrip_and_rotation")
    parser.add_argument("--preview", action="store_true", help="Pokaż konfigurację bez tworzenia katalogów i uruchamiania testów")
    args = parser.parse_args(argv)
    if not args.pattern or any(char in args.pattern for char in "/\\\x00"):
        parser.error("Wzorzec może zawierać nazwę pliku, bez ścieżki.")
    if any(re.fullmatch(r"(?:tests\.)?test_[A-Za-z0-9_]+(?:\.[A-Za-z_][A-Za-z0-9_]*)*", name) is None for name in args.tests):
        parser.error("Podaj moduł test_*, opcjonalnie klasę i metodę, bez ścieżek plików.")
    try:
        parent = _external_plain_directory(_os_temp_parent())
        if not PYTHON.is_file() or not SITE_PACKAGES.is_dir():
            raise OSError("Brak istniejącego środowiska projektu. Sprawdź README.md.")
        if args.preview:
            print(json.dumps({"python": str(PYTHON), "flags": ["-B", "-S"],
                "cwd": str(APP), "suite": {"start": "tests", "pattern": args.pattern, "verbosity": args.verbosity, "targets": args.tests},
                "temporary_parent": str(parent), "isolated_variables": ["LOCALAPPDATA", "APPDATA", "TEMP", "TMP"],
                "runs_tests": False, "creates_files": False}, ensure_ascii=False, indent=2))
            return 0
        # TEST_TEMP_OK: tempfile owns only this invocation's unique test tree.
        # Python 3.14's mode-0700 Windows directory restricts access to its owner.
        with tempfile.TemporaryDirectory(prefix="przerywnik-tests-", dir=parent) as temporary:
            root = _external_plain_directory(Path(temporary))
            directories = {"LOCALAPPDATA": root / "local", "APPDATA": root / "roaming", "TEMP": root / "temp", "TMP": root / "temp"}
            for directory in set(directories.values()):
                directory.mkdir(mode=0o700)
            env = os.environ.copy()
            env.update({key: str(value) for key, value in directories.items()})
            env["PYTHONPATH"] = os.pathsep.join(map(str, (APP, APP / "tests", SITE_PACKAGES)))
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            return subprocess.run([str(PYTHON), "-B", "-S", "-c", _CHILD, str(APP), args.pattern,
                                   str(args.verbosity), *args.tests], cwd=APP, env=env).returncode
    except OSError:
        print("Nie uruchomiono testów lub nie zamknięto ich katalogu tymczasowego. Sprawdź środowisko projektu oraz dostęp do systemowego Temp poza repo.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
