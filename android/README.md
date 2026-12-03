# ReqogniLoom Android client

Native Android client (Kotlin + Jetpack Compose) as a **second client on the
existing feature set** — quick capture via `suggestion.capture`, multi-kind
interview with resume and offline turn queue, search with at most five hits.
Spec: `docs/specs/2026-11-30-android-capture-app-design.md`
(`spec-id: SPEC-android-capture-app`); plan:
`docs/plans/2026-11-30-android-capture-app.md`.

> **Status: P1–P3 build and JVM tests are green (local, 2026-12-03).**
> `gradle :core:network:testDebugUnitTest :core:auth:testDebugUnitTest
> :core:queue:testDebugUnitTest :core:speech:testDebugUnitTest :app:testDebugUnitTest
> :app:lintDebug :app:assembleDebug` → **BUILD SUCCESSFUL**, **60 unit tests / 0 failures**,
> lint **0 errors** (47 warnings), debug APK **25 MB**. The Keystore instrumented test passed
> **1/1** on AVD `auto2` (API 35). Still open: instrumented coverage beyond the Keystore
> round-trip (Room/SQLCipher, Compose UI, STT fake), the device matrix, E2E against the dev
> stack, and S0/DHU. Slice state, AC matrix and gaps:
> `docs/plans/evidence/2026-12-03-android-p1-p3-implementation.md`.

## Slices

| Slice | State |
|---|---|
| P2.1 backend (`CAPTURE_CLIENTS` + `android`/`android_auto`) | implemented; backend pytest cases written (run in CI) |
| S0 car spike | **BLOCKED** (not NO-GO) — runbook ready; on the perf sandbox the Android-Auto **stub** blocks DHU/projection; P4 stays gated |
| P1 phone foundation | implemented; built, unit-tested (green) |
| P2 capture | implemented; queue/STT unit tests + capture contract test green |
| P3 interview & search | implemented; search contract test green, buffers unit-tested |
| P4 car surface | **not built** — S0 is not GO |
| P5 hardening/acceptance | matrix + gaps documented; device matrix and E2E open |

Out of scope by decision: merge, voice diagrams, full offline reading, iOS,
public Play listing, PKCE.

## Modules

```
android/
├── app/                     Compose host, navigation, manual DI, screens
├── core/network/            HTTP facade, DTOs, error model, cookie jar, URL rules
├── core/auth/               Keystore cipher, encrypted stores, host binding, session
├── core/queue/              Room/SQLCipher queue + WorkManager drain + state machine
├── core/speech/             SpeechRecognizer wrapper, state machine, transcript pipeline
├── feature/capture/         capture repository/ViewModel/screen, conflict inbox
├── feature/interview/       multi interview + offline turn buffer
└── feature/search/          search + detail
```

`core:*` has no Compose dependency; `feature:*` has no Android-context
dependency except through the interfaces it is given. The queue state machine,
host-binding policy, URL rules, error mapping and the STT state machine are all
plain Kotlin with JVM unit tests written for them (not yet executed — see the
status note above).

## Two credentials, one rule

| Credential | Created with | Used for | At rest |
|---|---|---|---|
| user session (JWT cookies) | `POST /auth/login/` | search, interview, API-key management, logout | AES/GCM cookies in the Keystore-encrypted store |
| capture key (`reqlo_…`) | `POST /api-keys/` (`principal_type=agent`, `capture_enabled=true`, `scope=author`, one-workspace fence, 90 days) | **only** `POST /suggestions/capture/` as `X-API-Key` | same encrypted store, never logged |

The capture path uses a **separate OkHttp client with no cookie jar**, so the
two credentials cannot mix (`ApiQueueSender`, `HttpClients.captureClient`).
Acceptance is never done in the app: the capture key is an agent principal and
the server refuses `suggestion.accept` from it; the app links to the web inbox.

### Why the session is a cookie jar, not a Bearer field

`POST /api/v1/auth/refresh/` reads the refresh token **only** from the httpOnly
cookie and returns no body token (`backend/rest_api/auth_views.py`,
`RefreshView`). A native client that keeps the access token in a field has no
usable refresh path. The app therefore persists the server's cookies through
`PersistentCookieJar` into the Keystore-encrypted store and sends
`X-CSRFToken` from the `csrftoken` cookie on unsafe methods — same rotation and
CSRF properties as the web client, with the JWTs still encrypted at rest.

## Build and test

Requires JDK 17 (or 21) and Android SDK 35. Gradle 8.11.1 is pinned in
`gradle/wrapper/gradle-wrapper.properties`; the wrapper **jar is not committed**
(binary), so either install Gradle or materialise the wrapper once:

```bash
cd android
gradle wrapper --gradle-version 8.11.1      # once, produces gradlew + jar
./gradlew :app:testDebugUnitTest :app:lintDebug :app:assembleDebug
```

Without the wrapper:

```bash
cd android
gradle :core:network:testDebugUnitTest :core:auth:testDebugUnitTest \
       :core:queue:testDebugUnitTest :core:speech:testDebugUnitTest \
       :app:testDebugUnitTest :app:lintDebug :app:assembleDebug
```

The debug APK lands in `app/build/outputs/apk/debug/`. CI: a **non-required**
workflow `.github/workflows/android.yml` (unit + lint + assemble).

Device and emulator runs (phone AVD `auto2`, AAOS AVD `auto-car`, `sg kvm`, boot checks,
`sys.boot_completed`, evidence commands, known pitfalls): see
[`docs/android-testumgebung.md`](../docs/android-testumgebung.md). That file is the repo-owned
runbook; no sandbox-local path is required.

## Local dev server

The app accepts `https://…` only, except loopback/emulator hosts
(`10.0.2.2`, `localhost`, `127.0.0.1`), where plain HTTP is allowed and the UI
shows a warning; `res/xml/network_security_config.xml` repeats the same rule at
the platform level. For the compose stack: `http://10.0.2.2:8001`.
Capture additionally needs the workspace switch `capture.enabled=true`
(server-side setting) and a user with a **write** role — a viewer can read,
search and interview, but not capture.

## Deliberate gaps (tracked in the evidence document)

1. **No raw audio by design (D2, 2026-12-03).** STT is on-device `SpeechRecognizer`; the app never
   receives, stores or uploads audio, so AC-10 holds trivially (there is no audio path). The
   `AudioBuffer` seam exists for a future file-based recognizer but is not filled in v1. A missing
   on-device model is reported and typed capture is offered — never a network recognizer. Voice
   capture therefore requires Android 12+ with an on-device model; typed capture and the queue work
   everywhere.
2. **No instrumented tests yet** (Keystore round-trip, Room/SQLCipher, Compose
   UI, `SpeechRecognizer` fakes). The JVM suites cover the policies they test. The
   emulator/device procedure is `docs/android-testumgebung.md`.
3. **No P4/car module** — S0 is not GO; the spike is prepared but not executed (D3).
4. **Host binding is TOFU.** The fingerprint is recorded on first contact and a
   later mismatch blocks all traffic until the user confirms; the request that
   observed the change was already sent. Hard pinning would need a custom
   `TrustManager` and is not claimed.
