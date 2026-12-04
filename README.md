# Fundus

**Find your small parts again — self-hosted.** Fundus keeps track of screws, cables, connectors, spare parts and rarely
used tools stored in boxes. Take a photo with the Android app, put the thing in a box, and months later Fundus tells you
the room, the shelf or stack, the spot — and how many boxes you have to lift.

This repository is the **Fundus server**. The Android app is on Google Play ("Fundus: Find Your Small Parts") and talks
only to the server address you enter. There is no account with the developer and no cloud: your data stays on your server.

*Deutsch weiter unten.*

## What the server does

- Stores boxes, rooms, stacks and shelves, items with photos, quantities, notes and projects with parts lists (SQLite + files)
- Search by name or by purpose ("something for stripping wires")
- QR labels for the boxes as PNG or as one PDF for any label printer
- Optional **image recognition** with ChatGPT (OpenAI) using **your own API key** — a few cents per 100 photos; it also
  fills a short **spec sheet** per item (type, frequency, interface, voltage …)
- **Put away on the conveyor belt**: the app sends many photos in a row, the server recognises them one after another and
  points out when the same thing already lies in a box (same type designation or name)
- **Tidy up**: possible duplicates to merge (quantities and photos are added up), boxes without a place, a finer split of
  overfull categories proposed by the AI (database backup first), spec sheets for older items
- **Check names**: the AI looks at every photo together with its name and suggests a better name only where the
  old one is wrong; you accept or keep each suggestion
- **Build**: describe a project idea, the AI picks the parts list from your inventory, lists what is missing and which boxes
  to fetch; keep it as a project
- **Shop links**: share a product link from a shop app, the server reads title, photo and details
- **Optimize photos**: new photos are cropped and colour-corrected automatically; removing the background stays a manual
  step per photo — all computed locally (ISNet model, no cloud; the telemetry of the ONNX runtime is switched off)

## Setup (Docker)

Requirements: Docker with Compose, about 1.5 GB disk for the image, 2 GB RAM free while removing backgrounds
(tested on x86-64; ARM64 such as a Raspberry Pi 4/5 with 4 GB should work but is untested).

```sh
git clone https://github.com/supremedk1985/Fundus.git
cd Fundus
cp .env.example .env        # set PASSWORT to a long password
docker compose up -d --build
curl http://localhost:8095/api/gesundheit    # {"ok":true,"dienst":"fundus",...}
```

In the app, enter the server address (for example `192.168.1.20:8095` at home) and the password.

### Access from outside your home

Put the server behind a reverse proxy with HTTPS (Caddy, Traefik, nginx, or a tunnel such as Tailscale) and enter
that address in the app, e.g. `https://fundus.example.com`. Every endpoint except `/api/gesundheit` and `/api/anmelden`
requires the token you get when signing in; a sign-in stays valid for 90 days after its last use.
Plain `http://` is fine on your own Wi-Fi; over the internet always use HTTPS — the app warns you otherwise.

After five wrong passwords from one address, **that address** has to wait five minutes (twice as long after every
further wrong attempt). Nobody else is locked out, so a stranger guessing passwords cannot keep you from signing in.

For this the server has to know who is asking. Behind a reverse proxy every request arrives from the proxy's own
address, and the real one is in `X-Forwarded-For`. The server believes that header **only** when the proxy marks the
request with `X-Von-Aussen` ("from outside") — otherwise anyone on your network could invent an address and get fresh
attempts. So let your proxy set both. Without the mark, everybody who comes through the proxy counts as one address
and shares one pause.

Example `Caddyfile` (Caddy sets `X-Forwarded-For` itself):

```
fundus.example.com {
    reverse_proxy 127.0.0.1:8095 {
        header_up X-Von-Aussen 1
    }
}
```

nginx: `proxy_set_header X-Von-Aussen 1;` and `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`
(the server uses the last entry, the one your proxy appended).

### Image recognition

Without a key you enter items by hand; everything else works. To enable recognition, create an API key at
<https://platform.openai.com/api-keys> and either enter it in the app (**Settings → Image recognition**, the gear at the top; it is stored only on
your server) or set `OPENAI_API_KEY` in `.env`. The key in `.env` takes precedence and cannot be changed from the app.
Default model is `gpt-4.1-mini`; another one can be chosen in the app. Each recognition sends the photo and the names of
your categories from your server to OpenAI. *Tidy up* and *Build* send item names, quantities and categories (text only).

Optionally the server can ask a second AI endpoint first and fall back to OpenAI when it fails, times out or answers
nonsense (`CLAUDE_KI_URL`, `CLAUDE_KI_SCHLUESSEL`, `CLAUDE_KI_MODELL`). The endpoint receives
`POST {system, text, modell, zeitgrenze_s, json: true, bilder: [base64 JPEG]}` with the header `X-KI-Schluessel` and answers
`{antwort, modell, tokens_ein, tokens_aus}`. Leave the variables empty if you do not run such a service.

### Backup and update

Everything lives in `./data` (database `fundus.sqlite3`, photos). Back up that folder; for a consistent copy of a running
server use `sqlite3 data/fundus.sqlite3 ".backup backup.sqlite3"`.

Update: `git pull && docker compose up -d --build`. The database is migrated automatically on start.

Updating from a version before December 2026: sign-ins used to be valid forever and now expire after 90 days without
use — existing ones start their 90 days at the update, no device is signed out. If you use a reverse proxy, add the
`X-Von-Aussen` header shown above.

### Running without root (optional)

The container runs as root unless you say otherwise. It only writes to `/daten`, so an ordinary user is enough:

```sh
docker compose down
sudo chown -R 1000:1000 data
# compose.yaml: remove the "#" in front of   user: "1000:1000"
docker compose up -d
```

If the data folder belongs to somebody else, the server does not start and says so in its log — better than
answering "healthy" and failing on the first save.

### Settings

| Variable | |
|---|---|
| `PASSWORT` | Password, used on the first start only. To change it later, stop the server, delete the row in table `konto` and start again with a new `PASSWORT`. |
| `OPENAI_API_KEY` | Optional, see above |
| `OPENAI_MODELL` | Optional default model |
| `CLAUDE_KI_URL`, `CLAUDE_KI_SCHLUESSEL`, `CLAUDE_KI_MODELL` | Optional second AI endpoint asked first, see above |
| `TZ` | Time zone |

## API

FastAPI; interactive documentation at `http://<server>:8095/docs`. Names of endpoints and fields are German
(`/api/kisten` = boxes, `/api/sachen` = items, `/api/suche?q=` = search). Send `Accept-Language: en` to get messages in English.

## Development

```sh
cd server
docker build --target test -t fundus-server:test .
docker run --rm --network none fundus-server:test
```

The tests run in the same image as the server plus the test tools from `requirements-dev.txt` (the image of the
server itself contains none), as an ordinary user, each with a fresh database in a throw-away folder; they need no
network. All packages are pinned in `requirements.txt`, including indirect ones, and the base image by its digest.
`hauszugang.py` (who is asking, sign-in brake, sign-in lifetime, request size) is shared with other services of the
author and kept identical there.

## License

[GNU AGPL-3.0](LICENSE). The ISNet model (`isnet-general-use`, downloaded during the image build) is published by its
authors under the Apache License 2.0.

---

# Fundus (Deutsch)

**Kleinteile wiederfinden — auf dem eigenen Server.** Fundus merkt sich Schrauben, Kabel, Klemmen, Ersatzteile und selten
gebrauchtes Werkzeug in Kisten. Mit der Android-App ein Foto machen, in die Kiste legen — und Monate später sagt Fundus
Raum, Regal oder Stapel, Platz und wie viele Kisten man abheben muss.

Dieses Repository ist der **Fundus-Server**. Die App gibt es bei Google Play („Fundus – Kleinteile finden“); sie spricht
nur mit der Serveradresse, die du einträgst. Kein Konto beim Entwickler, keine Cloud.

## Einrichten (Docker)

```sh
git clone https://github.com/supremedk1985/Fundus.git
cd Fundus
cp .env.example .env        # PASSWORT auf ein langes Passwort setzen
docker compose up -d --build
```

In der App die Adresse (zuhause z. B. `192.168.1.20:8095`) und das Passwort eintragen. Für unterwegs den Server hinter
einen Reverse Proxy mit HTTPS stellen (Beispiel oben) und diese Adresse eintragen. Der Proxy soll jede Anfrage mit der
Kopfzeile `X-Von-Aussen: 1` stempeln: Nur dann glaubt der Server dem Absender in `X-Forwarded-For`, und nach fünf
falschen Passwörtern muss genau dieser Absender warten (fünf Minuten, jede weitere Runde doppelt so lang) — niemand
sonst wird ausgesperrt. Eine Anmeldung gilt 90 Tage ab der letzten Benutzung.

**Bilderkennung:** OpenAI-Schlüssel unter <https://platform.openai.com/api-keys> anlegen und in der App unter
**Einstellungen → Bilderkennung** (Zahnrad oben) eintragen (wird nur auf deinem Server gespeichert) oder als `OPENAI_API_KEY` in die `.env`.
Ohne Schlüssel trägst du Sachen von Hand ein. Mit Schlüssel erkennt der Server auch einen kurzen **Steckbrief** je Sache,
schlägt beim **Aufräumen** eine feinere Einteilung vor und stellt beim **Bauen** aus einer Projektidee die Stückliste aus
deinem Bestand zusammen (dafür gehen Namen, Mengen und Arten als Text an OpenAI). **Namen prüfen** zeigt jedes Foto mit seinem Namen noch einmal der KI und schlägt nur dort einen besseren Namen vor, wo der alte nicht passt.

**Neu in Fundus 2:** Einräumen am Fließband (viele Fotos hintereinander, erkannt wird nebenher, „liegt schon in K-06 →
dazulegen?“), Aufräumen (Doppeltes zusammenlegen, Kisten ohne Platz), Bauen, neue Fotos automatisch zugeschnitten und
farbkorrigiert — Freistellen bleibt ein Handgriff je Foto.

**Sichern:** alles liegt in `./data`. **Aktualisieren:** `git pull && docker compose up -d --build`.
**Ohne root:** `sudo chown -R 1000:1000 data`, dann in `compose.yaml` die Zeile `user: "1000:1000"` einschalten
(Abschnitt „Running without root“ oben).

Lizenz: GNU AGPL-3.0.
