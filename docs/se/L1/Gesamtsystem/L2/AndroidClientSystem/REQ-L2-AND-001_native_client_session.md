---
type: REQ
scope: REQ-L2-AND-001
status: Implemented
date: 2026-12-04
author_agent: se-requirements
spec: docs/specs/2026-11-30-android-capture-app-design.md
spec_id: SPEC-android-capture-app
sources:
  - docs/specs/2026-11-30-android-capture-app-design.md
  - docs/plans/2026-11-30-android-capture-app.md
  - android/README.md
open_adrs: []
---

# REQ-L2-AND-001: Native Client-Session mit Server-URL-Bindung, httpOnly-Cookie und CSRF

**Implementation State:** Implemented
**Test Status:** Covered (JVM: ServerUrlTest, CookieJarTest, SessionStoreTest, HostBindingTest, ErrorMappingTest inkl. MFA-Mapping, ApiContractTest "login stores the session cookies and refresh re-sends them with the csrf header"; instrumentiert: KeystoreSecretCipherTest; E2E gegen den Dev-Stack: Login und Workspace-Auswahl verifiziert)
**Traceability:** REQ-L1-033, REQ-L1-010 (mitwirkend), REQ-L1-006 (mitwirkend)
**Priority:** mandatory
**Verifikationsmethode:** JVM-Unit- und Contract-Tests, ein instrumentierter Keystore-Test, E2E gegen den Dev-Stack; kein Compose-UI-Test fuer den Login-Screen.
**Remarks:** Der Refresh-Pfad ist ausschliesslich cookie-basiert, weil `POST /api/v1/auth/refresh/` den Refresh-Token nur aus dem httpOnly-Cookie liest und keinen Body-Token zurueckgibt.

## Beschreibung

Der Android-Client MUSS sich gegen eine frei konfigurierbare Server-URL anmelden und die
Session so halten, dass sie dieselben Sicherheitseigenschaften wie der Web-Client besitzt:
Die JWTs liegen in den httpOnly-Cookies des Servers (`reqogniloom_access`,
`reqogniloom_refresh`), werden verschluesselt im Android-Keystore-Store persistiert und
niemals in einem Body-Feld oder Log gehalten. Unsichere Methoden tragen `X-CSRFToken` aus dem
`csrftoken`-Cookie. Der Refresh laeuft ueber `POST /api/v1/auth/refresh/` und wird pro Aufruf
hoechstens einmal versucht; scheitert er, folgt Logout statt Retry-Sturm. Eine zweite
Faktor-Anforderung (`401` mit `code` beginnend `MFA_`) wird als eigener Fehlerzustand
abgebildet und fuehrt zu einer verstaendlichen Meldung, nicht zu einem Crash.

Der erste Kontakt zu einem Host wird als Trust-on-first-use gebunden (Host + SHA-256 des
vorgelegten Zertifikats). Weicht spaeter Host oder Fingerabdruck ab, blockiert der Client
jeden weiteren Request, bis der Nutzer die Abweichung explizit bestaetigt; das Zertifikat
wird nie still neu gepinnt. Ein `http://`-Ziel ist im Release-Build nur fuer Loopback- und
Emulator-Hosts zulaessig (siehe REQ-L2-AND-006).

## Akzeptanzkriterien

- [ ] `https://` wird fuer jeden Host akzeptiert; `http://` wird im Debug-Build fuer jeden Host, im Release-Build nur fuer `localhost`, `127.0.0.1`, `[::1]` und `10.0.2.2` akzeptiert; jede andere Eingabe liefert eine verstaendliche Meldung statt einer Exception.
- [ ] Der Login setzt die Session ueber die httpOnly-Cookies des Servers; die App fuehrt kein Access- oder Refresh-Token in einem Body-Feld und persistiert die Cookies nur verschluesselt (Keystore).
- [ ] Jede unsichere Methode (`POST`, `PUT`, `PATCH`, `DELETE`) traegt `X-CSRFToken` aus dem `csrftoken`-Cookie; ein daraus folgender `403` wird als typisierter `FORBIDDEN`-Fehler mit verstaendlicher Meldung angezeigt.
- [ ] Ein `401` mit `code` beginnend `MFA_` wird als `MFA_REQUIRED` abgebildet; die App zeigt eine MFA-Aufforderung und meldet den Nutzer nicht still ab.
- [ ] Der erste erfolgreiche Kontakt speichert Host und SHA-256-Zertifikatsfingerabdruck; ein spaeterer Host- oder Fingerabdruck-Wechsel blockiert jeden weiteren Request bis zur expliziten Bestaetigung (fail-closed, `HostNotConfirmedException`).
- [ ] Der Refresh wird pro Aufruf hoechstens einmal versucht; ein fehlgeschlagener Refresh fuehrt zu Logout, nicht zu wiederholten Versuchen.
- [ ] Ein Prozess-Neustart stellt die Session ueber `GET /api/v1/auth/me/` wieder her (Zustand `LoggedIn`) oder meldet sauber ab (Zustand `LoggedOut`).
