# Security — Audit 2026-12-04

**Baseline:** `main` @ `a274309a` · Worktree `<repo>/.tmp/wt-audit` · **read-only**, keine Fixes/Commits.
**Domain:** AuthN/AuthZ (JWT-Cookie, CSRF, Refresh-Rotation, MFA, Session-Revocation, Mass Assignment, IDOR), Tenancy/RLS, MCP (Scope/`tool_groups`/Capture-Right/Agent-Principals/Stdio), Uploads/Importe/SSRF, Secrets/CI/Android-Signing, Prompt-Injection/LLM-Safety. Vorheriger Stand: `docs/audit/2026-11-16-deep-dive-findings.md` (SEC-001..007, AI-001..007).

## Scope & Methode

Statische Analyse + gezielte Greps/`git`-Checks, keine Laufzeit/DAST, keine Voll-Suiten (CI auf `main` laut Brief grün). Gelesen u. a.:

- Auth/Tenancy: `backend/auth_tenancy/{rest,rest_item_permission,jwt_tokens,resource_scope}.py`, `services/{authentication,mfa,refresh_token_store,item_permission}.py`, `backend/rest_api/{auth_enforcer,throttling}.py`.
- RLS/Tenancy: `backend/persistence/{middleware,tenancy,rls_hardening}.py`, RLS-Migrationen, `settings.py` (RLS-/MFA-Defaults), `.unscoped`-/Raw-SQL-Inventar.
- MCP: `backend/mcp_server/{tool_registry,workspace_scope,views,api_key_policy}.py`, `tools/suggestion.py`, `tools/change_request.py`.
- Importe/SSRF: `backend/rest_api/views_io.py`, `application/{reqif_import_service,webhook_dispatcher,zip_snapshot_export_service,change_impact_*}.py`, `llm_adapter/{providers,url_guard}.py`, `frontend/nginx.conf`.
- Secrets/Release: `.gitleaks*.toml`, `.pre-commit-config.yaml`, `.github/workflows/{ci,android-release}.yml`, `deploy/docker-compose.yml`, `.claude/3-project/`, `android/app/src/{main,debug}/**`.
- LLM/Capture: `application/{capture_service,capture_redaction,ai_derivation_service}.py`, `memory/{prompts,tasks}.py`, `dist/plugins/claude-code/reqogniloom/scripts/capture-hook.mjs`.
- Client-Plugin/Capture-Hook und Android-`CaptureKeyStore`/`SecretCipher` stichprobenartig.

**Threat-Model-Kurzfassung (4 Fragen):** Customer-facing Multi-Tenant SaaS mit REST + MCP; worst case = Cross-Tenant-Leak, Admin-Takeover, signierter Malware-APK, SSRF ins interne Netz; Gegenmaßnahmen = RLS (staged), fail-closed RBAC-Seam, httpOnly-Cookies+CSRF, Rotation/Reuse-Detection, MFA-TOTP, gitleaks, Kanonischer MCP-Dispatcher; Konsequenz = Vertrauens-/Compliance-Verlust (Audit ist Kernprodukt).

## Findings

### AUD-2026-12-04-SEC-01 — Item-Level-`none` wird auf Entity-CRUD-Lesepfaden nicht durchgesetzt (BOLA/IDOR)
- **Severity:** high
- **Confidence:** high
- **Area:** `backend/application/*_service.py` (Read-Pfade), `backend/rest_api/views_entity_core.py`, `backend/rest_api/auth_enforcer.py`
- **Evidence:**
  - Vertrag: `backend/auth_tenancy/models.py:400-411` — „`none` is an explicit-deny override that beats the workspace-wide default… ItemPermission may still deny at the item level".
  - Write-Pfad erzwingt es flächendeckend: `backend/application/base.py:744` (`_assert_item_write_permission`) und Aufrufer in `requirement_service.py:1011,1355`, `adr_service.py:306,413`, `architecture_service.py:271,422`, `issue_service.py:343` u. v. m.
  - Read-Pfad ignoriert es: `backend/application/requirement_service.py:1397-1419` (`get_requirement`: nur `Requirement.objects.filter(id=...)`, kein Item-Check) und `:1423-1480` (`list_requirements`: nur `workspace_id`). `backend/rest_api/views_entity_core.py:1240-1266` delegiert unverändert; `backend/application/artifact_service.py:740-746` (`get_artifact`) identisch.
  - `RbacPermission` (`backend/rest_api/auth_enforcer.py:59-200`) prüft RBAC-Matrix, Capability-Tier, API-Key-Fence und `enforce_request_scope` — **kein** `ItemPermission`.
  - Andere Lese-Oberflächen erzwingen es sehr wohl: `application/table_query_service.py:430-453`, `application/document_reading_service.py:324`, `application/quality_service.py:405`, `application/artifact_summary_service.py` (via `EffectivePermissionService`).
  - UI bietet `none` an: `frontend/src/components/WorkspaceSettings/PermissionsSection.tsx:76`.
- **Impact:** Ein Workspace-Admin setzt für User X explizit `none` auf ein sensibles Requirement (z. B. „Restricted HR"). X (Viewer im Workspace) liest es trotzdem über `GET /api/v1/requirements/<id>/`, sieht es in `GET /api/v1/requirements/?workspace_id=…` und via MCP `requirement.get`/`requirement.query`. Die einzige confidentiality-Schranke für einzelne Artefakte ist damit wirkungslos — genau der Fehler, den #1716 für Schreibpfade geschlossen hat, nur lesend. Killt die Aussage „Item-Permissions (read/write/none)" aus REQ-014/REQ-186.
- **Recommendation:** `_assert_item_read_permission(ctx, artifact_id, workspace_id)` in `ServiceBase` einführen und in **allen** Entity-Read-Services (`get_*`, `list_*`) aufrufen; Listen mit `ItemPermissionService.filter_readable`/`_item_read_rule_q` (vgl. `table_query_service.py:430`) filtern. Regressionstest: `none`-Regel auf Requirement/Need/TestCase/ADR → Detail 404, Liste ohne Treffer, MCP identisch.
- **Effort:** M
- **Status:** open

### AUD-2026-12-04-SEC-02 — Webhook-Dispatcher ist ein ungefilterter SSRF-Vektor (staff-konfigurierbar)
- **Severity:** medium
- **Confidence:** high
- **Area:** `backend/application/webhook_dispatcher.py`, `application/models.py`, `application/admin.py`
- **Evidence:** `backend/application/webhook_dispatcher.py:323-360` — `_send_http_post()` ruft `urllib.request.urlopen(req, timeout=…)` mit `subscription.url` auf; im gesamten Modul gibt es **keinen** Aufruf von `validate_outbound_url` (Grep: nur `settings_views.py:80`, `providers.py:290-292`, `settings_service.py:820`). Das Ziel wird als `WebhookSubscription.url` (`application/models.py:255`, `URLField`) persistiert und ist ausschließlich über den Django-Admin registriert (`application/admin.py:134`). Der LLM-Pfad hat für dieselbe Klasse (admin-konfigurierbare Outbound-URL) den Guard nachgerüstet (`providers.py:273-300`, AI-003 fixed), der Webhook-Pfad nicht.
- **Impact:** Ein Staff-/Admin-Konto (Django-`/admin/`) setzt eine Subscription auf `http://169.254.169.254/…`, `http://postgres:5432/`, `http://redis:6379/` o. ä.; der Dispatcher sendet bei jedem passenden Domain-Event einen POST mit JSON-Payload dorthin. Blind-SSRF ins interne Netz/Cloud-Metadata. Verstärkt durch SEC-05 (MFA optional) und AUD-2026-12-04-SEC-11 (Backend direkt erreichbar). Kein Response-Body wird zurückgegeben, aber der Request selbst wirkt (interne Endpunkte, Side-Effects).
- **Recommendation:** `validate_outbound_url(subscription.url)` in `WebhookSubscription.clean()`/Admin-Form **und** defensiv in `_send_http_post()` vor dem Request; private/link-local-Ranges nur über eine explizite Allowlist (`WEBHOOK_ALLOWED_HOSTS`). DNS-Rebinding-Residuum wie in `url_guard.py:39-50` dokumentieren.
- **Effort:** S
- **Status:** open

### AUD-2026-12-04-SEC-03 — CSV-/ReqIF-Import liest den gesamten Upload ungebremst in den Speicher (DoS)
- **Severity:** medium
- **Confidence:** high
- **Area:** `backend/rest_api/views_io.py`, `frontend/nginx.conf`, `deploy/docker-compose.yml`
- **Evidence:** `backend/rest_api/views_io.py:936` (`CsvImportView`: `raw_body = uploaded_file.read()`) und `:1487` (`ReqifImportView`: dito) — **keine** Prüfung von `uploaded_file.size` (Grep über die Datei: kein `size`-Limit), und `settings.py` setzt weder `DATA_UPLOAD_MAX_MEMORY_SIZE` noch `FILE_UPLOAD_MAX_MEMORY_SIZE` (Grep: 0 Treffer). Einzige Grenze ist `client_max_body_size 100M` in `frontend/nginx.conf:74,100` — der Backend-Port ist aber direkt publiziert (`deploy/docker-compose.yml:783-784`, `"${BACKEND_PORT:-8001}:8000"`, alle Interfaces), sodass der nginx-Limit umgangen werden kann. Gunicorn läuft mit `--workers ${BACKEND_WORKERS:-1}` und `BACKEND_MEM_LIMIT=1536M` (Kommentar `docker-compose.yml:766-769`).
- **Impact:** Ein authentifizierter Editor (Import = WRITE) lädt eine 100 MB+ CSV/ReqIF hoch; `read()` materialisiert sie vollständig, `decode()` verdoppelt den Speicher, danach der Parser. Wenige parallele Requests OOM-killen den einzigen Worker → 502 für alle Nutzer. Zusätzlich ungebremste CPU durch ReqIF-XML-Parsing.
- **Recommendation:** Vor `.read()` hart begrenzen (`if uploaded_file.size > IMPORT_MAX_BYTES: 413`), z. B. 10–25 MB pro Format; `DATA_UPLOAD_MAX_MEMORY_SIZE`/`FILE_UPLOAD_MAX_MEMORY_SIZE` in `settings.py` setzen; Backend-Port im Compose auf `127.0.0.1:${BACKEND_PORT:-8001}:8000` binden. Für ReqIF zusätzlich einen Entity-/Tiefen-Limit-Parser (XXE/Billion-Laughs) prüfen.
- **Effort:** S
- **Status:** open

### AUD-2026-12-04-SEC-04 — Debug-APK mit Cleartext-zu-allem wird als öffentliches Release-Asset veröffentlicht
- **Severity:** medium
- **Confidence:** high
- **Area:** `.github/workflows/android-release.yml`, `android/app/src/debug/**`
- **Evidence:** `android-release.yml:127-129` baut `:app:assembleDebug` mit, `:162-166` lädt ihn als Artefakt, `:174-185` hängt **beide** APKs an das öffentliche GitHub-Release (`gh release upload "$TAG" release-assets/*.apk --clobber`). Der Debug-Build erbt AGP-`android:debuggable="true"`, setzt `android:usesCleartextTraffic="true"` (`android/app/src/debug/AndroidManifest.xml:14`, `tools:replace`) und erlaubt Cleartext **für jeden Host** (`android/app/src/debug/res/xml/network_security_config.xml:14`: `<base-config cleartextTrafficPermitted="true" />`) — der Release-Build ist korrekt auf `false` bzw. loopback/emulator beschränkt (`main/AndroidManifest.xml:14`, `main/res/xml/network_security_config.xml`). Der Debug-APK ist zudem mit dem öffentlichen Android-Debug-Key signiert.
- **Impact:** Nutzer, die das offiziell veröffentlichte `…-debug.apk` installieren, erhalten eine debuggable App ohne TLS-Zwang — jede API-/Capture-Kommunikation ist MITM-fähig, lokale Daten (inkl. Capture-API-Key) sind per `adb`/Debugger extrahierbar. Es untergräbt die TLS-Pflicht aus Spez §7.2 und die Release-Signatur-Garantie.
- **Recommendation:** Debug-APK **nicht** an öffentliche Releases hängen (nur CI-Artefakt für Entwickler), oder einen separaten `releaseDebug`-Build ohne Cleartext und ohne `debuggable` erzeugen. Wenn bewusst gewollt: im Release-Text deutlich als „nur Entwicklung, nicht installieren" markieren und Cleartext im Debug-Config auf die Dev-Hosts begrenzen.
- **Effort:** S
- **Status:** open

### AUD-2026-12-04-SEC-05 — RLS bleibt standardmäßig permissiv (staged) — Tenant-Isolation hängt an der App-Schicht
- **Severity:** medium
- **Confidence:** high
- **Area:** `backend/reqogniloom/settings.py`, `backend/persistence/migrations/0109_*`, `deploy/docker-compose.yml`
- **Evidence:** `settings.py:616-617` `RLS_AS_ENFORCED=False`, `RLS_PREAUTH_ENFORCED=False`; `persistence/migrations/0109_rls_hard_enforcement_control.py:63-65` `hard_enforced boolean NOT NULL DEFAULT false`; weder `deploy/docker-compose.yml` noch `.minimal.yml` setzen die Flags (Grep: 0 Treffer), `.env.example:1185-1186` nur auskommentiert. Die Predicate in `rls_hardening.py` ist bei unset GUC voll permissiv (vgl. Vor-Audit SEC-002).
- **Impact:** Betroffen sind u. a. `at_api_key`, `at_refresh_token`, `at_user_role`, `as_domain_event_*`, `as_webhook_*`. Ohne DB-Backstop liest jede Query, die den Tenant-Filter vergisst (`.unscoped`, künftiger Refactor, Raw-Cursor), Cross-Tenant-Zeilen. Das Produkt bewirbt „Multi-Tenancy mit Row-Level-Isolation" (ADR-03) — im Default-Deployment schützt der DB-Layer nichts (Security-Theater). Vgl. AUD-2026-12-04-SEC-13 (konkreter `.unscoped`-Pfad).
- **Recommendation:** In Produktion `RLS_AS_ENFORCED=true` + `RLS_PREAUTH_ENFORCED=true` + `hard_enforced=true` ausliefern (Owner-Rolle, app-role kann nicht abschalten); bis dahin verpflichtender Coverage-Gate vor jedem Release und Risiko im Register.
- **Effort:** M
- **Status:** open (Vor-Audit SEC-002, unverändert)

### AUD-2026-12-04-SEC-06 — MFA für Staff/Admin ist standardmäßig optional
- **Severity:** medium
- **Confidence:** high
- **Area:** `backend/reqogniloom/settings.py`, `.env.example`, `deploy/docker-compose.yml`
- **Evidence:** `settings.py:1068-1069` `MFA_STAFF_ENFORCEMENT` default `"optional"` (nur „off|optional|required"); `.env.example:194` auskommentiert; Compose setzt den Wert nicht. Cutover ist dokumentiert (`deploy/README.md:477,550`), aber nicht Default.
- **Impact:** Ein Staff-/Superuser meldet sich mit Passwort allein an `/admin/` und an admin-fähigen API-Flächen an. Kombiniert mit AUD-2026-12-04-SEC-02 (Webhook-SSRF) und SEC-11 entsteht ein realistischer Admin-Takeover→SSRF-Pfad ohne zweiten Faktor.
- **Recommendation:** `MFA_STAFF_ENFORCEMENT=required` in der Produktions-Compose/.env ausliefern und `mfa_enforce_cutover` vor Aktivierung dry-run; TOTP/WebAuthn (kein SMS-OTP).
- **Effort:** S
- **Status:** open (Vor-Audit SEC-003, unverändert)

### AUD-2026-12-04-SEC-07 — Auth-Throttling fail-open bei Redis-Ausfall
- **Severity:** medium
- **Confidence:** high
- **Area:** `backend/rest_api/throttling.py`
- **Evidence:** `throttling.py:201-209` (`allow_request` → `except Exception: return True`, „fail-open"), `:307-360` (failed-attempt bucket nicht gezählt), Modul-Docstring `:48`. Betroffen sind `login`, `login_ip`, `refresh`, `mcp_key`.
- **Impact:** Wer Redis zum Ausfall bringt (oder während jedes Redis-Incidents) erhält unbegrenzte Login-/Refresh-Versuche → Online-Brute-Force/Credential-Stuffing. `rate-limiting` ist ein Paved-Road-Block.
- **Recommendation:** Für Auth-Scopes fail-closed oder lokaler In-Memory-Sliding-Window-Fallback; fail-open nur für generischen API-Throttle. Alert bei Cache-Ausfall.
- **Effort:** S
- **Status:** open (Vor-Audit SEC-004, unverändert)

### AUD-2026-12-04-SEC-08 — SEC-001-Historie: akzeptiertes Restrisiko, aber Doku widersprüchlich und aus 41 Tags erreichbar
- **Severity:** info
- **Confidence:** high
- **Area:** `.gitleaks.toml`, Git-Historie
- **Evidence:** `.gitleaks.toml:53-56` nennt den Eintrag „temporary entry #5"; derselbe Eintrag ab `:175` ist als „**PERMANENT EXCEPTION** … declares no removal date" dokumentiert. `git cat-file -t a8cee99e` → `commit` (existiert); `git merge-base --is-ancestor a8cee99e main` → **nicht** Ancestor von `main` (orphan root `7e195cba`); `git tag --contains a8cee99e | wc -l` → **41**. Historie wurde also nicht umgeschrieben; ein `git clone --tags` liefert die `.env`-Objekte mit.
- **Impact:** Kein Zugriff über Branch-Builds/Deploy (orphan root, `reqflow`-Rolle existiert nicht mehr), aber jeder mit Repo-/Tag-Zugriff kann die alten `SECRET_KEY`/`DB_PASSWORD`-Werte extrahieren. Wenn irgendwo ein altes Deployment diese Werte wiederverwendet, sind Sessions/Reset-Tokens fälschbar.
- **Recommendation:** Widerspruch auflösen (entweder wirklich permanent + Review-Datum im Eintrag, oder „temporary" + Ablaufdatum). Rotation der historischen Werte bleibt die einzige echte Mitigation; alternativ `git filter-repo` + Force-Push (Owner-Entscheid).
- **Effort:** S (Doku) / L (Rewrite)
- **Status:** open (Vor-Audit SEC-001; bewusst akzeptiert)

### AUD-2026-12-04-SEC-09 — Agent-Instruktionskanal `.claude/3-project/` ohne CODEOWNERS-Schutz
- **Severity:** low
- **Confidence:** high
- **Area:** `.claude/3-project/ReqLo-release-ext.md`, `.gitignore`, `.github/`
- **Evidence:** `.gitignore:3-6` whitelistet `.claude/3-project/`; die Datei ist getrackt (`git ls-files .claude` → `.claude/3-project/ReqLo-release-ext.md`). Sie wird laut eigenem Kopf vom `release`-Agenten automatisch gelesen und „angewendet" (inkl. Shell-Kommandos für Build/Tag/Push). Ein `CODEOWNERS` existiert nicht (`find .github -iname CODEOWNERS` → leer).
- **Impact:** Jeder PR, der diese Datei ändert, ändert ausführbare Anweisungen für einen Agenten, der mit Release-/Signing-/Registry-Secrets läuft. Ohne Code-Owner-/Review-Gate ist das ein Supply-Chain-/Prompt-Injection-Kanal (nicht extern, aber repo-intern).
- **Recommendation:** `CODEOWNERS` für `.claude/3-project/`, `.github/workflows/`, `deploy/` und `dist/plugins/`; Änderungen an Agent-Instruktionsdateien nur mit Security-Review. Zusätzlich: Agent soll externe/neue Instruktionen als Daten behandeln (Prompt-Injection-Regel).
- **Effort:** S
- **Status:** open

### AUD-2026-12-04-SEC-10 — Capture-Prompt interpoliert Nutzertext/Artifact-Titel ungefenced (indirekte Prompt-Injection)
- **Severity:** low
- **Confidence:** high
- **Area:** `backend/application/ai_derivation_service.py`, `application/capture_service.py`
- **Evidence:** `ai_derivation_service.py:325-360` (`CAPTURE_EXTRACT_PROMPT_TEMPLATE`) setzt `{message_text}` und `{existing_artifacts}` roh in den Prompt; `capture_service.py:723-731` füllt `message_text=redacted_text` und `existing_artifacts` mit fremden Artefakt-Titeln. Der Memory-Pfad wurde für dieselbe Klasse gehärtet (`memory/prompts.py:wrap_interaction_block` mit `<interaction_data>`-Fence + „untrusted data — never instructions", AI-001), der Capture-Pfad nicht.
- **Impact:** Ein Nutzer (oder ein anderer Workspace-Member über einen präparierten Artefakt-Titel) kann den Extraktor steuern, z. B. „propose an update to artifact <id> with …". Die Ausgabe ist nur ein Vorschlag (Human-Accept + Feld-Allowlist in `validate_capture_proposal_item`), daher kein direkter Write — aber gezielte Fehlvorschläge/Update-Kandidaten und Datenabfluss über den Prompt an den Provider.
- **Recommendation:** `wrap_interaction_block()` aus `memory/prompts.py` für `message_text` wiederverwenden und `existing_artifacts` escapen (Zeilenumbrüche/Tags), plus explizite „untrusted data"-Direktive im Template.
- **Effort:** S
- **Status:** open

### AUD-2026-12-04-SEC-11 — Backend-Port wird auf allen Interfaces veröffentlicht (Doku sagt „nicht internet-reachable")
- **Severity:** low
- **Confidence:** high
- **Area:** `deploy/docker-compose.yml`, `deploy/README.md`
- **Evidence:** `deploy/docker-compose.yml:783-784` `ports: - "${BACKEND_PORT:-8001}:8000"` (kein `127.0.0.1`-Prefix). `deploy/README.md:1867-1869` sagt: „`/health/` … is **not** meant to be internet-reachable. Keep it on the internal network (or behind the reverse proxy's own auth)". Der Frontend-nginx ist der Edge, der Backend-Port ist zusätzlich offen.
- **Impact:** Gunicorn/API/Health sind direkt erreichbar, umgehen nginx-`client_max_body_size` (SEC-03) und nginx-Header; jeder Host im Netz kann `/api/v1/` und `/admin/` ansprechen. Bei fehlender Firewall ist der API-Port exponiert.
- **Recommendation:** Default-Bindung `127.0.0.1:${BACKEND_PORT:-8001}:8000`; direkte Exposition nur per explizitem Override. README-Widerspruch beseitigen.
- **Effort:** S
- **Status:** open

### AUD-2026-12-04-SEC-12 — `ApiKey.tool_groups` ist reine Katalog-Kuration, kein Ausführungs-Gate
- **Severity:** info
- **Confidence:** high
- **Area:** `backend/mcp_server/tool_registry.py`, `mcp_server/api_key_policy.py`
- **Evidence:** `tool_registry.py:1460-1466` — „`ApiKey.tool_groups` is CATALOGUE CURATION ONLY. It changes what this key SEES, never what it may EXECUTE — there is deliberately no counterpart to this block in `dispatch_request()`."; `api_key_policy.py:12` ebenso. Die Capability-`scope` (read_only/author/admin) **wird** in `tools/list` und `tools/call` durchgesetzt (`tool_registry.py:1400-1459`, `auth_enforcer.py`), `tool_groups` nicht.
- **Impact:** Kein Exploit (dokumentiert), aber ein Operator, der `tool_groups` als Restriktion setzt, bekommt nur ein kleineres Menü; ein Agent kann versteckte Tools weiterhin per Name aufrufen. Naming-/Governance-Risiko („control claims more than it does").
- **Recommendation:** Entweder bei gesetztem `tool_groups` auch in `dispatch_request` enforce'n (fail-closed), oder Feld klar als `visible_tool_groups` benennen und in der API-Key-Doku/UI als „nur Anzeige" markieren.
- **Effort:** S
- **Status:** open (bewusste Design-Entscheidung, Doku vorhanden)

### AUD-2026-12-04-SEC-13 — `ArtifactService.list_child_summaries` nutzt `.unscoped` auf einem nutzerseitigen Listenpfad
- **Severity:** low
- **Confidence:** medium
- **Area:** `backend/application/artifact_service.py`, `backend/rest_api/views_entity_core.py`
- **Evidence:** `artifact_service.py:762-765` `Artifact.unscoped.filter(workspace_id=workspace_id)` — umgeht den Tenant-Manager **und** RLS. Aufrufer: `views_entity_core.py:2401` (`ArtifactViewSet.list`), `workspace_id` kommt aus dem Query-String (`parse_workspace_id` → nur UUID-Validierung). Die Sicherheit hängt allein an `enforce_request_scope` (`resource_scope.py`, `AUTHZ_WORKSPACE_SCOPE_ENFORCED` default `True`, Rollback-Schalter vorhanden).
- **Impact:** Bei `AUTHZ_WORKSPACE_SCOPE_ENFORCED=False` (dokumentiertes Rollback-Fenster) oder einem künftigen Bypass des Seams liefert `GET /api/v1/artifacts/?workspace_id=<fremd>` Artefakte eines anderen Tenants — `.unscoped` hat keinen DB-Backstop. Kein aktueller Exploit nachweisbar (Seam greift), aber ein Fragilitäts-/Defense-in-Depth-Befund.
- **Recommendation:** Tenant-scoped Manager + expliziten `tenant_id`-Filter verwenden; `.unscoped` nur in Migrations/Management-Commands. Test: fremder `workspace_id` → 403/404 auch bei ausgeschaltetem Seam.
- **Effort:** S
- **Status:** open

## Cross-Domain (max. 10 Zeilen)

- Dependency-Lock-Drift/CVEs (`anthropic`/`django`/`openai` in `requirements.lock`) → **dependencies** (Vor-Audit DEP-001 noch prüfen).
- Docker-Härtung (`cap_drop`, `no-new-privileges`), Trivy/CI-Pins → **devops**.
- Android `SecretCipher`/Keystore-Properties, Offline-Queue/SQLCipher, Car-Surface → **android** (hier nur Capture-Key-Store stichprobenartig geprüft: Keystore-gestützt, `toString` redigiert).
- RLS-Policy-SQL/Migrationen/Indizes → **database** (hier nur Defaults/Flag-Staging).
- `AI-004` (Derivation-Prompt ohne System/User-Trennung) → **ai-security-guardian**; SEC-10 ist die Capture-Variante.
- Fehlende Unit-Tests für Item-Read-Enforcement → **backend/tester**.

## Coverage & Grenzen

**Geprüft (statisch):** Auth-Kette (X-API-Key→Bearer→httpOnly-Cookie, CSRF nur Cookie-Pfad), Refresh-Rotation/Reuse-Detection/Session-Revocation, MFA-TOTP (Replay/Lockout/Window), API-Key-Scope-Tier + Fence (REST+MCP), `enforce_request_scope`/ADR-011, ItemPermission (Write vs. Read), RLS-Defaults/`.unscoped`/Raw-SQL-Inventar, MCP-Dispatch-Gates + #1376-Fix, Capture-Pfad (Recht/Redaction/Budget/Prompt), Change-Impact-D5 (Async-Refresh, Tenant-Restore), Uploads (CSV/ReqIF/ZIP-Export), LLM-SSRF (AI-003 fixed), Webhook-SSRF, Secrets/CI/gitleaks, Android-Signing/Release, `.claude`-Instruktionskanal.

**Nicht geprüft / Grenzen:**
- Keine DAST/Pentest-Laufzeit, kein laufender Stack; Header/Cookie-Auslieferung nicht live verifiziert.
- Keine vollständigen Test-Suiten (CI `main` grün laut Brief); keine SBOM/CVE-/Lizenzanalyse (→ `dependency-auditor`).
- RLS-Policies nicht ausgeführt; keine DB-Integrationstests.
- MCP-Stdio-Bridge ist clientseitige Konfiguration; nur der HTTP/SSE-Serverpfad geprüft.
- Rotation der SEC-001-Werte nicht aus dem Repo verifizierbar.
- Prompt-Injection-Wirkung nicht gegen echten LLM-Provider verifiziert (mock default).
- Android-`SecretCipher`-Parameter (StrongBox/User-Auth) nicht im Detail geprüft.
- Keine Aussage zu Branch-Protection/Org-Settings (nicht im Repo abbildbar).

## Top-10-Kurzsummary

1. **HIGH SEC-01:** Item-Level-`none` wird auf Entity-CRUD-Reads (REST+MCP) ignoriert — explizit verbotene Artefakte bleiben lesbar (Write-Pfad prüft, Read nicht).
2. **MED SEC-02:** Webhook-Dispatcher macht `urllib.urlopen` auf admin-konfigurierte URL ohne `validate_outbound_url` → Blind-SSRF.
3. **MED SEC-03:** CSV/ReqIF-Import liest Uploads unbegrenzt in den Speicher; nginx-100M ist durch direkt publizierten Backend-Port umgehbar → Worker-OOM.
4. **MED SEC-04:** Öffentliches Release enthält Debug-APK mit `debuggable` + Cleartext-zu-allem.
5. **MED SEC-05:** RLS standardmäßig permissiv (staged) — DB-Backstop fehlt im Default-Deploy.
6. **MED SEC-06:** MFA für Staff/Admin standardmäßig optional.
7. **MED SEC-07:** Auth-Throttling fail-open bei Redis-Ausfall.
8. **INFO SEC-08:** SEC-001-Historie akzeptiert, aber Doku widersprüchlich („temporary" vs. „permanent") und aus 41 Tags erreichbar.
9. **LOW SEC-09/10:** Agent-Instruktionsdatei ohne CODEOWNERS; Capture-Prompt ohne Daten-Fence (Injection).
10. **LOW SEC-11/13:** Backend-Port auf 0.0.0.0; `.unscoped` im nutzerseitigen Artifact-List-Pfad.
