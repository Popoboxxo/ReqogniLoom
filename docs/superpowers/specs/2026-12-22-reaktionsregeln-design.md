# Reaktionsregeln: auf Attributänderungen und Statuswechsel reagieren — Spec

> Status: Entwurf (überarbeitet 2026-12-22 nach Review `2026-12-22-reaktionsregeln-review.md`; Iteration 2 (N-01…N-06) und User-Antworten eingearbeitet; noch nicht APPROVED, offen nur die REQ-ID-Vergabe, Abschnitt 14)
>
> Entscheidungsquelle für E-1…E-5: `docs/audit/2026-12-22-attribut-konfiguration.md` §8.
> Dieses Dokument ist in sich geschlossen: es gibt keine Nachträge, die anderen Abschnitten „vorgehen“.

## 1. Problem / Ziel / Nicht-Ziele

### 1.1 Problem

Prozessregeln sollen ohne neues Release konfigurierbar sein. Beispiele des Users:

1. Attribut `a` wird geändert: `b` und `x` werden berechnet.
2. Der Workflow geht weiter und ein Attribut ist leer: Kommentar am Artefakt oder Warnung.
3. Attribut `c` wird geändert: verbundene Items werden neu berechnet.

Dazu verlangt: Loop-Erkennung und Batch-Job-Verwaltung.

### 1.2 Ziele

- Regel = Auslöser + Bedingung + Aktion, per UI anlegbar.
- Gleiches Verhalten über UI, REST und MCP.
- Berechnete Attribute als generisches Feature. Erster Anwendungsfall: `Risk.severity`, berechnet **und** manuell überschreibbar (E-5).

### 1.3 Nicht-Ziele (v1)

- Kein Skript, keine Sandbox (Ansatz B verworfen).
- Keine selbst definierbaren zeitgesteuerten Auslöser, keine selbst definierbaren Auslöser auf Link-Anlegen/-Löschen (Link-Änderungen lösen nur die automatische Aggregations-Aktualisierung aus, siehe 4.4).
- Keine ausgehenden HTTP-Aktionen (dafür gibt es Webhooks).
- Kein Regel-Import/-Export.
- Keine Zustandskategorien: `transition` wählt Zielzustände nach Namen.
- Import (CSV, ReqIF), Attribut-Migration und Baseline-Rollback führen keine Regeln aus (Entscheidung 2, Abschnitt 13).

### 1.4 Anti-Ziele (dann gilt das Feature als gescheitert)

- Ein Wert ändert sich und niemand kann sehen, welche Regel das war.
- Ein **produktiver** Schreibweg umgeht die Regeln still. „Produktiv“ = jeder Pfad, der Kern- oder `custom_fields` eines Artefakts schreibt. Jeder Pfad ist entweder angeschlossen oder steht in der dokumentierten Ausnahmeliste (4.1).
- Eine Regel ändert freigegebene Stände unbemerkt.

### 1.5 Betroffene Subsysteme

`application/` (Engine, Services), `persistence/` (Modelle, Migrationen), `workflow/` und `traceability/` (Hooks), `attribute_definitions/` (Severity), `rest_api/`, `mcp_server/`, `baseline/state_capture.py` (gemeinsame Feldquelle), Frontend Einstellungen und Artefakt-Editoren.

## 2. Ansätze (ADR-035)

| | Ansatz | Plus | Minus |
|---|---|---|---|
| **A (gewählt)** | Deklarative Regeln mit fester Aktionsliste und Ausdruckssprache | sicher, Zyklen vorab prüfbar, UI mit IntelliSense | nur was die Aktionsliste kann |
| B | Skript in Sandbox (z. B. Starlark) | fast alles möglich | Zyklen erst zur Laufzeit, Sandbox-Risiko |
| C | A, Skript später als Aktion | ausbaubar | mehr Entwurfsaufwand jetzt |

Der User hat A gewählt. Weitere Entscheidungen (explizite Engine statt Django-Signalen; Hook-Registrierung statt Layer-Import) werden in `docs/se/ADR/ADR-035_reaktionsregeln.md` mit Kontext, Alternativen (mind. 2) und Konsequenzen festgehalten; Frontmatter `affected_reqs` füllt `requirements` nach (offen, siehe Abschnitt 14).

## 3. Modell

**ReactionRule** (mandantenbezogen, Row-Level-Security): `key`, Name, aktiv, Artefakttyp, Geltung (`workspace` gesetzt oder `NULL` = mandantenweit), Reihenfolge, Auslöser, Bedingung (optional), Aktionen, Matrizen, Version, `error` (nur strukturelle Fehler, siehe 4.8). Ablageort: `ReactionRule` und `ReactionJob` liegen in `persistence/models/__init__.py` (Gate `test_models_package_surface.py`), nicht im Unterpaket `reaction_rules/`; `jobs.py` importiert sie nur.

**Geltung und Wirkung.** Das *effektive Regelset* für (Workspace, Typ) ist: alle aktiven mandantenweiten Regeln, bei denen keine Workspace-Regel mit gleichem `key` existiert, plus alle aktiven Workspace-Regeln. Die Workspace-Regel ersetzt die mandantenweite also vollständig.

**Wer darf schreiben (M-05).** Mandantenweite Regeln (`workspace = NULL`) darf nur ein Mandanten-Admin anlegen, ändern, löschen oder aktivieren. Workspace-Regeln darf nur ein Admin genau dieses Workspace schreiben. Ein Workspace-Admin darf keine mandantenweite Regel anlegen, auch nicht indirekt (Update, das `workspace` auf `NULL` setzt, wird abgelehnt). Lesen: Admin und Editor des Workspace.

**Gate (N-05, Paved Road `security-paved-roads.md`, kein Eigenbau).** Mandantenweite Regel (`workspace = NULL`) ⇒ `auth_tenancy.admin_gates.is_tenant_admin(ctx)` (strikte Variante; **nicht** `is_admin_or_tenant_admin`, **nicht** `ctx.has_role("admin")`: auf `/api/v1/reaction-rules/` steht kein `workspace_id` im Pfad, dort löst `has_role("admin")` über die Vereinigung aller Workspace-Rollen auf — AUD-013). Workspace-Regel ⇒ `admin`-Rolle mit genau diesem `workspace_id` im Scope.

**Eindeutigkeit (M-06).** Ein Attribut ist Ziel höchstens einer aktiven `set_value`-Regel **im effektiven Regelset** je Typ und Workspace. Die Prüfung läuft über `effective_rules` und `key`, nicht über Zeilen: Eine Workspace-Regel, die eine mandantenweite gleichen `key` ersetzt, ist erlaubt; eine zweite aktive `set_value`-Regel auf dasselbe Attribut mit anderem `key` wird abgelehnt.

**Auslöser**
- `attributes_changed`: Liste von Attributen. Gilt auch beim Anlegen.
- `transition`: Liste von Zielzuständen (nach Namen, mehrere möglich), optional Ausgangszustände.

**Bedingung:** boolescher Ausdruck über Attribute des Items.

**Aktionen**

| Aktion | Erlaubt bei Auslöser | Zeitpunkt | Wirkung |
|---|---|---|---|
| `set_value(attribut, ausdruck, überschreibbar)` | nur `attributes_changed` | im Speichern | Wert setzen |
| `warn(text)` | beide | im Speichern/Wechsel | Warnung in Antwort und UI |
| `block(text)` | beide | im Speichern/Wechsel | Abbruch mit Regelname und Text, nichts wird gespeichert |
| `add_comment(text)` | beide | in derselben Transaktion | Kommentar am Artefakt |
| `recompute_linked(linktyp, richtung, zieltyp)` | nur `attributes_changed` | danach, Batch-Job | die `set_value`-Regeln der verbundenen Items neu ausführen |

Warnen oder Sperren wird je Regel gewählt. Eine Regel mit `linked(...)`-Aggregation braucht kein `recompute_linked`, siehe 4.4.

`add_comment`: Ein Kommentar derselben Regel zum selben Item wird nicht doppelt angelegt, solange der vorherige offen ist. Die Kommentar-Autorität ist der Regel-Pfad (siehe 4.7), nicht der Benutzer.

**Berechnete Attribute**
- Nicht überschreibbar: schreibgeschützt in UI; ein abweichender Wert über REST/MCP wird abgelehnt. Fehlerform (n-08): die vorhandene Ablehnung von `editable="automation"` ist die einzige Form; „nicht überschreibbar“ bildet auf `editable="automation"` ab, ein eigener Code `RULE_COMPUTED_READONLY` entfällt (AC-07 prüft die vorhandene Fehlerform).
- Überschreibbar: ein manueller Wert bleibt bestehen, das Item merkt sich Herkunft `manual` in `Artifact.manual_overrides`; „Zurück auf berechnet“ hebt das auf. Für Goal/MainGoal (neues Artifact je Version) wird `manual_overrides` beim Anlegen einer neuen Version in die neue Version übernommen (`goal_service.create_version`). (Entscheidung 7, §13.)
- Regel- oder Matrixänderung lässt berechnete Werte nicht automatisch neu laufen. Die UI bietet nach jeder Regel-/Matrixänderung „Regeln jetzt nachrechnen“ an (4.6).

**Freigegeben (Definition, einzige).** Ein Item gilt als *freigegeben*, wenn sein aktueller Workflow-Zustand `state_meta.freeze_on_enter` trägt. Die Prüfung geschieht über `application/artifact_freeze.py` (4.3), nicht über eine eigene Zustandslogik. `is_released` nimmt die Artifact-Hülle; die Engine hat eine Entity und übergibt `entity.artifact`.

## 4. Verhalten

### 4.1 Ausführung und Schreibwege

**Eine Engine, explizit aufgerufen**, innerhalb derselben Transaktion des Schreibvorgangs. Django-Signale sind verworfen (unsichtbar, ohne Benutzerkontext).

Die Prämisse „es gibt keinen gemeinsamen Schreibweg“ stimmt nur teilweise: `application/artifact_fields_update.py:update_artifact_fields` ist ein gemeinsamer Seam für „Felder eines Artefakts ändern“ (Guard, Validierung, Item-Recht, optimistische Sperre, Freeze-Gate, Gateway-Write); `ArtifactService.update_artifact(..., custom_fields=...)` schreibt `custom_fields` für jeden Typ; `capture_update` (ADR-032) läuft über den Seam. Daneben gibt es typisierte Services.

Daraus folgt:

- Die Engine wird an **vier** Stellen angeschlossen: (a) die 13 typisierten Create/Update-Services, (b) `update_artifact_fields` und `ArtifactService.create_artifact/update_artifact`, (c) `workflow.services.transition/outdate/reactivate` per Hook, (d) der **Löschpfad** `ArtifactService.delete_artifact` plus die typeigenen `delete`-Methoden (z. B. `stakeholder_need_service`, `glossary_service`): Er reiht die Aggregations-Neuberechnung als Job **vor** dem Löschen ein; die Zielmenge wird aus den Links bestimmt, solange sie noch existieren (beim Löschen verschwinden `TraceLink`-Zeilen per DB-Cascade, nicht über `delete_trace_link`).
- Ruft ein typisierter Service intern (b) auf, läuft die Engine genau einmal: ein Re-Entrancy-Schutz (Kontext-Variable je Artefakt und Transaktion) unterdrückt den zweiten Lauf.
- **Schreibweg-Inventar (Pflichtartefakt, Plan Task 5).** Alle produktiven Schreiber von Kern-/`custom_fields` werden aufgelistet (Grep-Basis: `gateway.write`, `update_artifact`, `update_artifact_fields`, Importer, ReqIF, Suggestion-Apply, AI-Ableitung, Clone/Transfer, `bulk_update_service`). Je Pfad: *angeschlossen* oder *dokumentierte Ausnahme*. Die Ausnahmeliste ist eine Test-Fixture (Muster `entity_surface_matrix.REST_ONLY_BY_DESIGN`); ein nicht gelisteter, nicht angeschlossener Schreiber lässt den Vertragstest scheitern.
- Ausnahmen v1 (aus Entscheidung 2 und Baseline-Verhalten): CSV-Import, ReqIF-Import, Attribut-Migration, Baseline-Rollback. Massenänderung (`bulk_update_service`) führt Regeln wie normale Schreibvorgänge aus (`block` trifft nur das betroffene Item).
- Der Vertragstest leitet seine erwartete Menge von der **Schreibseite** ab: `TOOL_REST_TWINS` (MCP-Tool → `(METHOD, path)`) und `REST_WRITE_ONLY_BY_DESIGN` aus `mcp_server/tests/entity_surface_matrix.py` plus die OPEN-Baseline-JSON — dieselbe Quelle wie der Schreib-Ratchet `test_rest_write_surface_parity.py`. `REST_ONLY_BY_DESIGN`/`MCP_ONLY_BY_DESIGN`/`ENTITY_SPECS` betreffen die Lesbarkeit je Pfad und taugen nicht. Typen ohne MCP-Schreibtool werden als erwartete Skip-Menge geführt, nicht als Fehler. Bewusste Querabhängigkeit: der Test liegt in `rest_api/tests/` und importiert aus `mcp_server/tests/` (beides Packages).

**Reihenfolge.** `attributes_changed`-Regeln laufen in Abhängigkeitsreihenfolge, `transition`-Regeln in der eingestellten Reihenfolge. Berechnete Werte landen in derselben Version wie die auslösende Änderung; die Historie nennt die Regel.

**Probelauf.** `apply_on_write(..., dry_run=True)` und `apply_on_transition(..., dry_run=True)` berechnen `RuleOutcome` ohne zu persistieren. Die Engine selbst schreibt nichts: sie liefert `RuleOutcome.changes`; der Aufrufer persistiert über das Gateway. Das macht Unit-Tests DB-frei.

### 4.2 Loop-Erkennung

1. **Beim Speichern der Regel (statisch).** Der Abhängigkeitsgraph hat Knoten `(item_type, field)`. Kanten: gelesenes Feld → gesetztes Feld derselben Regel; für jede `linked(linktyp, richtung)`-Aggregation zusätzlich Kanten von jedem gelesenen Feld jedes über Linktyp und Richtung erreichbaren Zieltyps (Obermenge aus `allowed_pairs` des Linktyps) zum gesetzten Feld; `recompute_linked` ergänzt Kanten zu den `set_value`-Zielen des Zieltyps. Damit sind typübergreifende Zyklen (`Requirement.a → Risk.b → Requirement.a`) sichtbar. Die Obermenge kann Fehlalarme erzeugen; ein Zyklus lehnt die Regel ab und zeigt den Weg an.
2. **Zur Laufzeit** (über Items hinweg, statisch nicht entscheidbar): `loop_detected` nur, wenn (Item, Regel) auf **demselben Pfad** erneut vorkommt; Rauten sind erlaubt, der spätere Lauf rechnet aus dem aktuellen Stand. Kettentiefe > 10 beendet den Zweig ebenfalls. Ein neuer Wert gleich dem alten stoppt die Kette. `loop_detected` wird sichtbar gemeldet: Flag am `ReactionJob`, Eintrag im Regelprotokoll, Hinweis in der Job-Liste. Es kappt nie still.

### 4.3 Freigegebene Items

Neue Funktion `application/artifact_freeze.py:is_released(artifact) -> FreezeInfo | None` mit Fail-Closed-Vertrag wie `is_frozen`:

- Sie deckt **alle** Artefakttypen der Engine ab (Typ→Modell-Zuordnung statt der heutigen Beschränkung auf Requirement/ArchitectureElement), liest `state_meta.freeze_on_enter` über `workflow.state_reader` und `get_workflow_json`.
- `is_released` ist die einzige Primitive; `is_frozen(artifact)` wird zu `is_released(artifact) if artifact_type in _SUPPORTED_TYPES else None`. Verhalten und Signatur von `is_frozen` und seinen drei Aufrufern (`artifact_fields_update`, `artifact_service`, `trace_link_service`) bleiben byte-gleich; der Fail-Closed-Pfad existiert nur einmal. Die Erweiterung auf weitere Typen gilt nur für `is_released`, damit deren Schreib-Gates nicht neu einschränken; Document, TestPlan, `workspace_lock_service`, `table_query_service` und `allocation_view_service` lösen `freeze_on_enter` heute jeweils selbst auf und bleiben dabei.
- Ein Lookup-Fehler wirft `ArtifactFreezeLookupError`. Die Engine fängt ihn **nur** an der Aufrufstelle, **überspringt** das Item, schreibt nie und meldet eine Warnung `RULE_FREEZE_LOOKUP_FAILED`. Nie „im Zweifel schreiben“.
- Ein freigegebenes Item wird von `set_value` und von Job-Neuberechnung nicht geändert. Im Job: übersprungen plus Kommentar „Neuberechnung nötig“. Im direkten Schreibweg: nur Requirement, ArchitectureElement, Document und TestPlan haben ein eigenes Freeze-/Release-Gate; für Risk, Issue, TestCase, Adr usw. läuft der Write. Für **alle** Typen gilt daher: `set_value`-Regeln werden bei freigegebenem Item ausdrücklich übersprungen (das hält Entscheidung 1).

### 4.4 Aggregationen und Jobs

**Aggregationen bleiben aktuell.** Regeln mit `linked(...)` rechnen auch neu, wenn ein gelesenes Feld eines verbundenen Items sich ändert, ein Link entsteht oder wegfällt, oder ein Item outdated, reaktiviert oder gelöscht wird (als Job). Seams: Link-Hook in `traceability` für **alle fünf** Link-Schreiber (`create_trace_link`, `update_trace_link`, `delete_trace_link`, `batch_create_trace_links`, `batch_delete_trace_links`); `outdate`/`reactivate` über den Transition-Hook; Löschen über den Löschpfad (4.1 d). `recompute_linked` bleibt für Regeln ohne Aggregation.

**ReactionJob:** Auslöser (Regel, Item, Benutzer), Status `queued|running|succeeded|partial|failed|cancelled`, Zähler gesamt/geändert/übersprungen/fehlgeschlagen, Fehler je Item, Flag `loop_detected`.

- **Start (m-02).** Die `ReactionJob`-Zeile wird **inline in der Transaktion** angelegt (Atomarität). Danach stößt `transaction.on_commit` den Celery-Task an (reine Latenz-Optimierung). Ein Beat-Sweeper (`application.sweep_reaction_jobs`, Eintrag in `CELERY_BEAT_SCHEDULE` in `reqogniloom/settings.py`, ≤ 5 s Takt, Muster `dispatch-outbox-events`) nimmt `queued`-Jobs, die kein Nudge erreicht hat. Latenz bis Start im Normalfall < 1 s, im Fehlerfall ≤ ca. 10 s.
- Zusammenfassen: ein wartender Job für dieselbe Regel und dasselbe Item wird nicht doppelt angelegt.
- Idempotent: gerechnet wird immer aus dem aktuellen Stand.
- Wiederholen der fehlgeschlagenen Items; Abbrechen: wartende Jobs sofort, **laufende** Jobs kooperativ (Abbruchprüfung je Item der Schleife). Löschen oder Deaktivieren einer Regel bricht deren wartende und laufende Jobs ab (`cancelled`).
- **Kaskadengrenze** (Schutz gegen Fan-out): höchstens 1000 Items je ausgelöster Kette, darüber `partial` mit Hinweis.
- **„Regeln jetzt nachrechnen“ ist von dieser Grenze getrennt (M-13).** `recompute_workspace` verarbeitet den Bestand in Blöcken (Standard 200 Items je Celery-Task) ohne Obergrenze, mit Fortschritt (`total`, `changed`, …) und Wiederaufnahme (ein abgebrochener oder fehlgeschlagener Lauf macht beim nächsten Start dort weiter, wo der letzte Block endete). Er läuft nie als Kette; jedes Item wird genau einmal gerechnet.
- Gleichzeitige Änderung: das Ziel-Item wird per Zeilensperre (`select_for_update`) gelesen und geschrieben. Unter der Sperre entsteht kein Versionskonflikt; es gibt daher keine Wiederholungsschleife für Versionskonflikte im Job. Ein Konflikt außerhalb der Sperre (Fremdschreiber ohne Sperre) wird bis zu dreimal wiederholt, dann Fehler am Item.

### 4.5 Ressourcenbudget (M-08)

Für den synchronen Schreibpfad gelten harte Grenzen je Regel und je Write:

| Grenze | Wert |
|---|---|
| Ausdruck | ≤ 512 Zeichen, Tiefe ≤ 8, ≤ 50 Terme (`filter_ast.DEFAULT_LIMITS`) |
| Aggregationen je Regel | ≤ 3 |
| Verbundene Zeilen je Aggregation | ≤ 500 |
| Datenbankabfragen der Engine je Write | ≤ 50 |

Überschreitung zur Laufzeit: kein Wert gesetzt, Warnung `RULE_BUDGET_EXCEEDED`, Eintrag im Regelprotokoll, Write läuft weiter. Überschreitung der statischen Grenzen (Aggregationen, Länge, Tiefe) lehnt die Regel beim Speichern ab. Die Werte sind Defaults, über Settings änderbar (Entscheidung 7, §13).

### 4.6 Nachrechnen, Import, Notschalter

- Import, ReqIF, Attribut-Migration führen keine Regeln aus. Das Import-Ergebnis weist darauf hin und bietet „Regeln jetzt nachrechnen“ an (Job, 4.4).
- **Notschalter (m-19).** Eine Setting-Flag `REACTION_RULES_ENABLED` (Default an) schaltet die gesamte Engine ab. Aus = Engine ruft nichts auf; jeder Schreibvorgang läuft wie vor dem Feature. Das Abschalten und jedes Überspringen wegen des Flags wird einmal pro Prozessstart und je Job im Log und im Regelprotokoll sichtbar (Warnstufe). Fehler beim Lesen der Regeln: fail-open (Write läuft, Warnung `RULE_LOOKUP_FAILED`).

### 4.7 Kommentar-Autorität (m-08)

`add_comment` und „Neuberechnung nötig“ schreiben über einen eigenen System-Pfad `CommentService.create_system_comment(artifact_id, text, rule_key, ctx)`: nicht über `create_comment` (das einen aktiven User mit Workspace-Berechtigung verlangt). Der Kommentar hat `author = NULL` und trägt `rule_key` als Herkunft. Dafür erhält `Comment` (App `application`, `application/models.py`) ein nullables Feld `rule_key` mit Index über (`artifact`, `rule_key`, `resolved`) und eine Migration in `backend/application/migrations/`; die Doppel-Kommentar-Sperre (3) nutzt diesen Index; er ist auch an freigegebenen und für den Auslöser unsichtbaren Items erlaubt. Der Pfad ist nur der Engine zugänglich (nicht über REST/MCP aufrufbar).

### 4.8 Attribut- und Workflow-Änderungen (M-10, M-11)

- **Attribut umbenannt/ausgeblendet/gelöscht, Attribut-Migration.** `attribute_definition_service` und `attribute_migration_service` rufen `reaction_rule_service.revalidate_for_attribute(ctx, item_type, name)`. Betroffene Regeln erhalten `error` (Text, welche Referenz fehlt). Zusätzlich wird lazy bei jeder Ausführung geprüft: fehlerhafte Regel → Warnung `RULE_INVALID` plus `error` gesetzt, Write läuft weiter.
- **Zustandsnamen.** Beim Speichern einer `transition`-Regel und bei jeder `validate`-Abfrage werden die Zielzustände gegen `workflow.services.get_workflow_json(workspace_id, item_type)` geprüft. Weil mandantenweite Regeln in Workspaces mit abweichenden Zustandsnamen wirkungslos wären, liefert `POST validate/` eine Liste `workspace_issues` (Workspace, fehlender Zustand); die UI zeigt sie an. Es gibt keinen stillen No-Op ohne Hinweis. Ein eigener Hook im Workflow-Definitionspfad entfällt (n-07: Berechnung bei Abfrage genügt). Strukturelle Fehler, die für alle Workspaces gelten, landen in `ReactionRule.error`; workspace-spezifische werden bei Abfrage berechnet (kein veralteter Zustand).

## 5. Ausdruckssprache

Erweiterung des CEL-Teilsatzes der Filtersprache (`application/filter_dialect.py`), der heute nur vergleicht:

- Arithmetik `+ - * /`, Vergleiche, `&& || !`
- `if(bedingung, a, b)`, `isEmpty(feld)`, `min`, `max`, `round`
- `matrix(name, zeile, spalte)` für Aufzählungen (Wahrscheinlichkeit × Auswirkung)
- Aggregation über Verbundene: `sum|count|min|max(linked("linktyp", "richtung").feld)`. Richtung: `outgoing` | `incoming` (wie MCP `cross_cutting`), Linktyp: Schlüssel aus `link_types/builtin.py` mit Bindestrich, z. B. `sum(linked("derives-from","incoming").cost)`.

Kein `eval`, geschlossener Parser, Längen- und Tiefenlimits (4.5). Aus jedem Ausdruck werden statisch die gelesenen Felder abgeleitet. Leere Eingaben ergeben ein leeres Ergebnis, außer die Funktion behandelt Leere. Fehler (Typ, Division durch 0) setzen keinen Wert, erzeugen eine Warnung und einen Protokolleintrag.

**Feldquelle.** Bekannte Felder und Funktionen für Parser und Editor-IntelliSense stammen aus der aufgelösten Attributdefinition (inkl. `kind == "extended"` und aller sichtbaren und ausgeblendeten Attribute) — nicht aus `filter_dialect.build_capabilities`, das erweiterte und unsichtbare Attribute bewusst auslässt. Es gibt dafür einen eigenen Builder `reaction_rules/capabilities.py`.

## 6. Interface Contracts

Alle Signaturen verbindlich; Pfade relativ zu `backend/`.

### 6.1 Ausdruck — `application/reaction_rules/expression.py`

```python
@dataclass(frozen=True)
class Expression:
    reads: frozenset[str]
    linked_reads: frozenset[tuple[str, str, str | None]]  # (link_type, direction, field)
    aggregations: int

def parse_expression(text: str, known_fields: Collection[str]) -> Expression   # raises FilterError
def evaluate(expr: Expression, values: Mapping[str, Any],
             linked: Callable[[str, str], list[Mapping[str, Any]]],
             matrices: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> Any     # raises EvaluationError
```

Fehlerpfade: `FilterError` (Codes wie `filter_ast`: `FILTER_UNKNOWN_FIELD`, `FILTER_LIMIT_EXCEEDED`, …, mit `position`); `EvaluationError` (Typ, Division durch 0, Budget).

### 6.2 Modell und Verwaltung — `persistence/models/__init__.py`, `application/reaction_rule_service.py`

```python
class ReactionRule(TenantScopedModel):
    workspace  # FK null = mandantenweit
    key, name, item_type, active, order
    trigger    # {"kind":"attributes_changed","fields":[...]} | {"kind":"transition","to":[...],"from":[...]}
    condition  # Text
    actions    # JSON-Liste
    matrices   # JSON
    version, error

def find_cycle(edges: Iterable[tuple[tuple[str, str], tuple[str, str]]]) -> list[tuple[str, str]] | None
    # Knoten (item_type, field)

class ReactionRuleService:
    def create(self, ctx, **fields) -> ReactionRule
    def update(self, ctx, rule_id, **fields) -> ReactionRule
    def delete(self, ctx, rule_id) -> None
    def list(self, ctx, *, workspace_id=None, item_type=None) -> list[ReactionRule]
    def effective_rules(self, ctx, workspace_id, item_type) -> list[ReactionRule]
    def revalidate_for_attribute(self, ctx, item_type, attribute) -> list[ReactionRule]
    def validate(self, ctx, payload) -> ValidationReport   # Fehler, Zyklus, workspace_issues
```

Fehlerpfade: `PermissionDeniedError` (Nicht-Admin; Workspace-Admin auf mandantenweite Regel; Gate laut §3: `is_tenant_admin(ctx)` bzw. Admin mit genau diesem `workspace_id`), `ValidationError` mit Code `RULE_CYCLE` (Meldung nennt den Weg), `RULE_DUPLICATE_TARGET`, `RULE_ACTION_NOT_ALLOWED` (z. B. `set_value` bei `transition`), `RULE_UNKNOWN_FIELD`. `ctx` setzt den Tenant-Kontext (RLS) wie alle Services.

### 6.3 Engine — `application/reaction_rules/engine.py`

```python
@dataclass
class RuleWarning: code: str; detail: str; rule: str | None
@dataclass
class RuleOutcome: changes: dict[str, Any]; warnings: list[RuleWarning]; comments: list[str]
class RuleBlocked(ValidationError): rule_name: str
def apply_on_write(ctx, entity, item_type, changed: set[str], explicit: set[str], *, dry_run: bool = False) -> RuleOutcome
def apply_on_transition(ctx, entity, item_type, from_state: str, to_state: str, *, dry_run: bool = False) -> RuleOutcome
def reset_override(ctx, entity, attribute: str) -> RuleOutcome
```

Die Engine persistiert nicht selbst; der Aufrufer schreibt `changes` über `ArtifactAttributeGateway` und legt die Kommentare an. `is_released` siehe 4.3. Fehlerpfade: `RuleBlocked` → HTTP 400 `RULE_BLOCKED` mit `rule_name`; `explicit`-Wert gegen nicht überschreibbares Attribut → vorhandene Ablehnung von `editable="automation"` (Fehlerform unverändert).

### 6.4 Warn-Envelope (M-09)

Benannte Form `RuleWarning`: `{"code": str, "detail": str, "rule": str | null}` — angeglichen an die bestehende Form (`code`, `detail`, z. B. Change-Impact). **Antwortform festgelegt (N-06):** `warnings` ist ein **additiver Top-Level-Schlüssel** neben den unveränderten Entity-Feldern, **nur vorhanden, wenn die Liste nicht leer ist**. Es gibt keine echte Hülle (`{"item":…}`); die Antwortform der Entität bleibt im Übrigen unverändert, bestehende Clients und Tests bleiben grün. Das Feld ist **write-only**: nur in Antworten von Create/Update/Transition (REST) und MCP-Schreibantworten, nie in GET. Dokumentiert über eine eigene Response-Serializer-Klasse je Schreibaktion mit `@extend_schema` (Entity-Serializer bleiben unberührt). Betroffen: Antwort-Serializer, OpenAPI (`test_schema_burndown_1388.py`), Frontend-Typen, MCP-Antwortform.

### 6.5 Jobs — `application/reaction_rules/jobs.py`

```python
class ReactionJob(TenantScopedModel):
    rule, source_artifact, triggered_by, status, total, changed, skipped, failed_count, errors, loop_detected, resume_cursor
def enqueue(ctx, rule, source_artifact_id) -> ReactionJob
def run(job_id) -> None                       # Celery-Task application.run_reaction_job
def retry_failed(ctx, job_id) -> ReactionJob
def cancel(ctx, job_id) -> ReactionJob
def recompute_workspace(ctx, workspace_id, item_type, *, resume_job_id=None) -> ReactionJob
```

### 6.6 Hooks

- `workflow.services.register_transition_hook(hook)` (für `transition`, `outdate`, `reactivate`), `traceability.services.register_link_hook(hook)`. Registrierung in `ApplicationConfig.ready()` (Präzedenz: `register_active_config_provider`).
- `artifact_version_service.snapshot_fields(entity, item_type)` liefert zusätzlich `custom_fields`, `owner`, `priority` (siehe 7).

### 6.7 REST / MCP

Unter `/api/v1/reaction-rules/`: CRUD, `POST validate/`, `POST {id}/dry-run/` mit `{item_id}` → `RuleOutcome`, `GET jobs/`, `GET log/` (Regelprotokoll: Regel, Item, Änderung, Fehler; aus dem Audit-Log), `POST jobs/{id}/retry|cancel/`, `POST recompute/`, `GET capabilities/?workspace_id=&item_type=` (Felder, Funktionen, Linktypen). MCP v1: nur `reaction_rule.list/get`. Probelauf zeigt nur, was der Aufrufer lesen darf.

## 7. Datenfluss

1. **Schreibvorgang** (UI/REST/MCP) → Service → Re-Entrancy-Schutz → `effective_rules` → Engine (Parser, Auswertung; `linked()` liest über die Graph-Abfrage mit Budget) → `RuleOutcome` → Service persistiert `changes` über das Gateway in **einer** Version (Historie nennt die Regel) → Kommentare über den System-Pfad → `ReactionJob`-Zeile in der Transaktion für Folgeaktionen → Antwort mit `warnings[]`.
2. **Commit** → `on_commit`-Nudge (oder Sweeper) → `run(job_id)` → je Ziel-Item Zeilensperre, Neuberechnung aus aktuellem Stand, Schreiben mit Regel-Autorität (Audit: Auslöser + Regel), Fortschritt am Job.
3. **Versionsstand (A-01, M-01, M-02).** `snapshot_fields` baut den Payload aus **derselben Feldquelle wie Baselines** (`baseline/state_capture.py`): die dortige Hüllen-Erfassung (`_capture_artifact_envelope`, Zeilen ~126–200 und `custom_fields` ab ~487) wird zu einer wiederverwendbaren öffentlichen Funktion extrahiert. Actor-FKs (`owner`, `reporter`) werden zu UUID-Strings abgeflacht (`ArtifactVersion.payload` ist JSON); `custom_fields` kommt aus `Artifact`/Gateway, nicht per `getattr` an der Entity (`owner`, `reporter`, `priority`, `custom_fields` liegen auf `Artifact`). **Payload-Schlüssel (n-02):** `custom_fields`, `owner`, `reporter`, `priority`, `stakeholder`; nicht `sort_key`, `lifecycle_status`, `artifact_parent_id` (Buchhaltung, wie `frozen_at`/`frozen_fields` bei Document). Die Hüllen-Funktion ist heute batched (`uuids, tenant_id`); es gibt eine Einzel-Artefakt-Variante mit einer Abfrage, damit ein Write nicht zwei Zusatzabfragen kostet. **Entity-Diff (N-01):** `artifact_diff_service._entity_to_snapshot` (`:393-412`, `getattr` am Entity, Leerstring bei `None`) wird auf dieselbe Hüllen-Quelle umgestellt; sonst rendern `custom_fields`/`owner`/`priority` in jedem Entity-Diff dauerhaft als leer. **Dritter Payload-Bauer (n-03):** `document_service.py:172-176` setzt `payload["custom_fields"]` selbst (`coerce_custom_fields`); nach der Zentralisierung entfällt die Zeile, die Normalisierung der zentralen Quelle gilt. `_ENTITY_FIELDS` (16 Typen: auch Diagram, WorkItem, MainGoal; die Attribut-Analyse nennt 13) wird von Diff **und** Snapshot geteilt: die Erweiterung ändert die Diff-Ausgabe. Akzeptierte, getestete Folge: ein Feld, das nur im neueren Snapshot steht, rendert beim Vergleich mit einem älteren Stand einmalig als `added` (alte Stände bleiben lückenhaft und müssen so angezeigt werden; Präzedenz `Icd.parameters_snapshot`). `icd_manager._record_artifact_revision` baut seinen Payload selbst und wird im Gleichschritt angepasst. Diagram, WorkItem und MainGoal werden in dieselbe Erweiterung aufgenommen (Entscheidung 6, §13).
4. **Risk.severity.** Die Regel ersetzt `score_to_severity` und `editable="automation"`, mit derselben Matrix. A-05 („nicht bewertet“) und A-04 (Abgleich; endet die automatische Neuberechnung) kommen davor bzw. zusammen mit. „Nicht bewertet“ → Severity leer; das erfordert `Risk.severity` nullable (Migration, Index `idx_risk_ws_severity` bleibt) — das ist Teil von Plan Task 12, inklusive Leseseiten-Abgleich (Severity wird an ca. 115 Stellen in 51 Dateien gelesen: Sortierung, Export-Wert, Gate-Verhalten bei leerer Severity). Vorhandene Werte bleiben (Entscheidung 3): Abweichung von der Matrix → `manual`, sonst berechnet. Abweichung ohne Begründungspflicht. Matrizen sind in v1 in der Regel-UI editierbar.

## 8. Oberfläche

- Tab „Regeln“ in Workspace- und Systemeinstellungen (System = mandantenweit): Liste, Editor mit IntelliSense (Felder, Funktionen, Linktypen), Zyklusprüfung, `workspace_issues`-Hinweise, **Probelauf** gegen ein gewähltes Item (zeigt Änderungen, speichert nichts), Regelprotokoll, Job-Liste (mit `loop_detected`-Markierung), „Regeln jetzt nachrechnen“.
- Berechnete Werte sind für jeden Leser des Ziel-Items sichtbar; der Regel-Editor weist darauf hin.
- Warnungen aus `warnings[]` in den Artefakt-Editoren; „Zurück auf berechnet“.
- i18n DE/EN, `data-testid`, Tastaturbedienung.

## 9. Bedrohungsmodell

1. **Gebaut wird:** von Admins gepflegte Regeln, die Artefakte automatisch ändern.
2. **Risiken:** Rechteausweitung (Regel ändert Items, die der Auslösende nicht sehen darf; Workspace-Admin schreibt mandantenweite Regel), Datenleck über Aggregation oder Warntext, Überlast durch Kaskaden und durch Einzel-Writes mit großen Aggregationen, massenhafte Fehländerung.
3. **Gegenmaßnahmen:**
   - Regeln nur für Workspace-Admins (Workspace-Regel, genau dieser Workspace) bzw. Mandanten-Admins (mandantenweit).
   - Folgeschreibvorgänge laufen mit Regel-Autorität, werden mit Auslöser und Regel auditiert und bleiben strikt im Mandanten und Workspace.
   - Texte sind statisch (keine Wert-Interpolation).
   - Grenzen aus 4.4 und 4.5 (Kettentiefe, Kaskadengrenze, Aggregations- und Query-Budget), Probelauf, Regel abschaltbar, globaler Notschalter.
   - **Akzeptiertes Restrisiko (keine Gegenmaßnahme):** Regeln rechnen über alle Items des Workspace, unabhängig vom Leser. Berechnete Werte (auch Aggregationen) sind für jeden Leser des Ziel-Items sichtbar; der Regel-Editor weist darauf hin. Der Probelauf zeigt nur, was der Aufrufer lesen darf.
4. **Konsequenz bei Versagen:** falsche Werte in vielen Artefakten. Rückweg über Versionshistorie, „Regeln jetzt nachrechnen“ und Notschalter.

## 10. Abhängigkeit

Die Versionshistorie erfasst `custom_fields` heute nur bei Document (Attribut-Analyse A-01). Ohne diesen Fix sind Regeländerungen nicht nachvollziehbar oder rückholbar. **A-01 kommt vor diesem Feature.**

## 11. Lieferschnitte

1. A-01 Versionierung (gemeinsame Feldquelle).
2. Ausdruckssprache, Regelmodell, Zyklusprüfung.
3. Engine mit `set_value`, `warn`, `block`, `add_comment`; berechnete Attribute; `is_released`.
4. Schreibweg-Inventar und Anschluss (a) Referenz-Typen, (b) übrige Typen und generische Seams, (c) Workflow, Warn-Envelope.
5. `recompute_linked`, Aggregations-Aktualisierung und Jobs.
6. REST, MCP-Lesen, Probelauf, Invalidierungs-Hooks.
7. Risk.severity als Regel (A-04/A-05).
8. UI (Liste/Editor, Probelauf/Jobs/Protokoll, Artefakt-Editor-Integration).

## 12. Akzeptanzkriterien

Jedes AC verweist auf Contract(s) aus Abschnitt 6.

- **AC-01** (6.6, 7.3) Given ein Requirement mit `custom_fields.x = "1"`, When `x` auf `"2"` geändert wird, Then enthält die neue `ArtifactVersion.payload` `custom_fields.x == "2"`, `owner` als UUID-String (nicht Objekt), `priority`. Gilt für alle Typen in `_ENTITY_FIELDS`.
- **AC-02** (6.1) Given `probability * impact` mit 3, 4, When ausgewertet, Then 12; `a + 1` mit `a=None` → `None`; `a / 0` → `EvaluationError`; Ausdruck mit 513 Zeichen → `FILTER_LIMIT_EXCEEDED`; mehr als 3 Aggregationen → Ablehnung beim Speichern.
- **AC-03** (6.2) Given Regeln `a→b` und `b→a`, When gespeichert, Then `RULE_CYCLE` mit Weg `a → b → a`. Given `Requirement.a → (linked) → Risk.b → (linked) → Requirement.a`, Then ebenfalls `RULE_CYCLE`.
- **AC-04** (6.2) Given Mandanten-Regel R und Workspace-Regel gleichen `key`, When `effective_rules`, Then nur die Workspace-Regel. Given zweite aktive `set_value`-Regel mit anderem `key` auf dasselbe Attribut, Then `RULE_DUPLICATE_TARGET`; der Override-Fall bleibt erlaubt.
- **AC-05** (6.2) Given Workspace-Admin von WS-A, When er eine mandantenweite Regel anlegt oder `workspace` auf `NULL` setzt, Then `PermissionDeniedError`; Mandanten-Admin darf; Admin von WS-A darf keine Regel in WS-B schreiben.
- **AC-06** (6.3) Given Regel „bei Änderung von `a` setze `b`“, When `a` geändert, Then `b` gesetzt in genau einer neuen Version und die Historie nennt die Regel.
- **AC-07** (6.3) Given nicht überschreibbares Attribut, When ein abweichender Wert über REST/MCP kommt, Then wird er mit der vorhandenen `editable="automation"`-Fehlerform abgelehnt. Given überschreibbar, Then bleibt der Wert, `manual_overrides` enthält das Feld; `reset_override` rechnet neu.
- **AC-08** (6.3, 6.4) Given `block`-Regel, When ein Write sie verletzt, Then HTTP 400 `RULE_BLOCKED` mit Regelname, DB unverändert; bei Massenänderung scheitert nur das betroffene Item. Given `warn`, Then erscheint eine Warnung `{code, detail, rule}` in `warnings`. Given `add_comment` zweimal ausgelöst, Then ein offener Kommentar.
- **AC-09** (4.1, 6.3) Given jeder produktive Schreibweg aus dem Inventar (Typ × REST/MCP × create/update/transition, abzüglich der erwarteten Skip-Menge), When eine `warn`/`block`-Regel gilt, Then wirkt sie; ein nicht gelisteter, nicht angeschlossener Schreiber lässt den Vertragstest scheitern.
- **AC-10** (4.3) Given ein Item in einem `freeze_on_enter`-Zustand, When `set_value` oder Job-Neuberechnung es träfe, Then unverändert; im Job `skipped` plus Kommentar „Neuberechnung nötig“. Given Lookup-Fehler, Then kein Schreiben und Warnung `RULE_FREEZE_LOOKUP_FAILED`.
- **AC-11** (4.4, 6.5) Given Aggregation `sum(...)`, When ein verbundenes Item sich ändert, ein Link entsteht/wegfällt oder ein Item outdated wird, Then rechnet ein Job neu und die Summe stimmt; parallele Quelländerungen → Endsumme stimmt.
- **AC-12** (4.2, 6.5) Given Raute A→B, A→C, B→D, C→D, Then kein `loop_detected`; Given echter Kreis, Then `loop_detected` am Job, im Protokoll und in der Job-Liste.
- **AC-13** (4.4) Given 1001 Items in einer Kette, Then `partial` mit Hinweis. Given `recompute_workspace` mit 3566 Items, Then `succeeded`, jedes Item genau einmal, Wiederaufnahme nach Abbruch setzt am Cursor fort.
- **AC-14** (4.4) Given doppeltes `enqueue` für dieselbe Regel und dasselbe Item, Then ein Job. Given Regel gelöscht, Then wartende und laufende Jobs `cancelled` (laufend: spätestens beim nächsten Item).
- **AC-15** (4.5) Given Aggregation mit mehr als 500 verbundenen Zeilen, Then kein Wert, Warnung `RULE_BUDGET_EXCEEDED`, Write erfolgreich; Performance-Test: Worst-Case-Write bleibt unter dem Query-Budget von 50.
- **AC-16** (4.8) Given Attribut, das eine Regel liest, wird umbenannt, Then Regel `error` gesetzt und Speichern von Items gelingt. Given mandantenweite `transition`-Regel mit Zustand, den WS-X nicht kennt, Then `validate` liefert `workspace_issues` für WS-X.
- **AC-17** (4.6) Given `REACTION_RULES_ENABLED=False`, Then kein Regelaufruf und ein sichtbarer Protokolleintrag. Given Import (CSV/ReqIF/Migration), Then keine Regel läuft und das Import-Ergebnis nennt „Regeln nicht ausgeführt“ mit Nachrechnen-Aktion.
- **AC-18** (6.4) Given GET auf eine Entität, Then kein Feld `warnings`; Given Create/Update/Transition ohne Warnung, Then kein Schlüssel `warnings`; mit Warnung, Then additiver Schlüssel `warnings`, im Schema dokumentiert (Schema-Gate grün). Die Antwortform der Entität bleibt im Übrigen unverändert (bestehende Tests lesen `response.data["id"]` weiterhin).
- **AC-19** (7.4) Given ausgelieferte Severity-Regel, Then dasselbe Ergebnis wie `Risk.score_to_severity` für alle Wahrscheinlichkeit×Auswirkung-Paare; Bestandswert ungleich Matrix bleibt und ist `manual`; „nicht bewertet“ → Severity leer.
- **AC-20** (6.7) Given Probelauf, Then nichts gespeichert und nur Werte, die der Aufrufer lesen darf.
- **AC-21** (4.7) Given `add_comment` an einem freigegebenen Item, Then entsteht ein Kommentar mit `author = NULL` und `rule_key`.

## 13. Entscheidungen des Users (2026-12-22, eingearbeitet)

1. **Freigegebene Items werden nicht geändert** (siehe 3, 4.3).
2. **Import, ReqIF und Attribut-Migration führen in v1 keine Regeln aus** (siehe 1.3, 4.6).
3. **Vorhandene Severity-Werte bleiben** (siehe 7.4).
4. **Vertrag #1707 wird bewusst gebrochen** (`Risk.severity` akzeptiert abweichende Client-Werte als `manual`); `Risk.severity` wird nullable („nicht bewertet“). Dokumentation in Release-Note und ADR-035. Für andere Regeln bildet „nicht überschreibbar“ auf `editable="automation"` ab (siehe 3).
5. **Keine Beispielregeln**; geliefert wird nur die Severity-Regel (E-2 entfällt).
6. **Versionierung erfasst alle 16 Typen** aus `_ENTITY_FIELDS` (inkl. Diagram, WorkItem, MainGoal).
7. **Technische Vorgaben wie empfohlen:** Budgetgrenzen als per Settings einstellbare Defaults (4.5), globaler Notschalter `REACTION_RULES_ENABLED` (4.6), Regel-Kommentare mit `author = NULL` und `rule_key` (4.7), `manual_overrides` wird in neue Goal/MainGoal-Versionen übernommen (3).

Dem Umsetzer überlassen: Tabellenlayout, Modulzuschnitt, genaue API-Pfade-Details (Abschnitt 6.7 ist verbindlich für Namen und Verben), Speicherort der Herkunft `manual` (Standard: `Artifact.manual_overrides`), Ablage der Matrizen.

## 14. Offene Fragen + Risiken

**Offene Punkte:** Keine User-Fragen mehr offen (alle Antworten stehen in §13). Offen nur: **REQ-IDs** für `affected_reqs` der ADR-035 — Zuteilung durch `requirements` (keine User-Frage). Danach ist die Spec `APPROVED`-fähig.

**Risiken**

- Hoher Änderungsdruck auf `views.py`/`requirement_service.py`: der Schreibweg-Anschluss ist in kleine Tasks geschnitten.
- Statische Zyklusprüfung ist eine Obermenge (Fehlalarme möglich), Laufzeit-Erkennung bleibt die Wahrheit.
- Alte Versionsstände bleiben lückenhaft; Diff zeigt einmalig `added`.
- Frühere Release-Gates: neue MCP-Tools, Feature-Katalog und Tool-/Präfix-Zähler (CI-Fallen im Plan).

## Trace-Anker: spec-id: SPEC-reaction-rules
