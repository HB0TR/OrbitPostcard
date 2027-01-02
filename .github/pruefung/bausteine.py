"""Prüft die Dekoder und «Jetzt aktualisieren», ohne SDRplay und ohne SDRconnect.

Aufruf: bausteine.py PROGRAMMORDNER UPDATE_ZIP [BISHERIGER_ORDNER]
Mit dem bisherigen Ordner prüft es, ob die schon veröffentlichte Version die neue annimmt und einsetzt."""
import importlib.util
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
ordner, update = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
sys.path.insert(0, str(ordner))
import numpy as np

import adsb_dekoder
import aprs_dekoder
import sstv_dekoder


def sstv():
    with tempfile.TemporaryDirectory() as t:
        bilder = sstv_dekoder.dekodieren(ordner / "Beispiel_Testbild.wav", t)
        assert len(bilder) == 1 and bilder[0]["vis"] and bilder[0]["guete"] >= 90, bilder
        assert (Path(t) / bilder[0]["datei"]).stat().st_size > 50_000, "Bild ist fast leer"


def aprs():
    """Ein Paket als Ton erzeugen (AX.25, NRZI, 1200/2200 Hz) und wieder lesen."""
    ruf = lambda n, ssid, ende=0: bytes(ord(c) << 1 for c in n.ljust(6)) + bytes([0x60 | ssid << 1 | ende])
    roh = ruf("APRS", 0) + ruf("N0CALL", 7, 1) + b"\x03\xf0!4716.00N/01124.00E-Test"
    c = 0xFFFF
    for x in roh:
        c = c >> 8 ^ aprs_dekoder.CRC[(c ^ x) & 255]
    roh += (c ^ 0xFFFF).to_bytes(2, "little")
    bits, reihe = [], 0
    for b in (x >> i & 1 for x in roh for i in range(8)):
        bits.append(b)
        reihe = reihe + 1 if b else 0
        if reihe == 5:
            bits.append(0)
            reihe = 0
    flagge = [0, 1, 1, 1, 1, 1, 1, 0]
    ton, hoch = [], True
    for b in flagge * 40 + bits + flagge * 10:
        hoch = hoch if b else not hoch
        ton += [1200 if hoch else 2200] * 40
    signal = np.sin(2 * np.pi * np.cumsum(ton) / 48000) + np.random.default_rng(1).normal(0, 0.1, len(ton))
    pakete = aprs_dekoder.Aprs(48000).ton(signal)
    assert len(pakete) == 1, pakete
    p = pakete[0]
    assert p["von"] == "N0CALL-7" and abs(p["breite"] - 47.2667) < 0.001 and abs(p["laenge"] - 11.4) < 0.001, p


def adsb():
    """Bekannte Meldungen aus dem Lehrbuch «The 1090 MHz Riddle»."""
    m = adsb_dekoder.meldung(0x8D4840D6202CC371C32CE0576098)
    assert m["icao"] == "4840D6" and m["ruf"] == "KLM1023", m
    m = adsb_dekoder.meldung(0x8D485020994409940838175B284F)
    assert m["kmh"] == 295 and m["kurs"] == 183, m


def aktualisieren(bisher):
    """Die Prüfung und das Einsetzen macht immer die alte Version, darum läuft hier ihr Code."""
    spec = importlib.util.spec_from_file_location("alt_aktualisieren", bisher / "aktualisieren.py")
    alt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(alt)
    neu = re.search(r"_v(.+)\.pyw", next(ordner.glob("OrbitPostcard_v*.pyw")).name)[1]
    alt.ZIP_URL = update.as_uri()
    with tempfile.TemporaryDirectory() as t:
        ziel = Path(t) / "programm"
        shutil.copytree(bisher, ziel)
        (ziel / "standort.txt").write_text("JO62", encoding="utf-8")
        alte = next(ziel.glob("OrbitPostcard_v*.pyw")).name
        namen = alt.laden(neu, Path(t) / "ablage")
        alt.einsetzen(ziel, Path(t) / "ablage", namen, "bisher")
        assert [p.name for p in ziel.glob("OrbitPostcard_v*.pyw")] == [f"OrbitPostcard_v{neu}.pyw"]
        assert (ziel / "_OLD" / "bisher" / alte).exists() and (ziel / "standort.txt").read_text() == "JO62"
        assert (ziel / "fenster.html").read_bytes() == (ordner / "fenster.html").read_bytes()
    print("      ", alte, "nimmt", neu, "an")


proben = [("SSTV: Testbild dekodieren", sstv), ("APRS: Paket aus Ton lesen", aprs), ("ADS-B: Meldungen lesen", adsb)]
if len(sys.argv) > 3:
    proben.append(("Jetzt aktualisieren", lambda: aktualisieren(Path(sys.argv[3]).resolve())))
schlecht = 0
for name, probe in proben:
    try:
        probe()
        print("ok    ", name)
    except Exception as e:
        schlecht += 1
        print("FEHLER", name, repr(e))
sys.exit(bool(schlecht))
