"""Ersetzt das Programm durch die neueste Fassung von GitHub, nur nach einem Klick. Persönliche Dateien bleiben unberührt,
ersetzte Programmdateien liegen danach in _OLD. Geht etwas schief, bleibt die bisherige Fassung."""
import io
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ZIP_URL = os.environ.get("ISS_UPDATE_ZIP") or "https://codeload.github.com/HB0TR/OrbitPostcard/zip/refs/heads/main"
MAX_BYTES = 60_000_000
# Gehören dem Benutzer. Sie liegen nie auf GitHub, sicherheitshalber werden sie trotzdem nie angefasst.
PERSOENLICH = {"standort.txt", "meine_angaben.json", "einstellungen.json", "rauschsperre.json", "filme_fertig.json",
               "sstv_zeitraum.json", "iss_bahndaten.txt", "wetter_bahndaten.txt", "adsb.json", "adsblol.json",
               "adsblol_verlauf.json", "zuletzt.json"}
ORDNER_FREI = {"docs"}


class Fehler(Exception):
    pass


def laden(neu, ablage):
    """Lädt die Fassung, prüft sie und legt sie in den Ordner ablage. Am Programm ändert sich dabei noch nichts."""
    try:
        req = urllib.request.Request(ZIP_URL, headers={"User-Agent": "OrbitPostcard"})
        with urllib.request.urlopen(req, timeout=30) as a:
            roh = a.read(MAX_BYTES + 1)
    except OSError:
        raise Fehler("Die neue Version liess sich nicht laden. Besteht eine Verbindung zum Internet?")
    if len(roh) > MAX_BYTES:
        raise Fehler("Die geladene Datei ist unerwartet gross.")
    shutil.rmtree(ablage, ignore_errors=True)
    ablage.mkdir(parents=True, exist_ok=True)
    namen = []
    try:
        with zipfile.ZipFile(io.BytesIO(roh)) as z:
            if z.testzip() is not None:
                raise Fehler("Die geladene Datei ist beschädigt.")
            for i in z.infolist():
                teile = PurePosixPath(i.filename).parts[1:]      # ohne den obersten Ordner von GitHub
                if i.is_dir() or not teile or teile[0].startswith("."):
                    continue
                if not all(re.fullmatch(r"[\w\-][\w.\- ]*", t) for t in teile) or len(teile) > 2 \
                        or len(teile) == 2 and teile[0] not in ORDNER_FREI or teile[-1].lower() in PERSOENLICH:
                    raise Fehler("Die geladene Datei enthält etwas Unerwartetes.")
                ziel = ablage.joinpath(*teile)
                ziel.parent.mkdir(exist_ok=True)
                ziel.write_bytes(z.read(i))
                namen.append("/".join(teile))
    except (zipfile.BadZipFile, OSError, RuntimeError):
        raise Fehler("Die geladene Datei ist beschädigt.")
    if f"OrbitPostcard_v{neu}.pyw" not in namen or not {"OrbitPostcard.pyw", "fenster.html", "sprache.js"} <= set(namen):
        raise Fehler("Die geladene Datei ist unvollständig.")
    probe = subprocess.run(                        # startet nur die Bausteine, nicht das Programm
        [sys.executable, "-c", f"import sys,runpy; sys.path.insert(0,'.'); sys.stdout=sys.stderr; "
                               f"runpy.run_path('OrbitPostcard_v{neu}.pyw', run_name='probe')"],
        cwd=ablage, capture_output=True, timeout=180, stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if probe.returncode:
        print("Update, Probe:", probe.stderr.decode("utf-8", "replace")[-1500:])
        raise Fehler("Die neue Version startet auf diesem Computer nicht.")
    return namen


def einsetzen(ordner, ablage, namen, alt):
    """Sichert die bisherigen Dateien nach _OLD und setzt die neuen ein. Liefert eine Funktion, die alles zurücksetzt."""
    sicher = ordner / "_OLD" / alt
    n = 2
    while sicher.exists():
        sicher = ordner / "_OLD" / f"{alt}_{n}"
        n += 1
    sicher.mkdir(parents=True)
    alte = [p.name for p in ordner.glob("OrbitPostcard_v*.pyw")]
    vorher = {n for n in namen if (ordner / n).exists()} | set(alte)
    for n in vorher:
        (sicher / n).parent.mkdir(exist_ok=True)
        shutil.copy2(ordner / n, sicher / n)

    def zurueck():
        for n in namen:
            if n not in vorher:                    # kam neu dazu
                (ordner / n).unlink(missing_ok=True)
        for n in vorher:
            shutil.copy2(sicher / n, ordner / n)

    try:
        for n in sorted(namen, key=lambda n: n.startswith("OrbitPostcard_v")):       # die Version zuletzt
            ziel = ordner / n
            ziel.parent.mkdir(exist_ok=True)
            zwischen = ziel.with_name(ziel.name + ".neu")
            shutil.copyfile(ablage / n, zwischen)
            os.replace(zwischen, ziel)
        for n in alte:
            if n not in namen:
                (ordner / n).unlink()              # Kopie liegt in _OLD
    except OSError as e:
        print("Update:", repr(e))
        zurueck()
        raise Fehler("Die neue Version liess sich nicht einsetzen. Die bisherige bleibt.")
    return zurueck
