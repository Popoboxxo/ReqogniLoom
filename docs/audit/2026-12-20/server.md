# Systemaudit — Server/Backend-Kern (2026-12-20)

Read-only-Audit gegen HEAD; erstellt durch `backend-reviewer`. Kein BLOCKER, 2 HIGH, 6 MEDIUM, 5 LOW.
Bereits im #2518/#2519-Sweep behobene Stellen wurden gegengeprüft und nicht erneut gemeldet.

## Befunde

### 1 [HIGH] Batch-Workflow-Transition umgeht die Item-Level-Permission
`backend/application/bulk_update_service.py:650-683`, `:794-828`; `backend/application/artifact_lifecycle_service.py:267-306` vs. `:243`.
`bulk_transition` löst Ziele über `Artifact.objects.filter(...)` + `ArtifactLifecycleService.resolve()` (nur Tenant-Scope) und ruft `apply_transition` — das Gate `_assert_item_write_permission` steht ausschließlich in `ArtifactLifecycleService.transition()`, nicht im geteilten `apply_transition`.
**Impact:** Ein Aufrufer mit Item-Regel `read` oder `none` kann per `POST /api/v1/artifacts/bulk-transition/` bzw. MCP `artifact.bulk_transition` beliebige Artefakte transitionieren, obwohl PATCH/DELETE 403/404 liefern.
**Fix:** Gate pro Zeile in `_transition_one`/`apply_transition`; Verweigerungen als `failed[]`-Eintrag mappen. `verified: ja`

### 2 [HIGH] REST-`.../transitions/`-POST umgeht das Item-Level-Write-Gate
`backend/rest_api/mixins/workflow_transitions.py:604` → `backend/application/workflow_facade.py:191-234`; `backend/workflow/services.py:354-377`.
Der POST ruft `WorkflowFacade().transition()` direkt; geprüft werden Change-Reason-Policy + Preset-Rollen. `_resolve_workflow_target` macht nur einen Read.
**Impact:** Item-Regel `read` verhindert PATCH, aber nicht den Statuswechsel/Approval. Asymmetrie zu `reactivate()` (`services.py:780-784`), das das Gate hat.
**Fix:** Gate im einen Seam (`WorkflowFacade.transition`) ergänzen — deckt REST, MCP, `review.approve` und `bulk_transition`. `verified: ja`

### 3 [MEDIUM] StakeholderNeed/Document/WorkItem: Update/Delete ohne Item-Level-Write-Gate
`backend/application/stakeholder_need_service.py:299/328`, `:415/425`; `backend/application/document_service.py:567`, `:1114`; `backend/application/work_item_service.py:458`, `:627`.
Nur `_assert_write_permission` (RBAC). `StakeholderNeedService.get` hat dagegen das Read-Gate (`:229`). Kontrast: Requirement/ADR/Risk/Issue/Test/Architecture/TestPlan/Glossary rufen zusätzlich `_assert_item_write_permission`.
**Impact:** Eine explizite `none`-Regel versteckt das Objekt im GET (404), aber wer die UUID kennt, kann es per PATCH/DELETE ändern/löschen.
**Fix:** Item-Write-Gate in update/delete der drei Services. `verified: ja`

### 4 [MEDIUM] `workflow.services.outdate()` ohne Item-Level-Gate, im Gegensatz zu `reactivate()`
`backend/workflow/services.py:602-712` vs. `:760-784`; Aufrufer `backend/mcp_server/tools/review.py:364`.
**Impact:** `review.reject` kann ein Artefakt soft-löschen, auf dem der Aufrufer nur `read` hat; der Recovery-Pfad ist gesperrt, der Versteck-Pfad nicht.
**Fix:** identisches Gate in `outdate` oder `review.reject` auf den Domain-Delete umstellen. `verified: ja`

### 5 [MEDIUM] Webhook-Zustellung läuft synchron im Outbox-Dispatcher
`backend/application/webhook_dispatcher.py:250-374`, `:104-106`; `backend/application/event_bus.py:850-858`.
5 Versuche × 10 s Timeout + Backoff (`sleep` 1/2/4/8/16 s) im Subscriber-Callback, kein Celery (`TODO-ASYNC`).
**Impact:** Ein down-Webhook belegt den `events`-Worker bis ~1 min pro Subscription; Outbox-Backlog verzögert Notifications, Change-Impact-Gates und Auto-Assessment.
**Fix:** eigener `webhook`-Queue-Task je (subscription, event_id); `WebhookDeliveryLog` existiert bereits. `verified: ja`

### 6 [MEDIUM] Rollback-Request ist ein Drei-Schritt-Write ohne Transaktion
`backend/application/baseline_rollback_service.py:720-731`.
`create_change_request` → `set_affected_items` → `link_baseline` sequenziell; nur `apply()` ist atomar.
**Impact:** Scheitert Schritt 3, bleibt ein Draft-CR mit Change-Set ohne Baseline-Bindung; Approve ist danach nicht ausführbar.
**Fix:** `@atomic_transaction` auf `request()`. `verified: ja`

### 7 [MEDIUM] SE-Metriken: Extraktor-Fehler werden zu `null` ohne Logzeile
`backend/se_metrics/registry.py:303-312` — `except Exception: values[key] = None`.
**Impact:** Ein kaputter Extraktor ist von „keine Daten“ nicht unterscheidbar; Coverage-/Volatilitäts-KPIs fallen still auf `null`.
**Fix:** `logger.warning(..., exc_info=True)` je Key. `verified: ja`

### 8 [MEDIUM] Signature-Gate: TOTP-Zweig ist ein Dauer-Stub
`backend/workflow/signature_gate.py:171-181`, `:219-224` — `_verify_totp` → `return False  # v1 stub`.
**Impact:** Jede Transition mit `signature_gate` und TOTP-Credential ist nie ausführbar (fail-closed), aber eine Sackgasse ohne differenzierte Meldung.
**Fix:** an `auth_tenancy/services/mfa.py` anschließen oder `SIGNATURE_TOTP_UNSUPPORTED` explizit melden. `verified: ja`

### 9 [LOW] `_verify_password` schluckt jede Exception ohne Log
`backend/workflow/signature_gate.py:143-168` — `except Exception: return False`.
**Impact:** DB-/Hasher-Ausfall ist von „falsches Passwort“ nicht unterscheidbar.
**Fix:** `logger.exception` vor `return False`. `verified: ja`

### 10 [LOW] Fehlgeschlagener Delivery-Log-Write deaktiviert den Idempotenz-Guard
`backend/application/webhook_dispatcher.py:314-332` + `:235-248`.
**Impact:** Bei at-least-once-Redelivery kann derselbe Webhook erneut gesendet werden (Doppel-Events).
**Fix:** Persistenzfehler als fehlgeschlagen werten (Retry), nicht als zugestellt. `verified: ja`

### 11 [LOW] Export-/Backup-Pfadauflösung ohne Containment-Prüfung
`backend/admin_ops/services/paths.py:59-61`, `:82-84`; Nutzung `backend/application/zip_snapshot_export_service.py:283`, `:345`, `:715`.
`os.path.join(export_root(), relative_path)` ohne `realpath`/Präfix-Assert; danach `os.replace`/`os.remove`.
**Impact:** Defense-in-Depth-Lücke; ein manipuliertes `file_path` erlaubt Lesen/Überschreiben/Löschen außerhalb `EXPORT_DIR`/`BACKUP_DIR`.
**Fix:** `realpath` + `commonpath`-Assert, sonst `ValidationError`. `verified: ja`

### 12 [LOW] UID-Sequenz-Lock wird im `pre_save`-Signal gehalten
`backend/application/local_uid.py:106-116`, `:221` — `select_for_update()` im `pre_save`, Lock bis zum äußeren Commit.
**Impact:** Bulk-Importe serialisieren sich pro (Workspace, Typ); theoretisches Deadlock-Risiko (kein Repro).
**Fix:** UIDs vor dem Insert bündeln oder `UPDATE … RETURNING` ohne Lock-Hold. `verified: nein`

### 13 [LOW] `TenantContext` (thread-local) wird über `sync_to_async`/ThreadPool-Grenzen nicht propagiert
`backend/persistence/tenancy.py:49-98`; `backend/mcp_server/views.py:1125-1251`.
**Impact:** Kein konkreter Leak nachgewiesen; künftige DB-Zugriffe aus async/Pool-Pfaden ohne `tenant_scoped()` enden in `TenantContextNotSetError` oder fremdem Kontext.
**Fix:** `contextvars.ContextVar` oder Assert in ServiceBase. `verified: nein`

## Gesund (verifiziert)
- Outbox-Claim/Finalize: Claim in kurzer Transaktion, `claimed_at`-Blocking, Reclaim = Retry, DLQ-Move außerhalb (`event_bus.py:866-1003`).
- Workflow-Transition: Lock-Read → Graph-Validierung → CAS-Write unter einem Lock, History im selben Commit (`services.py:326-406`).
- Bulk-Update: Pre-Flight-Validierung, All-or-nothing via `set_rollback`, typisierte Restfehler (`bulk_update_service.py:375-471`).
- Baseline-Rollback: CR-Row-Lock, Plan-Re-Derivation, Human-Only-Gate, ein Commit (`baseline_rollback_service.py:737-812`).
- Audit-Kopplung: Audit-Write re-raised, Outbox-Insert transaktionsgebunden (`audit/events.py:134-144`, `application/base.py:1047-1089`).
- RLS-Lebenszyklus: `SET`/`RESET` paarig im `finally`, `tenant_scoped()` für Worker (`persistence/middleware.py:36-113`).

## Top 5 Prioritäten
1. Item-Level-Permission-Familie (1–4): ein Fix im Seam `WorkflowFacade.transition` + Gate in `apply_transition` + fehlende Gates in StakeholderNeed/Document/WorkItem/outdate.
2. Webhook-Zustellung aus dem Outbox-Loop lösen (5) und Delivery-Log-Idempotenz hart machen (10).
3. `baseline rollback request` atomar machen (6).
4. TOTP-Signature-Gate entscheiden (8) + Log (9).
5. Metrik-Extraktor-Fehler loggen (7).
