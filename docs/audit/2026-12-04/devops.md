# DevOps — Audit 2026-12-04

## Scope & Methode

Baseline: `main` = `a274309a` (Worktree `.tmp/wt-audit`), read-only.

Geprüft (vollständig gelesen):
- `.github/workflows/`: `ci.yml` (1832 Z.), `playwright.yml` (487), `docker-publish.yml` (558), `deploy-staging.yml` (566), `android.yml` (158), `android-release.yml` (188), `release-client-artifacts.yml` (141), `publish-npm.yml`, `publish-marketplace.yml`, `publish-mcp-registry.yml`, `pages.yml`, `client-smoke.yml`, `client-artifacts-check.yml`, `dependency-audit-extended.yml`, `version-drift-check.yml` — Trigger, `permissions`, `concurrency`, Action-Pins, Secrets, Timeouts, Artifact-Retention, `workflow_run`/`pull_request_target`.
- `deploy/`: `docker-compose.yml` (Service-Healthchecks/Restart/Resource-Limits via YAML-Parse), `docker-compose.offhost.yml`, `docker-compose.minimal.yml`, `docker-compose.override.yml` (`BACKEND_RELOAD`), `verify-restore.sh`, `check-offhost-backup.sh`, `first-party-release.json`.
- `scripts/`: `image_pin_registry.py` (Gate), `release_digests.py`, `check-offhost-backup.sh`-Test.
- `.github/dependabot.yml`, `.pre-commit-config.yaml`, `Makefile` (`wipe`).
- Container-Härtung: `backend/Dockerfile`, `frontend/Dockerfile` (`USER app`).
- Verifikation: `python3 scripts/image_pin_registry.py --offline` → `OK: first-party image pins match the published release`.

Nicht ausgeführt: volle CI-Suiten, `gh` (Binary im Audit-Container nicht vorhanden → keine Live-Run-Inspektion), Docker-Netzwerk-Pulls.

**Positiv vorab (kein Finding):** Kein `pull_request_target` irgendwo; Fork-Sicherheit ist sauber (kein Secret in PR-Pfaden, `FIELD_ENCRYPTION_KEY` optional/leer bei Forks). Alle Actions in den Kern-Workflows SHA-gepinnt. Secret-Scanning mit Canary-Verifikation je Rule-ID (`.github/workflows/ci.yml:1385-1470`). Keystore-/SSH-Material wird nie geloggt (`printf` in Datei, kein `set -x`, kein `echo` von Secrets).

---

## Findings

### AUD-2026-12-04-DEVOPS-01 — `workflow_dispatch` verschiebt `:latest` auf einen ungetaggten Commit
- Severity: high
- Confidence: high
- Area: `.github/workflows/docker-publish.yml`
- Evidence: `.github/workflows/docker-publish.yml:29-30` triggert auf `push: tags: ['v*.*.*']` **und** `workflow_dispatch:`. Tag-Regel `:320`:
  ```
  type=raw,value=latest,enable=${{ !contains(github.ref_name, '-') }}
  ```
  Bei `workflow_dispatch` ist `github.ref_name` der **Branch** (z. B. `main`), enthält kein `-` → `enable=true`. `type=semver,pattern={{version}}` matcht `main` nicht, also werden exakt `latest` und `manual-<sha>` (`:321`) gepusht. Der Workflow-Header (`:14-16`) dokumentiert `latest` ausdrücklich als an Version-Tags gebunden.
- Impact: Ein manueller Dispatch von `main` bewegt `ghcr.io/*/reqogniloom-{backend,frontend}:latest` auf einen nie getaggten, nie als Release verifizierten Commit. Betreiber, die `:latest` tracken (Compose-Default im Header von `docker-compose.yml` nennt `latest` als Alternative zu Versions-Pin), ziehen einen unreleased Stand — inklusive Migrationen.
- Recommendation: `enable=${{ github.event_name == 'push' && !contains(github.ref_name, '-') }}`. Zusätzlich `manual-<sha>` weiter erlauben, aber `latest` nur auf semver-Tag-Push.
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-02 — Restore-Rehearsal läuft NACH der Migration und nie vor der Produktions-Migration
- Severity: high
- Confidence: high
- Area: `.github/workflows/deploy-staging.yml`, `deploy/verify-restore.sh`
- Evidence: `deploy-staging.yml:349-393` wendet die Migration auf der Staging-DB an (`compose up -d migrate`, `docker wait`), **erst danach** folgt `:395-401` `bash deploy/verify-restore.sh`. Der `deploy-production`-Job (`:421-566`) enthält **keinen** Restore-Schritt. `verify-restore.sh:3-18` dokumentiert, dass eine *synthetische* Quell-DB (15 Tabellen) genutzt wird und „die Live-DB nie kontaktiert wird".
- Impact: Es gibt keinen Nachweis, dass das Backup der *echten* Staging-DB vor der destruktiven Produktions-Migration restorierbar ist. Der Test beweist nur, dass das Dump-/Restore-Skript gegen ein selbst erzeugtes Schema funktioniert. Bricht die Produktions-Migration, existiert kein verifizierter Rücksetzpunkt — genau das Risiko, das OPS-010 adressieren sollte (`:3-10`).
- Recommendation: (a) Restore-Rehearsal **vor** `compose up -d migrate` auf Staging ziehen und gegen den letzten realen `postgres_backup_data`-Dump laufen lassen (nicht synthetic); (b) denselben Gate-Schritt als `needs`-Vorbedingung von `deploy-production` verdrahten; (c) Exit-Code des Rehearsals als hartes Gate, nicht nur als Log.
- Effort: M
- Status: open

### AUD-2026-12-04-DEVOPS-03 — Playwright-Matrix läuft pro PR/Merge doppelt und hat keine `concurrency`
- Severity: medium
- Confidence: high
- Area: `.github/workflows/playwright.yml`, `.github/workflows/ci.yml`
- Evidence: `playwright.yml:6-9` behält eigene Trigger `push: branches:[main]` **und** `pull_request: branches:[main]`. Gleichzeitig ruft `ci.yml:1675-1677` dieselbe Datei als reusable Job `e2e-gate` (`uses: ./.github/workflows/playwright.yml`), und `ci.yml:9` triggert selbst auf `pull_request: [main]`. Ein Reusable-Call ersetzt den Standalone-Trigger nicht — beide laufen. `playwright.yml` hat **kein** `concurrency:`-Block (Grep über alle Workflows listet `ci.yml`, `android*`, `client-*`, `deploy-staging`, `docker-publish`, `pages`, `publish-*`, `release-*` — `playwright.yml` fehlt). `ci.yml:28-30` hat `cancel-in-progress: true`, `playwright.yml` nicht.
- Impact: Pro PR und pro Merge laufen 7 Shards × 2 = 14 E2E-Jobs (Setup ~5-8 min je Job) statt 7. Zusätzlich werden bei einem neuen Push auf denselben PR nur die `ci.yml`-Läufe gecancelt; die Standalone-Playwright-Läufe bleiben als Zombies in der Runner-Queue und als nichtssagende Checks stehen. Genau das Problem, das der Kommentar in `ci.yml:3-8` für `push`+`pull_request` beschreibt, ist für den Reusable-Call wieder eingeführt.
- Recommendation: `on: pull_request`/`push` aus `playwright.yml` entfernen (nur `workflow_call` behalten; für manuelle Läufe `workflow_dispatch` ergänzen) — oder, falls Standalone-Läufe gewollt sind, `concurrency: {group: playwright-${{ github.ref }}, cancel-in-progress: true}` ergänzen und in `ci.yml` den `e2e-gate`-Job per `if:` auf `push` beschränken.
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-04 — Android-Workflows nutzen Action-Tags statt SHA-Pins (Supply-Chain-Regression)
- Severity: medium
- Confidence: high
- Area: `.github/workflows/android.yml`, `.github/workflows/android-release.yml`
- Evidence: `android.yml:30` `actions/checkout@v4`, `:33` `actions/setup-java@v4`, `:64` `gradle/actions/setup-gradle@v4`, `:120`/`:127` `actions/upload-artifact@v4`; `android-release.yml:49` `actions/checkout@v4`, `:52` `actions/setup-java@v4`, `:77` `gradle/actions/setup-gradle@v4`, `:156`/`:163` `actions/upload-artifact@v4`. Alle anderen Workflows pinnen auf 40-Zeichen-SHA (z. B. `ci.yml:40` `actions/checkout@3d3c42e5…`). `android.yml:7-9` begründet die Tags explizit mit „not required yet — pin these the same way before the check becomes required".
- Impact: `android-release.yml` ist **kein** „non-required PR-Check", sondern der **Release-Pfad** (Tag-Push `v*`, `permissions: contents: write`, `:45-46`), der signierte APKs an ein GitHub-Release hängt. Ein kompromittierter/verschobener Action-Tag (v4 zeigt auf neuen Commit) läuft mit Schreibrechten auf das Release. Das Schlüssel-Material (`ANDROID_KEYSTORE_*`) liegt im selben Job. Das ist die schwächste Stelle der ansonsten durchgehend SHA-gepinnten Pipeline.
- Recommendation: Beide Workflows auf gepinnte SHAs umstellen (dependabot `github-actions` aktualisiert sie dann); den `android.yml:7-9`-Kommentar entfernen, sobald gepinnt.
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-05 — Ungepinnte `pip install`-Aufrufe in CI- und Release-Jobs
- Severity: medium
- Confidence: high
- Area: `.github/workflows/ci.yml`, `.github/workflows/docker-publish.yml`, `.github/workflows/release-client-artifacts.yml`
- Evidence: `ci.yml:424` `pip install pytest pyyaml cryptography` (im `agent-templates-test`-Job); `docker-publish.yml:157` `pip install --disable-pip-version-check pyyaml` (im `release-gates`-Job); `release-client-artifacts.yml:71` derselbe Aufruf im Job mit `environment: release` und `permissions: contents: write` (`:60-62`). Kontrast: `PIP_AUDIT_VERSION: '2.10.1'` wird in `ci.yml:667` bewusst gepinnt, `gitleaks`/`uv` werden mit sha256 verifiziert (`ci.yml:1409-1416`, `playwright.yml:119-128`).
- Impact: Ein neuer (ggf. kompromittierter) Release von `pyyaml`/`cryptography`/`pytest` führt Install-Skripte in einem Release-Job mit Schreibrecht auf GitHub-Releases aus. Die übrige Pipeline ist explizit gegen Tool-Drift gehärtet — diese drei Stellen umgehen das.
- Recommendation: `pip install --require-hashes -r <lock>` oder mindestens `pytest==x.y.z pyyaml==6.0.2 cryptography==43.x` pinnen; in Release-Jobs zusätzlich `--no-build-isolation`/Wheel-only erzwingen.
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-06 — Netzwerk-abhängiges GHCR-Gate blockiert jeden PR hart (fail-closed auf Registry-Ausfall)
- Severity: medium
- Confidence: high
- Area: `.github/workflows/ci.yml`, `scripts/image_pin_registry.py`
- Evidence: `ci.yml:460-472` „Verify first-party image pins against GHCR (#2135)" ruft `python3 scripts/image_pin_registry.py --check`; Kommentar `:466-467`: „It fails CLOSED — an unreachable registry is an error, not a skip." `image_pin_registry.py:326-361` übersetzt jede Registry-Exception in `problems.append(... cannot verify against GHCR ...)`. Der Job (`agent-templates-test`) ist Teil von `ci.yml`, das `docker-publish.yml:60-68` als `needs: ci`-Gate nutzt.
- Impact: Ein GHCR-Ausfall, ein anonymes Pull-Token-Rate-Limit (GITHUB_TOKEN ist bei Fork-PRs read-only und deckt ggf. das Rate-Limit nicht) oder ein GitHub-Status-Incident macht **jeden** PR rot und blockiert damit auch den Release-Pfad — obwohl der Code unverändert ist. Das ist eine harte externe Verfügbarkeitskopplung des Merge-Gates. Die Offline-Hälfte (`test_image_pin_registry.py`) deckt den eigentlichen Regressionsfall bereits ab.
- Recommendation: Netzwerk-Check aus dem PR-Gate lösen: Entweder in einen separaten, nicht-required Job mit `continue-on-error: false` aber eigenem Check-Namen auslagern, oder bei Registry-Fehler auf die Offline-Record-Prüfung degradieren und nur bei *Mismatch* (nicht bei Unreachable) hart failen. Rate-Limit-Header auswerten und als Skip (mit Warnung) behandeln.
- Effort: M
- Status: open

### AUD-2026-12-04-DEVOPS-07 — APK-Release prüft `VERSION` ↔ Tag nicht (anders als Image-Release)
- Severity: medium
- Confidence: high
- Area: `.github/workflows/android-release.yml`
- Evidence: `android-release.yml:83-89` liest die Version ausschließlich aus `VERSION` (`VERSION_VALUE="$(tr -d '[:space:]' < VERSION)"`). Der an das Release zu hängende Tag kommt separat aus `inputs.tag || github.ref_name` (`:178`). Es gibt keine Prüfung `VERSION == ${TAG#v}`. `docker-publish.yml:159-177` implementiert genau diese Prüfung für die Images („VERSION != tag — release bump missing").
- Impact: Ein Tag `v1.9.1` auf einem Commit mit `VERSION=1.9.0-beta.10` erzeugt Assets `reqogniloom-android-1.9.0-beta.10-{release,debug}.apk` und hängt sie an Release `v1.9.1`. Nutzer laden eine falsch benannte/versionierte APK; die Release-Notes (`:187`) behaupten `${TAG}`. Beim `workflow_dispatch` mit `tag`-Input ist der Mismatch beliebig.
- Recommendation: Denselben Version↔Tag-Gate wie `docker-publish.yml` einbauen (bei `github.event_name == 'push'`: `[[ "${VERSION}" == "${github.ref_name#v}" ]] || exit 1`; bei Dispatch mit Tag-Input analog).
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-08 — Mutable Service-Images in `playwright.yml` (kein Digest-Pin)
- Severity: medium
- Confidence: high
- Area: `.github/workflows/playwright.yml`
- Evidence: `playwright.yml:65` `image: pgvector/pgvector:pg16`, `:79` `image: redis:7-alpine`. Dieselben Images sind in `ci.yml:1031` (`pgvector/pgvector:pg16@sha256:7b822b0a…`) und in `deploy/docker-compose.yml:312/618` (`pgvector/…@sha256:484e8380…`, `redis:8-alpine@sha256:5af80107…`) digest-gepinnt.
- Impact: Die E2E-Suite (7 Shards, der teuerste CI-Teil) läuft gegen driftende Image-Tags. Ein `pg16`-Re-Push auf ein neues Digest kann das Verhalten ändern, ohne dass sich ein Byte im Repo ändert — und damit einen grünen PR rot machen (oder umgekehrt). Zusätzlich weicht die E2E-Postgres-Version (`pg16` via `pgvector/pgvector`) vom Compose-Pin ab, ohne dass das dokumentiert ist.
- Recommendation: Auf dieselben Digests wie `deploy/docker-compose.yml` pinnen (dependabot `docker-compose`/`docker` aktualisiert sie) und idealerweise per `env`-Variable zentral halten.
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-09 — Backend-Healthcheck pollt fail-closed Readiness (inkl. Celery) mit 5 s Timeout
- Severity: medium
- Confidence: medium
- Area: `deploy/docker-compose.yml`, `backend/reqogniloom/health.py`
- Evidence: `deploy/docker-compose.yml:805` Healthcheck `curl -f --max-time 5 --connect-timeout 2 http://localhost:8000/health/ || exit 1`, `start_period: 40s`, `interval: 30s`, `retries: 3`. `/health/` ist laut `backend/reqogniloom/urls.py:42-43` ein **Alias für `/health/ready`**, und `/health/ready` ist fail-closed (`health.py:8`) und führt `_run_required_checks()` aus (`health.py:477-527`): DB-Connect, Memory-Backend, Redis, **`_check_celery_worker`** und `_check_celery_beat`. `frontend` hat `depends_on: backend: service_healthy` (Compose-Parse). Celery-Beat-Heartbeat-Intervall ist 60 s (`settings.py:1579`), der Beat-Healthcheck hat `start_period: 120s`.
- Impact: Der Healthcheck trifft einen Endpunkt, der pro Poll einen Celery-`inspect ping` + Redis + DB macht und bei jedem Nicht-`ok` 503 liefert. Unter Last (oder während der ~60 s bis zum ersten Beat-Heartbeat) überschreitet der Poll `--max-time 5` → Container `unhealthy`. Da `frontend` auf `backend: service_healthy` wartet, kann ein flap des Backend-Healthchecks den Frontend-Start im Dev-/Minimal-Stack blockieren bzw. verzögern. Ein Readiness-Endpunkt mit Broker-Roundtrip ist als 30-s-Probe strukturell fragil.
- Recommendation: Healthcheck auf `/health/live` umstellen (reine Prozess-Liveness, `health.py:5` „always 200") und Readiness separat (z. B. `start_period`/eigener Probe) nutzen; oder einen leichten `/health/ready?fast=1`-Modus ohne Celery-Probes für Docker bereitstellen und `--max-time` auf ≥10 s anheben.
- Effort: M
- Status: open

### AUD-2026-12-04-DEVOPS-10 — Backup-Sidecar ohne Healthcheck; Ausfall nur als Restart-Loop sichtbar
- Severity: medium
- Confidence: high
- Area: `deploy/docker-compose.yml` (`postgres-backup`)
- Evidence: `postgres-backup` beginnt `deploy/docker-compose.yml:414`; im gesamten Service-Block (414-668) existiert **kein** `healthcheck:` (YAML-Parse: `health=NO`). Der Loop schreibt bei Fehlschlag `.last_backup_status` und beendet sich nach `BACKUP_MAX_CONSECUTIVE_FAILURES` mit `exit 1` (Command-Block, „restart policy will retry, `docker ps` will show the loop"), `restart: unless-stopped` startet ihn neu. Es gibt keinen Metrics-/Alert-Pfad auf `.last_backup_status`.
- Impact: Scheitert das Backup dauerhaft (Volume voll, DB-Passwort-Rotation, `BACKUP_MIN_COPY_BLOCKS`-Gate schlägt an), bleibt der Container „Up" bzw. restartet still. Kein Health-Signal, keine Metrik, kein Alarm — der einzige Beleg ist eine Datei im Named Volume, die nur ein Operator auf dem Host liest (`docs/DEPLOY_RUNBOOK.md`, laut Command-Kommentar). Backup-Ausfall wird damit erst beim Restore-Versuch entdeckt.
- Recommendation: `healthcheck` ergänzen, der `.last_backup_status` auf `status=ok` und Alter < 2×`BACKUP_INTERVAL` prüft; Statusdatei zusätzlich als Prometheus-Textfile/`node_exporter`-Metric oder per Celery-Heartbeat exportieren und in die bestehende Health-/Alert-Kette aufnehmen.
- Effort: M
- Status: open

### AUD-2026-12-04-DEVOPS-11 — `pages.yml`-Deploy-Job ohne `timeout-minutes`
- Severity: low
- Confidence: high
- Area: `.github/workflows/pages.yml`
- Evidence: `pages.yml:36-41` Job `deploy` mit `runs-on`, `environment`, aber ohne `timeout-minutes` (Skript-Check über alle Workflows: `pages.yml: MISSING timeout -> ['deploy']`). Alle anderen Nicht-Reusable-Jobs haben ein Timeout.
- Impact: Ein hängender `actions/deploy-pages`-Call belegt den Runner bis zum GitHub-Default (360 min) und blockiert über `concurrency.group: pages` (`:31-33`) jeden weiteren Pages-Deploy.
- Recommendation: `timeout-minutes: 10` am `deploy`-Job ergänzen.
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-12 — `workflow_dispatch` mit freiem `tag`-Input erlaubt `--clobber` auf jedes Release
- Severity: low
- Confidence: high
- Area: `.github/workflows/android-release.yml`
- Evidence: `android-release.yml:174-188`: bei `inputs.tag != ''` wird `gh release upload "$TAG" release-assets/*.apk --clobber` ausgeführt, ohne dass `$TAG` gegen die gebaute `VERSION` oder ein Muster geprüft wird (`:178`). Der Job hat `contents: write` (`:45-46`).
- Impact: Ein Maintainer (oder ein kompromittierter Account mit Dispatch-Recht) kann mit einem beliebigen Tag-String die APK-Assets eines bereits veröffentlichten, ggf. längst abgenommenen Releases überschreiben. Bei `--clobber` ohne Bestätigung ist das ein stiller Release-Tamper-Pfad.
- Recommendation: `$TAG` gegen `^v[0-9]+\.[0-9]+\.[0-9]+` validieren, `VERSION`-Gleichheit erzwingen (siehe DEV-07) und `--clobber` nur für Tags zulassen, die in diesem Run neu erzeugt wurden (oder `--clobber` entfernen).
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-13 — Debug-APK wird an öffentlichen GitHub-Releases veröffentlicht
- Severity: low
- Confidence: high
- Area: `.github/workflows/android-release.yml`
- Evidence: `android-release.yml:129-130` sammelt `app-debug.apk`, `:162-167` lädt es als Artifact, `:182-187` hängt `release-assets/*.apk` (also auch das Debug-APK) an das öffentliche Release. `android.yml:91-93` dokumentiert den Debug-Build als „cleartext HTTP for LAN dev stacks".
- Impact: Ein öffentlich verteiltes Debug-APK ist debuggbar (`android:debuggable`) und erlaubt Cleartext-Traffic; es ist kein Produktions-Artefakt. Nutzer, die es installieren, erhalten eine App mit schwächeren Plattform-Garantien. (Primär Android-/Security-Domäne — hier nur als Release-Pipeline-Beobachtung.)
- Recommendation: Debug-APK nur als Workflow-Artifact behalten, nicht an das Release hängen; oder als klar markiertes `-debug`-Asset mit eigenem Namen und Warnhinweis in den Notes.
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-14 — Teilweiser Multi-Tag-Push kann einen unsignierten Tag hinterlassen
- Severity: low
- Confidence: medium
- Area: `.github/workflows/docker-publish.yml`
- Evidence: `docker-publish.yml:488-508` pusht in einer Schleife **alle** Tags (`docker push "$tag"` pro Zeile aus `$TAGS`), sammelt das Digest aber nur vom **ersten** Tag (`:499-501`). SBOM (`:511`), Attestation (`:532`) und Signatur (`:543-547`) laufen erst nach der Schleife und nur für dieses eine Digest.
- Impact: Schlägt der Push des zweiten Tags (z. B. `latest`) nach dem ersten fehl, bricht der Job ab; der bereits gepushte erste Tag existiert dann **ohne** Signatur/Attestation. Ein Consumer, der diesen Tag (per Digest) zieht, findet keine cosign-Signatur — der `deploy-staging`-`resolve`-Job würde ihn korrekt ablehnen, aber der Tag bleibt im Registry-Registry-Zustand als „halb released" (der Header `:34-35` nennt genau dieses Ziel: „never cancel … would leave a partially released image").
- Recommendation: Entweder alle Tags erst nach erfolgreicher Signatur/Attestation setzen (Push des Digests, dann `crane tag`/`docker buildx imagetools create` für die übrigen Tags) oder pro Tag signieren und die Schleife bei Fehler rückwärts aufräumen (`docker buildx imagetools` delete).
- Effort: M
- Status: open

### AUD-2026-12-04-DEVOPS-15 — Toter Trigger-Kontext `github.event.release` in `release-client-artifacts.yml`
- Severity: info
- Confidence: high
- Area: `.github/workflows/release-client-artifacts.yml`
- Evidence: `release-client-artifacts.yml:32-33` triggert nur `workflow_dispatch`; `:77` setzt `RELEASE_TAG: ${{ github.event.release.tag_name }}` — bei `workflow_dispatch` ist `github.event.release` nicht definiert, der Ausdruck ist immer leer. Funktion rettet nur der Fallback `TAG="${INPUT_TAG:-$RELEASE_TAG}"` (`:81`).
- Impact: Kein Funktionsfehler heute, aber ein irreführender Rest aus einer geplanten `release`-Trigger-Variante; bei späterer Aktivierung eines `release`-Triggers würde der Wert plötzlich greifen und die Semantik ändern.
- Recommendation: Entfernen oder auf `github.event_name == 'release' && github.event.release.tag_name || ''` mit Kommentar umstellen.
- Effort: S
- Status: open

### AUD-2026-12-04-DEVOPS-16 — `docker wait` auf Migrate-Container ohne eigenes Timeout
- Severity: info
- Confidence: high
- Area: `.github/workflows/deploy-staging.yml`
- Evidence: `deploy-staging.yml:381` (`MIGRATE_RC="$(docker wait "$MIGRATE_ID")"`) und `:542` (identisch in Produktion) blockieren ohne Timeout. Einzige Schranke ist `timeout-minutes: 45` am Job (`:288`, `:433`).
- Impact: Hängt die Migration (Lock-Wait, langsames DDL), blockiert der Job bis zum Job-Timeout; bei SSH-Abbruch kann der Remote-`bash` mit `docker wait` verwaisen. Kein Datenrisiko, aber ein langsamer, schwer zu diagnostizierender Fehlerpfad (der Job-Timeout zeigt nicht, dass `migrate` hing).
- Recommendation: `timeout 1200 docker wait "$MIGRATE_ID"` (oder Polling mit Deadline) und bei Timeout `compose logs migrate` ausgeben.
- Effort: S
- Status: open

---

## Cross-Domain

- **security:** Debug-APK öffentlich (DEV-13) ist primär Android/Security; Keystore-Fingerprint `037f47fc` ist hart in `android-release.yml:150` verdrahtet (Rotation erfordert Workflow-Änderung) — Security/Android.
- **dependencies:** Ungepinnte Actions (DEV-04), `pip install` (DEV-05) und mutable Service-Tags (DEV-08) sind auch Dependency-Audit-Stoff; dortige CVE-/Lizenz-Bewertung bleibt der `dependencies`-Domäne.
- **backend:** Readiness-Kosten pro Docker-Poll (DEV-09) hängen an `health.py:_run_required_checks`; Optimierung (Fast-Path) gehört zur Backend-Domäne.
- **database:** Restore-Rehearsal-Semantik (DEV-02) betrifft Backup-/Migrations-Sicherheit; `deploy/verify-restore.sh` und `ADR-012` sind dort bereits Thema.
- **docs-se:** `deploy/README.md` und `docs/DEPLOY_RUNBOOK.md` beschreiben `.last_backup_status` als Vertrauensquelle (DEV-10) — Doku-Wahrheit vs. fehlende Automatisierung.

## Coverage & Grenzen

**Geprüft:** alle 15 Workflow-Dateien (Trigger, `permissions`, `concurrency`, Pins, Secrets, Timeouts, Retention, `workflow_run`, Fork-Safety); Compose-Healthchecks/Restart/Resource-Limits per YAML-Parse über `deploy/*` und `testing/*`; `postgres-backup`-Command-Block inkl. Failure-Loop; `verify-restore.sh`/`check-offhost-backup.sh`; `Makefile wipe`-Reihenfolge; `image_pin_registry.py --offline` (grün); `first-party-release.json` ↔ `VERSION` (konsistent, `1.9.0-beta.10`); Dockerfile-`USER app`; dependabot-Ecosysteme.

**Nicht geprüft / Grenzen:**
1. **Branch Protection / Required Checks** leben in GitHub-Repository-Settings, nicht im Tree — nicht verifizierbar. Die Aussage „welche Checks required sind" bleibt offen.
2. **Live-CI-Zustand:** `gh` ist im Audit-Container nicht installiert (`gh: command not found`); DEV-03 (Doppel-Lauf) ist aus der Workflow-Konfiguration abgeleitet (beide Trigger existieren nachweislich), nicht aus einem Live-Run-Log bestätigt.
3. **Secrets-Konfiguration:** Ob `STAGING_SSH_KEY`, `PRODUCTION_SSH_KEY`, `ANDROID_KEYSTORE_*` tatsächlich gesetzt sind und ob `staging`/`production`/`release`-Environments `required_reviewers` tragen, ist out-of-band (Settings) — die Preflights (`docker-publish.yml:212-227`, `deploy-staging.yml:440-451`) fail-closed, aber ihr realer Zustand ist ungeprüft.
4. **Keine Test-Ausführung:** Keine CI-Suite, kein Compose-Up, kein Docker-Pull ausgeführt (read-only Audit, Baseline-CI auf `main` wird als grün angenommen).
5. **Registry-Wahrheit:** Der GHCR-`--check`-Pfad wurde bewusst **nicht** ausgeführt (Netzwerk + Rate-Limit); nur die Offline-Hälfte lief.
6. **Keystore-Zertifikat:** Der erwartete SHA-256-Präfix `037f47fc` wurde nicht gegen den echten Keystore geprüft (Secret nicht zugänglich).
