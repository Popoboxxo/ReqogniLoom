# Review: Reaktionsregeln — Spec und Umsetzungsplan

Datum: 2026-12-22 · Reviewer: concept-reviewer · Gegenstand:
`docs/superpowers/specs/2026-12-22-reaktionsregeln-design.md` (Abschnitte 14/15 gehen vor) und
`docs/superpowers/plans/2026-12-22-reaktionsregeln.md`

**Urteil: CHANGES_REQUESTED** — 0 critical, 15 major, 19 minor, 4 info.

Ansatz A, die Festlegungen in Abschnitt 14 und die User-Entscheidungen in Abschnitt 15 werden
nicht neu verhandelt. Der Entwurf ist tragfähig; die Befunde betreffen Annahmen gegen den echten
Code, nicht erfasste Schreibwege, zwei Rechte-/Grenzlücken und den Aufgabenschnitt.

## 1. Geltungsbereich

Geprüft: Vollständigkeit, Logiklücken, ungeprüfte Annahmen gegen den Code (Signaturen, Dateien,
Migrationsnummern, Schichten), Alternativen, Risiken, Machbarkeit, Konsistenz Spec↔Plan,
Aufgabenschnitt, Testbarkeit, Bedrohungsmodell (4 Fragen).

Gegengelesener Code (Auszug): `backend/application/filter_dialect.py`, `filter_ast.py`,
`artifact_version_service.py`, `artifact_diff_service.py`, `artifact_attribute_gateway.py`,
`artifact_fields_update.py`, `artifact_service.py`, `artifact_freeze.py`, `risk_service.py`,
`bulk_update_service.py`, `event_bus.py`, `tasks.py`, `apps.py`, `group_service.py`,
`backend/workflow/services.py`, `backend/traceability/services.py`, `backend/link_types/builtin.py`,
`backend/baseline/state_capture.py`, `backend/persistence/models/__init__.py`,
`backend/persistence/migrations/016*`, `backend/mcp_server/tests/entity_surface_matrix.py`,
`backend/tests/test_architecture_contracts.py`, `testing/docker-compose.test.yml`,
`docs/audit/2026-12-22-attribut-konfiguration.md`.

Bestätigt und korrekt im Plan: Migrationsstand 0167 ist der letzte vorhandene (0168 ff. frei),
`workflow.services.transition` existiert (Zeile 257) samt `outdate`/`reactivate`,
Hook-Registrierung in `ApplicationConfig.ready()` ist etablierte Praxis (Präzedenzfall
`register_active_config_provider`, genau gegen denselben Import-Zyklus), die genannten CI-Gates
existieren alle, `ADR-035` ist die nächste freie Nummer, `shared/FilterExpressionField` existiert,
und die Grenzen 512/8 entsprechen bereits `filter_ast.DEFAULT_LIMITS` (512 Zeichen, Tiefe 8,
50 Terme).

---

## 2. Befunde

### Major

**M-01 — Task 1 kann `custom_fields`, `owner`, `priority` so nicht erfassen (Annahme gegen Code)**
Stelle: Plan Task 1, Step 3 („Ergänzung zentral in `snapshot_fields`").
Belege: `artifact_version_service.py:53` — `snapshot_fields` ist
`{name: getattr(entity, name, None) for name in fields}`. `owner`, `reporter` und `priority` liegen
auf **Artifact** (`persistence/models/__init__.py:1380-1413`), nicht auf Requirement/Risk/…;
`custom_fields` ebenfalls (Zugriff nur über `.artifact`, siehe
`ArtifactAttributeGateway._custom_fields_owner`). Ein plain `getattr` liefert für 12 der 13 Typen
`None` — exakt der Fehlermodus, vor dem der Code selbst warnt („a field here that the writer never
fills renders as 'changed to empty' on every comparison", `artifact_diff_service.py:194`).
Zusätzlich: `owner`/`reporter` sind Actor-**FKs**; `ArtifactVersion.payload` ist ein JSONField —
ein Actor-Objekt ist nicht serialisierbar und lässt `record()` fliegen.
A-01 verlangt wörtlich „Versionsstand aus **derselben Feldquelle wie Baselines**"; genau diese
Quelle existiert und löst beides bereits: `baseline/state_capture.py:184-200` flacht
`owner_id`/`reporter_id` auf UUID-Strings ab und merged `custom_fields` aus der Artifact-Hülle
(`:487`).
Fix: Die Baseline-Erfassung zur gemeinsamen Feldquelle extrahieren (oder von
`snapshot_fields` aufrufen), Actors auf UUID-String abflachen, `custom_fields` über
`.artifact`/Gateway lesen. Der Test aus Step 1 muss zusätzlich `payload["owner"]` als String prüfen.

**M-02 — `_ENTITY_FIELDS` ist geteilt: Task 1 ändert ungenannt die Diff-Ausgabe aller Typen**
Stelle: Plan Task 1 „Files" und „Interfaces".
Beleg: `snapshot_fields` liest `artifact_diff_service._ENTITY_FIELDS` — dieselbe Tabelle steuert
`diff_for_entity`/`diff()` (`:393`, `:438`). Der Code dokumentiert die Folge eines neuen Schlüssels
explizit: `_compute_fields_diff` vereinigt die Feldnamen beider Snapshots, ein nur im neueren
Snapshot vorhandener Schlüssel rendert einmalig als `added` (`:204-209`, Präzedenzfall
`Icd.parameters_snapshot`). `icd_manager._record_artifact_revision` baut seinen Payload selbst und
muss „in lockstep" bleiben (`:191-195`).
Außerdem: `_ENTITY_FIELDS` hat 16 Schlüssel (zusätzlich Diagram, WorkItem, MainGoal), die
Attribut-Analyse nennt 13 Typen — Task 1 lässt drei Typen stillschweigend aus.
Fix: `artifact_diff_service.py` und `icd/icd_manager.py` in die Files aufnehmen; die einmalige
`added`-Darstellung als akzeptierte, getestete Folge benennen (Audit A-01: „alte Stände bleiben
lückenhaft und müssen so angezeigt werden"); entscheiden und notieren, was mit Diagram/WorkItem/
MainGoal passiert.

**M-03 — Die Schreibwege sind nicht erfasst; das Anti-Ziel „kein stiller Umweg" ist nicht gedeckt**
Stelle: Spec §6 („Weil es heute keinen gemeinsamen Schreibweg gibt"), Plan Task 5 „Files".
Belege gegen die Prämisse und gegen die Abdeckung:
- `application/artifact_fields_update.py:1-45` ist ausdrücklich „*A single write path for 'change
  these fields of this artifact'*" — Guard, Attributvalidierung, Item-Recht, optimistische Sperre,
  Freeze-Gate und Gateway-Write in **einer** Transaktion. Dieser Seam steht in keiner Files-Liste.
- `application/artifact_service.py:523` `update_artifact(..., custom_fields=...)` schreibt
  `custom_fields` für **jeden** Artefakttyp — generischer REST/MCP-Pfad, ebenfalls nicht gelistet.
- `application/capture_update.py` (ADR-032) schreibt über den Seam aus Punkt 1.
- `bulk_update_service.py:122` hat eine Dispatch-Tabelle mit nur `Document` und `Requirement` — die
  Nennung in Task 5 ist damit weitgehend redundant, deckt aber die beiden generischen Pfade nicht.
Der Vertragstest (Typ × REST/MCP × create/update/transition über die 13 typisierten Services) kann
diese Pfade konstruktiv nicht entdecken.
Fix: Ein Inventar aller produktiven Schreiber von Kern-/`custom_fields` erstellen (Grep-Basis:
`gateway.write`, `update_artifact`, `update_artifact_fields`, Importer, ReqIF, Suggestion-Apply,
AI-Ableitung, Clone/Transfer), je Pfad „Hook" oder „dokumentierte Ausnahme" entscheiden, die
Ausnahmeliste als Test-Fixture führen (Muster: `entity_surface_matrix.REST_ONLY_BY_DESIGN`) und
`update_artifact_fields` + `ArtifactService.update_artifact` anschließen. Die Prämisse in §6 ist zu
korrigieren.

**M-04 — `is_released`/`released.py` erfindet eine vierte Freeze-Variante und eine Signatur, die es
nicht gibt**
Stelle: Plan Task 4, `def is_released(artifact) -> bool # is_approval_transition(state) or
state_meta.freeze_on_enter, alle Typen`.
Belege: `is_approval_transition` existiert nicht. Es gibt `workflow.services.is_approval_gate(
transition_dto)` (`:924`) — eine Eigenschaft einer **Kante**, nicht eines Zustands. „Freigabezustand"
ist im Code definitionsgemäß der Zustand mit `state_meta.freeze_on_enter`
(`release_service.py:505`, `FREEZE_META_KEY:47`), die Spec-Formel ist insofern zirkulär. Der
dokumentierte „single read seam" ist `application/artifact_freeze.py:66 is_frozen()` — dort steht
auch der Fail-Closed-Vertrag: ein Lookup-Fehler **muss** `ArtifactFreezeLookupError` werfen, weil das
Schlucken der Ausnahme früher das Gate stillgelegt hat (APP-002). Heute deckt der Seam nur
Requirement/ArchitectureElement; Document, TestPlan, `workspace_lock_service`,
`table_query_service` und `allocation_view_service` lösen `freeze_on_enter` jeweils selbst auf.
Fix: Kein neues `released.py`. `artifact_freeze` auf alle Typen erweitern und wiederverwenden; den
Fail-Closed-Vertrag übernehmen (Lookup-Fehler ⇒ überspringen, nie schreiben), sonst scheitert
E-15.1 „freigegebene Items werden nie geändert" offen. Die Formel in der Spec auf
`state_meta.freeze_on_enter` reduzieren.

**M-05 — Rechteausweitung über Workspaces: Workspace-Admin darf mandantenweite Regeln schreiben**
Stelle: Spec §10.3 („Regeln nur für Workspace- bzw. Mandanten-Admins"), Plan Task 3
(`workspace` null = mandantenweit; Test nur „Nicht-Admin → `PermissionDeniedError`").
Beleg: `UserRole` ist workspace-skopiert (`auth_tenancy/services/authorization.py`, „a plain
workspace-admin (no tenant-admin standing needed)" — derselbe Fehlerklasse-Kommentar existiert dort
schon für einen behobenen Eskalationspfad). Eine Regel mit `workspace = NULL` wirkt auf alle
Workspaces des Mandanten; ein Admin von WS-A kann damit Items in WS-B ändern lassen.
Fix: Geltungsbereich an die Standing binden — mandantenweite Regel nur mit Mandanten-Admin-Rolle,
Workspace-Regel nur mit Admin in genau diesem Workspace; Test „Workspace-Admin darf keine
mandantenweite Regel anlegen" in Task 3 aufnehmen; §10.3 entsprechend präzisieren.

**M-06 — Eindeutigkeit „höchstens eine `set_value`-Regel je Attribut" widerspricht dem
Override-Mechanismus**
Stelle: Spec §4 („Ziel höchstens einer aktiven `set_value`-Regel je Typ und Workspace") gegen §4
Geltung („eine Workspace-Regel gleichen Schlüssels ersetzt die mandantenweite"), Plan Task 3 Test
(„zweite aktive `set_value`-Regel auf dasselbe Attribut abgelehnt").
Logik: Die Workspace-Regel, die eine mandantenweite ersetzt, zielt zwangsläufig auf dasselbe
Attribut. Eine naive Unique-Prüfung lehnt genau den vorgesehenen Override ab.
Fix: Die Eindeutigkeit über das **effektive** Regelset (`effective_rules`) und den `key`
definieren, nicht über die Zeilenmenge; beide Fälle testen (Override erlaubt, echte Zweitregel
abgelehnt).

**M-07 — Statische Zyklusprüfung ist typlokal, der Hauptzyklusrisiko nach §14 ist typübergreifend**
Stelle: Spec §7.1 („Abhängigkeitsgraph … je Typ"), Plan Task 3 `find_cycle(edges:
Iterable[tuple[str, str]])`.
Logik: §14 macht Aggregationen über `linked(...)` zum Hauptauslöser. Ein Zyklus
`Requirement.a → (linked) → Risk.b → (linked) → Requirement.a` besteht aus Kanten zwischen zwei
Typen und ist in einem Graphen über Feldnamen *eines* Typs unsichtbar. `Expression.linked_reads`
trägt die nötige Information bereits.
Fix: Knoten als `(item_type, field)` modellieren und `linked_reads` als Kanten aufnehmen — oder
ausdrücklich festhalten, dass typübergreifende Zyklen nur zur Laufzeit erkannt werden; dann muss
`loop_detected` sichtbar gemeldet werden (Job-Liste, Regelprotokoll), nicht still den Zweig kappen.

**M-08 — Kein Ressourcenbudget für `linked()` auf dem synchronen Schreibpfad**
Stelle: Plan „Global Constraints" (Grenzen nur Länge/Tiefe/Kette/Items), Spec §5.
Risiko: Jede `set_value`-Regel mit `sum|count|min|max(linked(...))` erzeugt pro Schreibvorgang
mindestens eine Graph-Abfrage plus N Feldlesungen, innerhalb der Transaktion des Nutzer-Writes.
Es fehlen: maximale Anzahl Aggregationen je Regel, maximale Zeilenzahl je Aggregation, Query-Budget
je Write. `rest_api/views.py` und `requirement_service.py` sind laut Repo-Index bereits
Bug-Magneten mit hoher Änderungsrate; eine neue, unbegrenzte Last auf genau diesem Pfad ist ein
Betriebsrisiko ohne Gegenmaßnahme. Das Bedrohungsmodell nennt „Überlast durch Kaskaden", adressiert
aber nur die Kaskade, nicht den Einzel-Write.
Fix: Grenzen ergänzen (z. B. ≤ 3 Aggregationen je Regel, ≤ 500 verbundene Zeilen, harte
Query-Obergrenze je Write mit Warnung statt Wert) und einen Performance-Test für den
Worst-Case-Write in Task 4/6 aufnehmen.

**M-09 — `warnings[]` in jeder Schreibantwort ist eine querschnittliche API-Änderung ohne Aufgabe**
Stelle: Plan Task 5 „Interfaces", Spec §9.
Belege: Es gibt bereits zwei Warn-Formen — `{"code", "detail"}` (Change-Impact,
`rest_api/tests/test_change_request_analyze_impact_rest.py:409`) und eine flache Liste
(CSV-Import). `{"rule", "message"}` wäre die dritte. Die Antwort-Serializer der 13 Typen, das
drf-spectacular-Schema (Gate `test_schema_burndown_1388.py`), die Frontend-Typen und die
MCP-Antwortform sind betroffen; Task 5 listet keinen Serializer und kein Schema.
Zusätzlich: Entity-Serializer bedienen auch GET — `warnings` muss write-only sein, sonst taucht das
Feld in Leseantworten und im OpenAPI-Schema jeder Entität auf.
Fix: Eigener Teilschritt „Warn-Envelope" mit Serializer-/Schema-/Frontend-Anteil; Form an
`{"code", "detail", "rule"}` angleichen; write-only festlegen.

**M-10 — „Regel wird als fehlerhaft markiert" hat keinen Umsetzer**
Stelle: Plan „Review Focus", Punkt 1; `ReactionRule.error` in Task 3.
Lücke: Kein Task schreibt `error`. Attribut-Umbenennung/-Ausblendung/-Löschung läuft über
`attribute_definition_service` und `attribute_migration_service` — beide stehen in keiner
Files-Liste (Task 8 fasst `attribute_definitions/` nur für Severity an). Ohne Hook bleibt eine
Regel nach einem Rename dauerhaft stumm oder wirft bei jedem Write.
Fix: Schritt ergänzen — bei Definitionsänderung und Attribut-Migration betroffene Regeln
revalidieren und `error` setzen; zusätzlich lazy bei Ausführung (Warnung + `error`, Write läuft
weiter). Test: „Attribut umbenannt → Regel `error`, Item-Speichern gelingt".

**M-11 — Mandantenweite `transition`-Regeln referenzieren Zustandsnamen, Workflows sind
workspace-eigen**
Stelle: Spec §14 („Keine Zustandskategorien in v1: `transition` wählt Zielzustände nach Namen"),
Plan Task 3 `trigger {"kind":"transition","to":[...]}`.
Logik: Workflow-Definitionen (und Zustandsnamen) sind pro Workspace konfigurierbar — genau deshalb
nannte §4 ursprünglich Kategorien („damit 'approved' und 'Freigegeben' gleich wirken"). Mit
Namensbindung ist eine mandantenweite Regel in jedem Workspace mit abweichenden Namen ein stiller
No-Op. Das ist eine Folge der §14-Festlegung, keine Neuverhandlung: die Festlegung braucht eine
Absicherung.
Fix: Beim Speichern und beim Zuschalten eines Workspace die Zielzustände gegen
`workflow.services.get_workflow_json(workspace_id, item_type)` prüfen, Abweichung als `error`
markieren und in der UI anzeigen; Test „mandantenweite Regel, Workspace ohne diesen Zustand →
Hinweis, kein stiller No-Op".

**M-12 — Der Vertragstest „Typ × {REST, MCP}" ist konstruktiv rot**
Stelle: Plan Task 5, Step 1.
Beleg: `backend/mcp_server/tests/entity_surface_matrix.py` führt `REST_ONLY_BY_DESIGN` (Zeile 26,
485, 515) und MCP-only-Einträge (`:307`, `:332`) — nicht jeder Typ hat beide Transporte und beide
Operationen. Ein naives Kreuzprodukt über 13 Typen schlägt für die bewusst einseitigen Oberflächen
fehl.
Fix: Den Vertragstest aus `entity_surface_matrix` parametrisieren (dieselbe Quelle, die das
Paritäts-Gate nutzt) und die erwartete Skip-Menge benennen.

**M-13 — Die 1000-Item-Grenze macht „Regeln jetzt nachrechnen" unbrauchbar**
Stelle: Spec §8 („Obergrenze 1000 Items je Kette, darüber `partial`"), Plan Task 6
`recompute_workspace(...) -> ReactionJob`, Entscheidung §15.2.
Logik: §15.2 macht den Nachrechnen-Job zum **einzigen** Weg, nach Import/ReqIF/Migration konsistent
zu werden. Die Attribut-Analyse nennt 3.566 Requirements in einem realen Bestand; mit derselben
Obergrenze endet der absichtlich ausgelöste Workspace-Lauf als `partial` und lässt den Bestand
inkonsistent.
Fix: Die Kaskadengrenze (Schutz gegen Fan-out) von der Nachrechnen-Grenze trennen —
`recompute_workspace` paginiert/chunked ohne Obergrenze, mit Fortschritt und Wiederaufnahme; in §8
und in den Global Constraints auseinanderhalten.

**M-14 — Task 8 bricht einen gepinnten API-Vertrag (#1707) und listet die betroffenen Dateien nicht**
Stelle: Plan Task 8 („Sonderlogik und `editable='automation'` entfernen"), Spec §14.
Belege: `editable="automation"` ist ein durchgesetzter Vertrag: ein abweichender Client-Wert wird
**abgelehnt**, der unveränderte Echo toleriert
(`attribute_definitions/field_validation.py:418-483`, `rest_api/tests/test_risk_severity_1707.py:
167-208`, `attribute_definitions/tests/test_risk_severity_1707.py`,
`rest_api/mixins/workflow_transitions.py:840`, `views_governance.py:3392/3524`,
`application/artifact_update_adapters.py:440`,
`application/management/commands/repair_risk_severity_attribute.py`, Bootstrap-Stage-Matrix).
Nach E-5/§15.3 wird derselbe Wert zu einem akzeptierten manuellen Override — ein
verhaltensändernder Bruch für bestehende Clients, plus mindestens zwei Testmodule, die rot werden.
Task 8 nennt nur `risk_service.py`, `attribute_definitions/` und eine Datenmigration.
Zweitens: Spec §4 definiert „nicht überschreibbar" („abweichender Wert über REST/MCP wird
abgelehnt") — das **ist** `editable="automation"`. Das generische Feature entfernt die Mechanik
für Risk und baut sie parallel neu auf.
Fix: Files-Liste vervollständigen; den Bruch als bewusste, dokumentierte Änderung ausweisen
(Release-Note/ADR-035-Konsequenz); entscheiden, ob „nicht überschreibbar" auf
`editable="automation"` **abbildet** statt es zu ersetzen.

**M-15 — Spec-Pflichtsektionen und Trace-Anker fehlen**
Stelle: Spec-Kopf und Gesamtstruktur.
Lücken: kein `spec-id: SPEC-<slug>` (der Plan referenziert die Spec nur per Pfad), kein Abschnitt
**Akzeptanzkriterien** (messbare Fertig-Kriterien für das Feature als Ganzes; die Task-Tests im
Plan ersetzen das nur teilweise), kein Abschnitt **Interface Contracts** (§13 delegiert API-Pfade
bewusst, die Aktions- und Ausdrucks-Verträge gehören dennoch in die Spec), kein
Approval-Marker in der Form `Status: Entwurf | APPROVED (Datum)`. Zusätzlich widerspricht der Kopf
(„offene Fragen beantwortet") dem §4-Satz „E-2 ist beim User noch offen". `E-2`/`E-5` sind
hängende Referenzen — Quelle ist `docs/audit/2026-12-22-attribut-konfiguration.md` §8, ungenannt.
Fix: Trace-Anker, Akzeptanzkriterien und einen Interface-Contracts-Abschnitt ergänzen; Kopfstatus
korrigieren; die Entscheidungsquelle verlinken.

### Minor

- **m-01 — Feldquelle für Regeln unbestimmt.** `filter_dialect.build_capabilities` lässt
  `kind == "extended"` (`:204`) und unsichtbare Attribute (`:197-199`) bewusst weg — also genau die
  erweiterten Attribute, um die es hier geht. Task 7 `GET capabilities/` braucht einen eigenen
  Builder; Task 2 `known_fields` muss aus der aufgelösten Definition kommen, nicht aus den
  Filter-Capabilities. Im Plan steht nicht, woher.
- **m-02 — Enqueue-Mechanismus mehrdeutig.** „Start per `transaction.on_commit` über die Outbox"
  mischt zwei Mechanismen. SA-02 ist im Code explizit: der Outbox-INSERT läuft **inline** in der
  Transaktion, `on_commit` ist „a pure LATENCY optimisation … NOT an atomicity mechanism",
  `OUTBOX_DISPATCH_ON_COMMIT` ist **default aus** und der Beat-Poller drainiert in ≤ 5 s
  (`event_bus.py:518-542`). Entscheiden: ReactionJob-Zeile in der Transaktion + `on_commit`-Nudge,
  oder Domain-Event. Latenz benennen.
- **m-03 — Test-Erwartung „Job endet `cancelled`" gegen Eager-Celery.** Mit
  `CELERY_TASK_ALWAYS_EAGER` (Test-Settings) gibt es keinen wartenden Job; der Test muss `run(job_id)`
  explizit treiben.
- **m-04 — `select_for_update` gegen „Versionskonflikt 3× wiederholen".** Task 6 Step 3 sperrt das
  Ziel-Item; unter der Sperre entsteht kein Versionskonflikt mehr. Eines von beidem festlegen.
- **m-05 — Probelauf hat keinen Engine-Vertrag.** `apply_on_write` kennt keinen
  Nicht-Schreib-Modus, §9 verlangt „zeigt Änderungen, speichert nichts". Außerdem bleibt offen, ob
  die Engine selbst über das Gateway schreibt (so Task 4) oder nur `RuleOutcome.changes` liefert
  und der Aufrufer persistiert. Festlegen — die zweite Variante macht Unit-Tests DB-frei.
- **m-06 — Testbeispiel nutzt einen nicht existierenden Linktyp und ein undefiniertes
  Richtungs-Token.** `linked("traces_to","target")` (Task 2, Step 1): `link_types/builtin.py` führt
  20 Schlüssel, alle mit Bindestrich (`derives-from`, `decomposes`, `satisfies`, `allocated-to`, …);
  `traces_to` existiert nicht. Richtungsvokabular im Code: `downstream`/`upstream`/`neutral`
  (Labels) bzw. `outgoing`/`incoming` (MCP `cross_cutting`). Ein Token festlegen und im Beispiel
  verwenden.
- **m-07 — Testkommando unvollständig.** `testing/docker-compose.test.yml:50-61` nennt
  `--project-directory .` als **erforderlich** (pinnt `build.context`, `env_file`, Volume-Pfade auf
  die Repo-Wurzel). Im Plan fehlt es.
- **m-08 — `add_comment` hat keine sanktionierte Autorität.** `CommentService._authorize_workspace`
  verlangt einen aktiven User und Workspace-Berechtigung; §8 verlangt einen Kommentar an
  *freigegebenen* und (nach §14) auch an für den Auslöser nicht sichtbaren Items. `Comment` liegt in
  `application/models.py:336` mit nullable `author`. Der System-/Regel-Pfad für Kommentare ist
  nirgends benannt.
- **m-09 — Abbrechen *laufender* Jobs ist spezifiziert (§8), aber weder implementiert noch
  getestet.** Der Plan testet nur „Regel gelöscht → `cancelled`" (wartender Job). Ein laufender Job
  braucht eine kooperative Abbruchprüfung in der Item-Schleife.
- **m-10 — Aufgabenschnitt Task 5 zu groß.** 13 Services + `workflow/services.py` + `apps.py` +
  `bulk_update_service.py` in einem Rot-Grün-Commit. Nach Typgruppen schneiden (erst Requirement +
  Risk als Referenz, dann der Rest), damit der Vertragstest schrittweise grün wird.
- **m-11 — Aufgabenschnitt Task 9 zu groß.** 5 neue Komponenten, 2 Settings-Seiten, Locales,
  Artefakt-Editoren, Vitest und E2E in einer Aufgabe. Mindestens in „Liste + Editor",
  „Probelauf + Jobs/Protokoll" und „Artefakt-Editor-Integration" teilen.
- **m-12 — „Ausgelieferte Beispielregeln" (§4) kommen im Plan nicht vor.** Kein Task sät sie
  (Task 8 sät nur die Severity-Regel). Entweder streichen oder einen Seeding-Schritt ergänzen; die
  daran hängende offene Frage E-2 blockiert dann.
- **m-13 — A-04-Kopplung fehlt.** Die Attribut-Analyse bindet die Severity-Umstellung an A-04
  („mit dem Abgleich endet die automatische Neuberechnung … daher zusammen mit A-05 ausliefern");
  Plan Task 8 nennt nur A-05.
- **m-14 — `effective_rules(tenant_id, workspace_id, item_type)` bricht die Service-Konvention.**
  Alle Services nehmen `ctx` und setzen den Tenant-Kontext (`_set_tenant_context`); rohe IDs
  umgehen RLS-Setzen. Signatur auf `ctx` umstellen.
- **m-15 — Migrationsnummern 0168–0172 sind eine Sequenzannahme.** Jeder andere PR, der vor
  `feat/reaction-rules` landet, verschiebt sie. „nächste freie Nummer, Muster 0166/0167" statt
  fester Zahlen.
- **m-16 — `Artifact.manual_overrides` überlebt keinen Goal-/MainGoal-Versionswechsel.** Goal und
  MainGoal legen pro Version ein **neues** Artifact an
  (`artifact_version_service.lineage_anchor_artifact_id`, `goal_service.create_version`); die
  Override-Markierung ginge verloren. Entscheiden und notieren.
- **m-17 — „nicht bewertet → Severity leer" braucht eine Schemaänderung, die Task 8 nicht listet.**
  `Risk.severity` ist `CharField(max_length=16, choices=Severity.choices, default=Severity.LOW)`,
  nicht nullable, mit Index `idx_risk_ws_severity`
  (`persistence/models/__init__.py:3958`, `:4019`). Task 8 nennt nur „Migration 0172 (Daten)".
- **m-18 — Regel- oder Matrixänderung lässt berechnete Werte veralten.** Es gibt keinen Auslöser für
  „Regel geändert"/„Matrix geändert". Entweder explizit auf „Regeln jetzt nachrechnen" verweisen
  (und das in der UI anbieten) oder einen Auslöser definieren.
- **m-19 — Kein globaler Notschalter.** Die Engine sitzt auf jedem Schreibpfad; der Rückweg bei
  einem schlechten Deploy ist laut Spec nur „Regel abschaltbar" (pro Regel, über die DB). Ein
  settings-/Feature-Flag für die gesamte Engine (default an, fail-open nur beim Lesen von Regeln)
  ist die übliche Gegenmaßnahme und widerspricht dem Anti-Ziel nicht, solange das Abschalten
  sichtbar protokolliert wird.

### Info

- **i-01** Ansatz A, §14 und §15 wurden nicht geprüft/neu verhandelt (Auftrag). Der Entwurf ist in
  sich schlüssig; Alternativen B/C sind mit Abwägung dokumentiert (§3) — die Alternativenpflicht
  ist erfüllt.
- **i-02** Bedrohungsmodell: alle 4 Fragen sind in §10 beantwortet (Was wird gebaut / Was kann
  schiefgehen / Gegenmaßnahme / Konsequenz). Die Lücken stehen als M-05 (Eskalation über
  Workspace-Grenzen) und M-08 (DoS-Budget). Der Leseseiten-Leak über Aggregationen ist nach §14
  bewusst **akzeptiert**, nicht gemindert — in §10.3 als akzeptiertes Restrisiko kennzeichnen statt
  unter Gegenmaßnahmen zu führen.
- **i-03** Gute Wiederverwendung: die Grenzen 512/8 sind bereits `filter_ast.DEFAULT_LIMITS`
  (plus `max_terms=50`, im Plan nicht genannt — mitführen); die Hook-Registrierung in `ready()` hat
  mit `register_active_config_provider` einen Präzedenzfall gegen exakt denselben Import-Zyklus;
  die typisierte Fehlerform `FilterError`/`FilterIssue` mit `position` ist übernehmbar.
- **i-04** ADR-035 ist frei. `.claude/rules/se-cascade-adr-standard.md` verlangt Frontmatter mit
  `affected_reqs` (mind. 1) und mindestens 2 abgewogene Alternativen — §3 liefert die Alternativen,
  REQ-IDs existieren für dieses Feature noch nicht (Zuteilung gehört nicht in dieses Review).

---

## 3. Fehlende CI-Fallen (Ergänzung zur Liste im Plan)

Die genannten Gates existieren alle. Es fehlen:

| Gate | Auslöser | Schritt |
|---|---|---|
| `backend/mcp_server/tests/test_tool_manifest_drift.py` | neue MCP-Tools `reaction_rule.list/get` | `manage.py export_tool_manifest` → `docs/agent-templates/tool-manifest.json` neu erzeugen |
| Tool-/Präfix-Zähler in `CLAUDE.md`/`AGENTS.md` | 52. Tool-Gruppen-Präfix | User führt `sync.py` aus (wie bei den `*_service.py`-Zählern) |
| `scripts/tests/test_feature_catalog_drift.py` | neue UI-Route, REST-Pfade, MCP-Tools | `scripts/generate_feature_catalog.py --write` (im Plan nur als Befehl, nicht als Gate genannt) |
| OpenAPI-Schema der Entitäten | `warnings[]` in Schreibantworten (M-09) | `test_schema_burndown_1388.py` + Frontend-Typen |

## 4. Was gut ist

- Die Reihenfolge A-01 → Sprache/Modell → Engine → Jobs → UI ist richtig und begründet; die
  Abhängigkeit in §11 ist belegt (nur Document versioniert heute `custom_fields`).
- Die Anti-Ziele in §2 sind operationalisierbar und genau die richtigen drei.
- Die Entscheidung gegen Django-Signale ist mit der tatsächlichen Code-Lage konsistent
  (expliziter Aufruf im Service, Benutzerkontext vorhanden).
- Die Trigger-, Aktions- und Grenzwerttabellen sind konkret genug, um sie gegen Code zu prüfen —
  genau deshalb konnten die obigen Abweichungen überhaupt gefunden werden.
- Der Plan nennt die realen CI-Fallen und das reale Testkommando; beides stimmt bis auf die
  Ergänzungen in Abschnitt 3 und m-07.

## 5. Nächster Schritt

CHANGES_REQUESTED: Spec und Plan gehen zurück an den Autor. Blockierend für den Start sind
M-01 bis M-07, M-10, M-11 und M-14 (Annahmen gegen den Code, nicht erfasste Schreibwege,
Rechtegrenze, gebrochener Vertrag); M-08, M-09, M-12, M-13 und M-15 vor dem jeweils betroffenen
Task. Nach Überarbeitung Re-Review, dann `quality_pipelines.concept-driven-dev`
(specify → review → **approve** → plan).

---

# Iteration 2 (2026-12-22)

Gegenstand: überarbeitete Spec (`…-design.md`, jetzt §1–§14, Trace-Anker `SPEC-reaction-rules`) und
überarbeiteter Plan (`…-reaktionsregeln.md`, jetzt 16 Tasks).

**Urteil Iteration 2: CHANGES_REQUESTED** — 0 critical, 6 major, 10 minor, 2 info.

Nicht neu verhandelt: Ansatz A, die User-Entscheidungen (Spec §13) und die offenen Fragen an den
User (Spec §14). Die Befunde unten sind entweder Reste der 15 major-Befunde aus Iteration 1 oder
neue Annahmen gegen den Code, die die Überarbeitung selbst eingeführt hat.

## 6. Stand der 15 major-Befunde aus Iteration 1

| # | Stand | Beleg in der Überarbeitung |
|---|---|---|
| M-01 | behoben, mit Resten (N-01, n-02, n-03) | Spec §7.3, Plan Task 1 — Baseline-Hülle als gemeinsame Quelle, Actors als UUID-String, `custom_fields` über `Artifact` |
| M-02 | behoben, mit Rest (N-01) | `artifact_diff_service.py` + `icd/icd_manager.py` in Task 1; 16 Typen; `added` als akzeptierte, getestete Folge |
| M-03 | behoben | Spec §4.1 korrigiert die Prämisse, benennt die drei Anschlussstellen, Inventar als Pflichtartefakt (Task 5) + Ausnahmeliste als Fixture |
| M-04 | abgewandelt übernommen, tragfähig (n-01, n-04) | Spec §3/§4.3: Definition auf `state_meta.freeze_on_enter` reduziert, `is_released` in `artifact_freeze.py`, Fail-Closed-Vertrag übernommen, `is_frozen` + drei Aufrufer unangetastet |
| M-05 | behoben, mit Rest (N-05) | Spec §3 „Wer darf schreiben", Global Constraints, AC-05, Task-3-Tests |
| M-06 | behoben | Spec §3 „Eindeutigkeit" über `effective_rules` + `key`, beide Fälle in AC-04 und Task 3 |
| M-07 | behoben | Spec §4.2: Knoten `(item_type, field)`, `linked_reads`/`allowed_pairs`-Obermenge, `loop_detected` sichtbar |
| M-08 | behoben | Spec §4.5 Budget-Tabelle, `RULE_BUDGET_EXCEEDED`, AC-15 inkl. Performance-Test |
| M-09 | behoben, mit Rest (N-06) | Spec §6.4, Task 8 mit Serializer/OpenAPI/Frontend/MCP, write-only, AC-18 |
| M-10 | behoben | Spec §4.8, Task 11 mit `revalidate_for_attribute`; beide Service-Dateien existieren unter den genannten Pfaden |
| M-11 | behoben, mit Rest (n-07) | Spec §4.8 `workspace_issues`, AC-16, Task 3/11 |
| M-12 | **nur halb behoben → N-02** | Plan Task 5 parametrisiert aus der Lese-Seite der Matrix, nicht aus den Schreib-Buckets |
| M-13 | behoben | Spec §4.4 trennt Kaskadengrenze und `recompute_workspace` (Blöcke à 200, `resume_cursor`), AC-13 mit 3.566 Items |
| M-14 | Files-Liste behoben; Vertragsbruch bewusst an den User delegiert (§14 Frage 1) → kein Befund; Rest: n-08, i-02 | Task 12 nennt jetzt alle sieben Produktiv-Dateien und die drei Testmodule (alle Pfade gegen den Code verifiziert) |
| M-15 | behoben | `spec-id: SPEC-reaction-rules`, §6 Interface Contracts, §12 Akzeptanzkriterien (AC-01…AC-21), Statuszeile, Entscheidungsquelle verlinkt |

Gegen den Code verifiziert und jetzt **korrekt**: `_capture_artifact_envelope`
(`baseline/state_capture.py:126`, Actor-Abflachung `:192`, `custom_fields` `:487`), `_ENTITY_FIELDS`
hat genau 16 Schlüssel, `artifact_freeze.is_frozen(artifact) -> FreezeInfo | None` mit genau drei
Aufrufern (`artifact_fields_update`, `artifact_service`, `trace_link_service`),
`workflow.services.get_workflow_json(workspace_id, item_type)`, `Comment.author` ist nullable
(`application/models.py:357-362`), `goal_service.create_version` (`:104`), `Risk.severity`
(`:3958`) und `idx_risk_ws_severity` (`:4019`), `derives-from`/`mitigates` in
`link_types/builtin.py`, `filter_ast.DEFAULT_LIMITS`, `traceability.services.create_trace_link`
(`:216`) / `delete_trace_link` (`:321`), `ArtifactAttributeGateway` trägt `core` **und**
`extended` (Kern-Spalten sind über das Gateway schreibbar — Spec §7.1 trägt).

## 7. Befunde Iteration 2

### Major

**N-01 — `_entity_to_snapshot` baut Snapshots weiter per `getattr` am Entity: M-01 kehrt im
Entity-Diff-Pfad zurück**
Dimension: ungeprüfte Annahme gegen den Code / Vollständigkeit.
Stelle: Plan Task 1 „Files" (`artifact_diff_service.py (_ENTITY_FIELDS)`), Spec §7.3.
Beleg: `artifact_diff_service.py:393-412` (`_entity_to_snapshot`) liest dieselbe Tabelle
(`fields = _ENTITY_FIELDS.get(entity_type, [])`) und macht genau das, was M-01 am
`snapshot_fields` gerügt hat: `value = getattr(entity, field_name, None)` und
`snapshot[field_name] = value if value is not None else ""`. Diese Funktion ist **kein** Aufrufer
von `record()` und fällt damit durch den Grep-Auftrag in Step 3 („Aufrufer von
`ArtifactVersionService().record`"). Sie bedient `diff_for_entity`
(`:659-664`, über `_resolve_entity_snapshot_for_entity`). Folge nach dem Hinzufügen der drei
Schlüssel: `custom_fields`, `owner` und `priority` rendern in jedem Entity-Diff dauerhaft als
leer — für Document unterdrückt (`drop_unchanged`), für die übrigen 15 Typen als
`status: "unchanged", from: "", to: ""`, obwohl das Item gefüllte Werte hat. Das ist dieselbe
Fehlklasse („renders as 'changed to empty'"), nur an der zweiten Stelle.
Fix: `_entity_to_snapshot` in Task 1 Files und Step 3 ausdrücklich nennen und auf dieselbe
Hüllen-Quelle umstellen (Artifact-Hülle statt `getattr`); Testfall „Entity-Diff eines Items mit
gefüllten `custom_fields` zeigt sie nicht als leer" in Step 1 aufnehmen. Alternativ die drei
Schlüssel aus `_ENTITY_FIELDS` heraushalten und nur dem Snapshot-Payload hinzufügen — dann muss
§7.3 sagen, dass Snapshot- und Diff-Feldmenge bewusst auseinanderlaufen (und `_compute_fields_diff`
sie über die Snapshot-Vereinigung trotzdem anzeigt).

**N-02 — Der Vertragstest hängt an der falschen Tabelle: M-12 bleibt konstruktiv rot**
Dimension: ungeprüfte Annahme gegen den Code.
Stelle: Plan Task 5, Step 2 („erwartete Skip-Menge = `REST_ONLY_BY_DESIGN` und MCP-only-Einträge"),
Spec §4.1 letzter Punkt.
Beleg: `entity_surface_matrix.py:24-36` trennt vier Strukturen ausdrücklich nach Lese- und
Schreibseite: `ENTITY_SPECS` (`mcp_reads` — Fetch-by-id und List) und `REST_ONLY_BY_DESIGN` /
`MCP_ONLY_BY_DESIGN` beantworten **Lesbarkeit je Entität**; die Einträge sind zudem *Pfade*
(`/api/v1/api-keys/`, `/api/v1/notifications/`, `/api/v1/workflows/`, `:242-264`) und keine
Artefakttypen. Die Schreibseite hat eigene Buckets: `TOOL_REST_TWINS` (MCP-Tool → `(METHOD, path)`)
und `REST_WRITE_ONLY_BY_DESIGN` (`:516`), und genau die liest der Schreib-Ratchet
`test_rest_write_surface_parity.py` (`:38-43`: „MAPPED / BY_DESIGN / OPEN"). Ein Kreuzprodukt
Typ × {REST, MCP} × {create, update, transition}, dessen Skip-Menge aus der *Leseseite* kommt,
bleibt für jeden Typ rot, der ein MCP-Schreibtool nicht hat.
Fix: Die erwartete Menge aus `TOOL_REST_TWINS` + `REST_WRITE_ONLY_BY_DESIGN` (plus die
OPEN-Baseline-JSON) ableiten, also aus derselben Quelle wie `test_rest_write_surface_parity.py`,
und das in Spec §4.1 und Plan Task 5 so benennen. Zusatz: der neue Test liegt in
`backend/rest_api/tests/`, importiert aber aus `backend/mcp_server/tests/` — das geht (beide sind
Packages mit `__init__.py`), gehört aber als bewusste Querabhängigkeit in den Plan.

**N-03 — Der Auslöser „Item gelöscht" hat keinen Seam: Spec verspricht und Plan testet ihn, kein
Task schließt ihn an**
Dimension: Logiklücke / Konsistenz Spec↔Plan.
Stelle: Spec §4.4 („…, oder ein Item outdated, reaktiviert oder gelöscht wird (als Job; Hook über
`traceability`)"), Plan Task 9 Step 1 („Quelle outdated/reaktiviert/**gelöscht**").
Beleg: `outdate`/`reactivate` deckt `register_transition_hook` (Spec §6.6) ab. Für das Löschen gibt
es weder in Task 6/7 (nur Create/Update) noch in Task 9 (Files: `tasks.py`,
`traceability/services.py`, `apps.py`) einen Anschluss. Der reale Seam existiert und ist nicht
gelistet: `application/artifact_service.py:753 delete_artifact`, dazu die typeigenen
`delete`-Methoden (`stakeholder_need_service.py:422`, `glossary_service.py:395`, …). Über den
Link-Hook kommt das Löschen nicht herein: beim Löschen des Artefakts verschwinden die `TraceLink`-
Zeilen per DB-Cascade, nicht über `traceability.services.delete_trace_link`.
Fix: Den Löschpfad als vierte Anschlussstelle in Spec §4.1 und in Task 9 aufnehmen
(`ArtifactService.delete_artifact` + typeigene `delete`-Methoden, Aggregations-Neuberechnung als
Job *vor* dem Löschen einreihen, Zielmenge aus den Links bestimmen, solange sie noch existieren) —
oder das Löschen aus §4.4 streichen und den Testfall aus Task 9 Step 1 entfernen.

**N-04 — `Comment.rule_key` fehlt in Modell, Migration und Files-Liste, obwohl AC-21 es prüft**
Dimension: Vollständigkeit.
Stelle: Spec §4.7 („trägt `rule_key` als Herkunft"), AC-21; Plan Task 4 „Files".
Beleg: `application/models.py:336-379` — `Comment` hat `artifact`, `author` (nullable ✓), `text`,
`resolved`, `resolved_by`, `resolved_at` und keinen Herkunfts-Schlüssel. Task 4 listet als
Modelländerung nur `Artifact.manual_overrides` und „Migration `<nächste>`" — `Comment` liegt in
der App `application` (eigenes `migrations/`-Verzeichnis), nicht in `persistence`. Außerdem braucht
die Doppel-Kommentar-Sperre aus §3 („nicht doppelt, solange der vorherige offen ist") einen Zugriff
auf (`artifact`, `rule_key`, `resolved=False`); der vorhandene Index ist
`idx_comment_artifact_ts` (`:377`).
Fix: `Comment.rule_key` (nullable, indiziert zusammen mit `artifact`/`resolved`) plus Migration in
`backend/application/migrations/` in die Files-Liste von Task 4 aufnehmen; AC-21 bleibt damit
prüfbar.

**N-05 — „Mandanten-Admin" ist nicht an den vorhandenen Gate gebunden — die Route trägt keinen
Workspace, und genau dort kippt `has_role("admin")`**
Dimension: Risiken (Rechteausweitung) / Machbarkeit.
Stelle: Spec §3 „Wer darf schreiben", §6.2 Fehlerpfade, Plan Global Constraints + Task 3/10.
Beleg: Die sanktionierte Paved Road existiert und beschreibt exakt diese Falle:
`auth_tenancy/admin_gates.py:58-72` — `is_tenant_admin(ctx)` („a merely workspace-scoped `admin`
role does NOT pass"), mit der Warnung „on a URL with no `workspace_id` in scope
`has_role('admin')` resolves from the tenant-wide UNION of the caller's workspace roles, so a
caller who is merely admin of ONE workspace would otherwise read or change another
tenant's/workspace's configuration" (Audit-Befund AUD-013: derselbe Name, zwei Bedeutungen, war ein
echter Bug). `/api/v1/reaction-rules/` (Spec §6.7) trägt keinen Workspace im Pfad — ein
naheliegendes `ctx.has_role("admin")` reproduziert damit genau die Eskalation aus M-05.
Fix: In Spec §6.2 und Plan Task 3/10 den Gate namentlich festlegen: mandantenweite Regel
(`workspace = NULL`) ⇒ `auth_tenancy.admin_gates.is_tenant_admin(ctx)` (strikte Variante, **nicht**
`is_admin_or_tenant_admin`); Workspace-Regel ⇒ `admin`-Rolle mit genau diesem `workspace_id` im
Scope. Regel `security-paved-roads.md`: Eigenbau ist hier ein Review-Befund, kein Spielraum.

**N-06 — Die Form des Warn-Envelope ist zweideutig: additive Schlüssel oder neue Hülle entscheidet
über einen Bruch aller Schreibantworten**
Dimension: Interface Contracts / Konsistenz.
Stelle: Spec §6.4 („Umsetzung als eigene Antwort-**Hülle** je Schreibaktion mit `@extend_schema`,
nicht als Feld der Entity-Serializer"), AC-18, Plan Task 8.
Logik: Zwei Lesarten mit entgegengesetzten Folgen. (a) Zusätzlicher Top-Level-Schlüssel neben den
Entity-Feldern = additiv, bestehende Clients und Tests bleiben grün — widerspricht aber wörtlich
„nicht als Feld der Entity-Serializer". (b) Echte Hülle (`{"item": {...}, "warnings": [...]}`) =
jede Create-/Update-/Transition-Antwort der 13 Typen ändert ihre Form; Frontend-Zugriffe und jeder
REST-Test, der `response.data["id"]` liest, brechen. AC-18 prüft nur „kein `warnings` in GET" und
„im Schema dokumentiert" und entscheidet die Frage nicht.
Fix: In §6.4 eine der beiden Formen wörtlich festlegen. Empfehlung: additiver Top-Level-Schlüssel
`warnings`, nur vorhanden wenn nicht leer, über eine eigene Response-Serializer-Klasse je
Schreibaktion dokumentiert (write-only bleibt erfüllt, kein Bruch); AC-18 um „Antwortform der
Entität bleibt im Übrigen unverändert" ergänzen.

### Minor

- **n-01 — Zwei Auflöser für `freeze_on_enter` in einer Datei (Drift-Risiko).** Spec §4.3 lässt
  `is_frozen` bewusst unangetastet (Begründung trägt: eine Erweiterung würde die Schreib-Gates
  weiterer Typen neu einschränken) und stellt `is_released` daneben. Beide lesen dann
  `state_reader.current_states` → `get_workflow_json` → `get_state_meta` und beide müssen den
  APP-002-Vertrag halten. Billiger und drift-frei: `is_released` als Primitive, und
  `is_frozen(artifact)` = `is_released(artifact) if artifact_type in _SUPPORTED_TYPES else None`
  (`artifact_freeze.py:22`, `:77-79`) — das Verhalten der drei Aufrufer bleibt byte-gleich, der
  Fail-Closed-Pfad existiert nur einmal. In §4.3 so festhalten.
- **n-02 — Welche Hüllen-Schlüssel in den Payload gehen, ist offen.**
  `_capture_artifact_envelope` liefert *drei* Maps: Header (`custom_fields`, `artifact_parent_id`,
  `sort_key`), `lifecycle_status` und System (`owner`, `reporter`, `priority`, `stakeholder`).
  Spec §7.3 und Plan Task 1 nennen nur `custom_fields`/`owner`/`reporter`/`priority`. Ob
  `stakeholder`, `parent`, `sort_key`, `lifecycle_status` mitkommen, entscheidet über vier weitere
  Diff-Zeilen je Typ. Festlegen (Empfehlung: `stakeholder` ja — Inhalt; `sort_key`/`lifecycle` nein
  — Buchhaltung, mit der Document-Begründung zu `frozen_at`/`frozen_fields`,
  `artifact_diff_service.py:151-159`). Zweitens: die Funktion ist batched (`uuids, tenant_id`),
  `snapshot_fields(entity, item_type)` ist pro Entity und heute abfragefrei — die Umstellung kostet
  zwei zusätzliche Queries pro Schreibvorgang. Eine Einzel-Artefakt-Variante (eine Query) in §7.3
  vorsehen.
- **n-03 — Dritter Payload-Bauer nicht genannt.** Neben `snapshot_fields` und
  `icd_manager._record_artifact_revision` patcht `document_service.py:172-176` den Payload selbst
  (`payload["custom_fields"] = coerce_custom_fields(getattr(document.artifact, "custom_fields",
  None))`). Nach der Zentralisierung ist die Zeile redundant *und* semantisch abweichend
  (`coerce_custom_fields`). Task 1 Files ergänzen und entscheiden, welche Normalisierung gilt.
- **n-04 — Falsche Verallgemeinerung in §4.3.** „Im direkten Schreibweg: das Item ist ohnehin vom
  Freeze-Gate des Services gesperrt" gilt nur für Requirement/ArchitectureElement (die einzigen
  `_SUPPORTED_TYPES` von `is_frozen`) und für Document/TestPlan mit eigener Release-Logik. Für
  Risk, Issue, TestCase, Adr, … gibt es kein solches Gate — der Write läuft, und *nur* das
  ausdrückliche Überspringen der `set_value`-Regeln (das §4.3 ebenfalls sagt) hält Entscheidung 1.
  Den Halbsatz streichen oder auf die vier Typen einschränken; sonst liest ihn der Umsetzer als
  „hier ist nichts zu tun". Auch: `is_released(artifact)` nimmt die Artifact-Hülle, die Engine hat
  laut §6.3 ein `entity` — die Umrechnung (`entity.artifact`) gehört in §4.3.
- **n-05 — Beat-Eintrag fehlt in den Files.** Der Sweeper `application.sweep_reaction_jobs` (§4.4)
  braucht einen Eintrag in `CELERY_BEAT_SCHEDULE` (`reqogniloom/settings.py:1884 ff.`, Muster
  `dispatch-outbox-events` mit `timedelta(seconds=5)`); Task 9 listet `settings.py` nicht
  (Task 4 listet „Settings" nur für Flag und Budgets). Kein Gate bricht dadurch
  (`test_issue_2295_beat_liveness.py` prüft nur die *Abwesenheit* des Heartbeat-Tasks), aber ohne
  Eintrag läuft der Sweeper nie.
- **n-06 — Link-Hook muss die Batch-Pfade mitnehmen.** `traceability/services.py` schreibt Links
  über `create_trace_link` (`:216`), `update_trace_link` (`:305`), `delete_trace_link` (`:321`),
  `batch_create_trace_links` (`:329`) und `batch_delete_trace_links` (`:346`). Task 9 nennt nur
  „Hook `register_link_hook`" — die beiden Batch-Funktionen sind sonst ein stiller Umweg um die
  Aggregations-Aktualisierung (AC-11). Alle fünf in Task 9 benennen.
- **n-07 — Zwei Mechanismen für dieselbe Workflow-Prüfung.** Spec §4.8 sagt, workspace-spezifische
  Zustandsprobleme werden „bei Abfrage berechnet (kein veralteter Zustand)"; Plan Task 11 listet
  zusätzlich den „Workflow-Definition-Änderungspfad (`workflow/services.py`/`definition_store`,
  Aufruf per Hook)". Wenn bei Abfrage gerechnet wird, ist der Hook überflüssig (und ein weiterer
  Layer-1-Eingriff). Eines von beidem streichen.
- **n-08 — Fehlercode-Ausrichtung hängt an §14 Frage 1.** §3 vergibt für „nicht überschreibbar"
  den neuen Code `RULE_COMPUTED_READONLY`, §14 Frage 1 empfiehlt zugleich, „nicht überschreibbar"
  auf `editable="automation"` *abzubilden* (also dessen vorhandene Ablehnung zu nutzen). Beides
  zusammen ergibt zwei Fehlerformen für denselben Fall. Nach der User-Entscheidung in §3
  nachziehen (kein Befund gegen die offene Frage selbst).
- **n-09 — Kleinere Vertrags- und Verweisfehler.** (a) §3 verweist für `error` auf „5.3" — der
  Abschnitt existiert nicht, gemeint ist 4.8. (b) Spec §4.1 nennt „Plan Task 5a", der Plan hat
  Task 5. (c) §6.3 typisiert `warnings: list[Warning]`, ohne `Warning` zu definieren — der Name
  überschreibt zudem das Python-Builtin; Plan Task 4 schreibt `list[dict]`. Auf eine benannte Form
  (`RuleWarning`, Felder `code/detail/rule`) vereinheitlichen. (d) §6.5 deklariert
  `class ReactionJob(TenantScopedModel)` unter der Überschrift
  `application/reaction_rules/jobs.py`, während `ReactionRule` nach §6.2 in
  `persistence/models/__init__.py` lebt; ein Django-Modell in einem Unterpaket wird ohne expliziten
  `app_label` und Import im `models`-Modul nicht registriert (Präzedenz für „Modell in
  `application`": `application/models.py`). Ablageort für beide Modelle festlegen — Gate ist
  `test_models_package_surface.py`.
- **n-10 — `Risk.severity` nullable: die Leseseite ist nicht inventarisiert.** Task 12 listet die
  Schreib-/Vertragsseite vollständig, aber `severity` wird an 115 Stellen in 51 Dateien gelesen
  (u. a. `change_impact_engine.py`, `audit_service.py`, `issue_service.py`, Export-/Roundtrip-Tests,
  SE-Metriken). Einen Leseseiten-Abgleich („leere Severity" = welche Sortierung, welcher
  Export-Wert, welches Gate-Verhalten) als Step in Task 12 aufnehmen. Kleiner Zusatz zu Task 1
  Step 1: `payload["priority"]` darf legitim `None` sein — auf Schlüssel-Anwesenheit prüfen, nicht
  auf einen Wert.

### Info

- **i-01** Die Überarbeitung ist substanziell und in der Sache sauber: 11 der 15 major-Befunde sind
  vollständig geschlossen, zwei abgewandelt mit tragfähiger Begründung (M-04, M-14), M-01/M-02/M-09
  mit benennbaren Resten, nur M-12 zielt auf die falsche Code-Struktur. Die neuen Abschnitte §6
  (Interface Contracts) und §12 (AC-01…AC-21) machen das Dokument erstmals gegen Code prüfbar — die
  obigen Befunde sind überwiegend Nebenwirkungen dieser neuen Präzision, nicht Rückschritte.
- **i-02** Der Vertragsbruch #1707, die Beispielregeln, Diagram/WorkItem/MainGoal, Goal-Overrides,
  Budgetwerte, Notschalter, Kommentar ohne Autor, `severity` nullable und die REQ-IDs stehen als
  Fragen 1–9 in §14 beim User und wurden auftragsgemäß nicht als Befund gewertet. Hinweis für die
  Vorlage: Frage 1 und Frage 8 sind Voraussetzungen für Task 12, Frage 3 für Task 1 — ohne Antwort
  sind diese beiden Tasks nicht startbar.

## 8. Nächster Schritt (Iteration 2)

CHANGES_REQUESTED. Vor dem Start blockierend: **N-01** (Task 1), **N-02** (Task 5), **N-04**
(Task 4), **N-05** (Task 3/10) und **N-06** (Task 8) — jeweils eine konkrete Datei/Struktur, der
Aufwand ist klein. **N-03** vor Task 9. Alle 10 minor-Befunde sind redaktionell oder einzeilige
Files-Ergänzungen und können in einem Durchgang mit den majors abgeräumt werden. Danach ist aus
Reviewersicht nur noch die Beantwortung von Spec §14 offen; die Spec ist dann
`APPROVED`-fähig und der Pfad ist `quality_pipelines.concept-driven-dev`
(specify → review → **approve** → plan).
