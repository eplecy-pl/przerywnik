# Profile wydania (Release Profiles) — Przerywnik / BreakKeeper

Ten katalog zawiera immutable inputs tożsamości i brandingu różnych wydań aplikacji.

## Zasada działania
Aplikacja współdzieli jeden rdzeń kodu (`breakkeeper`). Builder ładuje wskazany profil, wstrzykuje numer konkretnego wydania i pakuje wynik do hermetycznego katalogu roboczego. Nie nadpisuje śledzonego `brand_profile.yaml`.

## Dostępne profile
- **`pl-przerywnik.yaml`** — Aktywny profil dla polskiego wydania pod nazwą **Przerywnik**. Domyślnym językiem interfejsu jest polski (`pl`).
- **`en-breakkeeper.yaml`** (Przyszły) — Planowany profil dla wydania międzynarodowego pod nazwą **BreakKeeper** z domyślnym językiem angielskim (`en`).

## Użycie w procesie budowania
Użyj `scripts/build_release.py --profile pl-przerywnik`. `app_version` nie jest edytowalnym faktem profilu: ownerem jest wersja pakietu i parametr buildera. Zdalny lub lokalny profil użytkownika nie może zmienić tożsamości wersji runtime.
