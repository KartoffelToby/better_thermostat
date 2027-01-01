---
englishVersion: "2c110839d4f7"
title: Zustände des Türsensors
description: Was die Reparaturmeldung „ungültiger Türsensor-Zustand“ bedeutet und wie du das Problem behebst.
slug: de/faq/door-sensor
---

Better Thermostat erwartet, dass sich der konfigurierte Türsensor wie ein
Binärsensor verhält:

- `on`, `true` oder `open`: Die Tür ist offen, die Heizung pausiert.
- `off`, `false` oder `closed`: Die Tür ist geschlossen, die Heizung läuft weiter.
- `unknown` oder `unavailable`: gilt als **geschlossen**, damit weiter geheizt wird.
  Türen sind meistens zu, und ein ausgefallener Sensor (zum Beispiel mit leerer
  Batterie) darf das Heizen nicht stoppen. Der Ausfall wird trotzdem gemeldet. Ein
  Sensor, den es in Home Assistant nicht mehr gibt (im Entitäts-Register
  deaktiviert, gelöscht oder umbenannt), gilt ebenso als geschlossen.

Meldet der Sensor etwas anderes, zeigt Better Thermostat eine Reparaturmeldung
**ungültiger Türsensor-Zustand** und ignoriert die Zustandsänderung.

## Häufige Ursachen

- Die konfigurierte Entität ist kein Binärsensor, sondern zum Beispiel ein
  numerischer Sensor, ein Eingabe-Helfer mit eigenen Werten oder ein Template, das
  etwas anderes als `on`/`off` liefert.
- Ein Gruppen-Helfer fasst Entitäten zusammen, die keine Binärsensoren sind.

## So behebst du es

1. Sieh dir den tatsächlichen Zustand des Sensors unter **Entwicklerwerkzeuge → Zustände** an.
2. Verwende einen `binary_sensor` (Geräteklasse `door`/`opening`) oder fasse mehrere Türkontakte in einem Helfer vom Typ **Binärsensor-Gruppe** zusammen, unter **Einstellungen → Geräte & Dienste → Helfer → + Helfer erstellen → Gruppe → Binärsensor-Gruppe** *(lass „Alle Entitäten“ aus)*. In YAML sieht das so aus:

   ```yaml
   binary_sensor:
     - platform: group
       name: "Flurtüren"
       device_class: door
       all: false
       entities:
         - binary_sensor.frontdoor_contact
         - binary_sensor.balcony_contact
   ```

3. Baust du dir mit einem Template einen eigenen Sensor, achte darauf, dass er immer
   nur `on` oder `off` ausgibt.

## Tür- und Fenstersensoren sind unabhängig

Türen konfigurierst du getrennt von Fenstern und mit eigenen Wartezeiten, einer für das
Schließen und einer für das Öffnen:
**Wartezeit, bevor das Thermostat bei geöffneter Tür abgeschaltet wird.** Eine Flurtür,
die oft und nur kurz geöffnet wird, bekommt beim Öffnen meist eine längere Wartezeit als
ein Fenster. So unterbricht kurzes Durchgehen das Heizen nicht.

Beide Kontakte stoppen das Heizen nach denselben Regeln, und sie wirken zusammen: Die
Heizung läuft erst weiter, wenn *jeder* konfigurierte Kontakt geschlossen meldet. Wie
es bei Fenstern aussieht, steht unter [Fenstersensor](/de/faq/window-sensor).

Der Schalter **Fenstererkennung** gilt auch für Türen: Ist er aus, beeinflussen weder
Fenster- noch Türsensor die Heizung. Siehe
[Die Fenstererkennung ausschalten](/de/faq/window-sensor/#turning-window-detection-off).
