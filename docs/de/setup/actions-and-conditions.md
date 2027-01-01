---
englishVersion: "08aa7f9687e1"
title: Aktionen, Auslöser und Bedingungen
sidebar:
    order: 8
description: Die Aktionen, Auslöser und Bedingungen, die Better Thermostat in Home Assistant ergänzt, ihre Felder und die Gerätebedingungen für Automationen.
---

Better Thermostat bringt drei Aktionen, fünf Auslöser, fünf Bedingungen und zwei Gerätebedingungen mit. Alles andere, etwa eine Solltemperatur oder ein Preset zu setzen, läuft über die `climate`-Aktionen von Home Assistant, die jedes Better Thermostat annimmt. Dasselbe gilt für die Klima-Auslöser und Klima-Bedingungen von Home Assistant: *Heizbetrieb durch Thermostat gestartet* oder *Thermostat-Modus geändert* funktionieren mit einem Better Thermostat wie mit jedem anderen Thermostat.

## Aktionen

Jede Aktion hat eine oder mehrere Climate-Entitäten von Better Thermostat als Ziel. Du findest sie unter **Entwicklerwerkzeuge → Aktionen** und im Automationseditor unter **Aktion hinzufügen → Better Thermostat**.

### `better_thermostat.reset_heating_power`

Setzt die gelernte Heizleistung des Thermostats auf ihren Startwert zurück. Danach lernt das Thermostat sie aus den nächsten Heizzyklen neu. Den aktuellen Wert zeigen das Attribut `heating_power` und der Sensor für die Heizleistung.

Nutze die Aktion nach einer Änderung, durch die der gelernte Wert nicht mehr stimmt, etwa nach einem neuen Heizkörper oder wenn der Raumsensor an einem anderen Platz hängt.

Diese Aktion hat keine Felder.

```yaml
action: better_thermostat.reset_heating_power
target:
  entity_id: climate.living_room
```

### `better_thermostat.run_valve_maintenance`

Führt die Ventilwartung sofort aus und nicht erst zum nächsten geplanten Zeitpunkt: Jedes Ventil wird geöffnet und geschlossen, damit es nicht festsitzt. Das gilt nur für Ventile, deren Wartung in den Einstellungen des Thermostats aktiviert ist.

Die Aktion schlägt mit einer Meldung fehl, wenn für kein Ventil des Thermostats die Wartung aktiviert ist oder wenn schon eine Wartung läuft.

Die Aktion kehrt zurück, sobald der Lauf fertig ist. Wird das Thermostat währenddessen neu geladen, deaktiviert oder gelöscht, bricht der Lauf ab und bringt jedes Heizkörperthermostat (TRV) in seinen vorherigen Zustand. Die Aktion endet dann ohne Fehler.

Diese Aktion hat keine Felder.

```yaml
action: better_thermostat.run_valve_maintenance
target:
  entity_id: climate.living_room
```

### `better_thermostat.reset_pid_learnings`

Löscht den Zustand des PID-Reglers für dieses Thermostat, und zwar auf jedem TRV und samt der von Hand gesetzten Verstärkungen. Ohne weitere Felder beginnt der Regler wieder mit seinen eingebauten Verstärkungen.

| Feld | Pflicht | Beschreibung |
| --- | --- | --- |
| `apply_pid_defaults` | nein | Setzt bei `true` die Verstärkungen auf jedem TRV. Sie gelten bei jeder Solltemperatur. Standard: `false`. |
| `defaults_kp` | nein | Proportionalverstärkung, die geschrieben wird, 0 bis 1000. Ohne Angabe gilt der eingebaute Wert 60. |
| `defaults_ki` | nein | Integralverstärkung, die geschrieben wird, 0 bis 100. Ohne Angabe gilt der eingebaute Wert 0,01. |
| `defaults_kd` | nein | Differenzialverstärkung, die geschrieben wird, 0 bis 10000. Ohne Angabe gilt der eingebaute Wert 2000. |

Die drei Felder für die Verstärkungen wirken nur zusammen mit `apply_pid_defaults`. Die PID-Zahlen am Gerät zeigen die neuen Verstärkungen, sobald die Aktion gelaufen ist.

```yaml
action: better_thermostat.reset_pid_learnings
target:
  entity_id: climate.living_room
data:
  apply_pid_defaults: true
  defaults_kp: 40
```

### `better_thermostat.reset_sleep_learnings`

Vergisst, was [MPC v2](/de/calibration_algorithms/) aus vergangenen Nächten über die Ventilöffnung bei Schlafen gelernt hat, und zwar für jede Schlaftemperatur. Alles andere, was der Regler gelernt hat, bleibt erhalten. Die nächste Nacht beginnt mit dem, was der Regler selbst berechnet, siehe [Schlafen hält das Ventil ruhig](/de/setup/presets/#sleep-keeps-the-valve-still). In den anderen Kalibrierungsmodi gibt es nichts zu vergessen, und die Aktion ändert nichts.

Diese Aktion hat keine Felder.

```yaml
action: better_thermostat.reset_sleep_learnings
target:
  entity_id: climate.living_room
```

## Auslöser

Diese Auslöser haben ein Ziel: ein Thermostat, mehrere oder jedes Better Thermostat in einem Bereich, auf einer Etage oder mit einem Label. Andere Climate-Entitäten im Ziel, etwa die TRVs im selben Raum, werden ignoriert. Du findest die Auslöser im Automationseditor unter **Auslöser hinzufügen → Better Thermostat**.

| Auslöser | Löst aus, wenn |
| --- | --- |
| `better_thermostat.target_temperature_reached` | Der Raum kommt von unterhalb seiner Solltemperatur auf das Soll oder darüber, weil er wärmer wurde oder weil das Soll gesenkt wurde. Mit einem Klimagerät zählt das untere Ende des Sollbereichs als Soll. |
| `better_thermostat.device_error_detected` | Das Thermostat hatte kein TRV mit Fehler und hat jetzt eines: ein TRV, das nicht verfügbar ist oder den geschriebenen Sollwert nicht übernimmt. Ein zweites TRV mit Fehler löst nicht noch einmal aus. |
| `better_thermostat.degraded_mode_entered` | Ein Sensor des Thermostats fällt aus, und Better Thermostat macht ohne ihn weiter. Siehe [Eingeschränkter Modus](/de/faq/degraded-mode/). |
| `better_thermostat.heating_blocked` | Etwas beginnt zu verhindern, dass der Raum geheizt wird. |
| `better_thermostat.airing_finished` | Ein Fenster war lange genug offen und kostet ab jetzt nur noch Wärme. Siehe [Wann ein Raum fertig gelüftet ist](/de/faq/window-sensor/#when-an-airing-is-finished). |

Jeder Auslöser hat diese Optionen:

| Option | Werte | Standard |
| --- | --- | --- |
| `behavior` | `each`: Jedes Thermostat des Ziels löst für sich aus. `first`: Nur das erste löst aus. `all`: Ausgelöst wird, sobald das letzte nachzieht. | `each` |
| `for` | Wie lange der neue Zustand anhalten muss, bevor der Auslöser auslöst. | keiner |

`better_thermostat.heating_blocked` nimmt außerdem `reason` an, einen oder mehrere Werte aus `devices_released`, `valve_maintenance`, `hvac_off`, `window`, `door` und `no_call_for_heat`. Ohne diese Angabe zählt jeder Grund. [Warum der Raum nicht geheizt wird](/de/setup/entities/#why-the-room-is-not-heated) erklärt die einzelnen Gründe. Wechselt eine Blockade von einem gewählten Grund zu einem anderen gewählten, löst der Auslöser nicht noch einmal aus.

Better Thermostat nennt immer nur einen Grund: den ersten zutreffenden in der Reihenfolge oben. Ein gewählter Grund gilt als beendet, solange einer genannt wird, den du nicht gewählt hast. Wird der gewählte Grund wieder genannt, löst der Auslöser erneut aus, und `for` beginnt von vorn. Eine Ventilwartung unterbricht auf diese Weise jeden Grund außer `devices_released`: Mit `reason: hvac_off` löst der Auslöser nach jedem Lauf erneut aus, obwohl das Thermostat die ganze Zeit aus war. Wähle zusätzlich `valve_maintenance`, um den Lauf zu überbrücken. Dann löst der Auslöser aber auch aus, wenn ein Lauf beginnt, während sonst nichts das Heizen blockiert. Die Bedingung `better_thermostat.is_heating_blocked` liest die Gründe genauso.

Diese Automation sendet eine Nachricht, wenn ein Fenster in irgendeinem Raum im Obergeschoss seit einer halben Stunde das Heizen verhindert:

```yaml
triggers:
  - trigger: better_thermostat.heating_blocked
    target:
      floor_id: upstairs
    options:
      reason:
        - window
      for:
        minutes: 30
actions:
  - action: notify.notify
    data:
      message: "{{ trigger.to_state.name }}: Ein Fenster ist noch offen."
```

`better_thermostat.airing_finished` löst einmal pro Lüften aus. Ein Neustart oder ein Neuladen bei offenem Fenster beginnt ein neues Lüften, ebenso ein Fensterkontakt, der länger als die Wartezeit nach dem Schließen ausfällt. Der Auslöser kann dann ein zweites Mal auslösen. Ein Thermostat ohne Fenstersensor löst ihn nie aus und zählt bei `behavior: all` nicht mit. Diese Automation nennt die Räume im Obergeschoss, in denen du das Fenster schließen kannst:

```yaml
triggers:
  - trigger: better_thermostat.airing_finished
    target:
      floor_id: upstairs
actions:
  - action: notify.notify
    data:
      message: "{{ trigger.to_state.name }}: Du kannst das Fenster schließen."
```

Der [Blueprint](/de/setup/automation-blueprints/#10--airing-finished-message) *Airing finished message* macht dasselbe für Smartphones, die du aus einer Liste wählst. Kein Auslöser fordert dich auf, ein Fenster zu öffnen: Better Thermostat gibt keinen Rat, wann du einen Raum lüften sollst.

Ein Thermostat, das aus `unavailable` zurückkommt, zum Beispiel nach einem Neustart von Home Assistant, löst nicht für einen Zustand aus, der dann schon besteht. Prüfe ihn mit der passenden Bedingung.

Die Ausnahme ist `better_thermostat.device_error_detected`. Die Liste der TRVs mit Fehler ist nach einem Neustart oder Neuladen leer, und ein nicht verfügbares TRV hat einige Minuten Zeit zurückzukommen, bevor es auf die Liste kommt. Zeigt sich, dass ein TRV weiterhin einen Fehler hat, löst der Auslöser erneut aus.

Sind alle TRVs eines Raums nicht verfügbar, ist auch der Raum selbst nicht verfügbar. Er meldet dann keinen Gerätefehler. Ist dir ein Raum mit nur einem TRV wichtig, überwache das Thermostat deshalb auch auf `unavailable`.

## Bedingungen

Diese Bedingungen haben dieselben Ziele wie die Auslöser. Du findest sie unter **Bedingung hinzufügen → Better Thermostat**.

| Bedingung | Erfüllt, solange |
| --- | --- |
| `better_thermostat.is_target_temperature_reached` | Der Raum liegt auf oder über seiner Solltemperatur. Mit einem Klimagerät zählt das untere Ende des Sollbereichs als Soll. |
| `better_thermostat.has_device_error` | Mindestens ein TRV des Thermostats hat einen Fehler. |
| `better_thermostat.is_degraded` | Das Thermostat läuft ohne einen seiner Sensoren. |
| `better_thermostat.is_heating_blocked` | Etwas verhindert, dass der Raum geheizt wird. Nimmt `reason` wie der Auslöser an. |
| `better_thermostat.is_airing_finished` | Ein Fenster ist noch offen, obwohl fertig gelüftet ist. Ein Thermostat ohne Fenstersensor wird übergangen. |

Jede Bedingung nimmt `behavior` an (`any`, der Standard, oder `all` für alle Thermostate des Ziels) und `for` (wie lange der Zustand schon bestehen muss). Nicht verfügbare Thermostate werden übergangen. Bleibt keines übrig, ist eine Bedingung mit `any` nicht erfüllt und eine mit `all` erfüllt, wie bei jeder Bedingung dieser Art in Home Assistant.

Diese Bedingung ist erfüllt, sobald jeder Raum im Erdgeschoss warm ist:

```yaml
conditions:
  - condition: better_thermostat.is_target_temperature_reached
    target:
      floor_id: ground_floor
    options:
      behavior: all
```

Die Temperaturen zählen unabhängig davon, ob das Thermostat an ist: Auch ein ausgeschaltetes hat eine Solltemperatur.

## Gerätebedingungen

Im Automationseditor bietet ein Better-Thermostat-Gerät unter **Bedingung hinzufügen → Gerät** zwei Bedingungen an.

| Bedingungstyp | Erfüllt, solange | Werte |
| --- | --- | --- |
| `is_hvac_mode` | Das Thermostat ist im gewählten HVAC-Modus. | `off`, `heat`, `heat_cool` |
| `is_hvac_action` | Die aktuelle Aktion des Thermostats ist die gewählte. | `off`, `heating`, `cooling`, `idle` |

Der Modus ist das, was am Thermostat eingestellt ist, die Aktion das, was es gerade tut. Ein Thermostat auf `heat` meldet `idle`, solange der Raum warm genug ist. `cooling` meldet ein Thermostat nur, wenn ein Klimagerät konfiguriert ist.

```yaml
condition: device
device_id: 0123456789abcdef0123456789abcdef
domain: better_thermostat
entity_id: climate.living_room
type: is_hvac_action
hvac_action: heating
```

## Auslöser

Im Automationseditor bietet Better Thermostat unter **Auslöser hinzufügen → Better Thermostat** zweckspezifische Auslöser an, ebenso wenn du ein Better-Thermostat-Gerät, einen Bereich oder eine Etage als Ziel des Auslösers wählst. Jeder Auslöser berücksichtigt nur Entitäten von Better Thermostat und funktioniert mit den Zielen `entity_id`, `device_id`, `area_id`, `floor_id` und `label_id`.

| Auslöser | Löst aus, wenn | Am Gerät angeboten |
| --- | --- | --- |
| `better_thermostat.heat_loss_detected` | Der Sensor **Isolation** wechselt zu `additional_loss`. | Wenn mindestens ein TRV **MPC v2** nutzt |
| `better_thermostat.suspected_open_window_detected` | `unexpected_rapid_loss` kommt im Attribut `anomalies` des Thermostats hinzu. | Immer |
| `better_thermostat.window_opened` | Der Binärsensor **Fenster/Tür** bestätigt das Öffnen (`on`). | Wenn ein Fenster- oder Türsensor konfiguriert ist |
| `better_thermostat.window_closed` | Der Binärsensor **Fenster/Tür** bestätigt das Schließen (`off`). | Wenn ein Fenster- oder Türsensor konfiguriert ist |
| `better_thermostat.additional_heat_source_detected` | Der Sensor **Zusätzliche Wärmequelle** wechselt zur eingestellten Stärke. | Wenn mindestens ein TRV **MPC v2** nutzt |
| `better_thermostat.no_heat_delivery_detected` | `no_heat_delivery` kommt im Attribut `anomalies` des Thermostats hinzu. | Immer |
| `better_thermostat.sustained_heat_loss_detected` | Der Sensor **Anhaltender Wärmeverlust** wechselt zu `detected`. | Wenn mindestens ein TRV **MPC v2** nutzt |

Alle sieben Auslöser nehmen unter `options` zwei Optionen an:

- `behavior` (`each`, `first` oder `all`, Standard `each`): wie mehrere Better-Thermostat-Geräte oder Räume im Ziel zusammenwirken. Bei `better_thermostat.suspected_open_window_detected` und `better_thermostat.no_heat_delivery_detected` zählen Räume mit ausgeschalteter **Anomalie-Erkennung** für `first` und `all` nicht mit.
- `for`: wie lange der Zustand anhalten muss, bevor ausgelöst wird (Standard `00:00:00`).

`better_thermostat.additional_heat_source_detected` nimmt eine weitere Option an:

- `strength` (`any`, `weak` oder `strong`, Standard `any`): `any` löst aus, wenn der Sensor von `none` zu `weak` oder `strong` wechselt. `weak` löst nur aus, wenn er zu `weak` wechselt. `strong` löst aus, wenn er zu `strong` wechselt (auch von `weak` aus).

```yaml
alias: Meldung bei anhaltendem Wärmeverlust im Obergeschoss
triggers:
  - trigger: better_thermostat.sustained_heat_loss_detected
    target:
      area_id: upstairs
    options:
      behavior: each
      for:
        minutes: 5
actions:
  - action: notify.notify
    data:
      message: "Anhaltender Wärmeverlust erkannt: {{ trigger.entity_id }}."
```

Die älteren `device`-Auslöser, mit denen die mitgelieferten Blueprints arbeiten, beschreibt [Wie Geräteauslöser funktionieren](/de/setup/automation-blueprints/#how-device-triggers-work).
