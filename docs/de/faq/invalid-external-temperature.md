---
englishVersion: "b1d517d49bbe"
title: Ungültige externe Temperatur
description: Was die Reparaturmeldung „ungültige Außentemperatur“ bedeutet und wie du das Problem behebst.
slug: de/faq/invalid-external-temperature
---

Better Thermostat zeigt diese Reparaturmeldung, wenn der Raumtemperatursensor eines Better Thermostat einen Wert meldet, den es nicht verwenden kann. Die Meldung nennt das Better Thermostat und den Wert, den der Sensor gemeldet hat.

Ein Wert wird abgelehnt, wenn er keine Zahl ist oder außerhalb von −50 °C bis 60 °C liegt. Meldet ein Sensor in Fahrenheit, wird der Wert zuerst umgerechnet, der Bereich ist dann −58 °F bis 140 °F. `unknown` und `unavailable` lösen diese Meldung nicht aus. Sie gelten als fehlender Sensor und führen stattdessen zum [eingeschränkten Modus](/de/faq/degraded-mode).

## Was Better Thermostat tut

Es ignoriert den Messwert und regelt weiter nach der letzten Raumtemperatur, die es angenommen hat. Mit dem nächsten gültigen Messwert verschwindet die Meldung von selbst.

Sendet der Sensor weiter ungültige Werte, hat der Raum keine brauchbare Temperatur. Nach etwa zwei Minuten weicht Better Thermostat auf die Temperaturen aus, die die Heizkörperthermostate (TRVs) selbst messen. Das beschreibt [Eingeschränkter Modus](/de/faq/degraded-mode).

## Häufige Ursachen

- Die Entität, die als Raumtemperatursensor ausgewählt ist, ist kein Temperatursensor, sondern zum Beispiel ein Batteriestand, ein Luftfeuchtigkeitssensor oder ein Textsensor.
- Die Integration des Sensors veröffentlicht einen Platzhalter außerhalb von −50 °C bis 60 °C, solange sie keinen Messwert hat.
- Der Sensor meldet in einer anderen Einheit als °C oder °F, etwa in Kelvin. Better Thermostat liest eine solche Zahl als °C.
- Der Sensor ist defekt, oder seine Batterie ist zu schwach, um richtig zu messen.

## So behebst du es

1. Öffne den in der Meldung genannten Sensor unter **Einstellungen → Geräte & Dienste → Entitäten** und sieh dir seinen Verlauf an. Prüfe, ob die Werte Raumtemperaturen sind und ob die Einheit °C oder °F ist.
2. Ist die falsche Entität ausgewählt, öffne den Eintrag von Better Thermostat, wähle **Konfigurieren** und dann unter **Raumtemperatursensor** den richtigen Sensor.
3. Veröffentlicht der Sensor manchmal Platzhalter, filtere sie mit einem [Template-Sensor](https://www.home-assistant.io/integrations/template/) oder der [Filter-Integration](https://www.home-assistant.io/integrations/filter/) heraus und wähle stattdessen diesen Sensor aus.
4. Ist der Sensor defekt, tausche seine Batterie oder den Sensor selbst aus.
