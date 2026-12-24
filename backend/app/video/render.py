"""Draws the scenes of a storyboard and encodes them into an MP4 with FFmpeg.

Every frame is drawn with Pillow (photo with slow motion, caption, fades) and piped to a
single FFmpeg process, so there are no temporary files and progress is known exactly.
FFmpeg comes from FFMPEG_PATH, the system PATH, or the imageio-ffmpeg package.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from app.core.config import BACKEND_DIR, get_settings

from .storyboard import Scene, Template

FONTS = BACKEND_DIR / "data" / "fonts"
FPS = 24
ZOOM = 1.12  # how far the slow zoom goes


class VideoError(RuntimeError):
    pass


def ffmpeg_path() -> str | None:
    configured = get_settings().ffmpeg_path
    if configured:
        return configured if Path(configured).exists() or shutil.which(configured) else None
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # not installed, or no binary for this platform
        return None


@lru_cache(maxsize=32)
def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / f"{name}.ttf"), size)


def rgb(hex_colour: str) -> tuple[int, int, int]:
    h = hex_colour.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def wrap(text: str, f: ImageFont.FreeTypeFont, width: int, max_lines: int) -> list[str]:
    words, lines, line = text.split(), [], ""
    for w in words:
        trial = f"{line} {w}".strip()
        if f.getlength(trial) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = w
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and f.getlength(last + "…") > width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = last.rstrip(",;:") + "…"
    return lines


def _open(path: Path | None) -> Image.Image | None:
    if not path:
        return None
    try:
        with Image.open(path) as im:
            return ImageOps.exif_transpose(im).convert("RGB")
    except (OSError, ValueError):
        return None


def canvas(scene: Scene, t: Template) -> Image.Image:
    """The background, ZOOM times larger than the frame so it can move without showing edges."""
    W, H = t.style["width"], t.style["height"]
    cw, ch = round(W * ZOOM), round(H * ZOOM)
    photo = _open(scene.image)
    if photo is None:
        base = Image.new("RGB", (cw, ch), rgb(t.style["card"]))
        glow = Image.new("RGB", (cw, ch), tuple(min(255, c + 28) for c in rgb(t.style["card"])))
        mask = Image.radial_gradient("L").resize((cw, ch)).point(lambda v: 255 - v)
        return Image.composite(glow, base, mask)
    if scene.backdrop or scene.kind != "stop":
        soft = ImageOps.fit(photo, (cw, ch), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(cw / 60))
        return Image.blend(soft, Image.new("RGB", (cw, ch), (0, 0, 0)), 0.45 if scene.kind == "stop" else 0.55)
    lost = 1 - min(photo.width / photo.height * ch / cw, photo.height / photo.width * cw / ch)
    if lost <= 0.4:  # the photo nearly fits the frame: fill it
        return ImageOps.fit(photo, (cw, ch), Image.Resampling.LANCZOS)
    # A wide photo in an upright video (or the other way round): the whole photo over a blurred copy
    back = ImageOps.fit(photo, (cw, ch), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(cw / 40))
    back = Image.blend(back, Image.new("RGB", (cw, ch), (0, 0, 0)), 0.35)
    if t.portrait and photo.width > photo.height:  # keep the middle of a wide photo, nearly square
        keep = min(photo.width, round(photo.height * 1.1))
        photo = photo.crop(((photo.width - keep) // 2, 0, (photo.width + keep) // 2, photo.height))
    box = (cw, round(ch * 0.62)) if t.portrait else (round(cw * 0.8), ch)
    fitted = ImageOps.contain(photo, box, Image.Resampling.LANCZOS)
    top = round(ch * 0.14) if t.portrait else (ch - fitted.height) // 2
    back.paste(fitted, ((cw - fitted.width) // 2, top))
    return back


def overlay(scene: Scene, t: Template) -> Image.Image:
    """Caption, label and photo credit on a transparent layer the size of the frame."""
    W, H = t.style["width"], t.style["height"]
    u = min(W, H) / 720
    ink, accent = rgb(t.style["ink"]), rgb(t.style["accent"])
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    margin = round(48 * u)
    width = W - 2 * margin
    title_f = font(t.style["title_font"], round(56 * u))
    big_f = font(t.style["title_font"], round(84 * u))
    body_f = font(t.style["body_font"], round(27 * u))
    label_f = font("PlusJakartaSans-Bold", round(20 * u))
    small_f = font(t.style["body_font"], round(16 * u))

    if scene.kind == "stop":
        shade = Image.linear_gradient("L").resize((W, round(H * 0.55)))
        layer.paste((0, 0, 0, 200), (0, H - shade.height), shade)
        heading = wrap(scene.heading, title_f, width, 2)
        line = wrap(scene.line, body_f, width, 3) if scene.line else []
        y = H - margin - round(26 * u) - len(line) * round(36 * u) - len(heading) * round(64 * u)
        if scene.label:
            d.rounded_rectangle((margin, y - round(44 * u), margin + round(8 * u), y - round(16 * u)), 3, fill=accent)
            d.text((margin + round(18 * u), y - round(46 * u)), scene.label, font=label_f, fill=accent)
        for text in heading:
            d.text((margin, y), text, font=title_f, fill=ink)
            y += round(64 * u)
        y += round(6 * u)
        for text in line:
            d.text((margin, y), text, font=body_f, fill=(*ink, 225))
            y += round(36 * u)
        if scene.credit:
            credit = wrap(scene.credit, small_f, W - 2 * margin, 1)[0]
            d.text((W - margin, H - round(18 * u)), credit, font=small_f, fill=(*ink, 170), anchor="rs")
        return layer

    if scene.kind == "credits":
        rows = sum(len(wrap(x, small_f, width, 2)) for x in scene.lines)
        block = (
            round(60 * u)
            + (round(56 * u) if scene.line else 0)
            + rows * round(24 * u)
            + len(scene.lines) * round(10 * u)
        )
        y = max(margin + round(30 * u), (H - block) / 2)
        d.text((W / 2, y), scene.heading, font=title_f, fill=ink, anchor="mm")
        y += round(60 * u)
        if scene.line:
            d.text((W / 2, y), scene.line, font=body_f, fill=accent, anchor="mm")
            y += round(56 * u)
        for text in scene.lines:
            for part in wrap(text, small_f, width, 2):
                d.text((W / 2, y), part, font=small_f, fill=(*ink, 220), anchor="mm")
                y += round(24 * u)
            y += round(10 * u)
        return layer

    # title and day cards
    cy = H / 2
    if scene.label:
        d.text((W / 2, cy - round(110 * u)), scene.label, font=label_f, fill=accent, anchor="mm")
    heading = wrap(scene.heading, big_f, width, 2)
    y = cy - (len(heading) - 1) * round(46 * u)
    for text in heading:
        d.text((W / 2, y), text, font=big_f, fill=ink, anchor="mm")
        y += round(92 * u)
    d.rounded_rectangle((W / 2 - 40 * u, y - 30 * u, W / 2 + 40 * u, y - 24 * u), 3, fill=accent)
    d.text((W / 2, y + round(14 * u)), scene.line, font=body_f, fill=(*ink, 230), anchor="mm")
    return layer


def _ease(x: float) -> float:
    return x * x * (3 - 2 * x)


def _window(motion: str, cw: int, ch: int, W: int, H: int, x: float) -> tuple[float, float, float]:
    """(scale, left, top) of the part of the canvas shown at progress x in [0, 1]."""
    e = _ease(x)
    if motion == "pan":
        scale = cw / W / 1.04
        return scale, (cw - W * scale) * e, (ch - H * scale) / 2
    zoom = 1 + (ZOOM - 1) * (e if motion == "zoom_in" else 1 - e)
    scale = cw / W / zoom
    return scale, (cw - W * scale) / 2, (ch - H * scale) / 2


class Shot:
    """One scene ready to draw: its background, caption layer and motion."""

    def __init__(self, scene: Scene, t: Template):
        self.W, self.H = t.style["width"], t.style["height"]
        self.back = canvas(scene, t)
        self.layer = overlay(scene, t)
        self.motion = t.style["motion"] if scene.kind == "stop" else "zoom_in"
        self.count = max(1, round(scene.seconds * FPS))
        self.fade = max(1, round(t.pacing["fade_seconds"] * FPS))

    def frame(self, i: int) -> Image.Image:
        scale, left, top = _window(
            self.motion, self.back.width, self.back.height, self.W, self.H, i / max(1, self.count - 1)
        )
        w, h = min(self.W * scale, self.back.width), min(self.H * scale, self.back.height)
        left, top = min(max(0.0, left), self.back.width - w), min(max(0.0, top), self.back.height - h)
        box = (left, top, left + w, top + h)
        frame = self.back.resize((self.W, self.H), Image.Resampling.BILINEAR, box=box)
        frame.paste(self.layer, (0, 0), self.layer)
        edge = min(i + 1, self.count - i)
        if edge < self.fade:
            frame = Image.eval(frame, lambda v, k=edge / self.fade: round(v * k))
        return frame


def frames(scene: Scene, t: Template):
    shot = Shot(scene, t)
    for i in range(shot.count):
        yield shot.frame(i)


def render(scenes: list[Scene], t: Template, out: Path, progress: Callable[[float], None] | None = None) -> None:
    exe = ffmpeg_path()
    if not exe:
        raise VideoError("Video making is not set up on this server: FFmpeg is missing.")
    W, H = t.style["width"], t.style["height"]
    total = sum(max(1, round(s.seconds * FPS)) for s in scenes)
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_suffix(".part.mp4")
    cmd = [
        exe, "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", str(partial),
    ]  # fmt: skip
    done = 0
    workers = max(1, min(4, (os.cpu_count() or 2) - 1))
    with tempfile.TemporaryFile() as errors, ThreadPoolExecutor(workers) as pool:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=errors)
        try:
            for scene in scenes:
                shot = Shot(scene, t)
                # Pillow draws outside the interpreter lock, so frames are drawn in parallel, in order
                for first in range(0, shot.count, FPS):
                    batch = range(first, min(first + FPS, shot.count))
                    for data in pool.map(lambda i, s=shot: s.frame(i).tobytes(), batch):
                        proc.stdin.write(data)
                    done += len(batch)
                    if progress:
                        progress(min(0.99, done / total))
            proc.stdin.close()
            code = proc.wait(timeout=600)
        except BaseException as e:  # a drawing error, a broken pipe or a timeout: never leave FFmpeg running
            proc.kill()
            proc.wait()
            partial.unlink(missing_ok=True)
            if isinstance(e, (BrokenPipeError, OSError, subprocess.TimeoutExpired)):
                errors.seek(0)
                said = errors.read().decode(errors="replace")[-300:]
                raise VideoError(f"The video could not be encoded: {said or e}") from e
            raise
        if code != 0:
            partial.unlink(missing_ok=True)
            errors.seek(0)
            raise VideoError(f"The video could not be encoded: {errors.read().decode(errors='replace')[-300:]}")
    partial.replace(out)
    if progress:
        progress(1.0)
