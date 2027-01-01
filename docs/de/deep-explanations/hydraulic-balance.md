---
englishVersion: "039024c4d9bd"
title: Virtueller hydraulischer Abgleich
description: Wie die Algorithmen mit 0–100 % Ventilöffnung und die Begrenzung „Maximale Ventilöffnung“ die Wärme gleichmäßig auf die Räume verteilen, und was sie vom mechanischen Abgleich am Heizkörper unterscheidet.
---

In der Heizungstechnik heißt **mechanischer hydraulischer Abgleich**: Eine Fachkraft stellt im Ventilkörper jedes Heizkörpers eine Voreinstellung ein, damit die Räume nahe der Pumpe den entfernten Schlafzimmern nicht das ganze heiße Wasser wegnehmen.

Better Thermostat ergänzt das um einen **virtuellen Abgleich per Software**, und zwar in allen **5 Algorithmen, die eine Ventilöffnung berechnen**:

- **`KI zeitbasiert (Standard)`**
- **`TPI-Regler`**
- **`(KI) MPC v2 (QP + Kalman, experimentell)`**
- **`PID-Regler`**
- **`MPC prädiktiv (Beta)`**

*(Die übrigen 3 Modi, `Aggressiv`, `Nur externer Sensorversatz` und `Keine Kalibrierung`, berechnen keine Ventilöffnung von `0–100 %`.)*

---

## Wie die Anforderung von `0–100 %` deinen Heizkörper erreicht

In jedem Regelzyklus berechnet der aktive Algorithmus für jeden Raum eine gewünschte Ventilöffnung zwischen **`0 %` (zu)** und **`100 %` (voller Durchfluss)**. Sie richtet sich danach, wie weit der Raum vom Soll entfernt ist und wie schnell er warm wird oder Wärme verliert.

Diesen Prozentwert gibt Better Thermostat dann über den eingestellten **[`Kalibrierungstyp`](/de/calibration_algorithms/)** an dein Heizkörperthermostat (TRV) weiter:

1. **`Direkte Ventilsteuerung` *(stellt den Motor wirklich selbst)*:**
   - Rechnet die angeforderte Öffnung von `0–100 %` auf die Attribute `min`, `max` und `step` der jeweiligen Ventil-Entität um. Die geschriebene Stellung kann also auf die Schritte gerundet sein, die die Entität unterstützt. Beim Sonoff `TRVZB`, das eine Entität für den Schließgrad hat, wird zusätzlich der Schließgrad auf `100 − Öffnung` gesetzt.
   - **Einen überdimensionierten Heizkörper begrenzen (`Maximale Ventilöffnung`):** Jedes TRV mit direkter Ventilsteuerung bekommt einen eigenen Schieberegler `number.<trv>_valve_max_opening` (Standard `100 %`). Begrenzt du einen schnellen Heizkörper im Gästebad auf **`60 %`**, fließt dort in der Spitze weniger Wasser. Langsamere Räume am Ende des Flurs bekommen schneller heißes Wasser, und der kleine Raum schwingt nicht mehr über!
   - **Mehr Öffnung für kalte Ecken in Räumen mit mehreren Heizkörpern (`Ventilöffnung nach der eigenen Temperatur jedes TRV aufteilen`):** Das gilt, wenn in einem Raum zwei oder mehr TRVs mit `MPC prädiktiv` oder `MPC v2` laufen und du auf Seite 1 **`Ventilöffnung nach der eigenen Temperatur jedes TRV aufteilen`** einschaltest ([Referenz aller Einstellungen](/de/configuration/#first-step)). Jedes dafür geeignete TRV, dessen eigener Sensor am Heizkörper kälter misst als das wärmste TRV des Raums, bekommt dann **`+8 %` je `°C`** (`4,4 %` je `°F`) mehr Ventilöffnung. Seine eigene `Maximale Ventilöffnung` bleibt die Grenze.
2. **`Versatzbasiert` & `Zieltemperaturbasiert` *(proportional umgerechneter Sollwert)*:**
   - Auch wenn ein TRV keine Entität für das Ventil hat, rechnet Better Thermostat `0–100 %` um (für `TPI`, `PID` und die MPC-Modi, und für `KI zeitbasiert` bei `Zieltemperaturbasiert`): auf den Bereich zwischen dem **aktuellen internen Messwert des TRV (`0 %` = Ventil zu)** und dem **höchsten Sollwert des TRV (`100 %` = weit offen)**. Den Offset oder Sollwert, der dabei herauskommt, rundet es auf das Raster, das das Gerät unterstützt.
   - Ein Beispiel: Misst das TRV gerade `23,0 °C` und liegt sein höchster Sollwert bei `30,0 °C`, setzt eine **Anforderung von `50 %`** das wirksame Soll des TRV in die Mitte (~`26,5 °C`, gerundet auf den Schritt des TRV), statt gleich auf `30,0 °C` zu springen. Wie weit das Ventil dann wirklich öffnet, entscheidet der eigene Regler des TRV.
   - `KI zeitbasiert` bei `Versatzbasiert` nutzt diese Umrechnung nicht. Es berechnet den neuen Offset mit seiner älteren Formel: aktueller Offset minus `(Minimum der lokalen Kalibrierung des TRV + TRV-Messwert) × Ventilanteil`.

---

## Was der virtuelle Abgleich löst und wo der mechanische weiter zählt

| Wobei der virtuelle Abgleich hilft | Wo Rücklaufverschraubung und Voreinstellung weiter zählen |
|---|---|
| Drosselt schnelle Räume früh, wenn sie sich `21,0 °C` nähern. Der Pumpendruck steht dann langsameren Räumen zur Verfügung, die noch bei `19,5 °C` sind. | Gegen schrilles Pfeifen im Ventil hilft er nicht. Es entsteht, wenn zu viel Differenzdruck der Pumpe an einem winzigen Ventilspalt anliegt. |
| Mit `Maximale Ventilöffnung` bremst du einen zu starken Heizkörper vom Sofa aus (`Direkte Ventilsteuerung`). | An kalten Morgen, an denen *jeder* Raum gleichzeitig `100 %` anfordert, bestimmt weiter die mechanische Voreinstellung am Ventil, wie sich das Wasser zuerst verteilt. |
| Räume schwingen weniger über, und das Wasser kommt kühler zum Heizkessel zurück (damit laufen Brennwertkessel und Wärmepumpen effizienter). | Er ist auf gut platzierte Raumsensoren und schnell reagierende TRV-Integrationen angewiesen ([Empfohlene Einstellungen](/de/optimal-settings/recommended-settings/)). |
