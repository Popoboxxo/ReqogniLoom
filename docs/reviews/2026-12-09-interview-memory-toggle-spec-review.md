# Spec-Review: Interview-Memory-Toggle (`SPEC-interview-memory-toggle`)

**Gegenstand:** `docs/specs/2026-12-08-interview-memory-toggle-design.md` (Status: Entwurf, 2026-12-08)
**Datum:** 2026-12-09
**Reviewer:** `concept-reviewer` (nur Review; die Spec selbst wurde nicht verändert)
**Verdikt:** **CHANGES_REQUESTED**

**Modus:** Vollständige Lektüre der Spec; anschließend stichprobenartige, read-only Verifikation
der `Datei:Zeile`-Belege gegen den Arbeitsbaum. Geprüft wurden alle sieben Dimensionen
(Vollständigkeit, Logik, Annahmen, Alternativen, Risiken, Machbarkeit, Konsistenz) plus
Template-Check, Threat-Model-Relevanz (D6) und die O1–O6-Fragen.

---

## Template-Check (§8, Master-Rule `spec-plan-workflow`)

| Check | Ergebnis |
|---|---|
| Pflichtsektionen: Problem/Ziel/Nicht-Ziele, Interface Contracts, Datenfluss, Acceptance Criteria, Offene Fragen + Risiken | **vorhanden** |
| Trace-Anker `spec-id: SPEC-interview-memory-toggle` | **vorhanden** (Z. 5, Z. 974) |
| Approval-Marker `Status: Entwurf \| APPROVED (Datum)` | **vorhanden und konsistent** (`Status: Entwurf (2026-12-08)`, Z. 3) |
| No-Placeholder in Pflichtsektionen | **ok** (die `...` in Code-Blöcken sind illustrative Signaturen, keine offenen Platzhalter) |
| Index-Eintrag `docs/specs/index.md` | **vorhanden** |

## Verifikations-Stichprobe der Belege

**Bestätigt (Auswahl):**

- `InterviewSession` ohne Memory-Feld: `backend/persistence/models.py:3473-3558` ✓
- Policy-Präzedenz: `backend/memory/injection_policy.py:12-17, 154-258` ✓
- `RENDER_SCOPES`-Renderreihenfolge: `backend/memory/context_builder.py:715-748` ✓
- Ledger: `backend/memory/injection_ledger.py:53-118` ✓
- Interview-Slots/HARD_OFF: `backend/application/prompt_slots.py:43-60, 193-214` ✓
- `get_state` multi `:279-292`, single `:294-321`; `set_target` `:438-511`:
  `backend/application/interview_session_service.py` ✓
- Chat-Payloads `:407-443` / `:631-650`, Multi-State `:661-673`,
  `_chat_turn_prompt` `:143-222`: `backend/application/interview_service.py` ✓
- `get_multi_protocol_prompt`: `backend/application/interview_multi_protocol.py:355-372` ✓
- `_resolve_and_render`: `backend/application/ai_derivation_service.py:3485` ✓
- `_auto_memory_context` `:334-389`, `resolve_and_render`: `backend/application/prompt_resolver.py:430` ✓
- REST: `_session_to_dict` `:49-82`, `_started_session_state` `:99-145`, Serializer `:176-221`,
  ViewSet `:334` ff., `create()` `:375-399`: `backend/rest_api/interview_views.py` ✓
- MCP: `_session_to_dict` `:51-59`, 11 Tools `:65-77`, `_started_session_state` `:427-449`:
  `backend/mcp_server/tools/interview.py` ✓
- `GROUP_SPECS` interview `:845-862`: `backend/mcp_server/tool_registry.py` ✓
- Parity-Matrix `:1275-1285`: `backend/mcp_server/tests/entity_surface_matrix.py` ✓
- Katalog 366 Tools / 50 Gruppen, interview 11: `docs/api/MCP-SURFACE.md:26, 138, 164` ✓
- Q1: `backend/application/preference_registry.py:46-59, 75-106`
  (`levels` werden als `sorted(spec.levels)` serialisiert → AC-1 `["global","user","workspace"]` korrekt,
  `backend/rest_api/preference_value_views.py:284`) ✓
- Registrierungsmuster: `backend/memory/apps.py:146-150, 152-262`; `backend/application/apps.py:28` ✓
- Projektor: `backend/memory/projector.py:121-129, 141-180` ✓
- Letzte Migration: `backend/persistence/migrations/0161_llm_settings_operator_configured.py` ✓
- Frontend: `frontend/src/queries/preferences.ts:100`,
  `frontend/src/api/preference-values.ts:104-145`,
  `frontend/src/api/interviews.ts:200-210`, `InterviewEditors.tsx:56-66`,
  `InterviewChatPane.tsx:237-239` (`role="alert"`), `e2e/tests/visual-regression.spec.ts:178` ✓

**Falsch:**

- `backend/memory/context_builder.py:56` enthält **nicht** `RENDER_SCOPES`; Zeile 56 ist Docstring
  (Fail-open). `RENDER_SCOPES` ist definiert in `backend/memory/injection_policy.py:56` und wird in
  `context_builder.py:74` importiert (siehe F7).

---

## Findings

### F1 [major] D5 × D6: Ein Präferenz-Lookup-Fehler unterdrückt dauerhaft die Konsolidierung

**Abschnitte:** D5 (Z. 155-164), D6 (Z. 166-175), §4.1 (Z. 242-246), §4.8 (Z. 471-477), §4.9 (Z. 499-511)
**Dimension:** Logik / Risiken

`effective_memory_enabled` liefert bei jeder Exception `False` (D5). Dieser Effektivwert geht als
`"memory_enabled": flag` in das `INTERVIEW_CHAT_TURN`-Payload (§4.8), und der Projektor verwirft jedes
Event mit `memory_enabled is False` (§4.9). Ein transienter Q1-Fehler führt damit nicht nur zu
„weniger Injektion" (gewollt, fail-closed), sondern zu **permanentem Datenverlust**: die Fakten des
Turns werden nie konsolidiert, obwohl niemand das Gedächtnis abgeschaltet hat. Zusätzlich meldet das
Ledger in diesem Fall `session_disabled`; die D5-Begründung „konsistent zu `policy_unavailable`"
stimmt nur für `inject=False`, nicht für den Grund.

**Fix:** Tri-State einführen: `effective_memory_enabled` liefert `bool | None` (`None` = nicht
auflösbar) oder `(value, resolved)`. Injektion bleibt fail-closed (`False` bei `None`), aber das
Payload trägt nur einen explizit aufgelösten Wert (`"memory_enabled": value if resolved else None`
bzw. Key weglassen), sodass der Projektor wie bei Alt-Events konsolidiert. Neue AC + Test für den
Exception-Pfad; Ledger-Grund dokumentieren oder `policy_unavailable` durchreichen.

### F2 [major] §4.12 vs. AC-15: „unberührt" ist `null`, der Wrapper lässt aber nur `undefined` weg

**Abschnitte:** D9, §4.12 (Z. 642-643, 652-653), AC-15 (Z. 824-828)
**Dimension:** Konsistenz

§4.12: `memoryChoice` startet als `null` (unberührt) und wird als viertes Argument übergeben;
`start()` nimmt `memory_enabled` nur in den Body, wenn `memoryEnabled !== undefined`. Da
`null !== undefined`, enthielte der unberührte Start-Body `memory_enabled: null` — AC-15 fordert
explizit „kein `memory_enabled` im POST-Body". Semantisch ist `null` beim Start gleichbedeutend mit
Weglassen, aber der AC wäre nicht erfüllbar.

**Fix:** `memoryChoice: boolean | null | undefined` mit Startwert `undefined`; `null` bleibt dem
Reset in der Chat-Pane vorbehalten (oder `start()` sendet nur bei `!== undefined && !== null` und
AC-15 wird präzisiert).

### F3 [minor] D1: „Policy-Default" ist faktisch nur ein überschreibbarer Default

**Abschnitte:** D1 (Z. 108-119), D2 (Z. 128-130), §4.1 (Z. 242-246)
**Dimension:** Konsistenz / Annahmen

D1 verspricht „Workspace und Tenant sollen einen Policy-Default setzen können". §4.1 löst aber
zuerst `session.memory_enabled` auf; ein explizites `true` der Session überschreibt eine
`false`-Präferenz auf Workspace-/Global-Ebene. Das entspricht dem bestätigten Auftrag („Default"),
aber „Policy-Default" suggeriert eine Obergrenze. Bei einem Datenschutz-Schalter ist die Erwartung
eines Admins sonst „false gilt".

**Fix:** In D1/§4.1 explizit: „Die Präferenz ist ein Default, keine Obergrenze; eine explizite
Session-Wahl gewinnt. Erzwingen lässt sich das nur über die bestehenden `memory.*`-Schalter."
UI-Hinweis (`policyHint`) entsprechend ergänzen.

### F4 [minor] AC-8 ohne Vorbedingung „Policy erlaubt sonst Injektion"; Invarianten-Test fehlt

**Abschnitte:** AC-8 (Z. 776-782), §4.3 (Z. 299-301), D4 (Z. 150-153)
**Dimension:** Vollständigkeit / Testbarkeit

AC-8 erwartet `session_disabled` im Ledger. §4.3 sagt, bei bereits blockierender Policy bleibt der
spezifischere Grund erhalten (z. B. `workspace_disabled`); in einem Workspace mit deaktiviertem
Memory schlägt AC-8 daher fehl. Außerdem fehlt ein Test für die in D4 betonte Invariante bei
`memory.allow_user_opt_out=false` (Session `false` → trotzdem `session_disabled`; Session `true` +
User-Opt-out → kein `user`-Scope, aber keine Erweiterung).

**Fix:** AC-8 um „Given eine sonst erlaubende Memory-Policy (Workspace enabled, kein User-Opt-out,
Slot nicht disabled)" ergänzen; zwei Policy-Tests in die Teststrategie aufnehmen.

### F5 [minor] §4.11: `write_mcp_audit`-Snippet unvollständig

**Abschnitt:** §4.11 (Z. 597-598)
**Dimension:** Machbarkeit

`write_mcp_audit` (`backend/mcp_server/tools/base.py:549-559`) verlangt `ctx: AuthContext` als erstes
Argument; das Snippet nennt nur `operation`, `entity_type`, `entity_id`, `tool_name`, `api_key`.
Wörtlich umgesetzt ergäbe das einen `TypeError`.

**Fix:** `write_mcp_audit(ctx=auth_context, operation="update", entity_type="InterviewSession",
entity_id=session_id, tool_name="interview.set_memory", api_key=api_key)`.

### F6 [minor] D3 „Ein Spalten-Update + Audit": Audit nur im MCP-Pfad

**Abschnitte:** D3 (Z. 138-139), §4.10, §4.11
**Dimension:** Konsistenz

`InterviewViewSet` schreibt keine Audit-Einträge (kein `audit` in
`backend/rest_api/interview_views.py`; auch `set_target` als Muster tut das nicht). Das MCP-Tool
schreibt `write_mcp_audit`, die REST-Action nicht. D3 verspricht Audit pauschal.

**Fix:** Entweder im Service `set_memory_enabled` über `ServiceBase._audit` schreiben (dann im
MCP-Handler `mcp_audit_handoff` statt doppeltem `write_mcp_audit`) oder D3 präzisieren: „Audit nur
über den MCP-Handler".

### F7 [minor] Ist-Stand: falscher Beleg `context_builder.py:56`

**Abschnitt:** Ist-Stand-Tabelle (Z. 84)
**Dimension:** Konsistenz

`backend/memory/context_builder.py:56` ist Docstring; `RENDER_SCOPES` liegt in
`backend/memory/injection_policy.py:56` und wird in `context_builder.py:74` importiert.

**Fix:** Beleg auf `injection_policy.py:56` (Definition) bzw. `context_builder.py:74` (Import) ändern.

### F8 [minor] Zähler-Pins unvollständig

**Abschnitte:** Teststrategie (Z. 894-898), R4 (Z. 962-963), Betroffene Subsysteme (Z. 76)
**Dimension:** Vollständigkeit

Konkret fehlt: `backend/mcp_server/tests/test_tool_registry_policy_consolidation.py:110` pinnt
`len(registry._WRITE_TOOL_PREFIXES) == 198`; `interview.set_memory` ist ein Write-Tool → 199.
Ebenso fehlen Doku-Pins: `docs/CODEBASE_OVERVIEW.md:21, 685, 1250`,
`docs/clients/antigravity.md:52-53` (+ `.de.md`), `docs/clients/hermes.md:28, 87-88` (+ `.de.md`),
`docs/api/MCP-SURFACE.md:79, 539` (366 → 367; „342 MAPPED" → 343, da `interview.set_memory` einen
REST-Zwilling hat).

**Fix:** Pin-Liste ergänzen oder als Pflichtschritt „`grep -rn '\b366\b' backend/mcp_server/tests docs`
und jede Zeile bewerten" in die Teststrategie aufnehmen.

### F9 [minor] §4.12: `interview.memory.policyHint` und `interview.memory.title` werden von der beschriebenen UI nicht verwendet

**Abschnitt:** §4.12 (i18n-Tabelle, Z. 668-678), D9
**Dimension:** Vollständigkeit

Die Tabelle definiert beide Keys, aber D9/§4.12 rendern nur `startLabel`, `inherited`,
`sessionValue`, `reset`. `policyHint` trägt genau die O3-Einschränkung („Workspace- oder globale
Einstellungen können das Gedächtnis weiterhin abschalten") und sollte in der Chat-Zeile erscheinen,
sonst verspricht der Toggle mehr, als `memory_enabled_effective` aussagt. Außerdem: `preferences.key`
nutzt literale Keys mit Punkten (Muster `ui.ids.show_readable`, `de.json:4136-4141`) — der neue
Eintrag muss als literaler Key `"interview.memory_enabled"` dort stehen, nicht als verschachteltes
Objekt.

**Fix:** `policyHint` rendern (z. B. `title`/`aria-describedby`), `title` streichen oder verwenden;
i18n-Eintrag als literalen Key spezifizieren.

### F10 [minor] §4.12/AC-16: Chat-Pane-Toggle ohne Status-Guard

**Abschnitt:** §4.12 (Z. 655-666), AC-16 (Z. 830-835), AC-10
**Dimension:** Vollständigkeit

`InterviewChatPane.tsx` prüft heute keinen Session-Status. Die neue Action akzeptiert nur
`in_progress` (AC-10); auf einer abgeschlossenen Session wäre der Toggle ein garantiert
fehlschlagender Write.

**Fix:** Toggle/Reset bei `status !== "in_progress"` ausblenden oder deaktivieren; Vitest-Fall ergänzen.

### F11 [info] Präferenz wird pro Chat-Turn zweimal aufgelöst

**Abschnitt:** §4.8 (Z. 471-472)
**Dimension:** Konsistenz

`generate_chat_turn` berechnet `flag` für den Prompt, ruft am Ende aber `get_state` →
`_memory_state_fields` → `effective_memory_enabled` erneut. Kein Korrektheitsproblem, aber „einmal
pro Turn" stimmt so nicht; optional den bereits berechneten Wert durchreichen.

### F12 [info] REST-Serializer vs. strikte Handler-Validierung

**Abschnitte:** §4.7 (Z. 422), §4.10 (Z. 518-520), AC-11
**Dimension:** Konsistenz

`InterviewStartRequestSerializer.memory_enabled` ist ein DRF-`BooleanField` (akzeptiert `"false"`,
`"1"`, …), §4.7 verlangt aber strikt `bool | None`, und der Handler liest `request.data` direkt. Ein
Client nach dokumentierter Serializer-Semantik bekäme 400. Entweder den Serializer validieren lassen
oder die Striktheit dokumentieren (AC-11 deckt nur `"yes"` ab).

---

## Offene Fragen O1–O6

| Frage | Bewertung | Vor APPROVED zu klären? |
|---|---|---|
| **O1** explizite `memory.write`/`remember_interaction` durch den Schalter sperren? | Die Spec-Antwort „nein" ist stimmig: die Tools haben keinen Session-Bezug, das wäre ein eigenes Parameter-Design. Empfehlung: „nein" bestätigen und in der Memory-Tool-Beschreibung dokumentieren, dass der Interview-Schalter explizite Writes nicht gatet. | **Nutzer-Bestätigung** nötig (die Spec bittet darum), aber kein Spec-Blocker. |
| **O2** generischer „Darstellung"-Abschnitt vs. `MemorySection`? | Nicht blockierend. D8 nutzt das etablierte Q1-Muster; `MemorySection` ist eine Memory-Settings-Fläche, keine Q1-Präferenzsektion. Empfehlung: bei D8 bleiben. | nein |
| **O3** volle Policy im `memory_enabled_effective`? | „nein" ist korrekt, solange die UI nicht „Memory wird injiziert" verspricht. Koppelt an F9 (`policyHint` rendern). | nein |
| **O4** REQ-ID-Vergabe | Gehört in die `requirements`-Stage; für die Spec nicht blockierend. | nein |
| **O5** effektiver Wert in Liste/Get? | Raw-only ist mit dem N+1-Argument begründet; nicht blockierend. | nein |
| **O6** Default für Alt-Sessions? | Bereits beantwortet (Rückwärtskompatibilität, `NULL` → Präferenz, Default `true`). Schließen. | nein |

---

## Verdikt

**CHANGES_REQUESTED** (kein `BLOCKED`).

Die Spec ist ungewöhnlich gründlich: Template vollständig, Trace-Anker und Approval-Marker
vorhanden, fast alle `Datei:Zeile`-Belege stimmen (eine falsche Zitation), die Architektur passt zur
bestehenden Policy-Instanz, die Invariante „nur verengen" ist korrekt in `resolve_injection`
platziert, und die Rückwärtskompatibilität ist sauber. Nicht freigabefähig sind zwei
Vertragsfehler: der D5/D6-Fehlerpfad kann Konsolidierung dauerhaft unterdrücken (Datenverlust), und
§4.12 widerspricht AC-15 (`null` vs. `undefined`). Beide sind mit den Correction Hints präzise
behebbar; danach ist ein Re-Review auf die geänderten Abschnitte ausreichend.

## Correction Hints (wörtlich umsetzbar)

1. **D5/§4.1/§4.8/§4.9:** Unterscheide „nicht auflösbar" von „explizit aus". `effective_memory_enabled`
   liefert den aufgelösten Wert nur bei Erfolg; bei Exception WARNING, Injektion fail-closed `False`,
   aber das `INTERVIEW_CHAT_TURN`-Payload trägt `memory_enabled: null` (oder gar keinen Key), damit
   der Projektor nicht dauerhaft verwirft. Ergänze eine AC „Given `resolve_for` wirft … Then
   `memory_enabled_effective=false`, WARNING im Log, und die Konsolidierung läuft wie bei Alt-Events".
2. **§4.12/AC-15:** Ändere `memoryChoice: boolean | null` → `memoryChoice: boolean | null | undefined`
   mit Startwert `undefined` („unberührt"); `null` ist ausschließlich der Reset-Wert der Chat-Pane.
3. **D1/§4.1:** Ersetze „Policy-Default" durch „Default (keine Obergrenze)" und ergänze: „Eine
   explizite Session-Wahl gewinnt; Erzwingen nur über die bestehenden `memory.*`-Schalter."
4. **AC-8:** Ergänze „Given eine sonst erlaubende Memory-Policy (Workspace enabled, kein User-Opt-out,
   Slot nicht disabled)" und nimm Tests für `memory.allow_user_opt_out=false` (Session `false` →
   `session_disabled`; Session `true` + User-Opt-out → kein `user`-Scope) in die Teststrategie auf.
5. **§4.11:** Ergänze `ctx=auth_context` im `write_mcp_audit(...)`-Snippet.
6. **D3/§4.10:** Schreibe entweder „Audit nur über den MCP-Handler" oder lasse `set_memory_enabled`
   über `ServiceBase._audit` auditieren (dann MCP mit `mcp_audit_handoff`).
7. **Ist-Stand:** Korrigiere `backend/memory/context_builder.py:56` → `backend/memory/injection_policy.py:56`
   (Definition) bzw. `context_builder.py:74` (Import).
8. **Teststrategie/R4:** Ergänze `test_tool_registry_policy_consolidation.py:110` (198 → 199) und die
   Doku-Pins `docs/CODEBASE_OVERVIEW.md`, `docs/clients/antigravity*.md`, `docs/clients/hermes*.md`,
   `docs/api/MCP-SURFACE.md:79, 539`.
9. **§4.12 i18n:** Rendere `interview.memory.policyHint` (oder streiche den Key); spezifiziere den
   Registry-Label-Key als literalen Eintrag `"interview.memory_enabled"` unter `preferences.key`.
10. **§4.12/AC-16:** Blende Toggle und Reset aus oder deaktiviere sie, solange
    `status !== "in_progress"`; ergänze den Vitest-Fall.

---

**Commit-Hinweis:** `docs: add interview-memory-toggle spec review` (eine neue Datei; Secret-Scan
vor dem Commit durch den Aufrufer).

---

# Iteration 2 (Re-Review, 2026-12-09, Spec Rev. 2)

**Gegenstand:** dieselbe Spec in Rev. 2 (Status weiterhin Entwurf).
**Verdikt: APPROVED.**

Alle zehn Correction Hints aus Iteration 1 wurden gezielt geprüft:

| Hint | Umsetzung | Befund |
|---|---|---|
| 1 Tri-State D5 | D5, §4.1 (`bool \| None`), §4.7 (`_memory_state_fields`), §4.8 (`flag`/`narrowing`, Payload `null`), §4.9 (nur `False` unterdrückt), AC-19 + Exception-Test | korrekt |
| 2 `memoryChoice` | §4.12: `boolean \| null \| undefined`, Start `undefined`, `null` nur Chat-Pane-Reset; AC-15 präzisiert | korrekt |
| 3 Default ≠ Obergrenze | D1 (Z. 125-127), §4.1 (Z. 270-272), `policyHint`-Text | korrekt |
| 4 AC-8 + Invarianten | AC-8 mit Vorbedingung „sonst erlaubende Policy"; zwei Tests für `memory.allow_user_opt_out=false` | korrekt |
| 5 `write_mcp_audit(ctx=…)` | §4.11 (Z. 635-636) | korrekt |
| 6 Audit nur MCP | D3 (Z. 146-150), §4.10 (Z. 588) | korrekt |
| 7 Beleg korrigiert | Ist-Stand: `injection_policy.py:56` / `context_builder.py:74` / `:715-748` | korrekt |
| 8 Zähler-Pins | `test_tool_registry_policy_consolidation.py:110` (198 → 199, Read-Pin 113), Doku-Pins inkl. `.meta-config/project.yaml`, `grep`-Pflichtschritt, R4 | korrekt |
| 9 i18n | `interview.memory.title` als Toggle-Label, `policyHint` per `aria-describedby` gerendert, Registry-Label als literaler Punkt-Key; AC-16/AC-17 | korrekt |
| 10 Status-Guard | §4.12 (nur `in_progress`), AC-16 (completed/abandoned), Vitest-Fall | korrekt |

**Neue Widersprüche:** keine, bis auf die zwei folgenden Minor-Punkte.

### F1 [minor] §4.8: Grounding reicht den Tri-State ungefiltert durch

**Abschnitt:** §4.8 (Z. 529-532), D5 (Z. 175-176), Datenfluss (Z. 750)
**Dimension:** Konsistenz

D5 verlangt: „`None` wird von den Aufrufern als `False` in die Injektion übersetzt
(fail-closed)". Chat und Multi tun das über `narrowing`; die Grounding-Zeile übergibt
`session_memory_enabled=effective_memory_enabled(ctx, session)` direkt, und das Datenfluss-Diagramm
zeigt für Grounding dagegen `narrowing`. Im Fehlerfall (`None`) würde Grounding-Memory also doch
injiziert (Policy entscheidet), entgegen D5.

**Fix:** Zeile 531 auf `narrowing` umstellen (bzw. `False if flag is None else flag`) oder in D5
ausdrücklich begründen, warum Grounding von der Fail-closed-Regel ausgenommen ist.

### F2 [minor] AC-19 fehlt bei §4.7 in der Abdeckungs-Checkliste

**Abschnitt:** Abdeckungs-Checkliste (Z. 913-926), AC-19 (Z. 903-909)
**Dimension:** Vollständigkeit

AC-19 prüft `memory_enabled_effective=false`, ein Feld, das §4.7 (`_memory_state_fields`)
definiert. Die Checkliste führt AC-19 nur unter §4.1, §4.8, §4.9.

**Fix:** AC-19 auch der Zeile §4.7 Session-Service zuordnen.

### F3 [info] REST-Serializer vs. strikte Handler-Validierung (aus Iteration 1, unverändert)

`InterviewStartRequestSerializer.memory_enabled` bleibt ein DRF-`BooleanField` (akzeptiert
`"false"`, `"1"` …), während §4.7 strikt `bool | None` verlangt und der Handler `request.data`
direkt liest. Nicht blockierend; entweder Serializer validieren lassen oder Striktheit dokumentieren.

## O1–O6

Unverändert gegenüber Rev. 1. O1 ist für diese Spec mit „nein" beantwortbar (die Schreib-Tools haben
keinen Session-Bezug; ein Doku-Hinweis genügt), O2/O3/O5 bleiben nicht-blockierende Defaults,
O4 gehört in die `requirements`-Stage, O6 ist beantwortet.

## Planungsreife

**Bestätigt.** Die Spec ist nach Rev. 2 planungsreif; F1/F2 sind redaktionelle Ein-Zeilen-Korrekturen
und brauchen keinen weiteren Review-Zyklus. Beim Anlegen des Plans sollten sie dennoch mitgeführt
werden, damit §4.8 nicht wörtlich falsch umgesetzt wird.

**Commit-Hinweis:** `docs: record iteration 2 approval of interview memory spec review` (geänderte
Datei: `docs/reviews/2026-12-09-interview-memory-toggle-spec-review.md`; Secret-Scan vor dem Commit
durch den Aufrufer).
