"""Enforce coverage for each integration module, not only the average."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "custom_components" / "tunnelflight"
FULL_COVERAGE = {"config_flow.py", "diagnostics.py"}


def check_coverage(report: dict, source: Path = SOURCE) -> list[str]:
    """Return errors for missing modules, inadequate coverage or missing branches."""
    if not report.get("meta", {}).get("branch_coverage"):
        return ["The coverage report must include branches"]
    sources = sorted(source.rglob("*.py"))
    if not sources:
        return ["No integration source modules found"]
    files = {
        (ROOT / name).resolve(): values
        for name, values in report.get("files", {}).items()
    }
    errors = []
    for path in sources:
        values = files.get(path.resolve())
        if values is None:
            errors.append(f"{path.name}: missing from coverage report")
            continue
        summary = values["summary"]
        total = summary["num_statements"] + summary["num_branches"]
        covered = summary["covered_lines"] + summary["covered_branches"]
        percent = 100.0 * covered / total if total else 100.0
        if path.name in FULL_COVERAGE:
            if covered != total:
                errors.append(f"{path.name}: {percent:.2f}% (100% required)")
        elif percent <= 95:
            errors.append(f"{path.name}: {percent:.2f}% (more than 95% required)")
    return errors


def main() -> None:
    """Read coverage.py JSON and fail CI if any individual module falls short."""
    report_path = Path(sys.argv[1] if len(sys.argv) > 1 else "coverage.json")
    errors = check_coverage(json.loads(report_path.read_text()))
    if errors:
        raise SystemExit("Coverage requirements failed:\n" + "\n".join(errors))
    print("Every integration module exceeds 95%; flows and diagnostics reach 100%")


if __name__ == "__main__":
    main()
