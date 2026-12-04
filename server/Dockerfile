# Fundus: FastAPI + SQLite, Fotos als Dateien. Die Schrift (DejaVu)
# braucht nur das Etikett -- im schlanken Abbild ist sonst keine dabei.
#
# Die Basis ist mit ihrer Prüfsumme festgeschrieben (04.12.2026: Python 3.12.16 auf Debian 13.8, Abbild vom
# 24.11.2026) -- ein Neubau soll nicht unbemerkt ein anderes Python liefern. Erneuern:
#   docker buildx imagetools inspect python:3.12-slim      → den Wert hinter „Digest:“ hier eintragen,
# dann das Prüf-Abbild bauen und die Tests laufen lassen (unten), erst danach das Abbild des Dienstes.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS dienst
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
# Freistell-Modell für „Bilder optimieren" (02.10.2026): ISNet aus den rembg-Freigaben, 179 MB.
# Beim Bauen geladen und per MD5 geprüft -- zur Laufzeit lädt der Server nichts aus dem Netz.
RUN mkdir -p /modelle && python -c "import hashlib,urllib.request; \
u='https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-general-use.onnx'; \
d=urllib.request.urlopen(u, timeout=300).read(); \
h=hashlib.md5(d).hexdigest(); assert h=='fc16ebd8b0c10d971d3513d564d01e29', h; \
open('/modelle/isnet-general-use.onnx','wb').write(d)"
COPY . /app
# Vorübersetzen: Der Dienst muss nicht als root laufen (user 1000:1000 in der Compose-Datei) und kann dann unter
# /app nichts ablegen. Schreiben muss er nur in den Datenordner /daten.
RUN python -m compileall -q /app
ENV PYTHONUNBUFFERED=1
EXPOSE 8095
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8095"]

# Prüf-Abbild: derselbe Dienst plus Test-Werkzeug (requirements-dev.txt). Entsteht nur auf Wunsch:
#   docker build --target test -t fundus-server:test .
#   docker run --rm --network none --memory 2g --memory-swap 2g fundus-server:test
# Die Tests legen sich je eine frische Datenbank in einem Wegwerf-Ordner an und brauchen kein Netz.
FROM dienst AS test
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements-dev.txt
# Die Tests laufen als gewöhnlicher Benutzer, wie der Dienst im Betrieb: Als root fiele nicht auf, wenn etwas an
# einen Ort schriebe, den nur root beschreiben darf.
USER 1000:1000
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]

# Der letzte Abschnitt ist das, was ohne --target entsteht (docker compose build): der Dienst OHNE Test-Werkzeug.
FROM dienst
