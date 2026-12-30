"""Bounded, request-local GIF rendering. Inputs are bytes, never paths or URLs."""

import base64
import io
import math
import os
from pathlib import Path
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont, ImageOps

EFFECTS = ("zoom", "pan", "fade")


def title_card(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 80:
        raise ValueError("Enter a title of 1 to 80 characters.")
    canvas = Image.new("RGB", (480, 320), "#0c1321")
    draw = ImageDraw.Draw(canvas)
    text = " ".join(text.split())
    for size in range(44, 11, -2):
        font = ImageFont.truetype(os.environ["GIF_FONT"], size)
        if draw.textlength(text, font=font) <= 428:
            break
    else:
        raise ValueError("Use a shorter title.")
    for r in (74, 98, 122):
        draw.ellipse((240 - r, 160 - r, 240 + r, 160 + r), outline="#253549")
    for i in range(32):
        frame = canvas.copy()
        draw = ImageDraw.Draw(frame)
        phase = math.tau * i / 32
        for j, color in enumerate(("#8ff3cd", "#ffbe79", "#a9b7ff")):
            a, r = phase + j * math.tau / 3, 74 + 24 * j
            draw.circle(
                (240 + r * math.cos(a), 160 + r * math.sin(a)), 5 + j, fill=color
            )
        draw.text(
            (240, 160 + 6 * math.sin(phase)),
            text,
            font=font,
            anchor="mm",
            fill="#f3fafc",
            stroke_width=3,
            stroke_fill="#0c1321",
        )
        yield frame


def animate(images, effect):
    if effect not in EFFECTS:
        raise ValueError("Choose zoom, pan or fade.")
    first = images[0]
    first.thumbnail((480, 480), Image.Resampling.LANCZOS)
    w, h = first.size
    if len(images) > 1:
        slides = [ImageOps.fit(im, (w, h)) for im in images]
        for current, following in zip(slides, slides[1:] + slides[:1]):
            yield current
            for i in range(1, 6):
                yield Image.blend(current, following, i / 6)
        return
    for i in range(32):
        t = (1 - math.cos(math.tau * i / 32)) / 2
        if effect == "fade":
            yield Image.blend(first, Image.new("RGB", (w, h), "#081123"), t * 0.85)
            continue
        scale = 1.25 if effect == "pan" else 1 + t * 0.20
        dx, dy = w - w / scale, h - h / scale
        x = dx * t if effect == "pan" else dx / 2
        yield first.resize(
            (w, h), Image.Resampling.BICUBIC, box=(x, dy / 2, x + w / scale, h - dy / 2)
        )


def encode(frames, slideshow=False):
    frames = list(frames)
    out = io.BytesIO()
    frames[0].save(
        out,
        "GIF",
        save_all=True,
        append_images=frames[1:],
        loop=0,
        duration=[800 if slideshow and i % 6 == 0 else 80 for i in range(len(frames))],
    )
    return out.getvalue()


def video_clip(encoded):
    data = base64.b64decode(encoded, validate=True)
    if not data or len(data) > 25 * 1024**2:
        raise ValueError("Select a video up to 25 MiB.")
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "clip").write_bytes(data)
        # Allow only self-contained video containers, never playlists or network inputs.
        cmd = [
            os.environ["GIF_FFMPEG"],
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm",
            "-threads",
            "2",
            "-i",
            "clip",
            "-an",
            "-sn",
            "-dn",
            "-map_metadata",
            "-1",
            "-vf",
            "trim=duration=5,setpts=PTS-STARTPTS,fps=10,scale=480:480:force_original_aspect_ratio=decrease:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer",
            "-frames:v",
            "50",
            "-loop",
            "0",
            "output.gif",
        ]
        try:
            subprocess.run(
                cmd, cwd=tmp, timeout=30, check=True, stderr=subprocess.DEVNULL
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise ValueError(
                "Could not decode the clip. Use a short MP4 or WebM."
            ) from exc
        return Path(tmp, "output.gif").read_bytes()
