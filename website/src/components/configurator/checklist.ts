import { html, type TemplateResult } from 'lit';
import type { Language, Words } from '../../language/languages';
import { calibrationTypes, pauseLearning, presets, settings, valveMaxOpening } from './names';

/** A tip on the result page, and the line that stands for it in the copied checklist. */
export interface Tip {
  shown: Readonly<Record<Language, TemplateResult>>;
  copied: Words;
}

const { target_temp_based: target, local_calibration_based: offset } = calibrationTypes;

const sameModeOnEveryTrv = {
  en: html`<strong>Multi-TRV room tip:</strong> On Screen 1, select all radiators of this room in <code>${settings.thermostat.en}</code>. Screen 2 will appear once per TRV—apply the same <code>${settings.calibration_mode.en}</code> to each valve`,
  de: html`<strong>Tipp für mehrere TRVs:</strong> Wähle auf Seite 1 unter <code>${settings.thermostat.de}</code> alle Heizkörper dieses Raums aus. Seite 2 erscheint für jedes TRV einmal. Stelle dort jedes Mal denselben <code>${settings.calibration_mode.de}</code> ein`
};

const sameModeOnEveryTrvCopied: Words = {
  en: `Multi-TRV Room: Select all TRVs in "${settings.thermostat.en}" on Screen 1; Screen 2 repeats once per TRV.`,
  de: `Raum mit mehreren TRVs: Wähle auf Seite 1 alle TRVs unter „${settings.thermostat.de}“ aus. Seite 2 erscheint für jedes TRV einmal.`
};

/** What is left to do besides the two screens of the setup dialog. */
export const tips = {
  shellyBlu: {
    shown: {
      en: html`<strong>Shelly BLU TRV pre-flight (mandatory):</strong> In the Shelly app, enable <em>External temperature / Disable internal control</em> and run the physical <strong>Valve Calibration</strong> routine before adding it—otherwise the valve rejects commands with <code>invalid_valve_calibration</code>. (<a href="/working-devices/compatibility/">Compatibility guide</a>)`,
      de: html`<strong>Shelly BLU TRV vorbereiten (Pflicht):</strong> Schalte in der Shelly-App <em>die externe Temperatur ein und die interne Regelung ab</em> und lass die <strong>Ventilkalibrierung</strong> am Gerät laufen, bevor du es hinzufügst. Sonst lehnt das Ventil Befehle mit <code>invalid_valve_calibration</code> ab. (<a href="/de/working-devices/compatibility/">Hinweise zur Kompatibilität</a>)`
    },
    copied: {
      en: 'Shelly BLU TRV: Enable External temperature / Disable internal control and run physical Valve Calibration in the Shelly app first.',
      de: 'Shelly BLU TRV: Schalte zuerst in der Shelly-App die externe Temperatur ein und die interne Regelung ab, und lass die Ventilkalibrierung laufen.'
    }
  },
  sonoffFirmware: {
    shown: {
      en: html`<strong>Sonoff TRVZB firmware check:</strong> If using a Sonoff <code>TRVZB</code> (Gen 1), ensure firmware is updated to <strong>v1.3.0+</strong> in Zigbee2MQTT so direct <code>0–100 %</code> valve opening modulates linearly without wide deadbands. (<a href="/working-devices/compatibility/">Compatibility guide</a>)`,
      de: html`<strong>Firmware des Sonoff TRVZB prüfen:</strong> Nutzt du ein Sonoff <code>TRVZB</code> (Gen 1), bring seine Firmware in Zigbee2MQTT auf <strong>v1.3.0 oder neuer</strong>. Dann folgt das Ventil bei direkter Steuerung linear von <code>0–100 %</code>, ohne breite Totbänder. (<a href="/de/working-devices/compatibility/">Hinweise zur Kompatibilität</a>)`
    },
    copied: {
      en: 'Direct-Valve TRV: Ensure Sonoff TRVZB is on firmware v1.3.0+ in Zigbee2MQTT.',
      de: 'TRV mit direktem Ventil: Das Sonoff TRVZB braucht in Zigbee2MQTT die Firmware v1.3.0 oder neuer.'
    }
  },
  homematicOffset: {
    shown: {
      en: html`<strong>OpenCCU offset channel:</strong> To use <code>${offset.en}</code>, un-ignore the hidden <code>select.&lt;trv&gt;_temperature_offset</code> entity in Home Assistant. If using the HomematicIP Cloud Access Point without an offset entity, pick <code>${target.en}</code> instead.`,
      de: html`<strong>Offset-Kanal in OpenCCU:</strong> Für <code>${offset.de}</code> darf Home Assistant die versteckte Entität <code>select.&lt;trv&gt;_temperature_offset</code> nicht mehr ignorieren. Nutzt du den HomematicIP Cloud Access Point und hast keine Entität für den Offset, wähle stattdessen <code>${target.de}</code>.`
    },
    copied: {
      en: `HomematicIP / OpenCCU: Un-ignore select.<trv>_temperature_offset for ${offset.en}, or use ${target.en}.`,
      de: `HomematicIP / OpenCCU: Hebe für ${offset.de} das Ignorieren von select.<trv>_temperature_offset auf, oder nutze ${target.de}.`
    }
  },
  swappedModes: {
    shown: {
      en: html`<strong>Tuya / Moes mode quirk check:</strong> If your TRV’s heating mode in Zigbee2MQTT is named <code>auto</code> instead of <code>heat</code> (common on <code>BHT-002</code> / some <code>TS0601</code> units), turn <strong>On</strong> <em>"${settings.heat_auto_swapped.en}"</em> on Screen 2.`,
      de: html`<strong>Vertauschte Modi bei Tuya / Moes prüfen:</strong> Heißt der Heizmodus deines TRV in Zigbee2MQTT <code>auto</code> statt <code>heat</code> (üblich beim <code>BHT-002</code> und bei manchen <code>TS0601</code>), stelle auf Seite 2 <em>„${settings.heat_auto_swapped.de}“</em> auf <strong>Ein</strong>.`
    },
    copied: {
      en: "Zigbee2MQTT Offset TRV: Enable \"If 'auto' means 'heat'...\" on Screen 2 only if your TRV uses 'auto' as its normal heating mode.",
      de: 'Zigbee2MQTT-TRV mit Offset: Schalte „Tauscht die Modi auto und heat …“ auf Seite 2 nur ein, wenn dein TRV normalerweise im Modus „auto“ heizt.'
    }
  },
  highDisplay: {
    shown: {
      en: html`<strong>Normal TRV display behavior:</strong> Seeing <code>26 °C</code> or <code>30 °C</code> temporarily on the radiator’s physical LCD while heating is completely expected in <code>${target.en}</code>—Better Thermostat lowers it automatically as your room reaches target.`,
      de: html`<strong>Hohe Werte auf dem TRV-Display sind normal:</strong> Bei <code>${target.de}</code> zeigt das Display am Heizkörper beim Heizen vorübergehend <code>26 °C</code> oder <code>30 °C</code>. Better Thermostat senkt den Wert von selbst, wenn dein Raum das Soll erreicht.`
    },
    copied: {
      en: `${target.en}: Temporary high numbers (26–30 °C) on the TRV LCD during active heating are normal.`,
      de: `${target.de}: Hohe Werte (26–30 °C) auf dem TRV-Display sind beim Heizen vorübergehend normal.`
    }
  },
  oversizedRadiator: {
    shown: {
      en: html`<strong>Cap oversized radiator power:</strong> Open the Better Thermostat device page in Home Assistant and lower <code>${valveMaxOpening.en}</code> to <strong>60–75 %</strong> for virtual hydraulic balancing. (<a href="/deep-explanations/hydraulic-balance/">Hydraulic balancing guide</a>)`,
      de: html`<strong>Zu großen Heizkörper begrenzen:</strong> Öffne in Home Assistant die Geräteseite von Better Thermostat und senke <code>${valveMaxOpening.de}</code> auf <strong>60–75 %</strong>. Das wirkt wie ein virtueller hydraulischer Abgleich. (<a href="/de/deep-explanations/hydraulic-balance/">Mehr zum hydraulischen Abgleich</a>)`
    },
    copied: {
      en: `Device Page: Lower ${valveMaxOpening.en} to 60–75 % to tame the oversized radiator.`,
      de: `Geräteseite: Senke ${valveMaxOpening.de} auf 60–75 %, um den zu großen Heizkörper zu bremsen.`
    }
  },
  severalTrvs: {
    shown: {
      en: html`${sameModeOnEveryTrv.en}.`,
      de: html`${sameModeOnEveryTrv.de}.`
    },
    copied: sameModeOnEveryTrvCopied
  },
  severalDirectValves: {
    shown: {
      en: html`${sameModeOnEveryTrv.en}, and cap any oversized radiator via its per-TRV <code>${valveMaxOpening.en}</code> slider.`,
      de: html`${sameModeOnEveryTrv.de}, und begrenze einen zu großen Heizkörper mit dem Schieberegler <code>${valveMaxOpening.de}</code> seines TRV.`
    },
    copied: sameModeOnEveryTrvCopied
  },
  gentleSetbacks: {
    shown: {
      en: html`<strong>Keep setbacks gentle on slabs:</strong> Limit night or ${presets.eco.en} setbacks to <strong>1.0–1.5 °C</strong> below ${presets.comfort.en} so reheating the high-mass slab does not overshoot in the morning.`,
      de: html`<strong>Nur sanft absenken:</strong> Senke nachts oder mit ${presets.eco.de} höchstens <strong>1,0–1,5 °C</strong> unter ${presets.comfort.de} ab. Dann schwingt die schwere Bodenplatte nicht über, wenn sie morgens wieder aufheizt.`
    },
    copied: {
      en: `Underfloor / Cast-Iron: Keep night setbacks within 1.0–1.5 °C of daytime ${presets.comfort.en}.`,
      de: `Fußbodenheizung / Gusseisen: Senke nachts höchstens 1,0–1,5 °C unter ${presets.comfort.de} ab.`
    }
  },
  coarseSensorOnSlab: {
    shown: {
      en: html`<strong>Coarse sensor + slab warning:</strong> A <code>0.5–1.0 °C</code> room sensor updates too slowly for small <code>1 °C</code> setpoint steps on underfloor heating—consider upgrading to a <code>0.1 °C</code> room thermometer.`,
      de: html`<strong>Achtung, grober Sensor und träge Heizung:</strong> Ein Raumsensor mit <code>0,5–1,0 °C</code> meldet zu langsam, wenn du das Soll einer Fußbodenheizung in kleinen Schritten von <code>1 °C</code> änderst. Nimm besser ein Raumthermometer mit <code>0,1 °C</code>.`
    },
    copied: {
      en: 'Sensor upgrade recommended: Use a 0.1 °C sensor for small setpoint steps on underfloor heating.',
      de: 'Besserer Sensor empfohlen: Nimm bei einer Fußbodenheizung für kleine Schritte am Soll einen Sensor mit 0,1 °C.'
    }
  },
  pauseLearning: {
    shown: {
      en: html`<strong>Freeze AI learning during stove / DHW windows:</strong> Toggle <code>switch.&lt;room&gt;_pause_learning</code> (or import the ready-made <strong>${pauseLearning.en}</strong> blueprints) whenever a wood stove is lit or your boiler diverts to hot tap water. (<a href="/setup/pause-learning/">Pausing learning guide</a>)`,
      de: html`<strong>KI bei Ofen und Warmwasser nicht lernen lassen:</strong> Schalte <code>switch.&lt;room&gt;_pause_learning</code> ein (oder importiere die fertigen Blueprints für <strong>${pauseLearning.de}</strong>), wenn ein Kaminofen brennt oder dein Heizkessel gerade Warmwasser bereitet. (<a href="/de/setup/pause-learning/">So pausierst du das Lernen</a>)`
    },
    copied: {
      en: `${pauseLearning.en}: Automate switch.<room>_pause_learning during wood-stove heat or boiler DHW pauses.`,
      de: `${pauseLearning.de}: Schalte switch.<room>_pause_learning automatisch ein, während der Kaminofen heizt oder der Heizkessel Warmwasser bereitet.`
    }
  },
  schedules: {
    shown: {
      en: html`<strong>Automate your presets:</strong> Set your desired temperatures on the device page’s <code>${presets.eco.en}</code>, <code>${presets.comfort.en}</code>, <code>${presets.sleep.en}</code>, and <code>${presets.away.en}</code> number entities, then import the official <a href="/setup/automation-blueprints/">Weekly Schedule &amp; Presence Blueprints</a> (never let an external schedule overwrite calibration offsets).`,
      de: html`<strong>Presets automatisch umschalten:</strong> Stelle auf der Geräteseite deine Temperaturen für <code>${presets.eco.de}</code>, <code>${presets.comfort.de}</code>, <code>${presets.sleep.de}</code> und <code>${presets.away.de}</code> ein. Importiere dann die offiziellen <a href="/de/setup/automation-blueprints/">Blueprints für Wochenplan und Anwesenheit</a>. Lass nie einen externen Zeitplan die Offsets der Kalibrierung überschreiben.`
    },
    copied: {
      en: 'Schedules: Configure preset temperatures on the device page and drive them via Weekly Schedule / Presence blueprints.',
      de: 'Zeitpläne: Stelle die Temperaturen der Presets auf der Geräteseite ein und schalte sie mit den Blueprints für Wochenplan / Anwesenheit um.'
    }
  },
  severalContacts: {
    shown: {
      en: html`<strong>Multiple contacts on one input?</strong> Combine 2+ window contacts (or 2+ door contacts) in <strong>Settings → Devices &amp; Services → Helpers → + Create Helper → Group → Binary sensor group</strong> with <code>All entities</code> turned <strong>Off</strong>.`,
      de: html`<strong>Mehrere Kontakte an einem Eingang?</strong> Fasse zwei oder mehr Fensterkontakte (oder Türkontakte) unter <strong>Einstellungen → Geräte &amp; Dienste → Helfer → + Helfer erstellen → Gruppe → Binärsensor-Gruppe</strong> zusammen und lass <code>Alle Entitäten</code> auf <strong>Aus</strong>.`
    },
    copied: {
      en: 'Multiple window/door sensors: Combine via a Home Assistant Binary sensor group Helper (All entities = Off).',
      de: 'Mehrere Fenster- oder Türsensoren: Fasse sie in Home Assistant mit einem Helfer vom Typ Binärsensor-Gruppe zusammen (Alle Entitäten = Aus).'
    }
  },
  firstCycles: {
    shown: {
      en: html`<strong>Give learning a few cycles:</strong> Place your external room sensor at chest height away from direct radiator draft or sunlight, and avoid manual tweaks during the first few heating cycles.`,
      de: html`<strong>Gib dem Lernen ein paar Zyklen Zeit:</strong> Stelle deinen externen Raumsensor auf Brusthöhe auf, nicht in der warmen Luft des Heizkörpers und nicht in der Sonne. Ändere in den ersten Heizzyklen nichts von Hand.`
    },
    copied: {
      en: 'Place room sensor away from radiator draft/sunlight and allow a few heating cycles to settle.',
      de: 'Stelle den Raumsensor nicht in die warme Luft des Heizkörpers oder in die Sonne und warte ein paar Heizzyklen ab.'
    }
  }
} satisfies Record<string, Tip>;
