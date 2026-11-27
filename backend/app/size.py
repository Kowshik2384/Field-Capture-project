"""Size without depth: estimate the damaged area from a single RGB frame.

The glasses have no depth sensor, so absolute scale has to come from something of known size in
the same plane as the damage. Method, best first:
  1. reference object  - the model boxes the damage AND a standard object on the same surface
                          (outlet cover, switch plate, door, letter paper, ...). Pixels-per-inch from
                          the reference converts the damage box to inches.
  2. model estimate     - the model's own guess in sq ft (no geometry), low confidence.
The bounding rectangle is reported on purpose: drywall and ceiling repairs are cut as rectangles,
so the box is closer to what gets billed than the stain's true outline.
"""
from __future__ import annotations

from dataclasses import dataclass

# Known sizes in inches (width, height) for objects that sit flat on walls/ceilings/floors.
REFERENCE_SIZES_IN: dict[str, tuple[float, float]] = {
    "outlet_cover": (2.75, 4.5),        # US standard single-gang wall plate
    "light_switch_plate": (2.75, 4.5),
    "double_switch_plate": (4.56, 4.5),
    "letter_paper": (8.5, 11.0),
    "a4_paper": (8.27, 11.69),
    "interior_door": (32.0, 80.0),      # width varies 28-36"; height (80") is what we trust
    "floor_tile_12in": (12.0, 12.0),
    "brick": (7.625, 2.25),
    "credit_card": (3.37, 2.125),
    "indian_switch_board_6m": (6.9, 4.9),  # common 6-module modular plate (approx.)
}
# Which dimension to trust for scale: the one least likely to vary between products.
TRUST_DIM = {"interior_door": "h", "brick": "w"}


@dataclass
class SizeEstimate:
    width_in: float | None
    height_in: float | None
    area_sqft: float | None
    method: str                 # reference:<type> | model_estimate | none
    confidence: float
    detail: str

    def to_dict(self) -> dict:
        return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


def _box_px(box, w: int, h: int) -> tuple[float, float] | None:
    try:
        x0, y0, x1, y1 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    if max(x0, y0, x1, y1) <= 1.5:   # normalised (models overshoot 1.0 slightly) -> clamp
        x0, x1, y0, y1 = (min(1.0, max(0.0, v)) for v in (x0, x1, y0, y1))
        x0, x1, y0, y1 = x0 * w, x1 * w, y0 * h, y1 * h
    bw, bh = abs(x1 - x0), abs(y1 - y0)
    if bw < 2 or bh < 2:
        return None
    return bw, bh


def estimate(damage_box, references: list[dict], img_w: int, img_h: int,
             model_sqft=None, model_sqft_conf=None) -> SizeEstimate:
    dmg = _box_px(damage_box, img_w, img_h) if damage_box else None
    best: SizeEstimate | None = None
    if dmg:
        for ref in references or []:
            if not isinstance(ref, dict):
                continue
            rtype = str(ref.get("type", "")).lower()
            if rtype not in REFERENCE_SIZES_IN:
                continue
            rb = _box_px(ref.get("bbox"), img_w, img_h)
            if not rb:
                continue
            rw_in, rh_in = REFERENCE_SIZES_IN[rtype]
            # Boxes from the model are axis-aligned; if the reference looks rotated 90 degrees, swap.
            if (rb[0] > rb[1]) != (rw_in > rh_in):
                rw_in, rh_in = rh_in, rw_in
            dim = TRUST_DIM.get(rtype)
            if dim == "h":
                ppi = rb[1] / rh_in
            elif dim == "w":
                ppi = rb[0] / rw_in
            else:
                ppi = (rb[0] / rw_in + rb[1] / rh_in) / 2
            if ppi <= 0:
                continue
            w_in, h_in = dmg[0] / ppi, dmg[1] / ppi
            # Small references far from the damage scale badly; trust bigger references more.
            ref_frac = (rb[0] * rb[1]) / float(img_w * img_h)
            conf = 0.75 if ref_frac >= 0.01 else 0.55
            detail = f"{ppi:.1f} px/in from {rtype}"
            if dim is None:
                # The box should have the object's own aspect ratio; if not (tilted, partly hidden,
                # wrong object), the scale is unreliable.
                aspect_err = abs((rb[0] / rb[1]) / (rw_in / rh_in) - 1.0)
                if aspect_err > 0.25:
                    conf *= 0.5
                    detail += f"; reference box aspect off by {aspect_err:.0%} (tilted or occluded?)"
            cand = SizeEstimate(w_in, h_in, w_in * h_in / 144.0, f"reference:{rtype}", conf, detail)
            if best is None or cand.confidence > best.confidence:
                best = cand
    if best:
        return best
    try:
        sq = float(model_sqft) if model_sqft is not None else None
    except (TypeError, ValueError):
        sq = None
    if sq is not None and sq > 0:
        try:
            mc = float(model_sqft_conf) if model_sqft_conf is not None else 0.4
        except (TypeError, ValueError):
            mc = 0.4
        return SizeEstimate(None, None, sq, "model_estimate", min(0.4, mc),
                            "no reference object; model's visual guess")
    return SizeEstimate(None, None, None, "none", 0.0, "no reference object and no estimate")
