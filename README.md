# Avengers: Doomsday ticket monitor — INOX Prism Mall, Gachibowli

Checks BookMyShow and District with headless Chromium (Playwright) and emails results after every run.
Schedule (launchd, Mon–Fri): 10:30, 13:30, 17:00 IST.

## Setup
1. Email goes through the Gmail API, the same way as the Market Analysis project. `credentials.json` and `token.json` were copied from there.
   `GMAIL_TO` in `.env` is the recipient (and sender). If the token ever expires (`invalid_grant`), run `.venv/bin/python google_auth.py`.
2. Test: `./.venv/bin/python monitor.py --force` (sends a real email).
   `--dry-run` prints instead of emailing; `--force` runs on weekends too.

## How detection works
- **BookMyShow**: loads the listing for each date from 17 Dec (or today) for `DAYS_TO_CHECK` days,
  scrolls through the virtualized cinema list, looks for a cinema matching `prism`.
- **District**: dismisses the language popup, clicks every date tab, looks for a cinema block matching `prism`.
- Status per site: `AVAILABLE` (shows at Prism, with showtimes), `OPEN ELSEWHERE - NOT YET AT INOX PRISM`,
  `NOT OPEN`, or `ERROR` (an email is still sent, with the error message and a screenshot saved in `logs/`).
- `CINEMA_REGEX=irrum ./.venv/bin/python monitor.py --dry-run --force` sanity-checks detection against a cinema that already has shows.

## Schedule management
    launchctl bootout gui/$(id -u)/com.ticketmonitor.avengers                                   # stop
    launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.ticketmonitor.avengers.plist    # start
    launchctl kickstart gui/$(id -u)/com.ticketmonitor.avengers                                 # run now
Logs: `logs/monitor.log`, `logs/launchd.out`, `logs/launchd.err`.
launchd runs `.venv/bin/python monitor.py` directly; a shell-script wrapper is blocked by macOS privacy protection on ~/Desktop.
The Mac must be on: a run missed during sleep fires at wake; runs while it's powered off are skipped.
