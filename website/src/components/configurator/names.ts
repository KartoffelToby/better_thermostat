import type { Words } from '../../language/languages';

/**
 * The settings of the setup dialog under the names that Home Assistant shows.
 * The keys and the names are those of `config.step.user.data` and
 * `config.step.advanced.data` in the translations of the integration.
 */
export const settings = {
  thermostat: { en: 'The real thermostat', de: 'Das reale Thermostat' },
  cooler: { en: 'The cooling device (optional)', de: 'Klimagerät AC (optional)' },
  tolerance: {
    en: 'Tolerance, to prevent the thermostat from turning on and off too often',
    de: 'Toleranz, um zu verhindern, dass das Thermostat zu oft ein- und ausgeschaltet wird.'
  },
  window_sensors: { en: 'Window sensor', de: 'Fenstersensor(en)' },
  window_off_delay: {
    en: 'Delay before the thermostat should turn off when the window is opened',
    de: 'Wartezeit, bevor das Thermostat bei geöffnetem Fenster abgeschaltet wird.'
  },
  window_off_delay_after: {
    en: 'Delay before the thermostat should turn on when the window is closed',
    de: 'Wartezeit, bevor das Thermostat bei geschlossenem Fenster angeschaltet wird.'
  },
  door_sensors: { en: 'Door sensor', de: 'Türsensor(en)' },
  door_off_delay: {
    en: 'Delay before the thermostat should turn off when the door is opened',
    de: 'Wartezeit, bevor das Thermostat bei geöffneter Tür abgeschaltet wird.'
  },
  door_off_delay_after: {
    en: 'Delay before the thermostat should turn on when the door is closed',
    de: 'Wartezeit, bevor das Thermostat bei geschlossener Tür angeschaltet wird.'
  },
  outdoor_sensor: { en: 'Outdoor temperature sensor', de: 'Außentemperatursensor' },
  weather: { en: 'Weather entity to get the outdoor temperature', de: 'Die Wetter-Entität für die Außentemperatur.' },
  off_temperature: {
    en: 'The outdoor temperature when the thermostat should turn off',
    de: 'Außentemperatur, bei welcher das Thermostat abgeschaltet wird.'
  },
  availability_guard: { en: 'Availability guard', de: 'Verfügbarkeitswächter' },
  availability_guard_grace_seconds: {
    en: 'Grace period after the availability guard turns on',
    de: 'Karenzzeit nach dem Einschalten des Verfügbarkeitswächters'
  },
  presets: { en: 'Enabled Presets', de: 'Aktivierte Presets' },
  target_temp_step: { en: 'Target temperature step', de: 'Solltemperatur-Schritt' },
  calibration: { en: 'Calibration type', de: 'Kalibrierungstyp' },
  calibration_mode: { en: 'Calibration mode', de: 'Kalibrierungsmodus' },
  mpc_v2_plant_preset: { en: 'MPC v2 room size', de: 'MPC v2 Raumgröße' },
  protect_overheating: { en: 'Overheating protection?', de: 'Überhitzung verhindern?' },
  homematicip: {
    en: 'If you use HomematicIP, you should enable this to slow down the requests to prevent the duty cycle',
    de: 'Wenn du HomematicIP nutzt, solltest du diese Option aktivieren, um die Funk-Übertragung zu reduzieren.'
  },
  child_lock: {
    en: 'Ignore all inputs on the TRV like a child lock',
    de: 'Ignoriere alle manuellen Einstellungen am realen Thermostat (Kindersicherung).'
  },
  valve_maintenance: {
    en: 'If your thermostat has no own maintenance mode, you can use this one',
    de: 'Soll BT die Wartung des Thermostats übernehmen?'
  },
  heat_auto_swapped: {
    en: "If 'auto' means 'heat' for your TRV and you want to swap it",
    de: 'Tauscht die Modi auto und heat, falls diese bei dem realen Thermostat vertauscht sind.'
  }
} satisfies Record<string, Words>;

/** The options of `Calibration type`, from `selector.calibration_output`. */
export const calibrationTypes = {
  direct_valve_based: { en: 'Direct Valve Based', de: 'Direkte Ventilsteuerung' },
  target_temp_based: { en: 'Target Temperature Based', de: 'Zieltemperaturbasiert' },
  local_calibration_based: { en: 'Offset Based', de: 'Versatzbasiert' }
} satisfies Record<string, Words>;

/** The options of `Calibration mode` that the configurator recommends, from `selector.calibration_mode`. */
export const calibrationModes = {
  heating_power_calibration: { en: '(AI) Time Based (Default)', de: 'KI zeitbasiert (Standard)' },
  default: { en: 'External Sensor Offset Only', de: 'Nur externer Sensorversatz' },
  mpc_v2_calibration: { en: '(AI) MPC v2 (QP + Kalman, experimental)', de: '(KI) MPC v2 (QP + Kalman, experimentell)' },
  fix_calibration: { en: 'Aggressive', de: 'Aggressiv' },
  tpi_calibration: { en: 'TPI Controller', de: 'TPI-Regler' },
  pid_calibration: { en: 'PID Controller', de: 'PID-Regler' }
} satisfies Record<string, Words>;

/** The options of `MPC v2 room size`, from `selector.mpc_v2_plant_preset`. */
export const roomSizes = {
  auto: {
    en: 'Auto (medium room model, adapts to disturbances)',
    de: 'Automatisch (Modell eines mittleren Raums, passt sich an Störungen an)'
  },
  small_room: { en: 'Small room (~10 m², fast response)', de: 'Kleiner Raum (~10 m², schnelle Reaktion)' },
  medium_room: { en: 'Medium room (~20 m², standard)', de: 'Mittlerer Raum (~20 m², Standard)' },
  large_room: { en: 'Large room (~40 m², slow envelope)', de: 'Großer Raum (~40 m², träge Gebäudehülle)' }
} satisfies Record<string, Words>;

/** The options of `Enabled Presets` that the configurator recommends, from `selector.presets`. */
export const presets = {
  eco: { en: 'Eco', de: 'Eco' },
  comfort: { en: 'Comfort', de: 'Komfort' },
  sleep: { en: 'Sleep', de: 'Schlafen' },
  away: { en: 'Away', de: 'Abwesend' },
  boost: { en: 'Boost', de: 'Boost' }
} satisfies Record<string, Words>;

/** The entity `number.<trv>_valve_max_opening` on the device page. */
export const valveMaxOpening: Words = { en: 'Valve Max Opening', de: 'Maximale Ventilöffnung' };

/** The entity `switch.<room>_pause_learning` on the device page. */
export const pauseLearning: Words = { en: 'Pause Learning', de: 'Lernen pausieren' };

export type CalibrationType = keyof typeof calibrationTypes;
export type CalibrationMode = keyof typeof calibrationModes;
export type RoomSize = keyof typeof roomSizes;
