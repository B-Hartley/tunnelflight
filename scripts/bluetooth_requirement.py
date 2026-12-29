"""Print the reviewed Bluetooth requirement from the installed HA release."""

import json
import re
from importlib.metadata import distribution

manifest = distribution("homeassistant").locate_file(
    "homeassistant/components/bluetooth/manifest.json"
)
requirements = json.loads(manifest.read_text(encoding="utf-8"))["requirements"]
pins = [item for item in requirements if item.startswith("habluetooth==")]
if len(pins) != 1 or not re.fullmatch(r"habluetooth==7\.\d+\.\d+", pins[0]):
    raise SystemExit(f"Review the Home Assistant Bluetooth fixture pin: {pins!r}")
print(pins[0])
