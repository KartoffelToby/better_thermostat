---
englishVersion: "41213e20b735"
title: Zentralheizung & Heizkessel steuern
description: So steuerst du ein zentrales Wandthermostat, das Relais eines Gaskessels oder eine Wärmepumpe nach dem Bedarf deiner Better Thermostats in den Räumen, ohne Überschwingen.
---

Better Thermostat steuert **Heizkörperventile (und auf Wunsch Klimageräte) Raum für Raum**. Einen zentralen Gaskessel, eine Zonenpumpe oder eine Wärmepumpe schaltet es nie direkt.

Hast du zu Hause **sowohl** Heizkörperthermostate (TRVs) in den Räumen **als auch** ein zentrales Wandthermostat (oder ein Relais, das beim Heizkessel Wärme anfordert)? Dann lass das zentrale Gerät aus jedem Better-Thermostat-Raum **heraus**. Eine kleine Automation in Home Assistant startet den Heizkessel, sobald *mindestens ein Raum* wirklich Wärme anfordert.

```mermaid
flowchart LR
    R1["BT Wohnzimmer (hvac_action: heating, heating_blocked_by: none)"] --> AUTO["Heizkessel-Automation: Heizt ein Raum ohne Blockade?"]
    R2["BT Schlafzimmer (hvac_action: idle)"] --> AUTO
    R3["BT Büro (hvac_action: heating, heating_blocked_by: devices_released)"] --> AUTO
    AUTO -->|"Ja (>= 1 Raum heizt ohne Blockade)"| ON["Zentrales Thermostat: 22 °C / Heizkessel AN"]
    AUTO -->|"Nein (alle Räume untätig, aus oder blockiert)"| OFF["Zentrales Thermostat: 15 °C / Heizkessel AUS"]
```

## Warum es überschwingt, wenn das zentrale Thermostat nach eigenem Zeitplan läuft

Ein sehr häufiger Fehler: Das Wandthermostat im Flur läuft weiter nach seinem eigenen Timer oder nach der Temperatur im Flur.

1. Sobald der warme Flur `20 °C` erreicht, schaltet das zentrale Thermostat die Pumpe des Heizkessels ab, obwohl ein kühleres Büro auf der Nordseite noch bei `18,5 °C` liegt.
2. Weil kein warmes Wasser mehr zum Heizkörper im Büro kommt, sieht Better Thermostat, dass das Büro nicht warm wird, und **öffnet das Ventil im Büro immer weiter** (die richtige Entscheidung, wenn ein kalter Raum warm werden soll!).
3. Stunden später kühlt der Flur endlich ab und der Heizkessel startet wieder. Jetzt steht das Ventil im Büro weit offen, und der Raum **schießt um `1,5–2,0 °C` über das Soll hinaus**!

Steuerst du den zentralen Heizkessel nach dem gemeinsamen Bedarf aller Räume, verschwindet diese versteckte Obergrenze vollständig. *(Und wenn dein Heizkessel die Heizkörper regelmäßig für 30–60 Minuten nicht versorgt, weil er Warmwasser bereitet, nutze den **[Schalter Lernen pausieren](/de/setup/pause-learning/)**, damit die lernenden Algorithmen kalte Rohre nicht falsch deuten!)*

---

## Das richtige Signal: `hvac_action == 'heating'` und `heating_blocked_by` ist `none`

Beobachte bei allen deinen Better-Thermostat-Entitäten sowohl **`hvac_action`** als auch **`heating_blocked_by`**. Schalte den Heizkessel nur ein, wenn mindestens ein Raum **`hvac_action == 'heating'`** meldet *und* **`heating_blocked_by` dort `none` ist**. In Jinja2-Templates prüfst du das mit `is none`. Es bedeutet, dass nichts das Heizen blockiert, etwa `devices_released`, `valve_maintenance` oder `startup`: Diese Gründe können eine Blockade melden, ohne dass ein Regelzyklus läuft, der `hvac_action` zurücksetzt. Nimm auch Änderungen von `heating_blocked_by` in die Auslöser deiner Automation auf. Dann entscheidet sie sofort neu, sobald eine Blockade beginnt oder endet.

:::danger[Schalte deinen Heizkessel nie nach call_for_heat!]
`call_for_heat` ist nur das Kennzeichen des **Sommermodus** für das Wetter draußen (den ganzen Winter über `true`, auch wenn jeder Raum schon `21 °C` warm ist!). Steuerst du einen Heizkessel nach `call_for_heat`, läuft er den ganzen Winter rund um die Uhr. Verlange immer **`hvac_action == 'heating'`** und zugleich, dass **`heating_blocked_by` `none` ist**.
:::

### Beispiel A: ein zentrales Wandthermostat als `climate`-Entität steuern

```yaml
triggers:
  - trigger: state
    entity_id:
      - climate.living_room
      - climate.bedroom
      - climate.office
    attribute: hvac_action
  - trigger: state
    entity_id:
      - climate.living_room
      - climate.bedroom
      - climate.office
    attribute: heating_blocked_by
  - trigger: homeassistant
    event: start
actions:
  - action: climate.set_temperature
    target:
      entity_id: climate.central_thermostat
    data:
      temperature: >
        {{ 22 if expand('climate.living_room', 'climate.bedroom', 'climate.office')
             | selectattr('attributes.hvac_action', 'eq', 'heating')
             | selectattr('attributes.heating_blocked_by', 'none')
             | list | count > 0
           else 15 }}
```

- Ersetze `22` und `15` durch Sollwerte, bei denen dein zentrales Wandthermostat zuverlässig *„Heizkessel an“* und *„Heizkessel aus“* schaltet.
- **Lass das zentrale Thermostat im Modus `heat`:** `climate.set_temperature` weckt kein Thermostat, das auf `off` steht. Wechselt deines den Modus, rufe vor `climate.set_temperature` zusätzlich die Aktion `climate.set_hvac_mode` auf.
- **Behalte den Auslöser `homeassistant` mit `start`:** Ohne ihn kann das zentrale Thermostat nach einem Neustart von Home Assistant im alten Zustand hängen bleiben, bis der nächste Raum zwischen `heating` und `idle` wechselt.

### Beispiel B: das potenzialfreie Relais eines Heizkessels als `switch`-Entität steuern

```yaml
triggers:
  - trigger: state
    entity_id:
      - climate.living_room
      - climate.bedroom
      - climate.office
    attribute: hvac_action
    for:
      minutes: 1
  - trigger: state
    entity_id:
      - climate.living_room
      - climate.bedroom
      - climate.office
    attribute: heating_blocked_by
    for:
      minutes: 1
  - trigger: homeassistant
    event: start
actions:
  - action: >
      switch.turn_{{ 'on' if expand('climate.living_room', 'climate.bedroom', 'climate.office')
        | selectattr('attributes.hvac_action', 'eq', 'heating')
        | selectattr('attributes.heating_blocked_by', 'none')
        | list | count > 0 else 'off' }}
    target:
      entity_id: switch.boiler_heat_demand
```

---

## Hinweis zur witterungsgeführten Vorlauftemperatur

Better Thermostat verändert die Vorlauftemperatur des Heizkessels nicht. Passt deine Wärmepumpe oder dein Brennwertkessel die Vorlauftemperatur selbst an, lass sie einer **trägen Heizkurve nach der Außentemperatur** folgen und keiner schnellen Rückmeldung aus den Räumen: Springt die Vorlauftemperatur, stört das die Regelung aller Räume gleichzeitig, und sie beginnen zu pendeln. Wie du die Wärme zwischen den Räumen verteilst, steht unter **[Virtueller hydraulischer Abgleich](/de/deep-explanations/hydraulic-balance/)**.
