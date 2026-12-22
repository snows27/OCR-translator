"""Windows built-in OCR (English). Input: PIL image. Output: list of lines with position."""
import asyncio
import re

import numpy as np
from PIL import Image, ImageOps
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter

_engine = None


def _get_engine():
    global _engine
    if _engine is None:
        _engine = OcrEngine.try_create_from_language(Language("en-US"))
        if _engine is None:
            raise RuntimeError("Windows OCR English not installed (Settings > Language > English)")
    return _engine


def _prepare(img: Image.Image, scale: float) -> Image.Image:
    img = img.convert("L")
    # small text reads much better when upscaled
    if scale != 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    img = ImageOps.autocontrast(img)
    limit = OcrEngine.max_image_dimension
    if max(img.size) > limit:
        r = limit / max(img.size)
        img = img.resize((int(img.width * r), int(img.height * r)), Image.LANCZOS)
    return img


async def _recognize(img: Image.Image):
    rgba = img.convert("RGBA")
    r, g, b, a = rgba.split()
    bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()
    writer = DataWriter()
    writer.write_bytes(bgra)
    bmp = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, rgba.width, rgba.height)
    return await _get_engine().recognize_async(bmp)


def read_lines(img: Image.Image, scale: float = 2.0):
    """Return [(text, top, height)] in reading order."""
    result = asyncio.run(_recognize(_prepare(img, scale)))
    lines = []
    for line in result.lines:
        words = list(line.words)
        if not words:
            continue
        top = min(w.bounding_rect.y for w in words)
        bottom = max(w.bounding_rect.y + w.bounding_rect.height for w in words)
        lines.append((line.text, top, bottom - top))
    return lines


def read_text(img: Image.Image, scale: float = 2.0) -> str:
    """Subtitle mode: all lines joined into one sentence."""
    return " ".join(t for t, _, _ in read_lines(img, scale)).strip()


def _fix(text: str) -> str:
    """Usual OCR slips: "Runl" -> "Run!" (no English word ends in nl, tl, pl...) and W read as VV
    (real words with vv, like savvy and revving, are kept)."""
    text = re.sub(r"(?<=[a-z][bdgkmnpt])[lI](?=[\s\"']|$)", "!", text)
    text = text.replace("VV", "W").replace("Vv", "W")
    return re.sub(r"\b(?!\w*(?:savv|revv|navv|divv|skivv|chivv|bovv|flivv))\w*vv\w*", lambda m: m.group().replace("vv", "w"), text)


def read_subtitle(img: Image.Image, scale: float = 2.0) -> list:
    """Several readings of one frame: as is, and with only bright pixels kept as black on white.
    The masks remove busy backgrounds behind white/yellow subtitles; the first covers the rest."""
    s = max(scale, 1.0)
    big = img.convert("RGB").resize((int(img.width * s), int(img.height * s)), Image.LANCZOS)
    # middle value of R, G, B: high for white and yellow, low for most scenery
    mid = Image.fromarray(np.median(np.asarray(big), axis=2).astype(np.uint8))
    readings = [read_text(img, scale)]
    for limit in (215, 185):
        readings.append(read_text(mid.point(lambda v: 0 if v > limit else 255), 1.0))
    return [_fix(r) for r in readings]


def read_paragraphs(img: Image.Image, scale: float = 2.0) -> str:
    """Document mode: join lines into paragraphs, split on big vertical gaps."""
    lines = read_lines(img, scale)
    if not lines:
        return ""
    heights = sorted(h for _, _, h in lines)
    med = heights[len(heights) // 2] or 1
    paras, cur, prev_bottom = [], [], None
    for text, top, h in lines:
        if prev_bottom is not None and top - prev_bottom > med * 0.9:
            paras.append(" ".join(cur))
            cur = []
        cur.append(text)
        prev_bottom = top + h
    paras.append(" ".join(cur))
    return "\n\n".join(p.strip() for p in paras if p.strip())
