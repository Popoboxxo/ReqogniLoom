# AI Timeout Budget (T1–T11)

Issue: **#2333** (AI-Endpunkte laufen in Timeouts) · Anforderungen: REQ-084,
REQ-042, REQ-L2-LA-005/008, REQ-L3-LA005-001..004, REQ-L1-013, REQ-192

Ein AI-Aufruf durchquert mehrere Schichten, und **jede** hat ihr eigenes
Zeitlimit. Ein Timeout ist deshalb nie „der eine Wert", sondern immer die
Frage: *welche Schicht hat zuerst aufgegeben?* Dieses Dokument hält alle
Budgets an einer Stelle fest, begründet ihre Reihenfolge und macht sichtbar,
welche Zahl wann geändert werden darf.

## Die Budgets

| ID | Budget | Wert | Quelle |
|----|--------|------|--------|
| T1 | Provider-HTTP-Floor (`LLM_TIMEOUT`) | 30 s | `llm_adapter/providers.py` (`ProviderConfig.timeout`) |
| T2 | Request-Budget pro LLM-Aufruf (`LLM_SYNC_TIMEOUT`) | **60 s** | `reqogniloom/settings.py` → `LLM_SYNC_TIMEOUT_SECONDS` |
| T3 | Workspace-weites LLM-Budget (`LLM_LONG_RUNNING_TIMEOUT`) | 180 s | `reqogniloom/settings.py` → `LLM_LONG_RUNNING_TIMEOUT_SECONDS` |
| T4 | Artifact-Summary-Cap (`SUMMARY_SYNC_TIMEOUT_SECONDS`) | 20 s | `reqogniloom/settings.py` |
| T5 | Gunicorn `--timeout` (Worker-Heartbeat) | 30 s | `deploy/docker-compose.yml`, `backend/Dockerfile` |
| T6 | Gunicorn `--graceful-timeout` | 30 s | `deploy/docker-compose.yml` |
| T7 | nginx `proxy_read_timeout` | 300 s | `frontend/nginx.conf` |
| T8 | Browser-Default (`REQUEST_TIMEOUT_MS`) | 30 s | `frontend/src/api/client.ts` |
| T9 | Browser-AI-Budget (`LONG_RUNNING_REQUEST_TIMEOUT_MS`) | **290 s** | `frontend/src/api/client.ts` |
| T10 | Externer MCP-Client | extern | außerhalb dieses Repos |
| T11 | Honcho-Ask-Timeout (`MEMORY_ASK_TIMEOUT`) | 120 s | `memory/honcho_backend.py` |

## Invarianten

Diese Bedingungen werden von `backend/tests/test_timeout_budget_alignment.py`
aus den echten Quellen gelesen und geprüft:

```
T4 ≤ T2 < T3 < min(T7, T9)
T2 ≤ T11 ≤ min(T7, T9)
T1 ≤ T2
T3 < CELERY_TASK_SOFT_TIME_LIMIT < CELERY_TASK_TIME_LIMIT
T6 ≤ stop_grace_period
T5 unabhängig von T2/T3/T11
```

Konkret: `20 ≤ 60 < 180 < 290` sowie `60 ≤ 120 ≤ 290`.

## Warum die Reihenfolge so ist

- **Der Server gibt zuerst auf.** T9 (Browser) und T7 (nginx) liegen über jedem
  Server-Budget. Sonst würde der Client eine Antwort abbrechen, die der Server
  gerade noch erzeugen kann – der Nutzer sähe einen Timeout, obwohl die Arbeit
  (und die LLM-Kosten) bereits angefallen sind.
- **T2 = 60 s statt 25 s.** 25 s waren zu knapp für einen echten Provider mit
  Reasoning über ein einzelnes Artefakt. 60 s sind 2,4× der alten Grenze und
  exakt ein Drittel von T3 – eine Erhöhung von T3 bleibt damit automatisch
  sinnvoll gestaffelt. 90 s wären 3,6× ohne Beleg dafür, dass eine
  Einzelartefakt-Antwort so lange braucht; 45 s wären nur 1,8×.
- **T2 < T3.** Workspace-weite Prompts (Glossar, Suggest-Links, AI-Review,
  Architecture-Decompose, Bundle-Compression) sehen den ganzen Workspace; sie
  brauchen mehr Budget als ein Einzelartefakt. `llm_adapter.timeouts` entscheidet
  das per Purpose, nicht per pauschalem Default.
- **T11 = 120 s.** Honcho beantwortet `ask` über seine dialectic Engine; der
  SDK-Client bekommt dieses Budget beim Aufbau (`_ask_timeout_s`). Es liegt
  zwischen T2 und T3 und unter beiden äußeren Grenzen.
- **T5 ist KEIN Request-Cap.** Gunicorn `--timeout` ist der Worker-Heartbeat:
  Ein Worker, der 30 s nicht mehr tickt, wird gekillt. Ein langer AI-Request
  läuft weiter, solange seine Event-Loop tickt (`BoundedUvicornWorker`). T5
  darf deshalb *unter* T2 liegen – es misst etwas anderes. Ein Hochsetzen von
  T5 verdeckt nur einen wirklich hängenden Worker.
- **T6 ≤ stop_grace_period (45 s).** Beim Shutdown muss Gunicorn seine Worker
  innerhalb des Docker-Stop-Grace sauber beenden können.
- **Celery liegt über T3.** Ein Task darf nicht per SigTerm/SigKill beendet
  werden, während der workspace-weite LLM-Aufruf darin noch legitim läuft:
  Soft = T3 + 20 s, Hard = T3 + 40 s.

## Wo das Budget durchgesetzt wird

1. `CapabilityRouter._call_with_sync_timeout` (`llm_adapter/router.py`) wartet
   `T2` lang auf den Provider-Thread **und** übergibt `timeout=T2` an die
   Provider-Methode. Vorher galt nur die Wartezeit – der HTTP-Client lief
   parallel mit seinem kleineren Default weiter, sodass ein eigentlich noch
   erlaubter Aufruf im Transport starb.
2. Jede freiform `_complete`-Methode (`AiDerivationService`, `AiReviewService`,
   `TraceabilitySuggestService`, `ArchitectureDecomposeService`,
   `BundleCompressionService`) löst ihr Budget über
   `llm_adapter.timeouts.resolve_timeout_seconds(purpose)` auf und übergibt es.
3. Statische Absicherung: `llm_adapter/tests/test_provider_call_timeout_gate.py`
   scannt den AST des Produktionscodes – ein neuer `.complete(...)`-Aufruf ohne
   `timeout` (oder mit `timeout=None`) lässt die Suite rot werden. Die wenigen
   Ausnahmen (Mock/Platzhalter-Zweige) stehen namentlich mit Begründung in
   `_TIMEOUT_GATE_ALLOWLIST`.

## Latency-Sichtbarkeit

Jeder gemessene AI-Aufruf schreibt `duration_ms` und `timeout_s` in
`AuditEntry.details` (`LlmAuditLogger.log_llm_call`, lesbar via
`audit.query`). Ab 80 % des Budgets (`NEAR_TIMEOUT_RATIO`) kommt zusätzlich eine
WARNING mit Purpose, Provider, Modell, Dauer und Budget – ein Anruf, der sein
Budget fast aufbraucht, ist damit vor dem Timeout sichtbar.

`memory.ask` bleibt bei seinen fünf Schlüsseln (`answer`, `generated_at`,
`backend`, `degraded`, `detail`, REQ-192). `timeout_s` kommt aus
`MemoryBackend.ask_timeout_seconds()`: Honcho meldet seine echte Client-Grenze,
pgvector/Qdrant melden `None` – das wird als `null` protokolliert und niemals
auf 120 oder 60 „aufgerundet".

## Betrieb: was ändern, wenn …

| Symptom | Ursache zuerst prüfen | Änderung |
|---------|----------------------|----------|
| Einzelartefakt-Ableitung antwortet 504 `LLM_TIMEOUT` | T2 zu klein für Provider/Modell | `LLM_SYNC_TIMEOUT` erhöhen – aber T2 < T3 halten |
| Workspace-weite Tools (Review, Glossar, Links) brechen ab | T3 | `LLM_LONG_RUNNING_TIMEOUT` erhöhen (dann Celery-Limits mitziehen) |
| `memory.ask` bricht ab | T11 | `MEMORY_ASK_TIMEOUT` erhöhen (≤ T7/T9) |
| nginx antwortet 504, Backend loggt weiter | T7 | `proxy_read_timeout` in `frontend/nginx.conf` erhöhen |
| Browser meldet Timeout, Backend antwortet noch | T9 | `LONG_RUNNING_REQUEST_TIMEOUT_MS` erhöhen (bleibt > T3/T11) |
| Worker wird während langer Requests gekillt | T5 missverstanden | **Nicht** `--timeout` erhöhen; Heartbeat-Ursache beheben |

## Nicht ändern ohne diese drei Checks

1. Die Invarianten oben gelten weiter (Test grün).
2. `docs/AI-TIMEOUT-BUDGET.md`, `.env.example`, `deploy/docker-compose.yml`
   und `frontend/nginx.conf` nennen denselben Wert.
3. Ein gesenktes Budget ist eine Verhaltensänderung: bestehende Flows, die
   bisher knapp durchliefen, brechen dann reproduzierbar ab.
