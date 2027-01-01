---
englishVersion: "afae430f4e2d"
title: Schnellstart in 5 Minuten
sidebar:
  order: 1
description: Installiere Better Thermostat, platziere deinen Raumsensor richtig und richte in fünf Minuten deinen ersten Raum ein.
---

Die Einrichtung von Better Thermostat dauert etwa fünf Minuten pro Raum. Mit den folgenden Schritten vermeidest du 90 % der häufigen Fehler.

## 1) Voraussetzungen prüfen und Raumsensor platzieren

Bevor du einen Raum in Better Thermostat anlegst, müssen diese Entitäten in Home Assistant schon funktionieren (zum Beispiel über Zigbee2MQTT, ZHA, Shelly, HomematicIP, Z-Wave JS oder tado°):

- **Ein oder mehrere Heizkörperthermostate (TRVs, `climate.*`)**: Pflicht. Mehrere Heizkörper im selben Raum kannst du zu einem Better Thermostat zusammenfassen.
- **Ein eigener Raumtemperatursensor (`sensor.*`)**: **Pflicht**. Ohne externen Raumsensor lässt sich die Einrichtung nicht abschließen, denn das Thermometer im Heizkörperthermostat sitzt direkt am heißen Rohr und misst mehrere Grad zu viel.
- **Fenster- und/oder Türkontakte (`binary_sensor.*`)**: *optional*, pausieren das Heizen automatisch, während du lüftest. Der Raum hat mehrere Fenster? Fasse sie vorher zu einem Helfer zusammen, unter **Einstellungen → Geräte & Dienste → Helfer → Helfer erstellen → Gruppe → Binärsensor-Gruppe**.
- **Außentemperatursensor (`sensor.*`) oder Wetter-Entität (`weather.*`)**: *optional*, schaltet das Heizen bei warmem Frühlings- und Sommerwetter automatisch ab ([Sommermodus](/de/deep-explanations/summer-mode/)).
- **Klimagerät (`climate.*`)**: *optional*, damit ein Better Thermostat Heizen und Kühlen gemeinsam steuert und beide nicht gegeneinander arbeiten.

:::caution[Platziere den Raumsensor dort, wo du dich aufhältst, nicht am Heizkörper!]
Jeder Algorithmus ist nur so gut wie die Temperatur, die er bekommt:
- Platziere den Sensor in **Sitz- oder Brusthöhe (1,2–1,5 m)** an einer Innenwand oder in einem Regal.
- Halte ihn fern von **aufsteigender Heizkörperwärme, direkter Sonne, zugigen Fensterrahmen und warmer Elektronik** (Fernseher, Router, PCs).
- Nimm einen Sensor, der Änderungen von **`0,1–0,2 °C`** zügig meldet. Sensoren, die erst bei Sprüngen von `0,5–1,0 °C` senden, erschweren eine ruhige Regelung deutlich.
- Hat sich ein lernender Algorithmus an den Raum angepasst, hänge den Sensor nicht um, ohne die gelernten Daten zurückzusetzen ([Aktionen, Auslöser und Bedingungen](/de/setup/actions-and-conditions/)).
:::

:::tip[Bereite deine TRVs einmal vor, bevor du sie einbindest]
Schalte in der App des TRV oder in den Geräteeinstellungen von Zigbee2MQTT/ZHA alle internen Zeitpläne, die interne Fenster-offen-Erkennung und aggressive Eco-Modi **aus**, damit das TRV nicht gegen die Befehle von Better Thermostat arbeitet. Wenn du **Zigbee2MQTT** nutzt, prüfe, ob die Entität `local_temperature_calibration` des TRV eine Zahl zeigt (z. B. `0`) und nicht `null`/`unknown`.
:::

## 2) Die Integration installieren

Better Thermostat 2.0 braucht **Home Assistant `2026.11.0` oder neuer**. Am einfachsten installierst du Better Thermostat über **HACS** (Home Assistant Community Store):

<a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=KartoffelToby&amp;repository=better_thermostat&amp;category=integration"><img alt="Repository in HACS öffnen" src="https://my.home-assistant.io/badges/hacs_repository.svg" /></a>

1. Öffne **HACS** in Home Assistant, suche nach **Better Thermostat** und klicke auf **Herunterladen**.
2. *(Alternative von Hand: Kopiere `custom_components/better_thermostat` aus der [neuesten Version auf GitHub](https://github.com/KartoffelToby/better_thermostat/releases/latest) in den Ordner `config/custom_components/` deiner Home-Assistant-Installation.)*
3. **Starte Home Assistant** nach dem Herunterladen **neu**, damit die Integration sauber geladen wird.

## 3) Den ersten Raum mit sicheren Startwerten anlegen

Öffne **Einstellungen → Geräte & Dienste → Integrationen → Integration hinzufügen** und suche nach **Better Thermostat**, oder klicke hier:

<a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=better_thermostat" target="_blank"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Einrichtung von Better Thermostat starten"/></a>

Im ersten Dialog wählst du zwischen **`Einfach (empfohlen)`** und **`Erweitert`**.

- **`Einfach`** besteht aus einem Formular: Name, Thermostate, Raumtemperatursensor, optionales Klimagerät, optionale Sensoren, `Raumtyp` und `Raumgröße`. Better Thermostat wählt Kalibrierung, Toleranz, Wartezeiten und Sommerabschaltung nach deinen Antworten und danach, was jedes Thermostat kann. Ein Bestätigungsschritt zeigt das Ergebnis. Nimm `Einfach`, wenn du unsicher bist. Im Abschnitt [Einfache Einrichtung](/de/setup/configuration-walkthrough/#easy-setup) steht jeder Wert, den `Einfach` wählt.
- **`Erweitert`** fragt jede Einstellung auf zwei Seiten ab, wie unten beschrieben.

Nach einer Einrichtung mit `Einfach` kannst du jeden Wert ändern: Klicke beim Raum auf **Konfigurieren**. In beiden Varianten beginnt ein neuer Raum mit dem Außensensor und der Wetter-Entität, die deine vorhandenen Räume mit Better Thermostat verwenden.

Die Einrichtung mit `Erweitert` hat **zwei Seiten** (ausführlich im [Rundgang durch den Einrichtungsdialog](/de/setup/configuration-walkthrough/), oder probiere den [Interaktiven Konfigurator](/de/setup/configurator/) aus):

### Seite 1: Raum, Sensoren und Komfortband

1. Wähle **deine Heizkörperthermostate** und deinen **Raumtemperatursensor** aus (dazu bei Bedarf Entitäten für Fenster, Tür, Außentemperatur/Wetter oder Kühlung).
2. **Stelle `Toleranz` auf `0,3 °C` (oder `~0,5 °F`, wenn Home Assistant Fahrenheit verwendet)** *(wichtig: `Toleranz` verwendet die Temperatureinheit, die in Home Assistant eingestellt ist, und beginnt bei `0,0`. Damit reagiert Better Thermostat auf jeden kleinen Abfall von `0,1 °C` / `0,2 °F` und bewegt den Ventilmotor öfter. `0,3 °C` / `~0,5 °F` sorgen in Räumen mit Heizkörpern für ruhigen, batterieschonenden Komfort, bei Fußbodenheizung sind es `0,5 °C` / `~0,9 °F`)*.
3. Hast du unter **Fenstersensor(en)** etwas ausgewählt, stelle beide Wartezeiten, für Öffnen und Schließen, auf **`120`–`180` Sekunden** (2–3 Minuten). So löst eine kurz geöffnete Balkontür keine Ventilfahrt aus, und kalte Luft am Fenster kann sich vermischen, bevor wieder geheizt wird.
4. Hast du einen **Außensensor** oder eine **Wetter-Entität** hinzugefügt, stelle die Schwelle für die Abschaltung auf **`16`–`17 °C` (oder `~61`–`63 °F`)**. Auch sie verwendet die Temperatureinheit von Home Assistant. *(Better Thermostat glättet die Außentemperatur über 24 Stunden mit den kühlen Nächten. Mit dem Standard `20 °C` / `68 °F` bleibt das Heizen deshalb auch an warmen Frühlingstagen aktiv!)*

### Seite 2: Wie Better Thermostat jedes TRV ansteuert

Für jedes TRV im Raum wählst du zwei Dinge (mit Zahlenbeispielen erklärt unter [Kalibrierungstypen & Algorithmen](/de/calibration_algorithms/)):

- **`Kalibrierungstyp`** *(der Weg, auf dem Better Thermostat die Hardware anspricht)*:
  - Nimm **`Direkte Ventilsteuerung`**, wenn sie für dein TRV angeboten wird (z. B. Sonoff TRVZB, Shelly BLU TRV, Eurotronic Spirit). Sie ist am genauesten.
  - Bleib sonst bei **`Versatzbasiert`** (falls angeboten), **außer** dein Heizkörper sitzt hinter schweren Vorhängen oder Möbeln oder die Firmware deines TRV begrenzt den Versatz auf einen sehr kleinen Bereich (etwa `±2,5 °C` oder `±5 °C`). Dann nimm **`Zieltemperaturbasiert`**.
- **`Kalibrierungsmodus`** *(der Regelalgorithmus)*:
  - Bleib bei **`KI zeitbasiert (Standard)`** (lernt in einigen Heizzyklen, wie schnell dein Raum warm wird) **oder** nimm **`TPI-Regler`** (gleichmäßige proportionale Regelung ohne Lernphase, schwingt kaum über).
- Lass **`Überhitzung verhindern?`** eingeschaltet (**Ein**).
- Schalte die Option für **HomematicIP** *nur* ein, wenn dein TRV ein HomematicIP-Gerät ist (nicht dringende Schreibvorgänge gehen dann nur alle 10 Minuten über Funk hinaus, damit das Limit von 1 % Sendezeit auf 868 MHz eingehalten wird).

## 4) Auf dein Dashboard bringen

Better Thermostat legt eine gewöhnliche Home-Assistant-Entität `climate.<room_name>` an. Sie funktioniert deshalb sofort mit:

- den eingebauten Karten **Thermostat** und **Kachel** von Home Assistant
- Sprachassistenten (**Assist**, **Google Home**, **Amazon Alexa**, **Apple HomeKit**)
- der optionalen **[Better Thermostat UI Card](https://github.com/KartoffelToby/better-thermostat-ui-card)** (in HACS unter *Frontend*). Sie zeigt Fensterstatus, Sommermodus, Luftfeuchtigkeit und den Heiz- oder Kühlzustand direkt am Regler.

:::note[Du nutzt Better Thermostat UI Card v3.0 oder neuer in YAML?]
Version 3.0 hat die Karte in zwei eigene Elemente aufgeteilt. Verwende `type: custom:better-thermostat-normal-climate-card` (großer Regler) oder `type: custom:better-thermostat-mini-climate-card` (kompakte Zeile) statt des alten `custom:better-thermostat-ui-card`.
:::

## 5) Die goldene Regel befolgen und 24–48 Stunden Zeit geben

1. **Steuere ab jetzt nur noch Better Thermostat:** Nimm die Karten der einzelnen TRVs aus deinem Haupt-Dashboard und richte alle Zeitpläne, Automationen und Sprachassistenten ausschließlich auf `climate.<your_better_thermostat>`. (Drehst du von Hand am Knopf des TRV, wird das weiterhin automatisch übernommen!)
2. **Ergänze einen Zeitplan, wenn du Tag- und Nachttemperaturen automatisch wechseln willst:** Better Thermostat hat keinen eingebauten Zeitplan. Importiere mit einem Klick den offiziellen **[Blueprint Weekly Heating Schedule](/de/setup/automation-blueprints/)** (aktiviere vorher in den Optionen von Better Thermostat unter **Aktivierte Presets** die Presets `Komfort` und `Schlafen`).
3. **Gib ihm ein paar Heizzyklen Zeit:** Selbstlernende Modi wie `KI zeitbasiert (Standard)` verfeinern nach jedem abgeschlossenen Heizzyklus ihre Schätzung, wie schnell dein Raum warm wird. Beurteile sie also nach mehreren Tagen im Alltag und nicht nach dem ersten Aufheizen. Denk auch daran, dass Better Thermostat zwischen routinemäßigen Funkbefehlen **30 Sekunden** Abstand lässt (bei HomematicIP **10 Minuten**), um die Batterien deiner TRVs zu schonen. Eine kleine Verzögerung, bis sich das Ventil bewegt, ist also normal!
