# Systemaudit — Plugins & Skills

- **Repo:** `/home/hermes/repos/ReqogniLoom` (HEAD-Arbeitsbaum, 2026-12-20)
- **Scope:** `dist/plugins/{claude-code,antigravity}`, `dist/npm/reqogniloom-opencode`, `dist/{opencode,codex,agent-skills}`, `integrations/{hermes-agent-plugin,hermes-plugin,hermes-skill}`, `scripts/clients/{install.sh,verify.sh,render.py}`, `scripts/check_plugin_packages.py`, `docs/clients/*.md`
- **Modus:** read-only. Keine Repo-Änderung (`git status`: unverändert, nur das vorbestehende untracked `backend/VERSION`). Sandbox-Tests liefen mit `HOME=/tmp/opencode/*`; eine versehentliche Änderung an `~/.reqogniloom/listen/listen.json` wurde auf den Vorzustand zurückgesetzt.
- **Nicht ausführbar:** `backend/mcp_server/tests/test_tool_manifest_drift.py` (kein Django in dieser Umgebung) — Manifest-Gegenprüfung gegen die Live-Registry daher `verified: nein`.

Befunde: **24** (3 high, 8 medium, 12 low, 1 info). Max. 25 eingehalten.

---

## 1. [HIGH] DOMAIN_MODEL.md listet 15 Trace-Link-Typen, real sind es 20 — davon 5 abgeschaffte Schlüssel

- **Datei:** `docs/agent-templates/DOMAIN_MODEL.md:28` (Abschnitt „## 15 Trace-Link-Typen"), Liste `:33-52`
- **Beleg:** Das Dokument behauptet „The real `LinkType` enum (`backend/traceability/types.py`) has 15 members" und gibt diese Werte als verbindlich aus („anything else is rejected with a 400"). Tatsächlich:
  - `backend/link_types/builtin.py:113` `BUILTIN_LINK_TYPES` = **20** Schlüssel: `derives-from, decomposes, refines, satisfies, performs, realizes, allocated-to, grouped-in, verifies, validates, decides, mitigates, blocks, resolves, threatens, documented-in, evidences, depends-on, references, diagram-ref`
  - `backend/traceability/types.py` `LinkType`-Enum = **19** Member
  - `backend/link_types/builtin.py:81-91` `LEGACY_LINK_TYPE_MAPPING`: `parent-child→None`, `copy-of→None`, `implements→allocated-to`, `documents→references`, `traces→references`, `uses-term→references` (`uses-term` wird nur noch für Bestands-Workspaces toleriert, `:106`)
- **Impact:** Das Dokument ist der gemeinsame Anker **aller 8 Skills** (jede SKILL.md Zeile 8 verlinkt `../../DOMAIN_MODEL.md`) und wird in 4 Pakete ausgeliefert (Claude, Antigravity, npm, `docs/`). Ein Agent, der sich daran hält, erzeugt Links mit `parent-child`/`copy-of`/`implements`/`documents`/`traces` → `link_types/catalog.py:172` wirft `ValidationError: Unknown link type`. Gleichzeitig fehlen ihm `mitigates` (Risiko→Architektur!), `validates` (V&V), `references`, `blocks`, `resolves`, `threatens`, `documented-in`, `evidences`, `depends-on`, `performs` — also genau die Kanten, die die Skills `risk-derivation` und `test-lifecycle` brauchen.
- **Fix:** Abschnitt auf die 20 Built-ins umschreiben (Quelle: `backend/link_types/builtin.py`), Abschnittstitel ohne Zahl, und einen Drift-Test `LinkType`-Enum/`BUILTIN_LINK_TYPES` ↔ DOMAIN_MODEL-Liste ergänzen.
- **verified:** ja (Enum + Legacy-Mapping + `validate_link_pair`-Fehlerpfad gelesen)

## 2. [HIGH] `risk-derivation`-Skill instruiert den abgeschafften Link-Typ `traces`

- **Datei:** `docs/agent-templates/skills/risk-derivation/SKILL.md:33-35` (identisch in allen 7 Kopien, u. a. `dist/plugins/claude-code/reqogniloom/skills/risk-derivation/SKILL.md:33`)
- **Beleg:** „use `traceability.create_link` directly (link_type `traces` — the generic, unrestricted association; ReqogniLoom has no dedicated `related-to`/`conflicts-with` link type)". `traces` ist in `LEGACY_LINK_TYPE_MAPPING` (`builtin.py:88`) auf `references` abgebildet und im Katalog nicht mehr vorhanden.
- **Impact:** Der dokumentierte Haupt-Workflow dieses Skills endet für die Zusatz-Verknüpfung reproduzierbar in HTTP 400 / `ValidationError`. Die Skill-Beschreibung selbst triggert auf Alltagssprache („kann ausfallen", „Altlast") — d. h. genau der Pfad, der ohne Requirements-Vokabular benutzt wird, ist defekt.
- **Fix:** `traces` → `references` (bzw. `mitigates` für die Primärkante); zusätzlich den Satz „ReqogniLoom has no dedicated …" gegen die realen 20 Typen prüfen.
- **verified:** ja

## 3. [HIGH] Installer schreibt den API-Key im Klartext in eine gruppen-/weltlesbare Config (0664)

- **Datei:** `scripts/clients/install.sh:137-176` (`merge_mcp_server`, schreibt mit `open(path,"w")` → umask), Payload mit Key `:504-515`; analog kimi `:466-483` (dort nur Env-Var-Name, unkritisch)
- **Beleg (Sandbox-Lauf):**
  ```
  $ HOME=/tmp/... REQOGNILOOM_API_KEY=reqlo_SECRET_TEST_VALUE_123 \
      bash scripts/clients/install.sh --client antigravity --url https://reqlo.example.com/mcp/ --yes
  -rw-rw-r-- .gemini/config/mcp_config.json      # 0664
  -rw-rw-r-- .gemini/config/mcp_config.json.bak-20261220234141   # 0664, enthält denselben Key
  drwxrwxr-x .gemini/config                       # 0775
  ```
  Inhalt: `"X-API-Key": "reqlo_SECRET_TEST_VALUE_123"`.
- **Impact:** Der Key liegt auf einem Mehrbenutzer-Host für jede lokale Gruppe/jeden Prozess lesbar. Das Projekt nutzt sonst durchgehend `0600`/`0700` (`dist/opencode/merge_config.py:88-101` via `mkstemp`, `integrations/hermes-agent-plugin/reqogniloom_registry.py:73`, `dist/opencode/listen_relay.mjs:53/61`) — der Installer ist der einzige Ausreißer. Verschärfend: jede Wiederholung legt eine weitere `.bak-<ts>`-Kopie **mit Key** an, die nie aufgeräumt wird.
- **Fix:** `merge_mcp_server` auf `mkstemp` + `os.replace` + `os.chmod(0600)` umstellen (Muster aus `merge_config.py`), Verzeichnis `0700`, und `backup_file` für Secret-tragende Dateien ebenfalls auf `0600`.
- **verified:** ja (reproduziert)

## 4. [MEDIUM] Halluziniertes Tool `architecture.requirement_bundle` in `artefakt-ableitung`

- **Datei:** `docs/agent-templates/skills/artefakt-ableitung/SKILL.md:64` (+ 6 ausgelieferte Kopien)
- **Beleg:** `` | `RequirementBundle` | nur ein Lese-Export (`architecture.requirement_bundle`) | `` — im Manifest existiert nur `requirement_bundle.export` (und `.attribute_schema`, `.compression_status`). Es gibt kein Tool mit Präfix `architecture` + Suffix `requirement_bundle`.
- **Impact:** Der Skill, der die Artefakt-Typ-Wahl steuert, nennt für den RequirementBundle-Lesepfad ein nicht existierendes Tool → `unknown tool`-Fehler genau in dem Moment, in dem ein Agent den Export auslösen will.
- **Fix:** `architecture.requirement_bundle` → `requirement_bundle.export`; Drift-Gate auf den SKILL.md-**Prosa**text ausdehnen (siehe Befund 11).
- **verified:** ja (gegen `docs/agent-templates/tool-manifest.json`, 375 Tools)

## 5. [MEDIUM] Halluzinierte Tools `custom_field.get` / `custom_field.query` im DOMAIN_MODEL

- **Datei:** `docs/agent-templates/DOMAIN_MODEL.md:74-75` (+ Kopien in `dist/plugins/claude-code/reqogniloom/`, `dist/plugins/antigravity/reqogniloom/`, `dist/npm/reqogniloom-opencode/`)
- **Beleg:** „`custom_field.get`/`custom_field.query` discover which apply" — es gibt **kein** Tool-Präfix `custom_field` im Manifest (51 Präfixe, u. a. `attribute_definition.*`, `attribute_catalog.*`, `tree_display_config.*`).
- **Impact:** Der Skill-Satz verweist auf einen nicht existierenden Discovery-Mechanismus; der Agent kann Custom-Fields nicht ermitteln und wird stattdessen Fehlversuche machen.
- **Fix:** auf `attribute_definition.get(workspace_id, item_type)` / `attribute_catalog.search` umschreiben (oder den Satz streichen).
- **verified:** ja

## 6. [MEDIUM] `--refresh` hinterlässt `.bak-*`-Kopien **im Skills-Verzeichnis des Clients**

- **Datei:** `scripts/clients/install.sh:191-213` (`copy_if_absent` → `backup_file "$dst"`), genutzt von `copy_skills` `:266-276`
- **Beleg (Sandbox):** nach `--refresh` liegen im Skills-Ordner 18 Verzeichnisse statt 9:
  ```
  .gemini/skills/artefakt-ableitung
  .gemini/skills/artefakt-ableitung.bak-20261220234513   # SKILL.md mit name: artefakt-ableitung
  … (9×)
  ```
  Jede Kopie trägt dieselbe `name:`-Frontmatter-ID wie das Original.
- **Impact:** Das Backup landet in dem Verzeichnis, das der Client als Skill-Quelle scannt. Ergebnis: doppelte Skill-Namen (Original + veraltete Kopie), je nach Loader Shadowing oder Namenskonflikt; und mit jedem `--refresh` wächst der Ordner weiter. Der dokumentierte Update-Pfad (`--refresh`) ist damit der Pfad, der den Client-Zustand verschmutzt.
- **Fix:** Backups außerhalb des Skill-Roots ablegen (z. B. `~/.reqogniloom/backups/skills/<name>.<ts>`) oder das `.bak-*`-Verzeichnis nach erfolgreichem `cp` löschen; alternativ nur die `SKILL.md` versionieren statt des Verzeichnisses.
- **verified:** ja (reproduziert)

## 7. [MEDIUM] URL-Normalisierung deckt nur `…/mcp` ab — `/mcp/sse`, `/mcp/mcp`, `/api/v1/mcp` erzeugen stille 404-Configs

- **Datei:** `scripts/clients/install.sh:62-68`
- **Beleg (Sandbox, `--dry-run`, kimi-Payload):**
  ```
  --url https://h/mcp/mcp    → "url": "https://h/mcp/mcp/"        (nur ein Segment gestrippt)
  --url https://h/mcp/sse    → "url": "https://h/mcp/sse/mcp/"    (kaputt)
  --url https://h/api/v1/mcp → "url": "https://h/api/v1/mcp/"     (deprecated Alias, keine Warnung)
  ```
  `verify.sh:88-92` erkennt ausschließlich `/mcp/mcp/` und nur für `opencode*`.
- **Impact:** Genau der Endpunkt, den `docs/clients/antigravity.md:52` dem Nutzer als Verifikations-URL zeigt (`$REQOGNILOOM_MCP_URL/mcp/sse/`), führt beim Copy-Paste in `--url` zu `/mcp/sse/mcp/`. Für antigravity/kimi prüft `verify.sh` nichts (siehe Befund 17) → der Fehler bleibt unbemerkt und äußert sich als „Client verbindet nicht".
- **Fix:** Kanonische Basis-URL ableiten: bekannte Suffixe (`/mcp/`, `/mcp`, `/mcp/sse/`, `/mcp/sse`, `/api/v1/mcp/`, `/api/v1/mcp`) strippen und bei `/api/v1/mcp` eine Deprecation-Warnung ausgeben; die `/mcp/mcp/`-Prüfung in `verify.sh` auf alle Config-Clients ausweiten.
- **verified:** ja

## 8. [MEDIUM] Doku↔Artefakt-Widerspruch: Antigravity-Config „never a literal key" — der Installer schreibt den Key im Klartext

- **Datei:** `docs/clients/antigravity.md:30` (generiert aus `scripts/clients/render.py:191`), Fallback-JSON `:33-44`; Ist-Verhalten `scripts/clients/install.sh:495-515`
- **Beleg:** Die Seite überschreibt den Abschnitt mit „Complete, generated configuration (env-var references, never a literal key)" und zeigt `${REQOGNILOOM_MCP_URL}`/`${REQOGNILOOM_API_KEY}`. Dieselbe Seite sagt in §6 korrekt: „The installer therefore writes URL and key resolved". Der ausgelieferte `config_artifact` (`dist/plugins/antigravity/reqogniloom/mcp_config.json`) nutzt Platzhalter, die installierte Datei enthält den Literal-Key. Die Überschrift ist eine unbedingte Konstante im Renderer.
- **Impact:** Ein Nutzer liest die Sektion als Sicherheitszusage („nie ein Literal-Key") und bekommt in Wahrheit einen Klartext-Key in 0664 (Befund 3). Zusätzlich sind zwei divergierende Antigravity-Configs im Umlauf (Paket mit Platzhaltern, Installation mit Literal), ohne dass eine als die maßgebliche markiert ist.
- **Fix:** Überschrift im Renderer an ein Registry-Feld binden (`config_style: resolved|placeholder`), für Antigravity den tatsächlich geschriebenen Zustand zeigen und auf `chmod 0600` verweisen.
- **verified:** ja

## 9. [MEDIUM] Antigravity-Listen-Modus wird vom Installer überhaupt nicht installiert

- **Datei:** `scripts/clients/install.sh:492-533` (`install_antigravity` kopiert nur `skills/*` + `DOMAIN_MODEL.md`)
- **Beleg:** Das Paket enthält `hooks.json` (`PreInvocation` → `python3 listen.py`, `timeout_seconds: 5`), `listen.py` (712 Zeilen) und `LISTEN.md`; keines davon wird nach `~/.gemini/...` kopiert. `docs/clients/capabilities.md:285` und `listen-mode-contract.md:149` bewerben den Antigravity-Listen-Modus als vorhanden („Stage B … Relay live-verified").
- **Impact:** Nach der Ein-Kommando-Installation existiert für Antigravity kein Hook, kein Relay und keine Bedienanleitung — der als „partial" deklarierte, aber beworbene Feature-Pfad ist für Installer-Nutzer schlicht nicht vorhanden. Nur wer das Plugin-Verzeichnis manuell kopiert, kommt daran.
- **Fix:** In `install_antigravity` `hooks.json`, `listen.py` und `LISTEN.md` mitkopieren (Zielpfad aus der Antigravity-Plugin-Konvention dokumentieren) — oder in der Capability-Matrix klarstellen, dass Listen für Antigravity nur ab Quell-Clone verfügbar ist.
- **verified:** ja

## 10. [MEDIUM] `--dry-run` bricht ohne gesetzten API-Key ab (claude-code, opencode, antigravity)

- **Datei:** `scripts/clients/install.sh:323-324`, `:383-386`, `:499-500` (jeweils `resolve_key_value` vor der Dry-Run-Verzweigung)
- **Beleg:**
  ```
  $ env -u REQOGNILOOM_API_KEY bash scripts/clients/install.sh --client claude-code --url https://h --dry-run
  error: $REQOGNILOOM_API_KEY is not set; export it before installing   # exit 2
  ```
  `kimi-code` und `codex` laufen dagegen sauber durch (kein Key nötig).
- **Impact:** Der Dry-Run ist genau für den Fall gedacht, in dem man die Wirkung *vor* dem Hinterlegen eines Secrets prüfen will — und verweigert dort die Vorschau. Inkonsistent über die Clients.
- **Fix:** In `resolve_key_value` einen Dry-Run-Zweig ergänzen (`[dry-run] would read $KEY_ENV`, Platzhalterwert), oder die Auflösung erst im Nicht-Dry-Run-Pfad aufrufen.
- **verified:** ja (reproduziert)

## 11. [MEDIUM] `tool-manifest.json` behauptet Provenienz `1.9.0-beta.12`, Release ist `1.9.0-beta.15` — und keine Prüfung fängt das

- **Datei:** `docs/agent-templates/tool-manifest.json:2` (`"generated_from": "reqogniloom==1.9.0-beta.12"`) vs. `VERSION` = `1.9.0-beta.15`
- **Beleg:** `backend/mcp_server/tests/test_tool_manifest_drift.py:251-273` prüft nur: Feld vorhanden, `!= "reqogniloom==unknown"`, Regex `<semver>`. Ein Abgleich mit `VERSION` fehlt. `scripts/check_plugin_packages.py:64-133` listet 13 Versionsorte (Plugin-JSONs, Marketplace, `server.json`, Frontend-Lockfile) — der Tool-Manifest fehlt in dieser Liste. `check_plugin_packages.py` läuft grün (`OK — 12 source(s), 13 version location(s)`).
- **Impact:** Drei Betas Abstand zwischen dem Dokument, aus dem **alle** Plugin-/Skill-/Agent-Generatoren ihre Tools ziehen, und dem Release. `tool_count` ist durch den Drift-Test abgesichert (375 = 375), die *Provenienzangabe* ist es nicht — ein Regenerationslauf in einer versionlosen Umgebung oder ein vergessenes Re-Generieren bleibt unsichtbar. Genau dieses Muster („stale manifest, downstream calls invalid") beschreibt der Docstring des Drift-Tests selbst.
- **Fix:** `generated_from` in `check_plugin_packages.py` als 14. Versionsort aufnehmen (`docs/agent-templates/tool-manifest.json → generated_from` gegen `reqogniloom==<VERSION>`).
- **verified:** ja (Werte gelesen; Live-Registry-Gegenprobe nicht ausführbar, s. Kopf)

> **Nebenbefund zum selben Thema:** `backend/VERSION` existiert als **0-Byte-Datei, root-owned, 2026-12-19** (untracked). `backend/reqogniloom/version.py:49-54` nimmt den *ersten* Ancestor mit `VERSION` — das ist `backend/`, nicht die Repo-Wurzel. `_resolve_app_version` liest dann eine leere Datei → `app_version = "unknown"` und `export_tool_manifest` würde `reqogniloom==unknown` schreiben (was der Gate korrekt ablehnt). Die Datei habe ich nicht angefasst (nicht mein Auftrag, nicht von mir erzeugt) — sie sollte geprüft und entfernt werden.

## 12. [MEDIUM] Relative Links in `document-projection` brechen beim Packaging

- **Datei:** `docs/agent-templates/skills/document-projection/SKILL.md:10`
- **Beleg:** `` [`docs/clients/document-projection.md`](../../../clients/document-projection.md) `` — im Quellbaum (`docs/agent-templates/skills/document-projection/`) korrekt (`../../../` = `docs/`). Nach dem Kopieren nach `dist/plugins/claude-code/reqogniloom/skills/document-projection/` zeigt `../../../clients/` auf `dist/plugins/clients/`:
  ```
  MISS dist/plugins/claude-code/reqogniloom/skills/document-projection/../../../clients/document-projection.md
  ```
  (Kontrolle: `../../DOMAIN_MODEL.md` ist `OK`.)
- **Impact:** Der einzige Skill, der auf die vollständige Betriebsbeschreibung verweist, hat im ausgelieferten Paket (und damit in jeder Installation) einen toten Link. Die anderen 8 Skills linken nur `../../DOMAIN_MODEL.md` und sind unauffällig.
- **Fix:** Pfad relativ zum Skill-Root halten (`../../DOMAIN_MODEL.md`-Muster) oder beim Packaging umschreiben; ein Test, der alle `](…)`-Ziele je ausgeliefertem Skill-Root auflöst, würde es dauerhaft verhindern.
- **verified:** ja

## 13. [MEDIUM] OpenCode-V1-Pfad legt den API-Key in `argv`

- **Datei:** `scripts/clients/install.sh:387-388`
- **Beleg:** `run "$OPENCODE_BIN" mcp add reqogniloom --url "$URL/mcp/" --header "X-API-Key=${header_value}"` — mit `header_value="$key_value"` außer im Dry-Run (`:386`). Der Kommentar `:370-377` benennt es offen („the value is visible in the process list for this one call").
- **Impact:** Für die Dauer des Aufrufs ist der Key über `ps`/`/proc/<pid>/cmdline` lesbar (gleicher Nutzer und root), und bei `set -x`/Terminal-Logging landet er in Logs/History. Der V2-Pfad macht es richtig (nur Environment, `merge_config.py`), ebenso alle Relays — nur V1 nicht.
- **Fix:** Für V1 denselben `merge_config.py`-artigen Schreibpfad nutzen (Config-Datei statt CLI-Flag) oder den Key über stdin/ENV an `opencode` geben, falls die CLI das unterstützt.
- **verified:** ja (Code gelesen, nicht gegen einen echten OpenCode-V1 ausgeführt)

## 14. [MEDIUM] Dry-Run-Redaktion ist eine Shell-**Pattern**-Substitution (fail-open)

- **Datei:** `scripts/clients/install.sh:516-518`
- **Beleg:** `printf '[dry-run] merge into %s:\n%s\n' "$file" "${payload//$key_value/<hidden>}"` — `$key_value` wird als Glob-Pattern interpretiert, nicht als Literal. Enthält der Key `\`, `?`, `[` o. ä., matcht die Ersetzung nicht (bzw. falsch) und der Klartext landet in der Dry-Run-Ausgabe.
- **Impact:** Die Redaktion ist die einzige Schutzschicht zwischen Secret und Terminal/CI-Log und ist nicht garantiert. Bei normalen `reqlo_…`-Keys funktioniert sie (verifiziert), bei Sonderzeichen nicht.
- **Fix:** Redaktion in Python übernehmen (exakter String-Replace, `payload.replace(key_value, "<hidden>")`), nicht in Bash.
- **verified:** teilweise (Normalfall verifiziert; Sonderzeichen-Fall aus dem Code abgeleitet, nicht mit echtem Key getestet)

## 15. [LOW] `dist/agent-skills` ist nicht selbsttragend (kein `DOMAIN_MODEL.md`)

- **Datei:** `docs/agent-templates/package_skills.py:26-50` (kopiert nur `SKILL.md`), Ziel `dist/agent-skills/`
- **Beleg:** `MISS dist/agent-skills/document-projection/../../DOMAIN_MODEL.md` → d. h. `dist/DOMAIN_MODEL.md` fehlt. Alle 9 SKILL.md verlinken `../../DOMAIN_MODEL.md`.
- **Impact:** Das kanonische Quellverzeichnis (`CANONICAL_SKILLS_DIR` in `scripts/tests/test_client_plugin_parity.py:20`) ist als Verzeichnis inadressierbar; es funktioniert nur, weil der Installer `DOMAIN_MODEL.md` separat danebenlegt (`install.sh:364-365`, `:488-489`). Jeder andere Konsument (z. B. `npx skills add dist/agent-skills`) erhält tote Links.
- **Fix:** `DOMAIN_MODEL.md` in `package_skills.py` mit nach `dist/agent-skills/` kopieren.
- **verified:** ja

## 16. [LOW] Hermes-Desktop-Plugin: kein `files`-Feld — `npm pack` liefert Tests mit und `dist/plugin.js` **nicht**

- **Datei:** `integrations/hermes-plugin/reqogniloom/package.json` (kein `files`, `private: true`), `.gitignore` (`dist/`)
- **Beleg (`npm pack --dry-run`):** 34 Dateien, 45.9 kB — enthalten sind `src/__tests__/state.test.ts` (41.9 kB), `.test.tsx`, `tsconfig.json`, `vite.config.ts`; **nicht** enthalten ist `dist/plugin.js`, obwohl `hermes-plugin.json → main` genau darauf zeigt (npm übernimmt `.gitignore` als `.npmignore`).
- **Impact:** Das Tarball ist als Plugin unbrauchbar und trägt die komplette Test-Suite. Für den Installer irrelevant (er kopiert das Verzeichnis, `install.sh:621-624`), aber jedes manuelle `npm pack`/`npm publish --dry-run` erzeugt ein kaputtes Artefakt. Positiv: `private: true` verhindert die versehentliche Veröffentlichung.
- **Fix:** `"files": ["hermes-plugin.json", "dist", "README.md"]` ergänzen (`dist` explizit whitelisten, `dist/` aus `.npmignore`-Wirkung nehmen) oder das Feld bewusst mit Kommentar dokumentieren.
- **verified:** ja

## 17. [LOW] `verify.sh` meldet „OK" für Clients, die es nicht prüft

- **Datei:** `scripts/clients/verify.sh:156-166`, Ausgabe `:172`
- **Beleg:** Für `kimi-code|antigravity` gibt es nur `echo "info: …"`, danach fällt der Fall durch auf `echo "verify: $CLIENT OK"`. Exit-Code 0 ohne eine einzige Prüfung.
- **Impact:** `install.sh:675` `exec bash verify.sh` endet für diese beiden Clients immer mit „verify: antigravity OK" — auch bei kaputter URL (siehe Befund 7), fehlender Config oder fehlenden Skills. Ein Automatisierer kann das nicht von einem echten Erfolg unterscheiden.
- **Fix:** Mindestens die Existenz/Parsebarkeit der geschriebenen Config und der 9 SKILL.md-Verzeichnisse prüfen; sonst die Abschlusszeile auf `verify: <client> SKIPPED (no native status command)` ändern und Exit-Code differenzieren.
- **verified:** ja

## 18. [LOW] Installer baut das Desktop-Plugin mit `npm ci` ohne `--ignore-scripts`

- **Datei:** `scripts/clients/install.sh:608`
- **Beleg:** `( cd "$src" && run npm ci --no-audit --no-fund && run npm run build )` — kein `--ignore-scripts`. Verglichen mit der Projekt-Strategie „keine postinstall-Ausführung" (beide ausgelieferten npm-Pakete haben bewusst **kein** `scripts`-Feld, `npm pack` zeigt keinen `postinstall`).
- **Impact:** Eine kompromittierte Transitive-Dependency (vite/undici-Kette) kann beim Install beliebigen Code mit Nutzerrechten ausführen; der Installer ist der einzige Pfad, der Fremd-Lifecycle-Skripte zulässt.
- **Fix:** `npm ci --ignore-scripts` verwenden, sofern der Vite-Build ohne Lifecycle-Skripte läuft (prüfen); andernfalls bewusst dokumentieren.
- **verified:** ja (Code gelesen)

## 19. [LOW] `reqogniloom_tools.py` nennt „317 tools / 50 groups" als aktuellen Stand

- **Datei:** `integrations/hermes-agent-plugin/reqogniloom_tools.py:7-13`
- **Beleg:** „the current catalogue is whatever the committed manifest says (`docs/agent-templates/tool-manifest.json`: **317 tools, 50 groups** at `1.9.0-beta.9`)" — Manifest ist 375 Tools / 51 Präfixe.
- **Impact:** Der Docstring behauptet Historisches als Gegenwart („current catalogue"); wer daraus eine Erwartung ableitet, prüft gegen die falsche Zahl. Die Klassifikations-Invarianten selbst sind per Test gegen das Manifest gepinnt (`tests/test_tools_catalog.py`) und damit nicht betroffen.
- **Fix:** Zahl entfernen oder auf „see the manifest" reduzieren (wie der erste Satz des Docstrings es bereits richtig tut).
- **verified:** ja

## 20. [LOW] Antigravity-Relay nutzt `Authorization: Bearer` für den Server-Switch-Check — gegen die eigene Hausregel

- **Datei:** `dist/plugins/antigravity/reqogniloom/listen.py:602`
- **Beleg:** `headers={"Authorization": f"Bearer {api_key}"}` für `GET /api/v1/workspaces/{id}/preference-values/effective/?keys=capture.enabled`; alle anderen Aufrufe im selben File (`:386-393`) und in `install.sh:638-642` verwenden `X-API-Key` mit der Begründung „X-API-Key is the one header every client accepts".
- **Impact:** Funktioniert heute (`backend/auth_tenancy/rest.py:22` akzeptiert `Bearer reqlo_…`), ist aber ein zweiter Auth-Pfad mit anderer Semantik (Bearer wird stateless beantwortet). Bei einer künftigen Einschränkung von Bearer für `reqlo_`-Keys bricht nur dieser Statuscheck — und zwar still (`except → "unknown (unreachable)"`).
- **Fix:** Auf `X-API-Key` vereinheitlichen.
- **verified:** ja (Code + `rest.py`-Präzedenz gelesen; kein Live-Call)

## 21. [LOW] Override-Variable heißt `REQNILOOM_LISTEN_DIR` — außerhalb der `REQOGNILOOM_*`-Konvention

- **Datei:** `dist/plugins/claude-code/reqogniloom/scripts/capture-hook.mjs:104`, `dist/npm/reqogniloom-opencode/listen.mjs:93`, `dist/plugins/antigravity/reqogniloom/listen.py:82`, `integrations/hermes-agent-plugin/reqogniloom_listen.py` (analog)
- **Beleg:** Alle öffentlichen Variablen sind `REQOGNILOOM_*` (`_MCP_URL`, `_API_KEY`, `_BASE_URL`, `_WORKSPACE_ID`); nur der Verzeichnis-Override lässt ein `O` weg.
- **Impact:** Beim Debuggen/Testen wird die Variable regelmäßig falsch geschrieben und der Lauf landet still im echten `~/.reqogniloom/listen` (in diesem Audit einmal passiert; Zustand wiederhergestellt). Die Relays dokumentieren sie als „the only override (tests, diagnostics)" — genau der Fall, in dem ein Tippfehler echte Nutzerdaten trifft.
- **Fix:** `REQOGNILOOM_LISTEN_DIR` als primären Namen akzeptieren, den alten als Alias beibehalten.
- **verified:** ja

## 22. [LOW] Kein Deinstallationspfad im Installer

- **Datei:** `scripts/clients/install.sh` (kein `--uninstall`), Doku z. B. `docs/clients/antigravity.md:74-77`
- **Beleg:** Volltextsuche nach `uninstall` in `install.sh`/`verify.sh` liefert nichts. Die generierten „Update / uninstall"-Sektionen enthalten nur Update-Befehle und „re-pull the package".
- **Impact:** Was der Installer anlegt (9 Skill-Verzeichnisse, `DOMAIN_MODEL.md`, `command/`, Config-Eintrag, ggf. `.bak-*`, Hermes-Symlink/-Kopie, Desktop-Plugin) muss der Nutzer von Hand und aus dem Gedächtnis zurückbauen — inklusive der Secret-tragenden Configs aus Befund 3.
- **Fix:** `--uninstall` ergänzen (spiegelbildlich zu jeder `copy_if_absent`-Stelle, inkl. Entfernen des `mcpServers.reqogniloom`-Eintrags via `merge_mcp_server`-Pendant).
- **verified:** ja

## 23. [LOW] Claude-Command interpoliert `$ARGUMENTS` in eine Shell-Zeile

- **Datei:** `dist/plugins/claude-code/reqogniloom/commands/listen.md:8-10`
- **Beleg:** `` !`node "${CLAUDE_PLUGIN_ROOT}/scripts/listen.mjs" $ARGUMENTS` `` mit `allowed-tools: Bash(node:*)`. `$ARGUMENTS` ist ungequotet; enthält es `;`/`&&`/`$(…)`, wird daraus eine zweite Shell-Anweisung.
- **Impact:** Ein Nutzer, der `/reqogniloom:listen on <workspace>` mit einem eingefügten Fremdstring ausführt, kann beliebige Kommandos in seiner Shell triggern. Ob `allowed-tools: Bash(node:*)` die per `!` gestartete Zeile wirksam einschränkt, ist clientseitig ungeprüft.
- **Fix:** `$ARGUMENTS` quoten und im Skript gegen `^(on <uuid>|off|status)( --repo)?$` validieren, statt es der Shell zu übergeben.
- **verified:** nein (Claude-Code-Semantik von `allowed-tools` + `!`-Blöcken nicht verifiziert; Codepfad gelesen)

## 24. [INFO] Rest-Vokabular abgeschaffter Link-Typen in Skill-Prosa

- **Datei:** `docs/agent-templates/skills/traceability-audit/SKILL.md:28` („a requirement with no `implements`/`derives-from` successor")
- **Beleg:** `implements` ist seit der Link-Type-Konsolidierung auf `allocated-to` abgebildet (`builtin.py:84`). Die Aussage ist hier Prosa (Coverage-Erwartung), keine `create_link`-Anweisung — deshalb info, nicht medium.
- **Impact:** Wer die Zeile wörtlich nimmt, sucht `implements`-Kanten, die es nicht mehr gibt, und liest eine vorhandene `allocated-to`-Kante als Lücke.
- **Fix:** `allocated-to`/`derives-from`.
- **verified:** ja

---

## Gesund

- **Skill-Parität ist echt, nicht nur behauptet.** Alle 9 `SKILL.md` sind über alle 7 Oberflächen byte-identisch (`md5sum`-Vergleich: `docs/agent-templates/skills` = `dist/agent-skills` = Claude = Antigravity = npm = `dist/opencode` = `dist/codex`). `DOMAIN_MODEL.md` ist über alle 4 Kopien identisch. `test_client_plugin_parity.py` sichert die Namensmengen, `package_skills.py` validiert Frontmatter (`name` == Verzeichnis, `description` vorhanden, kein `tools:`-Feld).
- **Tool-Referenzen in den Skills sind sauber.** 375 Manifest-Tools gegen alle Skill-/Agent-/Doku-Dateien geprüft: **keine** Parameternamen-Abweichung in Aufruf-Form (`tool(arg)`), nur 2 Namens-Halluzinationen (Befunde 4, 5) und 0 in den 7 ausgelieferten Agent-Dateien (`check_plugin_packages.py:169-200` prüft dort jeden `mcp__…`-Ref erfolgreich).
- **Versions-Kopplung greift für 13 Orte.** `check_plugin_packages.py` läuft grün: Claude-Plugin, Antigravity-Plugin, npm-Paket, Hermes-Desktop (package.json + Manifest + 2 Lockfile-Pfade), Marketplace (2 Pfade), `server.json`, Frontend (3 Pfade) — alle `1.9.0-beta.15`. Die Hermes-Agent-Plugin-Ausnahme (eigenes SemVer `1.0.0` + `minServerVersion`) ist korrekt als unabhängig modelliert.
- **Der Claude-Capture-Hook ist die stärkste Komponente im Set.** Write-ahead-Queue statt Netzwerk im Hook, `mkdir`-Lock mit Rename-Reclaim für stale Locks, getrennte Incoming-Segmente (Lock-Verlust schreibt nie in die geteilte Queue), 7-Tage-/100-Eintrag-/5-Versuche-Grenzen, `AbortSignal.timeout` + Gesamtbudget, `redirect: "error"` gegen Key-Weiterleitung, terminale Behandlung von 400/409 (kein Endlos-Retry), und `0600`/`0700` durchgehend.
- **Konstanten-Parität der 4 Relays ist real.** `MIN_TEXT_LENGTH=40`, `MAX_LINES=300`, `MAX_FLUSH_PER_RUN=5`, `MAX_ATTEMPTS=5`, `MAX_QUEUE_ENTRIES=100`, `MAX_ENTRY_AGE=7d`, Request-Timeout 60 s stimmen in `capture-hook.mjs`, `dist/opencode/listen_relay.mjs`/npm-`listen.mjs` (byte-identisch), `antigravity/listen.py` und `reqogniloom_listen.py` überein — und mit `docs/clients/listen-mode-contract.md:97-117`.
- **Packaging-Hygiene des npm-Pakets ist vorbildlich.** `files`-Feld explizit, **kein** `scripts`/`postinstall`, `npm pack --dry-run` = 16 Dateien/32.2 kB, nur Modul + Relay + `command/` + `skills/` + `DOMAIN_MODEL.md` + LICENSE. Keine Secrets im Tarball (Key wird zur Laufzeit aus `process.env` gelesen).
- **Doku-Generierung ist drift-gated.** `render.py --check` → „OK: 20 client/store artifacts up to date"; die Seiten sind als generiert markiert, `clients/registry.yaml` ist die Quelle.
- **Hermes-Client-Bibliothek respektiert die MCP-Konvention.** `reqogniloom_client.py` nutzt `POST /mcp/`, `X-API-Key`, JSON-RPC 2.0 und scheitert clientseitig ohne Key, bevor ein Request rausgeht. Kanonischer Pfad `/mcp/` überall (Claude `.mcp.json`, Codex, OpenCode, Hermes, npm-Plugin) — `/api/v1/mcp/` kommt in keiner ausgelieferten Config vor.

---

## Top 5 Prioritäten

1. **DOMAIN_MODEL-Link-Typen korrigieren (Befunde 1 + 2).** Ein einziges Dokument, das in 4 Paketen liegt und von 8 Skills als Autorität verlinkt wird, nennt 5 nicht mehr existierende und verschweigt 10 existierende Kanten — inklusive `mitigates`, das der Risiko-Skill braucht. Höchster Hebel, kleinster Fix, und der Schaden ist ein garantierter 400er im Haupt-Workflow.
2. **Secret-Handling im Installer (Befunde 3 + 14).** Klartext-Key in 0664 plus `.bak`-Kopien mit Key ist die einzige Stelle im ganzen Set, die die eigene `0600`-Disziplin bricht — und sie betrifft jeden Antigravity-Nutzer. `mkstemp`+`chmod` aus `merge_config.py` übernehmen, Redaktion nach Python verlagern.
3. **`--refresh` darf das Skills-Verzeichnis nicht verschmutzen (Befund 6).** Der dokumentierte Update-Pfad erzeugt doppelte Skill-Namen im Client — reproduzierbar, kumulativ, und für den Nutzer unsichtbar.
4. **URL-Normalisierung + Verifikation (Befunde 7 + 17).** `/mcp/sse` → `/mcp/sse/mcp/` ist der Fehler, den die eigene Doku provoziert, und `verify.sh` sagt dazu „OK", weil es für zwei Clients nichts prüft.
5. **Manifest-Provenienz in den Release-Ratchet (Befund 11, inkl. `backend/VERSION`).** Drei Betas Abstand am Kopf des Artefakts, aus dem alle Generatoren lesen; kein Gate vergleicht `generated_from` mit `VERSION`. Die leere root-owned `backend/VERSION` zeigt zusätzlich, dass der Versions-Resolver derzeit „unknown" liefern kann.
