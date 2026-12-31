"""Macht WEBM-Filme aus dem Browser spulbar: ergänzt Dauer und Inhaltsverzeichnis (Cues).

Bild und Ton werden unverändert übernommen, nur die Verpackung wird neu geschrieben."""
import os
import struct
import sys

EBML, SEGMENT, SEEKHEAD, INFO, TRACKS, CUES, CLUSTER = (0x1A45DFA3, 0x18538067, 0x114D9B74, 0x1549A966,
                                                        0x1654AE6B, 0x1C53BB6B, 0x1F43B675)
OBEN = {SEEKHEAD, INFO, TRACKS, CUES, CLUSTER, 0x1941A469, 0x1043A770, 0x1254C367}


def kopf(f):
    """Liest Kennung und Länge. Länge None = unbekannt. Gibt None am Dateiende."""
    b = f.read(1)
    if not b or not b[0]:
        return None
    n = 9 - b[0].bit_length()
    if n > 4:
        return None
    k = int.from_bytes(b + f.read(n - 1), "big")
    b = f.read(1)
    if not b or not b[0]:
        return None
    n = 9 - b[0].bit_length()
    rest = f.read(n - 1)
    if len(rest) < n - 1:
        return None
    w = int.from_bytes(bytes([b[0] & (0xFF >> n)]) + rest, "big")
    return k, None if w == (1 << 7 * n) - 1 else w


def el(kennung, inhalt, breite=8):
    k = kennung.to_bytes((kennung.bit_length() + 7) // 8, "big")
    n = inhalt if isinstance(inhalt, int) else len(inhalt)
    return k + ((1 << 7 * breite) | n).to_bytes(breite, "big") + (b"" if isinstance(inhalt, int) else inhalt)


def zahl(w):
    return w.to_bytes(8, "big")


def lesen(f, gross):
    """Zerlegt die Datei: Kopf, Info, Spuren und die Lage aller Blöcke."""
    k = kopf(f)
    if not k or k[0] != EBML or k[1] is None:
        raise ValueError("keine WEBM-Datei")
    anfang = el(EBML, f.read(k[1]), 1 if k[1] < 127 else 8)
    if (kopf(f) or (0,))[0] != SEGMENT:
        raise ValueError("kein Segment")
    info = spuren = None
    cues, cluster, bloecke = False, [], None
    while True:
        p = f.tell()
        k = kopf(f)
        if not k:
            break
        kennung, n = k
        q = f.tell()
        if kennung == CLUSTER:
            bloecke = {"zeit": 0, "teile": [], "schluessel": None, "letzt": 0}
            cluster.append(bloecke)
            continue                               # Inhalt folgt als eigene Elemente
        if n is None or q + n > gross:
            break                                  # abgeschnittenes Ende weglassen
        if kennung in OBEN:
            bloecke = None
            if kennung == INFO:
                info = f.read(n)
            elif kennung == TRACKS:
                spuren = f.read(n)
            cues = cues or kennung == CUES
        elif bloecke is not None:
            if kennung == 0xE7:
                bloecke["zeit"] = int.from_bytes(f.read(n), "big")
            elif kennung in (0xA3, 0xA0):
                if kennung == 0xA3:
                    b = f.read(4)
                    spur, t, flagge = b[0] & 127, struct.unpack(">h", b[1:3])[0], b[3] & 128
                else:                              # Blockgruppe: ohne Verweis = Schlüsselbild
                    ende, spur, t, flagge = q + n, None, 0, 128
                    while f.tell() < ende and (u := kopf(f)) and u[1] is not None:
                        r = f.tell()
                        if u[0] == 0xA1:
                            b = f.read(3)
                            spur, t = b[0] & 127, struct.unpack(">h", b[1:3])[0]
                        elif u[0] == 0xFB:
                            flagge = 0
                        f.seek(r + u[1])
                zeit = bloecke["zeit"] + t
                bloecke["letzt"] = max(bloecke["letzt"], zeit)
                if flagge and spur is not None and bloecke["schluessel"] is None:
                    bloecke["schluessel"] = (zeit, spur)
                bloecke["teile"].append((p, q + n - p))
        f.seek(q + n)
    if info is None or spuren is None or not cluster:
        raise ValueError("unvollständige Datei")
    return anfang, info, spuren, [c for c in cluster if c["teile"]], cues


def info_neu(info, dauer):
    """Info ohne alte Dauer, dafür mit der richtigen."""
    import io
    f, aus = io.BytesIO(info), b""
    while (p := f.tell()) < len(info) and (k := kopf(f)) and k[1] is not None:
        f.seek(k[1], 1)
        if k[0] != 0x4489:
            aus += info[p:f.tell()]
    return aus + el(0x4489, struct.pack(">d", dauer))


def spulbar_machen(pfad):
    """Ergänzt das Verzeichnis. False, wenn schon eines da ist."""
    pfad, neu = str(pfad), str(pfad) + ".neu"
    gross = os.path.getsize(pfad)
    with open(pfad, "rb") as f:
        anfang, info, spuren, cluster, cues = lesen(f, gross)
        if cues:
            return False
        stoss = [el(0xE7, zahl(c["zeit"])) for c in cluster]
        laenge = [len(z) + sum(n for _, n in c["teile"]) for z, c in zip(stoss, cluster)]
        dauer = max(c["letzt"] for c in cluster) + 33
        i, s = el(INFO, info_neu(info, dauer)), el(TRACKS, spuren)

        def verzeichnis(ab):
            aus, lage = b"", ab
            for c, n in zip(cluster, laenge):
                if c["schluessel"]:
                    zeit, spur = c["schluessel"]
                    aus += el(0xBB, el(0xB3, zahl(zeit)) + el(0xB7, el(0xF7, bytes([spur])) + el(0xF1, zahl(lage))))
                lage += 12 + n
            return el(CUES, aus)

        def wegweiser(orte):
            return el(SEEKHEAD, b"".join(el(0x4DBB, el(0x53AB, k.to_bytes(4, "big")) + el(0x53AC, zahl(o)))
                                         for k, o in orte))
        w = len(wegweiser([(INFO, 0), (TRACKS, 0), (CUES, 0)]))
        cu = verzeichnis(w + len(i) + len(s) + len(verzeichnis(0)))
        vorn = wegweiser([(INFO, w), (TRACKS, w + len(i)), (CUES, w + len(i) + len(s))]) + i + s + cu
        soll = len(vorn) + sum(12 + n for n in laenge)
        try:
            with open(neu, "wb") as g:
                g.write(anfang + el(SEGMENT, soll) + vorn)
                start = g.tell() - len(vorn)
                for c, z, n in zip(cluster, stoss, laenge):
                    g.write(el(CLUSTER, n) + z)
                    for p, m in c["teile"]:
                        f.seek(p)
                        g.write(f.read(m))
                if g.tell() - start != soll:
                    raise ValueError("Länge stimmt nicht")
                g.flush()
                os.fsync(g.fileno())
        except BaseException:
            if os.path.exists(neu):
                os.remove(neu)
            raise
    try:
        os.replace(neu, pfad)
    except OSError:                                # noch in einem Abspielprogramm offen
        os.remove(neu)
        raise
    return True


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(p, "ergänzt" if spulbar_machen(p) else "war schon in Ordnung")
