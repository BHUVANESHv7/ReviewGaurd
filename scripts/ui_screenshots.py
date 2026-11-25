"""Drive the editor UI end to end with headless Chromium and save screenshots.

    python -m scripts.ui_screenshots                 # both viewports -> design/screenshots/
    python -m scripts.ui_screenshots --only desktop
    python -m scripts.ui_screenshots --out /tmp/shots  # verify without touching the committed screenshots

Each viewport gets its own fresh sample database and server, plus a second server started with
RG_CRASH_BEFORE=rank_candidates for the failed-run / Resume flow. Any console error, page error or
horizontal page overflow makes the script exit non-zero.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import requests
from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests.fixtures.planted_data import build  # noqa: E402

OUT = ROOT / "design" / "screenshots"
VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}
JUSTIFICATION = "Left that institution two years ago and has had no joint projects with the authors since."
# Full-page captures: let fixed chrome flow with the page so it is not painted mid-page.
FULLPAGE_CSS = """.shell{position:relative}.sidebar{position:absolute;bottom:auto;min-height:100%}
.tabbar,.approve-bar{position:static!important}.topbar{position:static!important}"""


# Screenshot account (local, throwaway databases only).
EDITOR = {"username": "editor@shots", "password": "shots-editor-1", "name": "Morgan Lee"}
HTTP = requests.Session()  # signed in as EDITOR on the current server


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def server(tmp: Path, name: str, **extra_env):
    db = tmp / f"{name}.db"
    shutil.copy(tmp / "template.db", db)
    pol = tmp / f"{name}-policy.yaml"
    shutil.copy(ROOT / "config" / "policy.yaml", pol)
    port = free_port()
    env = {**os.environ, "RG_DB_PATH": str(db), "RG_POLICY_PATH": str(pol), "RG_OUTBOX_DIR": str(tmp / f"{name}-outbox"),
           **extra_env}
    for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "RG_FAULTS"):
        env.pop(k, None)
    env["RG_ENV_FILE"] = str(tmp / "no-such.env")  # offline, deterministic screenshots: ignore .env
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--port", str(port), "--log-level", "warning"],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            requests.get(base + "/api/health", timeout=1)
            break
        except requests.ConnectionError:
            time.sleep(0.2)
    global HTTP
    HTTP = requests.Session()
    assert HTTP.post(base + "/api/auth/login", json={"username": EDITOR["username"],
                                                     "password": EDITOR["password"]}).status_code == 200
    try:
        yield base
    finally:
        proc.terminate()
        proc.wait(10)


class Shooter:
    def __init__(self, page: Page, label: str, width: int):
        self.page, self.label, self.width = page, label, width
        self.n = 0
        self.problems: list[str] = []
        page.on("console", lambda m: self.problems.append(f"[{label}] console.{m.type}: {m.text}")
                if m.type == "error" else None)
        page.on("pageerror", lambda e: self.problems.append(f"[{label}] pageerror: {e}"))

    def shot(self, name: str, full: bool = False) -> None:
        self.page.wait_for_timeout(400)  # let transitions settle
        sw = self.page.evaluate("document.documentElement.scrollWidth")
        if sw > self.width:
            self.problems.append(f"[{self.label}] {name}: horizontal overflow ({sw}px > {self.width}px)")
        self.n += 1
        path = OUT / f"{self.label}-{self.n:02d}-{name}.png"
        if full:
            tag = self.page.add_style_tag(content=FULLPAGE_CSS)
            self.page.screenshot(path=str(path), full_page=True)
            tag.evaluate("el => el.remove()")
        else:
            self.page.screenshot(path=str(path))
        print("  saved", path.relative_to(ROOT) if path.is_relative_to(ROOT) else path)


def wait_status(base: str, rid: str, statuses: tuple[str, ...], timeout: float = 90) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        v = HTTP.get(f"{base}/api/runs/{rid}").json()
        if v["status"] in statuses:
            return v
        time.sleep(0.4)
    raise AssertionError(f"{rid} did not reach {statuses}")


def run_id_from(page: Page) -> str:
    return page.url.split("#/runs/")[1].split("/")[0]


def start_from_detail(page: Page, base: str, mid: str, years: int | None = None, shot: "Shooter | None" = None) -> str:
    page.goto(f"{base}/#/manuscripts/{mid}")
    page.wait_for_selector("#start-form")
    if years:
        page.locator(f"input[name=window][value='{years}']").check(force=True)
    page.locator("#start-form button[type=submit]").click()
    page.wait_for_url("**/#/runs/run-*")
    # the run pauses for the editor to confirm the extracted topics (policy topics.require_confirmation)
    page.wait_for_selector("#topics-form", timeout=90000)
    if shot:
        shot.shot("confirm-topics")
    page.locator("#topics-form button[type=submit]").click()
    page.wait_for_selector("#topics-form", state="detached", timeout=30000)
    return run_id_from(page)


def sign_in(page: Page, base: str, shot: "Shooter | None" = None) -> None:
    page.goto(base + "/#/queue")
    page.wait_for_selector("#login-form")
    if shot:
        shot.shot("sign-in")
    page.fill("#lg-user", EDITOR["username"])
    page.fill("#lg-pass", EDITOR["password"])
    page.locator("#login-form button[type=submit]").click()
    page.wait_for_selector(".ms-card")


def main_flow(s: Shooter, base: str) -> None:
    page = s.page
    sign_in(page, base, s)
    page.goto(base + "/#/queue")
    page.wait_for_selector(".ms-card")
    s.shot("queue")

    # New manuscript: submit empty to show inline 422 validation, then cancel.
    page.goto(base + "/#/manuscripts/new")
    page.wait_for_selector("#ms-form")
    page.locator("#ms-form button[type=submit]").click()
    page.wait_for_selector(".field-error")
    s.shot("new-manuscript-validation", full=True)

    # Queue -> MS-001 detail
    page.goto(base + "/#/queue")
    page.locator("a[href='#/manuscripts/MS-001']").first.click()
    page.wait_for_selector("#start-form")
    s.shot("manuscript-detail", full=True)

    # Start the 3-year run and watch the pipeline
    page.locator("#start-form button[type=submit]").click()
    page.wait_for_url("**/#/runs/run-*")
    rid = run_id_from(page)
    page.wait_for_selector("#topics-form", timeout=90000)  # the editor confirms the extracted topics
    s.shot("confirm-topics")
    page.locator("#topics-form button[type=submit]").click()
    page.wait_for_selector("#topics-form", state="detached", timeout=30000)
    page.wait_for_selector("#lv-steps .step")
    page.wait_for_timeout(2500)
    s.shot("pipeline-live")
    page.wait_for_url("**/review", timeout=90_000)  # auto-navigates at the approval gate
    page.wait_for_selector("section[aria-labelledby=h-rec] .cand")
    s.shot("review")
    s.shot("review-full", full=True)

    # Pick the top three recommended reviewers
    picks = page.locator("section[aria-labelledby=h-rec] input[data-pick]")
    for i in range(min(3, picks.count())):
        picks.nth(i).check()

    # Open the dossier of the planted R3 (past shared institution) FLAG and override it with a justification.
    # Its scripted reply declares nothing, so checking replies later shows an undeclared link.
    gt = json.loads((ROOT / "tests" / "fixtures" / "ground_truth.json").read_text(encoding="utf-8"))
    r3 = next(c for c, lab in gt["MS-001"]["labels"].items() if lab["case"] == "R3_past_inst")
    flag_card = page.locator("#needs-judgement article").filter(has=page.locator(f"a[href$='/candidates/{r3}']")).first
    flag_card.locator("a.btn-text").click()
    page.wait_for_selector(".panel .verdict-hero")
    s.shot("dossier")
    page.locator(".panel [data-d-pick]").check(force=True)
    page.locator(".panel [data-d-just]").fill(JUSTIFICATION)
    page.locator(".panel .matrix").scroll_into_view_if_needed()
    s.shot("dossier-matrix-override")
    page.locator(".panel-head [data-panel-close]").click()
    page.wait_for_selector(".panel", state="detached")
    page.locator("#approve-btn").scroll_into_view_if_needed()
    s.shot("review-selected")

    # Approve -> confirmation modal -> send
    page.locator("#approve-btn").click()
    page.wait_for_selector(".modal")
    page.locator("#m-editor").fill("E. Vance")
    page.locator("#m-note").fill("Two-week turnaround requested.")
    s.shot("approve-confirm")
    page.locator("#m-send").click()
    page.wait_for_url("**/invitations")
    page.wait_for_selector("text=Invitation created", timeout=60_000)
    s.shot("invitations", full=True)

    # Replies: the demo inbox delivers scripted replies; check them against current data
    page.locator("[data-reconcile]").click()
    page.wait_for_selector("[data-reconcile]:not([disabled])", timeout=60_000)
    page.wait_for_selector("[data-reply] .chip")
    s.shot("replies-checked", full=True)
    # Record a reply by hand for a reviewer who has not answered, with a declared co-authorship
    if page.locator("[data-reply-open]").count():
        page.locator("[data-reply-open]").first.click()
        form = page.locator("[data-reply-form]:visible").first
        form.locator("[data-f=type]").select_option("coauthorship")
        form.locator("[data-f=author_name]").select_option(index=1)
        form.locator("[data-f=year]").fill("2025")
        form.locator("[data-f=note]").fill("Joint workshop paper, accepted last month")
        form.scroll_into_view_if_needed()
        s.shot("reply-form")
        form.locator("button[type=submit]").click()
        page.wait_for_selector("text=Reply not checked yet")
        page.locator("[data-reconcile]").click()
        page.wait_for_selector("[data-reconcile]:not([disabled])", timeout=60_000)
        page.wait_for_selector("text=Reply not checked yet", state="detached")
    s.shot("replies-recorded", full=True)
    # Dossier of a reviewer whose declaration was checked
    page.locator(f"[data-reply='{r3}'] a.btn-text").click()
    page.wait_for_selector(".panel #d-decl")
    page.locator(".panel #d-decl").evaluate("el => el.scrollIntoView({block: 'start'})")
    s.shot("dossier-declaration")
    page.locator(".panel .coverage").evaluate("el => el.scrollIntoView({block: 'center'})")
    s.shot("dossier-coverage")
    page.locator(".panel-head [data-panel-close]").click()

    page.goto(f"{base}/#/runs/{rid}/report")
    page.wait_for_selector(".chart")
    s.shot("report", full=True)

    page.goto(base + "/#/audit")
    page.wait_for_selector("table.data")
    # The override and its justification must be visible on the Audit trail screen.
    page.wait_for_selector("text=1 override:")
    page.get_by_text(JUSTIFICATION, exact=False).first.wait_for()
    page.wait_for_selector("#h-cov")
    page.wait_for_selector("text=Declarations checked")
    s.shot("audit")
    s.shot("audit-full", full=True)

    page.goto(base + "/#/policy")
    page.wait_for_selector("#policy-form")
    s.shot("policy")

    # Second run of MS-001: same reviewers are not emailed twice
    rid2 = start_from_detail(page, base, "MS-001", years=5)
    page.wait_for_url("**/review", timeout=90_000)
    page.wait_for_selector("section[aria-labelledby=h-rec] .cand")
    s.shot("review-5-year")
    v = HTTP.get(f"{base}/api/runs/{rid2}").json()
    assert v["policy"]["coauthor_window_years"] == 5

    # MS-007: unresolved manuscript author -> empty shortlist with an explanation
    start_from_detail(page, base, "MS-007")
    page.wait_for_url("**/review", timeout=90_000)
    page.wait_for_selector("text=No reviewer can be recommended")
    s.shot("ms007-empty-shortlist")

    # MS-008: prompt-injection banner on the live pipeline
    rid8 = start_from_detail(page, base, "MS-008")
    wait_status(base, rid8, ("awaiting_approval",))
    page.goto(f"{base}/#/runs/{rid8}")
    page.wait_for_selector("text=Instruction-like text found in the manuscript")
    page.wait_for_timeout(1000)
    s.shot("ms008-injection-banner")

    page.goto(base + "/#/queue")
    page.wait_for_selector(".ms-card", timeout=90_000)
    s.shot("queue-after-runs", full=True)


def failed_flow(s: Shooter, base: str) -> None:
    page = s.page
    sign_in(page, base)  # a new server: the earlier session does not exist here
    rid = start_from_detail(page, base, "MS-002")
    wait_status(base, rid, ("failed",))
    page.goto(f"{base}/#/runs/{rid}")
    page.wait_for_selector("text=Run failed at step")
    s.shot("failed-run")
    page.goto(base + "/#/queue")
    page.wait_for_selector(f"[data-resume='{rid}']")
    s.shot("queue-failed")
    # Resume from the queue card. The queue re-renders every 3 s while runs are busy, so a click
    # can land on a button that is being replaced; retry until the resume request is really sent.
    for attempt in range(3):
        try:
            with page.expect_response(lambda r: r.url.endswith(f"/api/runs/{rid}/resume"), timeout=5_000):
                page.locator(f"[data-resume='{rid}']").click()
            break
        except PlaywrightTimeout:
            if attempt == 2:
                raise
    # The resumed run can finish before the pipeline page is seen, so the page may already be on /review.
    page.wait_for_url(lambda u: f"#/runs/{rid}" in u)
    page.wait_for_url("**/review", timeout=90_000)
    page.wait_for_selector("section[aria-labelledby=h-rec] .cand")
    s.shot("resumed-review")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=list(VIEWPORTS))
    ap.add_argument("--out", type=Path, help="write screenshots here instead of design/screenshots/ (e.g. to verify)")
    args = ap.parse_args()
    global OUT
    if args.out:
        OUT = args.out.resolve()
    OUT.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        build(tmp / "template.db")
        from app.auth import create_user
        from app.db import Store
        st = Store(tmp / "template.db")
        create_user(st, EDITOR["username"], EDITOR["password"], "editor", EDITOR["name"])
        st.close()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for label, (w, h) in VIEWPORTS.items():
                if args.only and label != args.only:
                    continue
                for old in OUT.glob(f"{label}-*.png"):
                    old.unlink()
                print(f"{label} {w}x{h}")
                ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1,
                                          is_mobile=label == "mobile", has_touch=label == "mobile")
                s = Shooter(ctx.new_page(), label, w)
                with server(tmp, f"{label}-main") as base:
                    main_flow(s, base)
                with server(tmp, f"{label}-crash", RG_CRASH_BEFORE="rank_candidates") as base:
                    failed_flow(s, base)
                problems += s.problems
                ctx.close()
            browser.close()
    if problems:
        print("\nPROBLEMS:\n" + "\n".join(problems))
        return 1
    print("\nNo console errors, page errors or horizontal overflow.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
