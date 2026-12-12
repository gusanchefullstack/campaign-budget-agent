"""Creative inspection: describe each media file once and cache the result.

Images are sent as-is. Videos are sampled at 1 frame/second with ffmpeg,
stamped with their timestamp (measured from the start of the original video)
and tiled into 3x3 contact sheets, so a 54-second video costs ~6 images
instead of 54. The description is keyed by media path and reused by every
case that cites the ad, which is where most of the token saving comes from.
"""
from __future__ import annotations

import base64
import io
import json
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

import llm
from tools import DATASET

CACHE = llm.ROOT / "runs" / "media_descriptions"
FRAME_W = 320
GRID = 3

SYSTEM = (
    "You catalogue ad creatives for a performance-marketing analyst. Describe only what is visible. "
    "For videos, frames are labelled t=MM:SS measured from the start of the original video; report "
    "a timeline of scenes with start/end seconds, any on-screen text verbatim, when the product, "
    "price/offer, brand and call to action first appear, and anything that names a specific market, "
    "city, store or language. Audio is not available: say so rather than guessing."
)

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "summary", "on_screen_text", "timeline", "first_appearance", "market_or_language_cues"],
    "properties": {
        "kind": {"type": "string", "enum": ["image", "video"]},
        "summary": {"type": "string"},
        "on_screen_text": {"type": "array", "items": {"type": "string"}},
        "timeline": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["start_s", "end_s", "scene"],
            "properties": {"start_s": {"type": "number"}, "end_s": {"type": "number"}, "scene": {"type": "string"}}}},
        "first_appearance": {"type": "object", "additionalProperties": False,
                             "required": ["product_s", "offer_s", "brand_s", "cta_s"],
                             "properties": {k: {"type": ["number", "null"]} for k in ("product_s", "offer_s", "brand_s", "cta_s")}},
        "market_or_language_cues": {"type": "array", "items": {"type": "string"}},
    },
}


def _b64_jpeg(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=80)
    return base64.standard_b64encode(buf.getvalue()).decode()


def _contact_sheets(path: Path) -> list[Image.Image]:
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-vf", f"fps=1,scale={FRAME_W}:-2",
                        f"{tmp}/f_%04d.jpg"], check=True)
        frames = sorted(Path(tmp).glob("f_*.jpg"))
        imgs = []
        for i, f in enumerate(frames):
            im = Image.open(f).copy()
            d = ImageDraw.Draw(im)
            # fps=1 samples the frame nearest each second boundary; frame i ~ second i.
            label = f"t={i // 60:02d}:{i % 60:02d}"
            d.rectangle([0, 0, 92, 22], fill="black")
            d.text((6, 4), label, fill="yellow")
            imgs.append(im)
    sheets = []
    per = GRID * GRID
    for s in range(0, len(imgs), per):
        chunk = imgs[s:s + per]
        w, h = chunk[0].size
        sheet = Image.new("RGB", (w * GRID, h * ((len(chunk) + GRID - 1) // GRID)), "white")
        for j, im in enumerate(chunk):
            sheet.paste(im, ((j % GRID) * w, (j // GRID) * h))
        sheets.append(sheet)
    return sheets


def describe(media_path: str) -> dict | None:
    """Return the cached structured description of one creative, creating it if needed."""
    if not media_path:
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / (media_path.replace("/", "__") + ".json")
    if out.exists():
        return json.loads(out.read_text())
    path = DATASET / media_path
    if path.suffix.lower() == ".mp4":
        blocks = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64_jpeg(s)}}
                  for s in _contact_sheets(path)]
        prompt = f"Video creative `{media_path}`: {len(blocks)} contact sheet(s), one frame per second, in order."
    else:
        blocks = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                               "data": _b64_jpeg(Image.open(path))}}]
        prompt = f"Image creative `{media_path}`."
    desc = llm.call_json(purpose="media_description", case_id=None, system=SYSTEM,
                         content=blocks + [{"type": "text", "text": prompt}], schema=SCHEMA, max_tokens=3000)
    desc["media_path"] = media_path
    out.write_text(json.dumps(desc, indent=1))
    return desc
