"""Frame quality metrics — the Python reference implementation.

The Android app runs the same algorithm on-device (android/.../capture/QualityMetrics.kt).
Every step is defined in integer arithmetic or simple float ops so both implementations
produce identical numbers; tests/test_quality_parity.py and the Kotlin
QualityMetricsParityTest both check against shared/golden/expected_metrics.json.

Pipeline:
  RGB -> luma (fixed-point BT.601, same as PIL "L")
      -> integer box downscale so the long side is <= downscale_long_side
      -> metrics on the small luma image
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
THRESHOLDS_PATH = REPO_ROOT / "shared" / "config" / "quality_thresholds.json"

DARK_PIXEL = 40      # luma below this counts as a "dark" pixel
BRIGHT_PIXEL = 250   # luma above this counts as clipped highlight (glare)
TILE_GRID = 8        # sharpness is measured per tile on an 8x8 grid


def load_thresholds(path: Path | None = None) -> dict:
    return json.loads((path or THRESHOLDS_PATH).read_text(encoding="utf-8"))


def rgb_to_luma(rgb: np.ndarray) -> np.ndarray:
    """uint8 HxWx3 -> int32 HxW. (r*19595 + g*38470 + b*7471 + 32768) >> 16."""
    r = rgb[..., 0].astype(np.int64)
    g = rgb[..., 1].astype(np.int64)
    b = rgb[..., 2].astype(np.int64)
    return ((r * 19595 + g * 38470 + b * 7471 + 32768) >> 16).astype(np.int32)


def downscale_factor(h: int, w: int, long_side: int) -> int:
    return max(1, math.ceil(max(h, w) / long_side))


def box_downscale(y: np.ndarray, long_side: int) -> np.ndarray:
    """Integer box filter: crop to a multiple of f, average f x f blocks with floor division."""
    h, w = y.shape
    f = downscale_factor(h, w, long_side)
    if f == 1:
        return y.astype(np.int32)
    h2, w2 = (h // f) * f, (w // f) * f
    blocks = y[:h2, :w2].astype(np.int64).reshape(h2 // f, f, w2 // f, f)
    return (blocks.sum(axis=(1, 3)) // (f * f)).astype(np.int32)


def laplacian(y: np.ndarray) -> np.ndarray:
    """4-neighbour Laplacian on the interior (output is (h-2) x (w-2))."""
    y = y.astype(np.int64)
    return (
        y[:-2, 1:-1] + y[2:, 1:-1] + y[1:-1, :-2] + y[1:-1, 2:] - 4 * y[1:-1, 1:-1]
    )


def _variance(a: np.ndarray) -> float:
    """Population variance computed as E[x^2] - E[x]^2 in float64 (mirrored in Kotlin)."""
    if a.size == 0:
        return 0.0
    a = a.astype(np.float64)
    n = float(a.size)
    s = float(a.sum())
    s2 = float((a * a).sum())
    mean = s / n
    return max(0.0, s2 / n - mean * mean)


def _percentile_floor(values: list[float], q: float) -> float:
    """Nearest-rank percentile without interpolation: sorted[floor(q*(n-1))]."""
    if not values:
        return 0.0
    s = sorted(values)
    return s[int(math.floor(q * (len(s) - 1)))]


@dataclass
class QualityMetrics:
    width: int
    height: int
    small_width: int
    small_height: int
    mean_luma: float
    p90_luma: float
    dark_frac: float
    bright_frac: float
    contrast_std: float
    lap_var: float
    lap_tile_p90: float

    def to_dict(self) -> dict:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def compute_metrics_from_luma(y_full: np.ndarray, long_side: int = 480) -> QualityMetrics:
    h, w = y_full.shape
    y = box_downscale(y_full, long_side)
    sh, sw = y.shape
    n = float(y.size)
    flat = y.ravel()
    mean = float(flat.sum()) / n
    hist = np.bincount(flat.clip(0, 255), minlength=256)
    # p90 luma: smallest value v such that count(<= v) >= ceil(0.9 * n)
    target = math.ceil(0.9 * n)
    cum = np.cumsum(hist)
    p90 = float(int(np.searchsorted(cum, target)))
    dark = float(hist[:DARK_PIXEL].sum()) / n
    bright = float(hist[BRIGHT_PIXEL + 1:].sum()) / n
    contrast = math.sqrt(_variance(flat))

    lap = laplacian(y)
    lap_var = _variance(lap)
    lh, lw = lap.shape
    tiles: list[float] = []
    for ty in range(TILE_GRID):
        y0, y1 = (ty * lh) // TILE_GRID, ((ty + 1) * lh) // TILE_GRID
        for tx in range(TILE_GRID):
            x0, x1 = (tx * lw) // TILE_GRID, ((tx + 1) * lw) // TILE_GRID
            tile = lap[y0:y1, x0:x1]
            if tile.size:
                tiles.append(_variance(tile))
    tile_p90 = _percentile_floor(tiles, 0.9)
    return QualityMetrics(
        width=w, height=h, small_width=sw, small_height=sh,
        mean_luma=mean, p90_luma=p90, dark_frac=dark, bright_frac=bright,
        contrast_std=contrast, lap_var=lap_var, lap_tile_p90=tile_p90,
    )


def compute_metrics(image_path: str | Path, long_side: int = 480) -> QualityMetrics:
    from PIL import Image, ImageOps

    with Image.open(image_path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        rgb = np.asarray(im)
    return compute_metrics_from_luma(rgb_to_luma(rgb), long_side)


# ---------------------------------------------------------------- verdict

@dataclass
class OcrSummary:
    """Framing signals derived from on-device ML Kit text recognition (nameplates only)."""
    n_chars: int = 0
    text_area_frac: float = 0.0
    touches_edge: bool = False

    @staticmethod
    def from_blocks(blocks: list[dict], width: int, height: int, edge_margin_frac: float) -> "OcrSummary":
        if not blocks or width <= 0 or height <= 0:
            return OcrSummary()
        n_chars = sum(len("".join(ch for ch in b.get("text", "") if ch.isalnum())) for b in blocks)
        l = min(b["box"][0] for b in blocks)
        t = min(b["box"][1] for b in blocks)
        r = max(b["box"][2] for b in blocks)
        btm = max(b["box"][3] for b in blocks)
        area = max(0, r - l) * max(0, btm - t) / float(width * height)
        mx, my = edge_margin_frac * width, edge_margin_frac * height
        touches = l <= mx or t <= my or r >= width - mx or btm >= height - my
        return OcrSummary(n_chars=n_chars, text_area_frac=area, touches_edge=touches)


# Order = which problem we tell the tech about first (one prompt at a time).
# "featureless" before "blur": a sharp but blank view (covered lens, pointed at a plain
# surface from too close) also has no edges, and "hold still" would be the wrong advice.
REASON_PRIORITY = ["dark", "featureless", "blur", "no_text", "cut_off", "too_far", "glare"]

RETAKE_PROMPTS = {
    "dark": "Too dark. Turn on your light.",
    "featureless": "Nothing in view. Step back and aim at it.",
    "blur": "Blurry. Hold still.",
    "no_text": "Can't see the label. Point at the nameplate.",
    "cut_off": "Label is cut off. Step back a little.",
    "too_far": "Label too small. Move closer.",
    "glare": "Glare on the label. Tilt your head a little.",
}


@dataclass
class Verdict:
    passed: bool
    reasons: list[str] = field(default_factory=list)

    @property
    def prompt(self) -> str | None:
        return RETAKE_PROMPTS[self.reasons[0]] if self.reasons else None


def judge(m: QualityMetrics, thresholds: dict, capture_type: str, ocr: OcrSummary | None = None) -> Verdict:
    reasons: set[str] = set()
    if m.mean_luma < thresholds["dark_mean_luma_min"]:
        reasons.add("dark")
    if m.contrast_std < thresholds.get("featureless_contrast_min", 0.0):
        reasons.add("featureless")
    if m.lap_tile_p90 < thresholds["blur_tile_p90_min"]:
        reasons.add("blur")
    if m.bright_frac > thresholds["glare_bright_frac_max"]:
        reasons.add("glare")
    if capture_type == "nameplate" and ocr is not None:
        if ocr.n_chars < thresholds["nameplate_min_text_chars"]:
            reasons.add("no_text")
        else:
            if ocr.touches_edge:
                reasons.add("cut_off")
            if ocr.text_area_frac < thresholds["nameplate_min_text_area_frac"]:
                reasons.add("too_far")
    ordered = [r for r in REASON_PRIORITY if r in reasons]
    return Verdict(passed=not ordered, reasons=ordered)
