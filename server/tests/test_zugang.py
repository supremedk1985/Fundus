"""Die Anmeldung von außen (Durchsicht 04.12.2026): Die Bremse darf sich nicht gegen die wenden lassen, die
hineindürfen, und eine Anmeldung gilt 90 Tage ab der letzten Benutzung.

„Von außen“ heißt hier wie im Betrieb: Der Reverse Proxy stempelt die Anfrage mit X-Von-Aussen und nennt den
Absender in X-Forwarded-For. Den Baustein selbst prüft test_hauszugang.py.
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

RICHTIG = {"passwort": "geheim123"}
FALSCH = {"passwort": "falsch"}


def aussen(adresse):
    return {"X-Von-Aussen": "1", "X-Forwarded-For": adresse}


def _bremse():
    import app as servermodul
    return servermodul.BREMSE


def test_ein_fremder_sperrt_nur_sich_selbst_aus(client):
    fremd = aussen("203.0.113.9")
    for _ in range(5):
        assert client.post("/api/anmelden", json=FALSCH, headers=fremd).status_code == 401
    gesperrt = client.post("/api/anmelden", json=RICHTIG, headers=fremd)
    assert gesperrt.status_code == 429
    assert gesperrt.json()["detail"] == "Zu viele falsche Versuche. Bitte in 5 Minuten nochmal."
    englisch = client.post("/api/anmelden", json=RICHTIG, headers={**fremd, "Accept-Language": "en"})
    assert englisch.json()["detail"] == "Too many wrong attempts. Please try again in 5 minutes."
    # Gegenprobe: Wer das Passwort kennt, kommt weiter hinein -- von unterwegs (anderer Absender) und zu Hause.
    assert client.post("/api/anmelden", json=RICHTIG, headers=aussen("198.51.100.7")).status_code == 200
    assert client.post("/api/anmelden", json=RICHTIG).status_code == 200


def test_viele_fremde_sperren_niemanden_aus(client, monkeypatch):
    """Vorher sperrten 20 Fehlversuche von irgendwem das Konto für ALLE. Hier sind es 60 von 12 Adressen."""
    monkeypatch.setattr(_bremse(), "_schlaf", lambda sekunden: None)
    for i in range(12):
        for _ in range(5):
            client.post("/api/anmelden", json=FALSCH, headers=aussen(f"203.0.113.{i}"))
    assert client.post("/api/anmelden", json=RICHTIG, headers=aussen("203.0.113.3")).status_code == 429
    assert client.post("/api/anmelden", json=RICHTIG, headers=aussen("198.51.100.7")).status_code == 200
    assert client.post("/api/anmelden", json=RICHTIG).status_code == 200
    assert client.get("/api/kisten").status_code == 200       # und wer angemeldet ist, merkt davon ohnehin nichts


def test_ohne_stempel_bringt_eine_erfundene_absenderzeile_keine_frischen_versuche(client):
    for i in range(5):
        client.post("/api/anmelden", json=FALSCH, headers={"X-Forwarded-For": f"10.0.0.{i}"})
    assert client.post("/api/anmelden", json=RICHTIG, headers={"X-Forwarded-For": "10.0.9.9"}).status_code == 429


def test_von_aussen_zaehlt_der_eintrag_des_reverse_proxy_nicht_der_erfundene_davor(client):
    for i in range(5):
        client.post("/api/anmelden", json=FALSCH,
                    headers={"X-Von-Aussen": "1", "X-Forwarded-For": f"10.0.0.{i}, 203.0.113.9"})
    r = client.post("/api/anmelden", json=RICHTIG, headers={"X-Von-Aussen": "1", "X-Forwarded-For": "10.7.7.7, 203.0.113.9"})
    assert r.status_code == 429


def test_viele_absender_fuellen_den_speicher_nicht(client, monkeypatch):
    monkeypatch.setattr(_bremse(), "hoechstens", 20)
    monkeypatch.setattr(_bremse(), "_schlaf", lambda sekunden: None)
    for i in range(45):
        client.post("/api/anmelden", json=FALSCH, headers=aussen(f"203.0.113.{i}"))
    assert _bremse().eintraege() == 20
    assert client.post("/api/anmelden", json=RICHTIG, headers=aussen("198.51.100.7")).status_code == 200


def test_erfolg_loescht_die_fehlversuche(client):
    fremd = aussen("203.0.113.9")
    for _ in range(4):
        client.post("/api/anmelden", json=FALSCH, headers=fremd)
    assert client.post("/api/anmelden", json=RICHTIG, headers=fremd).status_code == 200
    assert _bremse().eintraege() == 0


def test_die_letzte_minute_der_pause_heisst_eine_minute(client, monkeypatch):
    fremd = aussen("203.0.113.9")
    for _ in range(5):
        client.post("/api/anmelden", json=FALSCH, headers=fremd)
    monkeypatch.setattr(_bremse(), "gesperrt_minuten", lambda absender, konto: 1)
    assert client.post("/api/anmelden", json=RICHTIG, headers=fremd).json()["detail"] == \
        "Zu viele falsche Versuche. Bitte in einer Minute nochmal."
    r = client.post("/api/anmelden", json=RICHTIG, headers={**fremd, "Accept-Language": "en"})
    assert r.json()["detail"] == "Too many wrong attempts. Please try again in one minute."


def test_die_anmeldung_nimmt_nur_einen_kleinen_koerper(client):
    r = client.post("/api/anmelden", json={"passwort": "x" * 5000})
    assert r.status_code == 413 and r.json()["detail"] == "Die Anfrage ist zu groß"

    def stuecke():
        yield b'{"passwort": "'
        for _ in range(64):
            yield b"x" * 1024
        yield b'"}'

    r = client.post("/api/anmelden", content=stuecke(), headers={"Content-Type": "application/json"})
    assert "content-length" not in r.request.headers
    assert r.status_code == 413
    assert _bremse().eintraege() == 0                          # bis zur Bremse ist davon nichts gekommen
    assert client.post("/api/anmelden", json={**RICHTIG, "geraet": "Samsung SM-S931B " * 3}).status_code == 200
    # Fotos dürfen weiter groß sein -- die Grenze gilt nur für die Anmeldung.
    from conftest import jpeg
    gross = jpeg(groesse=(3000, 2000)) + b"\0" * (2 * 1024 * 1024)
    assert client.post("/api/fotos", files={"datei": ("a.jpg", gross, "image/jpeg")}).status_code == 200


# ---------------------------------------------------------------- Anmeldung gilt 90 Tage ab der letzten Benutzung

def _vor(**spanne):
    return (datetime.now(timezone.utc) - timedelta(**spanne)).isoformat(timespec="seconds")


def _zuletzt_setzen(token, wert):
    import db
    db.V.execute("UPDATE anmeldungen SET zuletzt=? WHERE token=?", (wert, token))
    db.V.commit()


def _zuletzt(token):
    import db
    z = db.V.execute("SELECT zuletzt FROM anmeldungen WHERE token=?", (token,)).fetchone()
    return z["zuletzt"] if z else None


def test_die_anmeldung_gilt_90_tage_ab_der_letzten_benutzung(client):
    token = client.headers["X-Token"]
    frisch = _vor(minutes=30)
    _zuletzt_setzen(token, frisch)
    assert client.get("/api/kisten").status_code == 200
    assert _zuletzt(token) == frisch                           # nicht mehr bei jeder Anfrage geschrieben
    alt = _vor(days=80)
    _zuletzt_setzen(token, alt)
    assert client.get("/api/kisten").status_code == 200
    assert _zuletzt(token) > alt                               # benutzt: die 90 Tage laufen neu
    _zuletzt_setzen(token, _vor(days=91))
    r = client.get("/api/kisten")
    assert r.status_code == 401 and r.json()["detail"] == "Die Anmeldung gilt nicht mehr. Bitte neu anmelden."
    assert _zuletzt(token) is None


def test_alte_anmeldungen_bleiben_beim_umstellen_gueltig(client):
    """Eine Datenbank aus der Zeit, als Anmeldungen nie abliefen: Der erste Start mit der neuen Regel darf kein
    Gerät hinauswerfen, auch keines, das seit zwei Jahren nicht benutzt wurde."""
    import db
    token = client.headers["X-Token"]
    _zuletzt_setzen(token, _vor(days=700))
    db.V.execute("INSERT INTO anmeldungen (token, geraet, angelegt_am, zuletzt) VALUES ('uralt', 'Tablet', ?, ?)",
                 (_vor(days=800), "2024-01-01T08:00:00+00:00"))
    db.V.execute("DELETE FROM einstellungen WHERE schluessel='anmeldungen_gleitend_seit'")    # Stand vor dem Umstellen
    db.V.commit()
    db.einrichten(None)                                        # der erste Start der neuen Fassung
    assert client.get("/api/kisten").status_code == 200
    assert client.get("/api/kisten", headers={"X-Token": "uralt"}).status_code == 200
    assert _zuletzt("uralt") > _vor(minutes=5)
    assert db.einstellung("anmeldungen_gleitend_seit")


def test_der_umzug_laeuft_nur_einmal(client):
    """Jeder weitere Start lässt die Zeitstempel in Ruhe -- sonst liefe nie wieder eine Anmeldung ab."""
    import db
    token = client.headers["X-Token"]
    assert db.einstellung("anmeldungen_gleitend_seit")         # schon der erste Start hat den Merker gesetzt
    _zuletzt_setzen(token, _vor(days=100))
    db.einrichten(None)
    assert client.get("/api/kisten").status_code == 401


def test_der_dienst_startet_nicht_wenn_er_seine_daten_nicht_beschreiben_darf(client, monkeypatch):
    """Lieber gar nicht starten als grün aussehen und beim ersten Speichern scheitern. Geprüft werden die
    Datenbank und alle Ordner, in die der Dienst schreibt."""
    import app as servermodul
    import db
    from fastapi.testclient import TestClient
    gefragt = []

    def probe(v, *ordner):
        gefragt.extend(ordner)
        raise RuntimeError("nicht beschreibbar")

    monkeypatch.setattr(servermodul.hauszugang, "schreibprobe", probe)
    with pytest.raises(RuntimeError, match="nicht beschreibbar"):
        with TestClient(servermodul.app):
            pass
    assert gefragt == [db.DATEN, db.FOTOS] + [os.path.join(db.DATEN, n) for n in ("masken", "vorschlaege", "sicherungen")]
