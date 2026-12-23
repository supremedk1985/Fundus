"""Code-Durchsicht vom 23.12.2026: FU2 (Drehen ohne Qualitätsverlust), FU3 (nicht für jede Sache neu zählen), FU4 (Gelöschtes zurückholen,
Kopie vor dem Zusammenlegen), FA1 (der Server addiert), FA3 (ein zweiter Versuch legt nichts doppelt an)."""
import io, os
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, ImageChops
import pytest


def bild(groesse=(640, 480)) -> bytes:
    """Ein Bild mit Kanten und Verläufen, an dem man Verluste sieht"""
    b = Image.effect_noise(groesse, 60).convert("RGB")
    aus = io.BytesIO(); b.save(aus, "JPEG", quality=95)
    return aus.getvalue()


def foto(client, roh=None):
    return client.post("/api/fotos", files={"datei": ("a.jpg", roh or bild(), "image/jpeg")}).json()["id"]


@pytest.fixture()
def kiste(client):
    return client.post("/api/kisten", json={"laenge": 400, "breite": 300, "hoehe": 200}).json()["code"]


def neu(client, kiste, **d):
    r = client.post("/api/sachen", json={"kiste": kiste, "name": "Widerstand", "menge": "3", **d}); assert r.status_code == 200, r.text
    return r.json()


def laden(client, fid, gross=True):
    r = client.get(f"/api/fotos/{fid}" + ("?gross=1" if gross else "")); assert r.status_code == 200
    return Image.open(io.BytesIO(r.content)).convert("RGB")


def abstand(a, b):
    h = ImageChops.difference(a, b).convert("L").histogram()
    return sum(i * n for i, n in enumerate(h)) / sum(h)


def test_viermal_gedreht_ist_wie_nie_gedreht(client):
    fid = foto(client); vorher = open(os.path.join(__import__("db").FOTOS, fid + ".jpg"), "rb").read()
    for _ in range(4):
        assert client.post(f"/api/fotos/{fid}/drehen", json={"grad": 90}).status_code == 200
    assert open(os.path.join(__import__("db").FOTOS, fid + ".jpg"), "rb").read() == vorher


def test_viele_drehungen_verlieren_nicht_mehr_als_eine(client):
    fid = foto(client); recht = laden(client, fid).rotate(-90, expand=True)
    for _ in range(21):
        client.post(f"/api/fotos/{fid}/drehen", json={"grad": 90})
    b = laden(client, fid)
    assert b.size == recht.size and abstand(b, recht) < 2.5
    k = laden(client, fid, gross=False); assert max(k.size) == 400 and k.size[1] > k.size[0]


def test_nach_einer_anderen_bearbeitung_dreht_er_das_neue_bild(client):
    import db
    fid = foto(client); client.post(f"/api/fotos/{fid}/drehen", json={"grad": 90})
    Image.new("RGB", (300, 200), (10, 200, 30)).save(os.path.join(db.FOTOS, fid + ".jpg"), "JPEG")
    client.post(f"/api/fotos/{fid}/drehen", json={"grad": 90}); b = laden(client, fid)
    assert b.size == (200, 300) and b.getpixel((100, 100))[1] > 150


def test_dazulegen_rechnet_der_server(client, kiste):
    s = neu(client, kiste)
    # Zwei Aufnahmen derselben Sache, beide erkannt, als noch 3 dalagen
    for kennung in ("aufnahme-1", "aufnahme-2"):
        r = client.patch(f"/api/sachen/{s['id']}", json={"dazu": "1", "kennung": kennung}); assert r.status_code == 200
    assert r.json()["menge"] == "5"
    assert client.patch(f"/api/sachen/{s['id']}", json={"dazu": "1", "kennung": "aufnahme-2"}).json()["menge"] == "5"    # nur die Antwort ging verloren
    assert client.patch(f"/api/sachen/{s['id']}", json={"dazu": ""}).json()["menge"] == "6"


@pytest.mark.parametrize("alt, dazu, soll", [("50 Stück", "20", "70 Stück"), ("ca. 25", "", "ca. 26"), ("", "", "2"), ("Rolle", "3", "4 Rolle"), ("0", "2 Stück", "2")])
def test_menge_dazu_wie_in_der_app(client, alt, dazu, soll):
    import app
    assert app.menge_dazu(alt, dazu) == soll


def test_viele_zugleich_dazulegen(client, kiste):
    s = neu(client, kiste, menge="0")
    with ThreadPoolExecutor(8) as p:
        assert all(r.status_code == 200 for r in p.map(lambda i: client.patch(f"/api/sachen/{s['id']}", json={"dazu": "1", "kennung": f"zugleich-{i}"}), range(24)))
    assert client.get(f"/api/sachen/{s['id']}").json()["menge"] == "24"


def test_zweiter_versuch_legt_nichts_doppelt_an(client, kiste):
    with ThreadPoolExecutor(6) as p:
        ids = {r.json()["id"] for r in p.map(lambda _: client.post("/api/sachen", json={"kiste": kiste, "name": "Relais", "menge": "1", "kennung": "aufnahme-x1"}), range(6))}
    assert len(ids) == 1 and [s["name"] for s in client.get("/api/sachen").json()["sachen"]] == ["Relais"]
    assert neu(client, kiste, name="Relais")["id"] not in ids          # ohne Kennung wie bisher


def test_geloeschtes_kommt_zurueck(client, kiste):
    f = foto(client); s = neu(client, kiste, name="Lötkolben", notiz="von Opa", fotos=[f])
    p = client.post("/api/projekte", json={"name": "Lampe"}).json()
    client.post(f"/api/projekte/{p['id']}/teile", json={"sache_id": s["id"]})
    assert client.delete(f"/api/sachen/{s['id']}").status_code == 200 and client.get(f"/api/sachen/{s['id']}").status_code == 404
    z = client.post(f"/api/sachen/{s['id']}/zurueckholen"); assert z.status_code == 200, z.text
    z = z.json(); assert (z["name"], z["notiz"], z["fotos"], z["kiste"]["code"]) == ("Lötkolben", "von Opa", [f], kiste)
    assert client.get(f"/api/projekte/{p['id']}").json()["teile"][0]["sache_id"] == s["id"]
    assert client.post(f"/api/sachen/{s['id']}/zurueckholen").status_code == 404 and client.post("/api/sachen/999/zurueckholen").status_code == 404


def test_vor_dem_zusammenlegen_entsteht_eine_kopie(client, kiste, monkeypatch):
    import app, db, sqlite3
    monkeypatch.setattr(app, "SICHERUNGEN_HOECHSTENS", 2)
    for i in range(3):
        a, b = neu(client, kiste, name=f"A{i}"), neu(client, kiste, name=f"B{i}")
        assert client.post("/api/sachen/zusammenlegen", json={"ziel": a["id"], "quellen": [b["id"]]}).status_code == 200
        import time; time.sleep(1.1)
    ordner = os.path.join(db.DATEN, "sicherungen"); da = sorted(os.listdir(ordner))
    assert len(da) == 2 and all("zusammenlegen" in n for n in da)
    assert sqlite3.connect(os.path.join(ordner, da[-1])).execute("SELECT COUNT(*) FROM sachen WHERE name='B2'").fetchone() == (1,)


def test_katalog_zaehlt_die_kisten_nur_einmal(client, kiste):
    import db
    for i in range(12):
        neu(client, kiste, name=f"Teil {i}")
    fragen = []
    echt = db.V.execute
    db.V.execute = lambda *a: (fragen.append(a[0]), echt(*a))[1]
    try:
        d = client.get("/api/sachen").json()["sachen"]
    finally:
        del db.V.execute
    assert len(d) == 12 and all(s["kiste"]["anzahl"] == 12 for s in d)
    assert sum("SELECT kiste_id, menge FROM sachen" in f for f in fragen) <= 1
    neu(client, kiste, name="Teil 13"); assert client.get("/api/sachen").json()["sachen"][0]["kiste"]["anzahl"] == 13
