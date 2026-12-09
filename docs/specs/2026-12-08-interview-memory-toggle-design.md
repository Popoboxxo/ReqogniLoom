# Interview-Memory-Toggle — Spec

> **Status: APPROVED (2026-12-09)** (Rev. 3; davor Entwurf 2026-12-08, Rev. 2 nach Review)
>
> Trace-Anker: `spec-id: SPEC-interview-memory-toggle`
>
> Review-Historie: RVW-2026-12-09 (`concept-reviewer`): Iteration 1 **CHANGES_REQUESTED**
> (zehn Correction Hints, in Rev. 2 eingearbeitet), Iteration 2 **APPROVED** (2026-12-09) mit
> zwei Minor-Findings (Grounding-Tri-State, AC-19-Abdeckung), in Rev. 3 geschlossen. Report:
> `docs/reviews/2026-12-09-interview-memory-toggle-spec-review.md`.
>
> Arbeitsgrundlage: `main`-Arbeitsbaum, geprüft am 2026-12-08. Jeder `Datei:Zeile`-Beleg im
> Ist-Stand wurde in dieser Sitzung gegen den Code verifiziert; Aussagen der Aufgabenstellung,
> die davon abweichen, sind dort korrigiert.
>
> Bezug: Auftrag „Interview-Memory-Toggle" (2026-12-08). REQ-IDs sind **nicht** vergeben
> (offen, `requirements`).
>
> Klassifikation: **M** im Kerncode (Präferenz, Modell, Policy-Durchreichung, API, UI),
> **L** inklusive Tests und Doku.

## Problem / Ziel / Nicht-Ziele

### Problem

- AI-Long-Term-Memory injiziert vor AI-Aufrufen Kontext aus drei Scopes
  (`artifact`, `workspace`, `user`). Für Interviews gibt es heute **keinen sitzungsbezogenen
  Schalter**: Die einzige Steuerung sind Slot-/Opt-out-Einstellungen auf Workspace-, User- und
  Tenant-Ebene (`memory.enabled`, `memory.disabled_slots`, `memory.allow_user_opt_out`,
  `WorkspaceMemorySettings.enabled`).
- Ein Interview ist ein langer, oft sensibler Dialog. Wer für ein bestimmtes Interview bewusst
  „ohne Gedächtnis" arbeiten will, müsste heute seine globalen Einstellungen ändern und danach
  wieder zurücksetzen.
- `InterviewSession` hat kein Memory-Feld; es gibt keinen Ort, an dem eine solche
  Sitzungsentscheidung persistiert würde.

### Ziel

1. **Per-Session-Schalter** `InterviewSession.memory_enabled` (nullable Boolean). `NULL`
   folgt der Q1-Präferenz `interview.memory_enabled`; `true`/`false` ist eine explizite
   Sitzungswahl.
2. **Default in den User-Preferences** wählbar; die Präferenz ist auf `user`, `workspace` und
   `global` definiert und über die bestehenden REST-/MCP-Präferenzflächen les- und schreibbar
   (kein neues Tool, keine neue Domäne).
3. Bei „aus" sind **alle drei Memory-Scopes** (`artifact`, `workspace`, `user`) für diese
   Session abgeschaltet. Die bestehende Policy wird dabei **nur verengt, nie erweitert**:
   globale Opt-outs und Workspace-Einstellungen bleiben wirksam.
4. Der Schalter ist **beim Start** setzbar und **mitten in der Session** änderbar (REST und MCP),
   und im Session-State lesbar.
5. Die Verengung ist im **Injection-Ledger** sichtbar (neuer Grund `session_disabled`); der
   Memory-Pfad bleibt **fail-open** (ein Memory-Fehler bricht nie den AI-Aufruf).
6. Die **Konsolidierung** (Schreibseite des Gedächtnisses) respektiert den Schalter ebenfalls:
   aus einer Session mit „aus" werden keine neuen Memory-Fakten gezogen.

### Nicht-Ziele

- Keine neue MCP-Domäne und keine neuen Präferenz-Tools (`preference.get/set/registry/
  set_default` genügen, Auftrag bestätigt).
- Kein Ersetzen oder Umgehen bestehender Opt-outs: `memory.enabled=false` des Users,
  `WorkspaceMemorySettings.enabled=false` und Slot-Disables bleiben wirksam (D4).
- Keine Änderung an HARD_OFF-Slots: `interview.transcript_summary` bekommt kein Memory.
- Keine Änderung an Retrieval, Ranking, Embeddings oder Backends.
- Kein Zwang für andere AI-Slots: Der neue Policy-Parameter ist optional; Nicht-Interview-
  Aufrufer bleiben unverändert.
- Keine Kontrolle über explizite `memory.write`/`memory.remember_interaction`-Aufrufe eines
  Agenten in derselben Session (siehe O1).
- Keine Workspace-Erzwingung von „Memory muss an sein": Der Sitzungsschalter verengt immer,
  auch bei `memory.allow_user_opt_out=false` (das Feld regelt nur den globalen User-Opt-out).
- Keine REQ-ID-Vergabe (`requirements`).

### Betroffene Subsysteme

| Subsystem | Wirkung |
|---|---|
| `persistence` | neue nullable Spalte an `InterviewSession` + Migration |
| `application` | neue Präferenz-Registrierung, Interview-Session-/Chat-/Grounding-Services |
| `memory` | Policy-Verengung, Ledger-Grund, Projektor (Konsolidierung) |
| `rest_api` | Start-Parameter, State-Felder, neue Action |
| `mcp_server` | Start-Schema, neues Tool, Gruppenspezifikation, Manifest |
| `frontend` | Start-Dialog, Chat-Pane, API-Wrapper, i18n |
| Doku | `docs/api/MCP-SURFACE.md`, `docs/CODEBASE_OVERVIEW.md`, `docs/clients/antigravity*.md`, `docs/clients/hermes*.md` (aus `clients/registry.yaml` generiert), Tool-Zähler in AGENTS/CLAUDE/README |

## Ist-Stand (verifiziert am 2026-12-08)

| Behauptung | Beleg |
|---|---|
| Memory-Scopes sind `artifact`, `workspace`, `user` | `backend/memory/models.py:63-70` (`MemoryEntry.SCOPE_*`) |
| Zentrale Policy, Präzedenz hard_off → system → workspace → workspace slot → user opt-out → user slot | `backend/memory/injection_policy.py:12-17, 154-258` |
| Render-Reihenfolge `artifact -> workspace -> user` | `backend/memory/injection_policy.py:56` (Definition `RENDER_SCOPES`); importiert in `backend/memory/context_builder.py:74`; angewendet `:715-748` |
| Ledger zeichnet `suppressed: [{slot, reason}]` auf | `backend/memory/injection_ledger.py:54-118` |
| Interview-Memory-Slots: `interview.chat_turn`, `interview.protocol.*`, `interview.grounding_rank` | `backend/application/prompt_slots.py:193-214`; `backend/memory/injection_policy.py:71-89` |
| `interview.transcript_summary` ist HARD_OFF | `backend/application/prompt_slots.py:43-60` |
| Single-Mode baut seinen Prompt selbst: `build_memory_context(slot_name="interview.chat_turn")` | `backend/application/interview_service.py:143-222` |
| Multi-Mode rendert `interview.protocol.multi` via `resolve_and_render` | `backend/application/interview_multi_protocol.py:38, 355-372` |
| Grounding-Ranking rendert `interview.grounding_rank` via `_resolve_and_render` | `backend/application/interview_grounding_service.py:98-169` |
| Resolver injiziert Memory automatisch, wenn der Slot `memory_context` deklariert | `backend/application/prompt_resolver.py:334-389, 430-537` |
| `InterviewSession` hat kein Memory-Feld | `backend/persistence/models.py:3473-3558` |
| REST-Interview-Facade: Start-Serializer / State-Serializer / ViewSet | `backend/rest_api/interview_views.py:176-196, 199-221, 334-731`; Router `backend/rest_api/urls.py:371` |
| MCP-Gruppe `interview` hat heute **11** Tools (die Aufgabenstellung nannte 12) | `backend/mcp_server/tools/interview.py:65-77`; `docs/api/MCP-SURFACE.md:164` |
| Katalog heute **50 Gruppen / 366 Tools** | `docs/api/MCP-SURFACE.md:26, 138`; `docs/agent-templates/tool-manifest.json` |
| Persönliche Präferenzen existieren auf MCP und REST | MCP `preference.get/set/registry/set_default`; REST `backend/rest_api/urls.py:769-800`; Frontend `frontend/src/api/preference-values.ts:104-145` |
| Q1-Registry: Typen `bool/enum/str_list/str`, Modus `override/union`, Ebenen `user/workspace/global`, `ui_editor` `checkbox/select` | `backend/application/preference_registry.py:46-59, 75-106` |
| Memory-Keys werden im `ready()` der Memory-App registriert | `backend/memory/apps.py:146-150, 152-262` |
| `application`-App hat ein `ready()` | `backend/application/apps.py:28` |
| Memory-Projektor konsolidiert `INTERVIEW_CHAT_TURN`-Events | `backend/memory/projector.py:121-129, 141-180` |
| Letzte Persistence-Migration ist 0161 | `backend/persistence/migrations/0161_llm_settings_operator_configured.py` |

**Kernlücke:** Es gibt keinen sitzungsbezogenen Memory-Schalter; jede Memory-Entscheidung endet
heute auf Workspace-/User-Ebene.

## Entscheidungen (ADR-Kurzform)

### D1 — Präferenz-Key `interview.memory_enabled`

- **Kontext:** Der Default soll in den User-Preferences wählbar sein; Workspace und Tenant
  sollen einen Default setzen können (keine Obergrenze).
- **Alternativen:** (a) nur `user`-Ebene; (b) `enum` mit `inherit|on|off`; (c) eigenes
  Settings-Modell neben Q1.
- **Entscheidung:** `PreferenceKey(key="interview.memory_enabled", value_type="bool",
  default=True, levels={global, workspace, user}, mode="override", ui_editor="checkbox")`,
  registriert in `backend/application/apps.py` (`ready()`), nicht per Migration.
- **Konsequenzen:** Der Key erscheint automatisch in den generischen Präferenz-Abschnitten aller
  drei Ebenen (`PreferenceLevelSection`). (b) ist redundant, weil die nullable Session-Spalte
  „erben" bereits ausdrückt; (c) würde eine zweite Konfigurationsablage schaffen.
  **Die Präferenz ist ein Default, keine Obergrenze:** Eine explizite Session-Wahl gewinnt.
  Erzwingen lässt sich das nur über die bestehenden `memory.*`-Schalter (Workspace `enabled`,
  Slot-Disables, User-Opt-out) — der Interview-Schalter kann selbst nur verengen.

### D2 — Persistenz: nullable `BooleanField` an `InterviewSession`

- **Kontext:** Eine Sitzung muss zwischen „keine eigene Wahl" und „bewusst an/aus" unterscheiden.
- **Alternativen:** (a) nicht-nullable Feld mit `default=True`, das beim Start den Präferenzwert
  kopiert; (b) separate Tabelle.
- **Entscheidung:** `memory_enabled = BooleanField(null=True, blank=True, default=None)`.
  `NULL` = Präferenz folgen, `true`/`false` = explizite Sitzungswahl.
- **Konsequenzen:** Eine spätere Änderung des Präferenz-Defaults wirkt auf laufende Sessions mit
  `NULL` (gewollt, dokumentiert). Kein Backfill nötig. (a) würde die Präferenz beim Start
  einfrieren.

### D3 — Änderbarkeit mitten in der Session: ja

- **Kontext:** Interviews laufen über viele Turns; der Nutzer kann seine Meinung ändern.
- **Alternativen:** Nur beim Start setzbar.
- **Entscheidung:** `POST /api/v1/interviews/{id}/memory/` und MCP `interview.set_memory`,
  ausschließlich für Sessions im Status `in_progress`.
- **Konsequenzen:** Ein Spalten-Update; die State-Antwort macht die Änderung sofort sichtbar.
  Auf beendeten Sessions wäre sie wirkungslos und wird deshalb abgelehnt. **Audit nur über den
  MCP-Handler** (`write_mcp_audit`): Die REST-Action schreibt keinen Audit-Eintrag, genau wie
  das bestehende `set_target` (`backend/rest_api/interview_views.py` enthält keinen
  Audit-Aufruf).

### D4 — Durchsetzung zentral in `resolve_injection` als reine Verengung

- **Kontext:** Es gibt genau eine Policy-Instanz; das Ledger soll den Grund sehen.
- **Alternativen:** (a) im Interview-Code den Memory-Aufruf überspringen; (b) dem Resolver
  `memory_context=""` übergeben; (c) eine zweite Session-Policy neben der bestehenden.
- **Entscheidung:** Neuer optionaler Parameter `session_memory_enabled: bool | None` an
  `resolve_injection` (und durchreichenden Schichten). `False` liefert
  `InjectionDecision(inject=False, scopes=(), reason="session_disabled")` als **letzten** Check
  vor dem Erfolgsfall. `True`/`None` ändern nichts.
- **Konsequenzen:** Eine Policy-Auswertung, ein Ledger-Grund. (a)/(b) würden den Grund verlieren
  und die Policy doppelt auswerten (das Ledger-Modul verbietet genau das). Der Sitzungsschalter
  verengt immer, auch wenn `memory.allow_user_opt_out=false` ist; dieses Feld regelt
  ausschließlich den globalen `memory.enabled`-Opt-out.

### D5 — Effektivwert und Fehlerrichtung

- **Kontext:** `NULL` braucht einen aufgelösten Wert; Q1-Lookups können fehlschlagen.
- **Alternativen:** (a) bei Fehler `True` annehmen; (b) bei Fehler `None` durchreichen und die
  bestehende Policy entscheiden lassen; (c) Fehler als `False` behandeln und diesen Wert auch
  persistieren.
- **Entscheidung:** `effective_memory_enabled(ctx, session) -> bool | None`:
  `session.memory_enabled`, wenn gesetzt; sonst `resolve_for(...)` über
  `user > workspace > global > Default(true)`; bei Exception WARNING und **`None` (= nicht
  auflösbar)**. `None` wird von den Aufrufern als **`False` in die Injektion** übersetzt
  (fail-closed, konsistent zu `policy_unavailable`), aber **nicht** als Wert ins
  `INTERVIEW_CHAT_TURN`-Payload geschrieben: dort steht dann `memory_enabled: null`
  (bzw. der Key fehlt), damit der Projektor wie bei Alt-Events konsolidiert.
- **Konsequenzen:** „Nicht auflösbar" und „explizit aus" sind getrennt: Ein transienter
  Präferenz-Fehler kostet höchstens einen Turn ohne injiziertes Memory, aber **nie** dauerhaft
  die Konsolidierung. (c) würde genau diesen Datenverlust erzeugen. Das Ledger meldet im
  Fehlerfall `session_disabled` (die Verengung wurde angewendet); die Ursache steht im
  WARNING-Log.

### D6 — Schreibseite: Konsolidierung respektiert den Schalter

- **Kontext:** Ein nur lesender Schalter wäre für ein Datenschutz-Versprechen irreführend:
  Deaktiviertes Gedächtnis, aber die Fakten aus der Session landen trotzdem im Langzeitspeicher.
- **Alternativen:** Nur Injektion steuern (Auftrag nennt explizit nur die Scopes).
- **Entscheidung:** Das `INTERVIEW_CHAT_TURN`-Payload trägt `memory_enabled` als **Effektivwert
  `bool | null`** zum Emissionszeitpunkt (`null` = nicht auflösbar); `MemoryProjector.handle_event`
  überspringt die Konsolidierung **nur bei explizitem `False`**. Fehlt der Key (Alt-Events) oder
  ist er `null`, gilt „konsolidieren".
- **Konsequenzen:** Zusätzliche Änderung im Projektor, aber keine Datenmigration: alte
  Outbox-Events verhalten sich unverändert. Umschalten wirkt nur auf künftige Turns.

### D7 — API-Form

- **Entscheidung:** `memory_enabled` ist beim Start ein optionaler, nullbarer Parameter (REST
  und MCP). Der State zeigt `memory_enabled` (roh) **und** `memory_enabled_effective` (bool).
  Listen-/Summary-Antworten zeigen nur den rohen Wert, um N+1-Auflösungen zu vermeiden.
- **Konsequenzen:** Additive Response-Keys; bestehende Clients ignorieren sie.

### D8 — Präferenz-UI über den generischen Abschnitt

- **Alternativen:** Eigene UI in `MemorySection`.
- **Entscheidung:** `ui_editor="checkbox"` genügt; `PreferenceLevelSection` rendert den Key auf
  `/profile`, in den Workspace-Settings und unter `/system-settings`. Label: literaler Key
  `"interview.memory_enabled"` unter `preferences.key` (§4.12).
- **Konsequenzen:** Kein Custom-Code; der Abschnittstitel ist der generische
  „Darstellung"-Titel (siehe O2).

### D9 — Frontend-Interview-UI

- **Entscheidung:** Start-Dialog (`InterviewEditors`) bekommt eine Checkbox mit dem effektiven
  Präferenzwert als Vorbelegung; unberührt = kein expliziter Wert. Die Chat-Pane bekommt einen
  Toggle mit Reset und Quellen-Hinweis.
- **Konsequenzen:** Zwei kleine UI-Flächen, beide über bestehende API-Wrapper bzw. eine neue
  `setMemory`-Methode.

### D10 — Kein neues MCP-Präferenz-Tool

- **Entscheidung:** Die bestehenden `preference.get/set/registry/set_default` decken die
  Anforderung 2 vollständig ab.

## Interface Contracts (Datei:Symbol, Signatur, Fehlerpfade)

### 4.1 Präferenz

**Neu: `backend/application/interview_memory.py`**

```python
INTERVIEW_MEMORY_ENABLED_KEY: Final[str] = "interview.memory_enabled"

def register_interview_memory_preference_keys() -> None: ...

def effective_memory_enabled(ctx: AuthContext, session: InterviewSession) -> bool | None: ...
```

Registrierte Definition:

```python
PreferenceKey(
    key=INTERVIEW_MEMORY_ENABLED_KEY,
    value_type="bool",
    default=True,
    levels=frozenset({
        PREFERENCE_SCOPE_GLOBAL,
        PREFERENCE_SCOPE_WORKSPACE,
        PREFERENCE_SCOPE_USER,
    }),
    mode="override",
    ui_editor="checkbox",
    owner="SPEC-interview-memory-toggle",
)
```

- `register_interview_memory_preference_keys()` ist idempotent: `get_preference_key(key)` wird
  versucht, bei `ValidationError` wird `register_preference_key(spec)` aufgerufen (Muster
  `backend/memory/apps.py:258-262`). Doppelte Registrierung wäre `ImproperlyConfigured`; der
  Guard verhindert das bei wiederholtem `ready()` in Tests.
- `effective_memory_enabled` **wirft nie** und liefert `bool | None`:
  - `session.memory_enabled is not None` → dieser Wert;
  - sonst `resolve_for(tenant_id=ctx.tenant_id, workspace_id=session.workspace_id,
    user_id=ctx.user_id, key=INTERVIEW_MEMORY_ENABLED_KEY)` → `bool(value)`;
  - bei Exception: WARNING und `None` („nicht auflösbar", nicht „aus").
- Aufrufer-Regel: Für die Injektion wird `None` zu `False` (fail-closed); für das
  `INTERVIEW_CHAT_TURN`-Payload bleibt `None` erhalten (`memory_enabled: null`), damit die
  Konsolidierung nicht dauerhaft unterdrückt wird (D5/D6).
- Die Präferenz ist ein **Default, keine Obergrenze**: `session.memory_enabled` gewinnt gegen
  jede Präferenz-Ebene. Erzwingen lässt sich „an" nur über die bestehenden `memory.*`-Schalter
  (Workspace `enabled`, Slot-Disables, User-Opt-out) — der Interview-Schalter verengt nur.
- Aufrufstelle der Registrierung: `backend/application/apps.py:ApplicationConfig.ready()`
  (siehe `:28`), neben den bestehenden Registrierungen.

### 4.2 Modell + Migration

**`backend/persistence/models.py:3473` `InterviewSession` (Erweiterung, additiv)**

```python
memory_enabled = models.BooleanField(
    null=True,
    blank=True,
    default=None,
    help_text=(
        "Per-session memory switch: NULL = follow the "
        "'interview.memory_enabled' preference, True/False = explicit "
        "session choice. Can only narrow the memory injection policy, "
        "never widen it."
    ),
)
```

**Migration:** `backend/persistence/migrations/0162_interview_session_memory_enabled.py`
(`AddField`, nullable, ohne Default, ohne Backfill). Bestehende Zeilen werden `NULL`.

Fehlerpfade: keine (nullable Spalte, kein Constraint).

### 4.3 Injection-Policy

**`backend/memory/injection_policy.py`**

```python
InjectionReason = Literal[
    "ok", "hard_off", "system_disabled", "workspace_disabled",
    "workspace_slot_disabled", "user_opted_out", "user_slot_disabled",
    "policy_unavailable", "slot_missing",
    "session_disabled",  # neu
]

def resolve_injection(
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    user_id: UUID | None,
    slot_name: str | None,
    session_memory_enabled: bool | None = None,
) -> InjectionDecision: ...
```

- **Regel:** `session_memory_enabled is False` liefert
  `InjectionDecision(inject=False, scopes=(), reason="session_disabled")` als **letzten** Check
  vor dem Erfolgs-Return (nach `user_slot_disabled`, vor der Scope-Berechnung). `True`/`None`
  ändern nichts.
- **Nicht auflösbare Präferenz:** Die Aufrufer übergeben in diesem Fall `False` (fail-closed,
  D5); das Ledger meldet daher `session_disabled`. Das WARNING-Log der Auflösung nennt die
  Ursache, und das Event-Payload trägt `null`, damit die Konsolidierung weiterläuft.
- **Invariante:** Der Parameter kann nur `inject=True` zu `False` machen, nie umgekehrt. Bei
  bereits blockierender Policy bleibt der spezifischere Grund erhalten (z. B.
  `workspace_disabled`).
- **Fehlerpfade:** unverändert; der Parameter ist rein und löst keinen Lookup aus.

### 4.4 Context-Builder

**`backend/memory/context_builder.py`**

```python
def build_memory_context_result(
    tenant_id: UUID,
    workspace_id: UUID,
    user_id: UUID | None,
    query_text: str,
    *,
    slot_name: str | None = None,
    config: Any | None = None,
    artifact_id: UUID | str | None = None,
    entity_type: str = "",
    session_memory_enabled: bool | None = None,
) -> MemoryContextResult: ...

def build_memory_context(
    tenant_id: UUID,
    workspace_id: UUID,
    user_id: UUID | None,
    query_text: str,
    *,
    slot_name: str | None = None,
    config: Any | None = None,
    artifact_id: UUID | str | None = None,
    entity_type: str = "",
    session_memory_enabled: bool | None = None,
) -> str: ...
```

- Beide reichen den Wert an `resolve_injection` weiter.
- **Ledger:** Bei `session_disabled` erscheint
  `suppressed: [{"slot": "<slot_name>", "reason": "session_disabled"}]`; `scopes` bleibt `[]`,
  `count` bleibt `0`.
- **Fehlerpfade:** unverändert fail-open (nie werfen).

### 4.5 Prompt-Resolver

**`backend/application/prompt_resolver.py`**

```python
def _auto_memory_context(
    ctx: AuthContext,
    workspace_id: UUID | str | None,
    artifact_id: UUID | str | None,
    entity_type: str,
    data_kwargs: dict[str, Any],
    slot_name: str,
    config_values: dict[str, Any],
    session_memory_enabled: bool | None = None,
) -> Any | None: ...

def resolve_and_render(
    slot_name: str,
    ctx: AuthContext,
    workspace_id: UUID | str | None = None,
    *,
    config_overrides: dict[str, Any] | None = None,
    artifact_id: UUID | str | None = None,
    entity_type: str = "",
    append_language_directive: bool = False,
    session_memory_enabled: bool | None = None,
    **data_kwargs: Any,
) -> str: ...
```

- Der Parameter ist **explizit** deklariert (kein Member von `data_kwargs`), damit er nie als
  Template-Wert erscheint.
- **Fehlerpfade:** unverändert (`PromptSlotNotFoundError`; Memory fail-open).

### 4.6 Ableitungs-Fassade

**`backend/application/ai_derivation_service.py:AiDerivationService._resolve_and_render`**

```python
@staticmethod
def _resolve_and_render(
    ctx: AuthContext,
    name: str,
    workspace_id: UUID | None = None,
    *,
    config_overrides: dict[str, Any] | None = None,
    artifact_id: UUID | str | None = None,
    entity_type: str = "",
    append_language_directive: bool = False,
    session_memory_enabled: bool | None = None,
    **data_kwargs: Any,
) -> str: ...
```

Reicht den Wert an `resolve_and_render` weiter.

### 4.7 Interview-Session-Service

**`backend/application/interview_session_service.py:InterviewSessionMixin`**

```python
@atomic_transaction
def start(
    self,
    ctx,
    artifact_type: str | None,
    workspace_id: UUID,
    session_kind: str = InterviewSession.SESSION_KIND_SINGLE,
    seed_context: dict | None = None,
    memory_enabled: bool | None = None,
) -> InterviewSession: ...

@atomic_transaction
def set_memory_enabled(
    self, ctx, session_id: UUID, memory_enabled: bool | None
) -> dict[str, Any]: ...

def get_state(self, ctx, session_id: UUID) -> dict[str, Any]: ...
```

- `start`: `memory_enabled` muss `bool` oder `None` sein, sonst `ValidationError`; der Wert wird
  in beiden Zweigen (`_start_multi_session`, `_start_single_session`) in
  `InterviewSession.objects.create(...)` persistiert.
- `set_memory_enabled`:
  - `NotFoundError` für unbekannte Session (`_get_session`);
  - `ValidationError` bei nicht-bool/nicht-null;
  - `ValidationError` bei Status ≠ `in_progress`;
  - schreibt `memory_enabled`, bumpt `version` (`F("version") + 1`,
    `update_fields=["memory_enabled", "modified_at", "version"]`, danach
    `refresh_from_db(fields=["version"])`) und gibt `get_state(ctx, session_id)` zurück
    (Muster `set_target`, `:438-511`).
- `get_state`: beide Zweige (single `:294-321`, multi `:279-292`) erhalten die Felder
  `memory_enabled` (`bool | null`) und `memory_enabled_effective` (`bool`).

**Eine Quelle für die State-Felder** (gegen Form-Drift in vier inline gebauten States):

```python
# backend/application/interview_session_service.py (InterviewSessionMixin)
def _memory_state_fields(self, ctx, session: InterviewSession) -> dict[str, Any]:
    resolved = effective_memory_enabled(ctx, session)  # bool | None
    return {
        "memory_enabled": session.memory_enabled,
        # Fail-closed-Anzeige: „nicht auflösbar" wird wie „aus" dargestellt
        # (WARNING im Log); der Rohwert bleibt in memory_enabled sichtbar.
        "memory_enabled_effective": False if resolved is None else resolved,
    }
```

Verwendet von: `get_state` (beide Zweige), `_generate_multi_chat_turn` (state-Dict,
`interview_service.py:661-673`), REST `_started_session_state`
(`backend/rest_api/interview_views.py:99-145`), MCP `_started_session_state`
(`backend/mcp_server/tools/interview.py:427-449`).

Fehlerpfade: `effective_memory_enabled` wirft nie; die State-Reads bleiben read-only.

### 4.8 Interview-Service (Chat, Multi, Grounding)

**Gemeinsamer Tri-State-Vertrag für alle drei Memory-Consumer:**

```python
flag = effective_memory_enabled(ctx, session)   # bool | None   (§4.1)
narrowing = False if flag is None else flag      # Injektion: None → fail-closed
```

- `flag` ist der Effektivwert: `True`/`False` = aufgelöst, `None` = nicht auflösbar
  (Q1-Fehler, WARNING).
- Für **jede Injektion** gilt `narrowing = False if flag is None else flag`:
  `None` wirkt wie `False` (fail-closed, D5). **Kein Consumer gibt `None` ungefiltert an die
  Policy.**
- Nur das **Event-Payload** des Chat-Turns trägt `flag` unverändert (`null` bzw. Key weg), damit
  die Konsolidierung nicht dauerhaft unterdrückt wird (D6). Grounding hat kein Event-Payload.

**`backend/application/interview_service.py`**

```python
def _chat_turn_prompt(
    self, ctx, session, user_message, phase, missing,
    *, session_memory_enabled: bool | None = None,
) -> str: ...

def generate_chat_turn(self, ctx, session_id: UUID, user_message: str) -> dict[str, Any]: ...

def _generate_multi_chat_turn(
    self, ctx, session: InterviewSession, user_message: str
) -> dict[str, Any]: ...
```

- `generate_chat_turn` und `_generate_multi_chat_turn` berechnen **einmal für Prompt und
  Payload** `flag = effective_memory_enabled(ctx, session)` (`bool | None`) und übergeben
  `narrowing = False if flag is None else flag` an `_chat_turn_prompt` bzw.
  `get_multi_protocol_prompt`. (`get_state` löst für die State-Felder separat auf; das ist nur
  die Anzeige, nicht die Injektionsentscheidung.)
- Das `INTERVIEW_CHAT_TURN`-Payload (single `:407-443`, multi `:631-650`) erhält zusätzlich
  `"memory_enabled": flag` — bei nicht auflösbarer Präferenz `null`, nie ein erfundenes `false`
  (D5/D6).
- `_chat_turn_prompt` ruft
  `build_memory_context(..., session_memory_enabled=session_memory_enabled)`.

**`backend/application/interview_multi_protocol.py`**

```python
def get_multi_protocol_prompt(
    ctx: Any,
    workspace_id,
    user_message: str,
    transcript: list,
    session_memory_enabled: bool | None = None,
) -> str: ...
```

Reicht den Wert an `resolve_and_render(_MULTI_PROTOCOL_SLOT, ..., session_memory_enabled=...)`
weiter.

**`backend/application/interview_grounding_service.py:InterviewGroundingMixin._rank_candidates_with_ai`**

Berechnet denselben Tri-State und übergibt `session_memory_enabled=narrowing` an
`AiDerivationService._resolve_and_render(...)`. Ein `None` (nicht auflösbar) darf hier **nicht**
als „keine Verengung" durchrutschen; die Injektion ist fail-closed, das WARNING-Log nennt die
Ursache. Fehlerpfade unverändert fail-open.

### 4.9 Memory-Projektor

**`backend/memory/projector.py:MemoryProjector.handle_event`**

```python
payload = event.payload or {}
if payload.get("memory_enabled") is False:
    return  # Sitzung hat Gedächtnis explizit abgeschaltet -- keine Konsolidierung
```

- Position: nach dem Dedup-Check und dem Payload-Read, vor Interaction-Text-Aufbau und vor jedem
  Settings-/Tenant-Lookup.
- **Nur explizites `False` unterdrückt.** `None` (nicht auflösbare Präferenz, D5) und ein
  fehlender Key (Alt-Events) konsolidieren unverändert. Kein Dedup-Marker nötig (keine
  Nebenwirkung).

### 4.10 REST-Fassade

**`backend/rest_api/interview_views.py`**

```python
class InterviewStartRequestSerializer(serializers.Serializer):
    ...
    memory_enabled = serializers.BooleanField(required=False, allow_null=True, default=None)

class InterviewStateSerializer(serializers.Serializer):
    ...
    memory_enabled = serializers.BooleanField(required=False, allow_null=True)
    memory_enabled_effective = serializers.BooleanField(required=False)

class InterviewSessionSummarySerializer(serializers.Serializer):
    ...
    memory_enabled = serializers.BooleanField(required=False, allow_null=True)

class InterviewMemoryRequestSerializer(serializers.Serializer):
    """Body von POST /interviews/{id}/memory/."""
    memory_enabled = serializers.BooleanField(required=True, allow_null=True)
```

- `create()` (`:375-399`) reicht `memory_enabled=request.data.get("memory_enabled")` an
  `InterviewService().start(...)` weiter.
- Neue Action:

```python
@action(detail=True, methods=["post"], url_path="memory")
def memory(self, request: Request, pk: str, **kwargs: Any) -> Response: ...
```

  - Route: `POST /api/v1/interviews/{id}/memory/`
  - `pk` ungültig → 400 (`parse_uuid_param`);
  - Key `memory_enabled` fehlt im Body → 400 `ValidationError`
    (Achtung: `null` ist ein gültiger Wert und darf nicht wie „fehlt" behandelt werden);
  - Service-`ValidationError` → 400, `NotFoundError` → 404 über `_service_error_response`;
  - Antwort: State-Dict mit `id` statt `session_id` (Normalisierung wie `_state_dict`);
  - **Audit:** kein Eintrag im REST-Pfad (der `InterviewViewSet` schreibt für keine Action Audit-Zeilen, auch `set_target` nicht); der MCP-Zwilling `interview.set_memory` schreibt `write_mcp_audit` (§4.11).
- `_session_to_dict` (`:49-82`) ergänzt `memory_enabled` (roh).
- Die Serializer bleiben dokumentationsgebunden (Konvention des Moduls); die Handler lesen
  `request.data` direkt.

### 4.11 MCP-Toolgruppe

**`backend/mcp_server/tools/interview.py`**

`interview.start`-Schema erweitert:

```json
"memory_enabled": {
  "type": ["boolean", "null"],
  "description": "Per-session memory switch. true/false = explicit session choice, null/omitted = follow the 'interview.memory_enabled' preference. Can only narrow the memory policy, never widen it."
}
```

`_handle_start` reicht `memory_enabled=params.get("memory_enabled")` an `start(...)` weiter.

Neues Tool in `_TOOL_MAP` und `_TOOL_SCHEMAS`:

```json
{
  "name": "interview.set_memory",
  "description": "Set or reset this interview session's memory switch (write). false disables all memory scopes (artifact, workspace, user) for the session's future turns; true re-enables only up to the existing policy; null follows the 'interview.memory_enabled' preference again. In-progress sessions only.",
  "inputSchema": {
    "type": "object",
    "properties": {
      "session_id": {"type": "string", "description": "UUID of the interview session."},
      "memory_enabled": {"type": ["boolean", "null"], "description": "true/false = explicit session choice; null = follow the preference again."}
    },
    "required": ["session_id", "memory_enabled"]
  }
}
```

```python
def _handle_set_memory(
    self, *, params: dict[str, Any], auth_context, api_key: str
) -> ToolResult: ...
```

- `require_uuid(params, "session_id")`;
- fehlender Key `memory_enabled` → `VALIDATION_ERROR`
  (`"Required parameter 'memory_enabled' is missing."`);
- `NotFoundError` → `NOT_FOUND`, `ValidationError` → `VALIDATION_ERROR`;
- `write_mcp_audit(ctx=auth_context, operation="update", entity_type="InterviewSession",
  entity_id=session_id, tool_name="interview.set_memory", api_key=api_key)`;
- Antwort: `ToolResult.ok(state)`.

`_session_to_dict` (`:51-59`) ergänzt `memory_enabled` (roh).

**`backend/mcp_server/tool_registry.py:GROUP_SPECS`** (`:845-862`): `interview.set_memory` in
`write_tools` aufnehmen (Write-Gate; ohne Eintrag wäre es zwar fail-closed write-gated, aber die
Gruppen-Spezifikation wäre unvollständig).

**Parity-Matrix:** `backend/mcp_server/tests/entity_surface_matrix.py:1275-1285`:
`"interview.set_memory": (("POST", "/api/v1/interviews/{id}/memory/"),)`.

**Manifest:** `python manage.py export_tool_manifest` → `docs/agent-templates/tool-manifest.json`
(Gruppe `interview`: 11 → 12, Katalog 366 → 367). Drift-Gate:
`backend/mcp_server/tests/test_tool_manifest_drift.py`.

### 4.12 Frontend

**`frontend/src/api/interviews.ts`**

```ts
export interface InterviewState {
  // ... bestehende Felder
  /** Roh gesetzter Session-Wert: null = Präferenz folgen. */
  memory_enabled?: boolean | null;
  /** Aufgelöster Interview-Schalter (Präferenz-Fallback), NICHT die volle Policy-Antwort. */
  memory_enabled_effective?: boolean;
}

export interface InterviewSummary {
  // ... bestehende Felder
  memory_enabled?: boolean | null;
}

start(
  workspaceId: UUID,
  artifactType: string | null,
  sessionKind: "single" | "multi" = "single",
  memoryEnabled?: boolean | null
): Promise<InterviewState>;

setMemory(id: UUID, memoryEnabled: boolean | null): Promise<InterviewState>;
```

- `start` nimmt `memory_enabled` **nur** in den Body, wenn `memoryEnabled !== undefined`
  (bestehende Body-Pins in `interviews.test.ts` bleiben gültig).
- `setMemory` → `apiClient.post(`/interviews/${id}/memory/`, { memory_enabled: memoryEnabled })`.

**`frontend/src/components/InterviewEditors/InterviewEditors.tsx`**

- Im Start-Dialog eine Checkbox `data-testid="interview-memory-start-toggle"` mit Label
  `interview.memory.startLabel`.
- Vorbelegung: `usePreferenceValue<boolean>("interview.memory_enabled", true)`
  (`frontend/src/queries/preferences.ts:100`).
- Lokaler Zustand `memoryChoice: boolean | null | undefined` startet als **`undefined`**
  („unberührt"). Beim Klick wird er explizit (`true`/`false`); `handleStart` gibt ihn als
  viertes Argument an `interviewsApi.start(...)`. `null` ist **nicht** der Unberührt-Wert —
  es ist ausschließlich der Reset-Wert der Chat-Pane, und `start()` lässt nur `undefined` aus
  dem Body weg (AC-15).

**`frontend/src/components/InterviewWidget/InterviewChatPane.tsx`**

- Kompakte Zeile über der Eingabezeile, **nur gerendert solange `interview.status ===
  "in_progress"`** (sonst wäre der Write garantiert abgelehnt, AC-10; gleiche Sichtbarkeitsregel
  wie der bestehende Abandon-Button in `InterviewDetail`):
  - Checkbox/Switch `data-testid="interview-memory-toggle"` mit Label
    `interview.memory.title` (Wert: `interview.memory_enabled_effective ?? true`),
  - Quellen-Hinweis `data-testid="interview-memory-source"`:
    `interview.memory.inherited` wenn `memory_enabled == null`, sonst
    `interview.memory.sessionValue`,
  - Policy-Hinweis `data-testid="interview-memory-policy-hint"` mit Text
    `interview.memory.policyHint`, über `aria-describedby` an den Toggle gebunden
    (der Hinweis ist damit gerendert, nicht nur definiert),
  - Reset-Button `data-testid="interview-memory-reset"` nur wenn `memory_enabled != null`.
- Umschalten ruft `interviewsApi.setMemory(interview.id, next)` und danach
  `onStateChange(state)`; Fehler erscheinen in der bestehenden Fehlerzeile (`role="alert"`).
  Während des Writes ist die Zeile deaktiviert.

**i18n** (`frontend/src/i18n/locales/de.json`, `en.json`; das Registry-Label ist ein
**literaler Key mit Punkt** unter `preferences.key`, Muster `ui.ids.show_readable`,
`de.json:4136-4141`):

| Key | DE (Vorschlag) | EN (Vorschlag) |
|---|---|---|
| `preferences.key` → `"interview.memory_enabled"` (literal) | Interview-Gedächtnis standardmäßig nutzen | Use interview memory by default |
| `interview.memory.title` | Gedächtnis | Memory |
| `interview.memory.startLabel` | Gedächtnis für dieses Interview nutzen | Use memory for this interview |
| `interview.memory.inherited` | Standard aus deinen Einstellungen | Default from your settings |
| `interview.memory.sessionValue` | Für dieses Interview gewählt | Chosen for this interview |
| `interview.memory.reset` | Auf Standard zurücksetzen | Reset to default |
| `interview.memory.policyHint` | Die Voreinstellung ist ein Default, keine Obergrenze: Deine Auswahl hier gewinnt. Workspace- oder globale Memory-Einstellungen können das Gedächtnis trotzdem abschalten. | The default is a preference, not a ceiling: your choice here wins. Workspace or global memory settings can still disable memory. |

## Datenfluss

```
REST/MCP-Request (start | chat | grounding | memory-action)
        │
        ▼
InterviewService (Session-Service)
        │  flag = effective_memory_enabled(ctx, session)        [§4.1, D5]
        │      ├─ session.memory_enabled != NULL → dieser Wert
        │      └─ sonst Q1 resolve_for(interview.memory_enabled)
        │              user > workspace > global > Default(true)
        │              Exception → WARNING + None („nicht auflösbar")
        │  narrowing = False if flag is None else flag   (Injektion fail-closed)
        │
        ├─ Chat single:  _chat_turn_prompt(..., session_memory_enabled=narrowing)
        │        └─ build_memory_context → build_memory_context_result
        │                └─ resolve_injection(..., session_memory_enabled=narrowing)
        │
        ├─ Chat multi:   get_multi_protocol_prompt(..., session_memory_enabled=narrowing)
        │        └─ resolve_and_render → _auto_memory_context
        │                └─ build_memory_context_result(...)
        │
        ├─ Grounding:    _resolve_and_render(..., session_memory_enabled=narrowing)
        │                └─ (derselbe Resolver-Pfad)
        │
        ▼
resolve_injection:  hard_off → slot_missing → system_disabled → workspace_disabled
                    → workspace_slot_disabled → user_opted_out → user_slot_disabled
                    → session_disabled (neu; nur wenn alles darüber durchgelassen hätte)
                    → ok
        │
        ├─ inject=False, reason="session_disabled"
        │      └─ Ledger: suppressed = [{slot, "session_disabled"}], scopes = [], count = 0
        │
        └─ inject=True → MemoryBackend.query je erlaubtem Scope
                 (artifact → workspace → user) → Render → <memory>-Block
        │
        ▼
LLM-Aufruf (unverändert)
        │
        ▼
Transkript + INTERVIEW_CHAT_TURN-Event (Payload memory_enabled = flag, auch null)
        │
        ▼
MemoryProjector: memory_enabled is False → kein Consolidation-Task
                 None / Key fehlt → konsolidieren (wie Alt-Events)
```

## Acceptance Criteria (nummeriert, testbar)

Jedes Kriterium nennt den zugehörigen Interface-Contract.

**AC-1 (Präferenz registriert) → §4.1**
Given die Anwendung ist gestartet (`ApplicationConfig.ready()` gelaufen).
When `GET /api/v1/preference-values/registry/` (oder MCP `preference.registry`) aufgerufen wird.
Then enthält `keys` einen Eintrag `interview.memory_enabled` mit `type="bool"`, `default=true`,
`levels=["global","user","workspace"]` (sortiert, wie der Registry-Read serialisiert),
`mode="override"`, `ui_editor="checkbox"`.
And ein erneuter `ready()`-Lauf in Tests löst kein `ImproperlyConfigured` aus.

**AC-2 (Präferenz REST lesbar/schreibbar) → §4.1**
Given ein User mit Rolle in einem Workspace.
When `PATCH /api/v1/users/me/preference-values/ {"values": {"interview.memory_enabled": false}}`
gesendet wird.
Then antwortet der Call 200 und `GET /api/v1/workspaces/{id}/preference-values/effective/`
liefert für den Key `{"value": false, "source": "user"}`.
And ein Nicht-Bool-Wert (`"no"`) wird mit 400 abgelehnt und nichts geschrieben.

**AC-3 (Präferenz MCP-Parität) → §4.1**
Given ein MCP-Client mit Schreibrecht.
When `preference.set` mit `interview.memory_enabled=false` aufgerufen wird.
Then liefert `preference.get` für den Key `false`.
And es wurde kein neues MCP-Tool dafür benötigt.

**AC-4 (Start ohne expliziten Wert) → §4.2, §4.7**
Given die effektive Präferenz ist `false`.
When eine Session ohne `memory_enabled` gestartet und `interview.get_state` gelesen wird.
Then ist `memory_enabled == null` und `memory_enabled_effective == false`.

**AC-5 (Start mit explizitem Wert) → §4.7**
Given die Präferenz ist `true`.
When die Session mit `memory_enabled=false` gestartet wird.
Then persistiert die Zeile `memory_enabled=false` und der State meldet beide Felder `false`.

**AC-6 (Nur verengen, nie erweitern) → §4.3**
Given `WorkspaceMemorySettings.enabled=false` (oder User `memory.enabled=false` bei
`memory.allow_user_opt_out=true`).
When eine Session mit `memory_enabled=true` einen Chat-Turn ausführt.
Then wird kein Memory-Block injiziert und der Ledger nennt `workspace_disabled` (bzw.
`user_opted_out`), nicht `ok`.

**AC-7 (Alle drei Scopes aus) → §4.3, §4.4**
Given es existieren Memory-Einträge im `artifact`-, `workspace`- und `user`-Scope.
When `memory_enabled=false` gesetzt ist und ein Chat-Turn den Prompt baut.
Then ruft der Context-Builder `MemoryBackend.query` für keinen Scope auf und
`memory_context` ist `""`.

**AC-8 (Ledger-Grund) → §4.3, §4.4**
Given eine sonst erlaubende Memory-Policy (Workspace enabled, kein User-Opt-out, Slot nicht
disabled) und `memory_enabled=false`.
When ein REST- oder MCP-Chat-Turn läuft.
Then enthält `memory_injected.suppressed` `{"slot": "interview.chat_turn",
"reason": "session_disabled"}`; im Multi-Mode `{"slot": "interview.protocol.multi", ...}`
und beim Grounding `{"slot": "interview.grounding_rank", ...}`.
And `scopes == []` und `count == 0` für diesen Turn.

**AC-9 (Änderung mitten in der Session) → §4.7, §4.10, §4.11**
Given eine `in_progress`-Session.
When `POST /interviews/{id}/memory/ {"memory_enabled": false}` (oder MCP
`interview.set_memory`) aufgerufen wird.
Then antwortet der Call mit dem State (`memory_enabled=false`, `memory_enabled_effective=false`)
und der nächste Turn injiziert nichts.
And ein Folgeaufruf mit `null` setzt das Feld auf `NULL`, und `memory_enabled_effective` folgt
wieder der Präferenz.

**AC-10 (Beendete Session) → §4.7**
Given eine `completed`/`abandoned`-Session.
When der Memory-Schalter gesetzt werden soll.
Then antwortet der Call 400 `VALIDATION_ERROR` (MCP: `VALIDATION_ERROR`) und der gespeicherte
Wert bleibt unverändert.

**AC-11 (Ungültiger Wert / fehlender Key) → §4.7, §4.10, §4.11**
Given `memory_enabled: "yes"` oder ein Body ohne den Key `memory_enabled`.
Then 400 `VALIDATION_ERROR`, nichts wird geschrieben.
And `{"memory_enabled": null}` ist gültig (Reset).

**AC-12 (Rückwärtskompatibilität) → §4.2**
Given eine vor der Migration gestartete Session (nach Migration `NULL`) und keine gesetzte
Präferenz.
When State gelesen und ein Turn ausgeführt wird.
Then ist `memory_enabled_effective=true` und das Verhalten entspricht dem Stand vor diesem
Feature.

**AC-13 (Konsolidierung respektiert den Schalter) → §4.9**
Given ein Chat-Turn einer Session mit Effektivwert `false`.
When der MemoryProjector das `INTERVIEW_CHAT_TURN`-Event verarbeitet.
Then wird kein Consolidation-Task enqueued.
And bei Effektivwert `true`/`null` oder einem Alt-Payload ohne `memory_enabled` verhält sich der
Projektor unverändert.

**AC-14 (Tool-Manifest und Zähler) → §4.11**
Given die Codeänderung.
When `python manage.py export_tool_manifest` läuft.
Then enthält das Manifest `interview.set_memory`, die Gruppe `interview` 12 Tools und der
Katalog 367 Tools / 50 Gruppen; Drift-Gate und alle Tool-Zähler-Pins sind angepasst und grün.

**AC-15 (Frontend Start) → §4.12**
Given `interview.memory_enabled=false` ist effektiv.
When der Start-Dialog geöffnet wird.
Then ist `interview-memory-start-toggle` aus; ein unberührter Dialog (`memoryChoice ===
undefined`) sendet keinen expliziten Wert (kein `memory_enabled` im POST-Body), ein Klick setzt
`memory_enabled: true` im Body.

**AC-16 (Frontend Chat) → §4.12**
Given der State einer `in_progress`-Session mit `memory_enabled=null` und
`memory_enabled_effective=false`.
When die Chat-Pane rendert.
Then zeigt `interview-memory-toggle` „aus", `interview-memory-source` den Geerbt-Hinweis und
`interview-memory-policy-hint` den Policy-Text, der per `aria-describedby` am Toggle hängt;
nach dem Umschalten ruft die UI `POST /interviews/{id}/memory/` und übernimmt den
zurückgegebenen State; `interview-memory-reset` erscheint erst bei explizitem Session-Wert.
And Given der Status ist `completed`/`abandoned`, Then werden Toggle und Reset gar nicht
gerendert.

**AC-17 (i18n + `data-testid`) → §4.12**
Given Sprache DE oder EN.
Then lösen alle neuen `interview.memory.*`-Labels auf (kein roher Key), das Registry-Label
steht als **literaler** Key `"interview.memory_enabled"` unter `preferences.key`, und jedes
interaktive Element trägt ein `data-testid`.

**AC-18 (E2E-Impact) → §7**
Given die visuelle Regression der Interviews-Route.
Then ist der Snapshot `route-interviews-*` aktualisiert und die bestehenden E2E-Specs bleiben
grün.

**AC-19 (Nicht auflösbare Präferenz) → §4.1, §4.8, §4.9**
Given `session.memory_enabled` ist `null` und `resolve_for("interview.memory_enabled")` wirft
(Q1 nicht verfügbar).
When ein Chat-Turn läuft.
Then ist `memory_enabled_effective=false`, ein WARNING wird geloggt, es wird kein Memory
injiziert, und das `INTERVIEW_CHAT_TURN`-Payload trägt `memory_enabled: null` (nicht `false`),
sodass der Projektor die Konsolidierung ausführt wie bei einem Alt-Event.

### Abdeckungs-Checkliste

| Vertrag | ACs |
|---|---|
| §4.1 Präferenz | AC-1, AC-2, AC-3, AC-19 |
| §4.2 Modell/Migration | AC-4, AC-12 |
| §4.3 Policy | AC-6, AC-7, AC-8 |
| §4.4 Context-Builder | AC-7, AC-8 |
| §4.5–§4.6 Resolver-Fassade | AC-8 (multi/grounding), AC-6 |
| §4.7 Session-Service | AC-4, AC-5, AC-9, AC-10, AC-11, AC-19 |
| §4.8 Interview-Service | AC-5, AC-7, AC-8, AC-13, AC-19 |
| §4.9 Projektor | AC-13, AC-19 |
| §4.10 REST | AC-2, AC-9, AC-11 |
| §4.11 MCP | AC-3, AC-9, AC-11, AC-14 |
| §4.12 Frontend | AC-15, AC-16, AC-17 |
| §7 E2E | AC-18 |

## Teststrategie

### Backend (pytest)

- **Neu `backend/application/tests/test_interview_memory_toggle.py`:**
  - Präferenz registriert, Default `true`, Auflösung `user > workspace > global`;
  - `start` persistiert `None`/`true`/`false` in beiden Session-Kinds;
  - `set_memory_enabled` (Update, Reset, ungültiger Typ, beendete Session, unbekannte Session);
  - `get_state` liefert beide Felder in beiden Zweigen;
  - `_memory_state_fields` in allen vier State-Shapes;
  - `_chat_turn_prompt`/`get_multi_protocol_prompt`/`_rank_candidates_with_ai` reichen den Wert
    durch (monkeypatchtes `build_memory_context` bzw. `resolve_and_render`); bei nicht
    auflösbarer Präferenz kommt in allen drei Pfaden `False` (nicht `None`) an;
  - `INTERVIEW_CHAT_TURN`-Payload: `memory_enabled=false` bei explizit aus, `null` bei nicht
    auflösbarer Präferenz (single + multi);
  - **Exception-Pfad (AC-19):** `resolve_for` wirft → `effective_memory_enabled` ist `None`
    (WARNING geloggt), `memory_enabled_effective=false`, Injektion fail-closed, und der
    Projektor-Konsolidierungspfad läuft wie bei einem Alt-Event.
- **`backend/memory/tests/test_injection_policy.py`:** `session_memory_enabled=False` →
  `session_disabled` trotz sonst erlaubter Policy; spezifischere Gründe bleiben; `True`/`None`
  unverändert.
- **`backend/memory/tests/test_injection_policy.py` (Invariante, AC-6):** mit
  `memory.allow_user_opt_out=false` gilt: Session `false` → `session_disabled` (Verengung trotz
  verbotenem Opt-out); Session `true` + User-Opt-out → `user`-Scope fehlt, aber kein Scope wird
  erweitert.
- **`backend/memory/tests/test_injection_ledger.py`:** `suppressed`-Eintrag mit
  `session_disabled`.
- **`backend/memory/tests/test_projector.py`:** Payload mit `memory_enabled=false` → kein Task;
  `memory_enabled=null`, fehlender Key und `true` → unverändert.
- **AST-Gate (Erweiterung `backend/memory/tests/test_build_memory_context_callers.py`):** jeder
  `build_memory_context*`-Aufruf mit `slot_name="interview.*"` muss auch
  `session_memory_enabled` übergeben.
- **`backend/rest_api/tests/test_interview_views.py`:** Start mit/ohne Feld, State-Keys, neue
  Action (Erfolg, fehlender Key, `null`, ungültiger Typ, beendete Session), Summary-Feld.
- **`backend/application/tests/test_interview_service_split_contracts.py`:** `EXPECTED_METHODS`
  um `set_memory_enabled` und `_memory_state_fields` erweitern (die Menge pinnt die öffentliche
  Service-Oberfläche exakt).
- **`backend/mcp_server/tests/test_interview_tool_group.py`:** Start-Schema und -Handler,
  `interview.set_memory` (Erfolg, fehlender Parameter, Fehler-Mapping, Audit-Aufruf).
- **Zähler-Pins 366 → 367:** `test_summary_tools.py:279`, `test_artifact_lifecycle_tools.py:46`,
  `test_artifact_summary_tool.py:241`, `test_tool_naming_and_descriptions.py:94`,
  `test_tool_manifest_drift.py:322`, `test_bulk_transition_tool.py:45`,
  `test_saved_view_tools.py:119,137`, `test_tool_schemas_explicit_production.py:111-113`,
  `test_artifact_bulk_update_tool.py:39`.
- **Write-Prefix-Pin:** `backend/mcp_server/tests/test_tool_registry_policy_consolidation.py:110`
  pinnt `len(_WRITE_TOOL_PREFIXES) == 198`; `interview.set_memory` ist ein Write-Tool → **199**
  (der Read-Pin `:123` bleibt bei 113).
- **Doku-Pins (366 → 367):** `docs/api/MCP-SURFACE.md:79, 539` (dort auch „342 MAPPED" → 343,
  da `interview.set_memory` einen REST-Zwilling hat), `docs/CODEBASE_OVERVIEW.md:21, 685, 1250`,
  `docs/clients/antigravity.md:52-53` + `antigravity.de.md`, `docs/clients/hermes.md:28, 87-88`
  + `hermes.de.md` (die Client-Docs werden aus `clients/registry.yaml` erzeugt) sowie die
  Zähler in `AGENTS.md`, `CLAUDE.md`, `README.md` und `.meta-config/project.yaml`.
- **Pflichtschritt statt Liste-Vertrauen:** `grep -rn '\b366\b' backend/mcp_server/tests docs`
  ausführen und **jede** Zeile bewerten (Zähler anpassen oder als historischen Stand markieren).
- **OpenAPI-Snapshot:** `python manage.py regenerate_openapi_fixtures` nach der neuen Action und
  den neuen Serializer-Feldern; `test_openapi_contract_snapshot.py` grün.
- **Parity/Manifest:** `entity_surface_matrix.py`-Eintrag, `test_entity_surface_parity.py`,
  `test_rest_write_surface_parity.py`, `test_tool_manifest_drift.py`.

### Frontend (Vitest)

- `frontend/src/api/interviews.test.ts`: `start` ohne viertes Argument (Body unverändert), mit
  `true`, `false` (und `null` als reiner Pass-through des API-Vertrags); `setMemory` POST-Pfad
  und Body.
- `frontend/src/components/InterviewWidget/InterviewChatPane.test.tsx`: Toggle ruft API, Reset
  sichtbar/nicht sichtbar, Fehlerpfad, deaktiviert während des Writes, `policyHint` per
  `aria-describedby` gebunden, und **Status-Guard**: bei `status="completed"` werden Toggle und
  Reset nicht gerendert.
- `frontend/src/components/InterviewEditors/InterviewEditors.test.tsx`: Start-Dialog-Checkbox
  (Vorbelegung aus Präferenz; `memoryChoice === undefined` → kein Feld im Body; Klick → explizit).
- `frontend/src/components/shared/PreferenceLevelSection/PreferenceLevelSection.test.tsx`:
  generischer Checkbox-Eintrag erscheint für den neuen Key (Registry-Fixture).

### E2E (Playwright)

- Kein neuer Pflicht-Flow; die Toggle-Fläche ist über Vitest abgedeckt.
- **Impact:** `e2e/tests/visual-regression.spec.ts` pinnt die Route `/interviews`
  (`route-interviews-chromium-*`). Ändert sich das Bild durch den Start-Dialog/Pane, ist der
  Snapshot bewusst neu zu erzeugen und im Commit zu begründen.

## Rückwärtskompatibilität

- **Migration:** additiv, nullable, ohne Default und ohne Backfill; bestehende Zeilen werden
  `NULL` (= Präferenz folgen, Default `true`) → kein Verhaltenswechsel beim Rollout.
- **Präferenz-Änderung wirkt rückwirkend:** Eine später auf `false` gesetzte Präferenz gilt
  auch für laufende `NULL`-Sessions. Das ist die Bedeutung von „Default" und wird in der UI-Hilfe
  benannt (R2).
- **API:** neue Request-Felder sind optional; neue Response-Keys sind additiv. Alte Clients
  ignorieren sie; MCP-Clients ohne `memory_enabled` verhalten sich wie bisher.
- **Alt-Events:** Outbox-Einträge ohne `memory_enabled` werden weiter konsolidiert.
- **Exakte Dict-Assertions:** bestehende Interview-Tests, die den State oder Start-Payload exakt
  vergleichen, müssen um die neuen Keys erweitert werden (additiv, keine Semantikänderung).
- **Tool-Zähler:** 366 → 367 in Tests und Doku; die MCP-Gruppe `interview` wächst von 11 auf 12.

## Offene Fragen + Risiken

### Offene Fragen

- **O1:** Soll der Schalter auch explizite `memory.write`/`memory.remember_interaction`-Aufrufe
  eines Agenten in derselben Session unterbinden? Diese Spec sagt **nein** (die Tools haben keinen
  Session-Bezug; das wäre ein eigenes Parameter-Design). Bestätigung im Review erbeten.
- **O2:** Gehört die Default-Auswahl in den generischen „Darstellung"-Präferenzabschnitt
  (diese Spec, D8) oder in `MemorySection`? Ein Umzug wäre eine reine Frontend-Änderung.
- **O3:** Soll `memory_enabled_effective` die **vollständige** Policy-Entscheidung
  (Workspace-Settings, User-Opt-out, Slots) widerspiegeln? Diese Spec sagt **nein** (nur
  Interview-Schalter); die UI-Copy darf daher nicht „Memory wird injiziert" versprechen.
- **O4:** REQ-ID-Vergabe für das Feature steht aus (`requirements`).
- **O5:** Soll `interview.list`/`interview.get` den effektiven Wert zeigen? Aktuell nur roh, um
  N+1-Lookups zu vermeiden (D7).
- **O6:** Gilt der Default auch für Sessions, die vor dem Feature liefen? Ja, bewusst
  (`NULL`), siehe Rückwärtskompatibilität.

### Risiken

- **R1 (stille Degradation bei der Injektion):** Ein Q1-Lookup-Fehler führt fail-closed zu
  einem Turn ohne Gedächtnis. Mitigation: WARNING-Log, Registrierungs-Test, Ledger-Grund, Doku;
  die Konsolidierung bleibt davon unberührt (Payload `null`, D5/D6).
- **R2 (rückwirkender Default):** Eine Präferenzänderung betrifft laufende `NULL`-Sessions.
  Bewusst, aber überraschend; UI-Hinweis nötig.
- **R3 (vergessener Consumer):** Drei Memory-Slots und vier inline gebaute State-Shapes sind
  Leck-Flächen. Mitigation: zentraler Helfer `_memory_state_fields`, AST-Gate, Ledger-Tests.
- **R4 (Zähler-Drift):** Acht+ Testdateien, der Write-Prefix-Pin (`198 → 199`) und mehrere
  Doku-Dateien (`MCP-SURFACE.md`, `CODEBASE_OVERVIEW.md`, Client-Docs aus `clients/registry.yaml`,
  AGENTS/CLAUDE/README) pinnen `366`. Mitigation: `grep`-Pflichtschritt in §7,
  Manifest-Regeneration, Drift-Gate.
- **R5 (breiter Resolver-Pfad):** `resolve_and_render` bedient alle AI-Slots. Mitigation:
  Default `None`, explizites Keyword (nie in `**data_kwargs`), bestehende Resolver-Tests bleiben
  unverändert grün.
- **R6 (Ledger nur bei offenem Ledger):** `session_disabled` erscheint nur, wenn die
  REST-Middleware, der MCP-Dispatch oder der Celery-Task ein Ledger öffnet (bestehende Semantik).
- **R7 (Schreibseite):** Alte Outbox-Events ohne Key werden weiter konsolidiert; Umschalten wirkt
  nur auf künftige Turns. Ein Umschalten nach einem Turn kann dessen Fakten nicht zurückholen.

## Trace-Anker

`spec-id: SPEC-interview-memory-toggle`

Der spätere Plan referenziert diesen Wert und die AC-Nummern.
