# Polityka bezpieczeństwa Przerywnika

## Zgłaszanie podatności

Nie publikuj szczegółów niezałatanej podatności w issue, komentarzu ani social media. Wyślij prywatne zgłoszenie kanałem kontaktowym wskazanym na `https://eplecy.pl/przerywnik` z tematem `Bezpieczeństwo Przerywnika`.

Podaj, jeśli to bezpieczne:

- wersję aplikacji, kanał i SHA-256 pliku;
- wersję Windows;
- kroki reprodukcji i wpływ;
- log bez danych, których nie chcesz udostępniać;
- proponowany termin skoordynowanego ujawnienia.

Nie dołączaj haseł, kluczy prywatnych, plików PFX ani danych innych osób.

## Zakres

W zakresie są:

- aplikacja Przerywnik i installer;
- proces build/publish, manifest aktualizacji i publiczne payloady;
- landing i bezpośredni download Przerywnika;
- możliwość wykonania kodu, traversal, downgrade, spoofing wydawcy, obejście allowlisty, niezamierzone wysłanie danych lub trwała utrata danych lokalnych.

Problemy z treścią strony niezwiązane z bezpieczeństwem, sugestie funkcji i support używają zwykłego kanału kontaktowego.

## Oczekiwany proces

1. Potwierdzenie odbioru: cel operacyjny 3 dni robocze.
2. Wstępna triage: cel 7 dni roboczych.
3. Krytyczny problem wykonania kodu, podpisu lub publicznego artefaktu: natychmiastowe wstrzymanie manifestu/downloadu, zachowanie dowodów i rotacja/odwołanie klucza, jeśli dotyczy.
4. Poprawka otrzymuje nową wersję i nowy SHA; istniejący plik nie jest nadpisywany pod tą samą wersją.
5. Publikacja następuje dopiero po ponownym buildzie, podpisie, testach i live verification.

Terminy są celami procesu, nie umownym SLA.

## Runbook incydentu wydania

- Odłącz publiczny direct download przez fail-closed kontrakt manifestu; nie usuwaj dowodów.
- Wyczyść cache landing/feed/brand/update i potwierdź kontrolowany brak pliku w checkerze.
- Zapisz commit, URL, czas, hash, status podpisu i logi serwera.
- Jeżeli klucz podpisujący mógł wyciec, wstrzymaj wszystkie release’y, uruchom procedurę odwołania certyfikatu i poinformuj wystawcę.
- Jeżeli host/payload został przejęty, rotuj poświadczenia poza repo i sprawdź historię publikacji.
- Przygotuj komunikat dla użytkowników z wersjami/hashami objętymi incydentem i bezpieczną instrukcją.
- Wydaj wersję wyższą; stable nigdy nie cofa wersji.

## Zaufanie wydania

Oficjalny publiczny stable musi mieć:

- Authenticode wydawcy i RFC 3161 timestamp;
- pozytywną weryfikację SignTool po zbudowaniu i po przygotowaniu publish packa;
- publiczny SHA-256, SBOM i third-party notices;
- clean-Windows acceptance tego samego SHA;
- `ready=true` z produkcyjnego public contract checkera.

Pierwszy publiczny prerelease open source może być udostępniony na GitHub Releases z wyraźnym statusem braku Authenticode. Oficjalny kanał aktualizacji stabilnej pozostaje na ostatnim odebranym wydaniu.

## Wspierane wersje

Informacje o wydaniu i minimalnej obsługiwanej wersji są publikowane w manifeście i notach wydań. Wersje beta służą do prób przed wydaniem stabilnym.
