"""OrbitPostcard: steuert SDRconnect, nimmt ISS-Überflüge auf und dekodiert die SSTV-Bilder.

Das Fenster ist eine lokale Seite im Browser (nur auf diesem Computer erreichbar).
"""
import asyncio
import csv
import datetime as dt
import json
import math
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import wave
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlparse

ORDNER = Path(__file__).resolve().parent
import protokoll

log = protokoll.einrichten(ORDNER)

import pakete

pakete.sichern()                                   # vor allem, was numpy braucht
import aprs_dekoder
import aprs_werte
import ariss_formular
import film_fenster
import film_index
import gelaende
import igate
import iss_kern as kern
import adsblol
import aktualisieren
import flugdaten
import modul_adsb
import modul_wetter
import sdr_suche
import startpruefung
import numpy as np
import sstv_dekoder as dek
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as ws_verbinden

PORT = 8437
VERSION = "1.12.0"            # steht auch im Dateinamen, Änderungen siehe VERSIONEN.txt
FILME = ORDNER / "Filme"
SPERRE_DATEI = ORDNER / "rauschsperre.json"
ZULETZT = ORDNER / "zuletzt.json"           # Stand beim letzten Schliessen, was nicht schon anderswo gemerkt wird
VIDEO_ART = {".webm": "video/webm", ".mp4": "video/mp4"}
FILM_LISTE = ORDNER / "filme_fertig.json"
WIN = sys.platform == "win32"
STILL = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SDR_CONFIG = Path(os.environ.get("APPDATA") or ORDNER) / "SDRplay" / "SDRconnect" / "config.json"
BILDER = ORDNER / "Bilder"
BERICHTE = ORDNER / "Fehlerberichte"
# Ordner der Wettersatelliten, in beiden Sprachen gleich
WETTER = ORDNER / "Images"
MIT_BILD = ORDNER / "Recordings_Decoded"       # woraus Bilder entstanden sind
OHNE_BILD = ORDNER / "Recordings_Failed"       # ohne Bild oder nicht verarbeitet
EINGEREICHT = BILDER / "eingereicht.json"    # Bilddatei: Zeitpunkt in ms, liegt bei den Bildern
ANGABEN = kern.DATEN / "meine_angaben.json"  # im Windows-Profil, gilt für alle Versionen und liegt nicht in der Cloud
ANGABEN_ALT = ORDNER / "meine_angaben.json"  # bis 0.17.4
WUENSCHE = ORDNER / "einstellungen.json"
ZEITRAUM = ORDNER / "sstv_zeitraum.json"
BEISPIEL = ORDNER / "Beispiel_Testbild.wav"
STANDORT_FEHLT = "Bitte zuerst unter «Einstellungen» deinen Standort wählen, sonst stimmen die Überflüge nicht."
sperre = threading.RLock()
stopp = threading.Event()
weck = threading.Event()

Z = {  # gemeinsamer Zustand, wird vom Fenster zweimal pro Sekunde gelesen
    "phase": "bereit",          # bereit | wartet | aufnahme | test | vorfuehrung
    "getrennt": False,          # während der Aufnahme keine Verbindung zu SDRconnect
    "status": "", "sdr": "pruefe", "ws": "", "live": None, "ueberflug": None, "ergebnis": None, "warnung": None,
    "sdr_seit": None, "sdr_dauer": 25,             # Beginn des Starts von SDRconnect (ms) und wie lange er zuletzt ging (s)
    "geplant": None,            # eingeschaltete Aufnahme, bis kurz davor läuft der Empfang weiter: Aufgang (ms)
    "von_selbst": False,                           # nach dem Programmstart einmal selbst empfangen
    "dekodiert": None, "livebild": None, "piep": True, "bahndaten": "", "fertig": 0, "empfaenger": {},
    "antennentest": None, "aprs": None, "adsb": None, "wetter": {"geplant": None, "laeuft": None, "dekodiert": False, "text": "", "nr": 0}, "sperre": {"an": False, "schwelle": 4, "zu": False}, "wieder": False, "gelaende": None, "update": {"geprueft": False, "neu": None}, "update_auto": True, "filmen": False, "kanal": "sstv", "film": None, "filmname": "", "film_alt": False, "aprs_mhz": kern.APRS_HZ / 1e6, "frequenz": kern.FREQUENZ_HZ / 1e6,
}
verlauf = deque(maxlen=1500)
fluege, fluege_zeit = [], 0.0
bahn_tage = None             # Alter der Bahndaten in Tagen
sichten = {}                 # Aufgang in ms -> (Sekunden frei über den Bergen, von, bis)
live_png, live_nr = b"", 0
letzter_abruf = time.time()
leitungen = 0                # offene Fenster, jedes hält eine Verbindung
fenster_zu = 0.0             # Zeitpunkt, an dem das letzte Fenster geschlossen wurde


wf_zeilen, wf_nr = deque(maxlen=90), 0


def wasserfall(zeile):
    global wf_nr
    with sperre:
        wf_nr += 1
        wf_zeilen.append((wf_nr, zeile))


kern.wasserfall = wasserfall


def strom():
    """Netzteil da? Gibt None (unbekannt) oder (am Netz, Akku in %) zurück."""
    if not WIN:
        return None
    import ctypes

    class Lage(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ubyte) for n in ("netz", "flag", "prozent", "spar")] + \
                   [(n, ctypes.c_uint32) for n in ("rest", "voll")]
    p = Lage()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(p)) or p.netz > 1:
        return None
    return [bool(p.netz), p.prozent if p.prozent <= 100 else None]


def zeitraum_laden():
    """Zeitraum, in dem die ISS Bilder sendet (UTC). Vorgabe: ARISS Series 36, Stand 30.12.2026."""
    a = {"von": "2026-12-31T09:45:00+00:00", "bis": "2027-01-08T16:30:00+00:00"}
    try:
        a.update(json.loads(ZEITRAUM.read_text(encoding="utf-8")))
        return [ms(dt.datetime.fromisoformat(a[k])) for k in ("von", "bis")]
    except (OSError, ValueError, TypeError):
        return [ms(dt.datetime(2026, 12, 31, 9, 45, tzinfo=dt.timezone.utc)),
                ms(dt.datetime(2027, 1, 8, 16, 30, tzinfo=dt.timezone.utc))]


sstv = []                    # Zeitraum mit Bildern: [von, bis] in ms
iss_lage, iss_zeit, iss_fehler = None, 0.0, ""


def iss_jetzt():
    """Höhe, Geschwindigkeit und Entfernung der ISS, höchstens einmal pro Sekunde gerechnet."""
    global iss_lage, iss_zeit, iss_fehler
    if time.monotonic() - iss_zeit > 1 and fluege_zeit:
        iss_zeit = time.monotonic()
        try:
            h, v, d = kern.lage(kern.satellit(), kern.jetzt())
            iss_lage = {"hoehe": round(h), "kmh": round(v), "fern": round(d)}
        except Exception as e:
            iss_lage = None
            if repr(e) != iss_fehler:              # sonst käme jede Sekunde eine Zeile ins Protokoll
                iss_fehler = repr(e)
                print("ISS-Lage:", iss_fehler)
    return iss_lage


angezeigt = {}               # zuletzt ins Protokoll geschriebene Anzeige, ohne Zahlen


def setze(**k):
    with sperre:
        Z.update(k)
        neu = []
        for art, name in (("status", "Anzeige:"), ("warnung", "Warnung:")):
            if art in k:                           # Zahlen laufen mit, etwa beim Dekodieren: nur eine Zeile
                kern_text = re.sub(r"\d+", "#", k[art] or "")
                if kern_text and kern_text != angezeigt.get(art):
                    neu.append((name, k[art]))
                angezeigt[art] = kern_text
    for zeile in neu:
        print(*zeile)


# Lautstärke: SDRconnect (1.0.12) kennt über die Schnittstelle nur 0..50. 50 ist sein Regler ganz
# rechts, grössere Werte ignoriert es. Unsere Anzeige 0..100 % entspricht dem ganzen Reglerweg.
LAUT_MAX = 50


def laut_zu_sdr(anzeige):
    return round(max(0, min(100, anzeige)) * LAUT_MAX / 100)


def sdr_zu_laut(wert):
    return None if wert is None else round(max(0, min(LAUT_MAX, wert)) * 100 / LAUT_MAX)


def ms(t):
    return round(t.timestamp() * 1000)


# ------------------------------------------------------------------ Überflüge
def fluege_rechnen():
    global fluege, fluege_zeit, sichten, bahn_tage
    frei = {}
    try:
        sat = kern.satellit()
        neu = kern.ueberfluege(sat, 72)
        frei = {ms(f[0]): kern.sicht(sat, f[0], f[2]) for f in neu}
        tage = abs(kern.TS.now() - sat.epoch)
        bahn_tage = tage
        setze(bahndaten=f"{tage:.1f} Tage alt".replace(".", ",") + (" – bitte neu laden!" if tage > 3 else ""))
    except Exception as e:
        neu, bahn_tage = [], None
        setze(bahndaten=f"fehlen ({e})")
    with sperre:
        fluege, fluege_zeit, sichten = neu, time.time(), frei


def flug_finden(auf_ms):
    with sperre:
        n = min(fluege, key=lambda f: abs(ms(f[0]) - auf_ms), default=None)
    if n is None or abs(ms(n[0]) - auf_ms) > 180_000:
        raise kern.Abbruch("Diesen Überflug gibt es nicht mehr. Bitte neu wählen.")
    return n


def bahnpunkte(flug, sat=None):
    sat, (auf, hoch, ab) = sat or kern.satellit(), flug
    punkte, t = [], auf
    while t <= ab + dt.timedelta(seconds=1):
        el, az, _ = kern.position(sat, t)
        punkte.append([ms(t), round(float(az), 2), round(float(el), 2)])
        t += dt.timedelta(seconds=2)
    s = kern.sicht(sat, auf, ab)
    return {"sicht": s and [s[0], s[1] and ms(s[1]), s[2] and ms(s[2])], "locator": kern.LOCATOR, "max": round(float(hoch[1])), "tmax": ms(hoch[0]), "bahn": punkte}


# ------------------------------------------------------------------ SDRconnect
def port_offen():
    try:
        with socket.create_connection(("127.0.0.1", 5454), 0.5):
            return True
    except OSError:
        return False


def sdr_prozesse():
    """Prozessnummern aller laufenden SDRconnect, None wenn Windows keine Auskunft gibt."""
    if not WIN:
        return [1] if port_offen() else []
    try:
        aus = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SDRconnect.exe", "/FO", "CSV", "/NH"], check=True,
                             capture_output=True, text=True, errors="replace", creationflags=STILL, timeout=15).stdout
        return [int(n) for n in re.findall(r'"SDRconnect\.exe","(\d+)"', aus, re.I)]
    except Exception as e:
        print("tasklist:", repr(e))
        return None


def sdr_laeuft():
    return sdr_prozesse() != []                    # im Zweifel gilt: läuft schon


def websocket_stand():
    """Was in den Einstellungen von SDRconnect steht: an, aus, geschuetzt oder unbekannt."""
    try:
        g = json.loads(SDR_CONFIG.read_text(encoding="utf-8-sig"))["global_settings"]
    except (OSError, ValueError, KeyError):
        return "unbekannt"
    if g.get("WebSocketTlsEnabled") or g.get("WebSocketAuthenticationEnabled"):
        return "geschuetzt"
    return "an" if g.get("WebSocketInterfaceEnabled") else "aus"


def websocket_einschalten():
    """Schaltet den WebSocket Server in der Einstellungsdatei ein. Nur aufrufen, wenn SDRconnect
    nicht läuft, weil es die Datei beim Schliessen neu schreibt. Alles andere bleibt unverändert."""
    if websocket_stand() != "aus":
        return False
    roh = SDR_CONFIG.read_bytes()
    neu, n = re.subn(rb'("WebSocketInterfaceEnabled"\s*:\s*)false', rb"\1true", roh, count=1)
    if not n:                                       # ältere Datei ohne diesen Eintrag
        neu, n = re.subn(rb'("global_settings"\s*:\s*\{)', rb'\1 "WebSocketInterfaceEnabled": true,', roh, count=1)
    if not n or json.loads(neu.decode("utf-8-sig"))["global_settings"].get("WebSocketInterfaceEnabled") is not True:
        return False
    sicherung = SDR_CONFIG.with_name("config_vor_OrbitPostcard.json")
    if not sicherung.exists():
        sicherung.write_bytes(roh)
    zwischen = SDR_CONFIG.with_name("config_OrbitPostcard.tmp")
    zwischen.write_bytes(neu)
    os.replace(zwischen, SDR_CONFIG)
    print("WebSocket Server in SDRconnect eingeschaltet")
    return True


def sdr_neu_mit_websocket():
    """Schliesst SDRconnect, schaltet den WebSocket Server ein und startet es wieder."""
    global letzter_start
    try:
        setze(sdr="startet", sdr_seit=None, status="SDRconnect wird neu gestartet ...")
        for p in sdr_prozesse() or []:
            subprocess.run(["taskkill", "/PID", str(p)], capture_output=True, creationflags=STILL, timeout=15)
        ende = time.monotonic() + 20
        while sdr_prozesse() and time.monotonic() < ende:
            time.sleep(0.5)
        if sdr_prozesse():
            raise kern.Abbruch("SDRconnect liess sich nicht schliessen. Bitte schliess es von Hand.")
        letzter_start = 0.0
        sdr_starten()
        setze(status="")
    except Exception as e:
        print("Neustart SDRconnect:", repr(e))
        setze(warnung=str(e), status="", sdr="kein_websocket")
    finally:
        neustart.clear()


neustart = threading.Event()
start_sperre = threading.Lock()
letzter_start = 0.0


def sdr_starten():
    """Startet SDRconnect höchstens einmal, auch wenn mehrere Stellen gleichzeitig fragen."""
    global letzter_start
    with start_sperre:
        if time.monotonic() - letzter_start < 30 or port_offen() or sdr_laeuft():
            sdr_minimieren()
            return
        exe = sdr_suche.finden()
        if exe is None:
            setze(sdr="fehlt")
            raise kern.Abbruch("SDRconnect wurde nicht gefunden.")
        try:
            websocket_einschalten()
        except Exception as e:
            print("WebSocket einschalten:", repr(e))
        letzter_start = time.monotonic()
        kern.wecken.zurueck()
        setze(sdr="startet", sdr_seit=round(time.time() * 1000))
        print("Starte SDRconnect")
        si = None
        if WIN:
            si = subprocess.STARTUPINFO()
            si.dwFlags, si.wShowWindow = subprocess.STARTF_USESHOWWINDOW, 7      # minimiert, ohne Fokus
        subprocess.Popen([str(exe)], cwd=str(exe.parent), startupinfo=si)
    sdr_minimieren()


def sdr_sichern(dauer=40, takt=2):
    """Sorgt nach dem Start dafür, dass SDRconnect wirklich läuft. Schliesst sich gerade noch ein altes,
    wird gewartet, bis es weg ist, und dann neu gestartet."""
    gut, ende = 0, time.monotonic() + dauer
    while time.monotonic() < ende and gut < 3:
        if Z["phase"] not in ("bereit", "wartet") or neustart.is_set():
            return                                 # es läuft schon etwas, nicht dreinreden
        if port_offen():
            gut += 1
        else:
            gut = 0
            try:
                sdr_starten()                      # tut nichts, solange noch eines läuft
            except kern.Abbruch:                   # nicht installiert, der Hinweis steht schon im Fenster
                return
        time.sleep(takt)
    weck.set()


def sdr_doppelte_schliessen():
    """Läuft SDRconnect mehrfach, bleibt nur das mit dem WebSocket-Anschluss. Die anderen Fenster
    werden normal geschlossen, wie mit dem X. Nie während einer Aufnahme."""
    pids = sdr_prozesse()
    if not WIN or not pids or len(pids) < 2:
        return
    aus = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, errors="replace",
                         creationflags=STILL, timeout=15).stdout
    m = re.search(r":5454\s+\S+:0\s+\S+\s+(\d+)", aus)
    if not m or int(m[1]) not in pids:
        return                                     # unklar, welches das richtige ist: nichts anfassen
    zuviel = [str(p) for p in pids if p != int(m[1])]
    print("SDRconnect läuft mehrfach:", pids, "behalte", m[1])
    for p in zuviel:
        subprocess.run(["taskkill", "/PID", p], capture_output=True, creationflags=STILL, timeout=15)
    setze(status="SDRconnect lief mehrfach, das überzählige wurde geschlossen")


def fenster_stellen(muster, befehl, ruhe):
    """Sucht ein Windows-Fenster nach Titel und minimiert (7) oder maximiert (3) es."""
    if not WIN:
        return
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    typ = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    fertig = u.IsIconic if befehl == 7 else u.IsZoomed

    def lauf():
        ruhig, ende = 0, time.monotonic() + 45
        while time.monotonic() < ende and ruhig < ruhe:
            da, offen = [], []

            def jedes(h, _):
                t = ctypes.create_unicode_buffer(200)
                u.GetWindowTextW(wintypes.HWND(h), t, 200)
                if u.IsWindowVisible(wintypes.HWND(h)) and re.match(muster, t.value):
                    da.append(h)
                    if not fertig(wintypes.HWND(h)):
                        offen.append(h)
                return True
            u.EnumWindows(typ(jedes), 0)
            for h in offen:
                u.ShowWindow(wintypes.HWND(h), befehl)
            ruhig = ruhig + 1 if da and not offen else 0
            time.sleep(0.5)
    threading.Thread(target=lauf, daemon=True).start()


def sdr_minimieren():
    fenster_stellen(r"SDRconnect \d", 7, 6)


def sdr_pruefen(wecken=False):
    """Fragt SDRconnect kurz ab. Läuft nie während einer Aufnahme. Mit wecken schaltet es den Empfänger ein:
    Vorher meldet SDRconnect nach seinem Start, dass es keine Befehle annimmt."""
    if not port_offen():
        return "kein_websocket" if sdr_laeuft() else "aus"
    try:
        with ws_verbinden(kern.ADRESSE, open_timeout=3, close_timeout=1, max_size=None) as ws:
            def frage(ereignis, name, wert=""):
                ws.send(json.dumps({"event_type": ereignis, "property": name, "device": "primary", "value": str(wert)}))
            gesetzt = False
            while kern.auftraege:
                frage("set_property", *kern.auftraege.popleft())
                gesetzt = True
            if gesetzt:
                time.sleep(0.4)
            namen = ("active_antenna", "valid_antennas", "lna_state", "lna_state_min", "lna_state_max",
                     "audio_mute", "audio_volume_percent", "can_control", "valid_devices", "active_device")
            for n in namen:
                frage("get_property", n)
            e, ende = {}, time.monotonic() + 3
            while time.monotonic() < ende and len(e) < len(namen):
                try:
                    m = json.loads(ws.recv(timeout=2))
                except TimeoutError:
                    break
                except (ValueError, TypeError):
                    continue
                if m.get("event_type") == "get_property_response" and m.get("property") in namen:
                    e[m["property"]] = m.get("value")
            steuerung = str(e.pop("can_control", "")).lower() != "false"
            if e:
                melden("empfaenger", e)
            geraete, aktiv = e.pop("valid_devices", None), e.pop("active_device", None)
            kern.wecken.notieren(geraete, aktiv, steuerung)
            if not steuerung and wecken and not kern.stecker.weg and kern.wecken.darf(geraete):
                if name := kern.wecken.waehlen(geraete, aktiv):
                    print("Wähle den Empfänger")
                    frage("selected_device_name", "", name)
                    time.sleep(1)
                frage("device_stream_enable", "", "true")
                ende = time.monotonic() + 3
                while not steuerung and time.monotonic() < ende:
                    time.sleep(0.3)
                    frage("get_property", "can_control")
                    while time.monotonic() < ende:
                        try:
                            m = json.loads(ws.recv(timeout=0.5))
                        except TimeoutError:
                            break
                        except (ValueError, TypeError):
                            continue
                        if m.get("event_type") == "get_property_response" and m.get("property") == "can_control":
                            steuerung = str(m.get("value")).lower() != "false"
                            break
                print(f"Empfänger eingeschaltet, {time.monotonic() - letzter_start:.0f} s nach dem Start: "
                      + ("bereit" if steuerung else "noch keine Steuerung"))
            return "bereit" if steuerung else "ohne_steuerung"
    except Exception as e:
        print("Prüfung:", repr(e))
    return "kein_websocket"


def schluss_waechter():
    """Beendet Programm und SDRconnect, sobald das Fenster zu ist und keine Aufnahme mehr läuft."""
    while True:
        time.sleep(1)
        zu = not leitungen and fenster_zu and time.time() - fenster_zu > 6
        verwaist = not leitungen and time.time() - letzter_abruf > 300
        if (zu or verwaist) and not naechster_flug() and not plan and not wetter_aktiv() \
                and Z["phase"] in ("bereit", "empfang", "vorfuehrung", "antennentest") and not Z["dekodiert"]:
            stopp.set()
            time.sleep(1.5)
            if leitungen:                          # inzwischen wieder geöffnet: weiterlaufen
                stopp.clear()
                continue
            print("Fenster geschlossen, beende SDRconnect und das Programm.")
            film_fenster.schliessen(FILM_PROFIL)
            if WIN:
                for p in sdr_prozesse() or []:      # normal schliessen, wie mit dem X
                    subprocess.run(["taskkill", "/PID", str(p)], capture_output=True, creationflags=STILL, timeout=15)
            os._exit(0)


def sdr_installiert(code):
    """Nach winget. Den Start übernimmt der Wächter."""
    if code and not sdr_suche.finden():
        setze(warnung="SDRconnect wurde nicht installiert. Du kannst es nochmals versuchen oder die Download-Seite nehmen.")
    weck.set()


def sdr_ort_lernen():
    """Läuft SDRconnect von einem unbekannten Ort, merkt sich das Programm diesen für den nächsten Start."""
    if WIN and not sdr_suche.finden():
        for pid in sdr_prozesse() or []:
            if p := sdr_suche.vom_prozess(pid):
                print("SDRconnect liegt an einem anderen Ort, gemerkt.")
                sdr_suche.merken(p)
                return


def waechter():
    seit = time.time()
    doppelt, gelernt = 0.0, False
    nachholen = time.monotonic() + 20
    while True:
        weiter_empfangen()
        serie_weiter()
        if time.monotonic() > nachholen:
            nachholen = time.monotonic() + 60
            threading.Thread(target=liegengebliebenes, daemon=True).start()
        if Z["phase"] in ("bereit", "wartet") and not neustart.is_set():
            frisch = time.time() - seit < 40 or 0 < time.monotonic() - letzter_start < 40
            s = sdr_pruefen(wecken=frisch and Z["von_selbst"] and Z["phase"] in ("bereit", "wartet"))
            if s == "aus" and not sdr_suche.finden():
                s = "fehlt"
            elif s == "aus" and Z["sdr"] == "fehlt":         # gerade installiert: von selbst starten
                if sdr_suche.bereit_zum_start():
                    threading.Thread(target=sdr_sichern, daemon=True).start()
                    time.sleep(1)
                    s = "startet"
                    seit = time.time()
                else:
                    s = "fehlt"
            elif s != "aus" and not gelernt:
                gelernt = True
                try:
                    sdr_ort_lernen()
                except Exception as e:
                    print("Ort von SDRconnect:", repr(e))
            if s in ("kein_websocket", "ohne_steuerung") and frisch:
                s = "startet"                      # kurz nach dem Start nimmt SDRconnect noch keine Befehle an
            elif s == "aus" and 0 < time.monotonic() - letzter_start < 10:
                s = "startet"                      # Windows zeigt das neue Programm noch nicht an
            elif s == "ohne_steuerung":
                s = "bereit"                       # danach sagt der Empfang selbst, was fehlt
            if s in ("aus", "bereit"):
                seit = time.time() if s == "aus" else 0
            if s != "startet" and Z["sdr_seit"]:   # die Anzeige zählt beim nächsten Start diese Dauer herunter
                dauer = time.monotonic() - letzter_start
                if s == "bereit" and 2 < dauer < 90:
                    setze(sdr_dauer=round(dauer))
                    zuletzt_merken(sdr_dauer=round(dauer))
                setze(sdr_seit=None)
            if Z["phase"] in ("bereit", "wartet") and not neustart.is_set():
                setze(sdr=s, ws=websocket_stand() if s == "kein_websocket" else "")
            if s == "bereit" and Z["phase"] == "bereit" and time.time() - doppelt > 20:
                doppelt = time.time()
                try:
                    sdr_doppelte_schliessen()
                except Exception as e:
                    print("Doppelte:", repr(e))
        if time.time() - fluege_zeit > 120:
            fluege_rechnen()
        weck.wait({"bereit": 8, "startet": 1}.get(Z["sdr"], 3))
        weck.clear()


# ------------------------------------------------------------------ Töne
def piep(hz, dauer, anzahl=1):
    if not Z["piep"]:
        return

    def los():
        try:
            import winsound
            for _ in range(anzahl):
                winsound.Beep(hz, dauer)
                time.sleep(0.12)
        except Exception:
            pass
    threading.Thread(target=los, daemon=True).start()


def countdown(auf):
    """Zweimal piepen 60 s vor Aufgang, kurz bei den letzten 5 s, lang bei Aufgang."""
    for vor, hz, dauer, n in [(60, 900, 250, 2)] + [(k, 900, 90, 1) for k in (5, 4, 3, 2, 1)] + [(0, 1400, 700, 1)]:
        while (rest := (auf - kern.jetzt()).total_seconds() - vor) > 0:
            if stopp.wait(min(rest, 1)):
                return
        if rest > -1:
            piep(hz, dauer, n)


# ------------------------------------------------------------------ Live-Dekoder
class LiveFaden:
    def __init__(self, fs, stamm):
        self.dekoder, self.stuecke, self.aus, self.stamm, self.nr = dek.Live(fs), deque(), False, stamm, 0
        self.takt = 1.5
        threading.Thread(target=self.lauf, daemon=True).start()

    def ton(self, links):
        self.stuecke.append(np.array(links, dtype=np.int16))

    def lauf(self):
        global live_png, live_nr
        while not self.aus:
            t0 = time.monotonic()
            try:
                stuecke = []
                while self.stuecke:
                    stuecke.append(self.stuecke.popleft())
                if stuecke:
                    self.dekoder.ton(np.concatenate(stuecke))
                    bild = self.dekoder.schritt()
                    if bild:
                        rgb, zeilen, fertig = bild
                        tmp = ORDNER / "live.png"
                        dek.png_schreiben(tmp, rgb)
                        live_png, live_nr = tmp.read_bytes(), live_nr + 1
                        self.nr += fertig
                        setze(livebild={"nr": live_nr, "prozent": round(100 * zeilen / dek.ZEILEN), "fertig": fertig,
                                        "anzahl": self.nr})
            except Exception:
                traceback.print_exc()             # Live-Fehler dürfen die Aufnahme nie stören
            time.sleep(max(0.1, self.takt - (time.monotonic() - t0)))


# Pakete der ISS und der Stationen am Boden bleiben getrennt, in der Anzeige und in den Dateien
aprs_listen = {n: deque(maxlen=200) for n in ("APRS-ISS", "APRS-144.800")}
aprs_zaehler = dict.fromkeys(aprs_listen, 0)
beschreibungen = aprs_werte.Beschreibungen(kern.DATEN / "telemetrie.json")


class AprsFaden:
    """Dekodiert APRS-Pakete neben dem Empfang, zeigt sie an und schreibt sie in eine Textdatei.

    Arbeitet mit dem Rohsignal und zwei eigenen, verschieden schmalen Empfängern."""

    def __init__(self, name):
        self.name, self.liste = name, aprs_listen[name]
        self.wege = [(kern.FmEmpfang(b), aprs_dekoder.Aprs(50_000)) for b in (4500, 6500)]
        self.stuecke, self.aus, self.nr, self.gesehen = deque(), False, 0, {}
        self.wav, self.wav_n = None, 0
        igate.empfang(True)
        setze(aprs=list(self.liste))
        threading.Thread(target=self.lauf, daemon=True).start()

    def iq(self, roh, versatz):
        self.stuecke.append((roh, versatz))

    def neu(self, p):
        """Zeigt ein Paket an und schreibt es auf. Beide Wege finden oft dasselbe."""
        k, t, rahmen = (p["von"], p["an"], p["weg"], p["roh"]), time.monotonic(), p.pop("rahmen")
        if t - self.gesehen.get(k, -9) < 3:
            return
        self.gesehen[k] = t
        igate.paket(rahmen)
        self.nr += 1
        aprs_zaehler[self.name] += 1
        jetzt = dt.datetime.now()
        name = p["art"][7:] if p.get("art", "").startswith("Objekt ") else p["von"]
        if "beschreibt" in p:                      # Namen und Einheiten: schon gezeigte Berichte nachrechnen
            station, text = p.pop("beschreibt")
            beschreibungen.merken(station, text)
            for q in self.liste:
                if q.get("station") == station:
                    q["telemetrie"] = beschreibungen.rechnen(station, q["bericht"])
        if "bericht" in p:
            p["station"], p["telemetrie"] = name, beschreibungen.rechnen(name, p["bericht"])
        if "breite" in p:
            p["km"], p["az"] = entfernung(p["breite"], p["laenge"])
        p["nr"], p["zeit"] = aprs_zaehler[self.name], jetzt.strftime("%H:%M:%S")
        self.liste.appendleft(p)
        setze(aprs=list(self.liste))
        with open(kern.AUFNAHMEN / f"{self.name}_{jetzt:%Y-%m-%d}.txt", "a", encoding="utf-8") as f:
            f.write(f"{p['zeit']}  {p['kopf']}{',' + p['weg'] if p['weg'] else ''}:{p['roh']}\n")
        tabelle = kern.AUFNAHMEN / f"{self.name}_{jetzt:%Y-%m-%d}.csv"      # für Excel: Strichpunkt, UTF-8 mit Kennung
        zeile = [p["zeit"], p["von"], p["an"], (p["ueber"] + "," if "ueber" in p else "") + p["weg"], p.get("art", ""), p.get("km", ""), p.get("az", ""),
                 *(f"{p[k]:.5f}".replace(".", ",") if k in p else "" for k in ("breite", "laenge")),
                 " | ".join(t for t in (aprs_werte.kurz(p), p["text"]) if t)]
        zeile = ["'" + z if isinstance(z, str) and re.match(r"[=+@]|-\D", z) else z for z in zeile]     # nie als Formel öffnen
        neu = not tabelle.exists()
        with open(tabelle, "a", encoding="utf-8-sig" if neu else "utf-8", newline="") as f:
            w = csv.writer(f, delimiter=";")
            if neu:
                w.writerow(["Zeit/Time", "Von/From", "An/To", "Weg/Path", "Art/Type", "km", "Richtung/Bearing", "Breite/Lat", "Länge/Lon", "Text"])
            w.writerow(zeile)

    def lauf(self):
        while True:
            ende = self.aus
            try:
                while self.stuecke:
                    versatz, teile = self.stuecke[0][1], []
                    while self.stuecke and self.stuecke[0][1] == versatz and len(teile) < 40:
                        teile.append(self.stuecke.popleft()[0])
                    roh = b"".join(teile)
                    self.sichern(roh)
                    d = np.frombuffer(roh, "<i2").astype(np.float32)
                    x = d[0::2] + 1j * d[1::2]
                    for empfang, dekoder in self.wege:
                        for p in dekoder.ton(empfang.ton(x, versatz)):
                            self.neu(p)
            except Exception:
                traceback.print_exc()
            if ende:
                igate.empfang(False)
                if self.wav:
                    self.wav.close()
                return
            time.sleep(0.4)

    def sichern(self, roh):
        """Behält die ersten 90 s Rohsignal der letzten APRS-Sitzung zum Nachprüfen."""
        if self.wav is None:
            self.wav = wave.open(str(kern.AUFNAHMEN / f"{self.name}_letzte_IQ.wav"), "wb")
            self.wav.setparams((2, 2, kern.ABTASTRATE, 0, "NONE", ""))
        if self.wav_n < kern.ABTASTRATE * 360:
            self.wav.writeframesraw(roh)
            self.wav_n += len(roh)


def entfernung(b, l):
    """Entfernung (km) und Richtung (Grad) vom eigenen Standort."""
    b0, l0 = (math.radians(x) for x in kern.PUNKT)
    b1, l1 = math.radians(b), math.radians(l)
    d = math.acos(max(-1, min(1, math.sin(b0) * math.sin(b1) + math.cos(b0) * math.cos(b1) * math.cos(l1 - l0))))
    az = math.atan2(math.sin(l1 - l0) * math.cos(b1),
                    math.cos(b0) * math.sin(b1) - math.sin(b0) * math.cos(b1) * math.cos(l1 - l0))
    return round(d * 6371), round(math.degrees(az)) % 360


def modus(hoch_ms):
    """SSTV hat Vorrang. Ausserhalb des angekündigten Zeitraums wird auf APRS gehört."""
    if not sstv:
        sstv[:] = zeitraum_laden()
    return "sstv" if sstv[0] <= hoch_ms <= sstv[1] else "aprs"


def mhz_lesen(text):
    """Frequenz aus einem Eingabefeld, None wenn sie nicht brauchbar ist."""
    try:
        mhz = float(str(text).strip().replace(",", "."))
    except ValueError:
        return None
    return mhz if 1 <= mhz <= 2000 else None


MB_JE_UEBERFLUG = 900                              # Wettersatelliten: je Frequenz
letzter_flug = 0              # Aufgang des Überflugs, der zuletzt aufgenommen wurde (ms)
speicher_text = None          # Warnung, wenn der Platz auf der Festplatte knapp ist


def naechster_flug():
    """Der nächste Überflug für die automatische Aufnahme, None wenn keiner kommt oder der Schalter aus ist."""
    wahl = zuletzt.get("alle")
    if not wahl:
        return None
    with sperre:
        liste = list(fluege)
    return next((f for f in liste if f[2] > kern.jetzt() and ms(f[0]) > letzter_flug + 180_000
                 and (wahl == "alle" or modus(ms(f[1][0])) == "sstv")), None)


def begleitdatei(wert, info):
    """Schreibt die Angaben schon beim Beginn. Mit «offen» erkennt der nächste Start eine abgebrochene Aufnahme."""
    try:
        wert["ton"].with_suffix(".json").write_text(json.dumps({
            **info, "beginn_utc_ms": ms(wert["beginn"]), "offen": True, "iq": wert["iq"] and wert["iq"].name}), encoding="utf-8")
    except OSError as e:
        print("Begleitdatei:", repr(e))


def liegengebliebenes():
    """Dekodiert Aufnahmen, die ein Absturz des Programms unterbrochen hat. Nie kurz vor oder während einer Aufnahme."""
    if Z["phase"] not in ("bereit", "empfang", "wartet") or Z["dekodiert"] \
            or (auf := Z["ueberflug"] or Z["geplant"]) and auf - time.time() * 1000 < 900_000:
        return
    for d in sorted(kern.AUFNAHMEN.glob("ISS_*_Ton.json")):
        try:
            info = json.loads(d.read_text(encoding="utf-8"))
            if not info.pop("offen", False):
                continue
            iq = info.pop("iq", None)
            d.write_text(json.dumps(info), encoding="utf-8")       # auch bei einem Fehler nur einmal versuchen
            ton = d.with_suffix(".wav")
            if not ton.exists():
                continue
            print("Unterbrochene Aufnahme wird dekodiert:", ton.name)
            kern.kopf_richten(ton)
            neu = dekodieren(ton)
            roh = iq and kern.AUFNAHMEN / iq
            if roh and roh.exists() and roh.stat().st_size > 1e6:
                kern.kopf_richten(roh)
                sat = kern.satellit()
                aus_rohsignal(roh, lambda t: kern.position(sat, t, round(info["mhz"] * 1e6)), info, neu)
        except Exception as e:
            print("Unterbrochene Aufnahme:", d.name, repr(e))
        return                                     # eine nach der anderen


def speicher_pruefen(anzahl=1):
    """Prüft den Platz auf der Festplatte. False, wenn das Rohsignal nicht mehr sicher Platz hat."""
    global speicher_text
    try:
        kern.AUFNAHMEN.mkdir(exist_ok=True)
        frei = shutil.disk_usage(kern.AUFNAHMEN).free / 1e6
    except OSError as e:
        print("Speicher:", repr(e))
        return True
    reicht = int(max(0, frei - 1000) // MB_JE_UEBERFLUG)
    speicher_text = None
    if not reicht:
        speicher_text = f"Nur noch {frei / 1000:.1f} GB frei. Aufgenommen wird der Ton, aber kein Rohsignal. Bitte alte Aufnahmen löschen."
    elif reicht < max(3, anzahl):
        speicher_text = f"Nur noch {frei / 1000:.1f} GB frei, das reicht für etwa {reicht} {'Überflug' if reicht == 1 else 'Überflüge'}. Bitte alte Aufnahmen löschen."
    return bool(reicht)


def serie_weiter():
    """Schaltet die Aufnahme für den nächsten Überflug ein, solange die automatische Aufnahme eingeschaltet ist."""
    if Z["phase"] in ("bereit", "empfang") and not Z["dekodiert"] and not neustart.is_set() and not plan and not danach \
            and (flug := naechster_flug()):
        try:
            einschalten(flug)
        except kern.Abbruch as e:
            print("Nächster Überflug:", e)


# Eine eingeschaltete Aufnahme lässt den laufenden Empfang weiterlaufen und übernimmt den Empfänger erst kurz vorher
RESERVE_S = 180                                    # so lange vor dem Beginn der Aufnahme endet der Empfang
plan = None                                        # der Überflug, solange der Empfang noch läuft
danach = None                                      # was vor der Aufnahme lief: Frequenz in MHz oder "adsb"
danach_seit = 0.0


def rest_bis(flug):
    """Sekunden bis zum Beginn der Aufnahme."""
    return (flug[0] - kern.jetzt()).total_seconds() - kern.VORLAUF_S


def planen(flug):
    global plan
    plan = flug
    setze(geplant=flug and ms(flug[0]))
    zuletzt_merken(aufnahme=flug and ms(flug[0]))


def einschalten(flug):
    """Läuft ein Empfang und ist noch Zeit, bleibt er. Sonst wartet gleich die Aufnahme."""
    print("Aufnahme eingeschaltet für den Überflug vom", kern.lokal(flug[0]))
    if Z["phase"] == "empfang" and rest_bis(flug) > RESERVE_S:
        planen(flug)
    else:
        starten("aufnahme", flug)


def plan_waechter():
    """Übergibt den Empfänger rechtzeitig an die Aufnahme. Eigener Faden, damit nichts anderes ihn aufhält."""
    ruhig = 0
    while True:
        time.sleep(1)
        try:
            flug = plan
            ruhig = ruhig + 1 if flug and Z["phase"] == "bereit" else 0
            if not flug:
                continue
            if flug[2] <= kern.jetzt():
                planen(None)
            elif rest_bis(flug) <= RESERVE_S or ruhig > 5:       # Empfang von Hand gestoppt: die Aufnahme wartet weiter
                starten("aufnahme", flug)
        except Exception as e:
            print("Übergabe an die Aufnahme:", repr(e))


def weiter_empfangen():
    """Nach der Aufnahme läuft wieder, was vorher lief."""
    global danach, danach_seit
    if danach is None or plan or Z["phase"] != "bereit" or Z["dekodiert"] or neustart.is_set():
        danach_seit = 0.0
        return
    danach_seit = danach_seit or time.monotonic()
    flug = naechster_flug()
    if flug and rest_bis(flug) < RESERVE_S + 60 or time.monotonic() - danach_seit > 120:      # keine Zeit oder kein SDRconnect
        danach = None if time.monotonic() - danach_seit > 120 else danach
        if danach and flug:
            starten("aufnahme", flug)
    elif Z["sdr"] == "bereit":
        ziel, danach = danach, None
        starten("empfang", ziel)


def sstv_hz():
    """Die eingestellte SSTV-Frequenz, sie gilt beim Mithören und bei der Aufnahme."""
    mhz = mhz_lesen(zuletzt.get("tf") or "")
    return round(mhz * 1e6) if mhz else kern.FREQUENZ_HZ


# ------------------------------------------------------------------ Wettersatelliten
# Die Aufnahme läuft als «empfang»: Die ISS-Aufnahme beendet sie darum von selbst, wie jeden anderen Empfang.
wetter_fluege, wetter_sicht, wetter_zeit = [], {}, 0.0
wetter_sats, wetter_lage, wetter_lage_zeit = {}, {}, 0.0
wetter_plan = None                                 # (Nummer, Name, auf, hoch, ab) des gewählten Überflugs
wetter_aus = set()                                 # Überflüge, die die automatische Aufnahme auslässt, weil sie schon begonnen haben
wetter_vorher = None                               # was vor der Aufnahme lief: Frequenz in MHz oder "adsb"
satdump_da = (None, -1e9)


def wetter_setzen(**k):
    with sperre:
        Z["wetter"] = {**Z["wetter"], **k}


def wetter_hz():
    """Die gewählte Frequenz, sie gilt beim Mithören und bei der Aufnahme."""
    return modul_wetter.FREQUENZEN.get(zuletzt.get("wetter_mhz"), modul_wetter.FREQUENZ_HZ)


def wetter_aktiv():
    return bool(wetter_plan or zuletzt.get("wetter_alle") or Z["wetter"]["laeuft"] or Z["wetter"]["dekodiert"])


def wetter_marke(flug):
    """Kennung eines Überflugs. Neu gerechnete Zeiten weichen um Sekunden ab, die Umlaufnummer seit 1970 nicht."""
    return flug[0], round(flug[3][0].timestamp() / 1800)


def wetter_reihe():
    """Was die automatische Aufnahme nimmt: alles ausser schon Begonnenem und dem, was der ISS in die Quere käme.

    Überschneiden sich zwei Satelliten, gilt der höhere Überflug."""
    iss = iss_geplant()
    with sperre:
        liste = [f for f in wetter_fluege if (f[4] - kern.jetzt()).total_seconds() > 120]
    liste = [f for f in liste if wetter_marke(f) not in wetter_aus and not modul_wetter.stoert(f[2], f[4], iss)]
    genommen = []
    for f in sorted(liste, key=lambda f: -float(f[3][1])):
        if not modul_wetter.stoert(f[2], f[4], [(g[2], g[3], g[4]) for g in genommen], 60):
            genommen.append(f)
    return sorted(genommen, key=lambda f: f[2])


def im_zeitplan():
    """Die Filterknöpfe über dem Zeitplan, mindestens einer ist ein. Die automatische Aufnahme nimmt genau, was die Liste zeigt."""
    return set(str(zuletzt.get("zeitplan", "")).split(",")) & {"sstv", "wetter"} or {"sstv", "wetter"}


def zeitplan_anwenden():
    """Gleicht eine eingeschaltete automatische Aufnahme den Filtern an. Eine laufende Aufnahme geht zu Ende."""
    wahl = im_zeitplan()
    if "sstv" not in wahl:
        mit = Z["von_selbst"]                      # das Mithören läuft danach weiter wie vorher
        befehl("ausschalten", {})
        setze(von_selbst=mit)
    elif zuletzt.get("alle") != iss_wahl():
        befehl("alle", {"wahl": iss_wahl()})
    w = "wetter" in wahl and bool(satdump())       # ohne SatDump gibt es kein Bild, nur grosse Dateien
    if w != bool(zuletzt.get("wetter_alle")) or not w and wetter_plan:
        wetter_alle(w)


def iss_wahl():
    return "sstv" if zuletzt.get("alle_wahl") == "sstv" else "alle"


def auto_an():
    return bool(zuletzt.get("alle") or zuletzt.get("wetter_alle"))


def wetter_alle(an):
    """Schaltet die automatische Aufnahme aller Überflüge ein oder aus. Eine laufende Aufnahme geht zu Ende."""
    wetter_aus.clear()
    laeuft = Z["wetter"]["laeuft"]
    if laeuft:
        wetter_aus.update(wetter_marke(f) for f in wetter_fluege if f[0] == laeuft["nr"] and abs(ms(f[2]) - laeuft["auf"]) < 180_000)
    zuletzt_merken(wetter_alle=bool(an))
    wetter_planen(None)
    print("Automatische Aufnahme der Wettersatelliten", "ein" if an else "aus")


def satdump():
    global satdump_da
    if time.monotonic() - satdump_da[1] > 20:
        satdump_da = (modul_wetter.satdump_finden(), time.monotonic())
    return satdump_da[0]


def wetter_rechnen():
    global wetter_fluege, wetter_sicht, wetter_zeit, wetter_sats
    wetter_zeit = time.time()
    sats = modul_wetter.satelliten()
    neu = modul_wetter.ueberfluege(48, sats=sats)
    frei = {ms(f[2]): kern.sicht(sats[f[0]], f[2], f[4]) for f in neu}
    with sperre:
        wetter_fluege, wetter_sicht, wetter_sats = neu, frei, sats


def wetter_finden(nr, auf_ms):
    with sperre:
        f = next((f for f in wetter_fluege if f[0] == nr and abs(ms(f[2]) - auf_ms) < 180_000), None)
    if f is None or f[4] <= kern.jetzt():
        raise kern.Abbruch("Diesen Überflug gibt es nicht mehr. Bitte neu wählen.")
    return f


def iss_geplant():
    """Die ISS-Überflüge, die aufgenommen werden sollen."""
    wahl, auf = zuletzt.get("alle"), Z["ueberflug"] or Z["geplant"]
    with sperre:
        return [f for f in fluege if auf and abs(ms(f[0]) - auf) < 180_000
                or wahl == "alle" or wahl == "sstv" and modus(ms(f[1][0])) == "sstv"]


def wetter_planen(flug):
    global wetter_plan
    if flug and Z["wetter"]["laeuft"]:
        raise kern.Abbruch("Gerade wird ein Wettersatellit aufgenommen. Bitte zuerst die Aufnahme stoppen.")
    if flug and modul_wetter.stoert(flug[2], flug[4], iss_geplant()):
        raise kern.Abbruch("Zu dieser Zeit ist eine ISS-Aufnahme eingeschaltet, sie hat Vorrang.")
    wetter_plan = flug
    wetter_setzen(geplant=flug and {"nr": flug[0], "auf": ms(flug[2])}, text="")
    zuletzt_merken(wetter=flug and {"nr": flug[0], "auf": ms(flug[2])})
    if flug:
        print("Aufnahme eingeschaltet für", flug[1], "am", kern.lokal(flug[2]))


def wetter_stoppen():
    if Z["wetter"]["laeuft"]:                      # beginnt nicht gleich nochmals, steht schon in wetter_aus
        stopp.set()
    wetter_planen(None)


def wetter_waechter():
    """Startet die Aufnahme rechtzeitig und rechnet die Überflüge nach."""
    global wetter_vorher
    gemerkt, gemeldet = zuletzt.get("wetter"), 0.0
    while True:
        time.sleep(1)
        try:
            if time.time() - wetter_zeit > 600:
                try:
                    wetter_rechnen()
                except kern.Abbruch as e:          # noch keine Bahndaten, in zehn Minuten nochmals
                    wetter_setzen(text=str(e))
            if gemerkt:                            # vor dem Neustart des Programms eingeschaltet
                alt, gemerkt = gemerkt, None
                try:
                    wetter_planen(wetter_finden(str(alt["nr"]), int(alt["auf"])))
                except (kern.Abbruch, KeyError, TypeError, ValueError) as e:
                    print("Wettersatellit:", e)
                    zuletzt_merken(wetter=None)
            if zuletzt.get("wetter_alle") and not Z["wetter"]["laeuft"]:
                flug = next(iter(wetter_reihe()), None)
                if flug and (not wetter_plan or wetter_marke(flug) != wetter_marke(wetter_plan)):
                    text = Z["wetter"]["text"]     # das Ergebnis des letzten Überflugs bleibt stehen
                    wetter_planen(flug)
                    wetter_setzen(text=text)
            flug = wetter_plan
            if not flug:
                continue
            if flug[4] <= kern.jetzt():
                wetter_planen(None)
                wetter_setzen(text="Der Überflug ist vorbei, es wurde nichts aufgenommen.")
                continue
            if (flug[2] - kern.jetzt()).total_seconds() > 30 or Z["wetter"]["dekodiert"]:
                continue
            if modul_wetter.stoert(flug[2], flug[4], iss_geplant()):
                wetter_planen(None)
                wetter_setzen(text="Nicht aufgenommen, weil die ISS-Aufnahme Vorrang hat.")
                continue
            if Z["phase"] not in ("bereit", "empfang", "wartet") or Z["sdr"] != "bereit" and Z["phase"] != "empfang":
                if time.monotonic() - gemeldet > 30:
                    gemeldet = time.monotonic()
                    wetter_setzen(text="Warte auf den Empfänger ...")
                continue
            wetter_vorher = ("adsb" if adsb_an() else Z["frequenz"]) if Z["phase"] == "empfang" else None
            starten("empfang", flug)
            wetter_aus.add(wetter_marke(flug))
            wetter_planen_ende()
        except Exception as e:
            print("Wettersatellit:", repr(e))


def wetter_planen_ende():
    global wetter_plan
    wetter_plan = None
    wetter_setzen(geplant=None)
    zuletzt_merken(wetter=None)


def wetter_faden(flug):
    nr, name, auf, hoch, ab = flug
    halt, erg, iq, iqs = stopp, {}, None, []
    kern.wach_halten(True)
    wetter_setzen(laeuft={"nr": nr, "name": name, "auf": ms(auf), "ab": ms(ab)}, text="")
    try:
        with sperre:
            verlauf.clear()
            wf_zeilen.clear()
        f = wetter_hz()
        setze(live=None, warnung=None, aprs=None, livebild=None, frequenz=f / 1e6)
        verstaerkung_anwenden(f / 1e6)
        sat = modul_wetter.satelliten()[nr]

        def berichten(art, wert):
            if art == "ergebnis":
                erg.update(wert)
            elif art != "begonnen" and halt is stopp:
                melden(art, wert)
                if art == "einstellungen":         # das Digitalsignal rauscht nur im Lautsprecher
                    kern.auftraege.append(("audio_mute", "true"))
        if not speicher_pruefen():
            raise kern.Abbruch("Zu wenig Speicherplatz für die Aufnahme. Bitte alte Aufnahmen löschen.")
        zweite = next(x for x in modul_wetter.FREQUENZEN.values() if x != f)
        if shutil.disk_usage(kern.AUFNAHMEN).free / 1e6 < 1000 + 2 * MB_JE_UEBERFLUG:
            zweite = None                          # der Platz reicht nur für eine Frequenz
        asyncio.run(kern.aufnehmen(ab, lambda t: kern.position(sat, t, f), "Wetter-" + name, berichten, halt, None, f, zweite=zweite))
        if erg.get("ton"):                         # Ton eines Digitalsignals ist nur Rauschen
            erg["ton"].unlink(missing_ok=True)
        iq = erg.get("iq")
        for p, hz in ((iq, f), (erg.get("iq2"), zweite)):
            if not p:
                continue
            iqs.append(p)
            p.with_suffix(".json").write_text(json.dumps({
                "satellit": name, "mhz": hz / 1e6, "verlust": erg.get("verlust"), "locator": kern.feld(), "beginn_utc_ms": ms(erg["beginn"]),
                "max_hoehe": round(float(hoch[1])),
                "signal_max": max((s for _, s, _ in verlauf if s is not None), default=None)}), encoding="utf-8")
        if not iq:
            wetter_setzen(text="Es kam kein Rohsignal von SDRconnect.")
    except Exception as e:
        traceback.print_exc()
        wetter_setzen(text=f"Fehler: {e}")
    finally:
        kern.wach_halten(False)
        kern.auftraege.append(("audio_mute", kern.wunsch.get("audio_mute", "false")))
        gestoppt = halt is not stopp or halt.is_set()      # vor «bereit» fragen, danach nimmt sich die ISS-Aufnahme den Empfänger
        wetter_setzen(laeuft=None, dekodiert=bool(iq))
        if halt is stopp:
            setze(phase="bereit", frequenz=sstv_hz() / 1e6, live=None)
        weck.set()
    if wetter_vorher is not None and not gestoppt:
        try:
            starten("empfang", wetter_hz() / 1e6 if zuletzt.get("modul") == "wetter" else wetter_vorher)
        except kern.Abbruch as e:
            print("Nach dem Wettersatelliten:", e)
    if iqs:
        wetter_dekodieren(*iqs, neu=True, aufraeumen=zuletzt.get("wetter_aufraeumen", True))


def wetter_bildname(stamm_):
    """Aus «Wetter-METEOR-M2-4_2027-01-03_034412_137900» wird «2027-01-03_0344_Meteor-M2-4»."""
    m = re.fullmatch(r"Wetter-(.+)_(\d{4}-\d\d-\d\d)_(\d{4})\d\d(_\d+)?", stamm_)
    return f"{m[2]}_{m[3]}_{m[1].replace('METEOR', 'Meteor')}" if m else stamm_


def wetter_bilder(datei, exe, sichern=False):
    """Dekodiert Rohsignal oder Satellitendaten und legt die Bilder ab. Ergebnis wie modul_wetter.dekodieren().

    sichern: behält die Satellitendaten und prüft, dass daraus wieder dieselben Bilder entstehen («gesichert»)."""
    stamm_ = re.sub("_(IQ|Daten)$", "", datei.stem)
    try:
        info = json.loads(datei.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t2:
        e = modul_wetter.dekodieren(datei, t, exe)
        e["gesichert"] = False
        print("SatDump:", datei.name, e["rahmen"], "Datenrahmen,", len(e["bilder"]), "Bilder,", e["fehler"] or "ohne Fehler")
        quelle = datei.name
        if sichern and e["bilder"] and e["daten"]:
            MIT_BILD.mkdir(exist_ok=True)
            daten = MIT_BILD / f"{stamm_}_Daten.cadu"
            shutil.copyfile(e["daten"], daten)
            daten.with_suffix(".json").write_text(json.dumps(info), encoding="utf-8")
            neu = modul_wetter.dekodieren(daten, t2, exe)
            e["gesichert"] = [(p.name, p.read_bytes()) for p, _ in e["bilder"]] == [(p.name, p.read_bytes()) for p, _ in neu["bilder"]]
            print("Satellitendaten:", daten.name, "ergeben dieselben Bilder" if e["gesichert"] else "ergeben andere Bilder, das Rohsignal bleibt")
            if e["gesichert"]:
                quelle = daten.name
        if e["bilder"]:
            WETTER.mkdir(exist_ok=True)
        name = wetter_bildname(stamm_)
        try:                                       # brachten beide Frequenzen ein Bild, steht die zweite im Namen
            if json.loads((WETTER / f"{name}_1.json").read_text(encoding="utf-8")).get("mhz") != info.get("mhz"):
                name += f"_{info['mhz'] * 1000:.0f}"
        except (OSError, ValueError, KeyError):
            pass
        for i, (p, art) in enumerate(e["bilder"], 1):
            ziel = WETTER / f"{name}_{i}.png"
            shutil.copyfile(p, ziel)
            ziel.with_suffix(".json").write_text(json.dumps({**info, "art": art, "titel": p.stem, "rahmen": e["rahmen"], "quelle": quelle}),
                                                 encoding="utf-8")
    return e


def wetter_ablegen(datei, ordner):
    """Verschiebt ein Rohsignal samt Begleitdatei in den Ordner für Aufnahmen mit oder ohne Bild."""
    ordner.mkdir(exist_ok=True)
    for p in (datei, datei.with_suffix(".json")):
        if p.is_file() and p.parent != ordner:
            p.replace(ordner / p.name)


def wetter_erfolglos():
    """Die Rohsignale ohne Bild. Die kleinen Messwert-Dateien zählen nicht."""
    return sorted(OHNE_BILD.glob("Wetter-*.wav"))


def wetter_leeren():
    """Legt alle Rohsignale ohne Bild in den Papierkorb. Eine laufende Aufnahme liegt in einem anderen Ordner."""
    if Z["wetter"]["laeuft"] or Z["wetter"]["dekodiert"] or Z["dekodiert"] or Z["phase"] == "aufnahme":
        raise kern.Abbruch("Gerade wird aufgenommen oder dekodiert. Bitte danach löschen.")
    dateien = [p for d in wetter_erfolglos() for p in (d, d.with_suffix(".json")) if p.is_file()]
    if dateien:
        papierkorb(dateien)


def wetter_messen(datei, ordner):
    """Hält fest, wie stark das Signal war. Das bleibt, auch wenn das Rohsignal danach in den Papierkorb kommt."""
    try:
        werte = modul_wetter.messen(datei)
        info = json.loads(datei.with_suffix(".json").read_text(encoding="utf-8"))
        print(f"Signal über dem Rauschen: {datei.name}, höchstens {max(werte, default=0):.1f} dB")
        ordner.mkdir(exist_ok=True)
        (ordner / f"{datei.stem.removesuffix('_IQ')}_Messwerte.json").write_text(json.dumps({**info, "schritt_s": 10, "db": werte}), encoding="utf-8")
    except Exception as e:
        print("Messwerte:", repr(e))


def wetter_dekodieren(*dateien, neu=False, aufraeumen=False):
    """Rohsignal mit SatDump in Bilder wandeln und diese mit ihren Angaben ablegen.

    neu: gleich nach der Aufnahme, dann wird gemessen und in die Ordner «mit Bild» und «ohne Bild» abgelegt.
    aufraeumen: in den Einstellungen abschaltbar. Das Rohsignal kommt in den Papierkorb, wenn kein Bild darin ist oder wenn die
    Satellitendaten nachweislich dieselben Bilder ergeben. Lief SatDump nicht sauber durch, bleibt es."""
    wetter_setzen(dekodiert=True, text="SatDump dekodiert das Bild ...")
    text = ""
    try:
        exe = satdump()
        if not exe:
            text = "SatDump fehlt. Das Rohsignal ist gespeichert und lässt sich später dekodieren."
            for d in dateien if neu else ():
                wetter_ablegen(d, OHNE_BILD)
            return
        ergebnisse = [(d, wetter_bilder(d, exe, aufraeumen)) for d in dateien]
        n = sum(len(e["bilder"]) for _, e in ergebnisse)
        text = f"Fertig: {n} Bilder" if n else max(ergebnisse, key=lambda x: x[1]["rahmen"])[1]["fehler"] or "Kein Bild, das Signal war zu schwach"
        weg = [d for d, e in ergebnisse if (e["gesichert"] if e["bilder"] else e["sauber"])] if aufraeumen else []
        for d, e in ergebnisse:
            ordner = MIT_BILD if e["bilder"] else OHNE_BILD
            if neu:
                wetter_messen(d, ordner)
            if d not in weg and (neu or d.parent in (MIT_BILD, OHNE_BILD)):
                wetter_ablegen(d, ordner)
        if weg:
            print("In den Papierkorb:", *(d.name for d in weg))
            papierkorb([p for d in weg for p in (d, d.with_suffix(".json")) if p.is_file()])
    except Exception as e:
        traceback.print_exc()
        text = f"Dekodieren fehlgeschlagen: {e}"
    finally:
        wetter_setzen(dekodiert=False, text=text, nr=Z["wetter"]["nr"] + 1)


def wetter_liste():
    aus = []
    for p in sorted(WETTER.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[:60]:
        try:
            info = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        aus.append({**info, "datei": p.name, "aufnahme": p.stem.rsplit("_", 1)[0]})
    aus.sort(key=lambda b: (b.get("beginn_utc_ms") or 0, b["aufnahme"], -int(re.sub(r"\D", "", b["datei"].rsplit("_", 1)[1]) or 0)), reverse=True)
    return aus


def wetter_lagen():
    """Höhe, Geschwindigkeit und Entfernung beider Satelliten, höchstens einmal pro Sekunde gerechnet."""
    global wetter_lage, wetter_lage_zeit
    if time.monotonic() - wetter_lage_zeit > 1:
        wetter_lage_zeit = time.monotonic()
        try:
            t = kern.jetzt()
            wetter_lage = {nr: dict(zip(("hoehe", "kmh", "fern"), map(round, kern.lage(sat, t)))) for nr, sat in wetter_sats.items()}
        except Exception as e:
            if wetter_lage:
                print("Lage der Wettersatelliten:", repr(e))
            wetter_lage = {}
    return wetter_lage


def wetter_stand(w):
    alle = bool(zuletzt.get("wetter_alle"))
    iss = iss_geplant() if alle else []
    reihe = {wetter_marke(f) for f in wetter_reihe()} if alle else ()
    with sperre:
        liste = [{"nr": f[0], "name": f[1], "auf": ms(f[2]), "hoch": ms(f[3][0]), "max": round(float(f[3][1])),
                  "richtung": kern.richtung(f[3][2]), "ab": ms(f[4]), "frei": (wetter_sicht.get(ms(f[2])) or [None])[0],
                  "iss": modul_wetter.stoert(f[2], f[4], iss), "an": wetter_marke(f) in reihe}
                 for f in wetter_fluege if f[4] > kern.jetzt()]
    return {**w, "fluege": liste, "lage": wetter_lagen(), "alle": alle, "erfolglos": [len(w_ohne := wetter_erfolglos()), round(sum(p.stat().st_size for p in w_ohne if p.exists()) / 1e6)], "aufraeumen": zuletzt.get("wetter_aufraeumen", True), "satdump": bool(satdump()), "mhz": wetter_hz() / 1e6}


# ------------------------------------------------------------------ Aufnahme
rettung = threading.Lock()


abriss = 0.0                                       # seit wann die Verbindung fehlt
beendet_wegen = None                               # für diesen Abriss wurde SDRconnect schon beendet


def sdr_haengt(grund="SDRconnect antwortet nicht mehr, beende es"):
    """Beendet SDRconnect, auch wenn es hängt oder auf eine Datei wartet: erst normal, nach 5 Sekunden hart."""
    global letzter_start
    for hart in ([], ["/F"]):
        for p in sdr_prozesse() or []:
            print(grund, *hart)
            subprocess.run(["taskkill", *hart, "/PID", str(p)], capture_output=True, creationflags=STILL, timeout=15)
        ende = time.monotonic() + 5
        while sdr_prozesse() and time.monotonic() < ende:
            time.sleep(0.5)
    letzter_start = 0.0


def sdr_retten():
    """Startet SDRconnect neu, wenn es während des Empfangs abgestürzt ist oder beim Schliessen hängt.
    Nimmt es nach kurzer Zeit wieder Verbindungen an, passiert nichts."""
    global letzter_start, beendet_wegen
    with rettung:
        if kern.stecker.weg:                       # ein Neustart hilft nicht, das macht der stecker_waechter nach dem Einstecken
            return
        try:
            pids, gestartet = sdr_prozesse(), time.monotonic() - letzter_start
            if pids == [] and gestartet > 10:
                letzter_start = 0.0                # gleich nach dem Start wieder abgestürzt: nicht 30 s warten
            elif WIN and pids and gestartet > 40 and abriss and time.monotonic() - abriss > 8 \
                    and (Z["phase"] != "empfang" or beendet_wegen != abriss):
                beendet_wegen = abriss             # beim Mithören nur einmal, etwa wenn der Empfänger ausgesteckt ist
                sdr_haengt()
            if not port_offen() and not stopp.is_set():
                sdr_starten()
        except Exception as e:
            print("SDRconnect neu starten:", repr(e))


def stecker_waechter():
    """Merkt, wenn der SDRplay aus- oder eingesteckt wird. SDRconnect findet ihn erst nach einem Neustart wieder."""
    from stecker import usb_da
    while True:
        time.sleep(1)
        try:
            was = kern.stecker.schritt(usb_da())
            if was == "aus":
                print("SDRplay ausgesteckt")
                setze(warnung=kern.AUSGESTECKT)
            elif was == "ein":
                print("SDRplay eingesteckt")
                with rettung:
                    if sdr_laeuft():
                        sdr_haengt("SDRconnect sucht den SDRplay erst nach einem Neustart, beende es")
                        sdr_starten()
                kern.stecker.weg = False
                if Z["warnung"] == kern.AUSGESTECKT:
                    setze(warnung=None)
                weck.set()
        except Exception as e:
            print("USB:", repr(e))
            kern.stecker.weg = kern.stecker.weg and not kern.stecker.da


def melden(art, wert):
    global abriss
    if art == "status":
        setze(status=wert)
    elif art == "einstellungen":
        setze(warnung=("Nicht übernommen: " + ", ".join(wert)) if wert else speicher_text if Z["phase"] == "aufnahme" else None)
        if Z["phase"] != "empfang":                # beim Mithören zählen erst wieder Daten
            setze(getrennt=False)
            abriss = 0.0
    elif art == "getrennt":
        abriss = abriss or time.monotonic()
        setze(getrennt=True, live=None, warnung=kern.AUSGESTECKT if kern.stecker.weg else "Keine Verbindung zu SDRconnect. Das Programm startet es wenn nötig neu "
                                                "und " + ("empfängt" if Z["phase"] == "empfang" else "nimmt") + " dann weiter" + ("." if Z["phase"] == "empfang" else " auf."))
        if not rettung.locked():
            threading.Thread(target=sdr_retten, daemon=True).start()
    elif art == "empfaenger":
        def zahl(n):
            try:
                return int(float(wert.get(n)))
            except (TypeError, ValueError):
                return None
        e = {"antenne": wert.get("active_antenna"),
                          "antennen": [a.strip() for a in (wert.get("valid_antennas") or "").split(",") if a.strip()],
                          "geraet": wert.get("active_device") or Z["empfaenger"].get("geraet"),
                          "lna": zahl("lna_state"), "min": zahl("lna_state_min"), "max": zahl("lna_state_max"),
                          "stumm": str(wert.get("audio_mute")).lower() == "true", "laut": sdr_zu_laut(zahl("audio_volume_percent"))}
        with sperre:
            if e["laut"] is None:                  # Antwort fehlt: bisherigen Stand behalten
                e.update({f: Z["empfaenger"].get(f) for f in ("laut", "stumm")})
            e.update({f: w for f, (w, bis) in frisch.items() if time.monotonic() < bis})
            Z["empfaenger"] = e
    elif art == "live":
        if Z["getrennt"] and Z["phase"] == "empfang":
            abriss = 0.0
            setze(getrennt=False, warnung=None)
        for k in ("signal", "snr"):
            try:
                wert[k] = round(float(wert[k]), 1)
            except (TypeError, ValueError):
                wert[k] = None
        with sperre:
            verlauf.append((round(time.time(), 1), wert["signal"], wert["snr"]))
            Z["live"] = wert
    elif art == "ergebnis":
        setze(ergebnis={**wert, "ton": wert["ton"] and wert["ton"].name, "iq": wert["iq"] and wert["iq"].name,
                        "beginn": wert["beginn"] and ms(wert["beginn"])})


testdauer = 40                                     # Sekunden, für Prüfungen über /api/test verlängerbar


def wartetext():
    return "Wartet auf diesen Überflug. " + ("Danach folgt von selbst der nächste." if zuletzt.get("alle")
                                             else "Danach schaltet sich die Aufnahme wieder aus.")


def aufnahme_faden(art, flug):
    global abriss, letzter_flug
    abriss, roh = 0.0, True
    kern.wach_halten(True)
    live = None
    try:
        with sperre:
            verlauf.clear()
        setze(ergebnis=None, live=None, livebild=None, warnung=None, aprs=None, getrennt=False)
        frequenz, aprs = sstv_hz(), False
        if art == "aufnahme":
            auf, hoch, ab = flug
            aprs = modus(ms(hoch[0])) == "aprs"
            if aprs:
                frequenz = kern.APRS_HZ
            sat = kern.satellit()
            setze(phase="wartet", status=wartetext(), ueberflug=ms(auf),
                  frequenz=frequenz / 1e6)
            zuletzt_merken(aufnahme=ms(auf))
            threading.Thread(target=countdown, args=(auf,), daemon=True).start()
            beginn = auf - dt.timedelta(seconds=kern.VORLAUF_S)
            gestartet = False
            while (rest := (beginn - kern.jetzt()).total_seconds()) > 0:
                if rest < 180 and Z["sdr"] == "aus" and not gestartet:
                    gestartet = True
                    try:
                        sdr_starten()
                    except Exception as e:
                        setze(warnung=str(e))
                if stopp.wait(min(rest, 1)):
                    return
            letzter_flug = ms(auf)
            roh = speicher_pruefen()
            if not aprs:
                frequenz = sstv_hz()               # vielleicht während des Wartens geändert
            ende, name = ab + dt.timedelta(seconds=kern.NACHLAUF_S), "ISS-APRS" if aprs else "ISS"

            def bahn(t):
                return kern.position(sat, t, frequenz)
        else:
            start, dauer = kern.jetzt(), testdauer
            ende, name = start + dt.timedelta(seconds=dauer), "Test"

            def bahn(t):
                x = min(1, max(0, (t - start).total_seconds() / dauer))
                return 87 * math.sin(math.pi * x), 243.0 if x < .5 else 65.0, \
                    frequenz + 10_000 * math.cos(math.pi * x)
        verstaerkung_anwenden(frequenz / 1e6)
        setze(phase=art, status="Verbinde mit SDRconnect ...", frequenz=frequenz / 1e6)
        info = {"art": name, "locator": kern.feld(), "mhz": frequenz / 1e6}
        if flug:
            info |= {"aufgang": ms(flug[0]), "untergang": ms(flug[2]), "max_hoehe": round(float(flug[1][1]))}

        def berichten(was, wert):
            if was != "begonnen":
                melden(was, wert)
            elif name == "ISS":
                begleitdatei(wert, info)
        live = AprsFaden("APRS-ISS") if aprs else LiveFaden(48000, name)
        asyncio.run(kern.aufnehmen(ende, bahn, name, berichten, stopp, None if aprs else live.ton, frequenz,
                                   live.iq if aprs else None, roh))
        live.aus = True
        if Z["getrennt"]:
            setze(getrennt=False, warnung="SDRconnect war am Ende der Aufnahme nicht verbunden.")
        erg = Z["ergebnis"]
        if erg and erg["pegel"] > 99:
            setze(warnung="Der Ton war übersteuert. Die Bilder kommen aus dem Rohsignal.")
        if aprs:
            time.sleep(1.5)
            setze(status=f"Überflug vorbei, {live.nr} APRS-Pakete empfangen")
            return
        if erg and (erg["ton"] or erg["iq"]):
            info |= {"beginn_utc_ms": erg["beginn"],
                     "signal_max": max((s for _, s, _ in verlauf if s is not None), default=None)}
            setze(phase="dekodieren", status="Aufnahme beendet, dekodiere die Bilder ...")
            neu = []
            if erg["ton"]:
                (kern.AUFNAHMEN / (Path(erg["ton"]).stem + ".json")).write_text(json.dumps(info), encoding="utf-8")
                neu = dekodieren(kern.AUFNAHMEN / erg["ton"])
            if erg["iq"]:
                aus_rohsignal(kern.AUFNAHMEN / erg["iq"], bahn, info, neu)
        else:
            setze(warnung="Es kam kein Ton von SDRconnect. Bitte die Testaufnahme wiederholen.")
    except Exception as e:
        traceback.print_exc()
        setze(warnung=f"Fehler: {e}")
    finally:
        if live:
            live.aus = True
        kern.wach_halten(False)
        if art == "aufnahme":
            zuletzt_merken(aufnahme=None)
        setze(phase="bereit", ueberflug=None, wieder=False, frequenz=sstv_hz() / 1e6)
        if stopp.is_set():
            setze(status="Gestoppt")


def aus_rohsignal(iq, bahn, info, schon):
    """Zweiter, unabhängiger Weg: Rohsignal selbst demodulieren und dekodieren. Behalten werden
    nur Bilder, die sonst fehlen oder deutlich besser sind."""
    ziel = iq.with_name(iq.stem + "-Ton.wav")
    start = dt.datetime.fromtimestamp(info["beginn_utc_ms"] / 1000, dt.timezone.utc)
    try:
        setze(dekodiert={"datei": iq.name, "prozent": 0}, status="Gegenprobe mit dem Rohsignal ...")
        t0 = time.monotonic()
        kern.iq_zu_ton(iq, ziel, lambda s: float(bahn(start + dt.timedelta(seconds=s))[2]),
                       fortschritt=lambda p: setze(dekodiert={"datei": iq.name, "prozent": round(100 * p)}),
                       mitte=round(info["mhz"] * 1e6) - 50_000)
        print(f"Rohsignal demoduliert in {time.monotonic() - t0:.0f} s")
        ziel.with_suffix(".json").write_text(json.dumps({**info, "weg": "Rohsignal"}), encoding="utf-8")
    except Exception as e:
        traceback.print_exc()
        setze(dekodiert=None, warnung=f"Gegenprobe mit dem Rohsignal fehlgeschlagen: {e}")
        return
    behalten = 0
    for b in dekodieren(ziel):
        gleich = next((a for a in schon if abs(a["sekunde"] - b["sekunde"]) < 15), None)
        if gleich and b["guete"] < gleich["guete"] + 4:
            for endung in (".png", ".json"):
                (BILDER / b["datei"]).with_suffix(endung).unlink(missing_ok=True)
        else:
            behalten += 1
    n = len(schon) + behalten
    setze(status="Fertig: " + ("kein Bild gefunden" if not n else "1 Bild gefunden" if n == 1 else f"{n} Bilder gefunden"))


def antennentest_faden():
    try:
        setze(warnung=None, antennentest=None)
        p = asyncio.run(kern.antennen_pruefen(melden, stopp))
        hoechst = {a: [x if x is not None else -999 for x in w] for a, w in p.items()}
        mehr = {a: sorted(w[i] - max((v[i] for b, v in hoechst.items() if b != a), default=-999)
                          for i in range(len(w)))[-1] for a, w in hoechst.items()}
        beste = max(mehr, key=mehr.get, default=None)
        text = ("Keine Messung möglich." if beste is None else
                f"Die Antenne ist an {beste}. Dort ist das Signal bis zu {mehr[beste]:.0f} dB stärker."
                if mehr[beste] >= 10 and all(m < 10 for a, m in mehr.items() if a != beste) else
                "Kein klarer Unterschied zwischen den Eingängen. Bitte Kabel und Stecker prüfen.")
        setze(antennentest={"text": text, "beste": beste, "pegel": p}, status=text)
    except Exception as e:
        traceback.print_exc()
        setze(warnung=f"Antennentest: {e}", status="")
    finally:
        setze(phase="bereit")


KANAELE = ("sstv", "aprs-iss", "aprs-144", "wetter")          # ADS-B merkt sich seine Werte in modul_adsb
verstaerkung = {k: {"auto": True, "stufe": 0} for k in KANAELE}


def kanal_von(mhz):
    return "wetter" if 136.5 < mhz < 138.5 else "aprs-144" if abs(mhz - 144.8) < 0.006 else "aprs-iss" if abs(mhz - kern.APRS_HZ / 1e6) < 0.006 else "sstv"


def verstaerkung_laden(alt):
    """Bis 1.3.0 galt ein Wert für alles. Steht er nicht auf der höchsten Stufe, bleibt er als Handwert erhalten."""
    try:
        stufe = int(kern.wunsch.get("lna_state", 0))
    except ValueError:
        stufe = 0
    for k in KANAELE:
        try:
            w = alt["verstaerkung"][k]
            verstaerkung[k] = {"auto": bool(w["auto"]), "stufe": max(0, int(w["stufe"]))}
        except (KeyError, TypeError, ValueError):
            verstaerkung[k] = {"auto": stufe == 0, "stufe": stufe}


def verstaerkung_anwenden(mhz):
    """Vor dem Einrichten des Empfängers: Werte dieses Moduls nehmen."""
    k = kanal_von(mhz)
    w = verstaerkung[k]
    kern.verstaerkung_auto = w["auto"]
    kern.wunsch["lna_state"] = "0" if w["auto"] else str(w["stufe"])
    setze(kanal=k)


def verstaerkung_waehlen(k, auto, stufe):
    """Auto oder Schieber beim Empfang. Gilt sofort und bleibt für diesen Kanal gemerkt, auch für die Aufnahme."""
    if k not in KANAELE or k != Z["kanal"] or adsb_an() or Z["phase"] not in ("empfang", "aufnahme", "test"):
        raise kern.Abbruch("Bitte zuerst den Empfang starten.")
    e = Z["empfaenger"]
    w = {"auto": bool(auto), "stufe": verstaerkung[k]["stufe"] if stufe is None else max(e.get("min") or 0, min(e.get("max") or 0, int(stufe)))}
    verstaerkung[k] = w
    zuletzt_merken(verstaerkung=dict(verstaerkung))
    kern.verstaerkung_auto = w["auto"]
    wuenschen({"lna_state": "0" if w["auto"] else str(w["stufe"])})


def wuensche_sichern():
    try:
        WUENSCHE.write_text(json.dumps(kern.wunsch), encoding="utf-8")
    except OSError as e:
        print("Einstellungen:", e)


def weiter_hoeren(los, halt):
    """Hört zu, bis gestoppt wird. Reisst die Verbindung ab oder kommen keine Daten mehr, zeigt es das an und
    versucht es weiter. Klappt es von Anfang an nicht, kommt der Fehler zurück."""
    lief, gemeldet = False, None
    try:
        while True:
            try:
                return asyncio.run(los())
            except (kern.Abbruch, OSError, asyncio.TimeoutError, WebSocketException) as e:
                lief = lief or bool(Z["live"])
                if halt.is_set():
                    return
                if not lief:
                    raise
                if repr(e) != gemeldet:            # im Protokoll nur einmal
                    gemeldet = repr(e)
                    print("Empfang unterbrochen:", gemeldet)
                if kern.stecker.weg:               # nichts versuchen, bis er wieder steckt
                    setze(getrennt=True, live=None, warnung=kern.AUSGESTECKT, status="Empfang unterbrochen, der SDRplay ist ausgesteckt")
                    while kern.stecker.weg:
                        if halt.wait(0.5):
                            return
                    setze(warnung=None, status="SDRconnect startet neu")
                    continue
                melden("getrennt", None)
                if isinstance(e, kern.Abbruch) and not isinstance(e, kern.Getrennt):
                    setze(warnung=str(e))          # zum Beispiel: der Empfänger ist ausgesteckt
                setze(status="Empfang unterbrochen, das Programm versucht es weiter")
                if halt.wait(5 if isinstance(e, kern.Abbruch) and not isinstance(e, kern.Getrennt) else 2):
                    return
    finally:
        if Z["getrennt"] and halt is stopp:
            setze(getrennt=False, warnung=None)


def adsb_faden():
    """Modul ADS-B. Läuft wie ein Empfangstest, eine ISS-Aufnahme beendet es also von selbst."""
    faden, halt = None, stopp
    kern.wach_halten(True)
    try:
        with sperre:
            verlauf.clear()
            wf_zeilen.clear()                      # der Wasserfall zeigt jetzt eine andere Frequenz
        setze(live=None, warnung=None, aprs=None, livebild=None, frequenz=modul_adsb.FREQUENZ_HZ / 1e6)
        setze(adsb={"pro_s": 0, "gesehen": 0, "meldungen": 0, "rate": 0, "liste": []})
        faden = modul_adsb.AdsbFaden(lambda a: setze(adsb=a), wasserfall)
        flugzeuge_frueher[:] = [faden.frueher_liste]
        weiter_hoeren(lambda: modul_adsb.hoeren(nur_solange(halt), halt, faden, wuensche_sichern), halt)
        if halt is stopp:
            setze(status="ADS-B beendet")
    except Exception as e:
        traceback.print_exc()
        setze(warnung=f"ADS-B: {e}", status="")
    finally:
        if faden:
            faden.schluss()
        with sperre:
            wf_zeilen.clear()
        kern.wach_halten(False)
        for f in ("antenne", "lna"):               # wieder die Werte für die ISS anzeigen
            frisch.pop(f, None)
        if halt is stopp:
            setze(phase="bereit", adsb=None, frequenz=sstv_hz() / 1e6)
        weck.set()


flugzeuge_frueher = []           # liefert die Flugzeuge, die nicht mehr zu hören sind


def nur_solange(halt):
    """Wurde ein klemmender Empfang abgehängt, ändert er an der Anzeige nichts mehr."""
    return lambda art, wert: melden(art, wert) if halt is stopp else None


def empfang_faden(mhz):
    aprs, halt = None, stopp
    kern.wach_halten(True)
    try:
        with sperre:
            verlauf.clear()
        kanal = next((n for n, f in (("APRS-144.800", 144.8), ("APRS-ISS", kern.APRS_HZ / 1e6)) if abs(mhz - f) < 0.006), None)
        aprs = AprsFaden(kanal) if kanal else None
        setze(live=None, warnung=None, frequenz=mhz, **({} if aprs else {"aprs": None}))
        verstaerkung_anwenden(mhz)
        weiter_hoeren(lambda: kern.mithoeren(mhz * 1e6, nur_solange(halt), halt, aprs and aprs.iq), halt)
        if halt is stopp:
            setze(status="Empfang beendet")
    except Exception as e:
        traceback.print_exc()
        setze(warnung=f"Empfang: {e}", status="")
    finally:
        if aprs:
            aprs.aus = True
        kern.wach_halten(False)
        if halt is stopp:
            setze(frequenz=sstv_hz() / 1e6)
            setze(phase="bereit")


def bergprofil():
    """Lädt fehlende Geländedaten und rechnet das Bergprofil. Eine Aufnahme hat Vorrang und bricht das Laden ab."""
    punkt = kern.PUNKT

    def fortschritt(p):
        if Z["phase"] in ("aufnahme", "test", "dekodieren"):
            raise kern.Abbruch("Abgebrochen, weil eine Aufnahme läuft. Bitte danach nochmals starten.")
        setze(gelaende={"laeuft": True, "prozent": round(p), "fehler": None})
    try:
        gelaende.laden(kern.GELAENDE, *punkt, fortschritt)
        boden, grad = gelaende.profil(kern.GELAENDE, *punkt)
        kern.horizont_setzen(boden, grad)
        kern.standort_sichern()
        fluege_rechnen()
        setze(gelaende=None)
    except Exception as e:
        print("Bergprofil:", repr(e))
        text = str(e) if isinstance(e, (kern.Abbruch, gelaende.Fehler)) else \
            "Die Geländedaten konnten nicht geladen werden. Ist Internet da? Schon Geladenes bleibt erhalten."
        setze(gelaende={"laeuft": False, "prozent": 0, "fehler": text})


zuletzt = {}


def zuletzt_merken(**k):
    zuletzt.update(k)
    try:
        ZULETZT.write_text(json.dumps(zuletzt), encoding="utf-8")
    except OSError as e:
        print("Zuletzt:", repr(e))


def aufnahme_fortsetzen():
    """War beim letzten Mal die automatische Aufnahme eingeschaltet, gilt sie wieder, solange der Überflug nicht vorbei ist."""
    if not zuletzt.get("aufnahme"):
        return
    try:
        flug = flug_finden(int(zuletzt["aufnahme"]))
        if flug[2] > kern.jetzt():
            starten("aufnahme", flug)
            setze(wieder=True)
            return
    except Exception as e:
        print("Aufnahme fortsetzen:", repr(e))
    if Z["phase"] == "bereit":
        zuletzt_merken(aufnahme=None)


def starten(art, flug=None):
    global stopp, danach, plan
    wartete = None
    if Z["wetter"]["laeuft"] and art != "aufnahme":              # nur die ISS hat Vorrang
        raise kern.Abbruch("Gerade wird ein Wettersatellit aufgenommen. Bitte zuerst die Aufnahme stoppen.")
    if Z["phase"] == "wartet" and art == "empfang":              # Empfang, während eine Aufnahme wartet
        wartete = flug_finden(Z["ueberflug"])
        if rest_bis(wartete) <= RESERVE_S:
            raise kern.Abbruch("Gleich beginnt die Aufnahme, danach geht der Empfang wieder.")
    if (plan or wartete) and art not in ("empfang", "aufnahme"):
        raise kern.Abbruch("Das geht erst, wenn keine Aufnahme eingeschaltet ist.")
    if Z["phase"] == "empfang" or wartete:         # Empfang macht einer Aufnahme Platz
        if art == "aufnahme":
            danach = wetter_vorher if Z["wetter"]["laeuft"] else "adsb" if adsb_an() else Z["frequenz"]
        stopp.set()
        ende = time.monotonic() + (20 if art == "aufnahme" else 10)
        while Z["phase"] != "bereit" and time.monotonic() < ende:
            time.sleep(0.1)
        if Z["phase"] == "empfang" and art == "aufnahme":        # er klemmt: abhängen, die Aufnahme hat Vorrang
            print("Der Empfang endet nicht, die Aufnahme beginnt trotzdem.")
            with sperre:
                stopp = threading.Event()
                Z.update(phase="bereit", adsb=None, getrennt=False)
    with sperre:
        if Z["update"].get("laeuft") == "start":
            raise kern.Abbruch("Die neue Version startet gerade. Bitte einen Moment warten.")
        if Z["phase"] != "bereit":
            raise kern.Abbruch("Es läuft schon etwas. Zuerst stoppen.")
        Z["phase"] = "wartet" if art == "aufnahme" else art
        if art == "aufnahme":
            Z["ueberflug"] = ms(flug[0])
        Z["von_selbst"] = False
        Z["status"] = ""
    stopp.clear()
    kern.wecken.zurueck()
    if art != "aufnahme":
        danach = None
    if wartete:
        planen(wartete)
    elif art == "aufnahme":
        plan = None
        setze(geplant=None)
    ziel, args = (vorfuehrung, ()) if art == "vorfuehrung" else (adsb_faden, ()) if flug == "adsb" \
        else (wetter_faden, (flug,)) if isinstance(flug, tuple) and art == "empfang" else (empfang_faden, (flug,)) if art == "empfang" \
        else (antennentest_faden, ()) if art == "antennentest" else (aufnahme_faden, (art, flug))
    threading.Thread(target=ziel, args=args, daemon=True).start()


def vorfuehrung():
    """Spielt das Testbild in dreifachem Tempo in den Live-Dekoder."""
    live = None
    try:
        setze(livebild=None, aprs=None, ergebnis=None, warnung=None, status="Vorführung: Testbild wird live dekodiert")
        x, fs = dek.wav_lesen(BEISPIEL)
        x = np.concatenate([np.zeros(fs), x, np.zeros(fs * 2)]).astype(np.int16)
        live = LiveFaden(fs, "Vorfuehrung")
        live.takt = 0.6
        for i in range(0, len(x), fs // 2):
            live.ton(x[i:i + fs // 2])
            if stopp.wait(0.5 / 3):
                return
        time.sleep(2)
        setze(status="Vorführung beendet")
    except Exception as e:
        traceback.print_exc()
        setze(warnung=f"Fehler: {e}")
    finally:
        if live:
            live.aus = True
        setze(phase="bereit")


# ------------------------------------------------------------------ Dekodieren und Bilder
def dekodieren(datei):
    setze(dekodiert={"datei": datei.name, "prozent": 0})
    neu = []
    try:
        neu = dek.dekodieren(datei, BILDER, lambda p: setze(dekodiert={"datei": datei.name, "prozent": round(100 * p)}))
        info = {}
        try:
            info = json.loads(datei.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        for b in neu:
            zeit = info["beginn_utc_ms"] + b["sekunde"] * 1000 if info.get("beginn_utc_ms") else None
            (BILDER / b["datei"]).with_suffix(".json").write_text(
                json.dumps({**info, **b, "zeit_ms": zeit, "quelle": datei.name}), encoding="utf-8")
        n = len(neu)
        if n:
            setze(fertig=Z["fertig"] + 1)
        setze(status=f"{datei.name}: " + ("kein Bild gefunden, gelesen wird nur Robot 36" if not n else "1 Bild gefunden" if n == 1
                                          else f"{n} Bilder gefunden"))
    except Exception as e:
        traceback.print_exc()
        setze(warnung="Das ist keine lesbare WAV-Datei." if isinstance(e, (wave.Error, EOFError))
              else f"Dekodieren fehlgeschlagen: {e}")
    finally:
        setze(dekodiert=None)
    return neu


def eingereicht():
    try:
        return dict(json.loads(EINGEREICHT.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


formular_sperre = threading.Lock()
FORMULAR_NAMEN = {"name": "Name", "callsign": "Rufzeichen", "email": "E-Mail", "continent": "Region", "location": "Locator",
                  "comments": "Kommentar", "file": "Bilddatei", "theyear": "Datum und Zeit", "themonth": "Datum und Zeit",
                  "theday": "Datum und Zeit", "thehour": "Datum und Zeit", "theminute": "Datum und Zeit"}


def formular_ausfuellen(datei, kommentar):
    """Füllt das ARISS-Formular in einem eigenen Browserfenster aus. Abschicken muss es der Mensch."""
    bild = sicher(BILDER, datei)
    exe = browser()
    if exe is None:
        raise kern.Abbruch("Dafür braucht es Brave, Edge oder Chrome.")
    try:
        info = json.loads(bild.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    ms_ = info.get("zeit_ms")
    zeit = dt.datetime.fromtimestamp(ms_ / 1000, dt.timezone.utc) if ms_ else None
    w = ariss_formular.werte(angaben(), zeit, str(info.get("locator") or kern.feld())[:6], kommentar[:1000])
    if not formular_sperre.acquire(blocking=False):
        raise kern.Abbruch("Das Formular wird gerade ausgefüllt.")
    try:
        fehlt, kampagne = ariss_formular.ausfuellen(exe, kern.DATEN / "ariss_browser", w, bild)
    except ariss_formular.Fehler as e:
        raise kern.Abbruch(str(e))
    except Exception as e:
        print("ARISS-Formular:", repr(e))
        raise kern.Abbruch("Das Formular liess sich nicht ausfüllen. Bitte kopiere die Angaben von Hand.")
    finally:
        formular_sperre.release()
    fehlt += [f for f in ("name", "callsign", "email") if not w[f]]
    return {"fehlt": list(dict.fromkeys(FORMULAR_NAMEN[f] for f in fehlt)), "kampagne": kampagne,
            "alt": not zeit or time.time() - ms_ / 1000 > 10 * 86400}


def eingereicht_setzen(datei, ja):
    with sperre:
        e = eingereicht()
        e.pop(datei, None)
        if ja:
            e[datei] = round(time.time() * 1000)
        EINGEREICHT.write_text(json.dumps(e), encoding="utf-8")


def bilder_liste():
    aus, ein = [], eingereicht()
    for p in sorted(BILDER.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[:60]:
        try:
            info = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        aus.append({**info, "datei": p.name, "stand": int(p.stat().st_mtime), "eingereicht_ms": ein.get(p.name)})
    return aus


def videos_liste():
    """Videos der Überflüge, die neuesten zuerst. Ein Video, das gerade entsteht, ist noch nicht abspielbar."""
    aus, film = [], (Z["film"] or {}).get("name") or ""
    for p in FILME.glob("*"):
        if p.suffix.lower() not in VIDEO_ART:
            continue
        try:
            s = p.stat()
        except OSError:                            # gerade umbenannt oder verschoben
            continue
        zeit, m = None, re.fullmatch(r"ISS_Film_(\d{4}-\d\d-\d\d_\d{6})", p.stem)
        try:                                       # der Name nennt den Beginn in Ortszeit
            zeit = round(time.mktime(time.strptime(m[1], "%Y-%m-%d_%H%M%S")) * 1000) if m else None
        except (ValueError, OverflowError):
            pass
        aus.append({"datei": p.name, "zeit_ms": zeit, "mb": round(s.st_size / 1e6, 1), "stand": int(s.st_mtime),
                    "laeuft": p.name == film or Z["phase"] in ("aufnahme", "test") and time.time() - s.st_mtime < 30})
    return sorted(aus, key=lambda v: v["zeit_ms"] or v["stand"] * 1000, reverse=True)[:60]


def stamm(name):
    """Name der Aufnahme ohne Endung, gleich für Ton, Rohsignal und den Ton aus dem Rohsignal."""
    return re.sub(r"_(Ton|IQ-Ton|IQ)$", "", Path(name).stem)


def bilder_je_aufnahme():
    """Dekodierte Bilder nach Aufnahme. Jedes Bild nennt in seiner Begleitdatei die Tondatei, aus der es stammt."""
    aus, ein = {}, eingereicht()
    for p in sorted(BILDER.glob("*.png")):
        try:
            q = str(json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))["quelle"])
            eintrag = {"datei": p.name, "mb": round(p.stat().st_size / 1e6, 1), "stand": int(p.stat().st_mtime),
                       "eingereicht": p.name in ein}
        except (OSError, ValueError, KeyError, TypeError):
            continue                               # von Hand gespeichert oder ohne Angaben
        aus.setdefault(stamm(q), []).append(eintrag)
    return aus


def aufnahmen_liste():
    kern.AUFNAHMEN.mkdir(exist_ok=True)
    bilder = bilder_je_aufnahme()
    d = [p for p in kern.AUFNAHMEN.glob("*.wav") if not p.stem.endswith("_IQ") or not p.stem.endswith("_letzte_IQ")
         and not any(p.with_name(p.name[:-6] + e).exists() for e in ("Ton.wav", "IQ-Ton.wav"))] + [p for o in (MIT_BILD, OHNE_BILD) for p in (*o.glob("Wetter-*.wav"), *o.glob("Wetter-*.cadu"))]
    return [{"datei": p.name, "mb": round(p.stat().st_size / 1e6, 1),
             "roh": p.stem.endswith("_IQ"), "teile": [{"datei": t.name, "mb": round(t.stat().st_size / 1e6, 1)} for t in teile(p)],
             "bilder": bilder.get(stamm(p.name), [])}
            for p in sorted(d, key=lambda p: p.stat().st_mtime, reverse=True)[:40]]


def teile(p):
    """Alle Tondateien derselben Aufnahme: Ton, Rohsignal und der Ton aus dem Rohsignal. Die eigene zuerst."""
    m = re.fullmatch(r"(.+)_(Ton|IQ-Ton)", p.stem)
    alle = [p.with_name(f"{m[1]}_{e}.wav") for e in ("Ton", "IQ", "IQ-Ton")] if m else []
    return [p] + [t for t in alle if t != p and t.is_file()]


def papierkorb(dateien):
    """Legt Dateien in den Windows-Papierkorb. Ausserhalb von Windows kommen sie in den Ordner _OLD."""
    if not WIN:
        alt = ORDNER / "_OLD"
        alt.mkdir(exist_ok=True)
        for p in dateien:
            p.replace(alt / p.name)
        return
    import ctypes
    from ctypes import wintypes

    class Auftrag(ctypes.Structure):                 # SHFILEOPSTRUCTW
        if ctypes.sizeof(ctypes.c_void_p) == 4:
            _pack_ = 1
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", ctypes.c_void_p),
                    ("pTo", ctypes.c_void_p), ("fFlags", wintypes.WORD), ("abgebrochen", wintypes.BOOL),
                    ("zuordnung", ctypes.c_void_p), ("titel", ctypes.c_void_p)]
    namen = ctypes.create_unicode_buffer("\0".join(str(p.resolve()) for p in dateien) + "\0")
    # 3 = löschen. 0x40 Papierkorb, 0x10 und 0x04 ohne Rückfrage und Fortschritt, 0x4000 Windows warnt,
    # falls eine Datei nicht in den Papierkorb passt und sonst endgültig weg wäre
    a = Auftrag(None, 3, ctypes.addressof(namen), None, 0x4054, False, None, None)
    fehler = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(a))
    if fehler or a.abgebrochen:
        print("Papierkorb:", fehler, bool(a.abgebrochen))


def aufnahme_finden(name):
    """Die Datei aus einem der drei Ordner mit Aufnahmen."""
    ordner = next((o for o in (MIT_BILD, OHNE_BILD) if name and re.fullmatch(r"[\w .()\-]+", name) and (o / name).is_file()), kern.AUFNAHMEN)
    return sicher(ordner, name)


def aufnahmen_loeschen(namen, bilder=()):
    ton, bild = [aufnahme_finden(str(n)) for n in namen], [sicher(BILDER, str(n)) for n in bilder]
    pfade = ton + bild
    if not pfade or any(p.suffix.lower() not in (".wav", ".cadu") for p in ton) or any(p.suffix.lower() != ".png" for p in bild):
        raise kern.Abbruch("Datei nicht gefunden.")
    with sperre:
        if Z["phase"] in ("aufnahme", "test", "dekodieren") or Z["dekodiert"]:
            raise kern.Abbruch("Gerade wird aufgenommen oder dekodiert. Bitte danach löschen.")
        if (auf := Z["ueberflug"] or Z["geplant"]) and auf - ms(kern.jetzt()) < 300_000:
            raise kern.Abbruch("Gleich beginnt eine Aufnahme. Bitte danach löschen.")
        if Z["wetter"]["laeuft"] or Z["wetter"]["dekodiert"]:
            raise kern.Abbruch("Gerade wird aufgenommen oder dekodiert. Bitte danach löschen.")
    # ohne Sperre: Windows kann hier länger brauchen oder nachfragen
    papierkorb(pfade + [j for j in (p.with_suffix(".json") for p in pfade) if j.is_file()])
    if any(p.exists() for p in pfade):
        raise kern.Abbruch("Nicht alles konnte gelöscht werden. Ist eine Datei noch in einem anderen Programm offen?")


def sicher(ordner, name):
    if not re.fullmatch(r"[\w .()\-]+", name) or ".." in name:
        raise kern.Abbruch("Ungültiger Dateiname.")
    p = ordner / name
    if not p.is_file():
        raise kern.Abbruch("Datei nicht gefunden.")
    return p


def angaben():
    for datei in (ANGABEN, ANGABEN_ALT):
        try:
            return dict(json.loads(datei.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            pass
    return {"name": "", "rufzeichen": "", "email": "", "antenne": ""}


def ordner_oeffnen(p):
    p.mkdir(exist_ok=True)
    if WIN:
        os.startfile(p)


def desktop_symbol():
    if not WIN:
        raise kern.Abbruch("Nur unter Windows möglich.")
    q = lambda t: "'" + str(t).replace("'", "''") + "'"
    pyw = Path(sys.executable).with_name("pythonw.exe")
    starter = chr(34) + str(ORDNER / "OrbitPostcard.pyw") + chr(34)
    bild = ORDNER / "OrbitPostcard.ico"
    if not bild.exists():
        bild = pyw
    skript = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
              "[IO.Path]::Combine([Environment]::GetFolderPath('Desktop'),'OrbitPostcard.lnk'));"
              f"$s.TargetPath={q(pyw)};$s.Arguments={q(starter)};"
              f"$s.WorkingDirectory={q(ORDNER)};$s.IconLocation={q(str(bild) + ',0')};$s.Save()")
    e = subprocess.run(["powershell", "-NoProfile", "-Command", skript], capture_output=True, text=True,
                       errors="replace", creationflags=STILL, timeout=30)
    if e.returncode or e.stderr.strip():
        raise kern.Abbruch("Symbol konnte nicht angelegt werden: " + e.stderr.strip()[:200])
    setze(status="Symbol «OrbitPostcard» liegt auf dem Desktop")


# ------------------------------------------------------------------ Startprüfung und Log
netz = startpruefung.Netz()
schreibbar = True
log_start = round(time.time() * 1000)               # ändert sich bei jedem Programmstart


def schreibprobe():
    """Lässt sich im Programmordner schreiben?"""
    global schreibbar
    probe = ORDNER / "schreibprobe.tmp"
    try:
        probe.write_bytes(b"x")
        probe.unlink()
        schreibbar = True
    except OSError as e:
        print("Schreibprobe:", repr(e))
        schreibbar = False


def pruefliste():
    """Sammelt, was das Programm schon weiss. Der Empfänger wird dafür nicht angesprochen."""
    try:
        frei = shutil.disk_usage(ORDNER).free / 1e6
    except OSError:
        frei = None
    with sperre:
        z = dict(Z)
    laeuft = z["phase"] in ("empfang", "aufnahme", "test")
    return startpruefung.pruefen({
        "version": VERSION, "update": z["update"], "frei": ungebunden(), "windows": WIN,
        "sdr": z["sdr"], "getrennt": laeuft and z["getrennt"],
        "empfaengt": laeuft and bool((z["live"] or {}).get("signal") is not None or (z["adsb"] or {}).get("rate")),
        "geraete": (kern.wecken.notiz or [None])[0], "ausgesteckt": kern.stecker.weg,
        "antenne": z["empfaenger"].get("antenne"), "antennen": z["empfaenger"].get("antennen") or [],
        "standort": kern.STANDORT_DATEI.exists(), "genau": kern.GENAU, "berge": bool(kern.HORIZONT),
        "bahn_tage": bahn_tage, "bahn_fehlt": z["bahndaten"].startswith("fehlen"),
        "schreibbar": schreibbar, "frei_gb": frei and frei / 1000,
        "ueberfluege": int(max(0, (frei or 0) - 1000) // MB_JE_UEBERFLUG),
        "netz_ok": netz.ok, "abweichung": netz.abweichung, "strom": strom(),
        "nimmt_auf": z["phase"] == "aufnahme", "naechste": z["geplant"] or z["ueberflug"] if z["phase"] in ("bereit", "empfang", "wartet") else None,
        "alle": bool(zuletzt.get("alle"))})


def neu_pruefen(mit_version=False):
    """Internet, Uhr und Programmordner, auf Klick auch die neueste Version. Nie während einer Aufnahme."""
    if Z["phase"] == "aufnahme":
        return
    schreibprobe()
    netz.pruefen()
    if mit_version and not Z["update"].get("laeuft"):
        update_pruefen()


def fehlerpaket():
    """Legt das Paket für eine Fehlermeldung an, ohne Angaben zu Person und Ort."""
    a = angaben()
    geheim = [a.get(k) for k in ("name", "rufzeichen", "email")] + str(a.get("name") or "").split()
    geheim += [igate.ruf, igate.ruf.split("-")[0], igate.passcode, kern.LOCATOR, *(str(w) for w in kern.PUNKT or ())]
    kopf = f"OrbitPostcard {VERSION}, Python {sys.version.split()[0]}, {platform.platform()}\nErstellt am {dt.datetime.now():%d.%m.%Y %H:%M:%S}\n\n"
    ziel = BERICHTE / f"Fehlerbericht_{dt.datetime.now():%Y-%m-%d_%H%M%S}.zip"
    return protokoll.paket(ziel, log, kopf + startpruefung.als_text(pruefliste()), geheim).name


# ------------------------------------------------------------------ Fenster
def stand():
    with sperre:
        z = dict(Z)
        z["verlauf"] = list(verlauf)[-360:]
        z["fluege"] = [{"auf": ms(a), "hoch": ms(h[0]), "max": round(float(h[1])), "ab": ms(b), "modus": modus(ms(h[0])),
                        "frei": (sichten.get(ms(a)) or [None])[0]} for a, h, b in fluege]
    z["sstv_mhz"] = sstv_hz() / 1e6
    z["sdr_inst"] = "laeuft" if sdr_suche.laeuft.is_set() else "da" if z["sdr"] == "fehlt" and sdr_suche.finden() else "winget" if sdr_suche.winget() else ""
    z["jetzt"], z["locator"] = round(time.time() * 1000), kern.LOCATOR
    z["home"], z["genau"], z["mindest"] = kern.PUNKT, kern.GENAU, kern.mindesthoehe()
    z["boden"] = kern.HORIZONT and round(kern.HORIZONT["boden"])
    z["gelaende_da"] = kern.GENAU and not gelaende.fehlende(kern.GELAENDE, *kern.PUNKT)
    z["frei_gb"] = round(shutil.disk_usage(ORDNER).free / 1e9, 1)
    z["version"] = VERSION
    z["pruefung"] = startpruefung.schlimmstes(pruefliste())
    z["verstaerkung"] = {**verstaerkung, "adsb": {"auto": modul_adsb.auto, "stufe": int(modul_adsb.wunsch["lna_state"])}}
    z["senden"], z["igate"] = adsblol.stand(), igate.stand()
    z["zuletzt"] = {k: zuletzt.get(k) for k in ("modul", "sicht", "tf", "aprs", "update_ms", "filter", "filterart", "alle")}
    z["zeitplan"] = {"sstv": "sstv" in im_zeitplan(), "wetter": "wetter" in im_zeitplan(), "iss": iss_wahl()}
    z["iss"], z["strom"] = iss_jetzt(), strom()
    z["wetter"] = wetter_stand(z["wetter"])
    if not sstv:
        sstv[:] = zeitraum_laden()
    z["sstv"] = list(sstv)
    r = kern.rauschsperre
    z["sperre"] = {"an": r.an, "schwelle": r.schwelle, "zu": r.zu}
    with sperre:
        z["wf"] = list(wf_zeilen)[-4:]
    return z


frisch = {}                  # eben gewählte Werte: Feld -> (Wert, gültig bis)
direkt_sperre = threading.Lock()


def adsb_an():
    return Z["phase"] == "empfang" and Z["adsb"] is not None


def wuenschen(neu):
    """Merkt sich Empfänger-Einstellungen dauerhaft und stellt sie sofort ein."""
    if adsb_an() and not any(k.startswith("audio_") for k in neu):
        modul_adsb.wuenschen(neu)                  # die Werte für die ISS bleiben, wie sie sind
    else:
        kern.wunsch.update(neu)
        wuensche_sichern()
    # sofort anzeigen, und verspätete Antworten von SDRconnect kurz ignorieren
    anzeige = {}
    for k, v in neu.items():
        feld, wert = {"audio_mute": ("stumm", v == "true"), "audio_volume_percent": ("laut", sdr_zu_laut(int(v) if v.isdigit() else None)),
                      "lna_state": ("lna", v), "active_antenna": ("antenne", v)}[k]
        anzeige[feld] = int(wert) if feld in ("laut", "lna") else wert
    with sperre:
        frisch.update({f: (w, time.monotonic() + 3) for f, w in anzeige.items()})
        Z["empfaenger"] = {**Z["empfaenger"], **anzeige}
    if adsb_an():
        return                                     # modul_adsb stellt selbst ein, der Ton folgt nach ADS-B
    if Z["phase"] in ("aufnahme", "test", "empfang"):
        kern.auftraege.extend(neu.items())          # die laufende Verbindung erledigt es
    else:
        threading.Thread(target=direkt_setzen, args=(neu,), daemon=True).start()


def direkt_setzen(neu):
    """Schickt Einstellungen ohne Umweg an SDRconnect, wenn gerade nichts läuft."""
    with direkt_sperre:
        try:
            with ws_verbinden(kern.ADRESSE, open_timeout=3, close_timeout=1, max_size=None) as ws:
                for k, v in neu.items():
                    ws.send(json.dumps({"event_type": "set_property", "property": k, "device": "primary", "value": v}))
                time.sleep(0.1)
        except Exception as e:
            print("Direkt setzen:", repr(e))
            kern.auftraege.extend(neu.items())      # später nachholen
            weck.set()


film_sperre = threading.Lock()


def filme_ordnen(nur=None):
    """Macht fertige Filme spulbar, auch solche, bei denen das Fenster vorher geschlossen wurde."""
    with film_sperre:
        fertig = set()
        try:
            fertig = set(json.loads(FILM_LISTE.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        for f in sorted(FILME.glob("ISS_Film_*.webm")):
            try:
                if f.name in fertig or (f.name != nur if nur else time.time() - f.stat().st_mtime < 60):
                    continue
                t0 = time.monotonic()
                if film_index.spulbar_machen(f):
                    print(f"Film spulbar gemacht: {f.name} in {time.monotonic() - t0:.0f} s")
                fertig.add(f.name)
                FILM_LISTE.write_text(json.dumps(sorted(fertig)), encoding="utf-8")
            except Exception as e:                 # zum Beispiel noch in einem Abspielprogramm offen
                print("Film:", f.name, repr(e))


UPDATE_URL = os.environ.get("ISS_UPDATE_URL") or "https://raw.githubusercontent.com/HB0TR/OrbitPostcard/main/VERSIONEN.txt"


def update_pruefen():
    """Liest die oberste Nummer aus VERSIONEN.txt auf GitHub. Lädt und installiert nichts."""
    def nummer(t):
        return tuple(int(n) for n in t.split("."))
    try:
        req = urllib.request.Request(UPDATE_URL, headers={"User-Agent": "OrbitPostcard"})
        with urllib.request.urlopen(req, timeout=8) as a:
            m = re.search(r"^(\d+\.\d+\.\d+)\s", a.read(20_000).decode("utf-8", "replace"), re.M)
        if m:
            setze(update={"geprueft": True, "neu": m[1] if nummer(m[1]) > nummer(VERSION) else None})
            zuletzt_merken(update_ms=round(time.time() * 1000))
    except Exception as e:                         # ohne Internet geht alles andere weiter
        print("Update-Prüfung:", repr(e))


update_weck = threading.Event()


def update_waechter():
    """Kurz nach dem Start und danach zweimal am Tag, nie während einer Aufnahme. Ohne Antwort später nochmals."""
    time.sleep(5)
    while True:
        if not Z["update_auto"]:                   # ausgeschaltet: erst wieder nach dem Einschalten fragen
            update_weck.wait()
        update_weck.clear()
        if not Z["update_auto"]:
            continue
        while Z["phase"] not in ("bereit", "wartet", "empfang") or Z["update"].get("laeuft"):
            time.sleep(5)
        setze(update={"geprueft": False, "neu": Z["update"]["neu"]})
        update_pruefen()
        update_weck.wait(12 * 3600 if Z["update"]["geprueft"] else 900)


def selbst_aktualisieren():
    """Lädt die neuere Fassung, setzt sie ein und startet sie. Sie löst dieses Programm selbst ab."""
    neu = Z["update"]["neu"]
    if not neu:
        raise kern.Abbruch("Du hast die neueste Version.")
    if (ORDNER / ".git").exists():
        raise kern.Abbruch("Dieser Ordner gehört zu git. Bitte dort aktualisieren.")
    with sperre:
        if Z["update"].get("laeuft"):
            return
        if not ungebunden() or Z["dekodiert"] or Z["film"]:
            raise kern.Abbruch("Das geht erst, wenn keine Aufnahme läuft oder eingeschaltet ist.")
        Z["update"] = {**Z["update"], "laeuft": "laden"}

    def lauf():
        ablage = kern.DATEN / "update"
        fehler = None
        try:
            namen = aktualisieren.laden(neu, ablage)
            if not ungebunden() or Z["dekodiert"] or Z["film"]:
                raise aktualisieren.Fehler("Inzwischen läuft eine Aufnahme. Bitte später nochmals aktualisieren.")
            setze(update={**Z["update"], "laeuft": "start"})
            zurueck = aktualisieren.einsetzen(ORDNER, ablage, namen, VERSION)
            try:
                p = subprocess.Popen([sys.executable, str(ORDNER / "OrbitPostcard.pyw"), "--protokoll"], cwd=ORDNER, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                ende = time.monotonic() + 60       # so lange hat sie Zeit, dieses Programm zu beenden
                while p.poll() is None and time.monotonic() < ende:
                    time.sleep(0.5)
                if p.poll() is None:
                    p.kill()
            except OSError as e:
                print("Update:", repr(e))
            zurueck()                              # wer hier noch läuft, wurde nicht abgelöst
            fehler = "Die neue Version ist nicht gestartet. Die bisherige bleibt."
        except aktualisieren.Fehler as e:
            fehler = str(e)
        except Exception as e:
            traceback.print_exc()
            fehler = "Das Update ist fehlgeschlagen. Die bisherige Version bleibt."
        setze(update={"geprueft": True, "neu": neu}, warnung=fehler)
    threading.Thread(target=lauf, daemon=True).start()


FILM_PROFIL = kern.DATEN / "film_browser"


def film_setzen(**neu):
    with sperre:
        if Z["film"]:
            Z["film"] = {**Z["film"], **neu}


def film_waechter():
    """Hält den unsichtbaren Browser nur offen, solange er gebraucht wird: kurz vor und während einer Aufnahme."""
    while True:
        time.sleep(0.5)
        try:
            phase, auf, f = Z["phase"], Z["ueberflug"], Z["film"]
            bald = phase in ("aufnahme", "test") or phase == "wartet" and auf and auf / 1000 - time.time() < kern.VORLAUF_S + 120
            if f and not f["ende"] and (not Z["filmen"] or not bald and not f["name"]):
                film_setzen(ende=True)
            elif not f and bald and Z["filmen"] and not Z["film_alt"]:
                mitfilmen(zuletzt.get("filmwahl") or {})
        except kern.Abbruch as e:
            setze(warnung=str(e))
        except Exception as e:
            print("Mitfilmen:", repr(e))


def mitfilmen(d):
    """Startet den unsichtbaren Browser, der die Seite «Aufnahme» filmt."""
    exe = browser()
    if exe is None:
        setze(film_alt=True)                       # das Fenster filmt sich selbst, mit Rückfrage
        raise kern.Abbruch("Dafür braucht es Brave, Edge oder Chrome.")
    with sperre:
        if Z["film"]:
            return
        Z["film"] = meiner = {"bereit": False, "ende": False, "name": "", "nr": str(time.time_ns())}
    frage = urlencode({k: str(d.get(k) or "")[:200] for k in ("sprache", "ls_an", "ls_url")})

    def lauf():
        fehler = False
        try:
            p = film_fenster.oeffnen(exe, FILM_PROFIL, f"http://127.0.0.1:{PORT}/?film=1&nr={meiner['nr']}&{frage}")
            start = time.monotonic()
            ende = None
            while True:
                time.sleep(0.3)
                f = Z["film"]
                if not f or f["nr"] != meiner["nr"] or f.get("zu"):
                    break
                if p.poll() is not None or f.get("fehler") or not f["bereit"] and time.monotonic() - start > 30:
                    fehler = not f["ende"]
                    break
                if f["ende"]:
                    ende = ende or time.monotonic()
                    if time.monotonic() - ende > 15:
                        break
        except Exception as e:
            print("Mitfilmen:", repr(e))
            fehler = True
        film_fenster.schliessen(FILM_PROFIL)
        if fehler:
            print("Mitfilmen: Der unsichtbare Browser ist ausgefallen.")
            setze(film=None, film_alt=True,
                  warnung="Das Mitfilmen ist ausgefallen. Mit dem Schalter unter «Einstellungen» geht es nochmals, dann mit Rückfrage des Browsers.")
        else:
            setze(film=None)
    threading.Thread(target=lauf, daemon=True).start()


def film_stand(d):
    """Meldungen der unsichtbaren Seite. Eine übrig gebliebene Seite von früher hat eine andere Nummer und zählt nicht."""
    if not Z["film"] or str(d.get("nr")) != Z["film"]["nr"]:
        return
    if d.get("da"):                                # vor der Aufnahme: muss vorne und allein sein
        try:
            film_fenster.allein_zeigen(FILM_PROFIL, Z["film"]["nr"])
        except Exception as e:
            print("Mitfilmen, Seiten:", repr(e))
    if "innen" in d:
        try:
            film_fenster.groesse_setzen(FILM_PROFIL, str(d.get("nr")), [int(x) for x in d["innen"]])
        except Exception as e:                     # dann bleibt die Grösse, wie sie ist
            print("Mitfilmen, Grösse:", repr(e))
    if d.get("name"):
        setze(filmname=str(d["name"])[:60])
    film_setzen(**{k: d[k] for k in ("bereit", "name", "zu", "fehler") if k in d})


def ungebunden():
    """Keine Aufnahme läuft oder ist eingeschaltet."""
    return Z["phase"] in ("bereit", "empfang") and not plan and not wetter_aktiv()


def befehl(name, d):
    global testdauer
    if name == "aufnahme":
        einschalten(flug_finden(int(d["auf"])))
    elif name in ("test", "vorfuehrung", "antennentest"):
        if name == "test" and Z["phase"] in ("bereit", "empfang"):
            testdauer = min(300, max(10, int(d.get("dauer") or 40)))
        starten(name)
    elif name == "empfang":
        mhz = mhz_lesen(d.get("mhz") or sstv_hz() / 1e6)
        if not mhz:
            raise kern.Abbruch("Bitte eine Frequenz zwischen 1 und 2000 MHz eingeben.")
        if Z["phase"] == "empfang" and abs(Z["frequenz"] - mhz) < 1e-4:
            return                                 # läuft schon, nichts neu starten
        try:
            starten("empfang", mhz)
        except kern.Abbruch:
            if not Z["wetter"]["laeuft"] and Z["phase"] not in ("wartet", "aufnahme"):      # eine Aufnahme begann im selben Moment: kein Grund zur Meldung
                raise
    elif name == "senden":
        adsblol.schalten(bool(d.get("an")), bool(d.get("ja")))
    elif name == "igate":
        igate.vergessen() if d.get("vergessen") else igate.einstellen(bool(d.get("an")), d.get("ruf"), d.get("passcode"))
    elif name == "zuletzt":
        erlaubt = {"modul": ("sstv", "aprs", "adsb", "wetter"), "sicht": ("nah", "alle"), "aprs": ("iss", "144"),
                   "filterart": ("", "wetter", "telemetrie", "direkt"), "wetter_mhz": tuple(modul_wetter.FREQUENZEN)}
        if "tf" in d:
            mhz = mhz_lesen(d["tf"] or kern.FREQUENZ_HZ / 1e6)
            if not mhz:
                raise kern.Abbruch("Bitte eine Frequenz zwischen 1 und 2000 MHz eingeben.")
            d["tf"] = f"{mhz:.6f}".rstrip("0") if round(mhz * 1e6) % 1000 else f"{mhz:.3f}"
        zuletzt_merken(**{k: str(v)[:60 if k == "filter" else 12] for k, v in d.items()
                          if v in erlaubt.get(k, ()) or k in ("tf", "filter")})
        if "tf" in d and Z["phase"] in ("bereit", "wartet"):
            setze(frequenz=sstv_hz() / 1e6)
    elif name == "verstaerkung" and d.get("kanal") != "adsb":
        verstaerkung_waehlen(d.get("kanal"), d.get("auto"), d.get("stufe"))
    elif name == "verstaerkung":                   # Schalter und Schieber beim Empfang von ADS-B
        if not adsb_an():
            raise kern.Abbruch("Bitte zuerst den Empfang starten.")
        if d.get("auto"):
            modul_adsb.automatik(True)
        else:
            e = Z["empfaenger"]
            wuenschen({"lna_state": str(max(e.get("min") or 0, min(e.get("max") or 0, int(d["stufe"]))))})
    elif name == "adsb":
        if not adsb_an():
            starten("empfang", "adsb")
    elif name == "antenne":
        if d["wert"] not in Z["empfaenger"].get("antennen", []):
            raise kern.Abbruch("Diesen Antenneneingang gibt es nicht.")
        wuenschen({"active_antenna": d["wert"]})
    elif name == "bildspeichern":
        if not live_png or not Z["livebild"]:
            raise kern.Abbruch("Es gibt noch kein Live-Bild zum Speichern.")
        stamm = f"Live_{dt.datetime.now():%Y-%m-%d_%H%M%S}"
        (BILDER / f"{stamm}.png").write_bytes(live_png)
        (BILDER / f"{stamm}.json").write_text(json.dumps(
            {"zeit_ms": round(time.time() * 1000), "locator": kern.feld(), "quelle": "Live-Bild"}), encoding="utf-8")
        setze(status=f"Live-Bild gespeichert: {stamm}.png")
    elif name == "ton":
        neu = {}
        if "stumm" in d:
            neu["audio_mute"] = "true" if d["stumm"] else "false"
        if "laut" in d:
            neu["audio_volume_percent"] = str(laut_zu_sdr(int(d["laut"])))
        wuenschen(neu)
    elif name == "sperre":
        r = kern.rauschsperre
        if "an" in d:
            r.an = bool(d["an"])
        SPERRE_DATEI.write_text(json.dumps({"an": r.an}), encoding="utf-8")
    elif name == "aktualisieren":
        selbst_aktualisieren()
    elif name == "mitfilmen":
        if d.get("an") and browser() is None:
            setze(film_alt=True)                   # das Fenster filmt sich selbst, mit Rückfrage
            raise kern.Abbruch("Dafür braucht es Brave, Edge oder Chrome.")
        setze(filmen=bool(d.get("an")))
        zuletzt_merken(filmen=Z["filmen"])
    elif name == "filmwahl":                       # Sprache und Livestream des Fensters, für den Film
        zuletzt_merken(filmwahl={k: str(d.get(k) or "")[:200] for k in ("sprache", "ls_an", "ls_url")})
    elif name == "filmstand":
        film_stand(d)
    elif name == "filmfertig":
        threading.Thread(target=filme_ordnen, args=(str(d["name"]),), daemon=True).start()
    elif name == "alle":
        wahl = d.get("wahl") if d.get("wahl") in ("sstv", "alle") else None
        zuletzt_merken(alle=wahl, **({"alle_wahl": wahl} if wahl else {}))
        setze(warnung=None)
        if wahl:
            heute = [f for f in fluege if f[0] < kern.jetzt() + dt.timedelta(hours=24)
                     and (wahl == "alle" or modus(ms(f[1][0])) == "sstv")]
            speicher_pruefen(len(heute))
            setze(warnung=speicher_text or (None if naechster_flug() else "In den nächsten 3 Tagen gibt es keinen passenden Überflug."))
        if plan and wahl == "sstv" and modus(ms(plan[1][0])) != "sstv":
            planen(None)
        if Z["phase"] == "wartet":
            if wahl == "sstv" and modus(Z["ueberflug"]) != "sstv":      # wartet auf einen Überflug, der nicht mehr gewünscht ist
                stopp.set()
            else:
                setze(status=wartetext())
        weck.set()
    elif name == "zeitplan":                       # Filterknöpfe SSTV und WetterSAT, dazu die Art der ISS-Überflüge
        an = auto_an() or bool(plan) or Z["phase"] == "wartet" or bool(wetter_plan)
        neu = {k: bool(d[k]) if k in d else k in im_zeitplan() for k in ("sstv", "wetter")}
        if any(neu.values()):                      # der letzte aktive Filter bleibt ein
            zuletzt_merken(zeitplan=",".join(k for k in neu if neu[k]))
        if d.get("iss") in ("sstv", "alle"):
            zuletzt_merken(alle_wahl=d["iss"])
        if an:
            zeitplan_anwenden()
    elif name == "auto":                           # der grosse Knopf: ISS und Wettersatelliten zusammen
        if d.get("an"):
            zeitplan_anwenden()
        else:
            wetter_alle(False)
            befehl("ausschalten", {})
    elif name == "ausschalten" and Z["phase"] != "wartet":       # die Aufnahme, der Empfang läuft weiter
        zuletzt_merken(alle=None)
        if plan:
            planen(None)
    elif name in ("stopp", "ausschalten"):
        if Z["phase"] == "wartet":
            zuletzt_merken(alle=None)
        setze(von_selbst=False)
        stopp.set()
    elif name == "standort":
        if not ungebunden():
            raise kern.Abbruch("Solange eine Aufnahme läuft oder eingeschaltet ist, bleibt der Standort, wie er ist.")
        if Z["gelaende"] and Z["gelaende"]["laeuft"]:
            raise kern.Abbruch("Das Bergprofil wird gerade berechnet. Bitte kurz warten.")
        if "breite" in d:
            kern.punkt_setzen(d["breite"], d["laenge"])
        elif str(d["locator"]).strip().upper() != kern.LOCATOR:      # sonst ginge der genaue Punkt verloren
            kern.standort_setzen(str(d["locator"]))
        kern.standort_sichern()
        setze(gelaende=None)
        if (Z["warnung"] or "").startswith(STANDORT_FEHLT[:20]):
            setze(warnung=None)
        modul_adsb.standort_neu()
        fluege_rechnen()
    elif name == "mindest":
        if not ungebunden():
            raise kern.Abbruch("Während einer Aufnahme bleibt die Mindesthöhe, wie sie ist.")
        kern.MINDEST[kern.feld()] = max(0, min(80, int(d["grad"])))
        kern.standort_sichern()
        fluege_rechnen()
    elif name == "bergprofil":
        with sperre:
            if not ungebunden():
                raise kern.Abbruch("Solange eine Aufnahme läuft oder eingeschaltet ist, geht das Bergprofil nicht.")
            if not kern.GENAU:
                raise kern.Abbruch("Für das Bergprofil braucht es den genauen Punkt. Bitte wähle ihn auf der Karte.")
            if Z["gelaende"] and Z["gelaende"]["laeuft"]:
                return
            Z["gelaende"] = {"laeuft": True, "prozent": 0, "fehler": None}
        threading.Thread(target=bergprofil, daemon=True).start()
    elif name == "zeitraum":
        von, bis = int(d["von"]), int(d["bis"])
        if not von < bis:
            raise kern.Abbruch("Das Ende muss nach dem Beginn liegen.")
        utc = [dt.datetime.fromtimestamp(x / 1000, dt.timezone.utc).isoformat() for x in (von, bis)]
        ZEITRAUM.write_text(json.dumps({"von": utc[0], "bis": utc[1]}), encoding="utf-8")
        sstv[:] = [von, bis]
    elif name == "wetter_leeren":
        wetter_leeren()
    elif name == "wetter_aufraeumen":
        zuletzt_merken(wetter_aufraeumen=bool(d.get("an")))
    elif name == "update_auto":
        setze(update_auto=bool(d.get("an")))
        zuletzt_merken(update_auto=Z["update_auto"])
        if Z["update_auto"]:
            update_weck.set()
    elif name == "bahndaten":
        kern.bahndaten_laden()
        fluege_rechnen()
    elif name == "sdrconnect":
        sdr_starten()
    elif name == "sdr_installieren":
        if Z["sdr"] != "fehlt" or sdr_suche.finden():
            raise kern.Abbruch("SDRconnect ist schon installiert.")
        setze(warnung=None)
        if not sdr_suche.installieren(sdr_installiert) and not sdr_suche.laeuft.is_set():
            raise kern.Abbruch("winget fehlt auf diesem Computer. Nimm bitte die Download-Seite.")
    elif name == "sdr_waehlen":
        if Z["phase"] not in ("bereit", "wartet"):
            raise kern.Abbruch("Das geht gerade nicht, es läuft noch etwas.")
        try:
            wahl = sdr_suche.auswaehlen()
        except OSError as e:
            print("Auswahlfenster:", e)
            raise kern.Abbruch("Das Auswahlfenster konnte nicht geöffnet werden.")
        if wahl:
            if not sdr_suche.merken(wahl):
                raise kern.Abbruch("Das ist nicht SDRconnect.exe.")
            weck.set()
    elif name == "geoeffnet":                      # Programm nochmals gestartet, es lief aber schon
        if Z["phase"] in ("bereit", "wartet"):
            threading.Thread(target=sdr_sichern, daemon=True).start()
    elif name == "websocket":
        if Z["phase"] not in ("bereit", "wartet") or neustart.is_set():
            raise kern.Abbruch("Das geht gerade nicht, es läuft noch etwas.")
        neustart.set()
        threading.Thread(target=sdr_neu_mit_websocket, daemon=True).start()
    elif name == "piep":
        setze(piep=bool(d["an"]))
        zuletzt_merken(piep=Z["piep"])
        piep(900, 200, 2)
    elif name == "dekodieren":
        if Z["dekodiert"]:
            raise kern.Abbruch("Es wird schon dekodiert.")
        datei = aufnahme_finden(str(d["datei"]))
        wetter = datei.name.startswith("Wetter-")
        flug = wetter_plan
        if wetter and (Z["wetter"]["laeuft"] or Z["wetter"]["dekodiert"] or flug and (flug[2] - kern.jetzt()).total_seconds() < 1200):
            raise kern.Abbruch("Es wird schon dekodiert oder gleich aufgenommen.")
        threading.Thread(target=wetter_dekodieren if wetter else dekodieren, args=(datei,), daemon=True).start()
    elif name == "wetter":
        wetter_planen(wetter_finden(str(d["nr"]), int(d["auf"])) if d.get("auf") else None)
    elif name == "wetter_alle":
        wetter_alle(bool(d.get("an")))
    elif name == "wetter_stopp":
        wetter_stoppen()
    elif name == "wetter_loeschen":
        papierkorb([p for p in (sicher(WETTER, str(d["datei"])), (WETTER / str(d["datei"])).with_suffix(".json")) if p.is_file()])
        wetter_setzen(nr=Z["wetter"]["nr"] + 1)
    elif name == "loeschen":
        aufnahmen_loeschen(d["dateien"], d.get("bilder") or ())
    elif name == "eingereicht":
        eingereicht_setzen(sicher(BILDER, str(d["datei"])).name, bool(d["ja"]))
    elif name == "neu_pruefen":
        threading.Thread(target=neu_pruefen, args=(True,), daemon=True).start()
    elif name == "uhrzeit":
        if WIN:
            os.startfile("ms-settings:dateandtime")
    elif name == "ordner":
        ordner_oeffnen({"bilder": BILDER, "filme": FILME, "programm": ORDNER, "berichte": BERICHTE, "wetter": WETTER}.get(d.get("was"), kern.AUFNAHMEN))
    elif name == "beenden":
        if Z["phase"] != "bereit" or wetter_aktiv():
            raise kern.Abbruch("Es läuft noch eine Aufnahme. Bitte zuerst stoppen.")
        threading.Timer(0.5, lambda: (film_fenster.schliessen(FILM_PROFIL), os._exit(0))).start()
    elif name == "symbol":
        desktop_symbol()
    elif name == "angaben":
        ANGABEN.parent.mkdir(parents=True, exist_ok=True)
        ANGABEN.write_text(json.dumps({k: str(d.get(k, ""))[:200] for k in ("name", "rufzeichen", "email", "antenne", "region")}),
                           encoding="utf-8")
    else:
        raise kern.Abbruch("Unbekannter Befehl.")


VIDEO_STUECK = 2_000_000


class Seite(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def antwort(self, daten, art="application/json", code=200):
        if not isinstance(daten, bytes):
            daten = json.dumps(daten).encode()
        self.send_response(code)
        self.send_header("Content-Type", art)
        self.send_header("Content-Length", str(len(daten)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(daten)

    def video(self, p):
        """Schickt ein Stück des Videos. Der Browser holt sich das nächste selbst, so bleibt keine Verbindung hängen
        und die Datei ist nur kurz offen."""
        art, gross = VIDEO_ART.get(p.suffix.lower()), p.stat().st_size
        if not art:
            raise kern.Abbruch("Datei nicht gefunden.")
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "bytes=0-")
        von, bis = (m[1], m[2]) if m else ("", "")
        if von:
            von, bis = int(von), min(int(bis or gross), gross - 1)
        else:                                      # die letzten Bytes
            von, bis = max(0, gross - int(bis or 0)), gross - 1
        if von > bis:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{gross}")
            self.send_header("Content-Length", "0")
            return self.end_headers()
        with open(p, "rb") as f:
            f.seek(von)
            daten = f.read(min(bis - von + 1, VIDEO_STUECK))
        self.send_response(206)
        self.send_header("Content-Type", art)
        self.send_header("Content-Length", str(len(daten)))
        self.send_header("Content-Range", f"bytes {von}-{von + len(daten) - 1}/{gross}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(daten)

    def erlaubt(self):
        # nur dieses Fenster darf zugreifen, keine fremden Webseiten
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def leitung(self):
        """Bleibt offen, solange das Fenster offen ist. So merkt das Programm das Schliessen."""
        global leitungen, fenster_zu
        self.close_connection = True
        with sperre:
            leitungen += 1
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            while True:
                self.wfile.write(b": da\n\n")
                self.wfile.flush()
                time.sleep(1)
        except OSError:
            pass
        finally:
            with sperre:
                leitungen -= 1
                fenster_zu = time.time()

    def do_GET(self):
        global letzter_abruf
        if not self.erlaubt():
            return self.antwort({"fehler": "verboten"}, code=403)
        letzter_abruf = time.time()
        u = urlparse(self.path)
        try:
            if u.path == "/api/wasserfall":
                with sperre:
                    alle = list(wf_zeilen)
                self.antwort(alle)
            elif u.path == "/":
                self.antwort((ORDNER / "fenster.html").read_bytes(), "text/html; charset=utf-8")
            elif u.path == "/api/flugzeuge":
                self.antwort(flugzeuge_frueher[0]() if flugzeuge_frueher else [])
            elif u.path == "/api/stand":
                self.antwort(stand())
            elif u.path == "/api/pruefung":
                self.antwort(pruefliste())
            elif u.path == "/api/log":
                q = parse_qs(u.query)
                if "vorher" in q:
                    self.antwort({"zeilen": protokoll.datei_lesen(log.vorher) if log.pfad else []})
                else:
                    self.antwort({"start": log_start, "zeilen": log.ab(int(q.get("ab", ["0"])[0]))})
            elif u.path == "/api/leitung":
                self.leitung()
            elif u.path == "/api/bahn":
                q = parse_qs(u.query)
                if "nr" in q:                      # Wettersatellit
                    f = wetter_finden(q["nr"][0], int(q["auf"][0]))
                    self.antwort(bahnpunkte(f[2:], wetter_sats[f[0]]))
                else:
                    self.antwort(bahnpunkte(flug_finden(int(q["auf"][0]))))
            elif u.path == "/api/horizont":
                self.antwort(kern.HORIZONT or {"grad": None})
            elif u.path == "/api/flugzeug":
                q = parse_qs(u.query)
                try:
                    self.antwort(flugdaten.suchen(q.get("icao", [""])[0], q.get("ruf", [""])[0]))
                except (OSError, ValueError) as e:
                    print("Flugdaten:", repr(e))
                    self.antwort({"fehler": "netz"})
            elif u.path == "/api/gesendet":
                self.antwort(adsblol.verlauf())
            elif u.path == "/api/listen":
                self.antwort({"bilder": bilder_liste(), "videos": videos_liste(), "aufnahmen": aufnahmen_liste(), "angaben": angaben()})
            elif u.path in ("/OrbitPostcard.ico", "/favicon.ico"):
                self.antwort((ORDNER / "OrbitPostcard.ico").read_bytes(), "image/x-icon")
            elif u.path == "/sprache.js":
                self.antwort((ORDNER / "sprache.js").read_bytes(), "text/javascript; charset=utf-8")
            elif u.path == "/live.png" and live_png:
                self.antwort(live_png, "image/png")
            elif u.path.startswith("/bild/"):
                self.antwort(sicher(BILDER, unquote(u.path[6:])).read_bytes(), "image/png")
            elif u.path == "/api/wetterbilder":
                self.antwort(wetter_liste())
            elif u.path.startswith("/wetterbild/"):
                self.antwort(sicher(WETTER, unquote(u.path[12:])).read_bytes(), "image/png")
            elif u.path.startswith("/video/"):
                self.video(sicher(FILME, unquote(u.path[7:])))
            else:
                self.antwort({"fehler": "nicht gefunden"}, code=404)
        except (ConnectionError, BrokenPipeError):
            pass
        except Exception as e:
            self.antwort({"fehler": str(e)}, code=400)

    def do_POST(self):
        laenge = int(self.headers.get("Content-Length") or 0)
        if not self.erlaubt() or self.headers.get("X-ISS") != "1" or laenge > 400_000_000:
            self.close_connection = True
            return self.antwort({"fehler": "verboten"}, code=403)
        u = urlparse(self.path)
        roh = self.rfile.read(laenge)
        try:
            if u.path == "/api/film":
                name = parse_qs(u.query)["name"][0]
                if not re.fullmatch(r"ISS_Film_[\d_\-]+\.webm", name):
                    raise kern.Abbruch("Ungültiger Videoname.")
                FILME.mkdir(exist_ok=True)
                with open(FILME / name, "ab") as f:
                    f.write(roh)
            elif u.path == "/api/hochladen":
                name = re.sub(r"[^\w.\-]", "_", unquote(parse_qs(u.query)["name"][0]))[-80:]
                name = re.sub(r"\.{2,}", ".", name).lstrip(".")
                if not name.lower().endswith(".wav"):
                    raise kern.Abbruch("Bitte eine WAV-Datei wählen.")
                ziel = kern.AUFNAHMEN / name
                if ziel.exists():
                    ziel = kern.AUFNAHMEN / f"{ziel.stem}_{int(time.time())}.wav"
                kern.AUFNAHMEN.mkdir(exist_ok=True)
                ziel.write_bytes(roh)
                try:
                    dek.wav_lesen(ziel)
                except Exception as e:             # unlesbar: nicht im Ordner liegen lassen
                    print("Hochgeladen:", repr(e))
                    ziel.unlink()
                    raise kern.Abbruch("Das ist keine lesbare WAV-Datei.")
                befehl("dekodieren", {"datei": ziel.name})
            else:
                name, d = u.path.removeprefix("/api/"), json.loads(roh or b"{}")
                if name == "fehlerpaket":
                    return self.antwort({"ok": True, "datei": fehlerpaket()})
                if name == "formular":
                    return self.antwort({"ok": True, **formular_ausfuellen(str(d["datei"]), str(d.get("kommentar", "")))})
                befehl(name, d)
            self.antwort({"ok": True})
        except Exception as e:
            if not isinstance(e, kern.Abbruch):
                traceback.print_exc()
            self.antwort({"fehler": str(e)}, code=400)


def offenes_fenster_zeigen():
    """Holt ein schon offenes ISS-Fenster nach vorne. False, wenn es keines gibt."""
    if not WIN:
        return False
    import ctypes
    from ctypes import wintypes
    u, gefunden = ctypes.windll.user32, []

    def jedes(h, _):
        t = ctypes.create_unicode_buffer(200)
        u.GetWindowTextW(wintypes.HWND(h), t, 200)
        if u.IsWindowVisible(wintypes.HWND(h)) and re.match(r"OrbitPostcard$", t.value):
            gefunden.append(h)
        return True
    u.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(jedes), 0)
    if not gefunden:
        return False
    u.ShowWindow(wintypes.HWND(gefunden[0]), 3)
    u.SetForegroundWindow(wintypes.HWND(gefunden[0]))
    for h in gefunden[1:]:                         # überzählige ISS-Fenster schliessen
        u.PostMessageW(wintypes.HWND(h), 0x0010, 0, 0)
    return True


def browser():
    """Brave, Edge oder Chrome, None wenn keiner installiert ist."""
    if os.environ.get("ISS_BROWSER"):              # anderer Browser auf Chromium-Basis
        return Path(os.environ["ISS_BROWSER"])
    if not WIN:
        return None
    pf = [os.environ.get(k, "") for k in ("ProgramFiles", "LOCALAPPDATA", "ProgramFiles(x86)")]
    return next((exe for teil in (r"BraveSoftware\Brave-Browser\Application\brave.exe", r"Microsoft\Edge\Application\msedge.exe",
                                  r"Google\Chrome\Application\chrome.exe")
                 for p in pf if p and (exe := Path(p) / teil).exists()), None)


def fenster_oeffnen():
    adresse = f"http://127.0.0.1:{PORT}/"
    if os.environ.get("ISS_OHNE_FENSTER"):
        return
    try:
        if offenes_fenster_zeigen():
            return
    except Exception as e:
        print("Fenster:", repr(e))
    if exe := browser():
        subprocess.Popen([str(exe), f"--app={adresse}", "--start-maximized"])
        fenster_stellen(r"OrbitPostcard$", 3, 1)      # Taskleiste bleibt sichtbar
        return
    webbrowser.open(adresse)


def protokoll_beginnen():
    """Neues Protokoll erst, wenn dieses Programm wirklich läuft. Das vorige bleibt als Kopie."""
    try:
        log.neu()
    except (OSError, ValueError) as e:
        print("Protokoll:", repr(e))


def main():
    ThreadingHTTPServer.allow_reuse_address = not WIN
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Seite)
    except OSError:                                # läuft schon
        server = None
        basis = f"http://127.0.0.1:{PORT}/api/"
        try:
            alt = json.load(urllib.request.urlopen(basis + "stand", timeout=3))
            if alt.get("version") != VERSION and alt["phase"] == "empfang" and not alt.get("geplant") \
                    and not any((alt.get("wetter") or {}).get(k) for k in ("geplant", "laeuft", "dekodiert")):      # nur Empfang: beenden
                urllib.request.urlopen(urllib.request.Request(basis + "stopp", b"{}", {"X-ISS": "1"}), timeout=3)
                time.sleep(3)
                alt = json.load(urllib.request.urlopen(basis + "stand", timeout=3))
            if alt.get("version") != VERSION and alt["phase"] == "bereit":
                urllib.request.urlopen(urllib.request.Request(basis + "beenden", b"{}", {"X-ISS": "1"}), timeout=3)
                time.sleep(2)
                server = ThreadingHTTPServer(("127.0.0.1", PORT), Seite)
        except Exception as e:
            print("Laufendes Programm:", e)
        if server is None:                         # gleiche Version: nur das Fenster zeigen
            fenster_oeffnen()
            try:
                urllib.request.urlopen(urllib.request.Request(basis + "geoeffnet", b"{}", {"X-ISS": "1"}), timeout=5)
            except Exception as e:                 # ältere Version kennt den Befehl nicht
                print("Laufendes Programm:", e)
            return
    protokoll_beginnen()
    try:
        kern.wunsch.update({k: str(v) for k, v in json.loads(WUENSCHE.read_text(encoding="utf-8")).items()
                            if k in ("lna_state", "active_antenna", "audio_mute", "audio_volume_percent")})
    except (OSError, ValueError, AttributeError):
        pass
    try:
        r = json.loads(SPERRE_DATEI.read_text(encoding="utf-8"))
        kern.rauschsperre.an = bool(r["an"])
        kern.wunsch.setdefault("audio_mute", "false")
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # Tonregler sofort bedienbar machen, auch bevor SDRconnect antwortet
    try:
        laut = sdr_zu_laut(int(kern.wunsch.get("audio_volume_percent", 25)))
        if "audio_volume_percent" in kern.wunsch:       # zu grosse Werte aus alten Versionen
            kern.wunsch["audio_volume_percent"] = str(laut_zu_sdr(laut))
    except ValueError:
        laut = 50
    kern.auftraege.extend((k, v) for k, v in kern.wunsch.items() if k.startswith("audio_"))
    adsblol.laden()
    igate.laden(VERSION)
    alt = None
    try:
        alt = json.loads(ZULETZT.read_text(encoding="utf-8"))
        zuletzt.update({k: alt[k] for k in ("modul", "sicht", "tf", "aprs", "piep", "aufnahme", "filmen", "filmwahl", "verstaerkung", "update_ms", "update_auto", "sdr_dauer", "filter", "filterart", "alle", "wetter", "wetter_mhz", "wetter_alle", "alle_wahl", "zeitplan", "wetter_aufraeumen") if k in alt})
        if alt.get("auto_pause"):                  # 1.11.4: beide Filter aus, die automatische Aufnahme machte nur Pause
            zuletzt.update(zeitplan="sstv,wetter", alle=iss_wahl(), wetter_alle=bool(satdump()))
        if "zeitplan" not in alt and auto_an():    # bis 1.11.2 gab es dafür zwei Schalter
            zuletzt["zeitplan"] = ",".join(k for k, v in (("sstv", "alle"), ("wetter", "wetter_alle")) if zuletzt.get(v))
        setze(piep=bool(zuletzt.get("piep", True)), filmen=bool(zuletzt.get("filmen")),
              update_auto=bool(zuletzt.get("update_auto", True)),
              sdr_dauer=min(90, max(3, int(zuletzt.get("sdr_dauer", 25)))))
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    verstaerkung_laden(alt)
    setze(frequenz=sstv_hz() / 1e6)
    setze(empfaenger={"antenne": None, "antennen": [], "lna": None, "min": None, "max": None,
                      "stumm": kern.wunsch.get("audio_mute") == "true", "laut": laut})
    if not kern.STANDORT_DATEI.exists():
        setze(warnung=STANDORT_FEHLT)
    BILDER.mkdir(exist_ok=True)
    kern.AUFNAHMEN.mkdir(exist_ok=True)

    def anfang():
        gemerkt = bool(zuletzt.get("aufnahme") or zuletzt.get("alle"))      # eine eingeschaltete Aufnahme hat Vorrang
        setze(von_selbst=not gemerkt)
        try:
            sdr_starten()
            threading.Thread(target=sdr_sichern, daemon=True).start()
        except Exception as e:
            print("SDRconnect:", e)
        def bahn():
            try:                                   # CelesTrak sperrt, wer zu oft lädt
                alt = time.time() - kern.TLE_DATEI.stat().st_mtime if kern.TLE_DATEI.exists() else 1e9
                if alt > 6 * 3600:
                    kern.bahndaten_laden()
            except Exception as e:
                print(e)
            fluege_rechnen()
        if gemerkt:                                # eine Aufnahme braucht die frischen Bahndaten zuerst
            bahn()
        else:                                      # ohne Antwort aus dem Internet soll der Empfang nicht warten
            threading.Thread(target=bahn, daemon=True).start()
        aufnahme_fortsetzen()
        serie_weiter()
        if gemerkt and (Z["phase"] == "bereit" or Z["phase"] == "wartet" and Z["ueberflug"] and
                        Z["ueberflug"] / 1000 - time.time() > RESERVE_S + kern.VORLAUF_S + 30):      # bis kurz vor dem Überflug läuft der Empfang
            setze(von_selbst=True)
        waechter()
    film_fenster.schliessen(FILM_PROFIL)           # falls das Programm beim letzten Mal abgebrochen ist
    threading.Thread(target=anfang, daemon=True).start()
    threading.Thread(target=plan_waechter, daemon=True).start()
    threading.Thread(target=wetter_waechter, daemon=True).start()
    threading.Thread(target=stecker_waechter, daemon=True).start()
    threading.Thread(target=schluss_waechter, daemon=True).start()
    threading.Thread(target=film_waechter, daemon=True).start()
    threading.Thread(target=update_waechter, daemon=True).start()
    threading.Thread(target=filme_ordnen, daemon=True).start()
    threading.Thread(target=neu_pruefen, daemon=True).start()
    fenster_oeffnen()
    print(f"OrbitPostcard {VERSION} läuft auf Port", PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
