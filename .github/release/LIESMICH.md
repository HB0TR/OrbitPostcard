# Release-Texte / release notes

*English: a file `<version>.md` in this folder is the go-ahead for a release. Once it is on `main` and the Windows test has passed, GitHub publishes that version with the download.*

Eine Datei `<Version>.md` in diesem Ordner, zum Beispiel `1.9.0.md`, ist die Freigabe für den Release. Liegt sie auf `main` und ist der Test unter Windows bestanden, legt GitHub den Eintrag samt `OrbitPostcard.zip` selbst an. Ohne diese Datei wird nur getestet.

- **Stefan entscheidet jede Veröffentlichung.** Die Datei kommt erst nach seinem Ja auf `main`.
- «Jetzt aktualisieren» holt die Fassung direkt von `main`, auch ohne Release. Neue Versionen darum zuerst als Pull Request testen lassen.
- Der Inhalt wird unverändert zum Text des Eintrags, Englisch zuerst:

```markdown
**New since 1.8.1**
- …

**Neu seit 1.8.1**
- …
```

- Neue Ordner im Hauptverzeichnis (ausser `docs`) lassen «Jetzt aktualisieren» bei allen älteren Versionen scheitern. Der Test bemerkt das.
