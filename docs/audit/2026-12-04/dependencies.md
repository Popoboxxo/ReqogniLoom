# dependencies — Audit 2026-12-04

## Scope & Methode

**Baseline:** `main` @ `a274309a` (VERSION `1.9.0-beta.10`), Worktree `.tmp/wt-audit`. Read-only; keine Installs, keine Builds, keine Commits.

Geprüft (alle Pfade relativ zum Repo-Root):

| Ökosystem | Manifeste | Tooling |
|---|---|---|
| Python | `backend/requirements.txt`, `backend/requirements.lock`, `backend/requirements-torch.txt` | `pip-audit` **nicht installiert** → OSV-`querybatch` über die 143 gepinnten Lock-Pakete (read-only HTTP) |
| npm (5 Trees) | `frontend/`, `e2e/`, `promptfoo/`, `/` (root), `integrations/hermes-plugin/reqogniloom/` | `npm audit --json` je Tree (Registry erreichbar); Lockfile-Parsing für Duplikate/Resolution-Origins/install-Scripts |
| Docker | `backend/Dockerfile`, `frontend/Dockerfile`, `deploy/*.yml`, `testing/*.yml` | Pin-/Digest-Vergleich, Base-Image-Digests |
| GitHub Actions | `.github/workflows/*.yml` (15 Workflows) | SHA- vs. Floating-Tag-Inventar |
| Android | `android/gradle/libs.versions.toml`, `gradle-wrapper.properties`, `*.gradle.kts` | OSV-`querybatch` (Maven) über 13 gepinnte Koordinaten |

Ergebnis der Scans (Belege für die Hygiene-Aussagen unten): `npm audit` meldet **0 high/critical** in `frontend` (5 moderate), `e2e`, `promptfoo`, root; **3 high + 2 moderate** in `integrations/`. OSV meldet **0 Advisories** über die 143 Python-Lock-Pakete und **0** über die 13 Android-Koordinaten. Alle 5 `package-lock.json` lösen **ausschließlich** auf `https://registry.npmjs.org/` auf (0 git/file/link-Resolutions), kein `.npmrc` im Repo. Das ist eine gute Grundlage — die Findings unten betreffen Drift, Scope-Lücken und Gate-Mechanik, nicht akut ausnutzbare CVEs im Produktionspfad.

## Findings

### AUD-2026-12-04-DEPENDENCIES-01 — `requirements.lock` ist an 6 Stellen hinter `requirements.txt` (u. a. der exakte TOTP-Pin)
- Severity: medium
- Confidence: high
- Area: `backend/requirements.lock` / `backend/requirements.txt`
- Evidence: Die Datei schreibt sich selbst vor, bei jeder Änderung von `requirements.txt` neu erzeugt zu werden (`backend/requirements.txt:4-8`). Letzter Lock-Commit: `517827bf 2026-11-19`, letzter `requirements.txt`-Commit: `4f150d22 2026-12-04`. Vollvergleich aller Pins (Skript: jede `>=`-Floor und jeder `==`-Pin gegen die Lock-Version) ergibt 6 Verstöße:

  | Paket | `requirements.txt` | `requirements.lock` | Zeilen |
  |---|---|---|---|
  | `pyotp` (**exakter** Security-Pin, user gate U-2) | `==2.12.2` | `2.10.0` | `:123` / `:125` |
  | `anthropic` | `>=2.14.0` | `2.9.0` | `:140` / `:35` |
  | `openai` | `>=3.61.0` | `3.52.0` | `:141` / `:110` |
  | `redis` | `>=8.2.0` | `8.1.0` | `:71` / `:137` |
  | `pypdf` | `>=7.2.0` | `7.1.0` | `:95` / `:126` |
  | `reportlab` | `>=5.1.2` | `5.1.0` | `:98` / `:140` |

  Kein CI-Schritt liest die Datei: `grep -rn 'requirements\.lock' .github/ Makefile backend/Dockerfile scripts/` → **leer**. Der einzige existierende Guard prüft genau **ein** Paket, `honcho-ai` (`backend/memory/tests/test_honcho_deploy_contract.py:460-478`), und benennt dort exakt diesen Fehlermodus: „a CVE check against the lock answers for a client that is not deployed". Der Waiver-/Bump-Zug (`#2188` openai, `#2193` anthropic, `#2190` pypdf, `#2195` reportlab) hat die Datei nicht mitgezogen.
- Impact: Die Datei ist laut Kopf „documentation only", also kein Runtime-Risiko — aber sie ist die einzige Stelle, an der laut eigenem Anspruch ein CVE-Check gegen die *transitive* Closure ohne Build möglich ist. Wer heute einen Advisory gegen `pyotp`/`openai`/`redis` gegen den Lock prüft, prüft eine andere Bibliothek als die, die im Image läuft (TOTP-Bibliothek zwei Minor-Versionen zu alt). `backend/requirements.lock:7` behauptet zudem Base-Image `sha256:65a65fc7…`, das Dockerfile nutzt `sha256:08a4c22c…` (`backend/Dockerfile:8`, `:53`).
- Recommendation: `requirements.lock` im selben PR wie jede `requirements.txt`-Änderung neu erzeugen (Repro-Kommando steht im Lock-Kopf `:19-27`), und den bestehenden Ein-Paket-Guard aus `test_honcho_deploy_contract.py` zu einem generischen Test über *alle* Pins verallgemeinern (Floor-Vergleich wie oben; `pyotp`-`==` als Sonderfall). Alternativ die Datei löschen — ein Dokument, das niemand prüft, ist schlechter als keines.
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-02 — npm-Waiver ist ein datierter CI-Ausfall: Ablauf 2026-12-15, Advisory bereits zurückgezogen
- Severity: high
- Confidence: high
- Area: `.github/npm-audit-waivers.json`, `scripts/tests/test_npm_audit_waivers.py`
- Evidence: Waiver `GHSA-fc5q-39xc-vjpf`, `"expires": "2026-12-15"` (`.github/npm-audit-waivers.json:4-7`). `test_no_waiver_is_expired` prüft **unbedingt** `expires > today` (`scripts/tests/test_npm_audit_waivers.py:66-73`) und ist laut Modul-Docstring in den repository-tests von `ci.yml` verdrahtet. Zusätzlich nagelt `test_picomatch_waiver_matches_the_reviewed_exception` den Wert hart fest: `assert waiver["expires"] == "2026-12-15"` (`:76-81`).
  Der Advisory selbst existiert nicht mehr: `GHSA-fc5q-39xc-vjpf` = CVE-2026-112366 (picomatch) ist **am 2026-11-18 zurückgezogen** („not a security issue", Quelle: github.com/advisories/GHSA-fc5q-39xc-vjpf). Im aktuellen `npm audit` des `frontend` taucht die ID nicht mehr auf (Report-Advisory-IDs: 1250742 glob, 1244623/1251034 minimatch, 1251040 terser) — der Waiver schützt also nichts mehr.
- Impact: Ab **2026-12-16** schlägt `test_no_waiver_is_expired` in jedem Branch fehl → jeder PR und jeder Release-Cut ist blockiert, ohne dass eine echte Vulnerability dahintersteht. Das ist ein deterministischer Release-Blocker in 11 Tagen, kein hypothetisches Risiko.
- Recommendation: Waiver entfernen (Advisory withdrawn) statt ihn zu verlängern; `test_picomatch_waiver_matches_the_reviewed_exception` mitlöschen. Für die Zukunft: ein Waiver auf eine *withdrawn* GHSA sollte vom Guard erkannt werden (Abgleich gegen den Audit-Report: Waiver, deren ID im Report nicht vorkommt, sind stale und dürfen nicht zum Blockieren führen — oder umgekehrt: sie werden gemeldet).
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-03 — `integrations/hermes-plugin` liegt außerhalb von Audit und Dependabot — 3 high Advisories ungesehen
- Severity: medium
- Confidence: high
- Area: `integrations/hermes-plugin/reqogniloom/package-lock.json`, `.github/workflows/dependency-audit-extended.yml`, `.github/dependabot.yml`
- Evidence: `npm audit --json --prefix integrations/hermes-plugin/reqogniloom` →
  ```
  undici          high     7.0.0 - 7.30.0   installiert 7.29.0   (18 GHSA-IDs, u. a. GHSA-w293-vg96-wgc3 TLS-Bypass, GHSA-2m5v-pch6-74hx TLS-Bypass, GHSA-4w7w-5xrc-9h26 Cache-Poisoning)
  vite            high     8.2.0 - 8.2.2    installiert 8.2.1    (GHSA-9jrq-w75r-8gcw Cross-Origin-Script-Execution, GHSA-rq7h-c2jc-7f22 fs.allow-Bypass)
  source-map-js   high     1.0.0 - 1.2.1    installiert 1.2.1    (GHSA-68fv-2mgg-jv7q Event-Loop-DoS)
  vitest/@vitest/mocker moderate 4.1.10
  ```
  Der Audit-Scope schließt den Tree **per Konstante** aus: `OUT_OF_SCOPE_LOCK_DIRS = {"integrations/hermes-plugin/reqogniloom"}` (`scripts/tests/test_dependency_audit_scope.py:40`, Begründung `:36-39` „externally-owned contract finding (CR-24 / DEP-003)"). Die Matrix in `dependency-audit-extended.yml:44-55` listet nur `e2e`, `.`, `promptfoo`. `dependabot.yml` hat npm-Einträge für `/frontend` (`:12`), `/e2e` (`:23`), `/` (`:31`), `/promptfoo` (`:39`) — **kein** Eintrag für `integrations/`. Der Tree ist damit auch nicht update-versorgt; `vite "8.2.0 - 8.2.2"` ist genau der Bereich, aus dem ein Refresh ihn befreien würde.
  Zusatz-Drift im selben Tree: React 18.3.1 + `peerDependencies.react ^18.0.0` vs. React 19.3.1 im Frontend; Vitest 4.1.10 vs. 5.1.2; `@testing-library/jest-dom ^7.0.1` vs. 8.0.0 im Frontend (`integrations/hermes-plugin/reqogniloom/package.json`).
- Impact: Der Tree ist laut `package.json` `"private": true` und die Advisories sitzen in Dev-Tooling (Vite/Vitest) — kein Produktionspfad, deshalb nicht high. Aber es ist der einzige committete Lockfile im Repo ohne Gate *und* ohne Update-Kanal: er verrottet per Konstruktion, und die dokumentierte Ausnahme wird nirgends gegen ihren eigenen Fortbestand geprüft.
- Recommendation: Entweder `integrations/` in Matrix + `dependabot.yml` aufnehmen (der Aufwand ist ein Eintrag), oder die Ausnahme mit einem Ablaufdatum/Issue versehen, damit sie nicht unbemerkt dauerhaft wird.
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-04 — `pip-audit` sieht den Torch-Closure des Produktionsimages nicht
- Severity: medium
- Confidence: high
- Area: `.github/workflows/ci.yml:923-946`, `backend/Dockerfile:38-41`, `backend/requirements-torch.txt`
- Evidence: CI auditiert ausschließlich `requirements.txt`: `(cd backend && "${venv}/bin/pip-audit" -r requirements.txt --strict …)` (`ci.yml:940-946`). Das Image installiert dagegen beide Dateien in **einem** Resolve-Pass: `RUN pip install … -r requirements.txt -r requirements-torch.txt` (`backend/Dockerfile:39-41`), wodurch `torch @ https://download.pytorch.org/whl/cpu/torch-2.15.0%2Bcpu-…whl#sha256=…` (`requirements-torch.txt:24`) in die Closure kommt — samt `transformers==5.23.0`, `pillow==13.0.0`, `grpcio==1.85.1` etc. (`requirements.lock:156,158,115,64`). Kein weiterer Scan greift: `grep -rn 'requirements-torch' .github/` → nur Kommentare, kein Audit-Aufruf.
- Impact: Genau die Pakete mit der historisch größten CVE-Dichte (torch/transformers) sind die einzigen, die das Gate nie ansieht. Der Grund für die Trennung (CI läuft 3.12, Wheel ist `cp315`) ist nachvollziehbar, macht die Lücke aber nicht kleiner — ein Advisory gegen `torch` würde still bleiben, bis jemand manuell den Lock liest (der laut DEPENDENCIES-01 selbst veraltet ist).
- Recommendation: Einen zweiten `pip-audit`-Lauf auf einer `cp315`-Basis (oder `pip-audit --path`/`--requirement` auf eine dedizierte `requirements-prod.txt`, die `-r requirements.txt` + `-r requirements-torch.txt` kombiniert) in den bestehenden `dependency-audit`-Job hängen; andernfalls die Lücke explizit als akzeptiertes Risiko im Workflow-Kopf dokumentieren.
- Effort: M
- Status: open

### AUD-2026-12-04-DEPENDENCIES-05 — 10 GitHub-Action-Referenzen mit flottierenden Major-Tags, während 77 SHA-gepinnt sind
- Severity: medium
- Confidence: high
- Area: `.github/workflows/android.yml`, `.github/workflows/android-release.yml`
- Evidence: Repo-Policy ist erkennbar SHA-Pinning (`actions/checkout@3d3c42e5…` 29×, `actions/setup-python@6d4fd22b…` 12×, …). Ausnahme sind alle Android-Workflows:
  ```
  android.yml:30        actions/checkout@v4
  android.yml:33        actions/setup-java@v4
  android.yml:64        gradle/actions/setup-gradle@v4
  android.yml:120,127   actions/upload-artifact@v4
  android-release.yml:49  actions/checkout@v4
  android-release.yml:52  actions/setup-java@v4
  android-release.yml:77  gradle/actions/setup-gradle@v4
  android-release.yml:156,163 actions/upload-artifact@v4
  ```
- Impact: Ein beweglicher Major-Tag kann ohne Commit im Repo auf einen anderen Code zeigen — bei `gradle/actions/setup-gradle` (Third-Party) und im **Release**-Workflow (`android-release.yml`, das APKs baut und publiziert) ist das die schwächste Stelle der sonst vorbildlichen Pin-Disziplin. Angreifbar nur bei Kompromittierung des Action-Repos/Tags — Vorbedingung, daher medium, nicht high.
- Recommendation: Die 10 Referenzen auf denselben SHA-Stand wie die übrigen Workflows pinnen (Kommentar `# v4` bleibt als Lesbarkeit), idealerweise via Dependabot-`github-actions`-Eintrag, der genau das automatisch tut.
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-06 — Zwei Node-Majors im selben Pipeline: Image baut auf 26, CI testet auf 22
- Severity: medium
- Confidence: high
- Area: `frontend/Dockerfile:4`, `.github/workflows/ci.yml`, `frontend/package.json`
- Evidence: `FROM node:26.13.1-slim@sha256:abe7e5a8…` (`frontend/Dockerfile:4`); CI nutzt durchgehend `node-version: '22'` (`ci.yml:47,540,584,678,1105`, ebenso `dependency-audit-extended.yml:57`, `playwright.yml:356`, `client-smoke.yml:145`); nur `publish-npm.yml:66` nutzt `22.14`. Die Typen sind gegen 26 geschnitten: `"@types/node": "^26.6.11"` (`frontend/package.json` devDependencies, Lock: `node_modules/@types/node 26.6.11`). Es gibt **kein** `engines`-Feld in `frontend/package.json` (Grep ohne Treffer) — das veröffentlichte Client-Paket hat eines (`dist/npm/reqogniloom-opencode/package.json`: `"node": ">=22.14"`).
- Impact: `tsc`/`vitest` in CI können APIs als vorhanden typisieren, die auf Node 22 zur Laufzeit fehlen (und umgekehrt verhält sich `npm ci` bei optionalen/nativen Paketen — `canvas`, `fsevents`, `esbuild` mit `hasInstallScript: true` — je Major anders). Der Produktions-Build ist damit nicht das, was CI geprüft hat; ein Node-Bump im Image kann grün durchlaufen.
- Recommendation: Eine Node-Version als Single Source (`.nvmrc` + `engines` in `frontend/package.json`, CI liest sie via `node-version-file`) und Image/CI darauf vereinheitlichen — 22 LTS als Runtime ist ausreichend, 26 im Image ist die Abweichung.
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-07 — Python-Runtime 3.15, CI 3.12, Lock auf 3.15 erzeugt — plus veraltete Kommentare
- Severity: low
- Confidence: high
- Area: `backend/Dockerfile`, `.github/workflows/ci.yml`, `backend/requirements.txt`
- Evidence: `backend/Dockerfile:8,53` → `python:3.15-slim`; alle 7 CI-Jobs → `python-version: '3.12'` (`ci.yml:163,301,419,532,683,1067`, `dependency-audit-extended.yml:62`). `requirements.lock:5` deklariert die Closure als „Platform: linux/amd64, CPython 3.15.2". `requirements.txt:20` behauptet weiterhin „Requires Python >=3.10 (backend/Dockerfile runs 3.12)" und `:24` „backend/Dockerfile runs python:3.12-slim" — beides falsch. `requirements-torch.txt:6-7` begründet die Trennung ebenfalls mit „CI installs that file with Python 3.12".
- Impact: Test-Closure ≠ Produktions-Closure (u. a. deshalb die Torch-Lücke in DEPENDENCIES-04), und die Manifest-Kommentare sind aktiv irreführend für jeden, der die Datei als Wahrheit liest. Kein Laufzeitfehler belegt.
- Recommendation: Kommentare auf 3.15 korrigieren; entscheiden, ob CI auf 3.15 wandert (dann kann `requirements-torch.txt` in die Hauptdatei und DEPENDENCIES-04 löst sich mit) oder ob 3.12 die Zielversion ist (dann Dockerfile anpassen).
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-08 — `redis:8-alpine` ist auf zwei verschiedene Digests gepinnt
- Severity: low
- Confidence: high
- Area: `deploy/`, `testing/`
- Evidence: `redis:8-alpine@sha256:5af80107c1ee…` in `deploy/docker-compose.yml:618,1319`, `deploy/docker-compose.minimal.yml:91`, `testing/docker-compose.test.yml:123` — aber `redis:8-alpine@sha256:7958cfbb9d15…` in `testing/docker-compose.e2e-seed.yml:95` und `testing/docker-compose.e2e-shard.yml:77`. `deploy/README.md:225` dokumentiert die `7958…`-Variante. `scripts/tests/test_deploy_image_pins.py` prüft nur das *Format* (`DIGEST_RE`, `:25-26`), nicht die Gleichheit gleicher Tags.
- Impact: Die E2E-Shards laufen gegen einen anderen Redis-Build als Test- und Produktionsstack — ein Redis-Verhaltensunterschied kann E2E grün und Produktion rot machen (oder umgekehrt). Kein CVE-Bezug nachgewiesen.
- Recommendation: Einen Digest als Wahrheit setzen (die vom Deploy-Stack), die drei abweichenden Stellen und `deploy/README.md` nachziehen und den Test um „gleicher Tag ⇒ gleicher Digest" erweitern.
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-09 — Test-Stack ruft `npm install` gegen den Host-Checkout auf
- Severity: low
- Confidence: medium
- Area: `testing/docker-compose.test.yml:250-270`
- Evidence: Service `frontend-test` bind-mountet `./frontend:/app` (mit anonymem `/app/node_modules`) und startet `command: ["sh", "-c", "npm install && npm test"]` (`:270`). Alle anderen npm-Pfade sind bewusst lockfile-exakt (`frontend/Dockerfile:13,27`, `ci.yml:53,590`, `playwright.yml:365`).
- Impact: `npm install` darf den Lockfile fortschreiben — auf einem Bind-Mount ist das der committete `frontend/package-lock.json` im Arbeitsbaum. Ein Testlauf kann so unbemerkt Dependency-Änderungen erzeugen (und die Auflösung ist nicht die geprüfte). Nicht verifiziert, ob npm in diesem Setup tatsächlich schreibt (`Confidence: medium`).
- Recommendation: `npm ci` verwenden (verlangt vorhandenen Lockfile, schreibt nie) oder `node_modules` in ein benanntes Volume legen und `--ignore-scripts` prüfen.
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-10 — Gradle-Wrapper ohne `distributionSha256Sum`
- Severity: low
- Confidence: high
- Area: `android/gradle/wrapper/gradle-wrapper.properties`
- Evidence: Die Datei enthält nur `distributionUrl=…gradle-8.11.1-bin.zip`, `networkTimeout`, `validateDistributionUrl=true` (`:1-6`) — **kein** `distributionSha256Sum`. `validateDistributionUrl` prüft nur das URL-Schema, nicht die Integrität des Downloads.
- Impact: Der Build-Tool-Binary wird bei jedem CI-Lauf (und lokal) über TLS geladen, aber nicht gegen einen im Repo gepinnten Hash verifiziert. Bei einem kompromittierten/gespiegelten Distribution-Endpunkt läuft fremder Code in der APK-Pipeline. Vorbedingung: Kontrolle über den Auslieferungspfad — daher low.
- Recommendation: `distributionSha256Sum` aus der offiziellen Gradle-Release-Checksumme eintragen (Gradle dokumentiert das für `--gradle-distribution-sha256-sum`).
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-11 — `@typescript-eslint`-Parser und -Plugin lösen auf zwei Versionen auf (50 Duplikate)
- Severity: low
- Confidence: high
- Area: `frontend/package.json`, `frontend/package-lock.json`
- Evidence: `@typescript-eslint/eslint-plugin ^8.67.0` → `8.72.2`, `@typescript-eslint/parser ^8.73.0` → `8.73.0`; die gemeinsam genutzten Pakete liegen deshalb doppelt im Lock (`@typescript-eslint/project-service`, `scope-manager`, `tsconfig-utils`, `types`, `typescript-estree`, `visitor-keys` je `8.72.2` **und** `8.73.0`). Insgesamt 50 Pakete mit mehr als einer Version im Frontend-Lock.
- Impact: Parser und Plugin sind das Paar, das zusammen Regeln auswertet; eine Versionsdifferenz ist ein bekannter Grund für „Rule not found"/Type-Inferenz-Fehlschläge, die nur bei bestimmten Regel-Sets auftreten. Kein Fehler beobachtet — reine Drift.
- Recommendation: Beide auf denselben `^`-Bereich heben (z. B. beide `^8.73.0`), damit npm eine Version hoistet.
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-12 — `gunicorn` ist die einzige Runtime-Dependency ohne Obergrenze
- Severity: low
- Confidence: high
- Area: `backend/requirements.txt:104`
- Evidence: `gunicorn>=27.0.1` — ohne `<N`. Alle anderen Runtime-Pins sind zweiseitig (`Django>=6.1.3,<6.2`, `celery>=5.7.0,<6.0`, `redis>=8.2.0,<9.0` …).
- Impact: Der nächste Major landet ungeprüft im Image, weil `pip install -r requirements.txt` ihn zieht; ein Major-Sprung im WSGI-/ASGI-Server ist genau die Sorte Änderung, die Health-Checks still bricht. Kein konkreter Fehler belegt.
- Recommendation: `gunicorn>=27.0.1,<28` (und beim nächsten bewussten Test öffnen).
- Effort: S
- Status: open

### AUD-2026-12-04-DEPENDENCIES-13 — 5 moderate npm-Advisories im Frontend bleiben ohne Waiver sichtbar (davon eines mit Fix)
- Severity: info
- Confidence: high
- Area: `frontend/package-lock.json`
- Evidence: `npm audit --json --prefix frontend` → `moderate: 5, high: 0, critical: 0`:
  `glob 11.1.0` (GHSA-3g3m-2fjr-6pw4 AbortSignal-Bypass), `minimatch 11.0.8` (GHSA-g3hv-75wg-m249, GHSA-c859-jr93-m5j4), `terser 5.51.2` (GHSA-6jpm-p5cq-9q44, **fixAvailable: true → 5.51.3**), `workbox-build 7.4.x` und `vite-plugin-pwa 2.x` (nur über `glob`/`workbox-build` verwundbar, Fix wäre ein Major-Downgrade). Das Gate blockiert nur high/critical (`ci.yml:604-613`) und listet moderate nur im Summary — korrekt so, kein Handlungsdruck.
- Impact: Keiner im Produktionspfad (Build-/Dev-Tooling). `terser` ist der einzige mit einem nicht-brechenden Fix.
- Recommendation: `terser` per `overrides` auf `^5.51.3` heben; die `workbox-build`-Kette bewusst offen lassen (Fix existiert nur als Major-Downgrade) und im Workflow-Kommentar als bekannt vermerken.
- Effort: S
- Status: open

## Cross-Domain

- **devops:** Ziel-/Digest-Konsistenz der Compose-Images (`DEPENDENCIES-08`) und die Action-Pin-Disziplin (`-05`) sind primär Pipeline-Themen; `test_deploy_image_pins.py` prüft Format, nicht Gleichheit.
- **security:** Die 3 high-Advisories im Integrations-Tree (`-03`) sind erst mit Vorbedingung (Dev-Tooling, kein Produktionspfad) ausnutzbar — Bewertung dort gegenprüfen, nicht doppelt zählen.
- **android:** Kein `distributionSha256Sum` (`-10`) betrifft die APK-/Release-Pipeline; Gradle/AGP/Kotlin-Stand (8.11.1 / 8.7.3 / 2.0.21) ist OSV-clean, aber 1–2 Generationen hinter 2026 — kein Finding wegen fehlender CVE-Evidenz.
- **backend:** Die falschen Python-Versionskommentare (`-07`) und der `requirements.lock`-Drift (`-01`) sind Manifest-Wahrheit, nicht Service-Logik.

## Coverage & Grenzen

**Geprüft:** alle 5 `package-lock.json` per `npm audit --json` (Registry erreichbar, 2026-12-04); alle 143 Python-Lock-Pins und 13 Android-Maven-Koordinaten per OSV-`querybatch`; vollständiger Soll/Ist-Vergleich `requirements.txt` ↔ `requirements.lock`; alle 15 Workflows auf `uses:`-Pins; alle Compose-/Dockerfile-Images auf Tag+Digest; Lockfile-Resolution-Origins (registry-only), `hasInstallScript`-Inventar (canvas, fsevents, esbuild — erwartbare Pakete), Duplikat-Versionen.

**Nicht geprüft / Grenzen:**
- `pip-audit` ist lokal nicht installiert; der OSV-Lauf ersetzt es **nicht** vollständig — OSV prüft die *im Lock dokumentierten* Versionen, pip-audit prüft die *aus `requirements.txt` aufgelöste* Closure. Wegen `DEPENDENCIES-01` sind das verschiedene Mengen (und die Torch-Closure fehlt in beiden, siehe `-04`).
- Die VCS-Dependency `django-celery-beat @ git+…@6767df6` (`requirements.txt:70`) ist in keinem Scanner enthalten; ob `pip-audit --strict` sie als „nicht auflösbar" abbricht, wurde nicht verifiziert (kein `pip-audit`).
- Image-Digests wurden **nicht** gegen GHCR/Docker Hub aufgelöst (`docker manifest inspect` erfordert Netz + teils Credentials) — geprüft wurde nur, dass ein 64-Hex-Digest vorhanden und der Tag plausibel ist.
- Android-Transitivgraph (AGP/Kotlin-Plugin-Abhängigkeiten) nicht aufgelöst: kein Gradle-Cache, kein Build (read-only). Nur die direkt gepinnten Koordinaten wurden gegen OSV gehalten.
- Python-Lizenzen nicht systematisch geprüft (kein `license`-Metadatenfeld in `pyproject.toml`); die npm-Seite hat einen funktionierenden MPL-Guard (`scripts/tests/test_license_notices.py`, `docs/legal/THIRD-PARTY-NOTICES.md`) — für die pip-Closure existiert kein Äquivalent (`psycopg2-binary` = LGPL-3.0-with-exceptions, `reportlab` = BSD, `reqif` = Apache-2.0 laut Kommentar `requirements.txt:134`; kein GPL/AGPL-Konflikt gefunden, aber auch nicht belegt).
- Keine Builds, keine `npm ci`-Läufe, keine Test-Suite — CI auf `main` war laut Auftrag grün; die Findings stammen aus statischer Analyse plus Read-only-Netzabfragen.
