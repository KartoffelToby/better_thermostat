---
englishVersion: "822950ab7e13"
title: Anwesenheit
description: Wie Better Thermostat einen Raum absenkt, solange niemand da ist, was die Einstellung zurückbringt und wie es lernt, wann der Raum wieder warm werden soll.
---

Sag einem Thermostat, wer im Raum wohnt, und es hält das Preset **Abwesend**, solange niemand da ist. Kommt jemand zurück, gilt wieder das Preset oder das Soll von vorher. Wenn du willst, lernt das Thermostat auch, wann du normalerweise zurückkommst, und hat den Raum bis dahin warm.

Ohne eine Quelle für die Anwesenheit ändert sich nichts: Das Thermostat hat dann keine Entitäten zur Anwesenheit und verhält sich wie vorher.

## Die Quellen auswählen

Öffne **Einstellungen → Geräte & Dienste → Better Thermostat → Konfigurieren**. Die einfache Einrichtung bietet dieselben zwei Felder unter **Optionale Sensoren** an, mit den voreingestellten Wartezeiten.

| Feld | Nimmt an | Jemand ist da, solange der Zustand so lautet |
| --- | --- | --- |
| **Personen** | `person`, `device_tracker`, `input_boolean` | `home`, bei einem `input_boolean` `on` |
| **Präsenzsensoren** | `binary_sensor`, zum Beispiel Bewegungs- oder Präsenzsensoren dieses Raums | `on` |

Beide Felder nehmen mehrere Entitäten an, und eine davon genügt. Jede andere Zone als Zuhause zählt als fort. Sobald du eine Quelle speicherst, wird das Preset Abwesend aktiviert. Seine Temperatur stellst du mit dem Zahlenwert `Abwesend` auf der Geräteseite ein (siehe [Presets](/de/setup/presets/#changing-a-preset-temperature)).

**Ein Schalter für Gäste.** Erstelle einen Schalter-Helfer (`input_boolean`) und füge ihn zu den Personen hinzu. Solange er an ist, gilt das Haus als bewohnt, egal wer gegangen ist.

**Eine Quelle, die ausfällt, kühlt keinen Raum aus.** Vor einer Abwesenheit zählt eine Quelle, die `unknown` oder `unavailable` ist, als anwesend. Die Wartezeit beginnt neu, sobald sie wieder antwortet. Während einer Abwesenheit behält sie ihre letzte Antwort. Ein Tracker, der ausfällt, heizt also auch kein leeres Haus.

## Wann ein Raum als abwesend gilt

Ein Raum gilt als abwesend, solange kein Präsenzsensor jemanden erkennt und einer dieser Fälle zutrifft:

- Alle Personen sind so lange fort, wie die Wartezeit für Personen vorgibt, standardmäßig 10 Minuten. Im Formular heißt sie *Wartezeit, bevor der Raum als abwesend gilt, wenn alle gegangen sind*. Hat der Raum auch Präsenzsensoren, muss zusätzlich die Wartezeit für den Raum seit der letzten Erkennung abgelaufen sein.
- Der Raum ist so lange leer, wie die Wartezeit für den Raum vorgibt, standardmäßig 30 Minuten. Im Formular heißt sie *Wartezeit, bevor ein leerer Raum als abwesend gilt*. Die Zeit zählt ab der letzten Erkennung oder ab der letzten Rückkehr einer Person, je nachdem, was später war.

Kommt eine Person zurück, endet die Abwesenheit sofort. Dasselbe gilt, wenn ein Sensor jemanden erkennt.

**Nur mit Personen** folgt der Raum dem Zuhause. **Nur mit Präsenzsensoren** folgt er dem Raum selbst. Mit **beiden** Feldern gilt:

- Ein Raum, den niemand nutzt, wird abgesenkt, auch wenn jemand zu Hause ist.
- Wer nach Hause kommt, findet einen Raum vor, der mindestens für die Wartezeit des Raums aufheizt, noch bevor ein Sensor die Person gesehen hat.
- Ein Gast im Raum hält ihn warm, während alle Personen fort sind. Ein einfacher Bewegungsmelder fällt zwischen zwei Bewegungen auf „frei“ zurück, und die Wartezeit für den Raum überbrückt das.

## Was Vorrang hat

Solange der Raum als abwesend gilt, zeigt das Thermostat das Preset Abwesend. Es hält den niedrigeren von zwei Werten: die Temperatur von Abwesend oder das Soll, zu dem der Raum zurückkehrt. Eine Abwesenheit heizt also nie mehr als vorher. Mit einem Klimagerät gilt der höhere der beiden Sollwerte zum Kühlen.

| Währenddessen | Was passiert |
| --- | --- |
| Eine Automation, ein Zeitplan oder ein von einer Automation gestartetes Skript wählt ein Preset oder ein Soll | Der Raum bleibt abgesenkt. Er kehrt zu dieser Einstellung zurück. |
| Eine Automation wählt Abwesend oder Boost | Nichts. |
| Du wählst ein Preset oder ein Soll, in einem Dashboard oder in der Home-Assistant-App | Es gilt sofort und bleibt, bis sich die Anwesenheit das nächste Mal ändert. Die Rückkehr lässt es unverändert, und Automationen ändern in der Zwischenzeit nichts. |
| Du drehst an einem Heizkörperthermostat (TRV) | Dasselbe wie bei einem Soll, das du auswählst. |
| Jemand ändert den Modus | Die Änderung gilt, wie zu jeder anderen Zeit. Die Abwesenheit schaltet die Heizung nie ein oder aus. |
| Ein Fenster geht auf, die Ventilwartung läuft, die Geräte sind freigegeben | Diese Vorgänge behalten ihren Vorrang. Das Preset ändert sich, und die TRVs erfahren davon, sobald das vorbei ist. |

Better Thermostat unterscheidet dich von einer Automation anhand des Benutzers, den Home Assistant bei einem Aufruf nennt. Manche Integrationen nennen keinen, zum Beispiel die HomeKit Bridge. Was du über sie einstellst, wartet auf die Rückkehr, wie die Einstellung einer Automation.

Umgekehrt ist es bei einer Zeitsteuerung außerhalb von Home Assistant, zum Beispiel mit Node-RED oder AppDaemon. Verbindet sie sich mit einem Zugangstoken, zählen ihre Aufrufe als Aufrufe des Benutzers, dem das Token gehört. Ihre Presets und Sollwerte gelten dann sofort und bleiben bis zur Rückkehr, und damit heizt sie das leere Haus. Lass stattdessen eine Automation in Home Assistant das Preset wählen: Die Zeitsteuerung schaltet einen Helfer ein und aus, und die Automation reagiert auf den Helfer.

Das Attribut `actor` von [Letzte Sollwertänderung](/de/setup/entities/#why-the-target-changed) zeigt, wen Home Assistant genannt hat.

Zwei Presets verhalten sich bei der Rückkehr anders:

- **Abwesend, das du zu Hause selbst gewählt hast,** bleibt. Es war deine Entscheidung, nicht die des Thermostats.
- **Boost** kommt nicht zurück. Der Raum kehrt zu der Einstellung von vor dem Boost zurück.

Ein Boost, den du wählst, während der Raum als abwesend gilt, [endet trotzdem von selbst](/de/setup/presets/#how-long-a-boost-lasts). Ist bis dahin niemand zurück, wird der Raum wieder abgesenkt. Ist jemand zurück, bekommt der Raum die Einstellung, zu der er zurückkehrt: die von vor der Abwesenheit oder die, die ein Zeitplan seitdem gewählt hat.

Eine Abwesenheit übersteht einen Neustart von Home Assistant, zusammen mit der Einstellung, zu der der Raum zurückkehrt. Kam jemand zurück, während Home Assistant nicht lief, bekommt der Raum seine Einstellung beim Start zurück.

## Aufheizen, bevor du zurück bist

Ein Raum, der 2 °C zu kalt ist, kann mehrere Stunden brauchen. Schalte auf der Geräteseite den Schalter **Rückkehrzeiten lernen** ein, und das Thermostat beginnt rechtzeitig.

**Woraus es lernt.** Jede Abwesenheit von 1 bis 24 Stunden ist ein Beispiel: mit ihrem Wochentag, ihrem Beginn und ihrer Länge. Die erwartete Rückkehr ist der Median der Rückkehrzeiten vergleichbarer Abwesenheiten. Vergleichbar sind die vom selben Wochentag, deren Beginn höchstens 2 Stunden früher oder später am Tag lag als der aktuelle. Die Uhr zählt über Mitternacht hinweg: Eine Abwesenheit, die am Mittwoch um 00:10 Uhr begann, gehört zu einem Dienstagabend um 23:45 Uhr.

- Es braucht 3 davon, bei einer wöchentlichen Gewohnheit also 3 Wochen.
- Mit weniger vergleicht es mit allen Tagen von Montag bis Freitag oder mit Samstag und Sonntag und braucht dann 5.
- Liegen die Rückkehrzeiten weit auseinander, erwartet es niemanden. Die Grenze sind 90 Minuten für die mittlere Hälfte der Zeiten.
- Nach 24 Stunden Abwesenheit erwartet es niemanden mehr. Im Urlaub wird ein leeres Haus also höchstens einmal vorgeheizt.
- Eine Abwesenheit ist kein Beispiel, wenn niemand gesehen hat, wann sie endete, weil Home Assistant nicht lief oder die Quelle nicht geantwortet hat.

**Wann es beginnt.** Das Thermostat teilt die fehlenden Grad durch die Heizleistung, die es für den Raum gelernt hat. So lange vor der erwarteten Rückkehr beginnt es, aber höchstens 4 Stunden vorher. Der Sensor **Anwesenheit** zeigt dann *Wärmt vor*, und es gilt die Einstellung, zu der der Raum zurückkehrt. Ändert ein Zeitplan sie in dieser Zeit, gilt die Änderung sofort.

**Wenn niemand kommt.** 60 Minuten nach der erwarteten Rückkehr geht der Raum zurück auf Abwesend. Für dieselbe Abwesenheit wird er kein zweites Mal vorgeheizt.

Der Raum heizt nicht vor, solange sein Modus aus ist, solange eine von dir gewählte Einstellung gilt oder solange der Raumtemperatursensor keinen Messwert liefert.

## Was gespeichert wird

Bis du **Rückkehrzeiten lernen** einschaltest, wird kein Verlauf der Abwesenheiten aufgezeichnet.

Die Beispiele liegen in einer eigenen Datei von Better Thermostat im Speicher von Home Assistant, höchstens 200 Stück. Beispiele, die älter als 8 Wochen sind, werden entfernt, während jemand da ist. Während einer Abwesenheit wird nichts entfernt. Ein Beispiel kann deshalb älter als 8 Wochen werden, bis wieder jemand da ist. Dieselbe Datei enthält die Zeiten der laufenden Abwesenheit, damit sie einen Neustart übersteht. Better Thermostat sendet nichts davon irgendwohin. Kein Attribut und keine Protokollzeile enthält ein Beispiel.

**Prüfe heruntergeladene Diagnosedaten, bevor du sie an ein öffentliches Issue hängst.** Von den Beispielen enthalten sie nur die Anzahl, und die gewählten Personen werden aus der Liste der Einstellungen entfernt. Sie zeigen aber, was das Thermostat zuletzt getan hat, genau wie ohne diese Funktion: die letzten Änderungen von Preset und Soll, die letzten Entscheidungen und die letzten Schreibvorgänge an die TRVs, jeweils mit Uhrzeit. Ein Abwesend darin verrät, dass niemand im Raum war, und wann. Diese Zeiten braucht man, um einen Fehler zu finden, deshalb bleiben sie in der Datei.

Home Assistant selbst zeichnet den Zustand der Sensoren **Anwesenheit** und **Erwartete Rückkehr** auf, wie den jeder anderen Entität. Schließe sie im [Recorder](https://www.home-assistant.io/integrations/recorder/) aus, wenn du diesen Verlauf nicht willst.

Schaltest du den Schalter aus, enden die Aufzeichnung und das Vorheizen. Beispiele löscht das nicht: Die bereits aufgezeichneten werden wie oben beschrieben entfernt, sobald sie älter als 8 Wochen sind und jemand da ist. Löschst du das Thermostat in Home Assistant, sind sie sofort weg.

## In Automationen verwenden

Der Sensor **Anwesenheit** hat den Zustand `present`, `away` oder `preheating`. Der Sensor **Erwartete Rückkehr** enthält während einer Abwesenheit einen Zeitpunkt und ist ohne Erwartung `unknown`. Es gibt ihn auch, wenn das Lernen aus ist, damit eine Automation ihre Entität behält.

Diese Automation meldet dir, wenn ein Raum vorzuheizen beginnt:

:::note[Auf Deutsch heißen die IDs anders]
Home Assistant bildet neue Entitäts-IDs aus den Namen in deiner Systemsprache. In einem deutschen Home Assistant heißt `sensor.living_room_presence` deshalb zum Beispiel `sensor.wohnzimmer_anwesenheit`. Die Beispiele hier verwenden englische IDs. Deine eigenen stehen auf der Geräteseite.
:::

```yaml
alias: Wohnzimmer heizt vor
triggers:
  - trigger: state
    entity_id: sensor.living_room_presence
    to: preheating
actions:
  - action: notify.notify
    data:
      message: >-
        Das Wohnzimmer heizt vor, erwartete Rückkehr
        {{ states('sensor.living_room_expected_return') | as_datetime | as_local }}.
```

## Anwesenheit hier oder in einem Blueprint

Der Blueprint [Away preset when nobody is home](/de/setup/automation-blueprints/#6--away-preset-when-nobody-is-home) erledigt einen Teil davon von außen. Nimm die hier beschriebene Einstellung, wenn dir einer dieser Punkte wichtig ist:

- Ein Zeitplan soll kein leeres Haus heizen.
- Der Raum soll zu der Einstellung zurückkehren, die er hatte, oder zum gerade gültigen Zeitfenster.
- Der Raum soll warm sein, wenn du zurückkommst.

Nimm den Blueprint, wenn du eine einzige Automation für viele Thermostate willst, eine Benachrichtigung, sobald das Haus leer ist, oder ein festes Preset bei der Ankunft.

Beides kann gleichzeitig laufen, und keines lässt einen Raum auf Abwesend, sobald jemand zurück ist. Offen ist dann aber, welche Einstellung eine Ankunft zurückbringt. Meist ist das Thermostat schneller und stellt die frühere Einstellung wieder her. Der Blueprint findet den Raum dann nicht mehr auf Abwesend vor und überspringt ihn. Wartet das Thermostat noch auf ein TRV, kann der Blueprint zuerst dran sein, und dann gilt sein Preset. Willst du ein festes Preset bei der Ankunft, nimm nur den Blueprint und wähle für dieses Thermostat keine Quelle für die Anwesenheit.
