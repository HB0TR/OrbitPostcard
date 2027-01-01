"""Findet SDRconnect auf diesem Computer und installiert es nach einem Klick mit winget, dem Paketmanager von Windows.
Geladen wird dabei das Installationsprogramm von sdrplay.com. Lizenz und Installation bestätigt der Mensch selbst."""
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

PAKET = "SDRplay.SDRconnect"
NAME = "SDRconnect.exe"
WIN = sys.platform == "win32"
UEBLICH = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "SDRplay" / "SDRconnect" / NAME
GEMERKT = Path(os.environ.get("LOCALAPPDATA") or Path(__file__).resolve().parent / "lokal") / "OrbitPostcard" / "sdrconnect.txt"
UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"

laeuft = threading.Event()       # winget arbeitet gerade
erledigt = threading.Event()     # winget hat Erfolg gemeldet


def _datei(p):
    try:
        return p if p.name.lower() == NAME.lower() and p.is_file() else None
    except OSError:
        return None


def aus_eintrag(werte):
    """Pfad aus einem Eintrag der installierten Programme von Windows, None wenn es nicht SDRconnect ist."""
    if "sdrconnect" not in str(werte.get("DisplayName", "")).lower():
        return None
    ordner = [str(werte.get("InstallLocation") or "").strip().strip('"')]
    for k in ("DisplayIcon", "UninstallString"):
        m = re.match(r'\s*"?(.+?\.exe)', str(werte.get(k) or ""), re.I)
        if m:
            ordner.append(str(Path(m[1]).parent))
    return next((p for o in ordner if o and (p := _datei(Path(o) / NAME))), None)


def _registrierung():
    """Installierte Programme von Windows, für alle Benutzer und für diesen."""
    if not WIN:
        return
    import winreg as w
    for wurzel, sicht in ((w.HKEY_LOCAL_MACHINE, w.KEY_WOW64_64KEY), (w.HKEY_LOCAL_MACHINE, w.KEY_WOW64_32KEY),
                          (w.HKEY_CURRENT_USER, 0)):
        try:
            with w.OpenKey(wurzel, UNINSTALL, 0, w.KEY_READ | sicht) as alle:
                for i in range(w.QueryInfoKey(alle)[0]):
                    werte = {}
                    try:
                        with w.OpenKey(alle, w.EnumKey(alle, i), 0, w.KEY_READ | sicht) as k:
                            for n in ("DisplayName", "InstallLocation", "DisplayIcon", "UninstallString"):
                                try:
                                    werte[n] = w.QueryValueEx(k, n)[0]
                                except OSError:
                                    pass
                    except OSError:
                        continue
                    yield werte
        except OSError:
            continue


def eingetragen():
    """Der Pfad laut Windows. Der Eintrag entsteht erst gegen Ende der Installation."""
    return next((p for e in _registrierung() if (p := aus_eintrag(e))), None)


def finden():
    """Pfad von SDRconnect.exe: zuerst der gemerkte, dann der übliche, dann laut Windows. None, wenn es fehlt."""
    try:
        if p := _datei(Path(GEMERKT.read_text(encoding="utf-8").strip())):
            return p
    except (OSError, ValueError):
        pass
    return _datei(UEBLICH) or eingetragen()


def merken(pfad):
    """Merkt sich einen anderen Ort. Nimmt die Datei selbst oder ihren Ordner, sonst kommt False zurück."""
    p = Path(str(pfad).strip().strip('"'))
    p = _datei(p) or _datei(p / NAME)
    if not p:
        return False
    GEMERKT.parent.mkdir(parents=True, exist_ok=True)
    GEMERKT.write_text(str(p), encoding="utf-8")
    return True


def vom_prozess(pid):
    """Pfad eines laufenden SDRconnect, None wenn Windows keine Auskunft gibt."""
    if not WIN:
        return None
    import ctypes
    from ctypes import wintypes as t
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype, k.OpenProcess.argtypes = t.HANDLE, (t.DWORD, t.BOOL, t.DWORD)
    k.QueryFullProcessImageNameW.argtypes = (t.HANDLE, t.DWORD, t.LPWSTR, ctypes.POINTER(t.DWORD))
    k.CloseHandle.argtypes = (t.HANDLE,)
    h = k.OpenProcess(0x1000, False, pid)          # nur Auskunft, kein Zugriff
    if not h:
        return None
    try:
        text, n = ctypes.create_unicode_buffer(1024), t.DWORD(1024)
        return _datei(Path(text.value)) if k.QueryFullProcessImageNameW(h, 0, text, ctypes.byref(n)) else None
    finally:
        k.CloseHandle(h)


def auswaehlen():
    """Fragt in einem Fenster von Windows nach der Datei. Leer, wenn abgebrochen wurde."""
    text = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;Add-Type -AssemblyName System.Windows.Forms;"
            "$f=New-Object System.Windows.Forms.Form -Property @{TopMost=$true};"
            "$d=New-Object System.Windows.Forms.OpenFileDialog -Property @{Title='SDRconnect.exe';Filter='SDRconnect|SDRconnect.exe'};"
            "if($d.ShowDialog($f) -eq 'OK'){[Console]::Write($d.FileName)}")
    e = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", text], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if e.returncode or e.stderr.strip():
        raise OSError(e.stderr.strip()[-300:])
    return e.stdout.strip()


def winget():
    return shutil.which("winget")


def installieren(fertig):
    """Startet winget in einem sichtbaren Fenster. fertig(code) kommt danach. False, wenn es schon läuft oder winget fehlt."""
    w = winget()
    if not w or laeuft.is_set():
        return False
    laeuft.set()

    def los():
        code = -1
        try:
            code = subprocess.call([w, "install", "--exact", "--id", PAKET, "--source", "winget", "--interactive"],
                                   creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        except OSError as e:
            print("winget:", repr(e))
        finally:
            laeuft.clear()
        if code == 0:
            erledigt.set()
        print("winget fertig, Code", code)
        fertig(code)
    threading.Thread(target=los, daemon=True).start()
    return True


_neu_seit = 0.0


def bereit_zum_start():
    """Nach einer Installation: erst starten, wenn sie abgeschlossen ist. Bei einer Installation von Hand
    zeigt das der Eintrag bei Windows, sonst wird eine Minute gewartet."""
    global _neu_seit
    if laeuft.is_set() or not finden():
        _neu_seit = 0.0
        return False
    _neu_seit = _neu_seit or time.monotonic()
    if GEMERKT.exists():                           # selbst ausgewählt, da gibt es nichts abzuwarten
        return True
    return time.monotonic() - _neu_seit > (5 if erledigt.is_set() or eingetragen() else 60)
