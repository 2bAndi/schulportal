# Schulblick für befreundete Familien – Konzept

Stand: 12. November 2026 · Entwurf zur Entscheidung, noch nichts davon gebaut

Ziel: Schulblick auch anderen Familien anbieten. Jede Familie bekommt ihre eigene Adresse
(`<name>.verstehst.de`), eigene Eltern- und Kinderkonten und einen eigenen Nachhilfe-Zugang, der etwas
strenger ist als der von Melissa.

---

## 1. Grundentscheidung: eine Instanz pro Familie

| | **A. Eine Instanz pro Familie** (Empfehlung) | B. Eine gemeinsame App für alle |
|---|---|---|
| Aufbau | Je Familie eigenes Paar `web` + `worker`, eigene Datenbank, eigene Secrets, eigene Adresse | Ein Paar für alle, jede Tabelle bekommt eine Spalte `family_id` |
| Trennung der Daten | Physisch getrennt: Eine Lücke in einer Instanz erreicht keine andere Familie | Nur logisch; ein vergessener Filter zeigt Daten fremder Kinder |
| Änderungen am Code | Gering: der heutige Code bleibt fast unverändert | Groß: jede Abfrage, jeder Test, jede Rechteprüfung |
| Eigene Adresse | Passt direkt: ein nginx-Eintrag pro Familie | Muss über den Hostnamen die Familie auflösen |
| Ressourcen | ca. 150–250 MB RAM pro Familie (geschätzt, mit `docker stats` messen) | Geringer |
| Updates | Ein Image, ein Skript rollt es auf alle Familien aus | Ein Update für alle |

Bei Daten fremder Kinder wiegt die Trennung schwerer als ein paar hundert MB RAM. Variante A passt außerdem
genau zum Wunsch, dass jede Familie durch ihre eigene Adresse zusätzlich geschützt ist. Bis etwa 15–20 Familien
reicht dafür ein Server wie der Tangoserver, wenn der Arbeitsspeicher es hergibt.

## 2. Was sich am Code ändern muss

### 2.1 Einrichtung ohne Server-Kenntnisse
Heute stehen Konten und Kinder in `config/family.toml`, Passwörter setzt man per Kommandozeile. Für andere
Familien muss das in die App:

- **Einrichtungs-Link:** Beim Anlegen einer Familie erzeugt das Skript einen einmaligen Link
  (`https://<name>.verstehst.de/einrichten?t=…`, 72 h gültig). Darüber legt der erste Elternteil sein Konto an.
- **Zugangsdaten zum Schulportal** trägt die Familie selbst ein. Die Seite `/zugang` dafür gibt es seit heute
  schon, mit verschlüsselter Übergabe an den Abrufdienst.
- **Kinder** erkennt Schulblick beim ersten Abruf selbst (das tut es heute schon). Die Eltern geben nur noch
  Anzeigenamen und Reihenfolge der Farben vor.
- **Kontenverwaltung für Eltern:** zweiten Elternteil einladen, Kinderkonten anlegen, Nachhilfe einladen,
  Passwörter zurücksetzen, Konten sperren. Die Konten wandern dafür aus der TOML-Datei in die Datenbank;
  bei uns bleibt die TOML-Datei als Startwert erhalten.
- **Passwort vergessen (Eltern):** per E-Mail-Link. Der docker-mailserver auf dem Tangoserver kann versenden.
  Ohne Mail hilft nur der Betreiber (du) per Kommandozeile.
- **Schulnummer:** steht heute schon in der Konfiguration. Beim Einrichten wählt die Familie ihre Schule.

### 2.2 Nachhilfe-Zugang in zwei Stufen
Melissas Rolle (`tutor`) bleibt, wie sie ist. Dazu kommen Einstellungen pro Nachhilfe-Konto, die die Eltern in
der App setzen. Bei neuen Familien sind sie standardmäßig strenger:

| Einstellung | Melissa (heute) | Standard für neue Familien |
|---|---|---|
| Hausaufgaben, Arbeiten, Stundenplan der zugeordneten Kinder | ja | ja |
| „Die nächsten Tage“ | ja | ja, aber nur Schultermine und eigene Einträge |
| Schultermine, Ferien | ja | ja |
| Familientermine der zugeordneten Kinder | ja | **nein**, nur Einträge mit dem neuen Ziel „für die Nachhilfe“ |
| Termine für die ganze Familie | ja | **nein** |
| Eigene Termine eintragen | ja | ja |
| Kalender-Abo (ICS) | ja | ja, gleiche Regeln |
| Zugang befristet | nein | **ja**, z. B. bis Schuljahresende; danach automatisch gesperrt |

Im Kalenderformular kommt dafür bei „Für wen“ die Wahl **„Nachhilfe“** dazu, damit Eltern einzelne Termine
gezielt freigeben können, etwa „Nachhilfe fällt aus: Klassenfahrt“.

### 2.3 Abrufe verteilen
Alle Familien rufen vom selben Server aus ab. Laufen 10 Familien gleichzeitig um :15 und :45 an, sieht das für
das Schulportal nach Massenabruf aus und riskiert Sperren. Deshalb bekommt jede Familie einen festen Versatz von
0–29 Minuten, abgeleitet aus ihrem Namen. Höchstens alle 30 Minuten pro Familie bleibt die Grenze.

### 2.4 KI-Zusatz
Für andere Familien standardmäßig **aus**. Wer ihn möchte, schaltet ihn bewusst ein, mit Hinweis, dass
Nachrichteninhalte an die Anthropic-API gehen. Die Kosten trägt entweder die Familie mit eigenem Schlüssel,
oder du nimmst deinen Schlüssel mit einem Tageslimit pro Familie. Anwesenheit geht wie heute nie an die KI.

### 2.5 Andere Schulen
Das Schulportal ist für alle hessischen Schulen dieselbe Plattform. Die Schulen richten Module und Formate aber
unterschiedlich ein, vor allem den Vertretungsplan. Bisher kennt Schulblick nur die Seiten der Schule am Ried.
Für jede neue Schule braucht es deshalb einen ersten Testabruf mit anonymisierten Beispielseiten und ggf.
Anpassungen am Parser. Der Abrufstatus zeigt Fehler pro Bereich, sodass eine fremde Schule nicht „still“ falsche
Daten zeigt. **Am einfachsten startet ihr mit Familien derselben Schule.**

## 3. Betrieb

### 3.1 Adressen, DNS und Zertifikate
- **Name:** `<name>.verstehst.de`, möglichst kein Familienname, sondern etwas Neutrales mit Zufallsteil, z. B.
  `fuchs-7k3`. Der Name ist ein zusätzlicher Schutz, ersetzt aber nie das Passwort.
- **Wichtig, Zertifikate:** Ein eigenes Let's-Encrypt-Zertifikat pro Adresse macht jeden Namen öffentlich
  auffindbar, weil alle Zertifikate in den Certificate-Transparency-Logs landen. Damit wäre der Schutz durch
  den Namen weg. Darum **ein Wildcard-Zertifikat `*.verstehst.de`** über die DNS-Prüfung (certbot mit dem
  IONOS-DNS-Plugin und API-Schlüssel). Es deckt alle Familien ab, ohne ihre Namen zu verraten.
- **DNS:** Der bestehende Wildcard-Eintrag `*.verstehst.de` zeigt nach Hause (siehe 23.10.). Jede Familie bekommt
  deshalb einen eigenen A-Record auf den Tangoserver, den das Anlege-Skript über die IONOS-DNS-API setzt.
  Einzelne A-Records sind von außen nicht auflistbar.
- **nginx:** ein gemeinsamer Server-Block für alle Familien. Eine `map`-Datei ordnet jeden Namen seinem Port zu,
  unbekannte Namen bekommen 404. Ein neuer Eintrag braucht nur `nginx -s reload`.

### 3.2 Skripte für dich als Betreiber
| Skript | Aufgabe |
|---|---|
| `familie-anlegen.sh <name> <schulnummer>` | Ordner `/opt/schulblick-familien/<name>`, Compose-Projekt, freier Port, DNS-Eintrag, nginx-Eintrag, Einrichtungs-Link ausgeben |
| `familie-sperren.sh <name>` / `familie-loeschen.sh <name>` | Instanz stoppen bzw. mit Daten und Sicherungen endgültig entfernen |
| `alle-aktualisieren.sh` | Image einmal bauen, alle Familien nacheinander neu starten, Gesundheitsprüfung |
| `status.sh` | Pro Familie: läuft, letzter erfolgreicher Abruf, Pause ja/nein. Zeigt keine Inhalte |

Jede Instanz bekommt ein Speicherlimit (`mem_limit`), ein eigenes Netz und eigene Sicherungen.

### 3.3 Datenschutz und Rechtliches
*Kein Rechtsrat, nur die Punkte, die geklärt sein sollten:*
- Sobald du den Dienst für andere Haushalte betreibst, gilt die Ausnahme für rein private Nutzung nicht mehr.
  Du verarbeitest dann Daten fremder Kinder, darunter die Anwesenheit, für deren Eltern. Sinnvoll sind eine
  kurze Datenschutzinformation, eine schriftliche Vereinbarung mit jeder Familie (wer ist verantwortlich, was
  passiert mit den Daten, Löschung auf Wunsch) und ein klarer Hinweis, dass Schulblick inoffiziell ist.
- Als Betreiber mit Root-Zugang kannst du technisch jede Datenbank lesen. Das gehört offen in die
  Datenschutzinformation.
- Die Eltern nutzen ihre eigenen Zugangsdaten und damit ihr eigenes Recht auf die Daten ihrer Kinder.
  Der automatische Abruf sollte zurückhaltend bleiben (siehe 2.3).
- Sicherungen verschlüsselt ablegen. Bei Kündigung werden Instanz und Sicherungen gelöscht.

## 4. Vorgehen und Aufwand (grob)

| Phase | Inhalt | Aufwand |
|---|---|---|
| 1. Code | Konten in der Datenbank mit Verwaltung für Eltern, Einrichtungs-Link, Nachhilfe-Stufen und Befristung, Ziel „Nachhilfe“, Versatz der Abrufe, KI pro Familie abschaltbar | 2–3 Tage |
| 2. Betrieb | Wildcard-Zertifikat, DNS-API, nginx-`map`, Anlege-, Update- und Status-Skripte, Sicherungen | 1 Tag |
| 3. Pilot | Eine befreundete Familie derselben Schule, zwei Wochen Testbetrieb | – |
| 4. Weitere Schulen | Je Schule Testabruf, Beispielseiten, Parser-Anpassungen | je 0,5–1 Tag |

Unsere eigene Instanz kann zuletzt auf das neue Verfahren umziehen, mit derselben Adresse `family.verstehst.de`.

## 5. Offene Fragen

1. Erst nur Familien der **Schule am Ried**, oder gleich auch andere Schulen?
2. Wie viele Familien ungefähr? Davon hängt ab, ob der Tangoserver reicht.
3. **KI** für andere Familien: aus, eigener Schlüssel der Familie, oder dein Schlüssel mit Limit?
4. Namensschema für die Adressen: frei wählbar oder von dir vergeben (z. B. Tiername + Zufallsteil)?
5. Soll es einen **Passwort-vergessen-Link per E-Mail** geben? Dann brauchen wir eine Absenderadresse.
6. Bleibt es kostenlos unter Freunden, oder soll es eine Kostenbeteiligung geben?
7. Verhältnis zur Android-Idee vom 23.10.: Die App wäre für Schüler ohne Server gedacht, diese Version hier für
   Eltern mit Familienansicht. Beides schließt sich nicht aus, aber zuerst eins.
