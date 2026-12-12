# tk-remote – Timekpr-nExT vom Handy steuern

Kleine Webapp auf dem Homeserver + Agent auf jedem Rechner.
Die Rechner holen sich **jede Minute** die gewünschte Konfiguration ab (Pull-Modell) und melden Restzeit/Nutzung zurück. Der Server braucht also keinen Zugriff auf die Rechner (kein SSH, keine offenen Ports auf den PCs).

```
Handy ──HTTPS──▶ tk-remote (Docker auf dem Server) ◀──alle 60 s── tk-agent (root, systemd) ──▶ timekpra
```

## Funktionen

- Übersicht aller Rechner und Timekpr-Benutzer: Restzeit heute, genutzte Zeit, zuletzt gemeldet
- Schnellknöpfe: +15 / +30 / +60 / −15 Minuten, **Sperren** (Restzeit = 0)
- **Tages-, Wochen- und Monatslimit gelten gleichzeitig** wie im Timekpr-Control-Panel – das knappste greift. Wochen- und Monatslimit sind optional (abhaken = unbegrenzt); für reines Wochenkontingent Tageswerte auf 1440 setzen. Timekpr zählt die Woche ab Montag, den Monat ab dem 1.
- Limits bearbeiten: Minuten pro Wochentag (Tag abhaken = gesperrt), erlaubtes Zeitfenster, Aktion bei Ablauf
- Verbrauchte Zeit: heute, Woche, Monat und ein 7-Tage-Verlauf pro Benutzer. Der Server speichert die Tageswerte dauerhaft, abrufbar als JSON unter `/api/usage?days=30` (optional `&host=…&user=…`)
- **Auswertung** (Reiter oben): letzte 4 Kalenderwochen pro Kind – Wochensummen mit Limit-Linie, Tagesübersicht als Raster (Mo–So), Gesamt, Ø pro Tag, längster Tag; CSV-Export (Excel-kompatibel, Semikolon)
- **Selbstheilung:** Der Agent prüft jede Minute den Dienst `timekpr.service`, aktiviert ihn bei Bedarf wieder (auch wenn er maskiert wurde) und startet ihn neu. Neustarts und Fehler erscheinen 24 h lang als Hinweis beim Rechner. Das läuft auch, wenn der Server nicht erreichbar ist.
- **Control Panel ausgeblendet:** Die Menü-Starter „Timekpr-nExT Control Panel“ (normal und SU) werden über Overrides in `/usr/local/share/applications` versteckt (Paketdateien bleiben unangetastet, überlebt Updates). Der Client mit Restzeit-Anzeige bleibt sichtbar. Wieder einblenden: in `/etc/tk-agent.conf` `"hide_admin_gui": false` setzen.
- Benutzer in Timekpr-Standardeinstellung (keine Limits) werden in beiden Reitern ausgeblendet; per Knopf „N Benutzer ohne Limits anzeigen“ wieder einblendbar, z. B. um für einen neuen Benutzer Limits festzulegen.
- **PlayTime** (wie im Control Panel): aktivieren, Override, in ∞-Stunden erlaubt, Minuten pro Wochentag, Aktivitäten (Prozessname/Regex + Beschreibung). Auf der Karte: PlayTime-Restzeit und Knöpfe PT +15/+30/−15/aus.
- **Rechner aus:** Limits können trotzdem geändert werden und werden beim nächsten Start übernommen. Extrazeit und „Sperren“ verfallen, wenn der Rechner an dem Tag nicht mehr angeht (der Wochen-/Monatsanteil der Extrazeit gilt weiter, solange es dieselbe Woche bzw. derselbe Monat ist); verfallene Befehle werden als Hinweis angezeigt.
- Statusanzeige: „wartet auf Rechner“ → „übernommen“, Fehler von timekpra werden angezeigt
- Als App auf dem Homescreen installierbar (Browser-Menü → „Zum Startbildschirm“)

## 1. Server (Docker / Portainer)

### Variante A: Portainer-Stack direkt aus dem Repo

1. Portainer → **Stacks → Add stack → Repository**
2. Repository URL: `https://github.com/zefanja/tk-remote`, Reference: `refs/heads/main`, Compose path: `docker-compose.yml`
3. Unter **Environment variables** eintragen (siehe `.env.example`):
   `APP_PASSWORD`, `AGENT_TOKEN` (`openssl rand -hex 32`), optional `APP_USER`, `PORT`, `SESSION_DAYS`
4. Optional „GitOps updates“ aktivieren, dann zieht Portainer neue Commits automatisch.
5. **Deploy the stack.** Fehlt eine Pflichtvariable, bricht das Deployment mit „APP_PASSWORD fehlt“ bzw. „AGENT_TOKEN fehlt“ ab.

### Variante B: Kommandozeile

```sh
git clone https://github.com/zefanja/tk-remote && cd tk-remote
cp .env.example .env   # Werte eintragen
docker compose up -d --build
```

### Danach

- Hinter deinen Reverse Proxy mit HTTPS hängen (Passwort und Sitzungs-Cookie sonst im Klartext im WLAN; das Cookie wird bei HTTPS als `Secure` gesetzt, der Proxy muss `X-Forwarded-Proto` mitschicken).
- Aufrufen: `https://zeit.deine-domain.lan` → Anmeldeseite, Benutzer `admin` / `APP_PASSWORD`.

### Anmeldung

- Anmeldeformular mit Sitzungs-Cookie: Ein Gerät bleibt **`SESSION_DAYS` Tage (Standard 180)** angemeldet; bei jeder Nutzung verlängert sich die Frist. Funktioniert auch als App auf dem Homescreen.
- „Abmelden“ oben rechts meldet nur das aktuelle Gerät ab.
- **Alle Geräte abmelden:** `APP_PASSWORD` ändern und neu deployen (oder `session.key` im Datenvolume löschen).
- Schutz gegen Raten: max. 10 Fehlversuche pro 15 Minuten und IP.
- Für Skripte geht weiterhin `curl -u admin:PASSWORT https://…/api/usage`.

Daten liegen im Docker-Volume `tk-remote-data` (SQLite), bleiben also bei Updates und Neu-Deployments erhalten.

## 2. Agent auf jedem Rechner

Voraussetzung: timekpr-next ist installiert und die Kinder-Benutzer sind in Timekpr angelegt.

```sh
scp -r agent/ rechner:/tmp/tk-agent
ssh rechner
cd /tmp/tk-agent
sudo sh install.sh https://zeit.deine-domain.lan DEIN_AGENT_TOKEN kinder-pc
```

Das Skript installiert `/usr/local/bin/tk-agent.py`, schreibt `/etc/tk-agent.conf` (nur für root lesbar) und aktiviert den systemd-Timer. Der Rechner erscheint danach sofort in der Webapp.

Benutzer werden automatisch aus `/var/lib/timekpr/config/timekpr.*.conf` erkannt. Alternativ in `/etc/tk-agent.conf` festlegen: `"users": ["anna", "ben"]`.

**Nützlich:**
```sh
sudo /usr/local/bin/tk-agent.py          # einmal manuell ausführen
journalctl -u tk-agent -n 50             # Log
systemctl list-timers tk-agent.timer     # läuft der Timer?
```

**Agent aktualisieren** (nach `git pull` bzw. auf jedem Rechner):
```sh
sudo install -m 755 agent/tk-agent.py /usr/local/bin/tk-agent.py
```

## Verhalten / Hinweise

- **Konfiguration** wird nur angewendet, wenn du in der Webapp speicherst (neue Version). Änderungen direkt im Timekpr-Control-Panel bleiben bis zum nächsten Speichern in der Webapp erhalten.
- Für Benutzer, die du in der Webapp noch nie gespeichert hast, ändert der Agent nichts – die Formularfelder sind mit dem aktuellen Timekpr-Stand vorbelegt.
- **Wochen-/Monatslimit:** `timekpra --settimelimitweek` bzw. `--settimelimitmonth`; ohne Haken wird der Zeitraum auf „unbegrenzt“ gesetzt.
- **+/− Knöpfe** wirken auf alle aktiven Limits zugleich: Restzeit heute (`--settimeleft`) sowie – falls gesetzt – Wochen- und Monatslimit. So ist Extrazeit immer nutzbar, egal welches Limit gerade greift. Da `--settimeleft` laut Timekpr-Quellcode nur den Tagessaldo ändert, verschiebt der Agent Wochen-/Monatslimit um die Extrazeit; sie verfällt automatisch mit dem Wochen- bzw. Monatswechsel. „Sperren“ gilt immer für heute.
- **Extrazeit/Sperren** sind Einmal-Befehle für heute (`timekpra --settimeleft`). Sie heben das erlaubte Zeitfenster nicht auf.
- Ist der Server nicht erreichbar, läuft Timekpr lokal mit der letzten Konfiguration weiter.
- Zeitangaben gehen in Sekunden an timekpra (kompatibel auch mit älteren Versionen vor 0.5.9).
- Sicherheit: Das Kinderkonto darf **kein sudo** haben, sonst kann es Agent und Timekpr abschalten.

## Erster Test (empfohlen)

Die timekpra-Aufrufe entsprechen der Dokumentation, wurden aber nur gegen ein simuliertes timekpra getestet. Daher beim ersten Rechner:

1. In der Webapp ein Limit speichern, eine Minute warten.
2. `sudo timekpra --userinfo BENUTZER` prüfen, ob Tage/Limits/Stunden stimmen.
3. „+15“ drücken, nach einer Minute `TIME_LEFT_DAY` prüfen.
