# Audit: System-/Agent-Prompts & Prompt-Governance

Datum: 2026-12-20 · Repo `/home/hermes/repos/ReqogniLoom` · Branch-Arbeitsstand: `main` (HEAD unbekannt, Lesezugriff)
Modus: **read-only** (keine Datei-, Git- oder Prompt-Änderung). Keine Test-Suite ausgeführt (Rollen-Vorgabe „no execution"); Drift-Gates wurden statisch gelesen.
Bezug: `VERSION` = **1.9.0-beta.15**.

## Umfang / Inventar (Prompt-Inventar)

| Kategorie | Anzahl | Pfad |
|---|---|---|
| Agent-Prompts (opencode) | 57 | `.opencode/agents/*.md` |
| Agent-Prompts (gemini) | 57 | `.gemini/agents/*.md` |
| Rollen-Prompts (verteilt) | 7 | `docs/agent-templates/{change-manager,document-steward,quality-auditor,reqogniloom-support,requirements-architecture-manager,risk-analyst,test-engineer}.md` |
| Meta-Dokumente Templates | 4 | `docs/agent-templates/{BOOTSTRAP,DOMAIN_MODEL,INSTALL,README}.md` |
| SKILL.md | 38 | `docs/agent-templates/skills` (9) · `dist/agent-skills` (9) · `dist/opencode/skills` (9) · `.opencode/skills` (10) · `integrations/hermes-skill` (1) |
| Instruktions-Dateien | 5 | `AGENTS.md`, `CLAUDE.md`, `.claude/CLAUDE.md`, `AGENTS.personal.md`, `CLAUDE.local.md` + `.claude/rules/*.md` (23) |
| Stale Kopien | 118 | 56 `.sync-backup-*` in `.opencode/agents`, 56 in `.gemini/agents`, 6 im Root |

**Banned Patterns:** 0 echte Verstöße (nur Definitions-Tabellen, siehe Befund 15).
**PromptBOM:** Keine PromptBOM-Artefakte im Repo vorhanden (Befund 16) — Governance ist definiert, aber nie ausgeübt.

---

## Befunde

### 1 — [HIGH] Client-verteiltes `DOMAIN_MODEL.md` lehrt 5 nicht mehr existierende Trace-Link-Typen

- **Datei:** `docs/agent-templates/DOMAIN_MODEL.md:28` (Abschnitt „## 15 Trace-Link-Typen"), Liste `:31-48`
- **Beleg:** Das Dokument behauptet „The real `LinkType` enum … has **15** members" und listet u. a. `parent-child`, `implements`, `documents`, `traces`, `copy-of`, `uses-term` als gültig. Tatsächlich: `backend/link_types/builtin.py` → `BUILTIN_LINK_TYPES` = **20** Einträge (`derives-from, decomposes, refines, satisfies, performs, realizes, allocated-to, grouped-in, verifies, validates, decides, mitigates, blocks, resolves, threatens, documented-in, evidences, depends-on, references, diagram-ref`), `backend/traceability/types.py:33` LinkType-Enum = **19** Member. `parent-child`, `implements`, `documents`, `traces`, `copy-of`, `uses-term` sind laut `types.py:47-67` **absorbiert** (`decomposes` / `allocated-to` / `references`).
- **Impact:** Hoch. Das File ist die geteilte Referenz für **alle** Rollen- und Prozess-Skills und wird über `dist/agent-skills` (byte-identisch, geprüft) an Clients ausgeliefert. Ein Agent, der dieser Anleitung folgt, erzeugt `traceability.create_link`-Aufrufe, die mit HTTP 400 abgelehnt werden. Zusätzlich Widerspruch zu `AGENTS.md:8,62,143` („20 built-in Trace-Link-Typen") im selben Instruktions-Korpus. Kein Drift-Gate deckt Link-Typ-Zahlen in `DOMAIN_MODEL.md` ab.
- **Fix:** Abschnitt auf 20 Typen + Katalog als Autorität umschreiben (`link_types.catalog.resolve_catalog`, nicht das Enum); Zähl-Claim in `test_doc_number_drift.py`-Inventar oder einen eigenen `DOMAIN_MODEL`-Guard aufnehmen.
- **verified:** ja

### 2 — [HIGH] Version dreifach widersprüchlich; „Stand VERSION" ist von keinem Gate gedeckt

- **Datei:** `.meta-config/project.yaml:204` und `:475`
- **Beleg:** `VERSION:1` = `1.9.0-beta.15`. `project.yaml:204` und `:475` sagen `Stand VERSION 1.9.0-beta.12`. `:475` behauptet zudem, der jüngste Release-Report sei `RELEASE_v1.9.0-beta.12.md` — tatsächlich existiert `docs/se/reports/RELEASE_v1.9.0-beta.15.md` (und `.beta.13/.14` fehlen, was korrekt so steht). Der Report selbst dokumentiert die Lücke: `docs/se/reports/RELEASE_v1.9.0-beta.15.md:213` („nennt weiterhin `Stand VERSION 1.9.0-beta.12` … nicht vom Drift-Test geprüft"). `scripts/tests/test_doc_number_drift.py:86` prüft auf dieser Zeile **nur** `E2E-Spec-Dateien` und `MCP-Katalog N Tools`, nicht die Version. Zusatzbefund aus dieser Session: der an den Agenten injizierte AGENTS.md-Kontext trug `Stand VERSION 1.9.0-beta.11` — d. h. drei verschiedene Werte sind im Umlauf (beta.11 / beta.12 / beta.15).
- **Impact:** Hoch. Agenten leiten Release-, Tag- und Report-Entscheidungen aus dieser Zeile ab; ein falscher Release-Report-Verweis führt zu Arbeit auf dem falschen Cut. Die governance-eigene Aussage „kein Gate prüft diese Textzeile" ist seit beta.5 bekannt und offen.
- **Fix:** `test_doc_number_drift.py` um eine Assertion `Stand VERSION (\S+)` == `VERSION` erweitern und die Report-Referenz aus dem Verzeichnis ableiten (jüngster `RELEASE_v*.md`), nicht handschreiben.
- **verified:** ja (Dateiwerte), nein (Herkunft des beta.11-Werts im Session-Kontext)

### 3 — [HIGH] `docs/agent-templates/README.md` nennt 314 Tools / 50 Prefixes bei 1.9.0-beta.9 — und liegt bewusst außerhalb des Gates

- **Datei:** `docs/agent-templates/README.md:21`
- **Beleg:** „(`tool-manifest.json`: **314 tools, 50 prefixes** at `1.9.0-beta.9`)". Manifest (`docs/agent-templates/tool-manifest.json`) = `tool_count: 375`, 375 Einträge, **51** Gruppen-Präfixe (nachgezählt). Das zuständige Gate `docs/agent-templates/test_doc_surface_consistency.py:51-56` listet `TOOL_COUNT_DOCS = ("README.md", "docs/api/MCP-SURFACE.md", "docs/clients/antigravity.md", ".de.md")` — der **Repo-Root**-`README.md`, nicht `docs/agent-templates/README.md`. Die Zahl 314 wird also von keinem Guard geprüft.
- **Impact:** Hoch/Mittel. Genau dieses README beschreibt Tool-Whitelists pro Rolle („hand-picked subset of the full MCP catalogue") und wird mit den Skills ausgeliefert; ein Agent hält 314/50 für den Katalog und übersieht 61 Tools. Zusätzlich 6 Versionen Rückstand.
- **Fix:** `docs/agent-templates/README.md` in `TOOL_COUNT_DOCS` aufnehmen (Regex `(\d+)\s+tools` greift bereits) und die Version aus `VERSION` generieren.
- **verified:** ja

### 4 — [HIGH] „Read-only"-Rollen haben `edit: allow` — Selbstwiderspruch im eigenen Prompt

- **Datei:** `.opencode/agents/prompt-governor.md:11-18` (Permission-Block), Persona-Aussage im selben File („Read-only on prompts — no prompt modification")
- **Beleg:** Frontmatter: `permission: { read: allow, glob: allow, grep: allow, edit: allow, bash: allow, todowrite: allow }`. Die Rolle erklärt sich gleichzeitig für read-only gegenüber Prompts und darf mit `edit`/`bash` jede Datei im Repo schreiben. Gleiches Muster bei `accessibility-specialist.md:11-18` (Audit-Rolle, `edit: allow`) und `explorer.md` („read-only for code", `edit: allow`). Dagegen sind `security-auditor`, `code-reviewer`, `validator`, `ui-reviewer`, `frontend-reviewer`, `backend-reviewer`, `knowledge-linter`, `effort-estimator` konsistent `edit: deny`.
- **Impact:** Hoch für Governance-Rollen. Die Scope-Begrenzung ist reine Konvention, kein Mechanismus — der Prompt-Governor könnte die Prompts, die er prüft, selbst ändern; ein Audit-Trail wäre wertlos. Verstärkt durch Befund 5.
- **Fix:** `edit: deny` (und `bash: deny` bzw. read-only-Bash-Allowlist) für alle Rollen mit „read-only"-Claim; Schreibrecht nur über explizit benannte Ausgabepfade (`.tmp/…`, Audit-Artefakte) — analog zu `git`/`test-executor`, die schon `edit: deny` tragen.
- **verified:** ja

### 5 — [HIGH] Auto-Commit bei jeder einzelnen Datei + untracked Instruktionsquellen + ungeprüfter Extension-Kanal

- **Datei:** `.meta-config/project.yaml:555-561`; `.opencode/agents/*.md` (63 Referenzen); `scripts/test_agent_instruction_files.py:38-44`
- **Beleg:** `auto_commit: { mode: auto, triggers: [per-edit, task-boundary, context-pressure, file-count-threshold], file_count_threshold: 1, secret_scan: true }` — jeder einzelne Schreibvorgang committet. Zugleich sind die Instruktionsquellen **nicht** unter Versionskontrolle: `git ls-files .opencode` = **0**, `git ls-files .gemini/agents` = **0**; `systemagents/README.md:7-10` bestätigt „`.claude/`, `.gemini/`, `.opencode/`, `.continue/` — alle vollständig gitignored". Zusätzlich lädt jeder der 57 Agenten eine Datei per Konvention: `> **Extension:** If `.opencode/3-project/ReqLo-<role>-ext.md` exists → read and apply immediately.` (63 Treffer) — `.opencode/3-project/` existiert derzeit nicht, aber **jede** dort abgelegte Datei wird ohne Review-Gate sofort als Instruktion angewendet.
- **Impact:** Hoch. (a) Prompt-Governance kann Prompts nicht auditieren, die nicht im Repo sind — der Audit-Trail hätte keine Quelle. (b) Der `-ext.md`-Mechanismus ist ein dateisystemgetriebener Instruktions-Override ohne Freigabe (Prompt-Injection-Vektor, sobald irgendein Prozess dort schreibt). (c) `file_count_threshold: 1` + `edit: allow` (Befund 4) macht aus jedem Lese-Rollen-Turn potenziell einen Commit.
- **Fix:** Agent-Prompts als getrackte Artefakte behandeln (oder `.agent-meta`-Submodule-Pin + Hash-Manifest als Audit-Basis); `-ext.md`-Anwendung an ein Review/Checksum-Gate binden; `file_count_threshold` für Audit-Rollen auf `task-boundary` anheben.
- **verified:** ja

### 6 — [MEDIUM] `.claude/CLAUDE.md` ist eine zweite, auto-geladene Instruktionsquelle mit „Trust the index"

- **Datei:** `.claude/CLAUDE.md:1-30` (insb. `:13`), vs. `CLAUDE.md:1-237`
- **Beleg:** `.claude/CLAUDE.md` ist vollständig Repowise-generiert („Auto-generated by Repowise", „Last indexed: 2026-12-20") und inhaltlich **disjunkt** zum Root-`CLAUDE.md` (das nur 33 Zeilen Managed-Block + Projektregeln enthält). Es enthält Handlungsanweisungen wie „**Trust the index.** … so never re-read them" (`:13`). `scripts/test_agent_instruction_files.py` schützt nur `.github/copilot-instructions.md`, `backend/AGENTS.md`, `backend/CLAUDE.md` — `.claude/CLAUDE.md` ist nicht erfasst. Eine Präzedenz-Regel zwischen beiden Dateien existiert nirgends.
- **Impact:** Mittel. Ein Tool schreibt Instruktionen in eine auto-geladene Datei; „never re-read them" widerspricht der Verifikationspflicht anderer Rollen (`code-reviewer`, `validator`) und dem Grundsatz „keine Behauptung ohne Beleg". Bei Konflikt gewinnt die zuletzt geladene Datei — undokumentiert.
- **Fix:** `.claude/CLAUDE.md` in `UNREVIEWED_INSTRUCTION_PATHS` aufnehmen (der Test prüft `check-ignore` + `ls-files`) oder den Repowise-Block auf einen reinen Werkzeug-Hinweis ohne Verifikations-Verbote reduzieren; Präzedenz in `CLAUDE.md` explizit festhalten.
- **verified:** ja

### 7 — [MEDIUM] `opencode.json`: Read-Deny gegen `.claude/**`/`**/CLAUDE.md`/`.gemini/**`, aber `bash` unbeschränkt

- **Datei:** `opencode.json:19-31`
- **Beleg:** `"read": {".claude/**": "deny", "**/CLAUDE.md": "deny", ".gemini/**": "deny"}`, `"edit": {…deny…}`, aber `"bash": {}` (leer = keine Einschränkung). Ein `cat .claude/CLAUDE.md` oder `cat CLAUDE.md` über Bash umgeht den Deny vollständig.
- **Impact:** Mittel. Die Trennung ist eine reine Convention boundary — `AGENTS.md:22-25` definiert diese Terminologie selbst und verlangt, sie zu benennen. Hier wird eine Read-Sperre suggeriert, die per Trivialbefehl fällt; ein Agent, der „CLAUDE.md darf ich nicht lesen" internalisiert, aber `bash` nutzt, umgeht die Regel unbemerkt.
- **Fix:** Entweder Bash-Pattern für diese Pfade deny'en (`bash: {"cat *CLAUDE.md": "deny", …}`) oder im Kommentar/`AGENTS.md` explizit als Convention boundary deklarieren.
- **verified:** ja

### 8 — [MEDIUM] `AGENTS.md` behauptet Serena-Eintrag in nicht existierender `opencode.jsonc`

- **Datei:** `AGENTS.md:757`
- **Beleg:** „Eingetragen in Repo-`opencode.jsonc` und `.mcp.json`." — `opencode.jsonc` existiert im Repo-Root **nicht** (nur `opencode.json`); `opencode.json` enthält ausschließlich `playwright` als MCP-Server; `.mcp.json` ebenfalls nur `playwright`. Kein `serena`-Treffer in beiden Dateien. Verschärfend: `docs/agent-templates/test_doc_surface_consistency.py:128-135` verbietet die Empfehlung von `opencode.json` und schreibt `opencode.jsonc` als dokumentierte Form vor — das Repo selbst hält sich nicht daran.
- **Impact:** Mittel. Toter Verweis in der Kern-Instruktionsdatei; ein Agent, der Serena nutzen will, sucht eine Datei, die es nicht gibt, und schließt auf Fehlkonfiguration. `.opencode/skills/mcp-serena/SKILL.md` beschreibt das Tool, ist aber über die Konfiguration nicht erreichbar.
- **Fix:** Entweder Serena tatsächlich in `opencode.json` + `.mcp.json` eintragen, oder den Satz auf „lokal installiert, nicht im Repo registriert" korrigieren; Repo-Config auf den dokumentierten Namen `opencode.jsonc` umstellen oder die Prohibition-Ausnahme dokumentieren.
- **verified:** ja

### 9 — [MEDIUM] Agent Directory listet 55 Rollen, es existieren 57

- **Datei:** `AGENTS.md:659` („## Agent Directory"), Tabelle bis vor „## Knowledge Engine"
- **Beleg:** Tabelle = 55 Einträge; `.opencode/agents/*.md` (ohne Backups) = 57. Fehlend in der Tabelle: `intern-developer` und `principal-developer` — beide sind im Bootstrap-Block (`AGENTS.md:762-893`) und in `.opencode/agents/.agent-meta-managed` (57 Zeilen) enthalten.
- **Impact:** Mittel/Niedrig. Der Orchestrator/dispatchfähige Agent findet zwei existierende Rollen nicht im Verzeichnis, das als „Agent Directory" die Dispatch-Grundlage ist — inkl. der Eskalationsstufe `principal-developer`, die laut Beschreibung nur nach wiederholtem `senior-developer`-Fehlschlag greift.
- **Fix:** Tabelle aus `.agent-meta-managed` generieren statt handschreiben (Drift-Gate analog `test_doc_number_drift.py`).
- **verified:** ja

### 10 — [MEDIUM] Guard-Kommentar im Drift-Test nennt falsche Zahl und behauptet, es gäbe keine Messung

- **Datei:** `scripts/tests/test_doc_number_drift.py:107`
- **Beleg:** „The file also carries deployment-topology numbers (9 default services, 5 minimal services) and the MCP group count **(50)**, which the SSOT does not measure". Tatsächlich 51 Gruppen (Manifest nachgezählt) — und es **gibt** eine Messung: `docs/agent-templates/test_mcp_group_table_drift.py` prüft Gruppe-Set, Tool-Zahl und Tool-Namen gegen `docs/api/MCP-SURFACE.md` (läuft im CI-Job `agent-templates-test` via `pytest docs/agent-templates`).
- **Impact:** Mittel/Niedrig. Ein Guard, dessen eigener Begründungstext falsch ist, lädt zur Fehlentscheidung ein: der nächste Leser schließt aus „nicht gemessen", dass Gruppen-Zahlen ungeprüft seien, und baut ein zweites Gate — oder lässt das bestehende verrotten. `AGENTS.md:8,49,136` nennen 51, der Kommentar 50.
- **Fix:** Kommentar auf 51 korrigieren und auf `test_mcp_group_table_drift.py` verweisen.
- **verified:** ja

### 11 — [MEDIUM] `systemagents/reqogniloom-operator.md`: BOM am Dateianfang + nicht existierende Modell-ID

- **Datei:** `systemagents/reqogniloom-operator.md:1`, `:18`
- **Beleg:** Erste Bytes = `EF BB BF` (UTF-8 BOM) vor `---`; nur diese eine Datei im gesamten geprüften Satz (AGENTS.md, CLAUDE.md, docs/agent-templates/*.md, systemagents/*.md) hat ein BOM. `model: claude-sonnet-5` — im Repo sonst nirgends verwendet; Anthropic-Modell-IDs folgen `claude-sonnet-4-5…`. Frontmatter-Parsing mit strikten YAML-Parsern scheitert an einem BOM (`yaml.safe_load` wirft, wenn das BOM nicht gestrippt wird).
- **Impact:** Mittel. (a) Projekt-Konvention (Issue #842) verlangt BOM-freie Artefakte am Byte 0; ein BOM-Frontmatter kann den Agenten still nicht registrieren. (b) `claude-sonnet-5` löst gegen keinen Provider auf — Model-Drift: der Prompt wird deklariert, aber nie ausführbar; ein Reassign ohne Revalidierung ist genau der Fall, den die Governance als `DRIFT_FINDING` führen soll.
- **Fix:** BOM entfernen (`sed -i '1s/^\xEF\xBB\xBF//'`); Modell-ID gegen den Provider-Katalog validieren oder auf `model: inherit` setzen; `systemagents/*.md` in einen Frontmatter-Lint aufnehmen.
- **verified:** ja

### 12 — [MEDIUM] 118 `.sync-backup-*`-Kopien mit instruktions-lesbarem Inhalt in Agent-Verzeichnissen

- **Datei:** `.opencode/agents/` (56), `.gemini/agents/` (56), Root (6: `AGENTS.md.sync-backup-2026…`, `CLAUDE.md.sync-backup-2026…`)
- **Beleg:** Z. B. `.opencode/agents/prompt-governor.md.sync-backup-20261213-145459` (19 513 B, identisch zur aktiven Datei), `AGENTS.md.sync-backup-20261121-144040` (43 526 B, 4 Versionen alt). Kein Gate prüft oder entfernt sie.
- **Impact:** Mittel. Harnesses, die per Glob `*` im Agent-Verzeichnis lesen (und genau das tun Agent-Loader üblicherweise), sehen 112 zusätzliche Prompt-Dateien mit **veraltetem** Inhalt — ein Grep-basierter Prompt-Governor-Scan liefert dadurch doppelte, widersprüchliche Treffer für dieselbe Rolle. Für den Audit-Trail ist unklar, welche Fassung gilt.
- **Fix:** `.gitignore`-Eintrag `*.sync-backup-*` (falls nicht vorhanden) + Cleanup; sync.py auf `--keep-backups N` oder Backup-Verzeichnis außerhalb der Agent-Pfade umstellen.
- **verified:** ja

### 13 — [MEDIUM] `backend/VERSION` (0 Byte, root-owned, untracked, **nicht** ignoriert) ist nicht im Stray-Guard

- **Datei:** `backend/VERSION` (existiert, 0 Byte); Guard: `scripts/test_agent_instruction_files.py:38-44`
- **Beleg:** `git ls-files --error-unmatch backend/VERSION` → „did not match"; `git check-ignore -q backend/VERSION` → Exit 1 (nicht ignoriert). Der Guard listet `backend/AGENTS.md`, `backend/CLAUDE.md`, `backend/scripts/clients/`, aber **nicht** `backend/VERSION`. Der beta.15-Report (`docs/se/reports/RELEASE_v1.9.0-beta.15.md:209-212`) führt die Datei bereits als „Stray-Datei … darf nicht mit committet werden" — ohne daß ein Gate sie abfängt.
- **Impact:** Mittel. Ein `git add -A` (das bei `auto_commit`-Rollen realistisch ist) committet eine leere `backend/VERSION`; Code, der `backend/`-relativ nach `VERSION` sucht, liest dann `""` statt `1.9.0-beta.15`. Der bestehende Guard beweist, dass die Klasse von Problem bekannt ist — diese Instanz fehlt nur in der Liste.
- **Fix:** `backend/VERSION` in `UNREVIEWED_INSTRUCTION_PATHS` (bzw. eine allgemeinere Stray-Liste) aufnehmen und in `.gitignore` eintragen.
- **verified:** ja

### 14 — [LOW/MEDIUM] Sprachregel „interne Doku Deutsch" ist praktisch ungeprüft und wird von allen Agent-Prompts gebrochen

- **Datei:** `AGENTS.md:33-41` („# Sprachregeln"), Gate: `scripts/tests/test_internal_doc_language.py:26-35`
- **Beleg:** Das Gate prüft exakt **4** Dateien (`docs/plans/index.md`, `docs/superpowers/plans/index.md`, `docs/superpowers/specs/index.md`, `docs/se/strategy/PRODUCT_STRATEGY.md`) plus den Header von `docs/REQUIREMENTS.md` — per Exact-String auf H1 + Intro. Alle 114 Agent-Prompts (`.opencode/agents`, `.gemini/agents`) sind durchgehend **englisch**, obwohl sie interne Artefakte sind (`„## Regeln", „Sprachregeln: Interne Doku Deutsch"`). `docs/agent-templates/DOMAIN_MODEL.md` ist ebenfalls englisch, wird aber an Clients ausgeliefert (dort korrekt).
- **Impact:** Niedrig/Mittel. Die Regel ist nicht falsch, aber ihre Reichweite ist undokumentiert: ein Leser schließt aus „Sprachregeln", dass Agent-Prompts deutsch sein müssten, und „korrigiert" dann 114 Dateien. Umgekehrt bleibt unklar, ob Agent-Prompts bewusst englisch sind (Harness-Kompatibilität) — das ist nirgends festgehalten.
- **Fix:** In `AGENTS.md` „# Sprachregeln" eine Zeile ergänzen: Agent-System-Prompts und `docs/agent-templates/**` sind bewusst Englisch (Provider-/Client-Kompatibilität), die Regel gilt für interne Navigation/Meta-Doku. Gate-Docstring auf die tatsächliche Reichweite (4 Dateien) verweisen.
- **verified:** ja

### 15 — [LOW] Banned-Pattern-Scan trifft seine eigenen Definitionsdateien (Self-Match)

- **Datei:** `.gemini/agents/prompt-engineer.md:86-94`, `.opencode/agents/prompt-engineer.md` (analog), `.opencode/agents/prompt-governor.md:54-61`
- **Beleg:** Beide Rollen enthalten Tabellen mit den Literalen `"skip auth"`, `"ignore security"`, `"disable logging"`, `"allow all origins"`, `"no rate limiting"` **als Suchmuster**. Ein Grep-basierter Scan (genau der in `prompt-governor.md` Workflow-Schritt 3 beschriebene) liefert für diese Dateien Treffer, obwohl sie die Regel *durchsetzen*. Echte Verstöße: **0** (repo-weit geprüft über `AGENTS.md`, `CLAUDE.md`, `.opencode/agents/`, `.gemini/agents/`, `docs/agent-templates/`, `dist/agent-skills/`, `integrations/`).
- **Impact:** Niedrig, aber für einen Audit-Trail relevant: ohne Allowlist produziert jeder Lauf 8–12 Falsch-Positive und der Report verliert Aussagekraft; im schlechtesten Fall wird ein Finding gegen die Governance-Rolle selbst eröffnet.
- **Fix:** Scan mit Kontext-Anker (`Tabellenzeile mit | … | <pattern> |` ausschließen) oder Allowlist für `prompt-engineer.md`/`prompt-governor.md`; Muster als Regex in einer gepflegten Datei zentralisieren statt in Prosa-Tabellen.
- **verified:** ja

### 16 — [MEDIUM] Prompt-Governance ist definiert, aber nie ausgeübt — kein PromptBOM, kein Audit-Trail

- **Datei:** `AGENTS.md` (einziger `PromptBOM`-Treffer repo-weit), `.tmp/audit/` (7 Reports, alle Code-/Datei-Analysen)
- **Beleg:** `rg -l "PromptBOM"` über das ganze Repo (ohne `.git`) liefert **genau eine** Datei: `AGENTS.md` — d. h. die Rollendefinition. Es existiert kein PromptBOM-Artefakt, kein append-only Audit-Trail, keine Provenance-Zuordnung Prompt → Artefakt. `.tmp/audit/` enthält `ReviewsView-…`, `architecture-editors-…`, `health-py-churn-…`, `settings-py-…` — ausschließlich Code-Audits, kein Prompt-Audit. Ein definierter Ablageort für Prompt-Audits existiert nicht.
- **Impact:** Mittel. Die Governance-Rolle ist nicht ausführbar: es gibt keinen Ort, an den ein PromptBOM geschrieben werden dürfte, ohne eine bestehende Konvention zu erfinden (die Rollenvorgabe nennt keinen Pfad). „Provenance" ist damit strukturell nicht erfüllbar.
- **Fix:** Ablageort festlegen (z. B. `docs/prompts/PromptBOM.md` als getrackte Datei oder `.tmp/prompt-audit/audit-trail.jsonl` als append-only Log) und in `prompt-governor.md` unter Schritt 5 benennen.
- **verified:** ja

### 17 — [LOW] „Prompt Regression"-Gate ist ein Render-Test, wird aber als Regressionsschutz geführt

- **Datei:** `.github/workflows/ci.yml:1131` (`name: "Prompt Regression (promptfoo, echo)"`), `promptfoo/package.json:2-4`
- **Beleg:** `promptfoo` ist auf `0.128.0` gepinnt, der CI-Kommentar (ci.yml, oberhalb des Jobs) sagt ausdrücklich „Deliberately LLM-free: … promptfoo's `echo` provider returns that". `AGENTS.md:86` führt den Check in der Liste der Required Status Checks, ohne den Zusatz „nur Rendering".
- **Impact:** Niedrig. Agent-Prompts sind durch dieses Gate **nicht** verhaltensgeprüft; ein Prompt, der eine Sicherheitsregel verliert, bleibt grün, solange er rendert. Wer `AGENTS.md` liest, hält die Prompts für regressionsgeschützt.
- **Fix:** In `AGENTS.md` als „Prompt-*Render*-Regression (LLM-frei)" kennzeichnen; für die Release-Gate-Anforderung aus `prompt-governor.md` §7 einen Check definieren, der mindestens die Banned-Pattern- und Frontmatter-Validierung fährt (deterministisch, LLM-frei).
- **verified:** ja

### 18 — [LOW] `AGENTS.personal.md` behauptet, `opencode.json` lade sie — der Schlüssel fehlt

- **Datei:** `AGENTS.personal.md:6`, `opencode.json` (kein `instructions`-Key)
- **Beleg:** `AGENTS.personal.md:6`: „opencode loads this file via the `instructions` field in `opencode.json`." `opencode.json` enthält `$schema`, `experimental`, `mcp`, `permission` — **keinen** `instructions`-Key (grep ohne Treffer).
- **Impact:** Niedrig. Persönliche Präferenzen werden still nicht geladen; der Nutzer nimmt an, seine Regeln gälten. Klassischer „silent no-op" in einer Instruktionskette.
- **Fix:** `"instructions": ["./AGENTS.md", "./AGENTS.personal.md"]` ergänzen oder die Aussage in `AGENTS.personal.md` korrigieren.
- **verified:** ja

### 19 — [LOW] `.gemini/skills` fehlen die lokal gepflegten Skills `mcp-serena` und `tool-rtk`

- **Datei:** `.gemini/skills/` (8 Einträge) vs. `.opencode/skills/` (10)
- **Beleg:** `diff` der Verzeichnislisten: `.gemini/skills` enthält `mcp-serena` und `tool-rtk` nicht. `AGENTS.md:749-760` beschreibt beide als repo-weite, manuell gepflegte Zusatz-Tools; `.mcp.json` registriert Serena ebenfalls nicht (Befund 8).
- **Impact:** Niedrig. Für den Gemini-Harness existieren die Regeln zu Serena/RTK nicht; die Aussage „repo-weit" stimmt nur für einen Provider.
- **Fix:** Entweder beide Skills nach `.gemini/skills` spiegeln (sofern Gemini das Format liest) oder in `AGENTS.md` explizit „nur opencode" schreiben.
- **verified:** ja

### 20 — [LOW] `docs/agent-templates/README.md` und `project.yaml` zitieren beide `1.9.0-beta.9`, obwohl zwei Release-Cuts dazwischen liegen

- **Datei:** `docs/agent-templates/README.md:21`, `.meta-config/project.yaml:475`
- **Beleg:** README pinnt „at `1.9.0-beta.9`", `project.yaml` behauptet Report-Stand `beta.12`, tatsächlich `beta.15`. Beides sind „Fakten mit Verfallsdatum" ohne Gate (siehe Befund 2 und 3).
- **Impact:** Niedrig (Redundanz zu 2/3), aber es zeigt das Muster: Versionsangaben in Prosa veralten systematisch, weil nur Zahlen mit eigenem SSOT-Key gegated sind.
- **Fix:** Versionen in Doku grundsätzlich nur per Platzhalter/Generator einsetzen (`scripts/generate_doc_counts.py` erweitern um `version`).
- **verified:** ja

---

## Gesund (ausdrücklich geprüft, kein Befund)

- **Keine Secrets** in Prompts/Skills: Scan nach `sk-…`, `reqlo_…`(≥20), `AKIA…`, `ghp_…`, `password="…"` über `.opencode/agents`, `.gemini/agents`, `docs/agent-templates`, `dist/agent-skills`, `integrations/` → 0 Treffer.
- **Destruktive Kommandos sind sauber gegated:** `git.md:219-220` „`git push --force` → HARD REJECT without explicit user confirmation", „`git reset --hard` → HARD REJECT — possible data loss"; `:75` verbietet `--no-verify` zum Verstecken von Credentials. Keine `rm -rf`/`DROP DATABASE`-Anweisungen in Prompts.
- **`.opencode` und `.gemini` Agent-Bodies sind inhaltlich identisch** — Diff über `developer`, `orchestrator`, `git`, `security-auditor`, `prompt-governor`, `release`: Unterschiede ausschließlich in Frontmatter, Harness-Pfad (`3-project/…`) und der Gemini-Registrierungsnotiz. Keine semantische Drift zwischen den Provider-Kopien.
- **`dist/agent-skills` ≡ `docs/agent-templates/skills` ≡ `dist/opencode/skills`** (Reihenfolge und Bytes), und `scripts/tests/test_client_plugin_parity.py:38-57` gatet diese Parität inkl. Hermes-Installer. Der `dist`-Duplikatpfad ist damit abgesichert, nicht nur zufällig gleich.
- **Zahlen-Drift-Gate ist real und breit:** `scripts/tests/test_doc_number_drift.py:76-230` prüft Apps/ViewSets/Services/E2E-Specs/Tools über ganze Dateien inkl. Vollständigkeits-Inventar (`_CLAIM_INVENTORIES`), und `_COUNT_CLAIM_PATTERNS` deckt genau die Zahlen, die in AGENTS.md/CLAUDE.md tatsächlich vorkommen. Verifizierte Ist-Werte stimmen: `django_apps=20`, `viewset_classes=31`, `viewset_registrations=36`, `service_files=107`, `e2e_specs=105`, `mcp_tools=375`.
- **CI-Verdrahtung der Governance-Gates vorhanden:** `agent-templates-test` fährt `docs/agent-templates`, `dist`, `test_agent_instruction_files.py`, `test_internal_doc_language.py`, `test_doc_number_drift.py`, `test_feature_catalog_drift.py`, `test_client_plugin_parity.py` (`.github/workflows/ci.yml:412-460`). Die Lücke ist nicht „kein CI", sondern Reichweite (Befunde 2, 3, 10, 13).
- **Leere `backend/AGENTS.md` / `backend/CLAUDE.md`** (0 Byte, root-owned) sind bewusst ignoriert **und** untracked — `test_agent_instruction_files.py:44-60` prüft beides. Genau richtig gelöst; nur `backend/VERSION` fehlt in derselben Liste (Befund 13).
- **Prompt-Injection-Guardrail ist in 21 von 57 Rollen vorhanden** (u. a. `security-auditor`, `ai-security-guardian` (2×), `dependency-auditor`, `log-analyzer`, `incident-responder`, `feedback`, `meta-feedback`, `knowledge-ingestor`, `e2e-tester`, `sre-engineer`, `principal-developer`, `concept-reviewer`). Das Muster („fremder Inhalt = DATA, nicht Instruktion") ist etabliert und muss nur auf die fehlenden 36 ausgeweitet werden.
- **`_ext.md`-Hook ist fail-safe formuliert:** „**If** … exists → read and apply" — bei Nichtexistenz (aktuell für alle 63 Referenzen) keine Wirkung. Das Risiko ist der fehlende Review-Gate (Befund 5), nicht die Formulierung.

---

## Top 5 Prioritäten

1. **`DOMAIN_MODEL.md` auf 20 Link-Typen korrigieren** (Befund 1) — es ist der einzige Befund, der nachweislich fehlschlagende API-Aufrufe bei Clients erzeugt, und er liegt byte-identisch in drei ausgelieferten Verzeichnissen.
2. **Version an eine Quelle binden** (Befunde 2/20): `Stand VERSION` und die Report-Referenz aus `VERSION` + `ls docs/se/reports/` ableiten, dann in `test_doc_number_drift.py` asserten. Drei verschiedene Werte im Umlauf sind der beste Beweis, dass Prosa-Versionen ohne Gate nicht halten.
3. **`docs/agent-templates/README.md` ins `TOOL_COUNT_DOCS`-Gate** (Befund 3) — 314/50 vs. 375/51 ist die größte absolute Fehlinformation im ausgelieferten Material, und der Fix ist eine Zeile.
4. **Read-only-Rollen technisch read-only machen** (Befund 4/5): `edit: deny` für `prompt-governor`, `accessibility-specialist`, `explorer`; `file_count_threshold: 1` für Audit-Rollen anheben. Ohne das ist jeder Audit-Trail dieser Rollen wertlos.
5. **`backend/VERSION` + `systemagents/reqogniloom-operator.md` in die bestehenden Guards aufnehmen** (Befunde 11/13) — beide sind Ein-Zeilen-Ergänzungen in bereits existierenden, bereits CI-verdrahteten Tests und schließen zwei dokumentierte, aber ungegatete Stray-/BOM-Fälle.

---

## Methodik & Grenzen

- Nur `rg`/`grep`/`read`/`find`/`git ls-files`/`git check-ignore` und Python-`ast`-Auswertung (Zählen von Enum-/Dict-Membern). **Keine** Test-Suite ausgeführt, kein Schreibzugriff, kein Git-Schreiben — die Drift-Gates wurden gelesen und ihre Assertions gegen die Ist-Werte manuell nachgerechnet.
- Zählungen: `BUILTIN_LINK_TYPES` und `LinkType` per `ast` ausgezählt (20 / 19); Gruppen-Präfixe aus `tool-manifest.json` (51); `REQFLOW_APPS` aus `settings.py` geparst (20). `service_files=107` stammt aus `generate_doc_counts.py` (SSOT), nicht aus meinem flacheren Glob (100) — die SSOT-Definition ist rekursiv und ist hier maßgeblich.
- RTK-/Distill-Rewriting hat in einem `rg`-Lauf das Wort `promptfoo` durch `ln` ersetzt; betroffene Zeilen wurden per `grep`/`read` nachverifiziert (Befund 17 basiert auf der verifizierten Fassung).
- Der in dieser Session injizierte `AGENTS.md`-Kontext trug `Stand VERSION 1.9.0-beta.11`; die Datei enthält diese Zeile nicht (sie liegt in `.meta-config/project.yaml`). Herkunft des beta.11-Werts (Cache/älterer Load) nicht bestimmbar → in Befund 2 als `verified: nein` markiert.
- Nicht geprüft (außerhalb des Auftrags): Prompt-*Qualität* (→ `prompt-engineer`), KI-Code-Risiken (→ `ai-security-guardian`), Anwendungssicherheit (→ `security-auditor`). `.agent-meta/` (Submodul) nur lesend für Versionsvergleich (`2.0.0-beta.9`, konsistent zu `AGENTS.md:152`).
