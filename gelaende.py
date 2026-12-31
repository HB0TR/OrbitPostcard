"""Bergprofil rund um den Standort aus dem Höhenmodell Copernicus DEM GLO-30.

Geladen werden ganze Kacheln von 1 x 1 Grad aus dem offenen Bestand bei Amazon (AWS Open Data), nie Daten
zu einem einzelnen Punkt. Der Anbieter sieht also nur, um welche Grad-Kachel es geht. Danach geht alles offline.

produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018
provided under COPERNICUS by the European Union and ESA; all rights reserved.
The organisations in charge of the Copernicus programme by law or by delegation do not incur any liability
for any use of the Copernicus WorldDEM-30.
"""
import math
import os
import struct
import urllib.error
import urllib.request
import zlib
from pathlib import Path

import numpy as np

URL = "https://copernicus-dem-30m.s3.amazonaws.com/{0}/{0}.tif"
ERDE_M = 6_371_000
FUNK_M = ERDE_M * 4 / 3       # die Lufthülle biegt Funkwellen leicht mit der Erdkrümmung
ANTENNE_M = 5                 # angenommene Höhe der Antenne über dem Boden
WEIT_M = 100_000              # so weit wird gerechnet, soweit Kacheln da sind
RICHTUNGEN = 720              # ein Wert je halbes Grad
EINHEIT_M = 0.5               # gespeichert wird in halben Metern


class Fehler(Exception):
    """Fehler mit verständlicher Meldung."""


def kachel_name(b, l):
    return (f"Copernicus_DSM_COG_10_{'N' if b >= 0 else 'S'}{abs(b):02d}_00_"
            f"{'E' if l >= 0 else 'W'}{abs(l):03d}_00_DEM")


def noetig(breite, laenge):
    """Kacheln rund um den Punkt: [(Süd, West, Stufe)]. Die eigene in voller Auflösung, die Nachbarn mit 60 m."""
    b0, l0 = math.floor(breite), math.floor(laenge)
    return [(b0, l0, 0)] + [(b, (l0 + dl + 180) % 360 - 180, 1) for b in (b0 - 1, b0, b0 + 1) for dl in (-1, 0, 1)
                            if (b != b0 or dl) and -90 <= b < 90]


# ------------------------------------------------------------------ Laden
def _holen(url, von, bis, fortschritt=lambda n: None):
    """Lädt die Bytes von..bis (ohne bis). Gibt None zurück, wenn es die Datei nicht gibt."""
    req = urllib.request.Request(url, headers={"Range": f"bytes={von}-{bis - 1}", "User-Agent": "OrbitPostcard"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            if r.status != 206:
                raise Fehler("Der Server liefert keine Teilstücke.")
            teile, n = [], 0
            while teil := r.read(262_144):
                teile.append(teil)
                n += len(teil)
                fortschritt(n)
            return b"".join(teile)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _verzeichnis(kopf):
    """Liest die Bildverzeichnisse (IFD) am Anfang der TIFF-Datei: volle Auflösung, dann die Verkleinerungen."""
    if kopf[:4] != b"II*\0":
        raise Fehler("Unbekanntes Format der Geländedaten.")
    lang, form = {3: 2, 4: 4}, {3: "H", 4: "I"}
    pos, alle = struct.unpack_from("<I", kopf, 4)[0], []
    while pos:
        anzahl, werte = struct.unpack_from("<H", kopf, pos)[0], {}
        for i in range(anzahl):
            p = pos + 2 + 12 * i
            marke, typ, n = struct.unpack_from("<HHI", kopf, p)
            if typ in lang:
                ort = p + 8 if lang[typ] * n <= 4 else struct.unpack_from("<I", kopf, p + 8)[0]
                werte[marke] = struct.unpack_from(f"<{n}{form[typ]}", kopf, ort)
        alle.append({"breit": werte[256][0], "hoch": werte[257][0], "kb": werte[322][0], "kh": werte[323][0],
                     "ab": werte[324], "laenge": werte[325],
                     "gut": (werte[258], werte[259][0], werte.get(317, (1,))[0], werte.get(339, (1,))[0])
                     == ((32,), 8, 3, 3)})
        pos = struct.unpack_from("<I", kopf, pos + 2 + 12 * anzahl)[0]
    return alle


def _entpacken(roh, kb, kh):
    """Deflate, dann der TIFF-Prädiktor 3: Bytes nach Stellenwert sortiert und als Differenzen gespeichert."""
    b = np.frombuffer(zlib.decompress(roh), np.uint8).reshape(kh, kb * 4)
    b = np.cumsum(b, axis=1, dtype=np.uint8).reshape(kh, 4, kb)
    return np.ascontiguousarray(b.transpose(0, 2, 1)).view(">f4")[:, :, 0]


def kachel_laden(name, stufe, ziel, fortschritt=lambda n, von: None):
    """Lädt eine Kachel und legt sie als ziel (.npy) ab. Fehlt sie beim Anbieter (Meer), wird sie leer gespeichert."""
    url = URL.format(name)
    kopf = _holen(url, 0, 65_536)
    if kopf is None:
        bild = np.zeros((0, 0), np.int16)
    else:
        v = _verzeichnis(kopf)[stufe]
        if not v["gut"]:
            raise Fehler("Unbekanntes Format der Geländedaten.")
        von, bis = min(v["ab"]), max(a + n for a, n in zip(v["ab"], v["laenge"]))
        roh = _holen(url, von, bis, lambda n: fortschritt(n, bis - von))
        if roh is None or len(roh) != bis - von:
            raise Fehler("Die Geländedaten kamen unvollständig an.")
        kb, kh, spalten = v["kb"], v["kh"], math.ceil(v["breit"] / v["kb"])
        bild = np.zeros((math.ceil(v["hoch"] / kh) * kh, spalten * kb), np.int16)
        for i, (a, n) in enumerate(zip(v["ab"], v["laenge"])):
            if n:
                z, s = i // spalten * kh, i % spalten * kb
                hoehe = np.nan_to_num(_entpacken(roh[a - von:a - von + n], kb, kh).astype(np.float32), nan=0.0)
                bild[z:z + kh, s:s + kb] = np.clip(np.round(hoehe / EINHEIT_M), -2000, 32767)
        bild = bild[:v["hoch"], :v["breit"]]
    zwischen = ziel.with_name(f"{ziel.stem}.{os.getpid()}.tmp")
    with open(zwischen, "wb") as f:                # erst fertig, dann am richtigen Ort
        np.save(f, bild)
    os.replace(zwischen, ziel)


def pfad(ordner, b, l, stufe):
    return Path(ordner) / f"{kachel_name(b, l)}_{stufe}.npy"


def fehlende(ordner, breite, laenge):
    return [k for k in noetig(breite, laenge) if not pfad(ordner, *k).exists()]


def laden(ordner, breite, laenge, melden=lambda prozent: None):
    """Lädt, was für den Punkt noch fehlt. Schon geladene Kacheln bleiben, auch nach einem Abbruch."""
    Path(ordner).mkdir(parents=True, exist_ok=True)
    liste = fehlende(ordner, breite, laenge)
    gewicht = [4 if k[2] == 0 else 1 for k in liste]
    for i, (b, l, stufe) in enumerate(liste):
        def fortschritt(n, von, vor=sum(gewicht[:i]), g=gewicht[i]):
            melden(100 * (vor + g * n / von) / sum(gewicht))
        kachel_laden(kachel_name(b, l), stufe, pfad(ordner, b, l, stufe), fortschritt)


# ------------------------------------------------------------------ Rechnen
class Hoehen:
    """Höhe über Meer an beliebigen Punkten, aus den gespeicherten Kacheln."""

    def __init__(self, ordner, breite, laenge):
        self.kacheln = {}
        for b, l, stufe in noetig(breite, laenge):
            p = pfad(ordner, b, l, stufe)
            if p.exists():
                self.kacheln[b, l] = np.load(p, mmap_mode="r"), 2 ** stufe

    def an(self, breite, laenge):
        """Felder von Breiten und Längen -> Meter über Meer, NaN ausserhalb der Kacheln."""
        laenge = (laenge + 180) % 360 - 180
        kb, kl = np.floor(breite).astype(int), np.floor(laenge).astype(int)
        aus = np.full(breite.shape, np.nan, np.float32)
        for (b, l), (bild, f) in self.kacheln.items():
            m = (kb == b) & (kl == l)
            if not m.any():
                continue
            if not bild.size:                      # keine Kachel beim Anbieter: Meer
                aus[m] = 0
                continue
            h, w = bild.shape
            # Der Messpunkt oben links liegt genau auf der Ecke, bei Verkleinerungen in der Mitte des Blocks
            z = np.round(((b + 1 - breite[m]) * h * f - (f - 1) / 2) / f).astype(int)
            s = np.round(((laenge[m] - l) * w * f - (f - 1) / 2) / f).astype(int)
            aus[m] = bild[np.clip(z, 0, h - 1), np.clip(s, 0, w - 1)] * EINHEIT_M
        return aus


def profil(ordner, breite, laenge):
    """Höhenwinkel des Geländes je halbes Grad, von Nord im Uhrzeigersinn. Gibt (Höhe des Bodens, Winkel) zurück."""
    if any(k[2] == 0 for k in fehlende(ordner, breite, laenge)):
        raise Fehler("Die Geländedaten fehlen.")
    gelaende = Hoehen(ordner, breite, laenge)
    if not gelaende.kacheln[math.floor(breite), math.floor((laenge + 180) % 360 - 180)][0].size:
        raise Fehler("Für diesen Ort gibt es keine Geländedaten.")
    boden = float(gelaende.an(np.array([breite]), np.array([laenge]))[0])
    auge = boden + ANTENNE_M
    # näher als 100 m wären es eigene Mauern und Bäume, die das Modell nicht richtig kennt
    d = [100.0]
    while d[-1] < WEIT_M:
        d.append(d[-1] + max(20, d[-1] * 0.003))
    d = np.array(d)[None, :]
    strahlen = RICHTUNGEN * 2
    winkel = np.empty(strahlen, np.float32)
    phi, bogen = math.radians(breite), d / ERDE_M
    for i in range(0, strahlen, 90):
        az = np.radians(np.arange(i, i + 90) * 360 / strahlen)[:, None]
        b = np.arcsin(math.sin(phi) * np.cos(bogen) + math.cos(phi) * np.sin(bogen) * np.cos(az))
        l = np.arctan2(np.sin(az) * np.sin(bogen) * math.cos(phi), np.cos(bogen) - math.sin(phi) * np.sin(b))
        h = gelaende.an(np.degrees(b), laenge + np.degrees(l))
        winkel[i:i + 90] = np.nanmax(np.degrees(np.arctan((h - auge - d * d / (2 * FUNK_M)) / d)), axis=1)
    # drei benachbarte Strahlen je Wert, damit schmale Gipfel nicht durchs Raster fallen
    dicht = np.maximum(winkel, np.maximum(np.roll(winkel, 1), np.roll(winkel, -1)))[::2]
    return boden, np.round(dicht, 2).tolist()


def winkel_bei(grad, az):
    """Geländewinkel in Richtung az (Zahl oder Feld), zwischen den Stützwerten linear."""
    n = len(grad)
    return np.interp(np.asarray(az, float) % 360, np.arange(n + 1) * 360 / n, [*grad, grad[0]])
