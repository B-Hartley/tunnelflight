"""Ensure the per-module CI gate cannot hide missing or untested code."""

from pathlib import Path

import pytest

from scripts.check_coverage import check_coverage


def report_for(path: Path, covered: int, total: int = 100) -> dict:
    """Build a coverage.py-compatible report with explicit branch information."""
    return {
        "meta": {"branch_coverage": True},
        "files": {
            str(path): {
                "summary": {
                    "num_statements": total,
                    "num_branches": 0,
                    "covered_lines": covered,
                    "covered_branches": 0,
                }
            }
        },
    }


@pytest.mark.parametrize(("covered", "valid"), [(95, False), (96, True), (100, True)])
def test_strict_per_module_threshold(tmp_path, covered, valid):
    """Exactly 95 percent is insufficient for the Silver requirement."""
    source = tmp_path / "sensor.py"
    source.touch()
    assert bool(check_coverage(report_for(source, covered), tmp_path)) is not valid


@pytest.mark.parametrize("name", ["config_flow.py", "diagnostics.py"])
def test_full_coverage_modules(tmp_path, name):
    """Flows and diagnostics must retain complete statement and branch coverage."""
    source = tmp_path / name
    source.touch()
    report = report_for(source, 100)
    report["files"][str(source)]["summary"].update(num_branches=10, covered_branches=9)
    assert check_coverage(report, tmp_path)
    report["files"][str(source)]["summary"]["covered_branches"] = 10
    assert not check_coverage(report, tmp_path)


def test_missing_module_fails(tmp_path):
    """A new file cannot bypass the gate by being absent from the report."""
    (tmp_path / "new_platform.py").touch()
    assert check_coverage({"meta": {"branch_coverage": True}}, tmp_path) == [
        "new_platform.py: missing from coverage report"
    ]


def test_branch_coverage_required(tmp_path):
    """A line-only report does not satisfy a branch-coverage gate."""
    assert check_coverage({"files": {}}, tmp_path) == [
        "The coverage report must include branches"
    ]


def test_missing_source_directory_fails(tmp_path):
    """A missing integration directory cannot produce an empty successful check."""
    assert check_coverage({"meta": {"branch_coverage": True}}, tmp_path) == [
        "No integration source modules found"
    ]
