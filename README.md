# Schulblick

**Ein privater Familienüberblick für das Schulportal Hessen.**
Schulblick meldet sich mit dem Elternkonto an und sammelt für jedes Kind alles Wichtige: Hausaufgaben,
Klassenarbeiten, Vertretungen, Schultermine, Stundenpläne, Anwesenheit und aktuelle Nachrichten. Jedes
Familienmitglied bekommt daraus eine übersichtliche Ansicht, die auch auf dem Handy gut funktioniert. Eltern sehen
alle Kinder, jedes Kind sieht nur seine eigenen Einträge, im gleichen Aufbau.

> Inoffiziell. Kein Angebot des Hessischen Kultusministeriums oder des Schulportals Hessen. Gebaut für die private
> Nutzung durch eine Familie mit ihren eigenen Zugangsdaten. Bitte zurückhaltend abfragen und die Regeln der Schule
> beachten.

<p align="center">
  <img src="docs/parent-view.png" alt="Elternansicht mit drei Kindern (anonymisierte Testdaten)" width="62%">
  &nbsp;
  <img src="docs/child-view-mobile.png" alt="Kinderansicht auf dem Handy im Dunkelmodus (anonymisierte Testdaten)" width="30%">
</p>
<p align="center"><sub>Elternansicht am Rechner und Kinderansicht auf dem Handy im Dunkelmodus. Die Screenshots zeigen anonymisierte Testdaten.</sub></p>

---

## Inhalt

- [Funktionen](#funktionen)
- [So funktioniert es](#so-funktioniert-es)
- [Wer sieht was](#wer-sieht-was)
- [Familienkalender](#familienkalender)
- [Outlook-Import](#outlook-import)
- [KI-Zusatz (optional)](#ki-zusatz-optional)
- [Aufbau des Projekts](#aufbau-des-projekts)
- [Konfiguration](#konfiguration)
- [Installation auf dem Server](#installation-auf-dem-server)
- [Betrieb](#betrieb)
- [Entwicklung](#entwicklung)
- [Sicherheit und Datenschutz](#sicherheit-und-datenschutz)
- [Bekannte Grenzen](#bekannte-grenzen)
- [Ausblick](#ausblick)
- [Dank](#dank)

## Funktionen

| Bereich | Quelle im Portal | Hinweise |
|---|---|---|
| **Die nächsten Tage** | Kalender, Vertretungsplan, Klassenarbeiten | Eine Karte pro Tag für die kommenden 7 Tage, farblich nach Kind |
| **Hausaufgaben** | *Mein Unterricht* → Aktuelle Einträge | Offen oder erledigt; Hinweis bei Aufgaben, die älter als drei Wochen sind |
| **Klassenarbeiten und Lernkontrollen** | Kalender (*Klausurplaner*) | Zuordnung zum Kind über die Lerngruppe, Vorschau über 10 Wochen |
| **Vertretungsplan** | *Vertretungsplan* | Nur Zeilen für die Klassen der Kinder; „falls belegt“, wenn die Kurswahl unklar ist |
| **Nachrichten** | *Nachrichten* (verschlüsselt) | Die letzten 5 Tage mit Text, zugeordnet über die Empfängergruppen |
| **Anwesenheit** | *Mein Unterricht* → Anwesenheiten | Entschuldigt, fehlend, verspätet (Anzahl und Minuten), offene Entschuldigungen; „pro Fach“ zeigt sie je Kurs und nimmt aufgeklappt die ganze Breite ein |
| **Stundenplan** | *Stundenplan* | Klassenplan mit Fach, Lehrkraft und Raum; Religion bzw. Ethik wird aus den Kursen des Kindes erkannt. Das Portal liefert nur das Kürzel der Lehrkraft; den Namen ergänzt Schulblick aus *Mein Unterricht* und den Kursmappen (Kürzel und voller Name als Tooltip) |
| **Dateien** | *Mein Unterricht* → Kursmappen | Anhänge der Lehrkräfte (Arbeitsblätter, Fotos, PDFs) bei der Hausaufgabe und im Block „Dateien“, siehe [unten](#dateien-aus-den-kursmappen) |
| **Neu seit dem letzten Besuch** | alle Bereiche | Neue oder geänderte Einträge sind mit *neu* markiert |
| **Abrufstatus** | – | Eltern sehen, wann jeder Bereich zuletzt abgerufen wurde und ob Fehler auftraten |
| **KI-Zusatz** (optional) | Nachrichten + alle Bereiche | Kurzfassung jeder Nachricht, Aufgaben und Fristen in „Die nächsten Tage“, Zuordnung als Rückfall, Morgenübersicht um 06:15, siehe [unten](#ki-zusatz-optional) |
| **Familienkalender** | eigene Einträge + Schule | Gemeinsamer Kalender mit Rechten pro Person und ICS-Abo fürs Handy, siehe [unten](#familienkalender) |

Die Oberfläche funktioniert auf dem Handy und lässt sich zum Startbildschirm hinzufügen. Sie hat einen hellen und
einen dunklen Modus und lädt keine externen Schriften oder Skripte. Der Knopf **Farbe** rechts neben den Reitern
schaltet zwischen automatisch (wie das Gerät), hell und dunkel um; die Wahl gilt pro Gerät (Cookie).

**Eigene Anordnung.** Jeder Block der Übersicht lässt sich über seine Überschrift ein- und ausklappen. Mit
**⇄ Anordnen** in der Sprungleiste werden die Sprungmarken verschiebbar (ziehen mit Maus oder Finger, oder mit
← und →); **Fertig** ordnet die Blöcke darunter genauso an, **Standard** stellt die ursprüngliche Reihenfolge wieder
her. Reihenfolge und eingeklappte Blöcke werden pro Konto auf dem Server gespeichert (`users.layout`) und gelten
damit auf allen Geräten. Ein Sprung zu einem eingeklappten Block klappt ihn auf, ohne das zu speichern.

## So funktioniert es

```mermaid
flowchart LR
    SPH["Schulportal Hessen<br/>(Elternkonto)"] -->|"Anmeldung, HTML-Seiten,<br/>AJAX + AES"| W["worker<br/>APScheduler · httpx"]
    W -->|"auslesen · zuordnen · vergleichen"| DB[("SQLite<br/>/data")]
    W <-.->|"optional: Kurzfassung,<br/>Aufgaben, Morgenübersicht"| AI["Anthropic API<br/>Haiku 5.5"]
    DB --> WEB["web<br/>FastAPI · Jinja2"]
    WEB --> NGINX["nginx (Host)<br/>TLS · Ratenbegrenzung"]
    NGINX --> P["Eltern"]
    NGINX --> K["Kinder"]
```

Zwei Container teilen sich eine SQLite-Datenbank:

* **worker** meldet sich am Portal an, ruft die Bereiche nach Zeitplan ab, liest die Seiten aus, ordnet jeden
  Eintrag den betroffenen Kindern zu und speichert ihn mit den Zeitstempeln `first_seen` und `changed_at`. Nur
  dieser Container kennt die Zugangsdaten zum Portal und den optionalen KI-Schlüssel.
* **web** liefert Anmeldung und Übersicht aus. Er spricht nie mit dem Portal.

**Zeitplan** (Europe/Berlin): an Schultagen 06:15–16:45 alle 30 Minuten; 19:00 und 21:00 vor Schultagen;
am Wochenende 08:05 und 18:05; Kalender täglich um 05:30; Stundenpläne sonntags; Morgenübersicht (mit KI) um 06:15; Datenbanksicherung jede Nacht um 03:30.

**Ablauf im Portal.** Die Anmeldung läuft über `login.schulportal.hessen.de` → `connect.schulportal.hessen.de` →
`start.schulportal.hessen.de` (Sitzungscookie `sid`). Nach 15 Minuten oder wenn die Sitzung abläuft, meldet sich
Schulblick neu an. Nachrichten sind verschlüsselt: Schulblick schickt einen zufälligen Schlüssel, verpackt mit dem
öffentlichen RSA-Schlüssel des Portals, prüft die Antwort und entschlüsselt dann die Inhalte (AES-256-CBC im
OpenSSL-Format „Salted__“). Wenn Schulblick den Text einer Nachricht lädt, gilt sie im Portal als gelesen.

## Wer sieht was

Jeder Eintrag trägt die Liste der Kinder, die er betrifft. Die Regeln stehen in
[`src/schulblick/sync/assign.py`](src/schulblick/sync/assign.py):

* **Klassenarbeiten und Lernkontrollen**: Der Kalendereintrag nennt eine Lerngruppe
  (`Französisch g8a (081F01-GYM)`). Sie wird mit den Kursen abgeglichen, die das Kind in *Mein Unterricht* hat.
* **Andere Schultermine**: Die Zielgruppe wird aus dem Text gelesen (`JG5-7`, `G9+R9`, `5. und 6. Klassen`,
  `Unterstufe`, `Q1` …). Ohne Angabe gilt der Termin für die ganze Familie. Termine mit einem Stichwort aus
  `parent_only_keywords` (z. B. *Elternabend*) sehen die Kinder nicht.
* **Vertretungen**: Zeilen, in denen die Klasse des Kindes steht. „Sicher“, wenn das Fach in dieser Stunde im
  Stundenplan des Kindes steht, sonst mit dem Hinweis „falls belegt“.
* **Nachrichten**: Gruppen wie *Eltern …* sehen nur die Eltern. Gruppen wie *Lernende* oder *SuS* sehen zusätzlich
  die passenden Kinder. Nachrichten, die persönlich an die Eltern gehen, bleiben bei den Eltern.

**Nachhilfe-Konto** (`role = "tutor"`): sieht für die in `children` genannten Kinder nur Hausaufgaben,
Klassenarbeiten, „Die nächsten Tage“, Stundenpläne und den Kalender. Im Kalender erscheinen Schultermine und Familieneinträge
dieser Kinder sowie Einträge für die ganze Familie, aber nichts „Nur Mama und Papa“. Nachrichten, Vertretungsplan,
Anwesenheit, Abrufstatus und die KI-Morgenübersicht gibt es für dieses Konto nicht. Die Nachhilfe kann
eigene Termine für ihre Kinder eintragen und nur diese ändern; Eltern und das gewählte Kind sehen sie.

Die Rechte werden beim Zusammenstellen der Übersicht geprüft (`OverviewBuilder`), nicht erst in den Vorlagen.
Tests stellen sicher, dass kein Kind die Daten eines Geschwisters sieht.

## Familienkalender

Unter **Kalender** führt die Familie einen gemeinsamen Kalender. Er zeigt vier Wochen am Stück, Woche für Woche
mit A-/B-Woche, und mischt eigene Einträge mit den Schulterminen.

<p align="center">
  <img src="docs/calendar-parent.png" alt="Familienkalender in der Elternansicht (Testdaten)" width="70%">
</p>

* **Eintragen dürfen alle.** Ohne Uhrzeit ist ein Termin ganztägig; mit „bis Datum“ geht er über mehrere Tage.
  Ein Tipp auf ein Datum öffnet das Formular für diesen Tag.
* **Wiederkehrende Termine:** täglich, wöchentlich, alle 2 Wochen, monatlich oder jährlich, optional mit Enddatum.
  Mit „nicht in den Schulferien und an schulfreien Tagen“ fallen Termine wie das Training automatisch aus, wenn der
  Schulkalender Ferien, Feiertage oder unterrichtsfreie Tage meldet. Einzelne Termine einer Serie lassen sich
  absagen, ohne die Serie zu löschen; Änderungen am Formular gelten für die ganze Serie.
* **Für wen?** Eltern wählen „Ganze Familie“, einzelne Kinder oder „Nur Mama und Papa“. Kinder wählen
  „Nur für mich“ oder „Für die ganze Familie“; für Geschwister können sie nichts eintragen.
* **Wer sieht was?** Eltern sehen alles. Kinder sehen ihre eigenen Einträge, Einträge mit ihrem Namen und die für
  die ganze Familie.
* **Wer darf ändern?** Kinder bearbeiten und löschen nur, was sie selbst angelegt haben; Eltern alles. Löschen
  verlangt ein zusätzliches Häkchen.
* **Schultermine** (Arbeiten, Lernkontrollen, Ferien, Schulveranstaltungen, Vertretungen) erscheinen gestrichelt
  und nur zum Lesen, mit denselben Sichtbarkeitsregeln wie in der Übersicht.
* **Die nächsten Tage** in der Übersicht enthalten auch die Familientermine; neue Einträge anderer erscheinen unter
  „Neu seit deinem letzten Besuch“.
* **Kalender-Abo:** Jede Person hat unter *Kalender → Kalender-Abo* einen eigenen Link (`/ics/<token>.ics`) für
  iPhone, Google oder Outlook. Er enthält genau das, was die Person im Schulblick sieht, und lässt sich jederzeit
  durch einen neuen ersetzen. Der Link funktioniert ohne Anmeldung und ist deshalb wie ein Passwort zu behandeln.

Gespeichert wird in der Tabelle `family_events` (`audience` ist eine Liste von Kinder-IDs, `["*"]` für alle oder
`["parents"]`; Serien über `repeat`, `repeat_until`, `exdates` und `skip_holidays`). Serien werden beim Anzeigen
und im ICS-Abo in einzelne Termine aufgelöst, damit ausgelassene Ferientage auch im Handykalender fehlen. Rechte und Prüfung des Formulars stehen in
[`src/schulblick/web/family.py`](src/schulblick/web/family.py), Kalenderansicht und ICS in
[`src/schulblick/web/calendar.py`](src/schulblick/web/calendar.py).

## Dateien aus den Kursmappen

Lehrkräfte hängen an Einträge in *Mein Unterricht* oft Dateien. Das Portal zeigt sie nur in der Kursmappe eines
Kurses (`meinunterricht.php?a=sus_view`), nicht unter „Aktuelle Einträge“. Schulblick macht daraus:

* **Wann gelesen wird:** Nach jedem Abruf von *Mein Unterricht* liest der worker die Kursmappen der Kurse, in denen
  ein Eintrag neu ist oder sich geändert hat. Einmal nachts (05:30) liest er alle Kursmappen des laufenden
  Halbjahrs, mit Pausen zwischen den Seiten.
* **Was gespeichert wird:** alle Dateien von Unterrichtseinträgen der letzten drei Monate (92 Tage), sofort beim
  Lesen. Ältere Einträge werden nicht mehr gelistet, ihre Dateien jede Nacht gelöscht. Schlägt ein Download fehl,
  erscheint die Datei mit „laden“; ein Klick merkt sie vor, der worker holt sie innerhalb einer Minute.
* **Grenzen:** höchstens 25 MB pro Datei („zu groß, nur im Schulportal“) und 1 GB insgesamt.
* **Anzeige:** bei der Hausaufgabe und im Block „Dateien“ der Übersicht (letzte 10 Tage, pro Kind). Der Reiter
  **Dateien** (`/dateien`) ist das Archiv: alle Dateien der drei Monate chronologisch, nach Monat gruppiert und nach
  Kind filterbar. PDFs und Bilder öffnen im Browser, alles andere wird heruntergeladen, nie als Webseite angezeigt.
* **Rechte:** wie überall – Kinder sehen die Dateien ihrer eigenen Kurse, Nachhilfe die ihrer Kinder, Eltern alle.
* **Ablage:** `/data/files/<id>.<endung>` im Volume `schulblick-data` (nicht in der nächtlichen Sicherung; die
  Dateien lassen sich jederzeit neu aus dem Portal holen).

Technik: Der Download-Link wird wie im Skript des Portals (`sus_view.js`) aus Kursnummer, Kind, Eintrag und
Dateiname gebildet: `meinunterricht.php?a=downloadFile&id=…&p=…&e=…&f=…`.

## Outlook-Import

Unter *Kalender → Outlook-Import* holen Mama und Papa Termine aus Outlook (oder jeder anderen .ics-Quelle) in den
Familienkalender. Bei jedem Import legen sie fest, wer die Termine sieht; ohne Auswahl nur die Eltern. Termine, die
in Outlook als *privat* markiert sind, erscheinen wahlweise als „Privater Termin“ ohne Details, normal oder gar nicht.

| Weg | Wofür | Verhalten |
|---|---|---|
| **Outlook-Kalender verbinden** | dauerhaft aktuell | Veröffentlichungs-Link aus Outlook im Web (outlook.com oder Microsoft 365: Einstellungen → Kalender → Freigegebene Kalender → *Kalender veröffentlichen* → ICS-Link). Der worker holt ihn jede Stunde (Minute 20); die Termine sind im Schulblick nur zum Lesen und werden bei jedem Abruf komplett ersetzt. |
| **Datei importieren** | einmalig übernehmen | .ics-Datei, z. B. aus dem klassischen Outlook (*Datei → Kalender speichern*). Die Termine werden normale, bearbeitbare Familientermine. Einfache Serien bleiben Serien, kompliziertere (z. B. „jeden 2. Donnerstag im Monat“) werden für zwei Jahre als Einzeltermine angelegt. Erneutes Hochladen aktualisiert statt zu verdoppeln. |

Zeitzonen aus Outlook (z. B. „W. Europe Standard Time“), Sommerzeitwechsel, Ausnahmen (EXDATE) und abgesagte
Termine werden berücksichtigt. Links müssen `https://` oder `webcal://` sein und dürfen nicht ins Heimnetz zeigen;
Dateien und Kalender sind auf 5 MB begrenzt. Code: [`src/schulblick/ics_import.py`](src/schulblick/ics_import.py).

## KI-Zusatz (optional)

Mit einem Anthropic-API-Schlüssel ergänzt der worker vier Dinge. Ohne Schlüssel, bei leerem Guthaben oder wenn die
API nicht antwortet, zeigt Schulblick einfach wie bisher die Originaltexte. Die KI ist ein Zusatz, keine Abhängigkeit.

| Funktion | Wann | Was man sieht |
|---|---|---|
| **Kurzfassung** | einmal pro neuer oder geänderter Nachricht, direkt nach dem Abruf | 2–3 Sätze unter dem Betreff; der Originaltext bleibt aufklappbar |
| **Aufgaben und Fristen** | im selben Aufruf | Abschnitt „☐ Unterschrift … bis Di 27.10.“ an der Nachricht; Aufgaben mit Datum zusätzlich als *Aufgabe* in „Die nächsten Tage“ |
| **Zuordnung als Rückfall** | nur wenn die Regeln in `assign.py` kein Kind finden | Die Nachricht bekommt die Kinder, die die KI aus Empfängern und Text erkennt. Kinder sehen sie nur, wenn sie an Lernende ging. |
| **Morgenübersicht** | täglich um `digest_time` (06:15), nach einem frischen Abruf | Karte „Heute früh“ oben, eingeklappt mit einem Satz zum Wichtigsten; per Klick Stichpunkte pro Kind, „Alle“ und „Familie“ (siehe unten) |

**Morgenübersicht im Detail.** Die Karte ist beim Aufruf zugeklappt und zeigt nur die Kopfzeile. Aufgeklappt
steht jedes Kind in seiner Farbe, danach „Alle“ (betrifft alle Kinder) und „Familie“ (Termine heute und morgen).
Jeder Stichpunkt hat links Datum oder Uhrzeit, rechts höchstens zwölf Wörter; der Rand zeigt die Art (rot Arbeit,
gelb Ausfall/Vertretung, grün Frist oder Termin, grau Hausaufgaben und Sonstiges). Offene Hausaufgaben erscheinen als
ein Punkt mit Fächerliste, reine Hinweise ohne Handlung (Beratungsangebote, Kontaktdaten) fallen weg. Eltern sehen
alle Kinder, ein Kind nur sich selbst und die Familie, in der Du-Form. Gespeichert wird JSON
(`{headline, sections: [{name, items: [{text, when, kind}]}]}`); ältere Übersichten als Fließtext werden weiter angezeigt.

**Technik.** Modell `claude-haiku-5-5` mit erzwungenem Werkzeugaufruf (`record_message` für Nachrichten,
`record_digest` für die Morgenübersicht), damit die Antwort immer gültiges JSON ist. Die Daten für die
Morgenübersicht gehen zeilenweise mit Fach und Datum an die KI, damit sie keine Angaben aus verschiedenen Einträgen
vermischt. Ergebnisse liegen in SQLite (`message_ai`, `daily_digests`); jede Nachricht wird nur einmal
geschickt, außer ihr Text ändert sich. Nach drei Fehlversuchen gibt der worker eine Nachricht auf. Jeder Aufruf
landet mit Tokenzahl in `ai_usage`; die Eltern sehen im Abrufstatus die Aufrufe des Tages und den letzten Fehler.
`max_calls_per_day` ist eine zweite Bremse neben dem Ausgabenlimit in der Console. Code:
[`src/schulblick/ai.py`](src/schulblick/ai.py).

**Einrichten.**

1. In der [Anthropic Console](https://console.anthropic.com) einen eigenen Arbeitsbereich `schulblick` anlegen,
   dort ein Ausgabenlimit (z. B. 20 $ im Monat) setzen und einen API-Schlüssel erzeugen.
2. Auf dem Server: `sudo bash deploy/ki-schluessel.sh` – fragt den Schlüssel verdeckt ab, legt ihn als
   `secrets/anthropic_key` (Benutzer 10001, Rechte 0400) ab, startet den worker neu und zeigt `ai-status`.
3. Ausschalten: `sudo bash deploy/ki-schluessel.sh --aus` oder `[ai] enabled = false`.

| Schlüssel in `[ai]` | Standard | Bedeutung |
|---|---|---|
| `enabled` | `true` | KI nutzen, sofern ein Schlüssel da ist |
| `model` | `claude-haiku-5-5` | Modell für Nachrichten |
| `digest_model` | wie `model` | Modell für die Morgenübersicht; `claude-sonnet-5-5` schreibt etwas runder, kostet mehr |
| `digest_time` | `06:15` | Uhrzeit der Morgenübersicht |
| `max_calls_per_day` | `150` | Höchstzahl der API-Aufrufe pro Tag |
| `include_attendance` | `false` | Anwesenheitsdaten an die KI geben (bleibt aus) |

**Datenschutz.** Der Schlüssel ist ein zweites Docker-Secret und steckt nur im worker; der web-Container sieht ihn
nie. An die API gehen Betreff, Absender, Empfängergruppen und Text der Nachrichten sowie für die Morgenübersicht
Vertretungen, Arbeiten, offene Hausaufgaben, Aufgaben und Familientermine. **Anwesenheitsdaten werden nicht
geschickt.** Nach Anthropics kommerziellen Bedingungen werden API-Daten standardmäßig nicht zum Training genutzt.

**Kosten.** Eine Nachricht braucht mit Haiku grob 1 000–2 000 Tokens, die Morgenübersicht ebenso viel pro Person
(beide Eltern teilen sich einen Aufruf). Bei einer Handvoll Nachrichten am Tag liegt das bei wenigen Cent am Tag;
die tatsächlichen Zahlen stehen im Abrufstatus und in der Console.

## Aufbau des Projekts

```
.
├── config/family.toml          # Schule, Kinder, Konten, Anzeigeregeln (keine Passwörter)
├── deploy/
│   ├── ANLEITUNG.md            # Schritt-für-Schritt-Einrichtung auf dem Server
│   ├── setup.sh                # Ersteinrichtung auf dem Server
│   ├── update.sh               # neu bauen und starten nach einem Update
│   ├── ki-schluessel.sh        # Anthropic-Schlüssel setzen oder leeren
│   └── nginx/                  # vHost, Proxy-Snippet, Ratenbegrenzung, Start-vHost für certbot
├── docker-compose.yml          # web (127.0.0.1:8130) und worker, schreibgeschützte Container
├── Dockerfile
├── docs/                       # Screenshots
├── src/schulblick/
│   ├── sph/
│   │   ├── client.py           # Anmeldung, Sitzungserneuerung, Seiten- und AJAX-Abrufe
│   │   ├── cryptor.py          # RSA-Handshake, AES „Salted__“ ver- und entschlüsseln
│   │   └── parsers.py          # reine Parser für alle Elternansichten
│   ├── sync/
│   │   ├── assign.py           # zu welchem Kind gehört ein Eintrag, wer darf ihn sehen
│   │   ├── runner.py           # ein Abruf pro Bereich mit Änderungserkennung
│   │   └── worker.py           # Zeitplan, Sperre bei abgelehnter Anmeldung, Sicherung, Aufräumen
│   ├── web/
│   │   ├── app.py              # FastAPI-App, Sicherheits-Header, Herkunftsprüfung
│   │   ├── auth.py             # Passwörter (argon2), Sitzungen, Bremse bei Fehlversuchen, optional TOTP
│   │   ├── views.py            # stellt die Übersicht für eine Person zusammen
│   │   ├── family.py           # Familienkalender: Speichern, Sichtbarkeit, Rechte, Formularprüfung
│   │   ├── calendar.py         # Kalenderansicht und ICS-Abo
│   │   ├── templates/          # Jinja2-Vorlagen
│   │   └── static/             # CSS, Icons, Web-Manifest, kleines JS (Link kopieren)
│   ├── ai.py                   # KI-Zusatz: Kurzfassung, Aufgaben, Zuordnung, Morgenübersicht
│   ├── cli.py                  # Verwaltungsbefehle (Passwörter, Abruf, Anmeldetest, KI-Status)
│   ├── config.py
│   ├── db.py                   # SQLite-Schema und Hilfsfunktionen
│   ├── fixtures.py             # Offline-Client, der gespeicherte Seiten liest
│   └── ics_import.py           # Outlook-/iCalendar-Import: Datei und verbundene Kalender
└── tests/                      # pytest-Tests und anonymisierte Portalseiten
```

## Konfiguration

Alles Familienspezifische steht in [`config/family.toml`](config/family.toml). Zugangsdaten gehören **nicht** dort hinein.

| Schlüssel | Standard | Bedeutung |
|---|---|---|
| `school.id` | – | Schulnummer aus der Portal-Adresse (`?i=6055`) |
| `portal.fetch_message_bodies` | `true` | Nachrichtentext laden (markiert Nachrichten im Portal als gelesen) |
| `portal.message_window_days` | `5` | Wie viele Tage zurück Nachrichten angezeigt werden |
| `display.upcoming_days` | `7` | Länge der Leiste „Die nächsten Tage“ |
| `display.exams_horizon_days` | `70` | Wie weit voraus Klassenarbeiten aufgelistet werden |
| `display.homework_stale_days` | `21` | Offene Hausaufgaben, die älter sind, bekommen einen Hinweis |
| `display.kids_see_attendance` | `true` | Kinder sehen ihre eigene Anwesenheit |
| `display.hidden_event_categories` | `["15","9"]` | Kalenderkategorien, die ausgeblendet werden (Konferenzen, Abitur) |
| `display.parent_only_keywords` | siehe Datei | Termine mit diesen Wörtern sehen nur die Eltern |
| `security.require_totp_for_parents` | `false` | Code aus einer Authenticator-App für Elternkonten verlangen |
| `security.session_days` | `90` | Wie lange ein Gerät angemeldet bleibt |
| `[[children]]` | – | `first_name` wie im Portal, `display_name` für die Anzeige; die Reihenfolge bestimmt die Farbe |
| `[[users]]` | – | `username`, `display_name`, `role` (`parent`, `child` oder `tutor`), bei Kindern `child`, bei Nachhilfe `children = [...]` |

Umgebungsvariablen (gesetzt in `docker-compose.yml`): `SCHULBLICK_CONFIG`, `SCHULBLICK_DB`, `SCHULBLICK_SPH_SECRET`,
`SCHULBLICK_COOKIE_SECURE`.

Die Zugangsdaten zum Portal stehen in der zweizeiligen Datei `secrets/sph_credentials`. Sie wird als Docker-Secret
nur in den worker eingebunden:

```
username=vorname.nachname
password=...
```

Den Benutzernamen genau so eintragen, wie man ihn auf der Anmeldeseite eintippt: **klein geschrieben und ohne
Schulnummer**.

## Installation auf dem Server

Ziel ist Ubuntu 24.04 mit Docker Compose und nginx auf dem Host (hier der Tangosummer-Server) unter der Adresse
`family.verstehst.de`. Die ausführliche Anleitung steht in [`deploy/ANLEITUNG.md`](deploy/ANLEITUNG.md).

```bash
# 1. DNS: A-Record  family.verstehst.de → IP des Servers
# 2. Projekt nach /opt/schulblick kopieren, dann:
cd /opt/schulblick
sudo bash deploy/setup.sh          # fragt die Portal-Zugangsdaten ab, baut, startet, holt das Zertifikat
# 3. Konten anlegen
sudo docker compose run --rm web schulblick set-password papa   # genauso für mama, ben, boje, lotte
```

Updates: neue Version holen bzw. kopieren, dann `sudo bash deploy/update.sh`. Daten und Zugangsdaten bleiben erhalten.

## Betrieb

Alle Befehle im Ordner `/opt/schulblick` und mit `sudo` ausführen.

| Aufgabe | Befehl |
|---|---|
| Konten anzeigen | `docker compose run --rm web schulblick users` |
| Passwort setzen oder zurücksetzen | `docker compose run --rm web schulblick set-password <name>` |
| TOTP einrichten oder entfernen | `docker compose run --rm web schulblick totp-setup <name>` / `totp-remove <name>` |
| Anmeldung am Portal testen | `docker compose run --rm worker schulblick check-login` |
| Sofort abrufen | `docker compose run --rm worker schulblick sync [lessons timetables substitutions calendar messages]` |
| Alle Kursmappen und Dateien jetzt lesen | `docker compose run --rm worker schulblick sync attachments_full` |
| Log des Abrufs | `docker compose logs -f worker` |
| Letzte Abrufe | `docker compose exec worker sqlite3 -column /data/schulblick.db "SELECT area, ok, message, finished_at FROM sync_runs ORDER BY id DESC LIMIT 6"` |
| KI-Status (Schlüssel, Aufrufe, Fehler) | `docker compose exec worker schulblick ai-status` |
| Nachrichten sofort zusammenfassen | `docker compose exec worker schulblick ai-run` |
| Morgenübersicht jetzt schreiben | `docker compose exec worker schulblick ai-digest --neu` (Ausgabe als JSON) |
| Verbundene Kalender sofort abrufen | im Browser: *Kalender → Outlook-Import → Jetzt abrufen* |
| Portal-Passwort geändert | in der App unter „Zugangsdaten ändern“ (`/zugang`), oder `secrets/sph_credentials` anpassen |

Lehnt das Portal die Zugangsdaten ab, pausiert der worker, damit das Konto nicht gesperrt wird. Er versucht es
**alle 4 Stunden genau einmal** von selbst, sofort wenn sich die Zugangsdaten ändern, und wenn Mama oder Papa in der
App **„Jetzt erneut versuchen“** drücken (der worker sieht jede Minute nach). Mit **„Zugangsdaten ändern“** (Seite
`/zugang`) tragen Eltern ein neues Portal-Passwort ein: Die Web-App verschlüsselt es mit dem öffentlichen Schlüssel
des workers und legt es nur so in der Datenbank ab; der worker prüft die Anmeldung und speichert die Daten bei
Erfolg in seinem eigenen Volume `schulblick-state` (`/state/sph_credentials`, hat Vorrang vor dem Docker-Secret).
Der Web-Container bindet dieses Volume nicht ein. Jede erfolgreiche Anmeldung, auch per `check-login` oder `sync`,
hebt die Pause sofort auf.

## Entwicklung

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e .[dev]
pytest                                   # Parser, Zuordnung, Verschlüsselung, Anmeldung, Zugriffsrechte, Kalender

# lokale Vorschau mit anonymisierten Testdaten, ohne Zugriff auf das Portal
export SCHULBLICK_CONFIG=tests/fixtures/family_test.toml SCHULBLICK_DB=/tmp/sb.db SCHULBLICK_COOKIE_SECURE=false
schulblick sync --fixtures tests/fixtures
schulblick set-password papa
uvicorn schulblick.web.app:create_app --factory --port 8765
```

Die Parser sind reine Funktionen über HTML und JSON. Ändert das Portal eine Seite, speichert man die neue Seite
anonymisiert als Testdatei, passt den Parser an und ergänzt einen Test.

## Sicherheit und Datenschutz

* Die Zugangsdaten zum Portal liegen nur in `secrets/sph_credentials` (Benutzer 10001, Rechte 0400) und im
  worker-Container. Der Ordner `secrets/` ist von Git ausgeschlossen.
* Die Container laufen als Benutzer ohne Sonderrechte, mit schreibgeschütztem Dateisystem, ohne Capabilities und mit
  `no-new-privileges`. Der Web-Port ist nur an `127.0.0.1` gebunden und nur über nginx mit TLS erreichbar.
* Passwörter sind mit argon2 gespeichert, Sitzungen sind zufällige Tokens, die nur als Hash in der Datenbank liegen.
  Fehlversuche werden pro Konto und pro IP gebremst, zusätzlich begrenzt nginx die Anmeldeversuche. Für Eltern ist
  ein zweiter Faktor (TOTP) möglich.
* Strenge Sicherheits-Header (CSP ohne Inline-Skripte, `frame-ancestors 'none'`, `noindex`) und eine
  Herkunftsprüfung bei jedem POST.
* Datensparsamkeit: Nachrichten bleiben 30 Tage, nicht mehr aktive Hausaufgaben 60 Tage, Vertretungen 7 Tage; von
  der Anwesenheit nur die aktuellen Summen. Die nächtlichen Sicherungen werden 7 Tage im Datenvolume aufbewahrt.
* Der optionale KI-Schlüssel liegt nur in `secrets/anthropic_key` und im worker-Container. Anwesenheitsdaten gehen
  nie an die KI; Details im Abschnitt [KI-Zusatz](#ki-zusatz-optional).
* Kalender-Abo-Links sind zufällige Tokens pro Person; ein neuer Link macht den alten sofort ungültig.
* `config/family.toml` enthält Vornamen und die Schule. Das Repository muss deshalb privat bleiben.

## Bekannte Grenzen

* Das Portal hat keine offizielle Schnittstelle. Ändert sich eine Seite, kann ein Parser ausfallen; der Abrufstatus
  zeigt, welcher Bereich betroffen ist.
* Wenn Schulblick den Text einer Nachricht lädt, gilt sie im Portal als gelesen.
* Für Elternkonten liefert das Portal nur den Klassenplan, nicht den persönlichen Stundenplan. Wahlkurse außer
  Religion und Ethik erscheinen deshalb grau.
* Die Zuordnung allgemeiner Schultermine hängt an Formulierungen wie „JG5-7“. Ungewöhnliche Schreibweisen brauchen
  eventuell eine neue Regel.

## Ausblick

* Push-Benachrichtigung bei Unterrichtsausfall am nächsten Tag oder neuen Nachrichten
* Morgenübersicht zusätzlich per Push oder Mail

## Dank

Anmeldung und Nachrichtenverschlüsselung orientieren sich an den Community-Projekten
[lanis-mobile / liblanis](https://github.com/lanis-mobile) und [lanisapi](https://pypi.org/project/lanisapi/).
Schulblick enthält keinen Code daraus; sie dienten als Referenz dafür, wie sich das Portal verhält.

---

Privates Projekt · keine Lizenz vergeben.
