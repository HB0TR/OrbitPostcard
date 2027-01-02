"""Rechen- und Aufnahmeteil von OrbitPostcard: Bahn, Doppler, Steuerung von SDRconnect.

Beim Überflug entstehen zwei Dateien im Ordner "Aufnahmen":
  ..._Ton.wav  FM-Ton mit korrigiertem Doppler, wird dekodiert
  ..._IQ.wav   Rohsignal (I/Q) als Sicherheit, Mitte 50 kHz unter der Sendefrequenz, Doppler nicht korrigiert
"""
import asyncio
import datetime as dt
import io
import json
import math
import os
import queue
import re
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import wave
from array import array
from collections import deque
from pathlib import Path

import pakete

pakete.sichern()
import numpy as np
import websockets
from skyfield.api import EarthSatellite, load, wgs84

import gelaende
from stecker import TEXT as AUSGESTECKT, stecker

# ---------------------------------------------------------------- Einstellungen
LOCATOR = "JO62QM"                              # Standort, solange kein anderer gespeichert ist
HOEHE_M = 450
FREQUENZ_HZ = 437_550_000                       # laut ARISS, SSTV-Modus Robot 36
APRS_HZ = 437_825_000                           # Paketfunk der ISS, wenn keine Bilder gesendet werden
MITTE_HZ = 437_500_000                          # 50 kHz daneben, damit die Störspitze der Mitte nicht stört
ABTASTRATE = 250_000                            # ca. 1 MB/s IQ
RATE_WEIT = 2_000_000                           # für zwei Frequenzen gleichzeitig, wird vor dem Speichern getrennt
FILTER_HZ = 16_000                              # FM-Filterbreite für SSTV
FILTER_APRS_HZ = 9_000                          # schmaler, damit auch schwache Pakete lesbar sind
SCHRITT_HZ = 250                                # Frequenz erst ab dieser Abweichung nachstellen
MIN_ELEVATION = 20                              # Vorgabe: Überflüge, die tiefer bleiben, nicht anbieten
VORLAUF_S = NACHLAUF_S = 60
ADRESSE = "ws://127.0.0.1:5454/"
TLE_QUELLEN = (("CelesTrak", "https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=TLE"),
               ("ARISS", "https://live.ariss.org/iss.txt"))      # die zweite nur, wenn die erste nicht antwortet
# ------------------------------------------------------------------------------

ORDNER = Path(__file__).resolve().parent
STANDORT_DATEI = ORDNER / "standort.txt"        # nur das 6-stellige Feld, lesbar auch für ältere Versionen
# Der genaue Punkt und die Geländedaten liegen ausserhalb des Programmordners: Der liegt oft in OneDrive oder wird kopiert.
DATEN = Path(os.environ.get("LOCALAPPDATA") or ORDNER / "lokal") / "OrbitPostcard"
HOME_DATEI = DATEN / "home.json"
GELAENDE = DATEN / "Gelaende"
TLE_DATEI = ORDNER / "iss_bahndaten.txt"
AUFNAHMEN = ORDNER / "Aufnahmen"
C = 299_792.458  # km/s


class Abbruch(Exception):
    """Fehler mit verständlicher Meldung."""


class Getrennt(Abbruch):
    """Die Verbindung zu SDRconnect ist abgerissen, oder es kommen keine Daten mehr."""


TS = load.timescale(builtin=True)


def locator_zu_grad(loc):
    """Maidenhead-Locator (4, 6, 8 oder 10 Stellen) -> Breite, Länge der Feldmitte."""
    loc = loc.strip().upper()
    if not re.fullmatch(r"[A-R]{2}[0-9]{2}([A-X]{2}([0-9]{2}([A-X]{2})?)?)?", loc):
        raise Abbruch(f"'{loc}' ist kein gültiger Locator (Beispiel: JO62QM).")
    lon, lat, fl, fb = -180.0, -90.0, 20.0, 10.0
    for i in range(0, len(loc), 2):
        if i:
            teiler = 24 if i in (4, 8) else 10
            fl, fb = fl / teiler, fb / teiler
        basis = "0" if loc[i].isdigit() else "A"
        lon += (ord(loc[i]) - ord(basis)) * fl
        lat += (ord(loc[i + 1]) - ord(basis)) * fb
    return lat + fb / 2, lon + fl / 2


def grad_zu_locator(breite, laenge, stellen=10):
    """Breite, Länge -> Maidenhead-Locator. 10 Stellen sind bei uns ein Feld von etwa 26 x 19 m."""
    x, y, aus = (laenge + 180) % 360, min(max(breite + 90, 0), 180 - 1e-9), ""
    fl, fb = 20.0, 10.0
    for i in range(0, stellen, 2):
        if i:
            teiler = 24 if i in (4, 8) else 10
            fl, fb = fl / teiler, fb / teiler
        hoechst, basis = (17, "A") if not i else (9, "0") if i in (2, 6) else (23, "A")
        a, b = min(int(x / fl + 1e-9), hoechst), min(int(y / fb + 1e-9), hoechst)
        x, y, aus = max(0, x - a * fl), max(0, y - b * fb), aus + chr(ord(basis) + a) + chr(ord(basis) + b)
    return aus


PUNKT = (0.0, 0.0)                              # Breite, Länge, davon gehen alle Berechnungen aus
GENAU = False                                   # auf der Karte angeklickt oder mit 10 Stellen eingegeben
MINDEST = {}                                    # Mindesthöhe in Grad je Standort (6-stelliges Feld)
HORIZONT = None                                 # Bergprofil: {"boden": m, "grad": [720 Winkel]}


def feld():
    """Das 6-stellige Feld. Nur dieses kommt in Dateien und Angaben, die weitergegeben werden."""
    return LOCATOR[:6]


def mindesthoehe():
    return MINDEST.get(feld(), MIN_ELEVATION)


def standort_setzen(loc):
    """Standort als Locator. Gerechnet wird mit der Feldmitte."""
    loc = str(loc).strip().upper()
    _ort_setzen(*locator_zu_grad(loc), loc, len(loc) == 10)


def punkt_setzen(breite, laenge):
    """Standort als genauer Punkt, zum Beispiel auf der Karte angeklickt."""
    breite, laenge = float(breite), float(laenge)
    if not (abs(breite) <= 85 and abs(laenge) <= 180):
        raise Abbruch("Dieser Punkt liegt ausserhalb der Karte.")
    _ort_setzen(breite, laenge, grad_zu_locator(breite, laenge), True)


def _ort_setzen(breite, laenge, loc, genau):
    global LOCATOR, ORT, PUNKT, GENAU, HORIZONT
    if (breite, laenge) != PUNKT:
        HORIZONT = None
    LOCATOR, PUNKT, GENAU = loc, (breite, laenge), genau
    ORT = wgs84.latlon(breite, laenge, HORIZONT["boden"] if HORIZONT else HOEHE_M)


def horizont_setzen(boden, grad):
    global HORIZONT, ORT
    HORIZONT = {"boden": boden, "grad": grad}
    ORT = wgs84.latlon(*PUNKT, boden)


def standort_sichern():
    DATEN.mkdir(parents=True, exist_ok=True)
    zwischen = HOME_DATEI.with_suffix(".tmp")
    zwischen.write_text(json.dumps({"locator": LOCATOR, "punkt": PUNKT, "genau": GENAU, "mindest": MINDEST,
                                    "horizont": HORIZONT}), encoding="utf-8")
    os.replace(zwischen, HOME_DATEI)
    STANDORT_DATEI.write_text(feld(), encoding="ascii")


def standort_laden():
    """standort.txt sagt, wo wir sind. home.json macht es genau, solange beide dasselbe Feld meinen."""
    standort_setzen(LOCATOR)
    alt = ""
    try:
        if STANDORT_DATEI.exists():
            alt = STANDORT_DATEI.read_text(encoding="utf-8-sig").strip().upper()
            standort_setzen(alt)
    except (Abbruch, OSError, UnicodeError) as e:
        alt = ""
        print(f"ACHTUNG: standort.txt wird ignoriert ({e}). Es gilt {LOCATOR}.")
    try:
        d = json.loads(HOME_DATEI.read_text(encoding="utf-8"))
        MINDEST.update({str(k): int(v) for k, v in d.get("mindest", {}).items()})
        if not alt or alt[:6] == d["locator"][:6]:
            _ort_setzen(float(d["punkt"][0]), float(d["punkt"][1]), str(d["locator"]), bool(d["genau"]))
            h = d.get("horizont")
            if h and len(h["grad"]) == gelaende.RICHTUNGEN:
                horizont_setzen(float(h["boden"]), [float(x) for x in h["grad"]])
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as e:
        print("home.json wird ignoriert:", repr(e))


standort_laden()


def jetzt():
    return dt.datetime.now(dt.timezone.utc)


def lokal(t):
    return t.astimezone().strftime("%d.%m. %H:%M:%S")


# ------------------------------------------------------------------- Bahndaten
TLE_PAUSE = 900              # s zwischen zwei Versuchen von selbst, CelesTrak sperrt, wer zu oft lädt
tle_versuch = None


def bahndaten_laden():
    global tle_versuch
    tle_versuch = time.monotonic()
    for name, adresse in TLE_QUELLEN:
        try:
            req = urllib.request.Request(adresse, headers={"User-Agent": "OrbitPostcard/0.13 (+https://github.com/HB0TR/OrbitPostcard)"})
            with urllib.request.urlopen(req, timeout=20) as r:
                text = r.read(100_000).decode("ascii")
            neu = satellit(text)
            if abs(TS.now() - neu.epoch) > 30:
                raise ValueError("Bahndaten sind veraltet")
        except Exception as e:
            print(f"Bahndaten von {name}:", repr(e))
            continue
        try:                                       # die Ersatzquelle darf neuere Daten nicht ersetzen
            if TLE_DATEI.exists() and satellit(TLE_DATEI.read_text(encoding="ascii")).epoch - neu.epoch > 0:
                print("Die gespeicherten Bahndaten sind neuer.")
                return
        except (StopIteration, ValueError, OSError):
            pass
        TLE_DATEI.write_text(text, encoding="ascii")
        print(f"Bahndaten von {name} gespeichert. Ab jetzt geht es auch ohne Internet.")
        return
    raise Abbruch("Bahndaten konnten nicht geladen werden. CelesTrak und ARISS antworten nicht, bitte später nochmals versuchen.")


def satellit(text=None):
    if text is None:
        if not TLE_DATEI.exists():
            if tle_versuch is not None and time.monotonic() - tle_versuch < TLE_PAUSE:
                raise Abbruch("CelesTrak und ARISS waren nicht erreichbar. Bitte «Bahndaten neu laden» klicken")
            print("Noch keine Bahndaten vorhanden, lade sie ...")
            bahndaten_laden()
        text = TLE_DATEI.read_text(encoding="ascii")
    z = [x.strip() for x in text.splitlines() if x.strip()]
    l1 = next(x for x in z if x.startswith("1 25544"))
    l2 = next(x for x in z if x.startswith("2 25544"))
    return EarthSatellite(l1, l2, "ISS", TS)


def position(sat, t, frequenz=FREQUENZ_HZ):
    """Elevation, Azimut (Grad) und Empfangsfrequenz (Hz) zum Zeitpunkt t."""
    el, az, _, _, _, rate = (sat - ORT).at(TS.from_datetime(t)).frame_latlon_and_rates(ORT)
    return el.degrees, az.degrees, frequenz * (1 - rate.km_per_s / C)


RICHTUNGEN = ("NORD", "NORD-NORDOST", "NORDOST", "OST-NORDOST", "OST", "OST-SÜDOST", "SÜDOST", "SÜD-SÜDOST",
              "SÜD", "SÜD-SÜDWEST", "SÜDWEST", "WEST-SÜDWEST", "WEST", "WEST-NORDWEST", "NORDWEST", "NORD-NORDWEST")


def richtung(az):
    return RICHTUNGEN[int((az % 360) / 22.5 + 0.5) % 16]


def lage(sat, t):
    """Höhe über der Erde (km), Geschwindigkeit (km/h) und Entfernung zum Standort (km)."""
    zeit = TS.from_datetime(t)
    g = sat.at(zeit)
    return (float(wgs84.height_of(g).km), float(np.linalg.norm(g.velocity.km_per_s)) * 3600,
            float((sat - ORT).at(zeit).distance().km))


def sicht(sat, auf, ab, schritt=2):
    """Wie lange die ISS wirklich frei steht, also über den Bergen: (Sekunden, von, bis). None ohne Bergprofil."""
    if not HORIZONT:
        return None
    n = int((ab - auf).total_seconds() / schritt) + 1
    zeiten = [auf + dt.timedelta(seconds=schritt * i) for i in range(n)]
    el, az, _ = (sat - ORT).at(TS.from_datetimes(zeiten)).altaz()
    frei = np.flatnonzero(el.degrees > np.maximum(0, gelaende.winkel_bei(HORIZONT["grad"], az.degrees)))
    if not len(frei):
        return 0, None, None
    return len(frei) * schritt, zeiten[frei[0]], zeiten[frei[-1]]


def ueberfluege(sat, stunden=48, min_el=None, zurueck=12):
    min_el = mindesthoehe() if min_el is None else min_el
    start = jetzt() - dt.timedelta(minutes=zurueck)     # findet auch einen Überflug, der schon läuft
    zeiten, art = sat.find_events(ORT, TS.from_datetime(start),
                                  TS.from_datetime(start + dt.timedelta(hours=stunden)),
                                  altitude_degrees=0.0)
    liste, auf, hoch = [], None, None
    for t, a in zip(zeiten, art):
        t = t.utc_datetime()
        if a == 0:
            auf, hoch = t, None
        elif a == 1 and auf:
            el, az, _ = position(sat, t)
            if hoch is None or el > hoch[1]:
                hoch = (t, el, az)
        elif a == 2 and auf and hoch:
            if hoch[1] >= min_el and t > jetzt():
                liste.append((auf, hoch, t))
            auf = None
    return liste


class _Nichts:
    """Nimmt das Rohsignal an, ohne es zu speichern."""
    def writeframesraw(self, daten):
        pass


NICHTS = _Nichts()


# ------------------------------------------------------------------ SDRconnect
class Wecken:
    """Entscheidet, ob das Programm den Empfänger einschalten darf.

    Findet SDRconnect keinen SDRplay, nimmt es «IQ File» als Gerät und öffnet bei jedem Einschalten ein Fenster,
    das nach einer Datei fragt. Darum gibt es nur wenige Versuche, und neue erst, wenn sich etwas geändert hat."""
    PAUSEN = (0, 4, 15, 40)                            # Sekunden nach dem vorherigen Versuch

    def __init__(self):
        self.geraete = self.notiz = None
        self.zurueck()

    def zurueck(self):
        """Neue Versuche erlauben: Daten kommen, SDRconnect neu gestartet, neue Aufnahme oder ein Klick."""
        self.nr, self.zuletzt = 0, -1e9

    def notieren(self, *stand):
        """Schreibt ins Protokoll, was SDRconnect meldet, nur bei Änderungen und ohne Seriennummer."""
        text = [re.sub(r"\([^)]*\)", "(...)", str(w)) for w in stand]
        if text != self.notiz:
            self.notiz = text
            print(f"Geräte: {text[0]} | gewählt: {text[1]} | Steuerung: {text[2]}")

    def darf(self, geraete):
        if geraete != self.geraete:                    # ein- oder ausgesteckt
            self.geraete = geraete
            self.zurueck()
        if self.fehlt(geraete) or self.nr >= len(self.PAUSEN) \
                or time.monotonic() - self.zuletzt < self.PAUSEN[self.nr]:
            return False
        self.nr, self.zuletzt = self.nr + 1, time.monotonic()
        return True

    @staticmethod
    def sdrplay(name):
        return bool(re.search(r"RSP|SDRplay", name or "", re.I))

    def fehlt(self, geraete):
        """Kein Empfänger in der Liste. Kurz nach dem Start von SDRconnect ist das normal, es sucht noch."""
        return geraete is not None and all(not n.strip() or re.search(r"\bIQ\b|File|Refreshing", n, re.I) for n in geraete.split(","))

    def waehlen(self, geraete, aktiv):
        """Name des SDRplay, wenn er da ist, aber gerade ein anderes Gerät gewählt ist."""
        if aktiv is not None and not self.sdrplay(aktiv):
            return next((n.strip() for n in (geraete or "").split(",") if self.sdrplay(n)), None)


wecken = Wecken()


class Kanaltrenner:
    """Trennt aus dem breiten Rohsignal (2 MS/s) während der Aufnahme schmale Bänder mit 250 kS/s heraus.

    Läuft in einem eigenen Faden, damit SDRconnect nie warten muss. ziele: [(Mitte in Hz, schreiben(bytes))].
    Gerechnet wird mit überlappenden Fourier-Transformationen, 125 Hz je Linie."""
    N, UEBER, TEILER = 16_000, 1_600, RATE_WEIT // ABTASTRATE
    HOECHSTENS = RATE_WEIT * 4 * 10                # Rückstand in Bytes, danach wird mit Stille aufgefüllt

    def __init__(self, mitte, ziele):
        self.ziele = [(round((m - mitte) * self.N / RATE_WEIT), schreiben) for m, schreiben in ziele]
        k = np.arange(801) - 400
        h = np.sinc(2 * 118e3 / RATE_WEIT * k) * np.kaiser(801, 7)
        h = np.fft.fft(h / h.sum(), self.N)
        m = self.N // self.TEILER
        self.linien = np.fft.fftfreq(m, 1 / m).astype(int)
        self.filter = (h[self.linien] * 4 / self.TEILER).astype(np.complex64)      # 4: leise Signale nicht im Runden verlieren
        self.schritt = self.N - self.UEBER
        self.alt, self.rest = np.zeros(self.UEBER, np.complex64), b""
        self.warten, self.stand, self.verworfen = queue.SimpleQueue(), 0, 0
        self.schloss = threading.Lock()
        self.faden = threading.Thread(target=self.lauf, daemon=True)
        self.faden.start()

    def geben(self, roh):
        with self.schloss:
            if voll := self.stand > self.HOECHSTENS:
                self.verworfen += len(roh) // 4
            self.stand += 0 if voll else len(roh)
        self.warten.put(len(roh) if voll else roh)

    def lauf(self):
        while (roh := self.warten.get()) is not None:
            try:
                if isinstance(roh, int):
                    roh = bytes(roh)
                else:
                    with self.schloss:
                        self.stand -= len(roh)
                self.rest += roh
                n = self.schritt * 4
                while len(self.rest) >= n:
                    block, self.rest = self.rest[:n], self.rest[n:]
                    self.trennen(block)
            except Exception as e:                 # zum Beispiel Festplatte voll
                print("Kanaltrenner:", repr(e))

    def trennen(self, block):
        d = np.frombuffer(block, "<i2").astype(np.float32).view(np.complex64)
        z = np.concatenate((self.alt, d))
        self.alt = z[-self.UEBER:]
        s = np.fft.fft(z)
        for ablage, schreiben in self.ziele:
            y = np.fft.ifft(s[(self.linien + ablage) % self.N] * self.filter)[self.UEBER // self.TEILER:]
            w = y.astype(np.complex64).view(np.float32)
            schreiben(np.clip(np.rint(w), -32768, 32767).astype("<i2").tobytes())

    def schluss(self):
        self.warten.put(None)
        self.faden.join(30)


class SDR:
    def __init__(self, ws):
        self.rate, self.trenner = ABTASTRATE, None
        self.ws, self.werte, self.wav, self.iq_wav = ws, {}, None, None
        self.ton_hook = self.iq_hook = self.zu_stark = None
        self.gesenkt, self.ruhig_seit = 0, 0.0         # Stufen, um die Auto die Verstärkung zurückgenommen hat
        self.vfo = FREQUENZ_HZ
        self.spek_stuecke, self.spek_laenge, self.mitte, self.spek_mitte = [], 0, MITTE_HZ, FREQUENZ_HZ
        self.spitze = self.frames = self.iq_frames = 0
        self.roh_frames = 0                            # Werte des breiten Rohsignals
        self.iq_pakete = 0                             # zählt auch beim Mithören, ob noch Daten kommen

    def spektrum(self, roh):
        """Sammelt Rohsignal und macht daraus zweimal pro Sekunde eine Zeile für den Wasserfall."""
        self.spek_stuecke.append(roh)
        self.spek_laenge += len(roh)
        if self.spek_laenge < ABTASTRATE * 4 // 2:
            return
        d = np.frombuffer(b"".join(self.spek_stuecke), "<i2").astype(np.float32)
        self.spek_stuecke, self.spek_laenge = [], 0
        n = 4096
        z = (d[0::2] + 1j * d[1::2])
        z = z[:len(z) // n * n].reshape(-1, n) * np.hanning(n).astype(np.float32)
        p = np.fft.fftshift((np.abs(np.fft.fft(z, axis=1)) ** 2).mean(axis=0))
        f = np.fft.fftshift(np.fft.fftfreq(n, 1 / ABTASTRATE)) + self.mitte - self.spek_mitte
        zeile = p[np.abs(f) <= (WASSERFALL_WETTER_HZ if 136.5e6 < self.spek_mitte < 138.5e6 else WASSERFALL_HZ)]
        if len(zeile) > 2000:                      # breites Signal der Wettersatelliten, auf 400 Punkte zusammenfassen
            zeile = zeile[:len(zeile) // 400 * 400].reshape(400, -1).mean(axis=1).repeat(4)
        zeile = 10 * np.log10(zeile[:len(zeile) // 4 * 4].reshape(-1, 4).mean(axis=1) + 1e-9)
        wasserfall(np.clip((zeile - np.median(zeile)) * 12 + 40, 0, 255).astype(np.uint8).tobytes().hex())

    async def senden(self, ereignis, wert="", eigenschaft=""):
        await self.ws.send(json.dumps({"event_type": ereignis, "property": eigenschaft,
                                       "device": "primary", "value": str(wert)}))

    async def setzen(self, name, wert):
        await self.senden("set_property", wert, name)

    async def lesen(self, name, timeout=3):
        self.werte.pop(name, None)
        await self.senden("get_property", "", name)
        ende = time.monotonic() + timeout
        while name not in self.werte and time.monotonic() < ende:
            await asyncio.sleep(0.05)
        return self.werte.get(name)

    async def empfangen(self):
        async for m in self.ws:
            if isinstance(m, str):
                try:
                    d = json.loads(m)
                except ValueError:
                    continue
                if d.get("event_type") in ("property_changed", "get_property_response") \
                        and d.get("device") in (None, "", "primary"):
                    self.werte[d.get("property")] = d.get("value")
            elif len(m) > 2 and struct.unpack_from("<H", m)[0] == 2:
                n = (len(m) - 2) // 4
                self.iq_pakete += 1
                if self.iq_pakete == 20:               # es kommen wirklich Daten
                    wecken.zurueck()
                if self.rate != ABTASTRATE:            # breites Rohsignal: trennen, speichern und anzeigen im eigenen Faden
                    self.roh_frames += n
                    if self.trenner:
                        self.trenner.geben(m[2:2 + n * 4])
                    continue
                if self.iq_wav:
                    self.iq_wav.writeframesraw(m[2:2 + n * 4])
                    self.iq_frames += n
                if self.iq_hook:
                    self.iq_hook(m[2:2 + n * 4], self.vfo - self.mitte)
                try:
                    self.spektrum(m[2:2 + n * 4])
                except Exception as e:                    # Anzeige darf die Aufnahme nie stören
                    print("Wasserfall:", repr(e))
            elif len(m) > 2 and struct.unpack_from("<H", m)[0] == 1 and (self.wav or self.ton_hook):
                daten = array("h")
                daten.frombytes(m[2:2 + (len(m) - 2) // 4 * 4])
                if sys.byteorder == "big":
                    daten.byteswap()
                links = daten[0::2]
                if links:
                    self.spitze = max(self.spitze, max(links), -min(links))
                    self.frames += len(links)
                    if sys.byteorder == "big":
                        links.byteswap()
                    if self.wav:
                        self.wav.writeframesraw(links.tobytes())
                    if self.ton_hook:
                        self.ton_hook(links)

    async def einschalten(self):
        """Schaltet den Empfänger ein. Ohne SDRplay nur wenige Male, siehe Wecken."""
        if stecker.weg:
            raise Abbruch(AUSGESTECKT)
        frei = str(await self.lesen("can_control")).lower()
        geraete, aktiv = wecken.geraete, None
        if frei != "true":
            for _ in range(20):                        # SDRconnect sucht nach dem Start einige Sekunden lang
                geraete = await self.lesen("valid_devices", 1.5)
                if "Refreshing" not in (geraete or ""):
                    break
                await asyncio.sleep(1)
            aktiv = await self.lesen("active_device", 1.5)
            wecken.notieren(geraete, aktiv, frei)
        darf = wecken.darf(geraete)
        if darf:
            if (name := wecken.waehlen(geraete, aktiv)):
                print("Wähle den Empfänger")
                await self.senden("selected_device_name", name)
                await asyncio.sleep(1)
            await self.senden("device_stream_enable", "true")
            await asyncio.sleep(2)
            frei = str(await self.lesen("can_control")).lower()
        if frei == "false":
            raise Abbruch("SDRconnect findet keinen SDRplay. Ist er eingesteckt?" if wecken.fehlt(geraete) else
                          "SDRconnect lässt keine Steuerung zu. Ist der SDRplay ausgewählt und frei?")

    async def einrichten(self, frequenz, mitte=MITTE_HZ):
        self.mitte, self.vfo = mitte, round(frequenz)
        filter_hz = FILTER_APRS_HZ if min(abs(frequenz - APRS_HZ), abs(frequenz - 144.8e6)) < 15e3 else FILTER_HZ
        await self.einschalten()
        await self.setzen("device_sample_rate", self.rate)
        await asyncio.sleep(1.5)
        await self.setzen("device_center_frequency", mitte)
        await asyncio.sleep(0.5)
        await self.setzen("device_vfo_frequency", round(frequenz))
        for name, wert in (("demodulator", "NFM"), ("filter_bandwidth", filter_hz),
                           ("squelch_enable", "false"), ("noise_reduction_enable", "false"),
                           ("agc_enable", "false"), ("audio_filter", "false"),
                           # ohne Begrenzer läuft der Ton digital über (gemessen, SDRconnect 1.0.12)
                           ("audio_limiters", "true"),
                           ("nfm_deemphasis_enable", "false"), ("nfm_lowcut_frequency", 300), *wunsch.items()):
            await self.setzen(name, wert)
        await asyncio.sleep(1)
        fehler = []
        for name, soll, tol in (("device_sample_rate", self.rate, 1000),
                                ("device_center_frequency", mitte, 1000),
                                ("device_vfo_frequency", frequenz, 1000),
                                ("filter_bandwidth", filter_hz, 4000),
                                ("demodulator", "NFM", None)):
            ist = await self.lesen(name)
            try:
                ok = ist == soll if tol is None else abs(float(ist) - soll) <= tol
            except (TypeError, ValueError):
                ok = False
            print(f"  {'OK    ' if ok else 'FEHLER'} {name}: {ist}")
            if not ok:
                fehler.append(name)
        for name in ("squelch_enable", "noise_reduction_enable", "agc_enable", "audio_filter", "audio_limiters",
                     "nfm_deemphasis_enable"):       # nur der Begrenzer bleibt an
            ist = await self.lesen(name, 1)
            print(f"  {name}: {ist}")
            if str(ist).lower() == ("false" if name == "audio_limiters" else "true"):
                fehler.append(name)
        return fehler

    async def uebersteuerung(self, melden, steigen=False):
        """Ist das Signal länger als 2 s zu stark, wird die Verstärkung eine Stufe zurückgenommen.

        steigen: nach 30 ruhigen Sekunden wieder eine Stufe hinauf. Nur beim Mithören, nie in einer Aufnahme."""
        t = time.monotonic()
        if str(self.werte.get("overload")).lower() != "true":
            self.zu_stark = None
            if steigen and self.gesenkt and t - self.ruhig_seit > 30:
                self.gesenkt, self.ruhig_seit = self.gesenkt - 1, t
                try:
                    stufe = int(await self.lesen("lna_state", 1))
                except (TypeError, ValueError):
                    return
                if stufe > 0:
                    print("Verstärkung wieder auf Stufe", stufe - 1)
                    await self.setzen("lna_state", stufe - 1)
                    await asyncio.sleep(0.3)
                    await empfaenger_melden(self, melden)
        elif self.zu_stark is None:
            self.zu_stark = t
        elif t - self.zu_stark > 2:
            self.zu_stark = t
            try:
                stufe, ende = int(await self.lesen("lna_state", 1)), int(await self.lesen("lna_state_max", 1))
            except (TypeError, ValueError):
                return
            if stufe < ende:
                print("Übersteuert, Verstärkung zurück auf Stufe", stufe + 1)
                self.gesenkt, self.ruhig_seit = self.gesenkt + 1, t
                await self.setzen("lna_state", stufe + 1)
                await asyncio.sleep(0.3)
                await empfaenger_melden(self, melden)


def kopf_richten(datei):
    """Trägt die wirkliche Länge in den Kopf einer WAV-Datei ein, wenn das Programm beim Aufnehmen abgebrochen ist."""
    n = datei.stat().st_size
    with open(datei, "r+b") as f:
        kopf = f.read(44)
        if n > 44 and kopf[:4] == b"RIFF" and kopf[36:40] == b"data":
            n -= (n - 44) % struct.unpack_from("<H", kopf, 32)[0]
            f.seek(4)
            f.write(struct.pack("<I", n - 8))
            f.seek(40)
            f.write(struct.pack("<I", n - 44))


def wach_halten(an):
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000003 if an else 0x80000000)


verstaerkung_auto = True      # gilt beim Mithören; eine Aufnahme ist immer vor Übersteuerung geschützt
wunsch = {"lna_state": "0"}   # gemerkte Einstellungen; lna_state 0 = höchste Empfindlichkeit
WASSERFALL_HZ = 15_000        # gezeigt werden so viele Hz links und rechts der Sendefrequenz
WASSERFALL_WETTER_HZ = 75_000                   # LRPT ist rund 110 kHz breit
wasserfall = lambda zeile: None        # wird vom Hauptprogramm gesetzt
auftraege = deque()          # (Eigenschaft, Wert), vom Fenster: Antenne und Verstärkung


async def auftraege_erledigen(sdr, melden):
    neu = False
    while auftraege:
        name, wert = auftraege.popleft()
        if name == "lna_state":
            sdr.gesenkt, sdr.zu_stark = 0, None    # neue Wahl des Benutzers gilt
        await sdr.setzen(name, wert)
        neu = True
    if neu:
        rauschsperre.gesetzt = None
        rauschsperre.neu_messen()
        await asyncio.sleep(0.4)
        await empfaenger_melden(sdr, melden)


async def empfaenger_melden(sdr, melden):
    w = {n: await sdr.lesen(n, 1.5) for n in
         ("active_antenna", "valid_antennas", "lna_state", "lna_state_min", "lna_state_max",
          "audio_mute", "audio_volume_percent", "active_device")}
    if rauschsperre.an:                            # die Sperre schaltet stumm, nicht der Benutzer
        w["audio_mute"] = wunsch.get("audio_mute", "false")
    melden("empfaenger", w)


class Rauschsperre:
    """Taste SQL: schaltet nur den Lautsprecher stumm, solange kein Signal da ist.

    Das Rohsignal für Dekoder und Aufnahme bleibt unberührt. Die Schwelle stellt sich nach dem Grundrauschen ein.
    """

    def __init__(self):
        self.an, self.schwelle, self.zu, self.gesetzt, self.offen_bis = False, 6.0, False, None, 0.0
        self.neu_messen()

    def neu_messen(self):
        """Vergisst das Grundrauschen, zum Beispiel weil jetzt eine andere Frequenz läuft."""
        self.rauschen, self.beginn, self.offen_seit, self.schwelle = deque(), None, None, 6.0

    def signal_da(self, snr, t):
        """Führt die Schwelle nach und sagt, ob der Rauschabstand (dB) deutlich über dem Üblichen liegt."""
        self.beginn = self.beginn or t
        offen = snr >= self.schwelle
        self.offen_seit = (self.offen_seit or t) if offen else None
        # Ein Signal gehört nicht zum Rauschen, ausser es dauert über 3 Minuten: Dann ist es eine Störung.
        # Die ersten 3 Sekunden zählen immer, sonst bliebe sie bei starkem Rauschen offen.
        if not offen or t - self.offen_seit > 180 or t - self.beginn < 3:
            if not self.rauschen or t - self.rauschen[-1][0] >= 0.2:
                self.rauschen.append((t, snr))
            while t - self.rauschen[0][0] > 60:
                self.rauschen.popleft()
            w = sorted(x for _, x in self.rauschen)
            if len(w) >= 5:
                # Das leisere Drittel ist auch dann Rauschen, wenn viele kurze Pakete dazwischen liegen.
                ruhig, tief = w[int(len(w) * 0.35)], w[int(len(w) * 0.05)]
                self.schwelle = round(ruhig + min(max(4, 3 * (ruhig - tief)), 8), 1)
        return offen

    async def schritt(self, sdr):
        if not self.an and not self.zu:
            return
        t = time.monotonic()
        try:
            if self.signal_da(float(sdr.werte.get("signal_snr")), t):
                self.offen_bis = t + 1.5
        except (TypeError, ValueError):
            self.offen_bis = t + 1.5               # ohne Messwert lieber offen lassen
        self.zu = self.an and t > self.offen_bis
        ziel = "true" if self.zu else wunsch.get("audio_mute", "false")
        if ziel != self.gesetzt:
            self.gesetzt = ziel
            await sdr.setzen("audio_mute", ziel)

    async def pause(self, sdr, sekunden, aktiv=True):
        """Wartet und schaut dabei alle 50 ms nach dem Signal."""
        ende = time.monotonic() + sekunden
        while (rest := ende - time.monotonic()) > 0:
            if aktiv:
                await self.schritt(sdr)
            await asyncio.sleep(min(rest, 0.05 if aktiv and self.an else rest))

    async def schluss(self, sdr):
        """Stellt den Ton so zurück, wie der Benutzer ihn gewählt hat."""
        self.gesetzt, war, self.zu = None, self.zu, False
        if war:
            await sdr.setzen("audio_mute", wunsch.get("audio_mute", "false"))


rauschsperre = Rauschsperre()


async def mithoeren(frequenz, melden, stopp, iq_hook=None):
    """Empfangstest: zeigt Pegel laufend an, ohne etwas zu speichern."""
    async with websockets.connect(ADRESSE, max_size=None, open_timeout=5) as ws:
        sdr = SDR(ws)
        empf = asyncio.create_task(sdr.empfangen())
        try:
            melden("status", "Stelle den Empfänger ein ...")
            melden("einstellungen", await sdr.einrichten(frequenz, round(frequenz) - 50_000))
            await empfaenger_melden(sdr, melden)
            sdr.spek_mitte, sdr.iq_hook = frequenz, iq_hook
            await sdr.senden("iq_stream_enable", "true")
            melden("status", "Empfang läuft, es wird nichts gespeichert")
            stand, seit = 0, time.monotonic()
            while not stopp.is_set() and not empf.done():
                if sdr.iq_pakete > stand:
                    stand, seit = sdr.iq_pakete, time.monotonic()
                elif time.monotonic() - seit > 6:
                    raise Getrennt("Es kommen keine Daten mehr von SDRconnect")
                await auftraege_erledigen(sdr, melden)
                if verstaerkung_auto:
                    await sdr.uebersteuerung(melden, steigen=True)
                if stand:
                    melden("live", {"mhz": frequenz / 1e6, "signal": sdr.werte.get("signal_power"),
                                    "snr": sdr.werte.get("signal_snr"), "ton_s": 0, "iq_mb": 0,
                                    "uebersteuert": str(sdr.werte.get("overload")).lower() == "true"})
                await rauschsperre.pause(sdr, 0.3)
            if empf.done() and not stopp.is_set():
                raise Getrennt("Verbindung zu SDRconnect getrennt.")
        finally:
            if not empf.done():
                try:
                    await rauschsperre.schluss(sdr)
                    await sdr.senden("iq_stream_enable", "false")
                except Exception:
                    pass
            empf.cancel()
            await asyncio.gather(empf, return_exceptions=True)


async def antennen_pruefen(melden, stopp, frequenzen=(96_900_000, 392_500_000, 437_550_000, 806_000_000)):
    """Misst an jedem Eingang den Pegel auf mehreren Frequenzen. Gibt {Eingang: [dBm, ...]} zurück."""
    async with websockets.connect(ADRESSE, max_size=None, open_timeout=5) as ws:
        sdr = SDR(ws)
        empf = asyncio.create_task(sdr.empfangen())
        vorher, pegel = None, {}
        try:
            melden("status", "Antennentest: stelle den Empfänger ein ...")
            await sdr.einrichten(FREQUENZ_HZ)
            vorher = await sdr.lesen("active_antenna")
            namen = [a.strip() for a in (await sdr.lesen("valid_antennas") or "").split(",") if a.strip()]
            for nr, f in enumerate(frequenzen, 1):
                await sdr.setzen("device_center_frequency", f - 50_000)
                await asyncio.sleep(0.4)
                await sdr.setzen("device_vfo_frequency", f)
                for a in namen:
                    melden("status", f"Antennentest {nr} von {len(frequenzen)}: messe {a}")
                    await sdr.setzen("active_antenna", a)
                    await asyncio.sleep(1.5)
                    werte = []
                    for _ in range(8):
                        if stopp.is_set() or empf.done():
                            raise Abbruch("Antennentest abgebrochen")
                        try:
                            werte.append(float(sdr.werte.get("signal_power")))
                        except (TypeError, ValueError):
                            pass
                        await asyncio.sleep(0.15)
                    pegel.setdefault(a, []).append(sorted(werte)[len(werte) // 2] if werte else None)
            print("ANTENNENTEST", frequenzen, pegel)
            return pegel
        finally:
            if vorher and not empf.done():
                await sdr.setzen("active_antenna", wunsch.get("active_antenna", vorher))
                await sdr.setzen("device_center_frequency", MITTE_HZ)
                await asyncio.sleep(0.3)
                await sdr.setzen("device_vfo_frequency", FREQUENZ_HZ)
                await asyncio.sleep(0.3)
                await empfaenger_melden(sdr, melden)
            empf.cancel()
            await asyncio.gather(empf, return_exceptions=True)


class FmEmpfang:
    """Eigener FM-Empfänger für laufendes Rohsignal, unabhängig von SDRconnect. Ausgabe mit 50 kHz."""

    def __init__(self, breite, fs=ABTASTRATE):
        self.fs, self.teiler = fs, fs // 50_000
        k = np.arange(-120, 121)
        fir = np.sinc(2 * breite / fs * k) * np.blackman(len(k))
        self.fir = (fir / fir.sum()).astype(np.float32)
        self.rest, self.phase, self.letzt = np.zeros(240, np.complex64), 0.0, 1 + 0j
        self.offen = np.zeros(0, np.complex64)

    def ton(self, x, versatz):
        """x: komplexe Werte, versatz: Lage des Signals in Hz neben der Mitte."""
        x = np.concatenate([self.offen, x])
        n = len(x) // self.teiler * self.teiler
        x, self.offen = x[:n], x[n:]
        if not n:
            return np.zeros(0, np.float32)
        w = 2 * np.pi * versatz / self.fs
        x = (x * np.exp(-1j * (self.phase + w * np.arange(n)))).astype(np.complex64)
        self.phase = (self.phase + w * n) % (2 * np.pi)
        alles = np.concatenate([self.rest, x])
        self.rest = alles[-240:]
        y = np.convolve(alles, self.fir, "valid")[::self.teiler]
        z = np.concatenate([[self.letzt], y])
        self.letzt = y[-1]
        return np.angle(z[1:] * np.conj(z[:-1])) * (self.fs / self.teiler / (2 * np.pi))


def iq_zu_ton(iq_datei, ziel, frequenz, breite=6500, fortschritt=lambda p: None, mitte=MITTE_HZ):
    """Eigener FM-Empfänger für die Rohaufnahme, unabhängig von SDRconnect.

    frequenz(s) -> Empfangsfrequenz in Hz, s Sekunden nach Beginn. Ergebnis: WAV mit 50 kHz."""
    with wave.open(str(iq_datei), "rb") as w, wave.open(str(ziel), "wb") as aus:
        fs, n = w.getframerate(), w.getnframes()
        teiler = max(1, fs // 50_000)
        neu = fs / teiler
        aus.setparams((1, 2, round(neu), 0, "NONE", ""))
        k = np.arange(-120, 121)
        fir = np.sinc(2 * breite / fs * k) * np.blackman(len(k))
        fir = (fir / fir.sum()).astype(np.float32)
        rest, phase, letzt, pos = np.zeros(len(fir) - 1, np.complex64), 0.0, 1 + 0j, 0
        block = fs // teiler * teiler
        while pos < n:
            d = np.frombuffer(w.readframes(block), "<i2").astype(np.float32)
            d = d[:len(d) // 2 // teiler * teiler * 2]
            if not len(d):
                break
            x = d[0::2] + 1j * d[1::2]
            f0, f1 = (frequenz(s) - mitte for s in (pos / fs, (pos + len(x)) / fs))
            t = np.arange(len(x)) / fs
            x *= np.exp(-1j * (phase + 2 * np.pi * (f0 * t + (f1 - f0) * t * t * fs / len(x) / 2))).astype(np.complex64)
            phase = (phase + np.pi * (f0 + f1) * len(x) / fs) % (2 * np.pi)
            y = np.convolve(np.concatenate([rest, x]), fir, "valid")[::teiler]
            rest = np.concatenate([rest, x])[-(len(fir) - 1):]
            z = np.concatenate([[letzt], y])
            letzt = y[-1]
            hz = np.angle(z[1:] * np.conj(z[:-1])) * neu / (2 * np.pi)
            aus.writeframesraw(np.clip(hz * 3, -32000, 32000).astype("<i2").tobytes())
            pos += block
            fortschritt(min(1, pos / n))


RATEN = (62_500, 125_000, 250_000, 500_000, 1_000_000, 2_000_000)


def iq_rate_pruefen(datei, frames, sekunden):
    """Trägt die tatsächlich gelieferte Abtastrate in den WAV-Kopf ein. Gibt die Rate zurück."""
    if sekunden < 5:
        return ABTASTRATE
    gemessen = frames / sekunden
    rate = min(RATEN, key=lambda x: abs(math.log(x / gemessen)))
    if rate != ABTASTRATE:
        with open(datei, "r+b") as f:
            f.seek(24)
            f.write(struct.pack("<II", rate, rate * 4))
    return rate


def schreiber(sdr, iq):
    """Für den Kanaltrenner: schreibt ein Band in seine Datei, das erste zeichnet dazu den Wasserfall (sdr)."""
    seit = 0

    def schreiben(daten):
        nonlocal seit
        iq.writeframesraw(daten)
        seit += len(daten)
        if seit > ABTASTRATE * 4 * 5:              # Länge im Dateikopf nachführen, falls der PC abstürzt
            seit = 0
            iq.writeframes(b"")
        if sdr:
            sdr.iq_frames += len(daten) // 4
            try:
                sdr.spektrum(daten)
            except Exception as e:                 # Anzeige darf die Aufnahme nie stören
                print("Wasserfall:", repr(e))
    return schreiben


async def breite_pruefen(sdr, weiter, empf):
    """Misst, ob SDRconnect das breite Rohsignal wirklich so schnell liefert."""
    await sdr.senden("iq_stream_enable", "true")
    try:
        t0 = time.monotonic()
        while not sdr.roh_frames and time.monotonic() - t0 < 6 and weiter() and not empf.done():
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.7)
        n0, t0 = sdr.roh_frames, time.monotonic()
        while time.monotonic() - t0 < 3 and weiter() and not empf.done():
            await asyncio.sleep(0.1)
        if empf.done():
            raise ConnectionError("Verbindung getrennt")
        ist = (sdr.roh_frames - n0) / max(time.monotonic() - t0, 0.1)
        print(f"Breites Rohsignal: gemessen {ist / 1e6:.3f} MS/s")
        return not weiter() or abs(ist / RATE_WEIT - 1) < 0.05
    finally:
        if not empf.done():
            await sdr.senden("iq_stream_enable", "false")
            await asyncio.sleep(0.3)
            sdr.roh_frames = 0


async def aufnehmen(ende, bahn, name, melden, stopp, ton_hook=None, frequenz=FREQUENZ_HZ, iq_hook=None, roh=True,
                    zweite=None):
    """Nimmt bis zum Zeitpunkt ende Ton (Doppler korrigiert) und IQ auf.

    bahn(t) -> (Elevation, Azimut, Frequenz); melden(art, wert) informiert das Fenster;
    stopp ist ein threading.Event. Verbindungsfehler führen zu neuen Versuchen, nie zum Abbruch.
    roh=False speichert nur den Ton, wenn der Platz auf der Festplatte knapp ist.
    zweite: weitere Frequenz in der Nähe, die gleichzeitig aufgenommen wird. Jede bekommt ihre eigene IQ-Datei.
    Liefert SDRconnect das breite Rohsignal nicht, geht es mit der ersten Frequenz allein weiter.
    """
    AUFNAHMEN.mkdir(exist_ok=True)
    stamm = f"{name}_{dt.datetime.now():%Y-%m-%d_%H%M%S}"
    datei, iq_datei = AUFNAHMEN / f"{stamm}_Ton.wav", AUFNAHMEN / f"{stamm}_IQ.wav"
    weit, iq2_datei, iq2 = bool(zweite and roh), None, None
    if weit:
        iq_datei, iq2_datei = (AUFNAHMEN / f"{stamm}_{round(f / 1000)}_IQ.wav" for f in (frequenz, zweite))
        iq2 = wave.open(str(iq2_datei), "wb")
        iq2.setparams((2, 2, ABTASTRATE, 0, "NONE", ""))
    roh_frames = verworfen = iq2_frames = 0
    spitze = frames = iq_frames = 0
    iq_zeit, luecken, fehler, beginn = 0.0, 0, [], None
    gefuellt = 0                                   # Werte Rohsignal, die in Lücken mit Stille aufgefüllt wurden
    wav, iq = wave.open(str(datei), "wb"), wave.open(str(iq_datei) if roh else io.BytesIO(), "wb")
    wav.setparams((1, 2, 48000, 0, "NONE", ""))
    iq.setparams((2, 2, ABTASTRATE, 0, "NONE", ""))

    def weiter():
        return jetzt() < ende and not stopp.is_set()

    try:
        while weiter():
            if stecker.weg:                        # es geht weiter, sobald er wieder steckt
                melden("status", AUSGESTECKT)
                await asyncio.sleep(0.3)
                continue
            sdr, iq_start, lief, trenner = None, None, False, None
            try:
                async with websockets.connect(ADRESSE, max_size=None, open_timeout=5) as ws:
                    sdr = SDR(ws)
                    sdr.rate = RATE_WEIT if weit else ABTASTRATE
                    mitte = (frequenz + zweite) // 2 if weit else frequenz - 50_000
                    empf = asyncio.create_task(sdr.empfangen())
                    try:
                        melden("status", "Stelle den Empfänger ein ...")
                        gesetzt = bahn(jetzt())[2]
                        fehler = await sdr.einrichten(gesetzt, mitte)
                        if weit and not ({"device_sample_rate", "device_center_frequency"} & set(fehler)):
                            weit = await breite_pruefen(sdr, weiter, empf)
                        elif weit:
                            weit = False
                        if sdr.rate != ABTASTRATE and not weit:
                            print("Nur eine Frequenz, das breite Rohsignal kommt nicht an")
                            sdr.rate = ABTASTRATE
                            fehler = await sdr.einrichten(gesetzt, frequenz - 50_000)
                        sdr.mitte = frequenz - 50_000
                        sdr.spek_mitte = frequenz
                        melden("einstellungen", fehler)
                        await empfaenger_melden(sdr, melden)
                        sdr.wav, sdr.iq_wav, sdr.ton_hook, sdr.iq_hook = wav, iq if roh else NICHTS, ton_hook, iq_hook
                        if beginn is None:
                            beginn = jetzt()
                            melden("begonnen", {"ton": datei, "iq": iq_datei if roh else None, "beginn": beginn})
                        else:                      # Lücke mit Stille füllen, sonst stimmen Uhrzeit und Doppler danach nicht
                            sdr.wav = sdr.iq_wav = None
                            while (s := (jetzt() - beginn).total_seconds()) - frames / 48000 > 0.05 and weiter():
                                n, m = round(s * 48000) - frames, round(s * ABTASTRATE) - iq_frames - gefuellt
                                n, m = min(n, 48000 * 5), min(max(m, 0), ABTASTRATE * 5)
                                await asyncio.to_thread(wav.writeframesraw, bytes(2 * n))
                                if roh:
                                    await asyncio.to_thread(iq.writeframesraw, bytes(4 * m))
                                    if weit:
                                        await asyncio.to_thread(iq2.writeframesraw, bytes(4 * m))
                                frames, gefuellt = frames + n, gefuellt + m
                            sdr.wav, sdr.iq_wav = wav, iq if roh else NICHTS
                        if weit:
                            trenner = sdr.trenner = Kanaltrenner(mitte, [
                                (frequenz - 50_000, schreiber(sdr, iq)), (zweite - 50_000, schreiber(None, iq2))])
                        await sdr.senden("audio_stream_enable", "true")
                        await sdr.senden("iq_stream_enable", "true")
                        iq_start, lief, kopf = time.monotonic(), True, time.monotonic()
                        melden("status", "AUFNAHME LÄUFT")
                        stand, seit = (0, 0), time.monotonic()
                        while weiter():
                            if empf.done():
                                raise ConnectionError("Verbindung getrennt")
                            if sdr.frames > stand[0] and sdr.iq_frames > stand[1]:
                                stand, seit = (sdr.frames, sdr.iq_frames), time.monotonic()
                            elif time.monotonic() - seit > 6:
                                raise ConnectionError("Es kommen keine Daten mehr von SDRconnect")
                            if time.monotonic() - kopf > 5:       # Länge im Dateikopf nachführen, falls der PC abstürzt
                                kopf = time.monotonic()
                                wav.writeframes(b"")
                                if roh and not weit:              # bei zwei Frequenzen macht das der Kanaltrenner
                                    iq.writeframes(b"")
                            await auftraege_erledigen(sdr, melden)
                            await sdr.uebersteuerung(melden)
                            f = bahn(jetzt())[2]
                            if abs(f - gesetzt) >= SCHRITT_HZ:
                                gesetzt = f
                                sdr.vfo = round(f)
                                await sdr.setzen("device_vfo_frequency", round(f))
                            melden("live", {"mhz": gesetzt / 1e6, "signal": sdr.werte.get("signal_power"),
                                            "snr": sdr.werte.get("signal_snr"),
                                            "uebersteuert": str(sdr.werte.get("overload")).lower() == "true",
                                            "ton_s": (frames + sdr.frames) / 48000,
                                            "iq_mb": (iq_frames + sdr.iq_frames) * 4 / 1e6 * (1 + weit), "beide": weit})
                            await rauschsperre.pause(sdr, 0.5, ton_hook is None)      # nie bei SSTV
                    finally:
                        if iq_start:
                            iq_zeit += seit - iq_start        # bis zu den letzten Daten, sonst stimmt die gemessene Rate nicht
                        if not empf.done():
                            try:
                                await rauschsperre.schluss(sdr)
                                await sdr.senden("iq_stream_enable", "false")
                                await sdr.senden("audio_stream_enable", "false")
                                if sdr.rate != ABTASTRATE:
                                    await sdr.setzen("device_sample_rate", ABTASTRATE)
                            except Exception:
                                pass
                        empf.cancel()
                        await asyncio.gather(empf, return_exceptions=True)
                        if trenner:
                            await asyncio.to_thread(trenner.schluss)
                            roh_frames, verworfen = roh_frames + sdr.roh_frames, verworfen + trenner.verworfen
                            iq2_frames += sdr.iq_frames
            except (Abbruch, OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as e:
                luecken += lief
                print("Verbindungsproblem:", repr(e))
                melden("status", str(e) if isinstance(e, Abbruch)
                       else "Keine Verbindung zu SDRconnect, versuche es weiter ...")
                if not isinstance(e, Abbruch):
                    melden("getrennt", None)
                await asyncio.sleep(2)
            finally:
                if sdr:
                    spitze = max(spitze, sdr.spitze)
                    frames += sdr.frames
                    iq_frames += sdr.iq_frames
    finally:
        wav.close()
        iq.close()
        if iq2:
            iq2.close()
            if iq2_frames < ABTASTRATE * 10:
                iq2_datei.unlink(missing_ok=True)
                iq2_datei = None
        rate = (ABTASTRATE if iq2_frames else iq_rate_pruefen(iq_datei, iq_frames, iq_zeit)) if iq_frames and roh else None
        if not frames:
            datei.unlink(missing_ok=True)
        if not iq_frames:
            iq_datei.unlink(missing_ok=True)
        ergebnis = {"ton": datei if frames else None, "ton_s": frames / 48000, "pegel": 100 * spitze / 32768,
                    "iq": iq_datei if iq_frames and roh else None, "iq_s": (iq_frames + gefuellt) / rate if rate else 0, "iq_rate": rate,
                    "iq2": iq2_datei, "verlust": (round(100 * max(0, 1 - (roh_frames - verworfen) / RATE_WEIT / iq_zeit), 2)
                                                  if roh_frames and iq_zeit > 5 else None),
                    "luecken": luecken, "fehler": fehler, "beginn": beginn}
        print("ERGEBNIS", ergebnis)
        melden("ergebnis", ergebnis)
