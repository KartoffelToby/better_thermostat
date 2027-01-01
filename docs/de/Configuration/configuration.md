---
englishVersion: "0e6452763fea"
title: Referenz aller Einstellungen
description: Alle Felder auf Seite 1 und Seite 2 von Better Thermostat einzeln erklärt, mit konkreten Beispielen, was jede Einstellung tut und bewirkt.
slug: de/configuration
---

Einen neuen Raum legst du unter **Einstellungen → Geräte & Dienste → Integrationen → + Integration hinzufügen → Better Thermostat** an, oder du klickst hier:

[![Öffne deine Home-Assistant-Instanz und richte eine neue Integration ein.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=better_thermostat)

Um einen vorhandenen Raum später zu ändern, öffne **Einstellungen → Geräte & Dienste → Better Thermostat** und klicke neben dem Raum auf das Zahnrad (**Konfigurieren**).

:::tip[Du richtest gerade deinen ersten Raum ein?]
Beginne mit dem kurzen **[Rundgang durch den Einrichtungsdialog](/de/setup/configuration-walkthrough/)** oder den **[Empfohlenen Einstellungen](/de/optimal-settings/recommended-settings/)**. Komm hierher zurück, wenn du die genauen Regeln einer bestimmten Option brauchst.
:::

---

## Erster Schritt

Auf Seite 1 legst du den Raum, seine Sensoren, das Totband (`Toleranz`) und die Presets fest.

### Raum und Klima-Entitäten

#### `Name` *(Pflichtfeld)*
- **Was es tut:** Legt den Anzeigenamen und die anfängliche Entitäts-ID deines virtuellen Thermostats fest (z. B. `Living Room` → `climate.living_room`).

#### `Das reale Thermostat` *(Pflichtfeld)*
- **Was es tut:** Ein oder mehrere Heizkörperthermostate (TRVs, `climate.*`) in diesem Raum.
- **Räume mit mehreren TRVs:** Wähle hier alle TRVs des Raums zusammen aus, damit Better Thermostat sie als eine Gruppe steuert. Ein anderes Better Thermostat lässt sich hier nicht auswählen. `climate`-Entitäten ohne beschreibbare Solltemperatur werden abgelehnt.

#### `Raumtemperatursensor` *(Pflichtfeld)*
- **Was es tut:** Das eigenständige Thermometer (`sensor.*`) im Aufenthaltsbereich des Raums (`1,2–1,5 m` hoch, entfernt von Heizkörpern, Sonne und Zugluft).
- **Wenn er ausfällt oder ungültige Werte meldet:** Nach 2 Minuten ohne gültigen Messwert zwischen `-50 °C` und `60 °C` weicht Better Thermostat kontrolliert auf den Mittelwert der eingebauten TRV-Thermometer aus (`sensor_fallback`). Das kann bis zu 3 Minuten dauern, wenn sonst nichts eine Aktualisierung auslöst, denn die Prüfung läuft einmal pro Minute. Voraussetzung ist, dass mindestens ein TRV eine brauchbare Temperatur meldet. Tut das nach Ablauf der Frist keines, geht die Regelung stattdessen auf `hold`. Eine Reparaturmeldung zum [eingeschränkten Modus](/de/faq/degraded-mode/), die von selbst wieder verschwindet, erscheint nur, wenn der Zustand des Raumsensors `unavailable` oder `unknown` ist. Zahlenwerte außerhalb des Bereichs lösen `sensor_fallback` aus, ohne diese Reparaturmeldung zu erzeugen.

#### `Klimagerät AC (optional)`
- **Was es tut:** Nimmt ein Klimagerät oder eine andere kühlende `climate`-Entität zu deinen Heizkörpern hinzu.
- **Was sich damit ändert:**
  - Better Thermostat steuert Heizen und Kühlen über eine Karte, sodass Heizkörper und Klimagerät nie gegeneinander arbeiten.
  - Aktivierte Presets haben statt eines Temperaturreglers ein Paar aus **`Min` (Heizen)** und **`Max` (Kühlen)** ([Presets](/de/setup/presets/)).
  - Ein eingebauter **Taktschutz von 4 Minuten (240 s) für den Kompressor** liegt zwischen zwei Kühlläufen.
- **Ein Klimagerät, das heizen und kühlen kann:** Wähle dieselbe `climate`-Entität hier und bei den TRVs aus. Better Thermostat schaltet sie auf `cool`, wenn der Raum zu warm ist, auf `heat`, wenn er zu kalt ist, und auf `off`, solange der Raum zwischen Heiz- und Kühl-Sollwert liegt.
  - Das Heizen beginnt, sobald der Raum den Heiz-Sollwert um mehr als die `Toleranz` unterschreitet. Das Klimagerät bleibt dann auf `heat`, bis der Raum den Heiz-Sollwert wieder erreicht. Liegt die Toleranz unter `0,2 °C`, heizt es weiter, bis der Raum um `0,2 °C` minus Toleranz darüber liegt: Bei einem Heiz-Sollwert von `16 °C` ohne Toleranz heizt das Klimagerät bei `16,1 °C` noch und schaltet bei `16,2 °C` ab.
  - Ein Klimagerät ohne den Modus `off`, oder eines mit der Option `Mindesttemperatur statt „Aus“ verwenden`, lässt sich zwischen den Sollwerten nicht ausschalten. Es bleibt dort auf `heat`.

#### `Luftfeuchtigkeitssensor` *(optional)*
- **Was es tut:** Zeigt die aktuelle Luftfeuchtigkeit an der Entität von Better Thermostat an und versorgt die Geräteauslöser `humidity_high` und `current_humidity_changed` (der [Blueprint High Humidity Alert](/de/setup/automation-blueprints/) nutzt sie). Die Solltemperaturen ändert er nicht.

---

### Heizpause bei offenem Fenster oder offener Tür

#### `Fenstersensor(en)` *(optional)*
- **Was es tut:** Ein `binary_sensor` (oder ein Helfer vom Typ Binärsensor-Gruppe, der alle Fenster des Raums zusammenfasst), der beim Lüften jedes TRV im Raum ausschaltet. Dein gespeicherter HVAC-Modus und deine Solltemperatur bleiben unverändert.
- **Wartezeiten:** Das Formular zeigt die beiden Wartezeiten des Fenstersensors, sobald ein Fenstersensor ausgewählt ist, und die des Türsensors, sobald ein Türsensor ausgewählt ist. Früher gespeicherte Wartezeiten bleiben erhalten, solange kein Sensor ausgewählt ist.
- **Sicher bei Ausfall:** Ist die Batterie eines Kontaktsensors leer (`unavailable` oder `unknown`), behandelt Better Thermostat 2.0 ihn als **geschlossen**, damit der Raum nie auskühlt ([Fenstersensor](/de/faq/window-sensor/)).

#### `Wartezeit, bevor das Thermostat bei geöffnetem Fenster abgeschaltet wird.` *(Standard: `0 s`, empfohlen: `120–180 s`)*
- **Was eine Änderung bewirkt:** Bei `0 s` fahren die Ventilmotoren sofort zu, auch wenn du die Terrassentür nur 10 Sekunden öffnest. Mit `120 s` ignoriert Better Thermostat kurzes Öffnen und schont die Batterien der TRVs.

#### `Wartezeit, bevor das Thermostat bei geschlossenem Fenster angeschaltet wird.` *(Standard: `0 s`, empfohlen: `120–300 s`)*
- **Was eine Änderung bewirkt:** Direkt nachdem du im Winter ein Fenster geschlossen hast, steht noch kalte Luft um deinen Raumsensor. In 2–5 Minuten vermischt sie sich mit der Raumluft, und der Sensor misst wieder die wahre Temperatur. So heizt Better Thermostat nicht unnötig stark und schwingt nicht über.

#### `Türsensor(en)` *(optional)*
- **Was es tut:** Funktioniert wie `Fenstersensor(en)`, aber mit eigenen Wartezeiten. So stört normales Hin- und Hergehen durch eine Zimmertür nicht, während eine dauerhaft offene Tür das Heizen trotzdem pausiert ([Türsensor](/de/faq/door-sensor/)). Geheizt wird wieder, sobald **alle** eingerichteten Fenster *und* Türen geschlossen gemeldet sind.

#### `Wartezeit, bevor das Thermostat bei geöffneter Tür abgeschaltet wird.` *(Standard: `0 s`, empfohlen: `240–300 s`)*
#### `Wartezeit, bevor das Thermostat bei geschlossener Tür angeschaltet wird.` *(Standard: `0 s`, empfohlen: `30–60 s`)*
- **Tipp:** Wenn du am Gerät den Schalter **`Fenstererkennung`** auf Aus stellst, werden Fenster- **und** Türsensoren vorübergehend gemeinsam ignoriert ([Entitäten und Attribute](/de/setup/entities/)).

---

### Heizungsanlage

#### `Vorlauftemperatursensor` *(optional)*
- **Was es tut:** Gibt dem Kalibrierungsmodus `MPC v2` die Temperatur des Wassers, das zu den Heizkörpern fließt. Die anderen Modi verwenden sie nicht.
- **Wann er hilft:** Wenn deine Vorlauftemperatur schwankt: bei einem witterungsgeführten Heizkessel, einer Wärmepumpe, Fernwärme oder einer Nachtabsenkung am Heizkessel. Bei gleichbleibender Vorlauftemperatur ändert er nichts.
- **Welchen Sensor du nimmst:** Die Vorlauftemperatur von Heizkessel, Wärmepumpe oder Fernwärmestation oder einen Fühler am Vorlaufrohr. Alle Räume an einem Heizkreis verwenden denselben Sensor. Wenn du keinen hast, geht auch ein Template-Sensor, der deine Heizkurve aus der Außentemperatur berechnet.
- **Was dich erwartet:** Better Thermostat vergleicht jeden Messwert mit einem gleitenden Mittelwert, der über etwa drei Tage reagiert. Die ersten Tage nach der Einrichtung oder nach einem Wechsel des Sensors sind deshalb die Lernphase. Fällt der Sensor länger als eine Stunde aus, läuft `MPC v2` so wie ohne Sensor. Einzelheiten: [Wie MPC v2 die Vorlauftemperatur nutzt](/de/calibration_algorithms/#how-mpc-v2-uses-the-flow-temperature).

---

### Sommermodus (automatische Abschaltung nach Außentemperatur)

Wie die exponentielle Glättung über 24 Stunden und die Hysterese genau arbeiten, steht unter **[Sommermodus erklärt](/de/deep-explanations/summer-mode/)**.

#### `Außentemperatursensor` *(optional)*
- **Was es tut:** Liefert dem Sommermodus die Außentemperatur vor Ort (und `TPI` / `MPC` für den Ausgleich des Wärmeverlusts).
- **Wichtig:** Better Thermostat glättet die Außentemperatur mit einer **Zeitkonstante von 24 Stunden** (Startwert aus bis zu 3 Tagen Verlauf im Recorder von Home Assistant). Kurze Nachmittagssonne auf der Wand mit dem Sensor schaltet die Heizung deshalb nicht vorzeitig ab. Montiere den Sensor auf der Nordseite im Dauerschatten.

#### `Die Wetter-Entität für die Außentemperatur.` *(optional)*
- **Was es tut:** Alternative Quelle für die Außentemperatur, wenn du keinen eigenen Außensensor hast (die Entität muss eine Vorhersage liefern). Sind **beide** eingerichtet, Außensensor und Wetter-Entität, hat der **`Außentemperatursensor` automatisch Vorrang**.
- **Ersatz für Lernen und Kalibrierung:** Das Lernen der Heizleistung und die Außentemperatur-Anteile von `TPI` / `MPC` lesen die aktuelle Temperatur der Wetter-Entität, wenn der Außensensor fehlt oder keine Zahl meldet (`unavailable`, `unknown`). Sobald der Sensor wieder einen Wert meldet, übernimmt er.
- **Wie die Entscheidung fällt:** Das Heizen bleibt erlaubt, solange *entweder* die über 24 Stunden gedämpfte aktuelle Temperatur der Wetter-Entität *oder* ihr Vorhersagemittel über etwa 2 Tage (Mittel aus Tageshöchst- und Tagestiefstwerten) unter deiner Schwelle liegt.

#### `Außentemperatur, bei welcher das Thermostat abgeschaltet wird.` *(Standard: `20 °C`, empfohlen: `15–17 °C`)*
- **Was eine Änderung bewirkt:**
  - Die Messwerte werden über **volle 24 Stunden mit Tag und Nacht** geglättet. Ein warmer Frühlingsnachmittag mit `24 °C` und eine Nacht mit `8 °C` ergeben deshalb im Mittel **`16 °C`**. Bei `20 °C` bleiben die Heizkörper bis weit in den Frühling aktiv. **`15–16 °C`** (gut gedämmte Häuser) oder **`17–18 °C`** (ältere Gebäude) entsprechen realen Heizgrenzen.
  - **Eingebaute Hysterese von `1,0 °C` (`1,8 °F`):** Hat der Sommermodus das Heizen z. B. bei `16,0 °C` abgeschaltet (`heating_blocked_by: no_call_for_heat`), bleibt es aus, bis die über 24 Stunden geglättete Außentemperatur unter **`15,0 °C`** fällt. Das verhindert ständiges Hin- und Herschalten.
  - Du kannst diese Schwelle auch im laufenden Betrieb ohne Neuladen über `number.<room>_outdoor_temperature_threshold` ändern.

---

### Komfortband (`Toleranz`), Presets und Grenzen

#### `Toleranz, um zu verhindern, dass das Thermostat zu oft ein- und ausgeschaltet wird.` *(Standard: `0,0 °C`, empfohlen: `0,3 °C` für Heizkörper, `0,5 °C` für Fußbodenheizung)*
- **Was eine Änderung bewirkt:**
  - **Beispiel Heizen (Soll `20,0 °C`, Toleranz `0,3 °C`):** Better Thermostat heizt bis `20,0 °C`, wechselt auf `idle` und lässt den Raum in Ruhe, bis er auf **`19,7 °C`** abgekühlt ist. Erst dann beginnt die nächste Heizphase. Mit **`0,0 °C`** bewegt sich das Ventil häufig, schon bei jedem Abfall um `0,11 °C`.
  - **Beispiel Kühlen (Kühl-Sollwert `24,0 °C`, Toleranz `0,3 °C`):** Better Thermostat wartet, bis der Raum **`24,3 °C`** erreicht, startet dann das Klimagerät und kühlt zurück auf `24,0 °C` (das Kühlband ist immer mindestens `0,2 °C` breit, um den Kompressor zu schützen).
  - *(Hinweis: Der Modus `Nur externer Sensorversatz` ignoriert das Toleranzband und gibt jede Änderung des Sensorversatzes direkt an das TRV weiter.)*
  - Jederzeit im laufenden Betrieb änderbar über `number.<room>_tolerance`.

#### `Aktivierte Presets` *(Standard: `Eco`)*
- **Was es tut:** Legt fest, welche Presets (`Eco`, `Abwesend`, `Boost`, `Komfort`, `Zuhause`, `Schlafen`, `Aktivität`) an diesem Thermostat erscheinen. Jedes aktivierte Preset bekommt einen eigenen einstellbaren Temperaturregler (`number.<room>_<preset>`) im Bereich **Konfiguration** des Geräts ([Presets](/de/setup/presets/)).

#### `Sollminimumtemperatur`, `Sollmaximumtemperatur` und `Solltemperatur-Schritt`
- **Was sie tun:** Sie begrenzen den Bereich und die Schrittweite von `+`/`−`, die Benutzer und Sprachassistenten an Better Thermostat einstellen können. `Solltemperatur-Schritt` bietet **`Automatisch`**, **`Automatisch (alt)`** (das kann in neuen Formularen der Standard sein), **`0,1 °C`**, **`0,2 °C`**, **`0,25 °C`**, **`0,5 °C`** und **`1,0 °C`** (in der Auswahlliste `1 °C`). Lass Minimum, Maximum und Schritt auf **`Automatisch`**, um die Grenzen und das Raster deiner TRVs zu übernehmen.

#### `Verfügbarkeitswächter` und `Karenzzeit nach dem Einschalten des Verfügbarkeitswächters` *(Standard der Karenzzeit: `10 min`)*
- **Was sie tun:** Der Wächter ist optional: ein `binary_sensor`, `switch` oder `input_boolean`, der `on` ist, wenn deine Thermostate Netzstrom haben, und `off`, wenn sie stromlos sind (zum Beispiel verkabelte Boden- oder Wandthermostate, die direkt am Stromkreis einer Wärmepumpe oder eines Heizkessels hängen). Solange der Wächter `off` ist, und noch `10 Minuten` nach der Rückkehr des Stroms, lösen nicht erreichbare TRVs beim Hochfahren keine Warnungen im Protokoll und keine Reparaturmeldungen zu einer [fehlenden Entität](/de/faq/missing-entity/) aus. Das Formular zeigt die Karenzzeit, sobald ein Wächter ausgewählt ist.

#### `Personen` und `Wartezeit, bevor der Raum als abwesend gilt, wenn alle gegangen sind` *(Standard der Wartezeit: `10 min`)*
- **Was sie tun:** Entitäten vom Typ `person`, `device_tracker` oder `input_boolean`. Sind alle für die Dauer der Wartezeit weg, hält das Thermostat das Preset `Abwesend`, bis jemand zurück ist, und kehrt dann zur vorherigen Einstellung zurück. Ein `input_boolean` dient als Gästeschalter ([Anwesenheit](/de/setup/presence/)).
- **Was sich beim Speichern ändert:** Das Preset `Abwesend` wird aktiviert, und das Gerät bekommt die Sensoren **Anwesenheit** und **Erwartete Rückkehr** sowie den Schalter **Rückkehrzeiten lernen**. Das Formular zeigt die Wartezeit, sobald eine Person ausgewählt ist.

#### `Präsenzsensoren` und `Wartezeit, bevor ein leerer Raum als abwesend gilt` *(Standard der Wartezeit: `30 min`)*
- **Was sie tun:** Bewegungs- oder Präsenzsensoren (`binary_sensor`) dieses Raums. Haben sie für die Dauer der Wartezeit niemanden erkannt, hält das Thermostat das Preset `Abwesend`, auch wenn jemand zu Hause ist. Sobald sie jemanden erkennen, endet das sofort.
- **Zusammen mit `Personen`:** Kommt eine Person nach Hause, wird der Raum mindestens für diese Wartezeit geheizt. Ein Gast im Raum hält ihn warm, solange alle Personen weg sind.

#### `Ventilöffnung nach der eigenen Temperatur jedes TRV aufteilen` *(Standard: `Aus`)*
- **Was es tut:** Wirkt nur in Räumen mit **zwei oder mehr TRVs** im Modus **`MPC prädiktiv`** oder **`(KI) MPC v2`**. Beide Modi betreiben einen gemeinsamen Regler für den Raum, der nach deinem Raumtemperatursensor arbeitet. Standardmäßig senden sie dieselbe berechnete Ventilöffnung an jedes TRV im Raum (jeweils begrenzt durch dessen **`Maximale Ventilöffnung`**). Mit dieser Option bekommt jedes beteiligte TRV, dessen eigenes Thermometer am Heizkörper weniger anzeigt als das wärmste TRV im Raum, zusätzlich **`+8 %` je `°C` (`4,4 %` je `°F`)** Ventilöffnung. Das wärmste TRV bekommt unverändert die Grundöffnung des Raums, und kein TRV bekommt weniger als diese. Die **`Maximale Ventilöffnung`** jedes TRV begrenzt das Ergebnis danach weiterhin, und ein Befehl zum Schließen (`0 %`) bleibt für alle TRVs ein Befehl zum Schließen.
- **Wann es hilft und welche TRVs teilnehmen:**
  - Die Option vergleicht, was jedes TRV an seinem Heizkörper misst. Sie hilft also, wenn sich diese Werte aus einem physikalischen Grund unterscheiden, etwa bei einem zweiten Heizkörper in der kalten Ecke eines großen Raums. Beachte: Auch ein TRV, das mehr anzeigt, weil sein Ventil schon weiter offen ist, oder weniger, weil es unter einem zugigen Fenster sitzt, verschiebt die Aufteilung.
  - **Sonoff `TRVZB` / `TRV-ZBT`:** Regeln sie nach der externen Raumtemperatur, die Better Thermostat ihnen schreibt, melden alle TRVs dieselbe Raumtemperatur und bekommen deshalb dieselbe Grundöffnung. Damit ihre eigenen Messwerte am Heizkörper verglichen werden, wähle am Gerät den internen Sensor des TRV und schalte im zweiten Schritt **`Sensorauswahl des TRV beibehalten`** ein.
  - **TRVs mit dem Typ `Versatzbasiert`:** Sie nehmen an der Aufteilung nicht teil und bekommen die Grundöffnung des Raums, weil der Kalibrierungsversatz, den Better Thermostat schreibt, auch ihre gemeldete Temperatur verschiebt.
  - **Nicht verfügbare oder [freigegebene](/de/setup/releasing-devices/) TRVs:** Sie nehmen ebenfalls nicht teil.
  - *(Im Testlauf von Better Thermostat zur Aufteilung der Ventilöffnung, mit simulierten Räumen aus zwei Zonen, kostete die Aufteilung Komfort, wenn sich die beiden Seiten des Raums um weniger als etwa 0,6 °C unterschieden. Ab etwa 1 °C half sie. Nutze die Option also gezielt für Räume mit mehreren Heizkörpern und einer deutlich warmen und einer deutlich kalten Seite.)*

---

## Zweiter Schritt

Auf Seite 2 legst du fest, wie Better Thermostat **jedes einzelne TRV** im Raum ansteuert.

#### `Kalibrierungstyp` *(Pflichtfeld)*
- **`Direkte Ventilsteuerung`:** Schreibt `0–100 %` direkt an den Ventilmotor. Der Typ wird angeboten, wenn dein TRV eine beschreibbare Ventilöffnung hat oder Better Thermostat eine Steuerung für das Modell mitbringt, z. B. Sonoff `TRVZB`, Shelly BLU TRV oder Eurotronic Spirit. Die Ventilöffnung kommt vom Kalibrierungsmodus: `KI zeitbasiert`, `MPC prädiktiv`, `MPC v2`, `TPI-Regler` und `PID-Regler` berechnen eine und schließen das Ventil auf `0 %`, solange das TRV aus ist. Die anderen Modi senden bei gewöhnlichen TRVs ersatzweise eine Solltemperatur.
- **`Versatzbasiert`:** Passt die Entität für die lokale Temperaturkalibrierung des TRV an (`number.*` oder `select.*`, etwa die Stufen bei HomematicIP). Das TRV-Display zeigt dabei weiter dein echtes Raum-Soll. Hinter Vorhängen oder Verkleidungen kann der Versatz (Offset) aber an Firmware-Grenzen stoßen (`±2,5–5 °C`).
- **`Zieltemperaturbasiert`:** Verschiebt den Sollwert, der an das TRV geht. Das funktioniert mit jedem `climate`-TRV in Home Assistant, das eine Solltemperatur oder einen Sollbereich anbietet, und stößt nie an enge Offset-Grenzen.

#### `Kalibrierungsmodus` *(Pflichtfeld)*
Wählt einen der **8 Regelalgorithmen**. Ausführliche Zahlenbeispiele findest du unter **[Kalibrierungstypen & Algorithmen](/de/calibration_algorithms/)**:
- **`KI zeitbasiert (Standard)`**: Selbstlernender Regler, der die Aufheizgeschwindigkeit des Raums lernt (empfohlener Standard).
- **`TPI-Regler`**: Proportionaler Regler ohne Lernphase. Er schont die Batterien, schwingt kaum über und eignet sich gut für Schlafzimmer und Räume mit mehreren TRVs.
- **`(KI) MPC v2 (QP + Kalman, experimentell)`**: Vorausschauender Regler mit physikalischem Modell. Mit `Direkte Ventilsteuerung` schreibt er das Ventil direkt, sonst steuert er je nach `Kalibrierungstyp` über die Solltemperatur oder den Versatz.
- **`PID-Regler`**: Reaktionsschneller P+I+D-Regelkreis mit festen, einstellbaren Verstärkungen. Gut für sonnige Räume und Küchen mit `Direkte Ventilsteuerung` und Raumsensoren mit `0,1 °C` Auflösung.
- **`Aggressiv`**: Gibt beim Heizen sofort `+2,5 °C` dazu, für kalte oder zugige Räume (nicht bei direkter Ventilsteuerung).
- **`Nur externer Sensorversatz`**: Reine 1:1-Korrektur des Sensors, ohne Toleranzband und ohne zusätzlichen Regler.
- **`MPC prädiktiv (Beta)`**: Ältere Beta mit 30 Minuten Vorhersage (höherer Ventilverschleiß, besser `TPI` oder `MPC v2` nehmen).
- **`Keine Kalibrierung`**: Sendet Solltemperaturen unverändert und kalibriert keinen Versatz (eine Offset-Entität, deren ID `calibration` enthält, wird beim Start trotzdem auf 0 gesetzt). Fensterpause, Sommermodus, Presets und Gruppierung bleiben erhalten.

#### `MPC v2 Raumgröße` *(Standard: `Automatisch`)*
- **Was es tut:** Erscheint und wirkt nur, wenn der `Kalibrierungsmodus` auf `(KI) MPC v2 (QP + Kalman, experimentell)` steht. Eine früher gespeicherte Raumgröße bleibt erhalten, solange das Thermostat in einem anderen Modus läuft. `Kleiner Raum`, `Mittlerer Raum` und `Großer Raum` verwenden ein festes Raummodell mit Zeitkonstanten von ungefähr **3 Stunden**, **8 Stunden** und **12 Stunden** (`tau_room_min = 180`, `480` und `720` Minuten). `Automatisch` verwendet das Modell `Mittlerer Raum`. Keine der Einstellungen lernt das Raummodell aus den Daten des Raums. Die Störgrößenschätzung und das Fehlerintegral des Reglers passen sich aber bei jeder an. Einzelheiten stehen unter [Kalibrierungsalgorithmen](/de/calibration_algorithms/).

#### `Überhitzung verhindern?` *(Standard: `Ein`)*
- **Was die Option bewirkt:** Sie wirkt nur in den Modi **`KI zeitbasiert (Standard)`** (nicht bei direkter Ventilsteuerung) und **`Aggressiv`**. Treibt die Restwärme des Heizkörpers den Raum über `Soll + Toleranz`, obwohl Better Thermostat schon auf `idle` steht, wird die überschüssige Temperatur in Schließrichtung mit **`8×`** multipliziert. Das hilft, undichte oder träge Ventilstifte zu schließen. *(TPI, PID und MPC fangen das Überschwingen selbst ab und ignorieren diese Option.)*

#### `Mindesttemperatur statt „Aus“ verwenden` *(Standard: `Aus`)*
- **Was die Option bewirkt:**
  1. Immer wenn Better Thermostat dieses TRV ausschalten will (HVAC-Modus `off`, offenes Fenster oder offene Tür, Sommermodus), sendet es die vom TRV gemeldete `min_temp` statt `hvac_mode: off`. Das brauchst du bei TRVs, deren Firmware `off` ignoriert oder falsch umsetzt. *(TRVs, die in Home Assistant keinen Modus `off` anbieten, bekommen ohnehin automatisch `min_temp`. Drehst du so ein TRV von Hand auf `min_temp`, schaltet das Better Thermostat aber nur mit dieser Option aus.)*
  2. Drehst du den Drehknopf am Heizkörper von Hand ganz herunter auf `min_temp`, erkennt Better Thermostat, dass du den Heizkörper ausgeschaltet hast. Sobald alle TRVs im Raum auf `min_temp` gedreht sind, schaltet Better Thermostat auf `off`. Drehst du einen Knopf wieder hoch, schaltet es zurück auf `heat`, außer die Kindersicherung ist aktiv. Auch eine Drehung bei offenem Fenster oder offener Tür gilt als neue Einstellung für den Raum: Better Thermostat stellt das TRV auf das Minimum zurück, solange der Kontakt offen ist, und heizt auf das neue Soll, sobald alle Fenster und Türen geschlossen sind.

#### `Tauscht die Modi auto und heat, falls diese bei dem realen Thermostat vertauscht sind.` *(Standard: `Aus`)*
- **Was es tut:** Manche TRV-Integrationen verwenden `heat` für einen ungeregelten „Boost“-Modus mit voll geöffnetem Ventil, während `auto` die normale Temperaturregelung ist. Diese Option vertauscht beide, sodass Better Thermostat beim normalen Heizen `auto` sendet.

#### `Soll BT die Wartung des Thermostats übernehmen?` *(Standard: `Aus`)*
- **Was es tut:** Fährt den Ventilstift regelmäßig ganz auf und zu, damit ihn Kalk während der langen Sommerpause nicht festsetzt. Ein Lauf, der fällig wird, während das Preset Schlafen [das Ventil ruhig hält](/de/setup/presets/#sleep-keeps-the-valve-still), wartet, bis Schlafen vorbei ist, höchstens aber einen Tag. Den nächsten geplanten Lauf zeigt das Attribut `next_valve_maintenance` der `climate`-Entität. Mit `better_thermostat.run_valve_maintenance` kannst du einen Lauf auch von Hand auslösen. Steht ein TRV auf `Direkte Ventilsteuerung`, berechnet sein Kalibrierungsmodus aber keine Ventilöffnung (`Aggressiv`, `Nur externer Sensorversatz`, `Keine Kalibrierung`), wird es wie bei `Zieltemperaturbasiert` über seinen Sollwert bewegt. Sonst würde nach dem Lauf nichts sein Ventil wieder öffnen.

#### `Ignoriere alle manuellen Einstellungen am realen Thermostat (Kindersicherung).` *(Standard: `Aus`)*
- **Was es tut:** Macht jede Drehung am Knopf des TRV (und jeden direkten Aktionsaufruf in Home Assistant an das TRV) rückgängig, sodass nur Änderungen an der Entität von Better Thermostat wirken. Das gibt es auch als Schalter **`Kindersicherung`** für jedes TRV, den du im laufenden Betrieb umlegen kannst. Er schaltet zusätzlich die Hardware-Kindersicherung des TRV, wenn es dafür eine Entität gibt.

#### `Wenn du HomematicIP nutzt, solltest du diese Option aktivieren, um die Funk-Übertragung zu reduzieren.` *(bei Homematic automatisch aktiviert)*
- **Was die Option bewirkt:** Routinemäßige Schreibvorgänge an dieses TRV gehen **höchstens alle 10 Minuten** hinaus statt wie üblich alle **30 Sekunden**. So erreicht dein HomematicIP Access Point oder deine OpenCCU nie das strenge Limit von 1 % Sendezeit auf 868 MHz. Änderst du das Soll an Better Thermostat von Hand, geht die erste Änderung trotzdem sofort im normalen 30-Sekunden-Takt hinaus. Kritische Befehle zur Sicherheit und zum Ausschalten werden nie verworfen.

#### `Sensorauswahl des TRV beibehalten` *(Standard: `Aus`)*
- **Was es tut:** Gilt für TRVs, die entweder nach ihrem eingebauten Sensor oder nach einer von Better Thermostat geschriebenen Raumtemperatur regeln können (**Sonoff `TRVZB` und `TRV-ZBT`** sowie **Aqara `SRTS-A01`**):
  - **Bei `Aus` (Standard):** Better Thermostat schreibt die Raumtemperatur an das TRV und stellt dessen Sensorauswahl automatisch auf `external`. Auch nach einem Zurücksetzen, einem neuen Anlernen oder einem Sensorausfall stellt es sie wieder auf extern, damit das TRV weiter nach deinem Raumsensor regelt.
  - **Bei `Ein`:** Better Thermostat ändert die Sensorauswahl des TRV nie. Was du am Gerät gewählt hast, bleibt unangetastet. Die Raumtemperatur wird im Hintergrund weiter geschrieben, damit das TRV mit einem aktuellen Wert startet, wenn du es später auf extern stellst. Ausnahme: Gehört der eingerichtete Raumsensor zum TRV selbst, wird sein Messwert nicht zurückgeschrieben.
- **Wann du sie einschaltest und was du beachten musst:**
  - Stelle sie auf **Ein** (und das TRV auf seinen internen Sensor), wenn **`Ventilöffnung nach der eigenen Temperatur jedes TRV aufteilen`** auf Seite 1 bei Sonoff `TRVZB` / `TRV-ZBT` die Temperaturen der einzelnen Heizkörper vergleichen soll.
  - Ein **Sonoff `TRVZB`** fällt auf seinen internen Sensor zurück, wenn es etwa 2 Stunden keine externe Temperatur bekommt oder zurückgesetzt oder neu angelernt wurde. Ist diese Option eingeschaltet, stellt Better Thermostat es nicht wieder auf extern.
  - Ein **Aqara `SRTS-A01`** mit externem Eingang regelt weiter nach der zuletzt geschriebenen Temperatur, wenn der Raumsensor nichts mehr meldet. Ist diese Option ausgeschaltet, stellt Better Thermostat es bei `sensor_fallback` / `hold` automatisch auf den internen Sensor. Ist sie eingeschaltet, lässt es die Auswahl unangetastet.

#### `Vorausschauendes Störgrößenlernen` *(Standard: `Aus`)*
- **Was es tut:** Wird für jedes TRV angeboten, egal von welchem Hersteller, wirkt aber nur, solange sein `Kalibrierungsmodus` auf `(KI) MPC v2 (QP + Kalman, experimentell)` steht. Die anderen Modi ignorieren es. Ohne diese Option plant MPC v2 nur mit der aktuellen Störgrößenschätzung. Mit ihr lernt Better Thermostat wiederkehrende Wärmegewinne (Anwesenheit, Kochen, Sonne) in Halbstundenschritten und gibt den erwarteten Gewinn für den Planungshorizont, bis zu zwei Stunden voraus, an den Plan weiter. So kann es das Ventil zurücknehmen, bevor ein bekannter Gewinn eintrifft.
- **Räume mit mehreren TRVs:** Die TRVs teilen sich einen Raumregler. Er liest diese Einstellung von dem TRV, dessen Entitäts-ID alphabetisch zuerst kommt (z. B. `climate.living_room_a` vor `climate.living_room_b`). Schalte sie für dieses TRV ein. Bei den anderen TRVs des Raums hat die Einstellung keine Wirkung.
- **Was du beachten musst:** Für den Sonnenanteil braucht es die stündliche Vorhersage der Wetter-Entität, und es hilft erst nach einigen Tagen mit sauberen MPC-v2-Zyklen. Lass es aus, bis dein Raum einen täglich wiederkehrenden Wärmegewinn zeigt. Der Sensor *MPC v2 Vorhergesagte Störgröße* zeigt, was das Profil für den aktuellen Schritt erwartet.

---

## HomematicIP / OpenCCU: Kalibrierung `Versatzbasiert` freischalten

Mit **Homematic(IP) Local for OpenCCU** unterstützt Better Thermostat Auswahl-Entitäten wie `select.*_temperature_offset` (`1.5K`, `2.0K` usw.) automatisch. OpenCCU blendet den Parameter `TEMPERATURE_OFFSET` aber standardmäßig aus! So schaltest du die Kalibrierung `Versatzbasiert` frei:

1. Öffne **Einstellungen → Geräte & Dienste → Homematic(IP) Local** und klicke auf **Konfigurieren**.
2. Öffne **Erweiterte Einstellungen → UN-IGNORE Parameter**.
3. Aktiviere den Master-Parameter `TEMPERATURE_OFFSET` für dein Heizkörpermodell, zum Beispiel:
   - `TEMPERATURE_OFFSET:MASTER@HmIP-eTRV` *(Homematic IP)*
   - `TEMPERATURE_OFFSET:MASTER@HM-CC-RT-DN` oder `TEMPERATURE_OFFSET:MASTER@HM-CC-RT-DN-BoM` *(Homematic Classic)*
4. Lade die Homematic-Integration neu, damit `select.<room>_temperature_offset` in Home Assistant erscheint. Öffne dann die Konfiguration von Better Thermostat und wähle **`Versatzbasiert`**.

---

## Entitäten sicher umbenennen

Wenn du in Home Assistant die ID einer Entität änderst, die Better Thermostat verwendet (TRV, Klimagerät, Raumsensor, Fenster- oder Türsensor, Außensensor), **erkennt Better Thermostat die Umbenennung automatisch**. Es überträgt alle Optionen je TRV, Helfer-Entitäten und gelernten thermischen, PID- und MPC-Daten auf die neue Entitäts-ID und lädt sich sauber neu. Entfernst du ein TRV aus einem Raum, wird sein gelernter Zustand gelöscht. Verwendest du die Entitäts-ID später wieder, beginnt sie bei null.

Benennst du eine eigene Entität von Better Thermostat um, etwa das Thermostat selbst oder einen seiner Sensoren, wirkt das im laufenden Betrieb. Die Heizungsregelung läuft ohne Neuladen weiter.
