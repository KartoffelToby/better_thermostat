---
englishVersion: "073dce216119"
title: So funktioniert es & Anwendungsfälle
sidebar:
  order: 2
description: Wie sich Better Thermostat als Hülle um deine Thermostate in Home Assistant einfügt, was es von anderen Heizungswerkzeugen unterscheidet und welche 12 Alltagsprobleme es löst.
---

## Wie sich Better Thermostat in Home Assistant einfügt

Smartes Heizen in Home Assistant besteht aus **zwei Ebenen**:

```mermaid
flowchart TB
    subgraph Layer1["Ebene 1: WANN geheizt wird (dein Zeitplan und deine Anwesenheit)"]
        BP["Mitgelieferter Blueprint Weekly Heating Schedule"]
        HA["Zeitplan-Helfer und Automationen in Home Assistant"]
        AHC["Blueprint Advanced Heating Control"]
    end

    subgraph Layer2["Ebene 2: WIE geheizt wird (Better Thermostat)"]
        BT["Better Thermostat (climate.<room>)"]
    end

    subgraph Layer3["Ebene 3: Hardware im Raum"]
        S["Externer Raumsensor + Sensoren für Fenster / Tür / Außentemperatur"]
        T["Ein oder mehrere TRVs (+ optionales Klimagerät)"]
    end

    BP -->|"climate.set_preset_mode (Komfort / Eco / Schlafen / Abwesend)"| BT
    HA -->|"climate.set_temperature / set_hvac_mode"| BT
    AHC -->|"steuert die virtuelle BT-Entität"| BT
    S --> BT
    BT <-->|"Ventil direkt in % / Versatz / kalibrierter Sollwert"| T
```

- **Better Thermostat übernimmt Ebene 2 („WIE geheizt wird“):** Es liest deinen Raumsensor, pausiert bei offenen Fenstern und Türen und unterdrückt das Heizen, wenn die über 24 Stunden geglättete Außentemperatur hoch ist. Es stimmt mehrere Heizkörper (und ein optionales Klimagerät) aufeinander ab, lässt Abstand zwischen Funkbefehlen, um Batterien zu schonen, und berechnet für jedes Heizkörperthermostat (TRV) die passende Ventilöffnung, den Versatz oder den Sollwert.
- **Automationen in Home Assistant übernehmen Ebene 1 („WANN geheizt wird“):** Zeitpläne, Absenkungen bei Abwesenheit und Urlaubsmodi sagen `climate.<your_bt_room>`, *welches Preset oder welche Solltemperatur* gerade gelten soll.

### Better Thermostat mit anderen Werkzeugen in Home Assistant kombinieren

- **Better Thermostat UI Card (die passende Karte fürs Dashboard):** In HACS unter *Frontend* verfügbar ([`better-thermostat-ui-card`](https://github.com/KartoffelToby/better-thermostat-ui-card)). Sie zeigt Symbole für offene Fenster, den Sommermodus, die Luftfeuchtigkeit und getrennte Regler für Heizen und Kühlen. *(Ab UI Card **v3.0** verwendest du in YAML `custom:better-thermostat-normal-climate-card` oder `custom:better-thermostat-mini-climate-card` statt des abgelösten `custom:better-thermostat-ui-card`.)*
- **Mitgelieferte Blueprints und *Advanced Heating Control (AHC)*:**
  - Better Thermostat bringt **10 fertige [Automations-Blueprints](/de/setup/automation-blueprints/)** mit, darunter **Weekly Heating Schedule** mit 4 Zeitfenstern, Absenkung auf `Abwesend` nach Anwesenheit und einem Pausenschalter.
  - Du willst Party-Timer, Gästemodi oder aufwendige Anwesenheitskalender für mehrere Personen? Dann richte den beliebten Blueprint *Advanced Heating Control* auf deine Entität `climate.<better_thermostat>`! **Wichtig:** Lass die eigene TRV-Kalibrierung von AHC *ausgeschaltet*, wenn es ein Better Thermostat steuert. Sonst kalibrieren zwei Integrationen denselben Heizkörper doppelt.
- **Better Thermostat und *Versatile Thermostat*:**
  - **Better Thermostat** ist auf **TRVs an wassergeführten Heizkörpern** spezialisiert (dazu optionale Klimageräte). Es beherrscht alle 3 Wege zur TRV-Hardware (`Direkte Ventilsteuerung`, `Versatzbasiert`, `Zieltemperaturbasiert`), gleicht Firmware-Eigenheiten von über 15 verbreiteten TRV-Modellen mit Zigbee, Z-Wave oder WLAN aus und nutzt selbstlernende thermische Modelle (`KI zeitbasiert`, `(KI) MPC v2`, `PID`, `TPI`).
  - **Versatile Thermostat** ist vor allem für **Elektroheizungen** gedacht, die über `switch.*`-Relais oder die französische Steuerleitung *fil pilote* geschaltet werden, außerdem für Relais am zentralen Heizkessel und elektrischen Lastabwurf.

---

## Anwendungsfälle aus dem Alltag

Jedes Szenario beschreibt ein häufiges Problem im echten Zuhause und die Funktion von Better Thermostat, die dafür gedacht ist. Fälle, die eigene Hausregeln brauchen, sind unter **[Rezepte für Automationen](/de/setup/automation-recipes/)** gesammelt.

### 1. Das Heizkörperthermostat misst das heiße Rohr, nicht das Sofa
Der eingebaute Sensor eines TRV sitzt wenige Zentimeter neben heißen Wasserrohren. Er misst `23 °C` und schaltet ab, während der Raum noch `19 °C` hat, vor allem hinter Vorhängen, Verkleidungen oder Sofas.
- **Lösung:** Stelle einen eigenständigen **`Raumtemperatursensor`** in den Aufenthaltsbereich (`1,2–1,5 m` hoch). Better Thermostat regelt nach diesem Sensor, mit dem gewählten **[`Kalibrierungstyp` und `Kalibrierungsmodus`](/de/calibration_algorithms/)**.

### 2. Zwei oder drei Heizkörper in einem offenen Wohnzimmer
Stellst du drei TRVs einzeln ein, macht am Ende ein Heizkörper die ganze Arbeit, und die anderen bleiben kalt.
- **Lösung:** Wähle alle TRVs des Raums unter **`Das reale Thermostat`** aus ([Referenz aller Einstellungen](/de/configuration/)). Better Thermostat steuert sie gemeinsam wie ein einziges Thermostat, auch wenn sie von verschiedenen Herstellern sind (zum Beispiel ein Sonoff TRVZB mit direkter Ventilsteuerung neben einem ZHA-Ventil, das nur Sollwerte annimmt).

### 3. Lüften, ohne die Straße zu heizen
Öffnest du im Winter ein Fenster, trifft kalte Luft auf ein TRV, das allein regelt. Es hält den Raum für kalt und öffnet auf 100 %!
- **Lösung:** Füge **`Fenstersensor(en)`** (oder einen Helfer vom Typ Binärsensor-Gruppe) und/oder **`Türsensor(en)`** mit eigenen Wartezeiten für Öffnen und Schließen hinzu ([Fenstersensor](/de/faq/window-sensor/), [Türsensor](/de/faq/door-sensor/)). Du willst beim Lüften auf `Eco` absenken statt auf `off`? Schalte **`Fenstererkennung`** aus und nutze ein [Rezept für eine Automation](/de/faq/window-sensor/#turning-window-detection-off) mit 10 Zeilen.

### 4. Automatische Abschaltung in Frühling und Sommer, ohne Fehlstarts am Morgen
An sonnigen Frühlingsnachmittagen sollen die Heizkörper nicht anspringen, nur weil das Schlafzimmer auf der Nordseite um `0,2 °C` abgekühlt ist. Und nach einer Woche mit `22 °C` soll ein kühler Morgen mit `6 °C` die Heizung nicht für eine Stunde einschalten.
- **Lösung:** Füge einen **`Außentemperatursensor`** oder eine **`Wetter-Entität`** hinzu und stelle die Schwelle ein (meist `15–17 °C`), im Feld **`Außentemperatur, bei welcher das Thermostat abgeschaltet wird.`** Better Thermostat glättet die Außentemperatur exponentiell über **24 Stunden**, mit einer Hysterese von `1,0 °C` ([Sommermodus erklärt](/de/deep-explanations/summer-mode/)).

### 5. Heizkörper und Klimagerät im selben Raum
Mit getrennten Karten für Heizkörper und Klimagerät kann es passieren, dass du auf `22 °C` heizt, während das Klimagerät auf `21 °C` kühlen will.
- **Lösung:** Trage dein Klimagerät unter **`Klimagerät AC (optional)`** ein. Better Thermostat führt getrennte Sollwerte für Heizen und Kühlen (Preset-Regler `Min` / `Max`), hält ein Kühlband von mindestens `0,2 °C` und einen Kompressorschutz von 4 Minuten ein und lässt das Klimagerät auf `off`, bis wirklich gekühlt werden muss.

### 6. Temperaturen für Nacht, Abwesenheit und Komfort, ohne die eigene Einstellung zu verlieren
- **Lösung:** Aktiviere die **[Presets](/de/setup/presets/)**, die du brauchst (`Komfort`, `Eco`, `Schlafen`, `Abwesend`, `Zuhause`, `Aktivität`, `Boost`). Jedes bekommt am Gerät einen eigenen `number`-Regler, und mit dem Wechsel zurück auf `none` gilt wieder dein von Hand eingestelltes Soll. Automatisieren kannst du sie mit unseren **[Automations-Blueprints](/de/setup/automation-blueprints/)**.

### 7. Räume bändigen, die überschwingen, und Räume beschleunigen, die zu langsam warm werden
- **Lösung:** Wähle den Algorithmus passend zum Raum ([Algorithmus-Schnellauswahl](/de/optimal-settings/algorithm-selection/)): **`TPI-Regler`** verringert meist leise das Überschwingen. **`Aggressiv`** gibt beim Heizen `+2,5 °C` dazu, für kalte, undichte Räume. **`Überhitzung verhindern?`** verstärkt bei `KI zeitbasiert` und `Aggressiv` das Schließen um `8×`, sobald der Raum über `Soll + Toleranz` liegt.

### 8. Einen zu großen Heizkörper drosseln
Ein Heizkörper in einem kleinen Arbeits- oder Badezimmer heizt doppelt so schnell wie der Rest der Wohnung.
- **Lösung:** Senke bei `Direkte Ventilsteuerung` den Regler **`Maximale Ventilöffnung`** dieses TRV (zum Beispiel auf `65 %`) ([Virtueller hydraulischer Abgleich](/de/deep-explanations/hydraulic-balance/)).

### 9. Kinder und Gäste vom Drehknopf am Heizkörper fernhalten
- **Lösung:** Schalte **`Ignoriere alle manuellen Einstellungen am realen Thermostat (Kindersicherung).`** ein (oder lege im laufenden Betrieb den Schalter **`Kindersicherung`** des einzelnen TRV um). Better Thermostat macht Drehungen am Knopf rückgängig und aktiviert die Hardware-Kindersicherung des TRV, sofern es eine hat.

### 10. Vorübergehend selbst steuern (Heizkörper entlüften, Selbstreinigung des Klimageräts, Handtücher wärmen)
Normalerweise stellt Better Thermostat seine Geräte innerhalb von Minuten wieder auf den berechneten Zustand zurück.
- **Lösung:** Lege den Schalter **`Geräte freigeben`** für den ganzen Raum um, oder den Schalter **`Freigabe`** eines einzelnen Heizkörpers. Du steuerst die Hardware dann selbst, und das Lernen der Modelle ruht so lange ([Geräte freigeben](/de/setup/releasing-devices/)).

### 11. Festsitzende Ventilstifte im Sommer und Duty-Cycle-Fehler bei HomematicIP vermeiden
- **Ventilstift bewegen:** Schalte **`Soll BT die Wartung des Thermostats übernehmen?`** ein (oder rufe `better_thermostat.run_valve_maintenance` auf), damit Kalk die Stifte nie festsetzt.
- **Sendezeit auf 868 MHz schützen:** Schalte die Option für **HomematicIP** ein, damit Schreibvorgänge im Hintergrund **10 Minuten** Abstand haben. So bleibt der Anteil von Better Thermostat am Funkbudget von 1 % des Access Point oder der OpenCCU klein. Jedes andere HomematicIP-Gerät zehrt aber am selben Budget.

### 12. Gastherme oder Wärmepumpe nur laufen lassen, wenn mindestens ein Raum Wärme braucht
- **Lösung:** Prüfe in einer einzigen Automation in Home Assistant bei deinen Better Thermostats, ob `hvac_action == 'heating'` gilt und `heating_blocked_by` auf `none` steht (ausgelöst durch Änderungen beider Attribute). Schalte damit dein zentrales Wandthermostat oder das Relais am Heizkessel ([Zentralheizung & Heizkessel steuern](/de/deep-explanations/central-heating-thermostat/)).

---

## Was Better Thermostat nicht abdeckt

Better Thermostat enthält bewusst **keinen** eigenen Zeitplan, schaltet von sich aus **kein** Kesselrelais und berechnet **keine** Heizkurve für den Heizkessel, passt Solltemperaturen **nicht** an die Luftfeuchtigkeit an und **funktioniert nicht** ohne eigenen externen Raumtemperatursensor. Einzelheiten zur Hardware stehen unter **[Unterstützte Geräte und bekannte Einschränkungen](/de/working-devices/compatibility/#known-limitations)**.
