---
englishVersion: "ad638fd6000c"
title: Unterstützte Geräte & Kompatibilität
description: Welche Integrationen von Home Assistant und welche TRV-Modelle mit Better Thermostat funktionieren, worin sich Zigbee2MQTT und ZHA unterscheiden, wie du das Shelly BLU TRV einrichtest, welche Modelle eigene Anpassungen haben und welche Grenzen bekannt sind.
---

## Unterstützte Geräte

**Jedes Heizkörperthermostat (TRV) und jedes Wandthermostat, das in Home Assistant als `climate`-Entität mit beschreibbarer Solltemperatur erscheint, funktioniert mit Better Thermostat.**

Better Thermostat spricht mit den Entitäten von Home Assistant und nicht direkt mit einem Funkstick. Deshalb **entscheidet deine Integration, welche Optionen beim [`Kalibrierungstyp`](/de/calibration_algorithms/) zur Wahl stehen:**

| Integration | `Zieltemperaturbasiert` | `Versatzbasiert` | `Direkte Ventilsteuerung` (`0–100 %`) | Hinweise |
|---|---|---|---|---|
| **Zigbee2MQTT (Z2M)** *(Empfohlen für Zigbee)* | ✅ Alle TRVs | ✅ Die meisten TRVs (`number.*_local_temperature_calibration`) | ✅ Unterstützte Modelle (`TRVZB`, `SPZB0001`, Danfoss/Popp/Hive) | Stellt die vollen Geräte-Cluster bereit (Offsets, Ventilstellung, Kindersicherung, Eingang für einen externen Sensor). Aktiviere in Z2M die Überwachung der **Verfügbarkeit**, damit Better Thermostat nicht verfügbare TRVs als fehlende kritische Entität meldet ([Fehlende Entität](/de/faq/missing-entity/)). |
| **ZHA (Zigbee Home Automation)** | ✅ Alle TRVs | ⚠️ Je nach Gerät (viele TRVs zeigen in ZHA keinen Offset) | ⚠️ Selten vorhanden | Funktioniert mit `Zieltemperaturbasiert` zuverlässig, auch wenn ZHA nur eine `climate`-Entität anlegt. |
| **Shelly (in Home Assistant enthalten)** | ✅ Shelly TRV Gen1 (`SHTRV-01`) | ✅ Wo vorhanden | ✅ **Shelly BLU TRV** (über das BLU Gateway Gen3), **Shelly TRV Gen1** (`SHTRV-01`) | Schalte bei BLU TRVs die interne Temperaturautomatik von Shelly ab, erst dann lässt sich das Ventil beschreiben. Das Gen1 braucht diesen Schritt nicht (siehe unten). |
| **Homematic(IP) Local / OpenCCU** | ✅ Alle TRVs | ✅ Ja (über `select.*_temperature_offset`, sobald der Parameter nicht mehr ignoriert wird) | ❌ Nicht beschreibbar | Hebe für `TEMPERATURE_OFFSET` in OpenCCU das Ignorieren auf ([Anleitung](/de/configuration/#homematicip--openccu-enabling-offset-based-calibration)) und lass die **HomematicIP**-Option mit dem 10-Minuten-Abstand für den Duty Cycle eingeschaltet. |
| **Z-Wave JS** | ✅ Alle TRVs | ✅ Wenn der Offset als `number`-Entität erscheint (auch Konfigurationsparameter in `0,1 °C` / `0,01 °C`, sobald du sie aktiviert hast) | ✅ **Eurotronic Spirit Z / Aeotec `ZWA021`**, Eurotronic `STELLA Z` | Beim `ZWA021` unterstützt Better Thermostat den lokalen Offset über Parameter 8 und schaltet den Modus *Manufacturer Specific* ein, wenn du `Direkte Ventilsteuerung` wählst. |
| **tado° / deCONZ / Matter / allgemeine `climate`-Entitäten** | ✅ Alle TRVs | ✅ tado°, deCONZ und jedes Gerät mit einer Offset-Entität | ❌ Meist nicht vorhanden | Funktioniert ohne weitere Schritte (ist ein Matter-Gerät an einen entfernten Sensor gebunden, ist automatisch `Keine Kalibrierung` gewählt). |
| **ESPHome** | ✅ Alle Climate-Entitäten | ✅ Wenn deine Konfiguration eine `number` für den Offset veröffentlicht | ✅ Wenn deine Konfiguration eine `number` für die Ventilstellung veröffentlicht | Eine Climate-Entität und eine Ventil-Zahl pro Gerät, siehe [ESPHome](#esphome-direct-valve-control). |
| **Ramses RF** | ✅ Heizzonen | ❌ Nicht unterstützt | ❌ Nicht vorhanden | Einzelheiten stehen im Abschnitt [RAMSES RF](#ramses-rf). |

---

## Was lokaler Offset und direkte Ventilsteuerung voraussetzen

### Kalibrierung über den lokalen Offset (`Versatzbasiert`)

`Versatzbasiert` steht zur Wahl, sobald deine Integration am TRV eine beschreibbare Entität für die Temperaturkalibrierung bereitstellt (`number` oder `select`):

- **Zigbee2MQTT**, **tado°**, **deCONZ** und **Homematic(IP) Local / OpenCCU** (sobald `TEMPERATURE_OFFSET` nicht mehr ignoriert wird)
- **Z-Wave JS**, wenn das TRV eine Kalibrierungs-Entität hat. Ein Konfigurationsparameter gilt als solche, wenn seine Einheit Grad Celsius oder ein Zehntel oder Hundertstel davon ist. Parameter 8, der Temperatur-Offset von Eurotronic Spirit und Aeotec ZWA021, zählt Zehntelgrad und wird in dieser Einheit gelesen und geschrieben. Sein reservierter Wert -128 (externer Sensor) wird nie geschrieben. Home Assistant legt Konfigurationsparameter deaktiviert an: Aktiviere die Entität und lade Better Thermostat neu
- Jede andere Integration, deren TRV eine Kalibrierungs-Entität (`number` oder `select`) hat, die Better Thermostat finden kann

### Direkte Ventilsteuerung (empfohlen für MPC/PID)

Die direkte Ventilsteuerung braucht eines von beiden:

1. Einen Adapter in Better Thermostat und dazu eine steuerbare Entität für die Ventilstellung, die dein TRV oder deine Integration bereitstellt
2. Eine Ventilsteuerung, die Better Thermostat für dein Modell mitbringt, wie beim Sonoff TRVZB und TRV-ZBT und beim Eurotronic Spirit Z / Aeotec ZWA021 (siehe [Direkte Ventilsteuerung](/de/calibration_algorithms/#devices-that-support-it))

Geräte mit steuerbarer Ventilstellung arbeiten am besten mit den fortgeschrittenen Kalibrierungsmodi zusammen (`(KI) MPC v2`, `TPI-Regler`, `PID-Regler` und `KI zeitbasiert`), weil Better Thermostat die Ventilöffnung direkt setzen kann. Wähle dafür den Kalibrierungstyp **`Direkte Ventilsteuerung`**.

---

## Eingebaute Anpassungen & Optimierungen für einzelne Geräte

Better Thermostat erkennt das Modell im Geräteregister von Home Assistant und lädt bei Bedarf die passende Anpassung. Du musst dafür nichts einstellen:

| Modell-ID / Familie | Marke & Gerät | Was Better Thermostat selbst erledigt |
|---|---|---|
| **`TRVZB`** | **Sonoff Zigbee TRV (Z2M & ZHA)** | Unterstützt **`Direkte Ventilsteuerung`** (`0–100 %` über die Zahlen für den Öffnungs- und den Schließgrad) und **`Versatzbasiert`** (die Firmware lässt nach unten nur `-12,7 °C` zu). Außerdem **überträgt es den Messwert deines externen Raumsensors** in den Eingang des TRV für die externe Temperatur und wählt dort den externen Sensor aus (außer wenn `Sensorauswahl des TRV beibehalten` eingeschaltet ist). |
| **`TRV-ZBT`** | **Sonoff Zigbee TRV Gen2** | Überträgt den Messwert deines externen Raumsensors automatisch in den externen Sensoreingang des TRV. Unterstützt `Direkte Ventilsteuerung`: Better Thermostat schreibt die Ventilstellung in `heating_valve_position` und in `idle_valve_position` ([Direkte Ventilsteuerung](/de/calibration_algorithms/#devices-that-support-it)). |
| **`SRTS-A01`** | **Aqara Smart Radiator Thermostat E1**, Aqara Radiator Thermostat W600 (Zigbee2MQTT: `WT-A03E`) | Überträgt den Messwert deines externen Raumsensors automatisch in `external_temperature_input` und schaltet `sensor` zwischen `external` (bei normaler Regelung, `optimal`) und `internal` (bei `sensor_fallback` / `hold`) um, außer wenn `Sensorauswahl des TRV beibehalten` eingeschaltet ist. |
| **`014G2461`** | **Danfoss Ally (`014G2461` / `014G2463`), Popp `701721`, Hive `UK7004240` (Z2M); `eTRV0100` / `eTRV0101` / `eTRV0103`, Popp `eT093WRO` / `eT093WRG`, Hive `TRV001` / `TRV003` (ZHA)** | Im Modus **`Keine Kalibrierung`** schreibt es den Messwert deines Raumsensors (alle 30 Minuten aufgefrischt) in `external_measured_room_sensor` (ZHA: *Externer Temperatursensor*). So regelt die Firmware von Danfoss selbst nach deinem Raumthermometer. |
| **`SBTR-001AEU` (`Shelly BLU TRV`)** | **Shelly BLU TRV (über das BLU Gateway)** | Eigener Adapter für **`Direkte Ventilsteuerung`** (Ventilantrieb mit `0–100 %`, `25 %` Notöffnung, wenn alle Sensoren ausfallen). Oder es schreibt deine Raumtemperatur in `external_temperature`, wenn du den Modus **`Keine Kalibrierung`** nutzt und das Shelly-eigene Thermostat eingeschaltet ist. Die Regeln zur Einrichtung stehen weiter unten. |
| **`SHTRV-01`** | **Shelly TRV (Gen1, WLAN)** | Unterstützt **`Direkte Ventilsteuerung`** (`0–100 %`) über seine Zahl `Ventilstellung` (siehe die Regeln zu Shelly weiter unten). Verhindert, dass das Schreiben des kleinsten Sollwerts `4,0 °C` versehentlich so zurückkommt, als hätte jemand das Thermostat auf `off` gestellt (beim Heizen ist `5,0 °C` der niedrigste Sollwert, den Better Thermostat schreibt, weil das TRV auch `4,5 °C` als `4,0 °C` annimmt). |
| **`SPZB0001`** | **Eurotronic Spirit Zigbee** | Unterstützt **`Direkte Ventilsteuerung`** (`0–100 %`) und begrenzt Werte für **`Versatzbasiert`** sicher auf die `±5,0 °C`, die das Gerät zulässt. |
| **`ZWA021`** | **Eurotronic Spirit Z / Aeotec Z-Wave** | Schaltet das TRV automatisch in seinen versteckten Z-Wave-Modus *Manufacturer Specific* (`Multilevel Switch`), wenn **`Direkte Ventilsteuerung`** gewählt ist. Unterstützt für **`Versatzbasiert`** den Z-Wave-Parameter 8 (Zehntelgrad, `0,1 °C`, ohne den reservierten Wert `-128`), sobald er in Home Assistant aktiviert ist. Steht Parameter 8 auf `-128` und ist **`Keine Kalibrierung`** gewählt, meldet es dem TRV deine Raumtemperatur (siehe [Raumtemperatur an das TRV schreiben](#room-temperature-written-to-the-trv)). Das Eurotronic `STELLA Z` wird bei **`Direkte Ventilsteuerung`** genauso behandelt; einen Offset-Parameter hat es nicht. |
| **`COZB0001`** | **Eurotronic Comet Zigbee** (auch wenn es sich als `SPZB0001` meldet, wie unter ZHA: Better Thermostat erkennt es an seiner IEEE-Adresse) | Gleicht eine Firmware aus, die `local_temperature_calibration` auf den internen Sollwert anwendet statt auf die gemeldete Temperatur. |
| **`SEA801-Zigbee` / `SEA802-Zigbee`** | **Zigbee-TRVs von Saswell / Tuya OEM, Nous `H1Z`** (über ZHA melden sie `TS0601`; Better Thermostat erkennt sie an der Herstellerkennung) | Gleicht Eigenheiten beim Runden des Offsets aus. *(Das Gerät lässt nur einen kleinen lokalen Offset zu. Wechsle zu **`Zieltemperaturbasiert`**, wenn sich am Heizkörper die Wärme staut!)* |
| **`BTH-RM` / `BTH-RM230Z`** | **Bosch Smart Home Thermostate** (ZHA: `RBSH-RTH0-BAT-ZB-EU` / `RBSH-RTH0-ZB-EU`) | Passt die Temperaturbereiche an und die Art, wie Climate-Entitäten mit zwei Sollwerten angesprochen werden. |
| **`ME167`** | **Avatto Zigbee TRV** | Reicht den Offset geprüft durch und gleicht den Zustand ab. |
| **`BHT-002-GCLZB`** | **Moes / Beca Wandthermostat** (Zigbee2MQTT: `BHT-002`, `BHT-002/BHT-006`) | Bereinigt fehlerhafte Gleitkommawerte der Kalibrierung (`±1e6`), die manchmal über Zigbee2MQTT ankommen. |
| **`TS0601` / `TS0601_thermostat` / `TV02-Zigbee`** | **Zigbee-TRVs von Tuya / Moes / TuYa OEM**, dazu die baugleichen Modelle in Zigbee2MQTT: Immax `07732L`, Emos `P5630S`, THALEOS `HY368` (`TS0601_thermostat`) sowie Moes `ZTRV-ZX-TV01-MS` / `TV01-ZB` / `ZTRV-ZX-TV02`, AlecoAir `HA-08_THERMO`, GIEX `TV06`, EKF `ETT-8` (`TV02-Zigbee`) | Rundet den Offset je nach Richtung und behandelt die Modi passend zu den eigenwilligen Tuya-Clustern. |
| **`18437` / `20480` / `38` / `KE100` (Matter)** | **Aqara Radiator Thermostat W600 (`18437`), IKEA LILJEBAGGE (`20480`), Tink Basics TRV (`38`, nur Geräte von Tink), Kasa KE100 hinter dem Kasa Hub (`KE100`)** | Die Matter-Integration von Home Assistant benennt die ersten drei nach ihrer Matter-Produkt-ID. Ihre Offset-Entitäten nehmen `-12,7` bis `12,7 °C` an, die Geräte wenden aber weniger davon an oder gar nichts. Beim W600 bleiben Werte für **`Versatzbasiert`** innerhalb der `±5,0 °C`, die es anwendet. Beim LILJEBAGGE mit Firmware `1.1.12` und neuer bleiben sie innerhalb der `±2,5 °C`, die es anwendet. Das LILJEBAGGE mit einer Firmware vor `1.1.12`, das Tink TRV und das KE100 über Matter wenden den Offset nicht auf die gemeldete Temperatur an. Better Thermostat bietet **`Versatzbasiert`** für sie deshalb nicht an und schreibt beim Kalibrieren keinen Offset; einen Offset, der noch im Gerät steht, setzt es beim Start auf `0` zurück. Nutze **`Zieltemperaturbasiert`**. |
| **`Eve Thermo` (HomeKit)** | **Eve Thermo über die Integration HomeKit Device von Home Assistant** | Ignoriert eine aktuelle Temperatur von genau `40,0 °C`, die die Entität des Thermostats zeitweise anstelle eines Messwerts zeigt, und kalibriert mit dem letzten Messwert davor. Ist der Raumsensor nicht verfügbar und kommt die Raumtemperatur von den TRVs, bleibt ein TRV mit `40,0 °C` außen vor, bis es wieder einen Messwert meldet. |
| **`Heater` (TermoWeb)** | **Elektroheizkörper von TermoWeb (`ha-termoweb`)** | Kehrt das Vorzeichen des Temperatur-Offsets automatisch um (bei TermoWeb senkt ein Offset von `+1 K` den gemeldeten Messwert um `1 K`). |

:::caution[Hinweise aus der Community zur Firmware günstiger TRVs]
- **Moes `BRT-100`:** In Berichten aus der Community bekannt für starke interne Eco-Sprünge (in Schritten von `1–2 °C`), die gegen einen externen Offset-Regelkreis arbeiten. Nutze **`Zieltemperaturbasiert`** und schalte in Zigbee2MQTT alle internen Zeitpläne und Eco-Modi ab.
- **Nedis `ZBHTR10WT`:** In mehreren Zigbee-Stacks stellt der Konverter nicht alle Funktionen bereit. Prüfe, ob die `climate`-Entität Sollwerte in Home Assistant zuverlässig übernimmt, bevor du das Gerät in Better Thermostat einbindest.
:::

Fehlt eine Anpassung für dein TRV-Modell? [Öffne ein Issue auf GitHub](https://github.com/KartoffelToby/better_thermostat/issues) und hänge die [Diagnosedaten](/de/faq/debugging/) an.

### Geräte mit eingebauter Unterstützung

[Works with Better Thermostat](/de/working-devices/works-with/) führt jedes Modell auf, für das es eine eigene Behandlung gibt, mit seinen Integrationen und den anderen Namen, unter denen es verkauft wird.

---

## Raumtemperatur an das TRV schreiben

Manche TRVs können nach einer Raumtemperatur regeln, die man ihnen sendet, statt nach ihrem eigenen Sensor. Bei diesen Modellen schreibt Better Thermostat seine Raumtemperatur an das Gerät:

- **Sonoff TRVZB und TRV-ZBT** (Zigbee2MQTT): in `external_temperature_input`. Außerdem stellt Better Thermostat die Auswahl des Temperatursensors am Gerät darauf um. Ein TRVZB, das über ZHA angelernt ist, bekommt den Wert in `external_temperature_sensor_value`, und sein Schalter `external_temperature_sensor` wird eingeschaltet. Ist die erweiterte TRV-Option **Sensorauswahl des TRV beibehalten** eingeschaltet, wird der Wert weiter geschrieben, aber die Auswahl und der Schalter bleiben so, wie du sie gesetzt hast. Mit `local_temperature` regelt zum Beispiel jedes TRV nach seinem eigenen Sensor (siehe [Konfiguration](/de/configuration/#second-step)).
- **Aqara SRTS-A01 (Smart Radiator Thermostat E1)** (Zigbee2MQTT): Better Thermostat schreibt die Raumtemperatur in `external_temperature_input` und stellt die Auswahl `sensor` am Gerät auf `external`, solange es normal regelt (`optimal`). Das SRTS-A01 verwirft einen externen Messwert nicht von selbst, wenn er veraltet. Deshalb stellt Better Thermostat `sensor` auf `internal` zurück, sobald der Raumsensor zu `sensor_fallback` oder `hold` führt (außer wenn **Sensorauswahl des TRV beibehalten** eingeschaltet ist). Gehört der eingestellte Raumsensor zum SRTS-A01 selbst, wird sein Messwert nicht zurückgeschrieben, und Better Thermostat lässt `sensor` auf `internal`. Ist **Sensorauswahl des TRV beibehalten** eingeschaltet, rührt Better Thermostat die Auswahl nicht an. Stelle `sensor` dann selbst auf `internal`.
- **Aqara Radiator Thermostat W600** (Zigbee2MQTT, `WT-A03E`): wird genauso behandelt wie das SRTS-A01, über dieselbe Auswahl `sensor` und `external_temperature_input`. Das W600 kehrt zu seinem eigenen Sensor zurück, wenn 75 Minuten lang keine Temperatur geschrieben wird. Better Thermostat frischt den Wert alle 30 Minuten auf und hält es so auf der Raumtemperatur. Für ein W600, das über Matter angelernt ist, gilt das hier nicht.
- **Danfoss Ally, Popp 701721, Hive UK7004240** (Zigbee2MQTT und ZHA): in `external_measured_room_sensor`, in Hundertstel Grad Celsius, wie Zigbee2MQTT es erwartet, aber nur mit dem Kalibrierungsmodus **Keine Kalibrierung**. Sobald das Gerät die Raumtemperatur hat, gleicht es seinen eigenen Sensor selbst ab. Jeder andere Kalibrierungsmodus würde dieselbe Abweichung ein zweites Mal korrigieren. Eine Änderung ab 0,1 °C wird sofort geschrieben. Ein unveränderter Wert geht mit der 30-Minuten-Auffrischung von Better Thermostat erneut hinaus. Das liegt innerhalb der Zeit, nach der das Gerät den Wert verwirft und zu seinem eigenen Sensor zurückkehrt: 3 Stunden, oder 35 Minuten mit eingeschaltetem `radiator_covered`. Better Thermostat ändert `radiator_covered` nicht; stelle es passend dazu ein, wie der Heizkörper verbaut ist. Über ZHA ist der Eingang die Zahl **Externer Temperatursensor** (`external_temperature_sensor`), die Grad Celsius erwartet, und `radiator_covered` ist der Schalter **Externen Temperatursensor priorisieren**. Offene Fenster werden nicht über `window_open_external` gemeldet, und `heat_available` wird nicht verwendet.
- **Shelly BLU TRV** (SBTR-001AEU, Shelly-Integration von Home Assistant): in seine Zahl **Externe Temperatur** (`external_temperature`), aber nur mit dem Kalibrierungsmodus **Keine Kalibrierung** und nicht bei **Direkte Ventilsteuerung**. Der Grund ist derselbe wie beim Danfoss Ally: Das TRV gleicht seinen eigenen Sensor ab, sobald es die Raumtemperatur hat, und bei direkter Ventilsteuerung ist sein eigenes Thermostat aus. Geschrieben werden nur Messwerte, die Better Thermostat annimmt; sein Sensorfilter kann eine kleine oder flackernde Änderung eine Weile zurückhalten. Eine angenommene Änderung ab 0,1 °C wird sofort geschrieben. Ein unveränderter Wert geht mit dem ersten angenommenen Messwert oder der ersten 30-Minuten-Auffrischung erneut hinaus, die mindestens 5 Minuten nach dem letzten Schreiben kommt. So liegen zwischen zwei Schreibvorgängen weniger als 35 Minuten. Fehlt die Zahl oder ist sie deaktiviert, steht einmal eine Warnung im Protokoll.
- **Eurotronic Spirit Z / Aeotec ZWA021** (Z-Wave JS): als Sensor-Multilevel-Report für die Lufttemperatur (Command Class 49), aber nur, solange drei Dinge gelten: Der Kalibrierungsmodus ist **Keine Kalibrierung**, der Kalibrierungstyp ist nicht **Direkte Ventilsteuerung**, und der Temperatur-Offset des TRV (Konfigurationsparameter 8) steht auf seinem reservierten Wert `-128` (*External temperature sensor*). Better Thermostat schreibt diesen Wert nie selbst: Home Assistant legt die Offset-Entität deaktiviert an, also aktiviere sie und stelle sie auf `-128`. Fügst du danach ein TRV hinzu, ist bei der Einrichtung **Keine Kalibrierung** vorausgewählt. Ist das TRV schon in Better Thermostat, wähle **Keine Kalibrierung** in seinen Optionen. Ein geänderter Wert wird sofort gemeldet. Ein unveränderter Wert geht mit dem ersten Messwert oder der ersten 30-Minuten-Auffrischung erneut hinaus, die mindestens 15 Minuten nach der letzten Meldung kommt.

Better Thermostat schreibt keinen Wert, solange der Raumsensor keinen Messwert liefert oder wenn der Raumsensor zum TRV selbst gehört.

---

## TRVs, die über Matter an einen Raumsensor gebunden sind

Manche Matter-Thermostate, etwa das Eve Thermo, lassen sich an einen Raumtemperatursensor binden (Matter Binding). Sie übernehmen ihre gemessene Temperatur dann von diesem Sensor und regeln den Raum selbst danach. Die Matter-Integration von Home Assistant zeigt das am Gerät des Thermostats mit dem Diagnose-Binärsensor **Fernmessung der lokalen Temperatur**. Solange er an ist, überlässt Better Thermostat dem Thermostat die Regelung:

- Bei der Einrichtung und in den Optionen nimmt das Thermostat nur den Kalibrierungsmodus **Keine Kalibrierung** an, und er ist vorausgewählt. Jeder andere Modus würde einen zweiten Regelkreis über den des Thermostats legen und wird abgelehnt. Ein neues Thermostat startet mit dem Kalibrierungstyp **Zieltemperaturbasiert**.
- Better Thermostat sendet die Solltemperatur unverändert, auch bei einem Eintrag, den du vor der Bindung eingerichtet hast.
- Better Thermostat schreibt den Temperatur-Offset des Thermostats nie und setzt ihn auch nie zurück. Solange die Fernmessung an ist, ignoriert das Eve Thermo diesen Offset und regelt nach dem unveränderten Messwert des gebundenen Sensors. Korrigiere einen falschen Raumwert also am Sensor selbst. Der Offset gilt wieder, sobald das Thermostat auf seinen eigenen Sensor zurückfällt.

Ist dieser Binärsensor nicht verfügbar, sendet Better Thermostat die Solltemperatur weiter unverändert und lässt den Offset in Ruhe. Einrichtung und Optionen bestehen nur auf „Keine Kalibrierung“, solange er an ist. Die Erkennung von Fenstern und Türen, Gruppen, Presets und alles andere in Better Thermostat funktionieren weiter.

Den Raumtemperatursensor musst du bei der Einrichtung trotzdem angeben. Wähle den Sensor, an den das Thermostat gebunden ist. Better Thermostat zeigt dann dieselbe Raumtemperatur, nach der das Thermostat regelt.

Diese Thermostate bieten über Matter keine Ventilsteuerung an. Der Kalibrierungstyp **Direkte Ventilsteuerung** steht für sie deshalb nicht zur Wahl.

---

## Shelly BLU TRV (direkte Ventilsteuerung & Reparaturmeldung)

Nutze die **Shelly**-Integration, die Home Assistant mitbringt, mit einem passenden Shelly BLU Gateway (zum Beispiel dem BLU Gateway Gen3):

1. **Schalte zuerst die interne Temperaturautomatik von Shelly ab**, in den Einstellungen des Shelly-Geräts. Home Assistant ersetzt dann den Ventilsensor, der sich nur lesen lässt, durch eine beschreibbare Entität **`Ventilstellung` (`number.*`)** am selben TRV-Gerät (ein Gateway kann mehrere TRVs bedienen, und die `number` muss zum selben Gerät gehören wie die `climate`-Entität). Warte, bis diese `number`-Entität verfügbar ist, bevor du Better Thermostat einrichtest. *(Das Shelly TRV Gen1 `SHTRV-01` veröffentlicht seine Zahl `Ventilstellung` immer und muss nicht umgestellt werden, siehe [Shelly TRV Gen1](#shelly-trv-gen1-shtrv-01-direct-valve-control) weiter unten.)*
2. Wähle in Better Thermostat (Seite 2):
   - **`Kalibrierungstyp`:** **`Direkte Ventilsteuerung`**
   - **`Kalibrierungsmodus`:** einen der **5 Modi, die eine Ventilöffnung berechnen**: **`KI zeitbasiert (Standard)`**, **`TPI-Regler`**, **`(KI) MPC v2 (QP + Kalman, experimentell)`**, **`PID-Regler`** oder **`MPC prädiktiv (Beta)`**.
3. **Warum du die Reparaturmeldung *„inkompatibler Ventilregler“* (`invalid_valve_calibration`) sehen kannst:**
   - `Nur externer Sensorversatz`, `Aggressiv` und `Keine Kalibrierung` berechnen keine Ventilöffnung von `0–100 %`. Die Einrichtung lehnt diese Kombination ab. Enthält eine gespeicherte Konfiguration sie trotzdem, zeigt Better Thermostat eine Reparaturmeldung, schickt zur Sicherheit **`0 %` (geschlossen)** (auch `Boost` ist blockiert) und hält den Eintrag geladen. So versucht es weiter, das Ventil zu schließen, bis du **Konfigurieren** öffnest und einen der 5 Ventilmodi von oben wählst.
4. **Was im Alltag mit einem so eingebundenen Shelly BLU TRV anders ist:**
   - Die `number` für das Ventil (`0–100 %`) ist das **einzige** Stellglied: Better Thermostat sendet keine Sollwerte, HVAC-Modi oder Offsets an das BLU TRV. Was das BLU TRV an Sollwert oder Modus meldet, ändert die Solltemperatur des Raums in Better Thermostat nicht. Ändere Temperaturen und Modi an der Entität von Better Thermostat.
   - Schaltest du Better Thermostat auf `off` oder öffnest du ein Fenster oder eine Tür, schließt das Ventil auf **`0 %`**.
   - **Alle Sensoren ausgefallen (`hold`-Modus):** Der interne Regelkreis von Shelly ist abgeschaltet. Fallen dein Raumsensor *und* die eigene Temperaturmessung des TRV gleichzeitig aus, fordert Better Thermostat deshalb eine feste **Notöffnung des Ventils von `25 %`** an (außer wenn Better Thermostat auf `off` steht oder ein Fenster oder eine Tür offen ist), bis 5 Minuten lang wieder ein Temperaturmesswert da ist ([Eingeschränkter Modus](/de/faq/degraded-mode/)).
   - **Nicht verfügbare Geräte und Ausfälle:** Ist die `number` für das Ventil nicht verfügbar, weicht Better Thermostat nicht auf Befehle für Sollwert oder HVAC-Modus aus. Es gelten die üblichen Schreibabstände und Wiederholungen. Stelle die Verbindung zum Gateway wieder her, oder lade die Shelly-Integration nach einem Firmware-Update neu, wenn ihre Entitäten nicht von selbst zurückkommen.
5. **Zurück zur eingebauten Temperaturregelung von Shelly (eigenes Thermostat):**
   - Stelle zuerst Better Thermostat auf **`off`**, warte, bis das Ventil **`0 %`** meldet, und stoppe jede andere Automation, die das Ventil schreibt. Schalte die Temperaturautomatik in Shelly wieder ein und warte, bis Home Assistant die Entitäten des Geräts aktualisiert hat. Stelle dann den **`Kalibrierungstyp`** in Better Thermostat auf **`Zieltemperaturbasiert`** (und den **`Kalibrierungsmodus`** auf **`Keine Kalibrierung`**, wenn Better Thermostat seine Solltemperatur unverändert weitergeben und die Raumtemperatur in Shellys `number` **Externe Temperatur** schreiben soll, siehe [Raumtemperatur an das TRV schreiben](#room-temperature-written-to-the-trv)). Stelle den internen Regelmodus von Shelly nie um, während Better Thermostat das Ventil steuert.

### Shelly TRV Gen1 (`SHTRV-01`): direkte Ventilsteuerung

Das TRV Gen1 ist über WLAN mit der **Shelly**-Integration von Home Assistant verbunden. Es veröffentlicht neben seiner `climate`-Entität jederzeit eine beschreibbare Entität **`Ventilstellung`** (`number.*`). Wähle **`Direkte Ventilsteuerung`** mit einem der 5 Modi, die eine Ventilöffnung berechnen, wie oben beim BLU TRV.

- Wird eine Ventilstellung geschrieben, schaltet das Gen1 seine eigene Temperaturautomatik ab. Sie bleibt aus, solange Better Thermostat das Ventil steuert, weil Better Thermostat dem TRV dann keine Sollwerte oder HVAC-Modi sendet.
- Stellst du eine Temperatur am TRV selbst, in der Shelly-App oder über seine `climate`-Entität ein, schaltet das Gen1 seine eigene Regelung wieder ein. Auch ein Shelly-Zeitplan kann das auslösen. Better Thermostat bemerkt, dass das Ventil seine vorgegebene Stellung verlässt, und schreibt die Stellung erneut, was die Regelung des Gen1 wieder abschaltet. Schalte Shelly-Zeitpläne an einem TRV ab, das Better Thermostat steuert.
- Die Schritte 3 und 4 der Regeln für das BLU TRV oben gelten unverändert, auch die Notöffnung von `25 %`, wenn alle Sensoren ausfallen.
- Um dem Gen1 die Regelung zurückzugeben, stelle den **`Kalibrierungstyp`** auf **`Zieltemperaturbasiert`**. Der nächste Sollwert, den Better Thermostat schreibt, schaltet die eigene Regelung des Gen1 wieder ein.

---

## ESPHome (direkte Ventilsteuerung)

Für eine Climate-Entität von ESPHome steht der Kalibrierungstyp **`Direkte Ventilsteuerung`** zur Wahl, wenn ihr Gerät auch eine `number` hat, die die Ventilöffnung setzt. Deine ESPHome-Konfiguration muss diese Bedingungen erfüllen:

- **Name:** Die Zahl hat einen englischen Namen, der `valve` enthält und auf `position`, `opening` oder `degree` endet, zum Beispiel `Valve position`. Eine Nummer dahinter (`Valve position 1`) oder `percent` ist in Ordnung. Ein Name mit einem Wort wie `min`, `max`, `limit`, `default` oder `closing` gilt als Einstellung und wird nie geschrieben.
- **Einheit:** `%` oder keine. Better Thermostat rechnet seine `0–100 %` auf `min_value` und `max_value` der Zahl um. Der kleinste Wert ist das geschlossene Ventil.
- **Eine Zone pro Gerät:** Das Gerät hat genau eine Climate-Entität und genau eine solche Zahl, deaktivierte Entitäten mitgezählt. Gibt es eines davon mehrfach, kann Better Thermostat nicht erkennen, welches Ventil zu welcher Zone gehört, und schreibt keines. Es sendet dann nur die Solltemperatur und den Modus an die Climate-Entität, und der Raum wird nur geregelt, wenn der Node das Ventil selbst bewegt. Ohne einen solchen Regler behält das Ventil seine letzte Öffnung. War `Direkte Ventilsteuerung` schon gewählt, nennt das Protokoll die Entitäten. Für mehrere Zonen an einem ESP, etwa bei einer Fußbodenheizung, lege pro Zone ein [Untergerät (Sub-Device)](https://esphome.io/components/esphome/#sub-devices) an und ordne ihm die Climate-Entität und die Ventil-Zahl der Zone zu. So bleiben auch die Offset-Zahlen der Zonen getrennt.
- **Ein Regler pro Ventil:** Der Node darf das Ventil nicht selbst bewegen, während Better Thermostat es tut. Better Thermostat sendet die Solltemperatur und den Modus weiter an die Climate-Entität. Ein `bang_bang`- oder `pid`-Climate, das dasselbe Ventil steuert, würde also dagegen arbeiten.

Lade Better Thermostat neu, nachdem du die Entitäten des Nodes geändert hast.

---

## RAMSES RF

- Unterstützt werden nur die `climate`-Entitäten der Evohome-Heizzonen, die [RAMSES RF](https://github.com/ramses-rf/ramses_cc) bereitstellt. Wähle die einzelne Zone (zum Beispiel `climate.controller_42_123456_room`), **nicht** die Entität des Systemreglers.
- Sollwerte zum Heizen nutzen `ramses_cc.set_zone_mode` mit `permanent_override`. So ersetzen weder ein Wechsel im Zeitplan von Evohome noch die Standardwerte von RAMSES RF
die angeforderte Temperatur.
- Schaltest du ausdrücklich auf **OFF**, gilt der Mindest-Sollwert, der für die Zone eingestellt ist.
- Der Adapter ist zwingend auf die Zonenkonfiguration angewiesen, die der Evohome-Regler mit der RAMSES-RF-Nachricht 000A sendet. Direkt nach dem Start von Home Assistant kann sie noch fehlen. Bis die nötige Konfiguration da ist, hält der Adapter Steuerbefehle zurück, statt sich auf voreingestellte Temperaturgrenzen zu verlassen. Bleibt die Konfiguration aus, prüfe am Zustand der Entität in
Home Assistant, ob ramses_cc die Zonenkonfiguration vom Regler bekommen hat.
- Mit der Aktion `ramses_cc.send_packet` (sie muss in der Integration unter `Settings` - `Advanced features` eingeschaltet sein) forderst du die Zonenkonfiguration gezielt
mit dem [Paket 000A](https://github.com/ramses-rf/ramses_protocol/wiki/000A:-Zone-Configuration) beim Regler an:

   ```yaml
   action: ramses_cc.send_packet
   data:
      device_id: "42:123456"   # durch die ID deines Reglers ersetzen
      verb: "RQ"
      code: "000A"
      payload: "00"            # durch den Index der betroffenen Zone ersetzen
   ```
---

## Bekannte Grenzen

### 1. Better Thermostat kann nur Entitäten nutzen, die deine Integration bereitstellt

Better Thermostat hat kein eigenes Funkmodul für Zigbee, Z-Wave oder Bluetooth:
- **`Versatzbasiert`** braucht am TRV-Gerät eine beschreibbare Offset-Entität (`number` oder `select`). Bei Z-Wave JS werden Konfigurationsparameter in `°C`, `0,1 °C` oder `0,01 °C` unterstützt, etwa Parameter 8 in Zehntelgrad beim Eurotronic Spirit Z / Aeotec `ZWA021`, sobald du die anfangs deaktivierte Entität in Home Assistant aktivierst und Better Thermostat neu lädst.
- **`Direkte Ventilsteuerung`** braucht eine beschreibbare Entität für die Ventilöffnung (oder eine eigene Anpassung für das Modell).
- **`Zieltemperaturbasiert`** funktioniert mit jedem `climate`-TRV, das eine Solltemperatur oder einen Sollbereich hat.
- Better Thermostat kann ein schlafendes Batterie-TRV nicht schneller aufwecken. Zwischen zwei normalen Schreibvorgängen lässt es mindestens **30 Sekunden** vergehen (**10 Minuten** mit der HomematicIP-Option), um Batterien und Funkzeit zu schonen.

### 2. Eingefrorene Sensoren erkennt nur die Integration an der Verfügbarkeit

Jeder Algorithmus verlässt sich auf deinen **`Raumtemperatursensor`**. Wird dieser Sensor `unavailable`/`unknown` (oder verlässt er den Bereich von `-50 bis 60 °C`), stuft Better Thermostat nach 2 Minuten zurück: auf `sensor_fallback`, wenn mindestens eine TRV-Temperatur nutzbar bleibt, oder auf `hold`, wenn der Raumsensor und alle Messwerte der TRVs fehlen. Bei `hold` behält es den letzten Zustand bei. Geräte mit direkter Ventilsteuerung, die sich nur über das Ventil steuern lassen, bekommen stattdessen eine Notöffnung von `25 %` ([Eingeschränkter Modus](/de/faq/degraded-mode/)). Stürzt aber ein Sensor ab und sendet nichts mehr, während seine Integration für immer eingefrorene `20,4 °C` zeigt, gilt er in Home Assistant weiter als verfügbar!
- **Abhilfe:** Schalte in **Zigbee2MQTT** die **Verfügbarkeit** ein (und `expire_after` bei eigenen MQTT-Sensoren). Stelle in **ZHA** ein, **nach welcher Zeit ein Gerät als nicht verfügbar gilt**, und prüfe, ob diese Überwachung aktiv ist.

### 3. Ein TRV gehört zu höchstens einem Better Thermostat

Die Einrichtung verhindert, dass du dasselbe TRV zwei Räumen von Better Thermostat zuordnest: Zwei Regler, die um ein Ventil streiten, machen die Kalibrierung unbrauchbar. Alte Konfigurationen, die sich ein TRV teilen, zeigen die Reparaturmeldung [Thermostat in mehreren Räumen](/de/faq/shared-trv/). Fasse mehrere TRVs desselben Raums stattdessen in **einem** Eintrag von Better Thermostat zusammen.

### 4. Kein eingebautes Kesselrelais und kein Zeitplan

Better Thermostat steuert die TRVs eines Raums und auf Wunsch ein Klimagerät, aber keine zentralen Kesselschalter, Heizkurven oder Zeitpläne. Ergänze es mit einer einfachen [Kessel-Automation über `hvac_action`](/de/deep-explanations/central-heating-thermostat/) und dem mitgelieferten **[Blueprint „Weekly Heating Schedule“](/de/setup/automation-blueprints/)**.

### 5. Luftfeuchtigkeit dient nur der Anzeige und als Auslöser

Mit einem Luftfeuchtigkeitssensor zeigt die `climate`-Entität die aktuelle Luftfeuchtigkeit und löst Automationen mit `humidity_high` / `current_humidity_changed` aus. Solltemperaturen verschiebt er nicht.

### 6. Wetter-Entitäten müssen eine Vorhersage liefern

Nutzt du eine `weather.*`-Entität für den [Sommermodus](/de/deep-explanations/summer-mode/), muss die Integration die Wettervorhersagen von Home Assistant unterstützen. Bleiben Vorhersagen länger als 3 Stunden aus, erlaubt Better Thermostat zur Sicherheit das Heizen, bis sie wieder kommen (oder nutze stattdessen einen lokalen **`Außentemperatursensor`**).

### 7. Fahrenheit-Systeme: Änderungsraten bleiben in Kelvin, Celsius-TRVs runden auf ganze `°F`

- Diagnosesensoren für Änderungsraten und Abweichungen (`Temperaturänderung`, `Gelernte Aufheizrate`, `Gelernte Abkühlrate`, `MPC-Heizverstärkung`, `MPC-Wärmeverlust`, `MPC v2 Störgröße` in `K/min` und `PID-Abweichung` in `K`) geben Temperatur*unterschiede* immer in **Kelvin** an (`1 K = 1,8 °F`) ([Entitäten & Attribute](/de/setup/entities/)).
- Die meisten Zigbee-TRVs arbeiten intern in Schritten von `0,5 °C` (`0,9 °F`) und runden Fahrenheit-Zustände in Home Assistant auf ganze Grad (`70 °F`, `71 °F`). Wenn `71,5 °F` als `71 °F` oder `72 °F` zurückkommt, soll Better Thermostat den Wert nicht endlos neu senden. Deshalb behält es deine Solltemperatur von `71,5 °F` und rundet gesendete Befehle auf das Raster des Geräts in ganzen `°F`.

### 8. Lernende Algorithmen werden über Tage besser, nicht über Minuten

`KI zeitbasiert` lernt über vollständige Heiz- und Abkühlzyklen, und `(KI) MPC v2` findet seine Störgrößenschätzung innerhalb von Stunden. `PID-Regler` und `MPC prädiktiv` sind im Beta-Stadium (`MPC prädiktiv` beansprucht das Ventil stärker und kann in Räumen mit mehreren TRVs überreagieren), und `(KI) MPC v2` ist für TRVs mit direkter Ventilsteuerung experimentell ([Kalibrierungstypen & Algorithmen](/de/calibration_algorithms/)).
