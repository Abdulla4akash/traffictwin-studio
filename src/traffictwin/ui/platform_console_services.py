"""Read-only adapters for the four post-v1 Platform Console pages."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict

from traffictwin.platform.analytics_monitor import (
    AnalyticsMonitorError,
    DataQualityReport,
    LocalQualityReportStore,
)
from traffictwin.platform.decision_safety import (
    DecisionOption,
    DecisionSafetyError,
    DecisionSafetyPolicy,
    DecisionSupportAssessment,
    assess,
    storage_demo,
)
from traffictwin.platform.evidence_matrix import (
    CANDIDATES,
    RECONCILIATION,
    SCHEDULE,
    EvidenceMatrix,
    EvidenceMatrixError,
    SourceBinding,
    build_evidence_matrix,
)
from traffictwin.platform.observatory import ObservatoryBundle, build_observatory_bundle
from traffictwin.ui.source_links import SOURCE_BASE as PUBLIC_SOURCE_BASE

ANALYTICS_REPORTS_RELATIVE = Path("manchester") / "analytics" / "quality-reports"

_SAFE_REPOSITORY_PATH = re.compile(r"^docs/[A-Za-z0-9_./-]+$")
_PRIVATE_MARKERS = (
    "/Users/",
    "/home/",
    "\\Users\\",
    "BODS_API_KEY",
    "DEEPSEEK_API_KEY",
    "ANTHROPIC_API_KEY",
    "participant_id",
    "raw_vehicle_id",
    "Authorization: Bearer",
)
_SECRET_TOKEN = re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}", re.IGNORECASE)


class PlatformConsoleError(RuntimeError):
    """Typed presentation refusal; unsafe backend output never reaches a page."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class ConsoleModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class SourceLink(ConsoleModel):
    label: str
    relative_path: str
    sha256: str
    url: str


class AnalyticsReportSummary(ConsoleModel):
    report_digest: str
    generated_at_utc: datetime | None
    accepted_count: int
    warning_count: int
    refusal_count: int
    not_observed_count: int
    policy_digest: str | None
    evidence: bool


class AnalyticsConsole(ConsoleModel):
    reports: tuple[DataQualityReport, ...]
    feed: tuple[AnalyticsReportSummary, ...]
    latest: DataQualityReport | None
    unavailable_reason: str | None


class EvidenceConsole(ConsoleModel):
    matrix: EvidenceMatrix
    source_links: tuple[SourceLink, ...]


class ObservatoryConsole(ConsoleModel):
    bundle: ObservatoryBundle
    source_links: tuple[SourceLink, ...]


class DecisionConsole(ConsoleModel):
    policy: DecisionSafetyPolicy
    options: tuple[DecisionOption, ...]
    assessment: DecisionSupportAssessment
    source_links: tuple[SourceLink, ...]


def _screen(value: str, context: str) -> str:
    lowered = value.lower()
    for marker in _PRIVATE_MARKERS:
        if marker.lower() in lowered:
            raise PlatformConsoleError(
                "PRIVATE_CONTENT_REFUSED", f"{context} contains private or credential material"
            )
    if _SECRET_TOKEN.search(value):
        raise PlatformConsoleError(
            "PRIVATE_CONTENT_REFUSED", f"{context} contains private or credential material"
        )
    return value


def _screen_model(model: BaseModel, context: str) -> None:
    _screen(model.model_dump_json(), context)


def _source_link(binding: SourceBinding) -> SourceLink:
    path = binding.path
    if (
        not _SAFE_REPOSITORY_PATH.fullmatch(path)
        or Path(path).is_absolute()
        or ".." in Path(path).parts
    ):
        raise PlatformConsoleError(
            "SOURCE_LINK_REFUSED", "a backend source is not an allowlisted repository document"
        )
    return SourceLink(
        label=Path(path).name,
        relative_path=path,
        sha256=binding.sha256,
        url=f"{PUBLIC_SOURCE_BASE}{quote(path, safe='/')}",
    )


def _source_links(bindings: Iterable[SourceBinding]) -> tuple[SourceLink, ...]:
    links: dict[tuple[str, str], SourceLink] = {}
    for binding in bindings:
        link = _source_link(binding)
        links[(link.relative_path, link.sha256)] = link
    return tuple(links[key] for key in sorted(links))


def load_analytics_console(workspace_path: Path | None) -> AnalyticsConsole:
    """Read the one allowlisted immutable quality-report feed; never publish."""

    if workspace_path is None or not workspace_path.is_dir():
        return AnalyticsConsole(
            reports=(),
            feed=(),
            latest=None,
            unavailable_reason=(
                "no configured workspace exists; no immutable analytics quality report is available"
            ),
        )
    report_directory = workspace_path / ANALYTICS_REPORTS_RELATIVE
    try:
        reports = LocalQualityReportStore(report_directory).reports()
    except AnalyticsMonitorError as exc:
        raise PlatformConsoleError("ANALYTICS_FEED_INVALID", str(exc)) from exc
    for report in reports:
        _screen_model(report, "analytics report")
    if not reports:
        return AnalyticsConsole(
            reports=(),
            feed=(),
            latest=None,
            unavailable_reason=(
                "the allowlisted immutable quality-report feed is empty; missing is not zero"
            ),
        )
    epoch = datetime.min.replace(tzinfo=UTC)
    ordered = tuple(
        sorted(
            reports,
            key=lambda report: (report.generated_at_utc or epoch, report.digest()),
            reverse=True,
        )
    )
    feed = tuple(
        AnalyticsReportSummary(
            report_digest=report.digest(),
            generated_at_utc=report.generated_at_utc,
            accepted_count=len(report.accepted),
            warning_count=len(report.warned),
            refusal_count=len(report.refused),
            not_observed_count=len(report.not_observed),
            policy_digest=report.operational_policy_digest,
            evidence=report.evidence,
        )
        for report in ordered
    )
    return AnalyticsConsole(
        reports=ordered,
        feed=feed,
        latest=ordered[0],
        unavailable_reason=None,
    )


def load_evidence_console(repo_root: Path) -> EvidenceConsole:
    try:
        matrix = build_evidence_matrix(repo_root)
    except EvidenceMatrixError as exc:
        raise PlatformConsoleError("EVIDENCE_MATRIX_UNAVAILABLE", str(exc)) from exc
    _screen_model(matrix, "evidence matrix")
    return EvidenceConsole(
        matrix=matrix, source_links=_source_links(row.source for row in matrix.rows)
    )


def load_observatory_console(repo_root: Path) -> ObservatoryConsole:
    try:
        bundle = build_observatory_bundle(repo_root)
    except EvidenceMatrixError as exc:
        raise PlatformConsoleError("OBSERVATORY_UNAVAILABLE", str(exc)) from exc
    _screen_model(bundle, "observatory bundle")
    return ObservatoryConsole(
        bundle=bundle, source_links=_source_links((CANDIDATES, RECONCILIATION))
    )


def load_decision_console(repo_root: Path) -> DecisionConsole:
    try:
        schedule = json.loads(SCHEDULE.read(repo_root))
        policy, options = storage_demo(
            tuple(item["snapshots"] for item in schedule["sessions"]), SCHEDULE.sha256
        )
        assessment = assess(options, policy=policy, request_ranking=True)
    except (EvidenceMatrixError, DecisionSafetyError) as exc:
        raise PlatformConsoleError("DECISION_SAFETY_UNAVAILABLE", str(exc)) from exc
    for model in (policy, *options, assessment):
        _screen_model(model, "decision-safety output")
    return DecisionConsole(
        policy=policy,
        options=options,
        assessment=assessment,
        source_links=_source_links((SCHEDULE,)),
    )
