---
englishVersion: "9c2429a2d441"
title: Algorithmus-Schnellauswahl
description: Kurzer Spickzettel, mit dem du nach Raumtyp oder Heizproblem den passenden Kalibrierungstyp und Kalibrierungsmodus findest.
---

Du weißt nicht, welche Optionen du auf **Seite 2** der Einrichtung von Better Thermostat wählen sollst? Nutze die beiden Schnellübersichten unten, probiere den **[interaktiven Konfigurator](/de/setup/configurator/)** aus oder lies die ausführliche Erklärung mit Zahlen unter **[Kalibrierungstypen & Algorithmen](/de/calibration_algorithms/)**.

## Schritt 1: Wähle den passenden `Kalibrierungstyp` (der Weg zur Hardware)

| So sehen dein TRV und dein Raum aus | Wähle diesen `Kalibrierungstyp` | Warum |
|---|---|---|
| Das Heizkörperthermostat (TRV) bietet eine beschreibbare Ventilöffnung (`0–100 %`), z. B. **Sonoff TRVZB**, **Shelly BLU TRV**, **Eurotronic Spirit** | **`Direkte Ventilsteuerung`** | Höchste Präzision: Better Thermostat stellt den Ventilmotor direkt, ohne gegen die Firmware des TRV zu arbeiten. |
| Der Heizkörper steht frei **und** das TRV bietet einen weiten lokalen Kalibrierungs-Offset (z. B. über Zigbee2MQTT) | **`Versatzbasiert`** | Das Display am TRV zeigt weiter das echte Soll deines Raums (z. B. `21,0 °C`), verschoben wird nur der Messwert seines Thermometers. |
| Der Heizkörper sitzt **hinter Vorhängen, einem Sofa oder einer Verkleidung**, **oder** das TRV begrenzt den Offset auf `±2,5–5 °C` (z. B. Saswell `SEA801`/`802`), **oder** du nutzt **ZHA / tado°** | **`Zieltemperaturbasiert`** | Stößt nie an enge Offset-Grenzen der Firmware. *(Wenn das TRV-Display beim Heizen vorübergehend `26–30 °C` zeigt, ist das völlig normal!)* |

---

## Schritt 2: Wähle den passenden `Kalibrierungsmodus` (der Regelalgorithmus)

### Nach Raumtyp

| Raum / Heizsystem | Empfohlener `Kalibrierungsmodus` | Empfohlene `Toleranz` | Hinweise |
|---|---|---|---|
| **Normales Wohnzimmer oder Büro** (1 Heizkörper) | **`KI zeitbasiert (Standard)`** oder **`TPI-Regler`** | **`0,3 °C`** | Einmal einstellen, dann läuft es: lernt das Tempo des Raums aus jedem Heizzyklus (oder wirkt mit `TPI` sofort). |
| **Schlafzimmer oder Kinderzimmer** (leise, wenig Überschwingen) | **`TPI-Regler`** | **`0,3 °C`** | Hält eine ruhige, proportionale Öffnung, ohne dass der Motor ständig nachstellt, und muss nichts lernen. |
| **Großer Raum mit 2 oder mehr Heizkörpern** | Der Modus, den du bei diesem TRV-Typ für einen Heizkörper nimmst: **`(KI) MPC v2 (QP + Kalman, experimentell)`** oder **`TPI-Regler`** bei `Direkte Ventilsteuerung`, sonst **`KI zeitbasiert (Standard)`** oder **`TPI-Regler`** | **`0,3 °C`** | Jedes TRV der Gruppe bekommt denselben Befehl, deshalb verhält sich ein Modus etwa so wie mit einem einzelnen Heizkörper. *(Bei TRVs mit `Direkte Ventilsteuerung` begrenzt du einen überdimensionierten Heizkörper mit `Maximale Ventilöffnung`.)* |
| **Raum mit direkt gesteuertem Ventil** (Sonoff TRVZB, Shelly BLU, Spirit) | **`(KI) MPC v2 (QP + Kalman, experimentell)`** oder **`TPI-Regler`** | **`0,2–0,3 °C`** | MPC v2 sagt voraus, wie die gespeicherte Wärme im Raum nachwirkt, und pendelt sich eng am Soll ein. TPI schwingt weniger über und startet den Ventilmotor seltener. |
| **Küche, sonniges Südzimmer oder zugiger Flur** | **`PID-Regler`** *(mit einem Raumsensor, der `0,1 °C` auflöst)* oder **`TPI-Regler`** | **`0,2–0,3 °C`** | PID prüft den Raum in jedem Regelzyklus und stellt das Ventil gegen Kochwärme, Nachmittagssonne oder Zugluft von der Tür nach, sobald seine Haltezeit um ist. Eine Änderung unter 3 Prozentpunkten wartet, bis sie größer wird. |
| **Kalter, schlecht gedämmter Raum**, der zu langsam warm wird | **`Aggressiv`** *(ohne direkte Ventilsteuerung)* | **`0,3 °C`** | Legt beim Heizen `+2,5 °C` drauf, sobald der Raum unter `Soll - Toleranz` fällt. Lass `Überhitzung verhindern?` **eingeschaltet**. |
| **Fußbodenheizung / schwere Gusseisen-Heizkörper** | **`KI zeitbasiert (Standard)`** oder **`TPI-Regler`** | **`0,5 °C`** | Mit der größeren Toleranz kämpft die Regelung nicht gegen eine Trägheit von mehreren Stunden an. |
| **Smartes TRV, dessen eigene Regelung du behalten willst** (z. B. tado°) | **`Nur externer Sensorversatz`** *(oder **`Keine Kalibrierung`** bei Matter-TRVs, die an einen Raumsensor gebunden sind; dort nimmt die Einrichtung nur `Keine Kalibrierung` an)* | *(wird bei `Nur externer Sensorversatz` nicht genutzt)* | Reine 1:1-Korrektur der Sensorabweichung, die Regelung übernimmt die Firmware des TRV. (Matter-TRVs mit gebundenem Sensor regeln direkt nach diesem Raumsensor und lehnen `Nur externer Sensorversatz` ab.) |

---

### Nach dem Problem, das du lösen willst

| Was dir auffällt | Was du änderst |
|---|---|
| **Der Raum wird `1–2 °C` wärmer als das Soll** | Stelle den `Kalibrierungsmodus` auf **`TPI-Regler`** und lass die `Toleranz` bei **`0,2–0,3 °C`**. Ist der Heizkörper überdimensioniert, senke bei TRVs mit `Direkte Ventilsteuerung` die **`Maximale Ventilöffnung`** (z. B. auf `60–75 %`). Prüfe auch, ob dein zentraler Heizkessel den Durchfluss nach einer eigenen Zeitschaltung abstellt ([Zentralheizung](/de/deep-explanations/central-heating-thermostat/)). |
| **Der Heizkörper hört `1–3 °C` unter dem Soll auf zu heizen** | Nutzt du `Versatzbasiert`, hat dein TRV wahrscheinlich die Offset-Grenze seiner Firmware erreicht (`±2,5 °C` oder `±5 °C`): Stelle den `Kalibrierungstyp` auf **`Zieltemperaturbasiert`**. Prüfe auch `max_heat_setpoint_limit` in Zigbee2MQTT ([Solltemperatur nicht übernommen](/de/faq/setpoint-not-applied/)). |
| **Der Raum wird viel zu langsam warm** | Nutzt du `KI zeitbasiert`, führe `better_thermostat.reset_heating_power` aus, falls es in einer Phase mit wenig Durchfluss gelernt hat, oder wechsle zu **`Aggressiv`** (mit `Überhitzung verhindern?` **eingeschaltet**). Auf Geräten, die sich nur über das Ventil steuern lassen und `Direkte Ventilsteuerung` nutzen (z. B. Shelly BLU TRV), passt `Aggressiv` nicht: Bleib dort bei einem Modus, der eine Ventilöffnung berechnet, etwa **`KI zeitbasiert`**. |
| **Der Ventilmotor stellt zu oft nach / die Batterien sind schnell leer** | Erhöhe die `Toleranz` von `0,0` auf **`0,3–0,4 °C`** und wechsle von `MPC prädiktiv` zu **`PID-Regler`** (bei einem Raumsensor mit `0,1 °C` Auflösung) oder **`TPI-Regler`** (bei einem mit `0,5 °C`). |
