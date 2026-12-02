# Komponenty zewnętrzne Przerywnika

Kod Przerywnika jest udostępniany na warunkach GNU GPL w wersji 3. Poniższe komponenty zachowują własne licencje i noty.

| Komponent | Wersja | Licencja | Projekt |
|---|---:|---|---|
| colorama | 0.4.6 | BSD-3-Clause | <https://github.com/tartley/colorama> |
| CustomTkinter | 6.0.0 | CC0-1.0 | <https://customtkinter.tomschimansky.com/> |
| darkdetect | 0.8.0 | BSD-3-Clause | <https://github.com/albertosottile/darkdetect> |
| packaging | 26.2 | Apache-2.0 lub BSD-2-Clause | <https://github.com/pypa/packaging> |
| Pillow | 12.3.0 | HPND | <https://python-pillow.org/> |
| PyYAML | 6.0.3 | MIT | <https://pyyaml.org/> |
| qrcode | 8.2 | BSD-3-Clause | <https://github.com/lincolnloop/python-qrcode> |
| screeninfo | 0.8.1 | MIT | <https://github.com/rr-/screeninfo> |
| truststore | 0.10.4 | MIT | <https://github.com/sethmlarson/truststore> |

Pakiety Windows budujemy przez [PyInstaller](https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt), którego licencja zawiera wyjątek dla dystrybuowanych aplikacji. Instalator powstaje przez [Inno Setup](https://github.com/jrsoftware/issrc/blob/main/license.txt) i zawiera jego kod uruchomieniowy na warunkach producenta.

Pełne teksty licencji znalezione w zainstalowanych dystrybucjach są automatycznie dołączane do paczki release w folderze `third_party_licenses/`. SBOM zapisuje dokładne wersje, źródła i hash metadanych każdej paczki. Zasobnik systemowy jest implementacją własną opartą na API Windows i nie wymaga już komponentu LGPL.

Podpisy wydań korzystają z PyCA cryptography 50.0.2 (Apache-2.0 lub BSD-3-Clause, https://cryptography.io/), cffi 2.1.1 (MIT, https://cffi.readthedocs.io/) oraz pycparser 3.11 (BSD-3-Clause, https://github.com/eliben/pycparser). Koła cryptography zawierają OpenSSL (Apache-2.0); dołączane pliki licencji dystrybucji obejmują jego noty.
