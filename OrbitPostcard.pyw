"""Startet die neueste Version von OrbitPostcard in diesem Ordner."""
import re
import runpy
from pathlib import Path


def nummer(p):
    return tuple(int(n) for n in re.findall(r"\d+", p.stem))


ordner = Path(__file__).resolve().parent
versionen = [p for p in ordner.glob("OrbitPostcard_v*.pyw") if re.fullmatch(r"OrbitPostcard_v\d+\.\d+\.\d+", p.stem)]
if __name__ == "__main__" and versionen:
    import sys
    sys.path.insert(0, str(ordner))
    runpy.run_path(str(max(versionen, key=nummer)), run_name="__main__")
