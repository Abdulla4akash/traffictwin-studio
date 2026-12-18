"""Single in-memory entry point for the urban study CLI and Studio."""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from traffictwin.env.study_plan import canonical, read_record
from traffictwin.urban.mobility import MobilityManifest, encode_trace, import_mobility
from traffictwin.urban.package import export_package, verify_package
from traffictwin.urban.protocol import read_json
from traffictwin.urban.study import check_mobility, freeze_urban, run_urban

__all__ = [
    "import_local",
    "check_mobility",
    "freeze_urban",
    "run_urban",
    "export_package",
    "verify_package",
    "read_json",
    "example_files",
]


def import_local(
    raw: bytes, manifest: bytes, *, parquet: bool = False
) -> tuple[bytes, dict[str, Any]]:
    """The first output is private even after replacing the original vehicle identifiers."""
    try:
        declaration = read_record(MobilityManifest, canonical(read_json(manifest)))
    except ValidationError as exc:
        problem = exc.errors(include_url=False, include_input=False)[0]
        fields = ".".join(str(k) for k in problem["loc"] if k in MobilityManifest.model_fields)
        raise ValueError(f"Check manifest {fields or 'fields'}. {problem['msg']}") from None
    item = import_mobility(raw, declaration, parquet=parquet)
    return encode_trace(item), item.qa


def _template(data: dict[str, Any]) -> bytes:
    return (json.dumps(data, indent=2, allow_nan=False) + "\n").encode()


def example_files() -> dict[str, bytes]:
    """A synthetic two-site corridor. Its sensor counts are invented for software checks."""
    clock = "2026-01-05T08:00:"
    positions = ["vehicle_id,t_utc,x_m,y_m"]
    for t in range(0, 21, 5):
        for vehicle in range(2):
            positions.append(
                f"example-{vehicle},{clock}{t:02}Z,{500000 + 10 * t},{5900050 + vehicle * 2}"
            )
    return {
        "manifest.json": _template(
            {
                "format": "traffictwin.mobility.v1",
                "source_class": "synthetic",
                "fleet_population": "Example shuttles",
                "penetration": 1.0,
                "terms_reference": "Synthetic TrafficTwin example",
                "wall_clock_start_utc": clock + "00Z",
                "gap_ceiling_s": 6,
                "speed_flag_mps": 25,
                "step_s": 1,
                "epsg": 32630,
                "coordinates": "xy",
            }
        ),
        "mobility.csv": ("\n".join(positions) + "\n").encode(),
        "settings.json": _template(
            {
                "format": "traffictwin.urban.settings.v1",
                "contexts": [
                    {
                        "recorded_date": "2026-01-05",
                        "day_type": "weekday",
                        "period": "AM",
                        "block_id": "day-1",
                    }
                ],
                "weights": {"weekday/AM": 1.0},
                "time_zone": "Europe/London",
                "duration_s": 20,
                "bin_s": 10,
                "rate": 1.25,
                "seeds_per_trace": 2,
                "first_seed": 1,
                "ages_ms": [0, 100],
                "policies": ["ingress", "least-loaded"],
                "grid": {"x_m": 500000, "y_m": 5900000, "size_m": 100, "columns": 2, "rows": 1},
            }
        ),
        "sites.csv": (
            b"site_id,x_m,y_m,coverage_m,units,max_units,unit_speed_mcycles_s,waiting_spaces\n"
            b"west,500050,5900050,180,1,2,300,1\n"
            b"east,500150,5900050,180,2,3,1000,4\n"
        ),
        "classes.csv": (
            b"name,cycles,size_bytes,deadline_ms,weight\n"
            b"location,80000000,10000,400,0.75\n"
            b"image,200000000,200000,900,0.25\n"
        ),
        "observations.csv": (
            b"detector_id,x_m,y_m,heading_deg,bin_start_utc,bin_s,count_veh,"
            b"mean_speed_mps,quality,split\n"
            b"west,500050,5900050,90,2026-01-05T08:00:00Z,10,2,10,good,fit\n"
            b"west,500050,5900050,90,2026-01-05T08:00:10Z,10,0,,good,fit\n"
            b"east,500150,5900050,90,2026-01-05T08:00:00Z,10,0,,good,check\n"
            b"east,500150,5900050,90,2026-01-05T08:00:10Z,10,1,9,good,check\n"
        ),
    }
