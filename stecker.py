"""Fragt Windows, ob ein SDRplay am USB steckt. SDRconnect merkt das Einstecken nicht von selbst, und ohne SDRplay öffnet
es bei jedem Einschalten ein Fenster, das nach einer IQ-Datei fragt."""
import os
import sys
from pathlib import Path

HERSTELLER = "VID_1DF7"                            # USB-Nummer von SDRplay
TEXT = "Der SDRplay ist ausgesteckt. Steck ihn wieder ein, dann geht es von selbst weiter."


def usb_da():
    """True oder False, None wenn es sich nicht feststellen lässt."""
    if probe := os.environ.get("ISS_USB_DATEI"):   # nur für Prüfungen
        return Path(probe).exists()
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    try:
        c = ctypes.WinDLL("cfgmgr32")
        nur_usb_und_da = 0x1 | 0x100               # CM_GETIDLIST_FILTER_ENUMERATOR, CM_GETIDLIST_FILTER_PRESENT
        for _ in range(3):                         # wächst die Liste zwischen den beiden Aufrufen, nochmals
            n = wintypes.ULONG()
            if c.CM_Get_Device_ID_List_SizeW(ctypes.byref(n), ctypes.c_wchar_p("USB"), nur_usb_und_da):
                return None
            puffer = ctypes.create_unicode_buffer(n.value)
            if not c.CM_Get_Device_ID_ListW(ctypes.c_wchar_p("USB"), puffer, n, nur_usb_und_da):
                return HERSTELLER in puffer[:].upper()
    except (OSError, AttributeError):
        pass
    return None


class Stecker:
    """Wird jede Sekunde mit dem Ergebnis von usb_da gefüttert. Kurze Aussetzer zählen nicht."""
    def __init__(self):
        self.weg = False                           # war da und ist ausgesteckt: SDRconnect in Ruhe lassen
        self.da, self.neu, self.zahl = None, None, 0

    def schritt(self, da):
        """Liefert «aus» oder «ein», wenn sich etwas geändert hat."""
        if da is None or da == self.da:
            self.zahl = 0
            return None
        if self.da is None:                        # erste Auskunft
            self.da = da
            return None
        self.zahl = self.zahl + 1 if da == self.neu else 1
        self.neu = da
        if self.zahl < (3 if da else 2):           # nach dem Einstecken braucht Windows einen Moment
            return None
        self.da, self.zahl = da, 0
        self.weg = self.weg or not da              # «weg» endet erst, wenn SDRconnect neu gestartet ist
        return "ein" if da else "aus"


stecker = Stecker()
