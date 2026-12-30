"""Walk through DataTrail in a real browser, as a person would, and take the screenshots of the README.

    uv run python scripts/click_through.py --email you@example.com [--shots docs/screenshots]

Needs `scripts/start.py` running. It finds Seattle weather, checks it, adds free test agents, runs them, settles a row
by hand, corrupts a copy and brings the publisher's current file. It fails at the first thing that is not as it should be.
"""

from __future__ import annotations

import argparse
import atexit
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

from datatrail.config import get_settings

SIDEWAYS = "document.documentElement.scrollWidth - innerWidth"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", required=True)
    parser.add_argument("--shots", type=Path)
    options = parser.parse_args()
    url, problems = get_settings().public_url, []

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH"), args=["--no-proxy-server"])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("pageerror", lambda e: problems.append(f"script error: {e}"))
        page.on("console", lambda m: problems.append(f"console: {m.text}") if m.type == "error" else None)
        page.on("request", lambda r: None if r.url.startswith((url, "data:")) else problems.append(f"asked {r.url}"))

        def shot(name: str, full: bool = False) -> None:
            if options.shots:
                options.shots.mkdir(parents=True, exist_ok=True)
                page.evaluate("scrollTo(0, 0)")
                page.wait_for_timeout(700)
                page.screenshot(path=options.shots / f"{name}.png", full_page=full)

        def stage(n: int) -> str:
            return f"#stage-{n}"

        def narrow(name: str) -> None:
            page.set_viewport_size({"width": 375, "height": 812})
            page.wait_for_timeout(300)
            assert page.evaluate(SIDEWAYS) == 0, f"{name} scrolls sideways at 375 px"
            small = page.evaluate(SMALL_TARGETS)
            assert not small, f"{name}: too small to tap: {small}"
            shot(f"{name}-phone", full=True)
            page.set_viewport_size({"width": 1440, "height": 900})

        print("landing page")
        page.goto(url)
        expect(page.locator(".ds")).to_have_count(4)
        shot("landing")
        page.get_by_role("button", name="Play the run").click()
        expect(page.locator("#example-4")).to_contain_text("came from the data", timeout=15_000)
        page.get_by_label("Corrupt it").check()
        page.get_by_role("button", name="Play the run").click()
        expect(page.locator("#example-3")).to_contain_text("Never reached", timeout=15_000)
        narrow("landing")

        print("find")
        for old in page.request.get(f"{url}/api/trails").json():  # so that the walk can be repeated
            if old["dataset_id"] == "library:vega/seattle-weather":
                page.request.delete(f"{url}/api/trails/{old['id']}", headers={"X-DataTrail": "walk"})
        page.get_by_role("link", name="Workbench", exact=True).click()
        page.get_by_label("Project title").fill("predict the weather in Seattle")
        page.get_by_role("button", name="Search").click()
        hit = page.locator(".hit", has_text="eattle-weather").first
        expect(hit).to_contain_text("391 of 1,461 rows", timeout=60_000)
        shot("search")
        narrow("workbench")
        hit.get_by_role("button", name="Use this one").click()

        print("verify")
        page.get_by_label("What must be true for every row?").fill(
            "if precipitation > 0 then weather != 'sun'", timeout=60_000
        )
        expect(page.get_by_label("Which column holds the right answer?")).to_have_value("weather")
        shot("plan", full=True)
        narrow("plan")
        page.get_by_role("button", name="Check this dataset").click()
        expect(page.locator(stage(2))).to_contain_text("77 of 1,461 rows break the rule", timeout=180_000)
        trail = re.search(r"trail/(\w+)", page.url)[1]  # type: ignore[index]

        print("evaluate")
        command = [sys.executable, "-m", "datatrail.cli", "agent", trail, "--email", options.email]
        helper = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        atexit.register(helper.terminate)
        try:
            while "AgentOps must run" not in (line := helper.stdout.readline()):  # type: ignore[union-attr]
                assert helper.poll() is None, "the test agents did not start"
                print("  ", line.strip())
            time.sleep(1)
            page.reload()
            for name in ("forest", "tree"):
                page.get_by_label(re.compile(f"^Seattle-weather, {name}")).check(timeout=30_000)
            page.get_by_role("button", name="Run the test set").click()
            expect(page.locator(stage(4))).to_contain_text("Not settled yet", timeout=300_000)
        except BaseException:
            shot("failed", full=True)
            raise

        print("trace")
        before = page.locator(".trace code").first.inner_text()
        page.locator(".case.open").first.click()
        page.get_by_label("Right label").select_option("rain")
        page.get_by_role("button", name="Settle this row").click()
        expect(page.locator(".tools")).to_contain_text("1 row settled by you", timeout=15_000)
        assert before

        print("corrupt")
        page.locator(".tools summary", has_text="Corrupt it").click()
        page.get_by_label("Kind of damage").select_option("swap_one")
        page.get_by_role("button", name="Send a damaged copy").click()
        expect(page.locator(stage(2)).locator(".stamp")).to_have_text("BLOCK", timeout=180_000)
        expect(page.locator(stage(3))).to_contain_text("Never reached")
        shot("blocked", full=True)
        narrow("blocked")

        print("correct")
        page.get_by_role("button", name="v1, as linked by DataFindr").click()
        page.locator(".tools summary", has_text="Bring a corrected version").click()
        page.get_by_role("button", name="Use the publisher").click()
        expect(page.locator(".versions .ds")).to_have_count(3, timeout=180_000)
        expect(page.locator(stage(2)).locator(".stamp")).to_have_text("WARNING", timeout=180_000)
        page.get_by_role("button", name="v1, as linked by DataFindr").click()
        expect(page.locator(stage(4))).to_contain_text("came from the data", timeout=60_000)
        shot("trace", full=True)
        narrow("trace")
        keyboard(page)
        helper.terminate()

        print("record")
        report = page.request.get(f"{url}/api/trails/{trail}/record?format=md").text()
        assert "| Row | Agent | Label | Answer | Cause | Evidence |" in report
        browser.close()
    if problems:
        raise SystemExit("\n".join(dict.fromkeys(problems)))
    print("Everything happened as it should.")


#: WCAG 2.2 asks for 24 by 24 pixels. Links inside a sentence are exempt.
SMALL_TARGETS = """() => [...document.querySelectorAll('button,select,input:not([type=file]),summary,a.btn,a.text-link')]
  .filter(e => e.offsetParent && !e.closest('.skip')).filter(e => { const r = (e.closest('label') ?? e).getBoundingClientRect();
    return r.width < 24 || r.height < 24 }).map(e => e.outerHTML.slice(0, 90)).slice(0, 5)"""


def keyboard(page: Page) -> None:
    """A case can be chosen without a mouse, and the focus stays on it."""
    second = page.locator("button.case").nth(1)
    second.focus()
    page.keyboard.press("Enter")
    row = second.get_attribute("data-row")
    assert page.evaluate("document.activeElement.dataset.row") == row
    expect(page.locator(".trace")).to_contain_text(f"r-{row}")


if __name__ == "__main__":
    main()
