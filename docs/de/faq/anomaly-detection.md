---
englishVersion: "5706a1694445"
title: Heizungsstörungen & Anomalie-Erkennung
description: Wie Better Thermostat Heizungsstörungen und Anomalien ohne zusätzliche Sensoren erkennt und was die Reparaturmeldungen dazu bedeuten.
slug: de/faq/anomaly-detection
---

Better Thermostat kann beobachten, ob sich die Raumtemperatur so entwickelt, wie
es beim Heizen und Abkühlen zu erwarten ist. So erkennt es Heizungsstörungen und
Auffälligkeiten im Raum ohne zusätzliche Sensoren.

## Schalter zum Konfigurieren

- **Anomalie-Erkennung**: schaltet für das Thermostat ein, dass Störungen und
  Anomalien ohne eigene Sensoren erkannt werden. Bei einem neuen Thermostat ist
  der Schalter an, ebenso nach dem Update von einer Version, die ihn noch nicht
  hatte. Hast du ihn ausgeschaltet, bleibt er aus. Schalte ihn aus, um die
  Reparaturmeldungen und Befunde eines Raums abzustellen. Ist er an, erscheinen
  bestätigte Störungen im Attribut `anomalies` der Climate-Entität und an den
  unten beschriebenen Binärsensoren. Sie halten außerdem das Lernen des
  thermischen Modells an, damit Daten aus einer Störung die gelernten Werte nicht
  verfälschen, und lösen bei Hardwarefehlern Reparaturmeldungen in Home Assistant
  aus.
- **Heizstopp bei vermutetem offenen Fenster**: Sind **Anomalie-Erkennung** und
  **Heizstopp bei vermutetem offenen Fenster** beide an, pausiert ein bestätigter
  schneller Wärmeverlust (`unexpected_rapid_loss`) das Heizen vorübergehend als
  `suspected_window`, und zwar bis zu 60 Minuten lang oder bis die Raumtemperatur
  nicht mehr fällt.

## Sensoren

Drei Anomalien haben einen Binärsensor am Gerät: **Vermutetes offenes Fenster**,
**Keine Heizwirkung** und **Ventil klemmt offen**. Ein Sensor ist an, solange
seine Anomalie gemeldet wird. Eine Automation kann also darauf reagieren.

Der Sensor **Anhaltender Wärmeverlust** zeigt die vierte Anomalie als Zustand
`detected`. Solange er nichts meldet, sagt er, warum: Der Detektor überwacht den
Raum, er pausiert, oder er liest einen Verlust, der nicht zählt, weil der Raum
über seinem Soll liegt. Den Sensor gibt es nur, solange mindestens ein
Heizkörperthermostat (TRV) des Geräts den Kalibrierungsmodus MPC v2 nutzt. Nur
dessen Beobachter kann einen solchen Verlust erkennen; in einem anderen Raum würde
der Sensor nie etwas melden.

Der Sensor **Wärmeversorgung** sagt, ob die Heizkörper Wärme bekommen: `normal`,
`night_setback`, solange der ganze Raum während der gelernten Nachtabsenkung oder
bis zu 60 Minuten davor oder danach keine Wärme bekommt, oder `failure`, solange
er außerhalb dieser Zeiten keine Wärme bekommt. Die Attribute
`setback_start` und `setback_end` enthalten die gelernte Nachtabsenkung als
Ortszeit im Format `HH:MM`. Diesen Sensor gibt es an jedem Gerät.

Alle fünf stehen auf der Karte **Sensoren** des Geräts. Ist die
**Anomalie-Erkennung** aus, sind sie nicht verfügbar.

### Wenn der Heizkessel eine Nachtabsenkung hat

Ein Heizkessel oder eine Wärmepumpe mit Nachtabsenkung liefert jede Nacht in
denselben Stunden keine Wärme. Das ist keine Störung, deshalb gibt es dafür keine
Reparaturmeldung. Hat der ganze Raum in zwei Nächten hintereinander in denselben
Stunden keine Wärme bekommen, lernt Better Thermostat diese Stunden, und der Sensor
**Wärmeversorgung** zeigt sie an. Eine Automation kann auf seinen Zustand
`night_setback` reagieren.
[Wärmeversorgung](/de/setup/entities/#heat-supply) beschreibt, wie die Stunden
gelernt, erweitert und wieder vergessen werden.

Ist die Nachtabsenkung gewollt, kannst du die Solltemperatur des Raums für diese
Stunden senken. Ist sie nicht gewollt, ändere den Zeitplan des Heizkessels oder der
Wärmepumpe.

### Wann „Anhaltender Wärmeverlust“ beginnt, bestehen bleibt und pausiert

- **Beginn.** Der Detektor vermutet einen Verlust, wenn der Beobachter von MPC v2
  liest, dass Wärme den Raum verlässt, und zwar mindestens 0,007 K/min unter dem,
  was der Raum üblicherweise zeigt, und wenn zugleich eine von zwei Signaturen
  zutrifft. Außerdem darf der Raum höchstens 0,1 K über seinem Soll liegen und
  sich nicht vor Kurzem aufgeheizt haben. Der Sensor zeigt dann `checking`. Halten
  diese Anzeichen 10 Minuten an, zeigt er `detected`.
- **Die passive Rate.** So schnell kühlt der Raum ohne Wärme ab. Better
  Thermostat lernt sie in den Stunden, in denen der Raum nicht geheizt wird. Ist
  eine Zeitkonstante gelernt, ist die passive Rate die Differenz zwischen Raum-
  und Außentemperatur geteilt durch diese Zeitkonstante. Better Thermostat
  übernimmt keine Messung über 2000 Minuten. Eine Zeitkonstante ab 1700 Minuten
  sagt deshalb nur, dass der Raum nicht schneller abkühlt als so berechnet. Für
  einen solchen Raum gilt der langsamere von zwei Werten: dieser oder die gelernte
  Wärmeverlustrate. Zwischen 1250 und 1700 Minuten geht die passive Rate fließend
  vom einen in den anderen über. Die Wärmeverlustrate gilt auch allein, solange
  keine Zeitkonstante gelernt oder keine Außentemperatur bekannt ist. Sie beginnt
  bei 0,01 K/min und nähert sich dem Raum mit jeder Heizpause um ein Zehntel. In
  einem Raum, der seine Wärme gut hält, ist sie daher in den ersten Wochen zu
  schnell.
- **Was der Raum üblicherweise zeigt.** Während ein Raum heizt, liest der
  Beobachter den Fehler seines Heizkörpermodells als Störgröße. In einem gemessenen
  Raum mit zwei TRVs waren das etwa -0,03 K/min je voll geöffnetem Ventil. Better
  Thermostat lernt dieses Heizdefizit und vergleicht den Wert des Beobachters mit
  der Heizreferenz: dem üblichen Niveau plus dem Heizdefizit mal der
  Ventilöffnung. Es zählt die Öffnung, die in den Minuten bestand, die der Wert
  beschreibt, nicht die Öffnung, die zusammen mit ihm angefordert wurde. Bei
  geschlossenem Ventil ist die Heizreferenz das übliche Niveau.
- **Signatur 1: Der Raum kühlt schneller ab als erwartet.** Der Raum ist in den
  letzten 60 bis 90 Minuten um mehr als 0,0035 K/min schneller abgekühlt als
  erwartet. Solange die Heizkörper kalt sind, sollte der Raum mit seiner passiven
  Rate abkühlen. Solange ein Heizkörper Wärme abgibt, sollte der Raum seine
  Temperatur halten. Ein Heizkörper gibt Wärme ab, wenn die Temperatur an seinem
  TRV um mehr als 0,02 K/min steigt oder mehr als 3 K über der des Raums liegt.
  Diese Signatur findet einen Verlust, den die Heizung nicht ausgleichen kann.
- **Signatur 2: Die Heizung gleicht einen Verlust aus.** Das Ventil ist offen, die
  Heizreferenz ist gelernt, der Raum liegt nicht über seinem Soll, und einer von
  zwei Werten aus den letzten 60 bis 90 Minuten zeigt, dass der Raum Wärme
  bekommt. Entweder wird der Raum gehalten: Er ist höchstens um einen
  Sensorschritt von 0,1 K gefallen (seine Steigung beträgt mindestens
  -0,002 K/min). Oder er fällt um mindestens 0,005 K/min langsamer als mit seiner
  passiven Rate. So zeigt sich eine offene Tür oder ein offenes Fenster, das die
  Heizung ausgleicht. Ein solcher Verlust verfälscht, was der Regler lernt.
  Deshalb wird auch er gefunden und hält das Lernen an.
- **Nach einer Änderung des Solls.** Die Steigung von Signatur 2 betrachtet nur
  die Zeit seit der letzten Änderung des Solls. In den ersten 60 Minuten ist sie
  unbekannt. Ein Raum, der auf seinem alten Soll gehalten wurde, sagt nichts
  darüber, wie die Heizung das neue hält, und der Beobachter liest Wärme, die noch
  nicht angekommen ist, als Verlust.
- **Lernphase.** Das Heizdefizit gilt nach 6 Stunden mit Heizschritten als gelernt. Bis
  dahin ist Signatur 2 aus, und der Wert des Beobachters wird nur mit dem üblichen
  Niveau verglichen. In dieser Phase fließt jeder Heizschritt in das Heizdefizit ein,
  auch während ein Verlust gefunden ist. Danach lernt Better Thermostat es nur noch
  weiter, solange der Sensor `monitoring` zeigt, die Heizkörper ihre Wärme halten und
  das Lernen nicht pausiert ist. Das Heizdefizit ändert sich dann je Stunde Heizen um
  höchstens 0,01 K/min je voll geöffnetem Ventil. Ein Heizkörper, der 1 K oder mehr
  unter seinem höchsten Wert der letzten Stunde liegt, hält seine Wärme nicht, auch
  nicht zwischen zwei Starts des Brenners. So wird eine Tür, die nach der Lernphase
  aufgeht, gefunden, bevor das Heizdefizit sie aufnehmen kann. In beiden Phasen bleibt
  das Heizdefizit unverändert, solange ein Kontakt offen ist, solange sich der Raum
  [davon erholt](/de/setup/pause-learning/#after-airing-the-room) oder solange **Keine
  Heizwirkung**, ein schneller Verlust oder **Ventil klemmt offen** infrage kommt. Das
  Sensorattribut `heating_reference` zeigt `learning` oder `learned`. Das Heizdefizit
  übersteht einen Neustart. In der ersten Stunde danach zeigt der Sensor `paused`, und
  das Heizdefizit bewegt sich nicht.
- **Bei offenem Ventil muss Wärme ankommen.** Öffnet das Ventil und der Heizkessel
  liefert nichts, etwa zu Beginn einer Nachtabsenkung, liest der Beobachter die
  fehlende Wärme als Verlust. Bei offenem Ventil löst deshalb keine der beiden
  Signaturen einen Verlust aus, solange nicht eines dieser Zeichen Wärme anzeigt:
  - Ein TRV erwärmt sich um mehr als 0,02 K/min,
  - ein TRV liegt mehr als 3 K über dem Raum,
  - der Raum fiel in den letzten 60 bis 90 Minuten um mindestens 0,005 K/min
    langsamer als mit seiner passiven Rate.

  Die letzten beiden Zeichen können auch von Wärme kommen, die der Heizkörper
  gespeichert hat, bevor die Versorgung ausfiel. Das zweite zählt nicht für ein
  TRV, dessen Heizkörper abgekühlt ist. Das dritte zählt nicht, wenn alle TRVs
  einen solchen Heizkörper messen. Ein Heizkörper ist abgekühlt, wenn sein TRV 1 K
  oder mehr unter dem höchsten Wert der letzten Stunde liegt. Ein taktender Brenner
  bewirkt das auch an einem heißen Heizkörper. Darum gilt ein TRV als heiß, wenn es
  noch mindestens 6 K über dem Raum liegt und weniger als 40 % seines Abstands zum
  Raum verloren hat. Die Regel verhindert nur einen neuen Verlust: Ein gefundener
  endet so, wie es unter „Bestehen bleiben“ und „Pause“ steht. Bei geschlossenem
  Ventil, oder solange seine Öffnung noch nicht bekannt ist, gilt die Regel nicht.
- **Ein Ausfall, eine Pause.** Der Sensor zeigt `paused`, sobald diese Regel einen
  Verlust zurückhält, der sonst zählen würde. Er bleibt dann auf `paused`, bis das
  Ventil schließt oder bis 10 Minuten lang Wärme angekommen ist. Weil vorher Wärme
  gefehlt hat, zählt das dritte Zeichen in dieser Zeit nur neben einem TRV, das
  mindestens 0,5 K über dem Raum misst. Solange der Detektor keinen Verlust liest,
  zeigt der Sensor `monitoring`, auch in den Minuten, in denen das Ventil schon
  offen und der Heizkörper noch nicht warm ist.
- **Ein Raum, der wärmer geworden ist, braucht kein TRV als Beleg.** Ein
  Wandthermostat misst den Raum, und manche TRVs messen weniger als der Raum hat.
  Neben ihnen endet die Pause, sobald der Raum in den letzten 60 bis 90 Minuten um
  mindestens 0,003 K/min gestiegen ist, also um etwa 0,3 K, und gerade nicht fällt.
  Nach einem Aufheizen ist das etwa 70 Minuten nach dem Anheben des Solls der Fall.
  Dieses Zeichen zählt nicht, solange alle TRVs einen abgekühlten Heizkörper
  messen: Der Anstieg ist dann älter als der Ausfall.
- **Was diese Regel kostet.** Am meisten kostet sie neben einem TRV, das von seinem
  Heizkörper wenig zeigt:
  - *Ein TRV, das seinen heißen Heizkörper mit weniger als 3 K über dem Raum misst,
    in einem Raum, der von selbst langsamer als 0,005 K/min abkühlt.* Sobald der
    Raum gehalten wird, kann nichts mehr die Wärme belegen. Ein Verlust bei offenem
    Ventil wird dort nicht gefunden, und der Sensor zeigt `paused`, bis das Ventil
    schließt oder der Raum wärmer wird. Ein Verlust bei geschlossenem Ventil wird
    weiterhin gefunden.
  - *Ein TRV, das den Raum misst oder höchstens etwa 1 K darüber, wie bei
    Fußbodenheizung und Wandthermostat.* Fällt die Versorgung in einem Raum aus,
    der gehalten wurde, zeigt das zunächst nichts an. Im Benchmark standen die
    meisten dieser Ausfälle 6 bis 56 Minuten lang auf `detected`, bis **Keine
    Heizwirkung** die Versorgung verdächtigte. Neben einem TRV, das mehr von seinem
    Heizkörper zeigt, kam das bei keinem Ausfall vor.
  - *Fußbodenheizung mit einem solchen TRV.* Der Raum fällt um 0,5 K, bevor der
    Boden eine offene Tür ausgleicht. Neben einem TRV, das keine Wärme zeigt, sieht
    das wie eine fehlende Wärmeversorgung aus. Im Benchmark löste dort jede offene
    Tür nach 2 bis 5 Stunden **Keine Heizwirkung** aus, und keine wurde als Verlust
    gefunden.
  - *Wechselnde Sollwerte.* Eine Tür, die kurz nach einem Aufheizen aufgeht, wird
    unter Umständen später oder gar nicht gefunden.
  - *Eine Versorgung in Schüben.* Ein TRV, das weniger als 6 K über dem Raum liegt,
    liest jede Pause des Brenners als abgekühlten Heizkörper. Eine Tür wird dort
    unter Umständen später oder ein zweites Mal gefunden.
- **Warum eine Stunde.** Viele Raumsensoren melden in Schritten von 0,1 K, und
  solange der Raum langsam abkühlt, liegt bis zu eine Stunde dazwischen. Über
  wenige Minuten betrachtet wirkt ein solcher Raum zwischen zwei Schritten
  konstant und bei jedem Schritt steil. Über eine Stunde mitteln sich die Schritte
  heraus. Ein einzelner Schritt verdeckt dann weder ein stetiges Fallen, noch
  täuscht er eines vor.
- **Bestehen bleiben.** Ein gefundener Verlust bleibt `detected`, solange der Wert
  des Beobachters und eine der beiden Signaturen übereinstimmen. Bringt ein offenes
  Ventil keine gleichmäßige Wärme, etwa zwischen zwei Starts des Brenners, bleibt
  er bis hinunter zu 0,004 K/min unter dem üblichen Wert bestehen: Das Ventil
  öffnet dann weiter, und das verschiebt den üblichen Wert. Bei gleichmäßiger Wärme
  endet er unterhalb der 0,007 K/min, mit denen er begonnen hat. Auch eine Änderung
  des Solls beendet ihn nicht, obwohl die Steigung von Signatur 2 dann unbekannt
  ist. Stimmen beide nicht mehr überein, erlischt der Verlust nach 90 Minuten ohne
  Anzeichen: Das Abkühlen des Raums wird über bis zu 90 Minuten gemessen, früher
  lässt sich also nicht sagen, dass ein Verlust vorbei ist. Ein Raum, der weiter
  schneller fällt als erwartet, bleibt `detected`, ebenso ein gehaltener Raum,
  solange die Heizung den Verlust ausgleicht. Ein solcher Verlust ergibt ein
  einziges `detected`.
- **Nachdem die Tür geschlossen ist.** Ein gefundener Verlust hält das Lernen an,
  und der Regler MPC v2 hält dann auch die Störgröße seines Beobachters fest: Sie
  zeigt noch die Tür. Die Wärme, die die Tür ausgeglichen hat, hebt den Raum über
  sein Soll, und ein Raum über seinem Soll ist kein Verlust, den die Heizung
  ausgleicht. Deshalb dauern `detected` und der Lernstopp nach dem Schließen einer
  Tür mindestens 90 Minuten. Im Benchmark-Raum war der Verlust 4 Stunden nach dem
  Schließen der Tür erloschen.
- **Wann eine geschlossene Tür länger als gefunden gilt.** Nach einer Tür mit kleinem
  Verlust kann der Raum stundenlang auf oder knapp unter seinem Soll liegen, und nichts
  zeigt dann, dass die Tür geschlossen ist. In einem Raum, der so langsam abkühlt wie
  der langsamste gemessene, blieb eine Tür mit einem Verlust von 0,01 K/min, die 6
  Stunden offen war, nach dem Schließen meist noch 8 bis 20 Stunden lang `detected`. Bei
  einem größeren Verlust kann dort dasselbe passieren. So lange ist das Lernen
  angehalten, aber höchstens 24 Stunden ab dem ersten `detected`. Ein Soll, das sich
  ständig ändert, hat in jedem Raum dieselbe Wirkung: Bei einer Änderung alle 45 Minuten
  kann eine geschlossene Tür `detected` bleiben, bis das Soll zur Ruhe kommt.
- **Kein gemessenes Abkühlen, kein Verlust.** Der Detektor meldet keinen neuen
  Verlust in einem Raum, den Better Thermostat noch keine volle Stunde gemessen
  hat, etwa in der ersten Stunde nach einem Start oder nachdem ein Fenster
  geschlossen wurde. Der Sensor zeigt dann `paused`. Er behauptet also nicht, einen
  Raum zu überwachen, den er nicht beurteilen kann.
- **Ein offenes Ventil in einem Raum, der mit seiner passiven Rate fällt, ist kein
  Verlust.** Der Raum wird nicht gehalten und kühlt nicht schneller ab als ohne
  Wärme, also trifft keine Signatur zu. Für eine fehlende Wärmeversorgung ist
  **Keine Heizwirkung** zuständig.
- **Die erste Stunde nach dem Öffnen der Tür.** Der Raum sackt ab, während das
  Ventil weiter öffnet, und erholt sich dann. In einem Raum mit einer passiven Rate
  ab 0,005 K/min trifft Signatur 2 schon während des Absackens zu, wenn es langsam
  genug ist. In einem Raum, der von selbst langsamer abkühlt, belegt ein langsames
  Fallen keine Wärme: Dort trifft Signatur 2 zu, sobald der Raum um höchstens einen
  Sensorschritt fällt.
- **Pause.** Der Detektor beurteilt den Raum nicht, solange der Detektor für **Keine
  Heizwirkung** eine fehlende Wärmeversorgung vermutet, eine gefunden hat oder darauf
  wartet, dass die Wärme zurückkommt. Ein Heizkörper ohne Wärme, etwa während einer
  Nachtabsenkung des Heizkessels, ist kein Verlust des Raums. Der Sensor zeigt `paused`,
  ein vermuteter Verlust wird verworfen, und ein gefundener erlischt. Die Pause richtet
  sich nach jenem Detektor, deshalb schaltet ein einzelner TRV-Wert sie nicht an und
  aus. Ein bloßer Verdacht pausiert den Detektor nicht, solange der Raum selbst zeigt,
  dass er Wärme bekommt: Er fällt um mindestens 0,005 K/min langsamer als mit seiner
  passiven Rate, oder um mindestens 0,0025 K/min, sobald ein Verlust gefunden ist. Auch
  ein Raum, der sich auf ein neues Soll aufheizt, zeigt es, neben einem TRV, das
  mindestens 0,5 K über dem Raum misst. Ein TRV, das seinen heißen Heizkörper als
  lauwarm misst, löst einen solchen Verdacht aus. Ein Verdacht, der den Detektor doch
  pausiert, zählt als die eine Pause je Ausfall von oben. Jener Detektor setzt voraus,
  dass der Raum mindestens 0,5 K unter seinem Soll liegt. Darüber ist zu erwarten, dass
  ein Raum mit kalten Heizkörpern mit seiner passiven Rate abkühlt, und das ist kein
  Verlust.

### Wann „Zusätzliche Wärmequelle“ beginnt und endet

Der Sensor **Zusätzliche Wärmequelle** ist keine Anomalie und pausiert nichts. Er
liest denselben Beobachter und das Abkühlen des Raums, während der Heizkörper ruht.
Der Heizkörper ruht ab 90 Minuten, nachdem das Ventil geschlossen hat. Erst ab dann
wird das Abkühlen gemessen. Eine Quelle kann also frühestens 150 Minuten nach dem
Schließen des Ventils beginnen:

- **Beginn.** Der Beobachter liest mindestens 0,005 K/min mehr Wärme, als der Raum
  üblicherweise gewinnt, geglättet über etwa eine Stunde. Zudem ist der Raum in den
  letzten 60 bis 90 Minuten um mindestens 0,0015 K/min gestiegen, und seine Steigung lag
  mindestens 0,0055 K/min über seiner passiven Rate.
- **Ende.** Der Gewinn fällt unter 0,002 K/min. Oder der Raum fällt wieder:
  schneller als das 0,3-Fache seiner passiven Rate oder mit weniger als
  0,003 K/min zwischen seiner Steigung und seiner passiven Rate.
- **Stark.** Der Gewinn beträgt mindestens 0,015 K/min, und der Raum erwärmt sich so
  schnell, wie er sonst abkühlen würde, und seine Steigung liegt mindestens 0,0135 K/min
  über seiner passiven Rate. Die Quelle ist wieder schwach, sobald der Gewinn unter
  0,010 K/min fällt, der Raum sich mit weniger als der Hälfte dieses Tempos erwärmt oder
  seine Steigung weniger als 0,0095 K/min über seiner passiven Rate liegt.
- **Warum der Raum steigen muss.** Noch Stunden nach Beginn der Nacht geben die
  Wände Wärme zurück, und ein Raum fällt dann langsamer als mit der passiven Rate,
  die aus seinen gesamten Heizpausen gelernt ist. In einem Raum, der schnell
  abkühlt, ist schon das mehr als eine schwache Quelle. Und ein Raum, der langsam
  abkühlt, steht zwischen zwei Schritten seines Sensors still.
- **In den ersten Wochen.** Für einen Raum, der seine Wärme gut hält, ist die passive
  Rate anfangs zu schnell. Bis sie aus den Heizpausen gelernt ist, kann der Sensor in
  einem solchen Raum stundenlang `weak` zeigen, ohne dass es eine Quelle gibt.
- **Warum der Raum die Quelle bestätigen muss.** Das übliche Niveau wird auch gelernt,
  während der Raum heizt, und liegt dann für einen ruhenden Raum zu niedrig. Für sich
  genommen würde der Beobachter in einem Raum, der nur abkühlt, stundenlang eine Quelle
  melden.
- **Die letzte Wärme des Heizkörpers selbst.** Ein Heizkörper wärmt den Raum noch
  eine Stunde oder länger, nachdem sein Ventil geschlossen hat. In einem gemessenen
  Raum stieg die Temperatur in dieser Zeit um 0,4 K. Ein Zeitfenster, das so weit
  zurückreicht, würde nach jedem Heizzyklus eine Quelle zeigen.
- **Unbekanntes Abkühlen.** In der ersten Stunde der Ruhe, in der ersten Stunde
  nach einem Start, solange ein Fenster oder eine Tür offen ist und in der Stunde
  nach dem Schließen beginnt keine Quelle. Das Attribut `reading` des Sensors ist
  dann `held`.

### Welche Verluste „Anhaltender Wärmeverlust“ findet

Im Benchmark-Raum mit geschlossenem Regelkreis und einem Raumsensor in Schritten von 0,1
K wird eine Tür, die die Heizung ausgleicht und die nach der Lernphase aufgeht, genau
einmal gefunden, und zwar innerhalb von 3 Stunden, bei jedem Verlust von 0,008 bis 0,03
K/min. Das gilt für 8 zufällige Verläufe des Sensorrauschens und zwei Positionen des
TRV-Sensors. Vom ersten `detected` bis zum Schließen der Tür ist das Lernen mindestens
90 % der Zeit angehalten. Nach einem Neustart von Home Assistant wird die offene Tür
innerhalb von 2 Stunden erneut gefunden und bleibt es.

Der Detektor ist so ausgelegt, dass er Folgendes nicht findet:

- **Eine Tür, die in der Lernphase aufgeht**, also in den ersten 6 Stunden Heizen nach
  dem Einschalten der Anomalie-Erkennung: Better Thermostat lernt die Tür dann über das
  Heizdefizit als üblichen Wert des Raums.
- **Eine Tür, die aufgeht, während der Raum aufheizt**, bis der Raum nicht mehr als
  0,3 K über seinem Mittel der letzten Stunden liegt und nicht mehr schneller als
  0,005 K/min steigt.
- **Einen Verlust unter 0,007 K/min.**
- **Einen Verlust bei offenem Ventil in einem Raum, der keine Wärme zeigt**, siehe
  „Was diese Regel kostet“ weiter oben.

In einem bekannten Fall kann der Detektor einen Verlust melden, den es nicht gibt:
in einem Raum, der sehr langsam abkühlt, in den Stunden, nachdem sein Soll um 0,3
bis 1 K angehoben wurde. Seine Wände nehmen dann Wärme auf, und der Beobachter liest
das wie eine offen stehende Tür. Im langsamsten Benchmark-Raum führten die meisten
solcher Schritte für einige Stunden zu `detected`, in den beiden schnelleren Räumen
kein einziger.

[Entitäten](/de/setup/entities/#anomalies) beschreibt die Binärsensoren und ihre
Attribute, [Anhaltender Wärmeverlust](/de/setup/entities/#sustained-heat-loss)
jeden Zustand des Sensors.

## Reparaturmeldungen

Jede Reparaturmeldung nennt den Schalter **Anomalie-Erkennung** ihres Raums. Schalte
ihn aus, um die Reparaturmeldungen dieses Raums abzustellen.

### Ausfall der Wärmeversorgung (`heating_supply_failure`)

Alle Heizkörperthermostate im Raum fordern seit längerer Zeit stark Wärme an,
während der Raum deutlich unter der Solltemperatur bleibt und sich nicht erwärmt.
Ein Raum erwärmt sich nicht, solange er um höchstens 0,0015 K/min steigt. Ist der
Ausfall einmal vermutet, bleibt die Vermutung bis 0,005 K/min bestehen, denn ein
einzelner Schritt des Raumsensors von 0,1 K sieht einige Minuten lang nach einem
Raum aus, der wärmer wird.

Während einer gelernten Nachtabsenkung sowie in den 60 Minuten vor ihrem Beginn und
den 60 Minuten nach ihrem Ende erscheint die Meldung nicht, wenn die Zeit ohne Wärme
in dieser Spanne begonnen hat. Ein Heizkessel, der ein paar Minuten früher abschaltet,
gilt also nicht als Ausfall. Dauert der Ausfall länger als diese Spanne, wird er
gemeldet. Ein Ausfall, der nachts beginnt, wird also am Morgen gefunden. Ein Ausfall,
der früher begonnen hat, zum Beispiel am Abend, bleibt auch während der
Nachtabsenkung ein Ausfall. Der Sensor **Keine Heizwirkung** ist in beiden Fällen an.

**Was du prüfen solltest:**
- Sind der zentrale Heizkessel, die Wärmepumpe oder die Umwälzpumpe eingeschaltet,
  und liefern sie warmes Wasser?
- Zeigt der Wärmeerzeuger Fehlercodes für die ganze Anlage oder zu niedrigen
  Wasserdruck?

### Heizkörperthermostat gibt keine Wärme ab (`trv_no_heat_response`)

In einem Raum mit mehreren TRVs fordert ein einzelnes Heizkörperthermostat seit
längerer Zeit Wärme an, ohne dass welche ankommt, während ein anderes Thermostat im
Raum normal reagiert.

**Was du prüfen solltest:**
- Entlüfte den betroffenen Heizkörper.
- Sieh dir den Ventilstift unter dem Thermostatkopf an: Er darf nicht in
  geschlossener Stellung festsitzen.
- Prüfe, ob der Thermostatkopf fest auf dem Ventilkörper sitzt.

### Undichtes oder offen klemmendes Heizkörperventil (`valve_leak_detected`)

Der Raum erwärmt sich deutlich über die Solltemperatur hinaus, obwohl das
Heizkörperthermostat geschlossen wurde (`0 %`) und die Restwärme des Heizkörpers
bereits abgeklungen ist.

Ist für das betroffene Thermostat die **Ventilwartung** aktiviert, startet Better
Thermostat von selbst einen einmaligen Bewegungszyklus des Ventils (höchstens einmal
in 24 Stunden), um Kalk oder Schmutz am Ventilsitz zu lösen.
Dabei öffnet das Ventil ganz. Deshalb wartet der Zyklus, solange ein Fenster- oder
Türkontakt offen ist, und läuft, sobald der Kontakt geschlossen ist.

**Was du prüfen solltest:**
- Sieh dir die Montage des Thermostatkopfs und den Adapterring an: Der Stift muss
  ganz bis zum Schließen hineingedrückt werden.
- Nimm den Thermostatkopf ab und prüfe, ob sich der Ventilstift frei bewegt und das
  Ventil dicht schließt, wenn du ihn hineindrückst.

Die Reparaturmeldungen verschwinden von selbst, sobald die Raumtemperatur wieder
normal reagiert.
