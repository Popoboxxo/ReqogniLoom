---
type: AuditReport
title: "Attribut-Konfiguration je Artefakttyp: Ist, Bewertung, Soll"
date: 2026-12-22
baseline: "ausgelieferte Definitionen 1.9.0-beta.16 @ d0a4989, laufender Stack gleicher Version"
author_agent: general-purpose
language: de
status: final
---

# Attribut-Konfiguration je Artefakttyp: Ist, Bewertung, Soll

**Frage:** Was ist an der ausgelieferten Attribut-Konfiguration gut, was schlecht, und was sollte im Standard anders eingestellt sein?

## 1. Gesamturteil

**Die fachliche Auswahl der Attribute ist gut. Ihre Durchsetzung und die Voreinstellungen sind es nicht.** Fast alles, was die Normen für Anforderungen, Tests, Entscheidungen und Risiken nahelegen, ist als Feld vorhanden. Drei Dinge entwerten das:

1. **Pflicht steht überwiegend nur auf dem Papier.** Die Matrix markiert je nach Typ und Stufe bis zu 14 Attribute als Freigabepflicht (`stage_mandatory`). Kein Gate und keine Oberfläche wertet diese Markierung aus. Ein ADR lässt sich ohne Entscheidung freigeben, ein Architekturelement ohne Beschreibung. Selbst die Priorität, die das Preset Standard für Anforderungen ausdrücklich fordert, überspringt das Gate, weil es sie am falschen Objekt sucht.
2. **Änderungen an den meisten Attributen hinterlassen keine Version.** `custom_fields`, Owner, Priorität und zentrale Spalten wie `Adr.decision` stehen nicht im Versionsstand. Betroffen sind gerade die Felder, die ein Audit sehen will.
3. **Standard ist überladen und wirft stille Annahmen ab.** Eine Anforderung zeigt in Standard 28 Attribute, darunter Sprint, Budget und technische Schlüssel. Ein neues Risiko fragt dagegen weder Wahrscheinlichkeit noch Auswirkung ab und landet ungefragt auf „niedrig/niedrig“.

Dazu kommen doppelte Träger für dieselbe Information und eine laufende Installation, deren Definitionen älter sind als ihr Code.

| Typ | Auswahl | Voreinstellung | Kernproblem |
|---|---|---|---|
| Requirement | gut | schwach | überladen; Typliste passt nicht zu 29148 |
| StakeholderNeed | gut | mittel | zwei Prioritäten, beide Pflicht |
| ArchitectureElement | mittel | mittel | ASIL und Performance-Zahl für alle Domänen Pflicht |
| TestCase | gut | mittel | Testart und Teststufe vermischt; doppelter Review-Status |
| Adr | gut | schwach | Entscheidung weder abgefragt noch erzwungen noch versioniert |
| Risk | gut | schwach | stille Defaults; drei Felder für den Verantwortlichen |
| Issue | gut | mittel | Ursache und Lösung nicht an den Abschluss gebunden |
| Goal | mittel | mittel | Zieldatum heißt „Zeitrahmen“, Schwellwert unklar |
| Icd | mittel | schwach | strukturierter Vertrag fehlt in der Definition |
| GlossaryTerm | gut | mittel | Synonyme doppelt; Priorität unnötig |
| ChangeRequest | gut | schwach | CCB-Entscheidung doppelt; keine typisierte Betroffenheit |
| Document | mittel | schwach | kein Owner; Prüfsummen für alle sichtbar |
| TestPlan | mittel | schwach | Teststufen und Umgebungen nicht pflegbar |

## 2. Grundlage und Belege

**Belegarten**

- **Code**: ausgelieferte Definition, erzeugt aus `introspect_core_attributes()` im laufenden Image. Seit `d0a4989` haben sich die Definitionen im Repo nicht geändert.
- **live**: über MCP oder in einer lesenden Datenbankabfrage am laufenden System gesehen.
- **Sekundärquelle**: Normaussage aus Fachartikel, Herstellerseite, Inhaltsverzeichnis oder Suchauszug.
- **Einschätzung**: eigene fachliche Bewertung.

**Kein Normtext lag im Volltext vor.** Keine Normaussage hier taugt deshalb als Konformitätsnachweis. Einzige Primärquelle ist die frei veröffentlichte MADR-Vorlage. Details stehen in Abschnitt 9.

**Datenzahlen** stammen aus dem Haupt-Mandanten der laufenden Installation. Sie enthalten viele Test- und Audit-Workspaces und zeigen Größenordnungen, kein Nutzerverhalten.

**Geprüft** wurden die 13 Typen mit Attributdefinition. Diagram, Interview, WorkItem, MainGoal und Group haben keine und fehlen deshalb.

## 3. Ausgeliefert gegen laufend

Alle 39 globalen Definitionen (13 Typen × 3 Presets) sind vorhanden, alle in Version 1 und unverändert. Alle 809 Workspace-Definitionen des Mandanten gleichen ihrer globalen Vorlage, keine ist angepasst. Der Attribut-Katalog ist leer.

**Die laufenden Definitionen sind trotzdem älter als der Code.** Der Bootstrap legt fehlende Definitionen an, aktualisiert bestehende aber nur mit ausdrücklichen Schaltern.

| Abweichung | Code | laufend | Folge |
|---|---|---|---|
| `Risk.severity` | Aufzählung low/medium/high, editierbar | Zahl, automatisch, „Schweregrad (RPN)“ | Anderer Typ. Laufend wird der Schweregrad bei Änderungen neu berechnet, mit der ausgelieferten Definition **nicht mehr**: Er veraltet dann still. Laut Codekommentar wies der alte Zwilling `"high"` ab (nicht live geprüft) |
| Längengrenzen aller Textspalten | vorhanden | fehlen | Definition nennt die Grenze nicht |
| Requirement `tier_key`, `released_tier_key`, `allocation_intent` | vorhanden | fehlen | nicht konfigurierbar |
| ChangeRequest `impact_override_reason` | vorhanden | fehlt | nicht konfigurierbar |
| Document: 6 Projektionsfelder | vorhanden | fehlen | hier eher ein Vorteil, siehe 6.12 |
| Requirement `level_source` | 6 Werte | 2 Werte | vier Werte ohne Beschriftung aus der Definition |
| Issue `severity` | Klassifikation | Allgemein | andere Position |

**Folgerung:** Eine geänderte Voreinstellung erreicht bestehende Installationen nicht von selbst. Jede Empfehlung unten braucht deshalb zusätzlich einen Sync-Schritt. Da kein Workspace angepasst ist, ginge hier dabei keine Anpassung verloren.

## 4. Befunde über alle Typen

### 4.1 Pflichtfelder

| Ebene | Bedeutung | Durchgesetzt? |
|---|---|---|
| `required` | muss beim Anlegen vorliegen | ja, beim Anlegen und am Freigabe-Gate |
| `mandatory_fields` im Preset | muss bei Freigabe vorliegen | nur Requirement |
| `stage_mandatory` | Freigabepflicht laut Matrix | **nein** (bewusst zurückgestellt bis zur Wertmigration, #940) |

- **Gut:** Die Trennung zwischen Anlegen und Freigeben ist richtig. Ein Entwurf darf lückenhaft sein.
- **Prioritätsprüfung greift nicht (Code).** Die Priorität liegt auf `Artifact`, das Gate sucht sie auf `Requirement`, findet nichts und überspringt sie. Die Oberfläche markiert sie als Pflicht.
- **Das Gate erkennt nur `approved` und `Approved`.** Goal und TestPlan enden in „Freigegeben“, Risk und Issue haben gar keinen solchen Zustand. Für sie greift die Pflichtprüfung nie. Document hat eigene Gates, ChangeRequest ist bewusst ausgenommen.
- **Extended prüft zusätzlich** Testschritte sowie Nachweislinks von Requirement und TestCase. Das ist gut gelöst, fehlt aber in Standard.
- **Unerfüllbare Pflicht in Extended (Code):** `parent_goal` beim obersten Ziel, `supersedes` beim ersten ADR, `resolution` und `root_cause` beim offenen Problem, `asil_level` außerhalb der Automobilwelt. Würde man die Matrix heute scharf schalten, blockierte sie regulären Betrieb.

### 4.2 Priorität

Eine gemeinsame Skala (low, medium, high, critical) für 12 Typen ist gut. Sie ist aber ab Standard bei allen zwölf Freigabepflicht, auch bei Glossarbegriff, ICD und ADR. Dort ordnet sie keine Arbeit und keine Abwägung (Einschätzung).

Die Daten zeigen das Risiko: 3.248 von 3.657 Anforderungen (89 %) haben keine Priorität. Wer das Gate nur repariert, blockiert deren nächste Freigabe. Ein Migrationsplan `priority_backfill` existiert.

### 4.3 Owner und beteiligte Personen

- `owner` und `reporter` sind einheitlich, aber nur in Extended Freigabepflicht. SEBoK nennt den Owner als Anforderungsattribut (Sekundärquelle). Er gehört in Standard zur Freigabe. Der Bestand gibt das noch nicht her: Nur 11 von 3.657 Anforderungen haben einen Owner.
- Document blendet beide aus und sperrt sie. Gerade ein freigegebenes Dokument braucht einen Verantwortlichen.
- Risk hat drei Träger: `owner`, `owner_user_id` („Verantwortlicher“) und den Altbestand `owner_name`. In der Baseline steht unter `owner` der alte Freitext und verdeckt den echten Owner.
- ChangeRequest führt `requestor_id` neben `reporter`.
- `owner`, `reporter` und `priority` sind nicht als exportierbar markiert.

### 4.4 Status und Workflow

- Fünf Statusvokabulare stehen nebeneinander: `draft`, `Draft`, `Identified`, `open`, `Entwurf`. Das deckt sich mit K-04 im System-Audit.
- Nur Requirement und WorkItem folgen der Strenge-Stufe. Ein StakeholderNeed durchläuft auch in Minimal ein Review.
- Drei Attribute führen einen zweiten Status neben dem Workflow: `TestCase.review_status`, `Requirement.verification_status` und `ChangeRequest.ccb_decision`. Nichts hält sie synchron.

### 4.5 Aufzählungen

| Thema | Ist | Soll |
|---|---|---|
| Verifikationsmethode | `Test, Review, …` (Requirement), `test, analysis, …` (Architektur) | ein Satz, klein geschrieben: `test, analysis, inspection, demonstration` |
| „Review“ als Methode | eigener Wert, zählt am Gate wie Test | in `inspection` überführen; die gängige Viererliste kennt ihn nicht (Sekundärquelle, u. a. NASA) |
| ASIL | `QM, A…D` und `qm, asil_a…` | ein Satz, nur bei gewähltem Sicherheitsprofil |
| Schweregrad | Risk 3 Stufen, Issue 4 Stufen | verschieden lassen, Bedeutung je Typ im Hilfetext |
| MoSCoW, Make-or-Buy | `Must`, `Make` | klein wie der Rest |
| Freitext statt Liste | Requirement `category`, Architektur `element_type` | Vorschlagsliste mit eigenem Wert |

In den Daten ist der Schaden sichtbar: neben 269-mal `Test` steht einmal `test`, neben `component` steht `komponente`.

### 4.6 Doppelte Träger

| Information | Träger | Soll |
|---|---|---|
| Synonyme | Spalte `synonyms` und erweitertes Textfeld gleichen Namens | Spalte |
| Abnahmekriterien | `acceptance_criteria` und `acceptance_criteria_items` | strukturierte Liste, Text daraus ableiten |
| ADR-Ablösung | Attribut `supersedes` und Link `decides` | eigener Link-Typ `supersedes` |
| CCB-Entscheidung | `ccb_decision`, `decided_at` und Workflow | Workflow; Datum aus dem Übergang |
| Review eines Testfalls | `review_status`, `reviewed`, Workflow | Workflow |
| Verifikation | `verification_status`, Workflow, Testergebnis | aus Testergebnis ableiten, nur anzeigen |
| Bedarfspriorität | `moscow_priority` und `priority` | eine davon, siehe E-1 |
| ICD-Inhalt | `data_elements` und strukturierte Parameter | Parameter |
| ADR-Problemstellung | `description` und `context` | `context` |
| ICD-Version | erweitertes Feld `version` und Systemversion | umbenennen in `interface_revision` oder entfernen |

### 4.7 Defaults, Hilfe, Sprache

- **Kein einziges Attribut veröffentlicht seinen Default.** Die Modelle haben welche. Das Formular kann also nicht zeigen, was beim Leerlassen passiert.
- **Hilfetexte sind selten:** Requirement 7 von 30 Attributen, Risk, TestCase, ChangeRequest, Document, GlossaryTerm und TestPlan null.
- **Englische Bezeichnungen fehlen.** Bei Kernfeldern steht der rohe Feldname, zum Beispiel `verification_method`. Im Code ist das als bewusste Übergangslösung kommentiert.
- **Optionen aus Modell-Choices tragen denselben Text in Deutsch und Englisch.** Die Oberfläche gleicht das für bekannte Listen aus, API- und MCP-Nutzer sehen es.
- **Die Sektion `planning` ist nicht übersetzt** und erscheint im deutschen Formular roh. In `artifactForm`-Sektionen von `de.json` fehlt der Schlüssel.
- **Deutsche Begriffe:** „Owner“ neben „Verantwortlicher“, „Concern“, „Viewpoint“, „MOSCOW-Priorität“, „Termin“ neben „Fälligkeitsdatum“.
- **Sektion „Allgemein“ ist ein Auffangbecken.** ADR-Kontext und -Entscheidung sowie beide Enden eines ICD liegen dort.

### 4.8 Versionshistorie je Feld

Ergänzt F-03 und F-04 des System-Audits. Beleg: `_ENTITY_FIELDS` in `backend/application/artifact_diff_service.py`, Baseline-Erfassung in `backend/baseline/state_capture.py` (Code).

| Typ | im Versionsstand | wichtigste Lücke |
|---|---|---|
| Requirement | Titel, Beschreibung, Kategorie | Abnahmekriterien, Begründung, Quelle, Typ, Verifikationsmethode |
| StakeholderNeed | Titel, Beschreibung, Kategorie | MoSCoW, Stakeholder, Begründung, Validierungskriterien |
| ArchitectureElement | Titel, Beschreibung, Elementtyp | Elternelement, ASIL, Make-or-Buy, Begründung |
| TestCase | Titel, Beschreibung, Schritte, Herkunft, geprüft, Szenarioart | Testtyp, Vorbedingungen, erwartetes Ergebnis |
| Adr | Titel, Beschreibung, Kontext, Konsequenzen | **Entscheidung**, Alternativen, Entscheider |
| Risk | Titel, Beschreibung, Kategorie, Wahrscheinlichkeit, Auswirkung | Schweregrad, Erkennbarkeit, Maßnahmen, Restrisiko, Owner |
| Issue | Titel, Beschreibung, Schweregrad, Kategorie | Lösung, Ursache, Fälligkeit, Zuweisung |
| Goal | Titel, Beschreibung | sämtliche Messgrößen |
| Icd | Kernspalten, Bedingungen, Parameter | Quell- und Zielelement, Protokoll |
| GlossaryTerm | alle Spalten | Quelle |
| ChangeRequest | Titel, Beschreibung, Auswirkungsanalyse | Änderungsgrund, Klasse, CCB-Entscheidung |
| Document | alle Inhaltsfelder und `custom_fields` | keine wesentliche |
| TestPlan | alle Spalten | Owner, Priorität |

**Regel dahinter:** Nur Document versioniert `custom_fields`. Bei allen anderen Typen fehlt jedes erweiterte Attribut, dazu Owner, Reporter und Priorität.

**Baselines erfassen deutlich mehr,** einschließlich `custom_fields`, Owner und Priorität. Offen bleiben dort `Adr.deciders`, der Risk-Owner (siehe 4.3) und wahrscheinlich die eigenen Spalten des ChangeRequest: Für ihn wurde kein Erfassungszweig gefunden.

### 4.9 Link-Typen als Teil der Konfiguration

- Es gibt 20 Link-Typen, unverändert. Beziehungen als Links statt als Textfelder zu führen, ist richtig.
- **Es fehlt `supersedes`.** ADRs nutzen `decides`, Dokumente `references` mit Freitext.
- **ChangeRequest hat keinen Typ „betrifft“,** nur `references` und `documented-in`.
- **Kein Zielbaum:** Goal kennt nur das Attribut `parent_goal`.
- **`mitigates` läuft vom Risiko zur Anforderung.** Fachlich mindert die Anforderung das Risiko. `satisfies` (Anforderung → Element) ist gegenüber SysML ebenfalls umgekehrt, laut Repo bewusst (#877, #2349).

## 5. Grundsätze für das Soll

1. **Anlegen fragt wenig, Freigeben prüft viel.** Höchstens fünf Felder im Anlage-Dialog.
2. **Jede angezeigte Pflicht wird geprüft, jede geprüfte Pflicht angezeigt.**
3. **Bedingte Pflicht statt Dauerpflicht:** Lösung erst beim Abschluss, ASIL nur im Sicherheitsprofil.
4. **Ein Träger je Information.** Abgeleitetes ist nicht editierbar.
5. **Technische Felder** stehen in keinem Preset im Formular, sondern in den Systemdetails.
6. **Jedes änderbare Inhaltsfeld wird versioniert.**

## 6. Artefakttypen im Einzelnen

**Lesehilfe.** Spalten Min/Std/Ext: `–` ausgeblendet, `s` sichtbar, `P` sichtbar und Freigabepflicht laut Matrix (heute nicht erzwungen). „Anlage“: Pflicht beim Anlegen. „Default“: Vorgabe des Datenmodells; keine davon steht in der Definition. „Version“: im Versionsstand enthalten. „Träger“: Spalte oder erweitertes Feld (`custom_fields`). `id` ist überall ausgeblendet und fehlt in den Tabellen. Der Status wird vom Workflow geführt und getrennt protokolliert.

### 6.1 Requirement

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `title` | Titel | Spalte | Text | ja |  | P | P | P | ja |
| `uid` | System-ID | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | P | P | ja |
| `description_editor` | Beschreibung | Widget | Widget |  |  | s | s | s | über Felder |
| `acceptance_criteria` | Abnahmekriterien | Spalte | Langtext |  |  | s | P | P | nein |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `category` | Kategorie | Spalte | Text |  |  | s | s | s | ja |
| `type` | Typ | Spalte | Auswahl: SyReq, UseCase, FeatureReq |  | SyReq | – | s | P | nein |
| `level` | Ebene | Spalte | Auswahl: 1, 2, 3, 4 (nur lesen) |  |  | – | s | s | nein |
| `complexity_fibonacci` | Komplexität (Fibonacci) | Spalte | Auswahl: 1, 2, 3, 5, 8, 13, 21 |  |  | – | s | s | nein |
| `difficulty` | Schwierigkeit | erweitert | Auswahl: low, medium, high |  |  | – | s | P | nein |
| `criticality` | Kritikalität | erweitert | Auswahl: low, medium, high, critical |  |  | – | s | P | nein |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `rationale` | Begründung | Spalte | Langtext |  |  | – | P | P | nein |
| `source` | Quelle | Spalte | Text |  |  | – | s | P | nein |
| `verification_method` | Verifikationsmethode | Spalte | Auswahl: Test, Review, Analysis, Inspection, Demonstration |  |  | – | P | P | nein |
| `verification_status` | Verifikationsstatus | erweitert | Auswahl: not_verified, in_progress, verified, failed |  |  | – | s | P | nein |
| `validation_method` | Validierungsmethode | erweitert | Auswahl: inspection, analysis, demonstration, test |  |  | – | – | P | nein |
| `due_date` | Termin | erweitert | Datum |  |  | – | s | s | nein |
| `effort_hours` | Aufwand (Stunden) | erweitert | Zahl |  |  | – | s | s | nein |
| `milestone_id` | Meilenstein | erweitert | Referenz |  |  | – | s | s | nein |
| `budget_eur` | Budget (EUR) | erweitert | Zahl |  |  | – | s | s | nein |
| `sprint` | Sprint | erweitert | Text |  |  | – | s | s | nein |
| `level_source` | Ebenen-Herkunft | Spalte | Auswahl: derived, manual, derived_allocation, derived_hierarchy, derived_type, unresolved (nur lesen) |  | derived | s | s | s | nein |
| `allocation_intent` | Zuordnungsabsicht | Spalte | Auswahl: allocated, not_allocatable, unassigned (nur lesen) |  | unassigned | s | s | s | nein |
| `tier_key` | Stufen-Schlüssel | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `released_tier_key` | Stufen-Schlüssel bei Freigabe | Spalte | Text (nur lesen) |  |  | s | s | s | nein |

- **Gut:** Begründung, Quelle, Abnahmekriterien und Verifikationsmethode sind da und decken sich mit den Attributen, die 29148 und SEBoK nennen (Sekundärquelle). Die Ebene wird abgeleitet statt eingetippt. Die Interview-Erhebung fragt die richtigen Felder ab.
- **Schlecht:** 28 sichtbare Attribute in Standard. Der Typ kennt nur SyReq, UseCase und FeatureReq; 98 % der Anforderungen im System stehen auf dem Default. 29148 nennt als Beispiele Funktion/Leistung, Schnittstelle, Prozess, Qualität, Gebrauchstauglichkeit und menschliche Faktoren (Sekundärquelle). `category` ist daneben ungeführter Freitext.
- **Fehlt:** fachliche Typisierung, ein Risikobezug (als Link lösbar), Kennzeichen für Schlüsselanforderungen (INCOSE „Key Driving“, Sekundärquelle; optional).
- **Überflüssig:** `sprint`, `budget_eur`, `effort_hours`, `due_date`, `milestone_id` gehören zu Arbeitspaketen und Meilensteinen. `complexity_fibonacci` und `difficulty` messen dasselbe. `validation_method` gehört zum Bedarf. `description_editor` verdoppelt die Beschreibung im konfigurierbaren Anlageformular.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Beschreibung, Typ, Priorität, Quelle |
| Freigabe Minimal | Titel |
| Freigabe Standard | Titel, Beschreibung, Abnahmekriterien, Priorität, Owner, Typ |
| Freigabe Extended | zusätzlich Begründung, Quelle, Verifikationsmethode, Kritikalität, Nachweislink |
| Optional ab Standard | Kategorie, Verifikationsmethode, Begründung, Schwierigkeit, Reporter |
| Aus dem Standard nehmen | alle fünf Planungsfelder, `complexity_fibonacci`, `validation_method` |
| Nur Systemdetails | `level_source`, `allocation_intent`, `tier_key`, `released_tier_key`, `uid` |
| Werte | Typ: `functional, performance, interface, quality, constraint, compliance`; bisherige Werte in ein Feld „Form“ oder in die Ebene überführen (E-3) |

### 6.2 StakeholderNeed

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `title` | Titel | Spalte | Text | ja |  | P | P | P | ja |
| `uid` | System-ID | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | P | P | ja |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `category` | Kategorie | Spalte | Text |  |  | s | s | s | ja |
| `moscow_priority` | MOSCOW-Priorität | Spalte | Auswahl: Must, Should, Could, Won't |  |  | – | P | P | nein |
| `concern` | Concern | erweitert | Text |  |  | – | – | P | nein |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `stakeholder` | Stakeholder | Spalte | Mehrfachauswahl: customer, end_user, operations, maintenance, regulator, supplier |  |  | – | P | P | nein |
| `rationale` | Begründung | erweitert | Langtext |  |  | – | s | P | nein |
| `validation_criteria` | Validierungskriterien | erweitert | Langtext |  |  | – | s | P | nein |

- **Gut:** Stakeholder als Mehrfachauswahl, Begründung und Validierungskriterien. Das trennt Bedarf sauber von Anforderung.
- **Schlecht:** Ab Standard sind MoSCoW **und** Priorität Freigabepflicht. „Must“ und „low“ können sich widersprechen. In den Daten ist MoSCoW 311-mal gesetzt, die Priorität 54-mal.
- **Fehlt:** Quelle als Feld (Interview, Vertrag, Norm); Anwendungskontext oder Szenario (optional).
- **Überflüssig:** `concern` als kommagetrennter Text in Extended; der Begriff stammt aus der Architekturbeschreibung (42010).

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Beschreibung, Stakeholder, MoSCoW |
| Freigabe Minimal | Titel |
| Freigabe Standard | Titel, Beschreibung, Stakeholder, MoSCoW, Owner |
| Freigabe Extended | zusätzlich Begründung, Quelle, Validierungskriterien |
| Entfernen | `priority` ausblenden, `concern` optional |

### 6.3 ArchitectureElement

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `title` | Titel | Spalte | Text | ja |  | P | P | P | ja |
| `uid` | System-ID | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | P | P | ja |
| `description_editor` | Beschreibung | Widget | Widget |  |  | s | s | s | über Felder |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `element_type` | Elementtyp | Spalte | Text |  | component | s | s | P | ja |
| `viewpoint` | Viewpoint | erweitert | Auswahl: logical, functional, physical, operational, deployment |  |  | – | – | P | nein |
| `technology` | Technologie | erweitert | Text |  |  | – | s | P | nein |
| `performance_budget` | Performance-Budget | erweitert | Zahl |  |  | – | – | P | nein |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `rationale` | Begründung | erweitert | Langtext |  |  | – | s | P | nein |
| `verification_method` | Verifikationsmethode | erweitert | Auswahl: inspection, analysis, demonstration, test |  |  | – | s | P | nein |
| `parent_id` | Übergeordnetes Element | Spalte | Referenz |  |  | s | P | P | nein |
| `asil_level` | ASIL-Ebene | Spalte | Auswahl: QM, A, B, C, D |  |  | – | s | P | nein |
| `make_or_buy` | Make-or-Buy | Spalte | Auswahl: Make, Buy, Reuse |  |  | – | s | P | nein |

- **Gut:** Begründung ist vorhanden; 42010 verlangt dokumentierte Entscheidungen mit Begründung (Sekundärquelle). Make-or-Buy und Technologie sind sinnvoll optional.
- **Schlecht:** `asil_level`, `make_or_buy` und `performance_budget` sind in Extended für jedes Element Pflicht. Das Performance-Budget ist eine Zahl ohne Einheit und Messgröße. `element_type` ist Freitext mit Default `component`: 919 von 1.064 Elementen tragen ihn. Das Elternelement ist Freigabepflicht, obwohl die Wurzel keines hat.
- **Fehlt:** Zweck/Verantwortung des Elements; Sicherheitsklasse unabhängig von der Domäne. IEC 62304 nutzt etwa die Klassen A, B und C (Sekundärquelle).
- **Überflüssig:** `priority`, `performance_budget`. `viewpoint` beschreibt eine Sicht, kein Element, und gehört eher ans Diagramm.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Elementtyp, Elternelement, Beschreibung |
| Freigabe Minimal | Titel |
| Freigabe Standard | Titel, Beschreibung, Elementtyp, Owner; Elternelement außer bei der Wurzel |
| Freigabe Extended | zusätzlich Begründung; Sicherheitsklasse nur im Sicherheitsprofil |
| Optional | Technologie, Make-or-Buy, Verifikationsmethode |
| Entfernen | `priority`, `performance_budget` (als Anforderung vom Typ `performance` führen), `viewpoint` |
| Werte | Elementtyp als Vorschlagsliste: `system, subsystem, component, module, interface, layer, function, software, hardware` |

### 6.4 TestCase

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `title` | Titel | Spalte | Text | ja |  | P | P | P | ja |
| `uid` | System-ID | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | s | P | ja |
| `steps` | Testschritte | Widget | Widget |  |  | s | P | P | ja |
| `objective` | Ziel | erweitert | Langtext |  |  | – | s | P | nein |
| `preconditions` | Vorbedingungen | erweitert | Langtext |  |  | – | P | P | nein |
| `postconditions` | Nachbedingungen | erweitert | Langtext |  |  | – | s | P | nein |
| `expected_result` | Erwartetes Ergebnis | erweitert | Langtext |  |  | – | P | P | nein |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `test_type` | Testtyp | Spalte | Auswahl: system, integration, unit, inspection, analysis, demonstration |  |  | s | P | P | nein |
| `test_level` | Testebene | erweitert | Auswahl: unit, integration, system, acceptance |  |  | – | s | P | nein |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `review_status` | Review-Status | erweitert | Auswahl: draft, in_review, approved, rejected |  |  | – | s | P | nein |
| `test_data` | Testdaten | erweitert | Langtext |  |  | – | s | P | nein |
| `test_environment` | Testumgebung | erweitert | Langtext |  |  | – | – | P | nein |
| `origin` | Herkunft | Spalte | Auswahl: manual, ai_generated, unknown (nur lesen) |  | manual | s | s | s | ja |
| `reviewed` | Geprüft | Spalte | Ja/Nein (nur lesen) |  | False | s | s | s | ja |

- **Gut:** Ziel, Vorbedingungen, Schritte, Testdaten, erwartetes Ergebnis, Nachbedingungen und Umgebung entsprechen den Feldern, die eine Sekundärquelle für 29119-3 nennt. Die Herkunft „KI-erzeugt“ ist sichtbar.
- **Schlecht:** `test_type` mischt Teststufe (unit, integration, system) und Methode (inspection, analysis, demonstration). `test_level` wiederholt die Stufen und kennt zusätzlich `acceptance`. Erwartete Ergebnisse stehen in jedem Schritt und noch einmal im Gesamtfeld, das ab Standard Pflicht ist.
- **Fehlt:** Szenarioart (`scenario_kind`: nominal, …) existiert im Modell und in der Historie, aber nicht in der Definition. Automatisierungsgrad wäre nützlich (Einschätzung).
- **Überflüssig:** `review_status`.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Methode, Teststufe, Ziel, Schritte |
| Freigabe Minimal | Titel |
| Freigabe Standard | Titel, Methode, Vorbedingungen, Schritte **mit** erwartetem Ergebnis je Schritt, Nachweislink |
| Freigabe Extended | zusätzlich Ziel, Teststufe, Testdaten, Umgebung, Nachbedingungen, Owner |
| Optional | Gesamtergebnis, Priorität, Szenarioart |
| Entfernen | `review_status`; `reviewed` nur anzeigen |
| Werte | Methode wie 4.5; Stufe `unit, integration, system, acceptance` |

### 6.5 Adr

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `title` | Titel | Spalte | Text | ja |  | P | P | P | ja |
| `uid` | System-ID | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | s | s | ja |
| `decision_record` | Entscheidung | Widget | Widget |  |  | s | s | s | über Felder |
| `alternatives` | Alternativen | erweitert | Langtext |  |  | – | P | P | nein |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `decision_drivers` | Entscheidungstreiber | erweitert | Text |  |  | – | s | P | nein |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `deciders` | Entscheider | Spalte | Person (mehrere) |  |  | – | s | P | nein |
| `decided_at` | Entschieden am | erweitert | Datum |  |  | – | s | P | nein |
| `supersedes` | Ersetzt | erweitert | Referenz |  |  | – | s | P | nein |
| `context` | Kontext | Spalte | Langtext |  |  | P | P | P | ja |
| `decision` | Entscheidung | Spalte | Langtext |  |  | P | P | P | nein |
| `consequences` | Konsequenzen | Spalte | Langtext |  |  | s | P | P | ja |

- **Gut:** Alternativen, Treiber, Entscheider und Konsequenzen decken MADR weitgehend ab (Primärquelle). Alternativen als Pflicht ab Standard passt: MADR führt „Considered Options“ als festen Abschnitt.
- **Schlecht:** Der Anlage-Dialog fragt nur Titel und Beschreibung. Das Widget „Entscheidung“ bündelt Beschreibung, Kontext und Konsequenzen, **aber nicht die Entscheidung**. Ohne Entscheidung ist Freigabe möglich, und ihre Änderung fehlt im Versionsstand.
- **Fehlt:** `consulted`, `informed` und Bestätigung der Umsetzung (MADR „Confirmation“, dort optional).
- **Überflüssig:** `priority`; `description` neben Kontext; `supersedes` als Attribut.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Kontext, Entscheidung |
| Freigabe Minimal | Titel, Kontext, Entscheidung |
| Freigabe Standard | zusätzlich Alternativen, Konsequenzen, Entscheider |
| Freigabe Extended | zusätzlich Treiber, Bestätigung, Owner; Datum setzt der Übergang |
| Optional | konsultiert, informiert |
| Entfernen | `priority`, `supersedes` (→ Link), `description` (in Kontext überführen) |

### 6.6 Risk

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `title` | Titel | Spalte | Text | ja |  | P | P | P | ja |
| `uid` | System-ID | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | P | P | ja |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `category` | Kategorie | Spalte | Auswahl: technical, operational, organizational, business |  | technical | s | s | s | ja |
| `probability` | Wahrscheinlichkeit | Spalte | Auswahl: low, medium, high |  | low | s | P | P | ja |
| `impact` | Auswirkung | Spalte | Auswahl: low, medium, high |  | low | s | P | P | ja |
| `severity` | Schweregrad | Spalte | Auswahl: low, medium, high |  | low | – | s | P | nein |
| `detection` | Erkennbarkeit | Spalte | Zahl |  | 5 | – | s | s | nein |
| `risk_matrix` | Risikomatrix | Widget | Widget |  |  | – | s | P | über Felder |
| `risk_type` | Risikoart | erweitert | Auswahl: threat, opportunity |  |  | – | s | P | nein |
| `residual_risk` | Restrisiko | erweitert | Auswahl: low, medium, high |  |  | – | s | P | nein |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `response_strategy` | Behandlungsstrategie | erweitert | Auswahl: avoid, reduce, transfer, accept |  |  | – | s | P | nein |
| `review_cycle` | Review-Zyklus | erweitert | Datum |  |  | – | s | P | nein |
| `owner_user_id` | Verantwortlicher | Spalte | Benutzer |  |  | s | s | s | nein |
| `mitigation_strategy` | Maßnahmenstrategie | Spalte | Langtext |  |  | s | P | P | nein |

- **Gut:** Behandlungsstrategie, Restrisiko, Maßnahmen und Wiedervorlage bilden einen vollständigen Zyklus nach ISO 31000 ab (Sekundärquelle, Einschätzung).
- **Schlecht, stille Defaults:** Der Dialog fragt Titel, Beschreibung und Kategorie. Wahrscheinlichkeit und Auswirkung werden zu `low`, Erkennbarkeit zu 5. Ein unbewertetes Risiko sieht damit aus wie ein geprüft geringes.
- **Schlecht, Matrix:** Schweregrad = Wahrscheinlichkeit × Auswirkung mit Grenzen 4 und 9. Nur hoch/hoch ergibt „hoch“. Niedrig/hoch ergibt „niedrig“. Seltene Katastrophen verschwinden so (Einschätzung).
- **Schlecht, Neuberechnung (Code):** Der Schweregrad wird beim Anlegen berechnet. Spätere Änderungen an Wahrscheinlichkeit oder Auswirkung aktualisieren ihn mit der ausgelieferten Definition nicht.
- **Schlecht, RPN:** Das Widget multipliziert eine 1–3-Skala mit einer 1–10-Skala. Das FMEA-Handbuch von AIAG und VDA (2019) ersetzt die RPN durch eine Aktionspriorität (Sekundärquelle).
- **Schlecht, Chancen:** `risk_type` erlaubt `opportunity`, die Strategien kennen aber nur Abwehr. ISO 31000 nennt auch das Eingehen eines Risikos, um eine Chance zu nutzen (Sekundärquelle).
- **Fehlt:** Status „unbewertet“, Ursache/Auslöser, Restwahrscheinlichkeit und Restauswirkung (optional).
- **Überflüssig:** `owner_user_id`; `priority` neben Schweregrad; `detection` außerhalb einer FMEA.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Beschreibung, Kategorie, Wahrscheinlichkeit, Auswirkung (leer = „nicht bewertet“) |
| Freigabe/Übergang Standard | vor `Monitored`: Wahrscheinlichkeit, Auswirkung, Owner. Vor `Mitigated`: Maßnahmen. Vor `Accepted`: Begründung |
| Freigabe Extended | zusätzlich Strategie, Restrisiko, nächster Prüftermin |
| Abgeleitet | Schweregrad, nur lesen; hohe Auswirkung nie unter „mittel“ |
| Umbenennen | `review_cycle` → „Nächste Überprüfung“ |
| Werte | Strategie zusätzlich `exploit, enhance, share` für Chancen; Erkennbarkeit mit Grenzen 1–10 und nur im FMEA-Profil |

### 6.7 Issue

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `title` | Titel | Spalte | Text | ja |  | P | P | P | ja |
| `uid` | System-ID | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | P | P | ja |
| `resolution` | Lösung | erweitert | Langtext |  |  | – | s | P | nein |
| `root_cause` | Ursache | erweitert | Langtext |  |  | – | s | P | nein |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `severity` | Schweregrad | Spalte | Auswahl: critical, high, medium, low |  | medium | s | P | P | ja |
| `category` | Kategorie | Spalte | Auswahl: defect, improvement, documentation, question |  | defect | s | s | s | ja |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `assignee` | Zugewiesen an | Spalte | Person (mehrere) |  |  | – | s | P | nein |
| `due_date` | Fälligkeitsdatum | Spalte | Datum |  |  | – | s | P | nein |
| `tag_list` | Tags | Widget | Widget |  |  | – | s | s | über Felder |

- **Gut:** Schweregrad und Priorität sind getrennt. 29119-3 führt beide im Fehlerbericht ebenfalls getrennt (Sekundärquelle: Inhaltsverzeichnis).
- **Schlecht:** Lösung und Ursache sind in Extended pauschal Pflicht, nicht an „gelöst“ gebunden. Da Issue keinen Zustand `approved` hat, greift ohnehin nichts.
- **Fehlt:** für Fehler: Reproduktion, erwartetes und tatsächliches Verhalten, betroffene Version, Umgebung.
- **Überflüssig:** nichts Wesentliches.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Kategorie, Beschreibung, Schweregrad |
| Übergang „gelöst“ Standard | Lösung, Zuweisung |
| Übergang „gelöst“ Extended | zusätzlich Ursache bei Kategorie `defect` |
| Neu, optional bei `defect` | Reproduktion, betroffene Version, Umgebung |
| Freigabepflicht entfällt | Priorität und Fälligkeit bleiben optional |

### 6.8 Goal

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `title` | Titel | Spalte | Text | ja |  | P | P | P | ja |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | P | P | ja |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `measure_name` | Messgröße | erweitert | Text |  |  | – | s | P | nein |
| `target_value` | Zielwert | erweitert | Zahl |  |  | – | s | P | nein |
| `unit` | Einheit | erweitert | Text |  |  | – | s | P | nein |
| `threshold` | Schwellwert | erweitert | Zahl |  |  | – | s | P | nein |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `timeframe` | Zeitrahmen | erweitert | Datum |  |  | – | s | P | nein |
| `parent_goal` | Übergeordnetes Ziel | erweitert | Referenz |  |  | – | s | P | nein |

- **Gut:** Messgröße, Zielwert, Einheit und Termin machen Ziele messbar. Dass MOE, MOP und TPM nicht modelliert sind, ist entschieden (ADR-008).
- **Schlecht:** `timeframe` ist ein Datum, heißt aber „Zeitrahmen“. `threshold` erklärt nicht, ob es Mindestwert oder Warnschwelle ist. Die Freigabe („Freigegeben“) prüft keine Felder. Das Elternziel ist in Extended Pflicht.
- **Fehlt:** Ausgangswert, sprechende ID (`uid`), Begründung.
- **Überflüssig:** `parent_goal` als Attribut, sobald es einen Link gibt.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Beschreibung, Messgröße, Zielwert, Einheit |
| Freigabe Standard | Titel, Beschreibung, Owner |
| Freigabe Extended | zusätzlich Messgröße, Zielwert, Einheit, Zieldatum |
| Umbenennen | „Zeitrahmen“ → „Zieldatum“, „Schwellwert“ → „Mindestwert“ |
| Entfernen | `parent_goal` (→ Link) |

### 6.9 Icd

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `name` | Name | Spalte | Text | ja |  | P | P | P | ja |
| `data_elements` | Datenelemente | erweitert | Langtext |  |  | – | P | P | nein |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `protocol` | Protokoll | erweitert | Text |  |  | – | s | P | nein |
| `version` | Version | erweitert | Text |  |  | – | s | P | nein |
| `timing` | Timing | erweitert | Text |  |  | – | – | P | nein |
| `safety_classification` | Sicherheitsklassifikation | erweitert | Auswahl: qm, asil_a, asil_b, asil_c, asil_d |  |  | – | – | P | nein |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `source_element_id` | Quellelement-ID | Spalte | Referenz | ja |  | P | P | P | nein |
| `target_element_id` | Zielelement-ID | Spalte | Referenz | ja |  | P | P | P | nein |
| `direction` | Richtung | Spalte | Auswahl: unidirectional, bidirectional |  | unidirectional | P | P | P | ja |
| `interface_type` | Schnittstellentyp | Spalte | Auswahl: provides, requires, event-in, event-out, data, control, mechanical, electrical |  |  | P | P | P | ja |
| `semantic_description` | Semantische Beschreibung | Spalte | Langtext |  |  | s | P | P | ja |

- **Gut:** Beide Enden sind schon beim Anlegen Pflicht. Datenelemente, Protokoll und Timing gehören zu einem Schnittstellenvertrag.
- **Schlecht:** Vor- und Nachbedingungen, Invarianten und Parameter fehlen in der Definition und sind nicht konfigurierbar. `interface_type` mischt Rolle (`provides`, `requires`), Muster (`event-in`) und Domäne (`mechanical`). `safety_classification` kennt nur ASIL.
- **Fehlt:** verantwortliche Partei je Seite, Fehlerverhalten, `uid`, Link-Typ zum Prüfen eines ICD.
- **Überflüssig:** `priority`; Feld `version`.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Name*, Quelle*, Ziel*, Richtung, Domäne |
| Freigabe Standard | zusätzlich Semantik, Parameter, Owner |
| Freigabe Extended | zusätzlich Protokoll, Fehlerverhalten, Bedingungen; Timing und Sicherheitsklasse nur falls zutreffend |
| Werte | `interface_type` aufteilen: Domäne `data, control, electrical, mechanical, human`; Muster `call, event, stream, signal` |
| Sektion | Quelle, Ziel, Richtung aus „Allgemein“ nach „Identifikation“ |

### 6.10 GlossaryTerm

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `term` | Begriff | Spalte | Text | ja |  | P | P | P | ja |
| `synonyms` | Synonyme | erweitert | Text |  |  | – | s | s | nein |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `source` | Quelle | erweitert | Text |  |  | – | s | P | nein |
| `definition` | Definition | Spalte | Langtext | ja |  | P | P | P | ja |
| `abbreviation` | Abkürzung | Spalte | Text |  |  | s | s | s | ja |

- **Gut:** schlank, mit den beiden richtigen Pflichtfeldern beim Anlegen.
- **Schlecht:** Priorität ist ab Standard Freigabepflicht. Synonyme gibt es zweimal: Spalte (von Oberfläche und REST genutzt) und Textfeld. Acht Einträge liegen im Textfeld. Die Spalte `synonyms` fehlt in der Definition.
- **Fehlt:** abgelehnte Benennungen, Geltungsbereich (Einschätzung, übliche Terminologiearbeit).
- **Überflüssig:** `priority`.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Begriff*, Definition*, Abkürzung |
| Freigabe Standard | Begriff, Definition |
| Freigabe Extended | zusätzlich Quelle, Owner |
| Optional | Synonyme (Spalte), Geltungsbereich |
| Entfernen | `priority`, erweitertes `synonyms` |

### 6.11 ChangeRequest

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `title` | Titel | Spalte | Text | ja |  | P | P | P | ja |
| `description` | Beschreibung | Spalte | Langtext |  |  | P | P | P | ja |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `change_class` | Änderungsklasse | erweitert | Auswahl: major, minor |  |  | – | P | P | nein |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `verification_of_change` | Verifikation der Änderung | erweitert | Langtext |  |  | – | – | P | nein |
| `target_baseline` | Ziel-Baseline | erweitert | Referenz |  |  | – | s | P | nein |
| `ccb_decision` | CCB-Entscheidung | erweitert | Auswahl: approved, rejected, deferred |  |  | – | P | P | nein |
| `decided_at` | Entschieden am | erweitert | Datum |  |  | – | s | P | nein |
| `impact_assessment` | Auswirkungsanalyse | Spalte | Langtext |  |  | s | P | P | ja |
| `change_reason` | Änderungsgrund | Spalte | Langtext |  |  | s | P | P | nein |
| `requestor_id` | Anforderer | Spalte | Referenz (nur lesen) |  |  | s | s | s | nein |
| `assigned_reviewer_id` | Zugewiesener Reviewer | Spalte | Referenz |  |  | s | s | s | nein |
| `impact_override_reason` | Begründung der manuellen Auswirkungsanalyse | Spalte | Langtext |  |  | s | s | s | nein |

- **Gut:** Grund, Auswirkungsanalyse, Entscheidung und Verifikation der Änderung. Dieselbe Folge zeigt das Inhaltsverzeichnis von ISO 10007 mit Antrag, Bewertung, Entscheidung, Umsetzung und Verifikation (Sekundärquelle).
- **Schlecht:** `ccb_decision` und `decided_at` stehen neben dem Workflow und können ihm widersprechen. Die Pflicht zur CCB-Entscheidung ist erst nach dem CCB erfüllbar. `major/minor` ist nirgends erklärt. `impact_override_reason` ist immer sichtbar, obwohl es nur beim Übersteuern gilt.
- **Fehlt:** typisierter Link „betrifft“; Aufwand/Kosten der Änderung (optional).
- **Überflüssig:** `requestor_id` neben `reporter`.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Beschreibung, Änderungsgrund, betroffene Artefakte |
| Einreichen Standard | Beschreibung, Grund, Auswirkungsanalyse, mindestens ein betroffenes Artefakt |
| Einreichen Extended | zusätzlich Klasse, Reviewer, Ziel-Baseline |
| Abschluss Extended | Verifikation der Änderung |
| Bedingt | `impact_override_reason` nur bei manueller Übersteuerung |
| Entfernen | `ccb_decision`, `decided_at`, `requestor_id` |

### 6.12 Document

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `uid` | System-ID | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `title` | Titel | Spalte | Text | ja |  | s | s | s | ja |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | s | s | ja |
| `body` | Inhalt | Spalte | Langtext |  |  | s | s | s | ja |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical (nur lesen) |  |  | – | – | – | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `kind` | Dokumentart | Spalte | Auswahl: Spec, Plan, AuditReport, Review, Conclusion, Concept, Guide | ja |  | s | s | s | ja |
| `owner` | Owner | Spalte | Person (nur lesen) |  |  | – | – | – | nein |
| `reporter` | Reporter | Spalte | Person (nur lesen) |  |  | – | – | – | nein |
| `doc_date` | Dokumentdatum | Spalte | Datum |  |  | s | s | s | ja |
| `owner_mode` | Quell-Eigentum | Spalte | Auswahl: loom, repo_external (nur lesen) |  | loom | s | s | s | nein |
| `source_path` | Quelldatei | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `source_sha256` | Quell-Prüfsumme | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `projection_mode` | Projektionsmodus | Spalte | Auswahl: none, generated (nur lesen) |  | none | s | s | s | nein |
| `projected_sha256` | Projektions-Prüfsumme | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `projected_version` | Projektions-Version | Spalte | Zahl (nur lesen) |  |  | s | s | s | nein |

- **Gut:** Dokumentart ist beim Anlegen Pflicht. Titel und Inhalt prüft ein eigenes Gate. Einziger Typ mit vollständiger Versionierung der eigenen Felder.
- **Schlecht:** Sechs Herkunfts- und Projektionsfelder (Prüfsummen, Pfad) sind in allen Presets sichtbar, auch in Minimal. Owner und Reporter sind ausgeblendet und gesperrt. Es gibt keinen Unterschied zwischen den Stufen.
- **Fehlt:** Owner, Freigebender, Geltungsbereich oder Zielgruppe, nächste Überprüfung.
- **Überflüssig:** die Technikfelder im Formular.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Art*, Beschreibung |
| Freigabe Standard | Titel, Inhalt, Owner |
| Freigabe Extended | zusätzlich Freigebender (aus dem Übergang), nächste Überprüfung |
| Nur Systemdetails | `owner_mode`, `source_*`, `projection_*`, `projected_*` |

### 6.13 TestPlan

| Attribut | Bezeichnung | Träger | Typ und Werte | Anlage | Default | Min | Std | Ext | Version |
|---|---|---|---|---|---|---|---|---|---|
| `uid` | System-ID | Spalte | Text (nur lesen) |  |  | s | s | s | nein |
| `title` | Titel | Spalte | Text | ja |  | s | s | s | ja |
| `description` | Beschreibung | Spalte | Langtext |  |  | s | s | s | ja |
| `priority` | Priorität | Spalte | Auswahl: low, medium, high, critical |  |  | – | P | P | nein |
| `status` | Status | Spalte | Workflow |  |  | s | s | s | Workflow |
| `owner` | Owner | Spalte | Person |  |  | – | s | P | nein |
| `reporter` | Reporter | Spalte | Person |  |  | – | s | s | nein |
| `entry_criteria` | Eingangskriterien | Spalte | Langtext |  |  | s | s | s | ja |
| `exit_criteria` | Ausgangskriterien | Spalte | Langtext |  |  | s | s | s | ja |
| `risk_class` | Risikoklasse | Spalte | Auswahl: low, medium, high |  | medium | s | s | s | ja |

- **Gut:** Eingangs- und Ausgangskriterien sowie Risikoklasse sind von Anfang an sichtbar.
- **Schlecht:** Teststufen und Umgebungen existieren im Modell, fehlen aber in der Definition; eine Eingabe in der Oberfläche wurde nicht gefunden. Kriterien sind in keiner Stufe Pflicht, die Priorität dagegen schon.
- **Fehlt:** Umfang, Testobjekte und Annahmen. Das Inhaltsverzeichnis von 29119-3 nennt Kontext mit Teststufen, Testobjekten, Umfang und Testbasis sowie Annahmen und Terminplan (Sekundärquelle). Außerdem ein eigener Link zu den enthaltenen Testfällen.
- **Überflüssig:** `priority`.

| Soll | Attribute |
|---|---|
| Anlage-Dialog | Titel*, Beschreibung, Teststufen |
| Freigabe Standard | Titel, Umfang, Teststufen, Ausgangskriterien, Owner |
| Freigabe Extended | zusätzlich Eingangskriterien, Umgebungen, Risikoklasse, Testobjekte |
| Entfernen | `priority` |

## 7. Priorisierte Änderungen

**Aufwand:** S = eine Stelle mit Test, M = mehrere Module, L = Modell, Oberfläche und Datenmigration. **Migrationsrisiko** meint bestehende Daten und Abläufe.

| Nr. | Änderung | Aufwand | Migrationsrisiko |
|---|---|---|---|
| **P1: Fehler und Datenverlust** | | | |
| A-01 | Versionsstand aus derselben Feldquelle wie Baselines, einschließlich `custom_fields`, Owner, Priorität, `Adr.decision` (F-03) | M | niedrig; alte Stände bleiben lückenhaft und müssen so angezeigt werden |
| A-02 | Baseline-Lücken schließen: `Adr.deciders`, Risk-Owner, Spalten des ChangeRequest | S | niedrig; Vergleich mit alten Baselines darf kein „gelöscht“ melden |
| A-03 | Prioritätsprüfung am Gate reparieren, zusammen mit `priority_backfill` | S | **hoch ohne Backfill:** 89 % der Anforderungen ohne Priorität |
| A-04 | Definitionen beim Upgrade abgleichen, Abweichung melden; `Risk.severity` umstellen | M | mittel; mit dem Abgleich endet die automatische Neuberechnung des Schweregrads, daher zusammen mit A-05 ausliefern |
| A-05 | Risk: Wahrscheinlichkeit und Auswirkung abfragen, „nicht bewertet“ zulassen, Schweregrad ableiten | M | mittel; alte `low/low` sind nicht von echten Bewertungen zu unterscheiden |
| A-06 | ADR: Kontext und Entscheidung im Dialog und im Widget | S | keines |
| **P2: Verlässliche Pflicht und klares Modell** | | | |
| A-07 | `stage_mandatory` auswerten: erst Hinweis, dann Sperre in Extended, dann Standard. Vorher Matrix nach Abschnitt 6 bereinigen | M | **hoch bei sofortiger Sperre;** gestuft mittel |
| A-08 | Gate an Zustandskategorie statt Namen binden; Pflicht je Übergang (Issue, Risk, ChangeRequest) | L | mittel; neue Sperren in bisher freien Abläufen |
| A-09 | Doppelte Träger auflösen (4.6) | L | mittel; Werte zusammenführen, Konflikte auflisten |
| A-10 | Requirement Standard entschlacken; Technik- und Prüfsummenfelder in Systemdetails | S | niedrig; nur ausblenden, Werte behalten (Planungsfelder sind je rund 12-mal belegt) |
| A-11 | Priorität aus Glossary, Icd, Adr, ArchitectureElement und TestPlan nehmen | S | niedrig; ausblenden statt löschen |
| A-12 | Owner ab Standard zur Freigabe; Owner für Document freischalten | M | **hoch bei sofortiger Sperre:** nur 11 von 3.657 Anforderungen haben einen Owner; zuerst Vorbelegung mit dem Ersteller |
| A-13 | Kontextabhängige Pflicht streichen: ASIL, Make-or-Buy, Elternziel, Vorgänger-ADR | S | keines, da heute nicht erzwungen |
| **P3: Vereinheitlichung** | | | |
| A-14 | Aufzählungen vereinheitlichen (4.5), `test_type` trennen | M | mittel; `map_value` und `split` vorhanden, API-Clients betroffen |
| A-15 | Requirement-Typen fachlich neu schneiden | L | mittel bis hoch; 3.566 Einträge auf Default brauchen Neuzuordnung |
| A-16 | Link-Typen `supersedes`, `affects`, Zielhierarchie | M | niedrig; `decides`-Links zwischen ADRs umwandeln |
| A-17 | Defaults, Grenzen, Hilfetexte und englische Labels veröffentlichen; Sektion `planning` übersetzen | M | keines |
| A-18 | ICD- und TestPlan-Strukturfelder in Definition und Formular | L | niedrig |
| A-19 | Domänenprofil „Sicherheit“ (ASIL, 62304-Klasse) und „FMEA“ zuschaltbar | L | niedrig |

**Reihenfolge:** A-01 zuerst, denn jede Bearbeitung bis dahin verliert Historie. A-13 vor A-07. A-03 nie ohne Backfill.

**Werkzeug:** Die Attribut-Migration kennt Umbenennen, Teilen, Zusammenführen, Wertabbildung und Auffüllen und läuft standardmäßig als Probelauf. `--reset` ist kein Migrationsweg, denn es verwirft Anpassungen.

## 8. Offene Entscheidungen

| Nr. | Frage | Empfehlung |
|---|---|---|
| E-1 | StakeholderNeed: MoSCoW oder Priorität? | MoSCoW. Es ist rund sechsmal häufiger gepflegt. Der vorhandene Plan `stakeholder_need_moscow_priority_fold` löst das nicht: Er kopiert MoSCoW nur in `custom_fields` und schüfe damit einen dritten Träger |
| E-2 | Freigabepflicht in Standard: sperren oder warnen? | Warnen für ein Release, danach sperren |
| E-3 | Was wird aus SyReq, UseCase, FeatureReq? | Eigenes optionales Feld „Form“; `type` wird fachlich |
| E-4 | Risiko: Matrix, RPN oder Aktionspriorität? | Matrix als Standard, FMEA als Profil |
| E-5 | Schweregrad des Risikos berechnen oder setzen? | Berechnen; Abweichung nur mit Begründung. Die ausgelieferte Definition wählt bewusst das Gegenteil (#1707: eine manuelle Einstufung soll Änderungen überleben) |
| E-6 | Planungsfelder: ausblenden oder streichen? | Ausblenden, später nach WorkItem migrieren |
| E-7 | Folgen alle Workflows der Strenge-Stufe? | Ja, mindestens ohne Review in Minimal |
| E-8 | Richtung von `mitigates` ändern? | Nur das Label klären; Umkehr bricht Bestand und API |
| E-9 | Sync der Definitionen automatisch beim Upgrade? | Ja für nicht angepasste, Hinweis für angepasste |

### Entscheidungen des Users (2026-12-22)

- **E-1:** `priority` ist der Default am StakeholderNeed. MoSCoW bleibt optional im Attribut-Katalog. Das weicht von der Empfehlung oben ab; vorhandene MoSCoW-Werte brauchen deshalb eine Regel für die Übernahme nach `priority`.
- **E-5:** Der Schweregrad des Risikos kann beides, berechnet und manuell gesetzt. Das Berechnen wird ein generisches, wiederverwendbares Attribut-Feature (berechnete Attribute).
- **E-2:** noch offen.

## 9. Normen und Quellen

| Aussage | Beleg |
|---|---|
| 29148:2018 nennt in 5.2.8 Attribute: ID, Version, Owner, Stakeholder-Priorität, Risiko, Begründung, Schwierigkeit, Typ | Sekundär: [Clause 5.2.8](https://iso-29148-revision-checker.theartofservice.com/clauses/5-2-8/); Gliederung: [VDE-Vorschau](https://www.vde-verlag.de/iec-normen/preview-pdf/info_isoiecieee29148{ed2.0}en.pdf) |
| Attribute und Typen von Systemanforderungen | Sekundär: [SEBoK](https://sebokwiki.org/wiki/System_Requirements_Definition) |
| INCOSE GtWR v4: 49 Attribute, u. a. Begründung, Priorität, Status, Key Driving, Typ. Welche zum Mindestsatz gehören, blieb **ungeklärt** | Sekundär: [arXiv 2410.21288](https://arxiv.org/html/2410.21288v2) |
| Verifikation durch Test, Analyse, Inspektion, Demonstration | Sekundär (Suchauszug): [NASA](https://www.nasa.gov/seh/5-3-product-verification). Andere Quellen führen weitere Methoden |
| MADR 4.0.0: Aufbau und optionale Teile | **Primär:** [MADR](https://adr.github.io/madr/), [Vorlage](https://raw.githubusercontent.com/adr/madr/4.0.0/template/adr-template.md) |
| 29119-3:2021: Felder eines Testfalls | Sekundär: [Testfall-Referenz](https://tessl.io/registry/testland/test-case-anatomy-reference) |
| 29119-3:2021: Gliederung Testplan und Fehlerbericht | Inhaltsverzeichnis (Suchauszug): [Normvorschau](https://cdn.standards.iteh.ai/samples/79429/27623aa24dba41a2876884c0ec57f5d7/ISO-IEC-IEEE-29119-3-2021.pdf) |
| ISO 31000: Behandlungsoptionen, Risiko auch positiv | Sekundär: [Wikipedia](https://en.wikipedia.org/wiki/ISO_31000) |
| AIAG/VDA 2019: Aktionspriorität statt RPN | Sekundär: [QAD](https://www.qad.com/blog/2020/10/is-the-new-fmea-handbook-a-game-changer-for-quality) |
| 42010: Entscheidungen und Begründung dokumentieren | Sekundär: [arc42](https://quality.arc42.org/standards/iso-42010) |
| IEC 62304: Klassen A, B, C nach möglichem Schaden | Sekundär: [Johner Institut](https://blog.johner-institute.com/iec-62304-medical-software/safety-class-iec-62304/) |
| ISO 26262-8: Abschnitt 6.4.2 zu Attributen von Sicherheitsanforderungen | nur Gliederung: [Normvorschau](https://cdn.standards.iteh.ai/samples/68390/8b6b8ddbf06b436e8ac60f72f63c17d9/ISO-26262-8-2018.pdf); Inhalt ungeprüft |
| ISO 10007:2017: Ablauf der Änderungslenkung | Inhaltsverzeichnis (Suchauszug): [DIN](https://www.din.de/de/mitwirken/normenausschuesse/nqsz/veroeffentlichungen/wdc-beuth:din21:272862965/toc-2663317/download) |
| ISO/IEC/IEEE 15288 | **nicht belegt;** hier stützt sich keine Aussage darauf |

## 10. Grenzen

- **Nicht ausgeführt:** Freigaben. Die Aussagen zu den Gates stammen aus dem Code. Vor A-03 und A-07 sollte ein Test sie bestätigen.
- **Dialoge** wurden anhand der Aufnahmen des System-Audits vom selben Tag beurteilt, nicht erneut geöffnet.
- **Fehlende Nutzung:** Für viele Extended-Felder (z. B. `criticality`, `residual_risk`, `test_level`) fand eine Textsuche im Backend keinen Verbraucher. Dynamische Zugriffe kann sie übersehen.
- **Eingriffe:** Es wurden weder Code noch Konfiguration noch Daten geändert.
