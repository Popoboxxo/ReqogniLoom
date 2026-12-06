# Wirkkettenanalyse für Change Requests

Kurzreferenz für Anwender und Integratoren. Sie beschreibt, was die strukturierte
Change-Impact-Analyse im Code dieses Repository-Stands tatsächlich tut: welcher
Lauf entsteht, was ein Finding ist, wer entscheiden darf, welcher Fehlercode
warum kommt und wo die Grenzen liegen.

> **Zweck:** Ein Change Request (CR) soll nicht nur begründen, *warum* er
> ändert, sondern belegen, *was* er ändert (Change Set) und *was davon
> betroffen* ist (Impact Set).
> **Stand:** 2026-11-28 · Branch `feat/change-artefakt-wirkketten` · PR #2120.
> **Quellen:** [`../superpowers/specs/2026-11-28-change-artefakt-wirkketten-design.md`](../superpowers/specs/2026-11-28-change-artefakt-wirkketten-design.md),
> [`../se/ADR/ADR-033_change_impact_analysis_als_artefakt.md`](../se/ADR/ADR-033_change_impact_analysis_als_artefakt.md),
> [`../superpowers/plans/2026-11-28-change-artefakt-wirkketten.md`](../superpowers/plans/2026-11-28-change-artefakt-wirkketten.md).
> **Abgrenzung:** Das ist keine Spezifikation. Verbindlich sind Spec und ADR;
> diese Seite beschreibt den gebauten Zustand und benennt die Abweichungen.

## 1. Zweck und Begriffe

| Begriff | Bedeutung | Speicherort |
|---|---|---|
| **Change Set** | Artefakte, die das CR **ändern will**, mit Aktion (`add`/`modify`/`remove`), Vorher-/Nachher-Zustand und Herkunft. | `ChangeRequestAffectedItem` |
| **Impact Set** | Artefakte, die **potenziell betroffen** sind, ohne selbst geändert zu werden. | `ChangeImpactFinding` |
| **Wirkkette** | Gerichteter Pfad vom Change-Set-Knoten zum Finding über Trace-/Allokations-/Zerlegungskanten, inklusive Link-Typen und Gewicht. | `ChangeImpactChain` |
| **Analyse-Lauf** | Ein auditierbarer Berechnungslauf mit Status, Algorithmusversion, Fingerprints und Zählern. | `ChangeImpactRun` |
| **Freigabe-Kontext** | Aggregierte Lesesicht für den Genehmiger in einem Aufruf. | `change_request.impact_context` |

Die Trennung ist bewusst hart: Ein Finding wird **nie** automatisch zum
Affected Item. Sonst wüchse das Change Set unkontrolliert und die
Vorher-/Nachher-Snapshots würden falsch. Der Mensch übernimmt ein Finding
bewusst per `adopt` (siehe §8.4).

## 2. Rollen und Schreibrechte

| Aktion | Viewer | Editor | Approver | Admin | Transport |
|---|---|---|---|---|---|
| `impact_context` / `impact_findings` / `impact_run` lesen | ✓ | ✓ | ✓ | ✓ | REST + MCP |
| `analyze_impact` starten | — | ✓ | ✓ | ✓ | REST + MCP |
| `force=true` (identischen Lauf erzwingen) | — | — | ✓ | ✓ | REST + MCP |
| Finding-/Ketten-Disposition setzen | — | — | ✓ | ✓ | **nur REST** |
| Finding ins Change Set übernehmen (`adopt`) | — | ✓ | ✓ | ✓ | REST + MCP |
| Truncation-Waiver setzen | — | — | ✓ | ✓ | **nur REST** |

**Human-only ist eine Authentisierungsaussage, kein Rollenlabel.** Disposition
und Waiver verlangen eine interaktive Bearer-Session
(`ctx.api_key_id is None`); ein „user"-API-Key oder Relay-Key wird mit
`PERMISSION_DENIED` abgewiesen. Der Truncation-Waiver verlangt zusätzlich eine
OTP-Session (`"otp" in ctx.amr`). Weil der MCP-Transport konstruktiv nur
API-Keys akzeptiert, bleiben diese drei Operationen dort außen vor (AC-27).
`adopt` ist die Ausnahme: es prüft nur Editor+ (`_assert_write`, **kein**
Human-Session-Gate) und ist deshalb über MCP als `change_request.adopt_finding`
verfügbar.

Die Oberfläche (`frontend/src/components/ChangeRequests/ChangeRequestDetailView.tsx`)
spiegelt dieselbe Matrix über `useHasRole`: `canAnalyze`/`canAdopt` =
Editor/Admin, `canDispose`/`canForce` = Approver/Admin, Viewer read-only.
Deaktivierte Controls bleiben sichtbar und nennen den Grund. **Nuance:** Die
RBAC-Matrix des Servers gibt dem Approver Schreibrecht („Approver = Editor +
Approval"), die UI-Schranken `canAnalyze`/`canAdopt` verlangen aber die Rolle
`editor` (`admin` schließt ein). Ein Nutzer, der **nur** `approver` hält, darf
Analyse und Adopt per REST/MCP ausführen, sieht die Buttons in der
Detailansicht aber nicht – das ist die im Plan S6.4 festgelegte UI-Enge, keine
Serverlücke.

## 3. Der `extended`-Gate

Das Preset-Feature `structured_change_impact` ist `false` in `minimal` und
`standard`, `true` in `extended`. Nur im `extended`-Rigor wird die Analyse zur
Pflicht; `minimal` und `standard` bleiben unverändert nutzbar und zeigen keinen
automatischen Hinweis (AC-8).

Das Gate sitzt als **gemeinsame Workflow-Precondition** in
`backend/workflow/precondition_rules.py` und greift auf **allen**
Transition-Pfaden: `/transition/`, `/transitions/`, `review.approve`,
`change_request.submit_for_review` und `artifact.bulk_transition`. Die
Markierungen `change_impact_gate` (genau eine Kante), `change_impact_refresh`
(null oder mehr) und `change_set_freeze` (genau eine Kante) stehen im
`TransitionDefinitionDTO`; Standard-Provisionierung ist `draft → submitted`
für Gate und Freeze, `approved`/`approved → implemented` für den Re-Check.
Kein Zustandsname ist im Code hartcodiert.

**Marker sind über MCP nur lesbar.** Die drei Marker sind ausschließlich über
den REST-Workflow-Definition-Editor schreibbar
(`rest_api/serializers_governance.py` deklariert sie; die REST-Routen
`/api/v1/workflows/definition/…` und `/api/v1/workflow-defaults/…` schreiben
sie). Über MCP existiert **kein** Schreibweg: `workflow_default.get` (und der
Graph, den `workflow_default.list` rendert) liefert alle drei Marker je
Transition, aber `workflow_default.add_transition`/`update_transition`
deklarieren sie nicht im `inputSchema` und lesen sie nicht aus `params` — ein
mitgeschickter Marker ist wirkungslos, kein Fehler. Gepinnt in
`backend/mcp_server/tests/test_workflow_default_transition_markers_readonly.py`.
Wer die Markierung ändern will, muss den REST-Editor benutzen; die
Invariante „genau eine Gate-, genau eine Freeze-Kante" prüft der Server bei
diesem Write (`workflow.definition_store.validate_change_impact_markers`, auch
beim Read) — ausgenommen eine noch transition-lose Definition, die `initialize`
anlegt.

**Präzedenz der Prüfungen:** Rollen/SoD → `RUNNING` → `INCOMPLETE` →
`MISSING`/`STALE` → `OPEN_FINDINGS` → Summary. Ein unberechtigter Aufrufer
sieht `PERMISSION_DENIED`, nicht einen Impact-Code.

Geprüft wird im `extended`: mindestens ein Affected Item; Root-Bindung
(`gate_eligible`, `roots_source="change_set"`, `root_item_ids` mengengleich zum
Change Set); ein `completed`-Lauf; aktueller `gate_fingerprint`; keine offenen
blockierenden Findings; eine Summary, deren `summary_run_id` auf den letzten
*abgeschlossenen* Lauf zeigt. Ein `truncated=true`-Lauf blockiert
(`CHANGE_IMPACT_INCOMPLETE`), bis ein Approver ihn begründet quittiert (§8.5).

## 4. Fehlercodes und nächster Schritt

Alle Gate-Verweigerungen sind **409**; nur `POLICY_FORBIDDEN` ist **400**,
`RATE_LIMITED` **429**. Die Codes sind eigene `ValidationError`-Subtypen in
`backend/application/base.py` und in beiden Transport-Katalogen registriert.

| Code | HTTP | Bedeutung | Nächster Schritt |
|---|---|---|---|
| `CHANGE_IMPACT_MISSING` | 409 | Kein abgeschlossener Lauf (`details.reason` = `never`/`failed`). | Analyse starten (§8.2); bei `failed` den Fehler im Run lesen. |
| `CHANGE_IMPACT_STALE` | 409 | Graph, Change Set oder Policy haben sich seit dem Lauf geändert. | Analyse neu starten; der Gate-Read prüft den Fingerprint erneut. |
| `CHANGE_IMPACT_OPEN_FINDINGS` | 409 | Blockierende Findings sind offen (`details.finding_ids`/`count`). | Disposition setzen oder Finding bewusst übernehmen/quittieren. |
| `CHANGE_IMPACT_INCOMPLETE` | 409 | Change Set leer, Lauf `truncated` oder Summary fehlt. | Change Set füllen, Cap senken/neu laufen lassen oder Truncation quittieren. |
| `CHANGE_IMPACT_RUNNING` | 409 | Ein Lauf ist `pending`/`running` (`details.run_id`/`status`). | Über `impact_run` pollen, bis er endet. |
| `CHANGE_IMPACT_TIMEOUT` | 409 | Der Lauf hat sein Zeitbudget überschritten; der Watchdog hat ihn `failed` gesetzt. | Analyse neu starten. |
| `CHANGE_IMPACT_POLICY_FORBIDDEN` | 400 | Call-Parameter verletzen die Policy-Obergrenze und wurden nicht geklemmt. | Parameter senken; `policy.clamped` in der Antwort beachten. |
| `CHANGE_IMPACT_POLICY_UNAVAILABLE` | 409 | Preset-/Feature-Lookup ist nicht auflösbar; das Gate bleibt fail-closed. | Workspace-Konfiguration prüfen; kein Freibrief durch Retry. |
| `CHANGE_SET_FROZEN` | 409 | Change-Set-Änderung nach `submitted`. | Neue CR-Revision anlegen. |
| `CHANGE_IMPACT_RATE_LIMITED` | 429 | Workspace-/Key-Budget oder `force`-Limit (1/CR/h) erschöpft. | Später erneut versuchen; Budgetfenster ist ein Tag bzw. eine Stunde. |

**Zwei 429-Quellen:** Der transportweite DRF-Throttle `change_impact_analyze`
(pro Aufrufer, Default `200/day`) antwortet mit dem generischen Code
`RATE_LIMITED`; das Workspace-Tagesbudget und das `force`-Limit im Service
antworten mit `CHANGE_IMPACT_RATE_LIMITED`. Beide sind 429, der Code
unterscheidet die Quelle (Spec §4.6, S5.8/S7.8).

**Conditional Writes:** Die beiden Dispositions-PATCHes führen das Finding- bzw.
Ketten-`version` als `ETag`. `If-Match`-Mismatch ⇒ **412**, veraltetes
`expected_version` im Body ⇒ **409**. `adopt` und der Waiver sind POST-Aktionen,
die die **CR-Entity-Version** (`ChangeRequest.version`) auf dieselbe Weise
schützen (412/409). Details: [`../api/REST-CONVENTIONS.md`](../api/REST-CONVENTIONS.md) §14.

## 5. Grenzen und Caps

| Größe | Default | Harte Obergrenze | Verhalten bei Erreichen |
|---|---|---|---|
| Traversierungstiefe `max_depth` | 4 | 6 | `truncated=true`, `truncated_reason="depth"` |
| Knoten `max_nodes` | 200 | 500 | `truncated=true`, `truncated_reason="nodes"` |
| Kantengewicht `min_weight` | 0.05 | Policy-Enum | Pfad unter der Schwelle wird verworfen |
| Ketten je Finding | 3 (Code-Konstante) | 3 | übrige Pfade werden nicht gespeichert |
| Findings-Seite | 25 | 100 | Projekt-Envelope mit `count`/`next`/`previous` |
| `affected_items` im Kontext | — | 200 | Rest wird abgeschnitten (kein stiller Zusatzaufruf) |
| SE-Audit-Cache | 300 s TTL | — | gefiltert auf die CR-Artefaktmenge, kein Workspace-Vollauf |
| Watchdog | 15 min | konfigurierbar | hängende `pending`/`running`-Läufe ⇒ `failed`, `error="timeout"` |

`truncated` ist kein Fehler des Laufs, aber im `extended` ein Gate-Blocker
(§3). Synthetische Kanten aus dem Context-Graph sind `origin="semantic"` und
**nie** blockierend.

## 6. Policy: Keys, Ebenen, Defaults

Die Policy ist eine organisatorische Obergrenze über den bestehenden
`PreferenceKey`-Mechanismus. Ebenen sind **`global` (tenant-weit) und
`workspace`**; es gibt bewusst **kein** `user`-Level. Aufgelöst wird
`workspace > global > Default`, Zahlen werden typisiert (`"200"` → `200`), damit
der Fingerprint nicht driftet.

| Key | Typ | Default | Zulässige Werte |
|---|---|---|---|
| `change_impact.trigger` | enum | `manual` | `manual` / `on_submit` / `on_write` / `scheduled` |
| `change_impact.impact_on_submit` | enum | `inline` | `inline` / `async` (nur bei `trigger=on_submit`) |
| `change_impact.schedule_interval_hours` | enum(int) | `24` | `6` / `12` / `24` / `168` |
| `change_impact.semantic_edges` | bool | `false` | `true` / `false` (nie blockierend) |
| `change_impact.llm_annotation` | bool | `false` | `true` / `false` (nur `rationale`) |
| `change_impact.max_depth` | enum(int) | `4` | `2` / `3` / `4` / `5` / `6` |
| `change_impact.max_nodes` | enum(int) | `200` | `100` / `200` / `500` |
| `change_impact.min_weight` | enum(decimal) | `0.05` | `0.01` / `0.05` / `0.1` / `0.2` |

Call-Parameter dürfen die Policy nur **restriktiver** machen. Wird ein Wert
geklemmt, nennt die Antwort `policy.clamped` (Liste der betroffenen
Request-Parameter) und die Warnung `policy_clamped`. Die effektive Policy und
ihre Quelle je Key stehen in `impact_context` und in der `analyze_impact`-Antwort.

`change_impact.impact_on_submit` ist die Ausnahme von der Hash-Regel: der Key
entscheidet nur, *wann* nach einem Submit aufgefrischt wird, nicht *was* die
Analyse berechnet. Er ist deshalb vom `policy_hash` ausgenommen — eine Änderung
an `inline`/`async` macht bestehende `completed`-Läufe **nicht** `stale`.
`inline` (Default) ist das bisherige synchrone Verhalten; `async` reiht nach
einem erfolgreichen Submit genau einen Refresh ein und setzt dafür einen bereits
vorhandenen `completed`-Lauf voraus. Ohne einen solchen bleibt es beim
Gate-Fehler `CHANGE_IMPACT_MISSING` — `async` öffnet das Gate nie.
`max_paths_per_finding=3` ist bewusst **keine** Policy, sondern Code.

## 7. Trigger-Modi, Asynchronität, Watchdog

| Trigger | Wann | Details |
|---|---|---|
| `manual` (**Default**) | Nur auf ausdrücklichen Aufruf. | Im `extended` blockiert `draft → submitted` mit `CHANGE_IMPACT_MISSING`, bis jemand startet. |
| `on_submit` | Vor der Gate-Transition; Ausführung je `impact_on_submit`. | `inline` (**Default**): synchron bis zum Knoten-Cap, Timeout ⇒ `CHANGE_IMPACT_TIMEOUT`. `async`: kein Lauf vor der Transition; nach dem Commit genau ein Refresh, sofern ein `completed`-Lauf existiert — das Gate bleibt unverändert. **Die „eigene Transaktion" gilt nur auf drei der fünf Pfade und nur für `inline`** — siehe die Einschränkung direkt unter dieser Tabelle. |
| `on_write` | Nach CR-/Change-Set-Schreibzugriffen. | **60-s-Debounce pro CR** (`cache.add`, kein Lauf pro Feldspeicherung); Cache-Ausfall bricht den Schreibvorgang nicht. |
| `scheduled` | Celery-Beat-Scan. | Tick alle 5 min; je Workspace gilt `schedule_interval_hours`. Kandidaten sind CRs in `draft`/`submitted` mit fehlendem, zu altem oder älterem Lauf als die letzte CR-Änderung. Ohne konfigurierten Agent-Key (`CHANGE_IMPACT_SCHEDULED_AGENT_KEY_ID`) bleibt der Scan deaktiviert. |

**Transaktionsgrenze von `on_submit` (Einschränkung, nicht behoben):** Der
Trigger sitzt an genau einer Stelle — `WorkflowFacade.transition`
(`backend/application/workflow_facade.py`) ruft die Auto-Analyse **vor** seiner
eigenen `with transaction.atomic()` auf; die Analyse
(`backend/workflow/change_impact_on_submit.py`) öffnet dort ein eigenes
`atomic`. Das ist nur dann eine echte eigene Transaktion, wenn die Fassade der
äußerste Aufrufer ist:

- **eigene Transaktion (Zusage hält):** `/transitions/`,
  `review.approve`, `artifact.bulk_transition` rufen die Fassade direkt auf.
- **nur Savepoint:** `/change-requests/{pk}/transition/` und
  `change_request.submit_for_review` gehen über
  `ChangeRequestService.transition_status`, das mit
  `@transaction.atomic` dekoriert ist. Der Lauf liegt dann **in** dieser
  Transaktion; lehnt die Precondition den Submit danach ab, wird der Lauf mit
  zurückgerollt — es bleibt kein `ChangeImpactRun`, keine Findings, keine
  Audit-Evidenz, und `impact_run`/`impact_context` sehen aus wie „nie
  analysiert". Zusätzlich bleibt die Service-Transaktion über die **gesamte**
  Analysedauer offen: Lauf-Zeilen, Findings und Ketten committen erst mit dem
  Submit (oder verschwinden mit ihm).

Der Plan (§7 „Transaktionsgrenze des `on_submit`-Auslösers") hält Befund,
Risiko und den offenen nächsten Schritt fest (Trigger oberhalb der
Service-`atomic` hoisten oder per Guard einen Lauf für denselben
`gate_fingerprint` wiederverwenden).

**Synchron oder asynchron:** Der Lauf läuft auf dem Request-Thread, solange die
Workspace-Artefaktzahl die effektive `max_nodes`-Grenze nicht überschreitet.
Darüber – oder bei explizitem `async=true` – wird ein `pending`-Platzhalter
angelegt und ein Celery-Task ausgeführt; der Client liest den Ausgang über
`impact_run`/`impact_context`. Die Heuristik zählt `Artifact`-Zeilen des
Workspace (eine indizierte Count-Abfrage), ist also eine Obergrenze, kein
exakter Knotenwert.

**Watchdog:** `sweep_stale_runs` markiert `pending`/`running`-Läufe, die älter
als 15 Minuten sind, als `failed` mit `error="timeout"` – über alle Tenants,
mit gesetztem Tenant-Kontext. `pinned` schützt vor Retention, **nicht** vor dem
Timeout: ein nie beendeter Lauf hat kein Urteil zu schützen und würde sonst das
Gate dauerhaft in `CHANGE_IMPACT_INCOMPLETE` halten.

## 8. API-Beispiele

Alle Beispiele unter `/api/v1/`. Die CR-Route existiert zusätzlich unter dem
Legacy-Alias `/changerequests/`. Fehler kommen im Projekt-Envelope
`{"error": {"code": ...}}`.

### 8.1 Freigabe-Kontext lesen

```http
GET /api/v1/change-requests/{id}/impact-context/?findings_page=1&findings_page_size=25
```

```json
{
  "contract_version": 1,
  "change_request": {"id": "…", "title": "…", "status": "submitted",
                     "change_reason": "…", "impact_source": "analysis",
                     "baseline_id": "…"},
  "affected_items": [
    {"artifact_id": "…", "entity_id": "…", "entity_type": "Requirement",
     "uid": "REQ-L1-007", "title": "…", "status": "approved",
     "lock_version": 4, "revision": 3, "change_action": "modify",
     "version_before": 3, "version_after": null,
     "state_before": {"…": "…"}, "state_after": null, "removed_reason": null}
  ],
  "policy": {"effective": {"trigger": "manual", "semantic_edges": false,
                            "max_depth": 4, "max_nodes": 200,
                            "min_weight": 0.05, "llm_annotation": false},
             "source": {"trigger": "workspace", "max_depth": "default"}},
  "latest_analysis": {"id": "…", "status": "completed", "finished_at": "…",
                       "algorithm_version": "v1", "truncated": false,
                       "llm_used": false, "stale": false},
  "findings": [
    {"id": "…", "artifact_id": "…", "entity_id": "…", "entity_type": "TestCase",
     "uid": "TC-12", "title": "…", "hop_distance": 1, "weight": 0.9,
     "severity": "blocking", "origin": "deterministic",
     "via_link_types": ["verifies"],
     "chains": [{"id": "…", "path_hash": "…", "weight": 0.9,
                 "path": [{"artifact_id": "…", "uid": "REQ-L1-007",
                           "title": "…", "link_type": "verifies",
                           "direction": "incoming", "suspect": false,
                           "weight": 1.0}],
                 "disposition": null, "effective_disposition": "open",
                 "note": "", "version": 1, "inherited_from_run_id": null}],
     "disposition": "open", "effective_disposition": "open", "gate_open": true,
     "note": "", "version": 1, "inherited_from_run_id": null,
     "rationale": ""}
  ],
  "findings_count": 12, "findings_page": 1, "findings_page_size": 25,
  "findings_truncated": false, "graph_truncated": false,
  "impact_stats": {"count_by_type": {"TestCase": 5}, "blocking_count": 2,
                    "max_weight": 0.9, "fan_out_max": 7,
                    "unlinked_change_set_items": 0},
  "coverage": {"requirements_affected": 3, "covered": 2, "uncovered": 1,
                "uncovered_ids": ["…"]},
  "test_evidence": {"linked_test_cases": 5, "last_run_status": "failed",
                     "aggregation": "latest_completed_run"},
  "audit_findings": [],
  "baseline": {"id": "…", "name": "…", "drift": true},
  "warnings": [{"code": "item_hidden"}]
}
```

Viewer erhalten die Audit-Sektion leer plus `audit_section_hidden`; gesperrte
Artefakte werden ausgeblendet und als `item_hidden` gezählt. `impact_stats`,
`findings_count` und `uncovered_ids` stammen aus der **sichtbaren** Projektion,
nicht aus dem vollen Lauf. Ist noch kein Lauf vorhanden, ist
`latest_analysis=null` und `warnings` enthält `impact_analysis_not_available`.

Findings-Seite separat:

```http
GET /api/v1/change-requests/{id}/impact-findings/?page=1&page_size=25&disposition=open
```

```json
{"count": 12, "next": 2, "previous": null, "page": 1, "page_size": 25,
 "max_page_size": 100, "results": [ … ]}
```

Ein Lauf:

```http
GET /api/v1/change-requests/{id}/impact-runs/{run_id}/
```

`impact_run` liefert Status, Trigger, Zähler (`node_count`/`edge_count`/
`path_count`), Fingerprints, `truncated`, `error`, Provenienz und `heartbeat_at`
– **keine** typisierte Policy (gespeichert ist nur `policy_hash`).

### 8.2 Analyse starten

```http
POST /api/v1/change-requests/{id}/analyze-impact/
Content-Type: application/json

{"max_depth": 6, "include_semantic": true, "force": false}
```

Erlaubte Keys: `root_item_ids`, `max_depth`, `max_nodes`, `include_semantic`,
`include_llm`, `force`, `expected_change_set_version`. Unbekannte Keys sind
ein 400, kein stilles Ignorieren.

```json
{
  "run": {"id": "…", "status": "completed", "trigger": "manual",
           "roots_source": "change_set", "gate_eligible": true,
           "truncated": false, "node_count": 42, "edge_count": 57,
           "path_count": 118, "…": "…"},
  "findings": [ … ],
  "policy": {"effective": {"max_depth": 4, "max_nodes": 200, "…": "…"},
             "source": {"max_depth": "workspace", "…": "…"},
             "clamped": ["max_depth"]},
  "warnings": [{"code": "policy_clamped"}],
  "summary": {"present": true, "summary_run_id": "…"},
  "contract_version": 1
}
```

`force=true` verlangt Approver/Admin und ist auf einen erzwungenen Lauf pro CR
und Stunde begrenzt. Ein veraltetes `expected_change_set_version` (die
CR-`version`) antwortet 409 `CONFLICT` und startet **keinen** Lauf.

### 8.3 Disposition setzen (REST-only, human-only)

```http
PATCH /api/v1/change-requests/{id}/impact-findings/{finding_id}/
If-Match: "1"
Content-Type: application/json

{"disposition": "mitigated", "note": "Über C2 abgesichert."}
```

```http
PATCH /api/v1/change-requests/{id}/impact-chains/{chain_id}/

{"disposition": null, "note": ""}
```

`disposition` ist bei beiden Pflicht; `note` ist bei
`mitigated`/`waived`/`rejected` Pflicht. `null` an einer Kette löscht den
Override, die Kette erbt wieder die Finding-Disposition. Die Antwort trägt die
neue Zeile und den neuen `ETag`.

### 8.4 Finding ins Change Set übernehmen (REST + MCP, Editor+)

```http
POST /api/v1/change-requests/{id}/impact-findings/{finding_id}/adopt/
If-Match: "7"
Content-Type: application/json

{"expected_version": 7}
```

`201` bei Anlage, `200` mit `created=false` bei idempotentem Re-Adopt. Das neue
Affected Item trägt `origin="analysis"`, `change_action="modify"` und einen
frischen Vorher-Snapshot. Ab `submitted` antwortet der Pfad
`CHANGE_SET_FROZEN`; ein widersprechender `remove`-Eintrag `CONFLICT`.

Als eines der wenigen CCB-Writes ist `adopt` auch über MCP erreichbar
(`change_request.adopt_finding`, Editor+, Parameter `change_request_id`,
`finding_id`, optional `expected_version`) — es verlangt **keine** interaktive
Human-Session. Die Dispositionen und der Waiver bleiben REST-only.

### 8.5 Truncation quittieren (REST-only, Approver/Admin, OTP)

```http
POST /api/v1/change-requests/{id}/waive-truncated-impact/
If-Match: "7"
Content-Type: application/json

{"run_id": "…", "reason": "Cap bei 200 Knoten bewusst akzeptiert.",
 "expires_at": "2026-12-20T12:00:00Z"}
```

`run_id` muss der letzte abgeschlossene Lauf sein, `expires_at` in der Zukunft
und höchstens 30 Tage entfernt. Die Quittung ist bewusst getrennt von
`impact_override_reason`; `truncation_waiver_by IS NULL` bedeutet weiterhin
„nicht quittiert".

## 9. Observability

- **Audit-Operationen:** `impact.analyze` (manueller und asynchroner Lauf, mit
  aufgelöster Policy, geklemmten Keys, `force` und Root-Quelle) und
  `impact.disposition` (Finding-, Ketten- und Waiver-Entscheidung mit
  alt/neu/Begründung). Der `adopt`-Pfad schreibt die generische Operation
  `update` mit `adopted_finding_id` im `details`-Block.
- **Run-Zähler:** jeder Lauf speichert `node_count`, `edge_count`,
  `path_count`, `truncated`/`truncated_reason` sowie `started_at`/`finished_at`.
  Diese Werte sind über `impact_run` und `impact_context` lesbar.
- **Heartbeat/Watchdog:** `heartbeat_at` wird vom Worker aktualisiert; der
  Beat-Task `application.sweep_change_impact_runs` markiert hängende Läufe
  `failed` (`error="timeout"`). Ein zweiter Beat-Task
  (`application.scan_scheduled_change_impact`) bedient den `scheduled`-Trigger.
- **Retention/GC (S7.9):** der Beat-Task `application.purge_change_impact_runs`
  läuft standardmäßig täglich und löscht einen Lauf nur, wenn **beide**
  Schranken es erlauben — er ist nicht unter den letzten
  `CHANGE_IMPACT_RETENTION_KEEP_LAST` (20) Läufen seines Change Requests **und**
  älter als `CHANGE_IMPACT_RETENTION_TTL_DAYS` (180) — und nichts ihn schützt:
  `pinned`, `summary_run_id`, `truncation_waiver_run_id`,
  `inherited_from_run_id` oder eine entschiedene Disposition. Das Löschen ist
  ein normaler ORM-Delete mit Kaskade auf Findings und Ketten; der Task läuft je
  Tenant im eigenen RLS-Kontext, ist idempotent und loggt eine
  `{runs, findings, chains, tenants}`-Summe. Schalter und Details:
  `CHANGE_IMPACT_RETENTION_ENABLED`/`_INTERVAL_MINUTES` in `deploy/README.md`.
- **Optionale SE-Metrik** „offene blockierende Findings": **nicht implementiert**
  (Future Work); die Zahl steht heute nur im `impact_stats.blocking_count` des
  Kontexts.

## 10. Rollout und Rollback

- **Feature pro Preset:** `structured_change_impact` ist in `extended` an, in
  `minimal`/`standard` aus. Es gibt keinen separaten Tenant-Schalter.
- **Kein Backfill:** Bestands-CRs werden nicht nachträglich analysiert.
  `extended`-Workspaces erhalten die Analyse beim nächsten Submit (oder per
  konfiguriertem Trigger).
- **`standard` bleibt unverändert:** keine Pflicht, kein automatischer Hinweis;
  der `impact_context`-Read bleibt auf expliziten Aufruf verfügbar.
- **Rollback = Feature-Flag aus:** Daten (Läufe, Findings, Ketten) bleiben
  erhalten; es wird nichts gelöscht. Ein erneutes Einschalten findet die alten
  Läufe wieder, das Gate prüft sie aber gegen den aktuellen Fingerprint.

## 11. Ehrliche Grenzen

- **Das LLM annotiert nur.** Die Finding-Menge und die `severity` entstehen
  deterministisch aus dem Graphen (Gewicht, `coverage_relevant`, Hop-Distanz,
  `suspect`). Die optionale Annotation liefert ausschließlich `rationale`, legt
  keine neuen IDs an und ändert `severity` nicht. Ein LLM-Ausfall lässt den Lauf
  `completed` mit `llm_used=false`.
- **Semantische Kanten sind nie blockierend.** Context-Graph-Kanten sind
  opt-in (`semantic_edges`/`include_semantic`), `origin="semantic"` und von der
  Gate-Wertung ausgeschlossen.
- **Kein Code-/AST-Tracing.** Die Analyse arbeitet ausschließlich auf
  Loom-Artefakten und Trace-/Hierarchie-Kanten; Quellcode-Abhängigkeiten sind
  nicht Teil von v1.
- **`latest_analysis.stale` ist implementiert, aber nicht die letzte Instanz.**
  Der Kontext liest den letzten **abgeschlossenen** Lauf; `stale` wird mit dem
  committeten Gate-Re-Check (`ChangeImpactEngine.recheck_gate_fingerprint`) über
  die gespeicherte Frontier berechnet. Unveränderter Graph ⇒ `stale=false`;
  Inhaltsänderung an einem Frontier-Knoten, fehlender Capture oder eine
  Exception im Helper ⇒ `stale=true` plus genau eine
  `impact_analysis_stale`-Warnung (fail-closed). Ohne abgeschlossenen Lauf ist
  `latest_analysis=null` und `warnings` enthält
  `impact_analysis_not_available`; ein späterer `failed`-Lauf entwertet einen
  gültigen `completed`-Lauf nicht, und der neueste Versuch
  (`pending`/`running`/`failed`) bleibt über `impact_run` erreichbar. Verbindlich
  für die Freigabe bleibt der Gate-Read, der dieselbe Prüfung erneut ausführt
  (`CHANGE_IMPACT_STALE`); der Kontext meldet dasselbe Urteil, ersetzt das Gate
  aber nicht.
- **E2E ist CI-verifiziert, nicht lokal.** Der Playwright-Spec
  `e2e/tests/change-request-impact.spec.ts` existiert; die lokale Ausführung ist
  in dieser Änderung nicht belegt.
- **Retention löscht nur ungeschützte Läufe** (§9). `pinned` und Läufe, die
  Summary, Waiver, Inheritance oder eine Disposition referenzieren, bleiben
  dauerhaft; ein hängender Lauf wird vom Watchdog beendet und erst gelöscht,
  wenn beide Retention-Schranken greifen. Die Retention ist rein alters- und
  anzahlbasiert, keine Größmetrik und kein Alarm.

## 12. Offene Punkte (bewusst nicht versteckt)

| Punkt | Status | Wirkung |
|---|---|---|
| Retention/GC (S7.9) | gebaut: täglicher Celery-Task, letzte 20 Läufe + 180 Tage TTL, `pinned`/Summary/Waiver/Inheritance/Disposition geschützt | Keine Größmetrik/Alarme auf hängende Läufe; die Retention ist rein alters-/anzahlbasiert. |
| Optionale `se_metrics`-Metrik | nicht gebaut | Keine Zeitreihe „offene blockierende Findings"; nur der Momentwert im Kontext. |
| E2E-Nachweis | CI baut den Branch | Keine lokale Playwright-Ausführung in diesem Slice. |
| S0.3-Messbasis / `blocking`-Kalibrierung | offen/nicht gemessen | Cap- und Severity-Schwellen sind gesetzt, aber nicht gegen reale Workspace-Daten kalibriert. Read-only-Messbefehl, Messwert-Tabelle und Ablageort: ADR-033 §„Messbasis (S0.3)". |
| `on_submit`-Transaktionsgrenze | offen, nicht behoben (§7) | Auf den zwei service-gerouteten Pfaden (`/change-requests/{pk}/transition/`, `change_request.submit_for_review`) läuft die Auto-Analyse im Savepoint der Service-Transaktion; ein abgelehnter Submit rollt den Lauf mit zurück. |

## 13. Weiterlesen

- Spec: [`../superpowers/specs/2026-11-28-change-artefakt-wirkketten-design.md`](../superpowers/specs/2026-11-28-change-artefakt-wirkketten-design.md)
- ADR: [`../se/ADR/ADR-033_change_impact_analysis_als_artefakt.md`](../se/ADR/ADR-033_change_impact_analysis_als_artefakt.md)
- Plan und Evidence: [`../superpowers/plans/2026-11-28-change-artefakt-wirkketten.md`](../superpowers/plans/2026-11-28-change-artefakt-wirkketten.md) §16
- REST-Konventionen: [`../api/REST-CONVENTIONS.md`](../api/REST-CONVENTIONS.md) §1, §14
- MCP-Oberfläche: [`../api/MCP-SURFACE.md`](../api/MCP-SURFACE.md) §2, §3
