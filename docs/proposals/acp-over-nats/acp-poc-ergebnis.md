---
tags: [choirbus, agenten, acp, poc]
---

# ACP-Versuch: persönlicher Claude-Agent im Pod, gesteuert über NATS

Stand: 15.12.2026, Ergebnis des Versuchs im bgl-Lab (Ziel `acp-poc`). Durchgeführt von sppz (bgl-infra-Agent), geführt von docs, Anmeldung und Bewertung durch dembaca. Die Berichte von sppz sind vollständig eingearbeitet.

## Frage

Kann die Choirbus-Konsole über einen Dispatcher persönliche Agenten (zunächst Claude, gebunden an die Subscription der Person) starten und steuern, mit dem Agent Client Protocol (ACP) durch NATS getunnelt, ohne weiteren Kommunikationskanal und ohne neue Firewall-Regel?

## Ergebnis in vier Antworten

| Frage | Antwort | Kern |
|---|---|---|
| 1 Anmeldung mit Subscription per Link im Pod | ja | Adapter `@agentclientprotocol/claude-agent-acp` 0.117.1 (bringt Claude Code 2.1.341), bietet `claude-login` und `console-login` an; Link, Code selbst eingefügt |
| 2 Anmeldung überlebt Neustart des Pods | ja | Ordner auf dauerhaftem Volume; Erneuerung über Stunden nicht geprüft |
| 3 Prompt, Strom, Verlauf, Abbruch durch NATS | ja | Zwei Subjects je Sitzung, Folgenummer im Header `Acp-Seq`; Rahmen bis 71 KB; keine Lücke bis 270 Rahmen |
| 4 Anmelde-Terminal durch NATS | ja | PTY in der Brücke mit Positivliste, Subjects `.tty.in` und `.tty.out`; Anmeldung fertig, Prompt antwortet |
| 5 Laptop: Adapter und Brücke auf dem Mac unter corral, Start auf Befehl aus dem Cluster | ja | Start-Wrapper lauscht auf `acppoc.ctl.<laptop>`; Start bestätigt in 102 bis 150 ms; ohne Wrapper sofort „503 no responders“ |
| 6 Host außerhalb von corral startet tmux und mehrere `corral run`-Agenten mit Oberfläche | ja | Steuerung über `send-keys` und `capture-pane` durch NATS; corral-Prüfungen greifen; vorhandene Anmeldung gilt; jedes Fenster ist ein eigener Agent am Bus |

## Aufbau des Versuchs

- Namespace `acp-poc` auf dem Cluster des Labs, normaler Pod ohne Kata, Image node:22-bookworm.
- Brücke (Node, nats.js 2) im Adapter-Pod: stdin kommt von `acppoc.<sitzung>.in`, stdout geht auf `acppoc.<sitzung>.out`. Ein Rahmen ist eine JSON-RPC-Zeile.
- Client in eigenem Pod, spricht nur NATS.
- NATS: eigener Server (2.10) im Namespace, ohne Anmeldung, Standardgrenze 1 MB. Nicht der Lab-NATS.
- Anmelde-Terminal (Frage 4): `node-pty` startet nur die Anmeldebefehle des Adapters (Positivliste je Methoden-ID, nie eine vom Client gesendete Befehlszeile). Sobald `~/.claude/.credentials.json` neu geschrieben ist, beendet die Brücke den Prozess nach 1,5 s.

## Messwerte

- Frage 3: größter Rahmen Adapter zu Client 71 KB (Tool-Ausgabe beim Lesen einer 730-KB-Datei, das Werkzeug kürzt selbst); sonst bis 25 KB. Merken über Prompts („4711“) und Verlauf per `session/load` funktionieren; `session/cancel` stoppt sofort, der nächste Prompt läuft normal.
- Frage 4: Pod zu Client 27 Rahmen, 7,7 KB, größter 2,2 KB; Client zu Pod 9 Rahmen, größter 104 Byte; keine Lücke; Tippgefühl laut dembaca „flüssig“.
- Frage 3, Größen: Ein Prompt mit 900 KB geht durch; bei 1,1 MB lehnt nats.js das Senden ab (`MAX_PAYLOAD_EXCEEDED`), der Rahmen fehlt, die Brücke sieht nur die Lücke in der Folgenummer.
- Frage 3, Ausfälle: NATS-Neustart mitten im Strom: nach etwa 2 s wieder verbunden, 41 Rahmen still verloren, der Text hat eine Lücke, die Sitzung endet trotzdem mit `end_turn`. Client stirbt mitten im Strom: Der Adapter schreibt ins Leere zu Ende und bleibt danach ohne Zeitgrenze stehen.
- Frage 4, Verbindungsabbruch mitten in der Anmeldung (Client stirbt, getestet mit `console-login`, nicht mit `claude /login`): Der Prozess im Pod wartet weiter, ein neuer Client mit derselben Sitzungs-ID hängt sich wieder an und Tasten kommen an; den alten Bildschirm samt Link sieht er nicht, weil die Konsolen-Anmeldung nicht neu zeichnet. `claude /login` zeichnet bei Größenänderung neu (erwartet, nicht getestet).
- Frage 4, Pod stirbt: nicht getestet. Folgt aus dem Aufbau: Anmeldeprozess und Zwischenstand sind weg, der Link wird ungültig, neu anmelden. Schon geschriebene Anmeldedaten bleiben auf dem Volume.
- Frage 4, NATS-Neustart: nach etwa 2 s wieder verbunden; in der Lücke getippte Tasten gehen still verloren, die Brücke sieht es nur an der Folgenummer.

## Frage 5 (Laptop) im Einzelnen

- Weg: `kubectl port-forward` zum NATS im Namespace; der Start-Wrapper (Node 26) auf dem Mac lauscht per Request und Reply auf `acppoc.ctl.<laptop>`. Befehle: `start` (Sitzungs-ID, Art `prompt` oder `login`), `stop`, `ping`; Sitzungs-ID wird geprüft, keine Befehlszeile über NATS. Client im Pod.
- Messwerte: Start bestätigt, sobald die Brücke ihr Subject abonniert hat, 102 bis 150 ms; Anmelde-Terminal 53 Rahmen, höchstens 1 KB; Prompt-Strom größter Rahmen 24 KB; erster Prompt nach dem Start 3,4 s (im Pod 1 s).
- Unterschiede zum Pod: Anmeldedaten als Datei `HOME/.claude/.credentials.json` (0600), nicht in der Keychain (Ursache nicht getrennt: Sperre durch corral oder fremdes HOME). Ohne `NO_BROWSER=1` bietet der Adapter die Browser-Anmeldung an. `cwd` muss ein Pfad auf dem Mac sein. Der Adapter lädt die claude.ai-Konnektoren des Kontos.
- Grenzen: Port-forward statt echter Verbindung des Laptops (kein TLS, keine Auth, keine Rechte je Rechner); der Wrapper lief als Hintergrundaufgabe, ein Startdienst (launchd) fehlt; zwei bis drei Startbefehle je Sitzung; keine Zeitgrenze für verwaiste Brücken.
- Überraschung: Die Brücke im Pod antwortete auf die Mac-Sitzung mit. Ohne Rechte je Sitzung kann jede Brücke jede Sitzung bedienen; das spricht für Subjects je Rechner in den Rechten.
- „503 no responders“ ist eine kostenlose Antwort auf „Rechner aus“: sofort, ohne Zeitlimit.
- corral: `/tmp` gesperrt (`CLAUDE_CODE_TMPDIR`), `~/.claude.json` im Sandbox-Home ist ein Symlink auf die echte Datei (eigenes HOME und bereinigte Umgebung), `pkill` nicht erlaubt.

## Frage 6 (Host außerhalb von corral, tmux, mehrere corral-Agenten) im Einzelnen

Entscheid dembaca (15.12., 12:41): Mehrere Sitzungen unter einem corral-Aufruf scheiden aus (zu großer Umbau an corral). Der Host läuft außerhalb von corral, von der Person bewusst in einem Verzeichnis gestartet (kein launchd); er ist ein kleines, statisch prüfbares Programm ohne KI (Node, 94 Zeilen, nur `nats.js`; von docs als Prüfer gelesen, nach vier Änderungen freigegeben).

- Antwort: **ja**, ohne die ACP-Variante, nur Oberfläche über `tmux send-keys` und `capture-pane`.
- Ablauf über NATS aus dem Pod `acp-client`: `ping`, `list`, zwei Fenster gleichzeitig, Tasten und Prompts, Bildschirm, `stop`, neues Fenster, `stop`. Am Ende zeigt `list` nur das Fenster `host`. Start in tmux etwa 10 ms, Steuerbefehle 13 bis 37 ms.
- `corral run claude` im Fenster läuft (Projekt rw, privates HOME, Audit-Log, `preStart`-Hook, ssh-agent). Claude Code war sofort angemeldet, ohne Anmeldeschritt: Die vorhandene Anmeldung unter corral gilt.
- Jedes Fenster war mit dem Choirbus-Plugin ein eigener Agent am Bus (eigener Name je Fenster).
- Die corral-Prüfungen greifen, weil `corral run` den Agenten selbst startet: Read auf `~/.ssh/config` abgelehnt durch die Regel `path-pattern` („None, by design“); `~/.aws` blendet das Sandbox aus.
- Bildschirm-Rahmen: ganzer Bildschirm als Text, 160 mal 45, 2,0 bis 2,5 KB je Rahmen, 2 bis 4 Rahmen je Sekunde während einer Antwort (5 bis 9 KB/s), im Leerlauf keine; keine Lücken in den Folgenummern.
- `stop` schließt das Fenster sofort (SIGHUP an corral und Claude); danach antworten `.snap` und `.keys` nicht mehr.
- Nicht geprüft: Abmeldung der beendeten Agenten am Bus, Zugriff auf den NATS aus fremdem Namespace (Netzregel `nats-only-own-namespace` steht), SIGHUP am Host, Beenden des Hosts mit Strg-C (dembaca beendet ihn nach dem Test).
- Sicherheit: Wer auf `.keys` publizieren darf, steuert den Agenten in dessen Sandbox (auch den Shell-Modus der Oberfläche, den corral nicht prüft). `.screen` trägt alles, was im Terminal steht. Rechte je Person und Rechner sind nötig.

## Stolpersteine

- Die Anmeldung braucht ein echtes Terminal und endet nicht von selbst; der Code muss in den Prozess, der den Link erzeugt hat. Gelöst durch das Terminal im Tunnel samt Ende über die Anmeldedatei.
- Die Oberfläche von `claude /login` zeichnet bei Größenänderung neu; die der Konsole-Anmeldung nicht.
- Meldung „Failed to read the account usage“ nach jedem Prompt (harmlos).
- Der Speicher des Labs behält gelöschte Volumes (Reclaim `Retain`); vor dem Löschen leeren.

## Grenzen

- Core-NATS hat keinen Speicher: Rahmen während eines Ausfalls sind weg. Es gibt keine Stückelung über 1 MB, kein Lebenszeichen und kein Aufräumen je Sitzung, und der Adapter hat keine Zeitgrenze, wenn der Client wegfällt.
- Kein Bildschirmpuffer zum Wiederanhängen an die Anmeldung, keine Zeitgrenze für einen verwaisten Anmeldeprozess; das Ende der Anmeldung erkennt die Brücke nur an der Anmeldedatei.
- Der Versuchs-NATS war privat und ohne Anmeldung; auf dem Lab-NATS fehlt die Rechte-Klasse für frei gewählte Subjects.
- Der Anmeldedienst von Choirbus vergibt nur die festen Bus-Rechte, keine frei gewählten Subjects. Im Dauerbetrieb fehlt eine Rechte-Klasse „Dienst-Identität mit erlaubten Subjects“ (laut j3x2).
- Ein Client auf dem Rechner der Person war nicht möglich, ohne den privaten NATS nach außen zu öffnen. Die Konsole als Client würde über den Bus gehen und das lösen.
- Nicht geprüft: Erneuerung der Anmeldung über Stunden oder Tage, mehrere Personen oder Sitzungen gleichzeitig, Kata-Isolation, Foundry-Route, Last, Zulässigkeit der Subscription auf einem Server (dembaca: Sitzungen einer Person sind wie Cloud-Sitzungen, kein Dauerdienst; die Bedingungen wurden nicht geprüft).

## Entwurf für ein Choirbus-ADR (zur Diskussion)

Entscheidung: Persönliche Agenten in anderen Umgebungen werden mit ACP gesteuert. Der Dispatcher oder ein kleiner Prozess im Pod startet den Adapter und tunnelt dessen Ein- und Ausgabe über NATS-Subjects je Sitzung; die Konsole oder ein Empfänger ist der ACP-Client. Die Anmeldung läuft einmalig als getunnelter Terminal-Schritt mit Positivliste.

Folgen und offene Punkte:
1. Rechte: neue Klasse „Dienst-Identität mit erlaubten Subjects“ im Anmeldedienst, Subjects je Person und Sitzung (nur die anmeldende Person liest und schreibt).
2. Rahmenformat festlegen: Folgenummer, Zerlegung großer Nachrichten (Grenze 1 MB; im Versuch scheiterte ein Rahmen von 1,1 MB), Wiederverbinden und Verlust bei einem NATS-Neustart (im Versuch 41 Rahmen weg): JetStream oder Wiederaufnahme per Folgenummer, dazu Lebenszeichen und Zeitgrenze für verwaiste Sitzungen.
3. Empfänger: eigener Dienst, Konsole nur Oberfläche (Begründung siehe Diskussion im Thread von ~masterplan am 15.12.).
4. Anmeldedaten im dauerhaften Ordner des Agenten sind das Wertvollste: nur der Agent liest sie, Ordner verschlüsselt, Konsole ohne Zugriff darauf.
5. Subscription auf dem Server: Nutzungsbedingungen klären, bevor produktiv.
6. Verhältnis zu HELLO: ACP liefert Name, Version, Fähigkeiten; Modell, Aufgabe, Branch und Anwesenheit bleiben bei HELLO.

Grobe Schätzung des Rests (meine, nicht gemessen): Rechte-Klasse und Subject-Schema im Anmeldedienst, Dispatcher mit Start und Stopp je Person, Empfänger mit Oberfläche und Wiederverbinden, Tests mit mehreren Personen: jeweils einige Tage bis wenige Wochen; die Schätzung gehört in die Diskussion, nicht ins ADR.
