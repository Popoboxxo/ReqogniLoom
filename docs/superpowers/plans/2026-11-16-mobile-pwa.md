---
type: PLAN
title: "Mobil bedienbar und installierbar — Umsetzung M0–M9"
status: accepted
date: 2026-11-16
decided: 2026-11-16
author_agent: planner
language: de
spec: "docs/superpowers/specs/2026-11-16-mobile-pwa-design.md"
related_issues: []
branch_basis: "origin/main fe34e583, Worktree .tmp/wt-mobile-pwa, Branch docs/mobile-pwa-plan"
pipeline_stages:
  implement: 1
---

# Mobil bedienbar und installierbar — Umsetzungsplan (M0–M9)

**Stand 2026-11-16: M0–M9 weitgehend umgesetzt.** Die Schnitte M6–M9 sind mit den in
`docs/features/mobile-and-pwa.md` ausgewiesenen Grenzen geliefert (Touch-Pan/Zoom in
Diagramm/Canvas, Filter-Sheet <640 px, allgemeine klebende Sammelleiste, Inspector-Sheet erst
<640 px; REQ-211/212/215 daher „Teilweise"). Gerenderte Abnahmen — 390-px-Screenshots,
Chrome-Install-Prompt, Lighthouse und der manuelle Android-Installationsnachweis — benötigen
einen laufenden Stack / echte Geräte und stehen aus.

**Belege:** Die M6–M9-Folge ist in `main` **gemergt** — `4aa5f956`
(feat(mobile): finish responsive shell and installable PWA), `fbb95e86`
(fix(mobile): make mobile entry list-first and repair CI gates), `fe9ae303`
(test(mobile): skip empty seeded list routes in E2E smoke); Docs-Merge `c27d172a`.
Die früheren Belege `a9dd6a49`, `dc03bb19`, `1dba30c4` markieren den Ausgangspunkt.
Strukturelle Gates und statische/gemockte Tests sind grün; eine **gerenderte Geräteabnahme
liegt weiterhin nicht vor** (Stand bei Schnitt, nicht erneut verifiziert).

**Goal:** Die SPA auf Telefonbreite (360–430 px) bedienbar machen und als installierbare PWA
auf Android ausliefern — in zehn einzeln lieferbaren Schnitten. Nach **M1** ist die App
installierbar (ohne Offline-Hülle), nach **M2** startet sie auch bei wackligem Netz, nach
**M5** ist Liste → Detail auf jedem Artefakt-Pfad benutzbar, nach **M8** ist keine Route mehr
horizontal verschoben.

**Architecture:** Kein zweiter Codebaum. Ein Manifest + ein Service Worker (Build-Zeit
generiert, `vite-plugin-pwa`) als Hülle; darunter die bestehende React-SPA. Mobil ist eine
Darstellung derselben Komponenten über die dokumentierten Breakpoints
(`--bp-lg` 1024, `--bp-md` 768, neue Dichte-Stufe `--bp-sm` 640). Der Legacy-SplitView wird
mobil repariert (zwei getrennte Zustände), nicht ersetzt; `ConceptSplitView` bleibt ungenutzt,
bis O1 entschieden ist.

**Tech Stack:** React 19 + TypeScript 5.5 (strict) + Vite 8 + Vitest 5, CSS Modules +
`styles/tokens.css`, Playwright (Chromium, neu: Pixel-7-/iPhone-13-Projekte), nginx 1.31,
`vite-plugin-pwa` (Workbox) als einzige neue Abhängigkeit.

**Spec:** `docs/superpowers/specs/2026-11-16-mobile-pwa-design.md` (beschlossen 2026-11-16,
Entscheidungen in §5 und §11 der Spec; Zusammenfassung in §13 dieses Plans).

**Nicht in diesem Plan:** Offline-Schreibbetrieb/Sync-Queue (Spec §2), Play-Store-Paket (O3),
Migration auf `ConceptSplitView` (O1), Redesign der Mobil-IA (Spec §4.1 ist bindend),
Backend/REST/MCP (keine Änderung außer der Präferenz-Registrierung in M3 — Tool-Zahl bleibt,
alle Drift-Gates unberührt).

---

## 0. Globale Constraints

- **Layer-Disziplin unverändert:** keine Änderung an `backend/`, `rest_api/`, `mcp_server/`.
  Damit sind `test_tool_manifest_drift.py` und `test_entity_surface_parity.py` per Konstruktion
  grün; wer hier etwas ändert, hat den Auftrag verlassen. Einzige Ausnahme (M3): die
  Registrierung des Präferenzschlüssels `ui.pwa.install_dismissed` im bestehenden Katalog —
  keine Migration, kein Tool, kein API-Vertrag.
- **Keine Rohwerte in Komponenten:** Farben/Größen aus `styles/tokens.css`; `@media`-Werte
  müssen den dokumentierten Tokens entsprechen (`tokens.css:904-912` sagt das ausdrücklich).
  Neue Werte nur als Token (z. B. `--bp-sm: 640px`).
- **i18n:** kein englisches Literal in einer DE-Ansicht. Jedes neue Bedienelement bekommt
  Schlüssel in **beiden** Sprachdateien (`frontend/src/i18n/`).
- **`data-testid` auf jedem neuen interaktiven Element** (E2E-Pflicht, AGENTS.md).
- **A11y bleibt Gate:** `e2e/tests/a11y-smoke.spec.ts` läuft zusätzlich bei 390 px; Touch-Ziele
  ≥ 44 px; Fokus-Falle des Drawers (`SidebarNavigation`) darf nicht regressieren.
- **Druckansicht bleibt:** `@media print`-Regeln (u. a. `Documents.module.css`) dürfen durch
  neue mobile Regeln nicht überschrieben werden — Drucktests in M9.
- **Kein `100vh` mehr** in Shell/Editoren (Spec §7.1); `dvh` mit `vh`-Fallback.
- **SW fasst `/api/` und `/mcp/` nie an** (Spec §8) — das ist die härteste Regel des Plans.
- **Jede Scheibe ist allein mergebar** und lässt die App in beiden Zuständen funktionsfähig
  (installierbar ohne SW, SW ohne Install-UI, mobil repariert ohne Tabellen-Politur).

## 1. Schnitt-Übersicht

| # | Schnitt | Agent | Depends on | Mergebar allein? | Aufwand |
|---|---|---|---|---|---|
| M0 | Messbasis: mobile Playwright-Projekte + Ist-Audit | e2e-tester | — | **ja** (nur Tests) | 0,5 d |
| M1 | PWA-Grundgerüst: Manifest, Icons, `index.html`, nginx | frontend-component-engineer | — | **ja** — danach installierbar | 1 d |
| M2 | Service Worker + Offline-Hülle + Update-Hinweis | senior-developer | M1 | ja | 1 d |
| M3 | Installations-UX (Android-Prompt, iOS-Anleitung, Einstellungen) | frontend-component-engineer | M1 | ja | 0,75 d |
| M4 | Shell/Höhen/Safe-Areas | frontend-component-engineer | — | ja | 0,5 d |
| M5 | SplitView mobil: Zustand, Zurück-Schritt, i18n | senior-developer | M4 | ja | 1,5 d |
| M6 | Listen, Filter, Zeilenaktionen, Tabellen | frontend-component-engineer | M4 | ja | 1,5 d |
| M7 | Detail-/Editorflächen und Inspector als Sheet | frontend-component-engineer | M5 | ja | 1,5 d |
| M8 | Schwere Ansichten: Verbindungsbaum, Matrix, Diagramm/Canvas | senior-developer | M6 | ja | 2 d |
| M9 | Abnahme, Doku, CI-Verdrahtung | validator + technical-writer | M1–M8 | ja | 0,5 d |

Gesamt ≈ **10,75 Tage** (ohne O1-Migration). M1–M4 sind der schnelle Weg zu „installierbar und
nicht mehr kaputt"; M5–M8 sind die eigentliche Mobil-Arbeit.

---

## 2. M0 — Messbasis

**Ziel:** Vor der ersten Zeile Produktivcode ist belegt, was kaputt ist — statt es zu glauben.
**Stand 2026-11-16: umgesetzt.** Stand bei Schnitt: 3 Projekte; Playwright listete rund
450 Tests (ein Reviewer zählte 452) — die Zahl driftet und wurde nicht erneut verifiziert.
Die mobile Suite läuft nur in `mobile-chrome` und `mobile-safari`. Gerenderte
Baseline-Screenshots fehlen, solange kein Stack läuft (siehe
`docs/plans/mobile-baseline-2026-11.md`).

- [x] `e2e/playwright.config.ts`: Projekte `mobile-chrome` (`devices['Pixel 7']`) und
      `mobile-safari` (`devices['iPhone 13']`) ergänzen; Desktop-Projekt unverändert lassen.
- [x] `e2e/tests/mobile-smoke.spec.ts`: Login, Dashboard, `/requirements`, `/documents`,
      `/traceability`, `/connections`; je Route Assertion
      `document.documentElement.scrollWidth <= clientWidth + 1` und ein Screenshot
      `mobile-<route>.png` (nur `toHaveScreenshot` im mobilen Projekt).
- [x] `e2e/helpers/mobile.ts`: `expectNoHorizontalDocumentScroll(page)` und
      `openFirstListItem(page)` (kapselt die zwei Zeilen-Konventionen
      `aria-selected`/`aria-pressed`).
- [x] `docs/plans/mobile-baseline-2026-11.md` (neu, kurz): Ist-Audit je Route — was bricht,
      mit Screenshot-Verweis und `pfad:zeile`. Ergebnis wird zur Abhakliste für M4–M8.
- [x] CI: die mobile Suite als eigener Shard einhängen (`.github/workflows/playwright.yml`),
      damit sie nicht am Desktop-Shard hängt.

**DoD:** Suite läuft lokal und in CI; der Baseline-Bericht nennt je Route mindestens einen
Befund oder belegt Abwesenheit. **Kein** Produktivcode in diesem Schnitt.

---

## 3. M1 — PWA-Grundgerüst (installierbar)

**Ziel:** Chrome/Android bietet „App installieren" an; die installierte App startet standalone.
Noch ohne Service Worker — das ist laut Spec §3.3 zulässig und hält den Schnitt klein.
**Stand 2026-11-16: umgesetzt.** Vitest 9/9 grün, `tsc --noEmit` grün, `nginx -t` grün,
`check-nginx-headers.sh` gegen einen nginx-Testcontainer grün. Lighthouse-/Geräte-Check
stehen noch aus (kein Stack / kein Android-Gerät in dieser Sitzung).

- [x] `frontend/public/icons/` anlegen: `icon.svg` (Master, „RL"-Monogramm nach O2/E6 —
      Farben `--color-primary` auf `--color-nav-bg` aus `tokens.css`, 20 % Innenabstand),
      `icon-192.png`, `icon-512.png`, `maskable-512.png` (Safe-Zone 40 % Radius, Motiv
      vollständig innerhalb), `apple-touch-180.png` (deckend, ohne Transparenz — iOS zeigt
      sonst Schwarz).
- [x] `frontend/public/manifest.webmanifest` nach Spec §6.1.
- [x] `frontend/index.html` nach Spec §6.2 (`viewport`, `manifest`, `theme-color` hell/dunkel,
      `apple-touch-icon`, `mobile-web-app-capable`). `viewport-fit=cover` **und**
      `interactive-widget=resizes-content` in **einem** `content`-Attribut.
- [x] `frontend/src/config/app-name.ts` bleibt die Namensquelle; `name`/`short_name` im
      Manifest müssen dazu passen (Test: `frontend/src/test/pwa-manifest.test.ts` liest die
      Datei per `fs` und vergleicht mit dem Default `"ReqogniLoom"`; bei gesetztem
      `VITE_APP_NAME` ist der Test bewusst tolerant und prüft nur Nicht-Leere).
- [x] `frontend/src/test/pwa-icons.test.ts`: liest PNG-Header (Bytes 16–24) und prüft
      192×192, 512×512, 180×180 — kein Bild-Decoder, keine neue Abhängigkeit.
- [x] `frontend/nginx.conf`: `location = /manifest.webmanifest` mit
      `Cache-Control: no-cache` + `include /etc/nginx/snippets/security-headers.conf;`;
      `webmanifest` in die MIME-Auslieferung (nginx `mime.types` deckt es ab — im
      Container-Test verifizieren).
- [x] `frontend/scripts/check-nginx-headers.sh`: Manifest-Pfad in die geprüften Routen
      aufnehmen (Header + Content-Type), damit die Regression aus RB-D02 nicht zurückkommt.
- [x] `docs/features/mobile-and-pwa.md` (neu): Installation auf Android/iOS, was die App
      offline kann (in M1: nichts), wie man sie deinstalliert.

**Tests:** Manifest-JSON valide, Icon-Maße, `curl`-Smoke im CI (`nginx-headers-smoke`-Job
erweitert), Lighthouse-Manualcheck in Chrome DevTools (Application → Manifest: „Installable").

**DoD:** Chrome/Android zeigt Installations-Promotion, WebAPK landet auf dem Home-Screen,
Start ist standalone, Name/Icon korrekt. Keine Änderung an CSP, keine neue Dependency.

---

## 4. M2 — Service Worker und Offline-Hülle

**Ziel:** Die installierte App startet sofort und zeigt bei fehlendem Netz eine ehrliche Hülle
statt einer Browser-Fehlerseite. **Keine** Fachdaten im Cache.

- [x] `vite-plugin-pwa` als `devDependency`; `frontend/vite.config.ts`:
      `registerType: "prompt"`, `injectRegister: null` (manuelle Registrierung in
      `frontend/src/pwa/register.ts`),
      `workbox.navigateFallback: "/index.html"`,
      `navigateFallbackDenylist: [/^\/api\//, /^\/mcp\//, /^\/admin\//, /^\/static\//]`,
      `globPatterns: ["**/*.{js,css,html,woff2,png,svg,webmanifest}"]`,
      `cleanupOutdatedCaches: true`.
- [x] Explizite Laufzeitregeln (Spec §6.3): `NetworkOnly` für `/api/`, `/mcp/`;
      `CacheFirst` für `/assets/`; `StaleWhileRevalidate` für Icons/Manifest. **Kein**
      `NetworkFirst` auf API-Pfaden, auch nicht als „nur lesend".
- [x] `frontend/src/pwa/register.ts`: Registrierung, `updatefound`-Erkennung, Export
      `applyUpdate()`/`onUpdateAvailable()`; in `index.tsx` eingehängt (nicht in `App.tsx`,
      damit Tests ohne SW laufen).
- [x] `frontend/src/components/shared/PwaNotices/PwaNotices.tsx`: Update-Banner „Neue Version
      verfügbar — jetzt neu laden" (`pwa-update-banner`), i18n DE/EN, `role="status"`, kein
      Auto-Reload. *(Plan-Namen `shared/UpdateBanner/` und `shared/OfflineNotice/` gibt es so
      nicht — beide Hinweise liegen in `PwaNotices`.)*
- [x] `frontend/src/components/shared/PwaNotices/PwaNotices.tsx`: Offline-Banner bei
      `navigator.onLine === false` („Offline — Änderungen können nicht gespeichert werden"),
      `data-testid="offline-notice"`; verschwindet bei `online`. Test:
      `frontend/src/test/PwaNotices.test.tsx`.
- [x] Logout-Pfad (`frontend/src/context/AuthContext.tsx`): Cache-Löschung beim Logout.
      **Abweichung:** kein `postMessage` an den SW nötig — Seite und Worker teilen sich
      denselben Cache-Storage; `caches.delete()` auf der Seite reicht (Test in `pwa-runtime.test.ts`).
- [x] `frontend/src/test/pwa-sw-policy.test.ts`: liest die generierte
      `vite.config.ts`-Konfiguration (bzw. die exportierte `workbox`-Konstante) und asserted,
      dass `/api/` und `/mcp/` in `navigateFallbackDenylist` stehen **und** in keiner
      Laufzeitregel mit Cache-Strategie auftauchen. Der Test ist der Wächter gegen den
      Datenschutz-Fehler aus Spec §8.
- [x] `frontend/nginx.conf`: `location = /sw.js` mit `no-cache, no-store, must-revalidate`,
      Security-Header-Include; `check-nginx-headers.sh` prüft zusätzlich die Cache-Direktive.
- [x] `docs/features/mobile-and-pwa.md` fortschreiben: Cache-Inhalt, Update-Verhalten,
      Logout-Löschung.

**Tests (tatsächlich vorhanden, statisch/gemockt):** `frontend/src/test/pwa-sw-policy.test.ts`
prüft die `vite.config.ts`-Richtlinie (`/api/`, `/mcp/` in `navigateFallbackDenylist`, keine
Cache-Strategie), `pwa-runtime.test.ts` die Logout-Cache-Löschung und `PwaNotices.test.tsx` die
beiden Banner. **Kein** E2E `pwa.spec.ts` — die Datei existiert nicht; Offline-Verhalten und
Update-Banner wurden nicht in einem echten Browser gegen einen laufenden Stack geprüft.

**DoD:** Offline-Start zeigt Shell statt Netzfehler; ein Logout hinterlässt keinen API-Eintrag
im Cache; Update wird nie ungefragt eingespielt.

---

## 5. M3 — Installations-UX

**Ziel:** Ein sichtbarer Weg in die Installation, der auf Android wirklich installiert und auf
iOS ehrlich erklärt.

- [x] `frontend/src/hooks/useInstallPrompt.ts`: fängt `beforeinstallprompt`, hält das Event,
      meldet `canInstall`; `promptInstall()` ruft `prompt()` und wertet `userChoice` aus;
      erkennt `display-mode: standalone` (`matchMedia`) und blendet danach aus.
- [x] `frontend/src/components/shared/InstallApp/InstallAppEntry.tsx`
      (`data-testid="install-app"`): im Sidebar-Fuß und in `UserProfileSettings`; auf
      Nicht-Chromium öffnet er eine `Dialog`-basierte Anleitung mit der Teilen-Anleitung für
      iOS — kein toter Knopf. *(Plan-Namen `NavigationShell/InstallAppButton.tsx` und
      `InstallInstructionsSheet` gibt es so nicht.)*
- [x] „Nicht mehr fragen": Präferenz `ui.pwa.install_dismissed` über den bestehenden
      Präferenzdienst (Muster: `frontend/src/api/preference-values.ts`,
      `ui.connection_view.*`), inkl. Backend-Registrierung — **Ausnahme von „kein Backend"**:
      die Präferenz ist Nutzerzustand, kein Fachdatum; Registrierung in
      `backend/auth_tenancy/apps.py` und Test in `test_preference_keys_ordering.py`.
- [x] i18n: `pwa.install.*` in DE und EN.
- [x] `frontend/src/test/useInstallPrompt.test.ts`: Event-Reihenfolge, `userChoice`-Ausgänge
      (`accepted`/`dismissed`), Standalone-Erkennung, Dismiss-Persistenz.

**DoD:** Auf Android führt der Knopf zur echten Installation; nach Installation ist der Knopf
weg; auf iOS erklärt das Sheet den Weg; ein abgelehnter Prompt wird respektiert und nicht
erneut aufgedrängt.

---

## 6. M4 — Shell, Höhen, Safe-Areas

**Ziel:** Nichts verschwindet mehr hinter der mobilen Browser-Leiste oder der Tastatur.

- [x] `AppShell.module.css:7` → `height: 100dvh` (mit `100vh` davor als Fallback),
      `.main`-Padding unter 640 px auf `--space-3`/`--space-4`.
- [x] `SidebarNavigation.module.css:16` (`100vh` → `dvh`), Drawer-Breite `min(85vw, 320px)`,
      `padding-top: env(safe-area-inset-top)`, Schließen bei Routenwechsel (falls nicht schon
      vorhanden: `NavigationShell`-Test ergänzen).
- [x] `LoginPage.module.css:10` → `100dvh`; Formular `min-width` durch `width: min(100% - 2*var(--space-4), 420px)` ersetzen (320 px Mindestbreite bricht auf 360-px-Geräten mit Tastatur).
- [x] `WorkflowEditor.module.css:17,1106`, `DiagramGraphEditor.module.css:17`,
      `SystemSettings.module.css:51`: `100vh` → `100dvh` in den `calc()`-Ausdrücken.
- [x] Detailspalten-Fuß: `padding-bottom: env(safe-area-inset-bottom)` für die klebende
      Speicherleiste (Vorbereitung für M7).
- [x] `frontend/src/test/mobile-shell.test.ts`: statische Assertions auf `dvh` und
      `env(safe-area-inset` in den vier Dateien (Muster: bestehender
      `Dialog.test.tsx:628-650` prüft CSS-Inhalte genauso).

**DoD:** Auf Pixel 7 und iPhone 13 (Playwright-Geräteprofile) ist die Fußzeile jeder Route
vollständig sichtbar; Tastatur-Test in M0-Screenshot nachvollzogen.

---

## 7. M5 — SplitView mobil (Kern)

**Ziel:** Detail ersetzt die Liste mit einem echten Zurück-Schritt — auf allen 17 Aufrufern,
ohne sie einzeln umzubauen.

- [x] `SplitView.tsx`: `isResponsiveCollapsed` in zwei Zustände zerlegen:
      `isMobile` (Breakpoint, via bestehendem Resize-Effekt) und
      `mobilePane: "list" | "detail"`.
- [x] Mobil rendert **entweder** Liste **oder** Detail (`display: none` für die versteckte
      Seite, nicht unmounten — Scroll-Position); die Tab-Leiste
      (`MOBILE_TAB_ROW_STYLE`) entfällt.
- [x] Zurück-Schritt: `data-testid="splitview-back"`, `aria-label` aus i18n, sichtbar nur
      mobil, an derselben Kopfzeile wie der Detailtitel (Portal-Slot `detailBack`? — Umsetzung
      im Primitiv: ein `SplitView`-eigener Kopfstreifen über dem Detail, damit kein Aufrufer
      angefasst werden muss).
- [x] Auswahl-Kopplung: Wechsel von `rightPanel`/`detail`-Inhalt (Prop-Identität) schaltet
      `mobilePane` auf `"detail"`; ein Zurück setzt `"list"` und fokussiert die zuletzt
      gewählte Zeile (`[aria-selected="true"], [aria-pressed="true"]`).
- [x] i18n: `splitView.list`, `splitView.detail`, `splitView.back` (DE/EN); die englischen
      Literale `List`/`Detail` entfernen.
- [x] Tests: `frontend/src/test/SplitView.mobile.test.tsx` — Zustandsmaschine
      (`isMobile` × `mobilePane` × Detail vorhanden), Breakpoint-Wechsel setzt `mobilePane`
      zurück, Scroll-Position bleibt, Labels aus i18n.
- [x] E2E: `e2e/tests/mobile-list-detail.spec.ts` über `/requirements`, `/needs`, `/risks`,
      `/issues`, `/adrs`, `/testcases`, `/glossary`, `/baselines`: Zeile öffnen → Detail
      sichtbar, Liste nicht → Zurück → Liste sichtbar, gewählte Zeile im Blick.

**DoD:** Auf 390 px ist jeder Artefakt-Pfad Liste → Detail → Zurück bedienbar; kein
horizontaler Overflow; DE-Oberfläche ohne englische Labels.

---

## 8. M6 — Listen, Filter, Zeilenaktionen, Tabellen

**Ziel:** Finden und Auswählen funktioniert mit dem Daumen.

- [x] `ListToolbar.module.css`: unter 640 px Suche volle Breite, Filter in zwei Zeilen
      (statisch geprüft in `mobile-surfaces.test.tsx`). **Offen:** „Weitere Filter" als Sheet —
      es gibt nur den zweizeiligen Umbruch, kein Filter-Sheet.
- [ ] `ArtifactRow`: Zeilenaktionen als sichtbares Kebab (`data-testid="row-actions"`), Sheet
      unter 640 px — **offen**: `row-actions`-Testid und Sheet existieren nicht; nur die
      Hover-only-Stellen in `WorkflowEditor`/`DiagramGraphEditor` sind aufgelöst.
- [x] `ArtifactTable.module.css`: erste Spalte `position: sticky; left: 0` mit
      Hintergrund-Token, Kopfzeile sticky; `overflow: auto` bleibt der Scroll-Ort.
- [ ] Sammelleiste: klebt über `safe-area-inset-bottom`, solange Auswahl besteht
      (`data-testid="bulk-bar"`) — **offen**: keine allgemeine klebende Sammelleiste; nur die
      Dokument-Speicherleiste ist klebend und safe-area-bewusst.
- [x] Hover-only-Stellen aus Spec §3.2 (B4) auflösen: `WorkflowEditor.module.css:550`,
      `DiagramGraphEditor.module.css:480`, `AllocationGraph.module.css:231` — unter
      `@media (hover: none)` dauerhaft sichtbar.
- [x] Tests: `frontend/src/test/mobile-surfaces.test.tsx` (statische CSS-Assertions für
      Filterumbruch, sticky Spalte, `@media (hover: none)`). **Offen:** E2E-Filter-Sheet und
      E2E-Sammelleiste auf 390 px — keine Sheet-/Bar-Implementierung, keine entsprechende
      E2E-Datei.

**DoD:** Jede Aktion einer Listenzeile ist ohne Hover erreichbar; Filter bleiben lesbar; keine
Tabelle schiebt das Dokument.

---

## 9. M7 — Detail- und Editorflächen

**Ziel:** Bearbeiten auf dem Telefon ist langsam, aber möglich — oder sichtbar nicht angeboten.

- [x] Formulare einspaltig unter 768 px (gemeinsame Primitives:
      `shared/ArtifactForm`, `shared/CreateFormFields`, `FormField`).
- [x] Klebende Speicherleiste im Detail über der Safe-Area (real: `DocumentSaveBar`,
      `data-testid="document-save-bar"`, Sticky-Regel in `Documents.module.css:691`);
      `useSaveShortcut` bleibt zusätzlich (Desktop), kein Ersatz.
- [x] Inspector als Bottom-Sheet (Dialog-Primitiv), Trigger im Detailkopf — **unter 640 px**,
      nicht schon unter 768 px (`shared/Dialog/Dialog.module.css:159`, `@media (max-width:
      640px)`).
- [x] `MarkdownField`-Toolbar horizontal scrollbar (kein Umbruch in drei Zeilen).
- [x] Editoren mit vielen Feldern (`RequirementEditors`, `ArchitectureEditors`,
      `TestCaseEditors`): Abschnitts-Reihenfolge unverändert, nur Darstellung; kein
      Collapse-Verhalten neu erfinden.
- [x] Unit: `FormField`/`ArtifactForm` CSS-Assertions; E2E: Bearbeiten + Speichern auf
      `mobile-chrome` für Requirement und Testfall.

**DoD:** Anlegen/Bearbeiten/Speichern eines Requirements und eines Testfalls ist auf 390 px
ohne Zoom möglich; die Speicherleiste ist immer erreichbar.

---

## 10. M8 — Schwere Ansichten

**Ziel:** Kein kaputter Editor, keine zwei 180-px-Bäume, keine unlesbare Matrix.

- [x] `ConnectionView`: unter 768 px Tabs `Anforderungen`/`Architektur` (Umschalter wie
      Modus-Leiste, `data-testid="allocation-trees-tabs"`), Kanten als Textzeile je Zeile
      (bestehende Zieltexte in `AllocationTreesRenderer`), Overlay aus (keine Messung über
      verdeckte Spalten).
- [x] `PermissionMatrix`/`WorkflowPermissionsSection`: `min-width: 520px` bleibt, aber in
      einem `overflow-x`-Container mit fixierter erster Spalte und Hinweis
      („horizontal scrollen") — kein Quetschen.
- [x] `MetricsDashboard`: Kacheln unter 768 px einspaltig, Diagramme `min-height` statt fester
      Höhe.
- [x] `DiagramGraphEditor`/`CanvasEditor`: im mobilen Modus **read-only** mit Hinweis
      `data-testid="editor-desktop-hint"` („Bearbeiten am Desktop") via `DesktopOnlyHint`;
      Speichern/Anlegen deaktiviert.
- [ ] Touch-Pan + Pinch-Zoom (Pointer Events) — **offen**: es existiert nur der
      `DesktopOnlyHint`, keine Touch-Gesten-Implementierung.
- [x] `TraceabilityView`: Zellinhalte umbrechen nicht, Container scrollt, Kopfspalte sticky.
- [x] Statische/mocked Nachweise: `frontend/src/test/mobile-surfaces.test.tsx` prüft Tabs,
      `DesktopOnlyHint`, Read-only-Hinweis und die sticky Spalte. **Kein** E2E
      `mobile-heavy-views.spec.ts` — die Datei existiert nicht; gerenderte Abnahme auf
      `/connections`, `/traceability`, `/metrics`, `/diagrams` steht aus.

**DoD:** Jede schwere Ansicht ist auf 390 px lesbar und navigierbar; wo Bearbeiten nicht
sinnvoll ist, sagt die Oberfläche das, statt es halb zu können.

---

## 11. M9 — Abnahme, Doku, CI

- [x] `docs/features/mobile-and-pwa.md` final: Gerätematrix, Installation Android/iOS,
      Offline-Grenzen (Hülle only, E1/E2), Update-Banner (O4), **kein** Play-Store-Paket (O3),
      Hinweis, dass iOS nur in Emulation geprüft wurde (O5), und bekannte Einschränkungen
      (schwere Editoren read-only).
- [x] `docs/REQUIREMENTS.md`: Abschnitt „Mobile Oberfläche und installierbare PWA (M1–M9)"
      mit REQ-209 … REQ-215; Status REQ-209/210/213/214 `Done`, REQ-211/212/215 `Teilweise`
      (offene Reste im Beschreibungstext, Status nur in der Status-Spalte).
- [x] `docs/superpowers/specs/index.md` und `docs/superpowers/plans/index.md`: Status
      „mostly implemented / largely implemented" mit Belegen — M6–M9-Folge **gemergt** in
      `4aa5f956`, `fbb95e86`, `fe9ae303`; Docs-Merge `c27d172a` (frühere Belege
      `a9dd6a49`, `dc03bb19`, `1dba30c4`). Keine gerenderte Geräteabnahme belegt;
      residual limits bleiben ausgewiesen. Strukturelle Gates grün, gerenderte Nachweise offen.
- [x] CI: mobile Shard in `.github/workflows/playwright.yml`, `check-nginx-headers.sh`-Job um
      Manifest/SW erweitert, `pwa-manifest.test.ts` in der normalen Vitest-Suite.
- [x] Druckansicht prüfen (`e2e/tests/document-reading-view.spec.ts` und Print-CSS): die neuen
      mobilen Regeln dürfen `@media print` nicht verändern.
- [x] Abschluss-Notiz in `docs/plans/mobile-baseline-2026-11.md`: welche Baseline-Befunde
      geschlossen wurden, welche bewusst offen bleiben (mit Begründung).

**DoD:** Jede Zeile der Abnahmekriterien aus Spec §9 ist belegt (Test, Screenshot oder
manueller Geräte-Nachweis); Dokumentation beschreibt den ausgelieferten Stand, nicht den
geplanten.

### Stand 2026-12-03 — was an gerendertem Nachweis fehlt und was nicht automatisierbar ist

Geprüft, nicht behauptet:

- **Vorhanden (statisch):** fünf mobile Spec-Dateien
  (`e2e/tests/mobile-smoke.spec.ts`, `mobile-list-detail.spec.ts`,
  `mobile-sheets.spec.ts`, `mobile-overflow.spec.ts`,
  `create-dialog-mobile.spec.ts`, `requirement-mobile-deeplink.spec.ts`) und zwei
  echte Device-Projekte in `e2e/playwright.config.ts` (`mobile-chrome` = Pixel 7,
  `mobile-safari` = iPhone 13 in Chromium-Emulation, `@mobile`-grep). Die
  mobile Vitest-Suite (`frontend/src/test/mobile-surfaces.test.tsx`,
  `pwa-manifest.test.ts`) deckt Struktur und Manifest ab.
- **Nicht erzeugt (dieser Zweig):** kein gerenderter Lauf, kein Screenshot, kein
  Lighthouse-Bericht. Grund: der mobile Shard braucht einen geseedeten Stack
  **und** `storageState` aus einer echten Anmeldung
  (`E2E_ADMIN_PASSWORD`), beides liegt diesem Zweig nicht vor. Der laufende
  Stack auf `:5173`/`:8001` ist zudem nicht als Arbeitsbaum-Build belegbar
  (`/api/v1/version/` → `commit_short: "unknown"`), ein Lauf dagegen wäre kein
  Nachweis für diesen Branch.
- **Nicht automatisierbar (bleibt manuell):** die Installation auf einem echten
  Android-Gerät („Zum Startbildschirm hinzufügen", Standalone-Start, Icon) und
  der iOS-Share-Sheet-Weg. Beides ist per Definition ein Geräte-Nachweis; ein
  Emulator-Lauf belegt es nicht. Das ist in `docs/features/mobile-and-pwa.md`
  als Grenze dokumentiert und bleibt offen.
- **Wiederholbarer Befehl** (nach Rebuild aus dem Arbeitsbaum und Seed):
  `cd e2e && npx playwright test --project=mobile-chrome --project=mobile-safari`.
  Der Lauf ist **nicht** ausgeführt worden; diese Zeile ist kein bestandener Test.

---

## 12. Querschnitt-Gates (jede Scheibe)

| Gate | Prüfung |
|---|---|
| Tokens | keine neuen Literale in `@media`; neue Werte als Token mit Kommentar |
| i18n | `DE`- und `EN`-Schlüssel vorhanden, kein Literal im JSX |
| A11y | axe bei 390 px grün, Touch-Ziele ≥ 44 px, Fokus-Falle Drawer unverändert |
| Tests | `npm test`, `npm run lint`, `tsc -p tsconfig.build.json` |
| nginx | `bash frontend/scripts/check-nginx-headers.sh <url>` grün |
| Backend | unverändert bis auf die Präferenz-Registrierung (M3); Tool-Manifest-Drift per Konstruktion grün |
| E2E | Desktop-Suite unverändert grün, mobiler Shard grün |
| Doku | `docs/features/mobile-and-pwa.md` beschreibt den Stand der Scheibe |

## 13. Entscheidungen (beschlossen 2026-11-16) und Startfreigabe

Alle Fragen aus Spec §5/§11 sind am 2026-11-16 beantwortet. Der Plan ist damit **startbar**;
es gibt keinen blockierenden offenen Punkt mehr.

| # | Entscheidung | Ergebnis | Wirkung auf den Plan |
|---|---|---|---|
| **E1** | Umfang der Pseudo-App | Volle PWA (installierbar **und** Service Worker), offline nur App-Hülle | M2 bleibt im Umfang wie geplant |
| **E2** | Offline-Tiefe | App-Hülle only, keine Fachdaten im Cache | M2 wie geplant; „zuletzt gesehene Artefakte" ist **nicht** Teil des Plans |
| **E3** | SW-Toolchain | `vite-plugin-pwa` / Workbox, `registerType: "prompt"` | neue Dev-Dependency in M2 |
| **E7/O1** | SplitView | Legacy-Zweig mobil reparieren; keine Migration der 17 Aufrufer | M5 bleibt ~1,5 d; Migration bleibt offener Rest (O1), **nicht** Teil dieses Plans |
| **O2** | App-Icon | „RL"-Monogramm aus der Wortmarke, Farben aus `tokens.css`, maskable 40 % Safe-Zone | M1-Aufgabe präzisiert |
| **O3** | Play-Store-Paket | nein (Web-Installation genügt) | kein zusätzlicher Schnitt |
| **O4** | Update-Hinweis | schlichter Banner, kein Auto-Reload, keine „Was ist neu"-Notiz | M2-Aufgabe Update-Banner (umgesetzt in `shared/PwaNotices/PwaNotices.tsx`) wie geplant |
| **O5** | iOS | nur Emulation/Simulator; Doku weist die fehlende Geräteabnahme aus | M0-Profil `mobile-safari`, M9-Doku entsprechend |
| **E4/E5/E8/E9/E10** | `start_url`, Manifest-Erzeugung, Breakpoints, Tabellen, schwere Editoren | als Empfehlung übernommen, bindend bis zum Widerspruch | unverändert |

**Startreihenfolge:** M0 (Messbasis) → M1 (installierbar) → M4 (Höhen/Safe-Areas) → M2
(SW-Hülle) → M3 (Install-UX) → M5 (SplitView) → M6 → M7 → M8 → M9. M2 hängt nur an M1, M3 an
M1; die Reihenfolge ist eine Empfehlung, keine technische Abhängigkeit außer M5→M7 und M6→M8.
