"""Plan a paired infrastructure comparison before simulating any outcomes.

Each named alternative contains an ordinary frozen urban protocol. Only the site
table may change. Exposure, strata and testing families are locked at this step.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from traffictwin.env.bench import EXACT_SIGN_FLIP_MAX_PAIRS
from traffictwin.env.model import EVIDENCE_LABEL
from traffictwin.env.study_plan import canonical, digest, read_record
from traffictwin.urban.contrasts import GROUP_COLUMNS, MAX_PLANS, MIN_PLANS, parse_groups
from traffictwin.urban.design import Design, Settings
from traffictwin.urban.inference import IDENTIFIER, MINIMUM_BLOCKS
from traffictwin.urban.protocol import (
    MAX_CELLS,
    Prepared,
    _budget,
    _prepare,
    _site_features,
    read_json,
)
from traffictwin.urban.spatial import OUTSIDE
from traffictwin.urban.support import MAX_MIN_SPANS, support_rows
from traffictwin.urban.tables import Site, parse_classes, parse_sites

Row = dict[str, Any]
PROTOCOL_FORMAT = "traffictwin.urban.protocol.v2"
SETTINGS_FORMAT = "traffictwin.urban.settings.v2"
MAX_PROTOCOL = 16_000_000
MAX_RUNS = 4096
MAX_TASKS = 1_500_000


def combine_settings(settings: bytes, contexts: bytes) -> bytes:
    """Attach window metadata. Never silently replace a different recording order."""
    config = read_json(settings)
    dates = read_json(contexts)
    if set(dates) != {"contexts", "time_zone", "duration_s"}:
        raise ValueError("Use the contexts.json file produced by mobility window")
    for field, value in dates.items():
        if field in config and canonical(config[field]) != canonical(value):
            raise ValueError(f"The settings and prepared windows disagree on {field}")
        config[field] = value
    return canonical(config)


def _threshold(value: object) -> int:
    if type(value) is not int or not 1 <= value <= MAX_MIN_SPANS:
        raise ValueError(f"min_spans must be an integer from 1 to {MAX_MIN_SPANS}")
    return value


def _names(names: Sequence[str]) -> None:
    if (
        not MIN_PLANS <= len(names) <= MAX_PLANS
        or any(not isinstance(name, str) or not IDENTIFIER.fullmatch(name) for name in names)
        or len({name.casefold() for name in names}) != len(names)
    ):
        raise ValueError(
            "Supply two to four distinct short site plan names, starting with a letter or digit"
        )


def _check_windows(records: list[Row], settings: Settings) -> None:
    """Block each local date once, including windows that straddle midnight."""
    local = ZoneInfo(settings.time_zone)
    blocks: dict[str, str] = {}
    ranges = []
    for index, (record, context) in enumerate(zip(records, settings.contexts, strict=True), 1):
        stamp = record["start_utc"]
        start = datetime.fromisoformat(stamp)
        stop = start + timedelta(seconds=settings.duration_s)
        if settings.local_date(stamp) != context.recorded_date:
            raise ValueError(f"Trace {index} disagrees with the declared local recording date")
        ranges.append((start, stop, index))
        last = (stop - timedelta(microseconds=1)).astimezone(local).date().isoformat()
        for day in {context.recorded_date, last}:
            if blocks.setdefault(day, context.block_id) != context.block_id:
                raise ValueError(f"Trace {index} would count a local day in two independent blocks")
    ranges.sort()
    for previous, current in zip(ranges, ranges[1:], strict=False):
        if previous[1] > current[0]:
            raise ValueError(f"Trace windows {previous[2]} and {current[2]} overlap")


def _resolution(
    settings: Settings, n_plans: int, n_zones: int, groups: list[Row], *, pairwise: bool
) -> Row:
    """Theoretical lower bounds. Ties or zero contrasts can raise the realised p-value."""
    members: dict[str, set[str]] = defaultdict(set)
    for ctx in settings.contexts:
        members[ctx.stratum].add(ctx.block_id)
    n = len({ctx.block_id for ctx in settings.contexts})
    complete = all(len(values) == n for values in members.values())
    exact = n <= EXACT_SIGN_FLIP_MAX_PAIRS
    floor = 2 / 2**n if exact else 1 / (1 + settings.repetitions)
    available = complete and n >= MINIMUM_BLOCKS
    notes = ["The resolution applies to weighted comparisons with nonempty paired samples."]
    if not available:
        notes.append("Weighted uncertainty is unavailable with too few or incomplete blocks.")
    elif exact and floor > 0.05:
        notes.append("No two-sided p-value of 0.05 or lower is attainable with this many blocks.")
    elif not exact:
        notes.append("The floor is set by Monte Carlo repetitions. It is not an exact test.")
    notes.append("A resolution limit is not a power calculation. Ties can raise the minimum.")
    conditions = len(settings.ages_ms) * len(settings.variants) * (2 if settings.outages else 1)
    pairs = n_plans * (n_plans - 1) // 2 if pairwise else n_plans - 1
    comparisons = pairs * len(settings.policies) * conditions
    labels: dict[str, set[str]] = defaultdict(set)
    for row in groups:
        labels[row["group_set"]].add(row["group"])
    scopes = [("overall", "", 1), ("zone", "", n_zones)]
    scopes += [("group", label, len(items)) for label, items in sorted(labels.items())]
    families = []
    for scope, name, size in scopes:
        count = size * comparisons
        families.append(
            {
                "scope": scope,
                "group_set": name,
                "tests": count,
                "holm_first_cutoff": 0.05 / count,
                "min_holm_p": min(1.0, floor * count) if available else None,
            }
        )
    return {
        "n_blocks": n,
        "complete_blocks": complete,
        "method": "exact sign flips" if exact else "Monte Carlo sign flips",
        "min_p": floor if available else None,
        "families": families,
        "note": " ".join(notes),
    }


def _limits(plans: list[Row], settings: Settings, resolution: Row) -> tuple[int, int]:
    runs = sum(p["protocol"]["run_count"] for p in plans)
    tasks = sum(p["protocol"]["expected_tasks"] for p in plans)
    sites = sum(len(p["protocol"]["design"]["sites"]) * p["protocol"]["run_count"] for p in plans)
    if runs > MAX_RUNS or tasks > MAX_TASKS or sites * (settings.duration_s + 1) > 12_000_000:
        raise ValueError("The combined plans exceed the run, task or site update budget")
    if sites * (settings.duration_s // settings.bin_s) > MAX_CELLS:
        raise ValueError("More than 150,000 execution site bins. Use fewer sites or wider bins")
    tests = sum(family["tests"] for family in resolution["families"])
    # Each test also has unadjusted stratum estimates. Bound the work of exact
    # enumeration by the actual block counts, including any incomplete strata.
    counts = [
        len({c.block_id for c in settings.contexts if c.stratum == key}) for key in settings.weights
    ]
    if resolution["complete_blocks"]:
        counts.append(resolution["n_blocks"])
    draws = sum(
        settings.repetitions + (2**n if n <= EXACT_SIGN_FLIP_MAX_PAIRS else settings.repetitions)
        for n in counts
        if n >= MINIMUM_BLOCKS
    )
    if (
        tests * draws > 24_000_000
        or tests * (len(settings.weights) + 1) > MAX_CELLS
        or tests * len(settings.contexts) > MAX_CELLS
    ):
        raise ValueError("Reduce the number of plan comparisons, groups, conditions or resamples")
    return runs, tasks


def group_source(groups: list[Row]) -> bytes | None:
    """Reverse only the public, canonical group mapping to validate it on replay."""
    if not groups:
        return None
    if len(groups) > 4 * 257:
        raise ValueError("Too many group assignments")
    lines = [",".join(GROUP_COLUMNS)]
    for row in groups:
        if set(row) != set(GROUP_COLUMNS) or not all(
            isinstance(value, str) and IDENTIFIER.fullmatch(value) for value in row.values()
        ):
            raise ValueError("Invalid group assignment")
        if row["zone_id"] != OUTSIDE:
            lines.append(",".join(row[key] for key in GROUP_COLUMNS))
    return ("\n".join(lines) + "\n").encode()


def metadata(
    plans: list[Row],
    threshold: int,
    groups: list[Row],
    zone_ids: Sequence[str],
    *,
    pairwise: bool = False,
) -> tuple[Row, Settings]:
    """Require the same workload, geographies and recording identities for every plan."""
    if type(pairwise) is not bool:
        raise ValueError("The pairwise comparison option must be a boolean")
    names = [p["plan"] for p in plans]
    _names(names)
    first = plans[0]["protocol"]
    settings = read_record(Settings, canonical(first["design"]["settings"]))
    _check_windows(first["traces"], settings)

    def fixed(p: Row) -> bytes:
        return canonical(
            {
                **{
                    k: v
                    for k, v in p.items()
                    if k not in ("design", "sites_geojson", "protocol_sha256")
                },
                "design": {k: v for k, v in p["design"].items() if k != "sites"},
            }
        )

    invariant = fixed(first)
    for item in plans:
        if fixed(item["protocol"]) != invariant:
            raise ValueError("Only the site table may change between plans")
    resolution = _resolution(settings, len(names), len(zone_ids) + 1, groups, pairwise=pairwise)
    runs, tasks = _limits(plans, settings, resolution)
    return {
        "format": PROTOCOL_FORMAT,
        "reference": names[0],
        **({"pairwise": True} if pairwise else {}),
        "plans": plans,
        "groups": groups,
        "evidence": EVIDENCE_LABEL,
        "mobility_source_class": first["mobility_source_class"],
        "min_spans": _threshold(threshold),
        "run_count": runs,
        "expected_tasks": tasks,
        "resolution": resolution,
    }, settings


def _alternative(first: Prepared, sites: tuple[Site, ...]) -> Prepared:
    # Reuse precisely the decoded private traces and common zone partition. Site
    # capacities do not enter the simulator's arrival stream or expected workload.
    design = first.design.model_copy(update={"sites": sites})
    plan = design.run_plan()
    _budget(plan, design, first.zones, first.protocol["run_count"])
    features = _site_features(design, first.zones, first.protocol["epsg"])
    public = {**first.protocol["design"], "sites": [site.model_dump(mode="json") for site in sites]}
    body = {k: v for k, v in first.protocol.items() if k != "protocol_sha256"}
    body.update(design=public, sites_geojson=features)
    return Prepared(
        design, plan, first.zones, first.items, {**body, "protocol_sha256": digest(body)}
    )


def _compose(
    studies: list[tuple[str, Prepared]],
    threshold: int,
    groups: bytes | None,
    *,
    pairwise: bool,
) -> Row:
    first = studies[0][1]
    mapping = parse_groups(groups, first.zones.ids)
    rows = [{"plan": name, "protocol": study.protocol} for name, study in studies]
    body, settings = metadata(rows, threshold, mapping, first.zones.ids, pairwise=pairwise)
    bins = settings.duration_s // settings.bin_s
    if body["run_count"] * bins * (len(first.zones.ids) + 1) > MAX_CELLS:
        raise ValueError("More than 150,000 planned zone bins across site plans. Use wider bins")
    exposure: list[Row] = []
    for name, study in studies:
        for number, recording in enumerate(study.items, 1):
            rows_for_trace = support_rows(
                recording.trace,
                study.zones,
                study.plan.rsus(),
                duration_s=settings.duration_s,
                bin_s=settings.bin_s,
                rate=settings.rate,
                min_spans=threshold,
            )
            exposure.extend({"plan": name, "trace": number, **r} for r in rows_for_trace)
    body["support"] = exposure
    protocol = {**body, "protocol_sha256": digest(body)}
    if len(canonical(protocol)) + 1 > MAX_PROTOCOL:
        raise ValueError("Site plan protocol exceeds 16 MB. Use fewer bins or simpler polygons")
    return protocol


def freeze_siting(
    settings: bytes,
    traces: Sequence[bytes],
    sites: Sequence[tuple[str, bytes]],
    *,
    classes: bytes | None = None,
    zones: bytes | None = None,
    groups: bytes | None = None,
    min_spans: int | None = None,
    pairwise: bool = False,
) -> Row:
    """Bind recording order, alternatives and population groups before observing effects."""
    _names([name for name, _ in sites])
    config = read_json(settings)
    if config.get("format") == SETTINGS_FORMAT:
        config["format"] = "traffictwin.urban.settings.v1"
        threshold = _threshold(config.pop("min_spans", 5))
    else:
        threshold = 5
    if min_spans is not None:
        threshold = _threshold(min_spans)
    design = Design(
        settings=read_record(Settings, canonical(config)),
        sites=parse_sites(sites[0][1]),
        classes=parse_classes(classes),
        polygons=read_json(zones) if zones is not None else None,
    )
    first = _prepare(design, traces)
    studies = [(sites[0][0], first)]
    studies.extend((name, _alternative(first, parse_sites(raw))) for name, raw in sites[1:])
    return _compose(studies, threshold, groups, pairwise=pairwise)


def prepare_siting(
    protocol: bytes, traces: Sequence[bytes]
) -> tuple[Row, list[tuple[str, Prepared]]]:
    """Rebuild every lock from the private traces before any simulation can run."""
    saved = read_json(protocol, limit=MAX_PROTOCOL)
    try:
        if saved.get("format") != PROTOCOL_FORMAT or not isinstance(saved.get("plans"), list):
            raise ValueError("Expected a frozen siting protocol")
        plans = saved["plans"]
        _names([p["plan"] for p in plans])
        threshold = _threshold(saved["min_spans"])
        first = _prepare(read_record(Design, canonical(plans[0]["protocol"]["design"])), traces)
        studies = [(plans[0]["plan"], first)]
        for row in plans[1:]:
            design = read_record(Design, canonical(row["protocol"]["design"]))
            studies.append((row["plan"], _alternative(first, design.sites)))
        rebuilt = _compose(
            studies, threshold, group_source(saved["groups"]), pairwise=saved.get("pairwise", False)
        )
        if canonical(rebuilt) != canonical(saved):
            raise ValueError(
                "Siting protocol or private traces changed. Freeze the intended inputs again"
            )
        return rebuilt, studies
    except (TypeError, KeyError, AttributeError, OverflowError, IndexError, RecursionError):
        raise ValueError("Invalid site plan structure") from None
