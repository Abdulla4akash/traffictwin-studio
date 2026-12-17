"""Portable bundle validation must work before the Parquet extra is installed."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.format_helpers import write_equivalent_bundle
from tests.helpers import FIXTURES
from traffictwin.ingestion.manifest import FileDeclaration, SourceFileFormat
from traffictwin.ingestion.tabular import TabularReadError, read_declared_table
from traffictwin.validation.codes import ValidationCode


def test_portable_ingestion_without_arrow(tmp_path: Path) -> None:
    baseline = FIXTURES / "baseline_valid"
    compressed = write_equivalent_bundle(baseline, tmp_path / "gzip", "gzip")
    parquet = write_equivalent_bundle(baseline, tmp_path / "parquet", "parquet")
    # Start clean so prior test imports and cached Arrow schemas cannot mask a dependency.
    code = """
import sys
from pathlib import Path
import traffictwin.env.bundle
import traffictwin.ingestion as ingestion
from traffictwin.ingestion.bundle import validate_bundle, validate_bundle_cached
from traffictwin.ingestion.cache import CanonicalCacheConfigurationError
from traffictwin.validation.codes import ValidationCode

assert all(getattr(ingestion, name) is not None for name in ingestion.__all__)
baseline, compressed, parquet, cache = map(Path, sys.argv[1:])
for bundle in (baseline, compressed):
    result = validate_bundle(bundle)
    assert result.report.may_import and result.canonical.tasks
    streamed = ingestion.collect_bundle_streaming(bundle).validation
    assert streamed.report.may_import and streamed.canonical == result.canonical
assert 'pyarrow' not in sys.modules

sys.modules['pyarrow'] = None
for validate in (validate_bundle, ingestion.validate_bundle_streaming):
    report = validate(parquet).report
    assert not report.may_import
    assert any(f.code == ValidationCode.FILE_UNREADABLE and '[studio]' in f.message
               for f in report.findings)
try:
    validate_bundle_cached(baseline, cache)
except CanonicalCacheConfigurationError as exc:
    assert '[studio]' in str(exc)
else:
    raise AssertionError('cache requires Arrow')
assert not cache.exists()
"""
    subprocess.run(  # noqa: S603 - fixed child program and local fixture paths
        [sys.executable, "-c", code, baseline, compressed, parquet, tmp_path / "cache"],
        check=True,
        timeout=60,
    )


def test_corrupt_parquet_retains_decode_error(tmp_path: Path) -> None:
    path = tmp_path / "tasks.parquet"
    path.write_bytes(b"not parquet")
    with pytest.raises(TabularReadError, match="could not be decoded") as error:
        read_declared_table(path, FileDeclaration(path=path.name, format=SourceFileFormat.PARQUET))
    assert error.value.code is ValidationCode.TABULAR_FILE_INVALID
