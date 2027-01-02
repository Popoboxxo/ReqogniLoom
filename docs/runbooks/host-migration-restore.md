---
type: RUNBOOK
title: "Host-Migration / Restore: Dump, Transfer, atomarer Restore, Post-Restore-Gates"
status: aktiv
date: 2026-12-30
author_agent: developer
language: de
scope: deploy, backup, restore, ops
---

# Runbook: Host-Migration / Restore

Begleitdokument zu Issue **#2703** (Detached-Restore-Flow, Migrations-/Post-Restore-Runbook).
Es ergänzt [`docs/DEPLOY_RUNBOOK.md`](../DEPLOY_RUNBOOK.md) (Post-Deploy-Gate, §6 Restore) um den
konkreten Ablauf für eine Host-Migration (neuer Host, frischer Stack, Daten aus Dumps).

**Geltungsbereich:** Betreiber eines Compose-Deployments. Kein Verhalten ändert sich durch dieses
Runbook; es dokumentiert den sicheren Ablauf.

**Grundregel:** Keine echten Secrets, Hostnamen oder Zugangsdaten in Tickets/Logs posten. Dumps
enthalten Produktionsdaten — außerhalb des Repos ablegen, nur verschlüsselt übertragen, Zugriffe
protokollieren.

---

## 1. Vorbedingungen / Preflight

- Ziel-Host hat Docker (Compose v2) und genug freien Speicher für Dump + Restore.
- Embedding-Endpoint ist vom Ziel-Host aus erreichbar **und** Modell/Dimensionen passen zum
  bestehenden Datenbestand (kein stiller Drift). Vor dem Cutover prüfen:

```bash
# Im laufenden Backend-Container (oder über die konfigurierte URL):
curl -sS "${EMBEDDING_OLLAMA_BASE_URL:-$LLM_OLLAMA_BASE_URL}/api/tags" | head
```

- Falls `EMBEDDING_PROVIDER=ollama`: `EMBEDDING_OLLAMA_BASE_URL` / Modell / Dimensionen gegen den
  Quell-Stand prüfen. Ein nicht erreichbarer Endpoint degradiert Semantik still (Health bleibt 200,
  Dimensionen/Index aber nicht konsistent) — deshalb vor dem Restore klären, nicht danach.

## 2. Frische Dumps erzeugen (Quelle)

Immer **frische** Dumps nehmen, nicht einen alten Stand „nebenbei". Für jede Datenbank einen
eigenen Dump.

```bash
# App-DB (Sidecar-Contract: plain pg_dump SQL, gzip):
DC="docker compose -f deploy/docker-compose.yml --project-directory ."
$DC run --rm -e BACKUP_ONCE=true -e BACKUP_INITIAL_DELAY=0 postgres-backup

# Dump-Datei (named volume postgres_backup_data):
$DC exec postgres-backup sh -c 'ls -1t /backups/reqogniloom_*.sql.gz | head -1'

# Optional: Honcho/Memory-DB (nur wenn Honcho-Profil aktiv war):
$DC --profile honcho exec honcho-postgres \
  pg_dump -U "${HONCHO_DB_USER:-honcho}" -d "${HONCHO_DB_NAME:-honcho}" --no-owner --no-privileges \
  | gzip > /tmp/honcho_$(date +%Y%m%d_%H%M%S).sql.gz
```

Hinweis: der Sidecar ist die DR-Quelle der Wahrheit für die **App-DB** (ADR-012). Der Honcho-Dump
ist ein separater, ebenfalls expliziter Dump (eigener Container/DB).

## 3. Dump-Integrität prüfen

Ein existierendes File ist kein Beweis. Vor dem Transfer prüfen:

```bash
# Gzip-Integrität:
gzip -t reqogniloom_YYYYMMDD_HHMMSS.sql.gz

# Inhalt vorhanden (COPY-Blöcke; eine migrierte DB hat >= 1 pro Tabelle):
gunzip -c reqogniloom_YYYYMMDD_HHMMSS.sql.gz | grep -c '^COPY '
# Erwartung: >= 1 (realistisch deutlich mehr). 0 = leer/defekt -> NICHT verwenden.

# Sidecar-Status-Marker (Quelle):
# /backups/.last_backup_status muss status=ok zeigen.
```

Für Honcho-Dumps dieselbe `gzip -t` + `grep -c '^COPY '` Prüfung durchführen.

## 4. Transfer

Dump(s) nur über einen kontrollierten Kanal übertragen (z. B. `scp`/`rsync` über SSH). Nach dem
Transfer auf dem Ziel die Integrität wiederholen (`gzip -t` + COPY-Count). Keine Dumps im
Repo-Checkout ablegen.

## 5. Rollen / Globals auf dem Ziel

Die Sidecar-Dumps laufen mit `--no-owner --no-privileges`. Rollen/Cluster-Globals sind **nicht**
im App-Dump enthalten. Auf einem frischen Cluster deshalb vor dem Restore sicherstellen:

- DB-User/DB existieren (der Compose-Stack legt App-DB/User über `POSTGRES_*` an; Honcho
  entsprechend über `HONCHO_DB_*`).
- Falls zusätzliche Rollen/Extensions/Globals nötig sind: getrennt übertragen, z. B.

```bash
# Quelle (falls nötig): nur Globals/Rollen exportieren
pg_dumpall --globals-only > /tmp/globals.sql
# Ziel: VOR dem Daten-Restore prüfen/einspielen (manuell, bewusst).
```

Nicht blind `pg_dumpall` gegen eine produktive Ziel-DB einspielen; Globals nur gezielt.

## 6. Restore detached ausführen (atomar, mit Status/Log)

**Nicht** über eine interaktive SSH-Session „im Vordergrund" restoren: ein Verbindungsabbruch
lässt den Operator ohne klaren Status zurück. Der Restore läuft atomar (`--single-transaction -v
ON_ERROR_STOP=1`) — bei Fehler wird zurückgerollt — aber man muss den Endzustand kennen.

Helper: [`scripts/restore-from-dump.sh`](../../scripts/restore-from-dump.sh) (detached via
`systemd-run`, Fallback `nohup`; schreibt Status + Log).

```bash
# App-DB (Beispiel: Container-Name anpassen):
scripts/restore-from-dump.sh \
  --dump /pfad/reqogniloom_YYYYMMDD_HHMMSS.sql.gz \
  --db reqogniloom --db-user reqogniloom \
  --container reqogniloom-postgres-1 \
  --name reqogniloom --detach

# Honcho-DB (nur wenn genutzt; eigener Container/DB/User):
scripts/restore-from-dump.sh \
  --dump /pfad/honcho_YYYYMMDD_HHMMSS.sql.gz \
  --db honcho --db-user honcho \
  --container reqogniloom-honcho-postgres-1 \
  --name honcho --detach
```

Überwachung (überlebt SSH-Disconnect):

```bash
grep '^state=' /tmp/reqogniloom_restore.status   # running | done | failed
tail -f /tmp/reqogniloom_restore.log
# Honcho analog: /tmp/honcho_restore.status / .log
```

**Abnahme des Restore-Schritts:** `state=done` und `exit_code=0` im Status-Marker. Bei
`state=failed` ist die Transaktion gerollt (kein halb-restorierter Stand); Log prüfen, Ursache
beheben, erneut ausführen.

## 7. Migrationen ausführen

Nach dem Restore den Migrations-Stand angleichen (idempotent):

```bash
docker compose -f deploy/docker-compose.yml --project-directory . run --rm migrate
```

Erwartung: Exit 0, keine Fehlermeldung. Bei Fehlern nicht „weiterdeployen".

## 8. Post-Restore-Gates (verbindlich)

Alle Gates müssen grün sein, bevor der Host als migriert gilt.

### 8.1 Embedding-Dimensionen

```bash
DC="docker compose -f deploy/docker-compose.yml --project-directory ."
$DC run --rm migrate python manage.py verify_embedding_dimensions
# Optional, detaillierter Provenance-Report:
$DC run --rm migrate python manage.py verify_embedding_dimensions --models
```

Erwartung: Exit 0, keine Mismatches. Bei Mismatch: **nicht** blind weitermachen; siehe
`docs/DEPLOY_RUNBOOK.md` §2 (Ausrichtung nur über den `migrate`-Service, nicht über `exec backend`).

### 8.2 Vektor-Index / Qdrant (explizites Gate)

Ein DB-Restore stellt **keine** Qdrant-Vektoren wieder her. Deshalb ist „DB restored, Qdrant leer"
ein erwartbarer Zustand, der explizit behandelt werden muss.

Prüfen:

```bash
curl -sS http://localhost:${BACKEND_PORT:-8001}/health/ | python -m json.tool
```

Relevante Felder (Advisory): `qdrant_artifact_index_complete` sowie Collection-/Count-Status
(`qdrant_*`/Collection-Counts). `qdrant_artifact_index_complete: "false"` bei leerer Qdrant nach
Restore bedeutet: **DB enthält Embeddings/Artefakte, Vektor-Index fehlt -> Reindex ausführen**.

Reindex (pro Tenant; schreibt Qdrant, keine DB-Mutation):

```bash
# Tenant-IDs ermitteln (Beispiel):
$DC exec backend python manage.py shell -c \
  "from persistence.models import Tenant; print(list(Tenant.objects.values_list('id', flat=True)))"

# Pro Tenant:
$DC exec backend python manage.py index_artifact_vectors --tenant <TENANT_UUID>
```

Erwartung: Exit 0, Report-Status `ok` (Exit 2 bedeutet offene Fehler/Retry nötig). Danach Health
erneut prüfen: `qdrant_artifact_index_complete` ist `true`, wenn die Instanz vollständig indiziert
ist. (Eine leere, noch nie befüllte Instanz meldet ebenfalls `true` — das ist der „keine Arbeit
ausstehend"-Zustand; nach einem Restore mit vorhandenen Daten ist `false` bis zum Reindex das
Signal.)

### 8.3 Health / Version / Login-Smoke

```bash
# Health:
curl -sS http://localhost:${BACKEND_PORT:-8001}/health/ | python -m json.tool

# Version (Backend erreichbar, erwartete Version):
curl -sS http://localhost:${BACKEND_PORT:-8001}/api/v1/version/

# Login-SMoke (UI / API antwortet; keine 502 über Frontend-Proxy):
# Browser: Login-Seite laden und Anmeldung prüfen.
# Oder API-Login-Probe gemäß lokalem Auth-Setup (kein Secret hier eintragen).
```

Erwartung: Health ohne `mismatch` bei Embedding-Dimensionen; Version antwortet; Login funktioniert
(Frontend-Proxy liefert kein 502 auf `/api/`).

## 9. Abschluss

- Status-Marker + Log der Restores archivieren (Operations-Nachweis).
- Backup-Gate des neuen Hosts einmal ausführen (`docs/DEPLOY_RUNBOOK.md` §1).
- Off-host-Backup-Pfad auf dem neuen Host verifizieren (falls genutzt).
- Restore-/Migrations-Protokoll ohne Secrets im Ticket/Runbook-Kommentar vermerken.
