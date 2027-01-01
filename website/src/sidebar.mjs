/** @param {string} label @param {string} german */
const inBoth = (label, german) => ({ label, translations: { de: german } });

// The site navigation. Starlight renders it as the sidebar and llms.txt lists
// the same groups in the same order, so a page added here shows up in both.
export const sidebar = [
  {
    ...inBoth("Start Here", "Erste Schritte"),
    items: [
      { ...inBoth("5-minute quickstart", "Schnellstart in 5 Minuten"), link: "/setup/getting-started/" },
      { ...inBoth("How it works & use cases", "So funktioniert es & Anwendungsfälle"), link: "/setup/use-cases/" },
      { ...inBoth("All functions", "Alle Funktionen"), link: "/setup/features/" },
      {
        ...inBoth("Setup dialog walkthrough", "Der Einrichtungsdialog Schritt für Schritt"),
        link: "/setup/configuration-walkthrough/",
      },
      { ...inBoth("Interactive Configurator", "Interaktiver Konfigurator"), link: "/setup/configurator/" },
      {
        ...inBoth("Recommended settings", "Empfohlene Einstellungen"),
        link: "/optimal-settings/recommended-settings/",
      },
    ],
  },
  {
    ...inBoth("Algorithms & Settings", "Algorithmen & Einstellungen"),
    items: [
      {
        ...inBoth("Calibration types & algorithms", "Kalibrierungstypen & Algorithmen"),
        link: "/calibration_algorithms/",
      },
      {
        ...inBoth("Quick algorithm selector", "Algorithmus schnell wählen"),
        link: "/optimal-settings/algorithm-selection/",
      },
      { ...inBoth("All settings reference", "Alle Einstellungen"), link: "/configuration/" },
      { ...inBoth("Presets", "Presets"), link: "/setup/presets/" },
      { ...inBoth("Presence", "Anwesenheit"), link: "/setup/presence/" },
      { ...inBoth("Entities & attributes", "Entitäten & Attribute"), link: "/setup/entities/" },
    ],
  },
  {
    ...inBoth("Schedules, Boiler & Automations", "Zeitpläne, Heizkessel & Automationen"),
    items: [
      {
        ...inBoth("Blueprints & schedules", "Blueprints & Zeitpläne"),
        link: "/setup/automation-blueprints/",
      },
      {
        ...inBoth("Central heating & boiler control", "Zentralheizung & Heizkessel steuern"),
        link: "/deep-explanations/central-heating-thermostat/",
      },
      { ...inBoth("Pausing learning", "Lernen pausieren"), link: "/setup/pause-learning/" },
      {
        ...inBoth("Releasing devices (manual control)", "Geräte freigeben (manuell steuern)"),
        link: "/setup/releasing-devices/",
      },
      { ...inBoth("Automation recipes", "Rezepte für Automationen"), link: "/setup/automation-recipes/" },
      {
        ...inBoth("Actions & conditions", "Aktionen & Bedingungen"),
        link: "/setup/actions-and-conditions/",
      },
    ],
  },
  {
    ...inBoth("Hardware & Compatibility", "Geräte & Kompatibilität"),
    items: [
      {
        ...inBoth("Works with Better Thermostat", "Works with Better Thermostat"),
        link: "/working-devices/works-with/",
      },
      {
        ...inBoth("Supported devices & compatibility", "Unterstützte Geräte & Kompatibilität"),
        link: "/working-devices/compatibility/",
      },
      {
        ...inBoth("Recommended TRVs & Zigbee", "Empfohlene TRVs & Zigbee"),
        link: "/working-devices/recommended-devices/",
      },
      { ...inBoth("Test your thermostat", "Teste dein Thermostat"), link: "/working-devices/device-test/" },
    ],
  },
  {
    ...inBoth("Troubleshooting & FAQ", "Fehlersuche & FAQ"),
    items: [
      { ...inBoth("Troubleshooting & FAQ", "Fehlersuche & FAQ"), link: "/faq/common-questions/" },
      {
        ...inBoth("Summer mode explained", "Der Sommermodus"),
        link: "/deep-explanations/summer-mode/",
      },
      {
        ...inBoth("Degraded mode & sensor fallback", "Eingeschränkter Modus & Ersatzsensor"),
        link: "/faq/degraded-mode/",
      },
      { ...inBoth("Window sensor", "Fenstersensor"), link: "/faq/window-sensor/" },
      { ...inBoth("Door sensor", "Türsensor"), link: "/faq/door-sensor/" },
      {
        ...inBoth("Missing entity & availability guard", "Fehlende Entität & Verfügbarkeitswächter"),
        link: "/faq/missing-entity/",
      },
      {
        ...inBoth("Target temperature not taken", "Solltemperatur wird nicht übernommen"),
        link: "/faq/setpoint-not-applied/",
      },
      {
        ...inBoth("Thermostat in multiple rooms", "Ein Thermostat in mehreren Räumen"),
        link: "/faq/shared-trv/",
      },
      {
        ...inBoth("Invalid external temperature", "Ungültige externe Temperatur"),
        link: "/faq/invalid-external-temperature/",
      },
      {
        ...inBoth("Calibration offset at its limit", "Kalibrierungsversatz an der Grenze"),
        link: "/faq/calibration-offset-at-limit/",
      },
      { ...inBoth("Debugging & diagnostics", "Debugging & Diagnosedaten"), link: "/faq/debugging/" },
    ],
  },
  {
    ...inBoth("Upgrading & Deep Dives", "Upgrade & Hintergründe"),
    items: [
      {
        ...inBoth("Upgrading from 1.9 to 2.0", "Upgrade von 1.9 auf 2.0"),
        link: "/setup/upgrading-to-2-0/",
      },
      {
        ...inBoth("Migrating legacy schedule actions", "Alte Zeitplan-Aktionen ablösen"),
        link: "/deep-explanations/schedule-and-night-mode/",
      },
      {
        ...inBoth("Virtual hydraulic balancing", "Virtueller hydraulischer Abgleich"),
        link: "/deep-explanations/hydraulic-balance/",
      },
      {
        ...inBoth("Data updates & radio limits", "Datenabruf & Funkgrenzen"),
        link: "/deep-explanations/data-updates/",
      },
      {
        ...inBoth("Removing Better Thermostat", "Better Thermostat entfernen"),
        link: "/setup/removing/",
      },
    ],
  },
  {
    ...inBoth("Internals (Developers)", "Interna (für Entwickler, englisch)"),
    collapsed: true,
    items: [{ autogenerate: { directory: "internals" } }],
  },
  {
    ...inBoth("Support", "Unterstützen"),
    link: "/support/",
  },
];
