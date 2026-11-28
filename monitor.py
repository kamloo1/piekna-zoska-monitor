"""Monitor dostępności biletów na spektakl „Piękna Zośka” (Teatr Wybrzeże).

Źródło danych: oficjalny system sprzedaży https://bilety.teatrwybrzeze.pl
Powiadomienia: ntfy (https://ntfy.sh), temat w zmiennej środowiskowej NTFY_TOPIC.

Użycie:
    python monitor.py check [--full] [--dry-run] [--title TYTUŁ]
    python monitor.py send [--dry-run]
    python monitor.py test-notify
"""

from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import sys
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BAZA = "https://bilety.teatrwybrzeze.pl"
STREFA = ZoneInfo("Europe/Warsaw")
TYTUL_DOMYSLNY = "Piękna Zośka"
PLIK_STANU = Path(__file__).with_name("state.json")

PELNY_SKAN_CO = timedelta(minutes=55)
MIESIECY_W_PELNYM_SKANIE = 12
PROG_MIEJSC = 2
PROG_AWARII = 3
SKANOW_DO_USUNIECIA = 3
PRZECHOWUJ_WYSLANE = timedelta(days=90)
OPOZNIONE_PO = timedelta(hours=24)
ODSTEP_ZAPYTAN_S = 1.0
USER_AGENT = "ticket-availability-monitor/1.0"

MIESIACE = ["styczen", "luty", "marzec", "kwiecien", "maj", "czerwiec", "lipiec",
            "sierpien", "wrzesien", "pazdziernik", "listopad", "grudzien"]


# --------------------------------------------------------------------------- #
# Błędy i pobieranie
# --------------------------------------------------------------------------- #

class BladOdczytu(Exception):
    """Nie udało się pobrać albo sparsować strony."""


class Klient:
    """Pobiera strony z odstępem między zapytaniami."""

    def __init__(self, odstep: float = ODSTEP_ZAPYTAN_S):
        self.sesja = requests.Session()
        self.sesja.headers["User-Agent"] = USER_AGENT
        self.odstep = odstep
        self._ostatnie = 0.0
        self.liczba_zapytan = 0

    def get(self, url: str) -> str:
        czekaj = self._ostatnie + self.odstep - time.monotonic()
        if czekaj > 0:
            time.sleep(czekaj)
        self._ostatnie = time.monotonic()
        self.liczba_zapytan += 1
        try:
            r = self.sesja.get(url, timeout=30)
        except requests.RequestException as e:
            raise BladOdczytu(f"{url}: {e}") from e
        if r.status_code != 200:
            raise BladOdczytu(f"{url}: HTTP {r.status_code}")
        r.encoding = "utf-8"
        return r.text


# --------------------------------------------------------------------------- #
# Parsowanie
# --------------------------------------------------------------------------- #

def normalizuj(tekst: str) -> str:
    tekst = tekst.replace("ł", "l").replace("Ł", "L")
    tekst = unicodedata.normalize("NFKD", tekst)
    tekst = "".join(c for c in tekst if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", tekst).strip().lower()


def pasuje_tytul(tytul: str, szukany: str) -> bool:
    return normalizuj(szukany) in normalizuj(tytul)


def url_miesiaca(rok: int, miesiac: int) -> str:
    ostatni = calendar.monthrange(rok, miesiac)[1]
    return (f"{BAZA}/termin.html?widok=lista&data_od={rok:04d}-{miesiac:02d}-01"
            f"&data_do={rok:04d}-{miesiac:02d}-{ostatni:02d}")


@dataclass
class Wiersz:
    data: datetime
    tytul: str
    scena: str
    status: str            # "sprzedaz" | "wyprzedany" | "bez_sprzedazy"
    link: str | None
    opis: str               # tekst przycisku / informacji

    @property
    def klucz(self) -> str:
        return f"{self.data:%Y-%m-%d %H:%M} | {self.tytul}"


def parsuj_liste(html: str, rok: int, miesiac: int) -> list[Wiersz]:
    """Zwraca wszystkie terminy z listy miesiąca. Rzuca BladOdczytu, gdy strona
    nie wygląda jak poprawna lista (pusta poprawna lista zwraca [])."""
    try:
        soup = BeautifulSoup(html, "html.parser")
        naglowek = soup.select_one("span.calendar-nazwa-miesiaca")
        lista = soup.select_one("div.terminy-lista")
        if naglowek is None or lista is None:
            raise BladOdczytu("brak kontenera listy terminów")
        # Rok w nagłówku bywa błędny po stronie teatru — sprawdzamy tylko nazwę miesiąca.
        if MIESIACE[miesiac - 1] not in normalizuj(naglowek.get_text()):
            raise BladOdczytu(f"nagłówek '{naglowek.get_text(strip=True)}' nie pasuje do miesiąca {miesiac}")

        wiersze: list[Wiersz] = []
        dni = lista.select("div.terminy-w-dniu")
        for dzien in dni:
            numer = dzien.select_one(".lista-dzien .dzien-numer")
            if numer is None or not numer.get_text(strip=True).isdigit():
                raise BladOdczytu("dzień bez numeru")
            d = int(numer.get_text(strip=True))
            for t in dzien.select("div.termin-informacje"):
                czas = t.select_one(".lista-czas")
                tytul = t.select_one(".lista-wydarzenie-nazwa")
                if czas is None or tytul is None:
                    raise BladOdczytu("termin bez godziny lub tytułu")
                m = re.fullmatch(r"(\d{1,2}):(\d{2})", czas.get_text(strip=True))
                if not m:
                    raise BladOdczytu(f"niepoprawna godzina '{czas.get_text(strip=True)}'")
                kiedy = datetime(rok, miesiac, d, int(m[1]), int(m[2]), tzinfo=STREFA)

                scena = ""
                for li in t.select("li"):
                    img = li.find("img")
                    if img is not None and "hotel" in (img.get("src") or ""):
                        scena = li.get_text(" ", strip=True).replace("\xa0", " ").strip()
                przycisk = t.select_one(".termin-przycisk")
                if przycisk is None:
                    raise BladOdczytu("termin bez przycisku/statusu")
                kup = przycisk.select_one("a.kup-bilet-btn")
                opis = re.sub(r"\s+", " ", przycisk.get_text(" ", strip=True))
                if kup is not None and kup.get("href"):
                    status, link = "sprzedaz", kup["href"]
                elif "brak bilet" in normalizuj(opis):
                    status, link = "wyprzedany", None
                else:
                    status, link = "bez_sprzedazy", None
                wiersze.append(Wiersz(kiedy, tytul.get_text(" ", strip=True), scena, status, link, opis))

        if not wiersze and "brak terminow" not in normalizuj(lista.get_text()):
            raise BladOdczytu("lista bez terminów i bez komunikatu 'Brak terminów'")
        return wiersze
    except BladOdczytu:
        raise
    except Exception as e:  # nieoczekiwana struktura HTML
        raise BladOdczytu(f"błąd parsowania listy: {e}") from e


def parsuj_dostepnosc(html: str, url: str) -> int | None:
    """Liczba wolnych miejsc albo None, gdy nie da się jej ustalić."""
    try:
        if "nienumerowane" in url:
            m = re.search(r"DOST[EĘ]PNE\s+BILETY:\s*(\d+)", html, re.I)
            return int(m[1]) if m else None
        # Regex zamiast parsera: html.parser gubi elementy <rect> w osadzonym SVG tej strony.
        klasy = [k.split() for k in re.findall(r"<rect\b[^>]*?\bclass\s*=\s*[\"']([^\"']*)[\"']", html, re.I)]
        miejsca = [k for k in klasy if "miejsce" in k]
        if not miejsca:
            return None
        return sum(1 for k in miejsca if "w" in k)
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Odczyty
# --------------------------------------------------------------------------- #

@dataclass
class Odczyt:
    wiersz: Wiersz
    dostepnosc: str | None  # "wyprzedany" | "wolne" | "nieznana" | "bez_sprzedazy" | None = błąd odczytu
    wolne: int | None = None

    @property
    def klucz(self) -> str:
        return self.wiersz.klucz


@dataclass
class Wynik:
    miesiace_ok: set[tuple[int, int]]
    odczyty: dict[str, Odczyt]
    bledy: list[str]


def odczytaj_termin(klient, w: Wiersz) -> tuple[Odczyt, str | None]:
    if w.status == "wyprzedany":
        return Odczyt(w, "wyprzedany", 0), None
    if w.status == "bez_sprzedazy":
        return Odczyt(w, "bez_sprzedazy"), None
    try:
        html = klient.get(w.link)
    except BladOdczytu as e:
        return Odczyt(w, None), str(e)
    wolne = parsuj_dostepnosc(html, w.link)
    if wolne is None:
        return Odczyt(w, "nieznana"), None
    return Odczyt(w, "wolne", wolne), None


def pobierz(klient, miesiace: Iterable[tuple[int, int]], tytul: str,
            tylko_klucze: set[str] | None = None, teraz: datetime | None = None) -> Wynik:
    """Pobiera listy wskazanych miesięcy i mapy przyszłych terminów pasujących do tytułu.
    `tylko_klucze` ogranicza pobieranie map do wskazanych terminów (szybkie sprawdzenie)."""
    wynik = Wynik(set(), {}, [])
    for rok, mies in miesiace:
        try:
            wiersze = parsuj_liste(klient.get(url_miesiaca(rok, mies)), rok, mies)
        except BladOdczytu as e:
            wynik.bledy.append(f"{rok}-{mies:02d}: {e}")
            continue
        wynik.miesiace_ok.add((rok, mies))
        for w in wiersze:
            if not pasuje_tytul(w.tytul, tytul) or (teraz is not None and w.data <= teraz):
                continue
            if tylko_klucze is not None and w.klucz not in tylko_klucze:
                continue
            odczyt, blad = odczytaj_termin(klient, w)
            wynik.odczyty[w.klucz] = odczyt
            if blad:
                wynik.bledy.append(blad)
    return wynik


# --------------------------------------------------------------------------- #
# Stan
# --------------------------------------------------------------------------- #

def nowy_stan() -> dict:
    return {
        "terminy": {},
        "kolejka": [],
        "wyslane_id": {},
        "bledy_z_rzedu": 0,
        "alert_awarii_wyslany": False,
        "awaria_od": None,
        "ostatni_blad": None,
        "ostatni_pelny_skan": None,
        "ostatni_check_id": None,
        "ostatnie_uruchomienie": None,
    }


def wczytaj_stan(sciezka: Path) -> dict:
    stan = nowy_stan()
    if sciezka.exists() and sciezka.read_text(encoding="utf-8").strip():
        stan.update(json.loads(sciezka.read_text(encoding="utf-8")))
    return stan


def zapisz_stan(stan: dict, sciezka: Path) -> None:
    tmp = sciezka.with_suffix(".tmp")
    tmp.write_text(json.dumps(stan, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(sciezka)


def data_terminu(klucz: str) -> datetime:
    return datetime.strptime(klucz.split(" | ")[0], "%Y-%m-%d %H:%M").replace(tzinfo=STREFA)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def oczekujace_bilety(stan: dict) -> set[str]:
    return {a["klucz"] for a in stan["kolejka"] if a["typ"] == "bilety"}


def obserwowane(stan: dict, teraz: datetime) -> set[str]:
    """Przyszłe terminy, które szybkie sprawdzenie ma śledzić."""
    czekaja = oczekujace_bilety(stan)
    wynik = set()
    for klucz, t in stan["terminy"].items():
        if data_terminu(klucz) <= teraz:
            continue
        d = t.get("dostepnosc")
        if (d in ("wyprzedany", "nieznana")
                or (d == "wolne" and (t.get("wolne_miejsca") or 0) < PROG_MIEJSC)
                or klucz in czekaja):
            wynik.add(klucz)
    return wynik


def miesiace_pelnego_skanu(teraz: datetime) -> list[tuple[int, int]]:
    wynik, r, m = [], teraz.year, teraz.month
    for _ in range(MIESIECY_W_PELNYM_SKANIE):
        wynik.append((r, m))
        r, m = (r + 1, 1) if m == 12 else (r, m + 1)
    return wynik


def wybierz_miesiace(stan: dict, teraz: datetime, wymus_pelny: bool = False):
    """Zwraca (tryb, miesiące, obserwowane_klucze). Tryb: 'pelny' | 'szybki' | 'pominiete'."""
    ostatni = stan.get("ostatni_pelny_skan")
    if wymus_pelny or ostatni is None or teraz - datetime.fromisoformat(ostatni) >= PELNY_SKAN_CO:
        return "pelny", miesiace_pelnego_skanu(teraz), None
    klucze = obserwowane(stan, teraz)
    if not klucze:
        return "pominiete", [], klucze
    miesiace = sorted({(data_terminu(k).year, data_terminu(k).month) for k in klucze})
    return "szybki", miesiace, klucze


# --- formatowanie powiadomień ----------------------------------------------- #

DNI = ["pon.", "wt.", "śr.", "czw.", "pt.", "sob.", "niedz."]


def opis_terminu(klucz: str, scena: str) -> str:
    d = data_terminu(klucz)
    tekst = f"{DNI[d.weekday()]} {d:%d.%m.%Y}, godz. {d:%H:%M}"
    return f"{tekst}, {scena}" if scena else tekst


def opis_dostepnosci(dostepnosc: str | None, wolne: int | None, opis: str = "") -> str:
    if dostepnosc == "wyprzedany":
        return "wyprzedany (brak biletów)"
    if dostepnosc == "wolne":
        return f"w sprzedaży, wolnych miejsc: {wolne}"
    if dostepnosc == "nieznana":
        return "w sprzedaży, liczba wolnych miejsc nieznana"
    if dostepnosc == "bez_sprzedazy":
        return f"bez sprzedaży online ({opis})" if opis else "bez sprzedaży online"
    return "nie udało się odczytać dostępności"


def dodaj_alert(stan: dict, alert: dict) -> bool:
    """Dodaje alert, jeśli jego ID nie ma w kolejce ani wśród wysłanych."""
    if alert["id"] in stan["wyslane_id"] or any(a["id"] == alert["id"] for a in stan["kolejka"]):
        return False
    stan["kolejka"].append(alert)
    return True


def usun_alerty(stan: dict, klucz: str, typy: tuple[str, ...]) -> None:
    stan["kolejka"] = [a for a in stan["kolejka"] if not (a.get("klucz") == klucz and a["typ"] in typy)]


def alert_bilety(stan: dict, klucz: str, t: dict, teraz: datetime) -> dict:
    return {
        "id": f"bilety|{klucz}|{t['numer_uzbrojenia']}",
        "typ": "bilety",
        "klucz": klucz,
        "tytul": f"{klucz.split(' | ', 1)[1]}: są bilety!",
        "tresc": f"{opis_terminu(klucz, t.get('scena', ''))}\nWolnych miejsc: {t['wolne_miejsca']}.",
        "link": t.get("link"),
        "priorytet": 5,
        "utworzono": iso(teraz),
        "uruchomienie": stan["ostatni_check_id"],
    }


def uzbroj(t: dict) -> None:
    if not t.get("uzbrojony"):
        t["uzbrojony"] = True
        t["numer_uzbrojenia"] = t.get("numer_uzbrojenia", 0) + 1


def zastosuj_odczyt(stan: dict, t: dict, klucz: str, o: Odczyt, teraz: datetime) -> None:
    """Przejścia stanu jednego istniejącego terminu po udanym odczycie."""
    w = o.wiersz
    t["scena"] = w.scena or t.get("scena", "")
    t["link"] = w.link or url_miesiaca(w.data.year, w.data.month)
    t["dostepnosc"] = o.dostepnosc
    t["wolne_miejsca"] = o.wolne
    t["potwierdzono"] = iso(teraz)
    if o.dostepnosc == "wyprzedany" or (o.dostepnosc == "wolne" and o.wolne < PROG_MIEJSC):
        # Potwierdzono < 2 miejsca: czekający alert jest nieaktualny, termin znów uzbrojony.
        usun_alerty(stan, klucz, ("bilety",))
        uzbroj(t)
    elif o.dostepnosc == "wolne" and t.get("uzbrojony"):
        t["uzbrojony"] = False
        dodaj_alert(stan, alert_bilety(stan, klucz, t, teraz))
    # "nieznana" i "bez_sprzedazy": bez zmian uzbrojenia, bez alertu.


def aktualizuj_stan(stan: dict, wynik: Wynik, pelny: bool, teraz: datetime) -> dict:
    """Czysta logika: aktualizuje stan i kolejkę na podstawie odczytów."""
    terminy = stan["terminy"]

    for klucz, o in wynik.odczyty.items():
        if klucz in terminy:
            t = terminy[klucz]
            t["brak_na_liscie"] = 0
            if o.dostepnosc is not None:
                zastosuj_odczyt(stan, t, klucz, o, teraz)
            continue
        if not pelny:
            continue  # nowe terminy wykrywa tylko pełny skan
        w = o.wiersz
        t = {
            "scena": w.scena,
            "link": w.link or url_miesiaca(w.data.year, w.data.month),
            "dostepnosc": o.dostepnosc if o.dostepnosc is not None else "nieznana",
            "wolne_miejsca": o.wolne,
            "potwierdzono": iso(teraz) if o.dostepnosc is not None else None,
            "uzbrojony": False,
            "numer_uzbrojenia": 0,
            "brak_na_liscie": 0,
        }
        if o.dostepnosc == "wyprzedany" or (o.dostepnosc == "wolne" and o.wolne < PROG_MIEJSC):
            uzbroj(t)
        terminy[klucz] = t
        dodaj_alert(stan, {
            "id": f"nowy|{klucz}",
            "typ": "nowy",
            "klucz": klucz,
            "tytul": f"{w.tytul}: nowy termin",
            "tresc": f"{opis_terminu(klucz, w.scena)}\nDostępność: {opis_dostepnosci(o.dostepnosc, o.wolne, w.opis)}.",
            "link": t["link"],
            "priorytet": 4,
            "utworzono": iso(teraz),
            "uruchomienie": stan["ostatni_check_id"],
        })

    # Terminy nieobecne na poprawnie pobranej liście (tylko pełny skan) i terminy minione.
    for klucz in list(terminy):
        d = data_terminu(klucz)
        if d <= teraz:
            del terminy[klucz]
            usun_alerty(stan, klucz, ("bilety", "nowy"))
            continue
        if pelny and klucz not in wynik.odczyty and (d.year, d.month) in wynik.miesiace_ok:
            terminy[klucz]["brak_na_liscie"] = terminy[klucz].get("brak_na_liscie", 0) + 1
            if terminy[klucz]["brak_na_liscie"] >= SKANOW_DO_USUNIECIA:
                del terminy[klucz]
                usun_alerty(stan, klucz, ("bilety", "nowy"))

    zarejestruj_wynik_sprawdzenia(stan, wynik.bledy, teraz)
    if pelny:
        stan["ostatni_pelny_skan"] = iso(teraz)
    return stan


def zarejestruj_wynik_sprawdzenia(stan: dict, bledy: list[str], teraz: datetime) -> None:
    if bledy:
        if stan["bledy_z_rzedu"] == 0:
            stan["awaria_od"] = iso(teraz)
        stan["bledy_z_rzedu"] += 1
        stan["ostatni_blad"] = bledy[0][:300]
        if stan["bledy_z_rzedu"] >= PROG_AWARII and not stan["alert_awarii_wyslany"]:
            stan["alert_awarii_wyslany"] = True
            dodaj_alert(stan, {
                "id": f"awaria|{stan['awaria_od']}",
                "typ": "awaria",
                "klucz": None,
                "tytul": "Monitor biletów nie działa",
                "tresc": (f"Nie udało się sprawdzić biletów {stan['bledy_z_rzedu']} razy z rzędu.\n"
                          f"Ostatni błąd: {stan['ostatni_blad']}"),
                "link": f"{BAZA}/",
                "priorytet": 3,
                "utworzono": iso(teraz),
                "uruchomienie": stan["ostatni_check_id"],
            })
    else:
        if stan["alert_awarii_wyslany"]:
            dodaj_alert(stan, {
                "id": f"dziala|{iso(teraz)}",
                "typ": "dziala",
                "klucz": None,
                "tytul": "Monitor biletów znów działa",
                "tresc": "Sprawdzanie biletów znów się udaje.",
                "link": f"{BAZA}/",
                "priorytet": 2,
                "utworzono": iso(teraz),
                "uruchomienie": stan["ostatni_check_id"],
            })
        stan["bledy_z_rzedu"] = 0
        stan["alert_awarii_wyslany"] = False
        stan["awaria_od"] = None


# --------------------------------------------------------------------------- #
# Polecenia
# --------------------------------------------------------------------------- #

def wykonaj_check(stan: dict, klient, teraz: datetime, tytul: str = TYTUL_DOMYSLNY,
                  wymus_pelny: bool = False, log: Callable[[str], None] = print) -> tuple[dict, Wynik | None, str]:
    stan["ostatni_check_id"] = uuid.uuid4().hex[:12]
    dzis = teraz.date().isoformat()
    if stan.get("ostatnie_uruchomienie") != dzis:  # raz na dobę — utrzymuje aktywność repozytorium
        stan["ostatnie_uruchomienie"] = dzis

    tryb, miesiace, klucze = wybierz_miesiace(stan, teraz, wymus_pelny)
    if tryb == "pominiete":
        log("Szybkie sprawdzenie pominięte: brak obserwowanych terminów (0 zapytań).")
        return stan, None, tryb
    log(f"Tryb: {tryb}, miesiące: {', '.join(f'{r}-{m:02d}' for r, m in miesiace)}")
    wynik = pobierz(klient, miesiace, tytul, klucze, teraz)
    for b in wynik.bledy:
        log(f"BŁĄD: {b}")
    aktualizuj_stan(stan, wynik, tryb == "pelny", teraz)
    return stan, wynik, tryb


def zweryfikuj_alert_bilety(stan: dict, alert: dict, klient, teraz: datetime,
                            cache: dict) -> str:
    """Sprawdza bieżącą dostępność przed ponowieniem alertu.
    Zwraca 'wyslij' | 'usun' | 'czekaj' | 'blad'."""
    klucz = alert["klucz"]
    d = data_terminu(klucz)
    if d <= teraz:
        return "usun"
    rm = (d.year, d.month)
    if rm not in cache:
        try:
            cache[rm] = parsuj_liste(klient.get(url_miesiaca(*rm)), *rm)
        except BladOdczytu as e:
            cache[rm] = e
    if isinstance(cache[rm], BladOdczytu):
        stan["ostatni_blad"] = str(cache[rm])[:300]
        return "blad"
    wiersz = next((w for w in cache[rm] if w.klucz == klucz), None)
    if wiersz is None:
        return "czekaj"  # termin zniknął z listy — pełny skan zdecyduje o usunięciu
    o, blad = odczytaj_termin(klient, wiersz)
    if blad:
        stan["ostatni_blad"] = blad[:300]
        return "blad"
    t = stan["terminy"].get(klucz)
    if o.dostepnosc == "wyprzedany" or (o.dostepnosc == "wolne" and o.wolne < PROG_MIEJSC):
        if t is not None:
            zastosuj_odczyt(stan, t, klucz, o, teraz)  # usuwa alert i ponownie uzbraja
        return "usun"
    if o.dostepnosc == "wolne":
        if t is not None:
            t.update(dostepnosc="wolne", wolne_miejsca=o.wolne, potwierdzono=iso(teraz),
                     link=wiersz.link or t.get("link"))
        alert["tresc"] = f"{opis_terminu(klucz, wiersz.scena)}\nWolnych miejsc: {o.wolne}."
        alert["link"] = wiersz.link or alert.get("link")
        return "wyslij"
    if t is not None and o.dostepnosc == "nieznana":
        t.update(dostepnosc="nieznana", wolne_miejsca=None, potwierdzono=iso(teraz))
    return "czekaj"  # nieznana / bez sprzedaży online


def wykonaj_send(stan: dict, klient, wysylacz: Callable[[dict], None], teraz: datetime,
                 log: Callable[[str], None] = print) -> dict:
    cache: dict = {}
    blad_weryfikacji = False
    for alert in list(stan["kolejka"]):
        if alert["typ"] in ("bilety", "nowy") and data_terminu(alert["klucz"]) <= teraz:
            stan["kolejka"].remove(alert)
            log(f"Usunięto (termin minął): {alert['id']}")
            continue
        if alert["typ"] == "bilety" and alert.get("uruchomienie") != stan.get("ostatni_check_id"):
            decyzja = zweryfikuj_alert_bilety(stan, alert, klient, teraz, cache)
            if decyzja == "usun":
                if alert in stan["kolejka"]:
                    stan["kolejka"].remove(alert)
                log(f"Usunięto (mniej niż {PROG_MIEJSC} miejsca lub termin minął): {alert['id']}")
                continue
            if decyzja in ("czekaj", "blad"):
                blad_weryfikacji |= decyzja == "blad"
                log(f"Wstrzymano ({decyzja}): {alert['id']}")
                continue
        try:
            wysylacz(alert, teraz)
        except Exception as e:
            log(f"Nie udało się wysłać {alert['id']}: {e}")
            continue
        stan["kolejka"].remove(alert)
        stan["wyslane_id"][alert["id"]] = iso(teraz)
        log(f"Wysłano: {alert['id']}")

    if blad_weryfikacji:
        if stan["bledy_z_rzedu"] == 0:
            stan["awaria_od"] = iso(teraz)
        stan["bledy_z_rzedu"] += 1
    granica = teraz - PRZECHOWUJ_WYSLANE
    stan["wyslane_id"] = {k: v for k, v in stan["wyslane_id"].items()
                          if datetime.fromisoformat(v) >= granica}
    return stan


def wyslij_ntfy(alert: dict, teraz: datetime) -> None:
    temat = os.environ.get("NTFY_TOPIC", "").strip()
    if not temat:
        raise RuntimeError("brak zmiennej środowiskowej NTFY_TOPIC")
    serwer = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    tytul = alert["tytul"]
    if teraz - datetime.fromisoformat(alert["utworzono"]) > OPOZNIONE_PO:
        tytul += " (opóźnione)"
    dane = {"topic": temat, "title": tytul, "message": alert["tresc"],
            "priority": alert.get("priorytet", 3)}
    if alert.get("link"):
        dane["click"] = alert["link"]
    r = requests.post(serwer, json=dane, timeout=15, headers={"User-Agent": USER_AGENT})
    if not 200 <= r.status_code < 300:
        raise RuntimeError(f"ntfy HTTP {r.status_code}: {r.text[:200]}")


def wypisz_terminy(wynik: Wynik | None, tytul: str) -> None:
    if wynik is None:
        return
    if not wynik.odczyty:
        print(f"Nie znaleziono przyszłych terminów „{tytul}” w sprawdzonych miesiącach.")
    for klucz, o in sorted(wynik.odczyty.items()):
        print(f"  {klucz} [{o.wiersz.scena}] -> {opis_dostepnosci(o.dostepnosc, o.wolne, o.wiersz.opis)}"
              + (f"  {o.wiersz.link}" if o.wiersz.link else ""))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--state", type=Path, default=PLIK_STANU, help="ścieżka do pliku stanu")
    sub = p.add_subparsers(dest="polecenie", required=True)
    c = sub.add_parser("check", help="sprawdź dostępność i zaktualizuj kolejkę")
    c.add_argument("--full", action="store_true", help="wymuś pełny skan 12 miesięcy")
    c.add_argument("--dry-run", action="store_true", help="tylko wypisz wynik, nie zapisuj stanu")
    c.add_argument("--title", default=TYTUL_DOMYSLNY, help="tytuł spektaklu (do testów)")
    s = sub.add_parser("send", help="wyślij powiadomienia z kolejki")
    s.add_argument("--dry-run", action="store_true", help="wypisz kolejkę, nic nie wysyłaj")
    sub.add_parser("test-notify", help="wyślij testowe powiadomienie ntfy")
    a = p.parse_args(argv)

    teraz = datetime.now(STREFA)

    if a.polecenie == "test-notify":
        wyslij_ntfy({"tytul": "Test monitora biletów", "tresc": "Powiadomienia działają.",
                     "link": f"{BAZA}/", "priorytet": 3, "utworzono": iso(teraz)}, teraz)
        print("Wysłano testowe powiadomienie.")
        return 0

    klient = Klient()
    if a.polecenie == "check":
        stan = wczytaj_stan(a.state)
        if a.dry_run:
            stan = json.loads(json.dumps(stan))
        stan, wynik, tryb = wykonaj_check(stan, klient, teraz, a.title, a.full)
        wypisz_terminy(wynik, a.title)
        print(f"Zapytań do teatru: {klient.liczba_zapytan}. W kolejce: {len(stan['kolejka'])}. "
              f"Błędy z rzędu: {stan['bledy_z_rzedu']}.")
        if a.dry_run:
            for al in stan["kolejka"]:
                print(f"  [kolejka] {al['tytul']} — {al['tresc'].replace(chr(10), ' / ')}")
        else:
            zapisz_stan(stan, a.state)
        return 0

    if a.polecenie == "send":
        stan = wczytaj_stan(a.state)  # zawsze kolejka zapisana w pliku
        if a.dry_run:
            for al in stan["kolejka"]:
                print(f"  [kolejka] {al['id']}: {al['tytul']}")
            return 0
        wykonaj_send(stan, klient, wyslij_ntfy, teraz)
        zapisz_stan(stan, a.state)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
