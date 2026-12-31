"""Dekoder für SSTV im Modus Robot 36 (Farbe), nur mit numpy.

Sucht in einer WAV-Datei alle Bilder, gleicht die Zeilenlänge ab (keine schrägen Bilder)
und speichert jedes Bild als PNG.
"""
import struct
import wave
import zlib
from pathlib import Path

import numpy as np

FS = 12000                 # interne Abtastrate (komplex, um MITTE verschoben)
MITTE = 1750.0
ZEILEN, BREITE = 240, 320
ZEILE_S = 0.150            # 9 ms Sync, 3 ms Pause, 88 ms Y, 4,5+1,5 ms Trenner, 44 ms Farbe
SCHWELLE = 0.22            # Mindestgüte; reines Rauschen liegt bei etwa 0,07


def wav_lesen(datei):
    with wave.open(str(datei), "rb") as w:
        k, breite, fs, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        roh = w.readframes(n)
    if breite == 1:
        x = np.frombuffer(roh, np.uint8).astype(np.float32) - 128
    elif breite == 2:
        x = np.frombuffer(roh, "<i2").astype(np.float32)
    elif breite == 3:
        b = np.frombuffer(roh[:len(roh) // 3 * 3], np.uint8).reshape(-1, 3)
        x = (b[:, 0].astype(np.int32) | b[:, 1].astype(np.int32) << 8 | b[:, 2].astype(np.int8).astype(np.int32) << 16)
        x = x.astype(np.float32)
    else:
        x = np.frombuffer(roh, "<i4").astype(np.float32)
    x = x[:len(x) // k * k].reshape(-1, k)[:, 0]
    if fs < 6000:
        raise ValueError("Die Tondatei hat eine zu tiefe Abtastrate.")
    return x, fs


def basisband(x, fs, fortschritt=lambda p: None):
    """Reelles Tonsignal -> analytisches Signal 950..2550 Hz, um MITTE verschoben, mit FS Hz."""
    rand, nutz = fs // 2, fs * 8                 # 0,5 s Rand je Seite, 8 s Nutzteil
    n = nutz + 2 * rand
    m = n * FS // fs
    f = np.fft.fftfreq(n, 1 / fs)
    maske = np.clip((f - 900) / 100, 0, 1) * np.clip((2650 - f) / 100, 0, 1)
    schieb = round(MITTE * n / fs)
    aus = []
    x = np.concatenate([np.zeros(rand, np.float32), x, np.zeros(rand + nutz, np.float32)])
    starts = range(0, len(x) - n + 1, nutz)
    for i, a in enumerate(starts):
        X = np.roll(np.fft.fft(x[a:a + n]) * maske, -schieb)
        h = m // 2
        y = np.fft.ifft(np.concatenate([X[:h], X[-(m - h):]])) * (m / n)
        # Phase der Verschiebung über die Blöcke fortführen
        y *= np.exp(-2j * np.pi * MITTE * (a / fs))
        aus.append(y[FS // 2:FS // 2 + FS * 8].astype(np.complex64))
        fortschritt(0.5 * (i + 1) / len(starts))
    return np.concatenate(aus)


def _mittel(x, n):
    """Gleitender Mittelwert, zentriert, gleiche Länge."""
    c = np.concatenate([[0], np.cumsum(x, dtype=np.complex128 if np.iscomplexobj(x) else np.float64)])
    i = np.arange(len(x))
    a, b = np.clip(i - n // 2, 0, len(x)), np.clip(i - n // 2 + n, 0, len(x))
    return (c[b] - c[a]) / n


def tonanteil(z, leistung, freq, dauer):
    """Anteil (0..1) der Leistung, der im Fenster dauer als reiner Ton freq vorliegt."""
    n = max(1, round(dauer * FS))
    t = np.arange(len(z)) / FS
    ton = np.abs(_mittel(z * np.exp(-2j * np.pi * (freq - MITTE) * t), n)) ** 2
    return (ton / (_mittel(leistung, n) + 1e-9 + 1e-4 * leistung.mean())).astype(np.float32)


VIS = [(1900, .300), (1200, .010), (1900, .300), (1200, .030)] + \
      [(1100 if b else 1300, .030) for b in (0, 0, 0, 1, 0, 0, 0, 1)] + [(1200, .030)]


def vis_suchen(z, leistung, um, spanne):
    """Sucht den Vorspann (Kennung Robot 36). Gibt (Bildbeginn in s, Güte) zurück."""
    laenge = sum(d for _, d in VIS)
    a = max(0, int((um - spanne - laenge) * FS))
    b = min(len(z), int((um + spanne + 0.1) * FS))
    if b - a < laenge * FS + 10:
        return um, 0.0
    zz, ll = z[a:b], leistung[a:b]
    n = len(zz) - int(laenge * FS) - 1
    summe, t = np.zeros(n), 0.0
    for freq, d in VIS:
        teile = max(1, round(d / .030))
        an = tonanteil(zz, ll, freq, d / teile)
        for k in range(teile):
            mitte = int((t + (k + .5) * d / teile) * FS)
            summe += an[mitte:mitte + n] * (d / teile if d < .3 else d / teile * .3)
        t += d
    summe /= sum(d if d < .3 else d * .3 for _, d in VIS)
    i = int(np.argmax(summe))
    return (a + i) / FS + laenge, float(summe[i])


def bilder_finden(sync):
    """Sucht Bildanfänge über das regelmässige Zeilenmuster. Liste (Beginn, Güte, vollständig, erste Zeile)."""
    schritt = FS // 1000
    s = sync[:len(sync) // schritt * schritt].reshape(-1, schritt).max(axis=1)
    p = round(ZEILE_S * 1000)
    vor = ZEILEN * p
    s = np.concatenate([np.zeros(vor), s, np.zeros(vor + p - len(s) % p)])
    s = s[:len(s) // p * p].reshape(-1, p)
    c = np.concatenate([np.zeros((1, p)), np.cumsum(s, axis=0)])
    guete = ((c[ZEILEN:] - c[:-ZEILEN]) / ZEILEN).ravel()
    grund = float(np.median(guete[vor:-vor])) if len(guete) > 2 * vor else 0.1
    gefunden, g = [], guete.copy()
    sperre = int(ZEILEN * p * 0.95)
    while True:
        i = int(np.argmax(g))
        if g[i] < max(SCHWELLE, min(0.45, 1.5 * grund)):
            break
        # Fehlt ein Teil des Bildes, sind viele Anfänge gleich gut. Dann das Ende des Zeilenmusters nehmen.
        spalte = s[:, i % p]
        zeile = i // p
        stueck = np.convolve(spalte[max(0, zeile - ZEILEN):zeile + 2 * ZEILEN], np.ones(9) / 9, "same")
        an = np.flatnonzero(stueck > (grund + max(.45, float(np.percentile(stueck, 90)))) / 2)
        voll = len(an) >= 0.93 * ZEILEN
        beginn = i
        if len(an) and not voll:
            beginn = i + (max(0, zeile - ZEILEN) + int(an[-1]) - (ZEILEN - 1) - zeile) * p
        gefunden.append(((beginn - vor) / 1000 - 0.0045, float(g[i]), voll,
                         ((max(0, zeile - ZEILEN) + int(an[0]) - zeile) * p + i - vor) / 1000 if len(an) else None))
        g[max(0, i - sperre):i + sperre] = 0
    return sorted(gefunden)


def zeilen_abgleichen(sync, beginn):
    """Passt Beginn und Zeilenlänge an die einzelnen Sync-Impulse an."""
    k, pos, gew = [], [], []
    for i in range(ZEILEN):
        m = beginn + i * ZEILE_S + 0.0045
        a, b = int((m - .008) * FS), int((m + .008) * FS)
        if a < 0 or b > len(sync):
            continue
        j = int(np.argmax(sync[a:b]))
        if sync[a + j] > 0.45:
            k.append(i), pos.append((a + j) / FS - 0.0045), gew.append(float(sync[a + j]))
    if len(k) < 20:
        return beginn, ZEILE_S
    k, pos, gew = np.array(k, float), np.array(pos), np.array(gew)
    # robuster Startwert: Rest gegen Sollraster, dann Ausreisser schrittweise verwerfen
    null, laenge = float(np.median(pos - k * ZEILE_S)), ZEILE_S
    for grenze in (.006, .003, .0015, .0008):
        gut = np.abs(pos - (null + k * laenge)) < grenze
        if gut.sum() < 20 or np.ptp(k[gut]) < 40:
            break
        laenge, null = np.polyfit(k[gut], pos[gut], 1, w=gew[gut])
    if abs(laenge / ZEILE_S - 1) > 0.002:
        return beginn, ZEILE_S
    return float(null), float(laenge)


def bild_lesen(z, beginn, laenge):
    c = np.concatenate([[0], np.cumsum(z[1:] * np.conj(z[:-1]), dtype=np.complex128)])
    mass = laenge / ZEILE_S

    def werte(start, dauer, n, fenster):
        t = (beginn + np.arange(ZEILEN)[:, None] * laenge + (start + (np.arange(n) + .5) * dauer / n) * mass) * FS
        links = (beginn + np.arange(ZEILEN)[:, None] * laenge + start * mass) * FS + 1
        rechts = links + dauer * mass * FS - 3          # nie in den nächsten Abschnitt hineinlesen
        w = fenster * FS / 2
        t = np.clip(t, links + w, np.maximum(links + w, rechts - w))
        a = np.clip(np.round(t - w).astype(int), 0, len(c) - 1)
        b = np.clip(np.round(t + w).astype(int), 0, len(c) - 1)
        d = c[b] - c[a]
        return np.where(np.abs(d) > 0, np.angle(d) * FS / (2 * np.pi) + MITTE, 1500.0)

    y = np.clip((werte(.012, .088, BREITE, .0005) - 1500) / 800 * 255, 0, 255)
    trenner = werte(.1005, .0035, 1, .003)[:, 0]
    farbe = np.clip((werte(.106, .044, BREITE // 2, .0006) - 1500) / 800 * 255, 0, 255)
    farbe = np.repeat(farbe, 2, axis=1)
    # Trenner 1500 Hz = Rot-Anteil, 2300 Hz = Blau-Anteil: Mehrheit entscheidet über gerade/ungerade
    vorz = np.where(np.arange(ZEILEN) % 2 == 0, 1, -1)
    versatz = 0 if np.sum(vorz * np.clip(1900 - trenner, -400, 400)) >= 0 else 1
    cr = farbe[versatz::2]
    cb = farbe[1 - versatz::2]
    cr, cb = (np.repeat(a, 2, axis=0)[:ZEILEN] for a in (cr, cb))
    rgb = np.stack([y + 1.402 * (cr - 128),
                    y - .344136 * (cb - 128) - .714136 * (cr - 128),
                    y + 1.772 * (cb - 128)], axis=2)
    return np.clip(np.round(rgb), 0, 255).astype(np.uint8)


def png_schreiben(datei, rgb):
    h, b, _ = rgb.shape
    roh = b"".join(b"\0" + zeile.tobytes() for zeile in rgb)

    def teil(art, daten):
        return struct.pack(">I", len(daten)) + art + daten + struct.pack(">I", zlib.crc32(art + daten))
    Path(datei).write_bytes(b"\x89PNG\r\n\x1a\n" + teil(b"IHDR", struct.pack(">IIBBBBB", b, h, 8, 2, 0, 0, 0))
                            + teil(b"IDAT", zlib.compress(roh, 6)) + teil(b"IEND", b""))


class Live:
    """Dekodiert während der Aufnahme mit. Tonstücke kommen über ton(), schritt() liefert ein Bild."""

    def __init__(self, fs=48000):
        self.fs, self.puffer, self.gesamt = fs, np.zeros(0, np.float32), 0
        self.beginn, self.vis, self.letztes_ende = None, False, -1.0

    def ton(self, stueck):
        self.puffer = np.concatenate([self.puffer, np.asarray(stueck, np.float32)])[-self.fs * 48:]
        self.gesamt += len(stueck)

    def schritt(self):
        """Gibt None oder (rgb, zeilen, fertig) zurück."""
        jetzt = self.gesamt / self.fs
        n = len(self.puffer)
        if n < self.fs * 4:
            return None
        null = (self.gesamt - n) / self.fs           # Zeit des Pufferanfangs
        z = basisband(self.puffer, self.fs)[:n * FS // self.fs]
        leistung = np.abs(z) ** 2
        sync = tonanteil(z, leistung, 1200, .009)
        if self.beginn is None:
            # nur nach neuen Vorspännen suchen
            a = max(0.0, len(z) / FS - 6)
            t, v = vis_suchen(z, leistung, (a + len(z) / FS) / 2, (len(z) / FS - a) / 2)
            # Ist der Vorspann erst halb da, läge der Bildbeginn falsch. Dann den nächsten Schritt abwarten.
            if v > 0.5 and null + t > self.letztes_ende and t < len(z) / FS - 0.25:
                self.beginn, self.vis = null + t, True
            else:
                # ohne Vorspann: regelmässige Zeilen in den letzten 6 Sekunden?
                p, schritt = round(ZEILE_S * 1000), FS // 1000
                s = sync[:len(sync) // schritt * schritt].reshape(-1, schritt).max(axis=1)
                s = s[len(s) % p:].reshape(-1, p)
                spalte = int(np.argmax(s[-40:].mean(axis=0)))
                if s[-40:, spalte].mean() > 0.45 and s[-12:, spalte].mean() > 0.4:
                    glatt = np.convolve(s[:, spalte], np.ones(9) / 9, "same") > 0.35
                    i = len(glatt) - 5
                    while i > 0 and glatt[i - 1]:
                        i -= 1
                    t = null + ((len(sync) // schritt) % p + i * p + spalte) / 1000 - .0045
                    if t > self.letztes_ende:
                        self.beginn, self.vis = t, False
        if self.beginn is None:
            return None
        zeilen = int(min(ZEILEN, (jetzt - self.beginn - 0.1) / ZEILE_S))
        if zeilen < 4:
            return None
        b, laenge = zeilen_abgleichen(sync, self.beginn - null)
        rgb = bild_lesen(z, b, laenge)
        rgb[zeilen:] = 18
        fertig = zeilen >= ZEILEN
        if fertig:
            self.letztes_ende, self.beginn = self.beginn + ZEILEN * ZEILE_S - 1, None
        return rgb, zeilen, fertig


def dekodieren(datei, zielordner, fortschritt=lambda p: None):
    """Dekodiert alle Bilder. Gibt Liste von dicts (datei, sekunde, guete, vis) zurück."""
    x, fs = wav_lesen(datei)
    if len(x) < fs * 5:
        raise ValueError("Die Tondatei ist kürzer als 5 Sekunden.")
    z = basisband(x, fs, fortschritt)
    leistung = np.abs(z) ** 2
    sync = tonanteil(z, leistung, 1200, .009)
    fortschritt(0.7)
    ziel = Path(zielordner)
    ziel.mkdir(parents=True, exist_ok=True)
    ergebnis, stellen = [], bilder_finden(sync)
    for nr, (beginn, guete, voll, erste) in enumerate(stellen, 1):
        t, v = vis_suchen(z, leistung, beginn if voll or erste is None else erste, 3.0)
        if v > 0.5:
            beginn = t
        beginn, laenge = zeilen_abgleichen(sync, beginn)
        name = ziel / f"{Path(datei).stem}_Bild{nr}.png"
        png_schreiben(name, bild_lesen(z, beginn, laenge))
        ergebnis.append({"datei": name.name, "sekunde": round(max(0, beginn)), "guete": round(100 * min(1, guete)),
                         "vis": v > 0.5})
        fortschritt(0.7 + 0.3 * nr / len(stellen))
    fortschritt(1.0)
    return ergebnis


if __name__ == "__main__":
    import sys
    for b in dekodieren(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "."):
        print(b)
