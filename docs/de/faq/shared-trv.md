---
englishVersion: "88bb9851064f"
title: Thermostat in mehr als einem Better Thermostat
description: Was die Reparaturmeldung „wird von mehr als einem Better Thermostat gesteuert“ bedeutet und wie du das Problem behebst.
slug: de/faq/shared-trv
---

Better Thermostat zeigt diese Reparaturmeldung, wenn ein Heizkörperthermostat (TRV) zu zwei oder mehr Better-Thermostat-Geräten gehört. Die Meldung nennt das TRV und die Better Thermostats, die es steuern.

## Warum das ein Problem ist

Jedes Better Thermostat regelt seinen eigenen Raum und schreibt seinen TRVs eigene Werte: Solltemperatur, HVAC-Modus, Offset oder Ventilöffnung. Ein TRV, das zu zweien gehört, bekommt alles doppelt. Die beiden überschreiben sich gegenseitig, und das TRV kommt nie bei dem an, was eines von ihnen will.

## Wie es dazu kommt

Die Einrichtung und die Einstellungen lehnen ein TRV ab, das schon ein anderes Better Thermostat steuert. Zwei Better Thermostats können sich nur dann ein TRV teilen, wenn sie eingerichtet wurden, bevor Better Thermostat das geprüft hat. Sie laufen weiter, und die Meldung erscheint jedes Mal, wenn eines von ihnen startet.

## So behebst du es

1. Entscheide, zu welchem Better Thermostat das TRV gehört. Meist ist es das für den Raum, in dem der Heizkörper steht.
2. Öffne für jedes andere Better Thermostat aus der Meldung **Einstellungen → Geräte & Dienste → Better Thermostat**, wähle bei diesem Eintrag **Konfigurieren** und entferne das TRV aus **Das reale Thermostat**. War es das einzige TRV dieses Eintrags, lösche stattdessen den Eintrag (siehe [Better Thermostat entfernen](/de/setup/removing/)).
3. Speichere. Der Eintrag lädt neu, und die Reparaturmeldung verschwindet von selbst, sobald nur noch ein Better Thermostat das TRV steuert.

Willst du ein Thermostat für mehrere TRVs, nimm sie alle in dasselbe Better Thermostat auf. Es steuert sie gemeinsam, mit einer Solltemperatur für den Raum.
