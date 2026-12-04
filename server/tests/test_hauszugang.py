"""Der gemeinsame Baustein hauszugang.py für sich, ohne den Dienst darum.

Diese Datei ist wie hauszugang.py selbst in allen Diensten byte-gleich. Was der einzelne Dienst daraus macht
(Anmelden, Aussperren, Token), prüfen dessen eigene Tests.
"""
import asyncio
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hauszugang


def anfrage(direkt="172.20.0.1", **kopf):
    """Eine Anfrage, wie absender() sie braucht: Adresse der Verbindung und Kopfzeilen (klein geschrieben)."""
    return SimpleNamespace(client=SimpleNamespace(host=direkt) if direkt else None,
                           headers={k.lower().replace("_", "-"): v for k, v in kopf.items()})


class Uhr:
    def __init__(self):
        self.jetzt = 1000.0

    def __call__(self):
        return self.jetzt


# ---------------------------------------------------------------- Absender

def test_ohne_stempel_zaehlt_nur_die_adresse_der_verbindung():
    # Im Heimnetz kann jeder X-Forwarded-For selbst setzen -- geglaubt wird es nicht.
    assert hauszugang.absender(anfrage("192.0.2.7", x_forwarded_for="203.0.113.9")) == "192.0.2.7"
    assert hauszugang.absender(anfrage("192.0.2.7")) == "192.0.2.7"


def test_mit_stempel_zaehlt_der_letzte_eintrag_der_kette():
    a = anfrage("172.20.0.1", x_von_aussen="1", x_forwarded_for="203.0.113.9")
    assert hauszugang.absender(a) == "203.0.113.9"
    # Was der Anfragende davorschreibt, ist erfunden; den letzten Eintrag hängt der Reverse Proxy an.
    a = anfrage("172.20.0.1", x_von_aussen="1", x_forwarded_for="10.1.1.1, 198.51.100.4,203.0.113.9")
    assert hauszugang.absender(a) == "203.0.113.9"


def test_mit_stempel_aber_ohne_brauchbare_kette_bleibt_die_verbindung():
    assert hauszugang.absender(anfrage("172.20.0.1", x_von_aussen="1")) == "172.20.0.1"
    assert hauszugang.absender(anfrage("172.20.0.1", x_von_aussen="1", x_forwarded_for="kaputt")) == "172.20.0.1"
    assert hauszugang.absender(anfrage("172.20.0.1", x_von_aussen="1", x_forwarded_for="x" * 5000)) == "172.20.0.1"


def test_ipv6_zaehlt_als_ganzes_netz():
    eins = hauszugang.absender(anfrage(x_von_aussen="1", x_forwarded_for="2001:db8:1:2::1"))
    zwei = hauszugang.absender(anfrage(x_von_aussen="1", x_forwarded_for="2001:db8:1:2:ffff:ffff:ffff:9"))
    anderes = hauszugang.absender(anfrage(x_von_aussen="1", x_forwarded_for="2001:db8:1:3::1"))
    assert eins == zwei == "2001:db8:1:2::/64" and anderes != eins
    assert hauszugang.absender(anfrage("::ffff:192.0.2.7")) == "192.0.2.7"


def test_absender_ohne_verbindung_und_mit_namen_statt_adresse():
    assert hauszugang.absender(anfrage(None)) == "?"
    assert hauszugang.absender(anfrage("testclient")) == "testclient"
    assert len(hauszugang.absender(anfrage("n" * 500))) == 64


# ---------------------------------------------------------------- Bremse: hart, je Absender und Konto

def test_nach_fuenf_fehlversuchen_ist_pause_und_jede_runde_doppelt_so_lang():
    uhr = Uhr()
    b = hauszugang.Anmeldebremse(uhr=uhr)
    for _ in range(4):
        b.fehlversuch("a", "konto")
    assert b.gesperrt_s("a", "konto") == 0
    b.fehlversuch("a", "konto")
    assert b.gesperrt_s("a", "konto") == 300 and b.gesperrt_minuten("a", "konto") == 5
    uhr.jetzt += 299
    assert b.gesperrt_s("a", "konto") == 1 and b.gesperrt_minuten("a", "konto") == 1
    uhr.jetzt += 1
    assert b.gesperrt_s("a", "konto") == 0
    b.fehlversuch("a", "konto")                       # sechster: 10 Minuten
    assert b.gesperrt_s("a", "konto") == 600
    for _ in range(10):                               # der Deckel: 5 Minuten * 2^5
        uhr.jetzt += 20000
        b.fehlversuch("a", "konto")
    assert b.gesperrt_s("a", "konto") == 300 * 32


def test_die_sperre_trifft_nur_diesen_absender_und_dieses_konto():
    b = hauszugang.Anmeldebremse(uhr=Uhr())
    for _ in range(6):
        b.fehlversuch("fremd", "daniel")
    assert b.gesperrt_s("fremd", "daniel") > 0
    assert b.gesperrt_s("daheim", "daniel") == 0      # derselbe Mensch von woanders: nicht ausgesperrt
    assert b.gesperrt_s("fremd", "nathalie") == 0


def test_erfolg_loescht_den_zaehler():
    b = hauszugang.Anmeldebremse(uhr=Uhr())
    for _ in range(4):
        b.fehlversuch("a", "konto")
    b.erfolg("a", "konto")
    assert b.eintraege() == 0
    for _ in range(4):
        b.fehlversuch("a", "konto")
    assert b.gesperrt_s("a", "konto") == 0


# ---------------------------------------------------------------- Bremse: der Speicher bleibt klein

def test_unbekannte_namen_werden_nie_zum_schluessel():
    b = hauszugang.Anmeldebremse(uhr=Uhr())
    for _ in range(3):
        b.fehlversuch("a", None)
    b.fehlversuch("a", "")
    b.fehlversuch("a", None)
    assert b.eintraege() == 1 and b.gesperrt_s("a", None) > 0
    # ... und ein noch so langer Name oder Absender wird gekürzt
    b.fehlversuch("x" * 100000, "y" * 100000)
    assert all(len(absender) <= 64 and len(konto) <= 64 for absender, konto in b._eintraege)


def test_die_zahl_der_eintraege_ist_begrenzt_und_der_aelteste_faellt_heraus():
    uhr = Uhr()
    b = hauszugang.Anmeldebremse(hoechstens=10, uhr=uhr, schlaf=lambda sekunden: None)
    for i in range(50):
        uhr.jetzt += 1
        b.fehlversuch(f"192.0.2.{i}", "konto")
    assert b.eintraege() == 10
    assert ("192.0.2.49", "konto") in b._eintraege and ("192.0.2.0", "konto") not in b._eintraege


def test_eintraege_altern():
    uhr = Uhr()
    b = hauszugang.Anmeldebremse(vergessen_s=3600, uhr=uhr)
    for _ in range(4):
        b.fehlversuch("alt", "konto")
    uhr.jetzt += 3601
    b.fehlversuch("neu", "konto")                     # räumt beim Vermerken auf
    assert b.eintraege() == 1 and ("alt", "konto") not in b._eintraege
    b.fehlversuch("alt", "konto")                     # zählt wieder von vorn: der fünfte wäre die Sperre gewesen
    assert b.gesperrt_s("alt", "konto") == 0


def test_eine_laufende_sperre_altert_nicht_weg():
    uhr = Uhr()
    b = hauszugang.Anmeldebremse(sperre_s=7200, vergessen_s=60, uhr=uhr)
    for _ in range(5):
        b.fehlversuch("a", "konto")
    uhr.jetzt += 3600
    b.fehlversuch("b", "konto")
    assert b.gesperrt_s("a", "konto") == 3600


# ---------------------------------------------------------------- Bremse: weich, je Konto

def test_weiche_bremse_verzoegert_ab_dem_elften_fehlversuch_auf_ein_konto():
    geschlafen = []
    b = hauszugang.Anmeldebremse(uhr=Uhr(), schlaf=geschlafen.append)
    for i in range(10):
        b.fehlversuch(f"192.0.2.{i}", "konto")        # zehn verschiedene Absender, jeder einmal
    assert geschlafen == []
    b.fehlversuch("192.0.2.200", "konto")
    assert geschlafen == [1.0]
    # Niemand ist dadurch gesperrt -- ein Fremder kann anderen damit nichts tun.
    assert b.gesperrt_s("192.0.2.201", "konto") == 0 and b.gesperrt_s("192.0.2.200", "konto") == 0
    b.fehlversuch("192.0.2.9", "anderes")             # ein anderes Konto ist nicht betroffen
    assert geschlafen == [1.0]


def test_weiche_bremse_vergisst_nach_dem_fenster():
    uhr, geschlafen = Uhr(), []
    b = hauszugang.Anmeldebremse(uhr=uhr, schlaf=geschlafen.append)
    for i in range(11):
        b.fehlversuch(f"192.0.2.{i}", "konto")
    assert len(geschlafen) == 1
    uhr.jetzt += 901
    b.fehlversuch("192.0.2.99", "konto")
    assert len(geschlafen) == 1


def test_weiche_bremse_haelt_hoechstens_vier_anfragen_zugleich_auf():
    b = hauszugang.Anmeldebremse(uhr=Uhr(), weich_ab=0)
    aufgehalten, vermerkt = [], []

    def schlaf(sekunden):
        # WÄHREND einer wartet, kommt der nächste Fehlversuch -- so stehen sie ineinander wie gleichzeitige Anfragen.
        aufgehalten.append(sekunden)
        if len(vermerkt) < 6:
            vermerkt.append(1)
            b.fehlversuch(f"192.0.2.{len(vermerkt)}", "konto")

    b._schlaf = schlaf
    vermerkt.append(1)
    b.fehlversuch("192.0.2.100", "konto")
    # Vier warten ineinander; der fünfte findet keinen Platz mehr und geht ohne Warten durch.
    assert len(aufgehalten) == 4 and len(vermerkt) == 5 and b._wartende == 0


# ---------------------------------------------------------------- Anmeldung (Token)

def _db(zuletzt):
    v = sqlite3.connect(":memory:")
    v.row_factory = sqlite3.Row
    v.execute("CREATE TABLE anmeldungen (token TEXT PRIMARY KEY, person TEXT, zuletzt TEXT NOT NULL)")
    v.execute("INSERT INTO anmeldungen VALUES ('t1', 'daniel', ?)", (zuletzt,))
    v.commit()
    return v


def _vor(**spanne):
    return (datetime.now(timezone.utc) - timedelta(**spanne)).isoformat(timespec="seconds")


def _zuletzt(v):
    z = v.execute("SELECT zuletzt FROM anmeldungen WHERE token='t1'").fetchone()
    return z["zuletzt"] if z else None


def test_anmeldung_gilt_und_wird_hoechstens_stuendlich_nachgefuehrt():
    frisch = _vor(minutes=20)
    v = _db(frisch)
    assert hauszugang.anmeldung_pruefen(v, "t1")["person"] == "daniel"
    assert _zuletzt(v) == frisch                      # innerhalb der Stunde wird nichts geschrieben
    alt = _vor(hours=2)
    v = _db(alt)
    assert hauszugang.anmeldung_pruefen(v, "t1") is not None
    assert _zuletzt(v) > alt


def test_anmeldung_verfaellt_nach_90_tagen_ohne_benutzung():
    v = _db(_vor(days=89))
    assert hauszugang.anmeldung_pruefen(v, "t1") is not None
    v = _db(_vor(days=91))
    assert hauszugang.anmeldung_pruefen(v, "t1") is None
    assert _zuletzt(v) is None                        # die abgelaufene Zeile ist weg


def test_unbekanntes_oder_leeres_token():
    v = _db(_vor(minutes=1))
    for token in (None, "", "gibt-es-nicht", 17):
        assert hauszugang.anmeldung_pruefen(v, token) is None


def test_unlesbarer_zeitstempel_sperrt_niemanden_aus():
    v = _db("irgendwas")
    assert hauszugang.anmeldung_pruefen(v, "t1") is not None
    datetime.fromisoformat(_zuletzt(v))               # steht jetzt richtig da
    v = _db("2026-11-01T10:00:00")                    # ohne Zeitzone: gilt als UTC, kein Absturz
    assert hauszugang.anmeldung_pruefen(v, "t1") is not None


# ---------------------------------------------------------------- Größe einer Anfrage

def _dienst(sonst=None, innen=None):
    dienst = FastAPI()
    if innen:
        dienst.middleware("http")(innen)
    dienst.add_middleware(hauszugang.Koerpergrenze, wege={"/klein": 100}, sonst=sonst, meldung_sonst="zu viel")

    @dienst.post("/klein")
    def klein(daten: dict):
        return {"felder": len(daten)}

    @dienst.post("/gross")
    def gross(daten: dict):
        return {"felder": len(daten)}

    return TestClient(dienst)


def _stuecke(n, groesse=40):
    for _ in range(n):
        yield b"x" * groesse


def test_angekuendigte_uebergroesse_wird_abgewiesen():
    k = _dienst()
    assert k.post("/klein", json={"a": 1}).json() == {"felder": 1}
    r = k.post("/klein", json={"a": "x" * 200})
    assert r.status_code == 413 and r.json() == {"detail": "Die Anfrage ist zu groß"}
    assert r.headers["connection"] == "close"
    assert k.post("/gross", json={"a": "x" * 200}).status_code == 200      # anderer Pfad, keine Grenze


def test_angekuendigte_uebergroesse_erreicht_den_dienst_gar_nicht():
    """Die erste der zwei Prüfungen für sich: Bei angekündigter Übergröße wird kein Byte gelesen und der Dienst
    nicht einmal gerufen (beim Zählen während des Lesens fiele dieselbe Anfrage auch auf -- nur später)."""
    gerufen, gesendet = [], []

    async def dienst(scope, receive, send):
        gerufen.append("dienst")

    async def receive():
        gerufen.append("gelesen")
        return {"type": "http.request", "body": b"x" * 500, "more_body": False}

    async def send(nachricht):
        gesendet.append(nachricht)

    scope = {"type": "http", "path": "/klein", "headers": [(b"content-length", b"500")]}
    asyncio.run(hauszugang.Koerpergrenze(dienst, wege={"/klein": 100})(scope, receive, send))
    assert gerufen == [] and gesendet[0]["status"] == 413
    # Unter der Grenze und auf einem Pfad ohne Grenze wird der Dienst gerufen.
    scope["headers"] = [(b"content-length", b"50")]
    asyncio.run(hauszugang.Koerpergrenze(dienst, wege={"/klein": 100})(scope, receive, send))
    asyncio.run(hauszugang.Koerpergrenze(dienst, wege={"/anders": 100})(scope, receive, send))
    assert gerufen == ["dienst", "dienst"]


def test_uebergroesse_in_stuecken_wird_beim_lesen_abgewiesen():
    k = _dienst()
    r = k.post("/klein", content=_stuecke(10), headers={"Content-Type": "application/json"})
    assert "content-length" not in r.request.headers                       # wirklich ohne angekündigte Länge
    assert r.status_code == 413 and r.json() == {"detail": "Die Anfrage ist zu groß"}
    # Kleine Stücke unter der Grenze gehen durch -- und der Dienst antwortet danach normal weiter.
    r = k.post("/klein", content=iter([b'{"a":', b' 1}']), headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and r.json() == {"felder": 1}


def test_grenze_fuer_alle_uebrigen_wege():
    k = _dienst(sonst=300)
    assert k.post("/gross", json={"a": "x" * 200}).status_code == 200
    r = k.post("/gross", json={"a": "x" * 400})
    assert r.status_code == 413 and r.json() == {"detail": "zu viel"}
    r = k.post("/gross", content=_stuecke(20), headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json() == {"detail": "zu viel"}
    assert k.post("/klein", json={"a": "x" * 200}).status_code == 413      # der eigene Pfad bleibt enger


def test_grenze_haelt_auch_hinter_einer_weiteren_schicht():
    """Beide Dienste haben eine eigene Schicht (@app.middleware) zwischen dieser Prüfung und dem Endpunkt."""
    async def schicht(anfrage, weiter):
        antwort = await weiter(anfrage)
        antwort.headers["X-Schicht"] = "1"
        return antwort

    k = _dienst(innen=schicht)
    assert k.post("/klein", json={"a": 1}).headers["x-schicht"] == "1"
    r = k.post("/klein", content=_stuecke(10), headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json() == {"detail": "Die Anfrage ist zu groß"}
    assert k.post("/klein", json={"a": 1}).status_code == 200


# ---------------------------------------------------------------- Schreibprobe beim Start

def _inhalt(ordner):
    """Datenbank und Schreibprotokoll (-wal). Die Datei -shm zählt nicht: Das ist SQLites flüchtiges Verzeichnis
    zum Protokoll samt Sperren, es ändert sich bei jedem Zugriff und trägt keine Daten."""
    return {p.name: p.read_bytes() for p in sorted(ordner.iterdir()) if p.is_file() and not p.name.endswith("-shm")}


@pytest.mark.parametrize("wal", [True, False])
def test_schreibprobe_laesst_einen_beschreibbaren_datenordner_durch_und_aendert_nichts(tmp_path, wal):
    v = sqlite3.connect(tmp_path / "d.sqlite3")
    if wal:
        v.execute("PRAGMA journal_mode=WAL")
    v.execute("CREATE TABLE t (a)")
    v.execute("INSERT INTO t VALUES (7)")
    v.commit()
    vorher = _inhalt(tmp_path)
    hauszugang.schreibprobe(v, str(tmp_path), str(tmp_path / "gibt-es-noch-nicht"))
    hauszugang.schreibprobe(v, str(tmp_path))             # auch ein zweites Mal -- es bleibt nichts zurück
    assert _inhalt(tmp_path) == vorher and vorher         # an den Daten hat sich kein Byte geändert
    assert not v.in_transaction                           # die Probe hält nichts fest ...
    assert [z[0] for z in v.execute("SELECT name FROM sqlite_master")] == ["t"]
    v.execute("INSERT INTO t VALUES (1)")                 # ... und danach lässt sich normal schreiben
    v.commit()


def test_schreibprobe_meldet_eine_nur_lesbare_datenbank(tmp_path):
    """So öffnet SQLite eine Datei, die einem anderen Benutzer gehört: lesen geht, schreiben nicht."""
    pfad = tmp_path / "d.sqlite3"
    v = sqlite3.connect(pfad)
    v.execute("CREATE TABLE t (a)")
    v.commit()
    v.close()
    nur_lesen = sqlite3.connect(f"file:{pfad}?mode=ro", uri=True)
    assert nur_lesen.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0     # Lesen geht -- das ist das Tückische
    with pytest.raises(RuntimeError, match="Datenbank ist für den Benutzer .* nicht beschreibbar"):
        hauszugang.schreibprobe(nur_lesen, str(tmp_path))


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 0)() == 0, reason="root darf überall schreiben")
def test_schreibprobe_meldet_einen_ordner_ohne_schreibrecht(tmp_path):
    v = sqlite3.connect(tmp_path / "d.sqlite3")
    zu = tmp_path / "fotos"
    zu.mkdir()
    zu.chmod(0o555)
    try:
        with pytest.raises(RuntimeError, match="fotos ist für den Benutzer .* nicht beschreibbar"):
            hauszugang.schreibprobe(v, str(tmp_path), str(zu))
    finally:
        zu.chmod(0o755)
