---
englishVersion: "3807ff5ad371"
title: Sommermodus
description: Wie Better Thermostat anhand der Außentemperatur entscheidet, ob ein Raum heizt, warum ein Sensor in der Sonne die Heizung ausgeschaltet halten kann und wie du die Entscheidung prüfst.
---

Mit einem Außensensor oder einer Wetter-Entität und einer Außentemperatur-Schwelle schaltet
Better Thermostat die Thermostate aus, wenn es draußen warm ist. Das ist der Sommermodus. Die
Thermostate bleiben aus, bis die Außentemperatur wieder gesunken ist, auch wenn du die
Better-Thermostat-Entität von Hand auf Heizen stellst: Die Entität behält ihren Modus, und ihre
Thermostate folgen der Entscheidung nach der Außentemperatur.

## Mit einem Außensensor

Better Thermostat vergleicht nicht den aktuellen Messwert des Sensors mit der Schwelle. Es
verwendet eine gedämpfte Außentemperatur, wie es auch Zentralheizungsregler tun: Ältere
Messwerte verblassen exponentiell mit einer Zeitkonstante von 24 Stunden.

- **Jeder Messwert zählt so lange, wie er aktuell war.** Ein Sensor meldet sich, wenn sich sein
  Wert ändert. Er sendet also viele Messwerte, während sich die Temperatur bewegt, und wenige,
  während sie gleich bleibt. Ein Messwert, der nachts sechs Stunden galt, wiegt sechs Stunden.
  Fünfzig Messwerte in einer sonnigen Viertelstunde wiegen eine Viertelstunde.
- **Eine Änderung zeigt sich erst mit der Zeit.** Nach einem Tag mit gleichmäßig warmem Wetter
  hat die gedämpfte Temperatur etwa zwei Drittel des Wegs dorthin zurückgelegt, nach zwei Tagen
  etwa 86 %. Vier warme Stunden bewegen sie um etwa 15 % in Richtung des warmen Messwerts.
- **Sie wird aus dem Verlauf gefüllt, sobald eine Prüfung den Sensor zum ersten Mal findet.** Das
  ist beim Start der Fall, oder später, falls der Sensor dann nicht verfügbar ist. Bis er sich
  meldet, heizt der Raum. Die Prüfung schickt die letzten drei Tage aus dem aufgezeichneten
  Verlauf des Sensors durch die Dämpfung. Gibt es keinen Verlauf, zum Beispiel direkt nach dem
  Hinzufügen eines neuen Sensors oder bei deaktiviertem Recorder, beginnt sie beim aktuellen
  Messwert und baut sich von dort auf.

### Wohin mit dem Sensor

Die gedämpfte Temperatur kann Sonne auf dem Sensor nicht von warmer Luft unterscheiden. Ein Sensor
in der prallen Sonne zeigt auch an einem kühlen Herbsttag leicht 30 °C oder mehr. Die Mittelung
gewichtet diese Stunden zwar richtig, zählt sie aber trotzdem als warm. Bringe den Sensor im
Schatten an, am besten an einer Nordwand, mit etwas Abstand zur Wand und vor Regen geschützt. Lässt
sich die Sonne nicht vermeiden, verwende stattdessen eine Wetter-Entität. Auch eine höhere Schwelle
hilft, aber sie gilt dann ebenso an bewölkten Tagen: Die Heizung bleibt im Frühjahr länger an.

## Mit einer Wetter-Entität

Ohne Außensensor verwendet Better Thermostat zwei Werte aus der Wetter-Entität. Der Raum heizt,
solange einer von beiden unter der Schwelle liegt:

- **Die gedämpfte aktuelle Temperatur.** Die aktuelle Temperatur der Entität durchläuft dieselbe
  Dämpfung wie die Messwerte eines Außensensors. Bei der ersten Prüfung wird sie aus dem
  aufgezeichneten Verlauf gefüllt, sofern der Recorder einen hat. Ein kalter Messwert in der Nacht
  oder ein warmer Nachmittag bewegt sie deshalb nur wenig. Eine große oder anhaltende Änderung oder
  ein Wert, der schon nahe an der Schwelle liegt, kann die Heizung trotzdem umschalten.
- **Die Vorhersage für ungefähr die nächsten zwei Tage.** Eine tägliche Vorhersage liefert für jeden
  Tag Höchst- und Tiefstwert; ihr Mittel steht für den Tag. Stündliche und halbtägliche Vorhersagen
  werden so gemittelt, wie sie kommen.

Der erste Wert lässt ein kaltes Gebäude heizen, obwohl warme Tage vorhergesagt sind. Der zweite
startet die Heizung früh, wenn eine Kältewelle kommt. Beide stehen für ganze Tage samt Nacht und
liegen deshalb deutlich unter dem Höchstwert am Nachmittag: Ein Maitag mit vorhergesagten 24 °C am Tag
und 9 °C in der Nacht zählt als 16,5 °C. Denke beim Wählen der Schwelle in Tagesmitteln. Better
Thermostat prüft einmal pro Stunde. Liefert die Wetter-Entität drei Stunden lang keine Vorhersage,
heizt der Raum, bis wieder eine kommt.

Ist beides konfiguriert, entscheidet der Außensensor, und die Wetter-Entität wird ignoriert.

## Ausschalten und wieder einschalten

Der Sommermodus beginnt, sobald die Außentemperatur die Schwelle erreicht. Er endet, sobald die
Temperatur 1 °C (1,8 °F) unter die Schwelle gefallen ist. Bei einer Schwelle von 18 °C gehen die
Thermostate bei 18 °C aus und bei 17 °C wieder an. Pendelt die Außentemperatur um die Schwelle,
schalten die Thermostate also nicht ständig ein und aus.

## Die Schwelle ändern

Du stellst die Schwelle in den Einstellungen des Geräts ein oder auf der Geräteseite über die Zahl
**Außentemperatur-Schwelle**. Beide Stellen zeigen denselben Wert: Änderst du ihn an der einen,
erscheint er auch an der anderen. Eine neue Schwelle gilt sofort und ohne Neustart des Geräts: Better
Thermostat vergleicht die Außentemperatur gleich mit dem neuen Wert. Willst du eine Schwelle für
mehrere Räume verwenden, lass eine Automation die Zahl jedes Geräts setzen, zum Beispiel aus einem
`input_number`-Helfer:

:::note[Auf Deutsch heißen die IDs anders]
Home Assistant bildet neue Entitäts-IDs aus den Namen in deiner Systemsprache. In einem deutschen Home Assistant heißt `number.living_room_outdoor_temperature_threshold` deshalb zum Beispiel `number.wohnzimmer_aussentemperatur_schwelle`. Die Beispiele hier verwenden englische IDs. Deine eigenen stehen auf der Geräteseite.
:::

```yaml
triggers:
  - trigger: state
    entity_id: input_number.outdoor_threshold
actions:
  - action: number.set_value
    target:
      entity_id:
        - number.living_room_outdoor_temperature_threshold
        - number.bedroom_outdoor_temperature_threshold
    data:
      value: "{{ states('input_number.outdoor_threshold') }}"
```

## Die Entscheidung prüfen

- **Das Attribut `call_for_heat`.** Öffne **Entwicklerwerkzeuge → Zustände** und wähle die
  Climate-Entität von Better Thermostat, nicht eines ihrer Thermostate. `call_for_heat: false`
  bedeutet, dass der Sommermodus aktiv ist.
- **Das Logbuch.** Better Thermostat schreibt „ausgeschaltet, da die Außentemperatur zu hoch ist“,
  wenn der Sommermodus beginnt, und „Heizen fortgesetzt, da die Außentemperatur gesunken ist“, wenn
  er endet.
- **Die heruntergeladenen Diagnosedaten.** Der Abschnitt `summer_mode` enthält die gedämpfte
  Temperatur des Außensensors und der Wetter-Entität, das Mittel der Vorhersage, den letzten Messwert
  von beiden samt Zeitpunkt, die Schwelle, an der der Raum gemessen wird, und ob der aufgezeichnete
  Verlauf gelesen wurde. Hänge die Datei an, wenn du ein Problem mit dem Sommermodus meldest.
- **Das Debug-Protokoll.** Ist die Debug-Protokollierung aktiviert, protokolliert jede Prüfung die
  gedämpfte Außentemperatur und die Temperatur, unter der der Raum heizt.

Ist der Sommermodus aktiv, obwohl es sich kalt anfühlt, sieh dir den Verlauf des Sensors für die
letzten zwei Tage an. Hohe Spitzen um die Mittagszeit deuten auf einen Sensor in der Sonne hin.
