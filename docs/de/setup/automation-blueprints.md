---
englishVersion: "38815061f939"
title: Blueprints & Zeitpläne
sidebar:
  order: 5
description: Fertige Automations-Blueprints für Home Assistant, für Wochenpläne, Nachtmodus, Absenkung bei Abwesenheit, pausiertes Lernen und Benachrichtigungen.
---

Better Thermostat kümmert sich darum, **wie** die Geräte in deinem Raum geregelt werden, und bringt keinen starren eigenen Zeitplan mit. Dafür liefert es **10 fertige Automations-Blueprints für Home Assistant** mit, die bestimmen, **wann** Presets wechseln, das Lernen pausiert und Benachrichtigungen kommen.

Die ersten vier nutzen die zweckspezifischen Geräteauslöser von Better Thermostat, und die Nachricht zum Lüften nutzt einen [Auslöser, der Bereiche und Labels annimmt](/de/setup/actions-and-conditions/#triggers). Die Blueprints für Nachtmodus, Anwesenheit, Wochenplan und pausiertes Lernen reagieren stattdessen auf Zeitplan-Helfer, Anwesenheits-Entitäten, Sensoren und die Uhrzeit. Jeden Blueprint importierst du mit einem Klick in Home Assistant und stellst ihn komplett in der Oberfläche ein, ohne YAML zu bearbeiten.

Für eigene Szenarien, die kein Blueprint abdeckt, siehe **[Rezepte für Automationen](/de/setup/automation-recipes/)**.

---

## Verfügbare Blueprints

### 1 · Notify when heating starts

**Datei:** `blueprints/heating_active_notify.yaml`

Sendet jedes Mal eine Push-Benachrichtigung, wenn die `hvac_action` eines
Better-Thermostat-Geräts auf `heating` wechselt. Damit findest du unerwartete Heizzyklen
oder behältst im Blick, wann Energie verbraucht wird.

| Eingabe | Beschreibung | Standard |
|---|---|---|
| Better Thermostat device | Gerät, das überwacht wird | – |
| Notification target | `notify.*`-Dienst, der aufgerufen wird | `notify.notify` |
| Message | Text der Benachrichtigung (Templates möglich) | „🔥 … started heating.“ |

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fheating_active_notify.yaml)

---

### 2 · High humidity alert

**Datei:** `blueprints/humidity_high_alert.yaml`

Löst aus, wenn die Luftfeuchtigkeit, die ein Better-Thermostat-Gerät meldet, länger als
2 Minuten über einem Schwellenwert bleibt (Standard **60 %**). Auf Wunsch schaltet der
Blueprint einen Lüftungsschalter ein, sendet eine Benachrichtigung oder beides. Beide Aktionen
sind aus, bis du sie aktivierst.

| Eingabe | Beschreibung | Standard |
|---|---|---|
| Better Thermostat device | Gerät, das überwacht wird | – |
| Humidity threshold (%) | Wert in %, über dem ausgelöst wird | `60` |
| Notification target (optional) | `notify.*`-Dienst, der aufgerufen wird | `notify.notify` |
| Enable notifications | Bei hoher Luftfeuchtigkeit eine Benachrichtigung senden | `false` |
| Ventilation switch (optional) | `switch.*`, der eingeschaltet wird; ersetze den Platzhalter durch einen echten Schalter | `switch.bt_ventilation_placeholder` |
| Enable ventilation switch control | Bei hoher Luftfeuchtigkeit den Lüftungsschalter einschalten | `false` |

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fhumidity_high_alert.yaml)

---

### 3 · Low TRV battery notification

**Datei:** `blueprints/battery_low_notify.yaml`

Sendet eine Push-Benachrichtigung, wenn der niedrigste Batteriestand aller
Heizkörperthermostate (TRVs) eines Better-Thermostat-Geräts unter den eingestellten
Schwellenwert fällt (Standard **20 %**). Damit du nicht mit Nachrichten überhäuft wirst, kommt
pro Automation höchstens eine in 24 Stunden: Was innerhalb von 24 Stunden nach der letzten
Benachrichtigung gemeldet wird, bleibt unbeachtet.

| Eingabe | Beschreibung | Standard |
|---|---|---|
| Better Thermostat device | Gerät, das überwacht wird | – |
| Battery threshold (%) | Wert in %, unter dem ausgelöst wird | `20` |
| Notification target | `notify.*`-Dienst, der aufgerufen wird | `notify.notify` |

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fbattery_low_notify.yaml)

---

### 4 · Device error and target temperature alerts

**Datei:** `blueprints/device_error_notify.yaml`

Ein kombinierter Blueprint mit zwei Benachrichtigungen, die du einzeln einschaltest:

- **Gerätefehler**: kommt, wenn Better Thermostat mindestens einen Gerätefehler
  verzeichnet. Das passiert, wenn eines seiner TRVs nicht mehr verfügbar ist oder die
  Solltemperatur nicht übernimmt, die Better Thermostat ihm schreibt (siehe
  [Solltemperatur nicht übernommen](/de/faq/setpoint-not-applied/)).
- **Zieltemperatur erreicht**: kommt, wenn die Raumtemperatur eine einstellbare Zahl
  von Minuten auf oder über dem Sollwert geblieben ist.

| Eingabe | Beschreibung | Standard |
|---|---|---|
| Better Thermostat device | Gerät, das überwacht wird | – |
| Notification target | `notify.*`-Dienst, der aufgerufen wird | `notify.notify` |
| Alert on device errors | Benachrichtigung bei Gerätefehlern ein- oder ausschalten | `true` |
| Alert when target temperature is reached | Benachrichtigung bei erreichter Temperatur ein- oder ausschalten | `false` |
| Delay before "target reached" alert (minutes) | Minuten auf dem Sollwert, bevor die Benachrichtigung kommt | `5` |

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fdevice_error_notify.yaml)

---

### 5 · Night mode (Preset Schlafen)

**Datei:** `blueprints/night_mode.yaml`

Aktiviert das **Preset Schlafen** auf einem oder mehreren Better-Thermostat-Geräten, solange ein
[Zeitplan-Helfer](https://www.home-assistant.io/integrations/schedule/) aktiv ist,
und stellt das normale Preset (`none`) wieder her, wenn der Zeitplan endet. Am Ende schalten nur
die Thermostate zurück, die noch auf Schlafen stehen. Ein Thermostat, das in der Nacht in ein anderes
Preset gewechselt ist, etwa Abwesend, behält es.

Die Temperatur für das Preset Schlafen stellst du direkt in den Einstellungen von Better Thermostat
ein. Hier gibt es dafür kein Eingabefeld.

> **Voraussetzung:** Das Preset Schlafen muss in der Konfiguration von Better Thermostat für jedes
> gewählte Thermostat aktiviert sein.

| Eingabe | Beschreibung |
|---|---|
| Schedule helper | Eine `schedule.*`-Entität, die das Nachtfenster festlegt |
| Thermostats | Ein oder mehrere Better-Thermostat-Geräte oder Climate-Entitäten |

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fnight_mode.yaml)

---

### 6 · Away preset when nobody is home

**Datei:** `blueprints/presence_away_preset.yaml`

> **Auch eingebaut:** Ein Thermostat kann das ohne Automation, sobald du seine Personen oder
> Präsenzsensoren wählst. Dann hält es auch einen Zeitplan davon ab, das leere Haus zu heizen,
> kehrt zu der Einstellung zurück, die es hatte, und kann den Raum vorwärmen, bevor du
> zurück bist. Nimm den Blueprint, wenn du eine Automation für viele Thermostate,
> Benachrichtigungen oder ein festes Preset bei der Ankunft willst. Für das feste Preset muss
> der Blueprint allein zuständig sein: Hat ein Thermostat eine eigene Anwesenheitsquelle, ist die
> frühere Einstellung meist schon zurück, bevor der Blueprint nachsieht, und er überspringt
> den Raum. Siehe [Anwesenheit](/de/setup/presence/#presence-here-or-in-a-blueprint).

Aktiviert das **Preset Abwesend** auf Better-Thermostat-Geräten, wenn alle überwachten
Personen oder Geräte-Tracker außer Haus sind, und stellt ein wählbares Preset (Standard: `none`)
wieder her, wenn die erste Person zurückkommt. Nur diese erste Ankunft zählt: Bleibt eine Person
zu Hause und eine andere kommt zurück, bleiben die Thermostate unverändert. Kommen mehrere
innerhalb von fünf Minuten nacheinander zurück, gilt das als eine Ankunft. Die Ankunft schaltet
nur die Thermostate um, die noch auf Abwesend stehen. Ist eines in ein anderes Preset gewechselt,
während das Haus leer war, behält es dieses.

Eine einstellbare Wartezeit nach dem Weggehen verhindert, dass kurze Abwesenheiten (etwa eine Runde
mit dem Hund) die Heizung unnötig umschalten. Kommt jemand während der Wartezeit zurück, entfällt
der anstehende Wechsel zu Abwesend, und das Preset bleibt, wie es ist. Nach Ablauf der Wartezeit
wird die Anwesenheit noch einmal geprüft, und das Preset Abwesend wird nur gesetzt, wenn weiterhin
niemand zu Hause ist. Ändern sich bei den Anwesenheits-Entitäten nur Attribute (etwa eine neue
GPS-Position), beginnt die Wartezeit nicht von vorn.

> **Voraussetzung:** Das Preset Abwesend muss in der Konfiguration von Better Thermostat für jedes
> gewählte Thermostat aktiviert sein, ebenso das Preset für die Ankunft, wenn es nicht `none` ist
> (siehe [Presets](/de/setup/presets/#choosing-which-presets-appear)).
> In einer neuen Konfiguration ist nur Eco aktiviert, aktiviere also zuerst Abwesend. Sonst weist Home
> Assistant das Preset ab, und die Automation endet mit der Meldung
> `Preset mode away is not valid`. Sind mehrere Thermostate gewählt, können diejenigen,
> die das Preset anbieten, schon umgeschaltet haben, und die Aktionen danach
> laufen nicht mehr.

| Eingabe | Beschreibung | Standard |
|---|---|---|
| Thermostats | Better-Thermostat-Geräte oder Climate-Entitäten, die gesteuert werden | – |
| Presence entities | `person.*`-, `device_tracker.*`- oder `binary_sensor.*`-Entitäten | – |
| Delay before switching to Away (minutes) | So lange warten, nachdem die letzte Person gegangen ist | `10` |
| Preset when home | Preset, das bei der Ankunft gesetzt wird | `none` |
| Notification target (optional) | `notify.*`-Dienst, der aufgerufen wird | `notify.notify` |
| Enable notifications | Beim Weggehen und bei der Ankunft eine Benachrichtigung senden | `false` |

> **Tipp:** Wohnt ihr zu mehreren, wähle alle Personen-Entitäten aus: Der
> Blueprint verknüpft die Liste mit ODER (ist jemand zu Hause, bleibt alles normal).

#### Nachtmodus und Anwesenheit zusammen

Jeder der beiden Blueprints macht nur sein eigenes Preset rückgängig. Der Nachtmodus beendet
Schlafen, der Blueprint für die Anwesenheit beendet Abwesend, und keiner fasst ein Thermostat an,
das der andere umgeschaltet hat:

- Eine Person ist zu Hause, wenn die Nacht beginnt, und eine andere kommt später zurück:
  Schlafen bleibt.
- Alle gehen während der Nacht: Abwesend ersetzt Schlafen, und das Ende des
  Nachtfensters lässt Abwesend bestehen.
- Alle sind unterwegs, wenn die Nacht beginnt: Der Nachtmodus setzt Schlafen anstelle von Abwesend.
  Die erste Ankunft findet deshalb kein Thermostat auf Abwesend, und Schlafen bleibt. Der
  Nachtmodus stellt `none` wieder her, wenn das Fenster endet, auch wenn das Haus noch
  leer ist.

Um die Thermostate zu finden, die noch in ihrem Preset sind, lösen beide Blueprints das
Ziel selbst auf: Entitäten, Geräte, Bereiche, Etagen, Labels, `all` und einen
`exclude`-Block, so wie die Zielauswahl sie schreibt. Ein von Hand in YAML geschriebenes Ziel
mit IDs aus der Entitäts-Registry statt Entitäts-IDs wird nicht aufgelöst. Das Ende der Nacht
oder die erste Ankunft schaltet dann kein Thermostat zurück.

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fpresence_away_preset.yaml)

---

### 7 · Weekly Heating Schedule

**Datei:** `blueprints/weekly_heating_schedule.yaml`

Der umfangreichste Blueprint der Sammlung. Er verwaltet bis zu **4 unabhängige
Zeitabschnitte** pro Tag, mit völlig getrennten Presets für **Wochentage (Mo–Fr)**,
**Samstag** und **Sonntag**.

#### Zeitabschnitte

Jeder Abschnitt (im Blueprint „Slot“) hat eine einstellbare Startzeit und für jede Art von Tag ein eigenes Preset.
Slot 1 ist der früheste des Tages; die Slots müssen zeitlich aufeinander folgen.

| Slot | Vorschlag | Standardzeit Mo–Fr | Standardzeit Sa | Standardzeit So | Standard-Preset Wochentag | Standard-Preset Sa/So |
|---|---|---|---|---|---|---|
| Slot 1 | Aufstehen | 06:30 | 08:00 | 08:00 | `comfort` | `sleep` (Ausschlafen) |
| Slot 2 | Tagsüber | 08:30 | 10:00 | 10:00 | `eco` (niemand zu Hause) | `comfort` |
| Slot 3 | Abend | 17:00 | 17:00 | 17:00 | `comfort` | `comfort` |
| Slot 4 | Nacht | 22:30 | 23:30 | 22:30 | `sleep` | `sleep` |

Für jeden Slot und jede Art von Tag stehen alle 8 BT-Presets zur Wahl: `none`, `eco`, `away`,
`boost`, `comfort`, `home`, `sleep`, `activity`.

> **Voraussetzung:** Jedes Preset, das du für einen Slot wählst, muss in der Konfiguration von
> Better Thermostat für jedes gewählte Thermostat aktiviert sein (siehe
> [Presets](/de/setup/presets/#choosing-which-presets-appear)); `none` ist immer
> verfügbar. Das Urlaubs-Preset muss nur aktiviert sein, wenn du die Abwesenheit über
> die Anwesenheitserkennung nutzt. In einer neuen Konfiguration ist nur Eco aktiviert, die
> Slots stehen aber ab Werk auf `comfort`, `sleep` und `eco` und das Urlaubs-Preset auf
> `away`. Aktiviere diese Presets oder wähle für jeden Slot eines, das aktiviert ist.
> Sonst weist Home Assistant das Preset beim ersten Wechsel des Slots ab. Ein
> Thermostat, das das Preset nicht anbietet, behält sein bisheriges. Sind
> mehrere Thermostate gewählt, können diejenigen, die es anbieten, schon umgeschaltet
> haben.

> **Boost in einem Slot:** Ist eine **Boost-Dauer** eingestellt, endet ein Boost von selbst,
> auch wenn der Slot länger dauert. Das Thermostat kehrt dann zu dem Preset zurück, das es
> vorher hatte, meist dem des vorigen Slots, und behält es, bis der nächste Slot
> beginnt. Der Blueprint setzt den aktuellen Slot auch dann neu, wenn Home Assistant
> startet, wenn die Pause des Zeitplans endet und wenn jemand nach Hause kommt. In einem Slot
> mit Boost startet jedes dieser Ereignisse einen neuen Boost mit voller Dauer, auch wenn der
> frühere schon vorbei war. Ein Thermostat, das du
> jetzt einrichtest, beendet einen Boost nach zwei Stunden oder früher, sobald der Raum warm ist. Willst
> du den ganzen Slot lang heizen, stelle die Zahl **Boost-Dauer** auf `0` oder nimm
> `comfort` mit einer höheren Temperatur. Siehe
> [Wie lange ein Boost dauert](/de/setup/presets/#how-long-a-boost-lasts).

#### Weitere Funktionen

| Funktion | So funktioniert sie |
|---|---|
| **Abwesend nach Anwesenheit** | Einschalten und eine oder mehrere `person.*`- / `device_tracker.*`- / `binary_sensor.*`-Entitäten wählen (leer lassen, um sie nicht zu nutzen). Solange keine davon zu Hause ist, gilt das *Vacation / Away preset* statt des Zeitplans. Bei der Ankunft geht es automatisch mit dem richtigen Slot weiter. |
| **Pausenschalter für den Zeitplan** | Einen oder mehrere `input_boolean`-Helfer wählen (leer lassen, um ihn nicht zu nutzen). Der Zeitplan steht still, solange mindestens einer davon an ist. Schaltest du sie aus, gilt sofort wieder der richtige Slot. |
| **Wiederanlauf nach einem Neustart von HA** | Wartet nach einem Neustart 30 s, bis die Entitäten geladen sind, und setzt dann den gerade gültigen Slot (oder das Urlaubs-Preset). |
| **Benachrichtigungen** | Ist *Enable notifications* eingeschaltet, erhält der `notify.*`-Dienst (Standard `notify.notify`) bei jedem Wechsel des Slots, bei jedem Anwesenheitsereignis und beim Wiederanlauf eine Nachricht. |

> **Tipp:** Kombiniere diesen Blueprint mit *Away preset when nobody is home*,
> indem du in beiden dieselbe Anwesenheits-Entität wählst. Oder nutze einfach die
> eingebaute Anwesenheitsfunktion dieses Blueprints und lass den anderen weg. Ein
> Thermostat mit eigenen [Anwesenheitsquellen](/de/setup/presence/) braucht beides nicht:
> Es bleibt auf Abwesend, solange niemand da ist, und kehrt dann zu dem Slot zurück, der gerade gilt.

| Gruppe | Eingaben |
|---|---|
| Ziel | Thermostate (Gerät oder Entität als Ziel) |
| Slot 1 | Startzeiten & Presets (Wochentag / Samstag / Sonntag) |
| Slot 2 | Startzeiten & Presets (Wochentag / Samstag / Sonntag) |
| Slot 3 | Startzeiten & Presets (Wochentag / Samstag / Sonntag) |
| Slot 4 | Startzeiten & Presets (Wochentag / Samstag / Sonntag) |
| Anwesenheit | Schalter zum Aktivieren · Anwesenheits-Entitäten · Urlaubs-Preset |
| Pause | Schalter zum Aktivieren · input_boolean-Helfer |
| Benachrichtigungen | Schalter zum Aktivieren · notify.*-Ziel |

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fweekly_heating_schedule.yaml)


---

### 8 · Pause learning while the heat source delivers no heat

**Datei:** `blueprints/pause_learning_heat_source.yaml`

Schaltet **Lernen pausieren** in den gewählten Räumen ein, solange Heizkessel oder Wärmepumpe
keine Wärme an die Heizkörper liefern, zum Beispiel weil eine Kombitherme Warmwasser bereitet, eine
Wärmepumpe abtaut oder ein Zeitplan den Heizkessel sperrt. Sobald wieder Wärme fließt, schaltet er den
Schalter aus. Die Ventile bleiben, wo sie sind, nur das Lernen stoppt. Was der
Schalter bewirkt, steht unter [Lernen pausieren](/de/setup/pause-learning/).

Der Blueprint braucht eine Entität, die den Zustand der Wärmequelle meldet, etwa einen Binärsensor
aus einer Integration für eBUS, OpenTherm oder die Wärmepumpe. Nur ihre Zustände `on` und
`off` zählen. Wird eine Entität `unavailable`, ändert sich also nichts.
Der Blueprint übernimmt den aktuellen Zustand der Entität auch, wenn Home Assistant startet
und wenn Automationen neu geladen werden. Ist die Wärmequelle beim Speichern der Automation schon
aus, pausiert das Lernen deshalb sofort. Steuert der Blueprint für den Kamin
denselben Schalter, siehe
[Beide Blueprints zum Pausieren in einem Raum](#both-pause-learning-blueprints-in-one-room).

| Eingabe | Beschreibung | Standard |
|---|---|---|
| Heat source entity | `binary_sensor.*` oder `input_boolean.*`, der die Wärmequelle meldet | – |
| Pause learning while the entity is | `off` für eine Entität, die an ist, solange Wärme zu den Heizkörpern kommt; `on` für eine, die an ist, solange keine ankommt, etwa eine Anzeige für die Warmwasserbereitung | `off` |
| Pause Learning switches | Der Schalter **Lernen pausieren** jedes Raums, den die Wärmequelle versorgt | – |

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fpause_learning_heat_source.yaml)

---

### 9 · Pause learning while the fireplace burns

**Datei:** `blueprints/pause_learning_fireplace.yaml`

Schaltet **Lernen pausieren** in den gewählten Räumen ein, sobald ein Temperatursensor
am Kamin über einen Schwellenwert steigt, und wieder aus, sobald er die ganze
Abkühlzeit lang unter einem zweiten Schwellenwert geblieben ist. Wähle den Schalter des Raums mit dem
Kamin und den jedes Nebenraums, den das Feuer mitheizt. Beide
Schwellenwerte gelten in °C; meldet ein Sensor °F oder K, wird sein Wert vor dem
Vergleich umgerechnet.

Wenn Home Assistant startet oder Automationen neu geladen werden, prüft der Blueprint den
Sensor einmal: Über *Burning above* pausiert er das Lernen. Unter *Out below* beendet er
eine noch laufende Pause, sobald der Sensor die ganze Abkühlzeit dort geblieben
ist. Steuert der Blueprint für die Wärmequelle denselben Schalter, siehe
[Beide Blueprints zum Pausieren in einem Raum](#both-pause-learning-blueprints-in-one-room).

Auf Wunsch setzt er auf den gewählten Thermostaten ein Preset, etwa Eco, solange das
Feuer brennt, und danach `none`, sobald es aus ist. Ein Preset, das vor dem
Feuer gewählt war, wird nicht wiederhergestellt.

> **Voraussetzung:** Ein hier gewähltes Preset muss in der Konfiguration von Better Thermostat
> für jedes gewählte Thermostat aktiviert sein (siehe
> [Presets](/de/setup/presets/#choosing-which-presets-appear)).

| Eingabe | Beschreibung | Standard |
|---|---|---|
| Fireplace temperature sensor | `sensor.*` mit der Geräteklasse Temperatur, am Kamin, am Abzug oder am Ofenrohr | – |
| Burning above | Über dieser Temperatur in °C gilt der Kamin als brennend | `40` |
| Out below | Unter dieser Temperatur in °C gilt der Kamin als aus | `35` |
| Cool-down time (minutes) | Wie lange der Sensor unter *Out below* bleiben muss, bevor das Lernen weitergeht | `30` |
| Pause Learning switches | Die Schalter **Lernen pausieren**, die eingeschaltet werden, solange das Feuer brennt | – |
| Preset while the fire burns (optional) | Preset, das gesetzt wird, solange das Feuer brennt, oder *Keep the preset* (Preset beibehalten) | Keep the preset |
| Thermostats for the preset (optional) | Better-Thermostat-Geräte oder Climate-Entitäten für das Preset; bleibt das Feld leer, die Geräte der gewählten Schalter zum Pausieren | – |

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fpause_learning_fireplace.yaml)

---

### 10 · Airing finished message

**Datei:** `blueprints/airing_finished_notify.yaml`

Sendet eine Nachricht an ein oder mehrere Smartphones, sobald ein Fenster lange genug offen war
und ab dann nur noch Wärme kostet. Jedes Lüften sendet eine Nachricht pro
Thermostat; werden zwei gleichzeitig fertig, sendet jedes eine. Der Titel ist der
Name des Thermostats. Ein Neustart oder ein Neuladen bei offenem Fenster beginnt ein neues
Lüften, es kann also eine zweite Nachricht folgen.

Was als lange genug gilt, steht unter
[Wann ein Raum fertig gelüftet ist](/de/faq/window-sensor/#when-an-airing-is-finished).
Der Blueprint fordert dich nie auf, ein Fenster zu öffnen, und er nimmt eine Nachricht nicht
zurück, wenn du das Fenster schließt.

> **Voraussetzung:** Die Thermostate brauchen einen Fenstersensor, und auf den Smartphones muss die
> Home-Assistant-App installiert sein und Benachrichtigungen senden dürfen.

| Eingabe | Beschreibung | Standard |
|---|---|---|
| Thermostats | Thermostate, Bereiche, Etagen oder Labels, die überwacht werden | – |
| Phones | Eine oder mehrere `notify.*`-Entitäten der mobilen App | – |
| Text (optional) | Die Nachricht; aus `{room}` wird der Name des Thermostats, aus `{minutes}` die Zahl der Minuten, die das Fenster offen ist. Bleibt der Text leer, wird der Standardtext gesendet | „{room} has been aired for {minutes} minutes. You can close the window now.“ |

[![Blueprint importieren](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FKartoffelToby%2Fbetter_thermostat%2Fblob%2Fmaster%2Fblueprints%2Fairing_finished_notify.yaml)

---

### Beide Blueprints zum Pausieren in einem Raum

Jeder der beiden Blueprints kennt nur seinen eigenen Grund. Steuern beide denselben Schalter
**Lernen pausieren**, kann einer eine Pause beenden, die der andere noch braucht. Der Blueprint
für die Wärmequelle schaltet den Schalter immer aus, wenn Wärme fließt, auch wenn das Feuer
brennt. Wenn Home Assistant startet oder Automationen neu geladen werden, stellt er den
Schalter nach dem aktuellen Zustand der Entität: ein im Zustand für die Pause, aus im anderen
Zustand und unverändert, solange die Entität `unknown` oder `unavailable` ist. Ein Neustart,
während Wärme fließt, beendet deshalb auch eine Pause, die das Feuer noch braucht. Der Blueprint
für den Kamin schaltet den Schalter aus, sobald das Feuer aus ist, auch wenn der Heizkessel gerade
Warmwasser bereitet. Treffen in einem Raum beide Gründe zu, fasse sie in einem Template-Binärsensor
zusammen und lass eine einzige Automation den Schalter steuern, wie
[Mehrere Gründe für einen Raum](/de/setup/pause-learning/#several-reasons-for-one-room)
zeigt. Der Blueprint für die Wärmequelle kann diese Automation sein: Wähle den kombinierten
Sensor als Entität und stelle *Pause learning while the entity is* auf `on`.

---

## Wie Geräteauslöser funktionieren

Die auslöserbasierten Blueprints nutzen die **zweckspezifischen Geräteauslöser** von Better Thermostat.
Jeder Auslöser entspricht direkt einem Attribut oder einer Aktion der
Climate-Entität von Better Thermostat:

| Auslösertyp | Löst aus, wenn |
|---|---|
| `heating_active` | `hvac_action` von einer anderen Aktion zu `heating` wechselt |
| `heating_stopped` | `hvac_action` von `heating` zu einer anderen Aktion wechselt |
| `window_opened` | das Attribut `window_open` von `false` zu `true` wechselt |
| `window_closed` | das Attribut `window_open` von `true` zu `false` wechselt |
| `humidity_high` | das Attribut `current_humidity` über den Schwellenwert steigt |
| `battery_low` | der niedrigste Batteriestand der TRVs unter den Schwellenwert fällt |
| `device_error` | das Attribut `errors` von keinem Fehler zu mindestens einem wechselt |
| `target_temp_reached` | die aktuelle Temperatur die Solltemperatur erreicht oder überschreitet, weil der Raum wärmer wurde oder das Soll gesenkt wurde; mit einem Klimagerät zählt das untere Ende des Sollbereichs als Soll |

Drei weitere Auslöser stehen für deine eigenen Automationen bereit:

| Auslösertyp | Löst aus, wenn |
|---|---|
| `hvac_mode_changed` | der HVAC-Modus von einem anderen zu dem Modus wechselt, der in `to` steht |
| `current_temperature_changed` | sich die aktuelle Temperatur ändert oder den Wert in `above` oder `below` kreuzt, wenn einer gesetzt ist |
| `current_humidity_changed` | sich die aktuelle Luftfeuchtigkeit ändert oder den Wert in `above` oder `below` kreuzt, wenn einer gesetzt ist |

Ohne `above` oder `below` lösen `current_temperature_changed` und
`current_humidity_changed` bei jeder Änderung des Werts aus. Fehlt ein Wert plötzlich oder kommt
er wieder, zählt das nicht als Änderung. Ein Sensor, der ausfällt, löst also nichts aus,
und ein Thermostat, das aus `unavailable` zurückkommt, auch nicht.

Mit einem Schwellenwert lösen sie aus, wenn der Wert ihn kreuzt, und nicht bei jeder Änderung:
`current_temperature_changed` mit `above: 22` löst aus, wenn der Raum
von höchstens 22 °C auf mehr als 22 °C steigt, und erst dann wieder, wenn die
Temperatur auf 22 °C oder weniger gefallen und erneut gestiegen ist. Dasselbe
gilt für `humidity_high`, `battery_low`, `device_error` und
`target_temp_reached`. Solange das Thermostat `unavailable` ist, werden diese Auslöser
zurückgesetzt. Sie lösen deshalb aus, wenn es zurückkommt und der Wert jenseits der Schwelle liegt. Die
Auslöser, die auf einen Zustandswechsel achten, `heating_active`, `heating_stopped`,
`window_opened`, `window_closed` und `hvac_mode_changed`, lösen nicht aus, wenn das
Thermostat aus `unavailable` zurückkommt.

`humidity_high` und `current_humidity_changed` erscheinen nur bei einem Thermostat,
für das ein Luftfeuchtigkeitssensor konfiguriert ist.

Du kannst diese Auslöser auch direkt in eigenen Automationen verwenden, über
**Automationseditor → Auslöser hinzufügen → Gerät**. Wähle dein
Better-Thermostat-Gerät und dann den gewünschten Auslösertyp aus der Liste.

Ein Geräteauslöser überwacht ein Thermostat. Willst du mit einer Automation einen ganzen Bereich,
eine Etage oder ein Label überwachen, nutze stattdessen die Auslöser unter
[Auslöser](/de/setup/actions-and-conditions/#triggers).

### Parameter der Auslöser

Jeder Auslöser hat diese Schlüssel:

| Schlüssel | Pflicht | Wert |
|---|---|---|
| `trigger` | ja | `device` |
| `domain` | ja | `better_thermostat` |
| `device_id` | ja | Das Better-Thermostat-Gerät |
| `type` | ja | Einer der Auslösertypen von oben |
| `entity_id` | nein | Die Climate-Entität von Better Thermostat. Ohne sie überwacht der Auslöser die Climate-Entität des Geräts. |

Dazu hat jeder Typ seine eigenen Felder:

| Auslösertyp | Feld | Pflicht | Wert | Standard |
|---|---|---|---|---|
| `heating_active`, `heating_stopped`, `window_opened`, `window_closed`, `device_error`, `target_temp_reached` | `for` | nein | Dauer | keiner |
| `humidity_high` | `above` | nein | Luftfeuchtigkeit in % | `60` |
| | `for` | nein | Dauer | keiner |
| `battery_low` | `below` | nein | Batteriestand in % | `20` |
| | `for` | nein | Dauer | keiner |
| `hvac_mode_changed` | `to` | ja | Ein HVAC-Modus des Thermostats: `heat` oder `off`, mit einem Klimagerät `heat_cool` oder `off` | keiner |
| | `for` | nein | Dauer | keiner |
| `current_temperature_changed` | `above`, `below` | nein | Temperatur in der Einheit von Home Assistant | keiner |
| | `for` | nein | Dauer | keiner |
| `current_humidity_changed` | `above`, `below` | nein | Luftfeuchtigkeit in % | keiner |
| | `for` | nein | Dauer | keiner |

Mit `for` löst der Auslöser erst aus, wenn der neue Zustand so lange angehalten hat. Das Feld ist
ein Mapping aus `days`, `hours`, `minutes`, `seconds` oder `milliseconds`, zum Beispiel
`for: {minutes: 5}`. Home Assistant weist eine Automation ab, die `for` als
Zeichenkette wie `"00:05:00"` angibt oder ein Feld setzt, das der Auslöser nicht hat, etwa
`from` bei `hvac_mode_changed`.

Ein Auslöser, dem sein Pflichtfeld fehlt, löst nicht aus. `hvac_mode_changed`
ohne `to` schreibt den Fehler „names no mode to watch for“ ins Protokoll, die anderen
Auslöser der Automation funktionieren weiter.

Eine vollständige Automation mit einem klassischen Auslöser:

```yaml
alias: Wohnzimmer ausgeschaltet
triggers:
  - trigger: device
    domain: better_thermostat
    device_id: 0123456789abcdef0123456789abcdef
    entity_id: climate.living_room
    type: hvac_mode_changed
    to: "off"
    for:
      minutes: 10
actions:
  - action: notify.notify
    data:
      message: Das Thermostat im Wohnzimmer ist seit 10 Minuten aus.
```

Setze `"off"` in Anführungszeichen: Ohne sie liest YAML es als `false`.

---

## Einen eigenen Blueprint schreiben

Die auslöserbasierten Blueprints folgen alle demselben Muster:

```yaml
triggers:
  - trigger: device
    domain: better_thermostat
    device_id: !input thermostat_device
    type: heating_active        # durch einen beliebigen Auslösertyp aus der Tabelle oben ersetzen
```

Die Auslöser mit Schwellenwert nehmen zusätzlich ihre Felder aus
[Parameter der Auslöser](#trigger-parameters) an: `humidity_high` nimmt `above:`,
`battery_low` nimmt `below:`, und beide nehmen auf Wunsch eine Dauer mit `for:`, zum
Beispiel:

```yaml
triggers:
  - trigger: device
    domain: better_thermostat
    device_id: !input thermostat_device
    type: humidity_high
    above: 65
    for:
      minutes: 5
```

Eine vollständige Anleitung zum Schreiben von Blueprints findest du in der
[Blueprint-Dokumentation von Home Assistant](https://www.home-assistant.io/docs/blueprint/).
