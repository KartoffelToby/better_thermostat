"""Console reporting for benchmark runs."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
import math
import statistics

from .bootstrap import CONFIDENCE, ClusteredBootstrap, Comparison, Grid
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
    """Compute per-(controller, scenario) scores against the reference.

    ``oracle_per_scenario`` is keyed by ``(block_label, scenario_name)`` so
    the same physical scenario evaluated under multiple plant overrides
    gets its own reference.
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
    """Average each cell over several noise seeds.

    Every seed lists the same cells in the same order, and a cell is its
    position in that list. Two runs that share a block, controller label
    and scenario stay two cells: the vendor presets of an indirect TRV all
    carry the label ``<inner>+indirect_trv``.

    Parameters
    ----------
    per_seed : list of list of ScoredResult
        One scored run per seed; the first one supplies each cell's
        metrics and block label.

    Returns
    -------
    tuple of list of ScoredResult
        The cells with their scores and their motor starts and radio
        writes per day averaged over the seeds, and the same cells
        carrying each score's spread (max − min) instead.

    Raises
    ------
    ValueError
        If the seeds do not list the same cells in the same order.
    """
    cells = list(zip(*per_seed, strict=True))
    for group in cells:
        labels = {(sr.block_label, sr.controller, sr.scenario) for sr in group}
        if len(labels) != 1:
            raise ValueError(f"seeds list different cells: {sorted(labels)}")
    means: list[ScoredResult] = []
    spreads: list[ScoredResult] = []
    for group in cells:
        dims = {
            d: [getattr(sr.scores, d) for sr in group]
            for d in ("comfort", "actuator", "energy", "overall")
        }
        first = group[0]
        means.append(
            replace(
                first,
                metrics=replace(
                    first.metrics,
                    **{
                        count: statistics.mean(
                            getattr(sr.metrics, count) for sr in group
                        )
                        for count in DAILY_COUNTS
                    },
                ),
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


def render_score_matrix(
    scored: list[ScoredResult], profile: UserProfile, *, ranks: bool = True
) -> str:
    """Per-controller mean (comfort, actuator, energy, overall) ranking.

    Each metric column is followed by a ``σ`` column — the population
    standard deviation of that metric across the controller's scenarios.
    High σ means the mean hides big per-scenario swings (one bad
    scenario dragging the row down, or vice versa). With ``ranks`` false
    the plant is assumed: the rows carry no best marker and the header
    says they rank nothing.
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
    lines.append(
        "Scores are 0..1 against the reference: comfort 1.0 = the clairvoyant "
        "bound, actuator and energy 1.0 = the oracle without foresight."
    )
    lines.append(
        "σ = population stdev across scenarios (lower = steadier per dimension)."
    )
    if not ranks:
        lines.append("Assumed plant: these rows rank no controller.")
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
        marker = " *" if ranks and row.controller == rows[0].controller else "  "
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


def render_plant_sweep(
    scored_per_plant: Mapping[str, list[ScoredResult]],
    profile: UserProfile,
    title: str = "Cross-plant overall",
) -> str:
    """Cross-plant overall-score matrix — one column per plant.

    Each cell is the controller's mean overall score on that plant.
    Rows are sorted by the mean across all plants; ``title`` heads the
    table.
    """
    plant_names = list(scored_per_plant.keys())
    controllers: list[str] = []
    seen: set[str] = set()
    for label in plant_names:
        for sr in scored_per_plant[label]:
            if sr.controller not in seen:
                controllers.append(sr.controller)
                seen.add(sr.controller)

    # mean(overall) per (controller, plant)
    cell: dict[tuple[str, str], float] = {}
    for label, items in scored_per_plant.items():
        per_ctrl: dict[str, list[float]] = {}
        for sr in items:
            per_ctrl.setdefault(sr.controller, []).append(sr.scores.overall)
        for ctrl, vs in per_ctrl.items():
            cell[(ctrl, label)] = _mean(vs)

    # mean + cross-plant stdev + plant coverage. Controllers with results
    # on only a subset of plants must not outrank full-sweep controllers
    # on an inflated mean, so coverage sorts first.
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
        f"{title} — profile: {profile.name}  "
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


def _scenario_rows(
    scored: list[ScoredResult], value: Callable[[ScoredResult], float]
) -> tuple[dict[str, dict[str, float]], list[str]]:
    """Return ``value`` per scenario row and controller, and the controllers in order.

    Rows are keyed by ``scenario [block]`` where the results span more than
    one block label. Cells a controller label holds more than once (the
    vendor presets of an indirect TRV) take their mean, as in
    :func:`score_grids`.
    """
    qualify = len({sr.block_label for sr in scored}) > 1
    cells: dict[str, dict[str, list[float]]] = {}
    controllers: list[str] = []
    for sr in scored:
        row_key = f"{sr.scenario} [{sr.block_label}]" if qualify else sr.scenario
        cells.setdefault(row_key, {}).setdefault(sr.controller, []).append(value(sr))
        if sr.controller not in controllers:
            controllers.append(sr.controller)
    rows = {
        row: {c: statistics.fmean(v) for c, v in by_controller.items()}
        for row, by_controller in cells.items()
    }
    return rows, controllers


def render_per_scenario(
    scored: list[ScoredResult], profile: UserProfile, title: str | None = None
) -> str:
    """Render the controller × scenario matrix (one row per scenario, overall score per cell).

    When the results span more than one block label, rows are keyed by
    ``scenario [block]`` so same-named scenarios from different plant
    overrides do not overwrite each other.
    """
    by_scen, controllers = _scenario_rows(scored, lambda sr: sr.scores.overall)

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


#: The counts per day :func:`render_daily_counts` renders, with their headings.
DAILY_COUNTS: dict[str, str] = {
    "motor_starts_per_day": "Motor starts per day per TRV",
    "radio_writes_per_day": "Radio writes per day per TRV",
}


def render_daily_counts(
    scored: list[ScoredResult], count: str, title: str | None = None
) -> str:
    """Render a count per day as a controller × scenario matrix.

    ``count`` names a :data:`DAILY_COUNTS` metric: the motor starts of one
    TRV (scored with the travel, see :func:`scoring.actuator_score`) or the
    commands BT sends it (:func:`tests.benchmark.metrics._compute_radio_writes`,
    NaN where the run does not record them). Below the scenario rows, each
    controller's median, 90th percentile and maximum over the scenarios
    summarise the matrix, over the scenarios that record the count. Rows
    are keyed like :func:`render_per_scenario`.

    Parameters
    ----------
    scored : list of ScoredResult
        The cells to render.
    count : str
        The metric, a key of :data:`DAILY_COUNTS`.
    title : str or None
        Heading; defaults to the count's own.

    Returns
    -------
    str
        The rendered table.

    Raises
    ------
    ValueError
        If ``count`` is not a key of :data:`DAILY_COUNTS`.
    """
    if count not in DAILY_COUNTS:
        raise ValueError(f"unknown count {count!r}; one of {sorted(DAILY_COUNTS)}")
    by_scen, controllers = _scenario_rows(scored, lambda sr: getattr(sr.metrics, count))

    lines: list[str] = ["", title or DAILY_COUNTS[count]]
    header = f"  {'scenario':<34}" + "".join(f"{c[:9]:>10}" for c in controllers)
    lines.append(header)
    lines.append("  " + "-" * (len(header) - 2))
    for scen in sorted(by_scen):
        cells = "".join(
            f"{by_scen[scen].get(c, float('nan')):>10.1f}" for c in controllers
        )
        lines.append(f"  {scen:<34}{cells}")
    lines.append("  " + "-" * (len(header) - 2))
    columns = {
        c: sorted(
            row[c] for row in by_scen.values() if c in row and not math.isnan(row[c])
        )
        for c in controllers
    }
    for name, pick in (("median", statistics.median), ("p90", _p90), ("max", max)):
        cells = "".join(
            f"{pick(columns[c]) if columns[c] else math.nan:>10.1f}"
            for c in controllers
        )
        lines.append(f"  {name:<34}{cells}")
    return "\n".join(lines)


def _p90(values: list[float]) -> float:
    """Return the 90th percentile by linear interpolation between ranks."""
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    return statistics.quantiles(ordered, n=10, method="inclusive")[-1]


# -----------------------------------------------------------------------------
# Headline with confidence intervals
# -----------------------------------------------------------------------------


def score_grids(
    scored: Iterable[ScoredResult], dimension: str = "overall"
) -> dict[str, Grid]:
    """Return each controller's score per (block label, scenario) cell.

    Cells a controller label holds more than once (the vendor presets of
    an indirect TRV) take their mean, as its matrix row does.
    """
    cells: dict[str, dict[tuple[str, str], list[float]]] = {}
    for sr in scored:
        cells.setdefault(sr.controller, {}).setdefault(
            (sr.block_label, sr.scenario), []
        ).append(getattr(sr.scores, dimension))
    return {
        controller: {cell: statistics.fmean(v) for cell, v in by_cell.items()}
        for controller, by_cell in cells.items()
    }


def _percent() -> str:
    return f"{CONFIDENCE * 100:.0f} %"


def render_comparison(comparison: Comparison, dimension: str = "") -> str:
    """Render one comparison as ``A − B  +d [low, high]  verdict``.

    A ``dimension`` other than the overall score is named after the pair.
    """
    d = comparison.difference
    label = f" ({dimension})" if dimension else ""
    return (
        f"  {comparison.first} − {comparison.second}{label}  "
        f"{d.estimate:+.3f} [{d.low:+.3f}, {d.high:+.3f}]  {comparison.verdict}"
    )


def render_headline(
    grids: Mapping[str, Grid],
    bootstrap: ClusteredBootstrap,
    *,
    compare: Sequence[tuple[str, str]] = (),
    dimensions: Mapping[str, Mapping[str, Grid]] | None = None,
) -> str:
    """Render each controller's mean with its interval and the comparisons.

    The rows rank by the mean; under them each controller is compared with
    the one ranked next below it, and then every pair in ``compare``, in
    the overall score and in each dimension of ``dimensions`` (each
    controller's grid per dimension name), on the same draws.
    """
    intervals = {name: bootstrap.interval(grid) for name, grid in grids.items()}
    ranked = sorted(intervals, key=lambda name: -intervals[name].estimate)
    width = max(len(name) for name in [*ranked, "controller"]) + 2
    lines = [
        "",
        f"Headline: overall mean over {len(bootstrap.rooms)} rooms × "
        f"{len(bootstrap.scenarios)} scenarios, {_percent()} interval from a "
        f"paired bootstrap over the rooms' {bootstrap.homes} homes and the "
        f"scenarios ({bootstrap.resamples} draws, seeds averaged in each cell)",
        f"  {'controller':<{width}}{'overall':>8}  {_percent()} interval",
    ]
    for name in ranked:
        i = intervals[name]
        lines.append(
            f"  {name:<{width}}{i.estimate:>8.3f}  [{i.low:.3f}, {i.high:.3f}]"
        )
    if len(ranked) > 1:
        lines.append("")
        lines.append(
            "Adjacent ranks: difference in overall, its interval, and whether "
            "the first is better, worse or not distinguishable"
        )
        lines.extend(
            render_comparison(bootstrap.compare(first, second, grids))
            for first, second in zip(ranked, ranked[1:], strict=False)
        )
    if compare:
        lines.append("")
        lines.append("Requested comparisons")
        for first, second in compare:
            lines.append(render_comparison(bootstrap.compare(first, second, grids)))
            for dimension, by_controller in (dimensions or {}).items():
                lines.append(
                    render_comparison(
                        bootstrap.compare(first, second, by_controller), dimension
                    )
                )
    return "\n".join(lines)
