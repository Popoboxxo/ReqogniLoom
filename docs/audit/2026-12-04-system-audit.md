---
type: AuditReport
title: "System-Audit 2026-12-04"
date: 2026-12-04
baseline: "main a274309a"
author_agent: orchestrator
language: de
status: final
---

# System-Audit 2026-12-04

> **Baseline:** `main` = `a274309a` (VERSION `1.9.0-beta.10`, nach Merge #2203).
> **Art:** unabhängiges, evidenzbasiertes Read-only-Audit des Gesamtsystems.
> **Keine Fixes in diesem Lauf** — jede Empfehlung ist ein Vorschlag, keine Änderung.
> **Anhänge:** die vollständigen Domänenberichte mit allen `datei:zeile`-Belegen liegen unter
> `docs/audit/2026-12-04/` (`security.md`, `backend.md`, `frontend.md`, `a11y.md`, `database.md`,
> `devops.md`, `dependencies.md`, `android.md`, `docs-se.md`). Dieser Bericht ist die Synthese;
> die Anhänge sind die Evidenz.

## 1. Executive Summary

**Ergebnis:** 134 Findings aus neun Domänen plus einem domänenübergreifenden Governance-Befund:
**0 critical, 11 high, 73 medium, 42 low, 8 info.** Kein einzelner, sofort ausnutzbarer
Totalausfall — aber **fünf Themen, die einen Produktions-Cutover blockieren** und zwei, die den
nächsten Release-Termin gefährden.

**Die fünf Blocker:**

1. **Leserechte sind die schwache Zwillingshälfte der Schreibrechte.** Ein explizit auf `none`
   gesetztes Item-Permission wird auf den Lese-Pfaden von Requirement/ADR/Architecture/Issue/Risk/
   TestCase/Glossary **ignoriert** (`SEC-01`) — Schreibpfade prüfen es, Lesepfade nicht. Parallel
   lesen zwei Endpunkte über den `.unscoped`-Manager eine **client-gelieferte** `workspace_id` ohne
   Tenant-Prädikat (`DB-01`). RLS ist im Default-Deployment aus (`DB-02`/`SEC-05`), es gibt also
   keinen DB-Backstop. Das ist ein Cross-Tenant-/Confidentiality-Leck, kein Komfortfehler.
2. **Die Release-Gates sind schwächer, als die grünen Häkchen suggerieren.** Branch-Protection
   erzwingt genau **einen** Check (`Prompt Regression`), nicht CI/E2E/Dependency-Audit (`GOV-01`);
   ein `workflow_dispatch` schiebt `:latest` auf einen ungetaggten Commit (`DEV-01`); das
   Restore-Rehearsal läuft nach der Migration und gegen eine synthetische DB (`DEV-02`); der
   Android-Release-Pfad nutzt bewegliche Action-Tags (`DEV-04`) und prüft `VERSION` ↔ Tag nicht
   (`DEV-07`).
3. **Der Android-Client ist für MFA-Konten unbenutzbar und verliert Capture-Credentials.**
   Ein MFA-Login (HTTP 200 + `mfa_required`, kein Cookie) wird als „eingeloggt" gewertet
   (`ANDROID-02`); `logout()` widerruft den 90-Tage-Agent-Key nach Ablauf des Access-Tokens nicht
   mehr, löscht ihn aber lokal (`ANDROID-01`); der Capture-Client hat **keinen** TOFU-Fingerprint-
   Check (`ANDROID-05`) und ein Server-Wechsel nimmt den Key mit (`ANDROID-12`).
4. **Die neuesten Backend-Pfade tragen die Transaktionsfehler.** D5-`async` feuert den Refresh
   **vor** dem Submit (`BE-03`); Inline-Analyse hält eine DB-Transaktion über einen LLM-Call offen
   (`BE-04`); ein Celery-Dispatch-Fehler erzeugt 500 nach persistiertem Write (`BE-05`); Capture
   schreibt den Audit-Eintrag außerhalb der Persist-Transaktion (`BE-06`); ReqIF schluckt
   Hierarchiefehler ohne Savepoint (`BE-07`).
5. **Ein datierter CI-Ausfall in 11 Tagen.** Der npm-Waiver `GHSA-fc5q-39xc-vjpf` läuft am
   **2026-12-15** ab, die Advisory ist seit 2026-11-18 **zurückgezogen**, und der Guard nagelt das
   Datum hart fest (`DEPENDENCIES-02`). Ab 16.12. blockiert `test_no_waiver_is_expired` jeden PR
   und jeden Release-Cut — ohne echte Vulnerability.

**Was belegbar gesund ist:** Die im Vor-Audit als high geführten Integritätsfunde sind weitgehend
behoben (APP-001/002/003, API-001…008, L1-002, L2-020, mehrere FE-/A11Y-Findings — siehe §7).
`makemigrations --check` ist sauber, die RLS-Coverage hat **0 undokumentierte Lücken**, die letzten
Migrationen sind additiv, große Indizes laufen `CONCURRENTLY`. Es gibt **kein** `shell=True`,
`eval(` oder `exec(` in Produktionscode, keine Secrets im Repo, eine saubere Cleartext-Trennung
Android (debug/release), SHA-gepinnte Actions in allen Kern-Workflows und einen funktionierenden
Secret-Scan mit Canary. Die Testbasis ist breit (1.201 Python-, 467 Frontend-Testdateien, 99
E2E-Specs); die Lücken liegen nicht in der Menge, sondern an ganz bestimmten Stellen (§6.6).

**Empfehlung:** **Kein Go für einen Produktions-/GA-Cutover**, bis P0 (§8) geschlossen ist. Der
Beta-Betrieb kann weiterlaufen; `1.9.0` sollte erst nach P0 + P1 geschnitten werden.

## 2. Scope & Methode

| Bereich | Umfang |
|---|---|
| Backend | `backend/` — Django/DRF, 20 Apps, Layer 0–3, 318 MCP-Tools, 387 Migrationen |
| Frontend | `frontend/src/` — React 19/TS, 46 Component-Bereiche |
| Android | `android/` — Kotlin/Compose, 78 Dateien, Car-App-Library, Offline-Queue |
| E2E/Tests | `e2e/` — 99 Specs, axe-Sweeps, Target-Size, Sharding |
| Infra/Release | `.github/workflows/` (15), `deploy/`, `testing/`, `scripts/` |
| SE/Doku | `docs/REQUIREMENTS.md`, `docs/se/`, ADRs, Pläne, Indizes |

**Methode:** neun unabhängige Domänen-Reviews parallel, jede mit derselben Evidenzpflicht
(`datei:zeile` oder reproduzierbarer Befehl), Severity-Rubrik und Cross-Check gegen das
Deep-Dive-Audit vom 2026-11-16. Dazu eine Orchestrator-Ebene für domänenübergreifende Fakten, die
kein Einzelreview sieht (GitHub-Settings, Release-/Tag-Zustand, Stichproben-Verifikation der
High-Findings). Automatische Metriken von `repowise` (Index `0ddef6e7`, 3 Tage alt) dienten nur der
Priorisierung.

**Grenzen:** statische Analyse; **keine** Penetrationstests, kein Lasttest, kein laufender
Produktions-Stack, keine manuellen Geräte-/Screenreader-Tests. Keine vollständigen Test-Suiten
(CI auf `main` war grün). Die Live-Instanz war als Audit-Ziel unbrauchbar (der einzige erreichbare
Workspace war ein leerer `e2e-isolated`-Rest: 0 Requirements, 0 Findings). Der repowise-Index ist
drei Tage älter als die Baseline. Wo eine Aussage nicht belegbar war, steht `UNVERIFIED` bzw.
`Confidence: medium/low` im Anhang.

**Stichproben-Verifikation:** Die Orchestrator-Ebene hat die folgenreichsten High-Findings
selbst am Code nachgeprüft — `SEC-01`, `DB-01`, `ANDROID-01`, `ANDROID-02`, `DEV-01`, `DEV-03`,
`DEPENDENCIES-02` und `GOV-01` sind bestätigt (Belege in §5.2 und im Anhang `_orchestrator-notes`).

## 3. Systemkennzahlen

| Metrik | Wert |
|---|---|
| Dateien / Zeilen (repowise) | 4.855 / ~1,65 Mio. |
| Python Produktion (ohne Tests/Migrationen) | ~315.000 Zeilen |
| TypeScript/TSX (`frontend/src`) | ~256.000 Zeilen |
| Kotlin (`android/`) | ~7.300 Zeilen / 78 Dateien |
| Django-Apps / `*_service.py` / Migrationen | 20 / 103 (159 inkl. Helper) / 387 |
| MCP | 318 Tools in 50 Gruppen-Präfixen |
| Tests | 1.201 Python-Testdateien, 467 Frontend-Testdateien, 99 E2E-Specs |
| Workflows | 15 |
| Health (repowise) | Ø 8,31 / Hotspot 6,9; 2.097 Top-Findings; 109 Dead-Code-Findings |
| Commits (30 T) / Merges (14 T) | 1.095 / 129 |
| Offene PRs / Issues | 0 / 1 |

Größte Komplexitäts-Hotspots: `import_service.py` (1.824 nloc, CCN 40),
`reqif_import_service.py` (1.990 nloc, CCN 43), `workspace-tree.tsx` (CCN 99),
`ChangeRequestDetailView.tsx` (CCN 96), `useArtifactFormState.ts` (CCN 87),
`AttributeEditorPage.tsx` (CCN 82) — die letzten vier sind genau die Dateien, in denen die
Frontend-Races sitzen (§5).

## 4. Bewertung nach Domäne

**Security (13):** saubere Auth-Kette (httpOnly-Cookie, CSRF nur Cookie-Pfad, Refresh-Rotation mit
Reuse-Detection, MFA-TOTP mit Replay-Schutz). Die Probleme liegen in der *Durchsetzung*: Item-`none`
wird lesend ignoriert (`SEC-01`), der Webhook-Dispatcher ist ein staff-konfigurierbarer
Blind-SSRF ohne `validate_outbound_url` (`SEC-02`), Uploads werden unbegrenzt in den Speicher
gelesen (`SEC-03`), und ein Debug-APK mit Cleartext-zu-allem wird öffentlich ausgeliefert
(`SEC-04`). RLS, MFA-Zwang und Auth-Throttling sind bekannt-offen (SEC-005/006/007 des Vor-Audits).

**Backend (17):** Die Vor-Audit-Integritätsfunde sind behoben; die verbleibenden Highs sind
Skalierungsschulden (Allocation-View, Tenant-Suche — bewusst zurückgestellt als PERF-001/003/005,
in dieser Synthese auf **medium** herabgestuft, weil es Performance- und kein Korrektheitsrisiko
ist). Neu und relevant sind die Transaktions-/Idempotenzfehler in D5, Capture, ReqIF und beim
Celery-Dispatch (`BE-03`…`BE-07`) sowie ungebremste Querysets in `saved_view.apply` und den
Status-Filtern (`BE-10`/`BE-11`).

**Frontend (11):** Zwei echte State-Races mit Datenverlustpotenzial (`FE-01` Attribut-Editor
überschreibt die Workspace-Definition, `FE-03` Change-Request-Detail zeigt A-Daten unter B-URL),
Workspace-übergreifende Bulk-Auswahl (`FE-02`) und ein Keyboard-Interop-Defekt im Interview-Dock
(`FE-06`). Der G5.2-404-Zustand ist nur für Requirements ausgerollt (`FE-04`, Regression). Die
Query-/Context-Schicht ist ansonsten solide; viele Vor-Audit-Findings sind am Code bestätigt
behoben.

**Accessibility (14):**überdurchschnittlich abgesichert (Kontrast je Theme nachgerechnet,
24×5-axe-Sweep, Target-Size, Fokus-Trap mit Escape, APG-Muster). Aber zwei **A**-Verstöße im
Graph-Editor (Knoten nur per Doppelklick, zwei unbenannte Inputs), fehlende Tree-ARIA
(`aria-level`/`setsize`/`posinset` nirgends im Repo), vier `outline: none` ohne Ersatz und ein
axe-Sweep, der 7 Navigationsrouten **nie** scannt — deshalb überlebten die A-Verstöße. „WCAG 2.2 AA
konform" ist nicht belegbar (2.5.7 partial, manuelle SR-Abnahme offen).

**Database (15):** Migrationsdisziplin ist gut (additiv, `CONCURRENTLY`, Up/Down-Test, kein Drift).
Problematisch: der `.unscoped`-Cross-Tenant-Pfad (`DB-01`), die gestagete RLS (`DB-02`), ein
Tree-Endpoint, der seit #2027 leere `title`/`uid`/`status` liefert (`DB-03`, Regression), ein
unpartitioniertes `audit_entry` mit `ACCESS EXCLUSIVE`-Purge (`DB-04`), ein Retention-Hook ohne
Purge (`DB-05`), gespaltene Soft-Delete-Semantik (`DB-06`) und sieben FK-lose `workspace_id`-Felder
(`DB-07`).

**DevOps/Release (16):** Fork-Safety sauber, kein `pull_request_target`, Secret-Scan mit Canary,
Keystore wird nie geloggt, Images laufen `USER app`. Dagegen: `:latest` auf Dispatch (`DEV-01`),
Restore-Rehearsal nach der Migration (`DEV-02`), doppelte Playwright-Matrix ohne `concurrency`
(`DEV-03`), ungepinnte Android-Actions (`DEV-04`) und `pip install` in Release-Jobs (`DEV-05`), ein
netzwerkabhängiges GHCR-Gate, das jeden PR bei Registry-Ausfall blockiert (`DEV-06`), fehlender
`VERSION`↔Tag-Check im APK-Release (`DEV-07`) und ein Readiness-Healthcheck mit Celery-Roundtrip
und 5-s-Timeout (`DEV-09`).

**Dependencies (13):** Keine akut ausnutzbare CVE im Produktionspfad (OSV: 0 über 143 Python-Pins
und 13 Android-Koordinaten; npm: 0 high/critical im Frontend). Aber: `requirements.lock` ist an 6
Stellen hinter `requirements.txt` (`DEP-01`), der Ablauf-Waiver (`DEP-02`, high), der Integrations-
Tree ist aus Audit **und** Dependabot ausgeschlossen und hat 3 high-Advisories (`DEP-03`), der
Torch-Closure wird nie auditiert (`DEP-04`), 10 bewegliche Action-Tags (`DEP-05`) und zwei
Node-Majors in derselben Pipeline (`DEP-06`).

**Android (19):** Cleartext-Trennung, `ServerUrl`-Regeln, Signing aus Env, Cookie-JWT/CSRF und die
Interview-Contracts sind sauber. Die zwei Highs (MFA, Logout-Revoke) sind funktionale Brüche; dazu
kommen Host-Gate ohne Host-Vergleich (`ANDROID-04`), fehlender Fingerprint-Check auf dem
Capture-Pfad (`ANDROID-05`), Cookie-Jar-Deduplizierung pro URL (`ANDROID-06`), die
`SENDING`-Sackgasse (`ANDROID-07`), `ALLOW_ALL_HOSTS_VALIDATOR` (`ANDROID-10`) und ein
nicht-monotoner `versionCode` (`ANDROID-13`).

**Docs/SE (15):** Die fünf Doc-Guards und die SE-Frontmatter-/Sprach-/Zahlen-Guards sind grün
(24 + 26 passed). Aber der **Traceability-Matrix-`--check` ist strukturell kaputt** (Generator
schreibt keinen Frontmatter, der Frontmatter-Guard verlangt ihn — beide unvereinbar, und der Check
läuft in keiner CI, `DOCS-SE-01`), das Test-Status-Inventar meldet für 11 implementierte und
getestete L1-REQs „Missing" (`DOCS-SE-02`), „Covered" ist für 597/644 Zeilen unbelegt
(`DOCS-SE-03`), 8/8 Review-Protokolle scheitern am eigenen Schema (`DOCS-SE-04`), und
`CODEBASE_OVERVIEW` beschreibt ein `application/services/`-Paket und eine `ApplicationService`-
Klasse, die **nie existiert haben** (`DOCS-SE-07`). Der Android-Client (78 Kotlin-Dateien) hat
**null** REQs in der Kaskade, während der Spec-Index „nichts implementiert" sagt (`DOCS-SE-08`).
Die Kaskade ist formal gepflegt, aber an mehreren Stellen nicht wahr.

## 5. Findings

### 5.1 Index (alle 134)

| Severity | Domain | ID | Finding |
|---|---|---|---|
| high | governance | `GOV-01` | Branch-Protection erzwingt nur den Prompt-Regression-Job, nicht CI/E2E/Dependency-Audit |
| high | a11y | `A11Y-03` | Graph-Editor: `role="button"` ohne Tastatur-Aktivierung (Rename nur per Doppelklick) |
| high | a11y | `A11Y-04` | Zwei Inline-Rename-Inputs ohne zugänglichen Namen |
| high | android | `ANDROID-01` | Logout widerruft den Capture-Key nicht zuverlässig (AC-11) |
| high | android | `ANDROID-02` | Zweistufiger MFA-Login wird als Erfolg gewertet |
| medium* | backend | `BE-01` | Allocation-View materialisiert den ganzen Workspace pro Request |
| medium* | backend | `BE-02` | Tenant-Suche: O(Typen × Workspaces)-Fan-out und Fulltext ohne LIMIT |
| high | database | `DB-01` | Cross-Tenant-Read über `.unscoped` auf einer client-gelieferten `workspace_id` |
| high | dependencies | `DEPENDENCIES-02` | npm-Waiver ist ein datierter CI-Ausfall: Ablauf 2026-12-15, Advisory bereits zurückgezogen |
| high | devops | `DEVOPS-01` | `workflow_dispatch` verschiebt `:latest` auf einen ungetaggten Commit |
| high | devops | `DEVOPS-02` | Restore-Rehearsal läuft NACH der Migration und nie vor der Produktions-Migration |
| high | frontend | `FE-01` | Attribut-Editor: ungeschützter `load()`-Race, anschließender blinder Voll-PUT kann Workspace-Definitio… |
| high | security | `SEC-01` | Item-Level-`none` wird auf Entity-CRUD-Lesepfaden nicht durchgesetzt (BOLA/IDOR) |
| medium | a11y | `A11Y-01` | `role="tree"` hat keinen zugänglichen Namen |
| medium | a11y | `A11Y-02` | Flach gerenderter Tree ohne `aria-level` / `aria-setsize` / `aria-posinset` — Hierarchie für Screenrea… |
| medium | a11y | `A11Y-05` | `outline: none` ohne Ersatz-Fokusindikator in 4 CSS-Modulen (Toolbar, Tag-Input, globale Suche, Tree-S… |
| medium | a11y | `A11Y-06` | Kein routenspezifischer `<title>` — alle Views heißen „ReqogniLoom" |
| medium | a11y | `A11Y-07` | Kein Fokus-Transfer und keine Ansage beim SPA-Routenwechsel |
| medium | a11y | `A11Y-08` | axe-Sweep deckt 7 von 30 Navigationsrouten nicht ab; Kommentar behauptet „verbatim" |
| medium | a11y | `A11Y-11` | Android/Compose: Status- und Fehlertexte ohne `liveRegion` — keine Ansage durch TalkBack |
| medium | a11y | `A11Y-12` | Android: keine a11y-/Compose-UI-Tests für die Feature-Module |
| medium | android | `ANDROID-03` | Capture-401 löst Refresh/Logout der *menschlichen* Session aus |
| medium | android | `ANDROID-04` | Host-Gate prüft den Host der Anfrage nie |
| medium | android | `ANDROID-05` | Capture-Client ohne Fingerprint/TOFU-Prüfung |
| medium | android | `ANDROID-06` | Cookie-Jar dedupliziert pro Request-URL statt pro (Name, Domain, Path) |
| medium | android | `ANDROID-07` | SENDING ist eine Sackgasse: Eintrag wird nie wieder aufgegriffen |
| medium | android | `ANDROID-08` | Ein Interview-Konflikt blockiert die gesamte Warteschlange |
| medium | android | `ANDROID-09` | Bei blockierter Host-Bindung ist die Bestätigungs-UI unerreichbar |
| medium | android | `ANDROID-10` | CarAppService akzeptiert jeden Host (`ALLOW_ALL_HOSTS_VALIDATOR`) |
| medium | android | `ANDROID-11` | `enroll()` verwirft den alten Key, ohne ihn zu widerrufen |
| medium | android | `ANDROID-12` | Server-Wechsel lässt den Capture-Key (und die Queue) beim alten Server |
| medium | android | `ANDROID-13` | `versionCode` = Workflow-`run_number` ist nicht kanalübergreifend monoton |
| medium | android | `ANDROID-14` | Verlorene Queue-Passphrase erzeugt eine neue und orphaned die SQLCipher-DB |
| medium | android | `ANDROID-15` | Car-Screens leaken Scope und TTS-Engine pro Navigation |
| medium | backend | `BE-03` | D5: `impact_on_submit=async` dispatcht den Refresh vor statt nach dem Submit |
| medium | backend | `BE-04` | Inline-`on_submit` hält eine DB-Transaktion über den LLM-Call offen |
| medium | backend | `BE-05` | Ungeschützter Celery-Dispatch in `on_commit` ⇒ 500 nach persistiertem Write |
| medium | backend | `BE-06` | Capture: Audit-Eintrag außerhalb der Persist-Transaktion |
| medium | backend | `BE-07` | ReqIF: `_apply_hierarchy` schluckt Fehler ohne Savepoint |
| medium | backend | `BE-08` | ReqIF-Import bis 5000 Objekte/20 MB synchron im Request, eine lange Transaktion |
| medium | backend | `BE-09` | ZIP-Snapshot-Export hält den Workspace komplett im RAM (trotz „Streaming") |
| medium | backend | `BE-10` | `saved_view.apply` lädt alle Treffer und paginiert in Python |
| medium | backend | `BE-11` | Status-Filter in Requirement-/TestCase-Listen materialisiert alle IDs |
| medium | database | `DB-02` | RLS ist auf 7 Tabellen „staged" und im Default vollständig permissiv (kein DB-Backstop) |
| medium | database | `DB-03` | Tree-Endpoint liefert leere `title`/`uid`/`status` (Regression aus #2027 im REST-Pfad) |
| medium | database | `DB-04` | Audit-Purge hält `ACCESS EXCLUSIVE` auf einer unpartitionierten, unbegrenzt wachsenden Tabelle |
| medium | database | `DB-05` | `Suggestion.expires_at` Retention-Hook ist implementiert, aber nichts purgt oder filtert ihn |
| medium | database | `DB-06` | Soft-Delete-Semantik gespalten: `'deleted'`/`'deprecated'` werden von der kanonischen Sichtbarkeitsfun… |
| medium | database | `DB-07` | `workspace_id` ist auf 7 Entitäten ein FK-loses `UUIDField` (keine referentielle Integrität, keine Ten… |
| medium | database | `DB-08` | Allocation-View materialisiert weiterhin alle Requirements + Elements pro Request (PERF-001 unveränder… |
| medium | dependencies | `DEPENDENCIES-01` | `requirements.lock` ist an 6 Stellen hinter `requirements.txt` (u. a. der exakte TOTP-Pin) |
| medium | dependencies | `DEPENDENCIES-03` | `integrations/hermes-plugin` liegt außerhalb von Audit und Dependabot — 3 high Advisories ungesehen |
| medium | dependencies | `DEPENDENCIES-04` | `pip-audit` sieht den Torch-Closure des Produktionsimages nicht |
| medium | dependencies | `DEPENDENCIES-05` | 10 GitHub-Action-Referenzen mit flottierenden Major-Tags, während 77 SHA-gepinnt sind |
| medium | dependencies | `DEPENDENCIES-06` | Zwei Node-Majors im selben Pipeline: Image baut auf 26, CI testet auf 22 |
| medium | devops | `DEVOPS-03` | Playwright-Matrix läuft pro PR/Merge doppelt und hat keine `concurrency` |
| medium | devops | `DEVOPS-04` | Android-Workflows nutzen Action-Tags statt SHA-Pins (Supply-Chain-Regression) |
| medium | devops | `DEVOPS-05` | Ungepinnte `pip install`-Aufrufe in CI- und Release-Jobs |
| medium | devops | `DEVOPS-06` | Netzwerk-abhängiges GHCR-Gate blockiert jeden PR hart (fail-closed auf Registry-Ausfall) |
| medium | devops | `DEVOPS-07` | APK-Release prüft `VERSION` ↔ Tag nicht (anders als Image-Release) |
| medium | devops | `DEVOPS-08` | Mutable Service-Images in `playwright.yml` (kein Digest-Pin) |
| medium | devops | `DEVOPS-09` | Backend-Healthcheck pollt fail-closed Readiness (inkl. Celery) mit 5 s Timeout |
| medium | devops | `DEVOPS-10` | Backup-Sidecar ohne Healthcheck; Ausfall nur als Restart-Loop sichtbar |
| medium | docs-se | `DOCS-SE-01` | Traceability-Matrix-Freshness-Check ist strukturell kaputt und nicht in CI |
| medium | docs-se | `DOCS-SE-02` | SE-Requirement-Inventar meldet „Test Status: Missing / keine Tests" für implementierte, getestete REQs |
| medium | docs-se | `DOCS-SE-03` | Coverage-Report nennt für 597/644 Zeilen keine Verifikationsquelle; „Covered" ist unbelegt |
| medium | docs-se | `DOCS-SE-04` | Review-Protokoll-Schema validiert keinen einzigen vorhandenen Protokoll-Datensatz |
| medium | docs-se | `DOCS-SE-05` | Fünf akzeptierte ADRs ohne Review-Protokoll, drei ohne dokumentierten Statuswechsel |
| medium | docs-se | `DOCS-SE-06` | ADR-032/ADR-033 stehen auf `proposed`, obwohl ihre Features ausgeliefert sind; „Review steht aus" ist … |
| medium | docs-se | `DOCS-SE-07` | `CODEBASE_OVERVIEW` und L1-Architektur beschreiben ein `application/services/`-Paket und eine `Applica… |
| medium | docs-se | `DOCS-SE-08` | Android-Client ist implementiert, aber Spec-Index sagt „nichts implementiert", Plan bleibt `proposed`,… |
| medium | docs-se | `DOCS-SE-09` | `docs/REQUIREMENTS.md` ist als „historisch" deklariert, enthält aber 34 `Proposed`/17 `Backlog`; ADR-0… |
| medium | docs-se | `DOCS-SE-10` | L1-Architektur und Interface-Registry sind gegenüber der Requirement-/System-Inventur stark veraltet |
| medium | frontend | `FE-02` | Reviews: Bulk-Auswahl + Batch-Begründung überleben den Workspace-Wechsel |
| medium | frontend | `FE-03` | Change-Request-Detail: fehlender Stale-Response-Guard bei `:id`-Wechsel |
| medium | frontend | `FE-04` | 404-Detailzustand nur bei Requirements umgesetzt; fünf Editor-Routen zeigen „nichts ausgewählt" und ve… |
| medium | frontend | `FE-05` | Canvas-Autosave: überlappende Saves, kein Flush beim Verlassen |
| medium | frontend | `FE-06` | Interview-Dock fängt Escape im Document-Capture ab und schluckt Escape der inneren Steuerelemente |
| medium | security | `SEC-02` | Webhook-Dispatcher ist ein ungefilterter SSRF-Vektor (staff-konfigurierbar) |
| medium | security | `SEC-03` | CSV-/ReqIF-Import liest den gesamten Upload ungebremst in den Speicher (DoS) |
| medium | security | `SEC-04` | Debug-APK mit Cleartext-zu-allem wird als öffentliches Release-Asset veröffentlicht |
| medium | security | `SEC-05` | RLS bleibt standardmäßig permissiv (staged) — Tenant-Isolation hängt an der App-Schicht |
| medium | security | `SEC-06` | MFA für Staff/Admin ist standardmäßig optional |
| medium | security | `SEC-07` | Auth-Throttling fail-open bei Redis-Ausfall |
| low | a11y | `A11Y-09` | `ArtifactTable` hat keine Zeilenkopfzelle (`<th scope="row">`) — offene Hälfte von A11Y-006 |
| low | a11y | `A11Y-10` | Toast/Statusmeldungen verschwinden nach 3 s ohne Pause- oder Schließen-Möglichkeit |
| low | a11y | `A11Y-13` | Car-TTS spricht fest mit `Locale.GERMAN`; Sprache wird nicht aus der Workspace-/Geräteeinstellung abge… |
| low | android | `ANDROID-16` | Rohe Server-Fehlermeldung auf dem Fahrer-Display |
| low | android | `ANDROID-17` | `pendingCount()` lädt zweimal alle Zeilen inkl. Payload |
| low | android | `ANDROID-18` | README behauptet weiterhin „keine Instrumented-Tests" |
| low | backend | `BE-12` | QualityAssessment-Sweep bestimmt „latest" ohne ORDER BY |
| low | backend | `BE-13` | SSE-Generator schluckt `asyncio.CancelledError` |
| low | backend | `BE-14` | SSE-`endpoint`-Event wirbt weiter für `?session_id=` in der URL |
| low | backend | `BE-15` | ChangeImpact-Fehlertext wird roh persistiert und ausgeliefert |
| low | backend | `BE-16` | MCP-Transport validiert das Credential zweimal pro Request |
| low | backend | `BE-17` | Eingefrorene 60+-Modul-Import-SCC ohne Burn-down |
| low | database | `DB-09` | `as_domain_event_dlq` hat keinerlei Index, wird aber nach `workspace_id` gefiltert |
| low | database | `DB-10` | `0158` mischt neue Tabellen mit `ALTER`/`CHECK` auf der Live-Tabelle `pl_changerequest` in einer Trans… |
| low | database | `DB-11` | Change-Impact speichert Artifact-IDs als `CharField(64)` ohne FK/UUID-Validierung |
| low | database | `DB-12` | Tote Audit-Tabelle `pl_audit_log_entry` mit eigener RLS-Policy und Index |
| low | database | `DB-13` | 110 `RunPython`-Datenmigrationen ohne `reverse_code`; Irreversibilität ist nur teilweise automatisiert… |
| low | database | `DB-14` | Kein Guard gegen `.unscoped` außerhalb von Migrations/Management-Commands |
| low | dependencies | `DEPENDENCIES-07` | Python-Runtime 3.15, CI 3.12, Lock auf 3.15 erzeugt — plus veraltete Kommentare |
| low | dependencies | `DEPENDENCIES-08` | `redis:8-alpine` ist auf zwei verschiedene Digests gepinnt |
| low | dependencies | `DEPENDENCIES-09` | Test-Stack ruft `npm install` gegen den Host-Checkout auf |
| low | dependencies | `DEPENDENCIES-10` | Gradle-Wrapper ohne `distributionSha256Sum` |
| low | dependencies | `DEPENDENCIES-11` | `@typescript-eslint`-Parser und -Plugin lösen auf zwei Versionen auf (50 Duplikate) |
| low | dependencies | `DEPENDENCIES-12` | `gunicorn` ist die einzige Runtime-Dependency ohne Obergrenze |
| low | devops | `DEVOPS-11` | `pages.yml`-Deploy-Job ohne `timeout-minutes` |
| low | devops | `DEVOPS-12` | `workflow_dispatch` mit freiem `tag`-Input erlaubt `--clobber` auf jedes Release |
| low | devops | `DEVOPS-13` | Debug-APK wird an öffentlichen GitHub-Releases veröffentlicht |
| low | devops | `DEVOPS-14` | Teilweiser Multi-Tag-Push kann einen unsignierten Tag hinterlassen |
| low | docs-se | `DOCS-SE-11` | `docs/superpowers`-Indizes driften; der Index-Freshness-Guard deckt sie nicht ab |
| low | docs-se | `DOCS-SE-12` | Tote Markdown-Links in lebenden Dokumenten; der #2178-Commit behauptet „all moved-file references repo… |
| low | docs-se | `DOCS-SE-13` | `open_adrs`-Aussagen in ADR-026 und neun weiteren ADRs sind faktisch falsch |
| low | docs-se | `DOCS-SE-14` | Drei ADRs referenzieren SE-Requirements, die es nicht gibt |
| low | docs-se | `DOCS-SE-15` | Versions-/Zahlen-Snapshots in Doku und Release-Historie sind eingefroren oder widersprüchlich (info/low) |
| low | frontend | `FE-07` | Sidebar: Effect ohne Dependency-Array registriert Scroll-/Resize-Listener bei jedem Render neu |
| low | frontend | `FE-08` | Interview-Transkript: Index-Keys und hardcodierter englischer Fehlertext (R2F-004 weiter offen) |
| low | frontend | `FE-09` | i18n-Ratchet misst nur Anzahlen; 1223 Inline-Defaults mit hartem Deadline-Klippenrand 2027-06-30 |
| low | frontend | `FE-10` | Kein Error-Boundary über dem Provider-Baum |
| low | frontend | `FE-11` | `VerificationMethod`-Union driftet vom Backend (5. Wert „Demonstration" fehlt) |
| low | security | `SEC-09` | Agent-Instruktionskanal `.claude/3-project/` ohne CODEOWNERS-Schutz |
| low | security | `SEC-10` | Capture-Prompt interpoliert Nutzertext/Artifact-Titel ungefenced (indirekte Prompt-Injection) |
| low | security | `SEC-11` | Backend-Port wird auf allen Interfaces veröffentlicht (Doku sagt „nicht internet-reachable") |
| low | security | `SEC-13` | `ArtifactService.list_child_summaries` nutzt `.unscoped` auf einem nutzerseitigen Listenpfad |
| info | a11y | `A11Y-14` | Keine dokumentierte manuelle Screenreader-Abnahme (PENDING seit 2026-11-16) |
| info | android | `ANDROID-19` | Kleinere Robustheitslücken (Sammelpunkt) |
| info | database | `DB-15` | `AddIndex` (nicht-konkurrent) auf `pl_suggestion` in `0157` |
| info | dependencies | `DEPENDENCIES-13` | 5 moderate npm-Advisories im Frontend bleiben ohne Waiver sichtbar (davon eines mit Fix) |
| info | devops | `DEVOPS-15` | Toter Trigger-Kontext `github.event.release` in `release-client-artifacts.yml` |
| info | devops | `DEVOPS-16` | `docker wait` auf Migrate-Container ohne eigenes Timeout |
| info | security | `SEC-08` | SEC-001-Historie: akzeptiertes Restrisiko, aber Doku widersprüchlich und aus 41 Tags erreichbar |
| info | security | `SEC-12` | `ApiKey.tool_groups` ist reine Katalog-Kuration, kein Ausführungs-Gate |

<!-- total=134 high=11 medium=73 low=42 info=8 critical=0 (133 aus Domänenberichten + GOV-01; BE-01/BE-02 gemäß Rubrik von high auf medium herabgestuft) -->

`*` **BE-01 / BE-02** sind in ihren Anhängen als *high* geführt; diese Synthese stuft sie gemäß der
Severity-Rubrik auf **medium** herab — es sind Performance-/Skalierungsrisiken ohne
Dateninkonsistenz und ohne Release-Blocker (siehe Re-Grading-Hinweis in §5.2).

### 5.2 Die High-Findings im Detail

#### AUD-2026-12-04-GOV-01 — Branch-Protection erzwingt nur den Prompt-Regression-Job
- **Severity:** high · **Confidence:** high · **Effort:** S
- **Evidence:** `gh api repos/Popoboxxo/ReqogniLoom/branches/main/protection` →
  `{"checks":["Prompt Regression (promptfoo, echo)"],"enforce_admins":false,"reviews":null}`.
  Rulesets: nur `Del_Restriction` (`enforcement: disabled`). `CI Pipeline`, `Playwright E2E Tests`,
  `Dependency Audit - Extended` und `Android` laufen auf `pull_request`, sind aber **keine**
  Required Checks.
- **Impact:** Ein PR kann mit roter Unit-/E2E-Suite oder offenen Dependency-Advisories gemerged
  werden. Die grünen Häkchen auf `main` sind Konvention, nicht Gate — und genau dieser Pfad erklärt
  rückblickend den beta.7-Vorfall („Tag vor CI").
- **Recommendation:** `CI Pipeline`, `Playwright E2E Tests` und `Dependency Audit - Extended` als
  Required Checks eintragen; `enforce_admins` aktivieren.

#### AUD-2026-12-04-SEC-01 — Item-Level-`none` wird auf Entity-CRUD-Lesepfaden nicht durchgesetzt
- **Severity:** high · **Confidence:** high · **Effort:** M
- **Evidence:** Schreibpfade prüfen `_assert_item_write_permission`
  (`application/base.py:744`, u. a. `requirement_service.py:1011,1355`); `get_requirement`
  (`requirement_service.py:1397-1419`) und `list_requirements` (`:1423-1480`) filtern nur nach
  `id`/`workspace_id`. `RbacPermission` (`rest_api/auth_enforcer.py:59-200`) kennt kein
  `ItemPermission`. Andere Leseflächen (Tabellenansicht, Dokument-Lesen, Quality, Summary) prüfen es
  sehr wohl.
- **Impact:** Ein Workspace-Admin setzt `none` auf ein sensibles Requirement — der Nutzer liest es
  trotzdem über REST-Detail, Liste und MCP. Die einzige Confidentiality-Schranke auf Item-Ebene ist
  wirkungslos; REQ-014/REQ-186 werden gebrochen.
- **Recommendation:** `_assert_item_read_permission` in `ServiceBase` + allen `get_*`/`list_*`
  aufrufen, Listen per `filter_readable` filtern, Cross-Tenant-/`none`-Regressionstest für alle
  Entity-Typen.

#### AUD-2026-12-04-DB-01 — Cross-Tenant-Read über `.unscoped` auf client-gelieferter `workspace_id`
- **Severity:** high · **Confidence:** high · **Effort:** S
- **Evidence:** `artifact_service.py:1182-1184` (`get_workspace_tree`) und `:762-766`
  (`list_child_summaries`) lesen `Artifact.unscoped.filter(workspace_id=<URL/Query>)`. Aufrufer:
  `views_governance.py:2250` (`UUID(pk)` aus dem Pfad) und `views_entity_core.py:2401`
  (`?workspace_id=`). `parse_workspace_id` validiert nur das UUID-Format. Der AuthZ-Seam
  (`resource_scope.py:1436-1439`) verweigert bei fremdem Tenant **bewusst nicht** („the
  tenant-scoped view answers 404/400") — genau das tut der `.unscoped`-Read nicht. RLS ist im
  Default aus (`DB-02`).
- **Impact:** Mit einer fremden Workspace-UUID liest jeder authentifizierte Nutzer Baum
  (`id`, `artifact_type`, `custom_fields`, `sort_key`) und Kindliste eines anderen Tenants.
  Kein Schreibzugriff, aber Cross-Tenant-Datenleck (CWE-639). **Wird kritisch, sobald eine fremde
  Workspace-UUID erlangbar ist** (geteilter Link, Screenshot, Export, Log).
- **Recommendation:** `Artifact.objects` (tenant-scoped) statt `.unscoped`; oder vorgeschalteter
  tenant-scoped `Workspace.objects.filter(id=…).exists()`-Check; Regressionstest mit **zwei echten
  Tenants**.
- **Hinweis:** Die Security-Domäne führte denselben Code als `SEC-13` mit *low*, weil sie annahm,
  der Seam prüfe die Tenant-Zugehörigkeit. Der Seam delegiert aber ausdrücklich an die View, und
  die View nutzt `.unscoped` — daher **high**.

#### AUD-2026-12-04-ANDROID-01 — Logout widerruft den Capture-Key nicht zuverlässig (AC-11)
- **Severity:** high · **Confidence:** high · **Effort:** S
- **Evidence:** `AuthRepository.logout()` ruft `api.revokeApiKey(credential.keyId)` **direkt**
  (kein `AuthenticatedCaller`), verwirft das Ergebnis und löscht danach `captureKeys` unbedingt;
  `ReqogniLoomApi.kt:63-64` ist ein direkter `user.delete(...)`. Access-Token-TTL = 3600 s.
- **Impact:** Nach >1 h Sitzung → 401, nichts widerrufen, Key lokal weg. Zurück bleibt ein
  **serverseitig gültiger 90-Tage-Agent-Key mit `capture`-Recht**, den die App nicht mehr
  widerrufen kann. AC-11 ist verletzt, der Nutzer sieht keinen Fehler.
- **Recommendation:** Revoke durch `caller.call { … }`, Ergebnis auswerten, bei Fehlschlag Key
  lokal behalten + Retry/Warnung.

#### AUD-2026-12-04-ANDROID-02 — Zweistufiger MFA-Login wird als Erfolg gewertet
- **Severity:** high · **Confidence:** high · **Effort:** M
- **Evidence:** `AuthRepository.login()` setzt `LoggedIn` für **jedes** 2xx. Der Server antwortet
  bei fälligem TOTP mit **200** `{mfa_required, mfa_challenge, methods}` **ohne Cookie**
  (`rest_api/auth_views.py:406-412`). `IdentityResponse` hat für alle Felder Defaults → Decode
  gelingt, `user = null`. `/auth/login/mfa/` existiert serverseitig, der Client kennt es nicht.
- **Impact:** MFA-Konten landen „eingeloggt" auf dem Home-Screen ohne Session; jeder Folgeaufruf
  401. Der Client ist für MFA-Konten unbenutzbar — und MFA ist genau die Härtung, die SEC-06
  empfiehlt.
- **Recommendation:** `mfa_required`/`mfa_enrollment_required` als eigenen Response-Typ behandeln,
  Challenge in den UI-State heben, `/auth/login/mfa/` implementieren; ohne Challenge nie
  `LoggedIn`.

#### AUD-2026-12-04-FE-01 — Attribut-Editor: Load-Race + blinder Voll-PUT überschreibt Workspace-Definition
- **Severity:** high · **Confidence:** high · **Effort:** S/M
- **Evidence:** `AttributeEditorPage.tsx:225-261` — `load()` schreibt ohne Cancellation in den
  State, `useEffect` ohne Cleanup; `:434-448` `putWorkspace(...)` ohne `version`/Precondition
  (Backend `attribute_definition_views.py:425-447` prüft ebenfalls keine Version).
- **Impact:** Workspace-Wechsel bei offener Seite → verspätete A-Antwort überschreibt B's Stand;
  der nächste „Speichern"-Klick schreibt A's komplette Definition über B. Konfigurationsverlust
  ohne Konflikterkennung.
- **Recommendation:** `cancelled`-Guard + `key={workspace:itemType}` an der Route; `version` als
  Precondition end-to-end.

#### AUD-2026-12-04-DEPENDENCIES-02 — npm-Waiver ist ein datierter CI-Ausfall (2026-12-15)
- **Severity:** high · **Confidence:** high · **Effort:** S
- **Evidence:** `.github/npm-audit-waivers.json:4-7` `expires: 2026-12-15`;
  `scripts/tests/test_npm_audit_waivers.py:66-81` erzwingt `expires > today` **und** nagelt den
  Wert hart fest. `npm audit` (2026-12-04) enthält `GHSA-fc5q-39xc-vjpf` **nicht mehr** — die
  Advisory ist zurückgezogen.
- **Impact:** Ab **2026-12-16** blockiert der Guard jeden PR und jeden Release-Cut, ohne echte
  Vulnerability. Deterministisch, nicht hypothetisch.
- **Recommendation:** Waiver + Hardcode-Test entfernen; künftig Waiver gegen den Audit-Report
  abgleichen (withdrawn ⇒ stale ⇒ entfernen).

#### AUD-2026-12-04-DEVOPS-01 — `workflow_dispatch` verschiebt `:latest` auf ungetaggten Commit
- **Severity:** high · **Confidence:** high · **Effort:** S
- **Evidence:** `docker-publish.yml:320`
  `type=raw,value=latest,enable=${{ !contains(github.ref_name, '-') }}` + Trigger
  `workflow_dispatch` (`:33-34`). Bei Dispatch ist `github.ref_name` = `main` → `latest` wird
  gesetzt.
- **Impact:** Ein manueller Dispatch publiziert einen nie getaggten, nie als Release verifizierten
  Stand (inkl. Migrationen) als `:latest`.
- **Recommendation:** `enable=${{ github.event_name == 'push' && !contains(github.ref_name, '-') }}`.

#### AUD-2026-12-04-DEVOPS-02 — Restore-Rehearsal läuft nach der Migration und gegen eine synthetische DB
- **Severity:** high · **Confidence:** high · **Effort:** M
- **Evidence:** `deploy-staging.yml:349-401` migriert zuerst, ruft `verify-restore.sh` danach;
  `deploy-production` hat **keinen** Restore-Schritt; `verify-restore.sh:3-18` nutzt eine
  synthetische 15-Tabellen-Quelle.
- **Impact:** Es gibt keinen Nachweis, dass das Backup der echten Staging-DB vor der destruktiven
  Produktions-Migration restorierbar ist — genau das Risiko, das OPS-010 adressieren sollte.
- **Recommendation:** Rehearsal vor die Migration ziehen, gegen den letzten realen Dump, als
  `needs`-Gate vor `deploy-production`.

#### AUD-2026-12-04-A11Y-03 / A11Y-04 — Graph-Editor: Tastatur und Namen
- **Severity:** high · **Confidence:** high · **Effort:** S
- **Evidence:** `GraphNode.tsx` ist `role="button"` + `tabIndex=0`, reagiert aber nur auf
  Doppelklick (2.1.1); zwei Inline-Rename-Inputs ohne Label (4.1.2, axe-Impact *critical*). Die
  Schwesterdatei `StateNode.tsx:80-93` macht es korrekt.
- **Impact:** Der Graph-Editor ist per Tastatur nicht bedienbar; Screenreader finden die
  Rename-Felder nicht. Zwei **A**-Verstöße auf einer Kernroute.
- **Recommendation:** `onKeyDown` (Enter/Space) wie in `StateNode`, `aria-label` an beide Inputs,
  Route in den axe-Sweep aufnehmen (`A11Y-08`).

> **Re-Grading-Hinweis:** `BE-01`/`BE-02` (Allocation-View, Tenant-Suche) sind im Anhang als *high*
> geführt, in dieser Synthese aber **medium**: es sind Performance-/Skalierungsrisiken
> (Rubrik „medium"), keine Dateninkonsistenz und keine Release-Blocker; beide sind als
> PERF-001/003/005 bekannt und bewusst zurückgestellt.

## 6. Cross-Cutting Themes

**6.1 Zwei Geschwindigkeiten bei der Autorisierung.** Schreibpfade wurden in #1716 systematisch
gehärtet; die Lesepfade sind nicht nachgezogen (`SEC-01`, `DB-01`). Das Muster wiederholt sich:
Tabellenansicht/Dokument/Summary prüfen Item-Rechte, die klassischen Entity-CRUD-Reads nicht.

**6.2 „Dokumentiert" wird mit „durchgesetzt" verwechselt.** RLS ist „staged" und im Default
permissiv (`DB-02`); `ApiKey.tool_groups` ist ausdrücklich nur Katalog-Kuration (`SEC-12`);
`verify-restore.sh` heißt Restore-Test, prüft aber eine synthetische DB (`DEV-02`); `:latest` ist
laut Header an Version-Tags gebunden, der Code bindet es nicht (`DEV-01`). Die Diskrepanz zwischen
Kommentar und Verhalten ist selbst ein Befundtyp.

**6.3 Gates existieren, werden aber nicht erzwungen.** Required Checks = 1 von 4 Suiten
(`GOV-01`); Android-Release mit beweglichen Tags (`DEV-04`); Release-Jobs mit ungepinntem
`pip install` (`DEV-05`); Waiver mit Ablaufdatum als Release-Blocker (`DEP-02`); `VERSION`↔Tag
fehlt im APK-Pfad (`DEV-07`). Die Pipeline ist gut gebaut, aber die *Kette* hat Sollbruchstellen.

**6.4 Die neuesten Pfade tragen die Transaktionsfehler.** D5-Change-Impact, Capture, ReqIF und der
Celery-Dispatch sind die jüngsten Features — und genau dort sitzen `on_commit`-vor-Transaktion
(`BE-03`), Transaktion-über-LLM-Call (`BE-04`), ungeschützter Dispatch (`BE-05`), Audit außerhalb
der Transaktion (`BE-06`) und Savepoint-loses Fehlerschlucken (`BE-07`). Neue Features brauchen
einen Transaktions-Review als Teil der Definition of Done.

**6.5 Client/Backend-Contract-Drift.** MFA-Login (`ANDROID-02`), `versionCode` (`ANDROID-13`),
`VerificationMethod` ohne `Demonstration` (`FE-11`), `TreeNodeDTO` ohne `title/uid/status` im
REST-Pfad (`DB-03`). Die Verträge werden gepflegt, aber nicht gegenseitig gepinnt.

**6.6 Die Testlücken sitzen genau an den Fehlerstellen.** Der axe-Sweep scannt 7 Navigationsrouten
nicht (`A11Y-08`) — dort sitzen die A-Verstöße. Es gibt keinen Zwei-Tenant-Test für
`.unscoped`-Reads (`DB-01`), keinen Item-Read-Test (`SEC-01`), keinen MFA-Login-Test
(`ANDROID-02`), keinen Test für den Host-Vergleich des Gates (`ANDROID-04`), keinen für
`SENDING`-Recovery (`ANDROID-07`). Die Suite ist groß, aber blind an den Rändern, die niemand
getestet hat.

**6.7 Auch die Dokumentation hat „dokumentiert ≠ geprüft".** Die Doc-Guards sind grün, prüfen aber
genau die Stellen nicht, an denen die Doku falsch ist: der Traceability-`--check` ist strukturell
rot und in keiner CI (`DOCS-SE-01`), der Link-Guard prüft keine Linkziele (18 tote Links,
`DOCS-SE-12`), die Superpowers-Indizes werden nicht abgedeckt (`DOCS-SE-11`), das Review-Schema
validiert kein einziges reales Protokoll (`DOCS-SE-04`). Ergebnis: `CODEBASE_OVERVIEW` beschreibt
ein nie existierendes `application/services/`-Paket (`DOCS-SE-07`), die L1-Architektur nennt
40 Tools/5 Gruppen statt 318/50 (`DOCS-SE-10`), und der gemergte Android-Client hat null REQs
(`DOCS-SE-08`).

## 7. Vergleich mit dem Deep-Dive-Audit 2026-11-16

**Bestätigt behoben (am Code gegengeprüft):** APP-001, APP-002, APP-003, APP-004/005/006,
API-001…008, L1-002, L2-020; FE-001/002/003/004/005/007, R2F-003/005/006/008, UI-009, PERF-007;
A11Y-001…005; AI-001/002/003, SEC-006/007; PERF-002/010. Die im Vor-Audit zentralen
Integritäts- und Silent-Failure-Funde sind damit weitgehend geschlossen.

**Unverändert offen:** SEC-001 (Historie, bewusst akzeptiert), SEC-002/RLS (jetzt `DB-02`),
SEC-003/MFA (jetzt `SEC-06`), SEC-004/Throttling (jetzt `SEC-07`), PERF-001 (`BE-01`),
PERF-003/005 (`BE-02`), R2S-002/009 (`BE-17`), R2F-004 (`FE-08`), OPS-010 (`DEV-02`),
DOC-003 (REQs nur im „historischen" `REQUIREMENTS.md`, jetzt breiter: 34 `Proposed` statt 7,
`DOCS-SE-09`), DOC-010 (Review-Lifecycle offen für ADR-027…033, `DOCS-SE-05/06`).

**Regressionen / neu:** `FE-04` (G5.2 nur für Requirements ausgerollt), `DB-03` (Tree-Felder seit
#2027 leer), `DEV-04` (Android-Actions von SHA auf Tags zurückgefallen), `SEC-10` (Capture-Prompt
ohne Daten-Fence, Memory-Pfad ist gehärtet), `BE-03…BE-07` (neue Transaktionsfehler),
`ANDROID-01/02` (neue Client-Fehler), `DOCS-SE-01` (Traceability-`--check` strukturell rot).

**Eine Vor-Audit-Behauptung ist nicht reproduzierbar:** `docs/audit/2026-11-16-deep-dive-findings.md`
notierte, `generate_traceability_matrix.py --check` melde „up to date". Der Check schlägt heute
fehl (nur Frontmatter-Diff), und die beiden beteiligten Guards sind unvereinbar (`DOCS-SE-01`) —
die Aussage war also nie durch einen grünen Lauf gedeckt.

## 8. Priorisierter Maßnahmenplan

### P0 — vor dem nächsten öffentlichen Release (≤ 1 Woche)

| # | Finding | Warum jetzt | Aufwand |
|---|---|---|---|
| 1 | `DEPENDENCIES-02` | Harter CI-Ausfall am 2026-12-16; Fix ist das Löschen eines Waivers | S |
| 2 | `SEC-01` + `DB-01` | Confidentiality: Item-`none` und Cross-Tenant-Read | M |
| 3 | `GOV-01` | Ohne erzwungene Checks ist jeder weitere Merge ungeschützt | S |
| 4 | `ANDROID-01` + `ANDROID-02` | Credential-Leak bzw. MFA-Konten ausgesperrt | S/M |
| 5 | `DEV-01` + `DEV-02` | `:latest` und fehlender Restore-Nachweis | S/M |
| 6 | `SEC-04` + `DEV-13` | Debug-APK nicht öffentlich ausliefern | S |

### P1 — vor Produktions-/GA-Cutover (≤ 1 Monat)

| # | Finding | Aufwand |
|---|---|---|
| 7 | `SEC-02` Webhook-SSRF, `SEC-03` Upload-Limit, `SEC-11` Backend-Port auf 127.0.0.1 | S |
| 8 | `SEC-05`/`DB-02` RLS im Produktions-Deploy erzwingen, `SEC-06` MFA-required, `SEC-07` Throttling fail-closed | M/S |
| 9 | `ANDROID-05/-11/-12` Capture-Key-Hygiene (Fingerprint, Revoke, Server-Wechsel) | S |
| 10 | `ANDROID-04/-07/-10` Host-Gate, SENDING-Recovery, HostValidator | S/M |
| 11 | `FE-01/-02/-03` State-Races + Precondition | S/M |
| 12 | `BE-03…BE-07` Transaktions-/Idempotenzfehler | S/M |
| 13 | `A11Y-03/-04/-05/-08` A-Verstöße + Sweep-Abdeckung | S |
| 14 | `DEV-04/-05/-07`, `DEP-01/-03/-04/-05/-06` Supply-Chain-Pins und Lock-Drift | S/M |
| 15 | `DB-03/-04/-05/-06/-07` Tree-Regression, Retention, FK-lose `workspace_id` | M |
| 16 | `DOCS-SE-01/-02/-04/-07/-08` Traceability-Gate, Test-Status-Inventar, Review-Schema, `ApplicationService`-Wahrheit, Android-REQs | M |

### P2 — Quartal / Architektur

| # | Finding | Aufwand |
|---|---|---|
| 17 | `BE-01`/`BE-02` Allocation-View + Tenant-Suche DB-seitig paginieren | L |
| 18 | `BE-08`/`BE-09` ReqIF/ZIP asynchron und speicherschonend | L |
| 19 | `BE-17` Import-SCC abbauen (Burn-down pro Quartal) | L |
| 20 | `A11Y-06/-07/-11/-12/-14` SPA-Titel, Routen-Fokus, Android-Semantik, manuelle SR-Abnahme | M |
| 21 | `SEC-08` Historien-Rewrite-Entscheidung (Owner) | L |
| 22 | `DB-01`-Klasse: `.unscoped`-Inventar (364 Sites) mit Guard versehen | M |
| 23 | `DOCS-SE-09/-10/-11/-12` Requirements-Migration, L1-Architektur/Interface-Registry, Indizes, Link-Check | L/M |

## 9. Anhang

- **Domänenberichte:** `docs/audit/2026-12-04/{security,backend,frontend,a11y,database,devops,dependencies,android,docs-se}.md`
- **Arbeitsnotizen/Verifikation:** `.tmp/audit-2026-12-04/_orchestrator-notes.md` (nicht committet)
- **Severity-Rubrik:** siehe `docs/audit/2026-12-04/BRIEF.md`
- **Repowise:** Index `0ddef6e7`, 3 Tage alt; Zahlen richtungsweisend.
- **Cross-Cutting-Greps (Produktion, ohne Tests/Migrationen):** `except Exception:` 485,
  `except: pass` 4, `csrf_exempt` 13, `AllowAny` 18, `shell=True`/`eval(`/`exec(` 0, `TODO` 22.
- **Frühere Audits:** `docs/audit/2026-11-16-deep-dive-findings.md` (186 Findings),
  `docs/audit/2026-11-15-code-audit.md`.
