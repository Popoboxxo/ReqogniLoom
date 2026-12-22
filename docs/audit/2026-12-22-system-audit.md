---
type: AuditReport
title: "System-Audit 2026-12-22 — Visuell, UI/UX, Konsistenz, Funktionalität"
date: 2026-12-22
baseline: "laufender Stack 1.9.0-beta.16 @ d0a4989"
author_agent: general-purpose
language: de
status: final
---

# System-Audit 2026-12-22 — Visuell, UI/UX, Konsistenz, Funktionalität

**Geprüfter Stand:** Der laufende Stack meldet über `/api/v1/version/` die Version `1.9.0-beta.16` @ `d0a4989`. `main` steht auf `b102942b5`, einen Commit weiter; dieser entfernt nur einen Deploy-Workflow. Der geprüfte Produktcode entspricht damit `main`.

**Nicht Gegenstand:** die uncommitteten Änderungen des Branches `fix/prompt-intellisense-git-library-filter` (Prompt-Editor, Git-Prompt-Library, Filtersprache). Sie laufen nicht im geprüften Stack. Zeilenangaben beziehen sich auf den Working Tree und können in den dort geänderten Dateien leicht abweichen.

**Methode:** Browserläufe mit eigenem Headless-Chromium, REST-Aufrufe gegen den laufenden Stack, wenige lesende MCP-Aufrufe, Auswertung der Container-Logs, gezieltes Codelesen. Kein Code geändert.

**Schweregrade:** BLOCKER (Datenverlust, Sicherheit, Ausfall), HIGH, MEDIUM, LOW.

**Belegart je Befund:**

- **live**: am laufenden System beobachtet.
- **live + Code**: beobachtet, Ursache im Code gefunden.
- **Code**: nur aus dem Code abgeleitet, nicht ausgeführt.

Screenshot-Pfade sind relativ zu `.tmp/audit-2026-12-22/`. Dieser Ordner liegt lokal und wird nicht versioniert.

---

## 1. Zusammenfassung

**Gesamturteil: funktional breit und im Kern solide, aber so nicht freigabereif.** Anlegen, Statuswechsel, Archivieren und Baselines funktionieren für fast alle Artefakttypen. Zwei Fehler blockieren: Der Mermaid-Editor überschreibt bestehende Diagramme, und das Backend fällt etwa alle 1000 Anfragen bis zu 30 Sekunden aus. Dazu kommen Lücken in der Versionshistorie, die für ein Werkzeug mit Nachweispflicht schwer wiegen.

| Bereich | Urteil | BLOCKER | HIGH | MEDIUM | LOW |
|---|---|---:|---:|---:|---:|
| Funktionalität und Betrieb (F) | Kern gut, Historie und Backend-Neustart mangelhaft | 2 | 6 | 5 | 1 |
| UI/UX und A11y (U) | Dialoge gut, Orientierung und Mobilansicht schwach | 0 | 3 | 7 | 2 |
| Konsistenz (K) | Artefakttypen verhalten sich spürbar verschieden | 0 | 0 | 6 | 3 |
| Visuell (V) | Ruhiges Grundbild, viele abgeschnittene Elemente | 0 | 0 | 4 | 4 |
| **Summe** | | **2** | **9** | **22** | **10** |

**Die wichtigsten Befunde:**

1. **F-01:** Der Mermaid-Editor öffnet bestehende Diagramme leer. Der erste gültige Tastendruck überschreibt nach zwei Sekunden den gespeicherten Inhalt.
2. **F-02:** Nach rund 1000 Anfragen hängt der Backend-Neustart. In drei Stunden 44 von 44 Mal, jeweils 16 bis 30 Sekunden Ausfall.
3. **F-03, F-04:** Die Versionshistorie verliert Inhaltsfelder. Bei ADR, Risiko und Problem fehlen in REST und UI die Zwischenversionen.
4. **F-05:** ICD und Testlauf ignorieren veraltete Versionsstände. Parallele Änderungen gehen still verloren.
5. **U-01:** Ungespeicherte Eingaben in Artefaktformularen gehen beim Klick in die Navigation ohne Warnung verloren.

---

## 2. Funktionalität und Betrieb

### F-01 — BLOCKER — Mermaid-Editor leert und überschreibt bestehende Diagramme

- **Ort:** `/diagrams/:id/mermaid`
- **Reproduktion:** Diagramm mit Inhalt `graph TD; A-->B` öffnen. Die Vorschau zeigt A→B, das Quelltextfeld ist leer. `graph TD; X` tippen und zwei Sekunden warten. Es folgt automatisch `PUT …/mermaid-source/` mit 200, gespeichert ist nur noch `graph TD; X`.
- **Beleg (live + Code):** `ui/mermaid_7s.png`, `ui/mermaid_nach_tippen.png`. `frontend/src/components/mermaid/MermaidEditor.tsx:142-196` erzeugt den Editor beim Mount mit dem noch leeren `source`. Der später geladene Quelltext wird nie in den Editor übertragen; in der Datei gibt es kein `dispatch`.
- **Einordnung:** Der alte Stand bleibt als Version `v1` abrufbar, der Verlust ist also behebbar. Der Nutzer wird aber nicht gewarnt.
- **Fix:** Editor erst nach dem Laden erzeugen oder den vorhandenen gemeinsamen `CodeEditor` verwenden. Autosave sperren, bis die Quelle geladen ist. Test mit asynchron geladener Quelle ergänzen.

### F-02 — BLOCKER — Backend fällt bei jedem Worker-Neustart aus

- **Ort:** Backend-Container, betrifft alle Seiten
- **Beobachtung:** Gunicorn startet den einzigen Worker nach etwa 1000 Anfragen neu (`--max-requests 1000`). Der Worker meldet „Waiting for connections to close“ und wird erst durch das 30-Sekunden-Timeout abgebrochen. Solange antwortet das Backend nicht.
- **Messung (live, Container-Log):** Von etwa 02:00 bis 05:00 UTC endeten 44 von 44 Neustarts mit `WORKER TIMEOUT`. Dauer 16 bis 30 s, im Mittel 24 s, zusammen rund 17 Minuten. Im Fenster 19:37 bis 00:52 UTC waren es 18 von 97.
- **Einordnung:** Eine Seite löst meist 20 bis 40 API-Aufrufe aus. Rechnerisch genügen 25 bis 50 Seitenaufrufe für einen Neustart. Die Häufigkeit war durch mehrere parallel arbeitende Agenten erhöht, der Auslöser ist es nicht.
- **Ursache (live + Code):** `backend/reqogniloom/worker.py:68-80` setzt kein `timeout_graceful_shutdown`; auch die Basisklasse in `uvicorn/workers.py` tut das nicht. Uvicorn wartet deshalb unbegrenzt. Welche Verbindung offen bleibt, ist nicht nachgewiesen. Naheliegend sind die MCP-Event-Streams aus `backend/mcp_server/views.py`.
- **Fix:** `timeout_graceful_shutdown` im Worker auf wenige Sekunden setzen, deutlich unter `--timeout`. Zusätzlich zwei Worker betreiben, soweit der Speicher reicht, oder `--max-requests` stark anheben. Neustart mit offenem Event-Stream testen.

### F-03 — HIGH — Versionshistorie verliert Inhaltsfelder

- **Ort:** Inspektor „Diff“, REST-Versionsvergleich
- **Reproduktion:** Bei einer Anforderung Begründung und Abnahmekriterien ändern und beide Versionen vergleichen. Alle Felder gelten als „unverändert“. Bei ADRs fehlt das Feld `decision` ganz.
- **Beleg (live + Code):** `backend/application/artifact_diff_service.py:125-150`. Für Anforderungen werden nur Titel, Beschreibung und Kategorie erfasst. Bei ADRs fehlt die Entscheidung, bei Risiken unter anderem die Maßnahmenstrategie. Der Baseline-Vergleich zeigt die Änderungen dagegen korrekt.
- **Folge:** Die Felder werden nie in den Versionsstand geschrieben. Alte Stände lassen sich nachträglich nicht rekonstruieren.
- **Fix:** Feldliste aus derselben Quelle wie die Baseline-Erfassung ableiten (`backend/baseline/state_capture.py`). Test, der jedes änderbare Inhaltsfeld gegen den Diff prüft.

### F-04 — HIGH — ADR, Risiko und Problem zeigen keine Zwischenversionen

- **Ort:** `/adrs/:id`, `/risks/:id`, `/issues/:id`, Inspektor „Version“
- **Reproduktion:** Ein ADR mehrfach ändern. Die Liste zeigt „Erstellungsstand“ und „Current“, obwohl das Badge `v5` meldet. Der REST-Vergleich 1→2 liefert 404. MCP `artifact.versions` listete für dasselbe ADR v1 bis v3.
- **Beleg (live + Code):** `ui/adr_dirty.png`, zum Vergleich `ui/detail_testcases.png`. `backend/rest_api/views_governance.py:3058, 3083, 3643, 3668, 4652, 4677` ruft noch die alten Einzelzeilen-Funktionen auf.
- **Fix:** Endpunkte auf denselben Versionsspeicher wie Anforderungen und Testfälle umstellen und die alten Funktionen entfernen.

### F-05 — HIGH — ICD und Testlauf ignorieren veraltete Versionsstände

- **Ort:** `PATCH /api/v1/icds/:id/`, `PATCH /api/v1/test-runs/:id/`
- **Reproduktion:** ICD in Version 4 mit `expected_version: 1` ändern. Antwort 200, Ergebnis Version 5. Die übrigen geprüften Typen antworten mit 409. Beim Testlauf bleibt die Version zusätzlich immer auf 1.
- **Beleg (live + Code):** `backend/rest_api/icd_views.py:326-339, 1079`, `backend/rest_api/views_governance.py:6015`. Das MCP-Schema von `icd.update` kennt das Feld gar nicht.
- **Fix:** Versionsprüfung wie bei den anderen Typen ergänzen, Testlauf-Version hochzählen, MCP-Schema angleichen.

### F-06 — HIGH — „Reaktivieren“ setzt freigegebene Ziele auf Entwurf zurück

- **Ort:** Reaktivieren-Aktion für Ziele (REST)
- **Reproduktion:** Ein freigegebenes, nicht archiviertes Ziel reaktivieren. Antwort 200, Status wechselt von „Freigegeben“ auf „Entwurf“, ohne Begründung. Anforderung, Testplan, Risiko und Dokument lehnen denselben Aufruf mit 400 ab.
- **Beleg (live + Code):** `backend/application/goal_service.py`, etwa Zeile 700 bis 745. Es fehlt die Prüfung auf den archivierten Zustand.
- **Fix:** Nur aus dem archivierten Zustand zulassen und eine Begründung verlangen.

### F-07 — HIGH — ICD erzeugt eine falsche Zerlegungsbeziehung

- **Ort:** ICD anlegen, sichtbar in `/traceability`
- **Reproduktion:** ICD zwischen „Sensor“ und „Steuergerät“ anlegen; beide sind Geschwister unter „Bremssystem“. Danach zeigt die Traceability „Sensor → Decomposition → Steuergerät“.
- **Beleg (live + Code):** `light-1440/traceability.png`, `backend/icd/traceability_connector.py:11-23, 120`, `backend/icd/icd_manager.py:525-555`. Schnittstellen werden bewusst als `decomposes` gespeichert, also als Eltern-Kind-Beziehung.
- **Folge:** Das Architekturmodell enthält eine fachlich falsche Aussage. Die Zyklusprüfung verbietet zudem ICDs, deren Ziel ein Vorfahr der Quelle ist. Auswirkungen auf Auditor-Regeln und Metriken wurden nicht geprüft.
- **Fix:** Eigenen Link-Typ für Schnittstellen verwenden und Bestandsdaten migrieren. Das ist eine Modellentscheidung und braucht ein ADR.

### F-08 — HIGH — Knappe Verbindungsgrenze führt zu 503 auf normalen Seiten

- **Ort:** alle Seiten
- **Beobachtung:** Das Backend lässt 16 gleichzeitige Verbindungen zu und beantwortet weitere mit 503. Eine einzelne Seite öffnet bis zu 14 parallel.
- **Messung (live), stark abhängig von der Host-Last:**

| Lauf | Ergebnis | Beleg |
|---|---|---|
| Ein Nutzer, Host stark ausgelastet | 3 von 15 Seitenaufrufen mit 5xx | `logs/calm-503.txt` |
| Ein Nutzer, Host ruhiger | 0 von 15 | `logs/calm2-503.txt` |
| Zwei Tabs gleichzeitig | 2 von 8 Paaren mit 5xx, 2 weitere ohne jede API-Antwort | `logs/two-tabs.txt` |

- **Einordnung:** Die Messungen trennen nicht sauber zwischen Verbindungsgrenze und Neustart aus F-02. Im Log der letzten drei Stunden stehen 113 Ablehnungen wegen der Grenze; diese sind eindeutig.
- **Sichtbare Folge:** „Versionen konnten nicht geladen werden. (Failed to fetch)“ auf der Detailseite, `light-1440/requirements_ID.png`.
- **Fix:** Nach F-02 neu messen. Anfragen kurz einreihen statt sofort abzulehnen, Startaufrufe der Oberfläche bündeln, 503 bei Lesezugriffen automatisch wiederholen.

### F-09 — MEDIUM — Änderungsgrund ist nur teilweise Pflicht

- **Reproduktion (live):** Im Preset `extended` steht in den Einstellungen „Änderungsgrund (erforderlich)“. Ändern ohne Grund lehnen nur Anforderung und Bedarf ab. Elf weitere geprüfte Typen speichern trotzdem. Archivieren ohne Grund lehnen nur Anforderung, Bedarf und Dokument ab.
- **Beleg:** `backend/application/requirement_service.py:1642`, `backend/application/stakeholder_need_service.py:351, 448`, `backend/presets/registry.py:285`
- **Fix:** Regel zentral in der Service-Schicht durchsetzen oder die Einstellung ehrlich auf die betroffenen Typen eingrenzen.

### F-10 — MEDIUM — „Verifiziert“ bedeutet nur „Testfall verknüpft“

- **Ort:** `/traceability`
- **Reproduktion (live):** Eine Anforderung mit einem Testfall im Entwurf, dessen Testlauf kein Ergebnis hat, erhält „✓ verifiziert“ und zählt in „1/3 Anforderungen verifiziert“.
- **Beleg:** `light-1440/traceability.png`, `frontend/src/components/TraceabilityView/TraceabilityView.tsx:642, 1198-1206`
- **Fix:** „Durch Test abgedeckt“ schreiben. „Verifiziert“ nur bei bestandenem Testergebnis verwenden.

### F-11 — MEDIUM — Glossarstatus und Workflow widersprechen sich

- **Reproduktion (live):** Glossarbegriff in Prüfung geben. REST und MCP melden weiter `status: active`. Die Oberfläche zeigt keinen Workflow-Status.
- **Beleg:** `backend/application/glossary_service.py:88`
- **Fix:** Workflow-Status als `status` liefern, Lebenszyklus als eigenes Feld.

### F-12 — MEDIUM — MCP-Abfrage mit beworbenem Filterwert endet im internen Fehler

- **Reproduktion (live):** `requirement.query` mit `status=outdated` liefert einen internen Fehler, obwohl das Schema den Wert anbietet. Bereits im Audit vom 2026-12-20 gemeldet, weiterhin offen.
- **Beleg:** `backend/application/requirement_service.py:1755-1775`, `backend/mcp_server/tools/requirements.py:917`
- **Fix:** Wert unterstützen oder aus dem Schema entfernen; `FilterError` als Eingabefehler zurückgeben.

### F-13 — MEDIUM — Ausfall von Redis führt zu 500 beim Anlegen

- **Beobachtung (live, einmalig):** Während einer kurzen DNS-Störung zu Redis antworteten Risiko, Problem und Ziel beim Anlegen mit 500. Es wurde nichts gespeichert, die Wiederholung gelang.
- **Fix:** Als 503 mit Wiederholungshinweis ausgeben.

### F-14 — LOW — Uneinheitliche Fehlercodes für nicht unterstützte Aktionen

- **Reproduktion (live):** Testlauf löschen liefert 405 mit `PERMISSION_DENIED` (`backend/rest_api/views_governance.py:6198`). Ziel ändern liefert 405 mit `VALIDATION_ERROR`.
- **Fix:** Einheitlicher Code `METHOD_NOT_ALLOWED`.

### Bereits in Arbeit: Benutzerfilter

`owner == "admin"` und `owner == "me"` liefern im geprüften Stand 400 „expected a UUID reference“. Der parallele Branch bearbeitet das. Der Befund ist deshalb nicht mitgezählt. Nach dem Merge erneut prüfen, auch das Eingabefeld „Beitragender (UUID)“ unter `/memory`.

### Bestanden

- Anlegen für alle geprüften Artefakttypen, leere Titel, unbekannte Felder und HTML-Markup werden abgelehnt.
- Versionskonflikte liefern außer bei F-05 korrekt 409.
- Erlaubte Statuswechsel funktionieren, unerlaubte werden mit hilfreicher Meldung abgelehnt.
- Archivieren und Reaktivieren für elf Typen.
- Baseline anlegen, vergleichen, Rollback-Vorschau und Bindung an einen Meilenstein.
- Suche mit Umlauten und System-ID.
- Testplan- und Änderungsantragsliste laden wieder; der Befund vom 2026-12-20 ist behoben.
- Die 51 MCP-Gruppen stimmen mit dem Funktionskatalog überein.

---

## 3. UI/UX und Barrierefreiheit

### U-01 — HIGH — Ungespeicherte Eingaben gehen ohne Warnung verloren

- **Ort:** Detailformulare der Artefakte
- **Reproduktion (live):** Titel ändern, nicht speichern, in der Seitenleiste eine andere Seite öffnen. Die Seite wechselt sofort. Bestätigt für Anforderung, Bedarf, Risiko, ADR, Testfall und Problem.
- **Beleg (live + Code):** `logs/f.txt`, `ui/adr_dirty.png`. Den vorhandenen Schutz `use-unsaved-changes-guard.ts` nutzen nur Workspace- und System-Einstellungen.
- **Fix:** Den Schutz in alle Artefaktformulare einbauen.

### U-02 — HIGH — Aktiver Workspace ist nicht sichtbar

- **Ort:** Seitenleiste
- **Beobachtung (live):** Bei 1440×900 zeigt keine Artefaktseite, in welchem Workspace man arbeitet. Der Umschalter liegt hinter allen Navigationseinträgen unterhalb des sichtbaren Bereichs. Per Tastatur ist er das 42. Element.
- **Beleg:** `light-1440/requirements_ID.png`, `logs/f.txt`, `frontend/src/components/NavigationShell/SidebarNavigation.tsx:780-830`
- **Folge:** Bei 480 Workspaces und abgeschnittenen Namen in der Übersicht ist die Gefahr groß, im falschen Workspace zu ändern.
- **Fix:** Umschalter fest über die Suche setzen. Namen in der Übersicht umbrechen.

### U-03 — HIGH — Anforderungsliste auf dem Smartphone kaum nutzbar

- **Ort:** `/requirements`, 390×844
- **Beobachtung (live):** Das Suchfeld ist 224 Pixel hoch. Ein Eintrag der Liste beginnt erst bei 1112 Pixeln, also außerhalb des sichtbaren Bereichs. In der Liste bleibt vom Titel nur „AUDI…“ übrig.
- **Beleg:** `mobile-390/requirements.png`, `ui/m_req_scrolled.png`
- **Fix:** Suchfeld in der Spaltenansicht nicht strecken, Filter auf schmalen Geräten einklappen, Titel über die volle Breite umbrechen.

### U-04 — MEDIUM — Fußzeile behauptet fehlende Verknüpfungen

- **Ort:** Ableitungskette unter Anforderung und Testfall
- **Reproduktion (live):** Testfall mit ausgehendem Link öffnen. Oben steht „Ausgehend 1“, unten „Dieses Artefakt ist noch mit keinem anderen verknüpft“. Die API liefert den Link korrekt.
- **Beleg (live + Code):** `ui/detail_testcases.png`. `useDerivationChain.ts:338-400` hängt Testverknüpfungen an die aktuelle Station; `TraceSpineFooter.tsx:372-391` deutet eine einzelne Station als „keine Links“.
- **Fix:** Verifikationen bei einer einzelnen Station anzeigen und den Hinweis nur ohne Links ausgeben.

### U-05 — MEDIUM — Sprachknopf ändert den Workspace für alle

- **Ort:** Knopf „EN/DE“ in der Seitenleiste
- **Beobachtung (live + Code):** Für Admins löst der Klick ein `PATCH` auf den Workspace aus. Die Sprache gilt damit für alle Mitglieder. Bei Nicht-Admins bleibt die Wahl laut Code nur für die Sitzung (`SidebarNavigation.tsx:276-282, 400-447`). Ein Hinweis steht nur im Tooltip.
- **Fix:** Sprache als persönliche Einstellung speichern, Workspace-Sprache nur als Vorgabe.

### U-06 — MEDIUM — Baseline-Fehler ist ein englischer Textblock mit UUIDs

- **Ort:** `/baselines`, „Neue Baseline“
- **Beobachtung (live):** Bei offenen Auditor-Befunden erscheint ein langer englischer Fließtext mit Regelcodes und UUIDs. Ein Link zum SE-Auditor fehlt im sichtbaren Bereich, der Tastaturfokus geht verloren.
- **Beleg:** `ui/dlg_baselines_leer.png`
- **Fix:** Kurze übersetzte Meldung mit Anzahl, gruppierter Liste und Link zum Auditor.

### U-07 — MEDIUM — Fehlerzustände sind uneinheitlich und teils irreführend

- **Reproduktion (live, simulierte 500-Antworten):**
  - `/test-plans` zeigt neben dem Fehler „Keine Einträge gefunden“.
  - `/metrics` zeigt neben dem Fehler Risikowerte von 0.
  - `/requirements` und `/risks` geben die Rohmeldung des Servers aus, andere Seiten eine übersetzte.
- **Beleg:** `ui/err500_test-plans.png`, `ui/err500_metrics.png`, `ui/err500_risks.png`
- **Fix:** Eine gemeinsame Fehlerkomponente. Bei Fehlern weder Leerzustand noch Nullwerte anzeigen.

### U-08 — MEDIUM — Unbekannte IDs werden verschieden behandelt

- **Reproduktion (live):** Bei den meisten Typen erscheint die gute Meldung „Element nicht gefunden“. Abweichungen:
  - `/architecture/:id` ersetzt die ganze Seite durch eine englische Rohmeldung.
  - `/needs/:id` und `/icds/:id` zeigen nur die Liste ohne Hinweis (in zwei Läufen bestätigt).
- **Beleg:** `ui/nf_architecture.png`, `ui/nf_needs.png`, `ui/nf_icds.png`
- **Fix:** Vorhandene Komponente überall verwenden.

### U-09 — MEDIUM — Tabellen verbergen wichtige Spalten

- **Beobachtung (live):** Testpläne und Änderungsanträge beginnen mit den meist leeren Spalten Priorität, Owner und Reporter. Auf 390 Pixeln sind weder Titel noch Status sichtbar. In der Benutzerverwaltung ist selbst bei 2560 Pixeln „Deaktivieren“ abgeschnitten und „Tenant-Admin zuweisen“ unsichtbar.
- **Beleg:** `mobile-390/test-plans.png`, `ui/cr.png`, `wide-2560/user-management.png`
- **Fix:** ID, Titel und Status an den Anfang, Titel fixieren. Benutzertabelle breiter anlegen und Aktionen in ein Menü.

### U-10 — MEDIUM — Kontraste und Beschriftungen unter WCAG AA

- **Messung (live, aus Screenshot-Pixeln; Schwelle 4,5:1):**

| Element | Kontrast |
|---|---:|
| Platzhalter Filterausdruck, dunkel | 3,17 |
| Platzhalter Seitenleisten-Suche, hell | 3,72 |
| Text „verifiziert“, hell | 3,77 |
| Platzhalter Listensuche, dunkel | 3,87 |
| Platzhalter Listensuche, hell | 4,40 |

- **Weiteres:** Der Knopf „+ Neuer Bedarf“ heißt für Screenreader „Bedarf-Formular öffnen“. Sprachsteuerung findet ihn unter dem sichtbaren Namen nicht (WCAG 2.5.3). Mermaid-Editor und Canvas haben keine `h1`; das Textfeld im Mermaid-Editor hat keinen Namen.
- **Fix:** Eigenes Farbtoken für Platzhalter, sichtbaren Text in den zugänglichen Namen aufnehmen, Überschriften ergänzen.

### U-11 — LOW — Schalter „Nur-Lesen“ steht auf Aus, obwohl Nur-Lesen gilt

- **Ort:** `/workflows`
- **Beleg (live):** `dark-1440/workflows.png`. Der Text daneben sagt, der Schalter aktiviere das Bearbeiten.
- **Fix:** Schalter „Bearbeiten“ nennen.

### U-12 — LOW — Pflichtfeldprüfung in Dialogen ist uneinheitlich

- **Beobachtung (live):** Testfall, ADR, Risiko, Problem und Dokument sperren den Knopf, die ersten vier markieren das leere Titelfeld schon beim Öffnen als fehlerhaft. Anforderung, Architektur, Ziel, Glossar, ICD und Diagramm melden Fehler erst beim Absenden. Testlauf zeigt die englische Browsermeldung. Nach dem Fehler springt der Fokus nur bei Architektur, Ziel und Testlauf ins Feld.
- **Beleg:** `logs/ui-dlg.txt`, `ui/dlg_test-runs_leer.png`
- **Fix:** Eine Regel: Absenden erlauben, Fehler übersetzt am Feld zeigen, Fokus dorthin setzen.

### Positiv

- Alle geprüften Dialoge setzen den Startfokus, schließen mit Escape und geben den Fokus an den Auslöser zurück.
- Sprunglink vorhanden, Fokusrahmen in der Navigation gut sichtbar.
- Leerzustände der Hauptlisten erklären den Artefakttyp und bieten eine Aktion.
- Kein seitliches Überlaufen der Gesamtseite bei 390 Pixeln in den ausgewerteten Läufen.
- Baselines im Preset `minimal` werden verständlich erklärt.

---

## 4. Konsistenz

### K-01 — MEDIUM — Aktionen je Artefakttyp unterscheiden sich

- **Beobachtung (live + Code):** Testpläne und Änderungsanträge haben auf ihren Seiten keinen Knopf zum Anlegen. Baselines nutzen „Neue Baseline“ als Nebenknopf ohne Pluszeichen, Meilensteine „Meilenstein anlegen“, die übrigen Typen „+ Neu…“. Bestätigen heißt mal „Erstellen“, mal „Speichern“, mal „Ziel anlegen“. Bei ICD und Baseline steht „Abbrechen“ rechts, sonst links.
- **Beleg:** `logs/ui-dlg.txt`, `frontend/src/components/TestPlans/TestPlansView.tsx`
- **Fix:** Gemeinsame Kopf- und Dialogkomponente; Anlegen für Testpläne ergänzen.

### K-02 — MEDIUM — Filter funktionieren überall anders

- **Beobachtung (live + Code):** Den Filterausdruck gibt es nur bei Anforderungen. Dort heißt die Archivauswahl „Lebenszyklus“, sonst „Veraltete anzeigen“. Testpläne und Änderungsanträge filtern über Spaltenköpfe. ICDs haben weder Suche noch Statusfilter.
- **Fix:** Eine gemeinsame Filterleiste. Der laufende Filter-Branch ist der passende Anlass.

### K-03 — MEDIUM — Deutsch und Englisch gemischt

- **Beobachtung (live, Sprache Deutsch):** „Probleme“ neben „Offene Issues“, „Offene Anforderungen“ neben „Offene Requirements“, „First System“, „Decomposition“, „ArchitectureElement“, „In Progress“, „Formalize“, „Current“, „Supersede durch…“. Auditor-Texte sind englisch.
- **Gegenrichtung:** Die englische Oberfläche ist auf 16 geprüften Seiten nahezu sauber. Nur bei Testplänen und Zielen stehen „Entwurf“ und „In Prüfung“.
- **Fix:** Begriffsliste festlegen und Status, Link-Typen, Artefakttypen sowie Auditor-Texte übersetzen.

### K-04 — MEDIUM — Statusnamen in der API ohne gemeinsames Schema

- **Beobachtung (live):** `draft`, `Draft`, `Entwurf`, `In Review`, `Identified`, `open`. Clients können Zustände nicht typübergreifend auswerten.
- **Fix:** Stabile technische Schlüssel, Anzeigenamen getrennt.

### K-05 — MEDIUM — Diagramme fallen aus dem Lebenszyklus heraus

- **Reproduktion (live):** Nach dem Löschen liefert ein Diagramm 404 und fehlt auch mit `include_outdated`. Reaktivieren gelingt trotzdem. Andere Typen bleiben als „outdated“ lesbar.
- **Fix:** Diagramme wie andere Artefakte archivieren.

### K-06 — MEDIUM — REST und MCP liefern verschiedene Umschläge und IDs

- **Beobachtung (live):** MCP antwortet je Typ mit `{icd}`, `{data}` oder `{need}`. `needs.read` und `icd.read` enthalten keine `artifact_id`, die andere Werkzeuge verlangen.
- **Fix:** Einheitlicher Umschlag, `artifact_id` überall ausgeben.

### K-07 — LOW — System-IDs, ETag und Versionen fehlen bei manchen Typen

- **Beobachtung (live):** Keine System-ID bei Ziel, Glossar, ICD, Änderungsantrag, Interview, Diagramm und Meilenstein; die Oberfläche zeigt teils gekürzte UUIDs. ETag nur bei Anforderung, Testfall, Dokument und Meilenstein. Keine Versionsroute für Änderungsanträge und Testpläne.

### K-08 — LOW — Unbekannter Workspace wird verschieden beantwortet

- **Beobachtung (live):** Meilensteine liefern 404, die übrigen Listen 200 mit leerem Ergebnis. Der Vergleichsendpunkt ignoriert unbekannte Parameter still.

### K-09 — LOW — Veraltete Zahl zu Link-Typen

- **Beleg (live + Code):** `/system-settings` nennt „alle 14 TraceLink-Typen“, das System hat 20. `frontend/src/i18n/locales/de.json:266-267`
- **Fix:** Zahl aus dem Katalog berechnen.

---

## 5. Visuell

**Gesamteindruck:** Ruhige Farben, klare Typografie und gute Lesbarkeit der Haupttexte in Hell und Dunkel. Die Schwächen liegen in Platzverteilung und Zuschnitt.

### V-01 — MEDIUM — Filter der Anforderungsliste sind unlesbar

- **Beobachtung (live):** Mit geöffnetem Detail zeigen fünf Auswahlfelder nur „A..“ und „S..“, auch bei 2560 Pixeln. Ohne Detail steht „Alle Kat…“, und das Suchfeld sitzt tiefer als die Nachbarfelder.
- **Beleg:** `light-1440/requirements_ID.png`, `wide-2560/requirements_ID.png`
- **Fix:** Filter in ein Menü zusammenfassen und aktive Filter als Chips zeigen.

### V-02 — MEDIUM — Inspektor schneidet Reiter ab

- **Beobachtung (live):** Bei 1440 Pixeln endet die Reiterleiste mitten in „Kommentare“, bei 2560 mitten im letzten Reiter. Auf dem Smartphone bleiben „V 0“, „D 0“, „L 0“.
- **Beleg:** `light-1440/testcases_ID.png`, `mobile-390/requirements_ID2.png`
- **Fix:** Reiter umbrechen oder als Symbole mit Tooltip anzeigen.

### V-03 — MEDIUM — Seitenleiste verschenkt Platz

- **Beobachtung (live):** Fünf feste Knöpfe belegen bei 900 Pixeln Höhe etwa ein Drittel. Rund die Hälfte der Navigation ist verborgen, der aktive Eintrag oft ebenfalls. Der Suchplatzhalter ist abgeschnitten.
- **Beleg:** `light-1440/connections.png`
- **Fix:** Sprache, Theme, Profil und Abmelden in ein Benutzermenü; aktiven Eintrag in den sichtbaren Bereich rollen.

### V-04 — MEDIUM — Listen und Seitenköpfe folgen keinem Raster

- **Beobachtung (live):** Je nach Typ ein- oder zweizeilige Zeilen, Karten oder Tabellen. Architektur zeigt keinen Status. Einstellungen, Benutzerverwaltung und Änderungsantrag sind zentriert oder eingerückt, andere Seiten linksbündig. Der Fokusknopf rutscht bei Import und System-Einstellungen in eine eigene Zeile.
- **Beleg:** `light-1440/import.png`, `light-1440/system-settings.png`, `light-1440/user-management.png`

### V-05 — LOW — Einzelne Elemente ignorieren den Dunkelmodus

- **Beleg (live):** Link-Typen als weiße Pillen in `dark-1440/traceability.png`, helle Mermaid-Knoten in `dark-1440/diagrams_ID_mermaid.png`, neutralschwarze Workflow-Fläche neben Dunkelblau in `dark-1440/workflows.png`.

### V-06 — LOW — Attribut-Katalog wirkt unfertig

- **Beleg (live):** `light-1440/attributes_Requirement.png`. Browser-Standardfelder statt eigener Komponenten, zwei unbeschriftete Kontrollkästchen je Zeile.

### V-07 — LOW — Technische Werte in der Oberfläche

- **Beobachtung (live):** „P30D“ und Workspace-UUID bei den Metriken, „33.3 %“ mit Punkt, Antragsteller als „d1a68c32“, ISO-Datum bei Meilensteinen, API-Pfad im Hilfetext eines Formularfelds.
- **Beleg:** `light-1440/metrics.png`, `ui/cr_detail.png`, `ui/edit_req.png`

### V-08 — LOW — Schwebender Knopf verdeckt Inhalte

- **Beobachtung (live):** Der Interview-Knopf überdeckt im Mermaid-Editor den Speicherstatus und auf dem Smartphone Tabellenzellen.
- **Beleg:** `light-1440/diagrams_ID_mermaid.png`, `mobile-390/user-management.png`

---

## 6. Priorisierte Maßnahmen

| Priorität | Maßnahme | Befunde |
|---|---|---|
| **P0, vor dem nächsten Release** | Mermaid-Editor reparieren, Autosave absichern | F-01 |
| | Beenden des Workers zeitlich begrenzen, danach 503 neu messen | F-02, F-08 |
| **P1, nächster Zyklus** | Versionsspeicher vollständig machen und überall nutzen | F-03, F-04 |
| | Versionsprüfung für ICD und Testlauf | F-05 |
| | Reaktivieren von Zielen absichern | F-06 |
| | Schutz vor Eingabeverlust in allen Formularen | U-01 |
| | Workspace-Umschalter nach oben | U-02, V-03 |
| | Mobile Anforderungsliste reparieren | U-03 |
| | ADR zum Link-Typ für Schnittstellen | F-07 |
| **P2, geplant** | Änderungsgrund zentral durchsetzen, „verifiziert“ korrigieren | F-09, F-10 |
| | Gemeinsame Komponenten für Filter, Fehler, Dialoge, Seitenkopf | U-07, U-08, U-12, K-01, K-02, V-01, V-04 |
| | Begriffe und Statusnamen vereinheitlichen | K-03, K-04, F-11 |
| | Kontraste und zugängliche Namen | U-10 |
| **P3, laufend** | Übrige MEDIUM- und LOW-Befunde | Rest |

F-03 sollte früh kommen: Jede Änderung bis zum Fix hinterlässt eine unvollständige Historie.

---

## 7. Testabdeckung und Lücken

**Geprüft:**

- 37 Hauptrouten und 18 Detailrouten in Hell, Deutsch, 1440 Pixel. Alle Screenshots liegen vor; einzeln betrachtet wurden die wichtigsten. Einige zeigen wegen F-02 und F-08 nur den Lade- oder Fehlerbildschirm.
- Auswahl wichtiger Routen: 390 Pixel (15), Dunkel (10), Englisch (16), 2560 Pixel (5), leerer Workspace im Preset `minimal` (14).
- 17 Anlegen-Dialoge mit Tastatur, Fokus und Escape, bei den meisten auch leeres Absenden.
- Unbekannte IDs für zwölf Typen, simulierte Serverfehler auf fünf Seiten.
- REST-Abläufe je Artefakttyp, Baselines, Suche; stichprobenartig MCP.
- Anlegen einer Anforderung über die Oberfläche. Das Speichern einer Änderung endete korrekt an der Pflichtangabe des Änderungsgrunds und wurde nicht bis zum Erfolg durchgespielt.

**Nicht geprüft:**

- Rollen und Rechte: alles lief als Admin. Leser, Prüfer, Mandantentrennung und Vier-Augen-Prinzip sind offen.
- KI-Funktionen, Import und Export (CSV, ReqIF, PDF), Backup und Wiederherstellung, Kommentare, Benachrichtigungen, Work Items.
- Bearbeiten über die Oberfläche für andere Typen als Anforderungen, Diagramm-Canvas, Graph-Editor, Ziehen und Ablegen.
- Schreibende MCP-Aufrufe und die Gleichheit aller 377 Werkzeuge mit REST.
- Automatisierter axe-Lauf und Screenreader: ein axe-Lauf hätte Skriptausführung im Browser gebraucht, die hier gesperrt ist. Kontraste sind Stichproben.
- Andere Browser, Tablet-Breite, andere Farbthemen, installierte App, Android-App.
- Lasttest und Verhalten mit großen Datenmengen.
- Ob das im Audit vom 2026-12-20 gemeldete Verhalten bei fremden Workspaces (403 statt 404) behoben ist.

**Randbeobachtungen zur Umgebung, keine Produktbefunde:**

- PostgreSQL lief am 2026-12-22 gegen 01:00 UTC etwa 100 Sekunden in eine Crash-Recovery, ebenso am 2026-12-21 um 17:48. Ursache unbekannt, der Host war stark ausgelastet.
- `/health/` meldete eine Warnung wegen 740 abgelaufener Outbox-Reservierungen in 24 Stunden.
- Das in `e2e/TESTING.md` genannte Passwort passt nicht zum laufenden Stack.

---

## 8. Angelegte Testdaten

Bestehende Daten wurden nicht verändert. Die folgenden Daten bestehen weiter:

| Workspace | ID | Inhalt |
|---|---|---|
| AUDIT 2026-12-22 extended | `5a02f360-2ed8-443b-b47e-33fec6f81ef9` | Artefakte aller geprüften Typen mit „AUDIT“ im Namen, 2 Baselines, Testläufe, 1 Interview, Meilensteine, Trace-Links |
| AUDIT 2026-12-22 leer (standard) | `bf06710c-b078-434d-a1dd-fc089942d6e7` | leer |
| AUDIT 2026-12-22 leer (minimal) | `62fa29a8-6f41-43cf-a97e-e1eff4087fec` | leer |

Im ersten Workspace wurde die Sprache kurz auf Englisch und wieder auf Deutsch gestellt. Der Inhalt von „AUDIT Diagramm“ wurde durch den Test zu F-01 überschrieben. Alle drei Workspaces können gelöscht werden.
