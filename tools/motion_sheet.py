#!/usr/bin/env python3
"""動きの見本を固定時刻で撮り、時刻を添えて左上から順に並べる。"""
import argparse
import io
import math
import pathlib
import tempfile
from urllib.parse import urlencode

from ui_shot import ARTIFACTS, SWIFTSHADER, free_port, goto_fixed_frame, start_server


def capture(args):
    from PIL import Image, ImageDraw
    from playwright.sync_api import sync_playwright

    width, height, caption = 480, 320, 24
    columns = min(4, args.frames)
    params = {"lab": "motion", "scene": args.scene}
    if args.scene == "clip":
        params["name"] = args.name
    query = urlencode(params)
    label = args.name if args.scene == "clip" else args.scene
    sheet = Image.new("RGB", (columns * width, math.ceil(args.frames / columns) * (height + caption)), "#f5f3ef")
    labels = ImageDraw.Draw(sheet)
    tmp = ARTIFACTS / ".tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tmp) as home:
        port = free_port()
        proc = start_server(port, {"OFFICE_HOME": home})
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(args=SWIFTSHADER)
                page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                for index in range(args.frames):
                    t = args.start + (args.end - args.start) * index / max(1, args.frames - 1)
                    goto_fixed_frame(page, port, "iso", t, 11, query=query)
                    if errors:
                        raise RuntimeError(errors[0])
                    x, y = index % columns * width, index // columns * (height + caption)
                    with Image.open(io.BytesIO(page.locator("#app canvas").screenshot())) as frame:
                        sheet.paste(frame.convert("RGB"), (x, y))
                    labels.text((x + 8, y + height + 4), f"{label}   {t:.3f} s", fill="#25272d")
                browser.close()
        finally:
            proc.terminate()
            proc.wait()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(args.out, format="PNG")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", choices=("walk", "sit", "desk", "attention", "run", "clip", "resolved", "enter", "leave", "evidence", "stuck", "wait5"), default="walk")
    parser.add_argument("--name", default="agree", help="scene=clip で再生するクリップ名")
    parser.add_argument("--from", dest="start", type=float, default=0)
    parser.add_argument("--to", dest="end", type=float, default=3)
    parser.add_argument("--frames", type=int, default=12)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    args = parser.parse_args()
    if args.frames < 1 or not (math.isfinite(args.start) and math.isfinite(args.end) and 0 <= args.start <= args.end):
        parser.error("0 ≤ from ≤ to の有限な秒数と、1 以上の frames を指定してください")
    capture(args)


if __name__ == "__main__":
    main()
