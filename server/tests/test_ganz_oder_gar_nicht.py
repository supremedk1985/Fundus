"""Eine Anfrage gilt ganz oder gar nicht (23.12.2026). Vorher blieb nach einer abgelehnten Änderung alles offen, was sie
schon geschrieben hatte: Die Datenbank war gesperrt, und die nächste Anfrage speicherte das Abgelehnte mit ab."""
import sqlite3
import pytest
from conftest import schreibsperre_frei


def lesen(sql, *w):
    """Mit einer eigenen Verbindung: was wirklich gespeichert ist, nicht was eine offene Änderung vorgaukelt"""
    import db
    v = sqlite3.connect(db.PFAD, timeout=2)
    try:
        return v.execute(sql, w).fetchall()
    finally:
        v.close()


def frei():
    import db
    return schreibsperre_frei(db.PFAD, 1)


@pytest.fixture()
def volles_fach(client):
    r = client.post("/api/regale", json={"raum": "Keller", "name": "R", "reihen": [{"breit": 1, "hoch": 1}]}).json()
    masse = {"raum": "Keller", "laenge": 400, "breite": 300, "hoehe": 200}
    a, b = (client.post("/api/kisten", json=masse).json()["code"] for _ in range(2))
    assert client.patch(f"/api/kisten/{a}", json={"regal": r["id"], "reihe": 1, "platz": 1}).status_code == 200
    return r["id"], b


def test_abgelehnte_kiste_laesst_nichts_zurueck(client, volles_fach):
    regal, b = volles_fach
    r = client.patch(f"/api/kisten/{b}", json={"notiz": "HALB", "regal": regal, "reihe": 1, "platz": 1})
    assert r.status_code == 409
    assert frei()
    assert lesen("SELECT notiz FROM kisten WHERE code=?", b) == [("",)]


def test_die_naechste_aenderung_speichert_das_abgelehnte_nicht_mit(client, volles_fach):
    regal, b = volles_fach
    client.patch(f"/api/kisten/{b}", json={"notiz": "HALB", "regal": regal, "reihe": 1, "platz": 1})
    for i in range(12):     # alle Threads des Pools kommen dran
        assert client.post("/api/raeume", json={"name": f"Raum {i}"}).status_code == 200
    assert lesen("SELECT notiz FROM kisten WHERE code=?", b) == [("",)]


def test_falsche_reihen_legen_keinen_raum_an(client):
    assert client.post("/api/regale", json={"raum": "Garage", "reihen": "unsinn"}).status_code == 422
    assert frei()
    assert lesen("SELECT count(*) FROM raeume WHERE name='Garage'") == [(0,)]


def test_regal_umbenennen_und_zu_klein_machen_geht_nur_zusammen(client, volles_fach):
    regal, _ = volles_fach
    client.patch(f"/api/regale/{regal}", json={"reihen": [{"breit": 2, "hoch": 1}, {"breit": 1, "hoch": 1}]})
    kiste = client.get("/api/kisten").json()["kisten"][0]["code"]
    assert client.patch(f"/api/kisten/{kiste}", json={"regal": regal, "reihe": 2, "platz": 1}).status_code == 200
    r = client.patch(f"/api/regale/{regal}", json={"name": "Neu", "reihen": [{"breit": 1, "hoch": 1}]})
    assert r.status_code == 409
    assert frei()
    assert lesen("SELECT name FROM regale WHERE id=?", regal) == [("R",)]


def test_auch_ein_unerwarteter_fehler_nimmt_alles_zurueck(client, monkeypatch):
    import app as srv
    monkeypatch.setattr(srv, "_kiste_json", lambda *a, **k: 1 / 0)
    vorher = lesen("SELECT count(*) FROM kisten")
    monkeypatch.setattr(srv, "_stapel_einreihen", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        client.post("/api/kisten", json={"laenge": 400, "breite": 300, "hoehe": 200, "stapel": "A"})
    assert frei()
    assert lesen("SELECT count(*) FROM kisten") == vorher


def test_async_endpunkte_werden_abgewiesen():
    import app as srv

    async def falsch():
        return {}
    with pytest.raises(TypeError):
        srv.GanzOderGarNicht("/x", falsch)
