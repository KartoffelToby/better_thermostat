import type { Words } from '../../language/languages';

export type IconId =
  | 'valve'
  | 'bluetooth'
  | 'sliders'
  | 'radio'
  | 'thermometer'
  | 'cpu'
  | 'radiator'
  | 'curtain'
  | 'grid'
  | 'flame'
  | 'layers'
  | 'home'
  | 'moon'
  | 'shield'
  | 'sun'
  | 'wind'
  | 'droplet'
  | 'zap'
  | 'activity'
  | 'clock'
  | 'scale'
  | 'target'
  | 'battery'
  | 'trending'
  | 'window'
  | 'door'
  | 'cloud'
  | 'snowflake'
  | 'calendar'
  | 'pause'
  | 'lock'
  | 'plug'
  | 'check'
  | 'copy'
  | 'refresh'
  | 'arrowLeft'
  | 'arrowRight'
  | 'info';

/** What a visitor answers to each question, one value per question. */
export interface Answers {
  trvSetup: 'z2m_direct' | 'shelly_blu' | 'z2m_offset' | 'homematic' | 'setpoint_only' | 'smart_internal';
  emitterLayout: 'single_open' | 'single_covered' | 'multi_trv' | 'oversized' | 'underfloor';
  roomProfile: 'living_standard' | 'bedroom_quiet' | 'well_insulated' | 'disturbance' | 'cold_drafty' | 'compact_bath';
  sensorQuality: 'fine' | 'standard' | 'coarse';
  priority: 'balanced' | 'comfort_first' | 'longevity_first' | 'fast_heatup';
}

/** What a visitor switches on in the last step, as many as apply. */
export type Extra =
  | 'window'
  | 'door'
  | 'outdoor'
  | 'cooler'
  | 'schedules'
  | 'secondary_heat'
  | 'child_lock'
  | 'power_cut';

interface StepOption<Value extends string> {
  value: Value;
  /** The result page shows it up to the first ` (`. */
  label: Words;
  badge?: Words;
  desc: Words;
  icon: IconId;
}

interface Step<Id extends string, Value extends string> {
  id: Id;
  shortLabel: Words;
  title: Words;
  subtitle: Words;
  options: readonly StepOption<Value>[];
}

type Question = { [Id in keyof Answers]: Step<Id, Answers[Id]> & { multiSelect?: false } }[keyof Answers];
export type WizardStep = Question | (Step<'extras', Extra> & { multiSelect: true });

export const WIZARD_STEPS: readonly WizardStep[] = [
  {
    id: 'trvSetup',
    shortLabel: { en: 'TRV & Integration', de: 'TRV & Integration' },
    title: {
      en: 'Which radiator valve (TRV) and integration do you use?',
      de: 'Welches Heizkörperthermostat (TRV) und welche Integration nutzt du?'
    },
    subtitle: {
      en: 'Determines which hardware channel (Calibration type) and radio or firmware safeguards Better Thermostat enables.',
      de: 'Davon hängt ab, auf welchem Weg Better Thermostat das TRV steuert (Kalibrierungstyp) und welche Schutzfunktionen für Funk und Firmware es einschaltet.'
    },
    options: [
      {
        value: 'z2m_direct',
        label: { en: 'Direct-Valve TRV (0–100 % opening)', de: 'TRV mit direktem Ventil (0–100 % Öffnung)' },
        badge: { en: 'Best Precision', de: 'Am genauesten' },
        desc: {
          en: 'Sonoff TRVZB (Z2M, FW 1.3+), Eurotronic Spirit (SPZB0001 / Z-Wave), Aeotec ZWA021, or Danfoss/Popp with writable valve position.',
          de: 'Sonoff TRVZB (Z2M, Firmware ab 1.3), Eurotronic Spirit (SPZB0001 / Z-Wave), Aeotec ZWA021 oder Danfoss/Popp mit beschreibbarer Ventilstellung.'
        },
        icon: 'valve'
      },
      {
        value: 'shelly_blu',
        label: { en: 'Shelly BLU TRV (via BLU Gateway)', de: 'Shelly BLU TRV (über das BLU Gateway)' },
        badge: { en: 'Direct Valve', de: 'Ventil direkt' },
        desc: {
          en: 'Valve-only actuator controlled directly in 0–100 % steps after enabling external-sensor mode in the Shelly app.',
          de: 'Reiner Ventilantrieb, den Better Thermostat direkt auf 0–100 % stellt, sobald du in der Shelly-App den Betrieb mit externem Sensor eingeschaltet hast.'
        },
        icon: 'bluetooth'
      },
      {
        value: 'z2m_offset',
        label: { en: 'Zigbee2MQTT — Standard Offset TRV', de: 'Zigbee2MQTT: normales TRV mit Offset' },
        desc: {
          en: 'Sonoff TRV-ZBT (Gen 2), Bosch BTH-RM / BTH-RA, Aqara E1, Avatto ME167, Moes BHT-002, or Tuya TS0601 exposing local temperature calibration.',
          de: 'Sonoff TRV-ZBT (Gen 2), Bosch BTH-RM / BTH-RA, Aqara E1, Avatto ME167, Moes BHT-002 oder Tuya TS0601 mit lokaler Temperaturkalibrierung.'
        },
        icon: 'sliders'
      },
      {
        value: 'homematic',
        label: { en: 'HomematicIP / OpenCCU (868 MHz)', de: 'HomematicIP / OpenCCU (868 MHz)' },
        desc: {
          en: 'HmIP-eTRV or HM-CC-RT-DN via OpenCCU / HomematicIP Local or Cloud Access Point with strict 1 % radio duty-cycle limit.',
          de: 'HmIP-eTRV oder HM-CC-RT-DN über OpenCCU / HomematicIP Local oder den Cloud Access Point, mit der strengen Funkgrenze von 1 % Duty Cycle.'
        },
        icon: 'radio'
      },
      {
        value: 'setpoint_only',
        label: {
          en: 'ZHA, Matter, Z-Wave Standard, or Narrow-Offset TRV',
          de: 'ZHA, Matter, Z-Wave-Standard oder TRV mit engem Offset'
        },
        desc: {
          en: 'Any TRV via ZHA or Matter, Shelly Wi-Fi TRV (SHTRV-01), or models with narrow ±2.5–5 °C firmware offset caps (e.g. Saswell SEA801/802).',
          de: 'Jedes TRV über ZHA oder Matter, das Shelly TRV mit WLAN (SHTRV-01) oder Modelle, deren Firmware den Offset eng auf ±2,5–5 °C begrenzt (z. B. Saswell SEA801/802).'
        },
        icon: 'thermometer'
      },
      {
        value: 'smart_internal',
        label: { en: 'Keep Native TRV Modulation (e.g. tado°)', de: 'Eigene Regelung des TRV behalten (z. B. tado°)' },
        desc: {
          en: 'Keep the TRV’s own internal motor control loop and use Better Thermostat purely for external room-sensor correction, windows, and presets.',
          de: 'Das TRV steuert seinen Motor weiter selbst. Better Thermostat korrigiert nur die Temperatur mit dem externen Raumsensor und kümmert sich um Fenster und Presets.'
        },
        icon: 'cpu'
      }
    ]
  },
  {
    id: 'emitterLayout',
    shortLabel: { en: 'Radiator Layout', de: 'Heizkörper' },
    title: {
      en: 'How is this room heated and mounted?',
      de: 'Wie wird dieser Raum geheizt, und wo sitzt der Heizkörper?'
    },
    subtitle: {
      en: 'Covered radiators trap heat around the TRV, while multi-radiator rooms and underfloor slabs require smooth, non-oscillating outputs.',
      de: 'An einem verdeckten Heizkörper staut sich die Wärme am TRV. Räume mit mehreren Heizkörpern und Fußbodenheizungen brauchen eine ruhige Regelung, die nicht schwingt.'
    },
    options: [
      {
        value: 'single_open',
        label: { en: 'Single Open Radiator', de: 'Ein freier Heizkörper' },
        desc: {
          en: 'One wall radiator with free room airflow around the valve head.',
          de: 'Ein Heizkörper an der Wand, bei dem die Raumluft frei um den Ventilkopf strömt.'
        },
        icon: 'radiator'
      },
      {
        value: 'single_covered',
        label: { en: 'Covered or Recessed Radiator', de: 'Verdeckter oder eingebauter Heizkörper' },
        desc: {
          en: 'Behind heavy curtains, a sofa, a deep windowsill, or a decorative cover where a +5 to +10 °C heat pocket forms.',
          de: 'Hinter schweren Vorhängen, einem Sofa, einer tiefen Fensterbank oder einer Verkleidung, wo sich die Wärme um +5 bis +10 °C staut.'
        },
        icon: 'curtain'
      },
      {
        value: 'multi_trv',
        label: { en: 'Multiple Radiators (2+ TRVs Grouped)', de: 'Mehrere Heizkörper (Gruppe aus 2 oder mehr TRVs)' },
        desc: {
          en: 'Two or more radiator valves grouped inside a single Better Thermostat room entity.',
          de: 'Zwei oder mehr TRVs, zusammengefasst in einem einzigen Better Thermostat für den Raum.'
        },
        icon: 'grid'
      },
      {
        value: 'oversized',
        label: { en: 'Oversized / Very Fast Radiator', de: 'Zu großer / sehr schneller Heizkörper' },
        desc: {
          en: 'Heats the room rapidly and easily overshoots the target temperature by 1–2 °C.',
          de: 'Heizt den Raum schnell auf und schwingt leicht um 1–2 °C über die Solltemperatur hinaus.'
        },
        icon: 'flame'
      },
      {
        value: 'underfloor',
        label: { en: 'Underfloor Heating or Heavy Cast-Iron', de: 'Fußbodenheizung oder schweres Gusseisen' },
        desc: {
          en: 'High thermal mass with slow 1–3 hour heat-up and cool-down response.',
          de: 'Speichert viel Wärme und braucht 1–3 Stunden, um warm oder wieder kühl zu werden.'
        },
        icon: 'layers'
      }
    ]
  },
  {
    id: 'roomProfile',
    shortLabel: { en: 'Room Profile', de: 'Raumprofil' },
    title: {
      en: 'What kind of room and building envelope is this?',
      de: 'Was für ein Raum ist das, und wie gut ist er gedämmt?'
    },
    subtitle: {
      en: 'Insulation quality and sudden heat gains (cooking, sunshine, open doors) determine how aggressively Better Thermostat should brake or boost.',
      de: 'Die Dämmung und plötzliche Störungen (Kochen, Sonne, offene Türen) bestimmen, wie kräftig Better Thermostat bremsen oder nachheizen soll.'
    },
    options: [
      {
        value: 'living_standard',
        label: {
          en: 'Living Room / Home Office (Average Insulation)',
          de: 'Wohnzimmer / Arbeitszimmer (normal gedämmt)'
        },
        desc: {
          en: 'Everyday 15–25 m² living or working space needing steady daytime comfort.',
          de: 'Wohn- oder Arbeitsraum mit 15–25 m², der tagsüber gleichmäßig warm sein soll.'
        },
        icon: 'home'
      },
      {
        value: 'bedroom_quiet',
        label: { en: 'Bedroom / Nursery', de: 'Schlafzimmer / Kinderzimmer' },
        desc: {
          en: 'Minimal valve motor noise at night and zero temperature overshoot.',
          de: 'Nachts möglichst wenig Motorgeräusch am Ventil und kein Überschwingen der Temperatur.'
        },
        icon: 'moon'
      },
      {
        value: 'well_insulated',
        label: { en: 'Modern / Well-Insulated Room', de: 'Moderner / gut gedämmter Raum' },
        desc: {
          en: 'Triple glazing or low-energy building — holds heat for hours and overshoots if the valve closes late.',
          de: 'Dreifachverglasung oder Niedrigenergiehaus: hält die Wärme stundenlang und schwingt über, wenn das Ventil zu spät schließt.'
        },
        icon: 'shield'
      },
      {
        value: 'disturbance',
        label: { en: 'Kitchen, Sunny South Room, or Hallway', de: 'Küche, sonniges Südzimmer oder Flur' },
        desc: {
          en: 'Frequent sudden heat or cold disturbances from ovens, direct afternoon sun, or hallway drafts.',
          de: 'Oft plötzlich wärmer oder kälter: durch den Backofen, direkte Nachmittagssonne oder Zugluft im Flur.'
        },
        icon: 'sun'
      },
      {
        value: 'cold_drafty',
        label: { en: 'Cold / Poorly Insulated Room', de: 'Kalter / schlecht gedämmter Raum' },
        desc: {
          en: 'Older building envelope that loses heat fast and struggles to reach target temperature.',
          de: 'Älteres Gebäude, das schnell Wärme verliert und die Solltemperatur nur mühsam erreicht.'
        },
        icon: 'wind'
      },
      {
        value: 'compact_bath',
        label: { en: 'Compact Room / Bathroom (< 12 m²)', de: 'Kleiner Raum / Badezimmer (< 12 m²)' },
        desc: {
          en: 'Small air volume with rapid temperature response and optional humidity triggers.',
          de: 'Wenig Luft, deren Temperatur sich schnell ändert. Auf Wunsch mit Auslösern für die Luftfeuchtigkeit.'
        },
        icon: 'droplet'
      }
    ]
  },
  {
    id: 'sensorQuality',
    shortLabel: { en: 'Room Sensor', de: 'Raumsensor' },
    title: {
      en: 'How does your external room thermometer report updates?',
      de: 'Wie meldet dein externes Raumthermometer neue Werte?'
    },
    subtitle: {
      en: 'In Better Thermostat 2.0’s thermal benchmark, coarse 0.5 °C sensors degrade derivative controllers (PID) while MPC v2 and TPI stay accurate.',
      de: 'Im thermischen Benchmark von Better Thermostat 2.0 schaden grobe Sensoren mit 0,5 °C den Reglern mit D-Anteil (PID). MPC v2 und TPI bleiben genau.'
    },
    options: [
      {
        value: 'fine',
        label: {
          en: 'Fast & Fine (0.1–0.2 °C steps, every 1–5 min)',
          de: 'Schnell & fein (Schritte von 0,1–0,2 °C, alle 1–5 min)'
        },
        badge: { en: 'Ideal', de: 'Ideal' },
        desc: {
          en: 'ESPHome / BLE thermometers, Shelly H&T, Sonoff SNZB-02D, or Zigbee2MQTT sensor configured for 0.1 °C reporting.',
          de: 'Thermometer mit ESPHome / BLE, Shelly H&T, Sonoff SNZB-02D oder ein Sensor in Zigbee2MQTT, der auf Meldungen ab 0,1 °C eingestellt ist.'
        },
        icon: 'zap'
      },
      {
        value: 'standard',
        label: {
          en: 'Standard Battery Zigbee / Thread Sensor',
          de: 'Normaler Sensor mit Batterie und Zigbee / Thread'
        },
        desc: {
          en: 'Default wireless room sensor reporting around 0.2–0.3 °C changes or every 10–30 minutes.',
          de: 'Üblicher Funksensor, der bei Änderungen um etwa 0,2–0,3 °C oder alle 10–30 Minuten meldet.'
        },
        icon: 'activity'
      },
      {
        value: 'coarse',
        label: {
          en: 'Coarse or Slow (0.5 °C steps or ~hourly updates)',
          de: 'Grob oder langsam (Schritte von 0,5 °C oder etwa stündlich)'
        },
        desc: {
          en: 'Stock Aqara Zigbee sensors without custom reporting intervals, 433 MHz sensors, or wall stats with 0.5 °C steps.',
          de: 'Zigbee-Sensoren von Aqara ohne angepasste Meldeintervalle, Sensoren mit 433 MHz oder Wandthermostate mit Schritten von 0,5 °C.'
        },
        icon: 'clock'
      }
    ]
  },
  {
    id: 'priority',
    shortLabel: { en: 'Priority', de: 'Priorität' },
    title: { en: 'What matters most to you in this room?', de: 'Was ist dir in diesem Raum am wichtigsten?' },
    subtitle: {
      en: 'Matches the user priority weights from Better Thermostat 2.0’s 38-scenario controller benchmark.',
      de: 'Die Antworten entsprechen den Gewichtungen im Regler-Benchmark von Better Thermostat 2.0 mit 38 Szenarien.'
    },
    options: [
      {
        value: 'balanced',
        label: { en: 'Balanced Comfort, Battery & Energy', de: 'Komfort, Batterie & Energie in Balance' },
        badge: { en: 'Recommended', de: 'Empfohlen' },
        desc: {
          en: 'Steady room temperature with calm valve modulation (50 % comfort · 30 % valve longevity · 20 % energy).',
          de: 'Gleichmäßige Raumtemperatur bei ruhigem Ventil (50 % Komfort · 30 % Lebensdauer des Ventils · 20 % Energie).'
        },
        icon: 'scale'
      },
      {
        value: 'comfort_first',
        label: { en: 'Tightest Setpoint Precision (±0.2 °C)', de: 'So genau wie möglich am Soll (±0,2 °C)' },
        desc: {
          en: 'Closest temperature tracking and fastest recovery after disturbances, accepting more motor movement.',
          de: 'Folgt dem Soll am engsten und fängt Störungen am schnellsten ab. Dafür bewegt sich der Motor öfter.'
        },
        icon: 'target'
      },
      {
        value: 'longevity_first',
        label: { en: 'Maximum Battery Life & Quietest Valve', de: 'Längste Batterielaufzeit & leisestes Ventil' },
        desc: {
          en: 'Minimizes valve travel and radio commands — best for bedrooms, coin/AA batteries, and 868 MHz radios.',
          de: 'Möglichst wenig Ventilbewegung und Funkbefehle: am besten für Schlafzimmer, Knopfzellen, AA-Batterien und Funk mit 868 MHz.'
        },
        icon: 'battery'
      },
      {
        value: 'fast_heatup',
        label: { en: 'Fastest Warm-Up After Setbacks', de: 'Schnellstes Aufheizen nach einer Absenkung' },
        desc: {
          en: 'Prioritizes reaching comfort temperature briskly after night or away setbacks.',
          de: 'Nach einer Absenkung in der Nacht oder bei Abwesenheit ist der Raum möglichst schnell wieder warm.'
        },
        icon: 'trending'
      }
    ]
  },
  {
    id: 'extras',
    shortLabel: { en: 'Extras & v2', de: 'Extras & v2' },
    title: {
      en: 'Which optional sensors or v2.0 features do you use here?',
      de: 'Welche optionalen Sensoren oder Funktionen von v2.0 nutzt du hier?'
    },
    subtitle: {
      en: 'Toggle everything that applies to this room (or leave empty), then open your tailored Screen 1 & Screen 2 configuration.',
      de: 'Wähle alles aus, was auf diesen Raum zutrifft (oder nichts), und öffne dann deine passende Konfiguration für Seite 1 und Seite 2.'
    },
    multiSelect: true,
    options: [
      {
        value: 'window',
        label: { en: 'Window Contact Sensor(s)', de: 'Fensterkontakte' },
        desc: {
          en: 'Pauses heating automatically while airing the room, with debounce delays.',
          de: 'Pausiert das Heizen automatisch, während du lüftest. Wartezeiten filtern kurzes Öffnen heraus.'
        },
        icon: 'window'
      },
      {
        value: 'door',
        label: { en: 'Door Contact Sensor(s)', de: 'Türkontakte' },
        badge: { en: 'New in v2', de: 'Neu in v2' },
        desc: {
          en: 'Dedicated door input with separate open/close delays so normal walk-throughs never cut heating.',
          de: 'Eigener Eingang für Türen mit getrennten Wartezeiten beim Öffnen und Schließen. Wer nur durch die Tür geht, unterbricht das Heizen nicht.'
        },
        icon: 'door'
      },
      {
        value: 'outdoor',
        label: { en: 'Outdoor Sensor or Weather Entity', de: 'Außensensor oder Wetter-Entität' },
        desc: {
          en: 'Automatic 24h-smoothed Summer Mode shutoff with 1 °C hysteresis.',
          de: 'Automatische Abschaltung im Sommermodus, über 24 Stunden geglättet und mit 1 °C Hysterese.'
        },
        icon: 'cloud'
      },
      {
        value: 'cooler',
        label: { en: 'Air Conditioner / Cooling Device', de: 'Klimagerät zum Kühlen' },
        badge: { en: 'New in v2', de: 'Neu in v2' },
        desc: {
          en: 'Combines radiator heating and AC cooling in one entity with Min/Max preset temperature pairs.',
          de: 'Heizen mit dem Heizkörper und Kühlen mit dem Klimagerät in einer Entität, mit je einer Min- und Max-Temperatur pro Preset.'
        },
        icon: 'snowflake'
      },
      {
        value: 'schedules',
        label: { en: 'Weekly Schedules or Presence Setbacks', de: 'Wochenpläne oder Absenkung bei Abwesenheit' },
        desc: {
          en: 'Automate Comfort, Eco, Sleep, and Away temperatures via Better Thermostat presets and blueprints.',
          de: 'Die Presets und Blueprints von Better Thermostat wechseln automatisch zwischen den Temperaturen für Komfort, Eco, Schlafen und Abwesend.'
        },
        icon: 'calendar'
      },
      {
        value: 'secondary_heat',
        label: {
          en: 'Wood Stove / Fireplace, or Boiler DHW Pauses',
          de: 'Kaminofen oder Warmwasserpausen des Heizkessels'
        },
        desc: {
          en: 'Prevents AI self-learning drift while a stove heats the room or the boiler pauses for hot tap water.',
          de: 'Verhindert, dass die KI Falsches lernt, während ein Ofen den Raum heizt oder der Heizkessel für Warmwasser pausiert.'
        },
        icon: 'pause'
      },
      {
        value: 'child_lock',
        label: { en: 'Physical TRV Child Lock', de: 'Kindersicherung am TRV' },
        desc: {
          en: 'Locks or ignores manual button presses and knob turns on the radiator valve.',
          de: 'Sperrt oder ignoriert es, wenn jemand am Heizkörperthermostat Tasten drückt oder dreht.'
        },
        icon: 'lock'
      },
      {
        value: 'power_cut',
        label: {
          en: 'Seasonal Power Cut (Availability Guard)',
          de: 'Zeitweise ohne Strom (Verfügbarkeitswächter)'
        },
        desc: {
          en: 'Suppresses unavailable warnings and repairs while a heating circuit or relay is switched off.',
          de: 'Unterdrückt Warnungen und Reparaturmeldungen über nicht verfügbare Geräte, solange ein Heizkreis oder Relais abgeschaltet ist.'
        },
        icon: 'plug'
      }
    ]
  }
];
