# Prüfbericht zum Hauptpapier: Belege zu Systemen aus mehreren Sprachmodell-Agenten, 2024 bis 2026

Bericht eines der drei unabhängigen Prüfer (Unteragent des Koordinators im Kanal des Verfassers), 2026-12-04, gekürzt wiedergegeben. Der Prüfer hat die Primärseiten über ein zusammenfassendes Abrufwerkzeug gelesen; Zitate sind so, wie dieses Werkzeug sie lieferte. „Nur Suchzusammenfassung" heißt: nicht geöffnet.

## Prüfung der Zitate des Papiers

| Quelle, wie im Papier zitiert | Ergebnis | Korrektur oder Vorbehalt |
|---|---|---|
| Anthropic, „Multi-agent coordination patterns" (2026-04-10): „start with orchestrator-subagent" | richtig | Wortlaut: „For most use cases, we recommend starting with orchestrator-subagent." Ausgelassen: Der Artikel nennt als Schwäche „The orchestrator becomes an information bottleneck" und nennt Erzeuger mit Prüfer das einfachste Muster. |
| Anthropic, „Building effective agents" (2024-12-19) als Stütze für das Grundmuster | als Stütze falsch | Der Artikel nennt kein Standardmuster und empfiehlt die einfachste Lösung, gegebenenfalls gar kein Agentensystem. |
| Anthropic zum Recherche-System (2025-06-13) | richtig | Ausgelassen: rund 15-facher Token-Verbrauch gegenüber einem Chat; die meisten Programmieraufgaben seien weniger parallelisierbar als Recherche. |
| Cognition (2026-04-22): rund zwei Fehler je Pull-Request | richtig | Zahl eines Herstellers über sein eigenes Produkt; keine Rate falscher Befunde, kein Vergleich mit gleichem Kontext. |
| Cognition: „writes stay single-threaded"; Schwärme „mostly a distraction" | richtig | Das zweite meint beliebige Netze verhandelnder Agenten. |
| Cognition: Meta-Orchestrator „still being improved" | falsch | Der Satz betrifft einen Manager mit Kind-Agenten, also das Grundmuster des Papiers. Ein Manager von Managern kommt im Artikel nicht vor. |
| Kim u. a. (Dezember 2025): 17-fach gegenüber 4-fach | Zahlen richtig, Bedeutung überzogen | 17,2 und 4,4 messen Mehrarbeit durch Koordinationsfehler auf Ebene der Abläufe. Auf Ebene der Aufgabe liegt die Verstärkung bei rund 1,1 bis 1,3, und der Faktor ist in der Regression der Arbeit nicht signifikant. |
| Cemri u. a.: rund 42 und 37 Prozent | nur für Fassung 2 (April 2025) richtig | Die aktuelle Fassung 3 (Oktober 2025) hat andere Anteile. „Schlechte Spezifikation" führt irre: Die Kategorie heißt Fehler im Systementwurf, angeführt von Schrittwiederholung. |
| Cemri u. a. als Beleg für hohe Fehlerraten rollenbasierter Systeme | falsch | Die Arbeit untersucht rollenbasierte Systeme nicht als Klasse und empfiehlt klar festgelegte Rollen. |
| Tran und Kiela (April 2026) | richtig | Gilt für mehrstufiges Schließen bei gleichem Budget, nicht für Arbeit mit Werkzeugen. |
| Microsoft; Mintzberg; Sinclairs „Highlander Rule" | nicht geprüft | |

## Urteile zu den neun Kernaussagen

| Nr. | Kernaussage | Urteil | Begründung in Kürze |
|---|---|---|---|
| 1 | Wenige Muster genügen | unentschieden | Kim u. a.: Die beste Architektur hängt von der Aufgabe ab; zentrale Koordination von plus 80,8 Prozent bis minus 50,3 Prozent je nach Aufgabenart. Es fehlt die Einstellung „ein Agent, keine Verteilung". |
| 2 | Drei Schichten statt Matrix | unentschieden | Keine Studie dazu, wie Owner Abläufe wählen. Die Literatur zur Auswahl von Abläufen passt je Aufgabe an. |
| 3 | Prüfung mit frischem Kontext, harter Haken | gestützt, mit Grenzen | Song (arXiv 2610.01471): Zwei frische Prüfungen desselben Modells fanden 42,7 Prozent gesetzter Fehler, eine davon mit anderem Modell 56,7 Prozent. Für den Haken selbst gibt es keine empirische Quelle. |
| 4 | Ein Schreiber, lesend parallel | gestützt | Mediratta u. a. (arXiv 2611.00314): Erfolg fiel von 62 auf 16 Prozent, als parallele Agenten einen einzelnen ersetzten. Getrennte Arbeitskopien verschieben Konflikte auf das Zusammenführen. |
| 5 | Einsatzleitung, kein Schwarm | unentschieden | Keine Quelle für die Einsatzleitung bei Agenten. Gegen den Ausschluss: Kim u. a. sehen dezentrale Teams bei zwei von sechs Vergleichen vorn. |
| 6 | Meta-Orchestrator nützlich für Freigaben, schwach für Durchsatz | unentschieden | Keine Studie zu geschachtelten Managern. Die Hälfte zu den Freigaben stützt sich nur auf die eigene Nacht, die zugleich den Engpass zeigt. |
| 7 | Signierte Einstellung, eigener Text nur als Zusatz | unentschieden | Ein Sicherheitsargument ohne empirische Studie. Eine Signatur sichert die Herkunft, nicht die Befolgung. |
| 8 | Schleuse wichtiger als vorgeschalteter Agent | unentschieden | Keine Quelle für die Schleuse; „wichtiger als" ist ungeprüft. |
| 9 | Auslöser sind zuerst eine Frage des Vertrauensmodells | gestützt | Belege sind Vorfallsberichte, keine kontrollierten Studien. |

## Was das Papier übersieht oder falsch macht

1. Keine Option „ein Agent" und kein Kostenmaß. Kim u. a. zeigen jede Mehragenten-Variante bei einer Programmier-Messreihe leicht hinter dem Einzelagenten.
2. Der Prüfhaken prüft das Vorhandensein, nicht die Güte. Es fehlen Kriterien, Unabhängigkeit bei gleicher Modellfamilie, eine Obergrenze für Runden und Tests auf dem zusammengeführten Stand.
3. Die Belegtabelle enthält Fehlzuschreibungen; die Einstufungen „gut" und „mittel" sind zu großzügig.
4. Der Erfahrungsabschnitt ist eine Nacht, von einem Beteiligten berichtet, ohne Zählung.
5. Der Inhalt eines Alarms ist selbst ungeprüfte Eingabe.
6. Kanal oder Aufgabe wird als Detail behandelt und ist zentral.

## Geforderte Änderungen vor einem Bau-Ziel

1. Die Belegtabelle berichtigen und die Stärken herabstufen.
2. „Ein Agent, keine Verteilung" als Lenkung aufnehmen; Messgrößen vor dem Bau festlegen (entgangene Fehler, Nacharbeitsrunden, Tokens, Wartezeit des Owners).
3. Den Prüfhaken über einen Vermerk hinaus festlegen: Prüfer hat nicht geschrieben, frischer Kontext, Kriterien je Profil, Testlauf auf dem zusammengeführten Stand, wo möglich ein anderes Modell, Obergrenze für Runden; Fangrate mit gesetzten Fehlern messen.
4. Das Bau-Ziel begrenzen auf die Teilung des Skills, die signierte Einstellung und die Profile „Software-Fabrik" und „Untersuchung". Die Profile „Einsatz" und „Betrieb" als Versuche führen.
5. Kanal oder Aufgabe vor dem Bau entscheiden; die Schleuse mit einem Verdichtungstest prüfen.

## Quellen des Prüfers

- Anthropic, Multi-agent coordination patterns, 2026-04-10: https://claude.com/blog/multi-agent-coordination-patterns
- Anthropic, Building effective agents, 2024-12-19: https://www.anthropic.com/engineering/building-effective-agents
- Anthropic, How we built our multi-agent research system, 2025-06-13: https://www.anthropic.com/engineering/multi-agent-research-system
- Cognition, Don't Build Multi-Agents, 2025-06-12: https://cognition.com/blog/dont-build-multi-agents
- Cognition, Multi-Agents: What's Actually Working, 2026-04-22: https://cognition.com/blog/multi-agents-working
- Cemri u. a., Why Do Multi-Agent LLM Systems Fail?: https://arxiv.org/abs/2503.13657
- Kim u. a., Towards a Science of Scaling Agent Systems: https://arxiv.org/abs/2512.08296
- Tran und Kiela, 2026-04-02: https://arxiv.org/abs/2604.02460
- Song, When Does a Second Model Help?, 2026-10-01: https://arxiv.org/abs/2610.01471
- Mediratta u. a., Decentralized Multi-Agent Coordination and Communication in Shared Codebases, 2026-10-30: https://arxiv.org/abs/2611.00314
- Dochkina, Drop the Hierarchy and Roles, 2026-03-30: https://arxiv.org/abs/2603.28990
- Nur Suchzusammenfassung: CooperBench (https://arxiv.org/abs/2601.13295); Loop-Back Authority in LLM Agent Teams (https://arxiv.org/abs/2609.14767); Difficulty-Aware Agentic Orchestration (https://arxiv.org/abs/2509.11079)
