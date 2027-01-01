---
englishVersion: "3ae2d4627e2c"
title: Presets
description: Was jedes Preset von Better Thermostat bewirkt, mit welcher Temperatur es startet und wie du sie änderst.
---

Ein Preset ist eine Solltemperatur mit einem Namen. Wechselst du von `none` in ein Preset, gilt dessen Temperatur, und Better Thermostat merkt sich dein bisheriges Soll. Wechselst du zurück auf `none`, gilt dieses Soll wieder. Kein Preset bringt einen Zeitplan mit. Von sich aus wählt das Thermostat nur ein einziges Preset: Abwesend, solange niemand da ist. Dafür musst du ihm gesagt haben, [wer im Raum wohnt](/de/setup/presence/).

Zwei Presets sind mehr als eine Temperatur:

- **Schlafen** hält das Ventil ruhig, siehe [Schlafen hält das Ventil ruhig](#sleep-keeps-the-valve-still).
- **Boost** kann von selbst enden, siehe [Wie lange ein Boost dauert](#how-long-a-boost-lasts). Bei manchen Heizkörperthermostaten (TRVs) öffnet er außerdem das Ventil weiter, siehe [Boost steuert das Ventil anders](#boost-drives-the-valve-differently).

## Die Standardwerte

| Preset | Standardwert |
| --- | --- |
| Abwesend | 16 °C |
| Schlafen | 18 °C |
| Eco | 19 °C |
| Zuhause | 20 °C |
| Komfort | 21 °C |
| Aktivität | 22 °C |
| Boost | 24 °C |

Das sind Startwerte, keine festen Bedeutungen. Stellst du Abwesend auf 12 °C, ist Abwesend ein Preset mit 12 °C, solange 12 °C im Temperaturbereich des Thermostats liegen.

## Auswählen, welche Presets erscheinen

Presets schaltest du für jedes Thermostat einzeln frei. Öffne **Einstellungen → Geräte & Dienste → Better Thermostat → Konfigurieren** und hake unter **Aktivierte Presets** die an, die du haben willst. Eine neue Konfiguration startet nur mit Eco. Wählst du Personen oder Präsenzsensoren aus, wird auch Abwesend aktiviert.

Home Assistant prüft den Namen des Presets, bevor Better Thermostat ihn sieht. Rufst du `climate.set_preset_mode` mit einem Preset auf, das du nicht aktiviert hast, schlägt der Aufruf deshalb mit `Die Voreinstellung <name> ist ungültig` fehl, und am Thermostat ändert sich nichts.

## Die Temperatur eines Presets ändern

Jedes aktivierte Preset bekommt eine eigene Zahlen-Entität im Abschnitt *Konfiguration* des Better-Thermostat-Geräts. Sie heißt wie das Preset: Ist Eco aktiviert, gibt es den Zahlenwert `Eco`, meist `number.<your_thermostat>_eco`. Sobald du ihn änderst, gilt für das Preset die neue Temperatur. Ist das Preset gerade aktiv, ändert sich die Solltemperatur des Thermostats sofort.

Solange eine Abwesenheit den Raum in Abwesend hält, gilt der niedrigere von zwei Werten: die Temperatur von Abwesend oder das Soll, zu dem der Raum zurückkehrt. Siehe [Was Vorrang hat](/de/setup/presence/#what-wins-over-what).

Der Wert übersteht einen Neustart. Werte außerhalb von Minimum und Maximum des Thermostats lehnt Home Assistant ab, und beim Aktivieren eines Presets wird das Soll auf diesen Bereich begrenzt. Ein Preset kann also nie eine Temperatur verlangen, die das Gerät nicht erreicht.

Ist ein Klimagerät eingerichtet, hat jedes Preset zwei Zahlenwerte statt einem: `<Preset> Min` enthält das Soll zum Heizen und `<Preset> Max` das Soll zum Kühlen.

## Speichern und Wiederherstellen

Gespeichert wird beim Wechsel *in* ein Preset, und nur von `none` aus:

- Von `none` in ein beliebiges Preset: Das aktuelle Soll wird gespeichert, und die Temperatur des Presets gilt.
- Zwischen zwei Presets: Es wird nichts neu gespeichert. Erhalten bleibt das Soll, das du vor dem ersten Preset hattest.
- Zurück auf `none`: Das gespeicherte Soll gilt wieder und wird danach vergessen.
- Änderst du das Soll von Hand, während ein Preset aktiv ist, wechselt das Thermostat auf `none` und vergisst das gespeicherte Soll. Es bleibt also bei dem Wert, den du gerade eingestellt hast. Mit einem Klimagerät gilt dasselbe für ein Kühl-Soll, das du von Hand einstellst und das vom `Max`-Wert des Presets abweicht.

Der gespeicherte Wert steht im Zustandsattribut `preset_temperature` und wird beim Start wieder eingelesen. Ein Neustart mitten in einer Abwesenheit kostet dich also nicht dein normales Soll.

Ist das zuletzt aktive Preset beim Start des Thermostats nicht mehr aktiviert, etwa weil du es in den Einstellungen aus den Presets entfernt hast, startet das Thermostat auf `none` mit dem gespeicherten Soll. Das ist so, als hättest du selbst zurück auf `none` geschaltet. Bei einem Neustart ohne aktives Preset bleibt kein gespeichertes Soll erhalten.

## Schlafen hält das Ventil ruhig

Ein Heizkörperthermostat macht Geräusche, wenn sein Motor läuft. Solange das Preset Schlafen aktiv ist, stellt Better Thermostat das Ventil deshalb einmal ein und lässt es dann in Ruhe. Es stellt das Ventil nur dann neu ein, wenn der Raum zu weit von der Temperatur für Schlafen abgewichen ist, und höchstens einmal pro Stunde.

Der Zahlenwert **Ventiltoleranz bei Schlafen** im Abschnitt *Konfiguration* des Geräts legt fest, was zu weit ist. Er steht anfangs auf 1 °C, auch bei Thermostaten, die du schon vorher hattest. Bei einer Temperatur von 18 °C für Schlafen ruht das Ventil dann, solange der Raum zwischen 17 °C und 19 °C liegt.

| Ventiltoleranz bei Schlafen | Was Schlafen macht |
| --- | --- |
| `0` | Das Ventil wird geregelt wie in jedem anderen Preset: am nächsten an der Temperatur, mit den meisten Bewegungen. |
| `0,5` bis `3` °C | Das Ventil ruht, bis der Raum weiter als diesen Wert von seinem Soll entfernt ist. Ein höherer Wert bedeutet weniger Bewegungen und einen Raum, der weiter abweichen kann. |

Der Wert lässt sich in Schritten von 0,5 °C (0,9 °F) einstellen. Eine Aktion kann einen Wert zwischen `0` und dem ersten Schritt senden; er zählt dann als dieser Schritt. In simulierten Nächten bewegte eine Toleranz von 0,1 °C das Ventil 1,3- bis 3,4-mal so oft wie 0,5 °C und hielt den Raum höchstens 0,2 °C näher am Soll. Bewegt sich das Ventil für dich immer noch zu oft, stell den Wert höher.

Ist der Raum zu Beginn von Schlafen wärmer als erlaubt, schließt das Ventil und bleibt zu, bis der Raum zu kalt ist.

Eine Korrektur führt immer nur zurück: Ist der Raum zu kalt geworden, kann das Ventil weiter öffnen. Ist er zu warm geworden, kann es schließen. Ein Heizkörper reagiert träge. Der Raum kann deshalb etwas über die Toleranz hinauslaufen, bevor eine Korrektur wirkt.

Diese Ereignisse bewegen das Ventil auch während Schlafen:

- **Du änderst das Soll**, durch eine neue Temperatur für Schlafen oder am TRV.
- **Ein Fenster oder eine Tür geht auf.** Die TRVs schalten ab und bekommen eine neue Einstellung, sobald wieder geschlossen ist.
- **Die Außentemperatur** schaltet die Heizung aus oder ein.
- **Der Raumsensor fällt aus.** Die eigenen Sensoren der TRVs übernehmen, und das Ventil wird geregelt wie in jedem anderen Preset, bis der Sensor wieder da ist.
- **Home Assistant startet neu.** Der erste Regelzyklus stellt das Ventil neu ein.

**Die Ventilwartung wartet.** Wird ein Lauf während Schlafen fällig, verschiebt Better Thermostat ihn bis zum Ende von Schlafen, auch bei ausgeschalteter Heizung. Nach 24 Stunden läuft die Wartung trotzdem, damit die Ventile auch in einem Raum bewegt werden, der immer auf Schlafen steht. Die Aktion [`better_thermostat.run_valve_maintenance`](/de/setup/actions-and-conditions/#better_thermostatrun_valve_maintenance) startet sofort.

**Die angezeigte Aktion richtet sich nach dem Ventil.** `hvac_action` steht auf *heating*, solange ein Ventil des Raums offen ruht, und auf *idle*, solange alle geschlossen ruhen, auch wenn der Raum sein Soll über- oder unterschreitet. Ein Heizkessel, der dieser Aktion folgt, läuft, solange ein Ventil Wärme hereinlässt, und wird nicht angefordert, wenn alle Ventile zu sind. Gibt es im Raum auch ein TRV, das nicht ruht, zum Beispiel eines mit *Keine Kalibrierung*, richtet sich die Aktion bei geschlossenen Ventilen nach der Raumtemperatur, wie außerhalb von Schlafen.

Wie ruhig der Motor wird, hängt vom Kalibrierungstyp ab:

- **Direkte Ventilsteuerung:** Better Thermostat hält die Öffnung, und der Motor steht still. Dafür brauchst du einen Kalibrierungsmodus, der das Ventil ansteuert. Mit `Aggressiv` und `Nur externer Sensorversatz` gilt der nächste Punkt.
- **Zieltemperaturbasiert** und **Versatzbasiert:** Das TRV steuert seinen Motor selbst. Better Thermostat sendet ihm keine neuen Werte mehr, und damit entfallen die meisten Bewegungen. Ein Ventil, das geschlossen bleiben soll, bekommt einen Sollwert am unteren Ende der Toleranz oder darunter. Es öffnet also nur dann vorzeitig, wenn das TRV kälter misst als der Raum. Solange das Ventil offen ist, kann das TRV es weiterhin selbst nachstellen.
- **Keine Kalibrierung:** Das TRV regelt allein, hier ändert sich nichts.

**Mit MPC v2 lernt Schlafen aus vergangenen Nächten.** Im Kalibrierungsmodus `(KI) MPC v2 (QP + Kalman, experimentell)` merkt sich Better Thermostat, wie weit der Raum am Ende von seinem Soll entfernt war, während das Ventil ruhte. Beim nächsten Mal öffnet es das Ventil etwas mehr oder weniger. Jede Nacht korrigiert die Hälfte dessen, was noch gefehlt hat. Eine ungewöhnliche Nacht ist so bald vergessen.

- **Was zählt:** die Zeit vom Beginn von Schlafen bis zur ersten Unterbrechung, etwa durch ein offenes Fenster, einen Neustart oder eine Korrektur. Sie muss mindestens zwei Stunden lang sein. Betrachtet werden höchstens die ersten acht, weil danach die Sonne den Raum wärmen kann. Du kannst also vor dem Schlafengehen und am Morgen lüften.
- **Was nicht zählt:** eine Nacht, in der der Raumsensor ausfiel oder keine Wärme ankam.
- **Wann es nicht helfen kann:** wenn Schlafen in einem viel zu warmen Raum beginnt. Das Ventil schließt dann zuerst und muss später ohnehin öffnen.
- **Je Temperatur ein eigenes Gedächtnis:** Die Nächte werden je Solltemperatur gemerkt, in Schritten von 0,5 °C. Änderst du die Temperatur für Schlafen, lernt Better Thermostat neu. Gehst du zurück, nutzt es wieder das alte Gedächtnis.

Der Diagnosesensor [**MPC v2 Korrektur für Schlafen**](/de/setup/entities/#mpc-v2) zeigt, was gelernt wurde. Die Aktion [`better_thermostat.reset_sleep_learnings`](/de/setup/actions-and-conditions/#better_thermostatreset_sleep_learnings) löscht es, zum Beispiel nachdem du den Heizkörper getauscht hast.

Der Binärsensor **Ventil ruht** zeigt, ob das Ventil gerade ruht. Sein Attribut `set_at` enthält den Zeitpunkt der letzten Einstellung.

## Wie lange ein Boost dauert

Der Zahlenwert **Boost-Dauer** im Abschnitt *Konfiguration* des Geräts legt fest, wie viele Minuten ein Boost dauert. Es gibt ihn, solange das Preset Boost aktiviert ist. Mit einer Dauer endet ein Boost, sobald einer dieser Fälle eintritt:

- **Die Zeit ist um.** Die Dauer zählt ab dem Moment, in dem du Boost auswählst.
- **Der Raum ist warm.** Die Raumtemperatur hat die Boost-Temperatur erreicht. Dafür muss der Raum während des Boosts irgendwann kälter gewesen sein. Wählst du Boost in einem Raum, der schon warm genug ist, läuft der Boost deshalb die volle Zeit und endet nicht sofort.

Zwei Dinge bestimmen, wann der Raum als warm gilt:

- **Der Zieltemperatur-Offset zählt mit.** Bei einem Offset von 2 °C und einer Boost-Temperatur von 24 °C heizt das Thermostat den Raum auf 26 °C, und der Boost endet bei 26 °C.
- **Nur dein Raumtemperatursensor zählt.** Solange er keinen Messwert liefert, endet der Boost erst, wenn die Zeit um ist. War der Sensor weniger als etwa zwei Minuten weg, zählen seine Messwerte sofort wieder. Nach einem längeren Ausfall wartet Better Thermostat, bis der Sensor etwa fünf Minuten lang ohne neue Lücke Messwerte geliefert hat.

Danach kehrt das Thermostat zu dem Preset zurück, das vor dem Boost aktiv war. Gab es keines, kehrt es zu dem Soll zurück, das du selbst eingestellt hattest. Mit 60 Minuten steht der Raum nach einem Boost aus Eco heraus also spätestens nach einer Stunde wieder auf Eco. Wählst du einen Boost, während [niemand da ist](/de/setup/presence/), ist der Raum danach wieder abgesenkt. Ist inzwischen jemand zurück, gilt die Einstellung von vor der Abwesenheit.

| Boost-Dauer | Was ein Boost macht |
| --- | --- |
| `0` | Läuft, bis du ihn beendest, egal wie warm der Raum wird. |
| `5` bis `1440` | Endet von selbst, spätestens nach einem Tag. |

Ein Thermostat, das du jetzt einrichtest, startet mit 120 Minuten. Ein Thermostat, das es schon vor dieser Einstellung gab, bleibt auf `0`. Seine Boosts laufen also, bis du sie beendest. Stell den Wert ein, um das zu ändern.

Während ein Boost läuft:

- **Wähle Boost noch einmal**, um die Zeit neu zu starten. Das Preset, zu dem er zurückkehrt, bleibt dasselbe.
- **Ändere den Zahlenwert**, um den laufenden Boost zu verkürzen oder zu verlängern. Auch die neue Dauer zählt ab dem Beginn des Boosts. Ist sie schon abgelaufen, endet der Boost innerhalb einer Minute.
- **Wähle ein anderes Preset, stell ein Soll ein oder dreh am TRV**, um den Boost selbst zu beenden. Was du gewählt hast, bleibt dann, und das Thermostat kehrt später nicht zum früheren Preset zurück. Eine Ausnahme ist ein Soll, das der Boost-Temperatur entspricht: Es ändert nichts, der Boost läuft weiter und endet wie vorher von selbst.

Die Zeit läuft weiter, während ein Fenster offen ist, während die Heizung aus ist und über einen Neustart von Home Assistant hinweg. Schaltest du die Heizung während eines Boosts aus, bleibt sie aus, wenn der Boost endet.

Das Attribut `boost_ends_at` des Thermostats enthält den Zeitpunkt, zu dem der laufende Boost spätestens endet. Ist ein Boost von selbst zu Ende gegangen, steht im Logbuch *Boost beendet*, ebenso in den Sensoren **Letzte Sollwertänderung** und **Letzte Modusänderung**. Siehe [Entitäten](/de/setup/entities/#boost-duration).

## Boost steuert das Ventil anders

Ein Boost hat eine [Dauer](#how-long-a-boost-lasts), und er ändert auch, wie das Ventil gesteuert wird. Das gilt aber nur, wo Better Thermostat das Ventil direkt steuern kann: mit dem Kalibrierungstyp *Direkte Ventilsteuerung* und einem Kalibrierungsmodus, der das Ventil ansteuert. Dann hält Boost das Ventil auf dem Wert von *Maximale Ventilöffnung* (100 %, wenn du dieses TRV nicht begrenzt hast), solange der Raum unter dem Soll liegt, statt es auf dem Weg dorthin allmählich zu drosseln. In einem Modus, der nur Sollwerte sendet (`Aggressiv`, `Nur externer Sensorversatz`, `Keine Kalibrierung`), sendet Boost dem TRV dessen höchsten Sollwert und lässt das Ventil in Ruhe. Bei den anderen Kalibrierungstypen ist Boost nur seine Temperatur und sonst nichts.

## Umstieg von den alten Aktionen zum Speichern und Wiederherstellen

Die drei Aktionen von Better Thermostat, die ein vorübergehendes Soll gesetzt und wiederhergestellt haben, wurden in 1.8.0 entfernt. Der oben beschriebene Mechanismus ersetzt sie. [Zeitplan und Nachtmodus](/de/deep-explanations/schedule-and-night-mode/) listet zu jeder entfernten Aktion auf, was du stattdessen aufrufst.
