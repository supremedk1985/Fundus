"""Gemeinsamer Zugang der Haus-Dienste (MachIchGleich, Fundus): wer fragt, die Anmeldebremse, wie lange eine
Anmeldung gilt, wie groß eine Anfrage sein darf -- und die Probe beim Start, ob der Dienst seine Daten beschreiben darf.

Diese Datei liegt -- wie hausdienst.py -- als KOPIE in jedem Dienst, weil jeder sein eigenes Docker-Abbild baut und
ein Abbild nichts außerhalb seines Ordners sieht. Die Kopien müssen byte-gleich bleiben: eine Änderung gehört in alle
Dienste zugleich (in der Haus-Installation meldet `kopien-pruefen.sh` neben dem Fundus, ob sie gleich sind).

Bis 04.12.2026 löste jeder Dienst das für sich und verschieden: Bremse im Arbeitsspeicher gegen Bremse in der
Datenbank, Anmeldung für 90 Tage gegen Anmeldung für immer. Beide Fassungen ließen sich von außen gegen die Benutzer
wenden -- die eine merkte sich jeden beliebig langen Benutzernamen für immer (Speicher füllen, ohne Anmeldung), die
andere sperrte nach 20 Fehlversuchen von irgendwem ALLE aus. Was hier deshalb gilt:

  * Gesperrt wird je ABSENDER und Konto, nie ein Konto für alle. Wer von außen Passwörter rät, sperrt sich selbst aus.
  * Die Bremse merkt sich nur, was der Dienst ihr als bekanntes Konto nennt; alles andere zählt je Absender gemeinsam.
    Einträge altern und sind in der Zahl begrenzt.
  * Dem Absender in `X-Forwarded-For` wird nur geglaubt, wenn der Reverse Proxy die Anfrage als „von außen“
    gestempelt hat. Ohne Stempel zählt die Adresse der Verbindung -- sonst holte sich jeder mit einer selbst
    gesetzten Kopfzeile frische Versuche.
"""
from __future__ import annotations
import ipaddress
import json
import math
import os
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone

# Den Stempel setzt der Reverse Proxy bei jeder Anfrage, die er von außen hereinreicht, zum Beispiel Caddy:
#     reverse_proxy <dienst> {
#         header_up X-Von-Aussen 1
#     }
# `header_up` ÜBERSCHREIBT -- wer die Kopfzeile selbst mitschickt, ändert daran nichts.
STEMPEL = "x-von-aussen"


# ---------------------------------------------------------------- Absender

def _adresse(roh: str) -> str:
    """Eine Adresse als Schlüssel -- oder "", wenn es keine ist. IPv6 zählt als ganzes /64: Ein Anschluss bekommt
    davon 18 Trillionen Adressen, und jede einzeln zu zählen hieße, gar nicht zu zählen."""
    try:
        adr = ipaddress.ip_address((roh or "").strip())
    except ValueError:
        return ""
    if adr.version == 6:
        if adr.ipv4_mapped is not None:
            return str(adr.ipv4_mapped)
        return str(ipaddress.IPv6Network((int(adr) >> 64 << 64, 64)))
    return str(adr)


def absender(request) -> str:
    """Wer fragt? Mit Stempel der LETZTE Eintrag aus X-Forwarded-For -- den hat der Reverse Proxy selbst angehängt;
    was davor steht, kann der Anfragende erfunden haben. Ohne Stempel (oder ohne brauchbaren Eintrag) die Adresse
    der Verbindung."""
    direkt = request.client.host if request.client else ""
    if request.headers.get(STEMPEL):
        gemeldet = _adresse((request.headers.get("x-forwarded-for") or "").rsplit(",", 1)[-1])
        if gemeldet:
            return gemeldet
    return _adresse(direkt) or direkt[:64] or "?"


# ---------------------------------------------------------------- Anmeldebremse

class Anmeldebremse:
    """Bremse gegen das Raten von Passwörtern, im Arbeitsspeicher.

    Hart, je Absender und Konto: Nach `versuche` Fehlversuchen ist für `sperre_s` Sekunden Pause, auch für das
    richtige Passwort (sonst wäre Raten nur langsamer). Jeder weitere Fehlversuch danach verdoppelt die Pause, bis
    zum 2^`stufen`-fachen. Eine gelungene Anmeldung löscht den Zähler; sonst wird er `vergessen_s` nach dem letzten
    Fehlversuch vergessen.

    Weich, je Konto über alle Absender: Kommen in `weich_fenster_s` mehr als `weich_ab` Fehlversuche auf ein Konto
    zusammen, wird jede weitere FALSCHE Antwort um `weich_s` verzögert. Das bremst verteiltes Raten, ohne dass ein
    Fremder damit jemanden aussperren kann: Das richtige Passwort wartet nie. Höchstens `weich_gleichzeitig`
    Anfragen warten zugleich -- sonst ließen sich damit die Arbeitsfäden des Dienstes belegen.

    `konto` ist der Name eines VORHANDENEN Kontos oder None. Unbekannte Namen zählen je Absender gemeinsam: Was
    sich ein Fremder ausdenkt, wird hier nie zum Schlüssel. Mehr als `hoechstens` Einträge gibt es nicht; ist die
    Liste voll, fällt der älteste heraus (das nimmt höchstens eine Bremse weg, es sperrt nie jemanden).

    Der Zustand lebt im Arbeitsspeicher eines Prozesses -- der Dienst läuft mit EINEM uvicorn-Prozess. Ein Neustart
    hebt alle Sperren auf; auslösen kann ihn von außen niemand.
    """
    UNBEKANNT = "?"

    def __init__(self, versuche: int = 5, sperre_s: float = 300, stufen: int = 5, vergessen_s: float = 86400,
                 hoechstens: int = 5000, weich_ab: int = 10, weich_fenster_s: float = 900, weich_s: float = 1.0,
                 weich_gleichzeitig: int = 4, uhr=time.monotonic, schlaf=time.sleep) -> None:
        self.versuche, self.sperre_s, self.stufen = versuche, sperre_s, stufen
        self.vergessen_s, self.hoechstens = vergessen_s, hoechstens
        self.weich_ab, self.weich_fenster_s, self.weich_s = weich_ab, weich_fenster_s, weich_s
        self.weich_gleichzeitig = weich_gleichzeitig
        self._uhr, self._schlaf = uhr, schlaf
        self._sperre = threading.Lock()
        # (absender, konto) -> [fehlversuche, gesperrt_bis, zuletzt]; vorn der älteste Fehlversuch
        self._eintraege: OrderedDict[tuple[str, str], list] = OrderedDict()
        self._konten: dict[str, list] = {}       # konto -> [fehlversuche im Fenster, Beginn des Fensters]
        self._wartende = 0

    def _schluessel(self, absender: str, konto: str | None) -> tuple[str, str]:
        return (str(absender or "?")[:64], str(konto)[:64] if konto else self.UNBEKANNT)

    def _aufraeumen(self, jetzt: float) -> None:
        """Vorn steht der älteste Fehlversuch: abtragen, bis einer noch gilt (gesperrt oder jünger als die Frist)."""
        while self._eintraege:
            _anzahl, gesperrt_bis, zuletzt = next(iter(self._eintraege.values()))
            if gesperrt_bis > jetzt or jetzt - zuletzt <= self.vergessen_s:
                break
            self._eintraege.popitem(last=False)

    def gesperrt_s(self, absender: str, konto: str | None) -> int:
        """Wie viele Sekunden dieser Absender bei diesem Konto noch warten muss; 0 = er darf es versuchen."""
        jetzt = self._uhr()
        with self._sperre:
            e = self._eintraege.get(self._schluessel(absender, konto))
            return math.ceil(e[1] - jetzt) if e and e[1] > jetzt else 0

    def gesperrt_minuten(self, absender: str, konto: str | None) -> int:
        """Dasselbe in angefangenen Minuten, für die Meldung an den Menschen."""
        return (self.gesperrt_s(absender, konto) + 59) // 60

    def fehlversuch(self, absender: str, konto: str | None) -> None:
        """Ein falsches Passwort vermerken. Kehrt bei einem Konto unter Beschuss erst nach `weich_s` zurück."""
        jetzt = self._uhr()
        s = self._schluessel(absender, konto)
        with self._sperre:
            self._aufraeumen(jetzt)
            e = self._eintraege.pop(s, None) or [0, 0.0, jetzt]
            e[0] += 1
            e[2] = jetzt
            if e[0] >= self.versuche:
                e[1] = jetzt + self.sperre_s * 2 ** min(e[0] - self.versuche, self.stufen)
            self._eintraege[s] = e                # hinten steht der jüngste Fehlversuch
            while len(self._eintraege) > self.hoechstens:
                self._eintraege.popitem(last=False)
            k = self._konten.get(s[1])
            if not k or jetzt - k[1] > self.weich_fenster_s:
                if len(self._konten) >= 1000:     # kann nur wachsen, wenn ein Dienst unbekannte Namen durchreicht
                    self._konten.clear()
                k = self._konten[s[1]] = [0, jetzt]
            k[0] += 1
            warten = k[0] > self.weich_ab and self._wartende < self.weich_gleichzeitig
            if warten:
                self._wartende += 1
        if warten:
            try:
                self._schlaf(self.weich_s)
            finally:
                with self._sperre:
                    self._wartende -= 1

    def erfolg(self, absender: str, konto: str | None) -> None:
        """Die Anmeldung hat geklappt: Die Fehlversuche dieses Absenders bei diesem Konto sind vergessen."""
        with self._sperre:
            self._eintraege.pop(self._schluessel(absender, konto), None)

    def eintraege(self) -> int:
        with self._sperre:
            return len(self._eintraege)

    def leeren(self) -> None:
        with self._sperre:
            self._eintraege.clear()
            self._konten.clear()


# ---------------------------------------------------------------- Anmeldung (Token)

# Eine Anmeldung gilt 90 Tage, gerechnet ab der letzten Benutzung: Wer die App benutzt, bleibt angemeldet; ein
# vergessenes altes Gerät fällt von selbst heraus.
ANMELDUNG_GILT_TAGE = 90
# Der Zeitstempel wird höchstens stündlich nachgeführt. Bei jeder Anfrage zu schreiben hieße, dass schon das
# Lesen einer Liste die Datenbank anfasst, ohne dass es jemandem nützt.
NACHFUEHREN_S = 3600


def jetzt_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def anmeldung_pruefen(v, token: str | None, tage: int = ANMELDUNG_GILT_TAGE, nachfuehren_s: int = NACHFUEHREN_S):
    """Gilt dieses Token noch? Gibt seine Zeile aus der Tabelle `anmeldungen` zurück -- oder None.

    Erwartet in der Tabelle die Spalten `token` und `zuletzt` (Zeitpunkt in UTC, ISO-Schreibweise); `v` ist die
    Datenbankverbindung des Dienstes (execute, commit). Eine abgelaufene Anmeldung wird dabei gelöscht. Ein
    unlesbarer Zeitstempel zählt als „eben benutzt“ und wird richtig hingeschrieben -- er soll niemanden aussperren.
    """
    if not token or not isinstance(token, str):
        return None
    z = v.execute("SELECT * FROM anmeldungen WHERE token=?", (token,)).fetchone()
    if not z:
        return None
    jetzt = datetime.now(timezone.utc)
    try:
        zuletzt = datetime.fromisoformat(z["zuletzt"])
        if zuletzt.tzinfo is None:
            zuletzt = zuletzt.replace(tzinfo=timezone.utc)
        alter_s = (jetzt - zuletzt).total_seconds()
    except (TypeError, ValueError):
        alter_s = None
    if alter_s is not None and alter_s > tage * 86400:
        v.execute("DELETE FROM anmeldungen WHERE token=?", (token,))
        v.commit()
        return None
    if alter_s is None or alter_s > nachfuehren_s:
        v.execute("UPDATE anmeldungen SET zuletzt=? WHERE token=?", (jetzt.isoformat(timespec="seconds"), token))
        v.commit()
    return z


# ---------------------------------------------------------------- Größe einer Anfrage

# Benutzer, Passwort, Gerätename: Das sind ein paar hundert Bytes. Mehr nimmt die Anmeldung nicht an.
ANMELDUNG_HOECHSTENS = 4096


class _ZuGross(Exception):
    pass


class Koerpergrenze:
    """Weist zu große Anfragen ab, BEVOR der Dienst sie in den Speicher liest -- auch ohne Anmeldung, denn den
    Körper liest FastAPI, bevor der Endpunkt nach dem Token fragt.

    `wege` nennt die Grenze in Bytes je Pfad (genau dieser Pfad), `sonst` die für alle übrigen (None = keine).
    Geprüft wird zweimal: an der angekündigten Länge (Content-Length) und beim Lesen selbst -- eine Anfrage in
    Stücken (Transfer-Encoding: chunked) kündigt keine Länge an und liefe an der ersten Prüfung vorbei.

    Einbinden mit app.add_middleware(hauszugang.Koerpergrenze, wege={...}). Die Antwort ist 413 mit
    {"detail": ...}; die Verbindung wird danach geschlossen, damit niemand den Rest noch hinterherschickt.
    """

    def __init__(self, app, wege: dict[str, int] | None = None, sonst: int | None = None,
                 meldung: str = "Die Anfrage ist zu groß", meldung_sonst: str | None = None) -> None:
        self.app, self.wege, self.sonst = app, dict(wege or {}), sonst
        self.meldung, self.meldung_sonst = meldung, meldung_sonst or meldung

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        pfad = scope.get("path", "")
        grenze, meldung = (self.wege[pfad], self.meldung) if pfad in self.wege else (self.sonst, self.meldung_sonst)
        if grenze is None:
            return await self.app(scope, receive, send)
        angekuendigt = 0
        for name, wert in scope.get("headers") or ():
            if name == b"content-length":
                try:
                    angekuendigt = int(wert)
                except ValueError:
                    angekuendigt = 0
        if angekuendigt > grenze:
            return await self._abweisen(send, meldung)

        gelesen, zu_gross, begonnen = 0, False, False

        async def zaehlen():
            nonlocal gelesen, zu_gross
            if zu_gross:
                return {"type": "http.disconnect"}
            nachricht = await receive()
            if nachricht["type"] == "http.request":
                gelesen += len(nachricht.get("body") or b"")
                if gelesen > grenze:
                    zu_gross = True
                    raise _ZuGross()
            return nachricht

        async def weitergeben(nachricht):
            nonlocal begonnen
            if zu_gross and not begonnen:
                return                    # was der Dienst zur abgebrochenen Anfrage sagt, ersetzt die 413 unten
            if nachricht["type"] == "http.response.start":
                begonnen = True
            await send(nachricht)

        try:
            await self.app(scope, zaehlen, weitergeben)
        except Exception:
            if not zu_gross:
                raise
        if zu_gross and not begonnen:
            await self._abweisen(send, meldung)

    @staticmethod
    async def _abweisen(send, meldung: str) -> None:
        inhalt = json.dumps({"detail": meldung}, ensure_ascii=False).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(inhalt)).encode()), (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": inhalt})


# ---------------------------------------------------------------- Datenordner

def schreibprobe(v, *ordner: str) -> None:
    """Darf der Dienst seine Daten beschreiben? Beim Start rufen -- wenn nicht, soll er gar nicht erst starten.

    Seit die Dienste nicht mehr als root laufen müssen, kann der Datenordner dem falschen Benutzer gehören (beim
    Umstellen vergessen, oder nach dem Zurückspielen einer Sicherung). SQLite öffnet die Datei dann still NUR
    LESEND: Die Lebensprobe ist grün, die Listen kommen, und erst das Anmelden oder Speichern scheitert mit
    HTTP 500. Die Probe ändert nichts: Sie legt in einer Transaktion eine Tabelle an und nimmt die Transaktion
    zurück. (Die Schreibsperre allein zu holen genügt nicht -- bei einer nur lesbaren Datei macht SQLite aus
    BEGIN IMMEDIATE still eine Lese-Transaktion.) Ordner, die es (noch) nicht gibt, werden übergangen; die legt
    der Dienst selbst an.
    """
    wer = getattr(os, "getuid", lambda: "?")()
    rat = "Der Datenordner muss samt Inhalt dem Benutzer gehören, als der der Dienst läuft."
    for o in ordner:
        if os.path.isdir(o) and not os.access(o, os.W_OK | os.X_OK):
            raise RuntimeError(f"Der Ordner {o} ist für den Benutzer {wer} nicht beschreibbar. {rat}")
    try:
        v.execute("BEGIN IMMEDIATE")
        try:
            v.execute("CREATE TABLE hauszugang_schreibprobe (a)")
        finally:
            v.execute("ROLLBACK")
    except Exception as f:
        raise RuntimeError(f"Die Datenbank ist für den Benutzer {wer} nicht beschreibbar ({f}). {rat}") from f
