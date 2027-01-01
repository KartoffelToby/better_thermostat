---
englishVersion: "2acec605827f"
title: Kalibrierungsversatz an seiner Grenze
description: Was die Reparaturmeldung „der Kalibrierungsversatz bleibt an seiner Grenze“ bedeutet und wie du das Problem behebst.
slug: de/faq/calibration-offset-at-limit
---

Better Thermostat zeigt diese Reparaturmeldung für ein Heizkörperthermostat (TRV) mit
dem Kalibrierungstyp *Versatzbasiert*. Sie erscheint, wenn der Kalibrierungsversatz
(Offset) an der Grenze des Bereichs stehen bleibt, den das TRV annimmt, und trotzdem
nicht ausreicht. Ein Beispiel ist ein Versatz von 12,7 bei einem TRV, dessen Versatz von
-12,7 bis 12,7 reicht. Die Meldung nennt das TRV.

## Wann sie erscheint

Die Kalibrierung vom Typ Versatzbasiert nimmt in jedem Regelzyklus den Abstand zwischen
der Raumtemperatur und der eigenen Messung des TRV und addiert ihn zu dem Versatz, den
das TRV hält. Wendet ein TRV den Versatz an, bewegt sich seine Messung mit, der Abstand
schließt sich, und der Versatz pendelt sich ein. Wendet ein TRV ihn nicht an, meldet es
weiter denselben Messwert. Jeder Zyklus addiert dann denselben Abstand erneut, und der
Versatz steigt, bis der Bereich des TRV ihn stoppt.

Ein Versatz kann die Grenze auch erreichen, ohne dass etwas nicht stimmt. Das passiert
eine Zeit lang, wenn ein kalter Raum aufheizt. Manche Kalibrierungsmodi und der
Überhitzungsschutz stellen ihn auch absichtlich auf eine Grenze, um das Ventil zu
öffnen oder zu schließen. In diesen Fällen enthält die Messung des TRV den Versatz, und
der Abstand zum Raum verlangt keine Korrektur über den Bereich hinaus.

Die Meldung erscheint nur, wenn eine Stunde lang zwei Dinge zutreffen. In jedem
Regelzyklus liegen der Versatz, den Better Thermostat verlangt, und der Versatz, den das
TRV meldet, beide höchstens einen Versatzschritt von derselben Grenze entfernt. Und in
mindestens der Hälfte dieser Zyklen verlangt der Abstand zwischen Raumtemperatur und
TRV-Messung einen Versatz, der mehr als einen Schritt über diese Grenze hinausgeht. Ein
Zyklus, in dem der Raum etwa so warm ist wie die Messung des TRV, verlangt ungefähr die
Grenze selbst. Er lässt die Stunde weiterlaufen, zählt aber nicht zu dieser Hälfte.

Ein Zyklus, der einen Versatz mehr als einen Schritt innerhalb des Bereichs verlangt,
lässt die Stunde von vorn beginnen. Das gilt auch für einen Zyklus, der den Versatz
nicht beobachtet, zum Beispiel während der Raum aus ist, während das TRV nicht
erreichbar oder freigegeben ist oder während seine Versatz-Entität nichts meldet. Auch
ein Neustart von Home Assistant lässt sie von vorn beginnen.

Wegen dieser Meldung ändert Better Thermostat nichts an dem, was es schreibt. Es
kalibriert den Versatz weiter wie bisher.

## Häufige Ursachen

- Das TRV nimmt den Versatz an, wendet ihn aber nicht an, sodass sich seine Messung nie
  bewegt. Einige Matter-Thermostate verhalten sich so.
- Das TRV wendet Versätze nur in einem engeren Bereich an als dem, den es an Home
  Assistant meldet, und ignoriert größere.
- Die eigene Messung des TRV liegt weiter von der Raumtemperatur entfernt, als sein
  Versatzbereich reicht, zum Beispiel weil es in einer Nische direkt über dem Heizkörper
  sitzt.

## So behebst du es

Stelle das TRV auf den Kalibrierungstyp ***Zieltemperaturbasiert*** um:
Öffne Einstellungen → Geräte & Dienste → Better Thermostat, wähle bei diesem Thermostat
**Konfigurieren** und ändere den Kalibrierungstyp des TRV. Die Kalibrierung vom Typ
Zieltemperaturbasiert passt die Solltemperatur an, die an das TRV geht, und hängt nicht
vom Versatz ab.

## Wann sie verschwindet

Die Meldung verschwindet von selbst, sobald ein Regelzyklus den Versatz abseits der
Grenze vorfindet oder feststellt, dass der Abstand einen Versatz mehr als einen Schritt
innerhalb des Bereichs verlangt. Solange der Raum aus ist, prüft kein Zyklus den Versatz,
und die Meldung bleibt. Sie verschwindet auch, wenn das TRV nicht mehr vom Typ
Versatzbasiert kalibriert wird, sowie bei jedem Neustart von Home Assistant und jedem
Neuladen des Thermostats. Wendet das TRV seinen Versatz dann immer noch nicht an, kommt
sie eine Stunde später wieder.
