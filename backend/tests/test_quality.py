import json
from pathlib import Path

import numpy as np
import pytest

from app import quality as Q

GOLDEN = Path(__file__).resolve().parents[2] / "shared" / "golden"


@pytest.mark.skipif(not (GOLDEN / "expected_metrics.json").exists(), reason="run tools/make_golden.py")
def test_golden_metrics_stable():
    """The same numbers the Kotlin parity test checks. If this changes, regenerate both sides."""
    expected = json.loads((GOLDEN / "expected_metrics.json").read_text())
    for name, exp in expected.items():
        got = Q.compute_metrics(GOLDEN / f"{name}.png", 480).to_dict()
        for k, v in exp.items():
            assert got[k] == pytest.approx(v, abs=1e-3), (name, k)


def test_luma_matches_pil():
    from PIL import Image
    rng = np.random.default_rng(0)
    rgb = rng.integers(0, 256, (37, 53, 3), dtype=np.uint8)
    pil = np.asarray(Image.fromarray(rgb, "RGB").convert("L")).astype(np.int32)
    assert np.array_equal(Q.rgb_to_luma(rgb), pil)


def test_blur_and_dark_detected():
    rng = np.random.default_rng(1)
    sharp = rng.integers(0, 256, (480, 640), dtype=np.int32)
    flat_dark = np.full((480, 640), 10, dtype=np.int32)
    ms, md = Q.compute_metrics_from_luma(sharp), Q.compute_metrics_from_luma(flat_dark)
    t = Q.load_thresholds()
    assert Q.judge(ms, t, "damage").passed
    v = Q.judge(md, t, "damage")
    assert not v.passed and v.reasons[0] == "dark" and "blur" in v.reasons
    assert v.prompt.startswith("Too dark")


def test_nameplate_framing():
    t = Q.load_thresholds()
    m = Q.compute_metrics_from_luma(np.random.default_rng(2).integers(0, 256, (480, 640), dtype=np.int32))
    edge = Q.OcrSummary.from_blocks([{"text": "MODEL ABC123 SERIAL 99887766", "box": [0, 100, 300, 200]}], 640, 480, 0.02)
    assert Q.judge(m, t, "nameplate", edge).reasons == ["cut_off"]
    none = Q.OcrSummary.from_blocks([], 640, 480, 0.02)
    assert Q.judge(m, t, "nameplate", none).reasons == ["no_text"]
    tiny = Q.OcrSummary.from_blocks([{"text": "MODEL ABC123 SERIAL 99887766", "box": [300, 200, 330, 210]}], 640, 480, 0.02)
    assert Q.judge(m, t, "nameplate", tiny).reasons == ["too_far"]
