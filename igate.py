"""APRS-iGate, nur Empfang: gibt empfangene APRS-Pakete an das APRS-Internetnetz (APRS-IS) weiter, wenn es eingeschaltet ist.

Regeln nach aprs-is.net (IGateDetails, Connecting, q), geprüft am 1.1.2027:
- nur UI-Rahmen (0x03, PID 0xF0), keine Anfragen («?»), nichts mit TCPIP, TCPXX, NOGATE oder RFONLY im Weg
- Fremdpakete («}») aus dem Internet nie, andere ohne den äusseren Kopf
- Weg und Inhalt bleiben unverändert, angehängt wird nur «,qAO,RUFZEICHEN» (qAO = iGate, das nur empfängt)
Eigene Baken sendet das Programm nicht, auch keinen Standort. Der Passcode steht nur in DATEI und in der Anmeldung beim
Server, nie in Meldungen, im Protokoll oder im Stand fürs Fenster.
"""
import json
import os
import re
import socket
import threading
import time
from collections import deque

import iss_kern as kern
from aprs_dekoder import _ruf

SERVER = [("rotate.aprs2.net", 14580), ("euro.aprs2.net", 14580)]
if os.environ.get("ISS_IGATE"):                 # zum Testen mit einem nachgebildeten Server
    _h, _p = os.environ["ISS_IGATE"].rsplit(":", 1)
    SERVER = [(_h, int(_p))]
DATEI = kern.DATEN / "igate.json"               # im Windows-Profil, nicht in der Cloud
ALT_S = 30                                      # ältere Pakete nicht mehr weitergeben
STILL_S = 120                                   # Server meldet sich etwa alle 20 s
RUF = re.compile(r"(?=[A-Z0-9-]{3,9}\Z)[A-Z0-9]{3,7}(-([1-9]|1[0-5]|[A-Z][A-Z0-9]?|[1-9][A-Z]))?\Z")
ADRESSE = re.compile(r"[A-Z0-9]{1,6}(-\d{1,2})?$")
SPERRE = {"TCPIP", "TCPXX", "NOGATE", "RFONLY"}

version = "0"
an, ruf, passcode = False, "", ""
zustand, anzahl = "aus", 0
letzte = deque(maxlen=12)
_laufend, _aenderung = 0, 0                     # Zahl der laufenden APRS-Empfänge, Zähler für neue Angaben
_schlange = deque(maxlen=200)


def laden(v):
    global an, ruf, passcode, version
    version = v
    try:
        d = json.loads(DATEI.read_text(encoding="utf-8"))
        ruf, passcode = str(d["ruf"]), str(d["passcode"])
        an = bool(d.get("an")) and _gueltig(ruf, passcode)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        ruf = passcode = ""
    threading.Thread(target=_faden, daemon=True).start()


def _gueltig(r, p):
    return bool(RUF.match(r) and re.fullmatch(r"\d{1,5}", p) and int(p) <= 32767)


def einstellen(ein, neu_ruf=None, neu_code=None):
    """Ohne neue Angaben wird nur geschaltet. Ein leerer Passcode lässt den gespeicherten stehen."""
    global an, ruf, passcode, _aenderung
    r, p = ruf, passcode
    if neu_ruf is not None:
        r = str(neu_ruf).strip().upper()
        r = r[:-2] if r.endswith("-0") else r
    if str(neu_code or "").strip():
        p = str(neu_code).strip()
    if ein and not _gueltig(r, p):
        raise kern.Abbruch("Bitte Rufzeichen und Passcode prüfen.")
    DATEI.parent.mkdir(parents=True, exist_ok=True)
    DATEI.write_text(json.dumps({"an": bool(ein), "ruf": r, "passcode": p}), encoding="utf-8")
    an, ruf, passcode = bool(ein), r, p
    _aenderung += 1


def vergessen():
    """Löscht Rufzeichen und Passcode von diesem Computer."""
    global an, ruf, passcode, _aenderung
    an, ruf, passcode = False, "", ""
    _aenderung += 1
    DATEI.unlink(missing_ok=True)


def empfang(laeuft):
    global _laufend
    _laufend += 1 if laeuft else -1


def stand():
    return {"an": an, "ruf": ruf, "code_da": bool(passcode), "zustand": zustand if an else "aus", "anzahl": anzahl, "letzte": list(letzte)}


def paket(roh):
    """Nimmt einen AX.25-Rahmen ohne Prüfsumme entgegen. Wartet nie."""
    if an:
        z = zeile(roh)
        if z:
            _schlange.append((time.monotonic(), z))


# ------------------------------------------------------------------ Regeln
def zeile(roh):
    """Macht aus einem Rahmen (Absender, Kopf, Inhalt) für APRS-IS, oder None, wenn er nicht weitergegeben werden darf."""
    adr, i = [], 0
    while i + 7 <= len(roh) and len(adr) < 10:
        adr.append(_ruf(roh[i:i + 7]))
        i += 7
        if adr[-1][1]:
            break
    if len(adr) < 2 or not adr[-1][1] or roh[i:i + 2] != b"\x03\xf0":
        return None
    if not all(ADRESSE.match(a[0]) for a in adr):
        return None
    wiederholt = max((n for n, a in enumerate(adr) if n > 1 and a[2]), default=None)
    weg = [a[0] + ("*" if n == wiederholt else "") for n, a in enumerate(adr)][2:]
    return _pruefen(adr[1][0], [adr[0][0]] + weg, roh[i + 2:])


def _pruefen(von, weg, inhalt, tiefe=0):
    inhalt = re.split(rb"[\r\n]", inhalt, maxsplit=1)[0]
    namen = {w.rstrip("*").split("-")[0] for w in [von] + weg}
    if not inhalt or inhalt[:1] == b"?" or namen & SPERRE or namen & {"N0CALL", "NOCALL"}:
        return None
    if inhalt[:1] == b"}":
        m = re.match(rb"\}([A-Za-z0-9-]{1,9})>([A-Za-z0-9*,-]+):(.*)$", inhalt, re.S)
        if not m or tiefe:
            return None
        return _pruefen(m[1].decode(), m[2].decode().split(","), m[3], 1)
    if any(re.match(r"q[A-Z]{2}$", w) for w in weg):     # schon im Internet gewesen
        return None
    return von, f"{von}>{','.join(weg)}".encode(), inhalt


# ------------------------------------------------------------------ Verbindung
def _faden():
    global zustand
    versuch = 0
    while True:
        if not (an and _laufend > 0):
            zustand, versuch = "wartet", 0
            time.sleep(0.3)
            continue
        stand_nr, beginn = _aenderung, time.monotonic()
        zustand, abgelehnt = "verbindet", False
        try:
            _verbindung(SERVER[versuch % len(SERVER)], stand_nr)
        except PermissionError:
            abgelehnt = True
        except OSError as e:
            print("APRS-IS:", repr(e))
        if abgelehnt:
            zustand = "abgelehnt"                # nicht erneut versuchen, bis neue Angaben da sind
            while an and _aenderung == stand_nr:
                time.sleep(0.3)
            continue
        if not (an and _laufend > 0) or _aenderung != stand_nr:
            continue
        versuch = 1 if time.monotonic() - beginn > 60 else versuch + 1
        zustand = "getrennt"
        ende = time.monotonic() + min(300, 15 * 2 ** (versuch - 1))
        while time.monotonic() < ende and an and _laufend > 0 and _aenderung == stand_nr:
            time.sleep(0.3)


def _verbindung(ziel, stand_nr):
    global zustand, anzahl
    mein = ruf
    with socket.create_connection(ziel, timeout=10) as s:
        s.sendall(f"user {mein} pass {passcode} vers OrbitPostcard {version}\r\n".encode())
        s.settimeout(0.3)
        rest, gehoert, angemeldet = b"", time.monotonic(), False
        while an and _laufend > 0 and _aenderung == stand_nr:
            try:
                neu = s.recv(4096)
                if not neu:
                    raise ConnectionError("Verbindung beendet")
                gehoert = time.monotonic()
                *zeilen, rest = (rest + neu).split(b"\n")
                rest = rest[-2000:]
                for z in zeilen:
                    m = None if angemeldet else re.match(rb"# logresp \S+ (un)?verified", z)
                    if m and m[1]:
                        raise PermissionError       # Passcode passt nicht zum Rufzeichen
                    if m:
                        angemeldet, zustand = True, "sendet"
            except TimeoutError:
                pass
            if time.monotonic() - gehoert > (STILL_S if angemeldet else 20):
                raise ConnectionError("Server meldet sich nicht")
            while angemeldet and _schlange:
                t, (von, kopf, inhalt) = _schlange.popleft()
                satz = kopf + f",qAO,{mein}:".encode() + inhalt + b"\r\n"
                if time.monotonic() - t > ALT_S or len(satz) > 512:
                    continue
                s.settimeout(10)
                s.sendall(satz)
                s.settimeout(0.3)
                anzahl += 1
                letzte.appendleft({"von": von, "t": round(time.time())})
