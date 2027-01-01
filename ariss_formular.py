"""Füllt das Formular der ARISS-Galerie in einem eigenen Browserfenster aus. Abgeschickt wird es nie von hier aus:
Der Mensch prüft die Angaben und klickt selbst auf «Upload!»."""
import json
import subprocess
import time
import urllib.request
from pathlib import Path

from websockets.sync.client import connect

ADRESSE = "https://ariss-usa.org/ARISS_SSTV/submit.php"
MAX_BYTES = 800_000                                # Grenze laut Formular

# Läuft in der Seite. Setzt nur Felder, klickt nichts an. Liefert die Namen der Felder, die nicht zu finden waren.
SETZEN = r"""(werte) => {
  const fehlt = [];
  for (const [name, wert] of Object.entries(werte)) {
    if (wert === null || wert === "") continue;
    const feld = document.querySelectorAll(`form [name="${name}"]`);
    if (feld.length !== 1) { fehlt.push(name); continue; }
    const e = feld[0];
    if (e.tagName === "SELECT") {
      const gleich = t => t.replace(/[*\s]+/g, " ").trim().toLowerCase(), ziel = gleich(String(wert));
      const zahl = t => /^\d+$/.test(t) ? String(+t) : t;
      const o = [...e.options].find(o => zahl(gleich(o.text)) === zahl(ziel) || zahl(gleich(o.value)) === zahl(ziel));
      if (!o) { fehlt.push(name); continue; }
      e.value = o.value;
    } else e.value = wert;
    e.dispatchEvent(new Event("input", {bubbles: true}));
    e.dispatchEvent(new Event("change", {bubbles: true}));
  }
  return fehlt;
}"""


class Fehler(Exception):
    pass


class Seite:
    """Ein Browserfenster, gesteuert über die Fernsteuerung von Chrome, Edge und Brave."""

    def __init__(self, ws):
        self.ws, self.nr = ws, 0

    def rufe(self, methode, frist=20, **werte):
        self.nr += 1
        self.ws.send(json.dumps({"id": self.nr, "method": methode, "params": werte}))
        ende = time.monotonic() + frist
        while (rest := ende - time.monotonic()) > 0:
            m = json.loads(self.ws.recv(timeout=rest))
            if m.get("id") == self.nr:
                if "error" in m:
                    raise Fehler(m["error"].get("message", methode))
                return m["result"]
        raise TimeoutError(methode)

    def rechne(self, text):
        r = self.rufe("Runtime.evaluate", expression=text, returnByValue=True)
        if "exceptionDetails" in r:
            raise Fehler(str(r["exceptionDetails"].get("text")))
        return r["result"].get("value")


def starten(exe, profil, extra=()):
    """Öffnet ein leeres Blatt in einem Fenster mit eigenem Profil und liefert die Adresse der Fernsteuerung (nur dieser PC)."""
    profil.mkdir(parents=True, exist_ok=True)
    datei = profil / "DevToolsActivePort"
    lokal = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:                                           # Fenster vom letzten Bild noch offen: dort ein neues Blatt
        port = int(datei.read_text().split()[0])
        with lokal.open(urllib.request.Request(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT"), timeout=3) as a:
            return json.load(a)["webSocketDebuggerUrl"]
    except (OSError, ValueError, IndexError, KeyError):
        datei.unlink(missing_ok=True)
    subprocess.Popen([str(exe), f"--user-data-dir={profil}", "--remote-debugging-port=0", "--no-first-run",
                      "--no-default-browser-check", "--new-window", *extra, "about:blank"])
    ende = time.monotonic() + 20
    while time.monotonic() < ende:
        try:
            port = int(datei.read_text().split()[0])
            with lokal.open(f"http://127.0.0.1:{port}/json/list", timeout=3) as a:
                for s in json.load(a):
                    if s["type"] == "page" and s["url"] in ("about:blank", "chrome://newtab/"):
                        return s["webSocketDebuggerUrl"]
        except (OSError, ValueError, IndexError):
            pass
        time.sleep(0.3)
    raise Fehler("Das Browserfenster liess sich nicht steuern.")


def werte(angaben, zeit, locator, kommentar):
    """Feldnamen des Formulars, Stand 1.1.2027. zeit in UTC oder None."""
    w = {"name": angaben.get("name"), "callsign": angaben.get("rufzeichen"), "email": angaben.get("email"),
         "continent": angaben.get("region") or "Europe", "location": locator, "comments": kommentar}
    if zeit:
        w |= {"theyear": zeit.year, "themonth": zeit.month, "theday": zeit.day, "thehour": zeit.hour, "theminute": zeit.minute}
    return w


def ausfuellen(exe, profil, werte, bild, adresse=ADRESSE, extra=(), datei_feld="file"):
    """Öffnet das Formular, setzt Werte und Bild ein. Liefert die nicht gefundenen Felder und die Kampagne, die ARISS
    vorgewählt hat."""
    bild = Path(bild).resolve()
    if bild.stat().st_size > MAX_BYTES:
        raise Fehler("Das Bild ist grösser als 800 kB, das nimmt ARISS nicht an.")
    with connect(starten(exe, profil, extra), open_timeout=5, max_size=None, proxy=None) as ws:
        s = Seite(ws)
        r = s.rufe("Page.navigate", frist=40, url=adresse)
        if r.get("errorText"):
            raise Fehler("Die Seite von ARISS ist nicht erreichbar.")
        ende = time.monotonic() + 40
        while not s.rechne(f"location.href.startsWith({json.dumps(adresse)}) && document.readyState === 'complete'"):
            if time.monotonic() > ende:
                raise Fehler("Die Seite von ARISS ist nicht erreichbar.")
            time.sleep(0.3)
        fehlt = s.rechne(f"({SETZEN})({json.dumps(werte)})")
        wurzel = s.rufe("DOM.getDocument")["root"]["nodeId"]
        knoten = s.rufe("DOM.querySelectorAll", nodeId=wurzel, selector=f'form input[type="file"][name="{datei_feld}"]')["nodeIds"]
        if len(knoten) == 1:
            s.rufe("DOM.setFileInputFiles", nodeId=knoten[0], files=[str(bild)])
        else:
            fehlt.append(datei_feld)
        s.rufe("Page.bringToFront")
        kampagne = s.rechne("(e => e && e.selectedIndex >= 0 ? e.options[e.selectedIndex].text.trim() : '')"
                            "(document.querySelector('form select[name=mission]'))")
        return fehlt, kampagne
