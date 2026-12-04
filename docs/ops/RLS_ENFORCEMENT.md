# RLS-Enforcement — Betrieb und Rehearsal (D-1)

> **Entscheidung:** D-1 = A (2026-12-04). Die Row-Level-Security wird im
> Compose-Deployment **standardmäßig erzwungen**, inklusive des
> owner-kontrollierten Hard-Switches. Der Code-Default bleibt `False`, damit
> Unit-Tests keinen Tenant-GUC setzen müssen.

## Was aktiv ist

| Schicht | Schalter | Wirkung |
|---|---|---|
| Normale tenant-gebundene Tabellen | `RLS_AS_ENFORCED=true` | Policies filtern nach `app.current_tenant`. |
| Pre-Auth-Tabellen (`at_api_key`, `at_refresh_token`, `at_user_role`, `as_*`) | `RLS_PREAUTH_ENFORCED=true` | Dasselbe für Pfade, bei denen der Tenant erst nach Key-/Token-Auflösung bekannt ist. |
| Owner-Kontrollzeile `pl_rls_enforcement` | `hard_enforced=true` (Command) | Enforcement gilt auch, wenn jemand den GUC setzt; die App-Rolle kann die Zeile nicht schreiben. |

Die Compose-Dateien setzen die beiden GUC-Flags per Default auf `true` und der
`migrate`-Container ruft nach den Migrationen:

```bash
python manage.py enable_rls_hardening
```

Der Befehl läuft mit der **Owner**-Verbindung (`DB_USER` des `migrate`-Service),
nie mit `reqogniloom_app`. `RLS_HARD_ENFORCE=false` überspringt ihn (nur für
einen dokumentierten Rollback).

Referenz: `backend/persistence/rls_hardening.py`,
`backend/persistence/migrations/0109_rls_hard_enforcement_control.py`,
`deploy/docker-compose.yml` (`backend`, `celery`, `celery-beat`, `migrate`),
`deploy/docker-compose.minimal.yml`.

## Staging-Rehearsal (vor Produktion)

Ziel: beweisen, dass alle Pfade mit gesetztem Tenant-Kontext laufen und kein
Pfad ohne Kontext tenant-gebundene Tabellen liest.

1. **Backup ziehen** und den Restore einmal verifizieren
   (`deploy/verify-restore.sh`, siehe `deploy/README.md`).
2. **Staging mit Produktionsdaten** starten (Dump einspielen), Stack mit den
   neuen Compose-Dateien hochziehen. Der `migrate`-Container flippt den
   Hard-Switch automatisch.
3. **Status prüfen:**
   ```bash
   docker compose exec migrate python manage.py enable_rls_hardening --check
   # erwartet: as: hard_enforced=True, preauth: hard_enforced=True
   ```
4. **Smoke-Pfade** (jeweils als Admin und als Viewer):
   - Login/Refresh/Logout, Workspace-Wechsel
   - Requirements/ADR/Risk/Issue/TestCase: Liste, Detail, Anlegen, Ändern
   - Traceability, Baselines, Change-Request-Impact
   - MCP: `requirement.query`, `artifact.get_tree`, `capture` (Android-Key)
   - Admin `/admin/`, Health `/health/ready`
   - Celery-Tasks: Change-Impact-Analyse, Quality-Sweep, Export
5. **Logs auf fehlenden Kontext prüfen:**
   ```bash
   docker compose logs backend celery celery-beat | grep -E "TenantContextNotSetError|No tenant context"
   ```
   Ein Treffer ist ein **Blocker**: der Pfad muss `_set_tenant_context(ctx)` bzw.
   `set_request_tenant(...)` aufrufen, bevor er tenant-gebundene Tabellen liest.
6. **E2E-Suite** gegen den Staging-Stack laufen lassen (`make test-e2e`).

Erst wenn 3–6 grün sind, ist der Rehearsal bestanden.

## Produktions-Rollout

1. Backup + Restore-Nachweis (siehe `deploy/README.md`).
2. Neues Compose + Image deployen. Der `migrate`-Container führt
   `enable_rls_hardening` aus; der Start ist fail-closed, wenn die Owner-Rolle
   fehlt.
3. `enable_rls_hardening --check` muss `True` für beide Scopes melden.
4. 24 h beobachten: 5xx-Rate, `TenantContextNotSetError`, leere Listen,
   MCP-Fehler.

## Rollback

Der GUC-Rollback allein reicht **nicht**, weil `hard_enforced` unabhängig von
den Flags gilt:

```bash
# 1. Hard-Switch aus (Owner-Verbindung, z. B. im migrate-Container)
docker compose run --rm migrate python manage.py enable_rls_hardening --disable

# 2. GUC-Flags aus und Dienste neu starten
RLS_AS_ENFORCED=false RLS_PREAUTH_ENFORCED=false docker compose up -d backend celery celery-beat
```

`--disable` ist idempotent und setzt beide Scopes zurück. Die App-Rolle kann
diesen Schritt nicht ausführen — das ist beabsichtigt.

## Bekannte Grenzen

- Der GUC ist session-settable; deshalb existiert der Hard-Switch überhaupt.
  Ohne `hard_enforced` ist `RLS_AS_ENFORCED` kein Security-Boundary.
- Migrations und Management-Commands laufen als Owner und umgehen RLS; das ist
  für Schema-Arbeit nötig und wird nicht durch die Policies eingeschränkt.
- Die 7 „staged" Tabellen sind in `persistence/tests/test_rls_coverage.py`
  inventarisiert; neue tenant-gebundene Tabellen müssen dort und in der
  Policy-Migration erfasst werden.

## CI-Gate

`scripts/tests/test_deploy_rls_enforced.py` (in `ci.yml` verdrahtet) prüft:

- `backend`/`celery`/`celery-beat` setzen beide GUC-Flags mit Default `true`,
- `migrate` setzt `RLS_HARD_ENFORCE` und ruft `enable_rls_hardening`,
- der Code-Default bleibt `False`,
- `.env.example` dokumentiert alle drei Schalter.
