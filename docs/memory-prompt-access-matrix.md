# Memory-Funktionen: Prompt-/Zugriffs-Matrix

Zweck: Überblick, welche Memory-Funktionen in ReqogniLoom existieren und wo sie verfügbar sind
(Prompt-Templates/Slots, REST, MCP, UI). Diese Datei wird regelmäßig per Test geprüft.

Stand: 2027-01-01 (Branch-Änderungen #2742 #2743 #2745 #2746 #2749 #2750)

## 1) Prompt-Variablen (Template-Ebene)

Quelle: `backend/application/prompt_variables.py` + `backend/application/prompt_slots.py`

| Variable | Typ | Zweck | Prompt-Verfügbarkeit |
|---|---|---|---|
| `memory_context` | data | gerenderter Memory-Block (Workspace/Artefakt/User je Scope) | alle memory-fähigen Slots |
| `memory_artifact_context` | data | nur Artefakt-Scope Abschnitt | alle memory-fähigen Slots |
| `memory_workspace_context` | data | nur Workspace-Scope Abschnitt | alle memory-fähigen Slots |
| `memory_user_context` | data | nur User-Scope Abschnitt | alle memory-fähigen Slots |
| `memory_facts_json` | data | maschinenlesbare Treffer als JSON | alle memory-fähigen Slots |
| `memory_top_k` | config | Treffer pro Scope | alle memory-fähigen Slots |
| `memory_scopes` | config | Scope-Filter/Intersection | alle memory-fähigen Slots |
| `memory_max_chars` | config | Zeichenbudget | alle memory-fähigen Slots |
| `memory_format` | config | block/compact | alle memory-fähigen Slots |
| `memory_include_dates` | config | Datum in Provenance | alle memory-fähigen Slots |
| `memory_query_fields` | config | Felder für Retrieval-Query | alle memory-fähigen Slots |
| `memory_section_heading` | config | Überschrift | alle memory-fähigen Slots |

## 2) Memory-HARD_OFF (kein Memory im Prompt)

Quelle: `backend/application/prompt_slots.py`

- `bundle_compression`
- `interview.transcript_summary`
- `memory.extract`
- `search_summary`
- `artifact_summary`
- `artifact_type_summary`
- Prefix: `quality_*` (Familie memory-frei)

## 3) Laufzeit-Funktionen / Zugriffe

| Funktion | REST | MCP | UI/Flow | Prompt-Template direkt |
|---|---|---|---|---|
| Memory Ask (Dialektik) | `POST /api/v1/workspaces/{id}/memory/ask/` | `memory.ask` | MemoryAskPanel | nein (Runtime-Call) |
| Evidence Ask (Memory+Suche+Trace) | `POST /api/v1/workspaces/{id}/memory/evidence-ask/` | `memory.evidence_ask` | MemoryAskPanel (Evidence) | nein (Runtime-Call) |
| Memory Search | `GET /api/v1/workspaces/{id}/memory/search/` | `memory.search` | Memory-Ansichten | nein (Runtime-Call) |
| Workspace Session Summaries | `GET /api/v1/workspaces/{id}/memory/workspace-summaries/` | – (UI-Helfer) | Review-Detailpane lädt Kontext | nein (Runtime-Call) |
| Memory Digest | `GET /api/v1/workspaces/{id}/memory/digest/` | `memory.digest` | Memory/Settings | nein (Runtime-Call) |
| Session Summaries | `GET /api/v1/workspaces/{id}/memory/sessions/{sid}/summaries/` | `memory.session_summaries` | InterviewChatPane lädt Summary | nein (Runtime-Call) |
| Memory Write/Forget/Promote | vorhanden | vorhanden | vorhanden | nein |
| Remember Interaction | Service/Task | `memory.remember_interaction` | Backend/Event | `memory.extract` slot (HARD_OFF, feed-back-safe) |
| Auto-Capture Entscheidungen (neu) | intern via Service-Hooks | indirekt (Memory-Einträge sichtbar) | Requirement/Architecture create/update + Workflow-Transition | nein; Ergebnisse erscheinen als `memory_context` |
| Similar/Duplicate Search (neu) | `POST /api/v1/search/similar/` | Search-Tools vorhanden (`artifact.search`) | DuplicateCandidatesPanel | nein |

## 4) Erwartung / Regel

- Neue Memory-Runtime-Funktionen müssen hier eingetragen werden.
- Wenn eine Funktion prompt-seitig nutzbar sein soll, muss sie als Variable/Slot explizit auftauchen.
- HARD_OFF-Slots dürfen keine Memory-Variablen deklarieren.
- MCP/REST/UI-Zugriffe für neue Memory-Endpunkte müssen in dieser Matrix stehen.

## 5) Regelmäßige Prüfung

Automatischer Test: `backend/application/tests/test_memory_prompt_access_matrix.py`

Prüft:
- Matrix-Datei existiert.
- Enthält alle Memory-Variablen aus `prompt_variables.py`/`prompt_slots.py`.
- Enthält alle HARD_OFF-Slots.
- Enthält neue Endpunkte/Tool-Namen (`memory.evidence_ask`, `memory.session_summaries`, `/memory/evidence-ask/`, `/search/similar/`).
