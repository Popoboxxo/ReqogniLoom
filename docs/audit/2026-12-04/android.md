# android — Audit 2026-12-04

Baseline `main` = `a274309a`, Worktree `<repo>/.tmp/wt-audit`.
Domäne: Kotlin/Compose-Client (`android/`, 78 `.kt`, 7.366 Zeilen), alle Module gelesen
(`core:network|auth|queue|speech`, `feature:capture|interview|search|car`, `app`), Manifeste,
NSC, Gradle, beide APK-Workflows, JVM- + Instrumented-Tests. Keine Änderungen am Repo.

## Scope & Methode

- Vollständige Datei-für-Datei-Lesung aller Produktionsquellen; Contracts gegen den Backend-Code
  geprüft (`rest_api/auth_views.py`, `interview_views.py`, `views_io.py` Search,
  `application/capture_service.py`, `application/base.py::require_capture_context`,
  `auth_tenancy/rest.py` Credential-Präzedenz).
- **Geprüft und in Ordnung** (deshalb kein Finding): Cleartext-Separation
  (`usesCleartextTraffic=false` + NSC `base-config=false` in `main`, Debug-Overlay in `src/debug`),
  `ServerUrl` (kein Query/Fragment/Userinfo, kein stiller HTTPS-Downgrade, Schema-Zwang),
  keine Secrets/Keystores im Repo (`git ls-files android | grep -E '\.(jks|keystore|p12)$'` → leer,
  `.gitignore:11-14`), Release-Signing aus Env/`keystore.properties` mit Env-Vorrang,
  Unsigned-Fallback + Warnung, `-PversionCode`-Stempelung, Cookie-JWT statt Bearer-Feld,
  CSRF-Header-Transport, `X-API-Key` nur auf dem Capture-Client (kein Cookie-Jar),
  Capture-Client-Label `android`/`android_auto` (Backend `CAPTURE_CLIENTS` deckt beide),
  Search-Limit 5 doppelt erzwungen, Interview-Contract (`/interviews/`, `/state/`, `/chat/`,
  `/propose/`, `/formalize/` – alle Actions existieren mit passenden Feldern).
- **Nicht ausgeführt:** Gradle/JDK/Android-SDK sind auf dieser Box nicht installiert
  (`which gradle java` → leer). Test-/Lint-Aussagen stützen sich auf `android/README.md:10-24`
  (CI-Status 2026-12-04) und auf Code-Lesung, nicht auf einen eigenen Lauf.

## Findings

### AUD-2026-12-04-ANDROID-01 — Logout widerruft den Capture-Key nicht zuverlässig (AC-11)
- Severity: high
- Confidence: high
- Area: `core/auth/AuthRepository.kt`, `app/ui/SettingsScreen.kt`
- Evidence: `AuthRepository.kt:100-112` ruft `api.revokeApiKey(...)` ohne `AuthenticatedCaller`
  (also ohne Refresh) und verwirft das Ergebnis; danach `captureKeys.clear()` (:108) und
  `cookieJar.clear()` (:107) unbedingt. `SettingsScreen.kt:198-206` ignoriert den Rückgabewert von
  `container.logout()` vollständig. Access-Token-TTL ist 3600 s
  (`auth_tenancy/services/password_authentication.py:89-92`, `AUTH_JWT_TTL_SECONDS` default 3600),
  Refresh läuft nur in `bootstrap()`/`AuthenticatedCaller`.
- Impact: Der User öffnet die App nach >1 h (Prozess lebt, `LaunchedEffect(Unit)` in
  `AppNavHost.kt:42-44` läuft nicht erneut) und meldet sich ab. `DELETE /api-keys/{id}/` antwortet
  401, es wird nichts widerrufen, aber der lokale Schlüssel wird gelöscht. Zurück bleibt ein
  **serverseitig gültiger Agent-Key mit `capture`-Recht und 90 Tagen Laufzeit**
  (`CaptureKeyEnroller.kt:69`), den die App nicht mehr widerrufen kann (kein `keyId` mehr).
  AC-11 („widerruft den Key serverseitig", `docs/specs/2026-11-30-android-capture-app-design.md:395`)
  ist damit verletzt; der Nutzer bekommt keine Fehlermeldung.
- Recommendation: `logout()` über `caller.call { api.revokeApiKey(...) }` führen, das Ergebnis
  auswerten und bei Fehlschlag den Key **lokal behalten** (Retry-Liste) oder den Nutzer warnen;
  `SettingsScreen` muss das `ApiResult` anzeigen.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-02 — Zweistufiger MFA-Login wird als Erfolg gewertet
- Severity: high
- Confidence: high
- Area: `core/auth/AuthRepository.kt`, `core/network/Dto.kt`
- Evidence: `AuthRepository.kt:66-73` setzt `SessionState.LoggedIn(result.value)` für **jedes** 2xx
  von `POST /auth/login/`. Der Server antwortet bei fälligem zweitem Faktor mit **200** und
  `{mfa_required: true, mfa_challenge, methods}`, **ohne Cookie und ohne Token**
  (`rest_api/auth_views.py:406-412`, dokumentiert `:471-481`). `IdentityResponse`
  (`Dto.kt:26-33`) hat für alle Felder Defaults, `ignoreUnknownKeys = true`
  (`ApiClient.kt:46-50`) → Decode gelingt, `user = null`.
- Impact: Ein Nutzer mit aktivem TOTP landet auf dem Home-Screen („eingeloggt", `user = null`),
  obwohl keine Session existiert; jeder folgende Aufruf liefert 401. Die Gegenstelle existiert
  (`backend/rest_api/urls.py:378` `auth/login/mfa/`), der Client kennt sie nicht
  (`grep -rn mfa android/core/network/src/main/java/` → leer) und hat keine MFA-Eingabemaske. Für
  MFA-Konten ist der Client unbenutzbar, und der
  Zustand `LoggedIn` ohne Credential ist irreführend (die App zeigt z. B. „Kein Capture-Schlüssel").
- Recommendation: Antwort auf `mfa_required`/`mfa_enrollment_required` prüfen (eigenes
  Response-Modell), Challenge in den UI-State heben und `POST /auth/login/mfa/` implementieren;
  ohne Challenge niemals `LoggedIn` setzen.
- Effort: M
- Status: open

### AUD-2026-12-04-ANDROID-03 — Capture-401 löst Refresh/Logout der *menschlichen* Session aus
- Severity: medium
- Confidence: high
- Area: `feature/capture/CaptureRepository.kt`
- Evidence: `CaptureRepository.kt:85-97` führt den **Capture**-Aufruf (API-Key-Client, kein Cookie)
  durch `caller.call { ... }`; `caller` ist `AuthenticatedCaller { auth.refresh() }`
  (`AppContainer.kt:93`, `AuthRepository.kt:132-141`). Ein widerrufener/abgelaufener API-Key
  antwortet 401 `invalid_api_key` (`auth_tenancy/rest.py:41-43`).
- Impact: Der 401 des Capture-Keys triggert einen `POST /auth/refresh/` der Cookie-Session. Ist die
  Session ebenfalls abgelaufen, setzt `AuthRepository.refresh()` `SessionState.LoggedOut`
  (`:85-90`) — die UI springt in den Login, obwohl der Nutzer nur eine Notiz senden wollte.
  Bei gültiger Session ist der Fehlertext falsch: `FailureKind.UNAUTHORIZED` → „Die Sitzung ist
  abgelaufen. Bitte erneut anmelden." (`ApiResult.kt:123-124`) statt „Capture-Schlüssel ungültig".
  Der dafür vorgesehene Pfad `AuthRepository.handleCaptureRejected()` (`:115-117`) wird nirgends
  aufgerufen (`grep -rn handleCaptureRejected android/` → nur die Definition).
- Recommendation: Capture-Aufrufe **nicht** durch den Cookie-`AuthenticatedCaller` schicken; 401 des
  Capture-Clients auf `PRODUCER_CONTEXT_REQUIRED`-Semantik abbilden, Key lokal verwerfen und
  Re-Enrolment anbieten.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-04 — Host-Gate prüft den Host der Anfrage nie
- Severity: medium
- Confidence: high
- Area: `core/auth/HostBinding.kt`, `core/network/HttpClients.kt`
- Evidence: `HostBinding.kt:137-140` — `BoundHostGate.isAllowed(url: HttpUrl) = !store.isBlocked()`;
  das übergebene `url` wird nicht benutzt. Der Vertrag lautet aber „Decides whether traffic may go
  to [url]" (`HttpClients.kt:10-13`) und „Fail-closed before a single byte leaves the device"
  (`:28-33`). Der eigene Test schreibt die Lücke fest: `HostBindingTest.kt:81-90` fragt nur den
  Block-Flag ab, nie „Gate für Host B, gebunden an Host A".
- Impact: Ein Request an einen **anderen Host als den gebundenen** wird durchgelassen, bis
  `HostBindingStore.observe()` den Wechsel *nach* dem Handshake bemerkt
  (`HostBinding.kt:71-88`). Erreichbarkeit ist heute schmal, weil `setServerUrl()` die Bindung
  zurücksetzt (`AppContainer.kt:60-65`) und Redirects aus sind (`HttpClients.kt:109-110`) — der
  dokumentierte Fail-closed-Vertrag gilt aber nicht, und jede künftige zweite URL-/Proxy-Quelle
  öffnet die Lücke sofort (CSRF-Header wird vor dem Gate angehängt, `HttpClients.kt:103`).
- Recommendation: `isAllowed` gegen `store.current()?.host` prüfen (case-insensitive, plus
  Port/Schema) und bei fehlender Bindung explizit entscheiden; Testfall „fremder Host → false"
  ergänzen.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-05 — Capture-Client ohne Fingerprint/TOFU-Prüfung
- Severity: medium
- Confidence: high
- Area: `app/AppContainer.kt`, `core/network/HttpClients.kt`
- Evidence: `AppContainer.kt:76-79` baut `captureClient(apiKey, hostGate)` — der Parameter
  `fingerprints` (`HttpClients.kt:118-121`) fehlt, also wird `FingerprintInterceptor`
  (`:104`, `:67-79`) nicht installiert. Nur der User-Client beobachtet Zertifikate
  (`AppContainer.kt:71-74`).
- Impact: Der 90-Tage-Agent-Key (`scope=author`, `capture_enabled=true`) wird auf dem Capture-Pfad an
  einen Host gesendet, dessen Zertifikat nie gegen die gespeicherte TOFU-Fingerprint geprüft wird.
  Bei einem zusätzlich vertrauenswürdigen CA (User-CA/MDM-Profil, kompromittierte CA) ist der Key
  exfiltrierbar, ohne dass je ein Host-Block ausgelöst wird — der Queue-Drain läuft im Hintergrund,
  ohne UI.
- Recommendation: `fingerprints` auch dem Capture-Client geben (gemeinsamer `FingerprintSink`) und
  den Handshake-Fehler auf `HOST_UNCONFIRMED` abbilden.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-06 — Cookie-Jar dedupliziert pro Request-URL statt pro (Name, Domain, Path)
- Severity: medium
- Confidence: high
- Area: `core/network/PersistentCookieJar.kt`, `core/auth/SessionStores.kt`
- Evidence: `PersistentCookieJar.kt:53-67` — `key = url.toString()` (:56), Ersetzen nur
  `removeAll { it.url == key && sameName(...) }` (:60). Login setzt Cookies auf
  `/auth/login/`, Refresh auf `/auth/refresh/` (`ApiClient`/`ReqogniLoomApi.kt:21-34`), der
  API-Key-Store auf `/api-keys/`. `csrfToken()` nimmt `firstOrNull` (`SessionStores.kt:38-44`),
  also den **ältesten** Eintrag.
- Impact: (a) Nach Login + Refresh liegen doppelte `reqogniloom_access`/`reqogniloom_refresh`/
  `csrftoken` im Speicher; der `Cookie:`-Header enthält beide Sätze (Reihenfolge = Einfügereihenfolge,
  Django nimmt den letzten → funktioniert nur zufällig), der `X-CSRFToken`-Header dagegen den
  ältesten. (b) Vom Server gelöschte Cookies (`_clear_auth_cookies` bei Refresh-401) verschwinden nur
  unter der Response-URL; die Kopie der Login-URL bleibt → `hasSessionCookies()` ist weiter `true`
  (`:72-76`) und `bootstrap()` meldet bei Offline-Start `LoggedIn(null)`
  (`AuthRepository.kt:54-58`) trotz widerrufener Session. (c) Speicher wächst mit jedem Auth-Pfad.
- Recommendation: Schlüssel auf `(name, domain, path)` umstellen (OkHttp-Semantik), `csrfToken()`
  den jüngsten Eintrag nehmen lassen; Test für „Refresh ersetzt Login-Cookie".
- Effort: M
- Status: open

### AUD-2026-12-04-ANDROID-07 — SENDING ist eine Sackgasse: Eintrag wird nie wieder aufgegriffen
- Severity: medium
- Confidence: high
- Area: `core/queue/QueueEngine.kt`, `core/queue/RoomQueueStore.kt`
- Evidence: `QueueEngine.kt:96-97` persistiert `state = SENDING` **vor** dem Netzaufruf.
  `nextDue` selektiert ausschließlich `state = 'QUEUED'` (`RoomQueueStore.kt:42-47`); es gibt
  keinen Reset SENDING→QUEUED (`grep -rn SENDING android --include=*.kt` → nur Modell, `openInGroup`,
  `pendingCount`). `pendingCount` zählt SENDING mit (`QueueEngine.kt:164-165`).
- Impact: Stirbt der Prozess zwischen `update(SENDING)` und dem Ergebnis-`update` (Doze/Force-Stop/
  OOM — bei einem WorkManager-Worker im Hintergrund realistisch), bleibt der Eintrag für immer
  „sending": nie gesendet, nie erneut versucht, dauerhaft als „1 in der Warteschlange" angezeigt und
  dauerhaft im 5-Turn-Budget der Interview-Session (`RoomQueueStore.kt:66-70`). Der Text ist damit
  faktisch verloren, obwohl die UI „geht nie verloren" verspricht (`CaptureScreen.kt:129-132`).
- Recommendation: `SENDING` beim Öffnen der DB (oder in `nextDue` per `updatedAt`-Frist) auf `QUEUED`
  zurücksetzen; alternativ den Send ohne Zwischenzustand ausführen und nur das Ergebnis persistieren.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-08 — Ein Interview-Konflikt blockiert die gesamte Warteschlange
- Severity: medium
- Confidence: high
- Area: `core/queue/QueueEngine.kt`
- Evidence: `QueueEngine.kt:115-134`: bei `SendOutcome.Conflict` eines `INTERVIEW_TURN` wird
  `return report` ausgeführt (:127) — der Durchlauf endet für **alle** Einträge. Die Warteschlange
  ist gemeinsam (`nextDue` sortiert nach `createdAtMillis`, `RoomQueueStore.kt:42-47`); Captures, die
  nach dem Konflikt-Turn eingereiht wurden, liegen dahinter. `QueueSyncWorker` gibt danach
  `Result.success()` zurück, weil `retried == 0` (`QueueSync.kt:58`).
- Impact: Eine hängende Interview-Antwort (z. B. Session serverseitig abgeschlossen → 409) friert
  jede weitere Sprachnotiz ein, bis der Nutzer den Konflikt im Capture-Inbox-Screen auflöst. Der
  Worker wird nicht erneut geplant, es gibt also ohne neue Enqueue-Aktion keinen weiteren Versuch.
  (Das Stop-Verhalten für die *Session* ist gewollt; die Kopplung an den globalen Outbox nicht.)
- Recommendation: Den Durchlauf nur für die betroffene `groupKey` stoppen (Rest weiter senden) oder
  Interview-Turns in einen eigenen Drain priorisieren.
- Effort: M
- Status: open

### AUD-2026-12-04-ANDROID-09 — Bei blockierter Host-Bindung ist die Bestätigungs-UI unerreichbar
- Severity: medium
- Confidence: medium
- Area: `app/ui/AppNavHost.kt`, `app/ui/SettingsScreen.kt`, `core/auth/AuthRepository.kt`
- Evidence: `AuthRepository.kt:119-125` — `OFFLINE_KINDS` = NETWORK/TIMEOUT/SERVER.
  `HOST_UNCONFIRMED` fällt in `else -> LoggedOut` (`:60`). `AppNavHost.kt:46-55` zeigt bei
  `LoggedOut` nur `SETUP` oder `LOGIN`; die Bestätigungs-Karte existiert ausschließlich im
  `SettingsScreen` (`SettingsScreen.kt:78-98`), der nur aus `HOME` erreichbar ist
  (`AppNavHost.kt:89-97`).
- Impact: Nach einem Zertifikatswechsel (oder wenn `observe()` blockt) landet der Nutzer im Login,
  bekommt dort aber „Server oder Zertifikat haben sich geändert. Bitte den Host-Wechsel bestätigen."
  (`ApiResult.kt:121-122`) ohne jeden Weg dorthin. Einziger Ausweg: Server-URL neu eingeben, was
  Session **und** Bindung verwirft (`AppContainer.kt:60-65`). Das ist genau der Zustand, für den die
  Karte gebaut wurde. (UI-Verhalten nicht am Gerät verifiziert — kein Emulator auf dieser Box.)
- Recommendation: Pending-Host-Banner zusätzlich im `LOGIN`-Screen rendern (oder einen eigenen
  `HOST_CONFIRM`-Route-Zweig in `AppNavHost`), gespeist aus `container.pendingHostChange()`.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-10 — CarAppService akzeptiert jeden Host (`ALLOW_ALL_HOSTS_VALIDATOR`)
- Severity: medium
- Confidence: high
- Area: `feature/car/ReqogniLoomCarAppService.kt`
- Evidence: `ReqogniLoomCarAppService.kt:16-17`:
  `override fun createHostValidator(): HostValidator = HostValidator.ALLOW_ALL_HOSTS_VALIDATOR`.
  Der Service ist `android:exported="true"` mit `androidx.car.app.CarAppService`-Action
  (`feature/car/src/main/AndroidManifest.xml:27-35`).
- Impact: Jede App auf dem Gerät kann als Host binden und die Templates/Session treiben. Der
  `HostValidator` ist genau die Bibliotheks-Garantie, dass nur ein echter Templates-Host die
  Session startet; `ALLOW_ALL` ist laut AndroidX ausschließlich für Tests gedacht. Das erhöht die
  Angriffsfläche einer AAOS-Einheit (Car-Surface mit Zugriff auf die Capture-Gateways).
- Recommendation: `HostValidator.Builder(context).addAllowedHosts(listOf(hostPackage)).build()`
  (bzw. der Default-Validator) je Distributionskanal; `ALLOW_ALL` nur im Debug-Source-Set.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-11 — `enroll()` verwirft den alten Key, ohne ihn zu widerrufen
- Severity: medium
- Confidence: high
- Area: `core/auth/CaptureKeyEnroller.kt`, `app/ui/SettingsScreen.kt`
- Evidence: `CaptureKeyEnroller.kt:35-51` erzeugt einen neuen Key und `store.save(credential)`
  (:49) — der vorherige `keyId` wird weder widerrufen noch geprüft. `SettingsScreen.kt:113-136`
  bietet „Schlüssel einrichten" ohne Vorbedingung an; `:183-195` erlaubt den Workspace-Wechsel ohne
  Neu-Enrolment, obwohl der Key auf **einen** Workspace gefenced ist
  (`CaptureKeyEnroller.kt:36-40`).
- Impact: (a) Jedes erneute Einrichten (Workspace-Wechsel, Ablauf nach 90 Tagen, Verlegen) hinterlässt
  einen weiteren gültigen Agent-Key mit Capture-Recht. (b) Nach einem Workspace-Wechsel schlägt jeder
  Capture mit 403 fehl, weil Payload-`workspaceId` (neu) und Key-Fence (alt) auseinanderfallen →
  `CaptureOutcome.Rejected` mit „Dafür fehlt die Berechtigung" (`ApiResult.kt:127-128`), obwohl das
  Problem der veraltete Key ist.
- Recommendation: In `enroll()` zuerst `revoke()` des bestehenden Keys (Ergebnis loggen/ignorieren,
  aber versuchen), und beim Workspace-Wechsel den Key verwerfen + Re-Enrolment erzwingen.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-12 — Server-Wechsel lässt den Capture-Key (und die Queue) beim alten Server
- Severity: medium
- Confidence: high
- Area: `app/AppContainer.kt`
- Evidence: `AppContainer.kt:56-65`: `setServerUrl()` löscht `cookieJar` und `hostBindings`, aber
  nicht `captureKeys` (Feld `:50`) und nicht die Queue. Der Kommentar behauptet „both are dropped, so
  a typo can never carry the old cookies to another host".
- Impact: Nach dem Wechsel sendet `captureHttp` (`:76-79`) `X-API-Key: <alter Server>` an den neuen
  Host — das stärkere Credential (90 Tage, Schreib-Scope) wandert genau in dem Szenario mit, gegen das
  der Kommentar argumentiert. Zusätzlich tragen Queue-Einträge die `workspaceId` des alten Servers und
  werden gegen den neuen geschickt.
- Recommendation: `setServerUrl` muss `captureKeys.clear()` und `queueEngine.clear()` (bzw.
  `store.clear()`) mit aufrufen; die Session-Einstellungen (`workspaceId`, `interviewSessionId`)
  ebenfalls.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-13 — `versionCode` = Workflow-`run_number` ist nicht kanalübergreifend monoton
- Severity: medium
- Confidence: high
- Area: `.github/workflows/android.yml`, `.github/workflows/android-release.yml`, `android/app/build.gradle.kts`
- Evidence: `android.yml:101` und `android-release.yml:113-119` stempeln beide
  `-PversionCode=${{ github.run_number }}`; `app/build.gradle.kts:58-59,71` übernimmt den Wert
  (Default 1). `run_number` zählt **pro Workflow-Datei** unabhängig.
- Impact: (a) Der PR-Debug-Build (`android.yml`, hohe Laufnummer) und das Release-APK
  (`android-release.yml`, kleine Laufnummer) haben nichts miteinander zu tun; ein Release-APK lässt
  sich nicht über einen zuvor installierten CI-Debug-Build legen (Downgrade). (b) Wird der
  Release-Workflow je umbenannt/ersetzt, startet die Nummer bei 1 — bereits installierte Geräte
  können nie wieder updaten (versionCode ist monoton pflichtig). (c) Die Nummer sagt nichts über die
  App-Version; `v1.9.0-beta.10` kann eine kleinere Nummer tragen als ein älterer PR-Build.
- Recommendation: `versionCode` aus dem Semver ableiten (z. B. `major*1_000_000 + minor*1_000 +
  patch*10 + preReleaseCounter`) oder einen repo-weiten Zähler (`git rev-list --count`) verwenden;
  Debug/Release getrennt halten.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-14 — Verlorene Queue-Passphrase erzeugt eine neue und orphaned die SQLCipher-DB
- Severity: medium
- Confidence: medium
- Area: `app/AppContainer.kt`, `core/queue/RoomQueueStore.kt`
- Evidence: `AppContainer.kt:190-198`: `secure.get("queue.passphrase")` liefert `null` (z. B. weil
  `EncryptedPreferenceStore.get` einen GCM-Fehler schluckt, `SecureStore.kt:25-28`) und es wird
  **stillschweigend** eine neue Passphrase erzeugt und gespeichert. `QueueDatabaseFactory.open`
  öffnet dann die bestehende Datei mit dem neuen Schlüssel (`RoomQueueStore.kt:85-94`) — ohne
  `try`/`catch` an der Aufrufstelle (`AppContainer.kt:97-98`).
- Impact: SQLCipher wirft beim ersten Query („file is not a database"). Der Fehler landet in einem
  `viewModelScope.launch` ohne Handler (`CaptureViewModel.kt:115-125`,
  `CaptureRepository.kt:128`, `:159`) → Crash statt typisiertem Fehler; die Queue ist unlesbar und
  wird nicht aufgeräumt. `fallbackToDestructiveMigration()` (`RoomQueueStore.kt:92`) verschärft das
  bei jedem Schema-Bump (stiller Totalverlust der Warteschlange).
- Recommendation: Passphrase-Verlust als harten Fehler behandeln (DB löschen + Nutzer informieren),
  nicht als „neu erzeugen"; `QueueDatabaseFactory.open` in `runCatching` mit
  `deleteDatabase`-Fallback; `fallbackToDestructiveMigration` durch echte Migration ersetzen.
- Effort: M
- Status: open

### AUD-2026-12-04-ANDROID-15 — Car-Screens leaken Scope und TTS-Engine pro Navigation
- Severity: medium
- Confidence: high
- Area: `feature/car/CarScreen.kt`, `feature/car/CarTts.kt`
- Evidence: `CarScreen.kt:17-19` erzeugt pro Screen `CoroutineScope(SupervisorJob() +
  Dispatchers.Main.immediate)`, der nie gecancelt wird (kein `lifecycleScope`, kein `onDestroy`; 
  `grep -rn "lifecycleScope\|onDestroy" feature/car/src/main/java/` → leer). `CarScreen.kt:19`
  erzeugt je Screen `CarTts(carContext)`; `CarTts.kt:18-20` öffnet einen `TextToSpeech`-Dienst,
  `shutdown()` kommt im gesamten Modul nicht vor (`grep -rn "shutdown()"` → nur MockWebServer im Test).
- Impact: `CarHomeScreen` pusht bei jedem Capture-Versuch einen neuen `CarCaptureScreen`
  (`CarScreens.kt:25-27`, `:105-134`); jeder pop'te Screen behält Scope und TTS-Bindung. Auf einer
  Head-Unit sammeln sich TTS-Engine-Bindungen und Coroutinen, die nach `screenManager.pop()` weiter
  `invalidate()` auf einem toten Screen aufrufen. Ressourcenleck mit Degradation über die Sitzung.
- Recommendation: `lifecycle.coroutineScope` (bzw. `Screen.getLifecycle()`) nutzen und
  `tts.shutdown()` in `Lifecycle.Event.ON_DESTROY`; TTS-Engine im Session-Scope teilen.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-16 — Rohe Server-Fehlermeldung auf dem Fahrer-Display
- Severity: low
- Confidence: high
- Area: `app/CarGateways.kt`
- Evidence: `CarGateways.kt:73-74`: `TurnOutcome.Failed -> CarTurnResult.Failed(
  outcome.failure.message ?: outcome.failure.kind.name)` — `message` ist per Definition „the
  server's *untranslated* text and is never rendered raw in the UI" (`ApiResult.kt:66-71`).
- Impact: Verletzt die eigene Invariante (P1.5) genau auf der Oberfläche, die am wenigsten Platz für
  Erklärungen hat; ein 500er-Text oder ein englischer Backend-String landet ungefiltert im
  Car-Template. Einzige Stelle im Client, die `message` rendert.
- Recommendation: `UserFacingText.messageFor(outcome.failure)` verwenden (wie
  `RepositoryCarCaptureGateway`, `:41-42`).
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-17 — `pendingCount()` lädt zweimal alle Zeilen inkl. Payload
- Severity: low
- Confidence: high
- Area: `core/queue/QueueEngine.kt`
- Evidence: `QueueEngine.kt:164-165`: `store.items(QUEUED).size + store.items(SENDING).size` →
  zwei `SELECT *` über die ganze Tabelle, Deserialisierung in `QueueItem`-Objekte, nur um zu zählen.
  Aufgerufen bei jedem `CaptureViewModel.refresh()` (`:115-125`) und bei jedem Speichern
  (`CaptureRepository.kt:169`).
- Impact: Auf einem Gerät mit vielen gepufferten Notizen wächst der Aufwand linear mit Payload-Größe
  für eine Zahl, die die UI nur als Badge zeigt. Kein Korrektheitsproblem.
- Recommendation: `SELECT COUNT(*) WHERE state IN ('QUEUED','SENDING')` als DAO-Query ergänzen.
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-18 — README behauptet weiterhin „keine Instrumented-Tests"
- Severity: low
- Confidence: high
- Area: `android/README.md`
- Evidence: `README.md:222-224` („**No instrumented tests yet** (Keystore round-trip, Room/SQLCipher,
  Compose UI, `SpeechRecognizer` fakes)"), während `core/auth/src/androidTest/.../KeystoreSecretCipherTest.kt`,
  `core/queue/src/androidTest/.../QueueDatabaseTest.kt` (2 Tests) und
  `app/src/androidTest/.../ServerSetupScreenTest.kt` existieren und `README.md:10-15` selbst
  „Instrumented on `auto2`: 4/4" meldet.
- Impact: Doku-Drift in der Datei, die als Einstieg für das Modul dient; ein Leser schließt aus dem
  Abschnitt, die DB-/Keystore-Pfade seien ungetestet, und bewertet Risiko falsch.
- Recommendation: Gap 2 auf den tatsächlichen Stand ziehen (4 Instrumented-Tests; offen bleibt nur
  `SpeechRecognizer`-Fake und Compose-Coverage der Feature-Screens).
- Effort: S
- Status: open

### AUD-2026-12-04-ANDROID-19 — Kleinere Robustheitslücken (Sammelpunkt)
- Severity: info
- Confidence: medium
- Area: `app/build.gradle.kts`, `core/network/ErrorMapping.kt`, `core/network/ServerUrl.kt`, `core/queue/QueueSync.kt`
- Evidence:
  1. `app/build.gradle.kts:115-116`: `resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"` — Gradle-
     `PatternSet` unterstützt keine Brace-Expansion; die Ausnahme greift voraussichtlich nicht
     (UNVERIFIED, kein Gradle auf der Box).
  2. `ErrorMapping.kt:37-48`: 3xx fällt in `else -> FailureKind.UNKNOWN`; mit
     `followRedirects(false)` (`HttpClients.kt:109-110`) wird ein Proxy-Redirect zur Meldung
     „Unbekannter Fehler" (`ApiResult.kt:160-161`).
  3. `ServerUrl.kt:51,89-90` akzeptiert `http://[::1]`, die NSC-Datei listet `::1` aber nicht
     (`app/src/main/res/xml/network_security_config.xml:8-12`) → Cleartext zu `[::1]` scheitert
     plattformseitig mit unklarer Meldung.
  4. `QueueSync.kt:53-62` fängt `Throwable` und verschluckt damit `CancellationException`; dasselbe
     Muster in `QueueEngine.kt:76-77` und `:99-100` (`runCatching` um `prepare`/`send`).
- Impact: Einzeln klein; zusammen erklärt (2) einen schwer diagnostizierbaren Proxy-Fall, (4)
  maskiert Worker-Abbruch als Retry.
- Recommendation: `CancellationException` vor dem `catch` re-throwen; 3xx auf einen eigenen
  `FailureKind` mappen; `{AL2.0,LGPL2.1}` in zwei `excludes`-Einträge auflösen; `::1` in die NSC
  aufnehmen oder aus `LOOPBACK_HOSTS` streichen.
- Effort: S
- Status: open

## Cross-Domain

- **security:** `ALLOW_ALL_HOSTS_VALIDATOR` (ANDROID-10), fehlende Fingerprint-Prüfung auf dem
  Capture-Pfad (ANDROID-05), orphaned Capture-Keys bei Logout/Re-Enrolment (ANDROID-01/-11/-12) —
  Keystore/Cleartext/Signing selbst sind sauber (siehe Scope).
- **devops:** Action-Tags statt SHA-Pins (`DEV-04`), fehlender `VERSION`↔Tag-Abgleich
  (`DEV-07`) und das öffentlich verteilte Debug-APK (`DEV-13`) sind dort geführt — hier nicht
  doppelt. **Nur hier:** `versionCode` = Workflow-`run_number` (ANDROID-13) fehlt dort; der hart
  verdrahtete Keystore-Fingerprint `037f47fc` (`android-release.yml:150`) ist dort als Notiz
  erwähnt, hat aber kein eigenes Finding.
- **backend:** Der Client hängt an `MFA_STEP_UP_REQUIRED`, `PRODUCER_CONTEXT_REQUIRED` und der
  Refresh-Rotation; ein neuer Login-Response-Fall (MFA) bricht Clients hart (ANDROID-02) — für die
  API-Doku relevant, kein Backend-Defekt.
- **docs-se:** Spec-AC-11 („widerruft den Key serverseitig") ist durch ANDROID-01 nicht erfüllt,
  obwohl die P5-Evidenz den Slice als verifiziert führt.

## Coverage & Grenzen

- **Gelesen:** alle 78 `.kt` (Produktion + Tests), 4 Gradle-Build-Dateien, `libs.versions.toml`,
  Manifeste (main/debug/car), beide NSC-Dateien, `automotive_app_desc.xml`, `.gitignore`,
  `keystore.properties.example`, `README.md`, beide Android-Workflows; Backend-Gegenprobe für Auth-,
  Capture-, Interview- und Search-Contract.
- **Nicht ausgeführt:** kein Gradle-/JDK-/SDK-Lauf (nicht installiert) → keine eigene
  Test-/Lint-Bestätigung; keine Emulator-/Geräteprüfung (Car-Surface, TTS, Keystore-Roundtrip,
  Compose-UI); keine `apksigner`-Prüfung. Zwei Findings mit Laufzeitabhängigkeit sind entsprechend
  markiert (ANDROID-09 Confidence medium, ANDROID-19.1 UNVERIFIED).
- **Bewusst nicht als Finding geführt:** fehlender Audio-Pfad (`AudioBuffer`, `QueueItem.audioPath`,
  `PrepareResult.NotReady` sind tot) — in `README.md:216-221` als Design-Entscheidung D2 dokumentiert;
  `isMinifyEnabled = false` (dokumentiert); Release-NSC-Cleartext für Loopback (dokumentiert, Aufwand
  für Emulator-E2E).
- **Testlücken mit Regressionspotenzial** (kein eigenes Finding, weil die Lücke selbst der Befund
  wäre): kein Test für den Host-Vergleich des Gates (ANDROID-04), keinen für SENDING-Recovery
  (ANDROID-07), keinen für Cookie-Deduplizierung (ANDROID-06), keinen für den MFA-Login-Pfad
  (ANDROID-02).
