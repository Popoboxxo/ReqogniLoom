---
type: STRATEGY
scope: attribut-matrix-3-stufen
status: draft
date: 2026-09-27
author_agent: se-migration
---
# Attribut-Matrix — alle Artefakte × alle Attribute × 3 Stufen

**Teil der** `attribut-umsetzungsspezifikation.md`
**Stufen:** S1 = `minimal`, S2 = `standard`, S3 = `extended`
**Legende:** `P` = Pflicht · `o` = optional/sichtbar · `-` = nicht vorhanden/ausgeblendet
**Träger:** `core` = echte Spalte · `ext` = `custom_fields` · `system` = systemisch, read-only · `link` = TraceLink · `widget` = strukturiertes Widget · `entity` = eigene Tabelle

> Neue/geänderte Einträge gegenüber heute sind mit **Neu** markiert. `uid` wird zum externen
> Import-Schlüssel (nicht mehr Nutzer-Attribut); die **einzige** Identität ist `id`.

> **ADR-005 (2026-09-27) — `Requirement.level`:** Das Attribut ist **abgeleitet und
> schreibgeschützt**. `level` wird bei **jeder** Hierarchieänderung aus dem Requirement-Baum
> neu berechnet (`traceability/audit/hierarchy.py::recompute_requirement_levels`, aus
> `decompose()`, dem `Artifact.parent_id`-Schreibpfad und TraceLink create/delete für
> `decomposes`/`derives-from`); der Service nimmt keinen `level`-Parameter mehr, REST und MCP
> lehnen einen gesendeten Wert mit einem Feld-Fehler ab. Konsequenz für diese Matrix: `level`
> ist in **keiner** Stufe `P` (Pflicht) — ein abgeleitetes Feld kann auf einem Create nicht
> *gefordert* werden, weil kein gültiger Payload es enthalten kann. Sichtbar bleibt es, weil
> `level == L4` der einzige L4-Filter der Audit-Regeln `TRACE-P5`, `ARCH-003` und `VERIF-P8`
> ist (`hierarchy.py` hat kein eigenes L4-Konzept). Die Wurzelkonvention: eine Requirement ohne
> Hierarchie-Eltern ist **L1**; ein Kind sitzt exakt eine Ebene tiefer. Details:
> `docs/se/ADR/ADR-005_requirement_level_abgeleitet.md`.

> **ADR-007 (2026-09-27) — die `link`-Zeilen sind keine Attribut-Pflicht, und `source` ist eine
> Konvention.** Zwei Dinge, die diese Matrix sonst falsch liest:
>
> 1. **Die `link`-Zeilen (`allocated-to`, `derives-from`, `verifies`) sind TraceLinks, keine
>    Definition-Attribute** — sie werden *nicht* in die Stufen-Maske als Attribut gesät, sondern
>    als Referenz-Widget angezeigt und als Link persistiert. Ihre "Pflicht" ist eine **Relation**,
>    und Relationen werden **am Baseline-Gate** durchgesetzt
>    (`application/baseline_facade.py:488` → `AuditService.blocking_findings`), nicht beim Create.
>    Das `P` in diesen Zeilen sagt daher *"ab Stufe 3 erwartet"* (Prüfpunkt), **nicht** *"Create
>    400 bei Fehlen"*. Dieses `P` als Create-Gate zu lesen ist der Fehler, der einmal teuer war
>    (Migration `0005_relax_requirement_create_required`).
> 2. **`source` (`Requirement`, Stufe 3) ist eine Coverage-Konvention, keine Regel.** Die Spalte
>    `P` bedeutet hier *"soll belegt sein"*, nicht *"wird erzwungen"*. Kein Writer im Code füllt
>    das Feld: die LLM-Ableitung mappt nur `rationale`, CSV- und ReqIF-Export lassen `source` weg.
>    Eine Regel dafür wäre eine Regel, die Nutzer formal erfüllen lernen. Bewusst **keine**
>    Registrierung in `traceability/audit/registry.py`, bewusst **kein** Enforcement-Code. Wer
>    Herkunft belegen will, trägt sie ein; wer sie nicht belegen kann, wird dafür nicht
>    blockiert. Details: `docs/se/ADR/ADR-007_se_regeln_am_baseline_gate.md`.

---

## 0. Querschnitts-Systemfelder (auf `Artifact`, gelten für alle 11 Typen)

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| id | Identifikation | text | **system** | o | o | o | UUID, `visible=false`, `reveal=click`, `copyable`, `mask=short` |
| owner | Attribution | actor | **system** | - | o | P | Kombi-Feld, `allow_external=true` |
| reporter | Attribution | actor | **system** | - | o | o | Kombi-Feld |
| priority | Klassifikation | enum | **core** | - | P | P | Skala `low/medium/high/critical` |
| status | Klassifikation | enum | **system** | P | P | P | Workflow (`editable=workflow`) |

---

## 1. Requirement

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| title | Identifikation | text | core | P | P | P | |
| description | Inhalt | textarea | core | o | P | P | |
| description_editor | Inhalt | widget | widget | o | o | o | markdown_tab_group |
| category | Klassifikation | text | core | o | o | o | |
| type | Klassifikation | enum | core | - | o | P | funktional/nicht-funktional/… |
| level | Klassifikation | enum | core | - | o | o | L1–L4, **abgeleitet & read-only** (ADR-005) |
| difficulty | Klassifikation | enum | ext | - | o | P | **Neu** |
| criticality | Klassifikation | enum | ext | - | o | P | **Neu**, low/medium/high/critical |
| acceptance_criteria | Verifikation | textarea | core | o | P | P | |
| verification_method | Verifikation | enum | core | - | P | P | |
| verification_status | Verifikation | enum | ext | - | o | P | **Neu** |
| validation_method | Verifikation | enum | ext | - | - | P | **Neu** |
| rationale | Attribution | textarea | ext | - | P | P | **Neu** (#871) |
| source | Attribution | text | ext | - | o | P | **Neu** (#871) — **Konvention, keine Regel** (ADR-007, s. u.) |
| complexity_fibonacci | Klassifikation | enum | ext | - | o | o | |
| change_reason | Änderung | textarea | core | - | o | P | |
| due_date | Planung | date | ext | - | o | o | **Neu** (#2330) |
| effort_hours | Planung | number | ext | - | o | o | **Neu** (#2330), Stunden |
| milestone_id | Planung | reference | ext | - | o | o | **Neu** (#2330), Milestone-ID |
| budget_eur | Planung | number | ext | - | o | o | **Neu** (#2330), EUR |
| sprint | Planung | text | ext | - | o | o | **Neu** (#2330), Freitext |
| allocated-to | Traceability | link | link | o | P | P | TraceLink |
| derives-from | Traceability | link | link | o | P | P | TraceLink |
| origin_link | Traceability | text | ext | - | o | P | **Neu** |
| mop_tpm_ref | Traceability | reference | entity | - | o | P | `Measure` (#393) |

---

## 2. StakeholderNeed

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| title | Identifikation | text | core | P | P | P | |
| description | Inhalt | textarea | core | o | P | P | |
| category | Klassifikation | text | core | o | o | o | |
| moscow_priority | Klassifikation | enum | ext | - | P | P | **Neu**: von Modellspalte nach extended gefaltet |
| stakeholder | Attribution | actor | ext | - | P | P | **Neu** (Rolle/Gruppe) |
| rationale | Attribution | textarea | ext | - | o | P | **Neu** |
| validation_criteria | Verifikation | textarea | ext | - | o | P | **Neu** |
| concern | Attribution | multi-enum | ext | - | - | P | **Neu** (ISO 42010) |
| effect_measure | Traceability | reference | entity | - | - | o | **Neu** (MOP) |
| derived-to | Traceability | link | link | o | P | P | TraceLink |

---

## 3. ArchitectureElement

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| title | Identifikation | text | core | P | P | P | |
| element_type | Klassifikation | enum | core | o | o | P | |
| description | Inhalt | textarea | core | o | P | P | |
| description_editor | Inhalt | widget | widget | o | o | o | |
| parent_id | Struktur | reference | core | o | P | P | |
| asil_level | Klassifikation | enum | core | - | o | P | |
| make_or_buy | Klassifikation | enum | core | - | o | P | |
| rationale | Attribution | textarea | ext | - | o | P | **Neu** (ISO 42010) |
| viewpoint | Klassifikation | enum | ext | - | - | P | **Neu** |
| technology | Klassifikation | text | ext | - | o | P | **Neu** |
| verification_method | Verifikation | enum | ext | - | o | P | **Neu** |
| performance_budget | Klassifikation | number | ext | - | - | P | **Neu** |
| interfaces | Traceability | link | link | o | P | P | über Icd |
| allocated-to | Traceability | link | link | o | P | P | TraceLink |

---

## 4. TestCase

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| title | Identifikation | text | core | P | P | P | |
| description | Inhalt | textarea | core | o | o | P | |
| steps | Inhalt | widget | widget | o | P | P | steps_editor |
| objective | Inhalt | textarea | ext | - | o | P | **Neu** |
| preconditions | Inhalt | textarea | ext | - | P | P | **Neu** |
| postconditions | Inhalt | textarea | ext | - | o | P | **Neu** |
| expected_result | Inhalt | textarea | ext | - | P | P | **Neu** |
| test_type | Klassifikation | enum | core | o | P | P | |
| test_level | Klassifikation | enum | ext | - | o | P | **Neu** |
| priority | Klassifikation | enum | core | - | P | P | generisch |
| test_data | Verifikation | textarea | ext | - | o | P | **Neu** |
| test_environment | Verifikation | textarea | ext | - | - | P | **Neu** |
| review_status | Attribution | enum | ext | - | o | P | **Neu** |
| verifies | Traceability | link | link | o | P | P | TraceLink |

---

## 5. Adr

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| title | Identifikation | text | core | P | P | P | |
| context | Inhalt | textarea | core | P | P | P | |
| decision | Inhalt | textarea | core | P | P | P | |
| consequences | Inhalt | textarea | core | o | P | P | |
| alternatives | Inhalt | textarea | ext | - | P | P | **Neu** (ISO 42010) |
| decision_drivers | Inhalt | multi-enum | ext | - | o | P | **Neu** |
| deciders | Attribution | actor | ext | - | o | P | **Neu**, `multiple=true` |
| decided_at | Attribution | date | ext | - | o | P | **Neu** |
| decision_record | Attribution | widget | widget | o | o | o | |
| supersedes | Traceability | reference | ext | - | o | P | **Neu** |
| affects | Traceability | link | link | - | o | P | **Neu** |

---

## 6. Risk

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| title | Identifikation | text | core | P | P | P | |
| description | Inhalt | textarea | core | o | P | P | |
| category | Klassifikation | enum | core | o | o | o | |
| probability | Klassifikation | enum | core | o | P | P | |
| impact | Klassifikation | enum | core | o | P | P | |
| detection | Klassifikation | enum | core | - | o | o | |
| risk_matrix | Klassifikation | widget | widget | - | o | P | risk_matrix_rpz |
| severity | Klassifikation | number | ext | - | o | P | **Neu**, `automation` (RPN) |
| risk_type | Klassifikation | enum | ext | - | o | P | **Neu** (Chance/Bedrohung) |
| residual_risk | Klassifikation | enum | ext | - | o | P | **Neu** |
| response_strategy | Attribution | enum | ext | - | o | P | **Neu** (avoid/reduce/transfer/accept) |
| mitigation_strategy | Attribution | textarea | core | o | P | P | |
| review_cycle | Attribution | date | ext | - | o | P | **Neu** |
| affects | Traceability | link | link | - | o | P | **Neu** |

> `owner`/`owner_user_id` gehen in das Systemfeld `owner` (Abschnitt 0) über; Legacy-Freitext wird per AWMS migriert.

---

## 7. Issue

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| title | Identifikation | text | core | P | P | P | |
| description | Inhalt | textarea | core | o | P | P | |
| category | Klassifikation | enum | core | o | o | o | |
| severity | Klassifikation | enum | core | o | P | P | |
| priority | Klassifikation | enum | core | - | P | P | generisch |
| due_date | Attribution | date | core | - | o | P | |
| tag_list | Attribution | widget | widget | - | o | o | tag_input |
| assignee | Attribution | actor | ext | - | o | P | **Neu** (aus `assignee_id`), Kombi-Feld |
| resolution | Inhalt | textarea | ext | - | o | P | **Neu** |
| root_cause | Inhalt | textarea | ext | - | o | P | **Neu** |
| affects | Traceability | link | link | - | o | P | **Neu** |

---

## 8. Goal

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| title | Identifikation | text | core | P | P | P | |
| description | Inhalt | textarea | core | o | P | P | |
| priority | Klassifikation | enum | core | - | P | P | generisch |
| timeframe | Attribution | date | ext | - | o | P | **Neu** |
| measure_name | Klassifikation | text | ext | - | o | P | **Interim** bis `Measure` |
| target_value | Klassifikation | number | ext | - | o | P | **Interim** |
| unit | Klassifikation | text | ext | - | o | P | **Interim** |
| threshold | Klassifikation | number | ext | - | o | P | **Interim** |
| measure | Traceability | reference | entity | - | - | P | **`Measure`-Entität (#393)** |
| parent_goal | Traceability | reference | ext | - | o | P | **Neu** |
| addresses | Traceability | link | link | - | o | P | **Neu** |

---

## 9. Icd

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| name | Identifikation | text | core | P | P | P | |
| source_element_id | Struktur | reference | core | P | P | P | |
| target_element_id | Struktur | reference | core | P | P | P | |
| direction | Klassifikation | enum | core | P | P | P | |
| interface_type | Klassifikation | enum | core | P | P | P | |
| semantic_description | Inhalt | textarea | core | o | P | P | |
| data_elements | Inhalt | textarea | ext | - | P | P | **Neu** (Payload/Struktur) |
| protocol | Klassifikation | text | ext | - | o | P | **Neu** |
| version | Klassifikation | text | ext | - | o | P | **Neu** |
| timing | Klassifikation | text | ext | - | - | P | **Neu** |
| safety_classification | Klassifikation | enum | ext | - | - | P | **Neu** |

> Icd erhält als einziger Typ, der bisher **keinerlei** Attribut-Anbindung hat, sowohl REST- als auch die neue `icd.*`-MCP-Gruppe.

---

## 10. GlossaryTerm

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| term | Identifikation | text | core | P | P | P | |
| definition | Inhalt | textarea | core | P | P | P | |
| abbreviation | Identifikation | text | core | o | o | o | |
| synonyms | Inhalt | multi-enum | ext | - | o | o | **Neu** |
| source | Attribution | text | ext | - | o | P | **Neu** |
| owner | Attribution | actor | system | - | o | P | Systemfeld |

---

## 11. ChangeRequest

| Attribut | Gruppe | Typ | Träger | S1 | S2 | S3 | Hinweis |
|---|---|---|---|---|---|---|---|
| title | Identifikation | text | core | P | P | P | |
| description | Inhalt | textarea | core | P | P | P | |
| impact_assessment | Inhalt | textarea | core | o | P | P | |
| change_reason | Änderung | textarea | core | o | P | P | |
| change_class | Klassifikation | enum | ext | - | P | P | **Neu** (Major/Minor) |
| affected_artifacts | Traceability | link | link | - | P | P | **Neu** |
| ccb_decision | Änderung | enum | ext | - | P | P | **Neu** |
| decided_at | Attribution | date | ext | - | o | P | **Neu** |
| target_baseline | Traceability | reference | ext | - | o | P | **Neu** |
| verification_of_change | Verifikation | textarea | ext | - | - | P | **Neu** |

> `requestor_id` → Systemfeld `reporter`; `assigned_reviewer_id` → `assignee` (actor). Beide Legacy-UUIDs werden per AWMS auf `Actor` migriert.

---

## 12. Nicht-Attribut-Träger (Abgrenzung)

| Anforderung | Träger | Quelle |
|---|---|---|
| Zeitreihen MOP/TPM | `Measure`-Entität | #393 |
| Personen intern/extern | `Actor`-Entität | diese Spec, Abschnitt 4 |
| Semantische Ketten | `TraceLink` | 11 built-in Link-Typen |
| Strukturierte Werte | Widget-Registry | `schema.py` `WIDGET_KEYS` |
