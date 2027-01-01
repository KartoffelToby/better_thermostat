import type { Words } from '../../language/languages';
import { calibrationModes, calibrationTypes, settings } from './names';

const inYourUnit: Words = {
  en: 'Entered in your Home Assistant system unit',
  de: 'Gib den Wert in der Einheit ein, die in Home Assistant eingestellt ist'
};

/** Why the configurator recommends a calibration mode for this room. */
export const reasons = {
  nativeLoop: {
    en: 'Applies a pure 1:1 thermometer bias correction from your external room sensor while leaving your TRV’s own internal motor control algorithm in charge—plus Better Thermostat’s window/door, Summer Mode, and preset features.',
    de: 'Korrigiert nur das Thermometer im TRV, 1:1 nach deinem externen Raumsensor. Den Motor steuert weiter der eigene Algorithmus des TRV. Dazu kommen die Funktionen von Better Thermostat für Fenster und Türen, Sommermodus und Presets.'
  },
  slabMpc: {
    en: 'Your actuator supports direct 0–100 % valve positioning on a high-inertia slab. MPC v2 with the Large room envelope predicts multi-hour thermal momentum so it shuts down early before the floor slab overshoots.',
    de: 'Dein Ventil lässt sich direkt auf 0–100 % stellen, und deine Heizung reagiert sehr träge. MPC v2 rechnet mit dem Modell „Großer Raum“ voraus, wie die Wärme über Stunden nachwirkt, und schließt rechtzeitig, bevor die Bodenplatte überschwingt.'
  },
  slabTimeBased: {
    en: 'Underfloor slabs and cast-iron radiators carry 1–3 hours of thermal inertia. Pairing (AI) Time Based with a wider 0.5 °C tolerance prevents short-cycling while adapting automatically to the slow warm-up slope.',
    de: 'Fußbodenheizungen und Heizkörper aus Gusseisen reagieren erst nach 1–3 Stunden. KI zeitbasiert mit einer größeren Toleranz von 0,5 °C verhindert, dass die Heizung ständig taktet, und stellt sich von selbst auf das langsame Aufheizen ein.'
  },
  groupMpc: {
    en: 'With 2+ direct-valve radiators sharing one room, MPC v2 produces a smooth model-predictive valve demand that distributes cleanly across grouped TRVs without two loops fighting each other.',
    de: 'Zwei oder mehr direkt gesteuerte Heizkörper teilen sich einen Raum. MPC v2 rechnet mit einem Modell voraus, wie weit die Ventile öffnen müssen, und gibt das gleichmäßig an alle TRVs der Gruppe. So arbeiten keine zwei Regelungen gegeneinander.'
  },
  groupTpi: {
    en: 'In Better Thermostat 2.0’s multi-TRV benchmark, smooth proportional outputs (TPI) distribute cleanly across grouped radiators, whereas aggressive or derivative modes can amplify differences between valves.',
    de: 'Im Benchmark von Better Thermostat 2.0 mit mehreren TRVs verteilt sich eine ruhige, proportionale Regelung (TPI) sauber auf alle Heizkörper der Gruppe. Modi, die aggressiv oder mit einem D-Anteil regeln, können Unterschiede zwischen den Ventilen verstärken.'
  },
  quietDirectValve: {
    en: 'Even on a Direct Valve TRV, you prioritized quiet motor behavior and maximum battery longevity. TPI Controller holds calm proportional steps with no learning wait, and on coarse 0.5 °C sensors it moves the valve less than PID or MPC Predictive.',
    de: 'Dein TRV lässt sich direkt steuern, aber ein leiser Motor und eine lange Batterielaufzeit sind dir wichtiger. Der TPI-Regler arbeitet in ruhigen, proportionalen Schritten und muss nichts lernen. Mit groben Sensoren (0,5 °C) bewegt er das Ventil weniger als PID oder MPC prädiktiv.'
  },
  disturbedDirectValve: {
    en: 'Your TRV exposes direct 0–100 % valve control and your room sensor reports fine 0.1 °C steps. MPC v2’s Kalman disturbance observer absorbs cooking, solar, or hallway heat spikes while leading the benchmark in comfort.',
    de: 'Dein TRV lässt sich direkt auf 0–100 % stellen, und dein Raumsensor meldet feine Schritte von 0,1 °C. MPC v2 schätzt Störungen mit einem Kalman-Filter und fängt Wärmespitzen durch Kochen, Sonne oder den Flur ab. Beim Komfort liegt es im Benchmark vorn.'
  },
  coarseDirectValve: {
    en: 'Built for Direct Valve TRVs: MPC v2 automatically learns your coarse 0.5 °C room sensor’s step threshold and weighs valve moves accordingly, without derivative spikes.',
    de: 'Gebaut für TRVs mit direkter Ventilsteuerung: MPC v2 lernt von selbst, dass dein grober Raumsensor in Schritten von 0,5 °C meldet, und wägt danach ab, wann es das Ventil bewegt. Ausschläge durch einen D-Anteil gibt es nicht.'
  },
  directValve: {
    en: 'Built specifically for Direct Valve TRVs: MPC v2 models radiator and room thermal momentum ahead of time so it brakes softly before overshooting. Prefer a non-experimental Day-1 controller? Choose TPI Controller.',
    de: 'Eigens für TRVs mit direkter Ventilsteuerung gebaut: MPC v2 rechnet voraus, wie die Wärme in Heizkörper und Raum nachwirkt, und bremst sanft, bevor der Raum überschwingt. Du willst lieber einen Regler, der nicht experimentell ist und ab dem ersten Tag passt? Dann wähle TPI-Regler.'
  },
  homematicTpi: {
    en: 'HomematicIP’s 868 MHz 1 % duty cycle demands calm, low-frequency commands. TPI Controller prevents overshoot without motor hunting while Better Thermostat’s HomematicIP rate-limiter spaces background updates to 10 minutes.',
    de: 'HomematicIP darf auf 868 MHz nur 1 % der Zeit senden (Duty Cycle) und braucht deshalb ruhige, seltene Befehle. Der TPI-Regler verhindert Überschwingen, ohne dass der Motor ständig nachstellt. Zwischen normalen Schreibvorgängen lässt Better Thermostat bei HomematicIP 10 Minuten Abstand.'
  },
  homematicTimeBased: {
    en: 'Ideal for HomematicIP living spaces: (AI) Time Based only recalculates on real temperature changes (no 5-minute timer polling), keeping 868 MHz radio traffic well within the 1 % duty-cycle limit.',
    de: 'Ideal für Wohnräume mit HomematicIP: KI zeitbasiert rechnet nur neu, wenn sich die Temperatur wirklich ändert (nicht alle 5 Minuten nach der Uhr). So bleibt der Funk auf 868 MHz deutlich unter der Grenze von 1 % Duty Cycle.'
  },
  slowWarmUp: {
    en: 'Poorly insulated rooms or brisk morning warm-ups can stall near setpoint on gentle controllers. Aggressive skips the initial tolerance delay and adds a +2.5 °C heating push while active, paired with Overheating protection to trim residual heat.',
    de: 'Ein sanfter Regler bleibt in schlecht gedämmten Räumen oder beim schnellen Aufheizen am Morgen leicht kurz vor dem Soll hängen. Aggressiv wartet am Anfang die Toleranz nicht ab und legt beim Heizen +2,5 °C drauf. Gegen die Restwärme hilft dazu „Überhitzung verhindern?“.'
  },
  suddenChanges: {
    en: 'Your room sees sudden external heat or cold spikes (cooking, sun, or door drafts) and has a fast 0.1–0.2 °C thermometer. PID answers every change of the room temperature within one control cycle and runs with fixed gains you can adjust.',
    de: 'In deinem Raum wird es von außen plötzlich wärmer oder kälter (Kochen, Sonne oder Zugluft von der Tür), und dein Thermometer meldet schnell in Schritten von 0,1–0,2 °C. PID antwortet auf jede Änderung der Raumtemperatur innerhalb eines Regelzyklus und arbeitet mit festen Verstärkungen, die du anpassen kannst.'
  },
  coarseSensor: {
    en: 'Because your room sensor reports in coarse 0.5 °C steps, PID’s derivative term would spike on step jumps. On 0.5 °C sensors TPI Controller scores ahead of PID, MPC Predictive and (AI) Time Based in the benchmark and throttles smoothly near target without valve chatter.',
    de: 'Dein Raumsensor meldet in groben Schritten von 0,5 °C. Bei jedem Sprung würde der D-Anteil von PID ausschlagen. Mit Sensoren mit 0,5 °C schneidet der TPI-Regler im Benchmark besser ab als PID, MPC prädiktiv und KI zeitbasiert. Nahe am Soll drosselt er sanft, ohne dass das Ventil flattert.'
  },
  calmRoom: {
    en: 'TPI Controller throttles heating proportionally inside a ±1.0 °C window around your setpoint—preventing overshoot in well-insulated, bedroom, or disturbance-prone rooms while keeping battery wear minimal.',
    de: 'Der TPI-Regler drosselt das Heizen proportional, sobald der Raum näher als ±1,0 °C am Soll ist. Das verhindert Überschwingen in gut gedämmten Räumen, Schlafzimmern und Räumen mit vielen Störungen und schont die Batterie.'
  },
  everydayRoom: {
    en: 'Measures your room’s actual warming and cooling rate in every heating cycle and scales heating demand automatically—giving reliable, hands-off everyday comfort with low battery wear.',
    de: 'Misst in jedem Heizzyklus, wie schnell dein Raum wirklich warm wird und wieder abkühlt, und passt den Heizbedarf von selbst an. Das gibt zuverlässigen Komfort im Alltag, ohne dass du etwas tun musst, und schont die Batterie.'
  }
} satisfies Record<string, Words>;

const mpcV2Summary: Words = {
  en: 'Highest setpoint comfort across 38 thermal scenarios; Kalman filter learns sensor step size automatically.',
  de: 'Höchster Komfort am Soll in 38 thermischen Szenarien. Der Kalman-Filter lernt von selbst, in welchen Schritten der Sensor meldet.'
};

/** What the thermal benchmark says about a calibration mode. */
export const benchmarks = {
  timeBased: {
    label: { en: '(AI) Time Based — Adaptive Heating-Power Learning', de: 'KI zeitbasiert: lernt die Heizleistung' },
    summary: {
      en: 'Event-driven (no 5-minute timer polling), low radio traffic, learns room heat-up rate from each heating cycle.',
      de: 'Reagiert auf Ereignisse (nicht alle 5 Minuten nach der Uhr), funkt wenig und lernt aus jedem Heizzyklus, wie schnell der Raum warm wird.'
    }
  },
  nativeLoop: {
    label: {
      en: 'External Sensor Offset Only — Native TRV Motor Loop',
      de: 'Nur externer Sensorversatz: Das TRV regelt selbst'
    },
    summary: {
      en: 'Zero extra control loop on top; modulation smoothness depends on your TRV’s built-in firmware.',
      de: 'Keine zusätzliche Regelung obendrauf. Wie ruhig das Ventil läuft, hängt von der Firmware deines TRV ab.'
    }
  },
  mpcV2: {
    label: {
      en: 'MPC v2 Direct-Valve: Thermal Benchmark',
      de: 'MPC v2 mit direkter Ventilsteuerung: thermischer Benchmark'
    },
    summary: mpcV2Summary
  },
  mpcV2Coarse: {
    label: {
      en: 'MPC v2 on 0.5 °C Coarse Sensor: Thermal Benchmark',
      de: 'MPC v2 mit grobem Sensor (0,5 °C): thermischer Benchmark'
    },
    summary: mpcV2Summary
  },
  aggressive: {
    label: {
      en: 'Aggressive Mode — Immediate Start + 2.5 °C Heating Boost',
      de: 'Modus Aggressiv: sofortiger Start und 2,5 °C Heizschub'
    },
    summary: {
      en: 'Eliminates sluggish warm-up below target; switch to (AI) Time Based or TPI if the room overshoots.',
      de: 'Kein träges Aufheizen mehr unter dem Soll. Wechsle zu KI zeitbasiert oder TPI, wenn der Raum überschwingt.'
    }
  },
  tpi: {
    label: { en: 'TPI Controller: Thermal Benchmark', de: 'TPI-Regler: thermischer Benchmark' },
    summary: {
      en: 'No learning wait on Day 1; on 0.5 °C sensors it moves the valve less than PID and MPC Predictive, on a typical 0.1 °C sensor more than PID.',
      de: 'Muss am ersten Tag nichts lernen. Mit Sensoren mit 0,5 °C bewegt er das Ventil weniger als PID und MPC prädiktiv, mit einem üblichen Sensor mit 0,1 °C mehr als PID.'
    }
  },
  pid: {
    label: { en: 'PID Controller: Thermal Benchmark', de: 'PID-Regler: thermischer Benchmark' },
    summary: {
      en: 'Ahead of (AI) Time Based overall on fast 0.1 °C sensors, and ahead of TPI too, though not clearly; derivative braking counters disturbances. On 0.5 °C sensors it moves the valve much more.',
      de: 'Mit schnellen Sensoren mit 0,1 °C insgesamt besser als KI zeitbasiert und auch besser als TPI, das aber nicht deutlich. Der D-Anteil bremst bei Störungen. Mit Sensoren mit 0,5 °C bewegt er das Ventil viel mehr.'
    }
  }
} satisfies Record<string, { label: Words; summary: Words }>;

/** What to enter where the name of an option is not enough. */
export const values = {
  on: { en: 'On', de: 'Ein' },
  off: { en: 'Off', de: 'Aus' },
  automatic: { en: 'Auto', de: 'Automatisch' },
  halfDegree: { en: '0.5 °C (or Auto)', de: '0,5 °C (oder Automatisch)' },
  cooler: { en: 'Select your AC climate.* entity', de: 'Wähle die climate.*-Entität deines Klimageräts' },
  windowSensor: { en: 'Select your window sensor or group', de: 'Wähle deinen Fenstersensor oder die Gruppe' },
  doorSensor: { en: 'Select your door sensor or group', de: 'Wähle deinen Türsensor oder die Gruppe' },
  outdoorSensor: {
    en: 'Select your outdoor sensor or weather entity',
    de: 'Wähle deinen Außensensor oder die Wetter-Entität'
  },
  powerSwitch: {
    en: 'Select circuit power switch / binary_sensor',
    de: 'Wähle den Schalter / binary_sensor des Heizkreises'
  },
  halfDegreeTolerance: { en: '0.5 °C (~0.9 °F)', de: '0,5 °C (~0,9 °F)' },
  thirdDegreeTolerance: { en: '0.3 °C (~0.5 °F)', de: '0,3 °C (~0,5 °F)' },
  fifthDegreeTolerance: { en: '0.2 °C (~0.4 °F)', de: '0,2 °C (~0,4 °F)' }
} satisfies Record<string, Words>;

/** What a visitor should know about a setting. */
export const hints = {
  offset: {
    en: 'Shifts the TRV’s internal thermometer bias while keeping your real room setpoint visible on the TRV display.',
    de: 'Verschiebt den Messwert des Thermometers im TRV. Auf dem TRV-Display siehst du weiter das echte Soll deines Raums.'
  },
  directValve: {
    en: 'Positions the physical valve stem directly from 0–100 %, bypassing the TRV’s internal thermostat loop.',
    de: 'Stellt den Ventilstift direkt auf 0–100 % und umgeht die eigene Regelung des TRV.'
  },
  targetTemperature: {
    en: 'Drives heating via adjusted target setpoints so missing or narrow firmware offset caps (±2.5–5 °C) never stall heating.',
    de: 'Steuert das Heizen über angepasste Solltemperaturen. So bleibt es nie stehen, weil die Firmware keinen Offset hat oder ihn eng begrenzt (±2,5–5 °C).'
  },
  coveredRadiator: {
    en: `Switched from ${calibrationTypes.local_calibration_based.en} because covered radiators trap +5 to +10 °C of heat and hit firmware offset limits.`,
    de: `Ersetzt hier ${calibrationTypes.local_calibration_based.de}, weil sich an verdeckten Heizkörpern +5 bis +10 °C Wärme stauen und der Offset an die Grenze der Firmware stößt.`
  },
  homematicOffset: {
    en: `Requires un-ignoring TEMPERATURE_OFFSET in OpenCCU / HomematicIP Local; otherwise pick ${calibrationTypes.target_temp_based.en}.`,
    de: `Hebe dafür in OpenCCU / HomematicIP Local das Ignorieren von TEMPERATURE_OFFSET auf. Sonst wähle ${calibrationTypes.target_temp_based.de}.`
  },
  slabTolerance: {
    en: `${inYourUnit.en}: wider 0.5 °C (~0.9 °F) band avoids fighting multi-hour slab or cast-iron thermal inertia.`,
    de: `${inYourUnit.de}. Mit dem breiteren Band von 0,5 °C (~0,9 °F) kämpft die Regelung nicht gegen Bodenplatte oder Gusseisen an, die über Stunden nachwirken.`
  },
  tightTolerance: {
    en: `${inYourUnit.en}: tighter 0.2 °C (~0.4 °F) hysteresis band suited to fast sensors and direct 0–100 % valve modulation.`,
    de: `${inYourUnit.de}. Die engere Hysterese von 0,2 °C (~0,4 °F) passt zu schnellen Sensoren und zu einem Ventil, das sich direkt auf 0–100 % stellen lässt.`
  },
  calmTolerance: {
    en: `${inYourUnit.en}: 0.3 °C (~0.5 °F; up to 0.4 °C / ~0.7 °F in noisy rooms) cuts micro-cycles and preserves battery & radio budget.`,
    de: `${inYourUnit.de}. 0,3 °C (~0,5 °F; in unruhigen Räumen bis 0,4 °C / ~0,7 °F) vermeiden sehr kurze Heizzyklen und schonen Batterie und Funkbudget.`
  },
  unusedTolerance: {
    en: `Inactive in ${calibrationModes.default.en}, but safe to store at 0.3 °C (~0.5 °F) in case you switch controllers later.`,
    de: `Wirkt nicht bei ${calibrationModes.default.de}. Trage trotzdem ruhig 0,3 °C (~0,5 °F) ein, falls du später den Regler wechselst.`
  },
  tolerance: {
    en: `${inYourUnit.en}: replaces the 0.0 default so heating waits until 0.3 °C (~0.5 °F) below target before restarting—stopping valve chatter and battery drain.`,
    de: `${inYourUnit.de}. Ersetzt den Standardwert 0,0: Das Heizen startet erst wieder, wenn der Raum 0,3 °C (~0,5 °F) unter dem Soll liegt. So flattert das Ventil nicht, und die Batterie hält länger.`
  },
  cooler: {
    en: 'Enables Heat/Cool mode; each enabled preset splits automatically into Min (heating) and Max (cooling) sliders.',
    de: 'Schaltet den Modus Heizen/Kühlen frei. Jedes aktivierte Preset bekommt automatisch zwei Schieberegler: Min (Heizen) und Max (Kühlen).'
  },
  windowSensor: {
    en: 'Pauses heating when a window is open after the configured delay.',
    de: 'Pausiert das Heizen, wenn ein Fenster nach der eingestellten Wartezeit noch offen ist.'
  },
  windowOpened: {
    en: 'Ignores brief openings (letting a pet out or grabbing mail) before closing the valve.',
    de: 'Ignoriert kurzes Öffnen (die Katze hinauslassen, die Post holen), bevor das Ventil schließt.'
  },
  windowClosed: {
    en: 'Lets cold air mix with warm walls first so self-learning modes do not misread a fake cold spike.',
    de: 'Die kalte Luft erwärmt sich erst an den warmen Wänden. So halten die lernenden Modi sie nicht für einen echten Kälteeinbruch.'
  },
  doorSensor: {
    en: 'Pauses heating when a door is open after the configured delay.',
    de: 'Pausiert das Heizen, wenn eine Tür nach der eingestellten Wartezeit noch offen ist.'
  },
  doorOpened: {
    en: 'Prevents everyday room walk-throughs from pausing the radiator; triggers only when propped open.',
    de: 'Wer nur durch die Tür geht, pausiert den Heizkörper nicht. Erst wenn sie offen stehen bleibt, pausiert er.'
  },
  doorClosed: {
    en: 'Resumes heating smoothly once hallway or balcony air settles.',
    de: 'Das Heizen läuft sanft wieder an, sobald sich die Luft aus dem Flur oder vom Balkon verteilt hat.'
  },
  outdoorSensor: {
    en: 'The outdoor sensor takes priority if both are selected.',
    de: 'Hast du beides ausgewählt, hat der Außensensor Vorrang.'
  },
  availabilityGuard: {
    en: 'Suppresses unavailable warnings and repair issues while the heating circuit is intentionally powered off.',
    de: 'Unterdrückt Warnungen und Reparaturmeldungen über nicht verfügbare Geräte, solange du den Heizkreis absichtlich abgeschaltet hast.'
  },
  gracePeriod: {
    en: 'Gives TRVs time to boot and rejoin Zigbee/Wi-Fi after power returns (default is 00:01:00).',
    de: 'Gibt den TRVs Zeit, zu starten und sich wieder mit Zigbee/WLAN zu verbinden, wenn der Strom zurück ist (Standard ist 00:01:00).'
  },
  presetPairs: {
    en: 'Exposes <Preset> Min and <Preset> Max number entities on the device page (keep ≥ 2.0 °C deadband between Min & Max).',
    de: 'Auf der Geräteseite erscheinen die Entitäten <Preset> Min und <Preset> Max. Lass zwischen Min und Max ein Totband von ≥ 2,0 °C.'
  },
  presets: {
    en: 'Creates adjustable preset temperature sliders on the Better Thermostat device page for schedules & automations.',
    de: 'Auf der Geräteseite von Better Thermostat erscheinen Schieberegler für die Temperaturen der Presets, für Zeitpläne und Automationen.'
  },
  halfDegreeSteps: {
    en: '0.5 °C steps avoid accidental 0.1 °C UI nudges burning 868 MHz duty-cycle budget.',
    de: 'Schritte von 0,5 °C verhindern, dass du mit versehentlichen Änderungen um 0,1 °C den Duty Cycle auf 868 MHz aufbrauchst.'
  },
  naturalSteps: {
    en: 'Inherits the natural step size reported by your thermostats.',
    de: 'Übernimmt die Schrittweite, die deine Thermostate melden.'
  },
  roomSize: {
    en: 'Starting thermal room model for MPC v2 (only active when MPC v2 is selected).',
    de: 'Das Raummodell, mit dem MPC v2 startet (wirkt nur, wenn MPC v2 ausgewählt ist).'
  },
  overheatingActive: {
    en: 'Actively trims setpoints when residual radiator heat threatens to push the room past target.',
    de: 'Senkt die Sollwerte, wenn die Restwärme des Heizkörpers den Raum über das Soll zu bringen droht.'
  },
  overheatingIdle: {
    en: 'Safe to keep On (MPC v2, TPI, and PID already brake valve demand natively before target).',
    de: 'Kann auf Ein bleiben (MPC v2, TPI und PID bremsen das Ventil schon von selbst vor dem Soll).'
  },
  homematic: {
    en: 'Mandatory on 868 MHz HomematicIP / OpenCCU: spaces non-urgent background writes to 10-minute intervals.',
    de: 'Pflicht bei HomematicIP / OpenCCU auf 868 MHz: Zwischen nicht dringenden Schreibvorgängen liegen 10 Minuten.'
  },
  childLock: {
    en: 'Locks the TRV’s physical buttons where supported and ignores manual knob changes.',
    de: 'Sperrt die Tasten am TRV, wenn das Gerät das kann, und ignoriert, was jemand am Drehknopf ändert.'
  },
  maintenanceNeeded: {
    en: 'Exercises the valve pin periodically during long Summer Mode shutdowns so lime scale cannot seize it.',
    de: 'Bewegt den Ventilstift regelmäßig, wenn der Sommermodus lange abschaltet. So setzt ihn kein Kalk fest.'
  },
  maintenanceBuiltIn: {
    en: 'Keep Off: HomematicIP and tado° already run their own weekly hardware decalcification cycle.',
    de: 'Lass es auf Aus: HomematicIP und tado° entkalken ihr Ventil schon jede Woche selbst.'
  },
  maintenanceOptional: {
    en: 'Enable only if your TRV firmware lacks a built-in weekly anti-seize valve exercise.',
    de: 'Nur einschalten, wenn die Firmware deines TRV das Ventil nicht jede Woche selbst bewegt.'
  }
} satisfies Record<string, Words>;

/** Says below which outdoor temperature a room heats again after the summer. */
export const resumesBelow = (temperature: string): Words => ({
  en: `${inYourUnit.en} (lowered from 20 °C / 68 °F default). Uses 24h exponential outdoor damping and resumes heating below ${temperature} (1 °C / 1.8 °F hysteresis).`,
  de: `${inYourUnit.de} (niedriger als der Standard 20 °C / 68 °F). Die Außentemperatur wird exponentiell über 24 Stunden gedämpft. Unter ${temperature} heizt der Raum wieder (1 °C / 1,8 °F Hysterese).`
});

/** Names the calibration mode that fits almost as well. */
export const comparesWith = (mode: Words): Words => ({
  en: `Alternative if you want to compare: ${mode.en}.`,
  de: `Alternative, wenn du vergleichen willst: ${mode.de}.`
});

/** What the element says around the steps and the recommendation. */
export const interfaceTexts = {
  assistant: { en: 'Better Thermostat 2.0 Setup Assistant', de: 'Einrichtungsassistent für Better Thermostat 2.0' },
  ready: { en: 'Configuration ready', de: 'Konfiguration fertig' },
  steps: { en: 'Configuration steps', de: 'Schritte der Konfiguration' },
  results: { en: 'Results', de: 'Ergebnis' },
  previous: { en: 'Previous', de: 'Zurück' },
  next: { en: 'Next', de: 'Weiter' },
  jumpToResults: { en: 'Jump to Results', de: 'Zum Ergebnis' },
  viewResults: { en: 'View My v2 Configuration', de: 'Meine v2-Konfiguration' },
  none: { en: 'None', de: 'Keine' },
  profile: { en: 'Your Better Thermostat 2.0 Profile', de: 'Dein Profil für Better Thermostat 2.0' },
  profileIntro: {
    en: 'Click any summary tag below to tweak an answer and recalculate live, or copy the checklist while configuring Home Assistant.',
    de: 'Klicke unten auf ein Stichwort der Zusammenfassung, um eine Antwort zu ändern. Das Ergebnis passt sich sofort an. Oder kopiere die Checkliste, während du Home Assistant einrichtest.'
  },
  editAnswers: { en: 'Edit chosen room parameters', de: 'Angaben zum Raum ändern' },
  hardwareChannel: { en: 'Hardware channel to your TRV', de: 'Der Weg zur Hardware deines TRV' },
  runnerUp: { en: 'Runner-up alternative', de: 'Zweite Wahl' },
  comfort: { en: 'Setpoint Comfort', de: 'Komfort am Soll' },
  actuator: { en: 'Valve & Battery Life', de: 'Ventil & Batterie' },
  energy: { en: 'Energy Discipline', de: 'Energiesparen' },
  screen1: { en: 'Screen 1 — Room, Sensors & Presets', de: 'Seite 1: Raum, Sensoren & Presets' },
  screen1Intro: {
    en: 'Exact field labels shown on the first dialog screen in Home Assistant.',
    de: 'So heißen die Felder auf der ersten Seite des Dialogs in Home Assistant.'
  },
  screen2: { en: 'Screen 2 — Per-TRV Hardware & Control Settings', de: 'Seite 2: Hardware & Regelung je TRV' },
  screen2Intro: {
    en: 'Exact dropdown values and toggles shown after clicking Submit on Screen 1.',
    de: 'So heißen die Auswahlwerte und Schalter, die nach einem Klick auf OK auf Seite 1 erscheinen.'
  },
  tips: {
    en: 'Hardware Prep, Device Page Helpers & Blueprints',
    de: 'Hardware vorbereiten, Geräteseite & Blueprints'
  },
  editExtras: { en: 'Edit Extras', de: 'Extras ändern' },
  anotherRoom: { en: 'Configure Another Room', de: 'Weiterer Raum' },
  copy: { en: 'Copy Setup Checklist', de: 'Checkliste kopieren' },
  copied: { en: 'Checklist copied to clipboard.', de: 'Checkliste in die Zwischenablage kopiert.' },
  copyFailed: { en: 'Could not access clipboard.', de: 'Kein Zugriff auf die Zwischenablage.' },
  calibrationTypeOnScreen2: {
    en: `Screen 2 · ${settings.calibration.en}`,
    de: `Seite 2 · ${settings.calibration.de}`
  },
  calibrationModeOnScreen2: {
    en: `Screen 2 · ${settings.calibration_mode.en}`,
    de: `Seite 2 · ${settings.calibration_mode.de}`
  }
} satisfies Record<string, Words>;

export const stepOf = (step: number, steps: number): Words => ({
  en: `Step ${step} of ${steps}`,
  de: `Schritt ${step} von ${steps}`
});

export const selectedExtras = (count: number): Words => ({ en: `${count} selected`, de: `${count} ausgewählt` });

/** The headings of the checklist that a visitor copies as plain text. */
export const copiedHeadings = {
  title: {
    en: 'Better Thermostat 2.0 — Recommended Room Configuration',
    de: 'Better Thermostat 2.0: empfohlene Konfiguration für den Raum'
  },
  screen1: { en: 'Screen 1 (Room, Sensors & Presets):', de: 'Seite 1 (Raum, Sensoren & Presets):' },
  screen2: { en: 'Screen 2 (Per-TRV Hardware & Algorithm):', de: 'Seite 2 (Hardware & Algorithmus je TRV):' },
  tips: { en: 'Post-Setup Checklist:', de: 'Checkliste nach der Einrichtung:' }
} satisfies Record<string, Words>;
