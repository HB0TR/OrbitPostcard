# <img src="docs/icon.svg" width="48" alt=""> OrbitPostcard

**English** | [Deutsch](README.de.md)

**Postcards from orbit.** OrbitPostcard receives SSTV images and APRS packets from the International Space Station with an SDRplay receiver. It controls SDRconnect, tracks Doppler, records the pass and decodes images live, line by line. A third module shows aircraft (ADS-B).

<p>
<img src="docs/iss-2027-01-01.png" width="63%" alt="SSTV picture from the ISS with three crew members, New Year greetings and the call signs NA1SS and RS0ISS">
<a href="docs/ariss-award.jpg"><img src="docs/ariss-award.jpg" width="33%" alt="ARISS SSTV Award no. 360295 for HB0TR, series 36, with a snowy winter village at night"></a>
</p>

*Left: received from the ISS with OrbitPostcard on 1 January 2027, picture 6/12 of ARISS SSTV series 36. Right: the ARISS SSTV Award that HB0TR received for the pictures from this pass (surname covered, award design: SQ3OOK). The award confirms the reception, it is not an endorsement of this program.*

![Main window with mountains on the sky map](docs/window-en.png)

*Example location Innsbruck, with test picture.*

**Video: a postcard from the ISS (5:07, in German with English subtitles)**

[![Video “Post von der ISS” on YouTube](docs/film.jpg)](https://youtu.be/Tw0ZSYqv0zc)

> **Status:** 1.12.0. Since 1.0.0 it has received pictures directly from the ISS (1 January 2027, 437.550 MHz, Robot 36). An older version is available as [0.12.0](https://github.com/HB0TR/OrbitPostcard/tree/5c373e096026cc961e90aa072797023b45330ae9). Reception through SDRconnect has been checked on real hardware (RSP2, SDRconnect 1.0.12, Windows), APRS with real stations on 144.800 MHz, and ADS-B with real aircraft. SSTV has been checked with a real ISS pass, recorded with the test version 0.17.4: two complete pictures, no gaps in the recording. The “Start check” and “Log” pages have been checked on the RSP2 under Windows, and so has unplugging and plugging in the SDRplay while listening. In the middle of a recording this has so far only been checked with a simulated SDRconnect. The Weather module is new: so far it has only been checked with a simulated SDRconnect and a signal rebuilt from real Meteor-M2-4 data frames, decoded with SatDump 1.2.2 under Linux. It has not received a satellite itself yet.

## Modules

Choose the module at the top of the window. It remembers your last settings.

- **SSTV:** images from the ISS, with countdown, sky map and automatic recording
- **APRS:** packet radio from the ISS (437.825 MHz) and from ground stations (144.800 MHz), switchable, with a map and an iGate
- **ADS-B:** aircraft on 1090 MHz, with map, list, CSV and waterfall. Click an aircraft to look up type, registration and usual route. If you want, the program shares what it receives with the open network adsb.lol.
- **WeatherSAT** (new, experimental): images from the weather satellites Meteor-M2-3 and M2-4 on 137.9 MHz, on one page with SSTV, with a shared schedule and filters, signal meter, waterfall, gain control and automatic recording of every pass. 137.900 and 137.100 MHz are recorded at the same time. The separate free program [SatDump](https://github.com/SatDump/SatDump) decodes them. An ISS recording always has priority.

![ADS-B module with simulated aircraft](docs/adsb-en.png)

*Simulated aircraft, without the map background.*

## Features

- pass prediction with countdown and sky map
- automatic recording of audio and raw IQ, with Doppler correction
- live Robot 36 SSTV decoding, followed by a thorough second pass over two independent signal paths
- APRS decoding (1200 baud) with map, text and CSV export
- shows weather data and telemetry from APRS stations in readable form, in metric units
- filters APRS packets and the map by callsign, weather, telemetry or stations heard directly
- optional receive-only APRS iGate that forwards packets to APRS-IS
- switches to the ISS APRS frequency by itself outside SSTV events
- calculates the mountains around your location from terrain data and shows how long the ISS is really in clear view
- minimum pass elevation, adjustable per location
- reception starts by itself, when the program starts and when you choose a module; a bar counts down until SDRconnect is ready
- gain automatic or by hand, shown in dB, remembered separately for each module
- waterfall, signal meter, antenna port switching, squelch for the speaker (SQL button)
- records all passes one after another if you want, checks the free disk space, and keeps receiving and feeding the iGate in between
- continues an enabled automatic recording after a restart and decodes the first part afterwards if the program crashed
- if SDRconnect fails while listening or the SDRplay is unplugged, the program shows it and then continues receiving by itself; after you plug it in again it restarts SDRconnect once
- can film the pass from its own screen, invisibly in the background (screen video without sound, the sound is saved as a separate WAV file)
- lets you choose audio, raw signal and decoded images one by one when deleting a recording, everything goes to the recycle bin
- shows and plays the videos of the passes on their own “Videos” page
- “Start check” page: shows at a glance before a pass whether SDRconnect, SDRplay, antenna port, location, orbital data, disk space, internet, clock and power supply are ready
- “Log” page: the program's messages (in German) with filter and search, plus a package for bug reports without name, call sign and location. It is only saved, not sent
- a link to this project page at the bottom left, and the Lightning address for voluntary donations at the bottom right, also as a QR code
- fills in the ARISS image form in a separate browser window, using the details stored once in the settings. You check it and send it yourself. The program notes which images you have submitted
- tells you about newer versions and installs them after a click, can be switched off
- starts and receives without internet too, using the orbital data saved last
- user interface in English and German, switchable at the top right

## Requirements

- Windows 10 or 11
- an SDRplay receiver and [SDRconnect](https://www.sdrplay.com/) 1.0.12 (other versions untested), the program can install it for you
- [Python](https://www.python.org/downloads/) 3.10 or newer, the start file can install it for you
- Brave, Chrome or Edge
- a 2 m / 70 cm antenna
- for ADS-B an antenna for 1090 MHz, a vertical 6.9 cm wire is enough to start with
- for weather images [SatDump 1.2.2](https://github.com/SatDump/SatDump/releases/tag/1.2.2), installed separately. Unpack the portable version to `%LOCALAPPDATA%\Programs\SatDump`. An antenna for the 2 m band is only an experiment on 137.9 MHz, a V-dipole with two 53 cm arms works better

## Getting started

1. Click **Code**, then **Download ZIP**, and unpack it.
2. Double-click `Start_OrbitPostcard.bat`. If Python is missing, it asks first and then installs it with winget, the package manager of Windows. Windows may warn you about a downloaded file, in that case choose “More info” and “Run anyway” or “Run”. If Python is already installed, you can also double-click `OrbitPostcard.pyw`. Missing Python packages are installed on first start, which needs an internet connection.
3. If SDRconnect is missing, the top of the window says so right away. **Install SDRconnect** fetches it from sdrplay.com with winget, you confirm the licence and the installation yourself. The download page works too. If SDRconnect is in an unusual place, show the program the file `SDRconnect.exe`.
4. Under **Settings**, choose your home location on the map or enter your grid locator, for example `JO62QM`. If you chose an exact point, the program then asks whether to calculate the terrain profile. Choose “Yes, calculate” to see the mountains on the sky map.
5. Check the SSTV frequency and period there too, both also apply to recording. Dates are published by [ARISS](https://www.ariss.org/upcoming-sstv-events.html).
6. Click **Enable automatic recording**. It works through the list as shown. Use the filters **SSTV** and **WeatherSAT** to choose what is in it.

For a desktop shortcut with the OrbitPostcard icon, open **Settings**, scroll to **Program** at the bottom and click **Create desktop shortcut**. A shortcut from an older version gets the new icon the same way.

## Frequencies

| Mode | Frequency | As of |
|---|---|---|
| SSTV, Robot 36 | 437.550 MHz | ARISS Series 36, December 2026 |
| ISS APRS | 437.825 MHz | ARISS, 22 December 2026 |
| APRS in Europe | 144.800 MHz | |
| ADS-B, aircraft | 1090 MHz | worldwide |
| Meteor-M2-3 and M2-4, LRPT | 137.900 and 137.100 MHz | January 2027 |

ARISS sometimes changes these at short notice, see the [status page](https://www.ariss.org/current-status-of-iss-stations.html). You set the SSTV frequency in the program under “Settings”, the APRS frequency of the ISS is at the top of `iss_kern.py`.

## Good to know

- The program is **receive only** and never transmits.
- The window is a page on your own computer (`127.0.0.1`) and cannot be reached from outside.
- Internet is used for orbital data (CelesTrak, or ARISS as a fallback), the check for a newer version (GitHub, installed only when you click “Update now”), checking internet and the clock at start and with “Check again” (GitHub), map tiles (OpenStreetMap), terrain data (once, about 100 MB, Copernicus DEM on AWS Open Data), the NASA live stream (YouTube) and aircraft details when you click an aircraft (adsb.lol, adsbdb.com). Reception works without it.
- Your exact home location is stored only in your Windows profile (`AppData\Local\OrbitPostcard`), not in the program folder. Recordings and ARISS details contain only the 6-character locator. Terrain data is downloaded as whole 1° tiles, so the server never sees the exact point.
- ADS-B can send the received aircraft messages to the open network [adsb.lol](https://www.adsb.lol). This is off until you enable it. Your location, name and callsign are not sent, but adsb.lol sees your internet address, and the aircraft roughly reveal your area. The data is released under CC0.
- APRS can work as a receive-only iGate and forward received packets to [APRS-IS](https://aprs-is.net), the network aprs.fi gets its data from. This is off until you enter your callsign and passcode and switch it on. Your location is not sent, but your callsign is public with every packet. The passcode stays on your computer.
- Raw IQ takes about 1 MB per second, roughly 900 MB per pass. Weather satellites use two frequencies, so about 1.8 GB. After decoding it goes to the recycle bin, the images and a few MB of satellite data stay.

## Files

| File | Purpose |
|---|---|
| `Start_OrbitPostcard.bat` | checks for Python, installs it if you agree, and starts the program |
| `OrbitPostcard.ico` | the program icon, for the desktop shortcut and the window |
| `OrbitPostcard.pyw` | starts the newest version in the folder |
| `OrbitPostcard_v….pyw` | main program and local web server |
| `pakete.py` | installs missing Python packages on first start |
| `iss_kern.py` | orbit, Doppler, SDRconnect control, FM receiver |
| `sdr_suche.py` | finds SDRconnect and installs it if you want |
| `startpruefung.py` | the items of the “Start check” page |
| `protokoll.py` | messages with time for the “Log” page, package for bug reports |
| `ariss_formular.py` | fills in the ARISS image form, never sends it |
| `aktualisieren.py` | installs a newer version after a click |
| `film_fenster.py` | films the pass in an invisible browser window |
| `sstv_dekoder.py` | Robot 36 decoder |
| `aprs_dekoder.py` | APRS decoder |
| `aprs_werte.py` | weather data and telemetry from APRS packets |
| `modul_adsb.py` | ADS-B module: reception, gain control, aircraft list |
| `adsb_dekoder.py` | ADS-B decoder (Mode S, 1090 MHz) |
| `modul_wetter.py` | WeatherSAT module: orbits of the Meteor satellites, calls SatDump |
| `adsblol.py` | sends aircraft messages to adsb.lol, if enabled |
| `igate.py` | forwards APRS packets to APRS-IS, if enabled |
| `flugdaten.py` | aircraft details from the internet |
| `gelaende.py` | terrain profile from the Copernicus elevation model |
| `film_index.py` | makes videos seekable |
| `fenster.html` | user interface |
| `sprache.js` | English texts, template for further languages |

File names, folder names (`Aufnahmen` = recordings, `Bilder` = images, `Filme` = videos) and code comments are in German. The weather satellite folders are in English: `Images`, `Recordings_Decoded`, `Recordings_Failed`.

## License

[MIT](LICENSE) © 2026 Stefan (HB0TR). Built with the help of Claude (Anthropic).

This is a private project, not affiliated with ARISS, NASA, SDRplay or SatDump. SatDump (GPL-3.0) is not part of OrbitPostcard. Map data © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors. Aircraft details © [adsb.lol](https://www.adsb.lol) contributors, ODbL 1.0. Terrain profile: produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved. The organisations in charge of the Copernicus programme by law or by delegation do not incur any liability for any use of the Copernicus WorldDEM-30.
