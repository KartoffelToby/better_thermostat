import type { Language, Words } from '../../language/languages';
import { tips, type Tip } from './checklist';
import {
  calibrationModes,
  calibrationTypes,
  presets,
  roomSizes,
  settings,
  type CalibrationMode,
  type CalibrationType,
  type RoomSize
} from './names';
import type { Answers, Extra } from './steps';
import { benchmarks, comparesWith, copiedHeadings, hints, reasons, resumesBelow, values } from './texts';

/** A setting of the setup dialog, what to enter there, and why. */
export interface SettingRow {
  field: Words;
  value: Words;
  hint: Words;
  highlight: boolean;
}

interface BenchmarkBars {
  comfort: number;
  actuator: number;
  energy: number;
}

interface Benchmark {
  label: Words;
  summary: Words;
  bars?: BenchmarkBars;
}

/** How Better Thermostat controls the room, and the mode that fits almost as well. */
interface Control {
  mode: CalibrationMode;
  alternative: CalibrationMode;
  reason: Words;
}

/** What the configurator recommends for a room, with its words in every language. */
interface Recommendation {
  calibrationType: Words;
  calibrationMode: Words;
  alternative: Words;
  roomSize?: Words;
  reason: Words;
  benchmark: Benchmark;
  screen1: SettingRow[];
  screen2: SettingRow[];
  tips: Tip[];
}

/** A room as the visitor described it. */
interface Room extends Answers {
  extras: readonly Extra[];
}

const has = ({ extras }: Room, extra: Extra): boolean => extras.includes(extra);
const isDirectValve = ({ trvSetup }: Room): boolean => trvSetup === 'z2m_direct' || trvSetup === 'shelly_blu';
const isHomematic = ({ trvSetup }: Room): boolean => trvSetup === 'homematic';
const isNativeLoop = ({ trvSetup }: Room): boolean => trvSetup === 'smart_internal';
const isCoarse = ({ sensorQuality }: Room): boolean => sensorQuality === 'coarse';
const isOversized = ({ emitterLayout }: Room): boolean => emitterLayout === 'oversized';
const isUnderfloor = ({ emitterLayout }: Room): boolean => emitterLayout === 'underfloor';

const mustBeQuiet = ({ priority, roomProfile }: Room): boolean =>
  priority === 'longevity_first' || roomProfile === 'bedroom_quiet';

const seesSpikesEarly = ({ roomProfile, sensorQuality, priority }: Room): boolean =>
  roomProfile === 'disturbance' && sensorQuality === 'fine' && priority === 'comfort_first';

const overshootsEasily = (room: Room): boolean =>
  isOversized(room) || room.roomProfile === 'well_insulated';

const needsCalmControl = (room: Room): boolean =>
  mustBeQuiet(room) || overshootsEasily(room) || isCoarse(room) || room.roomProfile === 'disturbance';

const warmsUpTooSlowly = (room: Room): boolean =>
  (room.roomProfile === 'cold_drafty' || room.priority === 'fast_heatup') &&
  !mustBeQuiet(room) &&
  !overshootsEasily(room);

function calibrationOf(room: Room): { type: CalibrationType; hint: Words } {
  if (isDirectValve(room)) return { type: 'direct_valve_based', hint: hints.directValve };
  if (room.trvSetup === 'setpoint_only' || isNativeLoop(room)) {
    return { type: 'target_temp_based', hint: hints.targetTemperature };
  }
  if (room.emitterLayout === 'single_covered') return { type: 'target_temp_based', hint: hints.coveredRadiator };
  return { type: 'local_calibration_based', hint: isHomematic(room) ? hints.homematicOffset : hints.offset };
}

const mpcV2 = (reason: Words, alternative: CalibrationMode): Control => ({
  mode: 'mpc_v2_calibration',
  alternative,
  reason
});
const tpi = (reason: Words, alternative: CalibrationMode): Control => ({ mode: 'tpi_calibration', alternative, reason });
const timeBased = (reason: Words): Control => ({
  mode: 'heating_power_calibration',
  alternative: 'tpi_calibration',
  reason
});

const underfloorControl = (room: Room): Control =>
  isDirectValve(room) && room.priority === 'comfort_first'
    ? mpcV2(reasons.slabMpc, 'heating_power_calibration')
    : timeBased(reasons.slabTimeBased);

function groupControl(room: Room): Control {
  if (!isDirectValve(room)) return tpi(reasons.groupTpi, 'heating_power_calibration');
  return mustBeQuiet(room)
    ? tpi(reasons.groupTpi, 'mpc_v2_calibration')
    : mpcV2(reasons.groupMpc, 'tpi_calibration');
}

function directValveControl(room: Room): Control {
  if (mustBeQuiet(room)) return tpi(reasons.quietDirectValve, 'mpc_v2_calibration');
  if (seesSpikesEarly(room)) return mpcV2(reasons.disturbedDirectValve, 'pid_calibration');
  return mpcV2(isCoarse(room) ? reasons.coarseDirectValve : reasons.directValve, 'tpi_calibration');
}

const homematicControl = (room: Room): Control =>
  needsCalmControl(room)
    ? tpi(reasons.homematicTpi, 'heating_power_calibration')
    : timeBased(reasons.homematicTimeBased);

function radiatorControl(room: Room): Control {
  if (warmsUpTooSlowly(room)) {
    return { mode: 'fix_calibration', alternative: 'heating_power_calibration', reason: reasons.slowWarmUp };
  }
  if (seesSpikesEarly(room)) {
    return { mode: 'pid_calibration', alternative: 'tpi_calibration', reason: reasons.suddenChanges };
  }
  if (!needsCalmControl(room)) return timeBased(reasons.everydayRoom);
  return tpi(isCoarse(room) ? reasons.coarseSensor : reasons.calmRoom, 'heating_power_calibration');
}

function controlOf(room: Room): Control {
  if (isNativeLoop(room)) return { mode: 'default', alternative: 'tpi_calibration', reason: reasons.nativeLoop };
  if (isUnderfloor(room)) return underfloorControl(room);
  if (room.emitterLayout === 'multi_trv') return groupControl(room);
  if (isDirectValve(room)) return directValveControl(room);
  return isHomematic(room) ? homematicControl(room) : radiatorControl(room);
}

const onEverySensor = (benchmark: Benchmark) => ({ fine: benchmark, coarse: benchmark });

/** The benchmark of each mode, on a fine sensor and on one that reports in steps of 0.5 °C. */
const benchmarkOf: Record<CalibrationMode, { fine: Benchmark; coarse: Benchmark }> = {
  heating_power_calibration: onEverySensor({
    ...benchmarks.timeBased,
    bars: { comfort: 63, actuator: 38, energy: 99 }
  }),
  default: onEverySensor({ ...benchmarks.nativeLoop, bars: { comfort: 44, actuator: 77, energy: 100 } }),
  fix_calibration: onEverySensor({ ...benchmarks.aggressive, bars: { comfort: 76, actuator: 14, energy: 86 } }),
  mpc_v2_calibration: { fine: benchmarks.mpcV2, coarse: benchmarks.mpcV2Coarse },
  tpi_calibration: {
    fine: { ...benchmarks.tpi, bars: { comfort: 67, actuator: 53, energy: 92 } },
    coarse: { ...benchmarks.tpi, bars: { comfort: 63, actuator: 78, energy: 90 } }
  },
  pid_calibration: {
    fine: { ...benchmarks.pid, bars: { comfort: 73, actuator: 68, energy: 86 } },
    coarse: { ...benchmarks.pid, bars: { comfort: 60, actuator: 38, energy: 73 } }
  }
};

function roomSizeOf(room: Room): RoomSize {
  if (room.roomProfile === 'compact_bath' || isOversized(room)) return 'small_room';
  if (isUnderfloor(room)) return 'large_room';
  return room.priority === 'fast_heatup' ? 'medium_room' : 'auto';
}

function toleranceOf(room: Room): { value: Words; hint: Words } {
  if (isUnderfloor(room)) return { value: values.halfDegreeTolerance, hint: hints.slabTolerance };
  if (isDirectValve(room) && room.priority === 'comfort_first') {
    return { value: values.fifthDegreeTolerance, hint: hints.tightTolerance };
  }
  const value = values.thirdDegreeTolerance;
  if (room.priority === 'longevity_first' || isHomematic(room)) return { value, hint: hints.calmTolerance };
  return { value, hint: isNativeLoop(room) ? hints.unusedTolerance : hints.tolerance };
}

/** The outdoor temperature that ends the heating season, and the one that starts it again. */
interface SummerMode {
  off: string;
  on: string;
}

const averageSummerMode: SummerMode = { off: '16 °C (~61 °F)', on: '15 °C (~59 °F)' };
const lateSummerMode: SummerMode = { off: '17 °C (~63 °F)', on: '16 °C (~61 °F)' };

const summerModeOf: Record<Answers['roomProfile'], SummerMode> = {
  living_standard: averageSummerMode,
  bedroom_quiet: averageSummerMode,
  well_insulated: { off: '15 °C (~59 °F)', on: '14 °C (~57 °F)' },
  disturbance: averageSummerMode,
  cold_drafty: lateSummerMode,
  compact_bath: lateSummerMode
};

const everywhere = (text: string): Words => ({ en: text, de: text });

const joined = (parts: readonly Words[], between: string): Words => ({
  en: parts.map(({ en }) => en).join(between),
  de: parts.map(({ de }) => de).join(between)
});

const row = (field: Words, value: Words, hint: Words, highlight = false): SettingRow => ({
  field,
  value,
  hint,
  highlight
});

const when = <Part>(applies: boolean, ...parts: Part[]): Part[] => (applies ? parts : []);

function presetsOf(room: Room): Words {
  const daily = [presets.eco, presets.comfort];
  const scheduled = when(has(room, 'schedules'), presets.sleep, presets.away);
  const bathroom = when(has(room, 'schedules') && room.roomProfile === 'compact_bath', presets.boost);
  return joined([...daily, ...scheduled, ...bathroom], ', ');
}

function screen1Of(room: Room): SettingRow[] {
  const tolerance = toleranceOf(room);
  const summerMode = summerModeOf[room.roomProfile];
  return [
    ...when(has(room, 'cooler'), row(settings.cooler, values.cooler, hints.cooler, true)),
    row(settings.tolerance, tolerance.value, tolerance.hint, true),
    ...when(
      has(room, 'window'),
      row(settings.window_sensors, values.windowSensor, hints.windowSensor),
      row(settings.window_off_delay, everywhere('00:02:00 (2 min)'), hints.windowOpened),
      row(settings.window_off_delay_after, everywhere('00:03:00 (3 min)'), hints.windowClosed)
    ),
    ...when(
      has(room, 'door'),
      row(settings.door_sensors, values.doorSensor, hints.doorSensor),
      row(settings.door_off_delay, everywhere('00:02:30 (2 min 30 s)'), hints.doorOpened),
      row(settings.door_off_delay_after, everywhere('00:01:30 (1 min 30 s)'), hints.doorClosed)
    ),
    ...when(
      has(room, 'outdoor'),
      row(joined([settings.outdoor_sensor, settings.weather], ' / '), values.outdoorSensor, hints.outdoorSensor),
      row(settings.off_temperature, everywhere(summerMode.off), resumesBelow(summerMode.on), true)
    ),
    ...when(
      has(room, 'power_cut'),
      row(settings.availability_guard, values.powerSwitch, hints.availabilityGuard),
      row(settings.availability_guard_grace_seconds, everywhere('00:02:00 (2 min)'), hints.gracePeriod)
    ),
    row(settings.presets, presetsOf(room), has(room, 'cooler') ? hints.presetPairs : hints.presets),
    isHomematic(room)
      ? row(settings.target_temp_step, values.halfDegree, hints.halfDegreeSteps)
      : row(settings.target_temp_step, values.automatic, hints.naturalSteps)
  ];
}

function maintenanceOf(room: Room): SettingRow {
  const field = settings.valve_maintenance;
  if (isHomematic(room) || isNativeLoop(room)) return row(field, values.off, hints.maintenanceBuiltIn);
  return has(room, 'outdoor')
    ? row(field, values.on, hints.maintenanceNeeded)
    : row(field, values.off, hints.maintenanceOptional);
}

const trimsResidualHeat = (mode: CalibrationMode): boolean =>
  mode === 'heating_power_calibration' || mode === 'fix_calibration';

function screen2Of(room: Room, { mode, alternative }: Control): SettingRow[] {
  const { type, hint } = calibrationOf(room);
  return [
    row(settings.calibration, calibrationTypes[type], hint, true),
    row(settings.calibration_mode, calibrationModes[mode], comparesWith(calibrationModes[alternative]), true),
    ...when(
      mode === 'mpc_v2_calibration',
      row(settings.mpc_v2_plant_preset, roomSizes[roomSizeOf(room)], hints.roomSize, true)
    ),
    row(
      settings.protect_overheating,
      values.on,
      trimsResidualHeat(mode) ? hints.overheatingActive : hints.overheatingIdle
    ),
    ...when(isHomematic(room), row(settings.homematicip, values.on, hints.homematic, true)),
    ...when(has(room, 'child_lock'), row(settings.child_lock, values.on, hints.childLock)),
    maintenanceOf(room)
  ];
}

const hardwareTips: Partial<Record<Answers['trvSetup'], Tip>> = {
  shelly_blu: tips.shellyBlu,
  z2m_direct: tips.sonoffFirmware,
  homematic: tips.homematicOffset,
  z2m_offset: tips.swappedModes
};

function tipsOf(room: Room): Tip[] {
  const hardware = hardwareTips[room.trvSetup];
  const found = [
    ...(hardware ? [hardware] : []),
    ...when(calibrationOf(room).type === 'target_temp_based', tips.highDisplay),
    ...when(isOversized(room) && isDirectValve(room), tips.oversizedRadiator),
    ...when(room.emitterLayout === 'multi_trv', isDirectValve(room) ? tips.severalDirectValves : tips.severalTrvs),
    ...when(isUnderfloor(room), tips.gentleSetbacks),
    ...when(isUnderfloor(room) && isCoarse(room), tips.coarseSensorOnSlab),
    ...when(has(room, 'secondary_heat'), tips.pauseLearning),
    ...when(has(room, 'schedules'), tips.schedules),
    ...when(has(room, 'window') || has(room, 'door'), tips.severalContacts)
  ];
  return found.length > 0 ? found : [tips.firstCycles];
}

/** Recommends the settings for a room. It decides once, so every language shows the same ones. */
export function recommend(answers: Answers, extras: readonly Extra[]): Recommendation {
  const room: Room = { ...answers, extras };
  const control = controlOf(room);
  const { mode, alternative, reason } = control;
  return {
    calibrationType: calibrationTypes[calibrationOf(room).type],
    calibrationMode: calibrationModes[mode],
    alternative: calibrationModes[alternative],
    roomSize: mode === 'mpc_v2_calibration' ? roomSizes[roomSizeOf(room)] : undefined,
    reason,
    benchmark: benchmarkOf[mode][isCoarse(room) ? 'coarse' : 'fine'],
    screen1: screen1Of(room),
    screen2: screen2Of(room, control),
    tips: tipsOf(room)
  };
}

/** The recommendation as plain text, for a note beside the setup dialog. */
export function copiedChecklist({ screen1, screen2, tips }: Recommendation, language: Language): string {
  const title = copiedHeadings.title[language];
  const lineOf = ({ field, value }: SettingRow) => `- ${field[language].replace(/\.$/, '')}: ${value[language]}`;
  return [
    title,
    '='.repeat(title.length),
    '',
    copiedHeadings.screen1[language],
    ...screen1.map(lineOf),
    '',
    copiedHeadings.screen2[language],
    ...screen2.map(lineOf),
    '',
    copiedHeadings.tips[language],
    ...tips.map(({ copied }) => `- ${copied[language]}`)
  ].join('\n');
}
