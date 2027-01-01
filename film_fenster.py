"""Filmt den Überflug in einem unsichtbaren zweiten Browser. Im sichtbaren Fenster gibt es darum weder eine Rückfrage
noch den grauen Balken «Tab wird geteilt»."""
import json
import shutil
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
    for _ in range(10):                            # sonst öffnet der Browser die Seiten vom letzten Mal nochmals
        shutil.rmtree(profil / "Default" / "Sessions", ignore_errors=True)
        if not (profil / "Default" / "Sessions").exists():
            break
        time.sleep(0.3)                            # der vorige schreibt noch
    return subprocess.Popen([
        str(exe), "--headless=new", f"--user-data-dir={profil}", "--remote-debugging-port=0", "--no-first-run",
        "--no-default-browser-check", "--mute-audio", "--hide-scrollbars", "--auto-accept-this-tab-capture",
        "--autoplay-policy=no-user-gesture-required", "--disable-extensions", "--force-device-scale-factor=1",
        "--window-size=%d,%d" % GROESSE, "--screen-info={%dx%d}" % (GROESSE[0] * 2, GROESSE[1] * 2), *extra, adresse],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _rufen(ws, nr, methode, **werte):
    ws.send(json.dumps({"id": nr, "method": methode, "params": werte}))
    ende = time.monotonic() + 5
    while time.monotonic() < ende:
        m = json.loads(ws.recv(timeout=5))
        if m.get("id") == nr:
            return m.get("result") or {}
    return {}


def allein_zeigen(profil, nr):
    """Schliesst alle Seiten ausser der aktuellen Filmseite und holt diese nach vorne."""
    with connect(_adresse(profil), open_timeout=2, close_timeout=1, proxy=None) as ws:
        seiten = [t for t in _rufen(ws, 1, "Target.getTargets")["targetInfos"] if t["type"] == "page"]
        meine = [t for t in seiten if nr in t["url"]]
        if not meine:
            return
        for i, t in enumerate(seiten):
            if t is not meine[0]:
                _rufen(ws, 10 + i, "Target.closeTarget", targetId=t["targetId"])
        _rufen(ws, 2, "Target.activateTarget", targetId=meine[0]["targetId"])


def groesse_setzen(profil, nr, innen):
    """Gleicht aus, was der Browser für seinen unsichtbaren Rahmen abzieht, sonst wäre das Bild nicht 16:9."""
    with connect(_adresse(profil), open_timeout=2, close_timeout=1, proxy=None) as ws:
        ziel = next(t["targetId"] for t in _rufen(ws, 1, "Target.getTargets")["targetInfos"] if t["type"] == "page" and nr in t["url"])
        f = _rufen(ws, 2, "Browser.getWindowForTarget", targetId=ziel)
        b = f["bounds"]
        _rufen(ws, 3, "Browser.setWindowBounds", windowId=f["windowId"],
             bounds={"width": b["width"] + GROESSE[0] - innen[0], "height": b["height"] + GROESSE[1] - innen[1]})
