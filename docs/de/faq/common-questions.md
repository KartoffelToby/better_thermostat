---
englishVersion: "180436033362"
title: Fehlersuche & häufige Fragen
description: Fehlersuche nach Symptomen und Antworten auf die häufigsten Fragen zu Better Thermostat.
---

## Schneller Diagnosetipp: Sieh zuerst bei `heating_blocked_by` nach!

Heizt ein Raum nicht so, wie du es erwartest, öffne in Home Assistant **Entwicklerwerkzeuge → Zustände**, gib `climate.<your_better_thermostat>` ein und prüfe zwei Attribute ([Entitäten & Attribute](/de/setup/entities/)):

- **`heating_blocked_by`**: sagt dir sofort, *warum* Better Thermostat den Heizkörper gerade abgeschaltet hält:
  - `null` / leer → Heizen ist erlaubt (bleibt der Heizkörper trotzdem kalt, hilft die Tabelle unten!).
  - `no_call_for_heat` → Der **[Sommermodus](/de/deep-explanations/summer-mode/)** hat die Heizung ausgeschaltet, weil die Außentemperatur über deiner Schwelle liegt (oder noch innerhalb der Hysterese von `1 °C` fürs Wiedereinschalten). Mit einem Außensensor entscheidet allein dessen über 24 Stunden geglätteter Wert. Gibt es nur eine Wetter-Entität, bleibt die Heizung aus, solange die über 24 Stunden geglättete aktuelle Temperatur und das Mittel der Vorhersage beide auf oder über dieser Grenze liegen.
  - `window` oder `door` → Ein konfigurierter **[Fenstersensor](/de/faq/window-sensor/)** oder **[Türsensor](/de/faq/door-sensor/)** meldet gerade offen (oder seine Wartezeit beim Schließen läuft noch).
  - `hvac_off` → Die Better-Thermostat-Entität selbst steht auf `off`.
  - `devices_released` → Der Schalter **`Geräte freigeben`** (oder der Schalter **`Freigabe`** jedes einzelnen Heizkörperthermostats (TRV)) steht auf `on` ([Geräte freigeben](/de/setup/releasing-devices/)).
  - `valve_maintenance` oder `startup` → Eine Ventilwartung oder der erste Abgleich nach dem Start läuft gerade noch zu Ende.
- **`control_mode`**: zeigt `optimal` im Normalbetrieb, `sensor_fallback`, wenn dein Raumsensor ausgefallen ist (dann gelten die Sensoren der TRVs), oder `hold`, wenn gar keine Temperatur verfügbar ist ([Eingeschränkter Modus](/de/faq/degraded-mode/)).

---

## Symptom → Ursache → Lösung

| Was du siehst | Wahrscheinlichste Ursache | So behebst du es |
|---|---|---|
| **Better Thermostat zeigt direkt nach der Einrichtung `unavailable`** | 1. Ein frisch angelerntes TRV in Zigbee2MQTT meldet noch `local_temperature_calibration: null` / `unknown`.<br />2. Das reale `climate`-TRV dahinter ist offline. | 1. Öffne das TRV in Zigbee2MQTT oder auf seiner Geräteseite in Home Assistant und stelle den Kalibrierungsregler einmal auf **`0`**, damit es eine Zahl veröffentlicht.<br />2. Sieh unter [Fehlende Entität](/de/faq/missing-entity/) nach. |
| **Der Raum hat `19 °C` (Soll `21 °C`), `heating_blocked_by` ist leer, und trotzdem bleibt der Heizkörper kalt oder lauwarm** | 1. **`Versatzbasiert` ist an die Offset-Grenze der TRV-Firmware gestoßen** (z. B. `±2,5 °C` oder `±5 °C`), weil das TRV hinter einem Vorhang, einem Sofa oder einer Verkleidung sitzt.<br />2. Das TRV hat einen eigenen Zeitplan oder eine eigene Grenze (`max_heat_setpoint_limit` in Zigbee2MQTT) und lehnt Sollwerte ab.<br />3. Der zentrale Heizkessel oder das Wandthermostat ist aus. | 1. Öffne **Konfigurieren → Seite 2** und stelle den `Kalibrierungstyp` von `Versatzbasiert` auf **`Zieltemperaturbasiert`** (oder `Direkte Ventilsteuerung`) um.<br />2. Sieh unter [Solltemperatur nicht übernommen](/de/faq/setpoint-not-applied/) nach und schalte Zeitpläne im TRV ab.<br />3. Steuere deinen Heizkessel mit einer Automation, die ihn nur einschaltet, wenn `hvac_action` auf `heating` steht und `heating_blocked_by` leer ist ([Zentralheizung](/de/deep-explanations/central-heating-thermostat/)). |
| **Solltemperatur oder Modus ändern sich von selbst** | 1. Jemand hat am TRV gedreht, oder das TRV folgt einem eigenen Zeitplan.<br />2. Eine Automation oder eine andere Integration stellt die TRV-Entität statt des Thermostats.<br />3. Ein Preset oder eine Automation, die du vergessen hast. | Öffne auf der Geräteseite den Sensor **Letzte Sollwertänderung** oder **Letzte Modusänderung**: Sein Zustand nennt die Ursache, `actor`, wer dahinterstand, und `source_entity_id` das Gerät. Das Logbuch führt jede Änderung auf. Siehe [Warum sich das Soll geändert hat](/de/setup/entities/#why-the-target-changed). |
| **Der Raum schwingt `1–2 °C` über das Soll hinaus** | 1. Modus `Aggressiv` oder ein überdimensionierter Heizkörper, der lange nachheizt.<br />2. Der Raumsensor steht zu weit in einer kalten Ecke oder im Luftzug.<br />3. Der zentrale Heizkessel hat den Wasserfluss vorher abgestellt, und die Ventilregelung ist aufgelaufen (Windup). | 1. Stelle den `Kalibrierungsmodus` auf **`TPI-Regler`** und die `Toleranz` auf **`0,2–0,3 °C`**.<br />2. Begrenze überdimensionierte Heizkörper mit direkter Ventilsteuerung über **`Maximale Ventilöffnung`** (z. B. `65 %`).<br />3. Nutze den Schalter **`Lernen pausieren`**, wenn der Heizkessel kein Wasser mehr fördert ([Lernen pausieren](/de/setup/pause-learning/)). |
| **Das TRV-Display zeigt `27 °C` oder `30 °C`, obwohl Better Thermostat auf `21 °C` steht** | **Normales Verhalten bei `Zieltemperaturbasiert`!** Weil das TRV am Rohr `24 °C` misst, hebt Better Thermostat den Sollwert des TRV vorübergehend an, damit das Ventil öffnet. | Nichts ist kaputt! Nähert sich der Raum `21,0 °C`, senkt Better Thermostat den Sollwert des TRV gleichmäßig ab, sodass der Raum genau auf dem Soll landet. (Du willst lieber `21 °C` auf dem TRV-Display sehen? Nimm `Versatzbasiert`, wenn der Offset-Bereich deines TRV groß genug ist.) |
| **Der Ventilmotor läuft ständig / Batterien sind schnell leer** | 1. Die `Toleranz` steht noch auf dem Anfangswert `0,0 °C`.<br />2. `MPC prädiktiv (Beta)` oder `PID-Regler` läuft mit einem verrauschten Sensor. | 1. Erhöhe die **`Toleranz`** auf **`0,3 °C`** (`0,5 °C` bei Fußbodenheizung).<br />2. Stelle den `Kalibrierungsmodus` auf **`TPI-Regler`** oder **`KI zeitbasiert (Standard)`**. |
| **Thermostate bleiben im Frühling oder Herbst aus, obwohl sich der Raum kühl anfühlt** | **Sommermodus** (`call_for_heat: false`): Entweder steht dein Außensensor in der Nachmittagssonne, oder das 24-Stunden-Mittel über Tag und Nacht (gibt es nur eine Wetter-Entität: dieses Mittel und das Mittel der Vorhersage) ist noch nicht um `1,0 °C` unter deine Schwelle gefallen. | Hänge den Außensensor an eine dauerhaft schattige Nordwand oder erhöhe auf der Geräteseite die **`Außentemperatur-Schwelle`** ([Sommermodus erklärt](/de/deep-explanations/summer-mode/)). |
| **Das Dashboard zeigt bei der Better Thermostat UI Card `Konfigurationsfehler` oder `Custom element doesn't exist`** | Die zugehörige **Better Thermostat UI Card v3.0+** hat das alte Karten-Tag in zwei getrennte Karten aufgeteilt. | Ändere im YAML deiner Dashboard-Karte `type:` von `custom:better-thermostat-ui-card` in **`custom:better-thermostat-normal-climate-card`** oder **`custom:better-thermostat-mini-climate-card`**. |
| **Du musst alle Heizkörperventile zu 100 % öffnen, um zu entlüften oder den Heizkreis zu füllen** | Drehst du am TRV, ohne das Gerät freizugeben, übernimmt Better Thermostat das entweder als neues Soll für den Raum, oder ein Regelzyklus bzw. der 5-Minuten-Abgleich überschreibt es. | Schalte zuerst `switch.<room>_release_devices` **ein**, öffne die TRVs von Hand, entlüfte die Heizkörper und schalte danach **`Geräte freigeben` wieder aus** ([Geräte freigeben](/de/setup/releasing-devices/)). |

---

## Häufig gestellte Fragen

### Welche Geräte werden unterstützt?

Jedes Thermostat, das in Home Assistant als `climate`-Entität (mit beschreibbarer Solltemperatur) erscheint, funktioniert über **`Zieltemperaturbasiert`**. **`Versatzbasiert`** und **`Direkte Ventilsteuerung`** (`0–100 %`) stehen automatisch zur Wahl, sobald deine Integration (etwa Zigbee2MQTT, Shelly, HomematicIP/OpenCCU, Z-Wave JS, deCONZ oder tado°) eine passende Entität für Offset oder Ventilstellung bereitstellt. Siehe **[Unterstützte Geräte & Kompatibilität](/de/working-devices/compatibility/)** und **[Empfohlene TRVs](/de/working-devices/recommended-devices/)**.

### `Versatzbasiert`, `Zieltemperaturbasiert` oder `Direkte Ventilsteuerung`: Was ist am besten?

1. **`Direkte Ventilsteuerung`** *(am besten, wenn angeboten)*: steuert den Ventilmotor direkt von `0–100 %`, ohne dass die TRV-Firmware dazwischenfunkt.
2. **`Versatzbasiert`**: verschiebt den Offset des TRV-Thermometers, sodass das Display am Heizkörper weiter `21,0 °C` zeigt. Gut für frei stehende Heizkörper mit großem Offset-Bereich.
3. **`Zieltemperaturbasiert`**: verschiebt laufend den Sollwert des TRV. Die zuverlässigste Wahl, wenn ein Heizkörper hinter Vorhängen oder Möbeln sitzt, die Firmware nur einen kleinen Offset von `±2,5–5 °C` erlaubt oder das TRV über ZHA läuft.
Zahlenbeispiele im direkten Vergleich findest du unter **[Kalibrierungstypen & Algorithmen](/de/calibration_algorithms/)**.

### Mit welchem Algorithmus soll ich anfangen?

Fang mit **`KI zeitbasiert (Standard)`** oder **`TPI-Regler`** an.
- `KI zeitbasiert` lernt von selbst, wie schnell dein Raum warm wird, und verfeinert das nach jedem abgeschlossenen Heizzyklus.
- `TPI-Regler` braucht keine Lernzeit und bewegt den Ventilmotor im Benchmark-Profil `balanced` mit einem TRV (`uv run python -m tests.benchmark.runner`) deutlich weniger als `MPC prädiktiv` (weniger als `PID` an einem Sensor mit `0,5 °C`, mehr an einem verrauschten Sensor mit `0,1 °C`). Meist verringert er auch das Überschwingen in gleichmäßigen Räumen, etwa in Schlafzimmern, gut gedämmten Räumen und Räumen mit mehreren Heizkörpern.
- Bei TRVs mit **`Direkte Ventilsteuerung`** bremst **`(KI) MPC v2 (QP + Kalman, experimentell)`** zusätzlich vorausschauend anhand eines physikalischen Modells.

### Warum übernimmt mein TRV eine Änderung erst nach 30 Sekunden (oder 10 Minuten)?

Better Thermostat hält zwischen normalen Funkbefehlen an jedes TRV mindestens **30 Sekunden Abstand** (getrennt gezählt für Sollwert, Offset und Ventilbefehle). Batteriebetriebene Ventile mit Zigbee, Z-Wave oder BLE teilen sich ein Funknetz mit wenig Bandbreite. Viele Befehle auf einmal leeren die Batterien schnell, und Pakete gehen verloren.

- Was du innerhalb dieser 30 Sekunden änderst, geht nicht verloren: Schnell aufeinanderfolgende Befehle werden zusammengefasst, und der letzte gewünschte Wert wird automatisch gesendet, sobald wieder geschrieben werden darf (Zwischenwerte für Soll oder Offset werden nicht gesammelt und einzeln nachgeschickt).
- Mit der Option **HomematicIP** liegen zwischen Befehlen im Hintergrund **10 Minuten**, damit das strenge Sendezeit-Limit von 1 % im 868-MHz-Band eingehalten wird. Deine *erste* Änderung von Soll oder Modus von Hand wird trotzdem im 30-Sekunden-Takt gesendet.
- **Sicherheitsbefehle** (auf `off` schalten, ein Ventil auf `0 %` schließen oder Frostschutz) **umgehen die Wartezeit und werden sofort gesendet**.
- Geht trotzdem ein Funkpaket verloren, bemerkt der 5-Minuten-Abgleich von Better Thermostat die Abweichung und sendet den Wert automatisch erneut ([Datenaktualisierung & Funkgrenzen](/de/deep-explanations/data-updates/)).

### Kann Better Thermostat die Vorlauftemperatur meines Heizkessels oder meiner Wärmepumpe nutzen?

Ja, im Kalibrierungsmodus `MPC v2`. Wähle in den Einstellungen des Raums einen **[`Vorlauftemperatursensor`](/de/configuration/#flow-temperature-sensor-optional)**. Er hilft, wenn sich die Vorlauftemperatur ändert, zum Beispiel bei einem witterungsgeführten Heizkessel, einer Wärmepumpe oder Fernwärme. Bei konstanter Vorlauftemperatur ändert er nichts, und aus demselben Grund gibt es kein Feld für einen festen Wert. Siehe **[Wie MPC v2 die Vorlauftemperatur nutzt](/de/calibration_algorithms/#how-mpc-v2-uses-the-flow-temperature)**.

### Wie sammle ich Protokolle oder Diagnosedaten für einen Fehlerbericht?

Better Thermostat enthält einen **deterministischen Flugschreiber für 50 Zyklen**. Er steckt in der Diagnosedatei, die Home Assistant mit einem Klick herunterlädt. Entwickler können damit die Entscheidungen in deinem Raum exakt und offline nachspielen! Folge der Anleitung unter **[Fehlersuche & Diagnosedaten](/de/faq/debugging/)**.
