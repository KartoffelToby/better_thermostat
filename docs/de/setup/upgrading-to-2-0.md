---
englishVersion: "af6c4727ddd6"
title: Upgrade von 1.9 auf 2.0
sidebar:
    order: 7
description: Was aus Better Thermostat 1.9 erhalten bleibt, was du vielleicht ändern musst und was sich in 2.0 anders verhält.
---

Deine Räume, Entitäten und gelernten Werte bleiben in 2.0 erhalten. Du musst
nichts neu einrichten. Die meisten Änderungen betreffen die Frage, wie Better
Thermostat reagiert, wenn ein Sensor, ein Thermostat oder der Wetterdienst nicht
mehr antwortet. Diese Seite vergleicht 2.0 mit 1.9.3, der letzten Version von 1.9.
Nutzt du 1.9.2 oder älter, lies auch [Schon in 1.9.3 enthalten](#already-in-193):
Diese Änderungen bekommst du mit dem Upgrade ebenfalls.

## Vor dem Upgrade

- **Home Assistant 2026.11.0 oder neuer ist Pflicht.** 1.9.3 läuft ab
  2026.9.0, 1.9.2 und älter ab 2026.7.2. Aktualisiere zuerst Home Assistant.
- **Lege ein Backup von Home Assistant an.** Du kannst auch ohne Backup zu 1.9.3
  zurück (siehe [Zurück zu 1.9](#going-back-to-19)), aber mit Backup ist es
  sicherer.

## Was erhalten bleibt

- **Konfiguration:** Jeder Raum behält seine Einstellungen. Beim ersten Start
  verschiebt 2.0 die Einstellungen jedes Raums aus den Daten des Eintrags in seine
  Optionen. Die Werte bleiben gleich. Nur 1.9.3 und neuer lesen sie dort, siehe
  [Zurück zu 1.9](#going-back-to-19).
- **Entitäten:** Die Entitäts-IDs und ihr Verlauf bleiben gleich, bis auf die
  Sensoren unter [Entfernte Sensoren](#removed-sensors).
- **Gelernte Werte:** Heizleistung, Wärmeverlust und der Zustand von PID, TPI, MPC
  und MPC v2 machen dort weiter, wo 1.9 aufgehört hat. Ab 2.1 gibt es eine Ausnahme:
  PID-Verstärkungen aus dem Auto-Tuning, siehe [Änderungen in 2.1](#changes-in-21).
- **Dienste:** Es gibt dieselben drei Dienste mit denselben Feldern.
- **Kalibrierungsmodi:** Die Liste der Modi und der Standard (KI zeitbasiert)
  sind gleich. Dein gewählter Modus bleibt gewählt.

## Was du vielleicht ändern musst

### Entfernte Sensoren

2.0 entfernt beim ersten Start diese Sensoren:

- **Sun Intensity Heatup**, den Diagnosesensor für die Sonnenintensität, den jedes
  Thermostat hatte. Kein Regler liest ihn, und 2.0 hat keinen Ersatz dafür.
- **PID Kp, PID Ki und PID Kd**, die Sensoren eines Thermostats mit dem
  Kalibrierungsmodus PID. Die Zahlen-Entitäten *PID Kp (Proportional)*, *PID Ki
  (Integral)* und *PID Kd (Differential)* bleiben und zeigen die aktuellen
  Verstärkungen.

Nutzt eine Dashboard-Karte, ein Template oder eine Automation einen dieser
Sensoren, erscheint er dort als nicht verfügbar. Stelle die PID-Sensoren auf die
Zahlen-Entitäten um und entferne den Sensor für die Sonnenintensität.

### Templates und Automationen

- **`saved_temperature` gibt es nicht mehr.** Die Climate-Entität hat dieses
  Attribut nicht mehr. Nichts in 1.9 hat es gesetzt, es enthielt also immer nur
  einen alten Wert oder gar nichts. Die Temperatur, zu der ein Preset zurückkehrt,
  steht weiter in `preset_temperature`.
- **`last_change` gibt es nicht mehr.** Die Climate-Entität hat dieses
  Attribut nicht mehr. 1.9 hat es einmal beim Start gesetzt, auf zwei Stunden vor
  dem Start, und nie aktualisiert. Es hat also nie gezeigt, wann sich etwas geändert
  hat. Wann die Entität zuletzt ihren Zustand gewechselt hat, hält Home Assistant in
  ihrer Eigenschaft `last_changed` fest, in einem Template zum Beispiel mit
  `states.climate.living_room.last_changed`.
- **Ungültige Dienstaufrufe schlagen jetzt fehl.** Setzt du einen anderen HVAC-Modus
  als Heizen, Heizen/Kühlen oder Aus, oder eine Temperatur, die keine Zahl ist, gibt
  es einen Fehler. 1.9 hat solche Aufrufe protokolliert und ignoriert. Eine
  Automation, die solche Werte gesendet hat, zeigt den Fehler jetzt in ihrem Trace.
- **Schlüssel in den Lernattributen heißen anders.** In `heating_cycle_last`
  heißt `delta_t` jetzt `delta_kelvin`, `temp_start` `start_temperature`,
  `temp_peak` `peak_temperature` und `rate_c_min` `rate_kelvin_per_min`. In
  `heat_loss_cycle_last` heißt `temp_start` jetzt `start_temperature` und
  `temp_min` `min_temperature`. In `heat_loss_stats` heißt `dT` jetzt
  `delta_kelvin`. Die Werte sind dieselben. Ein Template, das einen alten Schlüssel
  liest, bekommt nichts und muss den neuen verwenden.
- **Die Preset-Attribute verlieren das Präfix `bt_`.** `bt_preset_cool_temperature`,
  `bt_preset_cool_temperatures` und `bt_preset_heat_temperatures` heißen jetzt
  `preset_cool_temperature`, `preset_cool_temperatures` und
  `preset_heat_temperatures`. 2.x veröffentlicht auch die alten Namen mit
  denselben Werten, Templates funktionieren also weiter. Stelle sie vor 3.0 auf die
  neuen Namen um, denn 3.0 lässt die alten weg.
- **Zwei weitere Attribute heißen nach demselben Muster anders.** `external_temp_ema`
  heißt jetzt `room_temperature_filtered`, und `temp_slope_K_min` heißt jetzt
  `temperature_slope_kelvin_per_min`. 2.x veröffentlicht auch die alten Namen,
  3.0 lässt sie weg. Der Recorder speichert keines der beiden Attribute, weder unter
  dem alten noch unter dem neuen Namen: Ihren Verlauf findest du bei den Sensoren
  Temperatur-EMA und Temperaturänderung.
- **Die Diagnoseattribute von PID und MPC v2 schreiben ihre Einheiten aus.**
  `pid_e_K` heißt jetzt `pid_error_kelvin`, `pid_meas_smooth_C`
  `pid_measurement_filtered`, `pid_d_meas_K_per_min`
  `pid_measurement_slope_kelvin_per_min`, `pid_dt_s` `pid_dt_seconds`,
  `mpc_v2_D_hat_K_per_min` `mpc_v2_disturbance_kelvin_per_min`,
  `mpc_v2_tau_room_min` `mpc_v2_tau_room_minutes` und `mpc_v2_group_valve_pct`
  `mpc_v2_group_valve_percent`. 2.x veröffentlicht auch die alten Namen, 3.0
  lässt sie weg.
- **Weitere Diagnoseattribute heißen anders.** `mpc_v2_T_room_hat` heißt jetzt
  `mpc_v2_room_temperature_estimate`, `mpc_v2_T_rad_hat`
  `mpc_v2_radiator_temperature_estimate`, `mpc_v2_coupling_rad_room`
  `mpc_v2_radiator_room_coupling` und `heating_power_norm`
  `heating_power_normalized`. 2.x veröffentlicht auch die alten Namen, 3.0 lässt
  sie weg.

### Klimageräte

Die Option für den Mindestabstand zwischen wiederholten Befehlen an das Klimagerät
(„Minimum seconds between repeated cooler commands“) gibt es nicht mehr.
Better Thermostat hält einen unveränderten Befehl für Temperatur oder Modus jetzt
zurück, wenn es denselben Wert vor weniger als 240 Sekunden gesendet hat. Das schont
den Kompressor. Hat das Klimagerät einen Modus seit diesem Befehl von sich aus
verlassen, durch seine Fernbedienung oder einen Ausfall, wird er sofort noch einmal
gesendet, aber nur einmal in diesen 240 Sekunden. Ein geänderter Wert geht mit dem
nächsten Regelzyklus hinaus. Ist der vorige Befehl fehlgeschlagen, wartet er nach
diesem Fehler mindestens 30 Sekunden. Ein fehlgeschlagener Befehl wird mit einer
eigenen, wachsenden Pause wiederholt, von 30 Sekunden bis zu 30 Minuten. Du musst
nichts tun. Ein Wert, den du früher eingestellt hast, wird ignoriert.

## Was sich anders verhält

### Ein Fenster- oder Türsensor meldet nichts mehr

1.9 hat einen nicht verfügbaren Fenster- oder Türsensor als **offen** behandelt: Das
Heizen pausierte, bis der Sensor zurück war. 2.0 behandelt ihn als **geschlossen**.
Der Raum heizt also weiter, und die Reparaturmeldung zum
[eingeschränkten Modus](/de/faq/degraded-mode/) nennt den Sensor.

Hat bisher ein Fenstersensor mit leerer Batterie dein Heizen gestoppt und hast du
dich darauf verlassen, dann behalte die Batteriestände im Auge.

### Der Raumtemperatursensor meldet nichts mehr

1.9.3 wechselte nach zwei Minuten ohne Messwert zur eigenen Temperatur des ersten
Thermostats und kehrte zurück, sobald sich der Raumsensor wieder meldete. Fehlte auch
die Temperatur der Thermostate, regelte es mit dem letzten Messwert weiter. 2.0 stuft
schrittweise zurück:

1. Nach etwa zwei Minuten ohne Messwert regelt es nach dem Durchschnitt der
   Temperaturen, die die Thermostate selbst messen.
2. Ist gar keine Temperatur nutzbar, passt es nichts mehr an und behält den
   letzten Zustand.
3. Hat der Raumsensor fünf Minuten lang stabil gemeldet, kehrt es zur normalen
   Regelung zurück.

Die Climate-Entität zeigt die aktuelle Stufe in `control_mode` (`optimal`,
`sensor_fallback` oder `hold`) und in `degraded_for_seconds`, wie lange sie schon
eingeschränkt läuft. Der eigene Sensor eines Thermostats sitzt direkt am heißen
Ventil. Solange der Ersatz läuft, ist die Regelung deshalb weniger genau.

### Sommermodus mit Außensensor

1.9 hat die Messwerte des Außensensors pro Kalendertag gemittelt, für heute
und gestern. Jeder Messwert zählte einmal. Ein Sensor, der oft meldet, während ihn
die Sonne aufheizt, zog den Durchschnitt also nach oben, und um Mitternacht sprang
der Durchschnitt. 2.0 dämpft die Messwerte über die Zeit: Jeder Messwert zählt so
lange, wie er aktuell war, und ältere Messwerte klingen mit einer Zeitkonstante von 24
Stunden ab. Ein warmer Nachmittag allein schaltet die Heizung nicht mehr ab, und
ein einzelner warmer Messwert wirkt sich erst nach Stunden aus.

Der Sommermodus hat jetzt auch einen Abstand zum Zurückschalten. Er beginnt, wenn die
Außentemperatur die Schwelle erreicht, und endet, sobald sie 1 °C (1,8 °F) darunter
liegt, beim Außensensor wie bei der Wetter-Entität. 1.9 schaltete direkt an der
Schwelle zurück. Siehe [Sommermodus](/de/deep-explanations/summer-mode/).

Bei der Wetter-Entität ändert sich dasselbe. 1.9 verglich ihre aktuelle
Temperatur so, wie sie war: Eine kalte Nacht ließ das Heizen wieder anlaufen, und der
Nachmittag stoppte es erneut. 2.0 dämpft sie wie die Messwerte eines Außensensors.
Von einer täglichen Vorhersage mittelte 1.9 außerdem nur die Höchstwerte und lag damit
mehrere Grad zu warm. 2.0 nimmt den Mittelwert aus Höchst- und Tiefstwert jedes Tages.
Beide Zahlen stehen jetzt für ganze Tage samt der Nächte und liegen mehrere Grad
niedriger als vorher. Mit deiner bisherigen Schwelle beginnt der Sommermodus im Frühjahr
später und endet im Herbst früher. Heizt der Raum jetzt an Tagen, die für dich warm
sind, senke die Schwelle.

### Kleinere Änderungen

- **Kalibrierungs-Offsets in °F:** Zeigt Home Assistant die Zahl für einen
  Kalibrierungs-Offset in °F, etwa bei eQ-3 Bluetooth und Plugwise, wird sie jetzt als
  der Offset gelesen und geschrieben, der sie ist. Der Eingang des Sonoff TRVZB für die
  externe Temperatur bekommt die Raumtemperatur in der Einheit, die er anzeigt. 1.9.3
  hat beides nicht umgerechnet.
- **Konfigurationsparameter von Z-Wave JS**, die Zehntel oder Hundertstel Grad
  Celsius zählen, werden in dieser Einheit gelesen und geschrieben. Parameter 8, der
  Temperatur-Offset von Eurotronic Spirit und Aeotec ZWA021, zählt Zehntelgrad. Von
  jedem Offset, den 1.9.3 geschrieben hat, kam deshalb nur ein Zehntel an. Sein
  reservierter Wert -128 (externer Sensor) wird als kein Offset gelesen und nie
  geschrieben. Home Assistant legt den Parameter deaktiviert an. Aktiviere ihn und
  lade Better Thermostat neu, um beim Spirit den Typ Versatzbasiert zu nutzen.
- **`min_temp` und `max_temp`** an der Climate-Entität umfassen jetzt den Heiz- und
  den Kühlbereich zusammen.

## Was neu ist

- **Sensoren für MPC v2:** Thermostate mit dem Kalibrierungsmodus MPC v2 bekommen
  vier Diagnosesensoren: virtuelle Temperatur, Kopplung, Störgröße und
  Raumzeitkonstante.
- **Attribute der Climate-Entität:** `control_mode` und `degraded_for_seconds` (siehe
  oben) und `calibrator_health`, das für jedes Thermostat angibt, ob sein
  Regler in Ordnung ist.

## Änderungen in 2.1

Diese Änderungen gelten, wenn du von 2.0 aktualisierst, und auch, wenn du von
1.9 direkt auf 2.1 gehst.

**Das PID-Auto-Tuning gibt es nicht mehr.** Der PID-Regler läuft jetzt mit festen
Verstärkungen. Das betrifft nur Thermostate mit dem Kalibrierungsmodus PID:

- Verstärkungen, die das Auto-Tuning gelernt hat, entfallen.
- Verstärkungen, die bei ausgeschaltetem Auto-Tuning gesetzt wurden, bleiben. 2.0
  speicherte sie für jede Solltemperatur getrennt. 2.1 hat einen Satz pro
  Heizkörperthermostat (TRV) und berücksichtigt nur Sätze, die bei ausgeschaltetem
  Auto-Tuning entstanden sind. Es nimmt den Satz für die aktuelle Solltemperatur. Gibt
  es keinen, nimmt es den, der wohl zuletzt benutzt wurde (nach einem Neustart des
  Hosts ist das eine bestmögliche Schätzung). Gibt es gar keinen solchen Satz, startet
  das TRV mit den Standardwerten (Kp 60, Ki 0,01, Kd 2000). Brauchst du bestimmte
  Verstärkungen, notiere sie vor dem Update.
- Der Schalter *PID Auto Tune* ist entfernt. Nimm ihn aus Dashboards und
  Automationen heraus, die ihn verwenden.

Um die gelernten Verstärkungen zu behalten, schalte *PID Auto Tune* vor dem Update aus.
Das friert die Verstärkungen ein, die bei der aktuellen Solltemperatur gelten, und 2.1
übernimmt sie. Du kannst sie jederzeit über die drei PID-Zahlen-Entitäten ändern, siehe
[PID einstellen](/de/calibration_algorithms/#tuning).

**`active_overrides` hat einen neuen Wert.** Das Attribut des Thermostats enthält
`learning_held_by_airing`, solange ein Fenster oder eine Tür offen ist und solange
sich der Raum danach erholt, bis zu zwei Stunden lang. Zählt eine Automation die
Einträge, um einen vergessenen Schalter zu bemerken, lass diesen Wert aus, wie im
[aktualisierten Beispiel](/de/setup/entities/). Warum das Lernen wartet, steht unter
[Nach dem Lüften](/de/setup/pause-learning/#after-airing-the-room).

## Schon in 1.9.3 enthalten

Mit 1.9.3 kamen diese Änderungen in die Reihe 1.9. Kommst du von 1.9.2 oder
älter, bekommst du sie mit 2.0.

- **Ein Thermostat in mehr als einem Raum.** Ein Thermostat (TRV) kann nur zu
  einem Better Thermostat gehören. Legst du einen Raum an oder fügst einem Raum ein
  Thermostat hinzu, wird das abgelehnt, wenn schon ein anderes Better Thermostat dieses
  Thermostat steuert. Teilen sich bestehende Räume bereits eines, laufen sie weiter, aber
  Home Assistant zeigt die Reparaturmeldung „wird von mehr als einem Better Thermostat
  gesteuert“. Entferne das Thermostat aus allen Räumen bis auf einen. Die
  Reparaturmeldung verschwindet dann von selbst.
- **Geräte-Auslöser feuern seltener.** „Thermostat wechselt in Heizmodus“,
  „Thermostat stoppt Heizung“, „Fenster geöffnet“ und „Fenster geschlossen“ lösen nur
  noch bei einer echten Änderung aus. Wird ein Thermostat oder Sensor nicht verfügbar
  und kommt zurück, löst das nichts mehr aus. Hat sich eine Automation darauf verlassen,
  nimm stattdessen die Verfügbarkeit als Auslöser.
- **Entitäten eines Kalibrierungsmodus, den du nicht mehr nutzt, werden entfernt.**
  Stellst du ein Thermostat auf einen anderen Kalibrierungsmodus um, verschwinden die
  Entitäten des alten Modus, etwa die PID-Zahlen und -Schalter. 1.9.2 ließ sie als
  nicht verfügbar zurück.
- **Der Raumtemperatursensor meldet nichts mehr.** Nach zwei Minuten ohne
  Messwert regelt der Raum nach der Temperatur, die ein Thermostat selbst misst.
  1.9.2 regelte mit dem letzten Messwert weiter. 2.0 verfeinert das noch, siehe
  [oben](#the-room-temperature-sensor-stops-reporting).
- **Ein Thermostat kommt nach einem Neustart nicht zurück.** 1.9.2 wartete auf
  jedes Thermostat. Kam eines nie zurück, blieb der ganze Raum ungeregelt, samt
  Fenstern und Sensoren. Jetzt startet der Raum nach einer Karenzzeit von zwei
  Minuten mit den Thermostaten, die antworten. Das fehlende kommt dazu, sobald es sich
  meldet.
- **Der Wetterdienst fällt aus.** 1.9.2 schaltete das Heizen ein, sobald eine
  Vorhersage fehlschlug. Better Thermostat behält seine letzte Entscheidung jetzt drei
  Stunden lang. Lautete sie, nicht zu heizen, heizt es danach wieder, mit dem Eintrag
  „Heizen fortgesetzt, da die Wettervorhersage nicht verfügbar ist“ im
  Logbuch.
- **Ein Thermostat lehnt Befehle immer wieder ab.** 1.9.2 wiederholte einen
  fehlgeschlagenen Regelzyklus sofort, immer wieder. Better Thermostat verdoppelt jetzt
  nach jedem Fehler die Pause, bis auf höchstens fünf Minuten. Mit der HomematicIP-Option
  kann ein neuer Versuch durch die zehn Minuten zwischen zwei Schreibvorgängen länger
  warten. Kommt ein Versuch durch, oder gibt es eine neue Solltemperatur oder einen neuen
  HVAC-Modus, beginnt die Pause wieder von vorn.
- **Solltemperaturen** werden beim Setzen auf den Bereich des Raums begrenzt und auf
  seine Schrittweite gerundet.
- **Fahrenheit-Systeme** zeigen Zehntelgrad, und `target_temp_step` ist das
  Attribut von Home Assistant selbst, in °F. 1.9.2 überschrieb es mit der Schrittweite
  in °C.
- **Die direkte Ventilsteuerung** gibt es auch für ein Sonoff TRVZB außerhalb von
  Zigbee2MQTT, etwa für eines, das über ZHA angelernt ist, solange seine Ventilöffnung
  als aktivierte Zahlen-Entität am selben Gerät erscheint.

## Zurück zu 1.9

Geh zurück auf **1.9.3 oder neuer**. 2.0 speichert die Einstellungen eines Thermostats
in den Optionen des Eintrags statt in seinen Daten, und 1.9.3 ist die erste Version von
1.9, die sie dort liest. Installiere sie wieder über HACS, dann behältst du deine Räume
und die gelernten Werte. Änderst du in 1.9.3 eine Einstellung, übernimmt 2.0 den
geänderten Wert, wenn du wieder aktualisierst.

1.9.2 und älter lesen die Einstellungen nur am alten Ort. Sie laden deine
Räume ohne Thermostate und Sensoren, und wenn du dort die Einstellungen speicherst,
überschreibst du, was 2.0 gespeichert hat.

Was du beim Zurückgehen verlierst:

- **MPC v2 lernt wieder von vorn.** 1.9 kann den Zustand des Reglers nicht lesen, den
  2.0 speichert, und verwirft auch das Raummodell und die Temperaturfilter, die
  nur 2.0 behält. Alles andere Gelernte bleibt.
- **Die Änderungen im Verhalten auf dieser Seite sind rückgängig.** 1.9 behandelt
  zum Beispiel einen nicht verfügbaren Fenstersensor wieder als offen.
