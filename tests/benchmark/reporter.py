"""Console reporting for benchmark runs."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
import math
import statistics
from typing import Literal

from .metrics import MetricValues
from .scoring import DimensionScores, UserProfile, compute_scores


@dataclass(frozen=True)
class ScenarioResult:
    """Outcome of one (controller, scenario) benchmark run."""

    controller: str
    scenario: str
    metrics: MetricValues


@dataclass(frozen=True)
class ScoreMatrixRow:
    """One controller's aggregated, oracle-normalised scores in the score matrix."""

    controller: str
    overall_mean: float
    overall_stdev: float
    comfort_mean: float
    comfort_stdev: float
    actuator_mean: float
    actuator_stdev: float
    energy_mean: float
    energy_stdev: float
    scenario_count: int


def format_metric(value: float, decimals: int = 2) -> str:
    """Format a metric value for human-readable output."""
    if math.isinf(value):
        return "  inf"
    if math.isnan(value):
        return "  NaN"
    return f"{value:.{decimals}f}"


# -----------------------------------------------------------------------------
# Score-matrix reporting (continuous, oracle-normalised)
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class ScoredResult:
    """A :class:`ScenarioResult` enriched with oracle-relative scores.

    ``block_label`` carries the plant-override block the result came
    from; the same scenario name can exist under several blocks, so the
    pair (``block_label``, ``scenario``) is the full scenario identity.
    """

    controller: str
    scenario: str
    metrics: MetricValues
    scores: DimensionScores
    block_label: str = ""


def score_results(
    results: Mapping[str, list[ScenarioResult]],
    oracle_per_scenario: Mapping[tuple[str, str], MetricValues],
    profile: UserProfile,
) -> list[ScoredResult]:
    """Compute per-(controller, scenario) scores against the Oracle baseline.

    ``oracle_per_scenario`` is keyed by ``(block_label, scenario_name)`` so
    the same physical scenario evaluated under multiple plant overrides
    gets its own Oracle reference.
    """
    out: list[ScoredResult] = []
    for label, block in results.items():
        for r in block:
            oracle_m = oracle_per_scenario.get((label, r.scenario))
            if oracle_m is None:
                continue
            s = compute_scores(r.metrics, oracle_m, profile)
            out.append(
                ScoredResult(
                    controller=r.controller,
                    scenario=r.scenario,
                    metrics=r.metrics,
                    scores=s,
                    block_label=label,
                )
            )
    return out


def average_over_seeds(
    per_seed: list[list[ScoredResult]],
) -> tuple[list[ScoredResult], list[ScoredResult]]:
    """Average each (block, controller, scenario) cell over several noise seeds.

    Parameters
    ----------
    per_seed : list of list of ScoredResult
        One scored run per seed; the first one supplies each cell's
        metrics and block label.

    Returns
    -------
    tuple of list of ScoredResult
        The cells with their scores averaged over the seeds, and the same
        cells carrying each score's spread (max − min) instead.
    """
    cells: dict[tuple[str, str, str], list[ScoredResult]] = {}
    for run in per_seed:
        for sr in run:
            key = (sr.block_label, sr.controller, sr.scenario)
            cells.setdefault(key, []).append(sr)
    means: list[ScoredResult] = []
    spreads: list[ScoredResult] = []
    for group in cells.values():
        dims = {
            d: [getattr(sr.scores, d) for sr in group]
            for d in ("comfort", "actuator", "energy", "overall")
        }
        first = group[0]
        means.append(
            replace(
                first,
                scores=DimensionScores(
                    **{d: statistics.mean(v) for d, v in dims.items()}
                ),
            )
        )
        spreads.append(
            replace(
                first,
                scores=DimensionScores(**{d: max(v) - min(v) for d, v in dims.items()}),
            )
        )
    return means, spreads


def _mean(values: list[float]) -> float:
    finite = [v for v in values if not math.isnan(v)]
    return statistics.mean(finite) if finite else 0.0


def _stdev(values: list[float]) -> float:
    """Compute population stdev; return 0 for fewer than two finite samples."""
    finite = [v for v in values if not math.isnan(v)]
    return statistics.pstdev(finite) if len(finite) >= 2 else 0.0


def render_score_matrix(scored: list[ScoredResult], profile: UserProfile) -> str:
    """Per-controller mean (comfort, actuator, energy, overall) ranking.

    Each metric column is followed by a ``σ`` column — the population
    standard deviation of that metric across the controller's scenarios.
    High σ means the mean hides big per-scenario swings (one bad
    scenario dragging the row down, or vice versa).
    """
    by_ctrl: dict[str, list[ScoredResult]] = {}
    for sr in scored:
        by_ctrl.setdefault(sr.controller, []).append(sr)

    rows: list[ScoreMatrixRow] = []
    for ctrl, items in by_ctrl.items():
        overalls = [i.scores.overall for i in items]
        comforts = [i.scores.comfort for i in items]
        actuators = [i.scores.actuator for i in items]
        energies = [i.scores.energy for i in items]
        rows.append(
            ScoreMatrixRow(
                controller=ctrl,
                overall_mean=_mean(overalls),
                overall_stdev=_stdev(overalls),
                comfort_mean=_mean(comforts),
                comfort_stdev=_stdev(comforts),
                actuator_mean=_mean(actuators),
                actuator_stdev=_stdev(actuators),
                energy_mean=_mean(energies),
                energy_stdev=_stdev(energies),
                scenario_count=len(items),
            )
        )
    rows.sort(key=lambda r: -r.overall_mean)

    lines: list[str] = []
    width = 92
    lines.append("=" * width)
    lines.append(
        f"Score matrix — user profile: {profile.name} "
        f"(w_c={profile.w_comfort}, w_a={profile.w_actuator}, w_e={profile.w_energy})"
    )
    lines.append("Scores are 0..1, oracle-normalised; 1.0 = oracle-equivalent.")
    lines.append(
        "σ = population stdev across scenarios (lower = steadier per dimension)."
    )
    lines.append("=" * width)
    lines.append(
        f"  {'controller':<18}"
        f"{'overall':>9}{'σ':>7}"
        f"{'comfort':>9}{'σ':>7}"
        f"{'actuator':>10}{'σ':>7}"
        f"{'energy':>9}{'σ':>7}"
        f"{'n':>5}"
    )
    lines.append("  " + "-" * (width - 4))
    for row in rows:
        marker = " *" if row.controller == rows[0].controller else "  "
        lines.append(
            f"{marker}{row.controller:<18}"
            f"{row.overall_mean:>9.3f}{row.overall_stdev:>7.3f}"
            f"{row.comfort_mean:>9.3f}{row.comfort_stdev:>7.3f}"
            f"{row.actuator_mean:>10.3f}{row.actuator_stdev:>7.3f}"
            f"{row.energy_mean:>9.3f}{row.energy_stdev:>7.3f}"
            f"{row.scenario_count:>5d}"
        )
    lines.append("=" * width)
    return "\n".join(lines)


PLANT_LABEL_PREFIX = "plant="

#: ``regret`` ranks by the weighted room mean and adds the regret columns;
#: ``compact`` is the plain plant-sweep table ranked by the mean.
PlantSweepLayout = Literal["regret", "compact"]

#: Controllers whose better score on a room is that room's regret reference.
REGRET_REFERENCES: tuple[str, ...] = ("tpi", "pid")

#: Worst regret above which the cross-plant summary flags a controller.
DEFAULT_REGRET_THRESHOLD = 0.05


def _rank_value(value: float) -> float:
    """Return ``value`` for sorting, with a missing value ranking last."""
    return -math.inf if math.isnan(value) else value


def _plant_cells(
    scored_per_plant: Mapping[str, list[ScoredResult]],
) -> tuple[list[str], list[str], dict[tuple[str, str], float]]:
    """Return the plant labels, the controllers and each (controller, plant) mean.

    Controllers keep the order in which they first appear.
    """
    plant_names = list(scored_per_plant.keys())
    controllers: list[str] = []
    seen: set[str] = set()
    for label in plant_names:
        for sr in scored_per_plant[label]:
            if sr.controller not in seen:
                controllers.append(sr.controller)
                seen.add(sr.controller)

    cell: dict[tuple[str, str], float] = {}
    for label, items in scored_per_plant.items():
        per_ctrl: dict[str, list[float]] = {}
        for sr in items:
            per_ctrl.setdefault(sr.controller, []).append(sr.scores.overall)
        for ctrl, vs in per_ctrl.items():
            cell[(ctrl, label)] = _mean(vs)
    return plant_names, controllers, cell


def render_plant_sweep(
    scored_per_plant: Mapping[str, list[ScoredResult]],
    profile: UserProfile,
    *,
    layout: PlantSweepLayout = "regret",
    assumed_plants: Collection[str] = (),
    room_weights: Mapping[str, float] | None = None,
    references: Sequence[str] = REGRET_REFERENCES,
    implicit_references: Collection[str] = (),
    regret_threshold: float = DEFAULT_REGRET_THRESHOLD,
) -> str:
    """Cross-plant overall-score matrix — one column per plant.

    Each cell is the controller's mean overall score on that plant.

    Parameters
    ----------
    scored_per_plant : Mapping of str to list of ScoredResult
        Scored results per plant block label (``plant=<name>``).
    profile : UserProfile
        The profile the scores were weighted with, named in the heading.
    layout : {"regret", "compact"}
        ``compact`` renders the plant cells, mean, stdev and coverage,
        sorted by coverage, then mean. ``regret`` ranks by coverage of the
        ranked rooms, then the weighted mean over them, and adds each room's
        regret against the better of ``references``.
    assumed_plants : Collection of str
        Block labels of the RC3 plants. Their wall layer is an assumption
        rather than a fit to a measured room, so their columns carry
        ``(assumed)`` and they weigh 0 unless ``room_weights`` names them.
    room_weights : Mapping of str to float, optional
        Weight of a block label in the ranking mean. A label it does not
        name weighs 1, or 0 when it is in ``assumed_plants``. Rooms above
        0 rank: they set the mean, min, coverage and the first table's
        worst regret. Rooms at 0 render in a separate block outside the
        mean, the order and the coverage.
    references : Sequence of str
        Controllers whose better score on a room is that room's regret
        reference.
    implicit_references : Collection of str
        Reference controllers that ran only for the regret, named in the
        heading.
    regret_threshold : float
        A worst regret above it gets the ``!`` flag. The flag never
        changes the order.

    Returns
    -------
    str
        The rendered table.
    """
    if layout == "compact":
        return _render_compact_plant_sweep(scored_per_plant, profile)
    plant_names, controllers, cell = _plant_cells(scored_per_plant)
    named_weights = room_weights or {}
    weights = {
        p: named_weights.get(p, 0.0 if p in assumed_plants else 1.0)
        for p in plant_names
    }
    ranked_rooms = [p for p in plant_names if weights[p] > 0.0]
    unranked_rooms = [p for p in plant_names if weights[p] <= 0.0]
    regret = room_regrets(cell, controllers, plant_names, references)

    # Controllers with results on only a subset of plants must not outrank
    # full-sweep controllers on an inflated mean, so coverage sorts first.
    coverage_rooms = ranked_rooms or plant_names
    coverage = {
        c: sum(1 for p in coverage_rooms if not math.isnan(cell.get((c, p), math.nan)))
        for c in controllers
    }
    ranking_mean = {
        c: _weighted_mean(
            {p: cell.get((c, p), math.nan) for p in ranked_rooms}, weights
        )
        for c in controllers
    }
    controllers.sort(key=lambda c: (-coverage[c], -_rank_value(ranking_mean[c])))

    scenario_count = len(
        {sr.scenario for items in scored_per_plant.values() for sr in items}
    )
    reference_names = " and ".join(references)
    lines = [
        "",
        f"Cross-plant overall — profile: {profile.name}  "
        f"({len(plant_names)} plants × {scenario_count} scenarios)",
        "Rows rank by coverage of the ranked rooms (cov), then their mean "
        f"({_weights_note(ranked_rooms, weights)}). min = the lowest "
        "ranked room, for information.",
        f"regret = the better of {reference_names} on the room − the "
        "controller's score. ! = worst regret above "
        f"{regret_threshold:.3f}; it never changes the order.",
    ]
    implicit = [r for r in references if r in implicit_references]
    if implicit:
        lines.append(
            f"{' and '.join(implicit)} ran as the regret reference only; "
            "they were not requested."
        )
    if not any((r, p) in cell for r in references for p in plant_names):
        lines.append(f"Neither {' nor '.join(references)} ran, so regret stays empty.")

    def _flag(rooms: list[str], ctrl: str) -> list[str]:
        worst_value, worst_label = _worst_regret(regret, ctrl, rooms)
        flag = "!" if worst_value > regret_threshold else ""
        room = "-" if worst_label is None else _room_name(worst_label)
        return [_signed(worst_value), room, flag]

    if ranked_rooms:
        lines.append("")
        lines.extend(
            _room_table(
                ranked_rooms,
                controllers,
                cell,
                assumed_plants,
                tail_headings=["mean", "min", "worst regret", "room", "!", "cov"],
                tail_cells=lambda c: [
                    _plain(ranking_mean[c]),
                    _plain(
                        min(
                            (
                                v
                                for p in ranked_rooms
                                if not math.isnan(v := cell.get((c, p), math.nan))
                            ),
                            default=math.nan,
                        )
                    ),
                    *_flag(ranked_rooms, c),
                    f"{coverage[c]}/{len(coverage_rooms)}",
                ],
            )
        )
        lines.append("")
        lines.append(
            f"Regret per ranked room (the better of {reference_names} − score)"
        )
        lines.extend(
            _room_table(ranked_rooms, controllers, regret, assumed_plants, signed=True)
        )
    else:
        lines.append("No room weighs above 0; rows rank by coverage alone.")
    if unranked_rooms:
        lines.append("")
        lines.append(
            "Rooms at weight 0: they stay outside the mean, the order and the coverage."
        )
        if any(p in assumed_plants for p in unranked_rooms):
            lines.append(
                "(assumed) = an RC3 room whose wall layer is assumed, not "
                "fitted to a measured room."
            )
        lines.extend(
            _room_table(
                unranked_rooms,
                controllers,
                cell,
                assumed_plants,
                tail_headings=["worst regret", "room", "!"],
                tail_cells=lambda c: _flag(unranked_rooms, c),
            )
        )
        lines.append("")
        lines.append(
            f"Regret per room at weight 0 (the better of {reference_names} − score)"
        )
        lines.extend(
            _room_table(
                unranked_rooms, controllers, regret, assumed_plants, signed=True
            )
        )
    return "\n".join(lines)


def room_regrets(
    cell: Mapping[tuple[str, str], float],
    controllers: Sequence[str],
    plant_names: Sequence[str],
    references: Sequence[str],
) -> dict[tuple[str, str], float]:
    """Return each (controller, plant) regret against the better reference.

    The regret is the best of the ``references`` scores on that plant minus
    the controller's score, so a reference's own regret is its gap to the
    other reference, or 0. A plant no reference ran on has NaN regret.
    """
    regret: dict[tuple[str, str], float] = {}
    for p in plant_names:
        reference = max(
            (v for r in references if not math.isnan(v := cell.get((r, p), math.nan))),
            default=math.nan,
        )
        for c in controllers:
            regret[(c, p)] = reference - cell.get((c, p), math.nan)
    return regret


def _worst_regret(
    regret: Mapping[tuple[str, str], float], controller: str, rooms: Sequence[str]
) -> tuple[float, str | None]:
    """Return the largest regret of ``controller`` over ``rooms`` and its room."""
    finite = {
        p: v
        for p in rooms
        if not math.isnan(v := regret.get((controller, p), math.nan))
    }
    label = max(finite, key=finite.__getitem__, default=None)
    return (finite[label], label) if label is not None else (math.nan, None)


def _weighted_mean(values: Mapping[str, float], weights: Mapping[str, float]) -> float:
    """Return the ``weights``-weighted mean of the finite ``values``, or NaN."""
    pairs = [
        (v, weights.get(p, 0.0))
        for p, v in values.items()
        if not math.isnan(v) and weights.get(p, 0.0) > 0.0
    ]
    total = sum(w for _, w in pairs)
    return sum(v * w for v, w in pairs) / total if total > 0.0 else math.nan


def _weights_note(rooms: Sequence[str], weights: Mapping[str, float]) -> str:
    """Describe the ranking weights: ``equal weights`` or each room's weight."""
    if all(weights[p] == 1.0 for p in rooms):
        return "equal weights"
    return "weights " + ", ".join(f"{_room_name(p)}={weights[p]:g}" for p in rooms)


def _room_name(label: str) -> str:
    """Return the plant name of a block label."""
    return label.removeprefix(PLANT_LABEL_PREFIX)


def _plain(value: float) -> str:
    """Format a score cell, ``-`` when missing."""
    return "-" if math.isnan(value) else f"{value:.3f}"


def _signed(value: float) -> str:
    """Format a regret cell with its sign, ``-`` when missing."""
    return "-" if math.isnan(value) else f"{value:+.3f}"


def _room_table(
    rooms: Sequence[str],
    controllers: Sequence[str],
    values: Mapping[tuple[str, str], float],
    assumed_plants: Collection[str],
    *,
    signed: bool = False,
    tail_headings: Sequence[str] = (),
    tail_cells: Callable[[str], list[str]] | None = None,
) -> list[str]:
    """Render one controller × room block plus optional trailing columns.

    Each room column is as wide as its full heading, so names that share a
    prefix (the three doe_sfd_* plants) stay distinct.
    """
    headings = [
        _room_name(p) + (" (assumed)" if p in assumed_plants else "") for p in rooms
    ]
    widths = [max(len("+0.000"), len(h)) + 2 for h in headings]
    tails = {c: tail_cells(c) for c in controllers} if tail_cells else {}
    tail_widths = [
        max([len(h), *(len(tails[c][i]) for c in controllers)]) + 2
        for i, h in enumerate(tail_headings)
    ]
    fmt = _signed if signed else _plain
    header = (
        f"  {'controller':<18}"
        + "".join(f"{h:>{w}}" for h, w in zip(headings, widths, strict=True))
        + "".join(f"{h:>{w}}" for h, w in zip(tail_headings, tail_widths, strict=True))
    )
    lines = [header, "  " + "-" * (len(header) - 2)]
    for c in controllers:
        row = f"  {c:<18}" + "".join(
            f"{fmt(values.get((c, p), math.nan)):>{w}}"
            for p, w in zip(rooms, widths, strict=True)
        )
        row += "".join(
            f"{cell:>{w}}"
            for cell, w in zip(tails.get(c, []), tail_widths, strict=True)
        )
        lines.append(row.rstrip())
    return lines


def _render_compact_plant_sweep(
    scored_per_plant: Mapping[str, list[ScoredResult]], profile: UserProfile
) -> str:
    """Render the compact cross-plant table, rows sorted by coverage, then mean."""
    plant_names, controllers, cell = _plant_cells(scored_per_plant)

    # Controllers with results on only a subset of plants must not outrank
    # full-sweep controllers on an inflated mean, so coverage sorts first.
    cross_mean: dict[str, float] = {}
    cross_std: dict[str, float] = {}
    cross_cov: dict[str, int] = {}
    for ctrl in controllers:
        vals = [cell.get((ctrl, p), float("nan")) for p in plant_names]
        cross_cov[ctrl] = sum(1 for v in vals if not math.isnan(v))
        cross_mean[ctrl] = _mean(vals)
        cross_std[ctrl] = _stdev(vals)
    controllers.sort(key=lambda c: (-cross_cov[c], -cross_mean[c]))

    lines: list[str] = []
    lines.append("")
    scenario_count = len(
        {sr.scenario for items in scored_per_plant.values() for sr in items}
    )
    header_cells = "".join(f"{p[:13]:>14}" for p in plant_names)
    lines.append(
        f"Cross-plant overall — profile: {profile.name}  "
        f"({len(plant_names)} plants × {scenario_count} scenarios)"
    )
    lines.append(
        "±σ = population stdev of mean overall across plants. "
        "cov = plants with results; incomplete rows rank below complete ones."
    )
    header = f"  {'controller':<18}{header_cells}{'mean':>10}{'±σ':>8}{'cov':>8}"
    lines.append(header)
    lines.append("  " + "-" * (len(header) - 2))
    for ctrl in controllers:
        row = f"  {ctrl:<18}"
        for p in plant_names:
            v = cell.get((ctrl, p), float("nan"))
            row += f"{v:>14.3f}"
        cov = f"{cross_cov[ctrl]}/{len(plant_names)}"
        row += f"{cross_mean[ctrl]:>10.3f}{cross_std[ctrl]:>8.3f}{cov:>8}"
        lines.append(row)
    return "\n".join(lines)


def render_per_scenario(
    scored: list[ScoredResult], profile: UserProfile, title: str | None = None
) -> str:
    """Render the controller × scenario matrix (one row per scenario, overall score per cell).

    When the results span more than one block label, rows are keyed by
    ``scenario [block]`` so same-named scenarios from different plant
    overrides do not overwrite each other.
    """
    labels = {sr.block_label for sr in scored}
    qualify = len(labels) > 1
    by_scen: dict[str, dict[str, float]] = {}
    controllers: list[str] = []
    seen: set[str] = set()
    for sr in scored:
        row_key = f"{sr.scenario} [{sr.block_label}]" if qualify else sr.scenario
        by_scen.setdefault(row_key, {})[sr.controller] = sr.scores.overall
        if sr.controller not in seen:
            controllers.append(sr.controller)
            seen.add(sr.controller)

    lines: list[str] = []
    lines.append("")
    heading = title if title is not None else "Per-scenario overall scores"
    lines.append(f"{heading} — profile: {profile.name}")
    header = f"  {'scenario':<34}" + "".join(f"{c[:9]:>10}" for c in controllers)
    lines.append(header)
    lines.append("  " + "-" * (len(header) - 2))
    for scen in sorted(by_scen):
        cells = "".join(
            f"{by_scen[scen].get(c, float('nan')):>10.3f}" for c in controllers
        )
        lines.append(f"  {scen:<34}{cells}")
    return "\n".join(lines)
