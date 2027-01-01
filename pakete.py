"""Installiert beim ersten Start die fehlenden Python-Pakete. Braucht selbst nur Python, muss vor allen anderen Modulen laufen."""
import importlib
import importlib.util
import os
import site
import subprocess
import sys
from pathlib import Path

NAMEN = ("numpy", "skyfield", "websockets")
ZEILEN = ("OrbitPostcard: Beim ersten Start werden Zusatzpakete geladen. Das dauert etwa eine Minute.",
          "OrbitPostcard: Downloading additional packages on first start. This takes about a minute.")
FEHLER = ("Die Zusatzpakete konnten nicht installiert werden. Bitte Internetverbindung prüfen und nochmals starten.\n\n"
          "The additional packages could not be installed. Please check your internet connection and start again.")


def fehlende():
    return [n for n in NAMEN if importlib.util.find_spec(n) is None]


def sichern():
    fehlt = fehlende()
    if not fehlt:
        return
    print("Installiere", ", ".join(fehlt))
    python, extra = sys.executable, {}
    if sys.platform == "win32":                    # eigenes Fenster, damit man sieht, dass etwas passiert
        sichtbar = Path(python).with_name("python.exe")
        python = str(sichtbar) if sichtbar.exists() else python
        extra = {"creationflags": subprocess.CREATE_NEW_CONSOLE}
    text = f"import subprocess,sys;print({ascii(chr(10).join(ZEILEN))},flush=True);" \
           f"sys.exit(subprocess.call([sys.executable,'-m','pip','install',*{fehlt!r}]))"
    code = subprocess.call([python, "-c", text], **extra)
    if os.path.isdir(site.getusersitepackages()):   # neu angelegt, falls Python für alle Benutzer installiert ist
        site.addsitedir(site.getusersitepackages())
    importlib.invalidate_caches()
    if code or fehlende():
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, FEHLER, "OrbitPostcard", 0x10)
        raise SystemExit(FEHLER)
