# Prüfbericht zum Hauptpapier: Sicherheit, Vertrauen und Betrieb

Bericht eines der drei unabhängigen Prüfer (Unteragent des Koordinators im Kanal des Verfassers), 2026-12-04, gekürzt wiedergegeben. Der Prüfer hat seine Quellen nach eigener Angabe nur als Suchzusammenfassung gelesen, nicht an der Primärquelle; alle Zahlen sind deshalb ungeprüft. Zu Architekturen für Penetrationstests mit mehreren Agenten hat er nichts gefunden (die Suche wurde abgelehnt).

## Urteile zu den neun Kernaussagen

| Nr. | Kernaussage | Urteil | Begründung in Kürze |
|---|---|---|---|
| 1 | Wenige Muster genügen | unentschieden | Keine Sicherheitsquelle dazu. Weniger Konfigurationen heißt weniger ungeprüfte Zustände; aber die Profile unterscheiden sich in den Rechten, und das verdeckt „wenige Einstellungen". |
| 2 | Drei Schichten statt Matrix | unentschieden | Ein fester Kern außerhalb der Verdichtung wird gestützt („Governance Decay", arXiv 2606.22528). Der Kern ist aber teils Text, von dem ein Agent abweichen kann; und weil der Owner die Lenkung eines Profils ändern darf, kehren die ungeprüften Zellen zurück. |
| 3 | Prüfung mit frischem Kontext, harter Haken | gestützt, mit Grenze | Leitplanken gehören an die Werkzeuggrenze (Komodor, Obsidian Security). Prüfer desselben Modells machen verwandte Fehler (Preprint 202601.0892, arXiv 2604.07650): Der Haken erzwingt, dass geprüft wurde, nicht dass unabhängig geprüft wurde. |
| 4 | Ein Schreiber, lesend parallel | unentschieden | „Lesend beliebig" ist überzogen: Leser sind die Stelle, an der eingeschleuster Text hereinkommt („Prompt Infection", arXiv 2410.07283). |
| 5 | Einsatzleitung, kein Schwarm | gestützt, mit Wendung | Die Quellen geben die Leitung einem benannten Menschen, nicht einem Agenten. Der Orchestrator ist das meistangegriffene Glied (arXiv 2609.22949). |
| 6 | Meta-Orchestrator nützlich für Freigaben | widerlegt (Hälfte „Freigaben") | Ein Agent, der im Namen des Owners freigibt, ist die Form des „verwirrten Stellvertreters" (arXiv 2510.17276). Abschnitt 9 des Papiers zeigt selbst: mehrfach verdichtet, Aussagen des Owners kamen nicht an, Engpass. |
| 7 | Signierte Einstellung, eigener Text nur als Zusatz | gestützt in der Richtung, in der Wirkung überzogen | „Ein Zusatz kann den Kern nicht überstimmen" lässt sich für Text nicht erzwingen (arXiv 2505.18333, arXiv 2510.09023). Eine Signatur belegt die Herkunft, nicht die Harmlosigkeit. |
| 8 | Schleuse zwischen Nachdenken und Anweisen | gestützt | Verdichtung verliert Fakten unbemerkt; empfohlen wird Zustand außerhalb (arXiv 2603.17781, arXiv 2606.11213). Statusvermerke im Kontext sind so verdichtbar wie alles andere; nur die Aufzeichnung außerhalb hält. |
| 9 | Auslöser sind zuerst eine Frage des Vertrauensmodells | gestützt, zu eng gefasst | Ereignisgesteuerte Agenten wurden ohne Menschen in der Schleife gekapert (Straiker, LogJack arXiv 2604.15368, PromptPwnd, „Comment and Control"). Dritte Frage neben „wer" und „mit wessen Rechten": Der Inhalt des Ereignisses ist ungeprüfter Text. |

## Was das Papier übersieht oder zu schwach sagt

1. **Die Gebauten bauen ihren Prüfer.** Die Agenten, die der Haken binden soll, schreiben ihn. Keine Regel verlangt die Freigabe eines Menschen für Änderungen am erzwingenden Code, am Kern und an den Profilen.
2. **Der Prüfvermerk ist eine Behauptung, keine Prüfung.** Offen ist, wer ihn ausstellt, woran er gebunden ist und was eine vom Verfasser gesteuerte Sitzung daran hindert, ihn zu erzeugen.
3. **Der Zusatz des Owners ist ein dauerhafter Weg in jeden Agenten.** Eingefügter Text kann unsichtbare Zeichen tragen (Pillar Security, „Rules File Backdoor", März 2025). Eine Längengrenze hilft dagegen nicht; ein Ablaufdatum fehlt.
4. **Die Wahl des Profils ist ein Hebel nach unten.** Der Wechsel von „Software-Fabrik" zu „Untersuchung" nimmt die Freigabe vor dem Zusammenführen weg. Bei einer Wahl je Aufgabe: Wer ordnet die Aufgabe ein?
5. **Ermüdung bei Freigaben.** Jedes Profil fügt Freigabepunkte hinzu, und der Owner ist schon der Engpass.
6. **Die Brücke ist eine einzelne Vertrauenswurzel.** Sie signiert die Einstellungen; Vorlagen haben keine genannte Versionsbindung.

## Geforderte Änderungen vor einem Bau-Ziel

1. Ein Bedrohungsmodell: Akteure benennen und je Kernregel sagen, ob Code oder Text sie erzwingt.
2. Den Prüfvermerk festlegen: nur vom Server ausgestellt, an den genauen Stand gebunden, durch jede Änderung ungültig, Prüfer nachweislich eine andere Sitzung. Freigabe eines Menschen für Änderungen am erzwingenden Code, am Kern und an den Profilen.
3. Rechte in Code an Profile binden; ein Wechsel, der Schutz senkt, braucht eine ausdrückliche Bestätigung des Owners und geht nicht bei offener Arbeit. Bei der Wahl je Kanal bleiben.
4. Den Zusatz des Owners härten: unsichtbare Zeichen entfernen, vor dem Signieren anzeigen, Ablaufdatum, technisch außer Reichweite der Freigabepunkte.
5. Auslöser als eigenen Entwurf behandeln: geprüfte Quellen, Inhalt als Daten, geschlossene Menge erlaubter Handlungen, zunächst nur lesend, Mengenbegrenzung.

## Quellen des Prüfers (ungeprüft übernommen)

- Pillar Security, Rules File Backdoor, März 2025: https://www.pillar.security/blog/new-vulnerability-in-github-copilot-and-cursor-how-hackers-can-weaponize-code-agents
- OWASP Top 10 for Agentic Applications, Dezember 2025 (über einen Leitfaden Dritter): https://docs.modulos.ai/frameworks/owasp-top-10-agentic
- Limits of Self-Correction in LLMs, 2026: https://www.preprints.org/manuscript/202601.0892/v1
- Auditing Behavioral Dependence in LLM Judges, April 2026: https://arxiv.org/html/2604.07650
- Aikido, PromptPwnd, Dezember 2025: https://www.aikido.dev/blog/promptpwnd-github-actions-ai-agents
- Cloud Security Alliance, Comment and Control, April 2026: https://labs.cloudsecurityalliance.org/research/csa-research-note-comment-control-github-prompt-injection-20/
- Governance Decay, Juni 2026: https://arxiv.org/pdf/2606.22528
- Beyond Compaction, Juni 2026: https://arxiv.org/pdf/2606.11213
- Knowledge Objects, März 2026: https://arxiv.org/pdf/2603.17781
- Straiker, AI SRE agent prompt injection: https://www.straiker.ai/blog/ai-sre-agent-prompt-injection-kubernetes-ransomware
- LogJack, April 2026: https://arxiv.org/html/2604.15368
- Komodor, Building AI SRE Agents, Part 4: https://komodor.com/blog/building-ai-sre-agents-part-4-agent-fleet/
- Obsidian Security, Prompt Injection: https://www.obsidiansecurity.com/blog/prompt-injection
- Do User-Authored Permission Policies Improve Protection, August 2026: https://arxiv.org/pdf/2608.27443
- Under the Hood of SKILL.md, Mai 2026: https://arxiv.org/pdf/2605.11418
- Prompt Infection, Oktober 2024: https://arxiv.org/pdf/2410.07283
- Breaking and Fixing Defenses Against Control-Flow Hijacking, Oktober 2025: https://arxiv.org/pdf/2510.17276
- Beyond Single-Model Injection, September 2026: https://arxiv.org/html/2609.22949v1
- An Exploration of Attacks on AI Agent Systems, Oktober 2026: https://arxiv.org/html/2610.12524
- A Critical Evaluation of Defenses against Prompt Injection Attacks, Mai 2025: https://arxiv.org/pdf/2505.18333
- The Attacker Moves Second, Oktober 2025: https://arxiv.org/abs/2510.09023
- The New Stack, 4 Ways AI Agents Redefine Incident Command: https://thenewstack.io/4-ways-ai-agents-redefine-incident-command/
