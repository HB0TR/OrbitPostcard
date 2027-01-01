"""Filmt den Überflug in einem unsichtbaren zweiten Browser. Im sichtbaren Fenster gibt es darum weder eine Rückfrage
noch den grauen Balken «Tab wird geteilt»."""
import json
import subprocess
import time
import urllib.request

from websockets.sync.client import connect

GROESSE = 1440, 810
lokal = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # Fernsteuerung nur auf diesem PC


def _adresse(profil):
    port = int((profil / "DevToolsActivePort").read_text().split()[0])
    with lokal.open(f"http://127.0.0.1:{port}/json/version", timeout=2) as a:
        return json.load(a)["webSocketDebuggerUrl"]


def schliessen(profil):
    """Beendet den unsichtbaren Browser, auch einen vom letzten Mal übrig gebliebenen."""
    try:
        with connect(_adresse(profil), open_timeout=2, close_timeout=1, proxy=None) as ws:
            ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
            ws.recv(timeout=3)
    except Exception:                              # läuft nicht oder ist schon zu
        pass
    try:
        (profil / "DevToolsActivePort").unlink(missing_ok=True)
    except OSError:
        pass


def oeffnen(exe, profil, adresse, extra=()):
    """Startet den unsichtbaren Browser. Nur diese eine Seite darf sich selbst ohne Rückfrage aufnehmen."""
    profil.mkdir(parents=True, exist_ok=True)
    schliessen(profil)
    return subprocess.Popen([
        str(exe), "--headless=new", f"--user-data-dir={profil}", "--remote-debugging-port=0", "--no-first-run",
        "--no-default-browser-check", "--mute-audio", "--hide-scrollbars", "--auto-accept-this-tab-capture",
        "--autoplay-policy=no-user-gesture-required", "--disable-extensions", "--force-device-scale-factor=1",
        "--window-size=%d,%d" % GROESSE, "--screen-info={%dx%d}" % (GROESSE[0] * 2, GROESSE[1] * 2), *extra, adresse],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def groesse_setzen(profil, innen):
    """Gleicht aus, was der Browser für seinen unsichtbaren Rahmen abzieht, sonst wäre das Bild nicht 16:9."""
    with connect(_adresse(profil), open_timeout=2, close_timeout=1, proxy=None) as ws:
        def rufe(nr, methode, **werte):
            ws.send(json.dumps({"id": nr, "method": methode, "params": werte}))
            ende = time.monotonic() + 5
            while time.monotonic() < ende:
                m = json.loads(ws.recv(timeout=5))
                if m.get("id") == nr:
                    return m.get("result") or {}
            return {}
        ziel = next(t["targetId"] for t in rufe(1, "Target.getTargets")["targetInfos"] if t["type"] == "page")
        f = rufe(2, "Browser.getWindowForTarget", targetId=ziel)
        b = f["bounds"]
        rufe(3, "Browser.setWindowBounds", windowId=f["windowId"],
             bounds={"width": b["width"] + GROESSE[0] - innen[0], "height": b["height"] + GROESSE[1] - innen[1]})
