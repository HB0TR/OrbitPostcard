"""Modul ADS-B: hört auf 1090 MHz die Positionsmeldungen der Flugzeuge.

Braucht viel mehr Bandbreite als SSTV und APRS und darum den Empfänger für sich allein. Eigene Einstellungen
für Antenne und Verstärkung (adsb.json), damit die Werte für die ISS unverändert bleiben.
"""
import asyncio
import csv
import datetime as dt
import json
import threading
import time
import traceback
import wave
from collections import deque

import numpy as np
import websockets

import adsb_dekoder
import adsblol
import iss_kern as kern

FREQUENZ_HZ = 1_090_000_000
RATEN = (4_000_000, 2_000_000)                 # zuerst die gute (lehnt SDRconnect 1.0.12 ab), sonst die sparsame
EINSTELLUNGEN = kern.ORDNER / "adsb.json"
wunsch = {"lna_state": "0"}                    # nur für dieses Modul
auto = True                                    # Verstärkung selbst regeln, sonst gilt der Schieber
auftraege = deque()                            # eigene Warteschlange: nichts davon darf in eine ISS-Aufnahme geraten
try:
    _alt = json.loads(EINSTELLUNGEN.read_text(encoding="utf-8"))
    wunsch.update({k: str(v) for k, v in _alt.items() if k in ("lna_state", "active_antenna")})
    auto = bool(_alt.get("auto", True))
except (OSError, ValueError, AttributeError):
    pass


def wuenschen(neu):
    """Antenne und Verstärkung für ADS-B merken und sofort einstellen. Eine gewählte Verstärkung schaltet Auto aus."""
    global auto
    if "lna_state" in neu:
        auto = False
    wunsch.update(neu)
    _merken()
    auftraege.extend(neu.items())


def automatik(an):
    """Verstärkung selbst regeln oder bei der jetzigen Stufe von Hand weiterfahren."""
    global auto
    auto = an
    _merken()
    auftraege.append(("lna_state", "0" if an else wunsch["lna_state"]))


_laufend = []                                  # der Dekoder, der gerade läuft


def standort_neu():
    """Der Standort hat während des Empfangs gewechselt: Entfernungen ab jetzt von dort."""
    for f in _laufend:
        f.himmel.standort = kern.PUNKT


def _merken():
    EINSTELLUNGEN.write_text(json.dumps({**wunsch, "auto": auto}), encoding="utf-8")


class AdsbFaden:
    """Dekodiert neben dem Empfang, führt die Liste der Flugzeuge und schreibt sie in eine Tabelle."""

    def __init__(self, zeigen, wasserfall=lambda zeile: None):
        self.wasserfall, self.wf_teile, self.wf_werte = wasserfall, None, 0
        self.gemeldet = 0.0
        self.anschlag = 0.0                     # wann das Rohsignal zuletzt am Anschlag war
        kern.AUFNAHMEN.mkdir(exist_ok=True)
        self.offen = []                         # noch nicht in der Tabelle, zum Beispiel weil Excel sie sperrt
        self.zeigen, self.stuecke, self.wartend, self.aus = zeigen, deque(), 0, False
        self.himmel = adsb_dekoder.Himmel(kern.PUNKT)
        _laufend[:] = [self]
        self.dekoder, self.rate, self.verworfen, self.werte = None, 0, 0, 0
        self.pro_s, self.zeiten = 0, deque()
        self.impulse = deque()                  # (Zeit, Anzahl) der letzten 5 s
        self.gesehen = set()                    # alle Flugzeuge seit dem Einschalten
        self.frueher, self.frueher_nr = {}, 0   # nicht mehr zu hören, aber seit dem Einschalten gesehen
        self.probe = None                       # die ersten 2 s Rohsignal zum Nachprüfen
        self.schloss = threading.Lock()
        self.faden = threading.Thread(target=self.lauf, daemon=True)
        self.faden.start()

    def neue_rate(self, rate):
        with self.schloss:
            self.stuecke.clear()
            self.dekoder, self.rate, self.wartend, self.verworfen = adsb_dekoder.Adsb(rate), rate, 0, 0
            if self.probe:
                self.probe[0].close()
            w = wave.open(str(kern.AUFNAHMEN / "ADS-B_letzte_IQ.wav"), "wb")
            w.setparams((2, 2, rate, 0, "NONE", ""))
            self.probe = [w, rate * 8]

    def iq(self, roh, _versatz=0):
        self.werte += len(roh) // 4
        with self.schloss:
            if self.wartend > self.rate * 4 * 3:          # über 3 s Rückstand: lieber auslassen als hinterherhinken
                self.verworfen += len(roh)
                return
            self.stuecke.append(roh)
            self.wartend += len(roh)

    def lauf(self):
        while True:
            ende = self.aus
            try:
                self.schritt()
            except Exception:
                traceback.print_exc()
            if ende:
                self.schreiben([f for f in self.himmel.alle.values() if f["n"] > 1])
                if self.probe:
                    self.probe[0].close()
                return
            time.sleep(0.25)

    def schritt(self):
        while True:
            with self.schloss:
                teile = []
                while self.stuecke and sum(map(len, teile)) < self.rate * 2:      # höchstens 0,5 s aufs Mal
                    teile.append(self.stuecke.popleft())
                roh, dekoder = b"".join(teile), self.dekoder
                self.wartend -= len(roh)
                if roh and self.probe[1] > 0:
                    self.probe[0].writeframesraw(roh[:self.probe[1]])
                    self.probe[1] -= len(roh)
            if not roh:
                break
            d = np.frombuffer(roh, "<i2").astype(np.float32) / 32768
            t = time.time()
            if np.count_nonzero(np.abs(d) > 0.98) > 20:
                self.anschlag = time.monotonic()
            x = d[0::2] + 1j * d[1::2]
            self._wasserfall(x)
            dekoder.impulse = 0
            funde = dekoder.signal(x)
            self.impulse.append((t, dekoder.impulse))
            sicher = []
            for zahl, pegel in funde:
                f = self.himmel.neu(zahl, pegel, t)
                self.zeiten.append(t)
                if f["n"] > 1:                              # erst dann sicher kein Zufall
                    dekoder.bekannt.add(int(f["icao"], 16))
                    self.gesehen.add(f["icao"])
                    sicher.append((zahl, pegel, f.get("ruf", "")))
            if self.wartend < self.rate * 4:                # über 1 s alt: nicht mehr weitergeben
                adsblol.senden(sicher, t)
            if time.monotonic() - self.gemeldet > 0.5:      # auch wenn der Computer kaum nachkommt
                self._stand()
        self._stand()

    def _stand(self):
        self.gemeldet = time.monotonic()
        t = time.time()
        weg = self.himmel.aufraeumen(t)
        self.schreiben(weg)
        self._merken_frueher(weg)
        liste = self.himmel.liste(t)
        while self.zeiten and t - self.zeiten[0] > 5:
            self.zeiten.popleft()
        while self.impulse and t - self.impulse[0][0] > 5:
            self.impulse.popleft()
        self.zeigen({"impulse": round(sum(n for _, n in self.impulse) / 5, 1), "pro_s": round(len(self.zeiten) / 5, 1), "gesehen": len(self.gesehen), "frueher_nr": self.frueher_nr,
                     "meldungen": self.himmel.meldungen, "rate": self.rate / 1e6,
                     "liste": [self._zeile(f, t) for f in sorted(liste, key=lambda f: f.get("km", 9999))]})

    def _merken_frueher(self, weg):
        """Hält fest, was nicht mehr zu hören ist. Kommt ein Flugzeug wieder, zählen beide Male zusammen."""
        for f in weg:
            alt = self.frueher.get(f["icao"], {})
            z = {k: f[k] for k in ("icao", "ruf", "art", "hoehe_m") if f.get(k) not in (None, "")}
            nah = min((x for x in (f.get("nah"), alt.get("nah")) if x is not None), default=None)
            z = {**{k: alt[k] for k in ("ruf", "art", "hoehe_m") if k in alt}, **z, "n": f["n"] + alt.get("n", 0),
                 "zuletzt": round(f["zuletzt"] * 1000)}
            if nah is not None:
                z["nah"] = round(nah, 1)
            self.frueher = {**self.frueher, f["icao"]: z}        # neues Wörterbuch, das Fenster liest nebenher
        self.frueher_nr += bool(weg)

    def frueher_liste(self):
        return sorted(self.frueher.values(), key=lambda z: -z["zuletzt"])

    def _wasserfall(self, x):
        """Zwei Zeilen pro Sekunde mit den Spitzenwerten. Ein Mittelwert würde Impulse von 0,1 ms verstecken."""
        n = 128
        p = np.abs(np.fft.fft(x[:len(x) // n * n].reshape(-1, n) * np.hanning(n).astype(np.float32), axis=1)) ** 2
        if not len(p):
            return
        spitze, mittel = p.max(axis=0), np.median(p[::16], axis=0)
        if self.wf_teile is not None:
            spitze, mittel = np.maximum(spitze, self.wf_teile[0]), (mittel + self.wf_teile[1]) / 2
        self.wf_teile, self.wf_werte = (spitze, mittel), self.wf_werte + len(x)
        if self.wf_werte < self.rate * 0.5:
            return
        self.wf_teile, self.wf_werte = None, 0
        mittel = np.maximum(mittel, np.median(mittel) / 30)       # die Ränder lässt der Empfänger kaum durch
        # Rauschen reicht etwa 12 dB über den mittleren Wert, was darüber liegt, leuchtet
        db = 10 * np.log10(np.fft.fftshift(spitze / (mittel + 1e-20)) + 1e-9)
        self.wasserfall(np.clip((db - 11) * 8 + 40, 0, 255).astype(np.uint8).tobytes().hex())

    @staticmethod
    def _zeile(f, t):
        z = {k: f[k] for k in ("icao", "ruf", "art", "hoehe_m", "kmh", "kurs", "luft", "steigen", "squawk", "notfall", "boden", "km", "az", "n", "pegel")
             if f.get(k) not in (None, "")}
        z["alter"] = round(t - f["zuletzt"])
        if "ort" in f:
            z["breite"], z["laenge"] = (round(x, 5) for x in f["ort"])
            z["spur"] = [[round(x, 4) for x in p] for p in f["spur"][-60:]]
        return z

    def schreiben(self, fertige):
        """Eine Zeile je Flugzeug, sobald es weg ist."""
        self.offen += fertige
        if self.offen:
            try:
                self._tabelle(self.offen)
                self.offen = []
            except OSError as e:
                print("ADS-B-Tabelle:", repr(e))

    @staticmethod
    def _tabelle(fertige):
        """Für Excel: Strichpunkt, UTF-8 mit Kennung."""
        datei = kern.AUFNAHMEN / f"ADS-B_{dt.datetime.now():%Y-%m-%d}.csv"
        neu = not datei.exists()
        zeit = lambda s: dt.datetime.fromtimestamp(s).strftime("%H:%M:%S")
        with open(datei, "a", encoding="utf-8-sig" if neu else "utf-8", newline="") as d:
            w = csv.writer(d, delimiter=";")
            if neu:
                w.writerow(["Zuerst/First", "Zuletzt/Last", "ICAO", "Rufzeichen/Callsign", "Art/Type", "Squawk",
                            "tiefste Höhe m/min alt", "höchste Höhe m/max alt", "km/h", "nächste km/closest", "Meldungen/Messages"])
            for f in fertige:
                w.writerow([zeit(f["erst"]), zeit(f["zuletzt"]), "'" + f["icao"], f.get("ruf", ""), f.get("art", ""),
                            f.get("squawk", ""), f.get("tief", ""), f.get("hoch", ""), f.get("kmh", ""),
                            str(round(f["nah"], 1)).replace(".", ",") if "nah" in f else "", f["n"]])

    def schluss(self):
        self.aus = True
        self.faden.join(5)
        adsblol.empfang(False)


async def hoeren(melden, stopp, faden, merken=lambda: None):
    """Stellt SDRconnect auf 1090 MHz und reicht das Rohsignal weiter, bis stopp gesetzt ist."""
    def weiter(art, wert):
        if art == "empfaenger":                 # stumm ist hier Absicht des Programms, nicht des Benutzers
            wert["audio_mute"] = kern.wunsch.get("audio_mute", "false")
        melden(art, wert)

    async with websockets.connect(kern.ADRESSE, max_size=None, open_timeout=5, close_timeout=1, compression=None) as ws:
        sdr = kern.SDR(ws)
        sdr.spektrum = lambda roh: None         # der Wasserfall gehört zur Frequenz der ISS
        empf = asyncio.create_task(sdr.empfangen())
        veraendert = haengt = False
        try:
            melden("status", "Stelle den Empfänger auf 1090 MHz ein ...")
            await sdr.senden("device_stream_enable", "true")
            await asyncio.sleep(2)
            if str(await sdr.lesen("can_control")).lower() == "false":
                raise kern.Abbruch("SDRconnect lässt keine Steuerung zu. Ist der SDRplay ausgewählt und frei?")
            # Bisherige Werte festhalten. Jede ISS-Aufnahme stellt sie beim Start wieder ein,
            # auch wenn hier die Verbindung abreisst.
            for name in ("active_antenna", "audio_mute"):
                wert = await sdr.lesen(name)
                if wert is not None and name not in kern.wunsch:
                    kern.wunsch[name] = str(wert).lower() if name == "audio_mute" else wert
            merken()
            veraendert = True
            await sdr.setzen("audio_mute", "true")          # sonst rauscht es nur
            await sdr.setzen("agc_enable", "false")
            auftraege.clear()                               # wunsch enthält schon alles
            for name, wert in wunsch.items():
                await sdr.setzen(name, "0" if name == "lna_state" and auto else wert)
            sdr.iq_hook = faden.iq
            for nr, rate in enumerate(RATEN):
                letzte = nr == len(RATEN) - 1
                if await _rate_pruefen(sdr, faden, rate, melden, stopp, empf, letzte):
                    break
            await kern.empfaenger_melden(sdr, weiter)
            melden("status", "ADS-B läuft")
            adsblol.empfang(True)
            seit, stand = time.monotonic(), faden.werte
            regler = {"stufe": None, "ruhig": time.monotonic(), "zu_stark": None}
            while not stopp.is_set() and not empf.done():
                if auftraege:
                    regler.update(stufe=None, ruhig=time.monotonic(), zu_stark=None)      # neue Wahl des Benutzers gilt
                    while auftraege:
                        await sdr.setzen(*auftraege.popleft())
                    await asyncio.sleep(0.4)
                    await kern.empfaenger_melden(sdr, weiter)
                await _verstaerkung(sdr, faden, regler, weiter)
                melden("live", {"mhz": FREQUENZ_HZ / 1e6, "signal": sdr.werte.get("signal_power"),
                                "snr": sdr.werte.get("signal_snr"), "ton_s": 0, "iq_mb": 0,
                                "uebersteuert": str(sdr.werte.get("overload")).lower() == "true"})
                if faden.werte != stand:
                    seit, stand = time.monotonic(), faden.werte
                elif time.monotonic() - seit > 6:
                    haengt = True
                    raise kern.Getrennt("Es kommen keine Daten mehr von SDRconnect")
                if faden.rate == RATEN[0] and faden.verworfen > faden.rate * 4:      # Computer kommt nicht nach
                    print("ADS-B: Rückstand, weiter mit", RATEN[-1])
                    await _rate_pruefen(sdr, faden, RATEN[-1], melden, stopp, empf, True)
                    melden("status", "ADS-B läuft")
                await asyncio.sleep(0.3)
            if empf.done() and not stopp.is_set():
                raise kern.Getrennt("Verbindung zu SDRconnect getrennt.")
        finally:
            if not empf.done() and not haengt:     # ein hängendes SDRconnect antwortet nicht, gleich neu verbinden
                try:
                    await sdr.senden("iq_stream_enable", "false")
                    if veraendert:
                        for name in ("active_antenna", "lna_state", "audio_mute"):
                            if name in kern.wunsch:
                                await sdr.setzen(name, kern.wunsch[name])
                        await sdr.setzen("device_sample_rate", kern.ABTASTRATE)
                        await asyncio.sleep(0.5)
                        await sdr.setzen("device_center_frequency", kern.MITTE_HZ)
                        await asyncio.sleep(0.3)
                        await sdr.setzen("device_vfo_frequency", kern.FREQUENZ_HZ)
                        await asyncio.sleep(0.3)
                        await kern.empfaenger_melden(sdr, melden)
                except Exception as e:
                    print("ADS-B, zurückstellen:", repr(e))
            empf.cancel()
            await asyncio.gather(empf, return_exceptions=True)


async def _verstaerkung(sdr, faden, regler, melden):
    """Auto: hohe Verstärkung, die nur bei Übersteuerung zurückgeht und nach 30 ruhigen Sekunden wieder steigt.

    Eine gewöhnliche AGC regelt auf den Mittelwert und merkt von Impulsen mit 0,1 ms nichts.
    """
    if not auto:
        return
    t, basis = time.monotonic(), 0
    stufe = basis if regler["stufe"] is None else regler["stufe"]
    if str(sdr.werte.get("overload")).lower() == "true" or t - faden.anschlag < 0.6:
        regler["ruhig"] = t
        regler["zu_stark"] = regler["zu_stark"] or t
        if t - regler["zu_stark"] < 1.5:
            return
        try:
            ende = int(float(sdr.werte.get("lna_state_max")))
        except (TypeError, ValueError):
            return
        neu = min(stufe + 1, ende)
    else:
        regler["zu_stark"] = None
        neu = stufe - 1 if stufe > basis and t - regler["ruhig"] > 30 else stufe
    if neu != stufe:
        print("ADS-B: Verstärkung auf Stufe", neu)
        regler.update(stufe=neu, ruhig=t, zu_stark=None)
        await sdr.setzen("lna_state", neu)
        await asyncio.sleep(0.4)
        await kern.empfaenger_melden(sdr, melden)


async def _rate_pruefen(sdr, faden, rate, melden, stopp, empf, letzte):
    """Stellt die Abtastrate ein und misst, ob das Rohsignal wirklich so schnell ankommt."""
    await sdr.senden("iq_stream_enable", "false")
    await sdr.setzen("device_sample_rate", rate)
    await asyncio.sleep(1.5)
    await sdr.setzen("device_center_frequency", FREQUENZ_HZ)
    await asyncio.sleep(0.3)
    await sdr.setzen("device_vfo_frequency", FREQUENZ_HZ)
    await asyncio.sleep(0.3)
    gemeldet = await sdr.lesen("device_sample_rate", 1)
    if not letzte and gemeldet is not None and str(gemeldet).split(".")[0] != str(rate):
        print(f"ADS-B: verlangt {rate / 1e6} MS/s, SDRconnect bleibt bei {gemeldet}")
        return False                            # abgelehnt, da muss nicht erst gemessen werden
    faden.neue_rate(rate)
    await sdr.senden("iq_stream_enable", "true")
    melden("status", f"Prüfe das Rohsignal mit {rate / 1e6:.0f} MHz Bandbreite ...")
    n0, t0 = faden.werte, time.monotonic()
    while faden.werte == n0 and time.monotonic() - t0 < 6 and not stopp.is_set() and not empf.done():
        await asyncio.sleep(0.1)                # manchmal dauert es, bis die ersten Daten kommen
    await asyncio.sleep(0.7)
    n0, t0 = faden.werte, time.monotonic()
    while time.monotonic() - t0 < 3 and not stopp.is_set() and not empf.done():
        await asyncio.sleep(0.1)
    ist = (faden.werte - n0) / max(time.monotonic() - t0, 0.1)
    print(f"ADS-B: verlangt {rate / 1e6} MS/s, gemeldet {await sdr.lesen('device_sample_rate', 1)}, gemessen {ist / 1e6:.3f} MS/s")
    if stopp.is_set() or abs(ist / rate - 1) < 0.03:
        return True
    if letzte:
        melden("einstellungen", [])
        raise kern.Abbruch(f"SDRconnect liefert das Rohsignal nicht schnell genug für ADS-B (gemessen {ist / 1e6:.2f} statt {rate / 1e6:.0f} MHz).")
    return False
