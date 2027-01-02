"""Prüft die Angaben zur Version und baut das Release-Archiv. Aufruf: paket.py ZIELORDNER

Veröffentlicht wird nur, wenn es .github/release/<Version>.md gibt (Text für den Release-Eintrag, Englisch zuerst).
Neue Dateien für GitHub gehören unter .github: Ordner im Hauptverzeichnis ausser docs lehnt «Jetzt aktualisieren» ab."""
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

WURZEL = Path(__file__).resolve().parents[2]
fehler = []


def pruefe(ok, text):
    print("ok    " if ok else "FEHLER", text)
    if not ok:
        fehler.append(text)


def lies(name):
    return (WURZEL / name).read_text(encoding="utf-8")


def konstante(name, was):
    """Wert einer Konstante, ohne die Datei auszuführen."""
    for k in ast.parse(lies(name)).body:
        if isinstance(k, ast.Assign) and getattr(k.targets[0], "id", "") == was:
            return ast.literal_eval(k.value)


ziel = Path(sys.argv[1]).resolve()
ziel.mkdir(parents=True, exist_ok=True)
programme = sorted(p.name for p in WURZEL.glob("OrbitPostcard_v*.pyw"))
if len(programme) != 1 or not (m := re.fullmatch(r"OrbitPostcard_v(\d+\.\d+\.\d+)\.pyw", programme[0])):
    sys.exit(f"Es muss genau ein OrbitPostcard_vX.Y.Z.pyw geben, gefunden: {programme}")
version = m[1]
print("Version", version)
pruefe(konstante(programme[0], "VERSION") == version, "VERSION im Programm")
oben = re.search(r"^(\d+\.\d+\.\d+)\s", lies("VERSIONEN.txt"), re.M)
pruefe(oben and oben[1] == version, "oberster Eintrag in VERSIONEN.txt (danach sucht das Programm neue Versionen)")
pruefe(f"**Status:** {version}." in lies("README.md"), "Status in README.md")
pruefe(f"**Stand:** {version}." in lies("README.de.md"), "Stand in README.de.md")
pruefe(sorted(lies("requirements.txt").split()) == sorted(konstante("pakete.py", "PAKETE").values()),
       "requirements.txt und pakete.py nennen die gleichen Pakete")
bat = (WURZEL / "Start_OrbitPostcard.bat").read_bytes()
pruefe(bat.count(b"\n") == bat.count(b"\r\n"), "Start_OrbitPostcard.bat hat Windows-Zeilenenden")

dateien = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files"], cwd=WURZEL, check=True, capture_output=True,
                         text=True, encoding="utf-8").stdout.splitlines()
dateien = [d for d in dateien if not d.startswith(".")]
persoenlich = {"standort.txt", "meine_angaben.json", "einstellungen.json", "rauschsperre.json", "filme_fertig.json",
               "sstv_zeitraum.json", "iss_bahndaten.txt", "wetter_bahndaten.txt", "adsb.json", "adsblol.json", "adsblol_verlauf.json", "zuletzt.json",
               "feeder.json", "igate.json", "protokoll.txt", "protokoll_vorher.txt"}
fremd = [d for d in dateien if d.split("/")[-1].lower() in persoenlich or "/" in d and not d.startswith("docs/")]
pruefe(not fremd, "keine persönlichen Dateien und keine fremden Ordner " + " ".join(fremd))
if fehler:
    sys.exit(f"{len(fehler)} Angaben stimmen nicht.")

# Alles im Ordner «OrbitPostcard», gleicher Name bei jeder Version: so bleibt der Link auf die neueste Fassung gültig.
archiv = ziel / "OrbitPostcard.zip"
subprocess.run(["git", "archive", "--format=zip", "--prefix=OrbitPostcard/", "-o", str(archiv), "HEAD", "--", *dateien],
               cwd=WURZEL, check=True)
# Und so, wie GitHub es für «Jetzt aktualisieren» ausliefert
subprocess.run(["git", "archive", "--format=zip", "--prefix=OrbitPostcard-main/", "-o", str(ziel / "update.zip"), "HEAD"],
               cwd=WURZEL, check=True)

text = WURZEL / ".github" / "release" / f"{version}.md"
freigabe = text.exists() and bool(text.read_text(encoding="utf-8").strip())
if freigabe:
    (ziel / "release.md").write_bytes(text.read_bytes())
print(f"{archiv.stat().st_size / 1e6:.1f} MB,", "Text für den Release-Eintrag vorhanden" if freigabe else
      f"kein Release, weil .github/release/{version}.md fehlt")
if os.environ.get("GITHUB_OUTPUT"):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
        f.write(f"version={version}\nfreigabe={json.dumps(freigabe)}\n")
