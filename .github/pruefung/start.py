"""Startet das Programm wie ein Benutzer mit Start_OrbitPostcard.bat und öffnet das Fenster in einem unsichtbaren Browser.

Aufruf: start.py PROGRAMMORDNER BILDORDNER. Unter Linux startet es OrbitPostcard.pyw direkt (ISS_BROWSER nennt den Browser).
Es ist kein SDRconnect da: Das Programm muss trotzdem starten und darauf hinweisen."""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ordner, bilder = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
bilder.mkdir(parents=True, exist_ok=True)
BASIS = "http://127.0.0.1:8437/"
WIN = sys.platform == "win32"
version = re.search(r"_v(.+)\.pyw", next(ordner.glob("OrbitPostcard_v*.pyw")).name)[1]


def stand():
    try:
        with urllib.request.urlopen(BASIS + "api/stand", timeout=5) as a:
            return json.load(a)
    except OSError:
        return None


def warten(was, sekunden, text):
    ende = time.monotonic() + sekunden
    while time.monotonic() < ende:
        if w := was():
            return w
        time.sleep(1)
    raise SystemExit("FEHLER " + text)


def browser():
    if os.environ.get("ISS_BROWSER"):
        return os.environ["ISS_BROWSER"]
    for p in (os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles")):
        if (exe := Path(p) / "Microsoft/Edge/Application/msedge.exe").exists():
            return str(exe)
    raise SystemExit("FEHLER kein Edge gefunden")


def fenster_pruefen():
    from websockets.sync.client import connect     # erst hier: das Programm hat es beim ersten Start installiert
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profil:
        b = subprocess.Popen([browser(), "--headless=new", "--remote-debugging-port=9333", f"--user-data-dir={profil}",
                              "--no-first-run", "--window-size=1600,950", "--lang=en-US", "about:blank"]
                             + ([] if WIN else ["--no-sandbox"]), stderr=subprocess.DEVNULL)
        try:
            def seite():
                try:
                    with urllib.request.urlopen("http://127.0.0.1:9333/json", timeout=5) as a:
                        return next((s["webSocketDebuggerUrl"] for s in json.load(a) if s["type"] == "page"), None)
                except OSError:
                    return None
            fehler, nr = [], 0
            with connect(warten(seite, 60, "Browser antwortet nicht"), max_size=None) as ws:
                def sende(methode, **p):
                    nonlocal nr
                    nr += 1
                    ws.send(json.dumps({"id": nr, "method": methode, "params": p}))
                    while True:
                        a = json.loads(ws.recv(timeout=60))
                        if a.get("method") == "Runtime.exceptionThrown":
                            d = a["params"]["exceptionDetails"]
                            fehler.append(d.get("exception", {}).get("description") or d["text"])
                        if a.get("id") == nr:
                            return a.get("result", {})
                sende("Runtime.enable")
                sende("Page.enable")
                sende("Page.navigate", url=BASIS)
                time.sleep(8)
                text = sende("Runtime.evaluate", expression="document.body.innerText")["result"]["value"]
                bild = sende("Page.captureScreenshot")["data"]
            (bilder / "fenster.png").write_bytes(base64.b64decode(bild))
        finally:
            b.terminate()
            b.wait(30)
    if fehler:
        raise SystemExit("FEHLER im Fenster: " + "\n".join(fehler))
    if version not in text or "SDRconnect" not in text:
        raise SystemExit("FEHLER Version oder Hinweis auf SDRconnect fehlt im Fenster:\n" + text[:2000])


umgebung = {**os.environ, "ISS_OHNE_FENSTER": "1"}
if WIN:
    subprocess.run(["cmd", "/c", "Start_OrbitPostcard.bat"], cwd=ordner, env=umgebung, check=True, timeout=120, stdin=subprocess.DEVNULL)
else:
    subprocess.Popen([sys.executable, "OrbitPostcard.pyw", "--protokoll"], cwd=ordner, env=umgebung)
try:
    s = warten(stand, 300, "Das Programm antwortet nicht")
    assert s["version"] == version, s["version"]
    print("ok     gestartet, Version", version)
    warten(lambda: (stand() or {}).get("sdr") == "fehlt", 60, "Fehlendes SDRconnect wird nicht gemeldet")
    print("ok     meldet, dass SDRconnect fehlt")
    fenster_pruefen()
    print("ok     Fenster ohne Fehler")
    warten(lambda: stand() is None, 60, "Das Programm beendet sich nicht, wenn das Fenster zu ist")
    print("ok     beendet sich mit dem Fenster")
finally:
    for p in ordner.glob("protokoll*.txt"):
        print(f"--- {p.name}\n" + p.read_text(encoding="utf-8", errors="replace"))
