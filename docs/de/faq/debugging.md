---
englishVersion: "c0b8ba9d4205"
title: Fehlersuche
description: Diagnosedaten herunterladen, das Debug-Protokoll einschalten und prüfen, was Better Thermostat tut.
---

## Diagnosedaten herunterladen

Für einen Fehlerbericht sind die Diagnosedaten am nützlichsten. Hänge sie an,
bevor du zum Debug-Protokoll greifst. Sieh sie vorher durch: Sie zeigen, wann
das Thermostat Preset und Solltemperatur gewechselt hat, und mit
[Anwesenheitsquellen](/de/setup/presence/#what-is-stored) verrät das, wann niemand zu Hause war.

Geh zu **Einstellungen → Geräte & Dienste → Better Thermostat**, öffne das
Drei-Punkte-Menü des Eintrags und wähle **Diagnosedaten herunterladen**. Die
Datei enthält:

- die Konfiguration des Eintrags, den Zustand und die Konfiguration jedes
  Heizkörperthermostats (TRV), das in Home Assistant einen Zustand hat, und den
  Zustand des Raumtemperatursensors und des Fenstersensors. Ein eingerichtetes TRV
  ohne Zustand fehlt ganz, auch seine Konfiguration,
- den **Flugschreiber**: die letzten Regelentscheidungen, jede mit der
  Beobachtung, dem Zustand des Reglers und der Absicht, die daraus folgte. Er zeigt,
  *warum* Better Thermostat etwas getan hat, und das kann eine Zeile im Protokoll
  meist nicht (wie er funktioniert, steht unter
  [Interna: Beobachtbarkeit](/de/internals/observability-and-testing/)),
- bis zu 20 Änderungen von Solltemperatur und Modus, seit Home Assistant
  gestartet oder der Eintrag neu geladen wurde, jede mit ihrer Ursache und wer
  dahinterstand, und den Zustand jedes TRV, wie ihn der Sensor
  **TRV-Status** zeigt, siehe
  [Entitäten](/de/setup/entities/#why-the-target-changed),
- das **Schreibprotokoll** jedes TRV: bis zu 100 Einträge pro Kanal (Sollwert,
  Modus, Offset, Ventil, externe Temperatur) mit dem, was gesendet wurde, wie es
  ausging und wann das TRV es bestätigt hat (nicht bei der externen Temperatur). Dazu
  kommen die Schreibvorgänge und Versuche der letzten sieben Tage, an denen der Kanal
  geschrieben wurde. Es übersteht einen Neustart. Lade die Diagnosedaten also bald nach
  einem Problem herunter, dann muss vorher kein Debug-Protokoll gelaufen sein, siehe
  [Interna: Beobachtbarkeit](/de/internals/observability-and-testing/#the-write-log).

## Debug-Protokoll über configuration.yaml einschalten

```yaml
logger:
  default: warning
  logs:
    custom_components.better_thermostat: debug
```

Starte Home Assistant neu, nachdem du `configuration.yaml` bearbeitet hast.

## Debug-Protokoll ohne Neustart einschalten

Nutze die Aktion `logger.set_level` von Home Assistant:

```yaml
action: logger.set_level
data:
  custom_components.better_thermostat: debug
```

Öffne **Entwicklerwerkzeuge → Aktionen** direkt:

<a href="https://my.home-assistant.io/redirect/developer_services/" target="_blank"><img src="https://my.home-assistant.io/badges/developer_services.svg" alt="Entwicklerwerkzeuge → Aktionen öffnen" /></a>

## Was du zuerst prüfen solltest

- Der externe Sensor liefert aktuelle und stabile Werte.
- Der Zustand der Fenstersensoren stimmt.
- Für den Raum ist der richtige Algorithmus gewählt.
- Das TRV unterstützt den gewählten Kalibrierungstyp.
