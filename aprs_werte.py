"""Wetterdaten und Telemetrie aus APRS-Paketen. Die Feldlängen folgen der APRS Protocol Reference 1.0.1 mit ihren Nachträgen."""
import json
import re
import threading

MPH, ZOLL100 = 1.609344, 0.254                     # Meilen pro Stunde in km/h, Hundertstelzoll in mm
EINHEIT = {"volt": "V", "volts": "V", "pcnt": "%", "percent": "%", "deg c": "°C", "deg.c": "°C", "degc": "°C", "°c": "°C", "deg f": "°F",
           "none": "", "n/a": "", "-": ""}
_FELD = re.compile(r"([csgtrpPlL#])(-?[\d.]{2,3}|\.{3}| {3})|(h)(\d\d|\.\.|  )|(b)(\d{5}|\.{5}| {5})")


def wetter(s):
    """Liest die Messwerte am Anfang von s. Liefert (Werte, übriger Text) oder (None, s). Fehlende Felder bleiben weg."""
    roh, i = {}, 0
    m = re.match(r"(\d{3}|\.{3}| {3})/(\d{3}|\.{3}| {3})", s)
    if m:
        roh["c"], roh["wind"], i = m[1], m[2], 7
    if not re.match(r"[cgt]", s[i:]):              # ohne Böe und Temperatur ist es kein Wetterbericht
        return None, s
    while m := _FELD.match(s, i):
        k, v = next((a, b) for a, b in (m.group(1, 2), m.group(3, 4), m.group(5, 6)) if a)
        if len(v) != {"h": 2, "b": 5}.get(k, 3):
            break
        if k == "s" and "wind" not in roh:         # nur ohne Position steht der Wind im Feld s, sonst ist es Schnee
            k = "wind"
        roh[k], i = v, m.end()

    def zahl(k):
        try:
            return float(roh[k])
        except (KeyError, ValueError):             # Punkte oder Leerzeichen: nicht gemessen
            return None
    w = {}
    for ziel, k, faktor, stellen in (("wind", "wind", MPH, 0), ("boe", "g", MPH, 0), ("regen1", "r", ZOLL100, 1), ("regen24", "p", ZOLL100, 1),
                                     ("regen_tag", "P", ZOLL100, 1), ("schnee", "s", 2.54, 1), ("sonne", "L", 1, 0)):
        v = zahl(k)
        if v is not None and v >= 0:
            w[ziel] = round(v * faktor, stellen or None)
    if zahl("l") is not None:
        w["sonne"] = round(zahl("l")) + 1000
    if zahl("c") is not None and 0 < zahl("c") <= 360 and w.get("wind"):
        w["grad"] = round(zahl("c"))
    if zahl("t") is not None:
        w["temp"] = round((zahl("t") - 32) / 1.8, 1)
    if zahl("b"):
        w["druck"] = zahl("b") / 10
    if zahl("h") is not None and (zahl("h") or zahl("b") != 0):      # h00 heisst 100 %, mit b00000 zusammen fehlt der Fühler
        w["feuchte"] = round(zahl("h")) or 100
    return (w, s[i:]) if w else (None, s)


def _zahl(t):
    v = float(t)
    return v if abs(v) < 1e9 else None


def bericht(s):
    """T#005,199,000,255,073,123,01101001 oder None."""
    m = re.match(r"T#(\w+),? ?(.*)", s, re.S)
    if not m:
        return None
    teile = m[2].split(",")
    werte = []
    for t in teile[:5]:
        t = t.strip()
        if t and not re.fullmatch(r"-?(\d+\.?\d*|\.\d+)", t):
            break
        werte.append(_zahl(t) if t else None)
    if not any(v is not None for v in werte):
        return None
    bits = re.match(r"[01]{1,8}", teile[5].strip()) if len(teile) > 5 else None
    return {"nr": m[1], "werte": werte, "bits": bits[0] if bits else ""}


def aus_text(s):
    """Telemetrie im Kommentar: |ss1122334455bb| in Base91. Liefert (Bericht oder None, Text ohne sie)."""
    m = re.search(r"\|((?:[!-{]{2}){2,7})\|", s)
    if not m:
        return None, s
    z = [(ord(m[1][i]) - 33) * 91 + ord(m[1][i + 1]) - 33 for i in range(0, len(m[1]), 2)]
    bits = "".join(str(z[6] >> i & 1) for i in range(8)) if len(z) == 7 else ""
    return {"nr": str(z[0]), "werte": [float(v) for v in z[1:6]], "bits": bits}, s[:m.start()] + s[m.end():]


def _einheit(t):
    t = t.strip()
    try:
        t = t.encode("latin-1").decode("utf-8")    # «°» kommt als Latin-1 oder als UTF-8
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return EINHEIT.get(t.lower(), t)


class Beschreibungen:
    """Namen, Einheiten und Umrechnungen der Stationen. Sie kommen selten, darum merkt sie sich das Programm."""
    MAX = 500

    def __init__(self, datei=None):
        self.datei, self.sperre, self.alle = datei, threading.Lock(), {}
        try:
            alle = json.loads(datei.read_text(encoding="utf-8")) if datei else {}
            self.alle = {k: v for k, v in alle.items() if isinstance(v, dict)} if isinstance(alle, dict) else {}
        except (OSError, ValueError):
            pass

    def merken(self, station, text):
        """Nimmt PARM., UNIT., EQNS. oder BITS. entgegen. Liefert True, wenn sich etwas geändert hat."""
        art, teile = text[:4], text[5:].split(",")
        if art == "EQNS":
            try:
                neu = [float(t or 0) for t in teile[:15]]
            except ValueError:
                return False
            neu = neu[:len(neu) // 3 * 3]
            if not neu or not all(abs(v) < 1e9 for v in neu):
                return False
        elif art == "BITS":
            if not re.fullmatch(r"[01]{1,8}", teile[0].strip()):
                return False
            neu = [teile[0].strip(), ",".join(teile[1:]).strip()[:40]]
        else:
            neu = [(_einheit(t) if art == "UNIT" else t.strip())[:20] for t in teile[:13]]
        with self.sperre:
            d = self.alle.pop(station, {})
            anders = d.get(art) != neu
            self.alle[station] = {**d, art: neu}   # zuletzt gehörte ans Ende
            while len(self.alle) > self.MAX:
                self.alle.pop(next(iter(self.alle)))
            if anders and self.datei:
                try:
                    self.datei.parent.mkdir(parents=True, exist_ok=True)
                    zwischen = self.datei.with_suffix(".tmp")
                    zwischen.write_text(json.dumps(self.alle, ensure_ascii=False), encoding="utf-8")
                    zwischen.replace(self.datei)
                except OSError as e:
                    print("Telemetrie:", repr(e))
        return anders

    def rechnen(self, station, b):
        """Macht aus einem Bericht lesbare Werte: Kanäle [Name, Wert, Einheit], eingeschaltete Bits und was noch fehlt."""
        with self.sperre:
            d = dict(self.alle.get(station) or {})
        namen, einheiten, e = d.get("PARM") or [], d.get("UNIT") or [], d.get("EQNS")
        kanaele = []
        for i, v in enumerate(b["werte"]):
            if v is None or namen and not (i < len(namen) and namen[i]):       # unbenannte Kanäle braucht die Station nicht
                continue
            if e and i * 3 + 2 < len(e):
                v = e[i * 3] * v * v + e[i * 3 + 1] * v + e[i * 3 + 2]
            v = float(f"{v:.6g}")
            kanaele.append([namen[i] if namen else f"A{i + 1}", round(v, 3), einheiten[i] if e and i < len(einheiten) else ""])
        sinn, an = (d.get("BITS") or ["11111111"])[0], []
        for i, x in enumerate(b["bits"]):
            n = namen[5 + i] if 5 + i < len(namen) else ""
            if x == (sinn + "11111111")[i] and (n or not namen):
                zu = einheiten[5 + i] if 5 + i < len(einheiten) else ""
                an.append(f"{n or 'B' + str(i + 1)}{' (' + zu + ')' if zu else ''}")
        return {"kanaele": kanaele, "an": an, "bits": bool(b["bits"]) and (not namen or any(namen[5:])), "titel": (d.get("BITS") or ["", ""])[1],
                "fehlt": "namen" if not namen else "" if e else "umrechnung"}


def _z(v):
    return f"{v:g}".replace(".", ",")


def kurz(p):
    """Werte als Text für die Tabelle, ohne Wörter, damit er in jeder Sprache passt."""
    w, t, L = p.get("wetter") or {}, p.get("telemetrie"), []
    for k, e in (("temp", "°C"), ("feuchte", "%"), ("druck", "hPa"), ("wind", "km/h"), ("boe", "km/h max"), ("regen1", "mm/1h"), ("regen24", "mm/24h"),
                 ("regen_tag", "mm/00h"), ("schnee", "cm/24h"), ("sonne", "W/m²")):
        if k in w:
            L.append(f"{_z(w[k])} {e}" + (f" {w['grad']}°" if k == "wind" and "grad" in w else ""))
    if t:
        L += [f"{n} {_z(v)} {e}".strip() for n, v, e in t["kanaele"]] + [n for n in t["an"]]
    return "; ".join(L)
