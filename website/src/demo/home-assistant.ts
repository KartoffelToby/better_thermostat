import { presetNames, setMode, setPreset, setTarget, type LivingRoom, type Preset } from "./living-room";

/** The name of the one thermostat in the demo's Home Assistant. */
export const thermostat = "climate.living_room";

const targetPresetOffOn = 1 | 16 | 128 | 256;
const words: Record<string, string> = { heating: "Heating", idle: "Idle", off: "Off", heat: "Heat" };

function entityOf(room: LivingRoom) {
  return {
    entity_id: thermostat,
    state: room.mode,
    attributes: {
      friendly_name: "Living room",
      hvac_modes: ["heat", "off"],
      hvac_action: room.action,
      preset_modes: ["none", ...presetNames],
      preset_mode: room.preset,
      temperature: room.target,
      current_temperature: Math.round(room.room * 10) / 10,
      current_humidity: 46,
      min_temp: 12,
      max_temp: 26,
      target_temp_step: 0.5,
      supported_features: targetPresetOffOn,
      call_for_heat: room.callForHeat,
      window_open: room.windowOpen,
      door_open: false,
      degraded_mode: false,
    },
  };
}
type Entity = ReturnType<typeof entityOf>;

interface Call {
  temperature?: number;
  hvac_mode?: LivingRoom["mode"];
  preset_mode?: Preset | "none";
}

/** What the cards ask Home Assistant to do, as a change of the room. */
export function called(room: LivingRoom, service: string, { temperature, hvac_mode, preset_mode }: Call): LivingRoom {
  if (service === "set_temperature" && temperature !== undefined) return setTarget(room, temperature);
  if (service === "set_hvac_mode" && hvac_mode) return setMode(room, hvac_mode);
  if (service === "set_preset_mode" && preset_mode) return setPreset(room, preset_mode);
  if (service === "turn_on") return setMode(room, "heat");
  if (service === "turn_off") return setMode(room, "off");
  return room;
}

function formatted(entity: Entity, attribute: keyof Entity["attributes"], value: unknown = entity.attributes[attribute]): string {
  if (attribute === "current_temperature") return `${Number(value).toFixed(1)} °C`;
  if (attribute === "current_humidity") return `${String(value)} %`;
  return words[String(value)] ?? String(value);
}

/** Everything the cards read from Home Assistant, for one thermostat. It stays the same between two states. */
export function homeAssistant(onCall: (service: string, data: Call) => void) {
  const unchanging = {
    config: { unit_system: { temperature: "°C" }, version: "2026.1.0" },
    locale: { language: "en", number_format: "language", time_format: "language" },
    language: "en",
    themes: { darkMode: true, themes: {}, default_theme: "default" },
    translationMetadata: { translations: {} },
    entities: {},
    devices: {},
    areas: {},
    floors: {},
    connected: true,
    localize: (key: string) => (key.endsWith("show_more_info") ? "More" : ""),
    hassUrl: (path: string) => path,
    formatEntityState: ({ state }: Entity) => words[state] ?? state,
    formatEntityAttributeValue: formatted,
    callService: (_domain: string, service: string, data: Call) => {
      onCall(service, data);
      return Promise.resolve();
    },
  };
  return (room: LivingRoom) => ({ ...unchanging, states: { [thermostat]: entityOf(room) } });
}
