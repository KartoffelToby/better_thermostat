---
englishVersion: "cad0975d7d74"
title: Lernen pausieren
sidebar:
    order: 4
description: Der Schalter „Lernen pausieren“ hält Better Thermostat vom Lernen ab, solange sich der Raum untypisch verhält. Mit Automationen für einen Heizkessel, der Warmwasser bereitet, für einen Kamin und für das Preset Abwesend.
---

Better Thermostat lernt aus dem, was es beobachtet, wie dein Raum heizt und abkühlt: wie schnell der Raum bei offenem Ventil warm wird, wie schnell er bei geschlossenem Ventil abkühlt und wie die Regler eingestellt sein müssen, damit sie das Soll treffen. Das klappt, solange ein offenes Ventil den Raum heizt. Manchmal tut es das nicht, aus Gründen, die Better Thermostat nicht sehen kann:

- Eine Kombitherme bereitet Warmwasser und schickt eine Viertelstunde lang keine Wärme zu den Heizkörpern.
- Ein Zeitplan, die eigene Witterungsregelung oder ein Abtauzyklus sperrt den Heizkessel oder die Wärmepumpe.
- Ein Kamin oder eine andere Wärmequelle heizt den Raum, während das Ventil geschlossen ist.
- Der Raum steht wochenlang auf Frostschutztemperatur, während du verreist bist.

Aus einer solchen Phase lernen die Regler etwas, das danach nicht mehr stimmt. Ein PID-Regler erhöht seine Verstärkungen, weil der Raum nicht warm wird, und überschwingt, sobald die Wärme zurückkommt. Die gelernte Heizleistung sinkt in Wochen mit kurzen Frostschutzzyklen immer weiter ab.

Der Schalter **Lernen pausieren** verhindert das. Du legst in Home Assistant fest, wann sich das Lernen im Raum nicht lohnt, und eine Automation schaltet den Schalter ein und aus.

## Was der Schalter bewirkt

**Lernen pausieren** gibt es für jedes Better-Thermostat-Gerät, im Abschnitt *Konfiguration* der Geräteseite. Solange der Schalter an ist:

- Die Regelung läuft weiter. Die Heizkörperthermostate (TRVs) bekommen weiterhin ihre Solltemperatur, ihren Versatz oder ihre Ventilöffnung, berechnet aus dem, was vor der Pause gelernt wurde. Anders als ein offenes Fenster schließt der Schalter die Ventile nicht. Wärme fließt also, sobald sie wieder da ist.
- Nichts Gelerntes ändert sich. Die gelernte Heizleistung und der gelernte Wärmeverlust bleiben, wie sie sind. Der PID-Regler ändert weder seine Verstärkungen, noch lässt er sein Integral anwachsen. MPC prädiktiv und MPC v2 behalten, was sie über den Raum gelernt haben.
- Ein Heizzyklus oder eine Ruhephase, die beim Einschalten läuft, wird verworfen und nicht ausgewertet, genau wie bei einem offenen Fenster.

Geht der Schalter aus, führt Better Thermostat sofort noch einen Regelzyklus aus, weiterhin ohne zu lernen. Ab diesem Zyklus beginnt für alles, was lernt, der nächste Abschnitt. Danach geht das Lernen mit den gehaltenen Werten weiter. Nichts aus der Pause wird nachgeholt, und kein Lernabschnitt reicht über die Pause hinweg.

Auch das Thermostat zeigt die Pause an. Sein Attribut `learning_paused` ist `true`, solange der Schalter an ist. Du findest es unter **Entwicklerwerkzeuge → Zustände** oder nutzt es in einem Template. Der Schalter behält seinen Zustand über einen Neustart von Home Assistant hinweg.

Der Schalter pausiert jeden Kalibrierungsmodus, den das Gerät nutzt. Im Einzelnen:

| Was lernt | Während der Pause |
| --- | --- |
| Heizleistung und Wärmeverlust (zu sehen in den Sensoren *Gelernte Aufheizrate* und *Gelernte Abkühlrate*) | Gehalten. Ein laufender Zyklus wird verworfen, und bis zum Ende der Pause beginnt kein neuer. |
| PID-Regler | Das Integral wird gehalten. P- und D-Anteil wirken weiter auf den Raum. |
| MPC prädiktiv | Verstärkung, Verlust, Isolierung und die kleinste Ventilöffnung werden gehalten. Es beginnt kein erzwungenes Schließen, um den Wärmeverlust zu messen, und ein laufendes endet. |
| MPC v2 | Die Schätzung der Störgröße und das Fehlerintegral werden gehalten. Die Schätzung der Raumtemperatur folgt weiter dem Sensor. |
| KI zeitbasiert | Lernt über die Heizleistung oben, und die wird gehalten. |
| TPI-Regler, Aggressiv, Nur externer Sensorversatz | Lernen nichts, also gibt es nichts zu pausieren. |

Die geglättete Raumtemperatur und die Temperaturänderung folgen weiter dem Sensor. Sie beschreiben den Raum, wie er ist, und nicht, was Better Thermostat über ihn gelernt hat.

## Nach dem Lüften

Ist ein Fenster- oder Türsensor eingerichtet, hält Better Thermostat das Lernen von selbst an, solange das Fenster oder die Tür offen ist, und danach, bis sich der Raum erholt hat. Die Wände bleiben beim Lüften warm. Ist das Fenster wieder zu, heizen sie die Luft mit auf. Wer den Raum dann misst, hält seinen Heizkörper für viel stärker, als er ist.

- **Wie lange.** Die Erholung dauert so lange, wie das Fenster offen war, mindestens 15 und höchstens 120 Minuten. Öffnungen, die innerhalb einer Erholung aufeinander folgen, werden addiert. Ein Fenster und eine Tür zählen als eine Öffnung, vom ersten Öffnen bis zum letzten Schließen.
- **Was wartet.** Die gelernte Heizleistung und der gelernte Wärmeverlust, was MPC prädiktiv über den Raum gelernt hat, die wiederkehrenden Wärmegewinne von *Vorausschauendes Störgrößenlernen* sowie das übliche Niveau und das Heizdefizit hinter *Anhaltender Wärmeverlust*. Ein Heizzyklus, der in der Erholung beginnt, wird nicht gelernt, auch wenn er erst danach endet.
- **Was weiterläuft.** Das Heizen. PID bewegt weiter sein Integral und MPC v2 seine Schätzung der Störgröße und sein Fehlerintegral, denn so reagieren sie auf den Raum. Ihre Ventile verhalten sich wie ohne die Erholung. Das ist der Unterschied zum Schalter, der auch diese Werte hält.
- **Was bei MPC prädiktiv anders ist.** Es plant das Ventil mit der Verstärkung, die es für den Raum gelernt hat, und diese Verstärkung wartet. Sein Ventil kann deshalb weiter oder weniger weit öffnen, als wenn es während der Erholung lernen würde. Es beginnt auch kein erzwungenes Schließen, um den Wärmeverlust zu messen.
- **Fenstererkennung aus.** Die Regel gilt trotzdem: Der Sensor meldet das Fenster weiterhin.
- **Wartezeiten beim Öffnen und Schließen.** Eine Öffnung, die innerhalb der Wartezeit beim Öffnen wieder endet, zählt nicht. Das Lernen wartet nur, solange sie dauert. Jede andere Öffnung zählt von dem Moment, in dem der Sensor sie gemeldet hat, bis zu dem Moment, in dem er das Schließen gemeldet hat.
- **Unbekannte Länge.** Wird der Sensor bei offenem Fenster `unavailable` oder `unknown`, kommt er offen zurück oder startet Home Assistant beim Lüften oder in einer Erholung neu, ist die Länge nicht bekannt. Die Erholung dauert dann 120 Minuten. Das gilt auch für den zweiten Sensor eines Raums, wenn das andere Fenster oder die andere Tür erkennbar schließt, und für einen Sensor, der innerhalb seiner Wartezeit beim Öffnen ausfällt. Ein Sensor, der bei geschlossenem Fenster ausfällt, ändert nichts. Ein Fenster, das auf- und wieder zuging, während Home Assistant nicht lief, wird nicht bemerkt.

Solange das Lernen angehalten ist, steht `learning_held_by_airing` im Attribut [`active_overrides`](/de/setup/entities/) des Thermostats. Ein Raum ohne Fenster- oder Türsensor lernt wie bisher. Nutze dort den Schalter, zum Beispiel in einer Automation, wenn du lüftest.

## Rezepte

Jedes Rezept ist eine Automation, die du unter **Einstellungen → Automationen & Szenen** im YAML-Modus anlegst. Ersetze die Entitäts-IDs durch deine eigenen. Eine Automation kann die Schalter mehrerer Räume bedienen: Führe sie unter `entity_id` auf.

### Der Heizkessel bereitet Warmwasser

Eine Kombitherme mit Warmwasservorrang schickt keine Wärme zu den Heizkörpern, während sie Wasser erwärmt. Viele Heizkessel melden das über ihre Integration, zum Beispiel über eBUS oder OpenTherm. Baue einen `binary_sensor`, der nur `on` ist, solange der Heizkessel Wärme an die Heizkörper liefert. Pausiere das Lernen dann immer, wenn er aus ist:

:::note[Auf Deutsch heißen die IDs anders]
Home Assistant bildet neue Entitäts-IDs aus den Namen in deiner Systemsprache. In einem deutschen Home Assistant heißt `switch.living_room_pause_learning` deshalb zum Beispiel `switch.wohnzimmer_lernen_pausieren`. Die Beispiele hier verwenden englische IDs. Deine eigenen stehen auf der Geräteseite.
:::

```yaml
alias: Lernen pausieren, solange der Heizkessel keine Heizkörper heizt
triggers:
  - trigger: state
    entity_id: binary_sensor.boiler_heats_radiators
    to: "off"
    id: pause
  - trigger: state
    entity_id: binary_sensor.boiler_heats_radiators
    to: "on"
    id: resume
actions:
  - action: "switch.turn_{{ 'on' if trigger.id == 'pause' else 'off' }}"
    target:
      entity_id:
        - switch.living_room_pause_learning
        - switch.bedroom_pause_learning
```

Die beiden Auslöser nennen die Zustände, auf die sie reagieren. Ein Sensor, der `unavailable` wird, ändert also nichts. Dieselbe Automation eignet sich für einen gesperrten Heizkessel oder eine Wärmepumpe im Abtauzyklus, sofern ein Sensor das meldet. Der [Blueprint](/de/setup/automation-blueprints/) *Pause learning while the heat source delivers no heat* richtet dieselbe Automation über die Oberfläche ein, auch für einen Sensor, der `on` ist, während die Heizkörper keine Wärme bekommen, etwa eine Warmwasseranzeige.

### Im Kamin brennt ein Feuer

Ein Kamin heizt den Raum, während die Ventile geschlossen bleiben. Pausiere das Lernen, solange er brennt, hier mit einem Temperatursensor am Kamin:

```yaml
alias: Lernen pausieren, solange der Kamin brennt
triggers:
  - trigger: numeric_state
    entity_id: sensor.fireplace_temperature
    above: 40
    id: pause
  - trigger: numeric_state
    entity_id: sensor.fireplace_temperature
    below: 35
    for:
      minutes: 30
    id: resume
actions:
  - action: "switch.turn_{{ 'on' if trigger.id == 'pause' else 'off' }}"
    target:
      entity_id:
        - switch.living_room_pause_learning
        - switch.dining_room_pause_learning
```

Die Schwellen gelten in der Einheit, die der Zustand des Sensors in Home Assistant hat, denn `numeric_state` vergleicht diesen Zustand und rechnet nichts um. Steht der Zustand in °F, nimm 104 statt 40 und 95 statt 35. Ein Zustand in Kelvin braucht zuerst einen Template-Sensor, der ihn in °C umrechnet. Der [Blueprint](/de/setup/automation-blueprints/) *Pause learning while the fireplace burns* rechnet einen Sensor in °F oder K selbst in °C um.

Der zweite Raum ist der Nebenraum, den der Kamin mitheizt. In der halben Stunde, bevor das Lernen weitergeht, kühlt der Raum erst einmal vom Feuer ab. Better Thermostat regelt währenddessen weiter und schließt die Ventile, solange der Raum warm genug ist. Der [Blueprint](/de/setup/automation-blueprints/) *Pause learning while the fireplace burns* richtet dieselbe Automation über die Oberfläche ein und kann zusätzlich ein Preset setzen, etwa Eco, solange das Feuer brennt.

### Wochenlang abwesend oder auf Frostschutz

In einem Ferienhaus, das wochenlang auf einer niedrigen Temperatur steht, zieht das Lernen aus den kurzen Frostschutzzyklen die gelernte Heizleistung nach unten. Pausiere das Lernen, solange das Preset Abwesend aktiv ist:

```yaml
alias: Lernen pausieren, solange niemand da ist
triggers:
  - trigger: state
    entity_id: climate.holiday_home
    attribute: preset_mode
conditions:
  - condition: template
    value_template: >-
      {{ trigger.to_state is not none
         and trigger.to_state.state not in ['unavailable', 'unknown'] }}
actions:
  - action: >-
      switch.turn_{{ 'on' if trigger.to_state.attributes.preset_mode == 'away' else 'off' }}
    target:
      entity_id: switch.holiday_home_pause_learning
```

Wenn du ankommst und das Preset zurückstellst, geht das Lernen mit der Heizleistung weiter, die der Raum vor deiner Abreise hatte.

Ohne das Preset Abwesend pausierst du das Lernen, solange das Soll auf Frostschutz steht, hier unter 15 °C. Das Soll hat die Temperatureinheit deines Systems. Nimm bei Fahrenheit 59 statt 15:

```yaml
alias: Lernen bei Frostschutz pausieren
triggers:
  - trigger: state
    entity_id: climate.holiday_home
    attribute: temperature
conditions:
  - condition: template
    value_template: "{{ trigger.to_state.attributes.temperature is number }}"
actions:
  - action: >-
      switch.turn_{{ 'on' if trigger.to_state.attributes.temperature < 15 else 'off' }}
    target:
      entity_id: switch.holiday_home_pause_learning
```

### Mehrere Gründe für einen Raum

Jedes Rezept oben schaltet den Schalter aus, sobald sein eigener Grund endet, auch wenn ein anderer Grund noch gilt. Die beiden Blueprints zum Pausieren machen das genauso. Hat ein Raum mehr als einen Grund für eine Pause, fasse die Gründe in einem Template-Binärsensor zusammen und steuere den Schalter nur über diesen Sensor. Der Kamin wird dafür zuerst ein eigener Sensor, mit denselben Schwellen und derselben Wartezeit wie in seinem Rezept oben:

```yaml
template:
  - triggers:
      - trigger: numeric_state
        entity_id: sensor.fireplace_temperature
        above: 40
        id: burning
      - trigger: numeric_state
        entity_id: sensor.fireplace_temperature
        below: 35
        for:
          minutes: 30
        id: out
    binary_sensor:
      - name: Fireplace burning
        state: "{{ trigger.id == 'burning' }}"
  - binary_sensor:
      - name: Living room learning paused
        availability: "{{ has_value('binary_sensor.boiler_heats_radiators') }}"
        state: >-
          {{ is_state('binary_sensor.boiler_heats_radiators', 'off')
             or is_state('binary_sensor.fireplace_burning', 'on') }}
```

Der Kaminsensor ändert sich nur, wenn einer seiner Auslöser greift. Er bleibt also an, bis der Kamin 30 Minuten lang unter 35 °C war, und behält seinen Zustand über einen Neustart hinweg. Nimm wie im Rezept 104 und 95, wenn der Zustand des Sensors in °F steht, und rechne einen Zustand in Kelvin zuerst in °C um. Der zusammengefasste Sensor ist nicht verfügbar, solange der Sensor des Heizkessels unbekannt oder nicht verfügbar ist. Diese Automation lässt den Schalter dann in Ruhe:

```yaml
alias: Lernen im Wohnzimmer pausieren
triggers:
  - trigger: state
    entity_id: binary_sensor.living_room_learning_paused
    to: "on"
    id: pause
  - trigger: state
    entity_id: binary_sensor.living_room_learning_paused
    to: "off"
    id: resume
actions:
  - action: "switch.turn_{{ 'on' if trigger.id == 'pause' else 'off' }}"
    target:
      entity_id: switch.living_room_pause_learning
```
