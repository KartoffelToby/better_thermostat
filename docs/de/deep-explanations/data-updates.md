---
englishVersion: "f6a33d4ae2ba"
title: Woher die Werte kommen
description: Welche Entitäten Better Thermostat liest, wann sich seine Werte ändern und was in festen Abständen läuft.
---

Better Thermostat hat selbst keine Verbindung zu irgendeinem Gerät. Alles, was es weiß, liest es aus den Entitäten, die du in der Einrichtung ausgewählt hast: aus den Heizkörperthermostaten (TRVs), dem Raumtemperatursensor und den optionalen Sensoren. Alles, was es ändert, ändert es über diese Entitäten. Wie aktuell ein Wert ist, hängt deshalb zuerst davon ab, wie oft die Integration hinter der Entität ihn aktualisiert. Ein Zigbee-TRV, das seine Temperatur alle zehn Minuten meldet, liefert Better Thermostat alle zehn Minuten eine neue TRV-Temperatur, egal was Better Thermostat tut.

## Aktualisierungen aus deinen Entitäten

Better Thermostat fragt nicht regelmäßig ab (kein Polling). Es wartet darauf, dass sich in Home Assistant der Zustand einer konfigurierten Entität ändert, und reagiert dann.

| Entität | Was Better Thermostat liest | Wann |
| --- | --- | --- |
| TRV (`climate`) | Temperatur, Solltemperatur, HVAC-Modus und, falls das TRV sie hat, Ventilstellung und Kalibrierungsversatz (Offset) | Bei jeder Zustandsänderung |
| Raumtemperatursensor | Die Raumtemperatur | Bei jeder Zustandsänderung, durch den unten beschriebenen Filter |
| Luftfeuchtigkeitssensor | Die Luftfeuchtigkeit. Sie wird am Thermostat angezeigt und steht für Geräte-Auslöser bereit; die Regelung nutzt sie nicht | Bei jeder Zustandsänderung |
| Fenster- und Türsensoren | Offen oder geschlossen | Bei jeder Zustandsänderung, danach gelten die eingestellten Verzögerungen für Öffnen und Schließen |
| Außentemperatursensor | Eine gedämpfte Außentemperatur: Jeder Messwert zählt so lange, wie er aktuell war, also bis der nächste eintrifft. Ältere Messwerte verblassen exponentiell mit einer Zeitkonstante von 24 Stunden, statt nach einem Tag wegzufallen. Die erste Prüfung, die den Sensor verfügbar vorfindet, füllt den Wert aus den letzten 72 Stunden der Recorder-Historie des Sensors, falls der Recorder welche hat. Ohne Historie beginnt er beim aktuellen Messwert. Siehe [Sommermodus](/de/deep-explanations/summer-mode/) | Jede Zustandsänderung fügt den Messwert hinzu. Ob der Sommermodus gilt, wird beim Start, bei jeder Zustandsänderung, einmal pro Stunde und täglich um 5:00 Uhr geprüft. Lässt sich die Historie nicht lesen, folgt der nächste Versuch bei der ersten Prüfung, die mindestens 15 Minuten später kommt. Bis dahin werden nur die laufenden Messwerte gedämpft |
| Wetter-Entität | Die Vorhersage für ungefähr die nächsten zwei Tage und die aktuelle Temperatur, gedämpft wie die Messwerte des Außensensors | Beim Start und einmal pro Stunde |
| Klimagerät (`climate`) | Modus und Solltemperatur | Bei jeder Zustandsänderung |

### Der Filter für die Raumtemperatur

Ein Raumsensor, der kleine Sprünge hin und her meldet, würde die TRVs sonst mit jedem Messwert bewegen. Better Thermostat übernimmt eine neue Raumtemperatur deshalb nur, wenn eine dieser Bedingungen gilt:

- Es ist der erste Messwert nach dem Start.
- Er weicht um mindestens 0,11 °C vom aktuellen Wert ab, und der zuletzt übernommene Messwert ist mehr als 5 Sekunden alt.
- Kleinere Änderungen in dieselbe Richtung ergeben zusammen mindestens 0,11 °C. Liegt ein Messwert wieder auf dem aktuellen Wert, beginnt das Zählen von vorn. Flackert ein Sensor zwischen zwei benachbarten Werten, wird das so nicht übernommen.
- Eine kleinere Änderung ist zwei Minuten lang gleich geblieben.

Ein Messwert, der zu früh kommt, geht nicht verloren: Er wird übernommen, sobald die 5 Sekunden um sind. Ein Messwert außerhalb von −50 °C bis 60 °C oder einer, der keine Zahl ist, wird ignoriert und löst die Reparaturmeldung [Ungültige externe Temperatur](/de/faq/invalid-external-temperature) aus. `unknown` und `unavailable` sind keine Messwerte, sie gelten als fehlender Sensor (siehe [Eingeschränkter Modus](/de/faq/degraded-mode)).

### Änderungen am TRV

Meldet ein TRV eine neue Solltemperatur, die Better Thermostat nicht gesendet hat, übernimmt Better Thermostat sie als dein neues Soll für den ganzen Raum. Das gilt auch, solange ein Fenster oder eine Tür offen ist: Die Heizung bleibt pausiert, und der Raum heizt auf das neue Soll, sobald alle Fenster und Türen geschlossen sind. Es gilt nicht, solange die Option Kindersicherung eingeschaltet oder das TRV aus ist, und ein TRV, das Better Thermostat wegen eines offenen Fensters oder einer offenen Tür ausgeschaltet hat, ist aus. Werte, die Better Thermostat selbst geschrieben hat und die das TRV zurückmeldet, erkennt es und wertet sie nicht als deine Eingabe. Manche TRVs begrenzen das Soll niedriger als das Maximum, das sie melden, und behalten deshalb einen niedrigeren Wert als den gesendeten. Hat das TRV den Wert nach sechs Minuten nicht bestätigt, hört Better Thermostat auf zu warten und zählt auch das Soll, das das TRV dann meldet, als sein eigenes. Manche TRVs bleiben einen Schritt unter ihrem Maximum, wenn Better Thermostat dieses Maximum sendet, zum Beispiel bei 30 °C statt des Maximums von 30,5 °C. Better Thermostat erkennt das, sobald das TRV den niedrigeren Wert meldet: Es wertet diesen Wert nicht als deine Eingabe und sendet von da an den niedrigeren Wert, wann immer es das Maximum will.

### Änderungen am Klimagerät

Meldet das Klimagerät eine neue Solltemperatur, während es im Kühlmodus bleibt (`cool` oder die Obergrenze in `heat_cool`), wird sie dein neuer Kühl-Sollwert. Better Thermostat ignoriert eine Solltemperatur, die das Klimagerät meldet, während es aus ist oder in derselben Meldung den Modus wechselt: Viele Integrationen zeigen für ein ausgeschaltetes Klimagerät einen Platzhalter, Tado zum Beispiel 5 °C. Ein Klimagerät kann ein Soll auch in einem gröberen Raster halten, als es meldet, zum Beispiel 22 °C, nachdem Better Thermostat 22,5 °C gesendet hat. Seine erste Meldung, die höchstens 0,5 °C von dem gesendeten Wert abweicht, gilt als Antwort darauf und nicht als deine Eingabe. Das gilt auch, wenn sie erst später aus einer Abfrage kommt oder während Better Thermostat noch sendet. Eine Änderung am Klimagerät nach dieser Antwort ist wieder deine Eingabe, ebenso eine Änderung, die du nach deiner eigenen letzten Änderung am Klimagerät machst.

Solange der Kühl-Sollwert noch unbekannt ist, also beim ersten Start oder nachdem das Klimagerät nicht verfügbar war, übernimmt Better Thermostat ihn vom Klimagerät, wenn es `cool` oder `heat_cool` meldet. In jedem anderen Modus, auch bei `off`, nimmt es stattdessen die Kühltemperatur des aktiven Presets.

Das gilt für eine Änderung direkt nachdem Better Thermostat auf das TRV geschrieben hat, und auch für eine, die während eines laufenden Regelzyklus kommt. Better Thermostat unterscheidet seine eigenen Schreibvorgänge von deinen anhand der Werte und nicht danach, wann sie eintreffen. Stellt ein Zyklus fest, dass ein TRV seit seinem Beginn gedreht oder umgeschaltet wurde, überschreibt er die Änderung nicht und liest sie, sobald er fertig ist. In drei Fällen überschreibt er sie trotzdem: wenn ein Fenster oder eine Tür offen ist, wenn er ein TRV ohne Aus-Modus für einen ausgeschalteten Raum parkt (außer bei diesem TRV ist die Option **Mindesttemperatur statt „Aus“ verwenden** eingeschaltet: dann schaltet das Drehen den Raum ein) und wenn das TRV in einen Modus geschaltet wurde, den Better Thermostat nicht nutzt, etwa auto. Eine Drehung wird auch dann übernommen, wenn das TRV direkt danach ausgeschaltet wird oder aus dem Netz fällt.

Drei Einschränkungen bleiben. Die erste: Ein TRV, das wenige Sekunden nach einem Schreibvorgang von Better Thermostat auf einen eigenen Sollwert springt, zum Beispiel zurück auf einen Wert aus seinem eigenen Zeitplan, sieht genauso aus, als hättest du am TRV gedreht. Der Wert wird als dein neues Soll übernommen. Die zweite: Hat Better Thermostat das TRV gerade wieder eingeschaltet, zum Beispiel weil ein Fenster geschlossen wurde, gibt es davon zwei Ausnahmen: in den ersten 30 Sekunden das eigene Maximum des TRV und, bei SwitchBot-TRVs über Matter, in den ersten 60 Sekunden auch 26 °C (79 °F), plus oder minus 0,15 °C. Manche TRVs melden so einen Wert von sich aus. Deshalb schreibt Better Thermostat seinen eigenen Sollwert zurück, und zwar so lange, wie das TRV diesen Wert meldet. Willst du in diesem Moment wirklich einen dieser Werte, stelle ihn an der Thermostat-Entität ein und nicht am TRV. Die dritte: Ein TRV, dessen Kalibrierungsversatz Better Thermostat schreibt, bekommt etwa drei Sekunden später noch einmal seinen Modus gesendet, weil manche Modelle nach dem Schreiben des Offsets ihren Modus verlassen. Schaltest du ein TRV in diesen drei Sekunden von Hand aus, geht es wieder an. Schalte es dann noch einmal aus, und die Änderung bleibt.

## Regelzyklen

Jede Änderung, auf die es ankommt, fordert einen Regelzyklus an, egal ob sie von einem Sensor, einem TRV oder von dir an der Thermostat-Entität kommt. Ein Zyklus liest den aktuellen Zustand aller Entitäten, entscheidet, was jedes TRV tun soll, und schreibt nur, was sich von dem unterscheidet, was das TRV schon hat. Anforderungen, die eintreffen, während ein Zyklus wartet, gehen in ihm auf. Viele Änderungen kurz hintereinander führen so zu einer einzigen Entscheidung.

## Aktualisierungen in festen Abständen

Manches wartet nicht auf eine Zustandsänderung:

| Abstand | Was passiert |
| --- | --- |
| Jede Minute | Die geglättete Raumtemperatur und die Temperaturänderung werden aktualisiert. Die Thermostat-Entität schreibt dafür nur dann einen neuen Zustand, wenn sich einer der beiden Werte in der angezeigten Genauigkeit ändert. Außerdem prüft das Thermostat, welche Sensoren nicht verfügbar sind. Fällt ein Sensor weg, wechselt es so in den [eingeschränkten Modus](/de/faq/degraded-mode), ohne auf ein anderes Ereignis zu warten. |
| Alle 5 Minuten | Ein Regelzyklus läuft, wenn ein TRV einen dieser Kalibrierungsmodi nutzt: Nur externer Sensorversatz, MPC prädiktiv, MPC v2, TPI-Regler oder PID-Regler. |
| Alle 5 Minuten | Der gemeldete Zustand jedes TRV wird mit dem verglichen, was Better Thermostat ihm zuletzt gesendet hat, und der Modus des Klimageräts mit dem Modus, den Better Thermostat dafür gewählt hat. Ein verlorener Schreibvorgang wird noch einmal gesendet. |
| Alle 5 Minuten | Ist für ein TRV die Ventilwartung eingeschaltet, prüft das Thermostat, ob ein Wartungslauf fällig ist. |
| Alle 30 Minuten | Die Raumtemperatur geht noch einmal an TRVs, die eine externe Temperatur annehmen. Ein TRV, das regelmäßige Meldungen erwartet, bekommt so auch dann eine, wenn sich die Raumtemperatur nicht ändert. Solange der Raumsensor keinen Messwert liefert, wird nichts gesendet: Ein TRV wie das Sonoff TRVZB fällt dann auf seinen eigenen Sensor zurück, und der nächste Messwert geht hinaus, sobald der Sensor wieder meldet. |
| Jede Stunde | Vorhersage und aktuelle Temperatur der Wetter-Entität werden gelesen, und es wird erneut geprüft, ob der Sommermodus gilt. |
| Täglich um 5:00 Uhr | Die gedämpfte Temperatur des Außensensors wird geprüft. |

Nach einem Neustart wartet Better Thermostat auf langsame Integrationen, bevor es einen fehlenden Sensor meldet: Die Reparaturmeldung zum eingeschränkten Modus bleibt in den ersten fünf Minuten aus.

## Schreibvorgänge an die TRVs

Schreibvorgänge gehen hinaus, sobald ein Zyklus sie beschließt, mit einer Grenze: Jedes TRV bekommt pro Kanal (Solltemperatur, Offset und Ventil) höchstens alle 30 Sekunden einen Schreibvorgang. Mit der HomematicIP-Option beträgt der Abstand zehn Minuten. Was für die Sicherheit zählt, etwa Frostschutz, das Ausschalten eines TRV oder das Schließen eines Ventils, wird sofort gesendet. Siehe [Warum übernimmt mein TRV eine Änderung verzögert?](/de/faq/common-questions/#why-does-my-trv-pick-up-a-change-with-a-30-second-or-10-minute-delay)

## Die eigenen Entitäten von Better Thermostat

Die Thermostat-Entität und alle Zahlen-, Schalter- und Sensor-Entitäten des Geräts aktualisiert Better Thermostat selbst, sie werden nie abgefragt. Die Sensoren folgen der Thermostat-Entität: Sie aktualisieren sich, sobald sich deren Zustand ändert. Was jede Entität zeigt, steht unter [Entitäten](/de/setup/entities/).
