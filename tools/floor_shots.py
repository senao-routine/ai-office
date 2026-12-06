#!/usr/bin/env python3
"""合成のオフィスで、見渡した部屋・凡例・六人と十八人の仕事の様子・大きな窓の十二人を撮る。"""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))


def make_world(count):
    tools = json.loads((ROOT / "ui/core/tools.json").read_text(encoding="utf-8"))
    models = {tool["id"]: [m["id"] for m in tool["models"]] for tool in tools}
    vendors = ["claude", "codex", "antigravity", "grok", "openclaw", "bot"]
    projects = ["手引き", "組版", "索引", "表紙", "書庫", "配達"]
    tasks = ["見出しを読み合わせ中", "段落の間隔を調整中", "参照先を照合中", "図の配置を確認中", "資料を整理中", "見本を配布中"]
    rows = []
    for i in range(count):
        j = i % len(vendors)
        sid = f"floor-{i:02}"
        row = dict(session=sid, projectId=sid, vendor=vendors[j], name=projects[j], title=f"{projects[j]}係 {i + 1}",
                   state="working", kind="tool", verb="編集中", target=tasks[j], age=40 + 13 * i,
                   cwd="studio/" + projects[j], crew=1)
        options = models.get(vendors[j]) or []
        if options:
            row["model"] = options[(i // len(vendors)) % len(options)]
        if j == 2:
            row.update(state="waiting", kind="said", attention=True, question="この用語で統一しますか？")
        elif j == 3:
            row.update(state="waiting", err={"k": "api", "ago": 75}, lastSaid="参照先の応答待ち")
        elif j == 5:
            row.update(state="resting", kind="said", lastSaid="見本を配りました", work={"done": ["見本の配布"]})
        rows.append(row)
    return dict(officeName="編集室", lang="ja", avatarMode="session", generatedAt=1000, roster=rows,
                employees=rows, setup={"hookInstalled": True}, history=[])


def capture(browser, url, output, count, viewport, filename):
    from app_smoke import configure
    context = browser.new_context(viewport=viewport, device_scale_factor=1, locale="ja-JP")
    try:
        page = context.new_page()
        errors = []
        configure(page, make_world(count), errors, [])
        page.goto(url + ("&view=floor" if count > 6 else ""))
        page.wait_for_function("window.__office?.ready")
        if count == 6:
            page.locator("#app-room-pixel").click()
            hide = page.locator(".app-room-pip-hide")
            if hide.is_visible():
                hide.click()
            page.locator("#app-room-expand").click()
            legend = page.locator(".app-room-key .robot-legend")
            assert legend.locator(".robot-key").count() == 6
            page.mouse.move(0, 0)
            page.evaluate("document.fonts.ready")
            page.screenshot(path=str(output / "room-wide.png"))
            legend.screenshot(path=str(output / "legend.png"))
            page.locator("#app-floor-open").click()
        page.wait_for_selector("#app-floor[open] .floor-seat:visible")
        page.evaluate("document.fonts.ready")
        cards = page.locator("#app-floor .floor-seat")
        assert cards.count() == count
        if count == 18:
            assert page.locator('#app-floor .floor-seat[data-tier="medium"] .floor-task:visible').count() >= 17
        if count == 12:
            assert page.locator('#app-floor .floor-seat[data-tier="wide"] .floor-seat-foot:visible').count() == 12
        page.mouse.move(0, 0)
        page.screenshot(path=str(output / filename))
        if errors:
            raise RuntimeError("\n".join(errors))
    finally:
        context.close()


def main():
    from playwright.sync_api import sync_playwright
    from app_smoke import SWIFTSHADER, TMP, free_port, start_server
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TMP, prefix="floor-shots-") as temporary:
        home = Path(temporary)
        port = free_port()
        with patch.dict(os.environ, {"OFFICE_DATA": str(home / "data"), "OFFICE_CONFIG": str(home / "config.json"),
                                     "TMPDIR": temporary, "TEMP": temporary, "TMP": temporary}):
            proc = start_server(port, home)
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(args=SWIFTSHADER)
                    try:
                        url = f"http://127.0.0.1:{port}/?ui=app&t=3.2&seed=11"
                        for count, width, height, filename in (
                            (6, 1440, 900, "floor-few.png"), (18, 1440, 900, "floor-many.png"),
                            (12, 1920, 1080, "floor-12-1920x1080.png"),
                        ):
                            capture(browser, url, output, count, {"width": width, "height": height}, filename)
                    finally:
                        browser.close()
            finally:
                proc.terminate()
                proc.wait(timeout=10)


if __name__ == "__main__":
    main()
