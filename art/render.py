"""Draws the agent portraits again, from art/agents.html into factory/agents.

Needs Chrome:  uv run --no-project --with playwright python art/render.py
"""

import base64
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

NAMES = ["arjun", "leonidas", "tomoe", "ragnar", "boudica", "mulan"]
HERE = Path(__file__).resolve().parent


def main(out: Path, side: int, passes: int, only: list[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        for name in only or NAMES:
            page = browser.new_page()
            page.goto((HERE / "agents.html").as_uri())
            url = page.evaluate(
                "([who, side, passes]) => portrait(who, side, passes)",
                [NAMES.index(name), side, passes],
            )
            (out / f"{name}.webp").write_bytes(base64.b64decode(url.split(",", 1)[1]))
            page.close()
        browser.close()


if __name__ == "__main__":
    draft = "--draft" in sys.argv
    names = [a for a in sys.argv[1:] if a in NAMES]
    folder = HERE / "draft" if draft else HERE.parent / "factory" / "agents"
    main(folder, 420 if draft else 640, 2 if draft else 4, names)
