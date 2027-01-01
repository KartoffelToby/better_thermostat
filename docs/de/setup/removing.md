---
englishVersion: "12c45ab81e8e"
title: Better Thermostat entfernen
sidebar:
    order: 10
description: Wie du ein einzelnes Better Thermostat oder die ganze Integration entfernst und was danach auf deinen Geräten bleibt.
---

## Ein einzelnes Better Thermostat entfernen

1. Öffne **Einstellungen → Geräte & Dienste → Better Thermostat**.
2. Öffne das Menü (⋮) des Thermostats, das du entfernen willst, und wähle **Löschen**.

Better Thermostat löscht alles, was es für dieses Thermostat gespeichert hat: die gelernten Werte, den gespeicherten Zustand und die Reparaturmeldungen, die es ausgelöst hat. Die Entitäten und das Gerät verschwinden mit.

Automationen, Skripte und Dashboards, die diese Entitäten verwenden, ändern sich nicht. Home Assistant zeigt sie mit einer unbekannten Entität an, bis du sie bearbeitest.

## Die Integration entfernen

1. Lösche jedes Better Thermostat wie oben beschrieben.
2. Öffne in **HACS** Better Thermostat, dann das Menü (⋮), und wähle **Entfernen**.
3. Starte Home Assistant neu.

Wenn du Better Thermostat von Hand installiert hast, lösche statt Schritt 2 den Ordner `custom_components/better_thermostat` aus deinem Konfigurationsverzeichnis.

## Was auf deinen Geräten bleibt

Wenn du Better Thermostat entfernst, schreibt es nichts mehr an deine Thermostate. Jedes behält, was Better Thermostat zuletzt gesendet hat:

- die Solltemperatur und den HVAC-Modus,
- bei versatzbasierter Kalibrierung den letzten Kalibrierungsversatz (Offset),
- bei direkter Ventilsteuerung die letzte Ventilstellung,
- die Kindersicherung, falls Better Thermostat sie eingeschaltet hat.

Stelle diese Werte in der Integration des Thermostats zurück, wenn es sich wieder wie ab Werk verhalten soll. Bleibt ein Versatz auf dem Gerät, misst das Thermostat den Raum wärmer oder kälter, als er ist. Prüfe den Versatz deshalb zuerst.
