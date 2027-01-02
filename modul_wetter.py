"""Modul 4, Wettersatelliten: Bilder der russischen Meteor-M2-3 und M2-4 auf 137,9 MHz (LRPT, digital).

Die Aufnahme macht iss_kern.aufnehmen(), hier wird nur gerechnet und dekodiert. Das Dekodieren übernimmt SatDump
(https://www.satdump.org, GPL-3.0), das separat installiert wird und nicht Teil von OrbitPostcard ist.
"""
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np

import iss_kern as kern

FREQUENZ_HZ = 137_900_000
ERSATZ_HZ = 137_100_000                         # Ausweichfrequenz der beiden Satelliten
FREQUENZEN = {"137.9": FREQUENZ_HZ, "137.1": ERSATZ_HZ}
SATELLITEN = {"57166": "METEOR-M2-3", "59051": "METEOR-M2-4"}
BAHN_DATEI = kern.ORDNER / "wetter_bahndaten.txt"
ALTER_MAX = 2 * 86400                           # danach werden neue Bahndaten geholt
QUELLE = "https://celestrak.org/NORAD/elements/gp.php?CATNR={}&FORMAT=TLE"
ABLAGE_HZ = 50_000                              # aufnehmen() legt die Mitte 50 kHz unter die Sendefrequenz
PIPELINE = "meteor_m2-x_lrpt"
BILDER = (("msu_mr_rgb_AVHRR_221_False_Color_corrected.png", "farbe"),
          ("msu_mr_rgb_AVHRR_3a21_False_Color_corrected.png", "farbe"),
          ("MSU-MR-1.png", "kanal"), ("MSU-MR-2.png", "kanal"), ("MSU-MR-3.png", "kanal"), ("MSU-MR-4.png", "kanal"))
letzter_versuch = -1e9


# ------------------------------------------------------------------- Bahndaten
def _zerlegen(text):
    z = [x.strip() for x in text.splitlines()]
    sats = {}
    for nr, name in SATELLITEN.items():
        l1 = next((x for x in z if x.startswith("1 " + nr)), None)
        l2 = next((x for x in z if x.startswith("2 " + nr)), None)
        if l1 and l2:
            sats[nr] = kern.EarthSatellite(l1, l2, name, kern.TS)
    return sats


def bahndaten_laden():
    """Holt die Bahndaten beider Satelliten. Antwortet die Quelle nur für einen, bleibt der andere, wie er war."""
    global letzter_versuch
    letzter_versuch = time.monotonic()
    zeilen = {}
    alt = BAHN_DATEI.read_text(encoding="ascii") if BAHN_DATEI.exists() else ""
    for nr in SATELLITEN:
        zeilen[nr] = [x for x in alt.splitlines() if x.startswith(("1 " + nr, "2 " + nr))]
        try:
            req = urllib.request.Request(QUELLE.format(nr), headers={"User-Agent": "OrbitPostcard (+https://github.com/HB0TR/OrbitPostcard)"})
            with urllib.request.urlopen(req, timeout=20) as r:
                text = r.read(10_000).decode("ascii")
            if nr not in _zerlegen(text):
                raise ValueError("keine Bahndaten in der Antwort")
            zeilen[nr] = [x.strip() for x in text.splitlines() if x.startswith(("1 ", "2 "))]
        except Exception as e:
            print("Bahndaten", SATELLITEN[nr], repr(e))
    text = "\n".join(x for z in zeilen.values() for x in z)
    if not _zerlegen(text):
        raise kern.Abbruch("Bahndaten der Wettersatelliten konnten nicht geladen werden. CelesTrak antwortet nicht.")
    BAHN_DATEI.write_text(text + "\n", encoding="ascii")


def satelliten():
    alt = time.time() - BAHN_DATEI.stat().st_mtime if BAHN_DATEI.exists() else 1e9
    if alt > ALTER_MAX and time.monotonic() - letzter_versuch > kern.TLE_PAUSE:
        try:
            bahndaten_laden()
        except kern.Abbruch:
            if not BAHN_DATEI.exists():
                raise
    if not BAHN_DATEI.exists():
        raise kern.Abbruch("Noch keine Bahndaten der Wettersatelliten vorhanden.")
    return _zerlegen(BAHN_DATEI.read_text(encoding="ascii"))


def ueberfluege(stunden=24, min_el=None, sats=None):
    """Alle Überflüge nach Zeit: (Nummer, Name, auf, (Zeit, Elevation, Azimut) am höchsten Punkt, ab)."""
    liste = [(nr, sat.name, auf, hoch, ab) for nr, sat in (sats or satelliten()).items()
             for auf, hoch, ab in kern.ueberfluege(sat, stunden, min_el, 20)]      # bis 16 Minuten lang
    return sorted(liste, key=lambda x: x[2])


def stoert(auf, ab, iss, puffer_s=300):
    """True, wenn der Überflug einer ISS-Aufnahme in die Quere käme. Die ISS hat immer Vorrang."""
    return any(auf.timestamp() < b.timestamp() + puffer_s and ab.timestamp() > a.timestamp() - puffer_s
               for a, _, b in iss)


# ------------------------------------------------------------------- Dekodieren
def satdump_finden(pfad=None):
    """Das Kommandozeilenprogramm von SatDump oder None. pfad: vom Benutzer gewählter Ordner."""
    exe = "satdump.exe" if os.name == "nt" else "satdump"
    orte = [Path(pfad) / exe, Path(pfad) / "bin" / exe] if pfad else []
    for v in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if os.environ.get(v):
            orte += [Path(os.environ[v]) / "SatDump" / "bin" / exe, Path(os.environ[v]) / "SatDump" / exe,
                     Path(os.environ[v]) / "Programs" / "SatDump" / exe,
                     Path(os.environ[v]) / "Programs" / "SatDump" / "bin" / exe]
    gefunden = next((p for p in orte if p.is_file()), None) or shutil.which("satdump")
    return Path(gefunden) if gefunden else None


def dekodieren(iq_datei, ziel, satdump, melden=lambda art, wert: None, frist=900):
    """Macht aus dem Rohsignal oder den Satellitendaten (.cadu) Bilder.

    Ergebnis: {"satellit", "rahmen", "bilder": [(Datei, Art)], "fehler", "sauber", "daten"}. sauber: SatDump lief bis zum Ende.
    daten: die entschlüsselten Satellitendaten, aus ihnen entstehen dieselben Bilder nochmals.

    SatDump kann nach dem Speichern der Bilder noch abstürzen, darum zählt, was im Ordner liegt, nicht der Rückgabewert.
    """
    iq_datei, ziel = Path(iq_datei).resolve(), Path(ziel).resolve()
    ziel.mkdir(parents=True, exist_ok=True)
    if iq_datei.suffix == ".cadu":
        befehl = [str(satdump), PIPELINE, "cadu", str(iq_datei), str(ziel), "--fill_missing"]
    else:
        with wave.open(str(iq_datei)) as w:
            rate = w.getframerate()                 # gemessene Rate, steht nach der Aufnahme im Dateikopf
        befehl = [str(satdump), PIPELINE, "baseband", str(iq_datei), str(ziel), "--samplerate", str(rate),
                  "--baseband_format", "cs16", "--freq_shift", str(-ABLAGE_HZ), "--fill_missing"]
    extra = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name == "nt" else {}
    melden("status", "SatDump dekodiert das Bild ...")
    fehler = None
    with open(ziel / "satdump.log", "wb") as log:
        try:
            code = subprocess.run(befehl, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=frist,
                                  cwd=Path(satdump).parent, **extra).returncode
            if code:
                fehler = f"SatDump endete mit Code {code}"
        except subprocess.TimeoutExpired:
            fehler = "SatDump wurde nach zu langer Zeit beendet"
        except OSError as e:
            fehler = f"SatDump startet nicht: {e}"
    sauber = fehler is None
    cadu = iq_datei if iq_datei.suffix == ".cadu" else ziel / (PIPELINE + ".cadu")
    rahmen = cadu.stat().st_size // 1024 if cadu.exists() else 0
    ordner = ziel / "MSU-MR"
    bilder = [(ordner / n, art) for n, art in BILDER if (ordner / n).exists() and (ordner / n).stat().st_size > 1000]
    try:
        sat = json.loads((ziel / "dataset.json").read_text(encoding="utf-8")).get("satellite")
    except (OSError, ValueError):
        sat = None
    if not rahmen:
        sat = None                              # SatDump schreibt sonst «Unknown Meteor»
    if not bilder and not fehler:
        fehler = "Kein Bild, das Signal war zu schwach" if not rahmen else "Zu wenig Daten für ein Bild"
    return {"satellit": re.sub(r"[^\w .-]", "", sat) if sat else None, "rahmen": rahmen, "bilder": bilder, "fehler": fehler,
            "sauber": sauber, "daten": cadu if rahmen else None}


def messen(iq_datei, schritt_s=10):
    """Wie stark das Signal über dem Rauschen daneben liegt, in dB je schritt_s Sekunden. Störspitzen zählen nicht (Median)."""
    aus = []
    with wave.open(str(iq_datei)) as w:
        rate, n = w.getframerate(), 2048
        f = np.fft.fftshift(np.fft.fftfreq(n, 1 / rate))
        innen, aussen = abs(f - ABLAGE_HZ) < 30_000, (f < -25_000) & (f > -110_000)
        fenster = np.hanning(n).astype(np.float32)
        for i in range(0, w.getnframes() - rate, schritt_s * rate):
            w.setpos(i)                             # eine Sekunde genügt je Messpunkt
            d = np.frombuffer(w.readframes(rate), "<i2").astype(np.float32).view(np.complex64)
            p = (abs(np.fft.fft(d[:len(d) // n * n].reshape(-1, n) * fenster, axis=1)) ** 2).mean(axis=0)
            p = np.fft.fftshift(p)
            aus.append(round(float(10 * np.log10((np.median(p[innen]) + 1e-9) / (np.median(p[aussen]) + 1e-9))), 2))
    return aus
