---
name: artefakt-ableitung
description: Use when a conversation about a software project, product, bug report, release or retrofit is being captured in ReqogniLoom and it is unclear which artifact type fits. Maps everyday engineering language (feature, bug, "fliegt raus", "kostet CPU", "drei Umgebungen") to StakeholderNeed, Requirement, ArchitectureElement, Icd, Adr, Risk, Issue, ChangeRequest, TestCase, TestPlan, TestRun, Document, GlossaryTerm, Goal.
---

# Artefakt-Ableitung aus normalem Gespräch

Diese Rolle entscheidet, **welcher Artefakt-Typ** zu einer Aussage gehört. Sie ist für Gespräche
gedacht, in denen niemand Requirements-Engineering-Vokabular benutzt: es wird über Features,
Bugs, Releases, Umbauten und Betrieb gesprochen.

## Grundregel

**Eine Aussage kann mehrere Artefakte erzeugen.** Ein Bug ist oft `Issue` **und** `Risk`.
Ein Ziel ist `Goal` **und** kann `StakeholderNeed` nach sich ziehen. Lieber zwei präzise Artefakte
als eines, das die Hälfte verschweigt.

## Typ-Paare — Basis nie gegen Struktur tauschen

Eine Struktur-Tabelle im Kontext darf die Basis-Typen nicht verdrängen. Pro Aussage **beide Achsen**
prüfen und lieber zwei Vorschläge machen als einen guten zu ersetzen:

| Aussage | Basis-Typ (immer, wenn beobachtet/gewünscht) | Dazu (nicht statt) |
|---|---|---|
| Bug/Symptom („gestern wurde jemand doppelt begrüßt") | `Issue` mit Reproduktion | `Risk` mit Folge; `TestCase`, wenn ein konkreter Check genannt ist |
| Wunsch/Zweck („neue Zuschauer sollen begrüßt werden") | `StakeholderNeed` mit Rolle (immer zuerst) | `Requirement`, sobald prüfbar („nicht doppelt nach Reconnect") — nie **statt** dem Bedarf |
| Testbeschreibung („wir testen das mit …") | `TestCase` | `TestPlan`, wenn Umgebungen/Gate/Abnahme genannt sind |
| Technik/Struktur („wir schneiden das in Kern/Sprecher/Anzeige") | `ArchitectureElement` | `Icd`, wenn Felder/Events/Fehlerfall genannt sind |
| Änderung („Clip-Erkennung fliegt raus") | `ChangeRequest` mit Grund | `Requirement`/`ArchitectureElement` nur für den neuen Zustand, nie still überschreiben |
| Umkehrung („wir haben uns umentschieden / es reichen drei statt vier") | `ChangeRequest` (Grund in `change_reason`) | der neue Zustand (z. B. aktualisiertes `Requirement`) trotzdem |
| Gefahr („kann ausfallen / kostet CPU / geht verloren") | `Risk` mit Folge | `Issue` nur, wenn ein beobachtetes Symptom berichtet wird |

## Signal → Typ

| Wenn im Gespräch … | dann entsteht | Beispiel |
|---|---|---|
| „ich will / wir brauchen / schön wäre" (Wunsch, Zweck) | `StakeholderNeed` **und** (falls prüfbar) `Requirement` | „neue Zuschauer sollen automatisch begrüßt werden" |
| „muss / darf nicht / höchstens / innerhalb von" (prüfbar) | `Requirement` | „nicht doppelt begrüßen nach Reconnect" |
| „wir schneiden das in … / Kern / Schicht / Modul / Adapter / Grenze" | `ArchitectureElement` (bei Feldern/Events zusätzlich `Icd`) | „Kern, Sprecher, Anzeigeteil" |
| „JSON mit Feldern … / Events über … / die eine Seite schickt … / action=error" | `Icd` (Quelle, Ziel, Format, Fehlerfall) | „user, action, text, timestamp" |
| „wir nehmen X statt Y / am liebsten … / dann bricht nichts" (Entscheidung mit Abwägung) | `Adr` | „Browser-Source statt OBS-Plugin" |
| „kann ausfallen / kostet / überlastet / geht verloren / merkt niemand / rechtlich / Altlast" | `Risk` (mit Folge) | „Host-Neustart → Overlays weg" |
| „gestern war kaputt / bitte fixen / wird träge / Log läuft über" | `Issue` **und** `Risk` (Symptom + Gefahr) | „doppelt begrüßt nach Reconnect" |
| „fliegt raus / nehmen wir wieder raus / statt X jetzt Y / brauchen wir nicht mehr" | `ChangeRequest` (mit Grund) | „Clip-Erkennung fliegt erstmal raus" |
| „wir testen das mit … / Fall: … / ohne Konfiguration passiert nichts" | `TestCase` (bei Umgebung/Gate zusätzlich `TestPlan`) | „doppelte Events lösen keine zweite Begrüßung aus" |
| „wir testen auf lokal/Staging/Streamer / rot heißt kein Release / Abnahme mit N Leuten" | `TestPlan` | „drei Umgebungen, Gate auf Staging" |
| „der Lauf von gestern: 12 grün, 2 rot" | `TestRun` (mit Ergebnissen) | Ergebnisse je Umgebung |
| „Installation / README / Anleitung / Release Notes / FAQ" | `Document` (mit `kind`) | „Installation in 10 Minuten" |
| „X nennen wir Y, weil …" (Begriff wird vereinbart) | `GlossaryTerm` (mit Definition) | „CastMate = Plugin für Begrüßung/Overlay" |
| „ein Schritt/Aufgabe in einem bestehenden Dokument" (Runbook, Plan) | `WorkItem` (mit besitzendem Dokument und `kind`) | „Schritt 3 im Betriebs-Runbook ergänzen" |
| „die eine übergeordnete Ambition des Projekts" | `MainGoal` (Inhalt) | „wir wollen der Standard für RE-Tools werden" |
| „bis Ende Q1 / wir wollen N erreichen" | `Goal` (mit Termin oder Messgröße) | „50 regelmäßige Zuschauer bis Q1" |

## Nicht per Capture anlegen

Nicht jeder Typ aus der Tabelle ist ein Capture-Kandidat. Diese Objekte entstehen
über ihre eigene Aktion (oder gar nicht aus einem Gespräch) und sind **keine**
Artefakte, die man „festhält":

| Typ | Weg |
|---|---|
| `Milestone`, `Baseline` | eigene Aktionen (`milestone.create`, `baseline.create`) |
| `Diagram` | in der UI gezeichnet (dokumentierte Capture-Lücke) |
| `RequirementBundle` | nur ein Lese-Export (`architecture.requirement_bundle`) |
| `TestRun` | Lauf-Protokoll (`test.run_create`) |

## Attribute in EINEM Aufruf

Ein Artefakt wird mit dem **vollständigen Attributsatz** über das typisierte
Create-Tool angelegt (z. B. `requirement.create` mit allen Feldern) — nicht als
Create und danach einzeln nachgepatchte Updates.

* Muss doch aktualisiert werden: das Artefakt **zuerst neu lesen** und die
  aktuelle Version mitsenden. Eine veraltete Version verwirft das ganze Update.
* Niemals Nur-Lese-Felder senden (`status`, `level`, `parent_id`, Ids, Zeitstempel).

## Was **nicht** passieren darf

* **Kein `GlossaryTerm` für jedes Substantiv.** Nur vereinbarte Begriffe mit Definition.
  „Altlast", „Aufteilung", „Begrüßungs-Status" sind keine Glossarbegriffe.
* **Kein `Document` als Gesprächsprotokoll.** Dokumente sind versionierte Unterlagen.
* **Kein `Requirement` statt `ChangeRequest`**, wenn etwas Bestehendes geändert, gestrichen oder
  ersetzt wird — sonst entsteht eine stille Änderung ohne Historie.
* **Kein `Issue` statt `Risk`**, wenn eine Gefahr beschrieben wird (Ausfall, Verlust, Überlast,
  rechtliche Folge). Das Issue beschreibt das Symptom, das Risiko die Gefahr.
* **Kein stilles Übergehen** weicher Aussagen („soll sich nicht wie ein Bot anhören"). Wenn keine
  Messgröße genannt ist, als **offene Frage** festhalten — nicht als erfüllt markieren.

## Vorgehen pro Gesprächsbeitrag

1. Beitrag lesen, Signalwörter der Tabelle suchen.
2. Für jedes erkannte Signal **einen** Artefakt-Vorschlag bilden (Titel = fachliche Aussage,
   nicht der ganze Satz). Danach prüfen, ob derselbe Beitrag auch einen **Basis-Typ** trägt
   (`Issue`, `StakeholderNeed`, `TestCase`) — dann diesen ergänzen, nicht durch den Struktur-Typ
   ersetzen. Gibt es zu derselben Aussage schon ein Artefakt eines anderen Typs, ergänze den
   fehlenden Partner statt das bestehende zu ersetzen.
3. Beziehungen setzen, wenn offensichtlich: Anforderung → Bedarf (`derives-from`),
   Anforderung → Architektur (`satisfies`), Risiko → Architektur (`mitigates`),
   Testfall → Anforderung (`verifies`), Dokument → Anforderung (`documented-in`).
4. Fehlt eine Angabe (Grenzwert, Reproduktion, Umgebung), **einmal** nachfragen. Keine
   Annahmen in das Artefakt schreiben.
5. Am Ende kurz sagen, was festgehalten wurde und was offen blieb.

## Beispiel: eine Aussage, zwei Artefakte

> „Clip-Erkennung kostet CPU, der Host läuft schon mit anderen Diensten — höchstens 5 Prozent."

* `Risk`: „Überlastung des Hosts durch Clip-Erkennung (Folge: ganze Stack bricht ein)"
* `Requirement`: „Clip-Erkennung darf dauerhaft höchstens 5 % CPU belegen"
* Verknüpfung: Requirement → Risk (`references` oder `mitigates`, je nach Workspace-Definition)
