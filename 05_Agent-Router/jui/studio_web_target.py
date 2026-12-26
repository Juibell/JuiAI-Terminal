"""Map MolmoWeb's normalized coordinates to a read-only local screenshot preview."""

import base64
import io
import json
import math
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageOps

CANVAS = (1280, 720)


@dataclass(frozen=True)
class Screenshot:
    canvas: Image.Image
    original: Image.Image
    offset: tuple[int, int]
    size: tuple[int, int]

    @classmethod
    def prepare(cls, source):
        if (
            source.width * source.height > 16_000_000
            or max(source.size) / min(source.size) > 20
        ):
            raise ValueError("Choose a screenshot up to 16 MP and 20:1 aspect ratio")
        original = ImageOps.exif_transpose(source).convert("RGB")
        fitted = ImageOps.contain(original, CANVAS, method=Image.Resampling.LANCZOS)
        offset = tuple(
            round((a - b) / 2) for a, b in zip(CANVAS, fitted.size, strict=True)
        )
        canvas = Image.new("RGB", CANVAS, "#282828")
        canvas.paste(fitted, offset)
        return cls(canvas, original, offset, fitted.size)

    def map_point(self, xy):
        if not isinstance(xy, list) or len(xy) != 2:
            return None
        point = []
        for n, span, edge, length, pixels in zip(
            xy, CANVAS, self.offset, self.size, self.original.size, strict=True
        ):
            if (
                type(n) not in (int, float)
                or not 0 <= n <= 1000
                or not math.isfinite(n)
            ):
                return None
            relative = (n * span / 1000 - edge) / length
            if not 0 <= relative < 1:
                return None
            point.append(min(pixels - 1, round(relative * pixels)))
        return tuple(point)

    def result(self, reply):
        # Treat the model output only as presentation data. Never dispatch a tool.
        prefix, start, tail = reply.partition("<tool_call>")
        if not start:
            return {"text": reply}
        raw, end, _ = tail.partition("</tool_call>")
        try:
            call = json.loads(raw)
        except ValueError:
            call = None
        if not end or not isinstance(call, dict) or call.get("name") != "computer_use":
            return {"text": prefix.strip() or "No valid suggestion"}
        args = call.get("arguments")
        if not isinstance(args, dict) or "coordinate" not in args:
            return {"text": reply}
        point = self.map_point(args["coordinate"])
        if point is None:
            return {"text": "No target inside the screenshot"}
        x, y = point
        preview = self.original.copy()
        preview.thumbnail((840, 420), Image.Resampling.LANCZOS)
        cx = round(x * preview.width / self.original.width)
        cy = round(y * preview.height / self.original.height)
        draw = ImageDraw.Draw(preview)
        for radius, color, width in (
            (13, "#111111", 5),
            (12, "#ffffff", 4),
            (11, "#e11d48", 3),
        ):
            draw.ellipse(
                (cx - radius, cy - radius, cx + radius, cy + radius),
                outline=color,
                width=width,
            )
        stream = io.BytesIO()
        preview.save(stream, format="JPEG", quality=89)
        action = args.get("action")
        if not isinstance(action, str) or not action.isidentifier() or len(action) > 40:
            action = "target"
        return {
            "text": f"{action}   ·   X {x}   Y {y}   ·   {self.original.width} × {self.original.height}",
            "target_preview": base64.b64encode(stream.getvalue()).decode("ascii"),
        }
