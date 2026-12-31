"""Sendet empfangene Flugzeugmeldungen an das offene Netzwerk adsb.lol, wenn der Benutzer es einschaltet.

Weg nach der Anleitung von adsb.lol für «manual feeding» (github.com/adsblol/feed): Beast-Format über TCP an
feed.adsb.lol:30004, Ersatz in.adsb.lol:1337, davor eine zufällige Kennung. Gesendet werden nur die Meldungen der
Flugzeuge, nie Standort, Name oder Rufzeichen des Benutzers. Alles läuft in einem eigenen Faden und bremst den Empfang nicht.
"""
import json
import queue
import socket
import threading
import time
import urllib.request
import uuid

import iss_kern as kern

ZIELE = [("feed.adsb.lol", 30004), ("in.adsb.lol", 1337)]
ICH = "https://api.adsb.lol/0/me"               # sagt, ob adsb.lol den Empfänger sieht
KENNUNG = {"User-Agent": "OrbitPostcard (+https://github.com/HB0TR/OrbitPostcard)"}
DATEI = kern.ORDNER / "adsblol.json"
VERLAUF = kern.ORDNER / "adsblol_verlauf.json"
HOECHSTENS = 300                                # Zeilen im Verlauf
ABSTAND_S = 0.25                                # je Flugzeug und Art der Meldung, wie «beast_reduce» bei readsb

an, einverstanden, kennung = False, False, ""
aktiv = False                                   # ADS-B empfängt gerade
zustand, bestaetigt = "aus", None
anzahl = 0                                      # Meldungen seit dem Programmstart
_schlange = queue.Queue(maxsize=2000)
_zuletzt, _verlauf, _offen = {}, [], {}         # _offen: ICAO -> Zeile, die noch wächst
_sperre = threading.RLock()
_geaendert = 0.0


def laden():
    global an, einverstanden, kennung
    try:
        d = json.loads(DATEI.read_text(encoding="utf-8"))
        kennung, einverstanden = str(uuid.UUID(d["kennung"])), bool(d.get("einverstanden"))
        an = bool(d.get("an")) and einverstanden
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        kennung = str(uuid.uuid4())
    try:
        _verlauf[:] = [z for z in json.loads(VERLAUF.read_text(encoding="utf-8")) if isinstance(z, dict)][-HOECHSTENS:]
    except (OSError, ValueError, TypeError):
        pass
    threading.Thread(target=_faden, daemon=True).start()


def schalten(ein, ja=False):
    """Einschalten geht erst, wenn der Benutzer der Freigabe der Daten einmal zugestimmt hat."""
    global an, einverstanden
    if ein and not (einverstanden or ja):
        raise kern.Abbruch("Bitte zuerst der Freigabe der Daten zustimmen.")
    einverstanden = einverstanden or bool(ein and ja)
    an = bool(ein)
    DATEI.write_text(json.dumps({"an": an, "einverstanden": einverstanden, "kennung": kennung}), encoding="utf-8")


def empfang(laeuft):
    """Vom Modul ADS-B: Empfang beginnt oder endet."""
    global aktiv
    aktiv = laeuft
    if not laeuft:
        verlauf_sichern()


def stand():
    t = time.time()
    with _sperre:
        live = sorted((z for z in _offen.values() if t - z["bis"] < 60), key=lambda z: -z["bis"])[:12]
        return {"an": an, "einverstanden": einverstanden, "zustand": zustand if an else "aus", "bestaetigt": bestaetigt if an else None,
                "anzahl": anzahl, "live": [dict(z) for z in live]}


def verlauf():
    with _sperre:
        return sorted([dict(z) for z in _verlauf + list(_offen.values())], key=lambda z: -z["bis"])[:HOECHSTENS]


def senden(funde, t):
    """funde: (Meldung mit 112 Bit, Pegel in dB, Rufzeichen). Wartet nie."""
    if not an or zustand != "sendet":
        return
    for zahl, pegel, ruf in funde:
        icao, me = zahl >> 80 & 0xFFFFFF, zahl >> 24 & (1 << 56) - 1
        art = (icao, me >> 51, me >> 34 & 1)    # gerade und ungerade Position braucht es beide
        if t - _zuletzt.get(art, 0) < ABSTAND_S:
            continue
        if len(_zuletzt) > 5000:
            _zuletzt.clear()
        _zuletzt[art] = t
        try:
            _schlange.put_nowait((zahl, pegel, ruf, t))
        except queue.Full:
            return


def beast(zahl, pegel, t):
    """Eine Meldung im Beast-Format: 1A '3', 6 Byte Zeit mit 12 MHz, 1 Byte Pegel, 14 Byte Meldung, 1A im Inhalt doppelt."""
    p = max(1, min(255, round(10 ** (pegel / 20) * 255)))
    inhalt = (int(t * 12e6) & (1 << 48) - 1).to_bytes(6, "big") + bytes([p]) + zahl.to_bytes(14, "big")
    return b"\x1a3" + inhalt.replace(b"\x1a", b"\x1a\x1a")


def _verbuchen(teil):
    global anzahl, _geaendert
    with _sperre:
        for zahl, _, ruf, t in teil:
            icao = f"{zahl >> 80 & 0xFFFFFF:06X}"
            z = _offen.get(icao)
            if z and t - z["bis"] > 900:        # später wieder da: neue Zeile
                _verlauf.append(_offen.pop(icao))
                z = None
            if not z:
                z = _offen[icao] = {"icao": icao, "ruf": "", "von": round(t), "bis": round(t), "n": 0}
            z["n"], z["bis"], z["ruf"] = z["n"] + 1, round(t), ruf or z["ruf"]
        anzahl += len(teil)
        del _verlauf[:-HOECHSTENS]
        faellig = time.time() - _geaendert > 30
    if faellig:
        _geaendert = time.time()
        verlauf_sichern()


def verlauf_sichern():
    if _verlauf or _offen:
        try:
            VERLAUF.write_text(json.dumps(verlauf()[::-1]), encoding="utf-8")
        except OSError as e:
            print("adsb.lol, Verlauf:", repr(e))


def _faden():
    global zustand
    versuch = 0
    while True:
        if not (an and aktiv):
            zustand, versuch = "wartet", 0
            time.sleep(0.3)
            continue
        zustand = "verbindet"
        beginn = time.monotonic()
        try:
            _verbindung(ZIELE[versuch % len(ZIELE)])
        except OSError as e:
            print("adsb.lol:", repr(e))
        if not (an and aktiv):
            continue
        versuch = 1 if time.monotonic() - beginn > 60 else versuch + 1
        zustand = "getrennt"
        ende = time.monotonic() + min(300, 15 * 2 ** (versuch - 1))      # höflich warten, der Dienst ist gratis
        while time.monotonic() < ende and an and aktiv:
            time.sleep(0.3)


def _verbindung(ziel):
    global zustand, bestaetigt
    with socket.create_connection(ziel, timeout=10) as s:
        s.sendall(b"\x1a\xe4" + kennung.encode())
        while not _schlange.empty():
            _schlange.get_nowait()
        zustand, bestaetigt, fragen = "sendet", None, time.monotonic() + 90
        while an and aktiv:
            teil = []
            try:
                teil.append(_schlange.get(timeout=0.5))
                while len(teil) < 200:
                    teil.append(_schlange.get_nowait())
            except queue.Empty:
                pass
            if teil:
                s.sendall(b"".join(beast(z, p, t) for z, p, _, t in teil))
                _verbuchen(teil)
            s.settimeout(0.01)                  # hat die Gegenseite aufgelegt?
            try:
                if s.recv(4096) == b"":
                    raise ConnectionError("Verbindung beendet")
            except TimeoutError:
                pass
            s.settimeout(10)
            if time.monotonic() > fragen:
                fragen = time.monotonic() + 1800
                threading.Thread(target=_nachfragen, daemon=True).start()


def _nachfragen():
    global bestaetigt
    try:
        with urllib.request.urlopen(urllib.request.Request(ICH, headers=KENNUNG), timeout=10) as r:
            bestaetigt = bool(json.loads(r.read(300_000))["clients"]["beast"]) or None
    except Exception as e:
        print("adsb.lol, Nachfrage:", repr(e))
