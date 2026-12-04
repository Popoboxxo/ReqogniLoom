# Android-Testumgebung (Perf-Sandbox)

Diese Datei ist die **im Repo gepflegte** Anleitung für Android-Tests des ReqogniLoom-Clients.
Sie ersetzt den Verweis auf ein sandbox-lokales Runbook: Wer in diesem Repository Android-Verhalten
prüfen soll, findet hier alles Nötige. Ergänzende Dokumente:
[`plans/2026-12-02-android-test-environment.md`](plans/2026-12-02-android-test-environment.md)
(Teststufen T1/T2/T3), [`plans/evidence/2026-11-30-s0-android-auto.md`](plans/evidence/2026-11-30-s0-android-auto.md)
(S0-Runbook) und [`../android/README.md`](../android/README.md) (Client, Build, Grenzen).

> **Keine Secrets in dieser Datei.** Zugangsdaten (SSH-Passwort/Key) werden vom Operator
> bereitgestellt; Passwortwerte, `~/.hermes/.env`-Inhalte oder Tokens gehören weder hierher noch in
> Commits oder Chat-Ausgaben.

## 0. Maschinenlesbare Quelle

Auf der Sandbox ist **`~/android/ENVIRONMENT.yaml`** die einzige Quelle der Wahrheit
(`schema: hermes.android-testenv/v1`): Host, Pfade, AVDs, Befehle, Status (inkl. DHU), Regeln,
Pitfalls, Limits und Changelog. Die Datei ist gültiges YAML und wird bei jeder Umgebungsänderung
gepflegt (`updated` + `changelog`).

- **Repo-Spiegel:** [`android-testumgebung.yaml`](android-testumgebung.yaml) — dieselbe Struktur,
  ohne Secrets, mit `repo_docs: docs/android-testumgebung.md`.
- **Änderung:** erst `~/android/ENVIRONMENT.yaml` anpassen, dann den Spiegel nachziehen (und
  umgekehrt nichts nur im Repo ändern, was die Sandbox betrifft). Beide Dateien tragen denselben
  `schema`-Wert; der Spiegel nennt im Header seinen Ursprung.
- **Drift:** Wenn Sandbox und Spiegel auseinanderlaufen, gilt die Sandbox-Datei für den Betrieb und
  der Spiegel für Review/CI; die Abweichung ist im Changelog zu benennen.

## 1. Kurzform

```bash
# auf der Sandbox, als Benutzer hermes
source ~/android/env.sh                 # SDK, JDK, Gradle, adb/emulator im PATH
sg kvm -c 'bash ~/android/start-all.sh' # nur nötig, wenn der Prozess die kvm-Gruppe nicht hat
adb -s emulator-5554 shell getprop sys.boot_completed   # muss "1" sein — die einzige Boot-Wahrheit
adb -s emulator-5554 shell getprop ro.build.version.sdk # 35
```

Ohne laufende Umgebung: Abschnitt 8 („Selbst aufsetzen"). Standard ist **ein** Emulator; zwei nur,
wenn der Swap Platz hat (Abschnitt 7).

## 2. Instanz

| | |
|---|---|
| Host | `perfsandbox` / `172.20.5.64` (Referenzinstanz) |
| Benutzer | `hermes` |
| Hardware | 64 Kerne, ~31 GB RAM, 194 GB Root-Disk, Swap-Druck unter Last |
| Zugang | SSH als `hermes`; Credentials stellt der Operator bereit (nicht im Repo) |
| Bildschirm | keiner — Emulatoren laufen headless, Belege nur über `adb exec-out screencap` |

Die Box ist **geteilt**: keine Schreibzugriffe auf fremde Repos/Sessions, keine zweite
Emulator-Instanz, keine langen Kopierjobs während qemu läuft (§7).

## 3. Pfade

**Persistent** (überleben einen Reboot):

- `~/opt/android/android-sdk` — Android SDK (platform-tools, emulator, build-tools, platforms, system-images)
- `~/opt/android/jdk17.tar` — JDK 17 als Archiv; `env.sh` entpackt es bei Bedarf nach `/tmp/opencode`
- `~/.android/avd/` — AVD-Definitionen inkl. Userdata (`auto2`, `auto-car`)
- `~/android/` — Startskripte (`env.sh`, `start-all.sh`, `start-car.sh`, `dhu.sh`)
- `~/opt/lib/` — ohne root entpackte Laufzeitbibliotheken (`libc++`, `libc++abi` für das DHU)
- `~/opt/gradle-8.11.1`, `~/opt/gradle-home` — Gradle 8.11.1 und `GRADLE_USER_HOME`

**Flüchtig** (tmpfs, nach Reboot weg): `/tmp/opencode/` mit dem entpackten JDK.

> **Lokale Korrektur (2026-12-03):** `~/android/env.sh` zeigt jetzt auf das **persistente** SDK
> (`~/opt/android/android-sdk`) und auf `~/opt/gradle-8.11.1`. Die frühere SDK-Kopie unter
> `/tmp/opencode/android-sdk` ist **obsolet** und wird nicht mehr verwendet. `dhu.sh` lädt `env.sh`
> selbst; der tmpfs-Pfad ist dort kein Fallback mehr.

## 4. Skripte

| Skript | Wirkung |
|---|---|
| `~/android/env.sh` | exportiert `ANDROID_SDK_ROOT`/`ANDROID_HOME` (persistent), `JAVA_HOME`, `ANDROID_AVD_HOME`, `GRADLE_USER_HOME` und den `PATH` (JDK, platform-tools, emulator, cmdline-tools, Gradle 8.11.1). Entpackt das JDK bei Bedarf. |
| `~/android/start-all.sh [avd]` | startet Telefon-AVD **`auto2`** (Android 15 / API 35, `google_apis_playstore`, `x86_64`, Gerät `pixel_6`, 1080×2400 @ 420 dpi) headless auf **`emulator-5554`**, wartet auf `sys.boot_completed`, klickt den System-UI-ANR weg und setzt `adb forward tcp:5277 tcp:5277`. Idempotent. RAM über `MEM` (Default 3072). |
| `~/android/start-car.sh` | startet AAOS-AVD **`auto-car`** (Android 13 / API 33, `android-automotive`, `automotive_1024p_landscape`) auf **`emulator-5556`**; eigener Port, damit er bei freiem Swap parallel zu `auto2` laufen kann. Kein Telefon, keine Projektion, kein Google-Konto — die Car-App-Library-UI läuft hier nativ. Legt die AVD bei Bedarf an, wartet auf Boot und macht einen Screenshot (`~/car-booted.png`). |
| `~/android/dhu.sh` | **Auf dieser Instanz nicht nutzbar** (Android-Auto-Stub, siehe §9). Ohne Argument bricht das Skript mit Exit 2 ab und verweist auf `screencap`/`logcat`. Nur `--transport-test` (headless, `SDL_VIDEODRIVER=dummy`) und `--gui` sind erlaubt; ein Connect ist mit dem Stub nicht zu erwarten. |
| `~/android/emu-start.sh`, `~/android/start-emulator.sh` | ältere Einzelstarter (Locks entfernen bzw. Xvfb :99). **Auf der geteilten Box nicht verwenden** — `emu-start.sh` killt `qemu-system*` und entfernt AVD-Locks, also fremden Zustand. Regelfall: `start-all.sh`. |

## 5. KVM: `sg kvm` ist Pflicht, wenn der Prozess die Gruppe nicht hat

Symptom (genau so aufgetreten): `/dev/kvm` ist `root:kvm 660`, `id -nG` listet `kvm`, der
Emulator scheitert aber mit fehlendem KVM-Zugriff — die **Login-Session** (z. B. via `su`, `ssh`
oder ein Dienst) hat die supplementäre Gruppe nicht, obwohl der Benutzer Mitglied ist.

```bash
ls -l /dev/kvm                                  # crw-rw---- 1 root kvm
id -nG | tr ' ' '\n' | grep -qx kvm && echo "Benutzer ist in kvm"
[ -r /dev/kvm ] && [ -w /dev/kvm ] || echo "Prozess hat KEINEN Zugriff -> sg kvm nötig"

# Start in der kvm-Gruppe (auch die nohup-Kinder erben sie):
sg kvm -c 'bash ~/android/start-all.sh'
# analog: sg kvm -c 'bash ~/android/start-car.sh'
```

`newgrp kvm` funktioniert ebenfalls, startet aber eine neue Shell. Ohne KVM läuft der Emulator nur
in Software-Emulation und wird für Android-Tests unbrauchbar langsam.

## 6. Regelfall: Umgebung nutzen

```bash
# 1. Starten (idempotent; setzt auch adb forward 5277) — NUR wenn keine Telefon-Instanz läuft:
adb devices -l
sg kvm -c 'MEM=2048 bash ~/android/start-all.sh'
# Eine bereits gebootete Instanz wird wiederverwendet; niemals einen fremden Emulator killen.

# 2. Boot prüfen — die einzige verlässliche Anzeige
adb -s emulator-5554 shell getprop sys.boot_completed      # "1"
adb -s emulator-5554 shell getprop ro.build.version.sdk    # 35
# NICHT als Boot-Wahrheit: init.svc.bootanim (steht früh auf "stopped"),
# adb devices (zeigt "device" viel zu früh).

# 3. APK installieren/starten
#    Debug-APK: Klartext-HTTP für beliebige Hosts (LAN-Dev-Stack, z. B. http://172.20.5.64:8001).
#    Release-APK: HTTPS-only (Ausnahme Emulator/Loopback) und nur signiert installierbar.
adb -s emulator-5554 install -r android/app/build/outputs/apk/debug/app-debug.apk
adb -s emulator-5554 shell am start -n dev.reqogniloom.android/.app.MainActivity

# 4. Belege
mkdir -p /tmp/android-evidence
adb -s emulator-5554 exec-out screencap -p > /tmp/android-evidence/screen.png
adb -s emulator-5554 logcat -d -v time > /tmp/android-evidence/logcat.txt
```

**Dauer (gemessen, `ENVIRONMENT.yaml`):** Kaltstart mit erhaltener Userdata **~100 s**, **Erstboot
nach `-wipe-data` ~1450 s (~24 min)** (Zygote-Preload, Paket-Scan). Das ist kein Hänger.
**Screenshot direkt nach `boot_completed` ist oft leer (~5 KB):** 20–30 s warten und die Dateigröße
prüfen, bevor ein fehlendes UI gemeldet wird. Fortschritt statt Raten:

```bash
adb -s emulator-5554 logcat -d -v time \
  | grep -E "SystemServerTiming|PackageManager\(" | tail -3
```

**Automotive-Variante** (Car-UI, keine Telefon-Projektion, kein DHU):

```bash
sg kvm -c 'bash ~/android/start-car.sh'
adb -s emulator-5556 shell getprop sys.boot_completed     # "1"
```

Beide Emulatoren brauchen zusammen ~5,5 GB RAM (Swap eingeschlossen). Standard ist **eine**
Instanz; zwei nur, wenn `free -g`/Swap genug Platz zeigen. **Nie einen fremden Emulator beenden:**
prüfe zuerst `adb devices -l`; reicht der Speicher nicht, starte gar keinen zweiten, sondern nutze
die laufende Instanz oder überspringe den Lauf.

## 6a. AAOS-Weg (verifiziert 2026-12-03)

Die Car-App-Library-Oberfläche läuft auf dem **AAOS-AVD `auto-car`** (Android 13 / API 33, Port
5556) — nachgewiesen mit einem Demo-Projekt, nicht mit ReqogniLoom:

| Punkt | Fakt |
|---|---|
| Demo | `app_id de.duchrow.autodemo`, Projekt `~/auto-demo`; `ListTemplate` mit 3 Zeilen wurde vom Host gerendert, Tap auf Zeile 2 öffnete ein `MessageTemplate` mit Back |
| Start | `adb -s emulator-5556 shell am start -n <pkg>/androidx.car.app.activity.CarAppActivity` (die App-Kachel fehlt auf diesem Image) |
| Manifest | `uses-feature android.hardware.type.automotive` + `android.software.car.templates_host`; `meta-data com.android.automotive` → `@xml/automotive_app_desc` mit `<uses name="template"/>`; `activity androidx.car.app.activity.CarAppActivity` (`MAIN`/`LAUNCHER`). **Achtung:** `android:distractionOptimized` ist im compileSdk 35 **kein** öffentliches Attribut (AAPT-Fehler); die Laufzeit akzeptiert es, der Build nicht — ReqogniLoom setzt es daher nicht und liest den Zustand über `android.car` (optionale Library). **Pflicht auf `<application>`:** `<meta-data android:name="androidx.car.app.minCarApiLevel" android:value="1"/>` — die Bibliothek liest `ApplicationInfo.metaData`; unter `<service>` bricht der Host mit `Min API level not declared in manifest` ab. |
| Build | `android.useAndroidX=true`, `minSdk >= 29` (`app-automotive:1.4.0`), `createHostValidator()` **public** |
| Bedienung | `uiautomator dump` liefert für die Car-UI keine Knoten → Pixelkoordinaten für Taps nutzen |

**Für ReqogniLoom:** Die App hängt `feature:car` ein; `minSdk` der App ist deshalb **29**. Die
`uses-feature`-Einträge stehen im Car-Modul auf `required="false"`, damit die Phone-App
installierbar bleibt (die Demo ist car-only und setzt `true`). Start nach Installation:

```bash
cd android && gradle :app:assembleDebug
adb -s emulator-5556 install -r app/build/outputs/apk/debug/app-debug.apk
adb -s emulator-5556 shell am start -n dev.reqogniloom.android/androidx.car.app.activity.CarAppActivity
```

**Nicht abgedeckt:** Projektion/DHU (weiterhin Stub, §9), Mikrofon im projizierten Modus, echte
Head-Unit, TTS auf einer Head-Unit. Die AAOS-Fläche belegt Template-Rendering und Bedienbarkeit,
**nicht** die S0-Projektionsfragen.

**ReqogniLoom auf AAOS verifiziert (2026-12-04):** `feature:car` installiert, `CarAppActivity`
resumed, restricted `MessageTemplate` mit Titel „ReqogniLoom", Aktionen „Sprachnotiz"/„Später"
gerendert; Host liest `Min Car Api Level: [1]` (Meta-Data unter `<application>`), Logcat ohne
Host-Fehler, Screenshot 48.805 B. Der `distractionOptimized`-Eintrag der Demo ist mit compileSdk 35
nicht deklararierbar (AAPT); der Zustand kommt aus `android.car`.

## 7. Harte Regeln

1. **Niemals zwei Emulator-Instanzen parallel starten — und niemals einen fremden Emulator beenden.**
   Die Box ist geteilt: Ein laufender Emulator kann einem anderen Repo/Agenten gehören. Vor jedem
   Start `adb devices -l` und `adb -s <serial> shell getprop sys.boot_completed` prüfen und eine
   bereits gebootete Instanz **wiederverwenden**. `adb … emu kill`, `pkill qemu`, `adb kill-server`
   und das Entfernen von AVD-Locks sind tabu, außer die Instanz wurde von dir selbst für genau
   diese Aufgabe gestartet **und** niemand sonst nutzt sie. (Genau dieser Fehler ist passiert: ein
   fremdes AAOS-`emulator-5556` wurde gekillt.)
2. **`sys.boot_completed` ist die Wahrheit** — nicht `init.svc.bootanim`, nicht `adb devices`.
3. **Kein `-wipe-data` auf geteilten AVDs.** Ein Wipe kostet ~24 min Erstboot und zerstört den
   Zustand anderer Repos; nur mit ausdrücklicher Freigabe des Operators.
4. **Gradle und Emulator nicht gleichzeitig.** ~8 GB verfügbar: Gradle (2 GB Heap + Metaspace) plus
   ein 3-GB-Emulator passen nicht zusammen und haben die Instanz bereits einmal OOM-killed.
   Serialisieren: erst Build/Tests, dann Emulator mit `MEM=2048` — und nur, wenn ≥ 5 GB frei sind;
   sonst die Connected-Tests überspringen und das berichten.
5. **Keine Dateikopien vom tmpfs auf die Platte, solange qemu läuft.** Bei Speicherdruck laufen
   Kopien mit < 1 MB/s; Emulator vorher beenden (nur den eigenen).
6. **`pkill -f "<name>"` killt die eigene SSH-Sitzung**, weil die Remote-Kommandozeile den Suchstring
   enthält (Exit 255, keine Ausgabe). Klammer-Schreibweise verwenden: `pkill -f "[p]attern"`.
7. **Ein AVD-Eigentümer:** keine fremden Sessions/Repos auf derselben Box beschreiben; die AVDs
   (`~/.android/avd/auto2`, `auto-car`) sind gemeinsam genutzt.

## 8. Selbst aufsetzen (ohne sudo)

Gilt, wenn `~/opt/android/android-sdk` fehlt oder der Emulator nicht startet. Alles als `hermes`.

```bash
# 0. Voraussetzungen
ls -l /dev/kvm && [ -r /dev/kvm ] && [ -w /dev/kvm ] || echo "KVM-Zugriff fehlt (sg kvm!)"
free -g | head -2                     # ≥ 4 GB frei für -memory 3072

# 1. SDK + cmdline-tools
export ANDROID_SDK_ROOT=$HOME/opt/android/android-sdk
mkdir -p "$ANDROID_SDK_ROOT/cmdline-tools"
# cmdline-tools von https://developer.android.com/studio#command-line-tools-only laden und nach
# "$ANDROID_SDK_ROOT/cmdline-tools/latest" entpacken (Struktur: latest/bin/sdkmanager).

# 2. JDK 17 aus dem vorhandenen Archiv
mkdir -p /tmp/opencode && tar -C /tmp/opencode -xf "$HOME/opt/android/jdk17.tar"
export JAVA_HOME=/tmp/opencode/jdk17
export PATH="$JAVA_HOME/bin:$ANDROID_SDK_ROOT/platform-tools:$ANDROID_SDK_ROOT/emulator:$PATH"

# 3. Pakete (erprobte Kombination)
yes | "$ANDROID_SDK_ROOT/cmdline-tools/latest/bin/sdkmanager" --licenses
"$ANDROID_SDK_ROOT/cmdline-tools/latest/bin/sdkmanager" --install \
  "platform-tools" "emulator" "build-tools;35.0.0" "platforms;android-35" \
  "extras;google;auto" "system-images;android-35;google_apis_playstore;x86_64"

# 4. Telefon-AVD
echo no | "$ANDROID_SDK_ROOT/cmdline-tools/latest/bin/avdmanager" create avd \
  -n auto2 -k "system-images;android-35;google_apis_playstore;x86_64" -d pixel_6
# erwartet in ~/.android/avd/auto2.avd/config.ini:
# hw.lcd.width=1080, hw.lcd.height=2400, hw.lcd.density=420

# 5. Automotive-AVD (optional)
"$ANDROID_SDK_ROOT/cmdline-tools/latest/bin/sdkmanager" --install \
  "system-images;android-33;android-automotive;x86_64"
echo no | "$ANDROID_SDK_ROOT/cmdline-tools/latest/bin/avdmanager" create avd \
  -n auto-car -k "system-images;android-33;android-automotive;x86_64" -d automotive_1024p_landscape

# 6. Starten
sg kvm -c 'bash ~/android/start-all.sh'
```

**DHU-Bibliotheken ohne root** (nur für den ausdrücklichen Transport-Test; Projektion bleibt auf
dieser Instanz unmöglich, §9):

```bash
cd /tmp && apt-get download libc++1 libc++abi1
for d in libc++1_*.deb libc++abi1_*.deb; do dpkg-deb -x "$d" "$HOME/opt/lib"; done
source ~/android/env.sh
bash ~/android/dhu.sh --transport-test   # headless, SDL_VIDEODRIVER=dummy; Connect mit Stub nicht zu erwarten
bash ~/android/dhu.sh --gui              # nur mit X/GLX; scheitert ohne echtes Android Auto
```

## 9. DHU: auf dieser Instanz **nicht nutzbar**

- **Status:** `status.dhu.usable: false` in `~/android/ENVIRONMENT.yaml`. Das Play-Image liefert nur
  `com.google.android.projection.gearhead` als `AndroidAutoStubPrebuilt` (`versionName …-stub`);
  damit existiert **kein Head-Unit-Server**. Das DHU verbindet per ADB und bricht sofort ab
  („Failed to read from transport - disconnect").
- **`dhu.sh` verweigert den Start** ohne Argument (Exit 2) und verweist auf den Belegweg; erlaubt
  sind nur `--transport-test` (Binary/Libs prüfen) und `--gui` (scheitert ohne echtes AA).
- **Belegweg für UI:** `adb -s emulator-5554 exec-out screencap -p` + `logcat`; die Car-UI lässt
  sich auf dem **AAOS-AVD `auto-car`** (Port 5556) nativ prüfen (§6a, verifiziert), nicht als
  Telefon-Projektion.
- **Echte Projektion** braucht ein Google-Konto mit echtem Android Auto oder AAOS — beides ist auf
  dieser Instanz nicht vorhanden (`limits`: kein Google-Konto).
- Die S0-Fragen (Play-Kategorie, Mikrofon im projizierten Modus) beantwortet das DHU hier
  **nicht** — dafür gilt das Runbook in
  [`plans/evidence/2026-11-30-s0-android-auto.md`](plans/evidence/2026-11-30-s0-android-auto.md).

## 10. Bekannte Fallen

- `PROP_ERROR_HANDLE_CONTROL_MESSAGE (0x20)` und
  `AconfigFlags … settings_config.xml FileNotFoundException` sind Logcat-Rauschen, keine Ursache.
- **„System UI isn't responding"** nach dem Erstboot ist normal; `start-all.sh` klickt den Dialog
  weg, manuell geht `adb shell input tap 540 1363`.
- **Swap-Thrashing** ist die Ursache fast aller „die Platte ist langsam"-Diagnosen: erst `free -g`
  und `vmstat 1`, dann über die Disk reden.
- **Leerer Screenshot direkt nach dem Boot** (~5 KB): UI zeichnet 20–30 s später; Größe prüfen und
  erneut `screencap`, bevor „App startet nicht" gemeldet wird.
- **`dhu.sh` ohne Argument** bricht mit Exit 2 ab — das ist die beabsichtigte Stub-Erkennung, kein
  Defekt; nur `--transport-test`/`--gui` sind erlaubt (§9).
- **KVM-Rechte** sind prozessgebunden (Abschnitt 5), nicht nur benutzergebunden.

## 11. Grenzen dieser Instanz

- **Keine Telefon-Projektion:** Play-Image nur mit Android-Auto-Stub; DHU nicht nutzbar (§9).
- Kein Google-Konto → kein Play Store, **keine Play Console**, keine echte Android-Auto-App.
- Kein `sudo` mit Passwort → keine Systempakete, kein `x11vnc`, kein `apt install`.
- Emulator **headless**; Belege ausschließlich über `screencap`/`logcat`.
- `hw.ramSize` in der AVD-Definition wird beim Start durch `-memory` überschrieben (Default 3072,
  bei Speicherdruck 2048); zwei Emulatoren nur bei Swap-Reserve (~5,5 GB zusammen).

## 12. Bezug zum Android-Client

| Zweck | Ort |
|---|---|
| Maschinenlesbare Sandbox-Wahrheit | `~/android/ENVIRONMENT.yaml` (`hermes.android-testenv/v1`) |
| Repo-Spiegel davon | [`android-testumgebung.yaml`](android-testumgebung.yaml) |
| Client bauen/testen (JVM) | `cd android && gradle :app:testDebugUnitTest :app:lintDebug :app:assembleDebug` |
| Beide APKs bauen (Debug + Release) | `cd android && gradle :app:assembleDebug :app:assembleRelease -PappVersion="$(tr -d '[:space:]' < ../VERSION)"` — Release-Signatur aus `ANDROID_KEYSTORE_*` bzw. `android/keystore.properties` |
| CI (nicht required) | `.github/workflows/android.yml` |
| CI (Tag-Delivery, signierte APKs) | `.github/workflows/android-release.yml` (`v*`-Tags) |
| Teststufen T1/T2/T3, CI-Skizze | [`plans/2026-12-02-android-test-environment.md`](plans/2026-12-02-android-test-environment.md) |
| Car-Spike S0 (Runbook, GO/NO-GO) | [`plans/evidence/2026-11-30-s0-android-auto.md`](plans/evidence/2026-11-30-s0-android-auto.md) |
| AAOS-Weg (verifiziert) | §6a dieses Dokuments, `aaos_demo` in [`android-testumgebung.yaml`](android-testumgebung.yaml) |
| Client-Grenzen (kein Audio, kein P4) | [`../android/README.md`](../android/README.md) |

> Herkunft: Dieses Dokument fasst das sandbox-lokale Runbook zusammen und ersetzt es als
> repo-weite Referenz. Es enthält bewusst keine Zugangsdaten und keine maschinenlokalen Secrets;
> Änderungen an der Sandbox (Pfade, Skripte, Ports) gehören hier nachgezogen.
