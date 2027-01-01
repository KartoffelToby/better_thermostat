---
englishVersion: "444f1d5c1eb1"
title: Alte Zeitplan-Aktionen umstellen
description: So stellst du Automationen aus der Zeit vor 1.8, die die Solltemperatur vorübergehend ändern, von den entfernten Aktionen zum Speichern und Wiederherstellen auf climate.set_preset_mode um, oder richtest einen neuen Zeitplan mit Blueprints ein.
---

:::tip[Du willst auf einer neuen Installation einen Tages- oder Wochenplan einrichten?]
Dann brauchst du von dieser Seite nichts! Importiere den Blueprint **Weekly Heating Schedule** oder **Night Mode** mit einem Klick unter **[Blueprints & Zeitpläne](/de/setup/automation-blueprints/)** und stelle deine Temperaturen unter **[Presets](/de/setup/presets/)** ein.

*Diese Seite ist nur für langjährige Nutzer, die eigene YAML-Automationen umstellen, die für Better Thermostat ≤ 1.7 geschrieben wurden.*
:::

Better Thermostat hat keine eigenen Aktionen, um eine Solltemperatur zu speichern, vorübergehend zu setzen oder
wiederherzustellen. Zeitpläne mit vorübergehender Solltemperatur laufen über die normale Home-Assistant-Aktion
`climate.set_preset_mode`: Der Wechsel in ein Preset speichert die aktuelle Solltemperatur, die Rückkehr zu `preset_mode: none` stellt sie wieder her.

Die Aktionen, die Better Thermostat selbst registriert, dienen der Wartung:
`better_thermostat.run_valve_maintenance`, `better_thermostat.reset_heating_power` und
`better_thermostat.reset_pid_learnings`. Keine davon setzt eine Solltemperatur.

Der gespeicherte Wert steht im Zustandsattribut `preset_temperature` und wird beim Start der Entität
wieder eingelesen. Er übersteht also einen Neustart von Home Assistant.

## Was du stattdessen aufrufst

| Entfernte Aktion | Ersatz |
| --- | --- |
| `better_thermostat.save_current_target_temperature` | Kein Aufruf nötig: `climate.set_preset_mode` speichert die aktuelle Solltemperatur beim Wechsel in ein Preset |
| `better_thermostat.set_temp_target_temperature` | `climate.set_preset_mode` mit dem gewünschten Preset, bei Bedarf vorher `number.set_value` auf die Temperatur-Entität dieses Presets |
| `better_thermostat.restore_saved_target_temperature` | `climate.set_preset_mode` mit `preset_mode: none` |

## Schritt 1: Preset aktivieren

Presets schaltest du für jedes Thermostat einzeln frei. Öffne **Einstellungen → Geräte & Dienste → Better Thermostat →
Konfigurieren** und hake unter **Aktivierte Presets** das gewünschte Preset an. Zur Auswahl stehen
`eco`, `away`, `boost`, `comfort`, `home`, `sleep` und `activity`.

Ein Thermostat nimmt nur Presets an, die bei ihm aktiviert sind. Home Assistant prüft den Namen des Presets,
bevor Better Thermostat ihn zu sehen bekommt, und weist alles andere mit `Preset mode <name> is not valid.
Valid preset modes are: …` ab. Die Aktion schlägt fehl, das Thermostat bleibt unverändert und der Rest der
Automation läuft nicht. Diesen Schritt kannst du also nicht überspringen.

## Schritt 2: Temperatur des Presets einstellen

Jedes aktivierte Preset bekommt eine eigene Zahlen-Entität im Abschnitt *Konfiguration* des
Better-Thermostat-Geräts, zum Beispiel `number.bt_living_room_sleep`. Sieh auf der Geräteseite nach, wie die
Entitäts-ID genau lautet, und stelle dann die Temperatur ein, die das Preset setzen soll.

Ist ein Klimagerät konfiguriert, hat jedes Preset stattdessen ein Paar: `<Preset> Min` enthält den Sollwert zum
Heizen und `<Preset> Max` den zum Kühlen, die Entitäts-IDs enden auf `_min` und `_max`.

## Schritt 3: Automation umschreiben

Vorher:

```yaml
- action: better_thermostat.set_temp_target_temperature
  target:
    entity_id: climate.bt_living_room
  data:
    temperature: 18
# … wenn der Zeitplan endet
- action: better_thermostat.restore_saved_target_temperature
  target:
    entity_id: climate.bt_living_room
```

Nachher:

```yaml
- action: climate.set_preset_mode
  target:
    entity_id: climate.bt_living_room
  data:
    preset_mode: sleep
# … wenn der Zeitplan endet
- action: climate.set_preset_mode
  target:
    entity_id: climate.bt_living_room
  data:
    preset_mode: none
```

Die Nachttemperatur steht jetzt in `number.bt_living_room_sleep` und nicht mehr in der Automation.

## Wenn die Temperatur erst zur Laufzeit berechnet wird

Die entfernte Aktion hatte ein Feld `temperature:`, das Zeitpläne mit Templates genutzt haben.
Schreibe den Wert zuerst in die Zahlen-Entität des Presets und aktiviere danach das Preset:

```yaml
- action: number.set_value
  target:
    entity_id: number.bt_living_room_sleep
  data:
    value: "{{ states('input_number.night_temp') }}"
- action: climate.set_preset_mode
  target:
    entity_id: climate.bt_living_room
  data:
    preset_mode: sleep
```

Schreibst du die Zahl, während ihr Preset schon aktiv ist, übernimmt das Thermostat die neue Solltemperatur sofort.
Der gespeicherte Wert zum Wiederherstellen bleibt dabei unberührt. Ein Zeitplan darf den Wert also auch mittendrin anpassen.

## Wenn du nichts wiederherstellen musst

Muss danach nichts zurückgestellt werden, lass die Presets weg und setze die Solltemperatur direkt:

```yaml
- action: climate.set_temperature
  target:
    entity_id: climate.bt_living_room
  data:
    temperature: 18
```

## Wenn du kein Preset dafür hergeben willst

Ein Schnappschuss als Szene stellt die Solltemperatur wieder her, ohne eines der sieben Presets zu belegen:

```yaml
- action: scene.create
  data:
    scene_id: living_room_before_night
    snapshot_entities:
      - climate.bt_living_room
- action: climate.set_temperature
  target:
    entity_id: climate.bt_living_room
  data:
    temperature: 18
# … wenn der Zeitplan endet
- action: scene.turn_on
  target:
    entity_id: scene.living_room_before_night
```

Damit wird mehr wiederhergestellt als mit der entfernten Aktion: Der Schnappschuss enthält auch `hvac_mode` und das
Preset, und beides kommt zurück, wenn du die Szene einschaltest. Der unterstützte Weg sind Presets. Nimm
Szenen nur, wenn du diese zusätzlichen Zustände brauchst oder kein Preset mehr frei hast.

## Was beim Hin- und Zurückschalten wiederhergestellt wird und was nicht

- Der Wechsel von `none` in ein Preset speichert die aktuelle Solltemperatur.
- Wechselst du direkt von einem Preset in ein anderes, bleibt der ursprünglich gespeicherte Wert erhalten; nur die
  Solltemperatur ändert sich.
- Die Rückkehr zu `none` setzt den gespeicherten Wert und leert den Speicher. Ein zweiter Aufruf mit `none`
  bewirkt nichts.
- **Änderst du die Solltemperatur von Hand, während ein Preset aktiv ist, endet das Preset.** Better Thermostat
  behält den von Hand gesetzten Wert, geht auf `none` zurück und verwirft den gespeicherten Wert. Ein späteres
  `preset_mode: none` ändert deshalb nichts. Mit einem Klimagerät gilt das für beide Sollwerte: Weicht der zum Heizen oder
  der zum Kühlen von dem des Presets ab, endet das Preset, und beide gespeicherten Werte
  werden verworfen. Die entfernte Aktion zum Wiederherstellen verhielt sich hier anders: Sie
  überschrieb eine Änderung von Hand. Automationen, die sich darauf verlassen haben, müssen den Wert
  ausdrücklich zurückschreiben.
- Schreibst du in die Zahlen-Entität eines Presets, während es aktiv ist, zählt das nicht als Änderung von Hand: Das Preset
  bleibt aktiv, und der gespeicherte Wert bleibt erhalten.

## Fertige Automationen

Die mitgelieferten [Blueprints für Automationen](/de/setup/automation-blueprints/) arbeiten schon mit Presets. Der
Blueprint für den Nachtmodus steuert das Preset `sleep` über einen `schedule`-Helfer von Home Assistant. Schaltet der
Zeitplan-Helfer aus, setzt er die Thermostate, die noch in `sleep` sind, auf `none` zurück:

<a href="https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://github.com/KartoffelToby/better_thermostat/blob/master/blueprints/night_mode.yaml" target="_blank"><img src="https://my.home-assistant.io/badges/blueprint_import.svg" alt="Blueprint für den Nachtmodus importieren" /></a>
