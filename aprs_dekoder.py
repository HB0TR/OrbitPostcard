"""Dekoder für APRS / Packet Radio: AFSK 1200 Baud (Bell 202), AX.25, nur mit numpy."""
import re

import numpy as np

import aprs_werte

BAUD = 1200
TEIL = 4                       # Bitentscheidung mit einem Viertel der Abtastrate, also 10 Werte pro Bit
VERSTAERKUNG = (0.5, 1.0, 2.0)  # gleicht unterschiedlich laute Töne 1200/2200 Hz aus


def _crc_tabelle():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
        t.append(c)
    return t


CRC = _crc_tabelle()


def crc_ok(b):
    c = 0xFFFF
    for x in b:
        c = (c >> 8) ^ CRC[(c ^ x) & 255]
    return c == 0xF0B8


class _Bits:
    """Taktrückgewinnung, NRZI, HDLC-Rahmen."""

    def __init__(self, fertig, fs):
        self.schritt = BAUD * TEIL / fs
        self.fertig, self.phase, self.alt, self.alt_bit = fertig, 0.0, False, False
        self.reihe, self.byte, self.anz, self.rahmen, self.drin = 0, 0, 0, bytearray(), False

    def werte(self, zeichen):
        phase, alt, schritt = self.phase, self.alt, self.schritt
        for w in zeichen:
            if w != alt:
                alt = w
                phase += (0.5 - phase) * 0.35 if phase > 0 else 0      # Wechsel gehört in die Mitte
            phase += schritt
            if phase >= 1:
                phase -= 1
                self.bit(w)
        self.phase, self.alt = phase, alt

    def bit(self, w):
        b, self.alt_bit = w == self.alt_bit, w           # NRZI: gleich = 1, Wechsel = 0
        if b:
            self.reihe += 1
            if self.reihe >= 7:
                self.drin = False
                return
        else:
            n, self.reihe = self.reihe, 0
            if n == 6:                                    # Flagge 01111110
                if self.drin and len(self.rahmen) >= 17 and crc_ok(self.rahmen):
                    self.fertig(bytes(self.rahmen[:-2]))
                self.rahmen, self.byte, self.anz, self.drin = bytearray(), 0, 0, True
                return
            if n == 5:                                    # Füllbit weglassen
                return
        if self.drin:
            self.byte = self.byte >> 1 | (128 if b else 0)
            self.anz += 1
            if self.anz == 8:
                self.rahmen.append(self.byte)
                self.byte = self.anz = 0
                if len(self.rahmen) > 340:
                    self.drin = False


class Aprs:
    def __init__(self, fs=48000):
        self.fs, self.neu, self.letzte = fs, [], {}
        self.bits = [_Bits(self._rahmen, fs) for _ in VERSTAERKUNG]
        self.rest, self.n, self.zeit = np.zeros(0, np.float32), 0, 0.0

    def _rahmen(self, roh):
        if self.zeit - self.letzte.get(roh, -9) > 1.5:     # die drei Zweige finden oft dasselbe Paket
            p = paket(roh)
            if p:
                self.neu.append(p)
        self.letzte[roh] = self.zeit

    def ton(self, stueck):
        """Nimmt Ton entgegen und gibt die neuen Pakete zurück."""
        x = np.concatenate([self.rest, np.asarray(stueck, np.float32)])
        fenster = round(self.fs / BAUD)
        m = (len(x) - fenster) // TEIL * TEIL
        if m < TEIL:
            self.rest = x
            return []
        t = (self.n + np.arange(m + fenster)) / self.fs
        starke = []
        for f in (1200, 2200):
            c = np.concatenate([[0], np.cumsum(x[:m + fenster] * np.exp(-2j * np.pi * f * t))])
            starke.append(np.abs(c[fenster:fenster + m:TEIL] - c[:m:TEIL]))
        for g, b in zip(VERSTAERKUNG, self.bits):
            b.werte((starke[0] > g * starke[1]).tolist())
        self.rest, self.n = x[m:], (self.n + m) % (self.fs * 3600)
        self.zeit += m / self.fs
        neu, self.neu = self.neu, []
        return neu


# ------------------------------------------------------------------ Inhalt
def _ruf(b):
    name = "".join(chr(c >> 1) for c in b[:6]).strip()
    ssid = b[6] >> 1 & 15
    return name + (f"-{ssid}" if ssid else ""), bool(b[6] & 1), bool(b[6] & 128)


def paket(roh):
    adr, i = [], 0
    while i + 7 <= len(roh) and len(adr) < 10:
        a = _ruf(roh[i:i + 7])
        adr.append(a)
        i += 7
        if a[1]:
            break
    if len(adr) < 2 or not adr[-1][1] or not re.fullmatch(r"[A-Z0-9]{1,6}(-\d+)?", adr[1][0]):
        return None
    text = b""
    if len(roh) > i + 1 and roh[i] & 0xEF == 3:
        text = roh[i + 2:]
    lesbar = "".join(chr(c) if 32 <= c < 127 else "·" for c in text.rstrip(b"\r\n"))
    p = {"kopf": adr[1][0] + ">" + adr[0][0], "von": adr[1][0], "an": adr[0][0], "weg": ",".join(a[0] + ("*" if a[2] else "") for a in adr[2:]), "roh": lesbar,
         "rahmen": roh}
    try:
        s, ziel = text.decode("latin-1").rstrip("\r\n"), adr[0][0]
        m = re.match(r"\}([A-Z0-9]{2,6}(?:-\w{1,2})?)>([A-Z0-9-]+)[^:]*:(.*)", s, re.S)
        if m:                                      # aus dem Internet weitergeleitet: eigentliche Station zeigen
            p.update(ueber=p["von"], von=m[1], an=m[2])
            s, ziel = m[3], m[2]
        p.update(inhalt(s, ziel))
    except (ValueError, IndexError):
        pass
    p.setdefault("text", lesbar)
    return p


def _grad(s, stellen):
    return int(s[:stellen]) + float(s[stellen:].replace(" ", "5")) / 60


def _ort(s):
    """Position am Anfang von s: (Breite, Länge, Rest, Symbol) oder None."""
    m = re.match(r"(\d{4}\.[\d ]{2})([NS])(.)(\d{5}\.[\d ]{2})([EW])(.)", s)
    if m:
        return (_grad(m[1], 2) * (1 if m[2] == "N" else -1), _grad(m[4], 3) * (1 if m[5] == "E" else -1), s[19:], m[6])
    if len(s) >= 13 and re.match(r"[/\\A-Za-j][!-|]{8}", s):
        z = [ord(c) - 33 for c in s[1:9]]
        zahl = [((a * 91 + b) * 91 + c) * 91 + d for a, b, c, d in (z[:4], z[4:])]
        wind = ""
        if s[9] == "_" and "!" <= s[10] <= "z":    # Wetterstation: Richtung und Wind stecken in zwei Zeichen, in Knoten
            wind = f"{(ord(s[10]) - 33) * 4 or 360:03d}/{round((1.08 ** (ord(s[11]) - 33) - 1) * 1.15078):03d}"
        return 90 - zahl[0] / 380926, -180 + zahl[1] / 190463, wind + s[13:], s[9]
    return None


def _mic_e(s, ziel):
    z = (ziel.split("-")[0] + "      ")[:6]
    ziffer = "".join(str(ord(c) - 48) if c.isdigit() else str(ord(c) - 65) if "A" <= c <= "J" else
                     str(ord(c) - 80) if "P" <= c <= "Y" else "5" for c in z)
    breite = int(ziffer[:2]) + float(ziffer[2:4] + "." + ziffer[4:]) / 60
    if not z[3] >= "P":
        breite = -breite
    g = ord(s[1]) - 28 + (100 if z[4] >= "P" else 0)
    g = g - 80 if 180 <= g <= 189 else g - 190 if 190 <= g <= 199 else g
    minuten = (ord(s[2]) - 28) % 60 + (ord(s[3]) - 28) / 100
    laenge = (g + minuten / 60) * (-1 if z[5] >= "P" else 1)
    return breite, laenge, s[9:]


def _werte(o, art, sauber):
    """Position mit Wetterdaten (Symbol «_») oder Telemetrie im Kommentar."""
    d, rest = {"art": art, "breite": o[0], "laenge": o[1]}, o[2]
    if o[3] == "_":
        w, rest = aprs_werte.wetter(rest)
        if w:
            d["wetter"] = w
            if art == "Position":
                d["art"] = "Wetter"
            rest = re.sub(r"^/(?!A=)", "", rest)
    b, rest = aprs_werte.aus_text(rest)
    if b:
        d["bericht"] = b
    return {**d, "text": sauber(rest)}


def inhalt(s, ziel):
    if not s:
        return {"art": "leer", "text": ""}
    a = s[0]
    sauber = lambda t: "".join(c if 32 <= ord(c) < 127 or ord(c) > 160 else " " for c in t).strip()
    if a in "`'" and len(s) >= 9:
        b, l, rest = _mic_e(s, ziel)
        return _werte((b, l, re.sub(r"^[>\]`']?(.{3}\})?", "", rest), ""), "Position", sauber)
    if a in "!=":
        o = _ort(s[1:])
    elif a in "/@":
        o = _ort(s[8:])
    elif a == ";":
        o = _ort(s[18:])
        if o:
            return _werte(o, "Objekt " + s[1:10].strip(), sauber)
    elif a == ")" and (m := re.match(r"\)([^!_]{3,9})[!_]", s)):      # Item: wie ein Objekt, aber ohne Zeit
        o = _ort(s[m.end():])
        if o:
            return _werte(o, "Objekt " + m[1].strip(), sauber)
    elif a == ">":
        return {"art": "Status", "text": sauber(s[1:])}
    elif a == ":" and len(s) > 10 and s[10] == ":":
        if re.match(r"(PARM|UNIT|EQNS|BITS)\.", s[11:]):
            return {"art": "Telemetrie-Beschreibung", "text": sauber(s[11:]), "beschreibt": [s[1:10].strip(), s[11:]]}
        return {"art": "Nachricht an " + s[1:10].strip(), "text": sauber(s[11:])}
    elif a == "T":
        b = aprs_werte.bericht(s)
        return {"art": "Telemetrie", "text": sauber(s), **({"bericht": b} if b else {})}
    elif a == "_" and re.match(r"\d{8}", s[1:]):
        w, rest = aprs_werte.wetter(s[9:])
        return {"art": "Wetter" if w else "Daten", "text": sauber(rest if w else s), **({"wetter": w} if w else {})}
    else:
        o = None
    if a in "!=/@" and o:
        return _werte(o, "Position", sauber)
    return {"art": "Daten", "text": sauber(s)}
