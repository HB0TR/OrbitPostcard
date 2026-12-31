# OrbitPostcard

[English](README.md) | **Deutsch**

**Postkarten aus der Umlaufbahn.** OrbitPostcard empfängt SSTV-Bilder und APRS-Pakete der Internationalen Raumstation mit einem SDRplay-Empfänger. Das Programm steuert SDRconnect, führt die Frequenz dem Doppler nach, nimmt den Überflug auf und dekodiert die Bilder live, Zeile für Zeile.

**Film: So funktioniert es (1:34)**

[![Erklärfilm auf YouTube](docs/film.jpg)](https://youtu.be/Fn0uWSR2tqQ)

![Hauptfenster](docs/fenster.png)

> **Stand:** Testversion 0.12.0. Der Empfang mit SDRconnect ist an echter Hardware geprüft (RSP2, SDRconnect 1.0.12, Windows), APRS auch mit echten Stationen auf 144,800 MHz. Die SSTV-Dekodierung ist bisher mit fremden Aufnahmen und Testsignalen geprüft, ein Bild direkt von der ISS steht noch aus.

## Was es kann

- Überflüge berechnen, mit Countdown und Himmelskarte
- automatisch aufnehmen, Ton und Rohsignal (IQ), mit Doppler-Korrektur
- SSTV im Modus Robot 36 live dekodieren, danach nochmals gründlich auf zwei unabhängigen Wegen
- APRS (1200 Baud) dekodieren, mit Karte und Export als Text und CSV
- ausserhalb der SSTV-Aktionen von selbst auf die APRS-Frequenz der ISS wechseln
- Wasserfall, Pegelanzeige, Antennenumschaltung, Rauschsperre
- den Überflug als Film aufnehmen
- Oberfläche auf Deutsch und Englisch, oben rechts umschaltbar

## Was du brauchst

- Windows 10 oder 11
- einen SDRplay-Empfänger und [SDRconnect](https://www.sdrplay.com/) 1.0.12 (mit anderen Versionen nicht geprüft)
- [Python](https://www.python.org/downloads/) 3.10 oder neuer
- Brave, Chrome oder Edge
- eine Antenne für 2 m und 70 cm

## Starten

1. Ordner herunterladen: oben auf **Code**, dann **Download ZIP**, und entpacken.
2. `OrbitPostcard.pyw` doppelklicken. Fehlende Python-Pakete werden beim ersten Start installiert, dafür braucht es Internet.
3. Unter **Einstellungen** deinen Locator eingeben, zum Beispiel `JO62QM`.
4. Unter **Einstellungen** den SSTV-Zeitraum prüfen. Die Termine stehen bei [ARISS](https://www.ariss.org/upcoming-sstv-events.html).
5. Überflug auswählen und **Automatische Aufnahme einschalten**.

Alles Weitere steht im Programm unter **Anleitung**.

## Frequenzen

| Betriebsart | Frequenz | Stand |
|---|---|---|
| SSTV, Robot 36 | 437,550 MHz | ARISS Series 36, Dezember 2026 |
| APRS der ISS | 437,825 MHz | ARISS, 22.12.2026 |
| APRS in Europa | 144,800 MHz | |

ARISS ändert Frequenzen und Zeiten manchmal kurzfristig. Aktuell ist die [Statusseite](https://www.ariss.org/current-status-of-iss-stations.html). Die Werte stehen oben in `iss_kern.py`.

## Gut zu wissen

- Das Programm **empfängt nur** und sendet nie.
- Das Fenster ist eine Seite auf deinem eigenen Computer (`127.0.0.1`) und von aussen nicht erreichbar.
- Internet braucht es für die Bahndaten (CelesTrak), die Kartenbilder (OpenStreetMap) und den NASA-Livestream (YouTube). Der Empfang läuft auch ohne.
- Das Rohsignal braucht rund 1 MB pro Sekunde, also etwa 700 MB pro Überflug.

## Dateien

| Datei | Aufgabe |
|---|---|
| `OrbitPostcard.pyw` | startet die neueste Version im Ordner |
| `OrbitPostcard_v….pyw` | Hauptprogramm und lokaler Webserver |
| `iss_kern.py` | Bahn, Doppler, Steuerung von SDRconnect, FM-Empfänger |
| `sstv_dekoder.py` | Robot-36-Dekoder |
| `aprs_dekoder.py` | APRS-Dekoder |
| `film_index.py` | macht Filme spulbar |
| `fenster.html` | Oberfläche |
| `sprache.js` | englische Übersetzung, Vorlage für weitere Sprachen |

## Lizenz

[MIT](LICENSE) © 2026 Stefan (HB0TR). Entstanden mit Hilfe von Claude (Anthropic).

Dies ist ein privates Projekt ohne Verbindung zu ARISS, NASA oder SDRplay. Kartendaten © [OpenStreetMap](https://www.openstreetmap.org/copyright)-Mitwirkende.
