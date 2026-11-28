# Monitor biletów „Piękna Zośka” (Teatr Wybrzeże)

Narzędzie sprawdza oficjalny system sprzedaży [bilety.teatrwybrzeze.pl](https://bilety.teatrwybrzeze.pl/) i wysyła powiadomienie push przez [ntfy](https://ntfy.sh):

- **„są bilety!”** — gdy na termin wcześniej wyprzedany (albo z 1 wolnym miejscem) wrócą **potwierdzone co najmniej 2 wolne miejsca**; jedno powiadomienie na każde takie przejście,
- **„nowy termin”** — gdy teatr opublikuje nowy termin spektaklu,
- **„monitor nie działa” / „znów działa”** — po 3 nieudanych sprawdzeniach z rzędu i po powrocie do normy.

Działa w GitHub Actions, więc nie wymaga włączonego komputera.

## Jak to działa

- Co 10 minut (o :03, :13, … UTC) uruchamia się workflow `.github/workflows/monitor.yml`.
- **Raz na godzinę pełny skan**: 12 stron listy terminów (bieżący miesiąc + 11 kolejnych) i mapa miejsc dla każdego terminu „Pięknej Zośki” z przyciskiem „Kup bilet”.
- **W pozostałych uruchomieniach szybkie sprawdzenie**: tylko miesiące z terminami wyprzedanymi, z <2 miejscami, o nieznanej dostępności albo z czekającym powiadomieniem. Gdy takich nie ma, nic nie jest pobierane.
- Wolne miejsca liczone są na mapie sali (`numerowane.html`) albo z napisu „DOSTĘPNE BILETY: N” (`nienumerowane.html`). Sam przycisk „Kup bilet” nie wystarcza — bywa przy 1 wolnym miejscu.
- Stan i kolejka powiadomień są w `state.json` i trafiają na GitHub **przed** wysyłką. Niewysłane powiadomienie jest ponawiane w kolejnym uruchomieniu; alert „są bilety” jest wtedy wysyłany tylko, jeśli nadal widać ≥2 wolne miejsca.

Ograniczenia:
- GitHub potrafi opóźnić uruchomienia o kilka–kilkanaście minut.
- Termin z ≥2 miejscami nie jest sprawdzany co 10 minut; jeśli miejsca spadną poniżej 2 i wrócą w ciągu tej samej godziny, alertu nie będzie.
- Rzadko to samo powiadomienie może przyjść dwa razy (np. gdy ntfy przyjmie wiadomość, ale połączenie zerwie się przed potwierdzeniem).
- Jeśli w czasie trwania uruchomienia przyjdą dwa kolejne, GitHub zostawi w kolejce tylko najnowsze — to nie szkodzi.
- Workflow co godzinę commituje `state.json`, więc historia repozytorium rośnie.

## Konfiguracja (jednorazowo)

1. **ntfy na telefonie** — zainstaluj aplikację ntfy (Android / iOS), wybierz „Subscribe to topic” i wpisz długi, losowy temat, np. wygenerowany poleceniem:
   ```powershell
   -join ((48..57)+(97..122) | Get-Random -Count 24 | ForEach-Object {[char]$_})
   ```
   Kto zna temat, może czytać powiadomienia — nie publikuj go.
2. **Repozytorium na GitHubie** — utwórz **publiczne** repozytorium (minuty Actions są wtedy bez limitu) i wypchnij do niego zawartość tego folderu.
3. **Sekret** — w repozytorium: *Settings → Secrets and variables → Actions → New repository secret*, nazwa `NTFY_TOPIC`, wartość: temat z punktu 1.
4. **Uprawnienia** — *Settings → Actions → General → Workflow permissions* → „Read and write permissions”.
5. **Pierwsze uruchomienie** — *Actions → Monitor biletów Piękna Zośka → Run workflow* (zaznacz „Wymuś pełny skan”). W logu kroku „Sprawdzenie dostępności” zobaczysz znalezione terminy.

## Lokalnie

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pytest
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe monitor.py check --full --dry-run
.\.venv\Scripts\python.exe monitor.py check --full --dry-run --title "Awantura w Chioggi"
$env:NTFY_TOPIC = "twój-temat"; .\.venv\Scripts\python.exe monitor.py test-notify
```

`--dry-run` niczego nie zapisuje ani nie wysyła. `--title` pozwala sprawdzić działanie na innym spektaklu.
