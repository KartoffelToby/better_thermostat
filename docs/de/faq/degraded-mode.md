---
englishVersion: "22078cb2a32c"
title: Eingeschränkter Modus
description: Was die Warnung zum eingeschränkten Modus bedeutet und wie Better Thermostat weiterregelt, wenn Sensoren ausfallen.
slug: de/faq/degraded-mode
---

Better Thermostat zeigt eine Reparaturmeldung zum **eingeschränkten Modus**, sobald
einer der konfigurierten Sensoren nicht mehr verfügbar ist: der
Raumtemperatursensor, der Fenstersensor, der Türsensor, der
Luftfeuchtigkeitssensor, der Außensensor oder die Wetter-Entität. Auch ein nicht
verfügbares Klimagerät zählt dazu. Das Thermostat läuft weiter. Die Meldung sagt dir,
dass es mit weniger Informationen arbeitet, als du konfiguriert hast.

In den ersten fünf Minuten nach dem Start wird die Warnung unterdrückt. So haben
langsame Integrationen (zum Beispiel Wetterdienste aus der Cloud) Zeit, sich zu
melden, bevor du sie siehst.

## Was weiterhin funktioniert

Better Thermostat bleibt nicht stehen, sondern schränkt sich schrittweise ein. Die
Qualität der Regelung sinkt dabei Stufe für Stufe:

1. **Optimal**: Der Raumsensor liefert Werte, alles arbeitet wie konfiguriert.
2. **Ersatzsensoren**: Der Raumtemperatursensor ist nicht verfügbar, aber mindestens
   ein Heizkörperthermostat (TRV) meldet seine interne Temperatur. Better Thermostat
   regelt dann nach dem Mittel der TRV-internen Temperaturen. TRVs messen direkt am
   heißen Ventil, rechne also mit weniger Genauigkeit. Das ist immer noch besser, als
   nach einem eingefrorenen letzten Messwert zu regeln.
3. **Halten**: Weder der Raumsensor noch eine TRV-Temperatur ist brauchbar (zum
   Beispiel bei einem Ausfall des Zigbee-Netzes). Der Regler passt nichts mehr an,
   und die TRVs behalten ihren zuletzt gesendeten Zustand. Der Frostschutz gilt
   weiterhin für jeden Schreibvorgang.

Manche Geräte lassen sich nur über ihr Ventil steuern, etwa ein Shelly BLU TRV oder
Gen1-TRV mit direkter Ventilsteuerung. Für sie fordert die Stufe „Halten“ eine feste
Notöffnung von 25 % an, weil ihr eigenes Thermostat nicht übernehmen kann. So bleibt
eine begrenzte Heizleistung erhalten, ohne dass ein womöglich ganz geöffnetes Ventil so
stehen bleibt. Boost setzt diese Öffnung nicht außer Kraft. Ausschalten und offene
Fenster oder Türen schließen das Ventil weiterhin, ebenso ein ungültiger gespeicherter
Kalibrierungsmodus, für den es eine eigene Reparaturmeldung gibt. Better Thermostat
schreibt und wiederholt dabei wie gewohnt und regelt wieder, sobald die Sensoren nach
ihrer Rückkehr lange genug stabil sind. Damit der Befehl ankommt, muss das Gerät
erreichbar bleiben. Eine feste Öffnung kann keinen Frostschutz garantieren, und sie ist
kein lokaler Ersatz, wenn Home Assistant oder das Netzwerk ausfällt.

Manche TRVs regeln nach einer Raumtemperatur, die Better Thermostat in sie schreibt, zum
Beispiel das Sonoff TRVZB. Solange der Raumsensor keinen Messwert liefert, bekommen sie
diese Temperatur nicht mehr. Better Thermostat sendet den letzten Wert des Sensors nicht
weiter, daher wechselt das TRV nach seiner eigenen Zeitgrenze (beim TRVZB zwei Stunden)
auf seinen eigenen Sensor zurück. Der erste Messwert nach dem Ausfall wird sofort in das
TRV geschrieben.

Eine Stufe tiefer geht es, wenn der Ausfall etwa zwei Minuten angehalten hat. Wieder
hinauf geht es, wenn die Sensoren etwa fünf Minuten stabil waren. Kurze Aussetzer eines
Sensors lassen das Verhalten also nicht hin- und herspringen.

## So siehst du die aktuelle Stufe

Die Climate-Entität von Better Thermostat zeigt die Stufe im Attribut
`control_mode` (`optimal`, `sensor_fallback` oder `hold`), dazu
`degraded_for_seconds` (wie lange die Einschränkung schon dauert) und
`unavailable_sensors`. Das Attribut `calibrator_health` zeigt für jedes TRV, wie es
seinem Kalibrierungsregler geht: `healthy`, `non_finite` (ein gelernter Wert war keine
Zahl), `oscillating`, `runaway_gains` oder `windup_suspect`. Du findest die Attribute
unter **Entwicklerwerkzeuge → Zustände**.

## Was du tun solltest

- Prüfe die genannten Sensoren: Batterie, Stromversorgung und ob die Entität in Home
  Assistant `unavailable` oder `unknown` zeigt.
- Bei Wetter- oder Außensensoren aus der Cloud prüfe die Integration, die sie
  bereitstellt.

Die Reparaturmeldung verschwindet von selbst, sobald alle konfigurierten Sensoren
wieder verfügbar sind. Sie verschwindet auch, wenn du einen Sensor, den es nicht mehr
gibt, aus den Einstellungen von Better Thermostat entfernst.
