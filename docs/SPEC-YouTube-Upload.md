# Spezifikation: Clips schneiden und auf YouTube hochladen

Status: **Version 1 umgesetzt in 1.2.0** (nur Plus-Variante) · Stand: 10.12.2026

> **Umsetzung 1.2.0:** Editor, Clip-Übersicht und Spielname wie beschrieben. Hochladen über die YouTube-Seite (6.6), ohne API. Abweichend von 4.2 läuft die Oberfläche in einem Edge-App-Fenster mit lokalem Server statt pywebview, um keine zusätzlichen Bibliotheken zu brauchen. Der direkte API-Upload (M3/M4) ist zurückgestellt.

## 1. Ziel

Gespeicherte Replays sollen sich direkt im Replay-Recorder leicht bearbeiten und auf YouTube hochladen lassen, ohne ein anderes Programm zu öffnen. Der Weg vom Tastendruck bis zum fertigen YouTube-Link soll unter einer Minute dauern.

**Kernablauf:**
1. Druck-Taste → Clip wird gespeichert (wie bisher).
2. Tray-Menü → „Letzten Clip bearbeiten …“ → Editor-Fenster öffnet sich.
3. Anfang und Ende festlegen (ziehen oder Taste drücken).
4. „Auf YouTube hochladen“ → Titel prüfen → Hochladen → Link wird angezeigt und in die Zwischenablage kopiert.

## 2. Umfang

### Version 1 (dieses Dokument)
- Clip-Übersicht: alle Clips im Replays-Ordner, mit Vorschaubild, Datum, Länge, Größe und Upload-Status.
- Editor: Video abspielen, **Anfang und Ende zuschneiden**, Ergebnis als neue Datei speichern.
- YouTube-Konto verbinden und trennen.
- Upload mit Titel, Beschreibung und Sichtbarkeit, mit Fortschrittsanzeige und Fortsetzung nach Verbindungsabbruch.
- Upload-Verlauf: Welcher Clip wurde wann hochgeladen (mit Link).

### Später (Version 2, nicht Teil dieser Spezifikation)
- Mittelteil herausschneiden (mehrere Abschnitte).
- Lautstärke von Mikrofon und Spiel getrennt ändern. Das setzt voraus, dass beide als getrennte Tonspuren aufgenommen werden; heute werden sie zu einer Spur gemischt.
- Eigenes Vorschaubild (Thumbnail) für YouTube.
- Playlist-Auswahl, Upload-Geschwindigkeit begrenzen.
- Weitere Ziele (z.B. Discord, Streamable).

### Ausdrücklich nicht geplant
- Ein vollwertiger Videoschnitt (Übergänge, Effekte, Text, mehrere Spuren).
- Automatisches Hochladen ohne Bestätigung.
- Original-Clips verändern oder löschen. Bearbeitungen erzeugen immer eine neue Datei.

## 3. Bedienung

### 3.1 Einstiegspunkte
Neue Einträge im Tray-Menü, direkt unter „Replay speichern“:
- **Letzten Clip bearbeiten …** öffnet den neuesten Clip im Editor.
- **Clips …** öffnet die Clip-Übersicht.

Neuer Untereintrag in den Einstellungen:
- **YouTube-Konto:** „Verbinden …“ oder „Verbunden als *Kanalname* – Trennen“.

Windows-Benachrichtigungen lassen sich über das Tray nicht zuverlässig anklicken. Deshalb läuft der Einstieg über das Menü und nicht über die Meldung „Replay gespeichert“.

### 3.2 Clip-Übersicht
- Liste oder Kacheln, neueste zuerst. Pro Clip: Vorschaubild, Name, Datum und Uhrzeit, Länge, Größe, Kennzeichen „auf YouTube“ mit Link.
- Aktionen: Bearbeiten, Hochladen, Im Ordner zeigen, In den Papierkorb verschieben (mit Rückfrage).
- Vorschaubilder werden einmalig mit ffmpeg erzeugt und zwischengespeichert (`%APPDATA%\Replay-Recorder\thumbs\`).

### 3.3 Editor
```
┌──────────────────────────────────────────────────────────┐
│                                                          │
│                     Videovorschau                        │
│                                                          │
├──────────────────────────────────────────────────────────┤
│ ▶  00:42.3 / 03:00.0                         🔊 ────●──  │
│ [▓▓▓▓|████████████████████████████|▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓]  │
│      ↑ Anfang 00:31.0                  Ende 02:14.5 ↑    │
│ Auswahl: 1:43.5                                          │
├──────────────────────────────────────────────────────────┤
│ [Anfang hier (I)] [Ende hier (O)] [Auswahl abspielen]    │
│                    [Als neue Datei speichern] [YouTube ▲]│
└──────────────────────────────────────────────────────────┘
```
- Zeitleiste mit einer Reihe kleiner Vorschaubilder, damit man Stellen schnell findet.
- Zwei Griffe für Anfang und Ende; der Bereich außerhalb ist abgedunkelt.
- Tastatur: Leertaste = Start/Pause, ←/→ = 1 s, Umschalt+←/→ = 1 Bild, I = Anfang setzen, O = Ende setzen.
- „Als neue Datei speichern“ legt `Replay_…_geschnitten.mp4` neben das Original.
- „YouTube“ schneidet (falls nötig) und öffnet danach den Upload-Dialog.

### 3.4 Upload-Dialog
- **Titel:** vorausgefüllt aus einer Vorlage, Standard `{spiel} – {datum}`, z.B. „Counter-Strike 2 – 10.12.2026 18:00“. Höchstens 100 Zeichen (YouTube-Grenze).
- **Beschreibung:** vorausgefüllt aus den Einstellungen, standardmäßig leer.
- **Sichtbarkeit:** Privat / Nicht gelistet / Öffentlich. Standard: Nicht gelistet. Siehe Abschnitt 6.1.
- Fest gesetzt und nicht abgefragt: Kategorie „Gaming“; „Nicht speziell für Kinder“ (YouTube verlangt diese Angabe).
- Während des Uploads: Fortschritt in %, MB/s, Restzeit, Abbrechen-Knopf.
- Danach: Link anzeigen, „Link kopieren“ (automatisch kopiert), „Auf YouTube öffnen“.

### 3.5 Spielname erkennen
Beim Speichern eines Clips merkt sich der Recorder das Programm im Vordergrund (z.B. `cs2.exe`). Daraus wird ein lesbarer Name, zunächst über eine kleine eingebaute Liste bekannter Spiele, sonst die Fensterbeschreibung des Programms. Er wird in `clips.json` gespeichert und für den Titel benutzt.

## 4. Technischer Aufbau

### 4.1 Eigener Prozess für Editor und Upload
Editor und Upload laufen in einem **eigenen Prozess**: `Replay-Recorder.exe --editor [Clip]`. Das Tray-Programm startet ihn nur.

Gründe:
- Die Aufnahme bleibt unberührt, auch wenn der Editor abstürzt oder hängt.
- Das Fensterframework braucht den Haupt-Thread; den belegt heute schon das Tray-Symbol.
- Es ist dieselbe exe, der Installer ändert sich kaum.

Ist der Editor schon offen, wird kein zweiter gestartet, sondern der Clip im offenen Fenster geladen. Dafür sorgt ein benannter Mutex plus eine lokale Nachricht.

### 4.2 Fenster: pywebview (WebView2)
Die Oberfläche ist HTML/CSS/JS in einem **nativen Fenster über pywebview**. pywebview nutzt Edge WebView2, das unter Windows 11 vorinstalliert ist.
- Abspielen über das normale `<video>`-Element: H.264 läuft überall. HEVC läuft nur, wenn Grafikkarte und Treiber es dekodieren können. Fehlt das, erzeugt der Editor automatisch eine kleine H.264-Vorschaudatei (720p, nur zum Anschauen).
- Python stellt dem Fenster Funktionen bereit (Clips auflisten, schneiden, hochladen); pywebview leitet die Aufrufe weiter.
- Alternativen wurden verworfen. Tkinter kann kein Video abspielen. Eine Browser-Seite mit lokalem Server wirkt wie eine Website und kann von anderen Programmen auf dem PC angesprochen werden.

### 4.3 Schneiden
Zwei Wege, Standard ist der genaue:

| Modus | Wie | Genauigkeit | Dauer für 3 min |
|---|---|---|---|
| **Genau** (Standard) | Neu kodieren mit demselben Encoder wie die Aufnahme (NVENC/AMF/QSV/x264, bestehende Funktion `video_args`), Ton als AAC neu kodieren | bildgenau | ca. 10–30 s mit Grafikkarte (zu messen) |
| Schnell | `-c copy`, Anfang springt auf das vorherige Schlüsselbild | ca. 2 s (Schlüsselbild alle 2 s) | 1–2 s |

- Der Export läuft mit niedriger Priorität (`BELOW_NORMAL`), damit Spiel und Aufnahme nicht ruckeln.
- Fortschritt kommt aus `ffmpeg -progress`.
- Qualität beim Neu-Kodieren: einen Schritt besser als die Aufnahme (CQ −2), damit kaum Verlust entsteht.
- Wird der ganze Clip unverändert hochgeladen, wird nicht neu kodiert.

### 4.4 YouTube-Anbindung
- **API:** YouTube Data API v3, `videos.insert` mit **fortsetzbarem Upload** (resumable). Der Upload läuft in Stücken zu 8 MB, nach einem Abbruch wird an der letzten bestätigten Stelle weitergemacht.
- **Anmeldung:** OAuth 2.0 für Desktop-Programme. Der Browser öffnet die Google-Anmeldung, die Antwort kommt über `http://127.0.0.1:<zufälliger Port>` zurück. PKCE und `state` werden geprüft.
- **Berechtigung:** nur `https://www.googleapis.com/auth/youtube.upload` (hochladen; kein Lesen oder Löschen von Videos). Für den Kanalnamen in der Anzeige wird zusätzlich `youtube.readonly` gebraucht. Ob das die Mühe wert ist, ist offen (siehe Abschnitt 8); ohne heißt es nur „Verbunden“.
- **Bibliotheken:** `google-auth-oauthlib` (Anmeldung) und `google-api-python-client` (Upload). Beide sind erprobt; die exe wird dadurch einige MB größer.
- **Zugangsdaten speichern:** Das Refresh-Token wird mit Windows-DPAPI verschlüsselt (`CryptProtectData`, nur für diesen Windows-Benutzer lesbar) in `%APPDATA%\Replay-Recorder\youtube_token.bin` abgelegt. Es steht nie in `settings.json` oder im Log.
- **Trennen:** Das Token wird bei Google widerrufen (`oauth2.googleapis.com/revoke`) und die Datei gelöscht.
- **Client-ID:** Sie gehört zum Google-Cloud-Projekt (Abschnitt 6). Sie wird beim Bauen aus einer nicht eingecheckten Datei `youtube_client.json` eingefügt und landet nicht im öffentlichen Repository. Bei Desktop-Programmen gilt sie laut Google ohnehin nicht als geheim, steht aber trotzdem nicht offen im Code.

### 4.5 Neue Dateien und Einstellungen
| Datei | Inhalt |
|---|---|
| `clips.json` | pro Clip: Spielname, Upload-Status, YouTube-ID/Link, Hochladedatum |
| `youtube_token.bin` | verschlüsseltes Refresh-Token |
| `thumbs\` | zwischengespeicherte Vorschaubilder |

Neue Einträge in `settings.json`:
| Schlüssel | Standard | Bedeutung |
|---|---|---|
| `youtube_title` | `"{spiel} – {datum}"` | Titelvorlage, Platzhalter `{spiel}`, `{datum}`, `{uhrzeit}` |
| `youtube_description` | `""` | Standardbeschreibung |
| `youtube_visibility` | `"unlisted"` | `private` / `unlisted` / `public` |
| `cut_mode` | `"exact"` | `exact` (genau) oder `fast` (schnell) |

### 4.6 Neue Abhängigkeiten
`pywebview`, `google-auth-oauthlib`, `google-api-python-client`. Erwartete Zunahme des Installers: ca. 10–20 MB (zu messen).

## 5. Fehlerfälle

| Fall | Verhalten |
|---|---|
| Kein Internet / Abbruch beim Upload | automatisch bis zu 5× fortsetzen (wachsende Pausen), danach „Erneut versuchen“; der Fortschritt geht nicht verloren, solange der Editor offen ist |
| Anmeldung abgelaufen oder widerrufen | Hinweis „YouTube-Konto neu verbinden“, nach erneuter Anmeldung geht der Upload weiter |
| Tageslimit der API erreicht (`quotaExceeded`) | „Das tägliche YouTube-Limit dieses Programms ist erreicht. Bitte morgen erneut versuchen.“ |
| Konto hat keinen YouTube-Kanal / Kanal ist gesperrt | Meldung mit Link zu YouTube, um einen Kanal anzulegen |
| Fenster wird während des Uploads geschlossen | Rückfrage „Upload abbrechen?“ |
| Clip ist während der Bearbeitung verschwunden | Meldung, Editor bleibt offen |
| Schneiden schlägt fehl | Meldung, Details im Log; Original bleibt unverändert |
| HEVC lässt sich nicht abspielen | automatisch Vorschaudatei erzeugen (Abschnitt 4.2) |

## 6. Voraussetzungen und Einschränkungen von Google ⚠️

Dieser Abschnitt entscheidet, für wen die Funktion praktisch nutzbar ist. Die Angaben sind recherchiert, müssen aber vor der Umsetzung in der Google Cloud Console nachgeprüft werden.

### 6.1 Uploads sind zunächst nur privat
Google: Videos, die über `videos.insert` aus **nicht geprüften API-Projekten** (angelegt nach dem 28.07.2020) hochgeladen werden, werden auf **„Privat“ beschränkt**. Erst nach einem **Compliance-Audit** durch YouTube können Videos direkt öffentlich oder nicht gelistet hochgeladen werden. Beantragt wird das Audit über das Formular „YouTube API Services – Audit and Quota Extension“.
→ Bis das Audit durch ist, ist jedes hochgeladene Video privat und lässt sich nicht teilen. Das muss vor der Umsetzung in der Praxis getestet werden. Der Upload-Dialog weist bis dahin klar darauf hin.

### 6.2 Tageslimit für alle Nutzer zusammen
Das Kontingent gilt **pro Google-Cloud-Projekt, also für alle Nutzer des Programms zusammen**. Der Standard sind 10.000 Einheiten pro Tag. Zu den Kosten eines Uploads widersprechen sich die Google-Seiten: Genannt werden 1.600 Einheiten (≈ 6 Uploads pro Tag insgesamt) und an anderer Stelle 100 Einheiten. Mehr Kontingent gibt es ebenfalls nur über das Audit.

### 6.3 Anmeldung ohne geprüfte App
`youtube.upload` ist eine „sensible“ Berechtigung. Ohne Google-Prüfung der App gilt:
- **Testmodus:** höchstens 100 eingetragene Test-Nutzer, und die **Anmeldung läuft nach 7 Tagen ab**. Man müsste sich also jede Woche neu verbinden.
- **Veröffentlicht, aber ungeprüft:** Bei der Anmeldung erscheint die Warnung „Google hat diese App nicht überprüft“ (weiter über „Erweitert“). Es gibt ein Limit von 100 Nutzern über die gesamte Lebensdauer des Projekts.
- **Geprüft:** keine Warnung, kein Nutzerlimit. Dafür braucht es eine Startseite, eine Datenschutzerklärung (z.B. über GitHub Pages) und ein Demovideo. Die Prüfung kann Wochen dauern.

### 6.4 Was du einmalig selbst tun musst
Das geht nur mit deinem Google-Konto, nicht durch mich:
1. In der Google Cloud Console ein Projekt anlegen (z.B. „Replay-Recorder“).
2. „YouTube Data API v3“ aktivieren.
3. Den OAuth-Zustimmungsbildschirm einrichten (App-Name, Support-E-Mail, Berechtigung `youtube.upload`).
4. Einen OAuth-Client vom Typ „Desktop-App“ anlegen und die JSON-Datei als `youtube_client.json` in den Projektordner legen.
5. Optional, für öffentliche Uploads: das Audit beantragen (Abschnitt 6.1).

**Empfehlung:** Mit Schritt 1–4 im Testmodus starten, dich (und ggf. Freunde) als Test-Nutzer eintragen und testen. Wenn es sich bewährt, das Audit beantragen. Den Editor (Meilenstein 1) kann man unabhängig davon sofort benutzen.

### 6.5 Wie Plays.tv das gemacht hat
Plays.tv (2015–2019, ursprünglich von Raptr) hatte ebenfalls einen einfachen Schnitt-Editor und ein „Teilen auf YouTube“. Die Rahmenbedingungen waren aber andere:
- **Hochladen auf eigene Server:** Der Hauptweg war ein Upload auf plays.tv per Klick. Das Teilen lief über diese eigene Plattform. YouTube war ein Zusatzweg; Testberichte beschreiben ihn teils nur als manuellen Upload der lokalen Datei.
- **Firma mit geprüfter Google-App:** Als Unternehmen mit großer Nutzerzahl hatte Plays.tv eine von Google geprüfte App und ausreichend API-Kontingent.
- **Ältere Regeln:** Die Beschränkung auf „Privat“ für ungeprüfte API-Projekte gilt erst für Projekte, die nach dem 28.07.2020 angelegt wurden. Plays.tv wurde im Dezember 2019 eingestellt und war davon nie betroffen.

Wie genau der YouTube-Upload technisch lief (direkt aus dem Programm oder über die Server von Plays.tv), ist nicht mehr sicher nachvollziehbar, da die Hilfeseiten offline sind. Für uns entscheidend: Den gleichen Komfort gibt es heute nur mit Prüfung und Audit durch Google (6.1–6.3). Das ist für Einzelpersonen kostenlos möglich, dauert aber und braucht Datenschutzerklärung, Startseite und Demovideo.

### 6.6 Alternative ohne YouTube-API: Upload über die YouTube-Seite
Ein Weg ganz ohne Google-Projekt, Limits und Prüfung:
1. Im Editor schneiden, dann auf „Auf YouTube hochladen“ klicken.
2. Das Programm exportiert den Clip, öffnet `https://www.youtube.com/upload` im Standardbrowser und zeigt die fertige Datei im Explorer markiert an. Der Titel wird in die Zwischenablage kopiert.
3. Die Datei ins Browserfenster ziehen und den Titel einfügen.

Vorteile: funktioniert sofort für jeden (auch Freunde), Videos können sofort öffentlich sein, kein Tageslimit, keine Zugangsdaten im Programm.
Nachteil: zwei, drei Handgriffe mehr, kein Fortschritt und kein Link im Programm.

**Empfehlung:** Version 1 mit diesem Weg umsetzen (M1–M2 plus 6.6). Den direkten API-Upload (M3) erst bauen, wenn du dich für Google-Projekt und Audit entscheidest. Dann ersetzt er 6.6 als Standard, und 6.6 bleibt als Ausweichweg.

## 7. Umsetzung in Meilensteinen

| # | Inhalt | Braucht Google-Projekt? |
|---|---|---|
| M1 | Editor-Prozess, pywebview-Fenster, Abspielen, Zuschneiden, „Als neue Datei speichern“, Tray-Einträge | nein |
| M2 | Clip-Übersicht mit Vorschaubildern, `clips.json`, Spielname erkennen, Upload über die YouTube-Seite (6.6) | nein |
| M3 | YouTube verbinden/trennen, Upload mit Fortschritt und Fortsetzung, Verlauf | ja |
| M4 | Fehlerfälle, Texte, README, Installer, Release 1.2.0 | ja |

## 8. Offene Fragen

1. **Wer soll hochladen können?** Nur du, oder auch Freunde mit ihrem eigenen Konto? Bei Freunden teilen sich alle das Tageslimit (6.2), und es gelten die Anmeldegrenzen (6.3).
2. **Schnitt-Modus:** Ist „genau“ (kurz warten, bildgenau) als Standard richtig, oder lieber „schnell“?
3. **Standard-Sichtbarkeit:** „Nicht gelistet“ in Ordnung? Bis zum Audit wird ohnehin alles privat (6.1).
4. **Kanalname anzeigen:** Ist das die zusätzliche Leseberechtigung `youtube.readonly` wert?
5. **Audit beantragen:** Willst du das nach den ersten Tests angehen? Nur dann sind direkt teilbare Uploads möglich.

## 9. Abnahmekriterien

- Ein 3-Minuten-Clip lässt sich in unter 1 Minute zuschneiden und hochladen (bei normaler Internetleitung).
- Ein genauer Schnitt weicht höchstens 1 Bild von der gewählten Stelle ab. Bild und Ton bleiben synchron.
- Während Editor, Export und Upload läuft die Aufnahme ohne Lücken weiter. Die GPU-Last durch den Export bleibt beim Spielen unauffällig (zu messen).
- Ein unterbrochener Upload (Netzwerk kurz aus) wird ohne Neustart von vorn fortgesetzt.
- Nach „Trennen“ ist das Token bei Google widerrufen und lokal gelöscht.
- Kein Token oder Client-Geheimnis steht im Log, in `settings.json` oder im Repository.
- Alle Texte verwenden echte Umlaute.
