---
englishVersion: "a324fc128738"
title: Rezepte für Automationen
sidebar:
    order: 6
description: Automationen für Home Assistant, die Schalter, Zahlen, Presets und HVAC-Modi von Better Thermostat kombinieren, für Situationen, für die es keine eigene Einstellung gibt.
---

Better Thermostat gibt jedem Raum einige Einstellungen, die eine Automation ändern kann: die Schalter **Lernen pausieren**, **Fenstererkennung** und **Geräte freigeben**, die Zahlen **Außentemperatur-Schwelle** und **Toleranz**, die Presets, den HVAC-Modus und die Aktion `better_thermostat.run_valve_maintenance`. Wann sie sich ändern, entscheidest du. Ob der Heizkessel gerade Warmwasser bereitet, der Kamin brennt oder ein sonniger Nachmittag Solarüberschuss bringt, weiß Home Assistant, Better Thermostat aber nicht. Deshalb gehört die Entscheidung in eine Automation.

Diese Seite sammelt solche Automationen danach, was du erreichen willst. Steht das Rezept schon auf einer anderen Seite, führt ein Link dorthin.

Eine Automation fügst du unter **Einstellungen → Automationen & Szenen** im YAML-Modus hinzu. Die Entitäts-IDs unten sind Beispiele: Better Thermostat benennt seine Entitäten nach dem Gerät. Ein Gerät namens *Living room* hat also `climate.living_room`, `switch.living_room_pause_learning`, `switch.living_room_window_detection`, `switch.living_room_release_devices` und `number.living_room_outdoor_temperature_threshold`. Deine eigenen findest du auf der Geräteseite. Ein Gerät mit Klimagerät hat die HVAC-Modi `heat_cool` und `off` statt `heat` und `off`; nimm für einen solchen Raum in den Rezepten unten `heat_cool`.

:::note[Auf Deutsch heißen die IDs anders]
Home Assistant bildet neue Entitäts-IDs aus den Namen in deiner Systemsprache. In einem deutschen Home Assistant heißt `switch.living_room_pause_learning` deshalb zum Beispiel `switch.wohnzimmer_lernen_pausieren`. Die Beispiele hier verwenden englische IDs. Deine eigenen stehen auf der Geräteseite.
:::

## Gelernte Werte sauber halten

Wird der Raum aus einem Grund wärmer oder kälter, den Better Thermostat nicht sehen kann, schalte **Lernen pausieren** ein. Die Regelung läuft weiter, aber gelernt wird erst wieder, wenn der Schalter aus ist. [Lernen pausieren](/de/setup/pause-learning/) erklärt den Schalter und enthält die Rezepte:

- **Wenn der Heizkessel Warmwasser bereitet oder die Wärmequelle gesperrt ist**, pausiere das Lernen so lange: [Der Heizkessel bereitet Warmwasser](/de/setup/pause-learning/#the-boiler-heats-hot-water) oder der [Blueprint](/de/setup/automation-blueprints/) *Pause learning while the heat source delivers no heat*.
- **Wenn ein Kamin oder Ofen den Raum wärmt**, pausiere das Lernen in diesem Raum und in den Räumen daneben: [Im Kamin brennt ein Feuer](/de/setup/pause-learning/#a-fireplace-is-lit) oder der [Blueprint](/de/setup/automation-blueprints/) *Pause learning while the fireplace burns*. Er kann auch ein Preset setzen, solange das Feuer brennt.
- **Wenn ein Ferienhaus wochenlang auf Frostschutz steht**, pausiere das Lernen für diese Zeit: [Wochenlang abwesend oder auf Frostschutz](/de/setup/pause-learning/#away-or-frost-protection-for-weeks).

## Herausfinden, wer die Heizung verstellt hat

Ändert sich die Solltemperatur oder der Modus und du weißt nicht, warum? Die Sensoren **Letzte Sollwertänderung** und **Letzte Modusänderung** nennen die Ursache und wer dahintersteckt. Außerdem löst Better Thermostat bei jeder Änderung ein Ereignis aus. Unter [Warum sich der Sollwert geändert hat](/de/setup/entities/#why-the-target-changed) steht ein Rezept, das dich benachrichtigt, wenn ein Heizkörperthermostat (TRV) den Sollwert von sich aus verstellt. Willst du erfahren, wenn ein TRV nicht mehr folgt, findest du unter [Ob die TRVs folgen](/de/setup/entities/#whether-the-trvs-follow) ein Rezept für den Sensor **TRV-Status**.

## Weniger heizen, solange niemand im Raum ist

Sag dem Thermostat, wer da ist: Wähle in seinen Optionen **Personen** für das ganze Haus, **Präsenzsensoren** für einen einzelnen Raum oder beides. Solange niemand da ist, hält es das Preset Abwesend, egal was ein Zeitplan auswählt. Mit der Rückkehr gilt wieder deine Einstellung. Ist **Rückkehrzeiten lernen** eingeschaltet, ist der Raum warm, wenn du normalerweise nach Hause kommst. [Anwesenheit](/de/setup/presence/) erklärt die Wartezeiten und was Vorrang vor was hat. Eine Automation brauchst du dafür nicht. Willst du trotzdem eine, zum Beispiel um benachrichtigt zu werden, wenn alle aus dem Haus sind, übernimmt der [Blueprint](/de/setup/automation-blueprints/) *Away preset when nobody is home* einen Teil davon. Die Temperatur für Abwesend stellst du am Gerät ein, siehe [Presets](/de/setup/presets/). Fenster- und Türsensoren arbeiten in beiden Fällen weiter.

## Selbst bestimmen, was ein offenes Fenster auslöst

Der Schalter **Fenstererkennung** legt fest, ob die Fenster- und Türsensoren die Heizung ausschalten. [Die Fenstererkennung ausschalten](/de/faq/window-sensor/#turning-window-detection-off) beschreibt ihn und enthält die Rezepte:

- **Wenn du statt des Ausschaltens die Eco-Temperatur willst**, für TRVs, deren Batterie durch das Ausschalten schnell leer wird: [Die Temperatur absenken statt auszuschalten](/de/faq/window-sensor/#lower-the-temperature-instead-of-switching-off).
- **Wenn du das Fenster geschlossen hast und sofort Wärme willst**, ohne die Wartezeit nach dem Schließen abzuwarten: [Ein Button, der sofort weiterheizt](/de/faq/window-sensor/#a-button-that-resumes-heating-now).
- **Wenn du bei gekipptem Fenster heizen willst oder ein Fenstersensor auf offen hängt**, schalte **Fenstererkennung** über ein Dashboard aus und lass sie später von einer Automation wieder einschalten: [Einen defekten Fenstersensor ignorieren](/de/faq/window-sensor/#ignore-a-faulty-window-sensor).

### Den Raum nie unter eine Mindesttemperatur fallen lassen

Darf der Raum nie unter eine Mindesttemperatur fallen, egal was Fenstersensor oder Außentemperatur sagen, setze beide außer Kraft, solange er zu kalt ist. Die folgende Automation greift ein, wenn der Raum zehn Minuten lang unter 15 °C war. Sie schaltet **Fenstererkennung** aus und hebt die **Außentemperatur-Schwelle** auf 40 °C an, also über jede gedämpfte Außentemperatur, mit der du rechnen musst. Liegt der Raum wieder über 17 °C, schaltet sie die Erkennung ein und setzt die Schwelle auf 18 °C zurück, deinen normalen Wert:

```yaml
alias: Wohnzimmer nie unter 15 °C
triggers:
  - trigger: numeric_state
    entity_id: climate.living_room
    attribute: current_temperature
    below: 15
    for:
      minutes: 10
    id: too_cold
  - trigger: numeric_state
    entity_id: climate.living_room
    attribute: current_temperature
    above: 17
    for:
      minutes: 10
    id: warm_again
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: too_cold
        sequence:
          - action: switch.turn_off
            target:
              entity_id: switch.living_room_window_detection
          - action: number.set_value
            target:
              entity_id: number.living_room_outdoor_temperature_threshold
            data:
              value: 40
      - conditions:
          - condition: trigger
            id: warm_again
        sequence:
          - action: switch.turn_on
            target:
              entity_id: switch.living_room_window_detection
          - action: number.set_value
            target:
              entity_id: number.living_room_outdoor_temperature_threshold
            data:
              value: 18
```

Der Raum heizt bis zu seiner Solltemperatur. Sie muss also über der Mindesttemperatur liegen, und das Thermostat muss auf `heat` stehen. Den Schalter **Fenstererkennung** gibt es nur bei einem Gerät mit Fenster- oder Türsensor, die Zahl für die Schwelle nur mit Außensensor oder Wetter-Entität. Lass die Schritte für Entitäten weg, die dein Gerät nicht hat. Alle Temperaturen in der Automation gelten in der Temperatureinheit deines Systems; mit Fahrenheit nimm 59, 63, 64 und 104 statt 15, 17, 18 und 40. Erreicht die gedämpfte Außentemperatur die angehobene Schwelle, geht die Heizung trotzdem aus. Wähle deshalb einen Wert, den es bei dir draußen nie gibt. Die Schritte für die Schwelle wirken sofort, weil Better Thermostat die Außentemperatur neu prüft, sobald sich die Schwelle ändert. Für eine Wetter-Entität, die keine Vorhersage mehr liefert, brauchst du kein Rezept: Nach drei Stunden ohne Vorhersage heizt der Raum, bis sie wieder da ist. Siehe [Sommermodus](/de/deep-explanations/summer-mode/).

## Die Heizung für den Sommer ausschalten

Soll die Heizung vom Frühjahr bis zum Herbst aus bleiben, egal wie das Wetter an einzelnen Tagen ist, schalte die Thermostate über einen Helfer aus. Erstelle einen Schalter-Helfer namens *Heating season* und schalte ihn über ein Dashboard:

```yaml
alias: Heizsaison
triggers:
  - trigger: state
    entity_id: input_boolean.heating_season
    to:
      - "on"
      - "off"
actions:
  - action: climate.set_hvac_mode
    target:
      entity_id:
        - climate.living_room
        - climate.bedroom
    data:
      hvac_mode: "{{ 'heat' if trigger.to_state.state == 'on' else 'off' }}"
```

Willst du an festen Tagen umschalten, lass den Helfer von einer zweiten Automation setzen, hier am 1. Mai und am 1. Oktober. Sie setzt ihn auch, wenn Home Assistant an einem dieser Tage startet. An allen anderen Tagen bleibt er dem Dashboard überlassen:

```yaml
alias: Heizsaison nach Datum
triggers:
  - trigger: template
    value_template: "{{ now().day == 1 and now().month in [5, 10] }}"
  - trigger: homeassistant
    event: start
conditions:
  - condition: template
    value_template: "{{ now().day == 1 and now().month in [5, 10] }}"
actions:
  - action: "input_boolean.turn_{{ 'off' if now().month == 5 else 'on' }}"
    target:
      entity_id: input_boolean.heating_season
```

Damit die Ventile beweglich bleiben, muss die Heizung nicht an sein. Ist bei einem TRV **Soll BT die Wartung des Thermostats übernehmen?** aktiviert, wird es etwa einmal pro Woche geöffnet und geschlossen, bei manchen TRV-Modellen öfter, auch wenn sein Thermostat aus ist. Willst du den Zeitpunkt selbst wählen, rufe die Aktion aus einer eigenen Automation auf:

```yaml
action: better_thermostat.run_valve_maintenance
target:
  entity_id:
    - climate.living_room
    - climate.bedroom
```

Sie schlägt bei einem Thermostat fehl, das kein TRV mit aktivierter Wartung hat, siehe [Aktionen, Auslöser und Bedingungen](/de/setup/actions-and-conditions/#better_thermostatrun_valve_maintenance).

## Die Geräte eine Zeit lang selbst steuern

Willst du Heizkörper für die Wartung oder über den Sommer offen halten, ein Klimagerät von Hand betreiben, während Better Thermostat aus ist, oder es ein Selbstreinigungsprogramm durchlaufen lassen, schalte für diese Zeit **Geräte freigeben** ein. Willst du nur einen einzelnen Heizkörper selbst steuern, schalte dessen eigenen Schalter **Freigabe** ein. [Geräte freigeben](/de/setup/releasing-devices/#examples) enthält für jeden Fall ein Rezept.

## Die Außentemperatur nutzen

Die **Außentemperatur-Schwelle** stoppt das Heizen, solange die gedämpfte, über etwa einen Tag gemittelte Außentemperatur darüber liegt. Wie du sie per Automation änderst oder eine Schwelle für mehrere Räume nutzt, steht unter [Die Schwelle ändern](/de/deep-explanations/summer-mode/#changing-the-threshold).

### Nicht heizen, wenn es draußen fast so warm ist wie das Soll

Soll die Heizung an einem warmen Nachmittag aus sein, vergleiche die aktuelle Außentemperatur mit der Solltemperatur des Raums. Diese Automation schaltet das Thermostat aus, sobald es draußen weniger als 2 °C kälter ist als das Soll, und wieder ein, sobald der Abstand mehr als 3 °C beträgt:

```yaml
alias: Wohnzimmer aus, solange es draußen warm ist
triggers:
  - trigger: template
    value_template: >-
      {{ states('sensor.outdoor_temperature') | float(-100)
         > state_attr('climate.living_room', 'temperature') | float(100) - 2 }}
    for:
      minutes: 15
    id: warm
  - trigger: template
    value_template: >-
      {{ states('sensor.outdoor_temperature') | float(100)
         < state_attr('climate.living_room', 'temperature') | float(-100) - 3 }}
    for:
      minutes: 15
    id: cold
conditions:
  - condition: template
    value_template: "{{ trigger.id == 'warm' or is_state('climate.living_room', 'off') }}"
actions:
  - action: climate.set_hvac_mode
    target:
      entity_id: climate.living_room
    data:
      hvac_mode: "{{ 'off' if trigger.id == 'warm' else 'heat' }}"
```

Das Thermostat behält seine Solltemperatur, während es aus ist. Der zweite Auslöser kann deshalb weiter damit vergleichen. Die Automation schaltet das Thermostat auch dann wieder ein, wenn du es selbst ausgeschaltet hast. Soll der Raum länger aus bleiben, schalte so lange die Automation aus. Durch die Vorgabewerte bei `float` zählt ein fehlender Messwert von draußen weder als warm noch als kalt. Die Abstände 2 und 3 gelten in der Temperatureinheit deines Systems; mit Fahrenheit nimm 4 und 5, gerundet aus 3,6 und 5,4. Für einen Raum mit Klimagerät nimm `target_temp_low` statt `temperature` und `heat_cool` statt `heat`.

### Mit dem Klimagerät heizen, solange die Sonne den Strom liefert

Kann ein Klimagerät den Raum bei Solarüberschuss günstiger heizen als die Heizkörper, richte für den Raum zwei Better-Thermostat-Geräte ein: eines mit den TRVs der Heizkörper und eines mit dem Klimagerät als Thermostat. Diese Automation hält immer genau eines davon auf `heat`. Das Klimagerät übernimmt, sobald der Überschuss zehn Minuten lang über 1,5 kW lag und es draußen wärmer als 3 °C ist. Die Heizkörper übernehmen wieder, wenn der Überschuss zehn Minuten lang unter 0,8 kW lag oder es draußen kälter als 3 °C wird. Beim Start von Home Assistant wählt sie das Gerät nach den aktuellen Messwerten. Fehlen diese oder liegen sie zwischen den Schwellen, ändert sie nichts:

```yaml
alias: Wohnzimmer heizt mit Solarüberschuss
mode: queued
triggers:
  - trigger: template
    value_template: >-
      {{ states('sensor.solar_surplus_power') | float(0) > 1500
         and states('sensor.outdoor_temperature') | float(-100) > 3 }}
    for:
      minutes: 10
    id: surplus
  - trigger: numeric_state
    entity_id: sensor.solar_surplus_power
    below: 800
    for:
      minutes: 10
    id: no_surplus
  - trigger: numeric_state
    entity_id: sensor.outdoor_temperature
    below: 3
    id: no_surplus
  - trigger: homeassistant
    event: start
    id: start
variables:
  surplus: "{{ states('sensor.solar_surplus_power') | float(none) }}"
  outdoor: "{{ states('sensor.outdoor_temperature') | float(none) }}"
  heating_device: >-
    {% if trigger.id == 'surplus' %}climate.living_room_ac
    {% elif trigger.id == 'no_surplus' %}climate.living_room_radiators
    {% elif surplus is not none and outdoor is not none
         and surplus > 1500 and outdoor > 3 %}climate.living_room_ac
    {% elif (surplus is not none and surplus < 800)
         or (outdoor is not none and outdoor < 3) %}climate.living_room_radiators
    {% endif %}
conditions:
  - condition: template
    value_template: "{{ heating_device != '' }}"
actions:
  - action: climate.set_hvac_mode
    target:
      entity_id: "{{ heating_device }}"
    data:
      hvac_mode: heat
  - action: climate.set_hvac_mode
    target:
      entity_id: >-
        {{ 'climate.living_room_radiators' if heating_device == 'climate.living_room_ac'
           else 'climate.living_room_ac' }}
    data:
      hvac_mode: "off"
```

Die Grenze von 3 für die Außentemperatur gilt in der Einheit, in der Home Assistant den Zustand des Außensensors führt. Home Assistant rechnet Temperatursensoren in die Einheit des Systems um, solange du am Sensor keine andere einstellst. Steht der Zustand in °F, nimm stattdessen 37, gerundet aus 37,4. Gib beiden Geräten denselben Raumtemperatursensor und dieselbe Solltemperatur, und dem Gerät mit dem Klimagerät den Kalibrierungstyp *Zieltemperaturbasiert*. Das Gerät, das aus ist, schaltet seine TRVs oder sein Klimagerät aus.

## Verhindern, dass das Klimagerät kühlt

Hat das Klimagerät ein eigenes Better-Thermostat-Gerät, bleibt es aus, wenn du dieses Gerät ausschaltest. Die Heizkörper des Raums laufen weiter, siehe [Geräte freigeben](/de/setup/releasing-devices/#run-an-air-conditioner-by-hand-at-night).

Gehört das Klimagerät zu demselben Gerät, das auch die Heizkörper steuert, würde das Ausschalten auch die Heizkörper stoppen. Hebe stattdessen den Sollwert zum Kühlen an: Better Thermostat lässt das Klimagerät aus, solange der Raum darunter liegt, und heizt wie bisher bis zum Sollwert zum Heizen. Diese Automation setzt den Sollwert zum Kühlen nachts auf den höchsten Wert, den das Gerät annimmt, und behält den zum Heizen bei. Am Morgen stellt sie Sollwerte und Preset vom Abend wieder her:

```yaml
alias: Klimagerät im Wohnzimmer nachts ruhig
triggers:
  - trigger: time
    at: "22:00:00"
    id: night
  - trigger: time
    at: "07:00:00"
    id: morning
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: night
        sequence:
          - action: scene.create
            data:
              scene_id: living_room_before_night
              snapshot_entities:
                - climate.living_room
          - action: climate.set_temperature
            target:
              entity_id: climate.living_room
            data:
              target_temp_low: "{{ state_attr('climate.living_room', 'target_temp_low') }}"
              target_temp_high: "{{ state_attr('climate.living_room', 'max_temp') }}"
      - conditions:
          - condition: trigger
            id: morning
        sequence:
          - action: scene.turn_on
            target:
              entity_id: scene.living_room_before_night
```

Better Thermostat begrenzt den Sollwert zum Kühlen auf den Bereich, den das Klimagerät selbst hat. Ein Raum, der wärmer wird als dessen höchste Einstellung, wird also trotzdem gekühlt. Setzt du nachts ein Preset, gilt wieder dessen Sollwert zum Kühlen. Eine mit `scene.create` angelegte Szene geht verloren, wenn Home Assistant neu startet. Stelle die Sollwerte nach einem Neustart in der Nacht am Morgen selbst ein.

Mit derselben Automation verhinderst du auch, dass das Klimagerät im Winter kühlt: Löse den ersten Zweig aus, wenn die Außentemperatur unter einen Wert deiner Wahl fällt, und den zweiten, wenn sie wieder darüber steigt.
