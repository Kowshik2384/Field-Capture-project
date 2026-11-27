import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.providers.base import ProviderResponse  # noqa: E402


class FakeProvider:
    """Returns canned JSON per capture type (detected from the prompt). Test fixture only."""
    name = "fake"
    model = "fake-model"

    def __init__(self, replies: dict[str, dict]):
        self.replies = replies
        self.calls = []

    def complete(self, *, system, user, images=None, model=None, max_tokens=1200):
        self.calls.append({"system": system, "user": user, "n_images": len(images or [])})
        if "nameplate" in system.lower() or "data plates" in system.lower():
            key = "nameplate"
        elif "spoken field notes" in system.lower():
            key = "note"
        else:
            key = "damage"
        return ProviderResponse(text=json.dumps(self.replies[key]), model=self.model,
                                input_tokens=1000, output_tokens=200, latency_ms=5.0, cost_usd=0.001)


NAMEPLATE_REPLY = {
    "is_nameplate": True, "appliance_type": "water_heater",
    "make": {"value": "A.O. Smith", "confidence": 0.95, "evidence": "A.O. SMITH"},
    "model": {"value": "GCV-50 300", "confidence": 0.9, "evidence": "MODEL GCV-50 300"},
    "serial": {"value": "1012A012345", "confidence": 0.85, "evidence": "SERIAL 1012A012345"},
    "manufacture_date": {"value": "2010-03", "confidence": 0.7, "source": "decoded_from_serial"},
    "legibility": "good", "other": {},
}
DAMAGE_REPLY = {
    "damage_present": True, "damage_type": {"value": "water_stain", "confidence": 0.8},
    "secondary_types": [], "surface_observed": {"value": "wall", "confidence": 0.9},
    "material": "drywall", "severity": {"value": "moderate", "confidence": 0.7},
    "damage_bbox": [0.2, 0.3, 0.6, 0.9], "touches_floor_line": True,
    "reference_objects": [{"type": "outlet_cover", "bbox": [0.7, 0.6, 0.75, 0.68]}],
    "size_estimate_sqft": {"value": 6, "confidence": 0.4}, "framing_ok": True, "notes": "stain",
}
NOTE_REPLY = {
    "category": {"value": "observation", "confidence": 0.9},
    "component": {"value": "subfloor", "confidence": 0.9},
    "condition": {"value": "soft", "confidence": 0.85},
    "location": {"value": "by the cabinet", "confidence": 0.8},
    "room": {"value": None, "confidence": 0.0},
    "suspected_cause": {"value": None, "confidence": 0.0},
    "measurement": {"value": None, "confidence": 0.0},
    "severity": {"value": "medium", "confidence": 0.6},
    "action_required": {"value": True, "confidence": 0.8},
    "likely_asr_error": {"value": False, "confidence": 0.9},
}


@pytest.fixture
def fake_provider():
    return FakeProvider({"nameplate": NAMEPLATE_REPLY, "damage": DAMAGE_REPLY, "note": NOTE_REPLY})
