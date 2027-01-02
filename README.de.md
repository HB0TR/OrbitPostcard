# <img src="docs/icon.svg" width="48" alt=""> OrbitPostcard

[English](README.md) | **Deutsch**

**Postkarten aus der Umlaufbahn.** OrbitPostcard empfängt SSTV-Bilder und APRS-Pakete der Internationalen Raumstation mit einem SDRplay-Empfänger. Das Programm steuert SDRconnect, führt die Frequenz dem Doppler nach, nimmt den Überflug auf und dekodiert die Bilder live, Zeile für Zeile. Ein drittes Modul zeigt Flugzeuge (ADS-B).

<p>
<img src="docs/iss-2027-01-01.png" width="63%" alt="SSTV-Bild der ISS mit drei Besatzungsmitgliedern, Neujahrsgrüssen und den Rufzeichen NA1SS und RS0ISS">
<a href="docs/ariss-award.jpg"><img src="docs/ariss-award.jpg" width="33%" alt="ARISS SSTV Award Nr. 360295 für HB0TR, Serie 36, mit verschneitem Winterdorf bei Nacht"></a>
</p>

*Links: mit OrbitPostcard am 1. Januar 2027 von der ISS empfangen, Bild 6/12 der ARISS-SSTV-Serie 36. Rechts: der ARISS SSTV Award, den HB0TR für die Bilder dieses Überflugs bekommen hat (Nachname abgedeckt, Gestaltung des Diploms: SQ3OOK). Das Diplom bestätigt den Empfang, es ist keine Empfehlung für dieses Programm.*

**Film: Post von der ISS (5:07)**

[![Film «Post von der ISS» auf YouTube](docs/film.jpg)](https://youtu.be/Tw0ZSYqv0zc)

![Hauptfenster mit Bergen in der Himmelskarte](docs/fenster.png)

*Beispielstandort Innsbruck, mit Testbild.*

> **Stand:** 1.12.0. Seit 1.0.0 sind Bilder direkt von der ISS empfangen (1. Januar 2027, 437,550 MHz, Robot 36). Eine ältere Version liegt als [0.12.0](https://github.com/HB0TR/OrbitPostcard/tree/5c373e096026cc961e90aa072797023b45330ae9) bereit. Der Empfang mit SDRconnect ist an echter Hardware geprüft (RSP2, SDRconnect 1.0.12, Windows), APRS auch mit echten Stationen auf 144,800 MHz, ADS-B mit echten Flugzeugen. SSTV ist mit einem echten ISS-Überflug geprüft, aufgenommen mit der Testversion 0.17.4: zwei vollständige Bilder, keine Lücken in der Aufnahme. Die Seiten «Startprüfung» und «Log» sind am RSP2 unter Windows geprüft, ebenso das Aus- und Einstecken des SDRplay beim Mithören. Mitten in einer Aufnahme ist es bisher nur mit einem nachgebildeten SDRconnect geprüft. Das Modul Wetter ist neu und bisher nur simuliert geprüft: mit einem nachgebildeten SDRconnect und einem Signal aus echten Datenrahmen von Meteor-M2-4, dekodiert mit SatDump 1.2.2 unter Linux. Einen Satelliten hat es noch nicht selbst empfangen.

## Module

Das Modul wählst du oben im Fenster. Das Programm merkt sich deine letzten Einstellungen.

- **SSTV:** Bilder der ISS, mit Countdown, Himmelskarte und automatischer Aufnahme
- **APRS:** Datenfunk der ISS (437,825 MHz) und der Stationen am Boden (144,800 MHz), umschaltbar, mit Karte und iGate
- **ADS-B:** Flugzeuge auf 1090 MHz, mit Karte, Liste, CSV und Wasserfall. Ein Klick auf ein Flugzeug holt Typ, Kennzeichen und übliche Strecke. Wenn du willst, gibt das Programm die empfangenen Daten an das offene Netzwerk adsb.lol weiter.
- **WetterSAT** (neu, im Versuch): Bilder der Wettersatelliten Meteor-M2-3 und M2-4 auf 137,9 MHz, auf einer Seite mit SSTV, mit gemeinsamem Zeitplan und Filtern, Pegel, Wasserfall, Verstärkung und automatischer Aufnahme aller Überflüge. 137,900 und 137,100 MHz werden gleichzeitig aufgenommen. Das Dekodieren macht das separate, kostenlose Programm [SatDump](https://github.com/SatDump/SatDump). Eine ISS-Aufnahme hat immer Vorrang.

![Modul ADS-B mit simulierten Flugzeugen](docs/adsb-de.png)

*Simulierte Flugzeuge, ohne Kartenbild im Hintergrund.*

## Was es kann

- Überflüge berechnen, mit Countdown und Himmelskarte
- automatisch aufnehmen, Ton und Rohsignal (IQ), mit Doppler-Korrektur
- SSTV im Modus Robot 36 live dekodieren, danach nochmals gründlich auf zwei unabhängigen Wegen
- APRS (1200 Baud) dekodieren, mit Karte und Export als Text und CSV
- Wetterdaten und Telemetrie der APRS-Stationen lesbar anzeigen, in metrischen Einheiten
- APRS-Pakete und Karte nach Rufzeichen, Wetter, Telemetrie oder direkt gehörten Stationen filtern
- auf Wunsch als APRS-iGate, das nur empfängt, die Pakete an APRS-IS weitergeben
- ausserhalb der SSTV-Aktionen von selbst auf die APRS-Frequenz der ISS wechseln
- Berge rund um den Standort aus Geländedaten berechnen und zeigen, wie lange die ISS wirklich frei steht
- Mindesthöhe der Überflüge je Standort einstellen
- der Empfang startet von selbst, beim Programmstart und beim Wählen eines Moduls; bis SDRconnect bereit ist, zählt ein Balken die Zeit herunter
- Verstärkung automatisch oder von Hand, Anzeige in dB, für jedes Modul getrennt gemerkt
- Wasserfall, Pegelanzeige, Antennenumschaltung, Rauschsperre für den Lautsprecher (Taste SQL)
- auf Wunsch alle Überflüge nacheinander aufnehmen, mit Prüfung des freien Speichers, dazwischen laufen Empfang und iGate weiter
- eine eingeschaltete automatische Aufnahme nach einem Neustart fortsetzen und nach einem Absturz den ersten Teil nachträglich dekodieren
- fällt SDRconnect beim Mithören aus oder ist der SDRplay ausgesteckt, zeigt das Programm es an und empfängt danach von selbst weiter; nach dem Einstecken startet es SDRconnect dafür einmal neu
- die Anzeige während des Überflugs unsichtbar im Hintergrund mitfilmen (Bildschirmvideo ohne Ton, der Ton liegt als eigene WAV-Datei daneben)
- beim Löschen einer Aufnahme Ton, Rohsignal und dekodierte Bilder einzeln auswählen, alles kommt in den Papierkorb
- die Videos der Überflüge auf einer eigenen Seite «Videos» zeigen und abspielen
- Seite «Startprüfung»: zeigt vor dem Überflug auf einen Blick, ob SDRconnect, SDRplay, Antenneneingang, Standort, Bahndaten, Speicherplatz, Internet, Uhr und Stromversorgung bereit sind
- Seite «Log»: die Meldungen des Programms mit Filter und Suche, dazu ein Paket für Fehlermeldungen ohne Name, Rufzeichen und Standort. Es wird nur gespeichert, nicht verschickt
- unten links ein Link auf diese Projektseite, unten rechts die Lightning-Adresse für freiwillige Spenden, auch als QR-Code
- füllt das Bilderformular von ARISS in einem eigenen Browserfenster aus, mit den Angaben aus den Einstellungen. Du prüfst es und schickst es selbst ab. Das Programm merkt sich, welche Bilder du eingereicht hast
- auf neue Versionen hinweisen und sie nach einem Klick einsetzen, abschaltbar
- startet und empfängt auch ohne Internet, dann mit den zuletzt gespeicherten Bahndaten
- Oberfläche auf Deutsch und Englisch, oben rechts umschaltbar

## Was du brauchst

- Windows 10 oder 11
- einen SDRplay-Empfänger und [SDRconnect](https://www.sdrplay.com/) 1.0.12 (mit anderen Versionen nicht geprüft), das Programm kann es für dich installieren
- [Python](https://www.python.org/downloads/) 3.10 oder neuer, die Startdatei kann es für dich installieren
- Brave, Chrome oder Edge
- eine Antenne für 2 m und 70 cm
- für ADS-B eine Antenne für 1090 MHz, für den Anfang ein senkrechter Draht von 6,9 cm
- für Wetterbilder [SatDump 1.2.2](https://github.com/SatDump/SatDump/releases/tag/1.2.2), separat installiert. Die portable Fassung entpackst du nach `%LOCALAPPDATA%\Programs\SatDump`. Eine Antenne für das 2-m-Band ist auf 137,9 MHz nur ein Versuch, besser geht ein V-Dipol mit zweimal 53 cm

## Starten

1. Ordner herunterladen: oben auf **Code**, dann **Download ZIP**, und entpacken.
2. `Start_OrbitPostcard.bat` doppelklicken. Fehlt Python, fragt die Datei zuerst nach und installiert es dann mit winget, dem Paketmanager von Windows. Warnt Windows vor einer heruntergeladenen Datei, wähle «Weitere Informationen» und «Trotzdem ausführen» oder «Ausführen». Ist Python schon installiert, geht auch ein Doppelklick auf `OrbitPostcard.pyw`. Fehlende Python-Pakete werden beim ersten Start installiert, dafür braucht es Internet.
3. Fehlt SDRconnect, steht das sofort oben im Fenster. **SDRconnect installieren** holt es mit winget von sdrplay.com, Lizenz und Installation bestätigst du selbst. Es geht auch über die Download-Seite. Liegt SDRconnect an einem ungewöhnlichen Ort, zeig dem Programm die Datei `SDRconnect.exe`.
4. Unter **Einstellungen** deinen Home-Standort auf der Karte wählen oder den Locator eingeben, zum Beispiel `JO62QM`. Bei einem genauen Punkt fragt das Programm danach, ob es das Bergprofil berechnen soll. Mit «Ja, berechnen» zeigt die Himmelskarte die Berge.
5. Unter **Einstellungen** SSTV-Frequenz und Zeitraum prüfen, beides gilt auch für die Aufnahme. Die Termine stehen bei [ARISS](https://www.ariss.org/upcoming-sstv-events.html).
6. **Automatische Aufnahme einschalten**. Sie arbeitet die angezeigte Liste ab. Mit den Filtern **SSTV** und **WetterSAT** wählst du, was darin steht.

Alles Weitere steht im Programm unter **Anleitung**.

Für ein Symbol auf dem Desktop öffne **Einstellungen**, geh ganz nach unten zu **Programm** und klick auf **Symbol auf Desktop anlegen**. Ein Symbol aus einer älteren Version bekommt so auch das neue Bild.

## Frequenzen

| Betriebsart | Frequenz | Stand |
|---|---|---|
| SSTV, Robot 36 | 437,550 MHz | ARISS Series 36, Dezember 2026 |
| APRS der ISS | 437,825 MHz | ARISS, 22.12.2026 |
| APRS in Europa | 144,800 MHz | |
| ADS-B, Flugzeuge | 1090 MHz | weltweit |
| Meteor-M2-3 und M2-4, LRPT | 137,900 und 137,100 MHz | Januar 2027 |

ARISS ändert Frequenzen und Zeiten manchmal kurzfristig. Aktuell ist die [Statusseite](https://www.ariss.org/current-status-of-iss-stations.html). Die SSTV-Frequenz stellst du im Programm unter «Einstellungen» ein, die APRS-Frequenz der ISS steht oben in `iss_kern.py`.

## Gut zu wissen

- Das Programm **empfängt nur** und sendet nie.
- Das Fenster ist eine Seite auf deinem eigenen Computer (`127.0.0.1`) und von aussen nicht erreichbar.
- Internet braucht es für die Bahndaten (CelesTrak, ersatzweise ARISS), den Vergleich mit der neuesten Version (GitHub, installiert wird nur nach einem Klick auf «Jetzt aktualisieren»), die Prüfung von Internet und Uhrzeit beim Start und mit «Erneut prüfen» (GitHub), die Kartenbilder (OpenStreetMap), die Geländedaten (einmal, rund 100 MB, Copernicus DEM bei AWS Open Data), den NASA-Livestream (YouTube) und die Angaben zu angeklickten Flugzeugen (adsb.lol, adsbdb.com). Der Empfang läuft auch ohne.
- Dein genauer Home-Standort liegt nur in deinem Windows-Profil (`AppData\Local\OrbitPostcard`), nicht im Programmordner. Aufnahmen und die Angaben für ARISS enthalten nur den 6-stelligen Locator. Geländedaten werden als ganze Kacheln von 1° geladen, der Server sieht den genauen Punkt also nie.
- ADS-B kann die empfangenen Meldungen an das offene Netzwerk [adsb.lol](https://www.adsb.lol) senden. Das ist aus, bis du es einschaltest. Standort, Name und Rufzeichen werden nicht gesendet, aber adsb.lol sieht deine Internetadresse, und die Flugzeuge verraten ungefähr deine Gegend. Die Daten sind dann unter CC0 frei.
- APRS kann als iGate arbeiten, das nur empfängt, und die Pakete an [APRS-IS](https://aprs-is.net) weitergeben, das Netz, aus dem aprs.fi seine Daten holt. Das ist aus, bis du Rufzeichen und Passcode einträgst und es einschaltest. Dein Standort wird nicht gesendet, dein Rufzeichen steht aber öffentlich bei jedem Paket. Der Passcode bleibt auf deinem Computer.
- Das Rohsignal braucht rund 1 MB pro Sekunde, also etwa 900 MB pro Überflug. Bei den Wettersatelliten sind es zwei Frequenzen, also rund 1,8 GB. Nach dem Dekodieren kommt es in den Papierkorb, es bleiben die Bilder und wenige MB Satellitendaten.

## Dateien

| Datei | Aufgabe |
|---|---|
| `Start_OrbitPostcard.bat` | prüft, ob Python da ist, installiert es auf Wunsch und startet das Programm |
| `OrbitPostcard.ico` | das Programmsymbol, für den Desktop und das Fenster |
| `OrbitPostcard.pyw` | startet die neueste Version im Ordner |
| `OrbitPostcard_v….pyw` | Hauptprogramm und lokaler Webserver |
| `pakete.py` | installiert beim ersten Start fehlende Python-Pakete |
| `iss_kern.py` | Bahn, Doppler, Steuerung von SDRconnect, FM-Empfänger |
| `sdr_suche.py` | findet SDRconnect und installiert es auf Wunsch |
| `startpruefung.py` | Prüfpunkte der Seite «Startprüfung» |
| `protokoll.py` | Meldungen mit Uhrzeit für die Seite «Log», Paket für Fehlermeldungen |
| `ariss_formular.py` | füllt das Bilderformular von ARISS aus, schickt es nie ab |
| `aktualisieren.py` | setzt nach einem Klick eine neuere Version ein |
| `film_fenster.py` | filmt den Überflug in einem unsichtbaren Browserfenster |
| `sstv_dekoder.py` | Robot-36-Dekoder |
| `aprs_dekoder.py` | APRS-Dekoder |
| `aprs_werte.py` | Wetterdaten und Telemetrie aus APRS-Paketen |
| `modul_adsb.py` | Modul ADS-B: Empfang, Verstärkung, Flugzeugliste |
| `adsb_dekoder.py` | ADS-B-Dekoder (Mode S, 1090 MHz) |
| `modul_wetter.py` | Modul WetterSAT: Bahnen der Meteor-Satelliten, ruft SatDump auf |
| `adsblol.py` | sendet Flugzeugmeldungen an adsb.lol, wenn eingeschaltet |
| `igate.py` | gibt APRS-Pakete an APRS-IS weiter, wenn eingeschaltet |
| `flugdaten.py` | Angaben zu Flugzeugen aus dem Internet |
| `gelaende.py` | Bergprofil aus dem Höhenmodell Copernicus |
| `film_index.py` | macht Filme spulbar |
| `fenster.html` | Oberfläche |
| `sprache.js` | englische Übersetzung, Vorlage für weitere Sprachen |

## Lizenz

[MIT](LICENSE) © 2026 Stefan (HB0TR). Entstanden mit Hilfe von Claude (Anthropic).

Dies ist ein privates Projekt ohne Verbindung zu ARISS, NASA, SDRplay oder SatDump. SatDump (GPL-3.0) ist nicht Teil von OrbitPostcard. Kartendaten © [OpenStreetMap](https://www.openstreetmap.org/copyright)-Mitwirkende. Angaben zu Flugzeugen © [adsb.lol](https://www.adsb.lol)-Mitwirkende, ODbL 1.0. Bergprofil: produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved. Die für das Copernicus-Programm zuständigen Organisationen haften nicht für die Verwendung des Copernicus WorldDEM-30.
