import io, os, sys, tempfile
import pytest

# Die Haus-Teile (Küchen-Dashboard, Selbstupdate) sind in den meisten Tests dabei; test_oeffentlich.py schaltet sie ab.
os.environ["HAUSFUNKTIONEN"] = "1"

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


@pytest.fixture()
def client(monkeypatch):
    """Frischer Server mit leerer Datenbank in einem Wegwerf-Ordner. Die echte
    Bilderkennung wird NIE gefragt -- erkennung.erkennen ist ersetzt."""
    import db
    tmp = tempfile.mkdtemp()
    monkeypatch.setattr(db, "DATEN", tmp)
    monkeypatch.setattr(db, "PFAD", os.path.join(tmp, "fundus.sqlite3"))
    monkeypatch.setattr(db, "FOTOS", os.path.join(tmp, "fotos"))
    monkeypatch.setenv("PASSWORT", "geheim123")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_KI_URL", raising=False)       # nie das echte Claude (03.11.2026)
    monkeypatch.delenv("CLAUDE_KI_SCHLUESSEL", raising=False)
    monkeypatch.delenv("DEMO", raising=False)
    from fastapi.testclient import TestClient
    import app as servermodul
    # Die Anmeldebremse lebt im Arbeitsspeicher des Moduls (seit 04.12.2026, vorher in der Datenbank) -- ohne das
    # sperrten die Fehlversuche des einen Tests den nächsten aus.
    servermodul.BREMSE.leeren()
    with TestClient(servermodul.app) as c:
        token = c.post("/api/anmelden", json={"passwort": "geheim123", "geraet": "test"}).json()["token"]
        c.headers["X-Token"] = token
        yield c
        # Nach keinem Test darf eine Änderung offen stehen, auch nicht nach abgelehnten Anfragen (23.12.2026)
        assert schreibsperre_frei(db.PFAD), "eine Anfrage hat die Datenbank gesperrt zurückgelassen"


def schreibsperre_frei(pfad, warten_s=3) -> bool:
    import sqlite3
    v = sqlite3.connect(pfad, timeout=warten_s)
    try:
        v.execute("BEGIN IMMEDIATE")
        v.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        v.close()


def jpeg(farbe=(200, 120, 40), groesse=(800, 600)) -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", groesse, farbe).save(b, "JPEG")
    return b.getvalue()
