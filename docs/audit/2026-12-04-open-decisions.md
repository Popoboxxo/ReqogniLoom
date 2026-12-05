---
type: AuditReport
title: "System-Audit 2026-12-04 — Offene Entscheidungen"
date: 2026-12-04
baseline: "main a274309a"
author_agent: orchestrator
language: de
status: open
---

# Offene Entscheidungen zum System-Audit 2026-12-04

> Diese Vorlage sammelt **alle zurückgestellten Findings, die eine Entscheidung
> brauchen** — Deployment-Politik, Risikoakzeptanz oder Priorisierung. Jede
> Entscheidung nennt Optionen, Empfehlung, Auswirkung und die blockierten
> Finding-IDs. Die 56 zurückgestellten Findings sind in
> `2026-12-04-fix-status.md` vollständig gelistet; hier stehen die 14, die
> **nicht** rein mechanisch sind.
>
> Format: `D-N` = Decision. Antwort genügt als „D-1: A" o. ä.; die Empfehlung
> ist jeweils die Voreinstellung, wenn keine Antwort kommt.

## Übersicht

| ID | Thema | Empfehlung | Aufwand | Blockiert |
|---|---|---|---|---|
| D-1 | RLS im Produktions-Deploy erzwingen | **A** (enforce + Staging-Rehearsal) | M | SEC-05, DB-02 |
| D-2 | MFA-Pflicht für Staff/Admin | **A** (required, mit Cutover-Fenster) | S | SEC-06 |
| D-3 | Git-History-Rewrite wegen SEC-001 | **A** (nicht rewriten, Secrets rotieren) | S/L | SEC-08 |
| D-4 | `requirements.lock` | **A** (regenerieren + Guard) | S/M | DEPENDENCIES-01 |
| D-5 | Node-Runtime vereinheitlichen | **A** (22 LTS überall) | S | DEPENDENCIES-06 |
| D-6 | GHCR-Gate bei Registry-Ausfall | **B** (offline degradieren, Mismatch hart) | M | DEVOPS-06 |
| D-7 | `integrations/`-Tree | **A** (in Audit + Dependabot) | S | DEPENDENCIES-03 |
| D-8 | Performance-Programm | **B** (Query-Fixes zuerst, L-Epic später) | L | BE-01/02/08/09/10/11, DB-08 |
| D-9 | Import-SCC abbauen | **A** (quartalsweise, 1 Modul) | L | BE-17 |
| D-10 | FK-Migration `workspace_id` | **A** (gestaffelt: NOT VALID → VALIDATE) | M/L | DB-07 |
| D-11 | Android-Requirements | **A** (neue L2-Zelle `AndroidClientSystem`) | M | DOCS-SE-08 |
| D-12 | SE-Doku-Wahrheit (Test-Status/Coverage) | **B** (aus TraceLinks generieren) | M/L | DOCS-SE-02/03/09/10 |
| D-13 | Manuelle Screenreader-Abnahme | **A** (vor GA terminieren) | S/M | A11Y-14 |
| D-14 | Retention-/Purge-Politik (Suggestion, Audit) | **A** (Purge + Index + Beat) | M | DB-05, DB-04 |

---

## Entscheidungsprotokoll (2026-12-04)

Vom Nutzer bestätigt. Maßgeblich ist diese Tabelle; die Optionstexte unten
bleiben als Begründung stehen.

| ID | Entscheidung | Konsequenz |
|---|---|---|
| D-1 | **A — sofort erzwingen** | RLS in `deploy/` an, `hard_enforced` owner-only, CI-Gate + Rehearsal in `docs/ops/RLS_ENFORCEMENT.md`. |
| D-2 | **C — optional bleiben** | Keine Code-/Deploy-Änderung; Restrisiko dokumentiert. |
| D-3 | **ignorieren** | Kein Rewrite, keine Rotation; SEC-08 wird als bewusst nicht verfolgt markiert. |
| D-4 | **A — regenerieren + Guard** | `requirements.lock` neu erzeugen, Floor-Guard in CI. |
| D-5 | **B — Node 26 überall** | CI/Workflows auf 26, `engines`/`.nvmrc` auf 26; Image bleibt 26. |
| D-6 | **B — offline degradieren** | Registry-unerreichbar ⇒ Offline-Prüfung + Warnung; nur Mismatch hart. |
| D-7 | **A — Audit + Dependabot** | `integrations/` in Matrix und `dependabot.yml`. |
| D-8 | **A — alles in einem Epic** | Performance-Umbau als ein Paket (BE-01/02/08/09/10/11, DB-08). |
| D-9 | **A — quartalsweise, 1 Modul** | Burn-down startet mit `tier_compute`/`tier_ladder_service`. |
| D-10 | **A — gestaffelt NOT VALID** | FK pro Tabelle: Backfill → NOT VALID → VALIDATE. |
| D-11 | **A — neue L2-Zelle** | `AndroidClientSystem` mit `REQ-L2-AND-001…006`. |
| D-12 | **B — aus TraceLinks generieren** | Test-Status/Coverage generiert, Guard gegen „Implemented + Missing". |
| D-13 | **A — vor GA** | Protokollierter NVDA/VoiceOver-Durchlauf vor GA. |
| D-14 | **einstellbarer, abschaltbarer Purge** | Purge läuft cron-/beat-mäßig, per Env ein- und ausschaltbar; Audit-Purge ebenso. |

---

## D-1 — RLS im Produktions-Deploy erzwingen?

**Finding:** `SEC-05`, `DB-02`. `RLS_AS_ENFORCED`/`RLS_PREAUTH_ENFORCED` sind
default `false`, `hard_enforced` ist `false`. Die DB-Schicht schützt im
Default-Deployment nichts; `DB-01` war der Beleg.

**Optionen**
- **A (Empfehlung):** In `deploy/` erzwingen (`RLS_AS_ENFORCED=true`,
  `RLS_PREAUTH_ENFORCED=true`, `hard_enforced=true`), vorher ein
  Staging-Rehearsal mit echten Daten und ein CI-Gate, das die Flags prüft.
- **B:** Gestaffelt: Flags in Staging an, Produktion nach einem Release;
  Risiko im Register, Gate bleibt.
- **C:** Permissiv lassen, Risiko dokumentiert akzeptieren.

**Auswirkung:** A schließt die Tenant-Isolation auf DB-Ebene, kann aber
Queries brechen, die heute ohne Tenant-Kontext laufen (die 7 „staged" Tabellen).
**Aufwand:** M. **Blockiert:** `SEC-05`, `DB-02`.

## D-2 — MFA für Staff/Admin verpflichtend?

**Finding:** `SEC-06`. `MFA_STAFF_ENFORCEMENT` default `optional`; ein
Admin-Login mit Passwort allein ist möglich.

**Optionen**
- **A (Empfehlung):** `required` in der Produktions-Compose, mit
  `mfa_enforce_cutover`-Dry-Run und Recovery-Codes vor dem Scharfschalten.
- **B:** `required` erst nach einem Enrollment-Fenster (z. B. 30 Tage
  Vorlauf, Login erlaubt, aber Banner + Deadline).
- **C:** `optional` bleiben (Risiko akzeptiert).

**Auswirkung:** Ohne zweiten Faktor bleibt der Admin-Takeover-Pfad offen
(kombiniert mit Webhook-SSRF, inzwischen gefixt). A kann Admins aussperren, die
noch kein TOTP haben. **Aufwand:** S. **Blockiert:** `SEC-06`.

## D-3 — Git-History wegen SEC-001 umschreiben?

**Finding:** `SEC-08`. Alte `.env`-Werte sind aus 41 Tags erreichbar (nicht von
`main`). Die Doku nennt den Eintrag zugleich „temporary" und „permanent".

**Optionen**
- **A (Empfehlung):** Kein Rewrite. Die historischen Secrets rotieren (falls
  irgendwo noch gültig), den Gitleaks-Eintrag eindeutig als **permanent +
  Review-Datum** dokumentieren.
- **B:** `git filter-repo` + Force-Push + Tag-Rewrite. Entfernt die Werte,
  bricht aber alle Forks/CI-Caches und ist irreversibel.
- **C:** Rewrite nur der Tags, History behalten (inkonsistent, nicht empfohlen).

**Auswirkung:** A ist ehrlich und nicht destruktiv; die Restexposition bleibt,
ist aber ohne gültige Secrets wertlos. **Aufwand:** S (A) / L (B).
**Blockiert:** `SEC-08`.

## D-4 — `requirements.lock`: regenerieren oder löschen?

**Finding:** `DEPENDENCIES-01`. Der Lock ist an 6 Stellen hinter
`requirements.txt`, wird von nichts gelesen und behauptet ein falsches
Base-Image.

**Optionen**
- **A (Empfehlung):** Im gepinnten `python:3.15-slim`-Image mit `pip-compile`
  regenerieren, den Header erhalten und einen generischen Floor-Guard
  (alle Pins ≥ `requirements.txt`) in CI aufnehmen.
- **B:** Datei löschen — ein Dokument, das niemand prüft, ist schlechter als
  keines.
- **C:** Manuell die 6 Versionen nachziehen (nicht reproduzierbar, abgelehnt).

**Auswirkung:** A stellt den einzigen CVE-Check gegen die transitive Closure
wieder her. **Aufwand:** S/M. **Blockiert:** `DEPENDENCIES-01`.

## D-5 — Node-Runtime vereinheitlichen?

**Finding:** `DEPENDENCIES-06`. Image baut auf Node 26, CI testet auf 22,
`@types/node` ist 26, kein `engines`.

**Optionen**
- **A (Empfehlung):** 22 LTS als einzige Runtime: `.nvmrc`, `engines` in
  `frontend/package.json`, CI liest `node-version-file`, Image auf 22.
- **B:** CI auf 26 heben (dann ist 26 die Zielversion, ältere LTS fallen weg).
- **C:** Beide belassen (CI prüft nicht, was ausgeliefert wird).

**Auswirkung:** A ist die konservative, supportete Variante. **Aufwand:** S.
**Blockiert:** `DEPENDENCIES-06`.

## D-6 — GHCR-Gate bei Registry-Ausfall

**Finding:** `DEVOPS-06`. `image_pin_registry.py --check` failt closed, auch
wenn die Registry nur unerreichbar ist; das blockiert jeden PR.

**Optionen**
- **A:** Fail-closed lassen (maximale Sicherheit, externe Verfügbarkeitskopplung).
- **B (Empfehlung):** In einen eigenen, nicht-required Job auslagern; bei
  „unerreichbar" auf die Offline-Record-Prüfung degradieren (Warnung), nur bei
  echtem **Mismatch** hart failen.
- **C:** Check ganz entfernen (abgelehnt).

**Auswirkung:** B entkoppelt Merge und Registry-Verfügbarkeit, ohne den
Mismatch-Schutz zu verlieren. **Aufwand:** M. **Blockiert:** `DEVOPS-06`.

## D-7 — `integrations/hermes-plugin` wieder einbeziehen?

**Finding:** `DEPENDENCIES-03`. Der Tree ist per Konstante aus Audit und
Dependabot ausgeschlossen und hat 3 high-Advisories (Dev-Tooling).

**Optionen**
- **A (Empfehlung):** In die Audit-Matrix und `dependabot.yml` aufnehmen
  (ein Eintrag), damit er nicht weiter verrottet.
- **B:** Ausnahme mit Ablaufdatum/Issue versehen.
- **C:** Tree aus dem Repo entfernen (falls er nicht mehr gebraucht wird).

**Auswirkung:** A ist minimalinvasiv. **Aufwand:** S. **Blockiert:**
`DEPENDENCIES-03`.

## D-8 — Performance-Programm: was zuerst?

**Findings:** `BE-01`, `BE-02`, `BE-08`, `BE-09`, `BE-10`, `BE-11`, `DB-08`.

**Optionen**
- **A:** Alles in einem Epic (L, mehrere Wochen).
- **B (Empfehlung):** Zuerst die Query-Fixes mit kleinem Risiko
  (`BE-10` saved_view, `BE-11` Status-Filter, `BE-02` Suche mit LIMIT), danach
  die strukturellen (`BE-01` Allocation, `BE-08/09` Import/Export asynchron) als
  eigenes Epic mit Benchmark.
- **C:** Akzeptieren, nur Limits dokumentieren.

**Auswirkung:** B liefert schnell Entlastung ohne Architekturumbau.
**Aufwand:** L gesamt. **Blockiert:** die genannten IDs.

## D-9 — Import-SCC abbauen?

**Finding:** `BE-17`. Zwei eingefrorene SCCs, die größere umfasst ~60
`application.*`-Module und wächst durch beitretende Module.

**Optionen**
- **A (Empfehlung):** Pro Quartal ein Modul lösen (Start:
  `tier_compute`/`tier_ladder_service`, dann `notification`↔`comment`);
  Allowlist-Einträge mit Ablaufdatum.
- **B:** Big-Bang-Refactor (riskant).
- **C:** Eingefroren lassen (Schuld bleibt).

**Auswirkung:** A ist planbar und risikofrei pro Schritt. **Aufwand:** L.
**Blockiert:** `BE-17`.

## D-10 — `workspace_id` als FK nachrüsten?

**Finding:** `DB-07`. Sieben Entitäten haben ein FK-loses `UUIDField`; keine
referentielle Integrität, keine Tenant-Bindung auf DB-Ebene.

**Optionen**
- **A (Empfehlung):** Gestaffelt pro Tabelle: Backfill, FK mit `NOT VALID`,
  dann `VALIDATE CONSTRAINT` (kein langer Lock).
- **B:** Alles in einer Migration (Lock-Risiko).
- **C:** Akzeptieren, nur App-seitig prüfen.

**Auswirkung:** A verhindert Orphan-Rows ohne Ausfall. **Aufwand:** M/L.
**Blockiert:** `DB-07`.

## D-11 — Android-Requirements anlegen?

**Finding:** `DOCS-SE-08`. 78 Kotlin-Dateien sind gemergt, aber es gibt keine
`REQ-L2-AND-*`; der Spec-Index sagt „nichts implementiert".

**Optionen**
- **A (Empfehlung):** Neue L2-Zelle `AndroidClientSystem` mit
  `REQ-L2-AND-001…006`, TraceLinks zu den Tests, Spec-Index/Plan auf
  „implemented".
- **B:** In `ReactFrontendSystem` einsortieren (vermischt Client und Server).
- **C:** Legacy-IDs `REQ-*` verwenden (bricht die Kaskade).

**Auswirkung:** A macht den jüngsten Client rückverfolgbar. **Aufwand:** M.
**Blockiert:** `DOCS-SE-08`.

## D-12 — SE-Test-Status und Coverage aus TraceLinks generieren?

**Findings:** `DOCS-SE-02`, `DOCS-SE-03`, `DOCS-SE-09`, `DOCS-SE-10`. Das
Inventar meldet 11 implementierte REQs als „Missing", „Covered" ist für
597/644 Zeilen unbelegt, L1-Architektur/Interface-Registry sind veraltet.

**Optionen**
- **A:** Manuell nachziehen (schnell, veraltet wieder).
- **B (Empfehlung):** `Test Status`/Coverage aus den `verifies`-TraceLinks +
  realen Testdateien generieren; einen Guard ergänzen, der
  „Implemented + Missing" gegen vorhandene Tests prüft; L1-Architektur als
  generierten Snapshot markieren.
- **C:** Felder entfernen und als „nicht gepflegt" deklarieren.

**Auswirkung:** B macht die Kaskade auditierbar. **Aufwand:** M/L.
**Blockiert:** die genannten IDs.

## D-13 — Manuelle Screenreader-Abnahme terminieren?

**Finding:** `A11Y-14`. PENDING seit 2026-11-16; axe ersetzt keine manuelle
Prüfung.

**Optionen**
- **A (Empfehlung):** Vor GA mit NVDA/VoiceOver + Tastatur einen protokollierten
  Durchlauf (Login, Tree, Graph, Dialoge, Toast, Mobile).
- **B:** Nur automatisiert bleiben, Restrisiko dokumentieren.
- **C:** Extern vergeben.

**Auswirkung:** A ist die einzige belastbare WCAG-2.2-AA-Aussage.
**Aufwand:** S/M (Prozess). **Blockiert:** `A11Y-14`.

## D-14 — Retention/Purge für Suggestions und Audit?

**Findings:** `DB-05`, `DB-04`. `Suggestion.expires_at` wird nirgends gepurged;
`audit_entry` ist unpartitioniert und der Purge hält `ACCESS EXCLUSIVE`.

**Optionen**
- **A (Empfehlung):** Täglicher Beat-Task `purge_expired_suggestions` +
  Index auf `expires_at`; Audit-Purge in Batches mit `SKIP LOCKED`, Persistenz
  in einer neuen partitionierten Tabelle.
- **B:** Nur Suggestions purgen, Audit manuell.
- **C:** Akzeptieren (Wachstum).

**Auswirkung:** A verhindert unbegrenztes Wachstum und lange Schreib-Locks.
**Aufwand:** M. **Blockiert:** `DB-05`, `DB-04`.

---

## Ohne Entscheidung sofort umsetzbar (zweite Runde)

Diese Findings sind mechanisch und werden ohne Rückfrage bearbeitet:

| ID | Finding | Aufwand |
|---|---|---|
| `DB-03` | Tree-Endpoint liefert leere `title`/`uid`/`status` | M |
| `DB-09` | Fehlender Index auf `as_domain_event_dlq` | S |
| `DOCS-SE-11` | `docs/superpowers`-Indizes driften | S |
| `DOCS-SE-13` | `open_adrs`-Aussagen in 10 ADRs falsch | S |
| `DOCS-SE-14` | 3 ADRs referenzieren nicht existierende REQs | S |
| `FE-09` | i18n-Ratchet: Menge statt Anzahl | S |
| `DEV-11` | `pages.yml` ohne `timeout-minutes` | S |
| `DEV-15` | Toter `github.event.release`-Kontext | S |
| `DEV-16` | `docker wait` ohne Timeout | S |
| `DEPENDENCIES-11` | `@typescript-eslint`-Versionsskew | S |
| `DEPENDENCIES-12` | `gunicorn` ohne Obergrenze | S |
| `DEPENDENCIES-13` | 5 moderate npm-Advisories (terser-Fix) | S |
| `BE-14` | SSE-`endpoint` wirbt für `?session_id=` | M |
| `BE-16` | Doppelte MCP-Credential-Validierung | S |

## Antwortvorlage

```
D-1: A
D-2: B
D-3: A
D-4: A
D-5: A
D-6: B
D-7: A
D-8: B
D-9: A
D-10: A
D-11: A
D-12: B
D-13: A
D-14: A
```
