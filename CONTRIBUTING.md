# Contributing to Better Thermostat

:+1::tada: First off, thanks for taking the time to contribute! :tada::+1:

The following is a set of guidelines for contributing to Better Thermostat. These are mostly guidelines, not rules. Use your best judgment, and feel free to propose changes to this
document in a pull request.

## Development

#### Requirements
- VSCode
- Docker
- Devcontainer Extension

#### Setup
1. Clone the repository
2. Open the repository in VSCode
3. Click on the green button in the bottom left corner and select "Reopen in Container"
4. Wait for the container to build
5. Open Task Runner and run "Run Home Assistant on port 9123"
6. Open the browser and go to http://localhost:9123 -> Inital DEV HA Setup


#### Nice to know

- Debugging is possible with the VSCode Debugger. Just run the HomeAssistant in Debugger and open your browser to http://localhost:9123 (No task run needed)
- Update your local in devcontainer configuration.yaml to the current version of the repository to get the latest changes. -> Run "Sync configuration.yaml (Override local)" in Task Runner
- Test BT in a specific HA version -> Run "Install a specific version of Home Assistant" in Task Runner and the version you want to test in the terminal prompt.
- Test BT with the latest HA version -> Run "upgrade Home Assistant to latest dev" in Task Runner

## Home Assistant version

The minimum Home Assistant release is the `homeassistant>=` floor in
`pyproject.toml`. `MIN_HOME_ASSISTANT_VERSION` in
`custom_components/better_thermostat/utils/const.py`, `hacs.json`, the
requirement line in `README.md` and every "Home Assistant X or newer" in
`docs/` name the same release, and
`tests/gates/test_release_metadata.py` fails while one of them differs. Raising
the floor means editing all of them in the same pull request.

## Python version

The floor is Python 3.14.2, inherited from Home Assistant: `hacs.json` names the
minimum core release, and that release declares `Requires-Python: >=3.14.2`.
`pyproject.toml` repeats the floor for the tooling, in `requires-python`, in
ruff's `target-version = "py314"`, and in the pyrefly and pyright settings.

The code uses the grammar 3.14 allows. An `except` clause that binds no name
lists its types bare, as [PEP 758](https://peps.python.org/pep-0758/) permits
since 3.14:

```python
except TypeError, ValueError:
```

Both types are caught. Python 3.13 and older reject the line with
`SyntaxError: multiple exception types must be parenthesized`, so a checker or
an editor that flags it is running below the floor. Two contributors have read
it as Python 2 instead, where the name after the comma would have been the bound
exception. No Python 3 ever did that, and adding the parentheses back changes no
behaviour.

## Architecture

Better Thermostat separates a pure decision core from an imperative shell.
The core computes *what* every TRV should do; the shell observes Home
Assistant and performs the device writes.

### The core (`custom_components/better_thermostat/core/`)

The core imports no Home Assistant code, performs no IO, and reads no
clocks; time arrives inside its inputs. Its heart is one function:

```text
decide(snapshot, state) -> (desired, state')
```

- `snapshot.py` — `WorldSnapshot`: the immutable observation of one control
  cycle (temperatures, modes, environment, per-TRV reported state).
- `desired.py` — `DesiredState` / `TrvDesired`: the intent per TRV
  (mode, setpoint, valve percent, offset). Intent, not commands.
- `decide.py` — the precedence cascade: released devices → lifecycle &
  maintenance gate → mode OFF → open window or door → call-for-heat → heating. Reachability
  is an address filter applied across it rather than a cascade tier;
  unreachable TRVs are dropped from the commanded set, and so are TRVs
  the user released on their own (with every TRV released the release
  tier's block applies, while the cooler stays controlled). `decide()` never
  mutates its input state, it returns a successor state.
- `fsm/` — one small state machine per concern (*region*): `window`
  (debounced open/closed; instantiated twice, as the window and the door
  region), `maintenance` (valve exercise with a liveness
  bound), `lifecycle` (startup/running/stopped), `mode`, `boost` (when a
  running boost ends by itself), `quiet_valve` (when the valve is set
  while Sleep keeps it still), `control_mode`
  (the fail-soft ladder OPTIMAL → SENSOR_FALLBACK → HOLD), `reachability`
  (per-TRV online/offline with retry backoff). `presence` (present, away,
  warming up) lives there too, but outside the `KernelState`, because the
  flight recorder exports that. Regions gate; controllers
  compute. Regions never read each other's internals.
- `safety.py` — the safety hull: clamps every outgoing setpoint, offset,
  and valve percentage to device limits and the frost floor. Every device
  write passes through it.
- `watchdog.py` — detects a silently stalled control loop.
- `recorder.py` — the flight recorder: a bounded ring of
  (snapshot, pre-decide state, desired) tuples. Exported in the HA
  diagnostics download; `replay()` re-runs an exported tuple through the
  kernel deterministically.
- `clock.py` — the `Clock` protocol plus a deterministic `FakeClock` for
  tests and replay.
- `calibrator.py` — the contract calibration strategies implement
  (capabilities, health).

### The shell

- `utils/snapshot.py` — `build_snapshot()`: the single seam that flattens
  entity attributes and HA states into a `WorldSnapshot`.
- `utils/controlling.py` — `compute_control_cycle()` (one observation and
  decision per cycle, recorded once), `control_trv()` (translates intent
  into adapter calls), the per-TRV/per-channel write budget (minimum
  spacing between non-safety writes), and `reconcile_tick()` (periodic:
  re-converges devices whose reported state diverged from the intent).
- `utils/scheduler.py` — `request_control_cycle()`: the only way to ask
  for a control cycle; requests coalesce.
- `climate.py` — the entity: HA lifecycle, event listeners, persistence
  (via `utils/state_manager.py`), and the kernel state it threads through
  the cycles.

### Control cycles: pulled, not polled

A control cycle is one pass of `build_snapshot() → decide() → apply`.
The snapshot is built fresh per cycle rather than kept as a maintained
cache, so a decision always sees one coherent world; reactivity comes from
events, user actions, and the five-minute ticks each *requesting* a
cycle (requests coalesce). A cycle writes only differences;
safety-relevant writes go out immediately, everything else is spaced by
the 30-second per-channel write budget. The full trigger and write
model, the regions, the fail-soft ladder, and the test strategy are
documented in depth under [docs/internals/](docs/internals/architecture.md)
(published at better-thermostat.org under *Internals*).

### Where new logic goes

A new rule about *what should happen* (a gate, a precedence, a mode)
belongs in the core: extend `decide()` or a region, with pure unit tests.
New *device interaction* belongs in the shell behind the existing
boundaries. Writes go through the safety hull and the write budget, and
cycles are requested through the scheduler. The shell applies intent; it
does not second-guess the kernel after `decide()` ran.

Run the test suite with `uv run pytest tests/`.

## How Can I Contribute?

### Which branch a pull request targets

Open pull requests against `develop`, which is what ships as the next
release. `1.9` is no longer supported and takes no pull requests. Never target
`master`: it carries releases and only receives pull requests from `develop`. GitHub
offers `master` as the default base, so change it when you open the pull
request.

## New Adapter

If you want to add a new adapter, please create a new Python file with the name of the adapter in the adapters folder. The file should contain all functions found in the generic.py. If your adapter needs special handling for one of the base functions, override it, if you can use generic functions, use them like:

```python
async def set_temperature(self, entity_id, temperature):
    """Set new target temperature."""
    return await generic_set_temperature(self, entity_id, temperature)
```

## Translations

See the [translation contributor guide](custom_components/better_thermostat/translations/README.md) for the catalog format, placeholder rules, and validation command.

Translations can also be edited with the [INLANG Editor](https://inlang.com/editor/github.com/KartoffelToby/better_thermostat).

### Reporting Bugs

You can create an issue if you have any kind of bug or error but please use the issue template.

## Closing a device- or configuration-specific bug

Most bugs reported here are not calculation errors. They are a device that
speaks a slightly different dialect, or a combination of configuration options
nobody had put together before. Such a bug is closed with **two** artefacts,
not one:

1. **A regression test at the level the bug sat.** A wrong number gets a unit
   test; a write that never reached the device gets an integration test.
2. **A row in the device matrix** — a `DeviceProfile`, `RoleScenario` or
   `GroupScenario` in `tests/integration/device_profiles.py` describing the
   shape the report came from.

The first artefact proves this bug is gone. The second is what catches the
next one: every test parametrized over the matrix runs against that shape from
then on, so what the report taught us is not confined to the single test
written for it.

A profile states a whole device — its integration, its calibration strategy,
its mode vocabulary, its setpoint grid, whether its entity carries a device
registry entry — because those are inseparable in the field. A Zigbee2MQTT
head *is* the mqtt integration plus local calibration, and pairing one with
the other integration describes a device that does not exist. Reuse the
profile that already matches; add a row only when the shape is genuinely new.

Some reports are not about one device at all. A room fitted with several
heads behaves in ways no single head has — they can disagree about the mode,
and one of them can go off the air while the others heat on — so its shape is
a `GroupScenario`, which names the heads the entry drives together rather than
one device.

`SHAPES_FROM_REPORTS` in the same file names the shapes that reached us this
way, and a test asserts each of them is still part of the matrix the
integration suite runs over — a profile that quietly drops out of the matrix
stops covering anything.

Not every report has a device shape. A bug in the config flow, or in what
happens while entities are still coming up, belongs in
`tests/integration/test_config_flow.py` or
`tests/integration/test_startup_scenarios.py` instead; those drive
configurations and timelines rather than devices.

## Where a test goes

- `tests/unit/` drives one module or function with its collaborators stood in.
- `tests/integration/` runs the integration inside a Home Assistant test
  instance against simulated devices.
- `tests/benchmark/` scores the calibration modes in a simulated room.
- `tests/gates/` checks the repository rather than the integration: the
  recorded budgets, the scripts that hold them, the release metadata, and the
  rules the suite keeps for its own fixtures.

A unit test that needs a thermostat builds it with `make_bt()` or
`ThermostatStandIn` from `tests/factories.py`, never a bare `MagicMock`. The
stand-in raises when the code under test reads state the test did not set,
where a bare mock would answer with a truthy mock and quietly take the test
down another branch. `tests/gates/test_thermostat_stand_in_discipline.py`
holds that rule.

## Fixtures never use the value they are meant to rule out

A test that restores a setting and asserts it came back has to configure it to
a value the thermostat would *not* have arrived at on its own. A fixture on the
production default cannot tell "restored what the user configured" from "fell
back to the built-in value" — it passes either way, and it keeps passing after
the restore breaks.

`tests/integration/test_setting_round_trips.py` holds that rule for the
settings it covers: each case names the default it has to differ from, and a
guard reads that default off a thermostat nobody configured, so a case cannot
go blind without a test failing. When a new setting joins the matrix, give it a
configured value and a default, not just a configured value.

The same applies to the entry a test starts from. A `make_entry()` that omits a
key the config flow always writes does not weaken a test — it takes the branch
behind that key out of the run entirely, and every assertion downstream of it
passes for the wrong reason.

## A test docstring names the requirement, not the run

A test asserts its rule only as well as somebody once wanted that rule. Where
the docstring retells what the code does, the test holds the behaviour that was
found, and it holds a defect as firmly as it holds a decision. Nothing in the
suite objects: the lines run, the module keeps its coverage floor, and a
mutation probe even reports the spot as well covered, because a defect planted
there turns it red. Whether the contract is the wanted one is a question to the
text, not to the execution.

"A single HomematicIP device slows the whole group down" is an observation.
"The room sensor follows its own debounce interval" is a requirement. Both
sentences describe the same run, and only the second says what the test is for.

Where the requirement cannot be phrased without sounding like a bug, it is one.
Take that literally. If the honest sentence comes out as "one slow head holds
up every sensor in the room", stop writing the docstring and go read the code.

A requirement that is real but not met yet still belongs in the tree, stated as
a requirement and marked `@pytest.mark.xfail(strict=True)` with a reason that
says what the code does today. `strict` is what makes that worth doing: the
test turns the marker into a failure the moment the behaviour arrives, so the
marker comes off with the fix instead of outliving it.

`scripts/restated_contracts.py list` collects the summaries where this question
is worth asking — a shouted quantifier, an `if any` clause, `regardless`, `even
when`, a bare interval copied out of the source — and
`.restated-contract-budget.json` holds the count, so the backlog gets worked off
rather than added to. A file whose count fell fails the check until
`restated_contracts.py update` records the lower number. A hit is a question, not a verdict: a requirement may well
say "never". Read the sentence and decide which of the two it is.

Those markers are a sample, not a survey: they reach a small share of the
tree's test docstrings, and the script's own docstring names the common shapes
they miss. A green check means the budget held, not that a docstring you are reading
is fine.

## Naming

Three conventions carry the naming here, and none of them is ours:

- **Spelling:** [PEP 8](https://peps.python.org/pep-0008/) and
  [PEP 257](https://peps.python.org/pep-0257/), the same sources Home Assistant's
  development guidelines defer to. They cover casing, underscores,
  `CAPS_WITH_UNDER` for constants, `CapWords` for classes, and a leading
  underscore for internals.
- **Word choice:** [§3.16 of the Google Python Style
  Guide](https://google.github.io/styleguide/pyguide.html#316-naming): *"Avoid
  abbreviation. In particular, do not use abbreviations that are ambiguous or
  unfamiliar to readers outside your project, and do not abbreviate by deleting
  letters within a word."* Plus its *Names to Avoid* list (no single-character
  names outside counters, exception identifiers and file handles; no type
  information glued onto a name) and *"descriptiveness should be proportional to
  the name's scope of visibility"*. Only that section: the rest of that guide
  prescribes Google-style docstrings and we use numpy ones (below).
  Abbreviations are therefore spelled out: it is `temperature`, not `temp`. The
  exceptions are the words Home Assistant itself is built from, `config` and
  `entity_id`, which are neither ambiguous nor unfamiliar.
- **Domain terms:** `glossary.toml`. One term per concept, the same term in the
  code, in the documentation and in issues.

Two areas deviate from PEP 8 deliberately, under its own clause *"when applying the
guideline would make the code less readable"*: `utils/calibration/` carries the
notation of the control theory it implements (`A`, `B`, `T_room`, `kalman_P`), and
the modules under `model_fixes/` are named after the device model string they are
matched against, not after an identifier anyone chose.

### Zones

Before renaming anything, ask who owns the name. Every glossary term records it.

- **Zone A, free:** locals, arguments, attributes, dataclass fields, private
  functions. Nobody outside the code sees them, so renaming is pure refactoring.
- **Zone B, migratable:** persisted keys in `config_entry.data` and in the `Store`.
  Renameable, but each rename needs a migration step and a test that starts from a
  real old entry.
- **Zone C, contract:** what users write in automations and templates. The keys
  from `extra_state_attributes`, the trigger, condition and action types from
  `device_trigger.py` and its siblings, and everything named verbatim in `docs/`.
  Renaming one costs users their automations, so it is a release decision, not a
  refactoring.

### What the guides leave open

Six rules, because no external guide covers them.

**Entity ids end in `_entity_id`.** Not `*_id`, not `*_entity`, not a bare noun.
The one exception is the key name `entity_id` itself.

**The `bt_` prefix is collision avoidance, not part of the name.** It is permitted
only where a Home Assistant property of the same name lives on the entity class:

| Field | Colliding HA property | Prefix required? |
|---|---|---|
| `bt_hvac_mode` | `hvac_mode` | **yes** |
| `bt_min_temp` | `min_temp` | **yes** |
| `bt_max_temp` | `max_temp` | **yes** |
| `bt_target_temperature_step` | `target_temperature_step` | **yes** |

Where a BT quantity sits next to the same-named TRV quantity, the owner prefix
`trv.` separates them: `heat_target_temperature` versus `trv.commanded_setpoint`.

**A loop over keys and a loop over values must not share a variable name.**
`for trv in self.real_trvs` binds a `str`, `for trv in self.real_trvs.values()`
binds a `Trv`. The key is `entity_id`, the value is `trv`.

**Units are spelled out, in lowercase, and only where they are not the norm.**
Absolute temperatures are °C throughout and carry no suffix:
`room_temperature`, `heat_target_temperature`. Conversion happens at the adapter
seam, and only there may a
`_fahrenheit` name appear. Everything else spells its unit out: `_kelvin` for
temperature differences, `_kelvin_per_min` for rates, `_seconds` or `_minutes` for
durations, `_percent` for percentages. Never `_C`, `_K`, `_k`, `_s`, `_pct`,
`delta_T`, `dT`. Durations carry their unit even though seconds are the norm,
because the persisted configuration mixes seconds and minutes. A minimum is a
`min_` prefix, never a `_min` suffix, which reads as minutes. `glossary.toml`
checks all of it: `delta_T`, `delta_t` and `dT` as whole names, `temp` and
`pct` as `[[word]]` entries wherever they stand in a name, and `_s`, `_sec`,
`_min`, `_mins` and `_k` as `rejected` spellings of a `[[modifier]]` at the end
of one. A suffix after `per` names the denominator of a rate and stays
(`_kelvin_per_min`). Names Home Assistant dictates, such as `min_temp` or
`target_temp_high`, are `[[exception]]` entries with their reason.

**The control-theory code writes its equations' notation.** Under
`custom_components/better_thermostat/utils/calibration/` and in the tests that
mirror it (`tests/benchmark/`, `tests/unit/mpc_v2/`,
`tests/unit/test_mpc_comprehensive.py`) a quantity keeps the symbol of the
derivation in its docstring: `A`, `kalman_P`, `T_room`, `dT_rad`, and `_K` for
a temperature difference, since `K` is the SI symbol for kelvin and its case
carries meaning. Absolute temperatures carry no suffix there either:
`T_room`, `target_temperature`, never `T_room_C`. A value leaves the notation
where it leaves those paths, so `calibration.py` hands `rmse_fit_K` on as
`rmse_fit_kelvin`.

**A `CONF_*` constant and its string agree.** `CONF_WINDOW_OFF_DELAY =
"window_off_delay"`, never `CONF_WINDOW_TIMEOUT` for that key; a gate test holds
it. The constant follows the string, not the other way round: the string is zone
B, the constant is zone A, so only one of the two is free to move.

**Verb prefixes have fixed meanings.** `get_` is a pure read that does no IO and
cannot fail; `read_` and `fetch_` perform IO; `compute_` is calculation without
state; `build_` constructs an object; `resolve_` picks from several sources by a
precedence rule; `is_`, `has_`, `should_` and `supports_` return `bool`.

### The vocabulary

`glossary.toml` holds one term per concept, its zone, and the spellings it replaces.
Look a concept up there before inventing a name for it, and add a term by pull
request when a concept has none. Two names for one thing is a defect. The codebase
has carried a duplicated field name long enough that a unit test reimplemented a
production predicate from the wrong half of it, and the test still passes.

Sometimes a rejected spelling is the correct name in one place, such as a Home
Assistant property the integration has to implement under that name.
`glossary.toml` then records an exception with its paths and its reason. The
checker refuses an exception without a reason, and one for a spelling no term
rejects.

Under `tests/` a rejected spelling is charged only once production has stopped
using it. A test has to name the attribute it asserts on, so that spelling is
production's decision and not the test's, and a new test may use a rejected
spelling for as long as a production field still carries it. Renaming the
last production site is what makes its readers due, and they come out with it.

`scripts/check_naming.py` matches whole identifiers against the rejected
spellings in `glossary.toml`, a leading underscore included (`_offset` spells
`offset`), and the words between their underscores against its `[[word]]` and
`[[modifier]]` rejections, and CI runs it. Unit suffixes are SI symbols the
control-theory notation writes, so they are not judged under its
`notation-paths`, nor where other code reads a name the notation spells. Every
rejected spelling fails the check:

```bash
uv run python scripts/check_naming.py list <path>    # what a file carries
uv run python scripts/check_naming.py check          # what CI runs
```

The tree carries no backlog, so there is no `.naming-budget.json`. The one way
to bring it back is a new term that rejects a spelling the tree still uses: its
pull request records that backlog with `update --allow-raise`, per file and per
name, so trading one rejected name for another still fails. The old spellings
come out in their own pull requests, each running `update` to record the lower
count, and the file deletes itself once the last one is gone.

The two halves are checked by different tools. `check_naming.py` reads vocabulary
and says nothing about case; `ruff check` reads case and shape through its `N`
rules and says nothing about which word was chosen.

A name either follows PEP 8 or is an exception `pyproject.toml` declares with
its reason; there is no third way. Two exceptions are declared. The
control-theory notation: `[tool.ruff.lint.pep8-naming] extend-ignore-names`
lists its shapes (a lone capital, a capital with a subscript, a capital symbol
as a suffix or infix, a derivative, never a trailing `C`), and
`[tool.better_thermostat.pep8-naming] notation-paths` lists where it is
written. And the device model strings that name the modules under
`model_fixes/` (N999), listed in `module-name-paths` and, because ruff needs it
too, in a `per-file-ignores` entry; a gate test keeps the two lists equal.

Ruff applies the name patterns everywhere, so
`scripts/pep8_naming_exceptions.py` scans the notation paths with them and every
other file without them, with `noqa` and every other lint setting ignored. CI
fails on any finding the declarations do not cover:

```bash
uv run python scripts/pep8_naming_exceptions.py check    # what CI runs
```

A name the declarations do not cover is a name to fix. A new exception is a
pull request against `pyproject.toml` that says why the domain spells it that
way.

Inside those paths both gates apply. The ruff exemption covers case alone, so
the notation may still not use a spelling `glossary.toml` rejects: a
temperature difference is `delta_kelvin` there too, never `delta_T`.

## Blind exception handlers

Ruff's `BLE001` flags an `except Exception` that neither re-raises nor logs the
traceback. `.blind-except-budget.json` records per file how many such handlers
the file carries today; a file may not exceed its number, and a file that is not
in the budget may not have one at all. A file that drops below its number fails
until `update` records the lower one. The scan ignores ruff's configuration and
every `noqa`, so the budget file is the only place a silent handler is recorded.

A broad handler that has to stay, one around a write to another integration's
device where a failure can arrive as any exception type, carries
`# noqa: BLE001` with its reason on the `except` line. The directive covers that
one line, and `ruff check` reports the next blind handler in the same file.
BLE001 does not reach `contextlib.suppress(Exception)`, which stays a review
concern.

```bash
uv run python scripts/blind_except_budget.py check     # what CI runs
uv run python scripts/blind_except_budget.py update    # after converting handlers
```

## Docstring type

We use numpy type docstrings. Documentation can be found here:

https://sphinxcontrib-napoleon.readthedocs.io/en/latest/example_numpy.html

## Website

`website/` builds the documentation site from `docs/`. Run
`bun install --frozen-lockfile` there once, then `bun run check`: it builds the
site into `dist/` and checks the finished pages, runs the tests on that build and
runs [fallow](https://github.com/fallow-rs/fallow). The Website workflow runs the
same three steps.

- The tests in `website/tests/` read the finished pages through
  `website/tests/site.ts`. `bun run test` alone reads the last build, so build
  first after a change.
- `website/tests/addresses.test.ts` lists every address other sites link to. A
  page that moves keeps its old address through a redirect.
- fallow cannot follow the link from `website/src/content/docs` to `docs/`. A
  component that only a page in `docs/` imports is listed under `entry` in
  `website/.fallowrc.json`.
- `website/fallow-baselines/` holds the findings from before fallow was added.
  Fix a new finding instead of saving the baselines again.

### English and German

The website speaks English at the root and German below `/de/`. A page in `docs/`
has its translation at the same path below `docs/de/`. Only the developer pages in
`docs/internals/` stay in English.

**If you change a page**, its translation has to follow. The tests fail until it
does, and say which page is behind:

```bash
cd website
bun run translations                               # what is missing or outdated
bun run translations --done faq/window-sensor.md   # this translation is up to date
```

The second command writes a fingerprint of the English page into the line
`englishVersion` of the translation. Run it after you have brought the translation
up to date, also when the change needs none, such as a corrected typing error. If
you do not speak German, say so in the pull request and a maintainer translates it.

- Both pages have the same headings in the same order. `same-anchors.ts` gives the
  German headings the anchors of the English ones, so a link keeps its anchor.
- A link into the website gets `/de` in front, and nothing else changes in it.
- Call a setting what Home Assistant calls it in German: look it up in
  `custom_components/better_thermostat/translations/de.json`. Write "du", and keep
  entity IDs, attributes and the keys in YAML as they are.
- Texts in the code stand side by side as `{ en: "…", de: "…" }`, typed as `Words`
  of `website/src/language/languages.ts`. The menu is in `website/src/sidebar.mjs`.
- `follow-visitor.ts` leads a visitor from an English page to their language: the one
  they chose in the switch, or else the first one their browser asks for. An address
  with `/de/` always stays German.
- A new language is a line in `languages.ts` and a folder in `docs/`. The tests then
  ask for every page. Your editor shows every text in the code that lacks the new
  language; no check does. Add it to `website/src/sidebar.mjs` and to `TRANSLATIONS`
  in `tests/quality_scale.py` as well.
- A wrong address below `/de/` shows the English page for it, because GitHub Pages
  serves one `404.html` for the whole website.

### The home page

The home page starts with the original dashboard cards and a model of the room
they control. Below it a film leads through the functions while the visitor
scrolls. The texts are in `docs/index.mdx` and `docs/de/index.mdx`, one `<Chapter>` each.

In a wide window with a mouse, scrolling winds the film on (`player.ts` in
`website/src/story/`). Phones, tablets and small windows scroll past one picture
for each chapter, and a short clip plays in it when it comes into view
(`clips.ts`). Look at both after a change: a phone cannot keep up with the film.

**The cards.** `bun cards/build.ts` in `website/` builds the cards of
[better-thermostat-ui](https://github.com/KartoffelToby/better-thermostat-ui) and
the dial of the Home Assistant frontend (Apache-2.0) into `website/public/cards/`.
Both come from the commits named in that script. To update the cards, change the
commit, run the script and commit the result. `website/src/demo/` stands in for
Home Assistant: `living-room.ts` holds the rules for presets, windows and the
outdoor threshold. When the integration changes one of them, change it there too.

**The film.**

- `website/scene/shots.py` directs it: one shot for each chapter, with its camera,
  its lamps and what happens in the room meanwhile. The left third of every
  picture stays dark, because the text stands there. `STATES` in the same file
  are the moods of the model that the cards control.
- `website/src/story/pins.ts` holds the labels, and `companion.ts` says what the
  small card beside the film shows. A new chapter needs a shot, a `<Chapter>` and
  an entry in `chapterNames` of `timeline.ts`, all three with the same name.
- `website/scene/` builds the room and films it. Furniture and surfaces are scans
  from [Poly Haven](https://polyhaven.com/license) (CC0). They stay out of the
  repository, and so does any scan whose licence forbids to pass it on:

  ```bash
  cd website
  bun scene/fetch.ts /tmp/room/scans
  bun scene/display.ts /tmp/room
  blender -b --factory-startup -P scene/film.py -- /tmp/room build
  blender -b --factory-startup -P scene/film.py -- /tmp/room film
  blender -b --factory-startup -P scene/film.py -- /tmp/room states
  blender -b --factory-startup -P scene/film.py -- /tmp/room details --width 1280 --samples 64
  blender -b --factory-startup -P scene/film.py -- /tmp/room record
  bun scene/pack.ts /tmp/room
  ```

  This needs Blender 5.3, `ffmpeg` and `bun`. `build` takes about two minutes. `film`
  renders 109 frames for each shot in Full HD, 1635 in all. That takes about three
  hours on an NVIDIA card with `--card`, and much longer on the processor. It skips the
  frames that are there, so delete the frames of a shot you changed. If the card runs
  out of memory, add `--textures 1024`.
- `video.ts` makes two films of the frames with `ffmpeg`. The wide one is H.264 in a
  container of our own, because the page unpacks it with `VideoDecoder` and jumps to any
  frame: every twelfth one stands for itself. The square clips for phones run at 60
  frames per second, and `ffmpeg` calculates every second frame from its neighbours.
- The display in the room shows the original cards: `display.ts` puts them on a
  dashboard and photographs it with Chrome, one picture for each situation in
  `displays` of `living-room.ts` and for each language. `card` in `shots.py` says which
  one a shot shows. After an update of the cards, take the pictures anew, build the
  room, and delete `states/`, `details/` and the frames that show the display, because
  `film.py` skips what is there. Never draw the cards by hand.
- The film is the same in both languages: the display is too small to read there. A
  picture in which it can be read stands in `READABLE` of `shots.py` and is rendered for
  each language, such as `hub.webp` and `hub.de.webp`.
- `heat.py` shows that the radiator heats: it glows, and the air over it shimmers. No
  real radiator does that, so it follows `warm_air` in `shots.py` and nothing else. The
  lamps of the room have nothing to do with the heating: `lamp` only changes when
  somebody leaves or goes to bed.
- `steering.py` calculates the curves of the chapter "It turns every valve just right".
  It runs the controller that the integration ships in the simulator of
  `tests/benchmark/`, and the film opens the valve just as far. After a change of MPC v2,
  run it from the root of the repository, and let `film` render the shot `steers` anew:
  `uv run python website/scene/steering.py`.
- `extras.py` holds what only a single picture shows, such as the air conditioner. The
  pictures of the things a visitor needs and of more functions are `DETAILS` in `shots.py`.
- `hub.py` builds the Home Assistant Green and the window sensor. `crystal.py` hangs the
  crystal into the window. Blender's glass splits the light on its own, but its
  path tracing does not find the small rainbows on the walls. So `crystal.py` traces the
  sun through the crystal for all colours, and a lamp throws the result into the room.
- For a quick look, `film --shots away --at 0.5 --width 480 --samples 16` renders
  the middle of one shot small.
- `pack.ts` grades the pictures and writes `website/src/story/film/`, `clips/`,
  `model/` and `stills/`. Commit all four. With the name of a shot behind the folder it
  leaves the reels, clips and still pictures of the other shots alone.
- A visitor sees the still pictures instead when the browser has no JavaScript or
  cannot play the film, or asks for less motion or less data. The cards work there
  as well, except without JavaScript.

**The live model.** The room beside the cards is drawn by
[three.js](https://threejs.org/) while the visitor turns it (`website/src/diorama/`).
It is the same room as in the film, with fewer triangles. Its light is not
calculated in the browser: Blender has done that for every lamp alone, and the page
adds the lamps up. So each lamp can be dimmed, and the model still looks like the
film.

- `mood.ts` says what the model shows for a room of `living-room.ts`. The strength of
  the lamps comes from `STATES` in `shots.py`.
- The model runs in a worker, so that it never stops the page from scrolling. It
  starts when the page is idle. Before that, and in browsers without
  `OffscreenCanvas` or WebGL, the page shows the pictures from `model/`.
- `heat.ts` draws the glow and the hot air, like `heat.py` in the film. The air bends what
  is behind it, so it reads the finished picture and is drawn last.
- `labels.ts` holds the labels. With a mouse, the two most important ones wait behind small
  rings (`hint.ts`) and also open with the keyboard. On a touch screen no ring shows. Every
  sensor and every device gets its ring and its label while a finger holds the model, and
  `callouts.ts` keeps them apart.
- `pace.ts` watches how quickly the pictures come. On a slow device the model gets
  coarser, unless that does not make it faster. So measure the speed on a machine with
  nothing else to do: a render on a laptop takes the power away from the browser.
- After a change of the room, make the model again. The commands between `model` and
  the last one can run at the same time:

  ```bash
  blender -b --factory-startup -P scene/live.py -- /tmp/room model
  blender -b --factory-startup -P scene/live.py -- /tmp/room paint
  blender -b --factory-startup -P scene/live.py -- /tmp/room mirror --samples 128
  blender -b --factory-startup -P scene/live.py -- /tmp/room light --lamps lamp heat sky evening
  blender -b --factory-startup -P scene/live.py -- /tmp/room light --lamps studio moon sun rainbow
  bun scene/live.ts /tmp/room
  ```

  `mirror` makes a small panorama of the room for each lamp. The glass, the metal and
  the floor show it. `live.py` needs what `film.py` has built, and `light` takes about two minutes for
  each lamp on a fast processor. For a quick look, add `--side 1024 --samples 8` to it.
  Commit `website/src/diorama/model/`. A new thing in the room gets 900 triangles. If
  it needs more, or fewer, give it a line in `KINDS` of `live.py`.

### Device list

`website/src/data/devices.yaml` is the only source of the page
[Works with Better Thermostat](https://better-thermostat.org/working-devices/works-with/)
and its Markdown copy. To add a thermostat, edit that file only. The proven sensors
are the exception: they have no device test and stand as a list in
`docs/working-devices/works-with.mdx`, by manufacturer and model. Write down at
which change a sensor reports, from its manual or a measurement.

- `model_ids` holds what Home Assistant shows as the model on the device page.
  Quote an ID that is a number. `other_names` holds the names the same device is
  sold as.
- `integrations` takes the IDs in `website/src/data/device-vocabulary.json`. List
  an integration only when the quirk is loaded through it.
- One model ID under one integration belongs to one device. ZHA shows `TS0601` and
  `SPZB0001` for more than one: the page explains these below the list.
- A new quirk module or alias needs an entry. An entry needs a quirk module, an
  alias or a device test: `tests/gates/test_device_data.py` compares both
  directions. A model without handling lists only the integrations it has a test
  under, because the page shows every other one as built-in support.
- A passed device test is a record under `tests`, and a lost status is a record
  under `withdrawals`:

  ```yaml
  tests:
    - integration: mqtt
      calibration_type: local_calibration_based
      firmware: "92.1"
      date: "2027-01-05"
      better_thermostat_version: "2.1.0"
      home_assistant_version: "2027.1.0"
      measured:
        recorded_days: 8
        confirmed_writes_percent: 98.5
        failed_writes_percent: 0
        writes_per_day: 41
        confirmed_after_disconnection: true
        trv_status: ok
      issue: https://github.com/KartoffelToby/better_thermostat/issues/1234
  withdrawals:
    - integration: mqtt
      date: "2027-02-10"
      firmware: "93.0"
      reason: The valve stays shut after the update.
  ```

- The status is computed and never written down. For each integration the latest
  record decides, and a withdrawal wins over a test of the same date. Keep old
  records: a withdrawal needs the test it withdraws.
- `calibration_type` is the value the diagnostics download shows. `issue` is the
  issue of this repository that holds the download. The script under
  [Judging a device test](#judging-a-device-test) prints the whole record.
- `product_numbers` holds one product number per store, for the single pack:

  ```yaml
  product_numbers:
    de: B0XXXXXXXX
    gb: B0YYYYYYYY
  ```

  The stores are `de`, `gb`, `fr`, `it`, `es`, `nl` and `pl`. Write a number for
  another store only when it differs from the German one, because Amazon sends
  visitors to their own store. Before you add a number, open the product page and
  compare name and model code. The page shows a link only for a device that works
  with Better Thermostat, and only for a store that has a tracking ID. The file
  takes no address and no tracking ID.

### Paid links

A link to Amazon is advertising. In a page of the website, write it with the two
components and never as an address. The page must be an `.mdx` file:

```mdx
import PaidLink from '@components/PaidLink.astro';
import PaidLinkNotice from '@components/PaidLinkNotice.astro';

<PaidLinkNotice />

- <PaidLink productNumber="B07D37FKGY">Aqara Temperature & Humidity Sensor</PaidLink>
- <PaidLink searchTerm="zigbee temperatursensor">Zigbee temperature sensor</PaidLink>
```

- `PaidLinkNotice` holds the sentence Amazon requires. It stands above the first
  paid link of the page. The sentence and the mark behind each link are in the
  language of the page: `website/src/paid-links/advertising.ts`.
- The product number is the ten characters after `/dp/` in the address of the
  product page. Check that the page shows the device you name.
- `website/src/paid-links/amazon.ts` holds the stores and their tracking IDs, and
  is the only file that builds an Amazon address. A store gets paid links once its
  line there has a `trackingId`.
- `bun run build` ends with `website/checks/site.ts`. It reads the finished pages
  and fails on an Amazon link without mark, `rel`, tracking ID or required
  sentence, and on any Amazon address in a Markdown copy.
- Take over no price, rating, availability or picture from Amazon.
- The README, the blueprints and the integration hold no Amazon address, because
  Amazon forbids partner links in software:
  `tests/gates/test_no_amazon_address.py`.

### Imprint and privacy page

`docs/imprint.mdx` and `docs/privacy.md` are pages of the website and not of the
documentation: the footer links them, and `llms.txt` leaves them out. Their German
versions are in `docs/de/`.

- What the site owner still has to fill in reads `[[PLACEHOLDER: …]]`. While one
  is left, a build only warns, and the deployment stops before it uploads. A
  build is a deployment when `BT_DEPLOY` is set, as
  `.github/workflows/pages.yaml` does, and on GitHub also when it belongs neither
  to a pull request nor to a push to `develop`.
- `docs/contact.mdx` holds the contact form. The website cannot receive a form, so
  it goes to `contact.js` in
  [hacs-statistics-badge](https://github.com/KartoffelToby/hacs-statistics-badge).
  That server reads the field names and limits of the form and leads back to
  `/contact/#sent` or `/contact/#not-sent`: change both sides together. A visitor of
  the German form goes on to the German page from there, see `remember.ts`.
- Name a new foreign host in `docs/privacy.md` and in `docs/de/privacy.md`. The build
  fails while a page loads from a host that one of them does not name.

## Local setup (uv)

For the containerized workflow see [Development → Setup](#setup) above; this
section covers running the tooling directly on your machine.

This project uses [uv](https://docs.astral.sh/uv/) to manage the development
and test environment. Install uv, then create the environment from the lockfile:

```bash
uv sync --frozen
```

Install the pre-commit hooks (ruff check + format) once:

```bash
uv run pre-commit install
```

Common tasks:

```bash
uv run pytest tests          # run the test suite
uv run ruff check            # lint
uv run ruff format           # format
uv run yamllint --strict .   # lint YAML
```

CI runs these with `uv run --locked` (and `uv sync --locked`) to fail on any
drift between `pyproject.toml` and `uv.lock`; locally the simpler forms above
are fine after `uv sync`.

Three more checks run on every pull request:

- **Types:** `uv run pyrefly check`. Every module under
  `custom_components/better_thermostat` is checked at the strictness
  `[tool.pyrefly]` in `pyproject.toml` declares, and no file outside `tests/`
  is exempt from any of it: a new file is strict from the start, and
  `tests/gates/test_type_strictness_exemptions.py` keeps it that way.
  `scripts/` is checked the same way. The directories of `tests/` that
  `project-includes` lists are too, except that a test may leave its parameters
  unannotated, since pytest hands fixtures in by name; the rest of `tests/`
  joins that list one directory at a time. pyrefly infers a return type
  nobody wrote, so `uv run ruff check` adds flake8-annotations (`ANN`): every
  function outside `tests/` annotates each parameter and its return type,
  `-> None` included. `typing.Any` is allowed in two places only: `**kwargs: Any` on an
  `@override` that Home Assistant declares that way, and the yield and send
  slots of `Coroutine[Any, Any, T]`. Read untyped data as `object` or
  `Mapping[str, object]` and narrow it.
  `tests/gates/test_any_stays_at_the_boundary.py` fails on any other `Any`.
- **hassfest:** Home Assistant's validator for the integration manifest and
  its metadata.
- **HACS:** the HACS action validates the repository as a HACS integration.

Neither of the last two has a local command here; read their result on the pull
request.

The tests run against the Home Assistant that `uv.lock` pins, so they cannot
see a coming release break the integration. A nightly workflow does: it boots
`develop` twice in each of the `stable`, `beta` and `dev` images of Home
Assistant, and opens an issue when a boot fails. A boot fails when Home
Assistant does not start, logs an error or a deprecation report for the
integration, or comes up without the target the boot before set. It needs
Docker locally:

```bash
uv run --no-project python scripts/ha_smoke.py --tag beta
```

Dependencies are declared in `pyproject.toml` (`[project]` for the runtime
platform, `[dependency-groups].dev` for tooling) and pinned in `uv.lock`. To
update a dependency, run e.g. `uv lock --upgrade-package homeassistant` and
commit the changed `uv.lock`.

## Coverage floors

CI measures coverage per module and compares it against `.coverage-floors.json`,
which holds the level each module is at today. A change that leaves one of them
less covered than it was fails the build. A new module fails too until its floor
is recorded, so it is held to the coverage it arrives with from its first day.

A recorded module the report does not cover fails the build as well. A floor
nothing measures holds nothing back, so a module that was deleted or renamed
has to be re-recorded rather than leave its floor behind unenforced.

The floors are per module rather than one number for the project because a
single project-wide threshold is bought back by adding tests where they are
easiest to write, and every user-visible bug this project has had came from a
sparsely covered edge instead.

The measured number is branch coverage (`branch = true` under
`[tool.coverage.run]`). A guard whose condition is only ever met one way costs
percentage even though both of its lines ran, so the direction a test never
takes is visible in the number rather than only in the code. `coverage report
--show-missing` marks such a guard with an arrow (`123->exit`, `123->130`) at
the line the untaken branch leaves from.

`scripts/uncovered_guards.py` turns the same report into a work list: one line
per untaken direction, with the source of the deciding line.

Raising coverage does not update the file — record the new level explicitly, so
that the level being held is a decision someone made:

```bash
uv run pytest tests --cov=custom_components/better_thermostat --cov-report=json:coverage.json
uv run python scripts/coverage_floors.py update
```

`update` prints every floor it lowers. If a pull request lowers one, the diff
says which module gave up coverage and by how much.

## Replaying a history export

`scripts/replay_source_classification.py` replays a recorded Home Assistant
history through the source classification of `AnomalyEvidenceTracker`. It prints
how often "Additional heat source" and the loss flag behind "Insulation" switch,
in total and per day. Run it before and after a change to the classification
to compare the two counts on the same recorded data.

The command reads the export of the REST endpoint `/api/history/period` for one
room. The export must hold the observer disturbance sensor (`mpc_v2_disturbance`,
disabled by default: enable it and let it record first) and the climate entity
of the room. For the heat source it should also hold the room's insulation
sensor and the sensor the thermostat reads the outdoor temperature from. A
source needs the room to cool less than its passive rate, and the thermostat
takes that rate from the learned time constant, which the insulation sensor
records, and the outdoor temperature. Pull the export with a long-lived access
token:

```bash
curl -s -H "Authorization: Bearer $HA_TOKEN" \
  "$HA_URL/api/history/period/2026-12-10T00:00:00+01:00?end_time=2026-12-17T00:00:00%2B01:00&filter_entity_id=sensor.living_room_mpc_v2_disturbance,climate.living_room,sensor.outdoor_temperature,sensor.living_room_insulation&significant_changes_only=0" \
  > history.json
uv run python -m scripts.replay_source_classification history.json \
  --disturbance sensor.living_room_mpc_v2_disturbance --climate climate.living_room \
  --outdoor sensor.outdoor_temperature --insulation sensor.living_room_insulation
```

The output has one line per sensor:

```text
heat source: 7 switches, 3.5 per day
loss: 2 switches, 1.0 per day
```

The command runs one control cycle every 5 minutes with the readings recorded
last. It takes the room temperature, the learned cooling rate and the open
contacts from the climate entity's `current_temperature`, `heat_loss`,
`window_open` and `door_open`. Without `--outdoor` or `--insulation` the learned
cooling rate alone says how fast the room should fall. The command takes the
valve opening from the climate entity's
`mpc_v2_group_valve_percent` attribute (`ATTR_MPC_V2_GROUP_VALVE`) when the
export records one. That attribute is a telemetry attribute, and the recorder
leaves telemetry attributes out, so an export of a real home holds none. The
heating action stands in for it: `heating` counts as open, `idle` as shut. No
cycle runs while the disturbance is `unavailable` or `unknown`; such rows of the
other entities are skipped. A missing file, a file that
is not UTF-8 text, a file that is no history export and an entity id without
rows end the command with a message on standard error and exit code 1. The command reads only the file it is given. It writes no file and opens
no network connection.

An export holds the data of a real home. Keep it out of the repository: the
tests in `tests/unit/test_replay_source_classification.py`,
`tests/unit/test_replay_room_confirms_source.py` and
`tests/unit/test_replay_time_constant.py` build small synthetic exports instead.

## Judging a device test

`scripts/judge_device_test.py` judges a device test from the diagnostics download
of its room. A device gets the badge "Works with Better Thermostat" after it has
passed one, see [Device list](#device-list). Run the script with the download and
with what the tester typed in:

```bash
uv run python -m scripts.judge_device_test download.json \
  --trv climate.living_room --firmware '22190930' \
  --disconnected-from '2027-01-05 14:00' --disconnected-until '2027-01-05 14:30' \
  --issue https://github.com/KartoffelToby/better_thermostat/issues/1234
```

Put what the tester typed in between single quotes, and refuse a text that holds
one. In double quotes the shell would run a `$(...)` that a stranger wrote.

| Argument | Meaning |
|---|---|
| `--trv` | Entity ID of the tested TRV. Only a room with several needs it, and the message then lists them. |
| `--firmware` | Firmware as the tester read it. The record always takes this one, because the download can show the version of Zigbee2MQTT in its place. |
| `--disconnected-from`, `--disconnected-until` | When the TRV was off the network. A time without an offset is a reading of the clock at the tester's home. |
| `--issue` | Issue that holds the download. Without it the record gets a placeholder that the website refuses. |

A tester hands these in with the form `.github/ISSUE_TEMPLATE/device_test.yml`,
as [Test your thermostat](docs/working-devices/device-test.md) describes. A new
argument, integration or calibration type needs its field or choice there;
`tests/gates/test_device_test_form.py` fails without it.

The script prints each value beside its limit:

| Check | Passes when |
|---|---|
| Length | At least 7 calendar days lie between the first day of the regulating channel and the last recorded day, both included. |
| Confirmed writes | Enough of the logged writes on the regulating channel were reported back by the TRV. What was sent during the disconnection does not count. |
| Failed writes | Few enough writes failed, on all channels. The day of the disconnection does not count. |
| Writes per day | The busiest day on the regulating channel stays within the limit. |
| Recovery | The TRV confirmed a write that went out after the disconnection. |
| Status | The TRV status is `ok`. |

The regulating channel follows from the calibration type: setpoint, offset or
valve. The result decides the exit code:

| Result | Exit code | Meaning |
|---|---|---|
| `passed` | 0 | Every check passed. The script prints the record for `website/src/data/devices.yaml`. |
| `failed` | 1 | At least one value is beyond its limit. |
| `cannot be judged` | 3 | The download does not tell, and the output says why. It is never a pass. |

Exit code 2 is a wrong argument.

- `LIMITS` in the script holds the limits. While one of them is `NoLimit.NOT_SET`,
  no download passes: the script prints all values and `cannot be judged`.
- The write log keeps up to 100 entries per channel, and equal writes share one.
  The share of confirmed writes counts these entries. A write that is replaced
  before the TRV could report it stays unconfirmed without a fault of the device,
  so the script prints how many there are. It also prints how old the oldest
  entry is: a TRV that is written often fills the log within a day.
- The download comes from a stranger. The script parses it once into typed values
  and judges only these. It refuses a file above 10 MiB before it reads it, writes
  no file and opens no address.
- A download describes a home. Keep it out of the repository:
  `tests/device_test_download.py` builds made-up ones.
- `website/tests/fixtures/printed-record.yaml` is a record as the script prints it.
  A test in `tests/unit/` holds it equal to the output, and
  `website/tests/printed-record.test.ts` loads it with the schema of the website.

## Integration Quality Scale

Home Assistant grades integrations by the rules of its
[Integration Quality Scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/).
`custom_components/better_thermostat/quality_scale.yaml` records, in Home
Assistant's own format, which of them Better Thermostat meets: each rule is
`done`, `todo` or `exempt`, and an exempt rule says why. The file holds the
rules of every tier, Bronze to Platinum.

Hassfest checks that file for core integrations only, so the test suite holds
it here. A test that checks a rule carries its name:

```python
@pytest.mark.quality_rule("runtime-data")
async def test_a_loaded_entry_keeps_its_runtime_state_on_the_entry(hass, fake_trv): ...
```

A test of a `todo` rule runs as strict `xfail`: it has to fail, and once the
gap is closed it passes, which fails the run until the rule is switched to
`done` in the file. `tests/gates/test_quality_scale.py` requires a test for
every rule that is `done` or `todo`, apart from the few listed in
`REVIEWED_BY_HAND`, and refuses a marker for a rule the file does not record.

The rules a running instance decides are in
`tests/integration/test_quality_scale_<tier>.py`; those the sources decide, the
manifest, the platform modules, the strings, the coverage floors and the
documentation, are in `tests/gates/test_quality_scale_<tier>_sources.py`. A
documentation test only checks that the section exists; whether it explains
anything is for review.
