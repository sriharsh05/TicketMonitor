#!/usr/bin/env python3
"""Avengers: Doomsday ticket monitor for INOX Prism Mall, Gachibowli, Hyderabad.

Checks BookMyShow and District, then emails a summary after every run.
Config lives in .env next to this file (see .env.example).
"""
from __future__ import annotations

import html
import logging
import os
import re
import base64
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from playwright.sync_api import Page, sync_playwright

import google_auth

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")

IST = ZoneInfo("Asia/Kolkata")
RELEASE_DATE = date(2026, 12, 17)
DAYS_TO_CHECK = int(os.getenv("DAYS_TO_CHECK", "7"))
CINEMA_PATTERN = re.compile(os.getenv("CINEMA_REGEX", r"prism"), re.I)  # matches "INOX: Prism Mall" / "INOX Prism Mall"

BMS_URL = (
    "https://in.bookmyshow.com/movies/hyderabad/avengers-doomsday/buytickets/"
    "ET00526306/{ymd}?etCodes=*&language=english&refEventCode=ET00526306"
)
DISTRICT_URL = "https://www.district.in/movies/avengers-doomsday-movie-tickets-in-hyderabad-MV176735"
DISTRICT_USER_URL = DISTRICT_URL + "?frmtid=Mm5dpqTqJz"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\s?[AP]M\b")


def sort_times(times) -> list[str]:
    return sorted(set(times), key=lambda t: datetime.strptime(t.replace(" ", ""), "%I:%M%p"))

LOG_DIR = BASE / "logs"
LOG_DIR.mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(LOG_DIR / "monitor.log"), logging.StreamHandler()],
)
log = logging.getLogger("monitor")


@dataclass
class SiteResult:
    site: str
    url: str
    available: bool = False
    booking_open_elsewhere: bool = False
    shows: dict[str, list[str]] = field(default_factory=dict)  # date -> showtimes at Prism
    other_cinema_count: int = 0
    notes: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def status(self) -> str:
        if self.error and not self.available:
            return "ERROR"
        if self.available:
            return "AVAILABLE"
        if self.booking_open_elsewhere:
            return "OPEN ELSEWHERE - NOT YET AT INOX PRISM"
        return "NOT OPEN"


def candidate_dates() -> list[date]:
    start = max(RELEASE_DATE, datetime.now(IST).date())
    return [start + timedelta(days=i) for i in range(DAYS_TO_CHECK)]


def scroll_to_bottom(page: Page, rounds: int = 15) -> None:
    for _ in range(rounds):
        page.mouse.wheel(0, 3000)
        page.wait_for_timeout(600)


# ---------------------------------------------------------------- BookMyShow
def check_bms(page: Page) -> SiteResult:
    res = SiteResult("BookMyShow", BMS_URL.format(ymd=RELEASE_DATE.strftime("%Y%m%d")))
    for d in candidate_dates():
        ymd = d.strftime("%Y%m%d")
        page.goto(BMS_URL.format(ymd=ymd), wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(5000)
        if ymd not in page.url:
            res.notes.append(f"{d:%d %b}: no listing (redirected)")
            continue
        # The listing is virtualized (only ~25 rows in the DOM at once), so harvest while scrolling.
        cinemas: dict[str, str] = {}
        stale = 0
        for _ in range(60):
            batch = page.evaluate(
                """() => {
                    const out = {};
                    for (const a of document.querySelectorAll('a[href*="/cinemas/"][href*="/buytickets/"]')) {
                        let box = a;
                        for (let i = 0; i < 8 && box.parentElement; i++) {
                            box = box.parentElement;
                            if (/\\d{1,2}:\\d{2}\\s?[AP]M/.test(box.innerText)) break;
                        }
                        out[a.getAttribute('href')] = box.innerText;
                    }
                    return out;
                }"""
            )
            before = len(cinemas)
            cinemas.update(batch)
            stale = stale + 1 if len(cinemas) == before else 0
            if stale >= 6:
                break
            page.mouse.wheel(0, 800)
            page.wait_for_timeout(400)
        if cinemas:
            res.booking_open_elsewhere = True
        res.other_cinema_count = max(res.other_cinema_count, len(cinemas))
        hit = {h: t for h, t in cinemas.items() if CINEMA_PATTERN.search(h) or CINEMA_PATTERN.search(t.split("\n")[0])}
        if hit:
            res.available = True
            times = sort_times((TIME_RE.findall(" ".join(hit.values()))))
            res.shows[f"{d:%a %d %b}"] = times or ["(listed - showtimes not parsed)"]
            res.url = BMS_URL.format(ymd=ymd)
        res.notes.append(f"{d:%d %b}: {len(cinemas)} cinemas listed, Prism {'FOUND' if hit else 'not listed'}")
    return res


# ------------------------------------------------------------------ District
def check_district(page: Page) -> SiteResult:
    res = SiteResult("District", DISTRICT_USER_URL)
    page.goto(DISTRICT_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(7000)
    # A "Choose preferred language" bottom sheet blocks clicks on first visit.
    sheet = page.locator('[class*="BottomSheet"][class*="container"]')
    if sheet.count() and sheet.first.is_visible():
        try:
            sheet.first.get_by_text("English", exact=False).first.click(timeout=5000)
            sheet.first.get_by_text("Proceed").click(timeout=5000)
        except Exception:
            page.keyboard.press("Escape")
        page.wait_for_timeout(2500)
    tabs = page.locator('[class*="DatesMobileV2"][class*="month"]').locator("xpath=..")
    date_tabs = []
    for i in range(tabs.count()):
        lbl = re.sub(r"\s+", " ", tabs.nth(i).inner_text()).strip()
        if re.fullmatch(r"\d{1,2} \w{3}", lbl):  # e.g. "18 Fri"; skips the month wrapper
            date_tabs.append((lbl, tabs.nth(i)))
    if not date_tabs:
        date_tabs = [("current view", None)]
    for label, tab in date_tabs:
        if tab is not None:
            tab.click(timeout=10000)
            page.wait_for_timeout(3500)
        scroll_to_bottom(page, rounds=8)
        sessions = page.locator('[class*="sessionsContainer"]')
        text = sessions.first.inner_text() if sessions.count() else ""
        if not text or "No show found" in text:
            res.notes.append(f"{label}: no shows")
            continue
        res.booking_open_elsewhere = True
        # Split into cinema blocks: a cinema line is followed by "x km away"
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        cinema_idx = [k - 1 for k, l in enumerate(lines) if re.search(r"km away$", l) and k > 0]
        res.other_cinema_count = max(res.other_cinema_count, len(cinema_idx))
        found = False
        for j, start in enumerate(cinema_idx):
            end = cinema_idx[j + 1] if j + 1 < len(cinema_idx) else len(lines)
            if CINEMA_PATTERN.search(lines[start]):
                found = True
                times = sort_times((TIME_RE.findall(" ".join(lines[start:end]))))
                res.shows[label] = times or ["(listed - showtimes not parsed)"]
        if not cinema_idx and CINEMA_PATTERN.search(text):  # layout fallback
            found = True
            res.shows[label] = sort_times((TIME_RE.findall(text))) or ["(listed)"]
        res.available |= found
        res.notes.append(f"{label}: {len(cinema_idx)} cinemas listed, Prism {'FOUND' if found else 'not listed'}")
    return res


# --------------------------------------------------------------------- Email
def build_email(results: list[SiteResult], run_at: datetime) -> EmailMessage:
    any_avail = any(r.available for r in results)
    where = ", ".join(r.site for r in results if r.available)
    subject = (f"🚨 TICKETS AVAILABLE ({where}) - Avengers: Doomsday @ INOX Prism"
               if any_avail else
               f"Avengers: Doomsday @ INOX Prism - not yet available ({run_at:%d %b %I:%M %p} IST)")

    rows_txt, rows_html = [], []
    for r in results:
        color = "#0a7d27" if r.available else ("#b00020" if r.status == "ERROR" else "#555")
        shows_html = "".join(f"<li><b>{html.escape(d)}</b>: {html.escape(', '.join(t))}</li>" for d, t in r.shows.items())
        notes_html = "".join(f"<li>{html.escape(n)}</li>" for n in r.notes)
        rows_html.append(f"""
        <div style="border:1px solid #ddd;border-left:6px solid {color};padding:12px;margin:12px 0">
          <h3 style="margin:0">{r.site}: <span style="color:{color}">{r.status}</span></h3>
          {'<p style="font-size:16px"><b>Shows at INOX Prism Mall:</b></p><ul>' + shows_html + '</ul>' if r.shows else ''}
          <p>Booking open at other Hyderabad cinemas: <b>{'Yes' if r.booking_open_elsewhere else 'No'}</b>
             (max {r.other_cinema_count} cinemas on a date)</p>
          {f'<p style="color:#b00020">Error: {html.escape(r.error)}</p>' if r.error else ''}
          <details><summary>Per-date details</summary><ul>{notes_html}</ul></details>
          <p><a href="{html.escape(r.url)}">Open {r.site}</a></p>
        </div>""")
        rows_txt.append(
            f"{r.site}: {r.status}\n"
            + "".join(f"  {d}: {', '.join(t)}\n" for d, t in r.shows.items())
            + f"  Open elsewhere: {r.booking_open_elsewhere}\n"
            + (f"  Error: {r.error}\n" if r.error else "")
            + "".join(f"  - {n}\n" for n in r.notes)
            + f"  {r.url}\n"
        )

    banner = (f"""<div style="background:#0a7d27;color:#fff;padding:18px;font-size:22px;font-weight:bold;text-align:center">
               🎟️ TICKETS ARE AVAILABLE AT INOX PRISM MALL on {html.escape(where)} - BOOK NOW!</div>"""
              if any_avail else
              """<div style="background:#eee;padding:12px;font-size:16px">No tickets at INOX Prism Mall yet. Next check at the next scheduled run.</div>""")

    msg = EmailMessage()
    msg["Subject"] = subject
    to = os.getenv("GMAIL_TO", "")
    msg["To"] = to
    msg["From"] = to
    if any_avail:
        msg["X-Priority"] = "1"
        msg["Importance"] = "High"
    msg.set_content(f"Run at {run_at:%Y-%m-%d %I:%M %p} IST\n\n" + "\n".join(rows_txt))
    msg.add_alternative(f"""<html><body style="font-family:Arial,sans-serif;max-width:700px">
        {banner}
        <h2>Avengers: Doomsday - INOX Prism Mall, Gachibowli, Hyderabad</h2>
        <p>Checked at {run_at:%A %d %b %Y, %I:%M %p} IST</p>
        {''.join(rows_html)}
        </body></html>""", subtype="html")
    return msg


def send_email(msg: EmailMessage) -> None:
    """Send via Gmail API (same OAuth token.json flow as the Market Analysis project)."""
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    sent = google_auth.service("gmail", "v1").users().messages().send(
        userId="me", body={"raw": raw}).execute()
    log.info("sent to %s (id %s)", msg["To"], sent["id"])


def main() -> int:
    run_at = datetime.now(IST)
    force = "--force" in sys.argv
    if run_at.weekday() >= 5 and not force:
        log.info("Weekend - skipping (use --force to override)")
        return 0
    dry = "--dry-run" in sys.argv
    if not dry and not os.getenv("GMAIL_TO"):
        log.error("Set GMAIL_TO=<your address> in .env")
        return 1

    results: list[SiteResult] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(user_agent=UA, locale="en-IN", timezone_id="Asia/Kolkata",
                                  viewport={"width": 1366, "height": 900})
        for name, fn, url in (("BookMyShow", check_bms, BMS_URL.format(ymd=RELEASE_DATE.strftime("%Y%m%d"))),
                              ("District", check_district, DISTRICT_USER_URL)):
            page = ctx.new_page()
            try:
                res = fn(page)
            except Exception as e:  # keep going so the email still goes out
                log.exception("%s check failed", name)
                res = SiteResult(name, url, error=f"{type(e).__name__}: {e}"[:500])
                try:
                    page.screenshot(path=str(LOG_DIR / f"{name.lower()}_error.png"))
                except Exception:
                    pass
            finally:
                page.close()
            log.info("%s -> %s %s", name, res.status, res.shows)
            results.append(res)
        browser.close()

    msg = build_email(results, run_at)
    if dry:
        print(msg.get_body(("plain",)).get_content())
        return 0
    send_email(msg)
    log.info("Email sent: %s", msg["Subject"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
