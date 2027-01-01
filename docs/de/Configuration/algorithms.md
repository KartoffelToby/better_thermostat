---
englishVersion: "fa5d4c33a7b3"
title: Kalibrierungstypen & Algorithmen
description: Was den Kalibrierungstyp (wie Better Thermostat mit deinem TRV spricht) vom Kalibrierungsmodus (die 8 Regelalgorithmen) unterscheidet, mit konkreten Zahlenbeispielen.
slug: de/calibration_algorithms
---

Wenn du in Better Thermostat ein Heizkörperthermostat (TRV) konfigurierst (Seite 2), triffst du **zwei getrennte Entscheidungen**, deren Namen ähnlich klingen:

1. **`Kalibrierungsmodus` (das Gehirn der Regelung):** *Wie viel Wärme braucht der Raum gerade?* (8 Algorithmen zur Auswahl)
2. **`Kalibrierungstyp` (der Weg zur Hardware):** *Wie gibt Better Thermostat diesen Wärmebedarf an genau dein TRV weiter?* (3 Wege)

```mermaid
flowchart LR
    S["Raum: 19,0 °C | Soll: 21,0 °C"] --> M["1. Kalibrierungsmodus (Gehirn): berechnet Wärme / Ventil-%"]
    M --> T["2. Kalibrierungstyp (Weg): steuert dein TRV"]
    T --> V1["Direkte Ventilsteuerung: stellt den Ventilmotor z. B. auf 65 %"]
    T --> V2["Versatzbasiert: verschiebt den TRV-Offset z. B. auf -4,0 °C"]
    T --> V3["Zieltemperaturbasiert: hebt den TRV-Sollwert z. B. auf 25,0 °C"]
```

Die Zahl **Zieltemperatur-Offset** verschiebt das Soll, auf das Better Thermostat intern heizt.
Die angezeigte Solltemperatur und die gespeicherten Presets ändern sich dadurch nicht. Ein Beispiel:
Bei einem Soll von 19 °C und einem Offset von +0,5 °C regelt Better Thermostat auf 19,5 °C. Die Einstellung
bleibt nach einem Neustart erhalten und nimmt Werte von -10 bis +10 °C an (oder -18 bis +18 °F).
Das wirksame Soll bleibt immer in dem Bereich, den das jeweilige Gerät unterstützt. In einem Raum mit
Kühlung endet es einen Schritt unter dem Kühl-Sollwert, den der Offset nie verändert. Die Attribute
`target_offset` und `regulation_target_temp` geben den Offset und das wirksame Soll in °C aus.

---

## Teil 1 (`Kalibrierungstyp`): Wie Better Thermostat mit deinem TRV spricht

Better Thermostat bietet immer **`Zieltemperaturbasiert`** an. **`Direkte Ventilsteuerung`** und **`Versatzbasiert`** kommen automatisch dazu, sobald dein TRV und seine Integration diese Kanäle zum Schreiben freigeben.

Was jede Option tatsächlich über Funk sendet, zeigt diese alltägliche Momentaufnahme:

- **Deine gewünschte Solltemperatur:** `21,0 °C`
- **Externer Raumsensor (auf dem Tisch):** `19,0 °C` *(der Raum ist `2,0 °C` zu kalt)*
- **Interner Sensor des TRV (neben dem heißen Rohr):** `23,0 °C` *(misst `4,0 °C` zu warm, das TRV würde sein Ventil von sich aus also schließen!)*

### 1. `Direkte Ventilsteuerung` *(höchste Präzision: nimm sie, wenn sie angeboten wird)*

- **Was gesendet wird:** Dieser Typ umgeht den internen Regelkreis des TRV und stellt den Ventilmotor direkt auf einen Wert zwischen **`0 %` und `100 %`**, zum Beispiel auf **`65 %`**. Der Schieberegler `Maximale Ventilöffnung` deines TRV begrenzt den Wert nach oben.
- **Was es bringt:**
  Der Algorithmus stellt die Ventilöffnung selbst ein, statt die Logik des TRV darum zu bitten. Die Reaktion kommt ohne Umweg, und aus dem Verhalten des Raums lässt sich sauberer lernen. Die Ventilstellung ist noch nicht die Wärmeabgabe (dazwischen liegen die Vorlauftemperatur und die Ventilautorität), aber sie ist der direkteste Zugriff, den Better Thermostat auf das Gerät bekommen kann. Jeder Modus läuft auch ohne direkte Ventilsteuerung.
- **Passende Algorithmen:** Funktioniert mit den **5 Modi, die eine Ventilöffnung berechnen**: `KI zeitbasiert (Standard)`, `TPI-Regler`, `(KI) MPC v2 (QP + Kalman, experimentell)`, `PID-Regler` und `MPC prädiktiv (Beta)`.
  - Kombinierst du `Direkte Ventilsteuerung` mit `Aggressiv`, `Nur externer Sensorversatz` oder `Keine Kalibrierung`, fallen normale TRVs automatisch auf die Steuerung über den Sollwert zurück (`Zieltemperaturbasiert`). Bei TRVs, die sich nur über das Ventil steuern lassen, etwa dem **Shelly BLU TRV**, lehnt die Einrichtung unpassende Modi ab. Steht ein solcher Modus in einer gespeicherten Konfiguration, gibt Better Thermostat den **Ventilbefehl `0 %`** aus, bis du einen passenden Regler wählst. Home Assistant zeigt dann eine Reparaturmeldung, und das Heizen ist gesperrt, auch mit `Boost`.
- **Preset Boost**: Solange Boost heizt, öffnet Better Thermostat das Ventil in den 5 Modi, die das Ventil schreiben, bis zum Wert *Maximale Ventilöffnung* des TRV. Unter `Aggressiv`, `Nur externer Sensorversatz` und `Keine Kalibrierung` sendet Boost dem TRV seinen höchsten Sollwert und lässt das Ventil in Ruhe, weil nach dem Ende von Boost nichts das Ventil zurückstellen würde. Ein TRV, das sich nur über das Ventil steuern lässt (etwa das Shelly BLU TRV) und dessen gespeicherte Konfiguration einen unpassenden Kalibrierungsmodus enthält, bleibt auch während Boost gesperrt und bekommt den Ventilbefehl `0 %`. Wird das TRV während Boost ausgeschaltet (Better Thermostat aus, ein Fenster offen, kein Heizbedarf), schließt ein Ventil, das Better Thermostat schreibt, auf 0 %.
- **Solltemperatur, die mit dem Ventilbefehl mitgeht:** Ein TRV wie das Sonoff TRVZB lässt sein eigenes Thermostat neben dem Ventilbefehl weiterlaufen. Unter `TPI-Regler`, `PID-Regler`, `MPC prädiktiv (Beta)` und `(KI) MPC v2 (QP + Kalman, experimentell)` sendet Better Thermostat ihm deshalb zusätzlich eine Solltemperatur, damit dieses Thermostat nicht gegen das Ventil arbeitet. Das TRV-Display zeigt diesen Wert und nicht das Soll deines Raums. Keiner der folgenden Sollwerte gilt, solange das TRV ausgeschaltet ist (Better Thermostat aus, ein Fenster oder eine Tür offen bei eingeschalteter Fenstererkennung, kein Heizbedarf). Ein TRV, das nach einem gebundenen Sensor regelt, bekommt statt der Sollwerte für geschlossenes und offenes Ventil das Soll deines Raums.
  - **Ventil geschlossen (`0 %`):** Der Sollwert liegt unter dem eigenen Messwert des TRV: um einen Sollwertschritt, wenn der Raum sein Soll genau hält, und umso weiter, je mehr der Raum darüber liegt, bis hinunter zum Minimum des TRV. Das Ergebnis wird dann auf den Sollwertschritt des TRV gerundet, und zwar nach unten, solange Better Thermostat im Leerlauf ist oder kühlt: Ein Messwert von `21,1 °C` mit einem Schritt von `0,5 °C` ergibt `20,5 °C`, wenn der Raum sein Soll hält. Bei einem Soll von `19,0 °C`, einem Raum mit `21,1 °C`, einem TRV-Messwert von `21,0 °C`, einem TRV-Minimum von `4,0 °C` und einem Schritt von `0,5 °C` bekommt das TRV `9,5 °C`. Dasselbe gilt, solange ein Klimagerät läuft.
  - **Ventil offen:** Der Sollwert ist das Soll deines Raums oder liegt `1,0 °C` über dem eigenen Messwert des TRV (bei einem TRV mit größerem Schritt einen Sollwertschritt darüber). Der höhere der beiden Werte gilt. Er wird auf den Sollwertschritt des TRV aufgerundet und beim Maximum des TRV gekappt. So schließt das TRV nicht das Ventil, das Better Thermostat gerade geöffnet hat. Bei einem Soll von `19,0 °C`, einem TRV-Messwert von `21,1 °C` und einem Schritt von `0,5 °C` bekommt das TRV `22,5 °C`.
  - **Wenn Better Thermostat nicht mehr läuft:** Das TRV behält den zuletzt gesendeten Sollwert. Ist das der Sollwert für das geschlossene Ventil, heizt das TRV erst wieder, wenn sein eigener Messwert darunter fällt, wenn Better Thermostat wieder läuft oder wenn du das TRV selbst einstellst. Hatte das TRV aufgehört, seine eigene Temperatur zu melden, sodass die Sollwerte für geschlossenes und offenes Ventil zurückgehalten wurden, behält es den Sollwert von davor, und der kann hoch sein.
  - **Unter `KI zeitbasiert (Standard)`:** Das TRV bekommt das Soll deines Raums.
  - **Solange Boost heizt:** Das TRV bekommt statt der Sollwerte oben seine Höchsttemperatur.
- **Fehlender Temperaturwert des TRV:** Die Ventilöffnung richtet sich nach deinem Raumsensor und nicht nach der eigenen Temperatur des TRV. Auch bei einem TRV, das seine eigene Temperatur nicht mehr meldet, wird das Ventil weiter geöffnet und geschlossen. Nur die Solltemperatur, die den Ventilbefehl begleitet, wird zurückgehalten, bis das TRV wieder eine Temperatur meldet.

#### Direkte Ventilsteuerung

#### Geräte, die sie unterstützen

Die direkte Ventilsteuerung gibt es für TRVs, die ihre Ventilstellung als beschreibbare Entität anbieten, und für die unten als *eingebaut* markierten Modelle, deren Ventilsteuerung Better Thermostat selbst mitbringt:

- **Sonoff TRVZB** (über Zigbee2MQTT oder ZHA), *eingebaut*: Better Thermostat schreibt den Öffnungs- und den Schließgrad, die das TRV anbietet
- **Sonoff TRV-ZBT** (über Zigbee2MQTT oder ZHA), *eingebaut*: Better Thermostat schreibt seine Stellung sowohl in `heating_valve_position` als auch in `idle_valve_position`, damit das Ventil sie hält, egal ob der eigene Regler des TRV heizt. ZHA zeigt die beiden als Öffnungs- und Schließgrad
- **Eurotronic Spirit Z / Aeotec ZWA021 / Eurotronic Stella Z** (Z-Wave JS), *eingebaut*: Better Thermostat steuert das Ventil über die Command Class „Multilevel Switch“
- **Shelly BLU TRV**, sobald du sein eingebautes Thermostat auf der Shelly-Seite ausgeschaltet hast und Home Assistant die Entität für die Ventilstellung zeigt. Lade Better Thermostat nach dem Umschalten neu, damit es die Entität findet
- **Shelly TRV Gen1** (`SHTRV-01`), über seine Entität für die Ventilstellung. Die erste Stellung, die Better Thermostat schreibt, schaltet die eigene Temperaturregelung des TRV aus
- **TRVs über MQTT / Zigbee2MQTT** oder **Z-Wave JS** mit beschreibbaren Entitäten für die Ventilstellung (etwa Eurotronic Spirit Zigbee `SPZB0001` oder TRVs von Danfoss/Popp/Hive)
- **ESPHome-Geräte** mit einer Climate-Entität und einer `number` für die Ventilstellung, siehe [ESPHome](/de/working-devices/compatibility/#esphome-direct-valve-control)
- **ZHA-TRVs**, deren Quirk die Ventilstellung als beschreibbare `number`-Entität anbietet. Eine Ventilstellung, die ZHA nur als `sensor` zeigt, etwa der PI-Heizbedarf des Bosch Radiator Thermostat II, meldet die Öffnung, kann sie aber nicht setzen

Ohne eingebaute Steuerung muss sich die Ventil-Entität beschreiben lassen. Bietet das Gerät sowohl eine beschreibbare Zahl für das Ventil als auch einen Sensor, der die Öffnung nur meldet, schreibt Better Thermostat die Zahl. Einen Schließgrad wie den des Sonoff TRVZB nimmt Better Thermostat nie als Ventil-Entität, weil er das Gegenteil der Öffnung enthält. Ein TRVZB hat direkte Ventilsteuerung, solange mindestens eine seiner Ventil-Zahlen aktiviert ist: Better Thermostat schreibt den Öffnungsgrad und den Schließgrad, letzteren als Gegenwert zur Öffnung, und weicht nur dann auf eine andere Ventil-Zahl aus, wenn keiner der beiden aktiviert ist. Sind alle deaktiviert, aktiviere die Entität für den Öffnungsgrad und lade Better Thermostat neu. Ein TRV-ZBT hat keinen Schließgrad: Seine zweite Zahl ist die Öffnung im Leerlauf. Sie bekommt die Stellung unverändert, und zurückgelesen wird das Ventil aus `heating_valve_position`.

### 2. `Versatzbasiert` *(lokale Temperaturkalibrierung)*

- **Was gesendet wird:** Better Thermostat schreibt einen Kalibrierungsversatz (Offset), zum Beispiel **`-4,0 °C`**, in die Entität `number.<trv>_local_temperature_calibration` des TRV. Dazu kommt, was der aktive Algorithmus an Verstärkung oder Drosselung verlangt. Die Solltemperatur auf dem TRV bleibt bei **`21,0 °C`**. Das TRV hält seine `23,0 °C` am Rohr jetzt für `19,0 °C` und öffnet sein Ventil.
- **Was es bringt:** Das Display am Heizkörper zeigt weiter das echte Soll deines Raums, `21,0 °C`, und keine verschobenen Zahlen.
- **Automatische Übernahme des externen Sensors:** TRVs mit einem eigenen Register für einen externen Sensor, etwa **Sonoff `TRVZB`**, **Sonoff `TRV-ZBT` (Gen2)** und **Aqara `SRTS-A01`**, bekommen die aktuelle Temperatur deines Raumsensors zusätzlich automatisch direkt ins TRV geschrieben ([Raumtemperatur, die ins TRV geschrieben wird](/de/working-devices/compatibility/#room-temperature-written-to-the-trv)).

:::caution[Achte auf enge Offset-Grenzen der Hardware!]
Viele TRVs begrenzen ihren lokalen Offset in der Firmware (zum Beispiel auf `±2,5 °C` beim Saswell `SEA801`/`SEA802`, auf `±5,0 °C` beim Eurotronic Spirit, auf `-6,0 °C` bei mehreren Tuya-Modellen oder auf `-12,7 °C` beim Sonoff TRVZB).

**Was schiefgeht:** Sitzt dein Heizkörper hinter einem Vorhang, einem Sofa oder einer Verkleidung, kann die gestaute Luft dort `27 °C` erreichen, während der Raum `19 °C` hat (`8 °C` Unterschied). Ein TRV mit der Grenze `-5,0 °C` kann die `27 °C` dann nur auf `22 °C` korrigieren. Es hält den Raum weiter für wärmer als `21 °C` und **hört auf zu heizen, während dein Raum kalt bleibt!**

**Die Lösung:** Stelle den `Kalibrierungstyp` von `Versatzbasiert` auf **`Zieltemperaturbasiert`** um (oder auf **`Direkte Ventilsteuerung`**, wenn verfügbar).
:::

### 3. `Zieltemperaturbasiert` *(immer verfügbar bei TRVs, die einen Sollwert annehmen)*

- **Was gesendet wird:** Better Thermostat lässt den internen Offset des TRV unberührt und verschiebt stattdessen die **Solltemperatur**, die es an das TRV sendet. Es sendet zum Beispiel **`25,0 °C`** (oder mehr, je nachdem, was der Algorithmus verlangt), damit das TRV sein Ventil trotz der `23,0 °C` am Rohr öffnet. Nähert sich der Raum den `21,0 °C`, senkt Better Thermostat den TRV-Sollwert gleichmäßig ab, bis das Ventil genau beim Soll schließt.
- **Was es bringt:** Funktioniert zuverlässig mit `climate`-Entitäten in Home Assistant, die eine einzelne Solltemperatur oder einen Solltemperaturbereich anbieten. Dazu gehören ZHA, tado°, HomematicIP ohne Offset-Entitäten und Heizkörper hinter Vorhängen oder Möbeln, denn enge Offset-Grenzen von `±2,5–5 °C` spielen hier keine Rolle.
- **Was du auf dem TRV-Display siehst:** **`26 °C` oder `30 °C`** auf dem Display am Heizkörper sind während des Heizens **völlig normal und so gewollt**. Better Thermostat zieht das Ventil vorübergehend auf und drosselt es wieder, bevor dein Raum `21,0 °C` überschreitet.

:::tip[Wie Algorithmen mit 0–100 % auf TRVs mit Versatzbasiert und Zieltemperaturbasiert arbeiten]
Auch ohne `Direkte Ventilsteuerung` berechnen Algorithmen wie `KI zeitbasiert`, `TPI` und `PID` eine Ventilanforderung von `0–100 %`. Für `TPI`, `PID` und die MPC-Modi bei beiden Kalibrierungstypen und für `KI zeitbasiert` bei `Zieltemperaturbasiert` übersetzt Better Thermostat `0 %` in einen Sollwert oder Offset bei der aktuellen Temperatur des TRV (das Ventil schließt) und `100 %` in Richtung des höchsten Sollwerts des TRV (das Ventil öffnet). So bekommst du auch auf gewöhnlichen TRVs eine gleichmäßige, proportionale Regelung. `KI zeitbasiert` bei `Versatzbasiert` nutzt stattdessen seine eigene, ältere Offset-Formel: Der neue Offset ist der aktuelle Offset minus `(Minimum der lokalen Kalibrierung des TRV + TRV-Messwert) × Ventilanteil` ([Virtueller hydraulischer Abgleich](/de/deep-explanations/hydraulic-balance/)).
:::

---

## Teil 2: Alle 8 Algorithmen für den `Kalibrierungsmodus` im Kurzvergleich

Die Einstufungen unten geben das Profil `balanced` mit einem einzelnen TRV aus dem thermischen Benchmark von Better Thermostat wieder (`uv run python -m tests.benchmark.runner`), gerechnet in 26 Räumen, die an gemessene Wohnungen angepasst sind. *Schutz vor Überschwingen* richtet sich danach, wie weit die Spitze in diesen Räumen im Mittel über dem Sollwert liegt: von `0,47 °C` bei `KI zeitbasiert` bis `0,66 °C` bei `MPC prädiktiv` und `PID`. MPC v2 mit `Automatisch` liegt in der Spitze `0,57 °C` darüber. Wie es sich bei dir verhält, hängt von der Dämmung des Raums, der Größe des Heizkörpers, dem Weg zur Hardware (`Direkte Ventilsteuerung` oder Offset/Sollwert) und der Auflösung des Raumsensors ab (`0,1 °C` oder `0,5 °C`).

| Genauer Name in der Oberfläche (`Kalibrierungsmodus`) | Muss er lernen? | Schutz vor Überschwingen | Aufheiztempo | Belastung von Ventil & Batterie | Mit `Direkte Ventilsteuerung`? | Nutzt den Schalter `Überhitzung verhindern?`? | Am besten für |
|---|---|---|---|---|---|---|---|
| **`KI zeitbasiert (Standard)`** | Ja (bei jedem Heizzyklus) | Hoch | Mittel bis schnell | Mittel bis hoch | **Ja** | **Ja** (ohne Ventilsteuerung) | Alltägliche Räume; Standard, um den du dich nicht kümmern musst |
| **`TPI-Regler`** | **Nein** (wirkt sofort) | Hoch | Gleichmäßig / sanft | Mittel *(weniger als PID und `MPC prädiktiv` bei Sensoren mit `0,5 °C` Auflösung; mehr als PID bei `0,1 °C`)* | **Ja** | Nein (eingebaut) | Schlafzimmer, gut gedämmte Räume, Räume mit mehreren TRVs, Probleme mit Überschwingen |
| **`(KI) MPC v2 (QP + Kalman, experimentell)`** | Nein *(passt sich an Störungen an)* | Mittel | Schnell & gleichmäßig *(direkte Ventilsteuerung)* | Niedrig *(direkte Ventilsteuerung; im Benchmark weniger als TPI, etwa so viel wie PID)* | **Ja (dafür gebaut)** | Nein (eingebaut) | **TRVs mit direkter Ventilsteuerung** (Sonoff TRVZB, Shelly BLU, Spirit) |
| **`PID-Regler`** *(Beta)* | Nein (feste Verstärkungen, einstellbar) | Mittel *(Sensor mit `≤0,2 °C` Auflösung)* | Schnell *(direkte Ventilsteuerung)* | Mittel *(höher bei Sensoren mit `0,5 °C` Auflösung)* | **Ja (am besten)** | Nein (eingebaut) | Sonnige Räume, Küchen und Flure, in denen es plötzlich warm oder kalt wird (Sensor mit `0,1 °C` Auflösung) |
| **`Aggressiv`** | Nein | Mittel *(die Verstärkung kann überschwingen)* | **Schnell** *(Verstärkung um `+2,5 °C`, ohne Ventilsteuerung)* | **Hoch** | Nein (weicht aus) | **Ja** | Zugige, schlecht gedämmte oder träge Räume, in denen schnelles Aufheizen wichtiger ist als Präzision |
| **`Nur externer Sensorversatz`** | Nein | Eigener Regelkreis des TRV | Eigener Regelkreis des TRV | Sehr niedrig | Nein (weicht aus) | Nein | Smarte TRVs (z. B. tado°), deren internen Regler du magst: korrigiert nur die Abweichung des Sensors |
| **`MPC prädiktiv (Beta)`** | Ja (laufend) | Mittel | Schnell | **Hoch** | Ja | Nein | Frühere Beta mit 30 Minuten Vorausschau; nimm für die meisten Räume lieber **TPI** oder **MPC v2** |
| **`Keine Kalibrierung`** | Nein | Eigener Regelkreis des TRV | Eigener Regelkreis des TRV | Am niedrigsten | Nein (weicht aus) | Nein | Wenn du Better Thermostat nur für Fenster- und Türpause, Sommermodus, Presets oder zum Gruppieren nutzt |

### Welchen Algorithmus nehme ich? Die Antwort in 15 Sekunden

- **Du fängst gerade an?** Bleib bei **`KI zeitbasiert (Standard)`** oder nimm **`TPI-Regler`**. Beide laufen auf gängigen Heizkörpern sehr zuverlässig.
- **Der Raum wird wärmer als das Soll?** Nimm **`TPI-Regler`**.
- **Der Raum hat mehrere Heizkörper?** Fasse sie in einem Better Thermostat zusammen und nimm den Modus, den du bei diesem TRV-Typ für einen einzelnen Heizkörper nehmen würdest. Im Benchmark behält jeder Modus ungefähr seine Wertung, wenn sich drei Heizkörper einen Raum teilen, und MPC v2 bleibt auf TRVs mit `Direkte Ventilsteuerung` vorn.
- **Du hast ein TRV mit `Direkte Ventilsteuerung` (Sonoff TRVZB, Shelly BLU TRV, Spirit) und willst die modernste vorausschauende Regelung?** Probiere **`(KI) MPC v2 (QP + Kalman, experimentell)`** (oder **`PID-Regler`**, wenn dein Raum plötzlich Wärme von Sonne oder vom Kochen bekommt und einen schnellen Sensor mit `0,1 °C` Auflösung hat).
- **Ein kalter, undichter Raum braucht ewig zum Aufheizen?** Nimm **`Aggressiv`** (und schalte `Überhitzung verhindern?` **ein**).

Noch unsicher? Der **[interaktive Konfigurator](/de/setup/configurator/)** erstellt dir ein Profil für deinen Raum.

---

## Teil 3: Was jeder Algorithmus tut, was er bringt und welche Folgen er hat

### 1. `KI zeitbasiert (Standard)`

- **Kurz gesagt:** Der Modus misst, wie schnell *genau dein Raum* warm wird und wieder auskühlt. Danach richtet er, wie weit er den Heizkörper öffnet. *(Trotz „KI“ im Namen läuft alles lokal und mit nachvollziehbarer Mathematik, ohne Cloud und ohne LLM.)*
- **So funktioniert es (konkrete Zahlen):**
  Während normaler Heiz- und Abkühlphasen führt Better Thermostat zwei Diagnosesensoren an deinem Gerät:
  - **`Gelernte Aufheizrate`** (`0,005` bis `0,2` °C/min, Startwert `0,01`): wie schnell der Raum warm wird, wenn der Heizkörper heiß ist.
  - **`Gelernte Abkühlrate`**: wie schnell der Raum auskühlt, wenn nicht geheizt wird.

  So unterschiedlich öffnet `KI zeitbasiert` das Ventil, wenn dein Raum **`0,3 °C` unter dem Soll** liegt:

  | Verhalten des Raums | `Gelernte Aufheizrate` | Ventilanforderung bei `0,3 °C` unter Soll | Warum? |
  |---|---|---|---|
  | Schneller Raum / großer Heizkörper | `0,02 °C/min` | **~25 %** | Verhindert, dass ein schnell heizender Raum überschwingt |
  | Durchschnittlicher Raum (Startwert) | `0,01 °C/min` | **~47 %** | Ausgewogene mittlere Öffnung |
  | Träger, massiver oder kalter Raum | `0,005 °C/min` | **~91 %** | Heizt kräftig, damit der Raum nicht stehen bleibt |

- **Was `Überhitzung verhindern?` hier bewirkt (nur ohne Ventilsteuerung):** Bei `Versatzbasiert` und `Zieltemperaturbasiert` kann Restwärme im Heizkörper den Raum über `Soll + Toleranz` schieben, nachdem er sein Soll erreicht hat und auf `idle` steht. Better Thermostat multipliziert diesen Überschuss dann mit **`8×`** in Richtung „zu“ (`0,2 °C` über dem Band verschieben Offset oder Sollwert z. B. um `1,6 °C` in Richtung „zu“). Das hilft schwergängigen Ventilen beim Schließen. *(Läuft `KI zeitbasiert` mit `Direkte Ventilsteuerung` oder nutzt du Regler wie `TPI`, `PID` oder `MPC v2`, entfällt diese Nachkorrektur mit `8×`, weil das Ventil direkt auf `0 %` schließt.)*
- **Tipps & Pflege:**
  - Schalte **`Lernen pausieren`** ein, solange ein Kaminofen brennt oder dein Heizkessel die Heizkörper für die Warmwasserbereitung abschaltet ([Lernen pausieren](/de/setup/pause-learning/)).
  - Wenn du deinen Raumsensor an einen anderen Platz stellst, einen Heizkörper entlüftest, in dem Luft stand, oder die Vorlauftemperatur deines Heizkessels änderst, setze das gelernte Tempo zurück: **Entwicklerwerkzeuge → Aktionen → `better_thermostat.reset_heating_power`**.

---

### 2. `TPI-Regler` *(Time Proportional Integral)*

- **Kurz gesagt:**
  TPI (Time Proportional Integral) macht aus dem Abstand zum Soll einen Duty Cycle zwischen 0 und 100 %. Ist eine Außentemperatur verfügbar, zählt auch der Unterschied zwischen Soll und Außentemperatur mit. Better Thermostat nutzt diesen Duty Cycle als feste Ventilöffnung: Bei 60 % Anforderung bleibt das Ventil zu 60 % offen. Trotz des Namens hat der Regler keinen Integralanteil: Die Öffnung folgt allein dem aktuellen Abstand, er arbeitet also als Proportionalregler mit fester Verstärkung.
- **Wichtig zu wissen (kein lautes Ein- und Ausklicken!):** Klassische elektrische TPI-Thermostate schalten alle paar Minuten ein Relais auf 100 % EIN und 0 % AUS. **Better Thermostat taktet dein Heizkörperventil NICHT auf und zu.** Es hält den von TPI berechneten Prozentwert als **gleichbleibende, proportionale Ventilöffnung** und schont damit Getriebe und Batterien.
- **So funktioniert es (konkrete Zahlen):**
  TPI addiert `60 %` je `°C` Abstand im Raum (`coef_int = 0.6`) und `1 %` je `°C` Unterschied zwischen innen und außen (`coef_ext = 0.01`).
  Angenommen, dein **Soll ist `21,0 °C`** und die **Außentemperatur `5,0 °C`** (draußen `16 °C` kälter → `+16 %` als dauerhafter Ausgleich für den Wärmeverlust):

  | Aktuelle Raumtemperatur | Abstand zu `21,0 °C` | TPI-Ventilanforderung | Was im Raum passiert |
  |---|---|---|---|
  | **`19,5 °C`** | `1,5 °C` zu kalt | **`100 %`** (`90 % + 16 %`, gekappt) | Volle Aufheizleistung |
  | **`20,5 °C`** | `0,5 °C` unter Soll | **`46 %`** (`30 % + 16 %`) | Drosselt sanft, *bevor* `21,0 °C` erreicht sind |
  | **`21,0 °C`** | `0,0 °C` (genau am Soll!) | **`16 %`** (`0 % + 16 %`) | Hält eine kleine, gleichbleibende Öffnung für die Wärme, die nach draußen verloren geht. Beachte: Am Soll ist die `hvac_action` des Raums `idle`. Wird dein Heizkessel abgeschaltet, sobald kein Raum mehr Heizen meldet, kommt für diese `16 %` kein heißes Wasser. |
  | **`21,3 °C`** | `0,3 °C` über Soll | **`0 %`** | Schließt ganz, wenn Sonne oder Körperwärme den Raum aufheizen |

  *(Ohne Außensensor oder Wetter-Entität funktioniert TPI auch gut: Dann zählen nur die `60 %` je `°C` im Raum, und bei `21,0 °C` schließt das Ventil auf `0 %`.)*
- **Grenzen:** Die beiden Koeffizienten sind fest. In einem Raum, der schnell warm wird, zum Beispiel um `0,8 °C` in `20–30` Minuten, können die `60 %` je `°C` und das Abschalten auf `0 %` bei `0,3 °C` über dem Soll den Raum um sein Soll pendeln lassen. Nimm für so einen Raum `MPC v2` mit der Raumgröße `Kleiner Raum`, wenn das TRV `Direkte Ventilsteuerung` nutzt. Nutzt es `Versatzbasiert` oder `Zieltemperaturbasiert`, nimm `KI zeitbasiert`, denn das Sollwertraster des TRV rundet die feinen Anpassungen von MPC v2 weg.
- **Am besten für:** Schlafzimmer (besonders leise), gut gedämmte moderne Häuser, Räume mit 2 oder mehr Heizkörpern und Räume, die langsam bis mittelschnell warm werden und mit `KI zeitbasiert` oder `Aggressiv` überschwingen.

---

### 3. `(KI) MPC v2 (QP + Kalman, experimentell)`

MPC v2 ist ein experimenteller, vorausschauender Regler. Er schätzt den Zustand des Raums mit einem Kalman-Filter und berechnet die Ventilöffnung, indem er über einen gleitenden Horizont ein kleines Optimierungsproblem löst (ein quadratisches Programm). Beim Kalibrierungstyp Direkte Ventilsteuerung geht diese Öffnung unverändert an das TRV (siehe [Direkte Ventilsteuerung](#direct-valve-control)). Bei jedem anderen Kalibrierungstyp macht MPC v2 aus der Öffnung einen Sollwert zwischen dem aktuellen Messwert des TRV und seinem Maximum: Je weiter die Öffnung, desto höher der Sollwert. Zieltemperaturbasiert sendet diesen Sollwert dem TRV als Solltemperatur. Versatzbasiert lässt die Solltemperatur, wie sie ist, und verschiebt stattdessen den Kalibrierungsversatz um die Differenz, gerundet auf den Offset-Schritt des TRV und begrenzt auf seinen Offset-Bereich.

- **Kurz gesagt:** Wer Erfahrung am Steuer hat, geht vor einer roten Ampel früh vom Gas. Genauso verfolgt MPC v2, wie viel Wärme schon im Metall des Heizkörpers und in der Raumluft steckt, und rechnet voraus. So schließt das Ventil, *bevor* die gespeicherte Wärme den Raum über den Sollwert trägt.
- **Was es einfacheren Reglern voraushat:**
  - **Zustandsschätzung mit Kalman-Filter:** Schätzt die verborgene thermische Trägheit deines Raums (`MPC v2 Virtuelle Temperatur`) und stellt sich automatisch auf grobe Raumsensoren ein (etwa mit Schritten von `0,5 °C`), ohne dass das Ventil in Stufen springt.
  - **Ruhiger Horizont durch quadratische Optimierung (QP):** Bestraft sowohl die Temperaturabweichung *als auch* unnötige Ventilwege.
  - **Automatische Anpassung an Störungen:** Verfolgt Wärmegewinne, die das Modell nicht kennt, etwa Sonne oder Personen (`MPC v2 Störgröße`), und zwar bei jeder Raumgröße.
- **`MPC v2 Raumgröße` wählen (Seite 2):** Damit legst du fest, mit welchem Raummodell MPC v2 plant.
  - **`Automatisch` (Standard): das Modell eines mittleren Raums.** Es nutzt das Raummodell der Raumgröße `Mittlerer Raum` mit einer Raumzeitkonstante von `480 min` (`8 h`). An deinen Raum passt es sich über die Störgrößenschätzung und das Fehlerintegral des Reglers an. Das Raummodell selbst lernt es nicht aus den Daten des Raums. MPC v2 plant eine Stunde voraus und regelt mit einem Modell von etwa diesem Tempo am besten, in schnellen Räumen ebenso wie in Räumen, die selbst viel langsamer reagieren. In den gemessenen Räumen des Benchmarks ließ ein Raummodell, das an das aufgezeichnete Heizen und Abkühlen angepasst war, den Raum schwingen und bewegte das Ventil mehr als doppelt so weit. Deshalb behält `Automatisch` das feste Modell, und Better Thermostat passt keines an. Für eine Fußbodenheizung nimm `Großer Raum`: Im Fußbodenszenario des Benchmarks schnitt das besser ab als `Automatisch` (`0,986` gegenüber `0,971`).
  - **`Kleiner Raum` / `Mittlerer Raum` / `Großer Raum`: ein festes Raummodell für diese Raumgröße.** Die Raumzeitkonstante bleibt auf dem vorgegebenen Wert (`Kleiner Raum`: etwa `3 h`; `Mittlerer Raum`: etwa `8 h`, das Modell, mit dem `Automatisch` läuft; `Großer Raum`: etwa `12 h`). Die Störgrößenschätzung und das Fehlerintegral des Reglers passen sich bei jeder Raumgröße an, der Raum pendelt sich also trotzdem auf seinem Soll ein.
- **Wie oft es schreibt:** MPC v2 plant alle paar Minuten, sendet eine neue Öffnung aber erst, wenn sie um mindestens `3 %` von der zuletzt gesendeten abweicht, genau wie `PID-Regler`. Eine kleinere Änderung geht hinaus, wenn der Plan sie eine Stunde lang in derselben Richtung verlangt hat. Ein ganz geschlossenes Ventil, die maximale Öffnung und ein neues Soll werden immer gesendet, egal wie klein die Änderung ist.
- **Wie es die Außentemperatur nutzt:** MPC v2 plant mit der über 24 Stunden geglätteten Außentemperatur, also mit dem Wert, den auch der [Sommermodus](/de/deep-explanations/summer-mode/) nutzt. Eine kalte Nacht oder ein sonniger Nachmittag kommt nur langsam durch die Wände, deshalb folgt das Ventil nicht jedem Messwert des Sensors.
- **Was es aus deinen Nächten lernt:** Solange [Schlafen das Ventil ruhig hält](/de/setup/presets/#sleep-keeps-the-valve-still), stellt MPC v2 die Öffnung einmal für die ganze Nacht ein. Es merkt sich, wie weit der Raum am Ende von seinem Soll entfernt war, und korrigiert damit die Öffnung der nächsten Nacht.
- **Diagnose-Entitäten:** Wenn du das laufende Modell ansehen willst, aktiviere auf der Geräteseite die 6 optionalen Sensoren (`MPC v2 Virtuelle Temperatur`, `MPC v2 Kopplung`, `MPC v2 Störgröße`, `MPC v2 Vorhergesagte Störgröße`, `MPC v2 Korrektur für Schlafen`, `MPC v2 Raumzeitkonstante`) ([Entitäten & Attribute](/de/setup/entities/)).
- **Am besten für:** Räume mit TRVs, die **`Direkte Ventilsteuerung`** können (Sonoff TRVZB, Shelly BLU TRV, Eurotronic Spirit), wenn du eine genau gehaltene Temperatur mit möglichst wenig Überschwingen willst. *(Auf TRVs mit `Versatzbasiert` oder `Zieltemperaturbasiert` rundet das Sollwertraster von `0,5 °C` die feinen Ventilanpassungen von 1–2 % weg. Nimm dort `TPI-Regler` oder `KI zeitbasiert`.)*

#### Wie MPC v2 die Vorlauftemperatur nutzt

Ohne Sensor rechnet MPC v2 mit einer Wärmequelle von konstant `65 °C`. Das funktioniert auch für eine Wärmepumpe mit `35 °C`, denn welche Ventilöffnung ein Raum braucht, hängt davon ab, **wie die Heizkörpergröße zur Vorlauftemperatur passt**: Wasser mit `35 °C` in überdimensionierten Heizkörpern braucht fast dieselbe Ventilöffnung wie Wasser mit `65 °C` in kleinen.

Was das feste Modell nicht sehen kann, ist eine Vorlauftemperatur, die sich *ändert*: durch eine Heizkurve, eine Nachtabsenkung oder einen Begrenzer in der Fernwärme. Wähle dafür einen **[`Vorlauftemperatursensor`](/de/configuration/#flow-temperature-sensor-optional)** aus.

- **Nur Änderungen zählen.** Better Thermostat vergleicht jeden Messwert mit einem laufenden Mittelwert, der über etwa drei Tage reagiert. In den ersten drei Heiztagen zählt jeder Messwert gleich viel. Danach zählen neuere Messwerte mehr, und ältere verblassen. Wasser unter `25 °C` gilt als stehendes Wasser im Rohr und geht nicht in den Mittelwert ein. Wasser mit der mittleren Temperatur gilt als die Quelle mit `65 °C`; kälteres oder wärmeres Wasser verschiebt das Modell im gleichen Verhältnis. Eine Heizkörpergröße gibst du nie ein, und eine konstante Vorlauftemperatur ändert nichts. Wählst du einen anderen Sensor, beginnt der Mittelwert von vorn.
- **Brennerzyklen werden herausgefiltert.** Die Messwerte werden über etwa eine halbe Stunde geglättet, damit das Ventil keinem Brenner folgt, der alle paar Minuten ein- und ausschaltet.
- **Was es bringt:** In den beiden Wärmepumpenwochen mit Heizkurve im Benchmark (`S39`, `S40`) steigt die Wertung von `0,953` auf `0,973` und von `0,924` auf `0,939`. Die Zahlen stehen unter [Designentscheidungen](/de/internals/design-decisions/).
- **Ein Feld für eine feste Vorlauftemperatur gibt es nicht.** Ein fester Wert ohne die passende Heizkörpergröße machte MPC v2 an Wärmepumpen schlechter.
- Wenn dein Heizkessel die Heizkörper eine Weile nicht heizt (zum Beispiel während 45 Minuten Warmwasserbereitung), nutze den **[Schalter „Lernen pausieren“](/de/setup/pause-learning/)**, damit kein Algorithmus kalte Rohre als Wärmeverlust des Raums deutet.

---

### 4. `PID-Regler` *(Beta)*

- **Kurz gesagt:** Der Klassiker aus der Industrie, vergleichbar mit einem Tempomat. Er kombiniert drei Reaktionen:
  - **P (`Proportional`):** Zieht umso stärker, je weiter der Raum gerade unter dem Soll liegt.
  - **I (`Integral`):** Öffnet das Ventil langsam weiter, wenn der Raum an einem kalten Wintertag eine Stunde lang hartnäckig `0,2 °C` unter dem Soll bleibt.
  - **D (`Differential`):** Reagiert darauf, wie schnell sich die Raumtemperatur ändert, gemessen an der zeitlich geglätteten Raumtemperatur. Mit den Standardverstärkungen ist dieser Anteil klein (siehe [Feinabstimmung](#tuning)).
- **Was du merkst:** Der Sollwert wird genau gehalten, und plötzliche Störungen sind schnell ausgeglichen. Bei einem Sensor mit `0,5 °C` Auflösung **bewegt sich das Ventil mehr** als mit `TPI` (und die Batterie ist schneller leer). Bei `0,1 °C` Auflösung bewegt es sich **weniger** als mit `TPI` und `KI zeitbasiert`, egal ob das Signal rauscht oder nicht.
- **Beste Kombination:** Am stärksten ist PID mit TRVs, die **`Direkte Ventilsteuerung`** können, und einem flinken Raumsensor, der alle 1–5 Minuten Änderungen von **`0,1 °C`** meldet. Nimm PID nicht, wenn dein Raumsensor nur in Sprüngen von `0,5 °C` meldet (mit dem Standard-Kp bewegt jeder Schritt von `0,5 °C` das Ventil um 30 %).
- **Wie oft es schreibt:** PID sendet höchstens alle 5 Minuten eine neue Ventilöffnung, und auch dann nur, wenn sie um mindestens `3 %` von der zuletzt gesendeten abweicht. Ganz geschlossen und die maximale Öffnung werden immer gesendet, egal wie klein die Änderung ist. Ein neues Soll und eine Änderung um ein Drittel oder mehr gehen sofort hinaus, ohne die 5 Minuten abzuwarten. Das Integral läuft weiter, während eine kleinere Änderung wartet, eine bleibende Abweichung erreicht das Ventil also trotzdem. In den gemessenen Räumen des Benchmarks halbiert das die Funkbefehle und Motorstarts eines TRV (im Median etwa 41 statt 77 am Tag), ohne messbaren Verlust an Komfort.

#### Feinabstimmung

Ist `PID-Regler` gewählt, bietet Better Thermostat für jedes TRV drei Konfigurations-Entitäten an ([Entitäten & Attribute](/de/setup/entities/)): die `number`-Entitäten **`PID Kp (Proportional)`**, **`PID Ki (Integral)`** und **`PID Kd (Differential)`**.

Der Regler läuft mit festen Verstärkungen. Ein TRV nutzt die Standardwerte (Kp = 60, Ki = 0,01 und Kd = 2000), bis du einen Wert setzt, und dieselben Verstärkungen gelten bei jeder Solltemperatur. Der Benchmark hat ein Raster von Verstärkungen in fünf gemessenen Räumen geprüft: Keine andere Kombination schnitt besser ab als die Standardwerte. Der Integralanteil gehört zum TRV und nicht zu einem Soll. Wenn du das Soll änderst, beginnt er also nicht von vorn: Ein höheres Soll öffnet das Ventil sofort weiter, ein niedrigeres schließt es weiter.

Die Zahlen nehmen für Kp Werte von 0 bis 1000, für Ki von 0 bis 100 und für Kd von 0 bis 10.000 an. Better Thermostat behält jeden Wert, den du dort setzt, auch die 0.

**Zum D-Anteil:** Kd wirkt auf die geglättete Raumtemperatur, und der Regelzyklus läuft alle 5 Minuten. Mit den Standardwerten trägt D deutlich weniger als 1 % Ventilöffnung bei, wenn ein Raum um 1 °C pro Stunde wärmer wird. Der Regler verhält sich also wie ein PI-Regler, die übliche Wahl für Raumtemperaturen. Ein D-Anteil, der spürbar bremst (Kd über etwa 10.000 bei Kp 60), würde das Ventil auch bei jedem Schritt des Raumsensors von 0,1 °C um mehrere Prozent bewegen. Kd auf 0 zu senken, ändert wenig.

| Was du mit PID beobachtest | Was du von Hand änderst |
|---|---|
| Der Raum wird zu langsam warm | Erhöhe **`PID Kp (Proportional)`** um 20–30 % |
| Der Raum bleibt dauerhaft `0,2–0,4 °C` unter dem Soll | Erhöhe **`PID Ki (Integral)`** leicht |
| Der Raum schwingt beim ersten Aufheizen über | Senke **`PID Ki (Integral)`** und/oder **`PID Kp (Proportional)`** |
| Das Ventil pendelt ständig hin und her | Senke **`PID Kp (Proportional)`** (oder wechsle zu **`TPI-Regler`**) |
| Du willst nach einem Tausch von Heizkörper oder Sensor neu anfangen | Führe die Aktion **`better_thermostat.reset_pid_learnings`** aus (mit `apply_pid_defaults` stellst du die Ausgangswerte für `Kp`/`Ki`/`Kd` wieder her) |

---

### 5. `Aggressiv`

- **Kurz gesagt:**
  Aggressiv arbeitet wie Nur externer Sensorversatz, fordert das TRV aber stärker: Solange das Thermostat heizt, verschiebt es Offset oder Sollwert um weitere 2,5 °C in Heizrichtung, sofern die Korrektur nicht ohnehin schon so weit reicht. Das TRV öffnet dadurch weiter, als es sonst würde. Außerdem entfällt die Toleranzverzögerung: Solange das Thermostat nicht heizt, verschiebt es Offset oder Sollwert nicht um das Doppelte der Toleranz in Richtung „zu“. Das Heizen selbst beginnt trotzdem erst, wenn der Raum unter `Soll - Toleranz` fällt.
- **Was du merkst:** Die Heizkörper werden sehr schnell heiß. Das ist angenehm in kalten, zugigen oder selten genutzten Räumen. Schwere Gusseisen-Heizkörper und kleine, gut gedämmte Räume **schwingen** dagegen über das Soll hinaus, nachdem das Ventil geschlossen hat.
- **Wichtige Hinweise:**
  - Lass **`Überhitzung verhindern?` bei `Aggressiv` immer eingeschaltet**. Trägt Restwärme den Raum über `Soll + Toleranz`, schiebt Better Thermostat Offset oder Sollwert dann um das `8`-Fache des Überschusses in Richtung „zu“.
  - `Aggressiv` berechnet **keinen** Ventilwert von `0–100 %`. Kombiniere es nicht mit `Direkte Ventilsteuerung`.

---

### 6. `Nur externer Sensorversatz` *(hieß früher „Normal“)*

- **Kurz gesagt:** Eine reine 1:1-Korrektur des Thermometers, sonst nichts. Misst dein Raumsensor `19,0 °C` und das TRV `23,0 °C`, sagt Better Thermostat dem TRV: *„Es ist `4,0 °C` kälter, als du denkst“*. Alle Heizentscheidungen bleiben zu 100 % bei der Firmware des TRV.
- **Der wichtigste Unterschied zu allen anderen Modi:** `Nur externer Sensorversatz` kennt **kein Toleranzband**, **keine Verstärkung**, **kein Lernen** und **kein `Überhitzung verhindern?`**. Jede nennenswerte Änderung am Raumsensor aktualisiert Offset oder Sollwert direkt.
- **Am besten für:** Hochwertige TRVs (etwa tado° oder moderne Ventile wie Danfoss Ally), deren eingebauten PID-Regler du schon schätzt. Du willst nur ihr verfälschtes Thermometer am Heizkörper durch deinen Raumsensor ersetzen und dazu Fensterpause, Sommermodus und Presets von Better Thermostat nutzen.

---

### 7. `MPC prädiktiv (Beta)`

- **Kurz gesagt:**
  MPC (Model Predictive Control) sagt voraus, wie sich deine Raumtemperatur in den nächsten 30 Minuten ändert, in sechs Schritten von je fünf Minuten. Es wertet mehrere Eingangsgrößen aus, darunter:
  deinen Raumsensor, die Außentemperatur und gelernte Diagnosewerte (`MPC-Heizverstärkung`, `MPC-Wärmeverlust`, `MPC-Isolierung (Ka)`, `Virtuelle Temperatur`).
- **Soll ich es nehmen?**
  MPC ist noch in der Erprobung. Im Benchmark des Projekts schwingt es etwa so weit über wie PID und weiter als TPI, und es beansprucht das Ventil stärker als PID oder TPI. Mit mehreren Heizkörpern in einem Raum fiel es in den Trainingsräumen des Benchmarks hinter TPI zurück, in den zur Bestätigung zurückgehaltenen Räumen allerdings nicht. Wenn ein Raum überschwingt, fang lieber mit TPI an.
  - Nimm für TRVs mit **`Direkte Ventilsteuerung`** stattdessen **`(KI) MPC v2 (QP + Kalman, experimentell)`**.
  - Nimm für TRVs mit **`Versatzbasiert`** oder **`Zieltemperaturbasiert`** stattdessen **`TPI-Regler`** oder **`KI zeitbasiert (Standard)`**.

---

### 8. `Keine Kalibrierung`

- **Kurz gesagt:** Gibt deine Solltemperatur unverändert an das TRV weiter (`21,0 °C` → `21,0 °C`), ohne Offset, Sollwert oder Ventilöffnung zu verschieben. *(Anders als bei `Nur externer Sensorversatz` bestimmt das eingestellte Band der `Toleranz` weiterhin, wann Better Thermostat zwischen Heizen und Leerlauf wechselt.)*
- **Am besten für:** Aufbauten, in denen dein TRV **schon selbst einen externen Raumsensor bekommt** (zum Beispiel über eine direkte Zigbee- oder Matter-Bindung oder den Eingang für einen externen Raumsensor am Danfoss Ally) und du von Better Thermostat nur die **Funktionen drumherum** willst: Fenster- und Türpause, Sommermodus mit 24-Stunden-Dämpfung, Gruppieren mehrerer TRVs im Raum, Presets, Kindersicherung und die Überwachung, die bei Ausfällen weiterläuft. Für ein Shelly BLU TRV gilt das nur, wenn sein eingebautes Thermostat eingeschaltet ist und es mit `Zieltemperaturbasiert` läuft. Steuerst du es mit `Direkte Ventilsteuerung` nur über das Ventil, nimm einen der 5 Modi, die eine Ventilöffnung berechnen.
