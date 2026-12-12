# Przerywnik

**Wersja 1.3.0** · [Nowe funkcje i ustawienia](docs/ZMIANY-UZYTKOWNIKA.md)

Przerywnik przypomina o regularnych przerwach od komputera. Działa w zasobniku Windows. Pozwala dobrać rytm pracy, odroczyć przerwę i chronić wybrane aplikacje, gdy są na pierwszym planie. Ustawienia i statystyki zapisuje lokalnie.

[Pobieranie i zmiany w wydaniach](https://github.com/eplecy-pl/przerywnik/releases) · [Strona Przerywnika](https://eplecy.pl/przerywnik/) · [Instrukcja użytkownika](docs/INSTRUKCJA-UZYTKOWNIKA.md) · [Zgłoszenia bezpieczeństwa](SECURITY.md)

Kod jest na licencji [GNU GPL-3.0-only](LICENSE.txt). [Zasady marki](TRADEMARKS.md) opisują używanie nazwy i znaków w dystrybucjach. [Noty zewnętrznych komponentów](THIRD_PARTY_NOTICES.md) wymieniają ich licencje.

[English documentation](README.en.md)

## Uruchomienie ze źródeł i testy

Na Windows x64 zainstaluj CPython 3.14.8 x64. W PowerShell w katalogu repozytorium wykonaj:

```powershell
py -3.14 -m venv .runtime/venv-py3148
$python = ".runtime/venv-py3148/Scripts/python.exe"
& $python -m pip install --require-hashes -r requirements-lock.txt
./run_przerywnik.bat
```

`./run_tests.bat` uruchamia testy w osobnym procesie i tymczasowym profilu. Uruchom pakiet testów na sesji Windows z pulpitem Tk. Możesz wskazać moduły, np. `./run_tests.bat -q test_core test_system_absence test_protected_apps`.

## Lokalna paczka Windows

Zainstaluj [Inno Setup 7](https://jrsoftware.org/isdl.php). Polecenia poniżej budują lokalnego kandydata z wersją testową.

```powershell
$python = ".runtime/venv-py3148/Scripts/python.exe"
& $python -m pip install PyInstaller==6.22.3
& $python scripts/build_release.py --version 1.2.0-beta.1 --channel beta --build-exe --build-installer --output-dir dist/local
```

Jeśli kompilator nie zostanie wykryty, wskaż go przez `--iscc-path "C:/ścieżka/ISCC.exe"`. Bez Inno Setup można zbudować wariant portable, pomijając `--build-installer`. Wyniki obejmują sumy SHA-256 i wykaz zależności SBOM. Build testowy działa bez sekretów operatora i nie przełącza publicznego kanału aktualizacji.

## Prywatność

Przerywnik sprawdza aktualizacje przez internet. Od wersji 1.2.0 aplikacja nie zbiera ani nie wysyła podsumowań diagnostycznych. Instrukcja opisuje sposób usunięcia wcześniej wysłanych podsumowań. Dane lokalne i ustawienia pozostają na komputerze.

Zmiany i zgłoszenia błędów możesz proponować w GitHub. Do zgłoszenia dołącz wersję Windows, wersję aplikacji i kroki odtworzenia. Wrażliwe informacje przekaż prywatnym kanałem z polityki bezpieczeństwa.
