---
englishVersion: "87649b4673fa"
title: Fehlende Entität
description: Was die Reparaturmeldung „zugehörige Entität fehlt“ bedeutet und wie du das Problem behebst.
slug: de/faq/missing-entity
---

Better Thermostat zeigt eine Reparaturmeldung **zugehörige Entität fehlt**, wenn
eines der konfigurierten Heizkörperthermostate (TRVs) in Home Assistant nicht
verfügbar ist. Nicht verfügbare Sensoren, etwa der Raumtemperatursensor oder ein
Fenstersensor, führen stattdessen zur Meldung
[Eingeschränkter Modus](/de/faq/degraded-mode).

## Häufige Ursachen

- Die Batterie des Geräts ist leer, oder es hat die Funkverbindung verloren.
- Die Integration, die die Entität bereitstellt, ist nicht geladen oder konnte nicht
  starten.
- Die Entität wurde entfernt. Die Entitäts-ID, mit der Better Thermostat konfiguriert
  ist, gibt es also nicht mehr. Eine umbenannte Entität ist nicht die Ursache: Einer
  neuen Entitäts-ID folgt Better Thermostat von selbst.

- Das Gerät ist absichtlich stromlos, zum Beispiel ein Wandthermostat, das von der
  Wärmepumpe oder dem Heizkessel versorgt wird und mit ihnen ausgeht. Siehe
  [Thermostate ohne Strom](#thermostats-without-power).

## So behebst du es

1. Öffne **Einstellungen → Geräte & Dienste** und suche die Entität, die in der
   Meldung steht. Prüfe die Batterie des Geräts und verbinde es bei Bedarf neu.
2. Hast du das Gerät durch eines mit anderer Entitäts-ID ersetzt, öffne das Better
   Thermostat unter
   **Einstellungen → Geräte & Dienste → Better Thermostat → Konfigurieren** und wähle
   die neue Entität anstelle der alten.
3. Gibt es das TRV nicht mehr, entferne es aus der Konfiguration von Better
   Thermostat.

Die Meldung verschwindet von selbst, sobald die Entität wieder verfügbar ist oder du
sie aus der Konfiguration von Better Thermostat entfernst. Startet Home Assistant oder
lädt der Eintrag von Better Thermostat neu, etwa nach dem Speichern der Einstellungen,
bekommt ein TRV einige Minuten Zeit, sich zu melden, bevor die Meldung erneut
erscheint.

## Thermostate ohne Strom

Werden deine Thermostate zusammen mit der Heizung abgeschaltet, wähle in der
Konfiguration von Better Thermostat als **Verfügbarkeitswächter** eine Entität, die an
ist, solange sie Strom haben: den Schalter für die Stromversorgung der Wärmepumpe oder
einen Binärsensor, der ihm folgt. Solange der Wächter aus ist, löst ein nicht
verfügbares Thermostat keine Meldung aus, und eine Meldung von vorher wird
zurückgezogen. Schaltet der Wächter ein, gilt die **Karenzzeit nach dem Einschalten des
Verfügbarkeitswächters** (standardmäßig 10 Minuten). So lange haben die
Thermostate Zeit, sich zurückzumelden, bevor ein noch fehlendes gemeldet wird.
