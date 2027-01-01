"""Dekoder für ADS-B: Mode S Extended Squitter auf 1090 MHz, nur mit numpy.

Rohsignal mit 4 oder 2 Mio. Werten pro Sekunde. Bei 2 Mio. gehen Meldungen verloren, deren Pulse genau
zwischen zwei Abtastungen fallen. Bei 4 Mio. fängt eine zweite, versetzte Reihe diese auf. Bei 2 Mio.
helfen ein Entzerrer und gerechnete Zwischenwerte (geprüft mit einer Aufnahme vom RSP2).
"""
import math

import numpy as np

LANG = 16 + 224                 # Vorspann 8 µs und 112 Bit zu 1 µs, je zwei Werte pro µs
ZEICHEN = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ##### ###############0123456789######"
VERGESSEN = 60                  # nach so vielen Sekunden ohne Meldung verschwindet ein Flugzeug


def _reste():
    """Rest jedes einzelnen Bits bei der Prüfsumme. Die Summe (XOR) aller gesetzten Bits muss 0 ergeben."""
    r, aus = 1, []
    for _ in range(112):
        aus.append(r)
        r <<= 1
        if r & 0x1000000:
            r ^= 0x1FFF409
    return aus[::-1]


REST = _reste()
REST_BITS = np.array([[r >> i & 1 for i in range(23, -1, -1)] for r in REST], np.float32)
WERT = (1 << np.arange(23, -1, -1)).astype(np.int64)
FEHLERBIT = {r: i for i, r in enumerate(REST) if i >= 5}      # ein falsches Bit lässt sich so finden

PHASEN = (0, 0.25, 0.5, 0.75)    # bei 2 Mio.: zwischen den Abtastungen gerechnete Reihen
BLOCK, HALBE_LAENGE = 256, 16


def _entzerrer(leistung):
    """Filter gegen die schmale Bandbreite des Empfängers, je Reihe eines.

    Mit 2 Mio. lässt der RSP nur etwa 1,5 MHz durch, die Pulse von 0,5 µs verschmieren. Das Rauschen
    zeigt, wie stark jede Frequenz gedämpft ist, und das wird hier umgekehrt.
    """
    p = leistung.copy()
    p[[0, 1, 2, -2, -1]] = (p[3] + p[-3]) / 2               # Störspitze in der Mitte
    p = (p + np.roll(p[::-1], 1)) / 2                       # gleich auf beiden Seiten
    h = np.sqrt(p / max(np.median(p), 1e-30))
    f, aus = np.fft.fftfreq(BLOCK), []
    n = np.arange(-HALBE_LAENGE, HALBE_LAENGE)
    fenster = np.hanning(2 * HALBE_LAENGE + 2)[1:-1]
    for versatz in PHASEN:
        k = np.fft.ifft(h / (h * h + 0.01) * np.exp(2j * np.pi * f * versatz)).real
        aus.append((k[n % BLOCK] * fenster).astype(np.float32))
    return aus


class Adsb:
    """Sucht im Rohsignal nach Meldungen. signal() liefert Paare (Meldung als Zahl, Pegel in dB)."""

    def __init__(self, rate=4_000_000):
        self.fach = rate // 2_000_000                       # 1 oder 2 Reihen zu je 2 Mio. Werten
        self.rest, self.bekannt = np.zeros(0, np.complex64), set()
        self.impulse = 0                                    # kräftige kurze Signale, lesbar oder nicht
        self.rauschen, self.filter = None, _entzerrer(np.ones(BLOCK))

    def _anpassen(self, x):
        """Misst das Rauschen in den ruhigen Stücken und stellt den Entzerrer danach ein."""
        b = x[:len(x) // BLOCK * BLOCK].reshape(-1, BLOCK)[::8]
        spitze = np.abs(b).max(axis=1)
        b = b[spitze <= np.percentile(spitze, 50)]
        if len(b) < 100:
            return
        p = (np.abs(np.fft.fft(b * np.hanning(BLOCK).astype(np.float32), axis=1)) ** 2).mean(axis=0)
        self.rauschen = p if self.rauschen is None else 0.9 * self.rauschen + 0.1 * p
        self.filter = _entzerrer(self.rauschen)

    def signal(self, x):
        """x: komplexe Werte, auf Vollausschlag 1 bezogen, Mitte genau 1090 MHz."""
        x = np.concatenate([self.rest, x.astype(np.complex64)])
        x, ende = x[:len(x) // self.fach * self.fach], x[len(x) // self.fach * self.fach:]
        if len(x) < 4 * LANG * self.fach:
            self.rest = np.concatenate([x, ende])
            return []
        self.rest = np.concatenate([x[-LANG * self.fach:], ende])     # angefangene Meldungen gehen im nächsten Stück weiter
        x = x - x.mean()                                    # Störspitze genau in der Mitte
        gefunden = {}
        if self.fach == 1:
            self._anpassen(x)
            x = self._belebt(x)
            if len(x) < 2 * LANG:
                return []
            reihen = [np.abs(x)] + [np.abs(np.convolve(x, k, "same")) for k in self.filter]
        else:
            reihen = (np.abs(x[0::2] + x[1::2]) / 2, np.abs(x[1:-1:2] + x[2::2]) / 2)
        for m in reihen:
            for ort, zahl, pegel in self._suchen(m):
                alt = gefunden.get(zahl)
                if alt is None or pegel > alt[1]:
                    gefunden[zahl] = (ort, pegel)
        return [(z, p) for z, (_, p) in sorted(gefunden.items(), key=lambda e: e[1][0])]

    def _belebt(self, x):
        """Nur die Stücke mit mehr Leistung als das Rauschen. Eine lesbare Meldung liegt immer weit darüber."""
        n = 128
        p = (x.real ** 2 + x.imag ** 2)[:len(x) // n * n].reshape(-1, n).mean(axis=1)
        an = np.flatnonzero(p > 1.4 * np.median(p))
        stark = np.flatnonzero(p > 2 * np.median(p))
        self.impulse += int(np.count_nonzero(np.diff(stark) > 1)) + (len(stark) > 0)
        maske = np.zeros(len(p) + 1, bool)
        for d in range(-2, 4):                              # Rand dazu, auch für die Filter
            maske[np.clip(an + d, 0, len(p))] = True
        return x[np.repeat(maske, n)[:len(x)]]

    def _suchen(self, m):
        n = len(m) - LANG
        v = [m[i:n + i] for i in range(16)]
        hoch = (v[0] + v[2] + v[7] + v[9]) / 6
        # vier Pulse im Vorspann (0, 1, 3,5 und 4,5 µs), dazwischen Ruhe
        ja = (v[0] > v[1]) & (v[2] > v[1]) & (v[2] > v[3]) & (v[7] > v[8]) & (v[9] > v[8]) & (v[9] > v[10])
        for i in (4, 5, 11, 12, 13, 14):
            ja &= v[i] < hoch
        orte = np.flatnonzero(ja)
        if not len(orte):
            return
        # zuerst nur die fünf Bit mit der Art der Meldung, das spart fast alle Arbeit
        art = np.zeros(len(orte), np.int64)
        for i in range(5):
            art = art * 2 + (m[orte + 16 + 2 * i] > m[orte + 17 + 2 * i])
        orte = orte[(art == 17) | (art == 18)]
        for teil in range(0, len(orte), 4000):
            o = orte[teil:teil + 4000]
            d = m[o[:, None] + 16 + np.arange(224)]
            bits = d[:, 0::2] > d[:, 1::2]
            rest = (bits.astype(np.float32) @ REST_BITS).astype(np.int64) % 2 @ WERT
            for j in range(len(o)):
                r = int(rest[j])
                if r and r not in FEHLERBIT:
                    continue
                zahl = int.from_bytes(np.packbits(bits[j]).tobytes(), "big")
                if r:                                       # repariert wird nur bei schon bekannten Flugzeugen
                    zahl ^= 1 << (111 - FEHLERBIT[r])
                    if zahl >> 80 & 0xFFFFFF not in self.bekannt:
                        continue
                puls = np.maximum(d[j, 0::2], d[j, 1::2]).mean()
                yield int(o[j]), zahl, round(20 * math.log10(max(float(puls), 1e-9)), 1)


# ------------------------------------------------------------------ Inhalt
def _nl(b):
    """Anzahl der Längenzonen auf dieser Breite."""
    b = abs(b)
    if b >= 87:
        return 2 if b == 87 else 1
    if b < 1e-9:
        return 59
    a = 1 - (1 - math.cos(math.pi / 30)) / math.cos(math.radians(b)) ** 2
    return int(2 * math.pi / math.acos(a))


def ort_aus_paar(g, u, u_neuer):
    """Position aus einer geraden und einer ungeraden Meldung, (Breite, Länge) als Bruchteile."""
    j = math.floor(59 * g[0] - 60 * u[0] + 0.5)
    bg, bu = 6 * (j % 60 + g[0]), 360 / 59 * (j % 59 + u[0])
    bg, bu = (b - 360 if b >= 270 else b for b in (bg, bu))
    if _nl(bg) != _nl(bu):
        return None
    b, z, eigen = (bu, _nl(bu), u) if u_neuer else (bg, _nl(bg), g)
    n = max(z - (1 if u_neuer else 0), 1)
    m = math.floor(g[1] * (z - 1) - u[1] * z + 0.5)
    l = 360 / n * (m % n + eigen[1])
    return b, l - 360 if l >= 180 else l


def ort_nahe(c, ungerade, bezug, kreis=360):
    """Position aus einer einzigen Meldung, wenn ungefähr bekannt ist, wo das Flugzeug ist."""
    db = kreis / (59 if ungerade else 60)
    b = db * (math.floor(bezug[0] / db) + math.floor(0.5 + bezug[0] / db % 1 - c[0]) + c[0])
    dl = kreis / max(_nl(b) - (1 if ungerade else 0), 1)
    return b, dl * (math.floor(bezug[1] / dl) + math.floor(0.5 + bezug[1] / dl % 1 - c[1]) + c[1])


def km_grad(a, b):
    """Entfernung (km) und Richtung (Grad) von a nach b."""
    b0, l0, b1, l1 = (math.radians(x) for x in (*a, *b))
    d = math.acos(max(-1, min(1, math.sin(b0) * math.sin(b1) + math.cos(b0) * math.cos(b1) * math.cos(l1 - l0))))
    az = math.atan2(math.sin(l1 - l0) * math.cos(b1),
                    math.cos(b0) * math.sin(b1) - math.sin(b0) * math.cos(b1) * math.cos(l1 - l0))
    return d * 6371, math.degrees(az) % 360


def meldung(zahl):
    """Zerlegt eine Meldung von 112 Bit in ihre Angaben."""
    me = zahl >> 24 & (1 << 56) - 1
    feld = lambda ab, n: me >> (56 - ab - n) & (1 << n) - 1       # ab: erstes Bit, von 0 gezählt
    tc, aus = feld(0, 5), {"icao": f"{zahl >> 80 & 0xFFFFFF:06X}"}
    if 1 <= tc <= 4:
        ruf = "".join(ZEICHEN[feld(8 + 6 * i, 6)] for i in range(8)).strip()
        if ruf and "#" not in ruf:
            aus["ruf"] = ruf
        aus["art"] = {(4, 7): "Helikopter", (3, 1): "Segelflugzeug", (3, 2): "Ballon", (3, 4): "Ultraleicht",
                      (3, 6): "Drohne"}.get((tc, feld(5, 3)), "")
    elif 5 <= tc <= 8:
        aus.update(cpr=(feld(22, 17) / 131072, feld(39, 17) / 131072), ungerade=feld(21, 1), boden=True)
    elif 9 <= tc <= 18 or 20 <= tc <= 22:
        aus.update(cpr=(feld(22, 17) / 131072, feld(39, 17) / 131072), ungerade=feld(21, 1), boden=False)
        h = feld(8, 12)
        if tc >= 20:
            aus["hoehe_m"] = h
        elif h & 16:                                             # 25-Fuss-Schritte
            aus["hoehe_m"] = round((((h >> 5) << 4 | h & 15) * 25 - 1000) * 0.3048)
        if not any(aus["cpr"]):
            del aus["cpr"]
    elif tc == 19:
        st = feld(5, 3)
        if st in (1, 2):
            ew, ns = feld(14, 10), feld(25, 10)
            if ew and ns:
                f = 4 if st == 2 else 1
                x, y = (ew - 1) * f * (-1 if feld(13, 1) else 1), (ns - 1) * f * (-1 if feld(24, 1) else 1)
                aus.update(kmh=round(math.hypot(x, y) * 1.852), kurs=round(math.degrees(math.atan2(x, y))) % 360, luft=False)
        elif st in (3, 4):                                       # nur Steuerkurs und Geschwindigkeit in der Luft
            if feld(13, 1):
                aus.update(kurs=round(feld(14, 10) * 360 / 1024) % 360, luft=True)
            if feld(25, 10):
                aus.update(kmh=round((feld(25, 10) - 1) * (4 if st == 4 else 1) * 1.852), luft=True)
        if feld(37, 9):
            aus["steigen"] = round((feld(37, 9) - 1) * 64 * (-1 if feld(36, 1) else 1) * 0.00508, 1)      # m/s
    elif tc == 28 and feld(5, 3) == 1:
        c = feld(11, 13)
        b = lambda *i: sum((c >> (12 - n) & 1) << k for k, n in enumerate(i))
        aus["squawk"] = f"{b(1, 3, 5)}{b(7, 9, 11)}{b(0, 2, 4)}{b(8, 10, 12)}"
        aus["notfall"] = feld(8, 3) != 0
    return aus


class Himmel:
    """Führt Buch über alle gehörten Flugzeuge. Zeiten in Sekunden, standort als (Breite, Länge)."""

    def __init__(self, standort):
        self.standort, self.alle, self.meldungen = standort, {}, 0

    def neu(self, zahl, pegel, t):
        a = meldung(zahl)
        f = self.alle.setdefault(a["icao"], {"icao": a["icao"], "erst": t, "n": 0, "cpr": {}, "spur": []})
        f["n"] += 1
        f["zuletzt"], f["pegel"] = t, pegel
        self.meldungen += 1
        for k in ("ruf", "art", "hoehe_m", "kmh", "kurs", "luft", "steigen", "squawk", "notfall", "boden"):
            if k in a:
                f[k] = a[k]
        if a.get("hoehe_m") is not None:
            f["tief"], f["hoch"] = min(f.get("tief", 99999), a["hoehe_m"]), max(f.get("hoch", -999), a["hoehe_m"])
        if "cpr" in a:
            self._ort(f, a, t)
        return f

    def _ort(self, f, a, t):
        o, alt = None, f.get("ort") if t - f.get("ort_zeit", -999) < 60 else None
        if a["boden"]:
            o = ort_nahe(a["cpr"], a["ungerade"], alt or self.standort, 90)
        else:
            f["cpr"][a["ungerade"]] = (a["cpr"], t)
            if alt:
                o = ort_nahe(a["cpr"], a["ungerade"], alt)
            elif len(f["cpr"]) == 2 and abs(f["cpr"][0][1] - f["cpr"][1][1]) < 10:
                o = ort_aus_paar(f["cpr"][0][0], f["cpr"][1][0], a["ungerade"])
            else:
                # Eine Meldung allein ist nur bis auf eine Zone (rund 670 km) eindeutig. Weiter als 450 km
                # reicht der Funk nicht, darum stimmt der Ort, wenn er näher als 200 km ist. Sonst auf ein Paar warten.
                o = ort_nahe(a["cpr"], a["ungerade"], self.standort)
                if km_grad(self.standort, o)[0] > 200:
                    o = None
        if not o:
            return
        km, az = km_grad(self.standort, o)
        # unmöglich weit weg oder ein Sprung (über 1,5 km/s und 3 km): Paar verwerfen, neu beginnen
        if km > 600 or alt and km_grad(alt, o)[0] > 3 + 1.5 * (t - f["ort_zeit"]):
            f["cpr"] = {}
            f["sprung"] = f.get("sprung", 0) + 1
            if f["sprung"] >= 3:
                f.pop("ort", None)
                f["sprung"], f["spur"] = 0, []
            return
        f.update(ort=o, ort_zeit=t, km=round(km, 1), az=round(az) % 360, sprung=0, nah=min(km, f.get("nah", 9999)))
        if not f["spur"] or km_grad(f["spur"][-1], o)[0] > 0.5:
            f["spur"] = (f["spur"] + [o])[-120:]

    def aufraeumen(self, t):
        """Entfernt, was lange nicht mehr zu hören war, und gibt es zurück."""
        weg = [f for f in self.alle.values() if t - f["zuletzt"] > VERGESSEN]
        for f in weg:
            del self.alle[f["icao"]]
        return [f for f in weg if f["n"] > 1]

    def liste(self, t):
        """Für die Anzeige. Eine einzelne Meldung kann Zufall sein, darum erst ab zwei."""
        return [f for f in self.alle.values() if f["n"] > 1 and t - f["zuletzt"] <= VERGESSEN]
