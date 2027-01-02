"""Protokoll: versieht jede Meldung des Programms mit der Uhrzeit, hält die letzten für die Seite «Log» bereit und
packt auf Wunsch ein Paket für eine Fehlermeldung. Verschickt wird nichts."""
import datetime as dt
import re
import sys
import threading
import zipfile
from collections import deque

MAX_BYTES = 5_000_000                              # danach beginnt eine neue Datei, die bisherige bleibt als Kopie
ZEIT = re.compile(r"(\d\d\.\d\d\. \d\d:\d\d:\d\d) ?(.*)", re.S)
FEHLER = re.compile(r"Error\b|Exception|Traceback|Fehler|FEHLER|ACHTUNG|Abbruch\(|Getrennt\(|Timeout|^Warnung: |fehlgeschlagen|ausgefallen|"
                    r"unterbrochen|antworte[nt]* nicht|konnten? nicht|nicht gefunden|findet keinen SDRplay|ausgesteckt|lässt keine Steuerung")
SDR = re.compile(r"SDRconnect|Geräte: |WebSocket|Empfänger|tasklist|winget|Doppelte|^Prüfung: |Verstärkung|Übersteuert")
AUFNAHME = re.compile(r"Aufnahme|aufnahme|Überflug|dekodier|Dekodier|Rohsignal|^ERGEBNIS|Begleitdatei|Mitfilmen|Film|AUFNAHME|Bilder? gefunden")


def art(text):
    return "fehler" if FEHLER.search(text) else "sdr" if SDR.search(text) else "aufnahme" if AUFNAHME.search(text) else ""


class Protokoll:
    """Steht anstelle von sys.stdout und sys.stderr. Darf selbst nie einen Fehler auslösen."""
    encoding = "utf-8"

    def __init__(self, ziel, pfad=None):
        self.ziel, self.pfad = ziel, pfad          # ohne Pfad ist das Ziel ein Textfenster
        self.sperre = threading.RLock()
        self.zeilen, self.nr = deque(maxlen=3000), 0
        self.bytes = 0
        self.letzte, self.gleiche = None, 0        # dieselbe Meldung mehrmals nacheinander steht nur einmal da
        self.faden = threading.local()             # jeder Faden sammelt seine Zeile selbst, sonst mischen sie sich

    def write(self, text):
        *fertig, self.faden.rest = (getattr(self.faden, "rest", "") + str(text)).split("\n")
        for z in fertig:
            if z.strip():
                self._zeile(z.rstrip())
        return len(str(text))

    def _zeile(self, text):
        f = self.faden
        a = art(text)
        if text.startswith("Traceback"):
            f.spur = True
        elif getattr(f, "spur", False):            # Zeilen unter «Traceback» gehören dazu, bis zur Fehlermeldung selbst
            a = "fehler"
            f.spur = text.startswith((" ", "\t"))
        with self.sperre:
            if text == self.letzte:
                self.gleiche += 1
                return
            if self.gleiche:
                self._schreiben(f"(vorherige Meldung noch {self.gleiche}-mal)", "")
            self.letzte, self.gleiche = text, 0
            self._schreiben(text, a)

    def _schreiben(self, text, a):
        zeit = f"{dt.datetime.now():%d.%m. %H:%M:%S}"
        with self.sperre:
            self.nr += 1
            self.zeilen.append((self.nr, zeit, a, text))
            try:
                self.ziel.write(f"{zeit} {text}\n")
                self.bytes += len(text) + 16
                if self.pfad and self.bytes > MAX_BYTES:
                    self.neu()
            except (OSError, ValueError, AttributeError):
                pass

    def flush(self):
        try:
            self.ziel.flush()
        except (OSError, ValueError, AttributeError):
            pass

    def isatty(self):
        return False

    def neu(self):
        """Beginnt die Datei neu. Die bisherige bleibt als Kopie."""
        if not self.pfad:
            return
        with self.sperre:
            self.flush()
            self.vorher.write_bytes(self.pfad.read_bytes())
            self.ziel.truncate(0)
            self.bytes = 0

    @property
    def vorher(self):
        return self.pfad.with_name("protokoll_vorher.txt")

    def ab(self, nr):
        """Alle Zeilen nach dieser Nummer."""
        with self.sperre:
            return [z for z in self.zeilen if z[0] > nr]


def einrichten(ordner):
    """Ohne Textfenster geht alles in protokoll.txt."""
    if isinstance(sys.stdout, Protokoll):
        return sys.stdout
    pfad = ordner / "protokoll.txt" if sys.stdout is None or "--protokoll" in sys.argv else None
    p = Protokoll(open(pfad, "a", encoding="utf-8", errors="replace", buffering=1) if pfad else sys.stdout, pfad)
    sys.stdout = sys.stderr = p
    return p


def datei_lesen(pfad, hoechstens=400_000):
    """Das Ende einer Protokolldatei, im gleichen Aufbau wie die laufenden Zeilen."""
    try:
        with open(pfad, "rb") as f:
            gross = f.seek(0, 2)
            f.seek(max(0, gross - hoechstens))
            zeilen = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    if gross > hoechstens:
        zeilen = zeilen[1:]                        # die erste ist angeschnitten
    aus, spur = [], False
    for t in zeilen[-3000:]:
        m = ZEIT.match(t)
        zeit, text = m.groups() if m else ("", t)
        if text.strip():
            a = "fehler" if spur else art(text)
            spur = text.startswith("Traceback") or spur and text.startswith((" ", "\t"))
            aus.append((len(aus) + 1, zeit, a, text))
    return aus


# ------------------------------------------------------------------ Paket für eine Fehlermeldung
def schwaerzen(text, geheim=()):
    """Entfernt, was den Benutzer oder seinen Ort verrät: eigene Angaben, Ordner im Benutzerprofil, Locator, Koordinaten."""
    text = re.sub(r"""(?:[A-Za-z]:[\\/]+Users|/home|/Users)[\\/]+[^"'<>|\n]*[\\/]""", "<Benutzerordner>/", text)
    text = re.sub(r"""[A-Za-z]:[\\/]+Users[\\/]+[^"'<>|\s]+""", "<Benutzerordner>", text)
    text = re.sub(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+", "<E-Mail>", text)
    text = re.sub(r"\b[A-R]{2}\d{2}[A-X]{2}(?:\d{2}(?:[A-X]{2})?)?\b", "<Locator>", text, flags=re.I)
    text = re.sub(r"(?<![A-Za-z0-9])[NS]\d{1,2}(?:_\d\d)?_[EW]\d{1,3}(?:_\d\d)?", "<Kachel>", text)
    text = re.sub(r"-?\b\d{1,2}\.\d{3,}[,;]\s*-?\d{1,3}\.\d{3,}", "<Koordinaten>", text)
    for g in sorted({str(g).strip() for g in geheim if g}, key=len, reverse=True):
        if len(g) >= 3:
            text = re.sub(r"(?<!\w)" + re.escape(g) + r"(?!\w)", "<entfernt>", text, flags=re.I)
    return text


def paket(ziel, log, pruefung, geheim):
    """Schreibt die ZIP-Datei mit beiden Protokollen und der Startprüfung, alles geschwärzt."""
    zeilen = lambda L: "\n".join(f"{z[1]} {z[3]}" for z in L) + "\n"
    teile = {"protokoll.txt": zeilen(datei_lesen(log.pfad, 2_000_000) if log.pfad else log.ab(0)),
             "protokoll_vorher.txt": zeilen(datei_lesen(log.vorher, 2_000_000)) if log.pfad else "",
             "startpruefung.txt": pruefung}
    ziel.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(ziel, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in teile.items():
            if text.strip():
                z.writestr(name, schwaerzen(text, geheim))
    return ziel
