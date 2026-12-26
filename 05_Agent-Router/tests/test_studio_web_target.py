import base64
import io
import json

import pytest
from PIL import Image

from jui.studio_web_target import Screenshot


@pytest.mark.parametrize(
    "size,xy,point",
    [
        ((480, 160), [499.2, 534.7], (240, 90)),
        ((360, 640), [499.2, 800], (179, 512)),
        ((1280, 720), [574.2, 531.9], (735, 383)),
        ((2560, 1440), [500, 500], (1280, 720)),
    ],
)
def test_web_preview_coordinates(size, xy, point):
    image = Image.new("RGB", size, "white")
    screen = Screenshot.prepare(image)
    assert screen.canvas.size == (1280, 720)
    assert screen.map_point(xy) == point
    reply = {
        "name": "computer_use",
        "arguments": {"action": "left_click", "coordinate": xy},
    }
    result = screen.result("<tool_call>" + json.dumps(reply) + "</tool_call>")
    assert f"X {point[0]}   Y {point[1]}" in result["text"]
    with Image.open(io.BytesIO(base64.b64decode(result["target_preview"]))) as preview:
        assert preview.width <= 840 and preview.height <= 420
        assert preview.convert("L").getextrema()[0] < 100
    assert image.convert("L").getextrema() == (255, 255)


@pytest.mark.parametrize(
    "xy",
    [
        [500, 0],
        [500, 999],
        [1000, 500],
        [-1, 500],
        ["x", 20],
        [True, 500],
        [float("nan"), 500],
        None,
        {},
        [42],
    ],
)
def test_no_target_on_padding_or_invalid_coordinates(xy):
    screen = Screenshot.prepare(Image.new("RGB", (480, 160)))
    assert screen.map_point(xy) is None


def test_no_preview_for_untrusted_tool_output():
    screen = Screenshot.prepare(Image.new("RGB", (1280, 720)))
    for reply in (
        "plain text",
        "<tool_call>{broken}</tool_call>",
        '<tool_call>{"name":"other","arguments":{"coordinate":[500,500]}}</tool_call>',
    ):
        assert "target_preview" not in screen.result(reply)
