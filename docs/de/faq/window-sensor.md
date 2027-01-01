---
englishVersion: "2ce86b1a49bd"
title: Fenstersensor
description: Wie Better Thermostat den Fenstersensor auswertet und wie die Wartezeiten beim Öffnen und Schließen wirken.
slug: de/faq/window-sensor
---

Meldet der konfigurierte Fenstersensor **offen**, schaltet Better Thermostat die Heizung
aus. Meldet er **geschlossen**, läuft die Heizung weiter. Ein Heizkörperthermostat
(TRV), das sich nicht ausschalten lässt, bekommt stattdessen seine Mindesttemperatur.

Ist ein Fenster- oder Türsensor konfiguriert, schaltet Better Thermostat beim
Start die Fenstererkennung ab, die im TRV eingebaut ist. Ohne einen solchen Sensor
bleibt die Fenstererkennung des TRV so, wie du sie eingestellt hast.

Ältere Versionen haben diese Erkennung immer abgeschaltet, ob ein Sensor
konfiguriert war oder nicht, und nach einem Update bleibt sie aus. Willst du sie
ohne Fenster- oder Türsensor nutzen, schalte sie am TRV einmal wieder ein.

## Das Soll ändern, während das Fenster offen ist

Eine Solltemperatur, die du bei offenem Fenster in Home Assistant einstellst, bleibt
erhalten. Auch eine Drehung am Knopf bleibt erhalten, wenn Better Thermostat dieses TRV
wegen des Fensters auf seiner Mindesttemperatur hält. Ein TRV, das es wegen des Fensters
ausschaltet, übernimmt vom Knopf kein Soll, wie die Liste unten erklärt. Die Heizung
bleibt pausiert. Sobald das Fenster geschlossen ist, heizt der Raum auf das gemerkte
Soll, außer die Drehung hat den Raum ausgeschaltet.

- Manche TRVs hält Better Thermostat wegen des Fensters auf ihrer
  Mindesttemperatur, weil sie keinen „Aus“-Modus haben oder weil
  **Mindesttemperatur statt „Aus“ verwenden** eingeschaltet ist. Ein solches TRV
  wird nach der Drehung sofort auf das Minimum zurückgestellt. Ist die Option
  eingeschaltet, schaltet eine Drehung auf das Minimum den Raum aus und eine
  Drehung nach oben schaltet ihn ein, genau wie bei geschlossenem Fenster.
- Ein TRV, das Better Thermostat wegen des Fensters ausschaltet, übernimmt vom
  Knopf kein Soll: Better Thermostat ignoriert, was ein TRV meldet, solange es aus
  ist. Stelle die Solltemperatur stattdessen in Home Assistant ein.

## Zustände des Sensors

Better Thermostat erwartet einen Binärsensor:

- `on`, `true`, `open`: Fenster offen.
- `off`, `false`, `closed`: Fenster geschlossen.
- `unknown` und `unavailable` gelten als **geschlossen**, damit weiter geheizt
  wird: Fenster sind meistens zu, und ein ausgefallener Sensor (zum Beispiel mit
  leerer Batterie) darf das Heizen nicht stoppen. Die Frostschutzgrenze gilt
  weiterhin, und der Ausfall wird trotzdem gemeldet. Ein Sensor, den es in Home
  Assistant nicht mehr gibt (im Entitäts-Register deaktiviert, gelöscht
  oder umbenannt), gilt ebenso als geschlossen.

Jeder andere Zustand löst eine Reparaturmeldung aus. Bringe die Entität auf einen der
oben genannten Werte, zum Beispiel mit einem
[Gruppen-Helfer](https://www.home-assistant.io/integrations/group/) oder einem
[Template-Binärsensor](https://www.home-assistant.io/integrations/template/).

## Die Wartezeiten beim Öffnen und Schließen

Zwei Optionen entprellen den Sensor:

- **„Wartezeit, bevor das Thermostat bei geöffnetem Fenster abgeschaltet wird.“**
- **„Wartezeit, bevor das Thermostat bei geschlossenem Fenster angeschaltet wird.“**

Ein neuer Zustand wirkt erst, wenn er die ganze Wartezeit über bestanden hat. Ein
Fenster, das innerhalb der Wartezeit beim Öffnen wieder geschlossen (oder innerhalb der
Wartezeit beim Schließen wieder geöffnet) wird, ändert nichts. Kurze Wechsel, etwa eine
zuschlagende Tür oder ein nur kurz geöffnetes Fenster, werden so herausgefiltert.

- Bei einer Wartezeit von `0` wirkt die Änderung sofort mit dem Ereignis.
- Solange die Wartezeit läuft, zeigt die Anzeige weiter den vorherigen, bestätigten
  Zustand des Fensters.
- Speicherst du die Optionen, lädt Better Thermostat neu. Eine laufende Wartezeit
  wird verworfen, und der Zustand, den der Sensor in diesem Moment meldet, gilt
  sofort.
- Öffnest oder schließt du ein Fenster, während Better Thermostat noch startet, wird
  das nach dem Start übernommen, und die Wartezeiten gelten wie bei jeder anderen
  Änderung. Für einen Türsensor gilt dasselbe.

## Wann ein Raum fertig gelüftet ist

Der größte Teil der Feuchtigkeit entweicht in den ersten Minuten. Danach kühlt ein
offenes Fenster vor allem die Wände aus. Der Sensor **Lüften** sagt, wann dieser Punkt
erreicht ist: Er zeigt `airing`, sobald das Fenster geöffnet wird, und `finished`,
sobald eine der folgenden drei Bedingungen erfüllt ist. Geprüft wird in dieser
Reihenfolge:

| `reason` | Warum der Raum fertig gelüftet ist |
| --- | --- |
| `temperature_drop` | Der Raum ist um die von dir eingestellte **Abkühlung beim Lüften** kälter als beim Öffnen, standardmäßig um 4 K. |
| `humidity` | Die Feuchtigkeit ist draußen: Der Wasserdampf in der Luft ist seit seinem höchsten Wert bei diesem Lüften um mindestens 1 g/m³ gesunken, und höchstens ein Fünftel davon entfiel auf die letzten 8 Minuten. |
| `time` | Die Luftfeuchtigkeit gibt keinen Aufschluss, und die zum Wetter passende Zeit ist um: 10 Minuten bei 0 °C Außentemperatur oder kälter, 30 Minuten bei 15 °C oder wärmer, dazwischen anteilig. Ohne Außentemperatur sind es 20 Minuten. |

Für den Grund `humidity` braucht es einen Luftfeuchtigkeitssensor in den
Einstellungen des Thermostats. Better Thermostat berechnet den Wasserdampf aus
Luftfeuchtigkeit und Raumtemperatur, denn die relative Luftfeuchtigkeit ändert sich
kaum, wenn ein Raum gleichzeitig abkühlt und trocknet. Die Luftfeuchtigkeit zählt,
sobald der Sensor seit dem Öffnen des Fensters etwas gemeldet hat; es genügt, wenn er
den alten Wert wiederholt. Ohne Luftfeuchtigkeitssensor, mit einem, der stumm
bleibt, oder bei einem Rückgang unter 1 g/m³ entscheidet die Zeit.

- Der Sensor folgt dem Fensterkontakt sofort. Die Wartezeiten beim Öffnen und
  Schließen halten ein gemeldetes Öffnen oder Schließen nicht zurück, der Schalter
  **Fenstererkennung** ändert daran nichts, und ein Türsensor startet kein Lüften.
- Fällt ein Fensterkontakt aus (`unavailable`, `unknown` oder entfernt), endet das
  Lüften erst, wenn auch die Heizung das Fenster für geschlossen hält. Die Wartezeit
  beim Schließen überbrückt also einen kurzen Ausfall. Beträgt sie `0` oder ist die
  Fenstererkennung aus, beendet jeder Ausfall das Lüften sofort. Meldet sich der
  Kontakt als offen zurück, beginnt ein neues Lüften, und es kann eine zweite
  Nachricht folgen.
- Ein Raum ist nur dann fertig gelüftet, wenn Better Thermostat ihn bei
  geschlossenem Fenster heizen würde. Ist das Thermostat aus oder der Sommermodus
  aktiv, bleibt der Sensor auf `airing`, denn dann kostet das offene Fenster keine
  Wärme.
- Ein Fenster, das erneut geöffnet wird, startet ein neues Lüften.
- Auch ein Neustart von Home Assistant oder ein Neuladen des Thermostats bei offenem
  Fenster startet ein neues Lüften. Es kann also eine zweite Nachricht folgen.
- Der Sensor ändert nichts an der Heizung. Was ein offenes Fenster mit ihr macht,
  steht weiter oben.

Willst du eine Nachricht aufs Handy bekommen, importiere den Blueprint
[Airing finished message](/de/setup/automation-blueprints/#10--airing-finished-message)
oder verwende den Auslöser `better_thermostat.airing_finished` in einer eigenen
Automation.

Better Thermostat rät dir nicht, wann du ein Fenster öffnen sollst. Es bewertet die
Luftfeuchtigkeit im Raum nicht, vergleicht sie nicht mit der Luft draußen und weiß
nichts über Schimmel. Es sagt nur, wann du ein Fenster, das schon offen ist und schon
die Heizung stoppt, wieder schließen kannst.

## Die Fenstererkennung ausschalten

Jedes Gerät mit Fenster- oder Türsensor hat einen Schalter **Fenstererkennung** im
Abschnitt *Konfiguration* seiner Geräteseite. Er ist standardmäßig an, und die
Abschnitte oben beschreiben, was er dann bewirkt.

Ist er aus, beeinflussen Fenster- und Türsensoren die Heizung nicht mehr:

- Die Heizung läuft sofort weiter, auch wenn ein Fenster offen ist. Eine noch
  laufende Wartezeit beim Schließen wird ebenfalls verworfen. Ein Fenster, das du
  gerade geschlossen hast, hält die Heizung also nicht länger auf.
- Die Attribute `window_open` und `door_open` des Thermostats zeigen weiterhin, was
  die Sensoren melden, und die Geräteauslöser für ein geöffnetes oder geschlossenes
  Fenster lösen weiterhin aus. Solange der Schalter aus ist, gelten die Wartezeiten
  für sie nicht.
- Für das Lernen zählt ein offenes Fenster weiterhin: Aus einem Heizzyklus bei
  offenem Fenster lernt Better Thermostat keine Heizleistung, und solange das Fenster
  offen ist, lernt es auch keinen Wärmeverlust.
- Das Thermostat zeigt die Einstellung in seinem Attribut `window_detection`.

Schaltest du ihn wieder ein, während ein Fenster offen ist, gilt das Fenster als
gerade geöffnet: Die Heizung stoppt, sobald die Wartezeit beim Öffnen abgelaufen ist,
wie bei jedem anderen Öffnen. Beträgt diese Wartezeit `0`, stoppt sie sofort.

Der Schalter behält seinen Zustand über Neustarts hinweg. Bleibt er versehentlich aus,
etwa weil eine Automation ihn nie wieder einschaltet, siehst du das am Thermostat als
`window_detection: false`.

### Die Temperatur absenken statt auszuschalten

Manche TRVs leeren ihre Batterie, wenn sie oft aus- und eingeschaltet werden. Willst
du sie bei offenem Fenster eingeschaltet auf der Eco-Temperatur halten, schalte die
**Fenstererkennung** aus und lass eine Automation das Preset Eco setzen. Die
Automation speichert den Zustand des Thermostats, wenn das Fenster geöffnet wird, und
stellt ihn wieder her, wenn es geschlossen wird. So kehrt das vorherige Preset zurück.
Die Zeilen mit `for:` ersetzen die Wartezeiten beim Öffnen und Schließen.

:::note[Auf Deutsch heißen die IDs anders]
Home Assistant bildet neue Entitäts-IDs aus den Namen in deiner Systemsprache. In einem deutschen Home Assistant heißt `switch.living_room_window_detection` deshalb zum Beispiel `switch.wohnzimmer_fenstererkennung`. Die Beispiele hier verwenden englische IDs. Deine eigenen stehen auf der Geräteseite.
:::

```yaml
automation:
  - alias: "Wohnzimmer: Eco bei offenem Fenster"
    mode: restart
    triggers:
      - trigger: state
        entity_id: binary_sensor.living_room_window
        to: "on"
        for: "00:00:30"
        id: opened
      - trigger: state
        entity_id: binary_sensor.living_room_window
        to: "off"
        for: "00:00:30"
        id: closed
    actions:
      - choose:
          - conditions:
              - condition: trigger
                id: opened
            sequence:
              - action: scene.create
                data:
                  scene_id: living_room_before_airing
                  snapshot_entities:
                    - climate.living_room
              - action: climate.set_preset_mode
                target:
                  entity_id: climate.living_room
                data:
                  preset_mode: eco
          - conditions:
              - condition: trigger
                id: closed
            sequence:
              - action: scene.turn_on
                target:
                  entity_id: scene.living_room_before_airing
```

Das Preset Eco muss unter **Aktivierte Presets** ausgewählt sein.

### Ein Button, der sofort weiterheizt

Hast du das Fenster geschlossen und willst die Wartezeit beim Schließen nicht
abwarten, hilft ein Skript, das die **Fenstererkennung** aus- und wieder einschaltet.
Danach läuft die Heizung sofort weiter. Das Ausschalten verwirft die laufende
Wartezeit. Beim Einschalten gilt das Fenster als geschlossen, und die Erkennung
bleibt für das nächste Öffnen an.

```yaml
script:
  living_room_resume_heating:
    alias: "Wohnzimmer: jetzt weiterheizen"
    sequence:
      - action: switch.turn_off
        target:
          entity_id: switch.living_room_window_detection
      - action: switch.turn_on
        target:
          entity_id: switch.living_room_window_detection
```

Füge das Skript einem Dashboard als Button hinzu.

### Einen defekten Fenstersensor ignorieren

Hängt ein Fenstersensor auf *offen* fest oder meldet er offen, obwohl das Fenster
geschlossen ist, schalte die **Fenstererkennung** aus, bis der Sensor repariert ist.
Der Schalter lässt sich im Dashboard neben das Thermostat legen. Damit er nicht
dauerhaft aus bleibt, kann eine Automation ihn nach einer Weile wieder einschalten:

```yaml
automation:
  - alias: "Wohnzimmer: Fenstererkennung nach zwei Stunden wieder an"
    triggers:
      - trigger: state
        entity_id: switch.living_room_window_detection
        to: "off"
        for: "02:00:00"
    actions:
      - action: switch.turn_on
        target:
          entity_id: switch.living_room_window_detection
```
