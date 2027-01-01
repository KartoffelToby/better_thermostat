---
englishVersion: "39c740e8e1bd"
title: Entitäten
description: Alle Entitäten, die ein Better-Thermostat-Gerät anlegt, was ihr Wert bedeutet und wann es sie gibt.
---

Jedes Better Thermostat, das du einrichtest, ist ein Gerät in Home Assistant. Neben dem Thermostat selbst bringt das Gerät Zahlen, Schalter und Sensoren mit. Einige davon gibt es bei jedem Gerät. Andere gibt es nur, solange ein Preset aktiviert ist, ein Klimagerät eingerichtet ist oder ein Heizkörperthermostat (TRV) einen bestimmten Kalibrierungsmodus nutzt. Better Thermostat legt sie an und entfernt sie, wenn du die Einstellungen änderst.

Die Namen unten sind die, die du in der Oberfläche siehst. Steuert ein Gerät mehr als ein TRV, steht bei den Entitäten eines TRV dessen Name davor, zum Beispiel *Wohnzimmer links PID Kp (Proportional)*; bei einem einzigen TRV entfällt der Name.

:::note[Auf Deutsch heißen die IDs anders]
Home Assistant bildet neue Entitäts-IDs aus den Namen in deiner Systemsprache. In einem deutschen Home Assistant heißt `number.living_room_tolerance` deshalb zum Beispiel `number.wohnzimmer_toleranz`. Die Beispiele hier verwenden englische IDs. Deine eigenen stehen auf der Geräteseite.
:::

## Thermostat

Die Thermostat-Entität trägt den Namen des Geräts. An ihr stellst du Solltemperatur, HVAC-Modus und Preset ein. Sie zeigt die Raumtemperatur deines Temperatursensors und die Luftfeuchtigkeit, falls du dafür einen Sensor eingerichtet hast.

Du kannst die Entitäts-ID des Thermostats in den Einstellungen der Entität ändern. Better Thermostat läuft unter der neuen ID mit denselben Sollwerten, demselben Preset und demselben gelernten Zustand weiter, ohne neu zu laden.

### Welche TRVs es steuert

Das Attribut `trv_entity_ids` des Thermostats listet die Entitäts-IDs seiner TRVs auf. Eine Automation oder ein Template kann sie so verwenden, ohne jedes einzeln zu nennen. Auch freigegebene TRVs stehen in der Liste: `released_trvs` nennt die einzeln freigegebenen, und `devices_released` ist `true`, solange alle Geräte des Raums freigegeben sind. Dieses Template listet die TRVs des Wohnzimmers auf, deren `hvac_action` den Wert `heating` hat. Ein TRV, das keine `hvac_action` veröffentlicht, fehlt darin, egal ob es heizt oder nicht:

```jinja
{{ expand(state_attr('climate.living_room', 'trv_entity_ids'))
   | selectattr('attributes.hvac_action', 'defined')
   | selectattr('attributes.hvac_action', 'eq', 'heating')
   | map(attribute='entity_id') | list }}
```

Das Attribut `trv_entities` listet die Entitäts-IDs der TRVs auf, die das Thermostat steuert. Bei einem einzigen TRV zeigt die Geräteseite dessen Gerät auch unter *Verbunden über*. Home Assistant verknüpft ein Gerät nur über ein einziges anderes Gerät. Bei mehr als einem TRV fehlt *Verbunden über* deshalb, und du findest die TRVs in diesem Attribut. Home Assistant zeichnet das Attribut nicht im Verlauf auf.

### Warum der Raum nicht geheizt wird

Das Attribut `heating_blocked_by` des Thermostats nennt, was Better Thermostat daran hindert, den Raum zu heizen. Es stammt aus derselben Entscheidung, die auch die TRVs stellt. Es ändert sich also zusammen mit den Befehlen an die TRVs und enthält einen dieser Werte:

| Wert | Warum der Raum nicht geheizt wird |
| --- | --- |
| `devices_released` | Der Schalter **Geräte freigeben** ist an oder der Schalter **Freigabe** jedes TRV, und die TRVs gehören dir. Siehe [Geräte freigeben](/de/setup/releasing-devices/). |
| `startup` | Better Thermostat startet. Das Thermostat ist bis zum Ende des Starts nicht verfügbar und zeigt so lange keine Attribute; der Wert steht nur der Vollständigkeit halber hier. |
| `valve_maintenance` | Eine Ventilwartung bewegt gerade die Ventile. |
| `hvac_off` | Der Modus des Thermostats ist aus. |
| `window` | Ein Fenster ist offen, und die Fenstererkennung ist an. Sind ein Fenster und eine Tür offen, steht hier das Fenster. |
| `door` | Eine Tür ist offen, und die Fenstererkennung ist an. |
| `no_call_for_heat` | Die Außentemperatur oder die Wettervorhersage liegt über der *Außentemperatur, bei welcher das Thermostat abgeschaltet wird*. Siehe [Sommermodus](/de/deep-explanations/summer-mode/). |

Der Auslöser `better_thermostat.heating_blocked` und die Bedingung `better_thermostat.is_heating_blocked` verwenden diese Werte, siehe [Auslöser](/de/setup/actions-and-conditions/#triggers).

Das Attribut ist leer (`null`), solange Better Thermostat den Raum auf seinen Sollwert heizt. Das heißt nicht, dass ein Ventil offen ist: Ist der Raum warm genug, schließen die TRVs von selbst. Ob der Raum gerade heizt, zeigt die HVAC-Aktion.

Das Attribut `active_overrides` listet die Schalter auf, die nicht auf ihrer Standardstellung stehen, egal ob sie das Heizen gerade blockieren. Dazu kommt eine Lernpause, die von selbst beginnt und endet. Trifft nichts davon zu, ist die Liste leer:

| Wert | Bedeutung |
| --- | --- |
| `devices_released` | **Geräte freigeben** ist an. |
| `trvs_released` | Der Schalter **Freigabe** mindestens eines TRV ist an. Das Attribut `released_trvs` listet diese TRVs auf. |
| `learning_paused` | **Lernen pausieren** ist an. |
| `learning_held_by_airing` | Ein Fenster oder eine Tür ist offen, oder der Raum erholt sich noch davon. Das ist kein Schalter: Es endet von selbst. Siehe [Nach dem Lüften](/de/setup/pause-learning/#after-airing-the-room). |
| `window_detection_off` | **Fenstererkennung** ist aus. |

Lernen pausieren und eine ausgeschaltete Fenstererkennung stoppen das Heizen nie. Sie stehen deshalb hier und nicht in `heating_blocked_by`. Mit der Liste kann eine Automation einen Schalter bemerken, den eine andere Automation umgelegt und nie zurückgestellt hat. Diese hier schickt eine Benachrichtigung, wenn einer der Schalter seit zwölf Stunden umgelegt ist. Sie lässt `learning_held_by_airing` aus, weil das kein Schalter ist:

```yaml
alias: Schalter im Wohnzimmer vergessen
triggers:
  - trigger: template
    value_template: >-
      {{ state_attr('climate.living_room', 'active_overrides') | default([], true)
         | reject('eq', 'learning_held_by_airing') | list | length > 0 }}
    for:
      hours: 12
actions:
  - action: notify.notify
    data:
      message: >-
        Am Thermostat im Wohnzimmer ist noch aktiv:
        {{ state_attr('climate.living_room', 'active_overrides')
           | reject('eq', 'learning_held_by_airing') | join(', ') }}.
```

Ein Template liest die Blockade auf dieselbe Weise, zum Beispiel `{{ state_attr('climate.living_room', 'heating_blocked_by') == 'window' }}`, um eine Karte nur zu zeigen, solange ein offenes Fenster das Heizen aufhält. Automationen vergleichen mit den Werten aus beiden Tabellen, deshalb bleiben die Werte, wie sie sind. Eine spätere Version kann einen Wert hinzufügen, benennt aber keinen um.

### Wann ein Boost endet

Das Attribut `boost_ends_at` des Thermostats enthält den Zeitpunkt, zu dem der laufende Boost spätestens endet, zum Beispiel `2026-01-10T18:30:00+00:00`. Der Boost endet früher, wenn der Raum vorher die Boost-Temperatur erreicht. Das Attribut ist leer (`null`), wenn kein Boost läuft und solange **Boost-Dauer** auf `0` steht. Dieses Template zeigt, wie viele Minuten noch bleiben:

```jinja
{% set end = state_attr('climate.living_room', 'boost_ends_at') %}
{{ ((as_datetime(end) - now()).total_seconds() / 60) | round(0) if end else 'kein Boost' }}
```

Die Attribute `boost_started_at`, `boost_preset_before` und `boost_was_below_target` halten fest, wann der Boost begonnen hat, zu welchem Preset er zurückkehrt und ob der Raum seitdem kälter war als die Boost-Temperatur. Better Thermostat liest sie nach einem Neustart wieder ein, damit ein Boost sein Ende behält.

## Zahlen

Alle Zahlen stehen auf der Geräteseite im Abschnitt *Konfiguration*.

### Temperaturen der Presets

Jedes Preset, das du unter **Aktivierte Presets** auswählst, bekommt eine Zahl mit seiner Temperatur: **Eco**, **Abwesend**, **Boost**, **Komfort**, **Zuhause**, **Schlafen** und **Aktivität**. Ein Preset, das nicht aktiviert ist, hat keine Zahl, und wenn du ein Preset deaktivierst, verschwindet seine Zahl. Der Wert steht in der Temperatureinheit deines Systems. Was jedes Preset tut, steht unter [Presets](/de/setup/presets/).

Ist ein Klimagerät eingerichtet, hat jedes aktivierte Preset zwei Zahlen statt einer:

| Zahl | Enthält |
| --- | --- |
| Eco Min, Abwesend Min, Boost Min, Komfort Min, Zuhause Min, Schlafen Min, Aktivität Min | Den Heiz-Sollwert des Presets |
| Eco Max, Abwesend Max, Boost Max, Komfort Max, Zuhause Max, Schlafen Max, Aktivität Max | Den Kühl-Sollwert des Presets |

Die Min-Zahl ersetzt die einfache Zahl des Presets. Ein Gerät mit Klimagerät hat also *Eco Min* und *Eco Max*, aber kein *Eco*. Solange ein Preset aktiv ist, hebt Better Thermostat einen Max-Wert, der auf oder unter dem Heiz-Sollwert liegt, auf einen Schritt darüber an.

### Boost-Dauer

**Boost-Dauer** gibt es, solange das Preset Boost aktiviert ist. Sie legt fest, wie viele Minuten ein Boost dauert, bevor er von selbst endet: von 0 bis 1440, also bis zu einem Tag. Mit `0` dauert ein Boost, bis du ihn beendest. Eine Änderung gilt sofort, auch für einen laufenden Boost, und das Gerät muss dafür nicht neu starten. Ein neues Thermostat beginnt mit 120 Minuten; eines, das es schon vor dieser Einstellung gab, beginnt mit `0`. Siehe [Wie lange ein Boost dauert](/de/setup/presets/#how-long-a-boost-lasts).

Soll ein einzelner Boost eine eigene Dauer haben, lass eine Automation diese Zahl setzen, bevor sie Boost auswählt:

```yaml
actions:
  - action: number.set_value
    target:
      entity_id: number.bathroom_boost_duration
    data:
      value: 45
  - action: climate.set_preset_mode
    target:
      entity_id: climate.bathroom
    data:
      preset_mode: boost
```

Die Zahl behält den neuen Wert für spätere Boosts.

### Ventiltoleranz bei Schlafen

**Ventiltoleranz bei Schlafen** gibt es, solange das Preset Schlafen aktiviert ist. Sie legt fest, wie weit der Raum bei Schlafen von seinem Sollwert abweichen darf, bevor das Ventil neu gestellt wird: in Schritten von 0,5 °C (0,9 °F) bis 3 °C (5,4 °F). Der Wert ist eine Temperaturdifferenz in der Temperatureinheit deines Systems und beginnt bei 1 °C. Mit `0` steuert Schlafen das Ventil wie jedes andere Preset. Eine Änderung gilt sofort. Siehe [Schlafen hält das Ventil still](/de/setup/presets/#sleep-keeps-the-valve-still).

### PID-Verstärkungen

**PID Kp (Proportional)**, **PID Ki (Integral)** und **PID Kd (Differential)** gibt es für jedes TRV, das den Kalibrierungsmodus PID-Regler nutzt. Sie zeigen die Verstärkungen, mit denen der Regler gerade arbeitet, und du kannst sie hier setzen. Ein Wert, den du setzt, gilt für das TRV bei jeder Solltemperatur. Stellst du das TRV auf einen anderen Kalibrierungsmodus um, verschwinden sie. Siehe [Abstimmung](/de/calibration_algorithms/#tuning).

### Maximale Ventilöffnung

**Maximale Ventilöffnung** gibt es für jedes TRV mit dem Kalibrierungstyp *Direkte Ventilsteuerung*. Sie begrenzt die Ventilöffnung, die Better Thermostat an dieses TRV schreibt, auf einen Wert von 0 bis 100 %. Standard ist 100 %.

### Außentemperatur-Schwelle und Toleranz

**Außentemperatur-Schwelle** gibt es, solange ein Außensensor oder eine Wetter-Entität eingerichtet ist, **Toleranz** gibt es bei jedem Gerät. Sie enthalten die *Außentemperatur, bei welcher das Thermostat abgeschaltet wird* und die *Toleranz* aus den Einstellungen des Geräts. Zahl und Einstellung zeigen denselben Wert: Änderst du eine, ändert sich auch die andere, und das gilt sofort, ohne dass das Gerät neu startet. Beide stehen in der Temperatureinheit deines Systems; die Toleranz ist eine Temperaturdifferenz. Die Schwelle wird wie in den Einstellungen in ganzen Grad gespeichert, ein Wert zwischen zwei Graden wird also gerundet. Die Toleranz reicht von 0 bis 10 °C (18 °F).

Setze sie mit einer Automation, wenn du mehrere Geräte auf einmal ändern willst, zum Beispiel nach einem `input_number`-Helfer. Was die beiden Werte bewirken, steht unter [Konfiguration](/de/configuration/#first-step), ein Beispiel unter [Sommermodus](/de/deep-explanations/summer-mode/#changing-the-threshold).

### Abkühlung beim Lüften

**Abkühlung beim Lüften** gibt es, solange ein Fenstersensor eingerichtet ist. Sie enthält, wie weit der Raum bei offenem Fenster abkühlen darf, bevor das Lüften als beendet gilt: von 1 bis 10 K in Schritten von 0,5 K oder dieselbe Differenz in °F. Standard sind 4 K. Ein neuer Wert gilt sofort, auch für ein Fenster, das gerade offen ist. Am Heizen ändert er nichts, siehe [Wann das Lüften beendet ist](/de/faq/window-sensor/#when-an-airing-is-finished).

## Schalter

**Geräte freigeben** gibt es bei jedem Gerät. Ist er an, gehören die TRVs und das Klimagerät des Raums dir: Better Thermostat schreibt nichts an sie, übernimmt nichts, was sie melden, und lernt nichts. Schaltest du ihn aus, bringt ein Regelzyklus die Geräte zurück auf die Einstellungen des Thermostats. Er behält seinen Zustand über einen Neustart hinweg. Siehe [Geräte freigeben](/de/setup/releasing-devices/).

**Freigabe** gibt es für jedes TRV, etwa als *Wohnzimmer links Freigabe*. Ist er an, gehört nur dieses TRV dir: Better Thermostat schreibt nichts an es und übernimmt nichts, was es meldet. Die anderen TRVs und das Klimagerät des Raums steuert es wie bisher, und es lernt nichts, solange irgendein TRV freigegeben ist. Schaltest du ihn aus, bringt ein Regelzyklus das TRV zurück auf die Einstellungen des Thermostats. Das Thermostat listet die freigegebenen TRVs im Attribut `released_trvs` auf, und der Schalter behält seinen Zustand über einen Neustart hinweg. Siehe [Ein einzelnes TRV freigeben](/de/setup/releasing-devices/#releasing-a-single-trv).

**Lernen pausieren** gibt es bei jedem Gerät. Solange er an ist, regelt Better Thermostat weiter, lernt aber nichts aus dem Raum: Heizleistung, Wärmeverlust und der Zustand jedes Kalibrierungsreglers bleiben, wie sie sind. Schalte ihn mit einer Automation ein, solange sich der Raum so verhält, dass die Regler etwas Falsches lernen würden, etwa wenn der Heizkessel Warmwasser bereitet oder der Kamin brennt. Siehe [Lernen pausieren](/de/setup/pause-learning/).

**Kindersicherung** gibt es für jedes TRV. Er schaltet diese Option ein und aus: *Ignoriere alle manuellen Einstellungen am realen Thermostat (Kindersicherung).* Hat das TRV eine eigene Entität für die Kindersicherung, schaltet er sie mit. Solange die Geräte oder das TRV freigegeben sind, lässt er sich nicht ändern. Better Thermostat sucht am Gerät des TRV zuerst nach einem Schalter oder Schloss, das nach der Kindersicherung benannt ist. Nur wenn es keines gibt, nimmt es eines, dessen Name bloß „lock“ enthält. Der Schalter und der Abgleich der Option beim Start wählen dieselbe Entität.

**Rückkehrzeiten lernen** gibt es bei jedem Gerät mit einer [Anwesenheitsquelle](/de/setup/presence/). Standardmäßig ist er aus. Ist er an, zeichnet das Thermostat auf, wann Abwesenheiten beginnen und enden, zeigt die erwartete Rückkehr und wärmt den Raum rechtzeitig dafür auf, siehe [Vorwärmen, bevor du zurück bist](/de/setup/presence/#warming-up-before-you-are-back).

**Fenstererkennung** gibt es bei jedem Gerät mit Fenster- oder Türsensor. Standardmäßig ist er an, und ein offenes Fenster oder eine offene Tür schaltet die Heizung aus, wie unter [Fenstersensor](/de/faq/window-sensor/) beschrieben. Ist er aus, wirken die Fenster- und Türsensoren nicht mehr auf das Heizen. Eine Wartezeit nach dem Schließen, die noch läuft, entfällt dann, und das Heizen geht sofort weiter. Das Thermostat zeigt die Einstellung im Attribut `window_detection`, und der Schalter behält seinen Zustand über Neustarts hinweg. Siehe [Die Fenstererkennung ausschalten](/de/faq/window-sensor/#turning-window-detection-off).

## Sensoren

Was du über den Raum wissen willst, zeigt die Geräteseite auf der Karte **Sensoren**: die Binärsensoren für Anomalien, **Anhaltender Wärmeverlust**, **Isolation**, **Zusätzliche Wärmequelle**, **Wärmeversorgung** und **TRV-Status**. Alle anderen Sensoren stehen auf der Karte **Diagnose**.

Diese Sensoren gibt es bei jedem Gerät.

| Sensor | Einheit | Was er zeigt |
| --- | --- | --- |
| Temperatur-EMA | Temperatureinheit des Systems | Die geglättete Raumtemperatur: ein exponentiell gleitender Mittelwert deines Temperatursensors mit einer Zeitkonstante von fünf Minuten. Er wird mit jedem angenommenen Messwert und einmal pro Minute aktualisiert; ein neuer Wert erscheint, wenn er sich um mindestens 0,01 °C ändert. |
| Temperatur-EMA (1 Stunde) | Temperatureinheit des Systems | Dieselbe Raumtemperatur, noch einmal geglättet mit einer Zeitkonstante von einer Stunde. Der Sensor berechnet sie selbst und beginnt nach einem Neustart wieder bei der aktuellen Temperatur. |
| Temperaturänderung | K/min | Wie schnell sich die geglättete Raumtemperatur ändert, in Kelvin pro Minute. Positiv, während der Raum wärmer wird, negativ, während er abkühlt. |
| Gelernte Aufheizrate | K/min | Wie schnell der Raum beim Heizen wärmer wird, gelernt aus früheren Heizzyklen. |
| Gelernte Abkühlrate | K/min | Wie schnell der Raum abkühlt, wenn er nicht heizt, gelernt aus früheren Ruhephasen. |
| Letzte Sollwertänderung | keine | Was die Solltemperatur des Thermostats zuletzt geändert hat. Siehe [Warum sich der Sollwert geändert hat](#why-the-target-changed). |
| Letzte Modusänderung | keine | Was HVAC-Modus oder Preset des Thermostats zuletzt umgeschaltet hat. Siehe [Warum sich der Modus geändert hat](#why-the-mode-changed). |
| TRV-Status | keine | Ob die TRVs annehmen, was Better Thermostat an sie schreibt. Siehe [Ob die TRVs folgen](#whether-the-trvs-follow). |
| Anwesenheit | keine | Als was das Thermostat den Raum zählt: `present`, `away` oder `preheating`, während es vor einer Rückkehr vorwärmt. Gibt es bei jedem Gerät mit einer [Anwesenheitsquelle](/de/setup/presence/). |
| Erwartete Rückkehr | keine | Wann jemand aus der laufenden Abwesenheit zurückerwartet wird, ohne Erwartung `unknown`. Gibt es bei jedem Gerät mit einer Anwesenheitsquelle, auch wenn **Rückkehrzeiten lernen** aus ist. |
| Wärmeversorgung | keine | Ob die Heizkörper Wärme bekommen, ob sie in der gelernten Nachtabsenkung fehlt oder ob sie außerhalb davon fehlt. Siehe [Wärmeversorgung](#heat-supply). |

Diese Diagnosesensoren gibt es für jedes TRV, etwa als *Wohnzimmer links Aktion* und *Wohnzimmer links Batterie*. Bei einem einzigen TRV heißen sie *TRV-Aktion* und *TRV-Batterie*.

| Sensor | Einheit | Vorhanden | Was er zeigt |
| --- | --- | --- | --- |
| Aktion | keine | für jedes TRV | Was dieses TRV nach eigener Angabe gerade tut, etwa „Heizt“, „Untätig“ oder „Aus“, gelesen aus seiner HVAC-Aktion oder Ventilstellung. Nicht verfügbar, solange das TRV selbst nicht verfügbar ist. |
| Batterie | % | für jedes TRV | Den Batteriestand, den Better Thermostat zuletzt von der Batterie-Entität am Gerät des TRV gelesen hat. Der Sensor ist nicht verfügbar, solange Better Thermostat keine Batterie-Entität für das TRV kennt: bei einem TRV ohne eine solche Entität und etwa 15 Sekunden lang nach einem Start. Er ist unbekannt bis zum ersten Messwert und bei einer Batterie-Entität, die keine Zahl meldet. |

### Ob der Raum noch gelüftet wird

**Lüften** gibt es, solange ein Fenstersensor eingerichtet ist. Der Sensor folgt dem Fensterkontakt sofort, egal welche Wartezeiten du für das Öffnen und Schließen eingestellt hast. Nur einen Kontakt, der ausfällt, [überbrückt die Wartezeit nach dem Schließen](/de/faq/window-sensor/#when-an-airing-is-finished). Er zeigt einen dieser Werte:

| Wert | Bedeutung |
| --- | --- |
| `closed` | Das Fenster ist geschlossen. |
| `airing` | Das Fenster ist offen und lüftet den Raum. |
| `finished` | Das Fenster ist noch offen, hat seinen Zweck erfüllt und kostet nur noch Wärme. Der Wert bleibt, bis das Fenster geschlossen wird. |

Seine Attribute sind leer, solange sie nicht zutreffen:

| Attribut | Was es enthält |
| --- | --- |
| `started_at` | Wann das Fenster geöffnet wurde. Ist ein Fenster beim Start von Better Thermostat schon offen, zählt es ab dem Start. |
| `finished_at` | Wann das Lüften beendet war. |
| `reason` | Was es beendet hat: `temperature_drop`, `humidity` oder `time`. |

Die drei Gründe erklärt [Wann das Lüften beendet ist](/de/faq/window-sensor/#when-an-airing-is-finished). Das Thermostat veröffentlicht denselben Wert in seinem Attribut `airing` und den Zeitpunkt, zu dem das Fenster geöffnet wurde, in `airing_started_at`. Das Attribut `airing` lesen auch der Auslöser `better_thermostat.airing_finished` und die Bedingung `better_thermostat.is_airing_finished`, siehe [Auslöser](/de/setup/actions-and-conditions/#triggers). Der Sensor betrachtet nur die Zeit, in der ein Fenster offen ist. Better Thermostat rät dir nicht, wann du eines öffnen sollst.

### Warum sich der Sollwert geändert hat

**Letzte Sollwertänderung** zeigt, was den Heiz- oder Kühl-Sollwert zuletzt geändert hat und wer dahinterstand. Der Sensor ändert sich nur, wenn sich ein Sollwert ändert, und behält seinen Wert über einen Neustart hinweg. Sein Zustand ist einer dieser Werte:

| Wert | Warum sich der Sollwert geändert hat |
| --- | --- |
| `set_temperature` | Jemand hat den Sollwert des Thermostats gesetzt: über ein Dashboard, eine Automation, ein Skript oder eine andere Integration. |
| `set_hvac_mode` | Jemand hat den Modus des Thermostats umgeschaltet. Dieser Wert erscheint bei **Letzte Modusänderung**. |
| `preset` | Ein Preset wurde gewählt oder verlassen. |
| `absence` | Niemand ist da, und der Raum ging auf Abwesend. Siehe [Anwesenheit](/de/setup/presence/). |
| `return` | Jemand kam zurück und damit die Einstellung von vorher. |
| `preheating` | Jemand wird zurückerwartet, und der Raum wärmt vor. |
| `boost_ended` | Ein Boost endete von selbst, und das Preset oder der Sollwert von vorher kam zurück. |
| `preset_temperature` | Die Zahl des aktiven Presets wurde geändert. |
| `trv` | Ein TRV meldete einen neuen Sollwert, und der Raum übernahm ihn. Dahinter steckt eine Drehung am TRV, der eigene Zeitplan des TRV oder ein Aufruf an der TRV-Entität statt am Thermostat. |
| `cooler` | Das Klimagerät meldete einen neuen Sollwert, und der Raum übernahm ihn. |
| `range` | Ein TRV meldete einen engeren Bereich, und der Sollwert musste hineinrücken. |
| `other` | Better Thermostat hat den Sollwert auf einem Weg geändert, der keine andere Ursache nennt. |

Das Attribut `actor` sagt, wer hinter der Ursache stand:

| Wert | Wer |
| --- | --- |
| `user` | Ein Benutzer, über die Oberfläche oder mit einem Zugriffstoken. `user_id` nennt den Benutzer. |
| `automation` | Eine Automation, ein Skript oder etwas anderes, das Home Assistant auf ein früheres Ereignis zurückführt. |
| `service` | Ein Aufruf, der weder einen Benutzer noch eine Automation nennt, meist eine andere Integration. |
| `device` | Das TRV oder Klimagerät von sich aus: eine Bedienung am Gerät, sein eigener Zeitplan oder seine Integration. |
| `better_thermostat` | Better Thermostat selbst. |

Setzt eine Automation oder ein Benutzer den Sollwert an der TRV-Entität und meldet das TRV ihn wenige Sekunden später, trägt die Meldung diesen Aufruf mit. `trv` zusammen mit `automation` weist also auf eine Automation hin, die das TRV statt des Thermostats anspricht. Die Attribute `heat_target_before` und `heat_target_after`, mit einem Klimagerät auch `cool_target_before` und `cool_target_after`, enthalten die Sollwerte vor und nach der Änderung in der Temperatureinheit deines Systems, die `temperature_unit` nennt. `source_entity_id` nennt das Gerät, dessen Meldung die Änderung ausgelöst hat, und `changed_at` den Zeitpunkt. `context_id` ist der Home-Assistant-Kontext des Aufrufs oder der Meldung, den auch das Logbuch und die Traces der Automationen zeigen. Er ist leer, wenn kein Aufruf und keine Meldung hinter der Änderung steht. Er ist auch leer, wenn ein TRV innerhalb weniger Sekunden nach einem Schreibvorgang von Better Thermostat eine Drehung meldet: Home Assistant versieht diese Meldung mit dem Kontext des Schreibvorgangs, und der sagt nichts darüber, wer am TRV gedreht hat. Das Logbuch kann eine solche Änderung deshalb nicht über ihren Kontext zurückverfolgen. Die [Diagnosedaten zum Herunterladen](https://www.home-assistant.io/docs/configuration/troubleshooting/#download-diagnostics) listen bis zu 20 Änderungen seit dem Start von Home Assistant oder dem letzten Neuladen des Eintrags auf, die älteste zuerst. So kann ein Fehlerbericht über einen Sollwert, der sich von selbst geändert hat, sie mitliefern.

Jede Änderung steht auch im Logbuch, zum Beispiel *Wohnzimmer hat die Solltemperatur geändert: 20 °C → 18,5 °C (Thermostatventil, Gerät)*, und Better Thermostat löst das Ereignis `better_thermostat_target_changed` aus. Dessen Daten enthalten `entity_id`, also das Thermostat, und `cause`, also den Zustand von oben, danach die Attribute des Sensors, darunter `temperature_unit`. Das Ereignis trägt den Kontext des Aufrufs oder der Meldung, die die Änderung ausgelöst hat. So nennt das Logbuch den Benutzer oder die Automation dahinter. Diese Automation schickt eine Benachrichtigung, sobald ein TRV den Sollwert des Wohnzimmers von sich aus ändert:

```yaml
alias: Sollwert im Wohnzimmer am TRV geändert
triggers:
  - trigger: event
    event_type: better_thermostat_target_changed
    event_data:
      entity_id: climate.living_room
      cause: trv
      actor: device
actions:
  - action: notify.notify
    data:
      message: >-
        {{ trigger.event.data.source_entity_id }} hat den Sollwert im Wohnzimmer
        von {{ trigger.event.data.heat_target_before }}
        auf {{ trigger.event.data.heat_target_after }} geändert.
```

Auf die Zustände, die Werte von `actor` sowie Name und Daten des Ereignisses kannst du dich genauso verlassen wie auf die Werte weiter oben: Eine spätere Version kann einen Wert hinzufügen, benennt aber keinen um.

### Warum sich der Modus geändert hat

**Letzte Modusänderung** leistet für HVAC-Modus und Preset, was **Letzte Sollwertänderung** für den Sollwert leistet. Der Zustand ist eine der Ursachen aus der Tabelle oben: `set_hvac_mode` für einen Modus, den jemand gesetzt hat, `set_temperature` für einen Sollwert, der zusammen mit einem Modus gesetzt wurde oder das Preset beendet hat, `preset` für ein Preset, das jemand gewählt hat, `boost_ended` für einen Boost, der von selbst endete, `trv` für ein TRV, das am Gerät geschaltet wurde, für ein TRV ohne Aus-Modus, das auf sein Minimum gedreht wurde, oder für eine Drehung am TRV, die das Preset beendet hat, und `cooler` für eine Bedienung am Klimagerät, die das Preset beendet hat. Das Attribut `actor` nennt mit denselben Werten wie oben, wer dahinterstand. Die Attribute `hvac_mode_before` und `hvac_mode_after` sowie `preset_before` und `preset_after` enthalten Modus und Preset vor und nach der Änderung. Der Modus ist der, den das Thermostat zeigt; ein Raum mit Klimagerät nennt also `heat_cool`. `source_entity_id`, `changed_at`, `user_id` und `context_id` bedeuten dasselbe wie bei **Letzte Sollwertänderung**.

Jede Änderung steht im Logbuch, zum Beispiel *Wohnzimmer hat den Modus umgeschaltet: Heizen → Aus (Thermostatventil, Gerät)*, und Better Thermostat löst das Ereignis `better_thermostat_mode_changed` aus. Dessen Daten enthalten `entity_id`, `cause` und die Attribute des Sensors. Die Diagnosedaten listen auch bis zu 20 Modusänderungen seit dem Start auf. Ein offenes Fenster erscheint hier nicht: Es hält das Heizen auf, ohne den Modus umzuschalten, und `heating_blocked_by` nennt es.

### Ob die TRVs folgen

**TRV-Status** zeigt, ob die TRVs annehmen, was Better Thermostat an sie schreibt. Der Zustand ist der schwerwiegendste unter allen TRVs, in der Reihenfolge dieser Tabelle, und das Attribut `trvs` enthält den Zustand jedes einzelnen TRV:

| Wert | Das TRV |
| --- | --- |
| `offline` | wird von Home Assistant als nicht verfügbar oder unbekannt gemeldet. |
| `write_failing` | meldet bei jedem Schreibversuch einen Fehler. `failing_writes` nennt, was fehlschlägt, aus `temperature`, `hvac_mode`, `offset`, `valve adapter` und `valve override`, und `failing_since`, wann die Versuche aufgebraucht waren. |
| `setpoint_not_applied` | behält nach jedem Schreibvorgang einen anderen Sollwert als den, den Better Thermostat schreibt. Dasselbe sagt eine Reparaturmeldung. |
| `valve_refused` | hat die letzte Ventilstellung abgelehnt. `refused_valve_writes` zählt die Ablehnungen in Folge. |
| `offset_at_limit` | hat seinen Kalibrierungsversatz an der Grenze des Bereichs, die Kalibrierung kann also nicht weiter gehen. |
| `initializing` | kam nach dem Start dazu und wird gerade eingerichtet. |
| `released` | ist mit seinem Schalter **Freigabe** oder mit **Geräte freigeben** für dich freigegeben, und Better Thermostat schreibt nichts an es. |
| `ok` | wird gesteuert und nimmt an, was es bekommt. |

Der Sensor aktualisiert sich am Ende jedes Regelzyklus. Auf seine Werte kannst du dich genauso verlassen wie auf die anderen auf dieser Seite.

Diese Automation schickt eine Benachrichtigung, sobald ein TRV im Wohnzimmer seit 30 Minuten offline ist oder keine Schreibvorgänge annimmt, und nennt jedes TRV mit seinem Zustand:

```yaml
alias: TRV im Wohnzimmer folgt nicht
triggers:
  - trigger: state
    entity_id: sensor.living_room_trv_status
    to:
      - offline
      - write_failing
      - setpoint_not_applied
    for:
      minutes: 30
actions:
  - action: notify.notify
    data:
      message: >-
        TRVs im Wohnzimmer: {% for trv, entry in
        state_attr('sensor.living_room_trv_status', 'trvs').items()
        if entry.status != 'ok' %}{{ trv }} meldet {{ entry.status }}{{ ', ' if not loop.last else '' }}{% endfor %}.
```

Ein TRV, das nur `released`, `initializing`, `valve_refused` oder `offset_at_limit` ist, löst sie nicht aus, weil diese Zustände unter den drei aus der Liste stehen. Die 30 Minuten zählen für den Zustand des Raums, nicht für jedes TRV: Ein Wechsel von einem der drei Zustände zu einem anderen startet sie neu. Erholt sich ein TRV, während ein anderes ausfällt, bleibt der Raum in dem Zustand, und die Nachricht kann ein TRV nennen, das erst seit einer Minute ausgefallen ist. Die Nachricht nennt jedes TRV, das beim Versand nicht `ok` ist. Wie jeder Zustandsauslöser mit `for` vergisst sie eine laufende Wartezeit, wenn du die Automation neu lädst oder bearbeitest. Ein Raum, der dann schon ausgefallen ist, wird also erst gemeldet, wenn sich sein Zustand wieder ändert.

Das Attribut `errors` des Thermostats listet die TRVs auf, die `offline` oder `setpoint_not_applied` sind, und der Geräteauslöser `device_error` reagiert darauf. Der Sensor ergänzt den Grund für die anderen. Er zeigt jedes TRV, das nicht erreichbar und nicht freigegeben ist, als `offline`, auch dort, wo `errors` absichtlich leer bleibt: während der Karenzzeit nach einem Neustart und solange ein [Verfügbarkeitswächter](/de/faq/missing-entity/) sagt, dass die Heizung abgeschaltet ist. Auch die Diagnosedaten enthalten den Zustand des Sensors.

### Wärmeversorgung

**Wärmeversorgung** sagt, ob die Heizkörper des Raums Wärme bekommen. Der Sensor steht auf der Karte **Sensoren**, und es gibt ihn bei jedem Gerät. Solange der Schalter **Anomalie-Erkennung** aus ist, ist er nicht verfügbar. Eine Automation kann auf seinen Zustand reagieren.

| Zustand | Was er bedeutet |
| --- | --- |
| Normal | Der Sensor **Keine Heizwirkung** ist für den ganzen Raum aus. |
| Nachtabsenkung | Der ganze Raum bekommt keine Wärme, und zwar zwischen 60 Minuten vor der gelernten Nachtabsenkung und 60 Minuten nach ihrem Ende, und die Phase ohne Wärme begann in dieser Spanne. Better Thermostat meldet dafür keinen Ausfall der Wärmeversorgung. |
| Ausfall | Der ganze Raum bekommt außerhalb dieser Stunden keine Wärme, die Phase ohne Wärme begann mehr als 60 Minuten vor der Nachtabsenkung, oder es ist keine Nachtabsenkung gelernt. Better Thermostat löst die Reparaturmeldung **Ausfall der Wärmeversorgung** aus. |

Better Thermostat lernt eine Nachtabsenkung, wenn der ganze Raum in zwei Nächten hintereinander zu denselben Stunden keine Wärme bekommt: Die beiden Phasen müssen im Abstand von 12 bis 36 Stunden beginnen und mindestens 30 Minuten der Tageszeit gemeinsam haben. Die Nachtabsenkung reicht vom früheren Beginn bis zum späteren Ende der beiden Phasen und ist höchstens 12 Stunden lang. Eine spätere Nacht zu denselben Stunden bestätigt sie und kann sie verlängern. Nach sieben Tagen ohne eine solche Nacht vergisst Better Thermostat sie. Eine gelernte Nachtabsenkung übersteht einen Neustart von Home Assistant.

Der Sensor zeigt die gelernte Nachtabsenkung in zwei Attributen. `setback_start` und `setback_end` enthalten Beginn und Ende als Ortszeit im Format `HH:MM`. Liegt das Ende einer Nachtabsenkung vor ihrem Beginn, geht sie über Mitternacht. Ohne gelernte Nachtabsenkung hat der Sensor keines der beiden Attribute.

Schaltest du den Schalter **Anomalie-Erkennung** aus, vergisst Better Thermostat die Nachtabsenkung. Schaltest du ihn wieder ein, lernt es sie über zwei Tage neu.

### Anhaltender Wärmeverlust

**Anhaltender Wärmeverlust** zeigt das Ergebnis des Detektors für anhaltenden Wärmeverlust und, solange dieser nichts meldet, den Grund dafür. Meldet ein Detektor nichts, kann das drei Dinge bedeuten, und dieser Sensor unterscheidet sie. Er steht auf der Karte **Sensoren**. Es gibt ihn nur, solange mindestens ein TRV des Geräts den Kalibrierungsmodus MPC v2 nutzt, und er ist nicht verfügbar, solange der Schalter **Anomalie-Erkennung** aus ist. Eine Automation kann auf den Zustand `detected` reagieren.

| Zustand | Was er bedeutet |
| --- | --- |
| Überwacht | Der Detektor wertet den Raum aus und sieht keinen Verlust. |
| Pausiert | Der Detektor wertet den Raum nicht aus. Ein Fenster oder eine Tür ist offen oder war es in den letzten 15 Minuten; in den letzten 15 Minuten wurde ein offenes Fenster vermutet; Better Thermostat startet; die Geräte sind freigegeben; ein Sensor, den das Thermostat braucht, ist nicht verfügbar; der MPC-v2-Beobachter hat keinen frischen Messwert; der Raum wurde noch keine volle Stunde ausgewertet, etwa in der ersten Stunde nach einem Start oder nachdem ein Fenster geschlossen wurde; Beobachter und Raum zeigen bei offenem Ventil einen Verlust, und weder ein TRV noch der Raum zeigt, dass Wärme ankommt; oder der Detektor für „Keine Heizwirkung“ vermutet eine fehlende Wärmeversorgung in einem Raum, der nicht zeigt, dass er Wärme bekommt, hat eine gefunden oder wartet, bis sie sich erholt hat. Eine Pause wegen fehlender Wärme dauert, bis das Ventil schließt, 10 Minuten lang Wärme angekommen ist oder der Raum um etwa 0,3 K wärmer geworden ist. |
| Verlust gesehen, Raum über Soll | Der Beobachter zeigt einen Verlust, und der Raum liegt mehr als 0,1 K über seinem Soll. Einem solchen Raum fehlt keine Wärme, deshalb zählt der Verlust nicht: Der Raum kühlt auf sein Soll ab, oder eine Wand nimmt Wärme auf. Besteht der Verlust noch, wenn der Raum wieder bei seinem Soll ist, wird er dann geprüft. Eine Tür, die während einer Absenkung geöffnet wird, findet der Detektor deshalb erst, wenn der Raum auf sein neues Soll abgekühlt ist. |
| Verlust gesehen, Raum kürzlich aufgeheizt | Der Beobachter zeigt einen Verlust, und der Raum liegt mehr als 0,3 K über seinem Mittelwert der letzten sechs Stunden. Nach dem Aufheizen nehmen die Wände stundenlang Wärme auf, und der Beobachter, der nur Raumluft und Heizkörper abbildet, liest das als Verlust. Der Verlust zählt erst, wenn der Raum so lange gehalten wurde, dass sein Mittelwert aufgeholt hat. Auch ein Raum, der nach einem offenen Fenster wieder warm wird, gilt als aufgeheizt. |
| Wird geprüft | Ein Verlust wird vermutet. Gemeldet wird er, sobald er 10 Minuten angedauert hat. |
| Erkannt | Der Raum verliert über längere Zeit mehr Wärme als üblich, etwa durch eine offene Tür zu einem kälteren Raum. Der Beobachter zeigt, dass Wärme den Raum verlässt, und sein Wert liegt unter dem, den der Raum bei dieser Ventilöffnung sonst zeigt. Dazu kommt eines von beidem: Der Raum ist in der letzten Stunde schneller abgekühlt als erwartet, oder die Heizung gleicht den Verlust aus. Im zweiten Fall ist das Ventil offen, die Heizreferenz ist gelernt, der Raum liegt nicht über seinem Soll, und er ist um höchstens einen Sensorschritt von 0,1 K gefallen oder fällt deutlich langsamer als von allein. Der Zustand gilt, solange der Wert des Beobachters und eines von beidem zusammenpassen, und noch 90 Minuten, nachdem das nicht mehr so ist. Das Thermostat führt `sustained_parasitic_loss` in seinem Attribut `anomalies`. |

Das Attribut `heating_reference` sagt, ob der Detektor schon einen Verlust beurteilt, den die Heizung ausgleicht:

| Wert | Was er bedeutet |
| --- | --- |
| `learning` | Better Thermostat hat den Raum noch keine 6 Stunden beim Heizen beobachtet. Während ein Raum heizt, steckt im Wert des Beobachters der Fehler seines Heizkörpermodells, und Better Thermostat lernt, wie weit dieser Wert je Ventilöffnung fällt. Bis dahin findet der Detektor nur einen Verlust, durch den der Raum schneller abkühlt als erwartet. |
| `learned` | Der Detektor vergleicht den Wert des Beobachters mit dem, den der Raum bei dieser Ventilöffnung sonst zeigt. Er findet auch einen Verlust in einem Raum, den die Heizung auf seinem Soll hält, etwa eine offene Tür, die die Heizkörper ausgleichen. Der gelernte Wert folgt dem Raum danach langsam, und nur solange der Sensor „Überwacht“ zeigt und Wärme ankommt. So wird eine Tür gefunden, bevor sie als üblich gelernt ist. |

Der gelernte Wert übersteht einen Neustart. Die Schwellen nennt [Wann Anhaltender Wärmeverlust beginnt, anhält und pausiert](/de/faq/anomaly-detection/#when-sustained-heat-loss-starts-holds-and-pauses).

### Isolation

**Isolation** sagt, wie gut der Raum seine Wärme hält. Der Sensor steht auf der Karte **Sensoren**. Es gibt ihn nur, solange mindestens ein TRV des Geräts den Kalibrierungsmodus MPC v2 nutzt, und er ist nicht verfügbar, solange der MPC-v2-Beobachter keinen frischen Messwert hat.

| Zustand | Was er bedeutet |
| --- | --- |
| Zusätzlicher Verlust | Der Raum verliert mehr Wärme als sonst: ein offenes Fenster, Zugluft, eine offene Tür zu einem kälteren Raum. Dieser Zustand steht anstelle der Bewertung, solange der Verlust anhält. |
| Nicht gelernt | Aus dem Raum wurde noch keine Zeitkonstante gelernt. Ein neuer Raum bleibt hier, bis seine erste Abkühlphase ohne Heizen mit bekannter Außentemperatur beendet ist. Ein Raum ohne **Außentemperatursensor** und ohne **Wetter-Entität** bleibt dauerhaft hier. |
| Schwach | Die Raumzeitkonstante liegt unter 8 Stunden. Der Raum folgt der Außentemperatur schnell. |
| Mittel | Die Raumzeitkonstante liegt zwischen 8 und 16 Stunden. |
| Gut | Die Raumzeitkonstante beträgt 16 Stunden oder mehr. Der Raum hält seine Wärme lange. |

Die Raumzeitkonstante ist die Zeit, die der Raum braucht, um der Außentemperatur zu folgen. In ihr steckt also neben der Isolation auch die Wärmekapazität der Wände: Ein leicht und ein schwer gebauter Raum mit derselben Isolation bekommen verschiedene Bewertungen. Die gemessenen Räume, aus denen die Grenzen stammen, liegen zwischen etwa 4 und 22 Stunden. Der Sensor gewinnt die Zeitkonstante aus dem Abkühlen des Raums ohne Heizen. Jeder Raum lernt sie aus diesen Abkühlphasen: die Differenz zwischen Raum- und Außentemperatur, geteilt durch die Rate, mit der die Raumtemperatur gefallen ist. Die Differenz rechnet das Wetter aus der Abkühlrate heraus, eine kalte Woche verschlechtert die Bewertung also nicht. Eine Phase zählt nur, wenn die Außentemperatur bekannt ist und der Raum mindestens 5 K darüber lag. Der Wert ist grob: Ein noch warmer Heizkörper und Wände, die Wärme zurückgeben, bremsen das Abkühlen und verbessern die Bewertung.

Der Sensor zeigt die Zeitkonstante hinter seiner Bewertung in zwei Attributen. `time_constant_minutes` enthält die Zeitkonstante in ganzen Minuten. `time_constant_source` nennt ihre Quelle, `cooling` für das Abkühlen ohne Heizen. Ein Raum ohne gelernte Zeitkonstante hat keines der beiden Attribute.

### Zusätzliche Wärmequelle

**Zusätzliche Wärmequelle** sagt, ob etwas anderes als der Heizkörper den Raum heizt und wie stark. Der MPC-v2-Beobachter misst den Wärmegewinn gegen den Grundwert des Raums, und der Raum muss ihn bestätigen: Er muss über die letzten 60 bis 90 Minuten wärmer geworden sein. Ein Raum, der weiter abkühlt, hat keine zusätzliche Wärmequelle, egal was der Beobachter zeigt. Woher die Wärme kommt, kann der Sensor nicht sagen: Sonne durch ein Fenster, ein Ofen, ein zweites Heizgerät, Kochen und eine offene Tür zu einem wärmeren Raum sehen für ihn gleich aus. Er steht auf der Karte **Sensoren**. Es gibt ihn nur, solange mindestens ein TRV des Geräts den Kalibrierungsmodus MPC v2 nutzt, und er ist nicht verfügbar, solange der Beobachter keinen frischen Messwert hat.

| Zustand | Was er bedeutet |
| --- | --- |
| Keine | Der Raum gewinnt nicht mehr Wärme als sonst, oder seine Temperatur bestätigt den Gewinn nicht. |
| Schwach | Der Raum gewinnt mindestens 0,3 K pro Stunde mehr als sonst, etwa durch Sonne im Fenster. Seine Temperatur steigt um mindestens 0,1 K pro Stunde, und ihre Änderung liegt mindestens 0,33 K pro Stunde über der passiven Rate des Raums. |
| Stark | Der Raum gewinnt mindestens 0,9 K pro Stunde mehr als sonst, etwa durch einen Ofen oder ein zweites Heizgerät. Seine Temperatur steigt so schnell, wie sie sonst fallen würde, und ihre Änderung liegt mindestens 0,8 K pro Stunde über der passiven Rate des Raums. |

Eine Wärmequelle, die seit Tagen da ist, gehört zum Grundwert und zählt nicht mehr. Eine, die jetzt auftaucht, wird gemeldet, bis der Grundwert sie eingeholt hat. Dasselbe gilt für den zusätzlichen Verlust beim Sensor **Isolation**.

### Den Raum in Ruhe auswerten

**Zusätzliche Wärmequelle** und der Zustand **Zusätzlicher Verlust** von **Isolation** werten den Raum nur aus, solange der Heizkörper ruht. Er ruht, wenn die Ventilöffnung, die Better Thermostat für den Raum vorgibt, 90 Minuten lang bei 0 % geblieben ist. Ein Heizkörper heizt den Raum noch eine Weile, nachdem sein Ventil geschlossen ist, und ein Heizzyklus bewegt den Raum stärker als ein Fenster, durch das die Sonne scheint. Solange das Ventil offen ist und 90 Minuten nach dem Schließen behalten beide Sensoren ihren letzten Wert.

In Ruhe lesen beide Sensoren den Gewinn oder Verlust über etwa eine Stunde geglättet. Ein Raumsensor, der in Schritten von 0,1 K meldet, schaltet einen Sensor deshalb nicht bei jedem Schritt um. Ein Verlust erscheint, nachdem er etwa eine Stunde angedauert hat, und endet etwa eine Stunde nach seiner Ursache. Eine Wärmequelle erscheint umso früher, je stärker sie ist: Einen Raum, der in einer Stunde um 2 K wärmer wird, findet der Sensor im Benchmark-Raum innerhalb einer halben Stunde, eine schwache Quelle dort innerhalb von 100 Minuten. Die Wärmequelle endet, sobald die Raumtemperatur wieder fällt, im Benchmark-Raum höchstens 90 Minuten nach dem Ende ihrer Ursache.

**Zusätzliche Wärmequelle** muss außerdem wissen, wie der Raum in Ruhe abgekühlt ist, und zwar über mindestens eine Stunde. Unbekannt ist das in der ersten Stunde in Ruhe, in der ersten Stunde nach einem Start, solange ein Fenster oder eine Tür offen ist und in der Stunde nach dem Schließen. Die Wärme, die der Heizkörper nach dem Schließen seines Ventils noch abgibt, gilt so nicht als Quelle: Der Sensor folgt dem Raum erst 150 Minuten nach dem Schließen des Ventils wieder. Bis dahin behält er seinen letzten Wert und meldet keine neue Quelle. **Zusätzlicher Verlust** braucht das nicht. Ein Raum, dessen Ventilöffnung nicht bekannt ist, ruht nie, und seine Sensoren behalten den Wert, den sie haben.

Beide Sensoren haben das Attribut `reading`:

| Wert | Was er bedeutet |
| --- | --- |
| `live` | Der Heizkörper ruht, und für **Zusätzliche Wärmequelle** ist bekannt, wie der Raum in Ruhe abgekühlt ist. Der Sensor folgt dem Raum. |
| `held` | Das Ventil ist offen oder seit weniger als 90 Minuten geschlossen, oder für **Zusätzliche Wärmequelle** ist nicht bekannt, wie der Raum in Ruhe abgekühlt ist. Der Sensor zeigt seinen letzten `live`-Wert. |

## Binärsensoren

### Fenster/Tür

**Fenster/Tür** gibt es nur bei einem Gerät mit Fenster- oder Türsensor. Der Sensor steht auf der Karte **Sensoren** und zeigt *Geöffnet*, solange für Better Thermostat ein Fenster oder eine Tür des Raums als offen gilt, sonst *Geschlossen*. Der Zustand folgt den Kontaktsensoren nach den Wartezeiten, die du eingestellt hast. Er ändert sich also, wenn das Thermostat reagiert, und nicht in dem Moment, in dem der Kontakt öffnet. Das gilt auch, solange der Schalter **Fenstererkennung** aus ist: Das Thermostat heizt dann weiter, aber der Sensor zeigt das offene Fenster trotzdem.

### Ventil ruht

**Ventil ruht** gibt es, solange das Preset Schlafen aktiviert ist. Der Diagnosesensor zeigt *Ein*, solange Better Thermostat das Ventil bei Schlafen lässt, wo es ist, und sonst *Aus*: außerhalb von Schlafen, solange ein Fenster offen oder die Heizung aus ist, solange der Raumsensor ausgefallen ist und solange **Ventiltoleranz bei Schlafen** auf `0` steht. Ein Raum, dessen TRVs alle auf *Keine Kalibrierung* laufen, zeigt nie *Ein*. Das Attribut `set_at` enthält den Zeitpunkt, zu dem ein Ventil zuletzt einen neuen Befehl bekam. Ein neuer Zeitpunkt in der Nacht bedeutet also eine Korrektur. Siehe [Schlafen hält das Ventil still](/de/setup/presets/#sleep-keeps-the-valve-still).

### Anomalien

Diese Sensoren zeigen, was die [Anomalie-Erkennung](/de/faq/anomaly-detection/) gefunden hat, ein Sensor je Anomalie; der anhaltende Wärmeverlust hat den Sensor [Anhaltender Wärmeverlust](#sustained-heat-loss). Sie stehen auf der Karte **Sensoren**. Ein Sensor ist an, solange das Thermostat seine Anomalie im Attribut `anomalies` führt. Solange der Schalter **Anomalie-Erkennung** aus ist, beobachtet nichts den Raum, und die Sensoren sind nicht verfügbar: „Aus“ sähe aus wie ein Raum ohne Problem.

| Sensor | An, solange | Attribute |
| --- | --- | --- |
| Vermutetes offenes Fenster | der Raum viel schneller Wärme verliert als von allein und kein Fenster- oder Türsensor das erklärt. | `phase`, `since` |
| Keine Heizwirkung | Wärme angefordert wird und nicht ankommt: Der ganze Raum bleibt kalt, oder ein Heizkörper bleibt kalt, während ein anderer warm wird. Er ist auch in einer gelernten Nachtabsenkung an; [Wärmeversorgung](#heat-supply) unterscheidet die beiden Fälle. | `trvs`, `since` |
| Ventil klemmt offen | ein Heizkörper den Raum weiter heizt, obwohl sein Ventil geschlossen ist. | `trvs`, `since` |

`since` ist der Zeitpunkt, zu dem die Anomalie zuerst gemeldet wurde, und leer, solange der Sensor aus ist. Einen Neustart von Home Assistant übersteht der Wert nicht: Die Detektoren beginnen dann von vorn und finden ein Problem, das noch besteht, erneut.

`phase` ist der Zustand des Detektors: `clear`, `suspect`, solange ein Verdacht geprüft wird, `active`, `recovering`, sobald die Anzeichen verschwunden sind, und `expired`. Eine abgelaufene Anomalie bleibt in der Liste, hält aber das Lernen nicht mehr an und pausiert das Heizen nicht mehr.

`trvs` listet die TRVs auf, an denen die Anomalie gefunden wurde. Bei **Keine Heizwirkung** steht eine leere Liste für den ganzen Raum: Prüfe dann den Wärmeerzeuger, nicht einen einzelnen Heizkörper.

## Algorithmus-Sensoren

Diese Sensoren zeigen die internen Werte eines Kalibrierungsalgorithmus. Es gibt sie nur, solange mindestens ein TRV des Geräts diesen Algorithmus nutzt. Stellst du das letzte TRV auf einen anderen um, verschwinden sie. Jedes Gerät hat einen Satz davon; nutzen mehrere TRVs denselben Algorithmus, zeigt der Sensor den Wert des ersten TRV, das einen meldet. Solange ein Fenster oder eine Tür offen ist, das Thermostat aus ist oder Better Thermostat selbst nicht verfügbar ist, sind sie nicht verfügbar.

Bei neuen Installationen sind diese Sensoren anfangs deaktiviert. Aktiviere die, die du beobachten willst, auf der Geräteseite: Öffne den Sensor und schalte in seinen Einstellungen **Aktiviert** ein. Installationen, die sie vorher schon hatten, behalten sie aktiviert. Ein Sensor, den du aktiviert hast, bleibt aktiviert, wenn du den Kalibrierungsmodus wechselst und wieder zurückstellst.

### MPC prädiktiv

| Sensor | Einheit | Was er zeigt |
| --- | --- | --- |
| Virtuelle Temperatur | Temperatureinheit des Systems | Die Raumtemperatur, die das MPC-Modell vorhersagt, korrigiert mit jedem neuen Messwert des Sensors. Der Regler plant mit diesem Wert statt mit dem rohen Sensorwert. |
| MPC-Heizverstärkung | K/min | Wie schnell der Raum nach dem Modell bei voll geöffnetem Ventil wärmer wird. |
| MPC-Wärmeverlust | K/min | Wie schnell der Raum nach dem Modell bei geschlossenem Ventil abkühlt. |
| MPC-Isolierung (Ka) | 1/min | Der Wärmeverlust je Kelvin Differenz zwischen Raum und außen. Ein niedrigerer Wert bedeutet einen besser isolierten Raum. Der Sensor braucht einen Außentemperatursensor oder eine Wetter-Entität. |

### MPC v2

| Sensor | Einheit | Was er zeigt |
| --- | --- | --- |
| MPC v2 Virtuelle Temperatur | Temperatureinheit des Systems | Die Raumtemperatur, die der MPC-v2-Beobachter aus den Messwerten des Sensors und seinem Raummodell schätzt. |
| MPC v2 Kopplung | keine | Wie stark der Heizkörper den Raum heizt, im Verhältnis dazu, wie stark der Raum Wärme nach außen verliert. Das Raummodell beginnt bei 1. |
| MPC v2 Störgröße | K/min | Wärme, die das Raummodell nicht erklärt, etwa Sonne, Personen oder Kochen. Positive Werte bedeuten zusätzliche Wärme, negative zusätzlichen Verlust. |
| MPC v2 Vorhergesagte Störgröße | K/min | Der Gewinn, den das gelernte Störgrößenprofil für den aktuellen Schritt erwartet, einschließlich des Sonnenanteils aus der Wettervorhersage. Leer, solange *Vorausschauendes Störgrößenlernen* aus ist. |
| MPC v2 Korrektur für Schlafen | K/min | Was vergangene Nächte über die Ventilöffnung bei Schlafen gelehrt haben. Ein negativer Wert bedeutet, dass die Nächte zu kalt endeten und das Ventil deshalb weiter öffnet; ein positiver, dass sie zu warm endeten. `0` bedeutet, dass noch nichts gelernt ist. Der Wert gehört zur aktuellen Temperatur von Schlafen und ist auch tagsüber zu sehen. Ohne das Preset Schlafen und vor der ersten Nacht ist er leer. Siehe [Schlafen hält das Ventil still](/de/setup/presets/#sleep-keeps-the-valve-still). |
| MPC v2 Raumzeitkonstante | min | Wie langsam der Raum einer Änderung beim Heizen folgt. Ein größerer Raum oder einer, der seine Wärme besser hält, hat eine längere Zeitkonstante. Die Option *MPC v2 Raumgröße* legt sie fest, bei `Automatisch` auf den Wert von `Mittlerer Raum`; danach bleibt sie fest. |

### PID-Regler

| Sensor | Einheit | Was er zeigt |
| --- | --- | --- |
| PID-Ausgang | % | Die Summe der drei PID-Anteile. Bevor daraus die Ventilöffnung wird, begrenzt Better Thermostat sie auf den Bereich von 0 % bis zur Maximalen Ventilöffnung des TRV. Der Sensor kann deshalb Werte außerhalb dieses Bereichs zeigen. |
| PID-Abweichung | K | Die Solltemperatur minus die Raumtemperatur. Positiv, solange der Raum zu kalt ist. |
| PID-I-Anteil | % | Der Beitrag des Integralanteils zum PID-Ausgang. Er wächst, solange der Raum unter dem Sollwert liegt, und schrumpft, solange er darüber liegt. Er bleibt stehen, solange das Lernen pausiert ist und solange der Ausgang an seiner Grenze ist und die Abweichung ihn weiter treiben würde. Im eingeschwungenen Zustand trägt er die Öffnung, die der Raum braucht, um seinen Sollwert zu halten. |
| PID-D-Anteil | % | Der Beitrag des Differenzialanteils zum PID-Ausgang. Negativ, während der Raum wärmer wird, positiv, während er abkühlt. |

Der Proportionalanteil hat keinen eigenen Sensor: Er ist Kp mal PID-Abweichung.

Die aktuellen Verstärkungen zeigen die Zahlen für die PID-Verstärkungen weiter oben, an denen du sie auch einstellst.
