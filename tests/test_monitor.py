import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor as m  # noqa: E402

FIX = Path(__file__).with_name("fixtures")
TERAZ = datetime(2026, 11, 28, 12, 3, tzinfo=m.STREFA)
KLUCZ = "2026-12-10 19:00 | Piękna Zośka"
MAPA = f"{m.BAZA}/numerowane.html?id=5001"
MIESIAC_GRUDZIEN = m.url_miesiaca(2026, 12)
NAZWY = {11: "Listopad", 12: "Grudzień", 1: "Styczeń"}


def fixture(nazwa):
    return (FIX / nazwa).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# Syntetyczne strony o strukturze takiej jak bilety.teatrwybrzeze.pl
# --------------------------------------------------------------------------- #

def termin_html(godz, tytul, status, link=None):
    if status == "sprzedaz":
        przycisk = f'<a href="{link}" class="btn btn-small float-md-right kup-bilet-btn">Kup bilet</a>'
    elif status == "wyprzedany":
        przycisk = '<span class="float-md-right">Brak biletów</span>'
    else:
        przycisk = f'<span class="float-md-right text-center">{status}</span>'
    return (f'<div class="termin-informacje"><div class="termin-czas-nazwa"><span class="lista-czas">{godz}</span><br />'
            f'<span class="lista-wydarzenie-nazwa">{tytul}</span></div><div class="termin-dane"><ul class="termin-date-lista">'
            f'<li><img src="/images/ikonysvg/hotel.svg" /><span>&nbsp;&nbsp;Scena Malarnia, Gdańsk</span></li></ul></div>'
            f'<div class="termin-przycisk">{przycisk}</div></div>')


def lista_html(miesiac, dni):
    """dni: {numer_dnia: [termin_html, ...]}"""
    tresc = "".join(
        f'<div class="terminy-w-dniu"><div class="lista-dzien"><span class="dzien-nazwa">X</span><br />'
        f'<span class="dzien-numer">{d:02d}</span></div><div class="lista-pozostale">{"".join(t)}</div></div>'
        for d, t in sorted(dni.items()))
    if not dni:
        tresc = "Brak terminów"
    return (f'<html><body><span class="d-inline-block calendar-nazwa-miesiaca">{NAZWY[miesiac]} 2026</span>'
            f'<div class="terminy-lista">{tresc}</div></body></html>')


def mapa_html(wolne, zajete=50):
    rects = "".join('<rect class="miejsce w ui-selectee" />' for _ in range(wolne))
    rects += "".join('<rect class="miejsce z" />' for _ in range(zajete))
    return f"<html><body><svg>{rects}</svg></body></html>"


def grudzien(status, inne=""):
    """Lista grudnia z jednym terminem Zośki 10.12 o 19:00."""
    terminy = [termin_html("19:00", "Piękna Zośka", status, MAPA if status == "sprzedaz" else None)]
    if inne:
        terminy.append(inne)
    return lista_html(12, {10: terminy})


class FakeKlient:
    def __init__(self, strony=None):
        self.strony = dict(strony or {})
        self.zapytania = []

    def get(self, url):
        self.zapytania.append(url)
        if url not in self.strony:
            # puste poprawne miesiące dla całego pełnego skanu
            if "termin.html" in url:
                mies = int(url.split("data_od=")[1][5:7])
                return lista_html(mies, {}) if mies in NAZWY else lista_html_dowolny(mies)
            raise m.BladOdczytu(f"brak strony {url}")
        v = self.strony[url]
        if isinstance(v, Exception):
            raise v
        return v


def lista_html_dowolny(mies):
    nazwa = m.MIESIACE[mies - 1].capitalize()
    return (f'<span class="calendar-nazwa-miesiaca">{nazwa} 2027</span>'
            f'<div class="terminy-lista">Brak terminów</div>')


class Wysylacz:
    def __init__(self, awaria=False):
        self.awaria = awaria
        self.wyslane = []

    def __call__(self, alert, teraz):
        if self.awaria:
            raise RuntimeError("ntfy niedostępne")
        self.wyslane.append(alert)


def check(stan, strony, teraz=TERAZ, pelny=True):
    k = FakeKlient(strony)
    m.wykonaj_check(stan, k, teraz, wymus_pelny=pelny, log=lambda *_: None)
    return k


def send(stan, strony, wysylacz, teraz=TERAZ):
    k = FakeKlient(strony)
    m.wykonaj_send(stan, k, wysylacz, teraz, log=lambda *_: None)
    return k


def zapisz_i_wczytaj(stan, tmp_path):
    p = tmp_path / "state.json"
    m.zapisz_stan(stan, p)
    return m.wczytaj_stan(p)


def typy(stan):
    return [a["typ"] for a in stan["kolejka"]]


def stan_z_wyprzedanym():
    """Stan po pełnym skanie, w którym termin był wyprzedany (alert „nowy” już wysłany)."""
    stan = m.nowy_stan()
    check(stan, {MIESIAC_GRUDZIEN: grudzien("wyprzedany")})
    send(stan, {}, Wysylacz())
    assert stan["kolejka"] == []
    return stan


# --------------------------------------------------------------------------- #
# Parsowanie prawdziwych stron
# --------------------------------------------------------------------------- #

def test_lista_prawdziwa_brak_biletow_i_kup_bilet():
    w = m.parsuj_liste(fixture("lista_2026-12.html"), 2026, 12)
    statusy = {x.status for x in w}
    assert {"sprzedaz", "wyprzedany", "bez_sprzedazy"} <= statusy
    syn = next(x for x in w if x.tytul.startswith("Syn, matka") and x.data.day == 1)
    assert syn.status == "wyprzedany" and syn.link is None and "Malarnia" in syn.scena
    kup = next(x for x in w if x.status == "sprzedaz")
    assert kup.link.startswith(m.BAZA) and "id=" in kup.link
    assert not any(m.pasuje_tytul(x.tytul, "Piękna Zośka") for x in w)  # poprawna lista bez Zośki


def test_parser_widzi_wszystkie_wiersze_listy():
    html = fixture("lista_2026-12.html")
    assert len(m.parsuj_liste(html, 2026, 12)) == html.count('class="termin-informacje"')


def test_minione_terminy_z_listy_pomijane_bez_pobierania_mapy():
    stary = f"{m.BAZA}/numerowane.html?id=4000"
    strony = {MIESIAC_GRUDZIEN: lista_html(12, {
        1: [termin_html("19:00", "Piękna Zośka", "sprzedaz", stary)],
        10: [termin_html("19:00", "Piękna Zośka", "wyprzedany")]})}
    k = FakeKlient(strony)
    w = m.pobierz(k, [(2026, 12)], "Piękna Zośka", teraz=datetime(2026, 12, 5, tzinfo=m.STREFA))
    assert list(w.odczyty) == [KLUCZ] and stary not in k.zapytania


def test_sprzedaz_zakonczona_bez_alertu_i_bez_obserwacji():
    stan = m.nowy_stan()
    check(stan, {MIESIAC_GRUDZIEN: grudzien("Sprzedaż internetowa została zakończona")})
    assert stan["terminy"][KLUCZ]["dostepnosc"] == "bez_sprzedazy"
    assert stan["terminy"][KLUCZ]["uzbrojony"] is False and m.obserwowane(stan, TERAZ) == set()


def test_lista_prawdziwa_pusty_miesiac_z_blednym_rokiem_w_naglowku():
    assert m.parsuj_liste(fixture("lista_2027-10.html"), 2027, 10) == []


def test_lista_uszkodzona_to_blad():
    with pytest.raises(m.BladOdczytu):
        m.parsuj_liste("<html><body>Przerwa techniczna</body></html>", 2026, 12)
    with pytest.raises(m.BladOdczytu):  # kontener jest, ale brak terminów i komunikatu
        m.parsuj_liste('<span class="calendar-nazwa-miesiaca">Grudzień 2026</span><div class="terminy-lista"></div>', 2026, 12)
    with pytest.raises(m.BladOdczytu):  # zły miesiąc
        m.parsuj_liste(lista_html(11, {}), 2026, 12)


def test_mapa_prawdziwa_jedno_wolne():
    assert m.parsuj_dostepnosc(fixture("mapa_9191.html"), f"{m.BAZA}/numerowane.html?id=9191") == 1


def test_nienumerowane_prawdziwe():
    assert m.parsuj_dostepnosc(fixture("nienumerowane_9239.html"), f"{m.BAZA}/nienumerowane.html?id=9239") == 10


@pytest.mark.parametrize("wolne", [0, 1, 2, 7])
def test_mapa_liczy_wolne(wolne):
    assert m.parsuj_dostepnosc(mapa_html(wolne), MAPA) == wolne


def test_mapa_bez_miejsc_to_nieznana():
    assert m.parsuj_dostepnosc("<html>coś innego</html>", MAPA) is None
    assert m.parsuj_dostepnosc("<html>bez licznika</html>", f"{m.BAZA}/nienumerowane.html?id=1") is None


def test_dopasowanie_tytulu():
    assert m.pasuje_tytul("PIĘKNA ZOŚKA – z napisami", "Piękna Zośka")
    assert m.pasuje_tytul("Piekna Zoska", "Piękna Zośka")
    assert not m.pasuje_tytul("Testament psa", "Piękna Zośka")


# --------------------------------------------------------------------------- #
# Harmonogram
# --------------------------------------------------------------------------- #

def test_pelny_skan_gdy_minelo_55_min():
    stan = m.nowy_stan()
    k = check(stan, {}, pelny=False)  # brak ostatniego skanu -> pełny
    assert len(k.zapytania) == 12 and stan["ostatni_pelny_skan"] == m.iso(TERAZ)
    tryb, mies, _ = m.wybierz_miesiace(stan, TERAZ + timedelta(minutes=55))
    assert tryb == "pelny" and len(mies) == 12


def test_szybkie_pominiete_bez_obserwowanych():
    stan = m.nowy_stan()
    check(stan, {})
    bledy = stan["bledy_z_rzedu"] = 2
    k = check(stan, {}, TERAZ + timedelta(minutes=10), pelny=False)
    assert k.zapytania == [] and stan["bledy_z_rzedu"] == bledy


def test_szybkie_tylko_miesiace_obserwowanych():
    stan = stan_z_wyprzedanym()
    k = check(stan, {MIESIAC_GRUDZIEN: grudzien("wyprzedany")}, TERAZ + timedelta(minutes=10), pelny=False)
    assert k.zapytania == [MIESIAC_GRUDZIEN]


def test_obserwowane_wg_dostepnosci():
    stan = m.nowy_stan()
    stan["terminy"] = {
        "2026-12-01 19:00 | A": {"dostepnosc": "wolne", "wolne_miejsca": 5},
        "2026-12-02 19:00 | B": {"dostepnosc": "wolne", "wolne_miejsca": 1},
        "2026-12-03 19:00 | C": {"dostepnosc": "nieznana", "wolne_miejsca": None},
        "2026-12-04 19:00 | D": {"dostepnosc": "wyprzedany", "wolne_miejsca": 0},
        "2026-11-01 19:00 | E": {"dostepnosc": "wyprzedany", "wolne_miejsca": 0},
        "2026-12-05 19:00 | F": {"dostepnosc": "wolne", "wolne_miejsca": 9},
    }
    stan["kolejka"] = [{"id": "x", "typ": "bilety", "klucz": "2026-12-05 19:00 | F"}]
    assert m.obserwowane(stan, TERAZ) == {"2026-12-02 19:00 | B", "2026-12-03 19:00 | C",
                                          "2026-12-04 19:00 | D", "2026-12-05 19:00 | F"}


# --------------------------------------------------------------------------- #
# Przejścia stanu
# --------------------------------------------------------------------------- #

def test_nowy_termin_wyprzedany():
    stan = m.nowy_stan()
    check(stan, {MIESIAC_GRUDZIEN: grudzien("wyprzedany")})
    assert typy(stan) == ["nowy"] and "wyprzedany" in stan["kolejka"][0]["tresc"]
    assert stan["terminy"][KLUCZ]["uzbrojony"] is True


def test_nowy_termin_liczba_nieznana():
    stan = m.nowy_stan()
    check(stan, {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: "<html>?</html>"})
    assert typy(stan) == ["nowy"] and "nieznana" in stan["kolejka"][0]["tresc"]
    assert stan["terminy"][KLUCZ]["dostepnosc"] == "nieznana"


def test_szybkie_nie_tworzy_nowych_terminow():
    stan = stan_z_wyprzedanym()
    inny = termin_html("16:00", "Piękna Zośka", "wyprzedany")
    strony = {MIESIAC_GRUDZIEN: lista_html(12, {10: [termin_html("19:00", "Piękna Zośka", "wyprzedany")], 11: [inny]})}
    check(stan, strony, TERAZ + timedelta(minutes=10), pelny=False)
    assert list(stan["terminy"]) == [KLUCZ] and stan["kolejka"] == []


def test_wyprzedany_do_2_wolnych_jeden_alert():
    stan = stan_z_wyprzedanym()
    strony = {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: mapa_html(2)}
    check(stan, strony, TERAZ + timedelta(minutes=10), pelny=False)
    assert typy(stan) == ["bilety"] and "Wolnych miejsc: 2" in stan["kolejka"][0]["tresc"]
    w = Wysylacz()
    send(stan, strony, w, TERAZ + timedelta(minutes=10))
    check(stan, strony, TERAZ + timedelta(minutes=20), pelny=False)
    send(stan, strony, w, TERAZ + timedelta(minutes=20))
    assert len(w.wyslane) == 1


def test_1_wolne_do_2_wolnych_alert():
    stan = m.nowy_stan()
    check(stan, {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: mapa_html(1)})
    send(stan, {}, Wysylacz())
    assert stan["terminy"][KLUCZ]["uzbrojony"] is True and stan["kolejka"] == []
    check(stan, {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: mapa_html(1)}, TERAZ + timedelta(minutes=10), pelny=False)
    assert stan["kolejka"] == []  # samo 1 wolne: brak alertu
    check(stan, {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: mapa_html(2)}, TERAZ + timedelta(minutes=20), pelny=False)
    assert typy(stan) == ["bilety"]


def test_nieznana_nie_daje_alertu_potem_3_wolne_daje():
    stan = stan_z_wyprzedanym()
    check(stan, {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: "<html>?</html>"}, TERAZ + timedelta(minutes=10), pelny=False)
    assert stan["kolejka"] == [] and stan["terminy"][KLUCZ]["uzbrojony"] is True
    assert stan["terminy"][KLUCZ]["dostepnosc"] == "nieznana"
    check(stan, {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: mapa_html(3)}, TERAZ + timedelta(minutes=20), pelny=False)
    assert typy(stan) == ["bilety"]


def test_ponowna_wyprzedaz_i_powrot_osobny_alert():
    stan = stan_z_wyprzedanym()
    w = Wysylacz()
    t = TERAZ
    # Termin z ≥2 miejscami nie jest obserwowany co 10 min — ponowną wyprzedaż wykrywa pełny skan.
    for status, wolne, pelny in [("sprzedaz", 2, False), ("wyprzedany", 0, True), ("sprzedaz", 4, False)]:
        t += timedelta(minutes=10)
        strony = {MIESIAC_GRUDZIEN: grudzien(status), MAPA: mapa_html(wolne)}
        check(stan, strony, t, pelny=pelny)
        send(stan, strony, w, t)
    # uzbrojony przy utworzeniu (nr 1) -> alert 1; ponowna wyprzedaż (nr 2) -> alert 2
    assert [a["id"] for a in w.wyslane] == [f"bilety|{KLUCZ}|1", f"bilety|{KLUCZ}|2"]


def test_blad_mapy_zachowuje_stan():
    stan = stan_z_wyprzedanym()
    przed = dict(stan["terminy"][KLUCZ])
    check(stan, {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: m.BladOdczytu("timeout")},
          TERAZ + timedelta(minutes=10), pelny=False)
    assert stan["terminy"][KLUCZ] == przed and stan["bledy_z_rzedu"] == 1 and stan["kolejka"] == []


def test_blad_listy_zachowuje_termin_przy_pelnym_skanie():
    stan = stan_z_wyprzedanym()
    for i in range(1, 5):
        check(stan, {MIESIAC_GRUDZIEN: m.BladOdczytu("HTTP 503")}, TERAZ + timedelta(hours=i))
    assert KLUCZ in stan["terminy"] and stan["terminy"][KLUCZ]["brak_na_liscie"] == 0


def test_termin_znika_po_3_pelnych_skanach():
    stan = stan_z_wyprzedanym()
    for i in range(1, 3):
        check(stan, {MIESIAC_GRUDZIEN: lista_html(12, {})}, TERAZ + timedelta(hours=i))
        assert KLUCZ in stan["terminy"]
    check(stan, {MIESIAC_GRUDZIEN: lista_html(12, {})}, TERAZ + timedelta(hours=3))
    assert KLUCZ not in stan["terminy"] and stan["kolejka"] == []


def test_lista_bez_zoski_to_nie_blad():
    stan = m.nowy_stan()
    inny = lista_html(12, {3: [termin_html("19:00", "Testament psa", "wyprzedany")]})
    check(stan, {MIESIAC_GRUDZIEN: inny})
    assert stan["bledy_z_rzedu"] == 0 and stan["terminy"] == {} and stan["kolejka"] == []


def test_minione_terminy_usuwane():
    stan = stan_z_wyprzedanym()
    check(stan, {MIESIAC_GRUDZIEN: lista_html(12, {})}, datetime(2026, 12, 10, 19, 1, tzinfo=m.STREFA))
    assert stan["terminy"] == {}


def test_trzy_bledy_jeden_alert_awarii_i_powrot():
    stan = m.nowy_stan()
    zle = {MIESIAC_GRUDZIEN: m.BladOdczytu("HTTP 500")}
    for i in range(3):
        check(stan, zle, TERAZ + timedelta(hours=i))
    assert stan["bledy_z_rzedu"] == 3 and typy(stan) == ["awaria"]
    check(stan, zle, TERAZ + timedelta(hours=3))
    assert typy(stan) == ["awaria"]
    check(stan, {}, TERAZ + timedelta(hours=4))
    assert stan["bledy_z_rzedu"] == 0 and typy(stan) == ["awaria", "dziala"]
    check(stan, {}, TERAZ + timedelta(hours=5))
    assert typy(stan) == ["awaria", "dziala"]


# --------------------------------------------------------------------------- #
# Kolejka i wysyłka
# --------------------------------------------------------------------------- #

def test_id_nie_dodawane_drugi_raz():
    stan = m.nowy_stan()
    a = {"id": "nowy|x", "typ": "nowy", "klucz": KLUCZ}
    assert m.dodaj_alert(stan, a) is True
    assert m.dodaj_alert(stan, dict(a)) is False
    stan["kolejka"] = []
    stan["wyslane_id"]["nowy|x"] = m.iso(TERAZ)
    assert m.dodaj_alert(stan, dict(a)) is False


def test_nowy_termin_nie_wraca_po_wyslaniu():
    stan = stan_z_wyprzedanym()
    check(stan, {MIESIAC_GRUDZIEN: grudzien("wyprzedany")}, TERAZ + timedelta(hours=1))
    assert stan["kolejka"] == []


def _stan_z_nieudana_wysylka():
    stan = stan_z_wyprzedanym()
    t = TERAZ + timedelta(minutes=10)
    strony = {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: mapa_html(2)}
    check(stan, strony, t, pelny=False)
    w = Wysylacz(awaria=True)
    send(stan, strony, w, t)
    assert typy(stan) == ["bilety"] and w.wyslane == []
    return stan, t


def test_blad_wysylki_zostaje_w_kolejce():
    stan, _ = _stan_z_nieudana_wysylka()
    assert stan["kolejka"][0]["id"] == f"bilety|{KLUCZ}|1"


def test_ponowienie_nadal_2_wolne_wyslane_raz(tmp_path):
    stan, t = _stan_z_nieudana_wysylka()
    t += timedelta(minutes=10)
    strony = {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: mapa_html(3)}
    check(stan, strony, t, pelny=False)
    stan = zapisz_i_wczytaj(stan, tmp_path)
    w = Wysylacz()
    k = send(stan, strony, w, t)
    assert len(w.wyslane) == 1 and "Wolnych miejsc: 3" in w.wyslane[0]["tresc"]
    assert MAPA in k.zapytania  # weryfikacja przed ponowieniem
    assert stan["kolejka"] == [] and f"bilety|{KLUCZ}|1" in stan["wyslane_id"]


@pytest.mark.parametrize("status,wolne", [("sprzedaz", 1), ("wyprzedany", 0)])
def test_ponowienie_mniej_niz_2_usuniety_i_uzbrojony(status, wolne):
    stan, t = _stan_z_nieudana_wysylka()
    t += timedelta(minutes=10)
    stan["ostatni_check_id"] = "inne-uruchomienie"
    strony = {MIESIAC_GRUDZIEN: grudzien(status), MAPA: mapa_html(wolne)}
    w = Wysylacz()
    send(stan, strony, w, t)
    assert w.wyslane == [] and stan["kolejka"] == []
    assert stan["terminy"][KLUCZ]["uzbrojony"] is True and stan["terminy"][KLUCZ]["numer_uzbrojenia"] == 2


def test_ponowienie_nieznana_zostaje_bez_uzbrojenia():
    stan, t = _stan_z_nieudana_wysylka()
    stan["ostatni_check_id"] = "inne-uruchomienie"
    w = Wysylacz()
    send(stan, {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: "<html>?</html>"}, w, t + timedelta(minutes=10))
    assert w.wyslane == [] and typy(stan) == ["bilety"]
    assert stan["terminy"][KLUCZ]["uzbrojony"] is False and stan["terminy"][KLUCZ]["numer_uzbrojenia"] == 1


def test_blad_wysylki_potem_nieznana_potem_2_wolne_wyslany_raz(tmp_path):
    stan, t = _stan_z_nieudana_wysylka()
    w = Wysylacz()
    # kolejne uruchomienie: dostępność chwilowo nieznana
    t += timedelta(minutes=10)
    nieznana = {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: "<html>?</html>"}
    check(stan, nieznana, t, pelny=False)
    stan = zapisz_i_wczytaj(stan, tmp_path)
    send(stan, nieznana, w, t)
    assert w.wyslane == [] and typy(stan) == ["bilety"]
    # następne uruchomienie: znów potwierdzone 2 miejsca
    t += timedelta(minutes=10)
    dwa = {MIESIAC_GRUDZIEN: grudzien("sprzedaz"), MAPA: mapa_html(2)}
    check(stan, dwa, t, pelny=False)
    assert typy(stan) == ["bilety"]  # nie dodano drugiego alertu
    stan = zapisz_i_wczytaj(stan, tmp_path)
    send(stan, dwa, w, t)
    assert len(w.wyslane) == 1 and w.wyslane[0]["id"] == f"bilety|{KLUCZ}|1"
    assert stan["kolejka"] == [] and f"bilety|{KLUCZ}|1" in stan["wyslane_id"]
    # i nic więcej przy kolejnym uruchomieniu
    t += timedelta(minutes=10)
    check(stan, dwa, t, pelny=False)
    send(stan, dwa, w, t)
    assert len(w.wyslane) == 1


def test_ponowienie_termin_minal_usuniety():
    stan, _ = _stan_z_nieudana_wysylka()
    w = Wysylacz()
    send(stan, {}, w, datetime(2026, 12, 10, 19, 5, tzinfo=m.STREFA))
    assert w.wyslane == [] and stan["kolejka"] == []


def test_ponowienie_blad_weryfikacji_zostaje():
    stan, t = _stan_z_nieudana_wysylka()
    stan["ostatni_check_id"] = "inne-uruchomienie"
    w = Wysylacz()
    send(stan, {MIESIAC_GRUDZIEN: m.BladOdczytu("timeout")}, w, t + timedelta(minutes=10))
    assert w.wyslane == [] and typy(stan) == ["bilety"] and stan["bledy_z_rzedu"] == 1


def test_send_czyta_kolejke_z_pliku(tmp_path, monkeypatch):
    p = tmp_path / "state.json"
    stan = m.nowy_stan()
    stan["kolejka"] = [{"id": "awaria|x", "typ": "awaria", "klucz": None, "tytul": "T", "tresc": "x",
                        "link": None, "priorytet": 3, "utworzono": m.iso(TERAZ), "uruchomienie": "a"}]
    m.zapisz_stan(stan, p)
    wyslane = []
    monkeypatch.setattr(m, "wyslij_ntfy", lambda a, t: wyslane.append(a["id"]))
    assert m.main(["--state", str(p), "send"]) == 0
    assert wyslane == ["awaria|x"]
    zapisany = json.loads(p.read_text(encoding="utf-8"))
    assert zapisany["kolejka"] == [] and "awaria|x" in zapisany["wyslane_id"]


def test_opoznione_w_tytule(monkeypatch):
    wyslane = {}

    class R:
        status_code = 200
        text = ""

    monkeypatch.setenv("NTFY_TOPIC", "temat-testowy")
    monkeypatch.setattr(m.requests, "post", lambda url, json, **kw: wyslane.update(json) or R())
    alert = {"tytul": "Piękna Zośka: są bilety!", "tresc": "x", "link": MAPA, "priorytet": 5,
             "utworzono": m.iso(TERAZ - timedelta(hours=25))}
    m.wyslij_ntfy(alert, TERAZ)
    assert wyslane["title"].endswith("(opóźnione)") and wyslane["click"] == MAPA and wyslane["topic"] == "temat-testowy"
