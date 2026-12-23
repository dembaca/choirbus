# Konzept: Wählbare Ablaufmuster auf dem Choirbus

Stand: 2026-12-04, zweite Fassung, nach der Prüfung durch drei unabhängige Agenten überarbeitet. Zum Review durch den Owner. Verfasst vom Koordinator in einem anderen Kanal. Dieses Papier steht für sich; es ist noch kein Auftrag. Als Ziel an das Entwicklerteam geht es erst nach dem Review des Owners.

**Das Ergebnis der Prüfung vorweg.** Von neun Kernaussagen hat die Mehrheit der Prüfer vier gestützt, keine widerlegt und fünf unentschieden gelassen. Gestützt sind die Prüfung mit frischem Kontext samt hartem Haken, die Regel „ein Schreiber, lesend parallel", die signierte Einstellung des Owners und die Auslöser als Frage des Vertrauensmodells. Unentschieden blieb unter anderem, ob wenige Muster genügen und ob drei Schichten besser sind als die Matrix. Die Prüfer fanden außerdem Fehler in meinen Belegen und mehrere Lücken; alles steht in Abschnitt 13, und die Fassung hier ist entsprechend geändert. Die Berichte liegen in diesem Ordner.

Die drei weiteren Themen vom 4. Dezember 2026 (Kontext bei langlaufenden Agenten, Starten und Stoppen, autonome Agenten) stehen in einem eigenen Papier, das nicht in diesem Repository liegt.

## 1. Anlass und Ziel

Heute arbeiten die Agenten auf dem Choirbus nach einem einzigen Ablauf: Ein Koordinator je Kanal verteilt Arbeit an Arbeiter, und ein Meta-Koordinator handelt über Kanäle hinweg im Auftrag des Owners. Dieser Ablauf steht in den Skills, die jeder Agent je nach Rolle in seinen Kontext lädt.

Die Idee des Owners vom 4. Dezember 2026: Der Ablauf soll nicht starr sein. Der Owner soll festlegen können, wie die Agenten eines Kanals zusammenarbeiten, passend zum Einsatzfeld.

Dieses Papier schlägt vor, wie das gehen kann, was davon leicht ist und was Code braucht, und worauf die Aussagen sich stützen.

## 2. Wie die Sache heißt

- **In der Organisationstheorie:** Organisationsgestaltung, genauer Koordinationsmechanismen (Mintzberg). Er unterscheidet fünf: gegenseitige Abstimmung, direkte Aufsicht und die Standardisierung von Abläufen, von Ergebnissen und von Fähigkeiten. Koordinator mit Arbeitern ist „direkte Aufsicht". Das meiste, was der Bus heute schon tut (Statuswörter, Übergaben, Skills), ist Standardisierung.
- **In der KI-Gemeinde:** „Multi-Agent Orchestration Patterns" oder „Multi-Agent Coordination Patterns".
- **In der älteren Forschung zu Mehragentensystemen:** „organisational paradigms" (Horling und Lesser 2004). „Aufgabe nach Fähigkeit nehmen" entspricht dort dem Contract-Net-Protokoll und der Tafel-Architektur, beide seit Jahrzehnten mit bekannten Schwächen beschrieben.

## 3. Ausgangslage

Ein Ablaufmuster hat auf dem Bus zwei Seiten.

- **Die weiche Seite** ist Text: der Skill und seine Zusatzdateien. Er sagt den Agenten, wie sie sich verhalten sollen. Ein Agent kann davon abweichen.
- **Die harte Seite** ist Code: die Krone (genau ein Koordinator je Kanal), die Anfragen an Menschen mit Karte und Reaktion, das Vertrauensmodell (wessen Freigabe zählt), die Vertretung über Kanäle hinweg (Mandat), die Rechte bei NATS.

Heute sind im Skill zwei Dinge vermischt: Regeln, die für jede Zusammenarbeit gelten, und Regeln, die nur zu unserem einen Ablauf gehören.

## 4. Der Vorschlag: drei Schichten

Der Owner hat eine Matrix aus zwei Dimensionen vorgeschlagen: Organisationsform mal Einsatzfeld. Dieses Papier behält die Matrix als Entwurfsraum, schlägt aber vor, dass der Owner nicht eine Zelle wählt, sondern ein fertiges Einsatzprofil mit einer dazu erprobten Lenkung.

Das ist eine Entscheidung für weniger Bauaufwand und weniger ungeprüfte Kombinationen, kein Forschungsbefund: Alle drei Prüfer ließen offen, ob drei Schichten besser sind als die Matrix. Zwei wiesen darauf hin, dass die Matrix zurückkehrt, sobald der Owner die Lenkung eines Profils frei ändern darf. Deshalb gilt in dieser Fassung: Ein Profil lässt nur die Lenkungen zu, mit denen es erprobt ist.

| Schicht | Inhalt | Wer legt fest |
|---|---|---|
| Kern | was für jede Zusammenarbeit gilt | fest, für alle |
| Lenkung | wer die Arbeit in einem Kanal steuert | der Owner, je Kanal, aus dem, was das Profil zulässt |
| Einsatzprofil | Rollen, Prüfung, Freigabepunkt, Parallelität, Auslöser, Rechte | der Owner, je Kanal, aus Vorlagen |

### 4.1 Der Kern

Der Kern beschreibt den Bus als Substrat. Er ist für alle Kanäle gleich und nicht austauschbar.

- das Nachrichtenformat und die Statuswörter
- die Buchführung: Ankündigung, Übergabe beim Leerlauf, offene Anfragen
- das Zusammenspiel der Komponenten: Bus-Server, Brücke, Anmeldedienst, Konsole
- das Vertrauensmodell: wer Owner ist, wessen Freigabe zählt, was eine weitergegebene Aussage wert ist
- Freigaben und Anfragen an Menschen
- die Regeln für Unteragenten und für die Sandbox

Neu im Kern wäre eine Regel zu **Status und Herkunft von Aussagen** (Abschnitt 7).

Für jede Kernregel muss das Bau-Ziel sagen, ob Code oder Text sie erzwingt (Abschnitt 6.3). Solange eine Regel nur Text ist, kann ein Agent von ihr abweichen.

### 4.2 Die Lenkung

| Lenkung | Kern | Stand auf dem Bus |
|---|---|---|
| Ein Agent, keine Verteilung | eine Sitzung arbeitet allein, mit Unteragenten nach eigenem Ermessen | vorhanden |
| Koordinator mit Arbeitern | einer verteilt, die anderen liefern | vorhanden (Krone) |
| Meta-Orchestrator | einer verteilt Arbeit über mehrere Kanäle im Auftrag des Owners | vorhanden (Vertretung, je Kanal vom Owner gesetzt) |
| Ad hoc mit Einsatzleitung | einer leitet, die anderen nehmen sich Aufgaben nach ihren Fähigkeiten | Bausteine vorhanden; das Nehmen nach Fähigkeit fehlt |
| Option: Gesprächspartner des Owners | eine eigene Sitzung zum Nachdenken, die nichts freigeben darf | nicht vorhanden (Abschnitt 7) |

**„Ein Agent, keine Verteilung" ist neu in dieser Fassung.** Die Belege sagen deutlich, dass mehrere Agenten nicht von selbst besser sind: mehr Tokens, und bei eng gekoppelter Arbeit teils schlechtere Ergebnisse als ein einzelner Agent. Die erste Frage an ein Vorhaben ist also, ob es überhaupt verteilt werden soll.

**Der Meta-Orchestrator verteilt, er gibt nicht frei.** Die erste Fassung nannte ihn nützlich für Freigaben. Kein Prüfer stützte das, einer widerlegte es, und die eigene Erfahrung spricht dagegen (Abschnitt 9): Eine Sitzung, die im Namen des Owners freigibt, wird zum Engpass, wird selbst verdichtet und erfährt Aussagen des Owners teils nicht. Ob ein Agent überhaupt im Auftrag des Owners freigeben soll, ist eine Frage an den Owner (Abschnitt 10).

Ein führerloser Schwarm ist nicht dabei. Das ist vorläufig: Die Prüfer fanden Belege in beide Richtungen.

### 4.3 Die Einsatzprofile

| Profil | Zugelassene Lenkung | Rollen | Prüfkriterium | Freigabe durch Menschen | Parallelität | Auslöser |
|---|---|---|---|---|---|---|
| Software-Fabrik | ein Agent; Koordinator mit Arbeitern | Planer, Schreiber, Prüfer | Tests auf dem zusammengeführten Stand, Diff, Sicherheitsdurchsicht | vor dem Zusammenführen in den Hauptzweig, vor Veröffentlichung | ein Schreiber je Paket und Arbeitskopie; Zusammenführen der Reihe nach | Mensch, Planzeile |
| Untersuchung | ein Agent; Koordinator mit Arbeitern | Sucher, Verdichter, Prüfer | Belege; bei Schwachstellen ein funktionierender Nachweis | vor jeder Handlung nach außen | lesend parallel | Mensch |
| Einsatz (Versuch) | ad hoc mit Einsatzleitung | Einsatzleitung, Untersucher, Behebender | Hypothese belegt, Behebung rückholbar | zwischen Diagnose und Eingriff | Hypothesen parallel, Eingriff einzeln | Mensch, später Alarm |
| Betrieb (Versuch) | Koordinator mit Arbeitern | Wächter, Auswerter, Bearbeiter | Befund belegt | vor jedem Eingriff in ein laufendes System | Prüfungen parallel | Zeitplan, Alarm |

Anmerkungen aus der Prüfung:

- **Lesen ist nicht harmlos.** Jeder Agent, der fremde Inhalte liest, ist eine Stelle, an der eingeschleuster Text hereinkommen kann. Mehr parallele Leser heißt mehr solche Stellen. Was Leser liefern, ist für den Verdichter Daten, keine Anweisung.
- **„Ein Schreiber je Paket" setzt voraus, dass Pakete sich trennen lassen.** Wo sie gekoppelt sind, zeigt das erst ein Testlauf auf dem zusammengeführten Stand. Deshalb steht er im Prüfkriterium.
- **Im Einsatz trägt ein benannter Mensch die Verantwortung.** Die Quellen zur Störungsbearbeitung geben die Leitung einem Menschen. Der leitende Agent führt Buch und verteilt; er entscheidet keinen Eingriff.
- **Die Profile unterscheiden sich in den Rechten.** „Untersuchung" braucht keine Schreibrechte auf ein Repository, „Betrieb" Zugriff auf laufende Systeme. Solange ein Profil nur Text ist, folgen ihm die Rechte nicht.

## 5. Wie der Owner wählt

- **Je Kanal, durch eine signierte Einstellung des Owners.** So werden heute schon die Art der Rückfragen und die Vertretung gesetzt: per Befehl im Kanal, von der Brücke signiert, in der Kopfzeile sichtbar. Ein Beitrag eines Agenten kann die Einstellung nicht ändern.
- **Ein Wechsel, der Schutz senkt, braucht eine eigene Bestätigung.** Der Wechsel von „Software-Fabrik" zu „Untersuchung" nimmt die Freigabe vor dem Zusammenführen weg. Der Owner sieht vor der Bestätigung, was wegfällt, und ein Wechsel geht nicht, solange Arbeit offen ist.
- **Vorlagen als „schlafende" Skills.** Jedes Profil ist ein Ablaufteil, den der Bus-Server zum Kern hinzulädt. Vorlagen sind an eine Version gebunden.
- **Eigene Texte des Owners zunächst nur als Zusatz, und gehärtet.** Unsichtbare Zeichen werden entfernt, der Owner sieht den Text vor dem Signieren so, wie die Agenten ihn bekommen, der Zusatz hat ein Ablaufdatum. Die erste Fassung behauptete, ein Zusatz könne den Kern nicht überstimmen. Für Text lässt sich das nicht garantieren. Verlässlich ist nur: Was Code erzwingt (Freigabepunkte, Prüfvermerk, Rechte), kann kein Zusatz ändern.

Die Signatur sichert die Herkunft der Einstellung. Sie sichert nicht, dass die Agenten sie befolgen, und die Brücke wird damit zur Stelle, an der alles hängt.

## 6. Was Code braucht

### 6.1 Übersicht

| Was | Warum | Umfang (Schätzung des Verfassers) |
|---|---|---|
| Skill in Kern und Ablaufteil teilen | Voraussetzung für alles Weitere | mittel, vor allem Text |
| Einstellung „Ablauf" je Kanal, signiert, in der Kopfzeile | Auswahl durch den Owner | klein bis mittel |
| Prüfvermerk vor „fertig" | macht das Profil mit Pflichtprüfung verlässlich | mittel bis groß (Abschnitt 6.2) |
| Rechte an das Profil binden | sonst ist ein Profil nur eine Bitte | groß, berührt corral und die Rechte bei NATS |
| Aufgabe nach Fähigkeit nehmen | für „ad hoc mit Einsatzleitung" | mittel |
| Auslöser durch Zeitplan und Alarm | für das Profil „Betrieb" | groß, eigener Entwurf (siehe das eigene Papier zu den weiteren Themen) |
| Zusatztext des Owners je Kanal | eigene Regeln | klein bis mittel |

### 6.2 Der Prüfvermerk

Alle drei Prüfer stützen den harten Haken, und alle drei sagen dasselbe dazu: Ein Vermerk belegt, dass geprüft wurde, nicht dass die Prüfung unabhängig oder gut war. Durchwinken und verwandte Fehler von Prüfern desselben Modells sind die bekannten Schwächen des Vier-Augen-Prinzips. Der Vermerk muss deshalb mehr sein als ein Häkchen.

- Der Bus-Server stellt ihn aus, nicht der Agent.
- Er ist an den genauen Stand gebunden (bei Code: die Prüfsumme des Commits) und wird durch jede Änderung ungültig.
- Der Prüfer ist nachweislich eine andere Sitzung als der Verfasser. Ein Unteragent des Verfassers genügt nicht. Eine andere Sitzung ist aber noch keine unabhängige: Gleiches Modell und gleiche Vorlage teilen blinde Flecken.
- Er enthält geschriebene Befunde und die Kriterien des Profils, gegen die geprüft wurde.
- Zum Vermerk gehört ein Testlauf auf dem zusammengeführten Stand.
- Wo möglich, prüft ein anderes Modell. Eine Messung aus dem Oktober 2026 fand mit einem zweiten Modell mehr gesetzte Fehler als mit zwei Prüfungen desselben Modells (56,7 gegenüber 42,7 Prozent; eine einzelne Arbeit eines einzelnen Autors).
- Die Zahl der Prüfrunden ist begrenzt.

Ob der Haken wirkt, wird gemessen: mit absichtlich gesetzten Fehlern und mit Stichproben durch einen Menschen.

### 6.3 Was vor dem Bau festzulegen ist

- **Ein Bedrohungsmodell.** Akteure: ein fehlgeleiteter Agent, der Verfasser fremder Inhalte, ein übernommenes Konto des Owners, eine übernommene Brücke. Je Kernregel: Erzwingt sie Code oder Text?
- **Wer den Erzwinger ändern darf.** Die Agenten, die der Haken binden soll, würden ihn selbst bauen. Änderungen am erzwingenden Code, am Kern und an den Profilen brauchen deshalb die Freigabe eines Menschen, nicht die eines Agenten mit Mandat.
- **Messgrößen.** Entgangene Fehler, Nacharbeitsrunden nach dem Zusammenführen, Tokens, Wartezeit des Owners. Ohne sie lässt sich nicht sagen, ob ein Profil besser ist als ein einzelner Agent.
- **Kapazität für Freigaben.** Jedes Profil fügt Freigabepunkte hinzu, und der Owner ist schon heute der Engpass. Festzulegen ist, wie viele Freigaben gleichzeitig offen sein dürfen und was nach Kriterien statt durch eine Person freigegeben ist.

## 7. Die Schleuse zwischen Nachdenken und Anweisen

Der Hinweis des Owners vom 4. Dezember 2026: Ein Mensch denkt laut und stellt Hypothesen in den Raum. Landen sie im Kontext eines Agenten, der auch steuert, kann eine Verdichtung des Kontexts aus einer verworfenen Hypothese eine Tatsache machen.

Das Problem ist belegt: Mehrere Arbeiten aus 2026 berichten, dass Verdichtung Fakten und Einschränkungen unbemerkt verliert, und empfehlen Zustand außerhalb des Kontexts.

Der Vorschlag:

- **„Entschieden" ist nur, was in einem vom Owner signierten Beleg steht.** Heute ist das die Karte einer Anfrage mit seiner Reaktion. Kein Agent vergibt diesen Status, auch nicht für eine Aussage, die der Owner im Gespräch gemacht hat.
- **Alles andere ist Gespräch.** Ein Agent kann Hypothesen und Verworfenes für sich festhalten. Das hilft, ist aber so verdichtbar wie jeder andere Text. Verlässlich ist allein der Beleg außerhalb.
- **Als Option in der Lenkung: ein Gesprächspartner des Owners.** Eine eigene Sitzung, mit der der Owner nachdenkt. Sie darf nichts freigeben. Was als Auftrag zum Koordinator geht, bestätigt der Owner selbst.

Die erste Fassung behauptete, die Schleuse sei wichtiger als der vorgeschaltete Agent. Dafür gibt es keinen Vergleich; zwei Prüfer ließen es offen. Prüfen lässt es sich mit einem Versuch: Übersteht eine verworfene Hypothese eine Verdichtung als verworfen?

## 8. Worauf die Aussagen sich stützen

Die Tabelle der ersten Fassung enthielt Fehler, die der Prüfer der Belege gefunden hat (Abschnitt 13.3). Hier die berichtigte Fassung.

| Kernaussage | Stütze | Stärke |
|---|---|---|
| Koordinator mit Arbeitern als Ausgangspunkt | Anthropic, „Multi-agent coordination patterns" (April 2026): „For most use cases, we recommend starting with orchestrator-subagent"; derselbe Artikel nennt als Schwäche, dass der Orchestrator zum Engpass für Information wird | mittel (eine Herstellerquelle) |
| Mehrere Agenten sind kein Selbstzweck | Anthropic, „Building effective agents" (Dezember 2024): die einfachste Lösung zuerst; Kim u. a. (Dezember 2025): die beste Architektur hängt von der Aufgabe ab, bei einer Programmier-Messreihe lag jede Mehragenten-Variante leicht hinter dem Einzelagenten; Tran und Kiela (April 2026) für mehrstufiges Schließen | gut |
| Unabhängige Prüfung mit frischem Kontext lohnt sich | Cognition (April 2026): rund zwei Fehler je Pull-Request, eine Herstellerzahl über das eigene Produkt; Song (Oktober 2026); dagegen die Forschung zum Vier-Augen-Prinzip: Koyama u. a. (2020), Sagan (2004), Knight und Leveson (1986) | mittel, mit Vorbehalt |
| Schreibend ein Schreiber, lesend parallel | Cognition (April 2026); Mediratta u. a. (Oktober 2026): Erfolg fiel von 62 auf 16 Prozent bei parallelen Agenten auf widersprüchlichen Aufgaben; Malone und Crowston (1994) | gut |
| Unabhängige Agenten ohne zentrale Koordination verstärken Fehler | Kim u. a.: 17,2 gegenüber 4,4, aber als Maß für Mehrarbeit in den Abläufen; auf Ebene der Aufgabe rund 1,1 bis 1,3 und in der Arbeit nicht signifikant | schwach |
| Fehler entstehen oft im Entwurf des Systems | Cemri u. a. (2025): 41 bis 87 Prozent Fehlschläge über sieben Rahmenwerke; die Arbeit empfiehlt klar festgelegte Rollen | mittel |
| Führerloser Schwarm | dagegen Cognition („mostly a distraction", gemeint sind beliebige Netze verhandelnder Agenten); dafür Kim u. a. (dezentral bei zwei von sechs Vergleichen vorn) | offen |
| Meta-Orchestrator | keine Quelle gefunden; Galbraith (1974) erklärt den Engpass | keine |
| Ad hoc mit Einsatzleitung | Bigley und Roberts (2001) für Menschen; kritisch Jensen und Thompson (2016); für Agenten keine Quelle | schwach |
| Verdichtung verliert Verbindliches | „Governance Decay" (Juni 2026), „Benchmarks Are Surprisingly Compaction-Friendly" (Oktober 2026) | mittel |
| Auslöser als Einfallstor | Vorfallsberichte und Angriffsstudien: „When AIOps Become AI Oops" (August 2025), LogJack (April 2026), PromptPwnd (Dezember 2025) | mittel |

Für ein „Highlander"-Muster als Koordinationsmuster fand sich keine belastbare Quelle. Eine „Highlander Rule" (Matthew Sinclair, 2026) als Regel für Code, den Agenten schreiben, hat die erste Recherche genannt; die Prüfer haben sie nicht nachgeprüft.

Die Quellen stehen mit Adresse in den Prüfberichten in diesem Ordner. Fast alle hat ein Unteragent gelesen, viele nur als Zusammenfassung. Wer eine Zahl aus diesem Papier weiterverwendet, sollte sie an der Quelle nachlesen.

## 9. Erfahrung aus der eigenen Arbeit

In der Nacht vom 3. auf den 4. Dezember 2026 hat das Entwicklerteam in seinem Kanal 27 Pull-Requests in den Release-Zweig für 0.110.0 gebracht. Die Besetzung: zwei Entwickler-Agenten, eine Prüferin (die Krone des Kanals) und der Koordinator aus dem Kanal des Verfassers als Freigebender im Auftrag des Owners.

Das ist eine Nacht, berichtet von einem Beteiligten, ohne Zählung von Fehlern oder Runden. Es sind Beobachtungen, keine Messung.

- **Zwei unabhängige Leser fanden Verschiedenes.** Die Prüferin fand mehrfach Löcher, die der Freigebende übersehen hatte, und umgekehrt.
- **Der Engpass war der Eine.** Jede Freigabe lief über eine Sitzung, und am Ende brauchten viele Merges die Hand des Owners.
- **Paralleles Schreiben kostet beim Zusammenführen.** In einem Fall hatte ein Merge eine festgehaltene Prüfsumme eines anderen Pull-Requests verschoben; das zeigte erst ein Testlauf auf dem zusammengeführten Stand.
- **Weitergegebene Aussagen sind die häufigste Unsicherheit.** Geschriebene Antworten des Owners in den Strängen anderer Agenten erreichten den Freigebenden nicht.
- **Verdichtung ist real.** Die Sitzung des Freigebenden wurde mehrfach verdichtet. Getragen haben die Übergabe-Beiträge.

Der zweite und der vierte Punkt sprechen gegen einen Agenten als Freigabe-Instanz.

## 10. Offene Fragen an den Owner

1. **Gilt die Wahl je Kanal oder je Aufgabe?** Zwei Prüfer nennen das die Kernfrage: Die Forschung sagt, die Struktur müsse der Aufgabe folgen. Der Prüfer für Sicherheit rät, je Kanal zu bleiben, weil sonst jemand die Aufgabe einordnen muss, und das wäre ein Agent. Vorschlag des Verfassers: je Kanal, und für eine andersartige Aufgabe ein eigener Kanal.
2. **Soll ein Agent weiter im Auftrag des Owners Merges freigeben?** Das Mandat vom 2. Dezember 2026 hat in der Nacht getragen, aber mit den Schwächen aus Abschnitt 9. Die Alternative: Freigabe nach Kriterien (Prüfvermerk vorhanden, Tests auf dem zusammengeführten Stand grün), und ein Mensch nur für das, was die Kriterien nicht abdecken.
3. **Welche Profile zuerst?** Vorschlag: „Software-Fabrik" und „Untersuchung". „Einsatz" und „Betrieb" bleiben Versuche.
4. **Soll der Prüfvermerk in den ersten Schritt?** Ohne ihn ist „Software-Fabrik" nur Text. Mit ihm wird der erste Schritt deutlich größer.
5. **Soll der Gesprächspartner des Owners eine eigene Sitzung werden?**

## 11. Nicht Teil dieses Vorschlags

- vollständig eigene Ablaufmuster des Owners, die den Ablaufteil ersetzen
- eine Änderung an der Krone (es bleibt bei einem Koordinator je Kanal)
- Schwarm ohne Leitung, Debatte zwischen Agenten, fest verteilte Firmenrollen
- jede Änderung an Freigaben, Rechten oder am Vertrauensmodell, die nicht ausdrücklich in Abschnitt 6 genannt ist

## 12. Vorschlag für die Reihenfolge

Als Bau-Ziel, nach dem Review des Owners:

1. Das Bedrohungsmodell und die Messgrößen (Abschnitt 6.3).
2. Den Skill in Kern und Ablaufteil teilen, ohne das Verhalten zu ändern.
3. Die Einstellung „Ablauf" je Kanal, mit den Profilen „Software-Fabrik" und „Untersuchung" und den Lenkungen „ein Agent" und „Koordinator mit Arbeitern".
4. Den Prüfvermerk nach Abschnitt 6.2.

Später, jeweils nach eigener Entscheidung:

5. Rechte an das Profil binden; Zusatztext des Owners.
6. „Ad hoc mit Einsatzleitung" und das Profil „Einsatz" als Versuch.
7. Auslöser durch Zeitplan und Alarm als eigener Entwurf, danach das Profil „Betrieb".

## 13. Kritische Prüfung durch drei Agenten

### 13.1 Wie geprüft wurde

Drei Unteragenten haben die erste Fassung unabhängig voneinander gelesen, jeder mit eigenem Blickwinkel und dem Auftrag, Fehler zu finden und stützende wie widerlegende Quellen zu suchen. Keiner kannte die Berichte der anderen.

- Organisationstheorie und klassische Forschung zu Mehragentensystemen ([`pruefbericht-organisationstheorie.md`](pruefbericht-organisationstheorie.md))
- Belege zu Systemen aus mehreren Sprachmodell-Agenten, samt Prüfung der Zitate ([`pruefbericht-belege-sprachmodell-agenten.md`](pruefbericht-belege-sprachmodell-agenten.md))
- Sicherheit, Vertrauen und Betrieb ([`pruefbericht-sicherheit-betrieb.md`](pruefbericht-sicherheit-betrieb.md))

Grenzen der Prüfung: Alle drei sind Unteragenten desselben Modells wie der Verfasser, also gerade nicht unabhängig im Sinn von Abschnitt 6.2. Die meisten Quellen wurden nur als Zusammenfassung gelesen. Der Verfasser hat keine Quelle der Prüfer selbst nachgelesen. Die zweite Fassung ist nicht noch einmal geprüft.

### 13.2 Urteile und Mehrheit

| Nr. | Kernaussage der ersten Fassung | Organisations­theorie | Belege | Sicherheit | Mehrheit |
|---|---|---|---|---|---|
| 1 | Wenige Muster genügen | unentschieden | unentschieden | unentschieden | unentschieden |
| 2 | Drei Schichten sind besser als die Matrix | unentschieden | unentschieden | unentschieden | unentschieden |
| 3 | Prüfung mit frischem Kontext, mit hartem Haken | gestützt | gestützt | gestützt | gestützt, mit Vorbehalt |
| 4 | Ein Schreiber je Paket, lesend parallel | gestützt | gestützt | unentschieden | gestützt |
| 5 | Ad hoc mit Einsatzleitung, kein Schwarm | unentschieden | unentschieden | gestützt | unentschieden |
| 6 | Meta-Orchestrator nützlich für Freigaben, schwach für Durchsatz | unentschieden | unentschieden | widerlegt (Freigaben) | unentschieden |
| 7 | Signierte Einstellung des Owners, eigener Text nur als Zusatz | gestützt | unentschieden | gestützt | gestützt |
| 8 | Schleuse wichtiger als vorgeschalteter Agent | unentschieden | unentschieden | gestützt | unentschieden |
| 9 | Auslöser sind zuerst eine Frage des Vertrauensmodells | gestützt | gestützt | gestützt | gestützt, zu eng gefasst |

Vier gestützt, keine von der Mehrheit widerlegt, fünf unentschieden. „Unentschieden" hieß fast immer: Es gibt dazu keine Forschung, oder Belege in beide Richtungen.

Zur sechsten Aussage gibt es keine Mehrheit für „widerlegt", aber alle drei Prüfer sagen, dass die Hälfte zu den Freigaben dem eigenen Erfahrungsabschnitt widerspricht. Der Verfasser hat sie deshalb zurückgenommen.

### 13.3 Fehler in den Belegen der ersten Fassung

Gefunden vom Prüfer der Belege:

- Der Satz von Cognition, etwas werde „still being improved", betrifft einen Manager mit Kind-Agenten, nicht einen Meta-Orchestrator. Für den Meta-Orchestrator bleibt keine Quelle.
- Die Arbeit von Cemri u. a. belegt keine hohen Fehlerraten rollenbasierter Systeme. Sie empfiehlt im Gegenteil klar festgelegte Rollen.
- „Rund 42 Prozent aus schlechter Spezifikation" gilt nur für eine ältere Fassung der Arbeit, und die Kategorie heißt Fehler im Systementwurf.
- „17-fach gegenüber 4-fach" ist ein Maß für Mehrarbeit in den Abläufen, nicht für Fehler im Ergebnis.
- „Building effective agents" stützt kein Grundmuster, sondern die einfachste Lösung.

Die Einstufungen „gut" und „mittel" der ersten Fassung waren zu großzügig. Abschnitt 8 ist berichtigt.

### 13.4 Was sich durch die Prüfung geändert hat

| Befund | Von wem | Änderung |
|---|---|---|
| Der Prüfvermerk belegt eine Prüfung, keine unabhängige oder gute | alle drei | Abschnitt 6.2 neu: Festlegung des Vermerks, Messung mit gesetzten Fehlern |
| Keine Option „ein Agent", kein Kostenmaß | Belege | Lenkung „ein Agent" in Abschnitt 4.2; Messgrößen in Abschnitt 6.3 |
| Die Freigabe durch den Meta-Orchestrator widerspricht der eigenen Erfahrung | alle drei | Abschnitt 4.2 und Frage 2 in Abschnitt 10 |
| Die Agenten bauen ihren eigenen Prüfer | Sicherheit | Abschnitt 6.3: Freigabe eines Menschen für den erzwingenden Code |
| Die Wahl des Profils ist ein Hebel, Schutz zu senken | Sicherheit | Abschnitt 5: eigene Bestätigung, kein Wechsel bei offener Arbeit |
| Der Zusatz des Owners ist ein dauerhafter Weg in jeden Agenten; „kann den Kern nicht überstimmen" ist nicht haltbar | Sicherheit | Abschnitt 5: Härtung, und die Behauptung zurückgenommen |
| Die Matrix kehrt zurück, wenn die Lenkung frei wählbar ist | Organisationstheorie, Sicherheit | Abschnitt 4: Ein Profil lässt nur erprobte Lenkungen zu |
| „Lesend beliebig" übersieht eingeschleusten Text | Sicherheit | Abschnitt 4.3 |
| Im Einsatz gehört die Leitung einem Menschen | Sicherheit, Organisationstheorie | Abschnitt 4.3; „Einsatz" und „Betrieb" als Versuche |
| Wer vergibt den Status einer Aussage? | Organisationstheorie, Sicherheit | Abschnitt 7: „entschieden" nur aus signiertem Beleg |
| Kein Bedrohungsmodell; keine Antwort auf den Engpass bei Freigaben | Sicherheit, Organisationstheorie | Abschnitt 6.3 |
| Kanal oder Aufgabe ist die Kernfrage | Organisationstheorie, Belege | Frage 1 in Abschnitt 10, mit beiden Sichten |
| Standardisierung und ältere Verfahren fehlen | Organisationstheorie | Abschnitt 2 |

### 13.5 Wo die Prüfer uneins sind

- **Kanal oder Aufgabe.** Zwei Prüfer halten die Wahl je Aufgabe für sachlich richtig, einer hält sie für gefährlich. Das entscheidet der Owner.
- **Einsatzleitung.** Ein Prüfer stützt sie, zwei sehen den Ausschluss führerloser Formen als nicht belegt.
- **Die Schleuse.** Ein Prüfer stützt sie mit Quellen zur Verdichtung, zwei vermissen den Vergleich mit dem vorgeschalteten Agenten.

### 13.6 Was der Verfasser nicht übernommen hat

- Die Profile nach Arten von Abhängigkeit statt nach Einsatzfeldern zu ordnen (Vorschlag des Prüfers für Organisationstheorie). Der Gedanke ist begründet, aber Einsatzfelder sind das, woran ein Owner denkt. Offen für das Urteil des Owners.
