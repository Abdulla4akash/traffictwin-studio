"""Freeze local study inputs and reproduce a checked design before running any policy."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from traffictwin import __version__
from traffictwin.benchmark_json import unique_object
from traffictwin.env.model import EVIDENCE_LABEL, MODEL_VERSION
from traffictwin.env.study_plan import canonical, digest, read_record, study_inputs
from traffictwin.urban.design import Design, RunPlan, Settings
from traffictwin.urban.mobility import ImportedTrace, decode_trace
from traffictwin.urban.spatial import Zones, build_zones
from traffictwin.urban.tables import parse_classes, parse_sites

FORMAT = "traffictwin.urban.protocol.v1"
MAX_TRACE_BYTES = 128_000_000
MAX_CELLS = 150_000


@dataclass(frozen=True)
class Prepared:
    design: Design
    plan: RunPlan
    zones: Zones
    items: tuple[ImportedTrace, ...]
    protocol: dict[str, Any]


def read_json(raw: bytes, *, limit: int = 16_000_000) -> dict[str, Any]:
    if len(raw) > limit:
        raise ValueError("JSON document exceeds the size limit")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        if not isinstance(data, dict):
            raise ValueError("Expected one JSON object")
        canonical(data)  # Refuse NaN, infinity and numeric overflow, even in metadata.
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("Expected one finite UTF-8 JSON object with unique keys") from None
    return data


def _budget(plan: RunPlan, design: Design, zones: Zones, runs: int) -> None:
    # The engine also checks expected tasks per run and overall. Sparse or empty
    # trajectories still incur site ticks, zero cells and planned comparisons.
    ticks = (plan.duration_s + 1) * len(design.sites) * runs
    n_zones = len(zones.ids) + 1
    minimum = runs * n_zones * (plan.duration_s // design.settings.bin_s)
    if ticks > 12_000_000 or minimum > MAX_CELLS:
        raise ValueError(
            "Design exceeds the 12 million site-tick or 150,000 cell budget. "
            "Use fewer sites, runs or zones, a shorter horizon or wider time bins."
        )
    contrasts = (len(plan.policies) - 1) * len(plan.variants) * len(plan.ages_ms)
    contrasts *= (2 if plan.outages else 1) * (n_zones + 1)
    if contrasts * (1 + len(design.settings.weights)) * plan.repetitions > 12_000_000:
        raise ValueError("Design exceeds the contrast budget. Use fewer conditions or zones")


def _site_features(design: Design, zones: Zones, epsg: int) -> dict[str, Any]:
    from pyproj import Transformer
    from pyproj.exceptions import ProjError

    features = []
    try:
        transformer = Transformer.from_crs(epsg, 4326, always_xy=True)
        for site in design.sites:
            lon, lat = transformer.transform(site.x_m, site.y_m, errcheck=True)
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                raise ValueError("Site falls outside the geographic coordinate range")
            zone = zones.locate(site.x_m, site.y_m)
            if site.zone_id is not None and site.zone_id != zone:
                raise ValueError("Declared site zone disagrees with its position")
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                    "properties": {
                        "site_id": site.rsu_id,
                        "zone_id": zone,
                        **site.model_dump(exclude={"rsu_id", "zone_id"}),
                    },
                }
            )
    except ProjError:
        raise ValueError("Site coordinates cannot be transformed to WGS84") from None
    return {"type": "FeatureCollection", "features": features}


def _trace_record(item: ImportedTrace, index: int, identity: str) -> dict[str, Any]:
    info = item.manifest
    # Terms can include a private path or an access URL. Bind their content
    # without publishing the reference itself.
    return {
        "trace": index,
        "start_utc": info.wall_clock_start_utc,
        "fleet_population": info.fleet_population,
        "penetration": info.penetration,
        "step_s": info.step_s,
        "gap_ceiling_s": info.gap_ceiling_s,
        "speed_flag_mps": info.speed_flag_mps,
        "coordinates": info.coordinates,
        "terms_sha256": hashlib.sha256(info.terms_reference.encode()).hexdigest(),
        "source_sha256": item.source_sha256,
        "content_sha256": identity,
        "execution_sha256": item.trace.fingerprint(),
        "manifest_sha256": digest(info.model_dump(mode="json")),
        "qa_sha256": digest(item.qa),
    }


def _prepare(design: Design, traces: Sequence[bytes]) -> Prepared:
    settings = design.settings
    if len(traces) != len(settings.contexts) or sum(map(len, traces)) > MAX_TRACE_BYTES:
        raise ValueError("Supply one trace per context, in order, up to 128 MB in total")
    items = tuple(decode_trace(raw) for raw in traces)
    first = items[0].manifest
    if not re.fullmatch(r"[\w][\w .(),&-]{0,127}", first.fleet_population):
        raise ValueError("Use a plain public fleet label of at most 128 characters")
    for item, context in zip(items, settings.contexts, strict=True):
        info = item.manifest
        if info.source_class != first.source_class:
            raise ValueError(
                "Use separate protocols for observed, simulated and synthetic mobility"
            )
        if info.epsg != first.epsg or info.fleet_population != first.fleet_population:
            raise ValueError("Use a common projected CRS and fleet population within a study")
        if settings.local_date(info.wall_clock_start_utc) != context.recorded_date:
            raise ValueError("Recorded date disagrees with the trace start in the study time zone")
        try:
            datetime.fromisoformat(info.wall_clock_start_utc) + timedelta(
                seconds=settings.duration_s
            )
        except OverflowError:
            raise ValueError("Study window exceeds the calendar") from None
    plan = design.run_plan()
    runs, total, identities, _ = study_inputs(plan, tuple(item.trace for item in items))
    zones = build_zones(
        first.epsg,
        grid=settings.grid,
        geojson=canonical(design.polygons) if design.polygons is not None else None,
    )
    _budget(plan, design, zones, runs)
    sites = _site_features(design, zones, first.epsg)
    public = design.model_dump(mode="json")
    if design.polygons is not None:
        # Only spatial geometry and zone_id belong in the protocol. Third-party
        # feature attributes may identify individuals or contain private notes.
        public["polygons"] = zones.geojson
    payload = {
        "format": FORMAT,
        "software_version": __version__,
        "model_version": MODEL_VERSION,
        "evidence": EVIDENCE_LABEL,
        "mobility_source_class": first.source_class,
        "epsg": first.epsg,
        "design": public,
        "traces": [
            _trace_record(item, i, identity)
            for i, (item, identity) in enumerate(zip(items, identities, strict=True), 1)
        ],
        "run_count": runs,
        "expected_tasks": total,
        "sites_geojson": sites,
        "zones_geojson_sha256": digest(zones.geojson),
    }
    if len(canonical(payload)) > 15_500_000:
        raise ValueError("Protocol too large. Simplify the zone boundaries")
    return Prepared(design, plan, zones, items, {**payload, "protocol_sha256": digest(payload)})


def freeze_urban(
    settings: bytes,
    traces: Sequence[bytes],
    sites: bytes,
    *,
    classes: bytes | None = None,
    zones: bytes | None = None,
) -> dict[str, Any]:
    """Check a design and bind processed traces and settings without executing a policy."""
    design = Design(
        settings=read_record(Settings, settings),
        sites=parse_sites(sites),
        classes=parse_classes(classes),
        polygons=read_json(zones) if zones is not None else None,
    )
    return _prepare(design, traces).protocol


def prepare_run(protocol: bytes, traces: Sequence[bytes]) -> Prepared:
    saved = read_json(protocol)
    if saved.get("format") != FORMAT or "design" not in saved:
        raise ValueError("Expected a frozen urban study protocol")
    design = read_record(Design, canonical(saved["design"]))
    prepared = _prepare(design, traces)
    if canonical(prepared.protocol) != canonical(saved):
        raise ValueError("Protocol or trace identity changed. Freeze the intended inputs again")
    return prepared
