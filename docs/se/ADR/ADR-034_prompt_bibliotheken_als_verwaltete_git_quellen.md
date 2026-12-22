---
adr_id: ADR-034
title: "Prompt-Bibliotheken als verwaltete Git-Quellen (Datenbank vor Umgebung)"
status: accepted
date: "2026-12-22"
deciders: [senior-developer, user]
affected_reqs: [REQ-L2-PT-001, REQ-081, REQ-043]
superseded_by: null
---

# ADR-034: Prompt-Bibliotheken als verwaltete Git-Quellen (Datenbank vor Umgebung)

## Kontext

Issue #2265 hat die Prompt-Quelle austauschbar gemacht (`builtin | git-pinned |
local`, implementiert in `backend/application/prompt_source.py`), aber
ausschließlich über Umgebungsvariablen (`PROMPT_SOURCE_*`,
`backend/reqogniloom/settings.py`). Folgen in der Praxis:

- Eine Prompt-Bibliothek anzuhängen erfordert Shell-Zugriff plus Redeploy; ein
  Admin im Produkt kann es nicht.
- Die Konfiguration ist pro **Deployment**, nicht pro Mandant — in einer
  Multi-Tenant-Installation können nicht zwei Mandanten verschiedene
  Bibliotheken führen.
- Im Produkt ist nichts davon sichtbar: Wenn ein Prompt aus Git kommt, sieht man
  nur das Provenance-Label, nicht die Quelle, nicht ihren Zustand.

Der Nutzerauftrag (2026-12-22) verlangt genau das fehlende Stück: Git-Anbindungen
in der Systemverwaltung konfigurieren, testen und Prompts aus der Library
anzeigen/nutzen — zusätzlich zum eingebauten Editieren, mit Env als Fallback.

Sicherheitsrahmen (unverhandelbar, weil Prompt-Inhalt der kanonische persistente
Prompt-Injection-Vektor ist, REQ-043): nur Tag/SHA, fail-closed, Token
verschlüsselt und write-only, nur Admin, https-only plus SSRF-Schutz, kein Token
in Logs oder `argv`.

## Alternativen

- **Nur Env lassen, UI nur lesend** — kleinster Eingriff, löst aber den Auftrag
  nicht: Shell-Zugriff bliebe Voraussetzung. Verworfen.
- **Ein Singleton pro Mandant (wie `LlmSettings`)** — einfachstes Datenmodell,
  aber "Git-Quelle(n)" im Auftrag ist bewusst mehrzahlfähig: ein Team-Repo plus
  ein Konzern-Repo ist der erwartbare Fall, und ein Singleton erzwingt sonst
  einen Monorepo-Workaround. Verworfen zugunsten mehrerer priorisierter Zeilen.
- **DB-Zeilen und Env gleichzeitig wirksam (Env als zusätzliche Quelle am Ende
  der Kette)** — bequem, aber macht "warum ist dieser Prompt anders?"
  unbeantwortbar: eine Deployment-Variable, die der Admin in der UI nicht sieht,
  würde still mitwirken. Verworfen; Env ist Fallback, nicht Mitspieler.
- **Prompt-Bibliothek als neuer Modus im bestehenden Env-Schema (`mode=db`)** —
  verschiebt nur die Indirektion und braucht trotzdem Modell, API und UI.
  Verworfen.
- **Auch `local`-Verzeichnisse und `ssh://`-Remotes über die API erlauben** —
  bequem für Self-Hosting, öffnet aber einem Admin-Konto Lesezugriff auf
  beliebige Repositories im Container bzw. die Nutzung des Deploy-Keys des
  Containers. Verworfen: Admin-Rolle ist keine Dateisystem-Berechtigung.

## Entscheidung

1. **Neues Modell `PromptGitSource`** (`persistence/models`, Tabelle
   `pl_prompt_git_source`, Migrationen `0166`/`0167` inkl. RLS-Policy):
   tenant-scoped, mehrere Zeilen pro Mandant, Felder `label`, `repo_url`, `ref`,
   `path`, `auth_token_encrypted` (Fernet, REQ-081), `is_enabled`, `priority`
   plus `last_checked_*`/`last_resolved_sha` als Ergebnis des expliziten
   Verbindungstests.
2. **Präzedenz: Datenbank vor Umgebung, ohne Mischung.**
   `application.prompt_source.active_configs()` liefert die aktiven Zeilen des
   Mandanten (aufsteigend nach `priority`, dann `created_at`); nur wenn **keine**
   aktive Zeile existiert, gilt die `PROMPT_SOURCE_*`-Konfiguration. Die
   Auflösungsreihenfolge aus #2265 (Workspace-Zeile → Mandanten-Zeile → Quelle →
   Factory) bleibt unverändert; neu ist allein, dass Stufe 3 mehrere Quellen
   haben kann. Erste Quelle, die den Slot **enthält**, gewinnt; eine Quelle, die
   ihn nicht enthält, fällt durch; eine Quelle, die nicht lesbar ist, bricht ab
   (fail-closed, keine Ersatzquelle).
3. **Striktere Regeln für admin-gesetzte URLs** als für den Env-Pfad:
   `validate_remote_repo_url()` erlaubt ausschließlich `https://`, verbietet
   Userinfo in der URL und prüft gegen den zentralen SSRF-Guard
   (`llm_adapter.url_guard`) mit eigenen Schaltern
   (`PROMPT_SOURCE_ALLOW_PRIVATE_REPO`, `PROMPT_SOURCE_ALLOWED_HOSTS`). Der
   Env-Pfad bleibt unverändert permissiv (lokaler Pfad, `ssh://`), weil dessen
   Konfiguration Deployment-Zugriff ohnehin voraussetzt.
4. **Pin-Regel unverändert:** `validate_pinned_ref()` gilt für beide Hälften —
   Tag oder voller Commit-SHA, Branch-Namen werden abgelehnt.
5. **Layer-2-Fassade `PromptSourceService`** (ADR-01) mit CRUD,
   `test_connection`, `list_library_slots`, `read_library_slot` und
   `import_library_slot`; REST unter `/api/v1/system/prompt-sources/`
   (Admin-Rolle auf allen Methoden, ADMIN-Tier-Capability auf Mutationen).
   `prompt_source.py` bleibt ORM-frei und ruft den Service per Late-Import —
   die Abhängigkeit zeigt nur in eine Richtung.
6. **"Nutzen" heißt importieren:** Da eine DB-Zeile die Quelle ohnehin
   überstimmt, ist der Import ein bewusster Fork — der Bibliothekstext wird als
   normale, editierbare `PromptTemplate`-Version veröffentlicht und verfolgt die
   Bibliothek danach nicht weiter.
7. **Keine neuen MCP-Tools.** Die Bibliotheks-Anbindung ist
   Deployment-Konfiguration für einen Menschen in der UI; Agenten lesen Prompts
   weiter über die bestehenden `prompt_template.*`-Tools und sehen dort die
   Provenance (`git@<ref>` + SHA). Eine MCP-Schreiboberfläche für Prompt-Quellen
   würde die Prompt-Injection-Angriffsfläche ohne Bedarf vergrößern.

## Konsequenzen

- Positiv: Eine Prompt-Bibliothek ist ohne Redeploy und ohne Shell anschließbar,
  pro Mandant verschieden, testbar und im Produkt sichtbar (inklusive aufgelöstem
  SHA und Zustand des letzten Tests).
- Positiv: Der Sicherheitsrahmen ist an genau einer Stelle formuliert
  (`validate_remote_repo_url` + `validate_pinned_ref`) und gilt für jeden
  künftigen Aufrufer, nicht nur für REST.
- Positiv: Env bleibt als Fallback erhalten — bestehende Deployments verhalten
  sich unverändert, solange kein Mandant eine aktive Zeile anlegt.
- Negativ: Die Auflösung kann jetzt mehrere Git-Operationen pro Anfrage
  auslösen (eine `ls-tree`/`show`-Kette pro Quelle). Der Prozess-Cache aus #2265
  dämpft das, aber eine lange Quellenliste ist ein Performance-Risiko; die
  Priorität ist deshalb bewusst Teil des Datenmodells.
- Negativ: Zwei Konfigurationshälften (DB und Env) bedeuten zwei Orte, an denen
  eine Fehlkonfiguration entstehen kann. Gemildert dadurch, dass die Liste
  explizit anzeigt, welche Hälfte gerade wirkt (`env_fallback.is_active`).
- Negativ: Der SSRF-Guard erbt die dokumentierte DNS-Rebinding-Restlücke aus
  `llm_adapter/url_guard.py` — die Prüfung geschieht beim Speichern, der Abruf
  später. Admin-only plus Audit-Log bleibt die Kompensation. Abgeschwächt durch
  die Nachhärtung unten: die URL-Policy läuft zusätzlich bei jeder Auflösung
  (`strict_remote`), nicht nur beim Schreiben.

### Nachhärtung nach Security-Review (2026-12-22)

Das Review des umgesetzten Entwurfs hat sechs nicht-blockierende Befunde
ergeben; alle sind umgesetzt und je mit einem Test fixiert:

1. **Kein Redirect, URL-gebundener Token.** Jeder Git-Aufruf trägt
   `-c http.followRedirects=false` — ein Redirect würde den bereits gelaufenen
   SSRF-Check umgehen. Der Auth-Header hängt an
   `http.<url>.extraHeader` statt global, damit der Token ausschließlich zum
   konfigurierten Repository geht.
2. **Cache-Isolation.** Der Pfad des Bare-Caches hasht Repository-URL **plus**
   Mandant **plus** Token-Fingerprint. Vorher teilten sich zwei Mandanten
   derselben URL einen Klon (Fremd-Credential-Nutzung), und ein rotierter Token
   blieb über den alten Klon wirksam.
3. **Fail-closed auch für Zeilen, die an der API vorbei entstehen.** Die
   Admin-URL-Policy läuft bei jeder Auflösung erneut, nicht nur beim Schreiben.
4. **Größenlimit.** Ein Prompt-Body über `MAX_SLOT_BYTES` (256 KiB) wird per
   `git cat-file -s` vor dem Lesen abgewiesen.
5. **Beratende Validierung beim Import** (`validate_static`) plus Anzeige der
   Provenienz (Ref + SHA) **vor** dem Import — blockiert nie, benennt aber
   unbekannte Platzhalter und Contract-Verstöße fremder Prompts.
6. **Transport-Allowlist.** `GIT_ALLOW_PROTOCOL` wird auf genau einen Transport
   pro Operation gesetzt; `ext::` (beliebige Befehlsausführung) ist in beiden
   Konfigurationshälften verboten. Zusätzlich: Cache-Verzeichnis `0o700`, und
   Transportfehler werden in der UI generisch gemeldet (Details nur ins
   Server-Log), damit die Oberfläche kein Netz-Orakel wird.

Zweiter Review-Durchgang (ebenfalls umgesetzt):

7. **Strikt heißt strikt.** Die Re-Validierung gespeicherter Zeilen läuft
   unbedingt, nicht nur für URL-förmige Werte: ein lokaler Pfad in einem
   admin-editierbaren Feld ist ein Dateisystem-Zugriff, kein harmloser
   Nicht-URL-Wert. Der Test-Escape `PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO`
   (Default `False` in jeder Umgebung) existiert nur, damit die Testsuite die
   Git-Mechanik ohne Netz prüfen kann.
8. **Sanitisierung auf allen Routen.** `sanitize_failure_message` sitzt jetzt im
   gemeinsamen `_error`-Mapper der Views, nicht nur im Connection-Test — List-,
   Read- und Import-Route gaben vorher git-stderr weiter.
9. **Kein Vertrauen in einen vorhandenen Cache.** Vor der Nutzung eines
   existierenden Klons werden Cache-Wurzel und Klon per `stat` geprüft
   (Eigentümer == eigene UID, keine Group/Other-Bits); ein vorhandenes `HEAD`
   allein genügt nicht, weil der Default-Cache unterhalb des
   world-writable Temp-Verzeichnisses liegt. Offen bleibt die Verlagerung des
   Default-Pfads in ein app-eigenes Volume — dafür gibt es in den Settings
   bisher kein beschreibbares Datenverzeichnis (`PROMPT_SOURCE_CACHE_DIR` ist
   der dokumentierte Weg).
- Negativ: `local`/`ssh` sind über die UI bewusst nicht erreichbar; wer das
  braucht, bleibt beim Env-Pfad. Das ist eine akzeptierte Einschränkung, keine
  Lücke.
