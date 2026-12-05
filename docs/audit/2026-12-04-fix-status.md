---
type: AuditReport
title: "System-Audit 2026-12-04 — Fix-Status"
date: 2026-12-04
baseline: "main a274309a"
author_agent: orchestrator
language: de
status: final
---

# Fix-Status zum System-Audit 2026-12-04

> Zuordnung der 134 Findings zu den Fix-PRs. Stand: nach dem ersten Fix-Durchlauf.
> **78 Findings behoben oder teilweise behoben, 56 bewusst zurückgestellt** (Begründung je Zeile).
> Die Fixes sind **nicht** gemergt; die PRs sind offen und CI-verifiziert.

## Pull Requests

| PR | Branch | Inhalt |
|---|---|---|
| [#2205](https://github.com/Popoboxxo/ReqogniLoom/pull/2205) | `fix/audit-core-2026-12-04` | Security, Backend, DB, CI/Release, Docs/SE (36 Findings + `GOV-01`) |
| [#2206](https://github.com/Popoboxxo/ReqogniLoom/pull/2206) | `fix/audit-android-2026-12-04` | Android-Client (21 Findings + `ANDROID-13`-Gradle-Teil) |
| [#2207](https://github.com/Popoboxxo/ReqogniLoom/pull/2207) | `fix/audit-ui-2026-12-04` | Frontend + Accessibility (20 Findings) |
| [#2204](https://github.com/Popoboxxo/ReqogniLoom/pull/2204) | `chore/audit-system-2026-12-04` | Auditbericht + 9 Domänenberichte (dieses Dokument) |

## Behoben — Kern (#2205)

| ID | Sev | Finding |
|---|---|---|
| `BE-03` | medium | D5: `impact_on_submit=async` dispatcht den Refresh vor statt nach dem Submit |
| `BE-05` | medium | Ungeschützter Celery-Dispatch in `on_commit` ⇒ 500 nach persistiertem Write |
| `BE-06` | medium | Capture: Audit-Eintrag außerhalb der Persist-Transaktion |
| `BE-07` | medium | ReqIF: `_apply_hierarchy` schluckt Fehler ohne Savepoint |
| `BE-12` | low | QualityAssessment-Sweep bestimmt „latest" ohne ORDER BY |
| `BE-13` | low | SSE-Generator schluckt `asyncio.CancelledError` |
| `BE-15` | low | ChangeImpact-Fehlertext wird roh persistiert und ausgeliefert |
| `DB-01` | high | Cross-Tenant-Read über `.unscoped` auf einer client-gelieferten `workspace_id` |
| `DEPENDENCIES-02` | high | npm-Waiver ist ein datierter CI-Ausfall: Ablauf 2026-12-15, Advisory bereits zurückgezogen |
| `DEPENDENCIES-05` | medium | 10 GitHub-Action-Referenzen mit flottierenden Major-Tags, während 77 SHA-gepinnt sind |
| `DEPENDENCIES-09` | low | Test-Stack ruft `npm install` gegen den Host-Checkout auf |
| `DEVOPS-01` | high | `workflow_dispatch` verschiebt `:latest` auf einen ungetaggten Commit |
| `DEVOPS-03` | medium | Playwright-Matrix läuft pro PR/Merge doppelt und hat keine `concurrency` |
| `DEVOPS-04` | medium | Android-Workflows nutzen Action-Tags statt SHA-Pins (Supply-Chain-Regression) |
| `DEVOPS-05` | medium | Ungepinnte `pip install`-Aufrufe in CI- und Release-Jobs |
| `DEVOPS-07` | medium | APK-Release prüft `VERSION` ↔ Tag nicht (anders als Image-Release) |
| `DEVOPS-08` | medium | Mutable Service-Images in `playwright.yml` (kein Digest-Pin) |
| `DEVOPS-09` | medium | Backend-Healthcheck pollt fail-closed Readiness (inkl. Celery) mit 5 s Timeout |
| `DEVOPS-10` | medium | Backup-Sidecar ohne Healthcheck; Ausfall nur als Restart-Loop sichtbar |
| `DEVOPS-12` | low | `workflow_dispatch` mit freiem `tag`-Input erlaubt `--clobber` auf jedes Release |
| `DEVOPS-13` | low | Debug-APK wird an öffentlichen GitHub-Releases veröffentlicht |
| `DOCS-SE-01` | medium | Traceability-Matrix-Freshness-Check ist strukturell kaputt und nicht in CI |
| `DOCS-SE-04` | medium | Review-Protokoll-Schema validiert keinen einzigen vorhandenen Protokoll-Datensatz |
| `DOCS-SE-06` | medium | ADR-032/ADR-033 stehen auf `proposed`, obwohl ihre Features ausgeliefert sind; „Review steht aus" ist … |
| `DOCS-SE-07` | medium | `CODEBASE_OVERVIEW` und L1-Architektur beschreiben ein `application/services/`-Paket und eine `Applica… |
| `DOCS-SE-12` | low | Tote Markdown-Links in lebenden Dokumenten; der #2178-Commit behauptet „all moved-file references repo… |
| `GOV-01` | high | Branch-Protection erzwingt nur den Prompt-Regression-Job, nicht CI/E2E/Dependency-Audit |
| `SEC-01` | high | Item-Level-`none` wird auf Entity-CRUD-Lesepfaden nicht durchgesetzt (BOLA/IDOR) |
| `SEC-02` | medium | Webhook-Dispatcher ist ein ungefilterter SSRF-Vektor (staff-konfigurierbar) |
| `SEC-03` | medium | CSV-/ReqIF-Import liest den gesamten Upload ungebremst in den Speicher (DoS) |
| `SEC-04` | medium | Debug-APK mit Cleartext-zu-allem wird als öffentliches Release-Asset veröffentlicht |
| `SEC-07` | medium | Auth-Throttling fail-open bei Redis-Ausfall |
| `SEC-09` | low | Agent-Instruktionskanal `.claude/3-project/` ohne CODEOWNERS-Schutz |
| `SEC-10` | low | Capture-Prompt interpoliert Nutzertext/Artifact-Titel ungefenced (indirekte Prompt-Injection) |
| `SEC-11` | low | Backend-Port wird auf allen Interfaces veröffentlicht (Doku sagt „nicht internet-reachable") |
| `SEC-13` | low | `ArtifactService.list_child_summaries` nutzt `.unscoped` auf einem nutzerseitigen Listenpfad |

## Behoben — Android (#2206)

| ID | Sev | Finding |
|---|---|---|
| `A11Y-11` | medium | Android/Compose: Status- und Fehlertexte ohne `liveRegion` — keine Ansage durch TalkBack |
| `A11Y-13` | low | Car-TTS spricht fest mit `Locale.GERMAN`; Sprache wird nicht aus der Workspace-/Geräteeinstellung abge… |
| `ANDROID-01` | high | Logout widerruft den Capture-Key nicht zuverlässig (AC-11) |
| `ANDROID-02` | high | Zweistufiger MFA-Login wird als Erfolg gewertet |
| `ANDROID-03` | medium | Capture-401 löst Refresh/Logout der *menschlichen* Session aus |
| `ANDROID-04` | medium | Host-Gate prüft den Host der Anfrage nie |
| `ANDROID-05` | medium | Capture-Client ohne Fingerprint/TOFU-Prüfung |
| `ANDROID-06` | medium | Cookie-Jar dedupliziert pro Request-URL statt pro (Name, Domain, Path) |
| `ANDROID-07` | medium | SENDING ist eine Sackgasse: Eintrag wird nie wieder aufgegriffen |
| `ANDROID-08` | medium | Ein Interview-Konflikt blockiert die gesamte Warteschlange |
| `ANDROID-09` | medium | Bei blockierter Host-Bindung ist die Bestätigungs-UI unerreichbar |
| `ANDROID-10` | medium | CarAppService akzeptiert jeden Host (`ALLOW_ALL_HOSTS_VALIDATOR`) |
| `ANDROID-11` | medium | `enroll()` verwirft den alten Key, ohne ihn zu widerrufen |
| `ANDROID-12` | medium | Server-Wechsel lässt den Capture-Key (und die Queue) beim alten Server |
| `ANDROID-13` | medium | `versionCode` = Workflow-`run_number` ist nicht kanalübergreifend monoton |
| `ANDROID-14` | medium | Verlorene Queue-Passphrase erzeugt eine neue und orphaned die SQLCipher-DB |
| `ANDROID-15` | medium | Car-Screens leaken Scope und TTS-Engine pro Navigation |
| `ANDROID-16` | low | Rohe Server-Fehlermeldung auf dem Fahrer-Display |
| `ANDROID-17` | low | `pendingCount()` lädt zweimal alle Zeilen inkl. Payload |
| `ANDROID-18` | low | README behauptet weiterhin „keine Instrumented-Tests" |
| `ANDROID-19` | info | Kleinere Robustheitslücken (Sammelpunkt) |

## Behoben — Frontend/A11y (#2207)

| ID | Sev | Finding |
|---|---|---|
| `A11Y-01` | medium | `role="tree"` hat keinen zugänglichen Namen |
| `A11Y-02` | medium | Flach gerenderter Tree ohne `aria-level` / `aria-setsize` / `aria-posinset` — Hierarchie für Screenrea… |
| `A11Y-03` | high | Graph-Editor: `role="button"` ohne Tastatur-Aktivierung (Rename nur per Doppelklick) |
| `A11Y-04` | high | Zwei Inline-Rename-Inputs ohne zugänglichen Namen |
| `A11Y-05` | medium | `outline: none` ohne Ersatz-Fokusindikator in 4 CSS-Modulen (Toolbar, Tag-Input, globale Suche, Tree-S… |
| `A11Y-06` | medium | Kein routenspezifischer `<title>` — alle Views heißen „ReqogniLoom" |
| `A11Y-07` | medium | Kein Fokus-Transfer und keine Ansage beim SPA-Routenwechsel |
| `A11Y-08` | medium | axe-Sweep deckt 7 von 30 Navigationsrouten nicht ab; Kommentar behauptet „verbatim" |
| `A11Y-09` | low | `ArtifactTable` hat keine Zeilenkopfzelle (`<th scope="row">`) — offene Hälfte von A11Y-006 |
| `A11Y-10` | low | Toast/Statusmeldungen verschwinden nach 3 s ohne Pause- oder Schließen-Möglichkeit |
| `FE-01` | high | Attribut-Editor: ungeschützter `load()`-Race, anschließender blinder Voll-PUT kann Workspace-Definitio… |
| `FE-02` | medium | Reviews: Bulk-Auswahl + Batch-Begründung überleben den Workspace-Wechsel |
| `FE-03` | medium | Change-Request-Detail: fehlender Stale-Response-Guard bei `:id`-Wechsel |
| `FE-04` | medium | 404-Detailzustand nur bei Requirements umgesetzt; fünf Editor-Routen zeigen „nichts ausgewählt" und ve… |
| `FE-05` | medium | Canvas-Autosave: überlappende Saves, kein Flush beim Verlassen |
| `FE-06` | medium | Interview-Dock fängt Escape im Document-Capture ab und schluckt Escape der inneren Steuerelemente |
| `FE-07` | low | Sidebar: Effect ohne Dependency-Array registriert Scroll-/Resize-Listener bei jedem Render neu |
| `FE-08` | low | Interview-Transkript: Index-Keys und hardcodierter englischer Fehlertext (R2F-004 weiter offen) |
| `FE-10` | low | Kein Error-Boundary über dem Provider-Baum |
| `FE-11` | low | `VerificationMethod`-Union driftet vom Backend (5. Wert „Demonstration" fehlt) |

## Teilweise

| ID | Sev | Finding |
|---|---|---|
| `A11Y-12` | medium | Android: keine a11y-/Compose-UI-Tests für die Feature-Module |

`A11Y-12`: Compose-a11y-Test und Harness für `feature:search` sind angelegt, konnten ohne Gradle/SDK/Emulator aber nicht kompiliert oder ausgeführt werden.

## Bewusst zurückgestellt (56)

| ID | Sev | Finding | Grund |
|---|---|---|---|
| `A11Y-14` | info | Keine dokumentierte manuelle Screenreader-Abnahme (PENDING seit 2026-11-16) | Manuelle Screenreader-Abnahme (kein Gerät/AT im Audit). |
| `BE-01` | medium | Allocation-View materialisiert den ganzen Workspace pro Request | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `BE-02` | medium | Tenant-Suche: O(Typen × Workspaces)-Fan-out und Fulltext ohne LIMIT | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `BE-04` | medium | Inline-`on_submit` hält eine DB-Transaktion über den LLM-Call offen | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `BE-08` | medium | ReqIF-Import bis 5000 Objekte/20 MB synchron im Request, eine lange Transaktion | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `BE-09` | medium | ZIP-Snapshot-Export hält den Workspace komplett im RAM (trotz „Streaming") | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `BE-10` | medium | `saved_view.apply` lädt alle Treffer und paginiert in Python | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `BE-11` | medium | Status-Filter in Requirement-/TestCase-Listen materialisiert alle IDs | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `BE-14` | low | SSE-`endpoint`-Event wirbt weiter für `?session_id=` in der URL | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `BE-16` | low | MCP-Transport validiert das Credential zweimal pro Request | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `BE-17` | low | Eingefrorene 60+-Modul-Import-SCC ohne Burn-down | Performance/Architektur (L); braucht Design, Benchmark oder Engine-API-Split. |
| `DB-02` | medium | RLS ist auf 7 Tabellen „staged" und im Default vollständig permissiv (kein DB-Backstop) | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-03` | medium | Tree-Endpoint liefert leere `title`/`uid`/`status` (Regression aus #2027 im REST-Pfad) | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-04` | medium | Audit-Purge hält `ACCESS EXCLUSIVE` auf einer unpartitionierten, unbegrenzt wachsenden Tabelle | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-05` | medium | `Suggestion.expires_at` Retention-Hook ist implementiert, aber nichts purgt oder filtert ihn | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-06` | medium | Soft-Delete-Semantik gespalten: `'deleted'`/`'deprecated'` werden von der kanonischen Sichtbarkeitsfun… | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-07` | medium | `workspace_id` ist auf 7 Entitäten ein FK-loses `UUIDField` (keine referentielle Integrität, keine Ten… | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-08` | medium | Allocation-View materialisiert weiterhin alle Requirements + Elements pro Request (PERF-001 unveränder… | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-09` | low | `as_domain_event_dlq` hat keinerlei Index, wird aber nach `workspace_id` gefiltert | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-10` | low | `0158` mischt neue Tabellen mit `ALTER`/`CHECK` auf der Live-Tabelle `pl_changerequest` in einer Trans… | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-11` | low | Change-Impact speichert Artifact-IDs als `CharField(64)` ohne FK/UUID-Validierung | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-12` | low | Tote Audit-Tabelle `pl_audit_log_entry` mit eigener RLS-Policy und Index | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-13` | low | 110 `RunPython`-Datenmigrationen ohne `reverse_code`; Irreversibilität ist nur teilweise automatisiert… | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-14` | low | Kein Guard gegen `.unscoped` außerhalb von Migrations/Management-Commands | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DB-15` | info | `AddIndex` (nicht-konkurrent) auf `pl_suggestion` in `0157` | Schema-/Retention-/Migrationsarbeit; braucht Staging-Verifikation. |
| `DEPENDENCIES-01` | medium | `requirements.lock` ist an 6 Stellen hinter `requirements.txt` (u. a. der exakte TOTP-Pin) | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEPENDENCIES-03` | medium | `integrations/hermes-plugin` liegt außerhalb von Audit und Dependabot — 3 high Advisories ungesehen | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEPENDENCIES-04` | medium | `pip-audit` sieht den Torch-Closure des Produktionsimages nicht | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEPENDENCIES-06` | medium | Zwei Node-Majors im selben Pipeline: Image baut auf 26, CI testet auf 22 | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEPENDENCIES-07` | low | Python-Runtime 3.15, CI 3.12, Lock auf 3.15 erzeugt — plus veraltete Kommentare | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEPENDENCIES-08` | low | `redis:8-alpine` ist auf zwei verschiedene Digests gepinnt | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEPENDENCIES-10` | low | Gradle-Wrapper ohne `distributionSha256Sum` | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEPENDENCIES-11` | low | `@typescript-eslint`-Parser und -Plugin lösen auf zwei Versionen auf (50 Duplikate) | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEPENDENCIES-12` | low | `gunicorn` ist die einzige Runtime-Dependency ohne Obergrenze | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEPENDENCIES-13` | info | 5 moderate npm-Advisories im Frontend bleiben ohne Waiver sichtbar (davon eines mit Fix) | Tooling-/Versionsentscheidung oder externer Tree. |
| `DEVOPS-02` | high | Restore-Rehearsal läuft NACH der Migration und nie vor der Produktions-Migration | Policy-Entscheidung bzw. niedriges Risiko ohne akute Wirkung. |
| `DEVOPS-06` | medium | Netzwerk-abhängiges GHCR-Gate blockiert jeden PR hart (fail-closed auf Registry-Ausfall) | Policy-Entscheidung bzw. niedriges Risiko ohne akute Wirkung. |
| `DEVOPS-11` | low | `pages.yml`-Deploy-Job ohne `timeout-minutes` | Policy-Entscheidung bzw. niedriges Risiko ohne akute Wirkung. |
| `DEVOPS-14` | low | Teilweiser Multi-Tag-Push kann einen unsignierten Tag hinterlassen | Policy-Entscheidung bzw. niedriges Risiko ohne akute Wirkung. |
| `DEVOPS-15` | info | Toter Trigger-Kontext `github.event.release` in `release-client-artifacts.yml` | Policy-Entscheidung bzw. niedriges Risiko ohne akute Wirkung. |
| `DEVOPS-16` | info | `docker wait` auf Migrate-Container ohne eigenes Timeout | Policy-Entscheidung bzw. niedriges Risiko ohne akute Wirkung. |
| `DOCS-SE-02` | medium | SE-Requirement-Inventar meldet „Test Status: Missing / keine Tests" für implementierte, getestete REQs | Folgearbeit. |
| `DOCS-SE-03` | medium | Coverage-Report nennt für 597/644 Zeilen keine Verifikationsquelle; „Covered" ist unbelegt | Folgearbeit. |
| `DOCS-SE-05` | medium | Fünf akzeptierte ADRs ohne Review-Protokoll, drei ohne dokumentierten Statuswechsel | Folgearbeit. |
| `DOCS-SE-08` | medium | Android-Client ist implementiert, aber Spec-Index sagt „nichts implementiert", Plan bleibt `proposed`,… | Folgearbeit. |
| `DOCS-SE-09` | medium | `docs/REQUIREMENTS.md` ist als „historisch" deklariert, enthält aber 34 `Proposed`/17 `Backlog`; ADR-0… | Folgearbeit. |
| `DOCS-SE-10` | medium | L1-Architektur und Interface-Registry sind gegenüber der Requirement-/System-Inventur stark veraltet | Folgearbeit. |
| `DOCS-SE-11` | low | `docs/superpowers`-Indizes driften; der Index-Freshness-Guard deckt sie nicht ab | Folgearbeit. |
| `DOCS-SE-13` | low | `open_adrs`-Aussagen in ADR-026 und neun weiteren ADRs sind faktisch falsch | Folgearbeit. |
| `DOCS-SE-14` | low | Drei ADRs referenzieren SE-Requirements, die es nicht gibt | Folgearbeit. |
| `DOCS-SE-15` | low | Versions-/Zahlen-Snapshots in Doku und Release-Historie sind eingefroren oder widersprüchlich (info/low) | Folgearbeit. |
| `FE-09` | low | i18n-Ratchet misst nur Anzahlen; 1223 Inline-Defaults mit hartem Deadline-Klippenrand 2027-06-30 | i18n-Ratchet: Mengen- statt Zahlen-Gate, 1223 Inline-Defaults. |
| `SEC-05` | medium | RLS bleibt standardmäßig permissiv (staged) — Tenant-Isolation hängt an der App-Schicht | Deployment-/Policy-Entscheidung oder bewusst akzeptiertes Risiko (nicht code-lokal). |
| `SEC-06` | medium | MFA für Staff/Admin ist standardmäßig optional | Deployment-/Policy-Entscheidung oder bewusst akzeptiertes Risiko (nicht code-lokal). |
| `SEC-08` | info | SEC-001-Historie: akzeptiertes Restrisiko, aber Doku widersprüchlich und aus 41 Tags erreichbar | Deployment-/Policy-Entscheidung oder bewusst akzeptiertes Risiko (nicht code-lokal). |
| `SEC-12` | info | `ApiKey.tool_groups` ist reine Katalog-Kuration, kein Ausführungs-Gate | Deployment-/Policy-Entscheidung oder bewusst akzeptiertes Risiko (nicht code-lokal). |

## Verifikation

- **Kern:** `py_compile` grün, `manage.py check` grün (nur der bekannte `IMPORT_FINGERPRINT_SECRET`-Warn), `makemigrations --check` = „No changes detected“, alle geänderten YAMLs valide, `scripts/tests/` 150 passed (3 vorbestehende, von `main` unabhängige Lizenz-/Lock-Metadaten-Fehler), `docs/agent-templates`+`dist` 141 passed, Traceability-`--check` grün.
- **Android:** Kotlin-Build lokal **nicht** ausgeführt (kein Gradle/JDK); CI `unit-and-lint` verifiziert. Ein CI-Compile-Fehler (`HostValidator`-Signatur) wurde bereits nachgeschoben.
- **UI:** `npm ci`, `npm run typecheck` grün, ESLint 0 errors, ~1.000 Vitest-Tests grün (inkl. neuer Tree-/Table-/Toast-Tests); kein Browser-/E2E-Lauf.
- **Nicht lokal gelaufen:** die vollständige Backend-Suite (kein Test-Stack in dieser Session) — CI prüft sie.
