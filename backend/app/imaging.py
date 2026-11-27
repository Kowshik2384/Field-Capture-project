"""Image preprocessing before it goes to the vision model (the main cost lever)."""
from __future__ import annotations

import io

from PIL import Image, ImageOps


def prepare_jpeg(data: bytes, max_side: int, crop_box: tuple[int, int, int, int] | None = None,
                 quality: int = 85) -> tuple[bytes, tuple[int, int]]:
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        if crop_box:
            im = im.crop(crop_box)
        w, h = im.size
        scale = min(1.0, max_side / float(max(w, h)))
        if scale < 1.0:
            im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality)
        return buf.getvalue(), im.size


def ocr_roi(blocks: list[dict], width: int, height: int, margin_frac: float = 0.15
            ) -> tuple[int, int, int, int] | None:
    """Union of OCR text boxes plus a margin; None if there is nothing to crop to."""
    if not blocks:
        return None
    l = min(b["box"][0] for b in blocks)
    t = min(b["box"][1] for b in blocks)
    r = max(b["box"][2] for b in blocks)
    btm = max(b["box"][3] for b in blocks)
    mw, mh = (r - l) * margin_frac, (btm - t) * margin_frac
    box = (max(0, int(l - mw)), max(0, int(t - mh)), min(width, int(r + mw)), min(height, int(btm + mh)))
    if box[2] - box[0] < 32 or box[3] - box[1] < 32:
        return None
    return box


def image_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im)
        return im.size
