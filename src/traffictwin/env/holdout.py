"""Check that a trained policy is evaluated on data it was not trained or tuned on.

A :class:`TrainingManifest` records the identities of the mobility traces and
workload seeds used to train (and optionally tune) one policy artifact. It is built
from the actual traces with :func:`build_training_manifest`; the artifact itself is
only hashed, never loaded or executed. :func:`check_holdout` compares a proposed
evaluation set with the manifest and reports any overlap, plus an optional
training-versus-evaluation on-time gap with a trace-level bootstrap interval.

The manifest is a declaration. The checks prove only that the evaluation data does
not overlap the data the manifest lists; see :data:`HOLDOUT_LIMITATIONS`.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from traffictwin.env.model import MobilityTrace

MANIFEST_SCHEMA: Final = "traffictwin.env.training_manifest/v1"
REPORT_SCHEMA = "traffictwin.env.holdout_check/v1"
CONTENT_SCHEMA = "traffictwin.env.mobility_content/v1"

DEFAULT_WINDOW_SAMPLES = 16
DEFAULT_WINNOW_WINDOW = 10
DEFAULT_MIN_SHARED_SAMPLES = 60
DEFAULT_MIN_SHARED_FRACTION = 0.5
MAX_WINDOW_SAMPLES = 32
MAX_WINNOW_WINDOW = 32
MAX_MIN_SHARED_SAMPLES = 300
BOOTSTRAP_RESAMPLES = 2000
_BOOTSTRAP_SEED = "traffictwin.env.holdout|bootstrap|v1"

HOLDOUT_LIMITATIONS = (
    "The manifest is a declaration made when it was built; the check cannot prove that "
    "the artifact was trained only on the listed traces and seeds.",
    "The artifact is identified by the SHA-256 of its bytes; it is never loaded, executed "
    "or deserialised, so its behaviour is not checked.",
    "Trace identity is content-only: source labels, file names and vehicle names are "
    "ignored. A trace that is resampled, reprojected, rounded or jittered gets a new "
    "identity and is not recognised as a copy.",
    "Recording segments are found by matching runs of consecutive samples with equal "
    "positions and time gaps that reach a track boundary at both ends, as when one time "
    "window is cut from another. A trace is rejected only when, at one time shift, at "
    "least the manifest's minimum fraction of its vehicles share such a run; smaller "
    "shares are listed under notes. A track with fewer than the minimum samples but at "
    "least window plus winnow window minus one samples is matched when the whole track "
    "appears in the other track, and such matches count toward the same fraction, with "
    "each reference vehicle paired with at most one evaluation vehicle at that shift; "
    "shorter tracks are matched only as identical whole tracks. The report counts such "
    "tracks on both sides, and any non-default segment settings, under unchecked.",
    "Synthetic traces with repetitive geometry (for example a slow vehicle on a street "
    "grid) can contain identical runs by chance and may be rejected. The shorter the "
    "tracks and the fewer the vehicles, the likelier this is: with two vehicles one "
    "chance match already reaches a fraction of one half.",
    "Workload overlap is by seed: the simulator draws each vehicle's task stream from "
    "the seed and vehicle name, so a shared seed is rejected for every scenario.",
    "Scenario fingerprints are recorded as declared and are not compared, because the "
    "check receives traces rather than scenarios.",
    "If tuning data was not declared, overlap with tuning data cannot be excluded.",
    "The on-time gap is descriptive. Training rates are copied from the manifest and "
    "evaluation rates from the caller; neither is recomputed here. Traces are the "
    "resampling unit; seeds and tasks within a trace are not treated as independent "
    "replicates.",
)

_Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
_Seed = Annotated[int, Field(ge=0)]
_Rate = Annotated[float, Field(ge=0.0, le=1.0)]


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", allow_inf_nan=False)


class VehicleTrackIdentity(_Strict):
    """One vehicle's samples, without its name."""

    track_sha256: _Sha256
    samples: int = Field(ge=1)
    segment_fingerprints: tuple[
        tuple[Annotated[int, Field(ge=0)], Annotated[int, Field(ge=0)], _Fingerprint], ...
    ]
    """``(sample offset, sample time in microseconds, hash)`` for each winnowed run."""

    @model_validator(mode="after")
    def _ordered(self) -> VehicleTrackIdentity:
        offsets = [offset for offset, _, _ in self.segment_fingerprints]
        times = [time_us for _, time_us, _ in self.segment_fingerprints]
        if any(later <= earlier for earlier, later in zip(times, times[1:], strict=False)):
            raise ValueError("segment fingerprint times must increase")
        if any(later <= earlier for earlier, later in zip(offsets, offsets[1:], strict=False)):
            raise ValueError("segment fingerprint offsets must increase")
        if offsets and offsets[-1] >= self.samples:
            raise ValueError("segment fingerprint offset is beyond the track")
        return self


class TraceIdentity(_Strict):
    """Content identity of one mobility trace. ``label`` is informative only."""

    label: str
    content_sha256: _Sha256
    step_us: int = Field(ge=1)
    vehicles: tuple[VehicleTrackIdentity, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> TraceIdentity:
        digests = [vehicle.track_sha256 for vehicle in self.vehicles]
        if digests != sorted(digests):
            raise ValueError("vehicles must be sorted by track_sha256")
        if _content_digest(self.step_us, digests) != self.content_sha256:
            raise ValueError("content_sha256 does not match the vehicle tracks")
        return self

    @property
    def samples(self) -> int:
        return sum(vehicle.samples for vehicle in self.vehicles)


class TrainingManifest(_Strict):
    """What one policy artifact was trained and tuned on, as declared by its builder.

    ``tuning_traces``/``tuning_workload_seeds`` are ``None`` when tuning was not
    declared and ``()`` when it was declared that no tuning data was used.
    ``training_on_time_rates`` holds one mean on-time rate per training trace. The
    ``segment_*`` fields fix how recording segments are fingerprinted and matched.
    """

    schema_version: Literal["traffictwin.env.training_manifest/v1"] = MANIFEST_SCHEMA
    policy_name: str = Field(min_length=1)
    artifact_sha256: _Sha256
    scenario_fingerprints: tuple[_Sha256, ...] = Field(min_length=1)
    training_traces: tuple[TraceIdentity, ...] = Field(min_length=1)
    training_workload_seeds: tuple[_Seed, ...] = Field(min_length=1)
    tuning_traces: tuple[TraceIdentity, ...] | None = None
    tuning_workload_seeds: tuple[_Seed, ...] | None = None
    training_on_time_rates: tuple[_Rate, ...] | None = None
    segment_window_samples: int = Field(default=DEFAULT_WINDOW_SAMPLES, ge=2, le=MAX_WINDOW_SAMPLES)
    segment_winnow_window: int = Field(default=DEFAULT_WINNOW_WINDOW, ge=1, le=MAX_WINNOW_WINDOW)
    segment_min_shared_samples: int = Field(
        default=DEFAULT_MIN_SHARED_SAMPLES, ge=2, le=MAX_MIN_SHARED_SAMPLES
    )
    segment_min_shared_fraction: float = Field(default=DEFAULT_MIN_SHARED_FRACTION, gt=0, le=1)

    @model_validator(mode="after")
    def _consistent(self) -> TrainingManifest:
        for name in ("training_workload_seeds", "tuning_workload_seeds"):
            seeds = getattr(self, name)
            if seeds is not None and len(set(seeds)) != len(seeds):
                raise ValueError(f"{name} contains duplicates")
        for name in ("training_traces", "tuning_traces"):
            traces = getattr(self, name)
            if traces is not None:
                contents = [trace.content_sha256 for trace in traces]
                if len(set(contents)) != len(contents):
                    raise ValueError(f"{name} contains the same content twice")
        rates = self.training_on_time_rates
        if rates is not None and len(rates) != len(self.training_traces):
            raise ValueError("training_on_time_rates needs one rate per training trace")
        _check_segment_settings(
            window_samples=self.segment_window_samples,
            winnow_window=self.segment_winnow_window,
            min_shared_samples=self.segment_min_shared_samples,
            min_shared_fraction=self.segment_min_shared_fraction,
        )
        return self

    @property
    def tuning_declared(self) -> bool:
        return self.tuning_traces is not None and self.tuning_workload_seeds is not None


def _whole_number(value: object, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low} to {high}")
    return value


def _check_segment_settings(
    *,
    window_samples: object,
    winnow_window: object,
    min_shared_samples: object = DEFAULT_MIN_SHARED_SAMPLES,
    min_shared_fraction: object = DEFAULT_MIN_SHARED_FRACTION,
) -> None:
    """Reject segment settings outside the supported bounds, before any hashing.

    The bounds keep fingerprinting cheap and stop thresholds so large that no track in
    a bounded study could reach them, which would silently switch the check off.
    """

    window = _whole_number(window_samples, "segment window_samples", 2, MAX_WINDOW_SAMPLES)
    _whole_number(winnow_window, "segment winnow_window", 1, MAX_WINNOW_WINDOW)
    _whole_number(min_shared_samples, "segment min_shared_samples", window, MAX_MIN_SHARED_SAMPLES)
    if (
        isinstance(min_shared_fraction, bool)
        or not isinstance(min_shared_fraction, int | float)
        or not 0 < min_shared_fraction <= 1
    ):
        raise ValueError("segment min_shared_fraction must be above 0 and at most 1")


def _segment_settings_disclosure(manifest: TrainingManifest) -> list[str]:
    """Name every segment setting that differs from the default check."""

    settings = (
        ("window_samples", manifest.segment_window_samples, DEFAULT_WINDOW_SAMPLES),
        ("winnow_window", manifest.segment_winnow_window, DEFAULT_WINNOW_WINDOW),
        ("min_shared_samples", manifest.segment_min_shared_samples, DEFAULT_MIN_SHARED_SAMPLES),
        (
            "min_shared_fraction",
            manifest.segment_min_shared_fraction,
            DEFAULT_MIN_SHARED_FRACTION,
        ),
    )
    changed = [
        f"{name}={value} (default {default})"
        for name, value, default in settings
        if value != default
    ]
    if not changed:
        return []
    return [
        "The manifest uses non-default segment settings: "
        + ", ".join(changed)
        + ". Shared recordings are detected differently from the default check."
    ]


def _content_digest(step_us: int, track_digests: Sequence[str]) -> str:
    text = f"{CONTENT_SCHEMA}|{step_us}|" + ",".join(sorted(track_digests))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def _number(value: float) -> str:
    # Adding 0.0 turns -0.0 into 0.0; repr round-trips every finite float exactly.
    return repr(float(value) + 0.0)


def _track_digest(times: Sequence[int], xs: Sequence[float], ys: Sequence[float]) -> str:
    digest = hashlib.sha256()
    for time_us, x_m, y_m in zip(times, xs, ys, strict=True):
        digest.update(f"{int(time_us)},{_number(x_m)},{_number(y_m)};".encode("ascii"))
    return digest.hexdigest()


def mobility_content_sha256(trace: MobilityTrace) -> str:
    """Return a SHA-256 of the sampled content of ``trace``.

    It covers the step and every vehicle's sample times and positions. It ignores
    ``trace.source`` and the vehicle names, so a renamed copy has the same identity.
    """

    return _content_digest(
        trace.step_us,
        [
            _track_digest(trace.times_us[vehicle], trace.xs_m[vehicle], trace.ys_m[vehicle])
            for vehicle in trace.vehicles
        ],
    )


def _segment_fingerprints(
    times: Sequence[int],
    xs: Sequence[float],
    ys: Sequence[float],
    *,
    window_samples: int,
    winnow_window: int,
) -> tuple[tuple[int, int, str], ...]:
    """Winnow hashes of every run of ``window_samples`` consecutive samples.

    Each run is hashed from its positions and the time gaps inside it, so the same
    stretch of a recording matches after the trace has been shifted in time. Any run
    of at least ``window_samples + winnow_window - 1`` equal samples shares a
    fingerprint (Schleimer, Wilkerson and Aiken, 2003).
    """

    count = len(times)
    if count < window_samples:
        return ()
    tokens = [f"{_number(x_m)},{_number(y_m)}" for x_m, y_m in zip(xs, ys, strict=True)]
    gaps = ["0"] + [str(int(b) - int(a)) for a, b in zip(times, times[1:], strict=False)]
    hashes: list[str] = []
    for start in range(count - window_samples + 1):
        parts = [tokens[start]] + [
            f"{gaps[index]}:{tokens[index]}" for index in range(start + 1, start + window_samples)
        ]
        text = "|".join(parts)
        hashes.append(hashlib.sha256(text.encode("ascii")).hexdigest()[:16])
    chosen: dict[int, str] = {}
    width = min(winnow_window, len(hashes))
    for start in range(len(hashes) - width + 1):
        window = hashes[start : start + width]
        smallest = min(window)
        # Take the rightmost minimum, as in the winnowing paper.
        offset = start + width - 1 - window[::-1].index(smallest)
        chosen[offset] = smallest
    return tuple((offset, int(times[offset]), value) for offset, value in sorted(chosen.items()))


def trace_identity(
    trace: MobilityTrace,
    *,
    window_samples: int = DEFAULT_WINDOW_SAMPLES,
    winnow_window: int = DEFAULT_WINNOW_WINDOW,
) -> TraceIdentity:
    """Describe ``trace`` by content. The label is ``trace.source`` for display only."""

    _check_segment_settings(window_samples=window_samples, winnow_window=winnow_window)
    vehicles = [
        VehicleTrackIdentity(
            track_sha256=_track_digest(
                trace.times_us[vehicle], trace.xs_m[vehicle], trace.ys_m[vehicle]
            ),
            samples=len(trace.times_us[vehicle]),
            segment_fingerprints=_segment_fingerprints(
                trace.times_us[vehicle],
                trace.xs_m[vehicle],
                trace.ys_m[vehicle],
                window_samples=window_samples,
                winnow_window=winnow_window,
            ),
        )
        for vehicle in trace.vehicles
    ]
    vehicles.sort(key=lambda item: (item.track_sha256, item.segment_fingerprints))
    digests = [vehicle.track_sha256 for vehicle in vehicles]
    return TraceIdentity(
        label=trace.source,
        content_sha256=_content_digest(trace.step_us, digests),
        step_us=trace.step_us,
        vehicles=tuple(vehicles),
    )


def artifact_file_sha256(path: str | Path) -> str:
    """Hash an artifact file's bytes without loading or deserialising it."""

    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def build_training_manifest(
    *,
    policy_name: str,
    artifact_sha256: str,
    scenario_fingerprints: Sequence[str],
    training_traces: Sequence[MobilityTrace],
    training_workload_seeds: Sequence[int],
    tuning_traces: Sequence[MobilityTrace] | None = None,
    tuning_workload_seeds: Sequence[int] | None = None,
    training_on_time_rates: Sequence[float] | None = None,
    segment_window_samples: int = DEFAULT_WINDOW_SAMPLES,
    segment_winnow_window: int = DEFAULT_WINNOW_WINDOW,
    segment_min_shared_samples: int = DEFAULT_MIN_SHARED_SAMPLES,
    segment_min_shared_fraction: float = DEFAULT_MIN_SHARED_FRACTION,
) -> TrainingManifest:
    """Build a manifest from the traces and seeds actually used for training.

    Pass ``tuning_traces=()`` and ``tuning_workload_seeds=()`` to declare that no
    tuning data was used; leaving them ``None`` records that tuning was not declared.
    Segment settings outside the supported bounds raise ``ValueError`` before any
    trace is fingerprinted.
    """

    _check_segment_settings(
        window_samples=segment_window_samples,
        winnow_window=segment_winnow_window,
        min_shared_samples=segment_min_shared_samples,
        min_shared_fraction=segment_min_shared_fraction,
    )

    def identities(traces: Sequence[MobilityTrace]) -> tuple[TraceIdentity, ...]:
        return tuple(
            trace_identity(
                trace,
                window_samples=segment_window_samples,
                winnow_window=segment_winnow_window,
            )
            for trace in traces
        )

    return TrainingManifest(
        policy_name=policy_name,
        artifact_sha256=artifact_sha256,
        scenario_fingerprints=tuple(scenario_fingerprints),
        training_traces=identities(training_traces),
        training_workload_seeds=tuple(training_workload_seeds),
        tuning_traces=None if tuning_traces is None else identities(tuning_traces),
        tuning_workload_seeds=(
            None if tuning_workload_seeds is None else tuple(tuning_workload_seeds)
        ),
        training_on_time_rates=(
            None if training_on_time_rates is None else tuple(training_on_time_rates)
        ),
        segment_window_samples=segment_window_samples,
        segment_winnow_window=segment_winnow_window,
        segment_min_shared_samples=segment_min_shared_samples,
        segment_min_shared_fraction=segment_min_shared_fraction,
    )


def _shared_time_shifts(
    evaluation: VehicleTrackIdentity,
    reference: VehicleTrackIdentity,
    *,
    window_samples: int,
    winnow_window: int,
    min_samples: int,
) -> set[int]:
    """Return the time shifts at which the two tracks share a cut-out stretch of recording.

    A run of consecutive shared fingerprints counts when it spans at least
    ``min_samples`` samples and reaches a track boundary at both ends, as happens when
    one recording window is cut from another. The shift is reference time minus
    evaluation time.
    """

    tolerance = window_samples + winnow_window
    eval_prints = evaluation.segment_fingerprints
    ref_prints = reference.segment_fingerprints
    positions: dict[str, list[int]] = {}
    for index, (_, _, value) in enumerate(ref_prints):
        positions.setdefault(value, []).append(index)
    shifts: set[int] = set()
    previous: dict[int, int] = {}
    for index, (offset, time_us, value) in enumerate(eval_prints):
        current: dict[int, int] = {}
        for ref_index in positions.get(value, ()):
            start = previous.get(ref_index - 1, index)
            current[ref_index] = start
            ref_start = ref_index - (index - start)
            span = offset - eval_prints[start][0] + window_samples
            starts_at_edge = (
                eval_prints[start][0] <= tolerance or ref_prints[ref_start][0] <= tolerance
            )
            ends_at_edge = (
                offset + window_samples >= evaluation.samples - tolerance
                or ref_prints[ref_index][0] + window_samples >= reference.samples - tolerance
            )
            if span >= min_samples and starts_at_edge and ends_at_edge:
                shifts.add(ref_prints[ref_index][1] - time_us)
        previous = current
    return shifts


def _whole_track_shifts(inner: VehicleTrackIdentity, outer: VehicleTrackIdentity) -> set[int]:
    """Return the time shifts at which every fingerprint of ``inner`` lies in ``outer``.

    All of ``inner``'s fingerprints must appear in ``outer`` at one sample offset and
    one time shift (outer time minus inner time). The caller only asks this for
    tracks with at least ``window_samples + winnow_window - 1`` samples: their
    winnowing windows have full width, so a track copied whole into a longer
    recording keeps every fingerprint there.
    """

    prints = inner.segment_fingerprints
    if not prints or inner.samples > outer.samples:
        return set()
    available = set(outer.segment_fingerprints)
    first_offset, first_time, first_value = prints[0]
    shifts: set[int] = set()
    for offset, time_us, value in outer.segment_fingerprints:
        if value != first_value:
            continue
        delta, shift = offset - first_offset, time_us - first_time
        if all((o + delta, t + shift, v) in available for o, t, v in prints):
            shifts.add(shift)
    return shifts


def _paired_vehicles(pairs: Sequence[tuple[int, int]]) -> set[int]:
    """Return the evaluation vehicles in a largest one-to-one pairing of ``pairs``.

    Each pair is ``(evaluation vehicle, reference vehicle)``. Breadth-first augmenting
    paths find a maximum bipartite matching without recursion.
    """

    options: dict[int, list[int]] = {}
    for vehicle, reference in sorted(set(pairs)):
        options.setdefault(vehicle, []).append(reference)
    owner: dict[int, int] = {}  # reference vehicle -> evaluation vehicle
    partner: dict[int, int] = {}  # evaluation vehicle -> reference vehicle
    for start in options:
        reached_from: dict[int, int] = {}
        queue = [start]
        end: int | None = None
        for vehicle in queue:
            for reference in options[vehicle]:
                if reference in reached_from:
                    continue
                reached_from[reference] = vehicle
                if reference not in owner:
                    end = reference
                    break
                queue.append(owner[reference])
            if end is not None:
                break
        while end is not None:
            holder = reached_from[end]
            previous = partner.get(holder)
            owner[end], partner[holder] = holder, end
            end = None if holder == start else previous
    return set(partner)


def _bootstrap_gap(train: Sequence[float], evaluation: Sequence[float]) -> dict[str, Any]:
    train_mean = sum(train) / len(train)
    eval_mean = sum(evaluation) / len(evaluation)
    result: dict[str, Any] = {
        "status": "available",
        "unit": "trace",
        "training_traces": len(train),
        "evaluation_traces": len(evaluation),
        "training_mean_on_time_rate": train_mean,
        "evaluation_mean_on_time_rate": eval_mean,
        "gap_evaluation_minus_training": eval_mean - train_mean,
        "ci95": None,
        "method": None,
        "uncertainty_note": None,
    }
    if len(train) < 2 or len(evaluation) < 2:
        result["uncertainty_note"] = (
            "No interval: the bootstrap needs at least two independent traces on each side."
        )
        return result
    rng = random.Random(_BOOTSTRAP_SEED)  # noqa: S311 - resampling, not security
    gaps = sorted(
        sum(rng.choices(evaluation, k=len(evaluation))) / len(evaluation)
        - sum(rng.choices(train, k=len(train))) / len(train)
        for _ in range(BOOTSTRAP_RESAMPLES)
    )
    lower = gaps[int(0.025 * BOOTSTRAP_RESAMPLES)]
    upper = gaps[int(0.975 * BOOTSTRAP_RESAMPLES) - 1]
    result["ci95"] = [lower, upper]
    result["method"] = (
        f"percentile bootstrap, {BOOTSTRAP_RESAMPLES} resamples, training and evaluation "
        "trace means resampled independently, fixed seed"
    )
    return result


def check_holdout(
    manifest: TrainingManifest,
    *,
    policy_name: str,
    artifact_sha256: str,
    traces: Sequence[MobilityTrace],
    workload_seeds: Sequence[int],
    on_time_rates: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Compare an evaluation set with ``manifest`` and report overlap and the on-time gap.

    ``on_time_rates`` holds one mean on-time rate per evaluation trace, in the order of
    ``traces``. Malformed input raises ``ValueError``; a mismatch or overlap gives
    ``status == "REJECTED"`` with one entry per problem in ``reasons``.
    """

    # A manifest changed with model_copy(update=...) skips validation; recheck the
    # settings before fingerprinting any trace.
    _check_segment_settings(
        window_samples=manifest.segment_window_samples,
        winnow_window=manifest.segment_winnow_window,
        min_shared_samples=manifest.segment_min_shared_samples,
        min_shared_fraction=manifest.segment_min_shared_fraction,
    )
    if not traces:
        raise ValueError("give at least one evaluation trace")
    if not workload_seeds:
        raise ValueError("give at least one evaluation workload seed")
    if any(
        isinstance(seed, bool) or not isinstance(seed, int) or seed < 0 for seed in workload_seeds
    ):
        raise ValueError("workload seeds must be non-negative integers")
    rates: list[float] | None = None
    if on_time_rates is not None:
        if len(on_time_rates) != len(traces):
            raise ValueError("on_time_rates needs one rate per evaluation trace")
        if any(
            isinstance(rate, bool) or not isinstance(rate, int | float) for rate in on_time_rates
        ):
            raise ValueError("on-time rates must be numbers")
        rates = [float(rate) for rate in on_time_rates]
        if any(not 0.0 <= rate <= 1.0 for rate in rates):
            raise ValueError("on-time rates must be between 0 and 1")

    reasons: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    if policy_name != manifest.policy_name:
        reasons.append(
            {
                "code": "policy_mismatch",
                "detail": f"manifest is for {manifest.policy_name!r}, not {policy_name!r}",
            }
        )
    if artifact_sha256 != manifest.artifact_sha256:
        reasons.append(
            {
                "code": "artifact_mismatch",
                "detail": "the artifact SHA-256 differs from the one in the manifest",
            }
        )

    evaluated = [
        trace_identity(
            trace,
            window_samples=manifest.segment_window_samples,
            winnow_window=manifest.segment_winnow_window,
        )
        for trace in traces
    ]
    first_index: dict[str, int] = {}
    for index, identity in enumerate(evaluated):
        if identity.content_sha256 in first_index:
            reasons.append(
                {
                    "code": "duplicate_evaluation_trace",
                    "evaluation_trace": index,
                    "same_as_evaluation_trace": first_index[identity.content_sha256],
                }
            )
        else:
            first_index[identity.content_sha256] = index
    seen_seeds: set[int] = set()
    for seed in workload_seeds:
        if seed in seen_seeds:
            reasons.append({"code": "duplicate_evaluation_seed", "seed": seed})
        seen_seeds.add(seed)

    references: list[tuple[str, tuple[TraceIdentity, ...], tuple[int, ...]]] = [
        ("training", manifest.training_traces, manifest.training_workload_seeds)
    ]
    if manifest.tuning_traces is not None or manifest.tuning_workload_seeds is not None:
        references.append(
            ("tuning", manifest.tuning_traces or (), manifest.tuning_workload_seeds or ())
        )

    for against, reference_traces, reference_seeds in references:
        for seed in sorted(seen_seeds & set(reference_seeds)):
            reasons.append({"code": "shared_workload_seed", "against": against, "seed": seed})
        for index, identity in enumerate(evaluated):
            found, minor = _trace_overlaps(manifest, against, index, identity, reference_traces)
            reasons.extend(found)
            notes.extend(minor)

    if manifest.tuning_traces is None and manifest.tuning_workload_seeds is None:
        tuning_state = "not_declared"
    elif (
        manifest.tuning_declared
        and not manifest.tuning_traces
        and not manifest.tuning_workload_seeds
    ):
        tuning_state = "declared_none"
    elif manifest.tuning_declared:
        tuning_state = "declared"
    else:
        tuning_state = "partly_declared"

    unchecked: list[str] = []
    if tuning_state in {"not_declared", "partly_declared"}:
        unchecked.append("Tuning data was not fully declared; overlap with it cannot be excluded.")
    unchecked.extend(_segment_settings_disclosure(manifest))
    reference_identities = [
        trace for _, reference_traces, _ in references for trace in reference_traces
    ]
    for side, identities in (("evaluation", evaluated), ("reference", reference_identities)):
        unchecked.extend(_short_track_disclosures(manifest, side, identities))

    rejected = bool(reasons)
    gap: dict[str, Any]
    if rejected:
        gap = {"status": "withheld", "reason": "The evaluation set is not held out."}
    elif rates is None:
        gap = {"status": "unavailable", "reason": "No evaluation on-time rates were given."}
    elif manifest.training_on_time_rates is None:
        gap = {
            "status": "unavailable",
            "reason": "The manifest records no per-trace training on-time rates.",
        }
    else:
        gap = _bootstrap_gap(manifest.training_on_time_rates, rates)

    return {
        "schema": REPORT_SCHEMA,
        "status": "REJECTED" if rejected else "NO_OVERLAP_DETECTED",
        "policy_name": policy_name,
        "artifact_sha256": artifact_sha256,
        "reasons": reasons,
        "notes": notes,
        "unchecked": unchecked,
        "evaluation": {
            "traces": [
                {
                    "label": identity.label,
                    "content_sha256": identity.content_sha256,
                    "vehicles": len(identity.vehicles),
                    "samples": identity.samples,
                }
                for identity in evaluated
            ],
            "workload_seeds": list(workload_seeds),
        },
        "declared": {
            "training_traces": [trace.content_sha256 for trace in manifest.training_traces],
            "training_workload_seeds": list(manifest.training_workload_seeds),
            "tuning": tuning_state,
            "scenario_fingerprints": list(manifest.scenario_fingerprints),
            "scenario_fingerprints_verified": False,
        },
        "segment_check": {
            "window_samples": manifest.segment_window_samples,
            "winnow_window": manifest.segment_winnow_window,
            "min_shared_samples": manifest.segment_min_shared_samples,
            "min_shared_fraction": manifest.segment_min_shared_fraction,
        },
        "generalisation_gap": gap,
        "limitations": list(HOLDOUT_LIMITATIONS),
    }


def _short_track_disclosures(
    manifest: TrainingManifest, side: str, identities: Sequence[TraceIdentity]
) -> list[str]:
    """Say how many tracks on one side are too short for the full segment check."""

    guaranteed = manifest.segment_window_samples + manifest.segment_winnow_window - 1
    lengths = [vehicle.samples for identity in identities for vehicle in identity.vehicles]
    too_short = sum(1 for samples in lengths if samples < guaranteed)
    whole_only = sum(
        1 for samples in lengths if guaranteed <= samples < manifest.segment_min_shared_samples
    )
    messages: list[str] = []
    if too_short:
        messages.append(
            f"{too_short} {side} vehicle track(s) are shorter than {guaranteed} samples. "
            "They are matched only as identical whole tracks (same samples at the same "
            "times); time-shifted shared segments were not reliably checked."
        )
    if whole_only:
        messages.append(
            f"{whole_only} {side} vehicle track(s) have {guaranteed} to "
            f"{manifest.segment_min_shared_samples - 1} samples. They are matched as identical "
            "whole tracks or when the whole track appears time-shifted in another track; "
            "shorter shared stretches were not checked."
        )
    return messages


def _trace_overlaps(
    manifest: TrainingManifest,
    against: str,
    index: int,
    identity: TraceIdentity,
    reference_traces: Sequence[TraceIdentity],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return rejecting overlaps and below-threshold shared content for one trace.

    Vehicles with an identical track (same samples at the same times) count at time
    shift zero. The trace is rejected when, at one time shift, at least
    ``segment_min_shared_fraction`` of its vehicles share a recording with the
    reference trace. Smaller shares are noted but do not reject, because repetitive
    synthetic traces can share short stretches by chance.

    A track too short for the minimum run but long enough for full-width winnowing
    (``window + winnow window - 1`` samples) may instead match as a whole track inside
    a reference track, or the reverse. Such whole-track matches count toward the same
    fraction at their time shift, so a short window cut from a training recording is
    rejected when enough of its vehicles were copied even if a few are new. Each
    reference vehicle backs at most one whole-track match at a shift.
    """

    reasons: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    min_samples = manifest.segment_min_shared_samples
    guaranteed = manifest.segment_window_samples + manifest.segment_winnow_window - 1
    vehicles = len(identity.vehicles)
    for ref_index, reference in enumerate(reference_traces):
        where = {"against": against, "evaluation_trace": index, "reference_trace": ref_index}
        if identity.content_sha256 == reference.content_sha256:
            reasons.append({"code": "duplicate_trace_content", **where})
            continue
        ref_tracks = {vehicle.track_sha256 for vehicle in reference.vehicles}
        by_shift: dict[int, set[int]] = {}
        whole: list[tuple[int, int, int]] = []
        identical = 0
        for vehicle_index, vehicle in enumerate(identity.vehicles):
            if vehicle.track_sha256 in ref_tracks:
                identical += 1
                by_shift.setdefault(0, set()).add(vehicle_index)
                continue
            for ref_vehicle_index, ref_vehicle in enumerate(reference.vehicles):
                for shift in _shared_time_shifts(
                    vehicle,
                    ref_vehicle,
                    window_samples=manifest.segment_window_samples,
                    winnow_window=manifest.segment_winnow_window,
                    min_samples=min_samples,
                ):
                    by_shift.setdefault(shift, set()).add(vehicle_index)
                shifts: set[int] = set()
                if guaranteed <= vehicle.samples < min_samples:
                    shifts |= _whole_track_shifts(vehicle, ref_vehicle)
                if guaranteed <= ref_vehicle.samples < min_samples:
                    shifts |= {-shift for shift in _whole_track_shifts(ref_vehicle, vehicle)}
                whole.extend((vehicle_index, ref_vehicle_index, shift) for shift in shifts)
        # A cut copies each reference vehicle once, so whole-track matches at one shift
        # count as a one-to-one pairing; this stops a repetitive reference track from
        # vouching for several evaluation tracks that fit it by chance.
        whole_by_shift: dict[int, list[tuple[int, int]]] = {}
        for vehicle_index, ref_vehicle_index, shift in whole:
            if vehicle_index not in by_shift.get(shift, set()):
                whole_by_shift.setdefault(shift, []).append((vehicle_index, ref_vehicle_index))
        for shift, pairs in whole_by_shift.items():
            by_shift.setdefault(shift, set()).update(_paired_vehicles(pairs))
        if not by_shift:
            continue
        shift, matched = max(by_shift.items(), key=lambda item: (len(item[1]), -abs(item[0])))
        finding = {
            **where,
            "time_shift_us": shift,
            "matched_vehicles": len(matched),
            "evaluation_vehicles": vehicles,
            "matched_fraction": len(matched) / vehicles,
            "identical_vehicle_tracks": identical,
        }
        if len(matched) / vehicles >= manifest.segment_min_shared_fraction:
            reasons.append({"code": "shared_recording_segment", **finding})
        else:
            notes.append({"code": "minor_shared_vehicle_content", **finding})
    return reasons, notes
