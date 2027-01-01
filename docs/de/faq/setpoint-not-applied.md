---
englishVersion: "38b33f50b209"
title: Solltemperatur nicht übernommen
description: Was die Reparaturmeldung „übernimmt die Solltemperatur nicht“ bedeutet und wie du das Problem behebst.
slug: de/faq/setpoint-not-applied
---

Better Thermostat zeigt diese Reparaturmeldung, wenn eines seiner
Heizkörperthermostate (TRVs) dauerhaft eine andere Solltemperatur meldet als die, die
Better Thermostat ihm schreibt. Die Meldung nennt das TRV, die gewünschte
Solltemperatur und die, die das TRV meldet, jeweils nach dem Stand des letzten
Regelzyklus. Das TRV steht außerdem im Attribut `errors` des Thermostats. Deshalb
reagieren der Geräteauslöser `device_error` und der [Blueprint für Gerätefehler](/de/setup/automation-blueprints/) darauf.

## Wann sie erscheint

Ein Schreibvorgang, der im Funk verloren geht, ist kein Fehler. Better Thermostat
vergleicht in jedem Regelzyklus die Solltemperatur, die das TRV meldet, mit der
gewünschten und schreibt sie erneut, wenn beide abweichen. Eine Differenz bis zu einem
Schritt des TRV gilt als übernommen, denn manche Geräte runden einen geschriebenen Wert
auf ihr eigenes Raster.

Übernimmt das TRV den Wert nicht, folgt der zweite Schreibvorgang nach dem normalen
Abstand von 30 Sekunden (zehn Minuten bei einem HomematicIP-Thermostat). Jeder weitere
wartet doppelt so lange wie der vorige, höchstens aber eine Stunde. Die Meldung
erscheint, wenn das TRV den Wert auch nach sechs Schreibvorgängen hintereinander nicht
hält. Beim Abstand von 30 Sekunden betragen die Wartezeiten 30 Sekunden, 1, 2, 4 und 8
Minuten. Die Meldung erscheint also etwa eine Viertelstunde nach dem ersten
Schreibvorgang. Ein HomematicIP-Thermostat wartet 10, 20 und 40 Minuten und dann zweimal
eine Stunde, seine Meldung erscheint gut drei Stunden nach dem ersten Schreibvorgang.
Danach verdoppeln sich die Wartezeiten weiter, bis sie eine Stunde erreichen. Von da an
schreibt Better Thermostat die Solltemperatur einmal pro Stunde. Änderst du die
Solltemperatur des Raums, folgt der nächste Schreibvorgang wieder im normalen Takt.

## Häufige Ursachen

- Das TRV hat eine eigene Sollwertgrenze, die niedriger ist als das Maximum, das es an
  Home Assistant meldet. Manche Kalibrierungsmodi verlangen von einem TRV eine
  Solltemperatur weit über der des Raums, bis hinauf zu diesem gemeldeten Maximum, und
  das TRV lehnt sie ab oder begrenzt sie. Prüfe in Zigbee2MQTT Einstellungen wie
  `max_heat_setpoint_limit` und `min_heat_setpoint_limit`.
- Das TRV ist in einem Modus oder Preset, in dem es Solltemperaturen ignoriert, zum
  Beispiel in einem Zeitplan- oder Programmmodus.
- Das TRV hat die Funkverbindung verloren, oder seine Batterie ist schwach.

## So behebst du es

1. Öffne in Home Assistant die Geräteseite des TRV und vergleiche seine Solltemperatur
   mit der aus der Meldung.
2. Hält das TRV einen niedrigeren Wert als gewünscht, erhöhe seine eigene
   Sollwertgrenze mindestens auf das Maximum, das es meldet.
3. Stelle sicher, dass das TRV in einem manuellen Modus oder Heizmodus ist, in dem es
   der gesendeten Solltemperatur folgt.
4. Prüfe die Batterie und die Funkverbindung.

Die Meldung verschwindet von selbst, und das TRV verschwindet aus dem Attribut
`errors`, sobald das TRV die gewünschte Solltemperatur meldet oder die, die Better
Thermostat zuletzt geschrieben hat.
