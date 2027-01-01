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
zustand, anzahl, ausgelassen = "aus", 0, 0      # ausgelassen: nach den Regeln nicht weitergegeben
aus_internet = 0                                # davon kamen so viele schon aus dem Internet
letzte = deque(maxlen=12)
anmeldung = ""                                  # Antwort des Servers: laeuft, gueltig, ungueltig, unbekannt
_laufend, _aenderung = 0, 0                     # Zahl der laufenden APRS-Empfänge, Zähler für neue Angaben
_schlange = deque(maxlen=200)


def laden(v):
    global an, ruf, passcode, version, anmeldung
    version = v
    try:
        d = json.loads(DATEI.read_text(encoding="utf-8"))
        ruf, passcode = str(d["ruf"]), str(d["passcode"])
        an = bool(d.get("an")) and _gueltig(ruf, passcode)
        anmeldung = "gueltig" if d.get("gueltig") else ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        ruf = passcode = ""
    threading.Thread(target=_faden, daemon=True).start()


def _gueltig(r, p):
    return bool(RUF.match(r) and r.split("-")[0] not in ("N0CALL", "NOCALL") and re.fullmatch(r"\d{1,5}", p) and int(p) <= 32767)


def einstellen(ein, neu_ruf=None, neu_code=None):
    """Ohne neue Angaben wird nur geschaltet. Ein leerer Passcode lässt den gespeicherten stehen."""
    global an, ruf, passcode, _aenderung, anmeldung
    r, p = ruf, passcode
    if neu_ruf is not None:
        r = str(neu_ruf).strip().upper()
        r = r[:-2] if r.endswith("-0") else r
    if str(neu_code or "").strip():
        p = str(neu_code).strip()
    if (ein or neu_ruf is not None) and not _gueltig(r, p):
        raise kern.Abbruch("Bitte Rufzeichen und Passcode prüfen.")
    an, ruf, passcode = bool(ein), r, p
    if neu_ruf is not None:
        anmeldung = "laeuft"
    _sichern()
    _aenderung += 1
    if neu_ruf is not None:
        threading.Thread(target=_pruefen_lassen, args=(_aenderung,), daemon=True).start()


def _sichern():
    DATEI.parent.mkdir(parents=True, exist_ok=True)
    DATEI.write_text(json.dumps({"an": an, "ruf": ruf, "passcode": passcode, "gueltig": anmeldung == "gueltig"}), encoding="utf-8")


def _antwort(wert):
    """Merkt sich, ob der Server Rufzeichen und Passcode angenommen hat."""
    global anmeldung
    if anmeldung != wert:
        anmeldung = wert
        if passcode:
            _sichern()


def _pruefen_lassen(nr):
    """Nach dem Speichern: meldet sich kurz an, ohne ein Paket zu senden. Läuft das iGate gerade, zählt dessen neue Anmeldung,
    denn der Server lässt jedes Rufzeichen nur einmal zu."""
    if an and _laufend > 0:
        ende = time.monotonic() + 25
        while time.monotonic() < ende and _aenderung == nr and anmeldung == "laeuft":
            time.sleep(0.2)
        wert = "unbekannt" if anmeldung == "laeuft" else anmeldung
    else:
        wert = "unbekannt"
        for ziel in SERVER:
            try:
                with socket.create_connection(ziel, timeout=5) as s:
                    wert = "gueltig" if _anmelden(s, ruf) else "ungueltig"
                break
            except OSError as e:
                print("APRS-IS, Anmeldung prüfen:", repr(e))
    if _aenderung == nr or anmeldung == "laeuft":
        _antwort(wert)


def _anmelden(s, mein):
    """Schickt die Anmeldung und wartet höchstens 8 s auf die Antwort. True: angenommen, False: abgelehnt."""
    s.sendall(f"user {mein} pass {passcode} vers OrbitPostcard {version}\r\n".encode())
    s.settimeout(1)
    rest, ende = b"", time.monotonic() + 8
    while time.monotonic() < ende:
        try:
            neu = s.recv(4096)
        except TimeoutError:
            continue
        if not neu:
            raise ConnectionError("Verbindung beendet")
        rest = (rest + neu)[-4000:]
        m = re.search(rb"# logresp \S+ (un)?verified[^\n]*\n", rest)
        if m:
            return not m[1]
    raise ConnectionError("Server meldet sich nicht")


def vergessen():
    """Löscht Rufzeichen und Passcode von diesem Computer."""
    global an, ruf, passcode, _aenderung, anmeldung
    anmeldung = ""
    an, ruf, passcode = False, "", ""
    _aenderung += 1
    DATEI.unlink(missing_ok=True)


def empfang(laeuft):
    global _laufend
    _laufend += 1 if laeuft else -1


def stand():
    return {"an": an, "ruf": ruf, "code_da": bool(passcode), "zustand": zustand if an else "aus", "anmeldung": anmeldung, "anzahl": anzahl, "ausgelassen": ausgelassen, "internet": aus_internet,
            "letzte": list(letzte)}


def paket(roh):
    """Nimmt einen AX.25-Rahmen ohne Prüfsumme entgegen. Wartet nie."""
    global ausgelassen, aus_internet
    if an:
        z = zeile(roh)
        if z:
            _schlange.append((time.monotonic(), z))
        else:
            ausgelassen += 1
            aus_internet += _vom_internet(roh)


# ------------------------------------------------------------------ Regeln
def _vom_internet(roh):
    """Trägt der Weg (auch der eines Fremdpakets) TCPIP, TCPXX oder einen q-Eintrag, war das Paket schon im Internet."""
    i, weg = 0, []
    while i + 7 <= len(roh) and len(weg) < 10:
        weg.append(_ruf(roh[i:i + 7])[0])
        i += 7
        if roh[i - 1] & 1:
            break
    m = re.match(rb"\}[^:>]*>([^:]*):", roh[i + 2:])
    weg = weg[2:] + (m[1].decode("latin-1").split(",")[1:] if m else [])
    return any(w.rstrip("*") in ("TCPIP", "TCPXX") or re.match(r"q[A-Z]{2}$", w) for w in weg)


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
        if not _anmelden(s, mein):
            _antwort("ungueltig")
            raise PermissionError                  # Passcode passt nicht zum Rufzeichen
        _antwort("gueltig")
        zustand = "sendet"
        s.settimeout(0.3)
        gehoert = time.monotonic()
        while an and _laufend > 0 and _aenderung == stand_nr:
            try:
                neu = s.recv(4096)
                if not neu:
                    raise ConnectionError("Verbindung beendet")
                gehoert = time.monotonic()          # der Inhalt ist für ein reines Empfangs-iGate ohne Bedeutung
            except TimeoutError:
                pass
            if time.monotonic() - gehoert > STILL_S:
                raise ConnectionError("Server meldet sich nicht")
            while _schlange:
                t, (von, kopf, inhalt) = _schlange.popleft()
                satz = kopf + f",qAO,{mein}:".encode() + inhalt + b"\r\n"
                if time.monotonic() - t > ALT_S or len(satz) > 512:
                    continue
                s.settimeout(10)
                s.sendall(satz)
                s.settimeout(0.3)
                anzahl += 1
                letzte.appendleft({"von": von, "t": round(time.time())})
