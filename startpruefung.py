"""Startprüfung: Ist alles bereit für den nächsten Überflug? Liest nur, was das Programm schon weiss, und spricht
den Empfänger nie an. Nur Internet und Uhr brauchen eine Abfrage, siehe Netz.

Jeder Punkt ist ein dict: id, stand (gut, hinweis, fehler, warte, aus), name, text, zeit (ms, steht im Text als {zeit})
und knopf [Beschriftung, Ziel]. Das Ziel ist ein Befehl an das Programm, seite:N oder eine Adresse im Internet."""
import datetime as dt
import email.utils
import os
import threading
import time
import urllib.error
import urllib.request

NETZ_URL = os.environ.get("ISS_NETZ_URL") or "https://github.com/"
UHR_HINWEIS_S, UHR_FEHLER_S = 5, 30


class Netz:
    """Fragt GitHub nach der Uhrzeit. So zeigt eine einzige Abfrage, ob Internet da ist und ob die Uhr stimmt."""
    def __init__(self):
        self.ok, self.abweichung, self.zeit = None, None, 0.0
        self.laeuft = threading.Lock()

    def pruefen(self):
        if not self.laeuft.acquire(blocking=False):
            return
        try:
            req = urllib.request.Request(NETZ_URL, method="HEAD", headers={"User-Agent": "OrbitPostcard"})
            vor = time.time()
            try:
                with urllib.request.urlopen(req, timeout=8) as a:
                    datum = a.headers.get("Date")
            except urllib.error.HTTPError as e:    # auch eine Absage ist eine Antwort
                datum = e.headers.get("Date")
            nach = time.time()
            self.abweichung = None
            if datum and nach - vor < 4:           # die Angabe ist auf ganze Sekunden abgerundet
                self.abweichung = (vor + nach) / 2 - email.utils.parsedate_to_datetime(datum).timestamp() - 0.5
            self.ok = True
        except (OSError, ValueError, TypeError) as e:
            if self.ok is not False:
                print("Internet:", repr(e))
            self.ok, self.abweichung = False, None
        finally:
            self.zeit = time.monotonic()
            self.laeuft.release()


def geraete_lesen(text):
    """Namen der SDRplay-Empfänger aus der Liste von SDRconnect. None, solange SDRconnect noch sucht."""
    if not text or text == "None" or "Refreshing" in text:
        return None
    return [n.replace("(...)", "").strip() for n in text.split(",") if "RSP" in n.upper() or "SDRPLAY" in n.upper()]


def punkt(id, stand, name, text, knopf=None, zeit=None):
    return {"id": id, "stand": stand, "name": name, "text": text, "knopf": knopf, "zeit": zeit}


def version(l):
    u, n = l["update"], "Programmversion"
    if u.get("laeuft"):
        return punkt("version", "warte", n, "Die neue Version wird eingesetzt.")
    if u.get("neu"):
        return punkt("version", "hinweis", n, f"Version {u['neu']} ist auf GitHub. Du hast {l['version']}.",
                     ["Jetzt aktualisieren", "aktualisieren"] if l["frei"] else None)
    return punkt("version", "gut", n, f"Version {l['version']} ist die neueste." if u.get("geprueft") else
                 f"Du hast Version {l['version']}. Noch nicht mit GitHub verglichen.")


def sdrconnect(l):
    n, s = "SDRconnect", l["sdr"]
    if l["getrennt"]:
        return punkt("sdrconnect", "fehler", n, "Die Verbindung ist unterbrochen. Das Programm versucht es von selbst weiter.")
    if l["empfaengt"] or s == "bereit":
        return punkt("sdrconnect", "gut", n, "Verbunden.")
    if s in ("startet", "pruefe"):
        return punkt("sdrconnect", "warte", n, "SDRconnect startet.")
    if s == "aus":
        return punkt("sdrconnect", "fehler", n, "SDRconnect läuft nicht.", ["SDRconnect starten", "sdrconnect"])
    return punkt("sdrconnect", "fehler", n, ("SDRconnect ist nicht installiert." if s == "fehlt" else "SDRconnect läuft, ist aber nicht verbunden.")
                 + " Oben im Fenster steht, was zu tun ist.")


def empfaenger(l):
    n = "SDRplay"
    if l["ausgesteckt"]:
        return punkt("empfaenger", "fehler", n, "Der SDRplay ist ausgesteckt. Steck ihn wieder ein, dann geht es von selbst weiter.")
    if l["empfaengt"] and not l["getrennt"]:
        return punkt("empfaenger", "gut", n, "Der Empfang läuft.")
    if l["sdr"] != "bereit" and not l["getrennt"]:
        return punkt("empfaenger", "warte", n, "Wird geprüft, sobald SDRconnect verbunden ist.")
    da = geraete_lesen(l["geraete"])
    if l["getrennt"] and da:                       # die Liste stammt von vor dem Unterbruch
        return punkt("empfaenger", "warte", n, "Wird geprüft, sobald SDRconnect verbunden ist.")
    if da is None:
        return punkt("empfaenger", "warte", n, "SDRconnect sucht den SDRplay.")
    if not da:
        return punkt("empfaenger", "fehler", n, "SDRconnect findet keinen SDRplay. Steck das USB-Kabel ein, am besten direkt am Computer.")
    return punkt("empfaenger", "gut", n, "Eingesteckt: " + ", ".join(da))


def antenne(l):
    n = "Antenneneingang"
    if not l["antenne"]:
        return punkt("antenne", "warte", n, "Wird geprüft, sobald der SDRplay bereit ist.")
    if len(l["antennen"]) < 2:
        return punkt("antenne", "gut", n, f"Gewählt ist {l['antenne']}.")
    return punkt("antenne", "gut", n, f"Gewählt ist {l['antenne']}. Ob die Antenne dort hängt, zeigt eine Messung von etwa 40 Sekunden.",
                 ["Antenneneingänge prüfen", "antennentest"] if l["frei"] and l["sdr"] == "bereit" else None)


def standort(l):
    n = "Standort"
    if not l["standort"]:
        return punkt("standort", "fehler", n, "Noch nicht gewählt. Ohne ihn stimmen die Überflüge nicht.", ["Zu den Einstellungen", "seite:3"])
    if not l["genau"]:
        return punkt("standort", "gut", n, "Gewählt ist ein ganzes Feld. Genauer wird es mit einem Klick auf der Karte.", ["Zu den Einstellungen", "seite:3"])
    return punkt("standort", "gut", n, "Gewählt, mit Bergprofil." if l["berge"] else "Gewählt, noch ohne Bergprofil.",
                 None if l["berge"] else ["Zu den Einstellungen", "seite:3"])


def bahndaten(l):
    n, t = "Bahndaten der ISS", l["bahn_tage"]
    knopf = ["Bahndaten neu laden", "bahndaten"] if l["frei"] else None
    if t is None and not l["bahn_fehlt"]:
        return punkt("bahndaten", "warte", n, "Die Überflüge werden berechnet.")
    if t is None:
        return punkt("bahndaten", "fehler", n, "Sie fehlen. Dafür braucht es einmal Internet.", knopf)
    alt = f"{t:.1f}".replace(".", ",") + " Tage alt."
    if t > 3:
        return punkt("bahndaten", "fehler" if t > 14 else "hinweis", n, alt + " Lade sie neu, sonst stimmen Zeiten und Frequenz nicht mehr genau.", knopf)
    return punkt("bahndaten", "gut", n, alt)


def speicher(l):
    n = "Speicherplatz"
    if not l["schreibbar"]:
        return punkt("speicher", "fehler", n, "In den Programmordner lässt sich nichts schreiben. Verschieb ihn zum Beispiel nach «Dokumente».")
    if l["frei_gb"] is None:
        return punkt("speicher", "hinweis", n, "Der freie Platz liess sich nicht abfragen.")
    gb, anzahl = f"{l['frei_gb']:.0f}" if l["frei_gb"] >= 10 else f"{l['frei_gb']:.1f}", l["ueberfluege"]
    knopf = ["Aufnahmeordner öffnen", "ordner"]
    if not anzahl:
        return punkt("speicher", "fehler", n, f"Nur {gb} GB frei, das reicht nicht für das Rohsignal eines Überflugs. Lösch alte Aufnahmen.", knopf)
    if anzahl < 3:
        return punkt("speicher", "hinweis", n, f"{gb} GB frei, das reicht nur für {anzahl} von 3 Überflügen. Lösch alte Aufnahmen.", knopf)
    return punkt("speicher", "gut", n, f"{gb} GB frei, das reicht für etwa {anzahl} Überflüge.")


def internet(l):
    n = "Internet"
    if l["netz_ok"] is None:
        return punkt("internet", "warte", n, "Wird geprüft.")
    return punkt("internet", "gut", n, "Verbunden.") if l["netz_ok"] else \
        punkt("internet", "hinweis", n, "Keine Verbindung. Der Empfang geht trotzdem, es fehlen nur neue Bahndaten und die Karten.")


def uhr(l):
    n, a = "Uhr des Computers", l["abweichung"]
    if a is None:
        return punkt("uhr", "aus" if l["netz_ok"] is False or l["netz_ok"] else "warte", n,
                     "Lässt sich nur mit Internet prüfen." if l["netz_ok"] is False else "Die Uhr liess sich nicht prüfen." if l["netz_ok"] else "Wird geprüft.")
    if abs(a) <= UHR_HINWEIS_S:
        return punkt("uhr", "gut", n, "Geht richtig.")
    return punkt("uhr", "fehler" if abs(a) > UHR_FEHLER_S else "hinweis", n,
                 f"Geht {abs(a):.0f} Sekunden {'vor' if a > 0 else 'nach'}. Die Aufnahme beginnt dann zur falschen Zeit.",
                 ["Zeit in Windows einstellen", "uhrzeit"] if l["windows"] else None)


def strom(l):
    n, s = "Stromversorgung", l["strom"]
    if s is None:
        return None
    if s[0]:
        return punkt("strom", "gut", n, "Am Netz.")
    rest = f" bei {s[1]} %" if s[1] is not None else ""
    return punkt("strom", "fehler" if s[1] is not None and s[1] <= 20 else "hinweis", n,
                 f"Der Laptop läuft auf Akku{rest}. Schliess das Netzteil an.")


def aufnahme(l):
    n = "Automatische Aufnahme"
    if l["nimmt_auf"]:
        return punkt("aufnahme", "gut", n, "Die Aufnahme läuft.")
    if l["naechste"]:
        return punkt("aufnahme", "gut", n, "Eingeschaltet, alle Überflüge. Nächster: {zeit}" if l["alle"] else "Eingeschaltet für {zeit}", None, l["naechste"])
    return punkt("aufnahme", "aus", n, "Ausgeschaltet. Auf der Seite «Live» wählst du einen Überflug und schaltest sie ein.", ["Zu «Live»", "seite:1"])


TEILE = (version, sdrconnect, empfaenger, antenne, standort, bahndaten, speicher, internet, uhr, strom, aufnahme)


def pruefen(lage):
    return [p for t in TEILE if (p := t(lage))]


def schlimmstes(liste):
    return next((s for s in ("fehler", "hinweis", "warte") if any(p["stand"] == s for p in liste)), "gut")


def als_text(liste):
    """Für das Paket zur Fehlermeldung."""
    zeit = lambda p: f"{dt.datetime.fromtimestamp(p['zeit'] / 1000):%d.%m. %H:%M}" if p["zeit"] else ""
    return "\n".join(f"{p['stand']:<8} {p['name']}: {p['text'].replace('{zeit}', zeit(p))}" for p in liste) + "\n"
