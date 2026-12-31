"""Angaben zu einem Flugzeug aus dem Internet, frei und ohne Anmeldung.

Zuerst adsb.lol (Lizenz ODbL 1.0, ohne Schlüssel 500 Abfragen pro Tag). Was dort fehlt, ergänzt adsbdb.com.
Gefragt wird nur, wenn der Benutzer ein Flugzeug anklickt. Gesendet werden nur dessen ICAO-Nummer und Rufzeichen.
Ohne Internet fehlen diese Angaben, der Empfang läuft weiter.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.request

LOL = "https://api.adsb.lol/v2/hex/"
STRECKEN = "https://vrs-standing-data.adsb.lol/routes/"
ADSBDB = "https://api.adsbdb.com/v0/"
KENNUNG = {"User-Agent": "OrbitPostcard (+https://github.com/HB0TR/OrbitPostcard)"}
# adsb.lol nennt nur das Kürzel. Die häufigsten im Klartext, sonst fragt das Programm adsbdb.com.
TYPEN = {"A20N": "Airbus A320neo", "A21N": "Airbus A321neo", "A19N": "Airbus A319neo", "A318": "Airbus A318", "A319": "Airbus A319",
         "A320": "Airbus A320", "A321": "Airbus A321", "A332": "Airbus A330-200", "A333": "Airbus A330-300", "A339": "Airbus A330-900",
         "A343": "Airbus A340-300", "A346": "Airbus A340-600", "A359": "Airbus A350-900", "A35K": "Airbus A350-1000", "A388": "Airbus A380",
         "BCS1": "Airbus A220-100", "BCS3": "Airbus A220-300", "B737": "Boeing 737-700", "B738": "Boeing 737-800", "B739": "Boeing 737-900",
         "B38M": "Boeing 737 MAX 8", "B39M": "Boeing 737 MAX 9", "B744": "Boeing 747-400", "B748": "Boeing 747-8", "B752": "Boeing 757-200",
         "B763": "Boeing 767-300", "B772": "Boeing 777-200", "B77L": "Boeing 777-200LR", "B77W": "Boeing 777-300ER", "B788": "Boeing 787-8",
         "B789": "Boeing 787-9", "B78X": "Boeing 787-10", "E170": "Embraer E170", "E75L": "Embraer E175", "E190": "Embraer E190",
         "E195": "Embraer E195", "E290": "Embraer E190-E2", "E295": "Embraer E195-E2", "CRJ9": "Bombardier CRJ900", "AT76": "ATR 72-600",
         "DH8D": "De Havilland Dash 8-400", "PC12": "Pilatus PC-12", "PC24": "Pilatus PC-24"}
_sperre, _merk = threading.Lock(), {}           # Adresse -> (gültig bis, Antwort)


def _hole(adresse):
    """Antwort als dict, {} wenn unbekannt. Fehler im Netz gehen als OSError oder ValueError nach oben."""
    with _sperre:                               # nacheinander, die Dienste sind gratis
        bis, alt = _merk.get(adresse, (0, None))
        if time.time() < bis:
            return alt
        try:
            with urllib.request.urlopen(urllib.request.Request(adresse, headers=KENNUNG), timeout=8) as r:
                a = json.loads(r.read(500_000))
        except urllib.error.HTTPError as e:
            if e.code not in (400, 404):
                raise
            a = {}
        a = a if isinstance(a, dict) else {}
        if len(_merk) > 500:
            _merk.clear()
        _merk[adresse] = (time.time() + 6 * 3600, a)
        return a


def _text(d, *namen):
    for n in namen:
        d = d.get(n) if isinstance(d, dict) else None
    return str(d)[:80] if d else ""


def _lol(icao, ruf):
    """Was adsb.lol weiss: Kürzel, Kennzeichen und die übliche Strecke."""
    ac = _hole(LOL + icao.lower()).get("ac")
    f = ac[0] if isinstance(ac, list) and ac and isinstance(ac[0], dict) else {}
    kurz = _text(f, "t")
    a = {"typ": _text(f, "desc") or TYPEN.get(kurz, ""), "kurz": kurz, "kennzeichen": _text(f, "r"), "halter": _text(f, "ownOp")}
    if len(ruf) >= 4:
        orte = _hole(f"{STRECKEN}{ruf[:2]}/{ruf}.json").get("_airports")
        orte = [o for o in orte if isinstance(o, dict)] if isinstance(orte, list) else []
        if len(orte) >= 2:
            ort = lambda o: {"stadt": _text(o, "location"), "name": _text(o, "name"), "code": _text(o, "iata"), "land": _text(o, "countryiso2")}
            a |= {"von": ort(orte[0]), "nach": ort(orte[-1]), "ueber": [ort(o) for o in orte[1:-1]]}
    return a


def _adsbdb(icao, ruf):
    def frage(weg, feld):
        a = _hole(ADSBDB + weg).get("response")
        return (a.get(feld) or {}) if isinstance(a, dict) else {}
    f, s = frage("aircraft/" + icao, "aircraft"), frage("callsign/" + ruf, "flightroute") if len(ruf) >= 4 else {}
    ort = lambda w: {"stadt": _text(s, w, "municipality"), "name": _text(s, w, "name"), "code": _text(s, w, "iata_code"),
                     "land": _text(s, w, "country_iso_name")} if s.get(w) else None
    foto = _text(f, "url_photo")
    return {"typ": " ".join(x for x in (_text(f, "manufacturer"), _text(f, "type")) if x), "kennzeichen": _text(f, "registration"),
            "halter": _text(f, "registered_owner"), "airline": _text(s, "airline", "name"), "von": ort("origin"), "nach": ort("destination"),
            "foto": foto if foto.startswith("https://") else ""}


def suchen(icao, ruf=""):
    icao, ruf = icao.upper(), ruf.upper()
    if not re.fullmatch(r"[0-9A-F]{6}", icao) or not re.fullmatch(r"[0-9A-Z]{0,8}", ruf):
        raise ValueError("Ungültige Anfrage")
    teile, quellen, fehler = [], [], None
    for name, frage in (("adsb.lol", _lol), ("adsbdb.com", _adsbdb)):
        try:
            a = frage(icao, ruf)
        except (OSError, ValueError) as e:      # eine Quelle darf ausfallen
            print("Flugdaten,", name + ":", repr(e))
            fehler = e
            continue
        teile.append(a)
        if any(a.values()):
            quellen.append(name)
    if not teile:
        raise fehler
    erg = {"icao": icao, "ruf": ruf, "quellen": quellen}
    for k in ("typ", "kennzeichen", "halter", "airline", "foto", "kurz"):
        erg[k] = next((a[k] for a in teile if a.get(k)), "")
    erg["typ"] = erg["typ"] or erg.pop("kurz")
    s = next((a for a in teile if a.get("von") and a.get("nach")), {})
    return erg | {"von": s.get("von"), "nach": s.get("nach"), "ueber": s.get("ueber", [])}
