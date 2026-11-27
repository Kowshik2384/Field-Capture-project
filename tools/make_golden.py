"""Generate synthetic golden images + expected metrics for the Kotlin <-> Python parity tests.

These images are synthetic test fixtures for code parity ONLY. They are never part of the
evaluation set (eval/dataset holds real captures exclusively).

    python tools/make_golden.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.quality import compute_metrics  # noqa: E402

OUT = ROOT / "shared" / "golden"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(1234)
    imgs: dict[str, np.ndarray] = {}
    # 1. horizontal gradient, 640x480
    g = np.tile(np.linspace(0, 255, 640, dtype=np.float64), (480, 1)).astype(np.uint8)
    imgs["gradient_640x480"] = np.stack([g, g // 2, 255 - g], axis=-1)
    # 2. colour noise, 801x599 (odd sizes exercise the crop in the box filter)
    imgs["noise_801x599"] = rng.integers(0, 256, (599, 801, 3), dtype=np.uint8)
    # 3. checkerboard 1280x720 with 16px squares
    yy, xx = np.mgrid[0:720, 0:1280]
    chk = (((yy // 16) + (xx // 16)) % 2 * 255).astype(np.uint8)
    imgs["checker_1280x720"] = np.stack([chk] * 3, axis=-1)
    # 4. dark noisy portrait frame 720x1280 (mean luma ~20)
    imgs["dark_720x1280"] = rng.integers(0, 40, (1280, 720, 3), dtype=np.uint8)
    # 5. blurred checker (Gaussian via PIL, then frozen as PNG pixels)
    blurred = Image.fromarray(imgs["checker_1280x720"]).filter(ImageFilter.GaussianBlur(6))
    imgs["checker_blur_1280x720"] = np.asarray(blurred)
    # 6. near-white glare frame
    imgs["glare_640x640"] = np.clip(rng.normal(245, 10, (640, 640, 3)), 0, 255).astype(np.uint8)

    expected = {}
    for name, arr in imgs.items():
        path = OUT / f"{name}.png"
        Image.fromarray(arr, "RGB").save(path)
        expected[name] = compute_metrics(path, 480).to_dict()
    (OUT / "expected_metrics.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")
    print(json.dumps(expected, indent=1))


if __name__ == "__main__":
    main()
