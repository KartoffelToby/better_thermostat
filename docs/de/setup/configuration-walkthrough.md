---
englishVersion: "4a597a1f0b16"
title: Rundgang durch den Einrichtungsdialog
sidebar:
  order: 3
description: Ein Rundgang durch Seite 1 und Seite 2 des Konfigurationsdialogs von Better Thermostat in Home Assistant.
---

Wenn du Better Thermostat in Home Assistant hinzufügst (**Einstellungen → Geräte & Dienste → Integration hinzufügen → Better Thermostat**) oder bei einem vorhandenen Raum auf **Konfigurieren** klickst, zeigt Home Assistant einen **Dialog mit zwei Seiten**.

Bei einem neuen Raum wählst du zuerst zwischen **`Einfach (empfohlen)`** und **`Erweitert`**. **`Erweitert`** zeigt die beiden Seiten, die weiter unten beschrieben sind. **`Einfach`** besteht aus einem Formular und wählt die übrigen Einstellungen für dich: siehe [Einfache Einrichtung](#easy-setup).

:::tip[Du suchst die vollständige Referenz mit allen Sonderfällen?]
Diese Seite führt dich zügig durch die Einrichtung eines Raums. Die genauen Regeln für jedes einzelne Feld stehen in der **[Referenz aller Einstellungen](/de/configuration/)**. Eine Empfehlung für deinen Raum erstellt dir der **[Interaktive Konfigurator](/de/setup/configurator/)**.
:::

---

## Einfache Einrichtung

Wähle im ersten Dialog **`Einfach (empfohlen)`**, um Seite 1 und Seite 2 zu überspringen. **`Erweitert`** führt dich unverändert durch die beiden Seiten weiter unten.

### Was die einfache Einrichtung abfragt

1. **`Name des Thermostats`**, **`Das reale Thermostat`** und **`Raumtemperatursensor`**. Der Raumtemperatursensor ist Pflicht, genau wie bei **`Erweitert`**.
2. **`Klimagerät AC (optional)`**.
3. **`Optionale Sensoren`** (eingeklappter Bereich): Luftfeuchtigkeit, Fenster, Tür, Außentemperatur, Wetter-Entität, Personen und Präsenzsensoren. Jedes Feld kann leer bleiben.
4. **`Raumtyp`**: `Wohnzimmer oder Büro`, `Schlafzimmer oder Kinderzimmer`, `Badezimmer`, `Küche` oder `Flur oder Sonstiges`.
5. **`Raumgröße`**: `Klein (unter 12 m²)`, `Mittel (12–25 m²)`, `Groß (über 25 m²)` oder `Unsicher`. Vorausgewählt ist `Unsicher`.

Danach zeigt ein Bestätigungsschritt für jedes Thermostat den Kalibrierungstyp, den Kalibrierungsmodus und die `MPC v2 Raumgröße`. Außerdem nennt er die Toleranz, die Wartezeiten für Fenster und Türen und die Sommerabschaltung. Wählt die einfache Einrichtung für mindestens ein Thermostat im Raum MPC v2, bietet der Bestätigungsschritt zusätzlich **`Raumverhalten lernen`** an (standardmäßig aus). Diese Option schaltet *Vorausschauendes Störgrößenlernen* ein: Better Thermostat lernt dann wiederkehrende Wärmegewinne, etwa durch Sonne, Kochen oder Personen im Raum, und drosselt das Heizen rechtzeitig vorher.

### Was die einfache Einrichtung je Thermostat wählt

Better Thermostat liest aus, was jedes Thermostat kann. Für jedes Thermostat im Raum gilt eine eigene Zeile dieser Tabelle.

| Fall | `Kalibrierungsmodus` | `Kalibrierungstyp` | `MPC v2 Raumgröße` | `Überhitzung verhindern?` |
|---|---|---|---|---|
| Das Thermostat regelt nach einem an es gebundenen Sensor, oder es ist ein Z-Wave-Spirit, dessen Versatz den externen Sensor auswählt | `Keine Kalibrierung` | `Zieltemperaturbasiert` bei einem gebundenen Sensor, sonst wie erkannt | `Automatisch (Modell eines mittleren Raums, passt sich an Störungen an)` | Ein |
| `Badezimmer`, Thermostat erkannt als `Versatzbasiert` (Versatz beschreibbar) oder `Zieltemperaturbasiert` (weder Versatz noch Ventil beschreibbar) | `Aggressiv` | Wie erkannt | `Automatisch (Modell eines mittleren Raums, passt sich an Störungen an)` | Ein |
| `Badezimmer`, Thermostat erkannt als `Direkte Ventilsteuerung` (Ventil beschreibbar, Versatz nicht) | `(KI) MPC v2 (QP + Kalman, experimentell)` | `Direkte Ventilsteuerung` | `Kleiner Raum (~10 m², schnelle Reaktion)` | Ein |
| Jeder andere Raum | `(KI) MPC v2 (QP + Kalman, experimentell)` | Wie erkannt | Aus `Raumgröße` | Ein |

- **Wie erkannt** heißt `Versatzbasiert`, wenn Better Thermostat den Versatz schreiben kann. Sonst heißt es `Direkte Ventilsteuerung`, wenn Better Thermostat das Ventil schreiben kann. Sonst heißt es `Zieltemperaturbasiert`.
- `Raumgröße` bestimmt `MPC v2 Raumgröße`: Aus `Klein (unter 12 m²)` wird `Kleiner Raum (~10 m², schnelle Reaktion)`, aus `Mittel (12–25 m²)` wird `Mittlerer Raum (~20 m², Standard)`, aus `Groß (über 25 m²)` wird `Großer Raum (~40 m², träge Gebäudehülle)` und aus `Unsicher` wird `Automatisch (Modell eines mittleren Raums, passt sich an Störungen an)`.
- Kann Better Thermostat ein Thermostat nicht erkennen, läuft die Einrichtung trotzdem durch, mit `Zieltemperaturbasiert`. Der Kalibrierungsmodus ist dann `(KI) MPC v2 (QP + Kalman, experimentell)`, außer im `Badezimmer`: Dort ist es `Aggressiv`.

Diese Optionen gelten für jedes Thermostat:

| Option | Wert der einfachen Einrichtung |
|---|---|
| `Soll BT die Wartung des Thermostats übernehmen?` | Ein |
| `Wenn du HomematicIP nutzt, solltest du diese Option aktivieren, um die Funk-Übertragung zu reduzieren.` | Ein bei einem HomematicIP-Thermostat, sonst Aus |
| `Mindesttemperatur statt „Aus“ verwenden` | Ein, wenn das Thermostat keinen Aus-Modus hat, sonst Aus. Der Bestätigungsschritt nennt ein solches Thermostat als Hinweis. |
| `Tauscht die Modi auto und heat, falls diese bei dem realen Thermostat vertauscht sind.` | Ein, wenn `auto` der einzige Heizmodus des Thermostats ist: Es bietet `auto` an, aber weder `heat` noch `heat_cool`. Sonst Aus. Hat ein Thermostat während der Einrichtung keinen Zustand, zählen die Modi, die Home Assistant zuletzt bei ihm gesehen hat. |
| `Ignoriere alle manuellen Einstellungen am realen Thermostat (Kindersicherung).`, `Sensorauswahl des TRV beibehalten` | Aus |

### Was die einfache Einrichtung für den Raum wählt

| Einstellung | `Badezimmer` | Jeder andere Raum |
|---|---|---|
| `Toleranz` | `0,1 °C` | `0,3 °C` |
| Wartezeiten Fenster (aus / an) | `60` s / `60` s | `120` s / `180` s |
| Wartezeiten Tür (aus / an) | `150` s / `90` s | `150` s / `90` s |
| Außentemperatur, bei der das Thermostat abschaltet (nur mit Außensensor oder Wetter-Entität) | `17 °C` | `16 °C` |

- Ohne Außensensor und ohne Wetter-Entität behält die Abschaltung nach Außentemperatur ihren Standardwert.
- Verwendet Home Assistant Fahrenheit, rechnet Better Thermostat die Werte um. Aus `0,1 °C` wird `0,18 °F`, aus `0,3 °C` wird `0,54 °F`, aus `17 °C` wird `63 °F` und aus `16 °C` wird `61 °F`.
- `Aktivierte Presets` beginnt mit `Eco`. Sollbereich, Schrittweite und die übrigen Raumeinstellungen behalten die Standardwerte des Formulars **`Erweitert`**.

### Einen Wert später ändern

Die einfache Einrichtung speichert einen normalen Eintrag. Nichts kennzeichnet ihn als einfach eingerichtet. Klicke beim Raum auf **Konfigurieren**, um alle Einstellungen des Dialogs **`Erweitert`** zu sehen, ausgefüllt mit den Werten, die die einfache Einrichtung gewählt hat. Änderst du einen Wert, werden ihre Regeln nicht erneut angewendet.

### Vorbelegung von Außensensor und Wetter-Entität

In beiden Varianten beginnt ein neuer Raum mit dem Außensensor und der Wetter-Entität, die deine vorhandenen Räume mit Better Thermostat am häufigsten verwenden. Bei Gleichstand gewinnt der Wert des neuesten Raums. Eine Entität, die es nicht mehr gibt, wird ausgelassen.

Hast du noch keinen Raum und gibt es in Home Assistant genau eine `weather.*`-Entität, schlägt das Formular diese vor. Ein vorgeschlagener Wert wird erst gespeichert, wenn du das Formular abschickst: Leere das Feld, wenn es leer bleiben soll. **Konfigurieren** ersetzt nie einen Wert, den du gespeichert hast.

---

## Seite 1: Dein Raum, seine Sensoren und die Komfortgrenzen

### Pflichtfelder (nur drei!)

1. **`Name`**: Der Name des Raums (zum Beispiel `Living Room`). Home Assistant legt `climate.living_room` an und ordnet alle zugehörigen Schalter, Regler und Diagnosesensoren diesem Gerät zu.
2. **`Das reale Thermostat`**: Wähle **alle** Heizkörperthermostate (TRVs) in diesem Raum aus. Better Thermostat stimmt mehrere TRVs im selben Raum automatisch aufeinander ab. Lege für einen offenen Raum nie zwei getrennte Better Thermostats an.
3. **`Raumtemperatursensor`**: Dein externes Thermometer im Raum (`1,2–1,5 m` hoch, entfernt von Heizkörpern, direkter Sonne und Zugluft).

### Optionale Sensoren und Komforteinstellungen

- **`Klimagerät AC (optional)`**: Füge ein Klimagerät (`climate.*`) hinzu, wenn der Raum Heizkörper und Kühlung hat. Better Thermostat teilt deine Presets dann in getrennte Regler für Heizen (`Min`) und Kühlen (`Max`) auf und verhindert, dass Heizen und Kühlen gegeneinander arbeiten.
- **`Luftfeuchtigkeitssensor`**: Zeigt die aktuelle Luftfeuchtigkeit des Raums an der Thermostat-Entität an und versorgt den Geräteauslöser `humidity_high` und den [Blueprint](/de/setup/automation-blueprints/) High Humidity Alert.
- **`Fenstersensor(en)`** und **`Türsensor(en)`** *(mit ihren Wartezeiten beim Öffnen und Schließen)*: Pausieren das Heizen, während du lüftest.
  - **Empfohlene Wartezeiten:** Stelle beim **Fenster** für Öffnen und Schließen **`120`–`180` Sekunden** ein (2–3 Minuten) und bei der **Tür** für das Öffnen **`240`–`300` Sekunden** (4–5 Minuten). So fahren die Ventilmotoren nicht jedes Mal, wenn jemand durch die Tür geht.
  - In Better Thermostat 2.0 zählt ein nicht erreichbarer Fenster- oder Türsensor (`unavailable`) als **geschlossen**. Eine leere Knopfzelle lässt deinen Raum also nie auskühlen.
- **`Außentemperatursensor`** *oder* **`Die Wetter-Entität für die Außentemperatur.`** *(mit **`Außentemperatur, bei welcher das Thermostat abgeschaltet wird.`**)*: Automatischer **Sommermodus**.
  - Sind beide ausgefüllt, hat der **Außentemperatursensor** Vorrang.
  - **Empfohlene Schwelle:** Stelle **`15`–`17` °C** ein statt des Startwerts `20 °C`, denn Better Thermostat glättet die Außentemperatur über **24 Stunden mit den kühlen Nächten** ([Sommermodus erklärt](/de/deep-explanations/summer-mode/)).
- **`Toleranz, um zu verhindern, dass das Thermostat zu oft ein- und ausgeschaltet wird.`**: **Ändere den Wert von `0,0` auf `0,3` °C** (`0,5 °C` bei Fußbodenheizung). Bei `21,0 °C` Soll und `0,3 °C` Toleranz heizt Better Thermostat bis `21,0 °C` und bleibt dann ruhig, bis der Raum auf `20,7 °C` abgekühlt ist. *(Du kannst `Toleranz` und `Außentemperatur-Schwelle` auch später über die `number`-Entitäten auf der Geräteseite ändern, im laufenden Betrieb und ohne Neuladen!)*
- **`Verfügbarkeitswächter`** *(mit Karenzzeit)*: Lass das Feld bei gewöhnlichen TRVs mit Batterie leer. Du brauchst ihn nur, wenn deine Thermostate stromlos werden, sobald der zentrale Heizkessel oder die Wärmepumpe abschaltet ([Fehlende Entität und Verfügbarkeitswächter](/de/faq/missing-entity/)).
- **`Personen`** und **`Präsenzsensoren`** *(mit ihren Wartezeiten)*: Senken den Raum auf das Preset `Abwesend` ab, solange niemand da ist, und stellen bei der Rückkehr deine Einstellung wieder her. Sobald du eines davon auswählst, wird das Preset `Abwesend` aktiviert ([Anwesenheit](/de/setup/presence/)).
- **`Sollminimumtemperatur`**, **`Sollmaximumtemperatur`**, **`Solltemperatur-Schritt`**: Lass Minimum und Maximum auf `Automatisch`, außer du willst begrenzen, wie niedrig oder hoch Familie und Sprachassistenten den Regler stellen können.
- **`Aktivierte Presets`**: Wähle aus, welche Preset-Schaltflächen auf deiner Thermostat-Karte erscheinen (`Eco` ist standardmäßig aktiviert; aktiviere `Komfort`, `Schlafen` und `Abwesend`, wenn du den [Blueprint Weekly Heating Schedule](/de/setup/automation-blueprints/) nutzen willst).
- **`Ventilöffnung nach der eigenen Temperatur jedes TRV aufteilen`**: Lass die Option auf **Aus** (Standard), außer dein Raum hat zwei oder mehr TRVs im Modus `MPC prädiktiv` oder `(KI) MPC v2` und eine spürbar kältere Heizkörperecke. Ist sie eingeschaltet, bekommen kältere TRVs `+8 %` zusätzliche Ventilöffnung je `°C` unter dem wärmsten TRV ([Referenz aller Einstellungen](/de/configuration/#first-step)).

### Mehrere Fenster- oder Türsensoren in einem Raum zusammenfassen

Hat ein Raum zwei oder drei Fenster, fasse sie zu einem `binary_sensor` zusammen, bevor du die Einrichtung von Better Thermostat öffnest:

**Empfohlen (ohne YAML, ohne Neustart):**
1. Öffne **Einstellungen → Geräte & Dienste → Helfer** (Reiter oben).
2. Klicke auf **+ Helfer erstellen → Gruppe → Binärsensor-Gruppe**.
3. Gib einen Namen ein (z. B. `Fenster Wohnzimmer`), lass **Alle Entitäten** auf **Aus** *(damit schon ein einzelnes offenes Fenster die Gruppe als offen meldet)*, füge deine Fensterkontakte hinzu und klicke auf **OK**. *(Hinweis: Better Thermostat überwacht den Zustand der Gruppen-Entität. Wird ein einzelner Kontakt `unavailable`, während die anderen geschlossen sind, bleibt die Gruppe deshalb geschlossen, auch wenn Home Assistant den Ausfall dieses Kontakts getrennt anzeigt. Willst du bei ausgefallenen Sensoren gewarnt werden, überwache die Verfügbarkeit jeder Kontakt-Entität einzeln.)*

*(YAML-Alternative in der `configuration.yaml`, wenn du lieber mit Textdateien arbeitest:)*
```yaml
binary_sensor:
  - platform: group
    name: "Fenster Wohnzimmer"
    device_class: window
    all: false
    entities:
      - binary_sensor.livingroom_window_left
      - binary_sensor.livingroom_window_right
```

---

## Seite 2: Hardware und Algorithmus je Thermostat

Hast du auf Seite 1 mehrere TRVs ausgewählt, erscheint Seite 2 einmal **für jedes TRV**. So kannst du im selben Raum TRVs verschiedener Hersteller mischen!

<div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 2rem; align-items: start;">

<div>

![Zweiter Schritt der Konfiguration](../../assets/setup_3.png)

</div>

<div>

### 1. `Kalibrierungstyp` *(wie Better Thermostat dieses TRV ansteuert)*

- **Direkte Ventilsteuerung**: Setzt die Ventilöffnung direkt. Der Typ wird nur angeboten, wenn Better Thermostat das Ventil deines Geräts schreiben kann, über eine beschreibbare Entität für die Ventilstellung oder eine eingebaute Ventilsteuerung für dieses Modell. Nur KI zeitbasiert, MPC prädiktiv, MPC v2, TPI-Regler und PID-Regler nutzen ihn. Die anderen Modi weichen auf eine Solltemperatur aus.
- **Versatzbasiert**: Nutzt die eingebaute Kalibrierung deines Geräts, falls es eine hat. Vorausgewählt, wenn dein Gerät sie unterstützt.
  *(Unterstützt Offset-Entitäten vom Typ `number` und `select`. Wechsle zu `Zieltemperaturbasiert`, wenn dein Heizkörper hinter Vorhängen oder Möbeln sitzt oder an eine enge Offset-Grenze der Firmware von `±2,5–5 °C` stößt.)*
- **Zieltemperaturbasiert**: Die sicherste Wahl. Better Thermostat verschiebt die Solltemperatur des TRV und bringt den Heizkörper so dazu, mehr oder weniger zu heizen. Funktioniert mit fast allen Geräten.

### 2. `Kalibrierungsmodus` *(der Regelalgorithmus)*

- **KI zeitbasiert (Standard)**: **Für die meisten empfohlen.** Ein Algorithmus, der lernt und sich anpasst, um die Temperatur stabil zu halten.
- **TPI-Regler**: Macht aus der Temperaturabweichung eine Einschaltdauer (Duty Cycle) und hält das Ventil um diesen Anteil offen.
- **(KI) MPC v2 (QP + Kalman, experimentell)**: Ein experimenteller vorausschauender Regler. Beim Typ Direkte Ventilsteuerung setzt er das Ventil direkt, sonst steuert er über die Solltemperatur oder den Versatz.
  *(Lass **`MPC v2 Raumgröße`** auf `Automatisch`, dem Raummodell `Mittlerer Raum`, außer der Raum ist klein, groß oder hat eine Fußbodenheizung.)*
- **PID-Regler**: Ein mathematischer Ansatz, der das Ventil laufend nachstellt. Am besten für erfahrene Nutzer.
- **Aggressiv**: Heizt schneller auf, weil er den Heizkörper beim Heizen stärker fordert, kann aber über die Solltemperatur überschwingen.
- **Nur externer Sensorversatz**: Einfacher Modus. Er gleicht nur die Temperatur des TRV mit deinem Raumsensor ab.
- **MPC prädiktiv (Beta)**: Sagt voraus, wie sich dein Raum aufheizt, und setzt die Korrektur im Voraus. Noch in der Erprobung.
- **Keine Kalibrierung**: Gibt deine Solltemperatur unverändert an den Heizkörper weiter.

Unter **[Kalibrierungstypen & Algorithmen](/de/calibration_algorithms/)** findest du Zahlenbeispiele aller 8 Modi im Vergleich. Bei der Entscheidung hilft die **[Algorithmus-Schnellauswahl](/de/optimal-settings/algorithm-selection/)**.

### 3. Hardware-Optionen *(auf dem Standard lassen, außer dein TRV braucht sie)*

- **`Überhitzung verhindern?`**: Lass die Option auf **Ein** (Standard). Sie hilft in den Modi `KI zeitbasiert` und `Aggressiv`, undichte Ventile zu schließen, wenn die Restwärme des Heizkörpers den Raum über `Soll + Toleranz` treibt.
- **`Mindesttemperatur statt „Aus“ verwenden`**: Sendet dem TRV seine niedrigste Solltemperatur, statt es auszuschalten, und behandelt ein TRV, das auf diese Temperatur gedreht wurde, als ausgeschaltet. Der Raum schaltet sich aus, sobald alle TRVs darin aus sind. Drehst du bei offenem Fenster oder offener Tür am Knopf, wird das als neues Raum-Soll gespeichert und angewendet, sobald alle Fenster und Türen geschlossen sind.
- **`Tauscht die Modi auto und heat, falls diese bei dem realen Thermostat vertauscht sind.`**: Nur für TRVs, bei denen der Modus `heat` von Home Assistant einen ungewollten Boost mit voll geöffnetem Ventil auslöst, während `auto` die normale Regelung ist.
- **`Soll BT die Wartung des Thermostats übernehmen?`**: Bewegt den Ventilstift regelmäßig, damit ihn Kalk über den Sommer nicht festsetzt.
- **`Ignoriere alle manuellen Einstellungen am realen Thermostat (Kindersicherung).`**: Macht Drehungen am Knopf des Heizkörpers rückgängig (lässt sich jederzeit auch über den Schalter `Kindersicherung` am Gerät umlegen).
- **`Wenn du HomematicIP nutzt, solltest du diese Option aktivieren, um die Funk-Übertragung zu reduzieren.`**: Bei Homematic-Integrationen automatisch aktiviert. Schreibvorgänge im Hintergrund gehen nur alle 10 Minuten über Funk hinaus, damit deine CCU oder dein Access Point auf 868 MHz nie das Limit von 1 % Sendezeit erreicht.
- **`Sensorauswahl des TRV beibehalten`**: Lass die Option auf **Aus** (Standard). Manche TRVs nehmen eine geschriebene externe Raumtemperatur an (Sonoff `TRVZB`, `TRV-ZBT` und Aqara `SRTS-A01`). Steht die Option auf **Ein**, stellt Better Thermostat bei ihnen die Auswahl zwischen internem und externem Sensor nicht mehr um ([Referenz aller Einstellungen](/de/configuration/#second-step)).

</div>

</div>
