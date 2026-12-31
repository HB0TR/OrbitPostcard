# OrbitPostcard

**English** | [Deutsch](README.de.md)

**Postcards from orbit.** OrbitPostcard receives SSTV images and APRS packets from the International Space Station with an SDRplay receiver. It controls SDRconnect, tracks Doppler, records the pass and decodes images live, line by line.

![Main window](docs/window-en.png)

**Video: how it works (1:34, in German)**

[![Explainer video on YouTube](docs/film.jpg)](https://youtu.be/Fn0uWSR2tqQ)

> **Status:** test version 0.12.0. Reception through SDRconnect has been checked on real hardware (RSP2, SDRconnect 1.0.12, Windows), and APRS with real stations on 144.800 MHz. SSTV decoding has so far been checked with third-party recordings and test signals. A picture received directly from the ISS is still to come.

## Features

- pass prediction with countdown and sky map
- automatic recording of audio and raw IQ, with Doppler correction
- live Robot 36 SSTV decoding, followed by a thorough second pass over two independent signal paths
- APRS decoding (1200 baud) with map, text and CSV export
- switches to the ISS APRS frequency by itself outside SSTV events
- waterfall, signal meter, antenna port switching, squelch
- can record the pass as a video
- user interface in English and German, switchable at the top right

## Requirements

- Windows 10 or 11
- an SDRplay receiver and [SDRconnect](https://www.sdrplay.com/) 1.0.12 (other versions untested)
- [Python](https://www.python.org/downloads/) 3.10 or newer
- Brave, Chrome or Edge
- a 2 m / 70 cm antenna

## Getting started

1. Click **Code**, then **Download ZIP**, and unpack it.
2. Double-click `OrbitPostcard.pyw`. Missing Python packages are installed on first start, which needs an internet connection.
3. Enter your grid locator under **Settings**, for example `JO62QM`.
4. Check the SSTV period there too. Dates are published by [ARISS](https://www.ariss.org/upcoming-sstv-events.html).
5. Pick a pass and click **Enable automatic recording**.

## Frequencies

| Mode | Frequency | As of |
|---|---|---|
| SSTV, Robot 36 | 437.550 MHz | ARISS Series 36, December 2026 |
| ISS APRS | 437.825 MHz | ARISS, 22 December 2026 |
| APRS in Europe | 144.800 MHz | |

ARISS sometimes changes these at short notice, see the [status page](https://www.ariss.org/current-status-of-iss-stations.html). The values are at the top of `iss_kern.py`.

## Good to know

- The program is **receive only** and never transmits.
- The window is a page on your own computer (`127.0.0.1`) and cannot be reached from outside.
- Internet is used for orbital data (CelesTrak), map tiles (OpenStreetMap) and the NASA live stream (YouTube). Reception works without it.
- Raw IQ takes about 1 MB per second, roughly 700 MB per pass.

## Files

| File | Purpose |
|---|---|
| `OrbitPostcard.pyw` | starts the newest version in the folder |
| `OrbitPostcard_v….pyw` | main program and local web server |
| `iss_kern.py` | orbit, Doppler, SDRconnect control, FM receiver |
| `sstv_dekoder.py` | Robot 36 decoder |
| `aprs_dekoder.py` | APRS decoder |
| `film_index.py` | makes videos seekable |
| `fenster.html` | user interface |
| `sprache.js` | English texts, template for further languages |

File names, folder names (`Aufnahmen` = recordings, `Bilder` = images, `Filme` = videos) and code comments are in German.

## License

[MIT](LICENSE) © 2026 Stefan (HB0TR). Built with the help of Claude (Anthropic).

This is a private project, not affiliated with ARISS, NASA or SDRplay. Map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors.
