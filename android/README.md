# ReqogniLoom Android client

Native Android client (Kotlin + Jetpack Compose) as a **second client on the
existing feature set** — quick capture via `suggestion.capture`, multi-kind
interview with resume and offline turn queue, search with at most five hits.
Spec: `docs/specs/2026-11-30-android-capture-app-design.md`
(`spec-id: SPEC-android-capture-app`); plan:
`docs/plans/2026-11-30-android-capture-app.md`.

> **Status: P1–P4 build and tests are green locally (2026-12-04).** P4 (AAOS car surface) renders on
> the `auto-car` AVD; projection/DHU remains blocked.
> `gradle :core:network:testDebugUnitTest :core:auth:testDebugUnitTest
> :core:queue:testDebugUnitTest :core:speech:testDebugUnitTest :feature:capture:testDebugUnitTest
> :feature:car:testDebugUnitTest :app:testDebugUnitTest :app:lintDebug :app:assembleDebug` →
> **BUILD SUCCESSFUL**, **87 unit tests / 0 failures**, lint **0 errors** (50 warnings), debug APK
> **46.5 MB**. Instrumented on `auto2`: **4/4** (Keystore, SQLCipher queue ×2, AC-1 Compose). AAOS
> `auto-car`: our `MessageTemplate` rendered. **E2E against the dev stack (2026-12-04):** server
> setup, login, workspace, search, capture-key enrollment/revoke and the **positive capture path**
> are verified (server 200 + app "1 Vorschlag erstellt", inbox proof after the backend rebuild);
> STT still reports no microphone input in the emulator (environment gap, model present). Evidence:
> `docs/plans/evidence/2026-12-04-android-p5-e2e-devstack.md`. Still open: acceptance in the web UI
> (AC-3), a real microphone, projection/microphone/DHU, a real head unit and the device matrix.
> Slice state, AC matrix and gaps: `docs/plans/evidence/2026-12-03-android-p1-p3-implementation.md`
> and `docs/plans/evidence/2026-12-03-android-p4-aaos.md`.

## Slices

| Slice | State |
|---|---|
| P2.1 backend (`CAPTURE_CLIENTS` + `android`/`android_auto`) | implemented; backend pytest cases written (run in CI) |
| S0 car spike | **BLOCKED** (not NO-GO) — runbook ready; on the perf sandbox the Android-Auto **stub** blocks DHU/projection; P4 stays gated |
| P1 phone foundation | implemented; built, unit-tested (green) |
| P2 capture | implemented; queue/STT unit tests + capture contract test green |
| P3 interview & search | implemented; search contract test green, buffers unit-tested |
| P4 car surface | implemented for **AAOS** (`feature:car`): templates, TTS, one tap + "Später", `CarUxRestrictions`, assistant contract; **projection/DHU unverified** |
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
├── feature/search/          search + detail
└── feature/car/             Car App Library (AAOS): templates, TTS, UxRestrictions
```

`core:*` has no Compose dependency; `feature:*` has no Android-context
dependency except through the interfaces it is given. The queue state machine,
host-binding policy, URL rules, error mapping and the STT state machine are all
plain Kotlin and covered by the JVM suites listed in the status note above.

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

The debug APK lands in `app/build/outputs/apk/debug/`. Every build also produces a
release APK — see below.

### Two APKs per build

```bash
cd android
gradle :app:assembleDebug :app:assembleRelease \
       -PappVersion="$(tr -d '[:space:]' < ../VERSION)" -PversionCode=1
# app/build/outputs/apk/debug/app-debug.apk
# app/build/outputs/apk/release/app-release.apk           (signed)
#                             app-release-unsigned.apk    (no signing configured)
```

`-PappVersion` (default `0.1.0`) and `-PversionCode` (default `1`) stamp
`versionName`/`versionCode`. CI: the **non-required** `.github/workflows/android.yml`
builds and uploads both APKs for a PR; `.github/workflows/android-release.yml`
builds the signed pair on a `v*` tag and attaches **only the release APK**
(`reqogniloom-android-<VERSION>-release.apk`) to that release. The debug APK is
uploaded as a CI artifact
(`reqogniloom-android-<VERSION>-debug.apk`) and is deliberately never a release
asset: it is debuggable and permits cleartext to every host (SEC-04/DEV-13).

#### Debug vs release: cleartext HTTP

| | debug | release |
|---|---|---|
| `android:usesCleartextTraffic` | `true` (manifest placeholder, `build.gradle.kts` debug) | `false` (placeholder default) |
| Network Security Config | base `cleartextTrafficPermitted="true"` (debug res overlay) | cleartext only for `10.0.2.2`, `localhost`, `127.0.0.1` |
| `ServerUrl.parse` | accepts `http://` for any host (`BuildConfig.DEBUG`) | accepts `http://` only for the emulator/loopback hosts |

The debug APK therefore reaches a LAN dev stack such as
`http://172.20.5.64:8001`; the release APK is HTTPS-only outside the emulator
exception. Both switches are needed: on API 24+ the Network Security Config takes
precedence over `usesCleartextTraffic`, which is why the debug source set also
overrides the config file. A `src/debug/AndroidManifest.xml` overlay with
`tools:replace` did **not** survive the manifest merge (the built debug APK
still carried `false`, caught by the CI guard in `android.yml`), so the
attribute is a variant manifest placeholder instead.

#### Release signing

`app/build.gradle.kts` reads the signing config from `android/keystore.properties`
(gitignored) or, with precedence, the environment:

| Variable | Meaning |
|---|---|
| `ANDROID_KEYSTORE_FILE` | path to the PKCS12/JKS keystore |
| `ANDROID_KEYSTORE_PASSWORD` | keystore password |
| `ANDROID_KEY_ALIAS` | key alias |
| `ANDROID_KEY_PASSWORD` | key password |

`keystore.properties.example` documents the file form. Without any of them
`assembleRelease` still succeeds, logs a warning and produces
`app-release-unsigned.apk` (not installable); the tag workflow refuses to publish
an unsigned APK. CI reads the keystore from the `ANDROID_KEYSTORE_BASE64` secret,
decodes it to a temp file and exports the other three variables.

Locally, source the credential file with `set -a` — a plain `. envfile` only sets
*shell* variables, which Gradle (a child process) never sees, and the build then
silently produces the unsigned APK:

```bash
set -a; . ~/.android-keys/reqogniloom-release.env; set +a
cd android && gradle :app:assembleRelease
"$ANDROID_HOME/build-tools/35.0.0/apksigner" verify --print-certs \
  app/build/outputs/apk/release/app-release.apk
```

Device and emulator runs (phone AVD `auto2`, AAOS AVD `auto-car`, `sg kvm`, boot checks,
`sys.boot_completed`, evidence commands, known pitfalls): see
[`docs/android-testumgebung.md`](../docs/android-testumgebung.md). That file is the repo-owned
runbook; no sandbox-local path is required.

## Local dev server

The **release** app accepts `https://…` only, except loopback/emulator hosts
(`10.0.2.2`, `localhost`, `127.0.0.1`), where plain HTTP is allowed and the UI
shows a warning; `app/src/main/res/xml/network_security_config.xml` repeats the
same rule at the platform level. The **debug** app accepts `http://` for any host
(see "Debug vs release" above), so a LAN stack such as
`http://172.20.5.64:8001` works without a tunnel. For the compose stack:
`http://10.0.2.2:8001`.
Capture additionally needs the workspace switch `capture.enabled=true`
(server-side setting) and a user with a **write** role — a viewer can read,
search and interview, but not capture.

## Car surface (AAOS only)

`feature:car` targets **Android Automotive OS** via `androidx.car.app:app-automotive`. The car
screens render `ListTemplate` (start choices), `MessageTemplate`/`LongMessageTemplate` (capture,
result) and `PaneTemplate` (interview question), speak through the platform TTS engine (the library
exposes no host-TTS API in 1.7.0), and offer one primary tap plus "Später"; the distraction gate
degrades to TTS + one tap. The Assistant fallback shares the capture contract
(`client=android_auto`, `source=assistant`).

`minSdk` is **29** because of `app-automotive`; on-device STT still needs 31+. The distraction state
is read on AAOS through the optional `android.car` library (`useLibrary("android.car")`), loaded only
behind `FEATURE_AUTOMOTIVE`; on a phone the safe default is "restricted". The demo's
`android:distractionOptimized` attribute cannot be declared with compileSdk 35 (AAPT rejects it), so
the app omits it.

```bash
cd android && gradle :app:assembleDebug
adb -s emulator-5556 install -r app/build/outputs/apk/debug/app-debug.apk
adb -s emulator-5556 shell am start -n dev.reqogniloom.android/androidx.car.app.activity.CarAppActivity
```

The AAOS entry point is `androidx.car.app.activity.CarAppActivity` (the app-grid tile is missing on
the emulator image); `androidx.car.app.minCarApiLevel` must be declared **on `<application>`** (the
library reads `ApplicationInfo.metaData`). Requirements,
gotchas and the verified demo are in
[`docs/android-testumgebung.md`](../docs/android-testumgebung.md) §6a. **Projection** (phone → head
unit) and the microphone in projected mode remain unverified — DHU is not usable on the shared box
(Android-Auto stub).

## Deliberate gaps (tracked in the evidence document)

1. **No raw audio by design (D2, 2026-12-03).** STT is on-device `SpeechRecognizer`; the app never
   receives, stores or uploads audio, so AC-10 holds trivially (there is no audio path). The
   `AudioBuffer` seam exists for a future file-based recognizer but is not filled in v1. A missing
   on-device model is reported and typed capture is offered — never a network recognizer. Voice
   capture therefore requires Android 12+ with an on-device model; typed capture and the queue work
   everywhere.
2. **Instrumented tests: 4 exist, coverage is still thin.** Present are the Keystore round-trip
   (`core/auth`), the Room/SQLCipher queue (`core/queue`, 2 tests — round-trip/clear and the
   SENDING-recovery on reopen) and the AC-1 Compose test of the server setup screen (`app`). Open
   remain a `SpeechRecognizer` fake and Compose/a11y coverage of the feature screens — the first
   such test is `feature/search`'s `SearchScreenA11yTest` (heading + live region, local-only, not
   yet run on a device). The JVM suites cover the policies they test. The emulator/device procedure
   is `docs/android-testumgebung.md`.
3. **Car projection is not verified.** `feature:car` runs on the AAOS AVD; DHU/projection is
   blocked by the Android-Auto stub, and microphone-in-projected-mode is untested. S0 stays
   BLOCKED (not NO-GO); see `docs/plans/evidence/2026-12-03-android-p4-aaos.md`.
4. **Host binding is TOFU.** The fingerprint is recorded on first contact and a
   later mismatch blocks all traffic until the user confirms; the request that
   observed the change was already sent. Hard pinning would need a custom
   `TrustManager` and is not claimed.
