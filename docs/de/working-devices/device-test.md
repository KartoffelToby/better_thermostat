---
englishVersion: "189069c49d8c"
title: Teste dein Thermostat
description: Wie du mit Better Thermostat einen Gerätetest über sieben Tage machst und das Ergebnis einreichst, damit dein Thermostat auf die Liste der Geräte kommen kann, die damit funktionieren.
---

Ein Gerätetest sind sieben Tage normaler Betrieb eines Thermostats an einer Integration von Home Assistant. Das Ergebnis wird anhand der Diagnosedaten von Better Thermostat beurteilt. Besteht dein Thermostat den Test, kann es unter [Works with Better Thermostat](/de/working-devices/works-with/) aufgeführt werden. Darüber entscheidet der Maintainer.

Die Grenzwerte, an denen ein Gerät gemessen wird, stehen nicht hier, sondern im Skript: [`judge_device_test.py`](https://github.com/KartoffelToby/better_thermostat/blob/master/scripts/judge_device_test.py).

:::caution[Das Ergebnis ist öffentlich]
Du reichst die Diagnosedaten in einem öffentlichen Issue auf GitHub ein. Die Datei zeigt die Namen von Entitäten und Räumen und die Zeiten, zu denen sich die Solltemperatur oder ein Preset wie Abwesend geändert hat. Sie verrät also, wann jemand zu Hause war. Sie zeigt auch deine Zeitzone und die benutzerdefinierten Integrationen, die du installiert hast. Sieh dir die Datei an, bevor du sie in das Formular einfügst, und füge sie nicht ein, wenn du sie nicht veröffentlichen willst.
:::

## Die Schritte

Tag eins ist der Tag, an dem du beginnst.

1. **Nutze Better Thermostat 2.1.0 oder neuer.** Ältere Versionen führen kein Schreibprotokoll, also keine Aufzeichnung darüber, was dem Thermostat gesendet wurde und was es bestätigt hat. Ohne sie gibt es nichts zu beurteilen.
2. **Wähle einen Kalibrierungstyp** und bleib dabei. Änderst du den Kalibrierungstyp während des Tests, beginnen die sieben Tage von vorn.
3. **Nutze den Raum sieben Tage lang wie gewohnt.**
4. **Nimm das Thermostat an Tag vier, fünf oder sechs für mindestens 10 Minuten aus dem Netz.** Eine halbe Stunde reicht. Nimm die Batterie heraus oder trage das Thermostat außer Reichweite seines Hubs. Notiere beide Zeiten: wann es weg war und wann es wieder da war.
5. **Ist es wieder da, ändere einmal die Solltemperatur**, und zwar auf einen Wert, den es vorher nicht hatte. Zigbee2MQTT gibt keine Meldung über einen unveränderten Wert weiter. Ohne einen neuen Wert lässt sich deshalb nicht beurteilen, ob sich das Thermostat erholt hat.
6. **Wähle an Tag acht oder neun „Diagnosedaten herunterladen“.** Du findest es unter **Einstellungen → Geräte & Dienste → Better Thermostat** im Drei-Punkte-Menü des Raums. Was die Datei enthält, steht unter [Fehlersuche](/de/faq/debugging/#download-diagnostics).
7. **Reiche sie mit dem [Formular zum Gerätetest](https://github.com/KartoffelToby/better_thermostat/issues/new?template=device_test.yml) ein.** Dafür brauchst du ein Konto bei GitHub.

### Zur Trennung vom Netz

- Wähle einen Tag ohne Frost. Solange das Thermostat weg ist, folgt es Better Thermostat nicht.
- Nimm nicht den ersten oder den letzten Tag. Das Schreibprotokoll behält für jeden Kanal nur die sieben letzten Tage, an denen geschrieben wurde. Der erste Tag kann also herausfallen, bevor du die Datei herunterlädst. Und nach einer Trennung am letzten Tag folgt vielleicht kein bestätigtes Schreiben mehr.
- Bei `Versatzbasiert` löst eine neue Solltemperatur allein keinen neuen Offset aus. Nutze den Raum danach noch mindestens einen Tag, bevor du die Datei herunterlädst.
- Manche Thermostate starten ihre Adaptierfahrt neu, wenn die Batterie draußen war. Lass sie zu Ende laufen.

## Wo du die Firmware abliest

Lies sie in dem System ab, das mit dem Thermostat spricht, und trage sie so in das Formular ein, wie sie dort steht. Home Assistant zeigt bei manchen Thermostaten statt der Firmware die Version von Zigbee2MQTT.

### Zigbee2MQTT

Öffne das Thermostat in der Weboberfläche von Zigbee2MQTT und geh zum Tab **Info**. Nimm die **Firmware-ID**. Steht dort keine, nimm die **Firmware-Version**. Fehlen beide, schreib `unknown`.

### ZHA

Öffne die Geräteseite des Thermostats unter **Einstellungen → Geräte & Dienste**. Die Karte mit den Geräte-Informationen zeigt sie als **Firmware** oder **Version**.

### Matter

Öffne die Geräteseite des Thermostats unter **Einstellungen → Geräte & Dienste**. Die Karte mit den Geräte-Informationen zeigt sie als **Firmware** oder **Version**.

### Shelly

- **Shelly BLU TRV:** Geh in der Weboberfläche seines Gateways zu **Settings → Component settings**, öffne das Thermostat und dann **Firmware**. In der Shelly-App steht sie unter **Device settings → Firmware version**.
- **Shelly TRV (erste Generation):** Geh in seiner Weboberfläche zu **Settings → Firmware update**.

### Andere Integrationen

Die Geräteseite des Thermostats in Home Assistant zeigt, was die Integration meldet.

## Wie es weitergeht

Der Maintainer beurteilt die Datei mit dem Skript und antwortet im Issue. Fällt ein Test durch, nennt die Antwort die Prüfung, an der es lag. So kannst du die Ursache beheben und neu testen.
