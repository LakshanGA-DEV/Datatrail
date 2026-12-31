"""Walk through DataTrail in a real browser, as a person would, and take the screenshots of the README.

    uv run python scripts/click_through.py [--shots docs/screenshots]

Needs `scripts/start.py` running. It finds Seattle weather, checks it, goes through a random sample of rows, adds free
test agents and answers from a file, runs them, settles a failure, corrupts a copy, corrects the labels and brings the
publisher's current file. It fails at the first thing that is not as it should be.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

import httpx
from playwright.sync_api import Locator, Page, expect, sync_playwright

from datatrail.config import get_settings
from datatrail.table import read_table

FREE = (re.compile("^random forest"), re.compile("^small decision tree"))
#: The publisher's current file. The library that DataFindr knows still ships an older copy with wrong labels.
CURRENT = "https://raw.githubusercontent.com/vega/vega-datasets/main/data/seattle-weather.csv"

SIDEWAYS = "document.documentElement.scrollWidth - innerWidth"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--shots", type=Path)
    options = parser.parse_args()
    url, problems = get_settings().public_url, []
    data = httpx.get(CURRENT, timeout=60).raise_for_status().content
    truth = read_table("seattle-weather.csv", data, max_bytes=10**7, max_rows=10**5).column("weather")

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH"), args=["--no-proxy-server"])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        # The bar that shows how far one has scrolled would lie across the pictures.
        page.add_init_script(
            "addEventListener('DOMContentLoaded', () => document.getElementById('progress').style.display = 'none')"
        )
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

        def close(part: Locator, name: str) -> None:
            """A picture of one part of the page."""
            if options.shots:
                page.wait_for_timeout(1200)
                page.mouse.move(0, 0)
                part.screenshot(path=options.shots / f"{name}.png")

        def narrow(name: str) -> None:
            page.set_viewport_size({"width": 375, "height": 812})
            page.wait_for_timeout(300)
            assert page.evaluate(SIDEWAYS) == 0, f"{name} scrolls sideways at 375 px"
            for _ in range(10):  # squares grow to their size when they appear
                if not (small := page.evaluate(SMALL_TARGETS)):
                    break
                page.wait_for_timeout(300)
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

        print("look at the rows")
        page.locator("#review > summary").click()
        card = page.locator("#review-card")
        expect(card).to_contain_text("Breaks a rule", timeout=15_000)
        close(page.locator(stage(2)), "review")
        page.get_by_role("button", name="Random sample").click()
        expect(card).to_contain_text("1 of 100, 100 open", timeout=15_000)
        for done in range(1, 41):  # the publisher's own current file says what is right
            row = int(re.search(r"row ([\d,]+)", card.inner_text())[1].replace(",", ""))  # type: ignore[index]
            is_right(page, card, truth[row - 1])
            expect(page.locator(".estimate")).to_contain_text(f"of the first {done}", timeout=15_000)
        close(page.locator(stage(2)), "sample")
        page.get_by_role("button", name="Like your corrections").click()
        expect(page.locator(".estimate")).to_contain_text("look like the ones you corrected", timeout=30_000)
        close(page.locator(stage(2)), "similar")
        page.get_by_role("button", name=re.compile("surest suggestion")).click()
        expect(page.locator("#toast")).to_contain_text("settled. Make the corrected version", timeout=30_000)
        page.get_by_role("button", name="Settled").click()
        expect(card).to_contain_text("a person", timeout=15_000)
        total = int(re.search(r"(\d+) rows settled by you", page.locator(".tools").inner_text())[1])  # type: ignore[index]
        assert total > 40, "the surest suggestions were not settled"
        narrow("review")
        page.locator("#review > summary").click()

        print("agents")
        extra = page.locator("summary", has_text="Add another agent")
        if not page.get_by_role("button", name="Add two test agents").is_visible():
            extra.click()
        page.get_by_role("button", name="Add two test agents").click()
        for name in FREE:
            expect(page.get_by_label(name)).to_be_checked(timeout=60_000)
        questions = page.request.get(f"{url}/api/trails/{trail}/questions?format=jsonl").text().splitlines()
        rows = [json.loads(q)["row"] for q in questions]
        sheet = "row,answer\n" + "".join(f"{r},It will be {truth[int(r) - 1]}\n" for r in rows)
        if not page.get_by_label("File with the answers").is_visible():
            extra.click()
        shot_of = page.locator(stage(3))
        page.get_by_label("Name of the model").fill("chatty model")
        page.get_by_label("File with the answers").set_input_files(
            {"name": "answers.csv", "mimeType": "text/csv", "buffer": sheet.encode()}
        )
        close(shot_of, "agents")
        page.get_by_role("button", name="Bring the answers").click()
        expect(page.locator("#toast")).to_contain_text("All 200 questions have an answer", timeout=30_000)
        expect(page.get_by_label(re.compile("chatty model")).first).to_be_checked()

        print("evaluate")
        page.get_by_role("button", name="Run the test set").click()
        expect(page.locator(stage(3))).to_contain_text(re.compile(r"\d+ of 600 answers"), timeout=60_000)
        close(page.locator(stage(3)), "running")
        expect(page.locator(stage(4))).to_contain_text(re.compile("not settled yet", re.I), timeout=300_000)
        page.get_by_role("button", name=re.compile("chatty model")).click()
        expect(page.locator(stage(3))).to_contain_text("right answers with other words around them")
        page.get_by_role("button", name=re.compile("random forest")).click()
        page.locator("summary", has_text="does on each label").click()
        close(page.locator(stage(3)), "scores")

        print("trace")
        before = int(re.search(r"(\d+) rows? settled by you", page.locator(".tools").inner_text())[1])  # type: ignore[index]
        page.locator(".case.open").first.click()
        page.get_by_label("Right label").select_option("rain")
        close(page.locator(".trace"), "settle")
        page.get_by_role("button", name="Settle this row").click()
        expect(page.locator(".tools")).to_contain_text(f"{before + 1} rows settled by you", timeout=15_000)

        print("corrupt")
        page.locator(".tools summary", has_text="Corrupt it").click()
        page.get_by_label("Kind of damage").select_option("swap_one")
        page.get_by_role("button", name="Send a damaged copy").click()
        expect(page.locator(stage(2)).locator(".stamp")).to_have_text("BLOCK", timeout=180_000)
        expect(page.locator(stage(3))).to_contain_text("Never reached")
        page.locator("#changes > summary").click()
        expect(page.locator("#changes")).to_contain_text("1 row changed", timeout=15_000)
        shot("blocked", full=True)
        narrow("blocked")

        print("correct")
        page.get_by_role("button", name="v1, as linked by DataFindr").click()
        page.get_by_role("button", name="Make the corrected version").click()
        expect(page.locator(".versions .ds")).to_have_count(3, timeout=180_000)
        expect(page.locator(stage(2)).locator(".stamp")).to_have_text("WARNING", timeout=180_000)
        page.get_by_role("button", name="v1, as linked by DataFindr").click()
        page.locator(".tools summary", has_text="Bring a corrected version").click()
        page.get_by_role("button", name="Use the publisher").click()
        expect(page.locator(".versions .ds")).to_have_count(4, timeout=180_000)
        expect(page.locator(stage(2)).locator(".stamp")).to_have_text("WARNING", timeout=180_000)
        page.locator("#changes > summary").click()
        expect(page.locator("#changes")).to_contain_text("Label in v", timeout=15_000)
        close(page.locator("#changes"), "changes")
        page.get_by_role("button", name="v1, as linked by DataFindr").click()
        page.get_by_role("button", name=re.compile("random forest")).click(timeout=60_000)
        expect(page.locator(stage(4))).to_contain_text("came from the data", timeout=60_000)
        expect(page.locator(stage(3))).to_contain_text("put right")
        shot("trace", full=True)
        page.locator(".tools").evaluate("e => e.querySelectorAll('details.box').forEach(d => { d.open = true })")
        close(page.locator(".trail-grid"), "versions")
        narrow("trace")
        keyboard(page)
        page.goto(f"{url}/#/work")
        expect(page.locator(".trail-row").first).to_be_visible()
        close(page.locator("#trails"), "datasets")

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


def is_right(page: Page, card: Locator, label: str) -> None:
    """Say what the right label of the row on the card is, the way that is quicker."""
    if card.locator(".card-label").inner_text() == f"Label: {label}":
        card.get_by_role("button", name="The label is right").click()
    else:
        card.get_by_label("Right label").select_option(label)
        card.get_by_role("button", name="This one is right").click()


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
