"""Validate release metadata against the exact checked-out source commit."""

import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "tunnelflight"


def main() -> None:
    """Fail before publishing when required files, version or source disagree."""
    required = (
        "__init__.py",
        "account.py",
        "api.py",
        "binary_sensor.py",
        "config_flow.py",
        "const.py",
        "coordinator.py",
        "diagnostics.py",
        "entity.py",
        "icons.json",
        "manifest.json",
        "quality_scale.yaml",
        "sensor.py",
        "services.py",
        "services.yaml",
        "strings.json",
        "translations/en.json",
    )
    missing = [name for name in required if not (INTEGRATION / name).is_file()]
    if missing:
        raise SystemExit(f"Release files missing: {', '.join(missing)}")
    manifest = json.loads((INTEGRATION / "manifest.json").read_text())
    version = manifest["version"]
    if manifest["domain"] != "tunnelflight" or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?", version
    ):
        raise SystemExit("Invalid release domain or version")
    headings = re.findall(r"^## (.+)$", (ROOT / "CHANGELOG.md").read_text(), re.M)
    if not headings or not headings[0].startswith(f"{version} "):
        raise SystemExit("The first changelog entry must match the manifest version")
    strings = json.loads((INTEGRATION / "strings.json").read_text())
    english = json.loads((INTEGRATION / "translations/en.json").read_text())
    if strings != english:
        raise SystemExit("English translations differ from strings.json")
    icons = json.loads((INTEGRATION / "icons.json").read_text())
    for platform, entries in icons["entity"].items():
        if not entries.keys() <= strings["entity"][platform].keys():
            raise SystemExit(f"Icon translations without entity keys: {platform}")
    ref = os.environ.get("GITHUB_REF", "")
    if ref.startswith("refs/tags/"):
        if ref.removeprefix("refs/tags/").removeprefix("v") != version:
            raise SystemExit("Release tag and manifest version differ")
        if "unreleased" in headings[0].lower():
            raise SystemExit("Date the changelog entry before tagging a release")
    if expected := os.environ.get("GITHUB_SHA"):
        actual = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
        if actual != expected:
            raise SystemExit("The checked-out source does not match the CI commit")
    print(f"Release metadata is consistent for {version}")


if __name__ == "__main__":
    main()
