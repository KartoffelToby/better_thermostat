---
englishVersion: "f1bc4274586e"
title: Geräte freigeben
sidebar:
    order: 9
description: Wie der Schalter „Geräte freigeben“ die TRVs und das Klimagerät eines Raums dir oder einer Automation überlässt, der Schalter „Freigabe“ nur ein einzelnes TRV, und wie Better Thermostat sie zurücknimmt.
---

Better Thermostat hält die Geräte eines Raums auf dem Stand, den es beschlossen hat. Drehst du am Knopf eines Heizkörperthermostats (TRV) oder schaltest du ein Klimagerät mit der Fernbedienung, stellt es das Gerät zurück, oder die Einstellung wird zum neuen Sollwert des Raums. Solange Better Thermostat den Raum steuert, willst du genau das. Es stört aber, wenn du ein Gerät eine Zeit lang selbst bedienen willst: für die Selbstreinigung eines Klimageräts, für Heizkörper, die beim Befüllen der Heizungsanlage offen bleiben sollen, oder für ein Klimagerät, das du von Hand bedienst, während Better Thermostat aus ist.

Dafür gibt es am Better-Thermostat-Gerät den Schalter **Geräte freigeben**. Du findest ihn auf der Geräteseite im Abschnitt *Konfiguration*, und eine Automation kann ihn schalten wie jeden anderen Schalter. Willst du nur ein TRV des Raums übernehmen und die anderen Better Thermostat überlassen, nimm den eigenen Schalter **Freigabe** dieses TRV. Er ist [weiter unten](#releasing-a-single-trv) beschrieben.

## Solange der Schalter an ist

Die Geräte des Raums gehören dir: alle TRVs und das Klimagerät, falls eines eingerichtet ist.

- Better Thermostat sendet ihnen nichts: keinen Modus, keine Solltemperatur, keinen Kalibrierungsversatz, keine Ventilstellung, keine Raumtemperatur für ein TRV, das danach regelt, und keine Ventilwartung. Eine fällige Ventilwartung wartet, bis der Schalter wieder aus ist. Die Aktion *Ventilwartung jetzt ausführen* und der Schalter *Kindersicherung* lehnen mit einer Meldung ab, weil beide an ein Gerät schreiben.
- Nichts, was ein Gerät meldet, ändert den Modus oder die Sollwerte von Better Thermostat. Schaltest du ein TRV am Gerät ein, schaltet das den Raum nicht ein.
- Better Thermostat lernt nichts aus dem Raum, genau wie bei [Lernen pausieren](/de/setup/pause-learning/). Die Messung von Heizleistung und Wärmeverlust, die gerade läuft, verwirft es, denn was der Raum jetzt tut, ist nicht das Ergebnis seiner Regelung. Der Schalter *Lernen pausieren* selbst bleibt, wie er ist, und das Attribut `learning_paused` ändert sich nicht.
- Geht ein Gerät offline, löst das keine Reparaturmeldung aus. Eine bestehende Meldung zieht Better Thermostat zurück. Sie kommt wieder, sobald der Schalter aus ist und das Gerät immer noch fehlt.

Das Thermostat selbst bleibt verfügbar und behält seinen Modus, seine Solltemperaturen und sein Preset. Du kannst sie weiterhin ändern; sie gelten, sobald du den Schalter ausschaltest. Die HVAC-Aktion zeigt weiter, ob der Raum nach diesen Sollwerten Wärme braucht, egal was die freigegebenen Geräte tun. Das Attribut `devices_released` ist `true`, damit ein Template oder eine Bedingung es lesen kann.

Ein TRV, das die Raumtemperatur von Better Thermostat bekommt, etwa ein Sonoff TRVZB, behält den zuletzt gesendeten Wert. Bleibt ein neuer Wert zu lange aus, fällt es auf seinen eigenen Sensor zurück.

## Den Schalter ausschalten

Better Thermostat übernimmt die Geräte in dem Zustand, in dem sie gerade sind, und bringt sie mit einem Regelzyklus auf seinen eigenen Modus und seine Sollwerte. Dieser Zyklus lernt noch nichts, damit kein Lernintervall die Zeit einschließt, in der die Geräte dir gehörten. Mit dem nächsten Zyklus geht das Lernen weiter, ausgehend von den behaltenen Werten. Was an den Geräten während der Freigabe eingestellt war, übernimmt Better Thermostat nicht: Ein Heizkörper, der für eine Wartung auf 30 °C stand, oder ein Klimagerät, das noch im Reinigungsmodus ist, soll nicht bestimmen, wo der Raum bleibt.

Der Schalter behält seinen Zustand über einen Neustart hinweg. Startet ein Better Thermostat mit freigegebenen Geräten, richtet es sie nicht ein und schreibt nichts an sie; beides holt es nach, sobald du den Schalter ausschaltest. Es startet auch dann, wenn keines seiner TRVs online ist, und zwar mit dem gespeicherten Modus und den gespeicherten Sollwerten.

## Ein einzelnes TRV freigeben

Jedes TRV eines Better Thermostat hat auf der Geräteseite im Abschnitt *Konfiguration* einen eigenen Schalter **Freigabe**. Er trägt den Namen des TRV, zum Beispiel *Heizkörper Bad Freigabe*; bei einem einzigen TRV heißt er *TRV-Freigabe*. Solange er an ist, gehört dieses TRV dir, und Better Thermostat behandelt es wie ein TRV, das offline ist. Die anderen TRVs des Raums steuert es wie bisher.

- Better Thermostat sendet dem freigegebenen TRV nichts: keinen Modus, keine Solltemperatur, keinen Kalibrierungsversatz, keine Ventilstellung, keine Raumtemperatur, keine Ventilwartung, keine Kindersicherung. Der Schalter *Kindersicherung* dieses TRV lehnt eine Änderung mit einer Meldung ab. Eine Ventilwartung bewegt nur die übrigen Ventile. Eine Wartung, die nur freigegebene Ventile bewegen würde, wartet, und die Aktion *Ventilwartung jetzt ausführen* lehnt sie ab.
- Nichts, was das freigegebene TRV meldet, ändert den Modus oder die Sollwerte von Better Thermostat. Schaltest du es am Gerät ein, schaltet das den Raum nicht ein. Drehst du es herunter, ändert das den Sollwert des Raums nicht. Ob der Raum ausschaltet, weil alle TRVs am Gerät ausgeschaltet sind, entscheiden die TRVs, die Better Thermostat noch steuert.
- Better Thermostat lernt nichts, solange irgendein TRV freigegeben ist, wie bei **Geräte freigeben**: Auch der freigegebene Heizkörper heizt den Raum, also ist die Reaktion des Raums nicht allein das Ergebnis der Regelung. Der Schalter *Lernen pausieren* und das Attribut `learning_paused` bleiben, wie sie sind.
- Geht das freigegebene TRV offline, löst das keine Reparaturmeldung aus. Eine Meldung von vor der Freigabe zieht Better Thermostat zurück.
- Der Temperaturbereich des Thermostats richtet sich nach den TRVs, die es steuert. Ein freigegebenes TRV mit engerem Bereich schränkt die anderen also nicht ein. Nimmst du es zurück, schränkt es sie wieder ein, und ein Sollwert außerhalb seines Bereichs wird in den Bereich geholt.
- Das Klimagerät bleibt gesteuert. Nur wenn ein Gerät zugleich als TRV und als Klimagerät eingerichtet ist, gibt sein Schalter es in beiden Rollen frei, weil beide an dasselbe Gerät schreiben.

Das Attribut `released_trvs` des Thermostats listet die Entitäts-IDs der freigegebenen TRVs auf, und `active_overrides` enthält `trvs_released`, solange mindestens eines freigegeben ist. Die HVAC-Aktion und der Heizbedarf des Thermostats folgen weiterhin dem Raum als Ganzem. Heizt ein freigegebener Heizkörper, kann das Thermostat den Raum also weiterhin als heizend anzeigen.

Sind alle TRVs eines Raums freigegeben, steuert Better Thermostat kein TRV mehr, und `heating_blocked_by` ist `devices_released`, wie bei **Geräte freigeben**. Der Unterschied liegt beim Klimagerät: Sind alle TRVs einzeln freigegeben, steuert Better Thermostat das Klimagerät des Raums weiter. Nimm **Geräte freigeben**, wenn du auch das Klimagerät übernehmen willst.

Schaltest du den Schalter eines TRV aus, nimmt Better Thermostat dieses TRV genauso zurück, wie **Geräte freigeben** alle zurücknimmt: Ein Regelzyklus bringt es auf den Modus und die Sollwerte des Raums, und der Raum übernimmt nichts, was am TRV während der Freigabe eingestellt war. Einen Zyklus später geht das Lernen weiter, sofern kein anderes TRV mehr freigegeben ist und weder **Lernen pausieren** noch **Geräte freigeben** an ist. Der Schalter behält seinen Zustand über einen Neustart hinweg, und ein Better Thermostat, das mit einem freigegebenen TRV startet, richtet dieses TRV erst ein, wenn du den Schalter ausschaltest. Beim Start liest Better Thermostat von diesem TRV auch weder Sollwert noch Modus noch Temperatur, und es wartet darauf, dass eines der anderen TRVs des Raums online ist. Sind alle TRVs freigegeben, liest es die TRVs beim Start, wie bei einem Raum mit freigegebenen Geräten.

## Beispiele

Die Entitäts-IDs unten sind Beispiele. Setze die deiner Geräte ein.

### Ein Klimagerät von Hand bedienen, während Better Thermostat aus ist

Better Thermostat schaltet ein Klimagerät wieder aus, solange das zugehörige Thermostat aus ist. Mit dieser Automation gehört das Klimagerät dir, sobald du das Thermostat ausschaltest, und Better Thermostat nimmt es zurück, sobald du das Thermostat einschaltest.

:::note[Auf Deutsch heißen die IDs anders]
Home Assistant bildet neue Entitäts-IDs aus den Namen in deiner Systemsprache. In einem deutschen Home Assistant heißt `switch.living_room_release_devices` deshalb zum Beispiel `switch.wohnzimmer_gerate_freigeben`. Die Beispiele hier verwenden englische IDs. Deine eigenen stehen auf der Geräteseite.
:::

```yaml
alias: Klimagerät im Wohnzimmer von Hand, solange das Thermostat aus ist
triggers:
  - trigger: state
    entity_id: climate.living_room
    to: "off"
    id: released
  - trigger: state
    entity_id: climate.living_room
    from: "off"
    id: taken_back
actions:
  - action: >-
      switch.turn_{{ 'on' if trigger.id == 'released' else 'off' }}
    target:
      entity_id: switch.living_room_release_devices
mode: queued
```

### Die Selbstreinigung eines Klimageräts laufen lassen

Schaltet eine Reinigung das Klimagerät ein, wechselt dann den Modus und startet erst danach, unterbricht Better Thermostat sie nach dem ersten Schritt. Gib die Geräte für die Dauer der Reinigung frei.

```yaml
alias: Selbstreinigung des Klimageräts im Wohnzimmer
sequence:
  - action: switch.turn_on
    target:
      entity_id: switch.living_room_release_devices
  - action: climate.set_hvac_mode
    target:
      entity_id: climate.living_room_ac
    data:
      hvac_mode: fan_only
  - action: button.press
    target:
      entity_id: button.living_room_ac_self_clean
  - wait_template: "{{ is_state('climate.living_room_ac', 'off') }}"
    timeout: "01:00:00"
  - action: switch.turn_off
    target:
      entity_id: switch.living_room_release_devices
mode: single
```

### Die Heizkörper für eine Wartung oder über den Sommer offen halten

Wer eine Heizungsanlage befüllt oder entlüftet, braucht stunden- oder tagelang offene Ventile, und ein geöffnetes Fenster darf sie nicht schließen. Gib die Geräte frei und öffne dann die Ventile.

```yaml
alias: Heizkörper für die Wartung öffnen
sequence:
  - action: switch.turn_on
    target:
      entity_id:
        - switch.living_room_release_devices
        - switch.bedroom_release_devices
  - action: climate.set_hvac_mode
    target:
      entity_id:
        - climate.living_room_radiator
        - climate.bedroom_radiator
    data:
      hvac_mode: heat
  - action: climate.set_temperature
    target:
      entity_id:
        - climate.living_room_radiator
        - climate.bedroom_radiator
    data:
      temperature: 30
mode: single
```

Schalte die Schalter wieder aus, wenn die Arbeit erledigt ist; Better Thermostat bringt die Heizkörper dann zurück auf die Sollwerte des Raums.

### Ein Klimagerät nachts von Hand bedienen

Hat ein Klimagerät sein eigenes Better Thermostat, bleibt es nachts aus, wenn du dieses Thermostat ausschaltest; eine Freigabe brauchst du dafür nicht. Gib es stattdessen frei, wenn du es nachts von Hand bedienen willst, ohne dass Better Thermostat eingreift, und nimm es morgens zurück:

```yaml
alias: Klimagerät im Schlafzimmer nachts von Hand
triggers:
  - trigger: time
    at: "22:00:00"
    id: released
  - trigger: time
    at: "07:00:00"
    id: taken_back
actions:
  - action: >-
      switch.turn_{{ 'on' if trigger.id == 'released' else 'off' }}
    target:
      entity_id: switch.bedroom_ac_release_devices
```

Der Schalter **Geräte freigeben** gibt alle Geräte eines Better Thermostat frei. Steuert ein Better Thermostat die Heizkörper und das Klimagerät eines Raums, gib stattdessen die Heizkörper mit ihren eigenen Schaltern **Freigabe** frei, damit das Klimagerät gesteuert bleibt. Ein Klimagerät, das als TRV eingerichtet ist, kannst du einzeln freigeben.

### Einen Heizkörper eine Zeit lang von Hand bedienen

In einem Raum mit mehreren Thermostatköpfen soll ein Heizkörper manchmal ein paar Stunden etwas anderes tun: ein Handtuchheizkörper, der zum Trocknen aufheizt, oder ein Heizkörper neben einem schlafenden Baby, der aus bleibt. Gib ihn frei, stell ihn ein und nimm ihn nach zwei Stunden zurück. Die anderen Heizkörper des Raums steuert Better Thermostat die ganze Zeit weiter.

```yaml
alias: Handtuchheizkörper im Bad zwei Stunden von Hand
sequence:
  - action: switch.turn_on
    target:
      entity_id: switch.bathroom_towel_radiator_release
  - action: climate.set_temperature
    target:
      entity_id: climate.bathroom_towel_radiator
    data:
      hvac_mode: heat
      temperature: 28
  - delay: "02:00:00"
  - action: switch.turn_off
    target:
      entity_id: switch.bathroom_towel_radiator_release
mode: restart
```

Mit der Rücknahme steht der Heizkörper wieder auf dem Sollwert des Bads.
