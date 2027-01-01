---
englishVersion: "d6e3b77ed18a"
title: Empfohlene Einstellungen
description: Praktische Profile für den ersten Tag, für normale Heizkörper, TRVs mit direkter Ventilsteuerung, Räume mit mehreren Heizkörpern und Fußbodenheizung, und drei Startwerte der Einrichtung, die du ändern solltest.
---

Du willst es zuverlässig warm haben, ohne stundenlang an Parametern zu drehen? Dann fang mit dem Profil unten an, das zu deinem Raum passt, oder lass dir im **[interaktiven Konfigurator](/de/setup/configurator/)** eine eigene Konfiguration erstellen.

## Drei Startwerte, die du am ersten Tag ändern solltest

Das Formular in Home Assistant beginnt bei drei Einstellungen mit vorsichtigen, neutralen Werten. Wenn du sie schon bei der Einrichtung anpasst, gewinnst du sofort Komfort und Batterielaufzeit:

| Einstellung | Startwert im Formular | Empfohlener Wert | Was passiert, wenn du den Startwert behältst oder änderst |
|---|---|---|---|
| **`Toleranz`** | `0,0 °C` | **`0,3 °C`** *(Heizkörper)*<br />**`0,5 °C`** *(Fußbodenheizung)* | Bei **`0,0 °C`** löst jeder kleine Abfall der Raumtemperatur um `0,11 °C` einen neuen Heizzyklus aus. Das verschleißt das Getriebe im Ventil und leert die Batterien. Bei **`0,3 °C`** (z. B. mit `21,0 °C` Soll) heizt Better Thermostat auf `21,0 °C` und bleibt dann ruhig, bis der Raum auf `20,7 °C` abgekühlt ist. |
| **`Außentemperatur, bei welcher das Thermostat abgeschaltet wird`** *(Sommermodus)* | `20 °C` | **`15–16 °C`** *(modernes Haus)*<br />**`17–18 °C`** *(älteres Haus)* | Die Messwerte des Außensensors laufen durch eine **exponentielle Dämpfung über 24 Stunden** ([Sommermodus](/de/deep-explanations/summer-mode/)). Sie gewichtet den jüngsten Verlauf über Tag und Nacht, statt auf kurze Spitzen am Nachmittag zu reagieren *(anders als beim Tagesmittel aus der Vorhersage einer Wetter-Entität ergeben `24 °C` in der Spitze und `8 °C` als Tiefstwert nicht unbedingt einen gedämpften Wert von `16 °C`; kühle Nächte ziehen ihn aber trotzdem deutlich unter die Höchstwerte des Tages)*. Bleibt die Schwelle bei `20 °C`, heizen die Heizkörper noch bis weit in den warmen Frühling hinein! |
| **Verzögerungen beim Öffnen und Schließen von Fenster & Tür** | `0 s` | **Fenster:** `120 s` beim Öffnen / `180 s` beim Schließen<br />**Tür:** `240–300 s` beim Öffnen / `60 s` beim Schließen | Bei **`0 s`** schalten deine TRVs aus und wieder ein, wenn du nur für 15 Sekunden auf den Balkon gehst. Mit **2–3 Minuten Verzögerung beim Schließen** kann sich außerdem die kalte Luft vom Fenster mit der warmen Raumluft mischen, bevor Better Thermostat volle Wärme anfordert. |

---

## Bewährte Raumprofile

### Profil A: Raum mit normalem Heizkörper *(passt in 90 % der Haushalte)*

- **`Kalibrierungstyp`:** `Versatzbasiert` *(oder `Zieltemperaturbasiert`, wenn der Heizkörper hinter Vorhängen oder Möbeln sitzt oder über ZHA/tado° läuft)*
- **`Kalibrierungsmodus`:** **`KI zeitbasiert (Standard)`** *(oder **`TPI-Regler`**, wenn du nicht auf das Lernen warten willst)*
- **`Toleranz`:** **`0,3 °C`**
- **`Überhitzung verhindern?`:** **Ein**
- **Verzögerungen am Fenster (falls ein Sensor da ist):** **`120 s` beim Öffnen / `180 s` beim Schließen**

### Profil B: TRV mit direkter Ventilsteuerung *(Sonoff TRVZB, Shelly BLU TRV, Eurotronic Spirit)*

- **`Kalibrierungstyp`:** **`Direkte Ventilsteuerung`**
- **`Kalibrierungsmodus`:** **`(KI) MPC v2 (QP + Kalman, experimentell)`** *(oder **`TPI-Regler`**)*
- **`MPC v2 Raumgröße`:** **`Automatisch`** *(das Raummodell von `Mittlerer Raum`; nimm für eine Fußbodenheizung `Großer Raum`)*
- **`Toleranz`:** **`0,2–0,3 °C`**
- **Tipp:** Ist der Heizkörper für einen kleinen Raum überdimensioniert (etwa im Gäste-WC oder einem kleinen Arbeitszimmer), stelle **`number.<trv>_valve_max_opening`** auf der Geräteseite auf **`60–75 %`**. Er wärmt dann sanft, statt mit vollem Durchfluss loszulegen.

### Profil C: Großer Raum mit 2 oder mehr Heizkörpern

- **Einrichtung:** Wähle **alle** TRVs dieses Raums in **einem** Better-Thermostat-Eintrag aus (lege nie zwei Better Thermostats für einen offenen Raum an).
- **`Kalibrierungstyp`:** `Direkte Ventilsteuerung` (falls unterstützt) oder `Zieltemperaturbasiert` / `Versatzbasiert`
- **`Kalibrierungsmodus`:** wie in Profil A oder B, je nach Typ der TRVs. Jedes TRV der Gruppe bekommt denselben Befehl, deshalb verhält sich ein Modus etwa so wie mit einem einzelnen Heizkörper.
- **`Toleranz`:** **`0,3 °C`**
- **Tipp:** Steht ein Heizkörper direkt neben dem Esstisch und wird schneller unangenehm heiß als der zweite auf der anderen Seite des Raums, begrenze ihn mit seinem Schieberegler **`Maximale Ventilöffnung`** (z. B. `70 %`, nur bei `Direkte Ventilsteuerung`) ([Virtueller hydraulischer Abgleich](/de/deep-explanations/hydraulic-balance/)).

### Profil D: Fußbodenheizung oder schwere Gusseisen-Heizkörper

- **`Kalibrierungsmodus`:** **`KI zeitbasiert (Standard)`** oder **`TPI-Regler`**
- **`Toleranz`:** **`0,5 °C`** *(verhindert, dass eine schwere Bodenplatte taktet, die erst nach 1–2 Stunden reagiert)*
- **Zeitpläne:** Senke nachts nur sanft ab (**höchstens `1,0–1,5 °C`** Unterschied zwischen `Komfort` und `Schlafen`/`Eco`). Eine ausgekühlte Betonplatte wieder um `4 °C` aufzuheizen, kostet zusätzliche Energie und lässt den Raum morgens überschwingen.

---

## Goldene Regeln für eine saubere Regelung

1. **Der Platz des Sensors schlägt jede Feinarbeit am Algorithmus:** Bring dein Raumthermometer in `1,2–1,5 m` Höhe an einer Innenwand oder auf einem Regal an, weg von direkter Sonne, Zugluft, Fernsehern und Heizkörpern ([Schnellstart in 5 Minuten](/de/setup/getting-started/)).
2. **Gib Änderungen 24–48 Stunden Zeit:** Räume reagieren langsam, und `KI zeitbasiert` und `MPC v2` verfeinern ihr Verhalten über ganze Heiz- und Abkühlzyklen. Gelernte Werte bleiben zwar gespeichert, wenn du den Modus wechselst. Der Wechsel unterbricht aber die laufende Regelung, und der neue Regler braucht wieder 24–48 Stunden, bis er sich eingependelt hat.
3. **Schütze gelernte Werte vor ungewöhnlichen Wärmeereignissen:** Brennt ein Kaminofen oder heizt deine Wärmepumpe gerade Warmwasser statt der Heizkörper, lass **`Lernen pausieren`** automatisch einschalten. Fertige [Automations-Blueprints](/de/setup/automation-blueprints/) dafür gibt es schon.
