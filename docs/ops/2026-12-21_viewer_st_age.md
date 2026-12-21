# Viewer: ST age for the HUD on Dell .100 — results before approval (21 Dec 2026)

> **Status: developed and tested only. Not installed.** The running Viewer was not stopped,
> restarted or changed. Capture, COM ports, firmware, Scheduled Tasks, accounts, SSH, the
> firewall and every other service were not touched. Tests used simulated data and a
> controlled clock only; no real lift log was read for testing. Waiting for the owner's
> approval before installing.

Branch: `feat/viewer-st-age` (worktree `D:\WhizdomLift-wt\viewer-st-age`).

## 1. The Viewer running today (read-only inspection, 21 Dec 2026 17:10)

| Item | Found |
|---|---|
| Listening on | `127.0.0.1:8765` (local only) |
| Process | `python.exe` pid 7544, started 15 Dec 2026 13:44. Its parent is the Task Scheduler service, so the command line is hidden (CLAUDE.md §6.19). No task visible to this account has `lift_view` in its action. |
| Files served | `C:\Users\Administrator\AppData\Local\Temp\claude\s\515752199726\scratchpad\lift_view\`. The page served at `/` has the same SHA-256 as `board.html` there. |
| `lift_view.py` (running) | `6eb9195fe5292becd657b98c5f62edc983642a7057ba99c7af17d070f9859926` |
| `board.html` (running) | `e723d61cc95136b9b7e9df14cd13f453bbe1768c7071163ea6371d6cd3381abd` |
| Status reader | `lift_now.status(quick=True)` from `D:\WhizdomLift`, repo `main` `e1fb97c` (`lift_now.py`, `lift_decode.py` at `7517e1f`) |
| `GET /api/now` today | Top level: `now`, `took_s`, `read`, `lifts`. Per lift: `lift` (a string, e.g. `"1"`), `as_of`, `code`, `floor`, `live`, `stops`, `verdict`, … No ST field. |

Both files were copied unchanged into the branch as the baseline (`b7c9b01`). The next commit
is the diff.

> ⚠️ **The running process may not be exactly this file.**
> - The live `/api/now` sends `"lift": "1"` (a string). The scratchpad `lift_view.py` with the
>   current `lift_now.py` (which sets `out["lift"] = n`, since `9280c99`) produces `1` (an
>   integer). That is true for both the simulated logs and a read-only call of
>   `lift_now.status(1, quick=True)` on this machine.
> - Everything else matches the scratchpad file: the HTTP server header, the key order, the
>   `/index.html` page and the 404 for other paths.
> - Its source cannot be read from this account: the process path and modules are not
>   readable, and `C:\Windows\Temp` is denied. No other `.py` file serving `/api/now` or port
>   8765 was found where this account can look.
> - ⇒ **Before installing, the owner (or whoever started it on 15 Dec) must confirm which
>   file the running Viewer is.** Installing over the scratchpad copy as it is would turn
>   `"lift"` from `"1"` into `1` for the HUD, which would break "keep existing values". This
>   branch does not change the type, because the real code is unknown.

## 2. What changed (only the Viewer)

| File | Change |
|---|---|
| `viewer/lift_view.py` | The clock is read **once** per report. `now` (local, `YYYY-MM-DD HH:mm:ss`, unchanged) and the new top-level `st_sampled_at` (UTC, `YYYY-MM-DDTHH:mm:ss.sssZ`) are the same instant. Each lift gets `last_valid_st_at`, `last_valid_st_age_s` and `st_freshness`. All existing fields and values are unchanged, and lifts are still 1, 2, 3, 5. A cached body is returned whole. `LIFT_VIEW_ROOT` / `LIFT_VIEW_CODE` (default `D:/WhizdomLift`) let the tests point it at simulated logs. |
| `viewer/st_age.py` | **New.** Finds the newest valid ST row in each log, dates it and proves its lift (§3). Read-only. |
| `viewer/board.html` | **Unchanged** (same SHA-256 as the one running). |
| `viewer/.gitattributes` | `* -text`, so checkout gives the same bytes and SHA-256 checks hold. |
| `tests/test_viewer_st.py` | **New.** 61 checks on simulated logs. |

New SHA-256 (as committed):

| File | SHA-256 |
|---|---|
| `viewer/lift_view.py` | `e4790eba75b7979f861fbe64aa4f105e627fa2e5f8779f18734a8d843e688dc0` |
| `viewer/st_age.py` | `5c591067419c2e89295bd7645198405c46d10706daa937757d09c87590f4a007` |
| `viewer/board.html` | `e723d61cc95136b9b7e9df14cd13f453bbe1768c7071163ea6371d6cd3381abd` (unchanged) |

## 3. How the ST time is proven

`log_lift.py` writes each received ST that passes its checks as a data row:
`HH:MM:SS.mmm  <board_ms>  <13 hex>  <closed pins>` (`log_lift.py:962-964`, after
`:872-889`). The row has no "ST " prefix and no date. For each lift the Viewer takes:

1. **A valid row.** The line must be complete (end in a newline; a row still being written
   does not count), `board_ms` must fit in uint32, the mask must be exactly 13 hex digits,
   and the pin list must equal what the mask says. Beacons (`--- FW ... LIFT=n ---`) and
   other markers are never rows.
2. **The current session.** It must come after the newest `===== capture started ... lift=n`.
   A header for another lift → UNKNOWN.
3. **A proven lift.** The nearest beacon before the row in the session must be `LIFT=n`, with
   no `link lost`, `rebound`, `searching`, `busy` or `wrong board` between them. Nothing
   after the row may announce another lift (another beacon, or `wrong board`) before a
   `LIFT=n` beacon does.
4. **A proven date.**
   - The file's mtime dates the last line (the logger is line-buffered).
   - Each earlier line is dated from the line after it. A step back of more than 12 h is
     midnight.
   - These make the date unprovable, and the answer is UNKNOWN rather than a guess:
     - any other step back (the PC clock was set back);
     - a gap of more than 12 h between two lines;
     - an mtime that does not match the last line (the file was changed by something else);
     - a header later than its first line.
   - A row **newer** than a clock step is dated again, so UNKNOWN lasts until the next row
     (≤ 60 s).
5. **Not from the future.** Only rows at or before `st_sampled_at` count.

Age = whole milliseconds of (`st_sampled_at` − `last_valid_st_at`) ÷ 1000, never rounded
before the decision. `VALID` if 0 ≤ age < 90 000 ms, `STALE` from 90 000 ms.

Beacons, heartbeats, `now`, `as_of`, `last_line`, `last_heard`, HTTP time and the file's
mtime never restart the age. A repeated ST with the same value does, because it is a new row.
Re-reading the same rows, a new request or a restarted Viewer gives the same time.

The link check (`hearing`, `last_heard`, `verdict`) is untouched and separate from the ST age.

Why UNKNOWN is not in the JSON: only the three agreed fields are added. The Viewer prints the
reason to its console, once per change.

**Cost.**
- Per log, the result is cached by size, mtime, file id and a hash of the last 4 KB.
- When the log only grew and the new lines hold no row, no session line and nothing against
  the lift's identity, the earlier answer stands without re-reading the file.
- Measured on a simulated 16 MB log of `link lost` lines (a board silent for 7 days): first
  read 1.9 s, then 0.016 s per append. A live lift reads 64 KB.

## 4. Test results (actual run)

```
PYTHONNOUSERSITE=1 python tests/test_viewer_st.py
...
PASS, 0 failure(s)        <- 61 checks
```

The 61 checks cover:
- **The prompt's example:** 89.999 VALID, 90.000 STALE, UNKNOWN/null, 0.000 VALID, and JSON
  null rather than 0.
- **89.999 → 90.000 with only beacons after the row:** STALE, same time.
- **ST rows:** a repeated ST with the same value counts. Re-reading, a restarted Viewer and a
  later request only age the same row.
- **Cache:** a cached body is identical; a new instant after expiry; the clock is read once
  per report.
- **Malformed rows:** 12-digit mask, non-hex, board_ms > uint32 (and uint32 max accepted),
  pins not matching the mask, `ST ` prefix, a bare `FW` line, hour 24. Also a half-written
  row, an empty log and no log.
- **Time:** a PC clock step back (UNKNOWN, then dated again by the next row); rows after the
  sample; all rows in the future; a file touched later; midnight (both directions); a 23 h
  gap.
- **Sessions and identity:** a new session with no row yet; a header for another lift; a board
  restart (still counts); a lost link without and with a new beacon; a rebind; a beacon for
  another lift after the row; the nearest beacon before the row being another lift's.
- **Lifts kept apart:** each lift is judged on its own log, and changing one moves only that
  lift.
- **Re-reading:** appended beacons/link lost (no re-read), an appended row, an appended beacon
  for another lift, and a rewrite with the same size and mtime.
- **The existing app:**
  - `GET /api/now` through the real handler (no socket opened): 200 with JSON.
  - **Every old field has the same value as the running Viewer** on the same logs and clock
    (it runs the baseline from git).
  - The only new keys are `st_sampled_at` and the three per-lift fields.
  - `board.html` is byte-identical and reads none of the new fields.

**Mutation check:**
- 19 targeted single changes to the new code: off-by-one at 90 s, rounding first, allowing
  future rows, dropping each identity, date and format check, a cache keyed on size/mtime
  only, a second clock read, and others.
- All are caught by the suite. The two that first survived (another lift's beacon before the
  row; reading the clock twice) led to two new checks, and both are caught now.

## 5. Simulated JSON

The full response from simulated logs is in `docs/ops/2026-12-21_viewer_st_age_sample.json`.
These are the relevant fields from it (no real lift data):

```json
{
 "now": "2026-12-21 16:00:00",
 "st_sampled_at": "2026-12-21T09:00:00.500Z",
 "lifts": [
  {"lift": "1", "last_valid_st_at": "2026-12-21T08:58:30.501Z", "last_valid_st_age_s": 89.999, "st_freshness": "VALID"},
  {"lift": "2", "last_valid_st_at": "2026-12-21T08:58:30.500Z", "last_valid_st_age_s": 90.0,   "st_freshness": "STALE"},
  {"lift": "3", "last_valid_st_at": null,                       "last_valid_st_age_s": null,   "st_freshness": "UNKNOWN"},
  {"lift": "5", "last_valid_st_at": "2026-12-21T09:00:00.000Z", "last_valid_st_age_s": 0.5,    "st_freshness": "VALID"}
 ]
}
```

Here `lift` is an integer, because that is what this code and the current `lift_now.py`
give. The running Viewer sends a string (see the warning in §1). JSON writes 90.000 as
`90.0`; the value is the same number.

## 6. Limits found

0. **The running Viewer's source is not confirmed** (§1): the live `"lift"` is a string, but
   this code gives an integer. Install only after the real file is known.
1. **The Dell cannot reach this endpoint as it runs today.** The Viewer listens on
   `127.0.0.1` only. Opening it to the LAN would be a new port, which this round forbids.
   How the HUD on .100 reads `/api/now` needs a decision: a proxy or tunnel, or listening on
   `192.168.1.99` with a firewall rule for .100 only.
2. **How the running Viewer was started is unknown.** Task Scheduler started it with a hidden
   command line, and no visible task matches. Installing needs the owner to say, or to restart
   it, the same way.
3. **The receive time is when the logger wrote the row**, not when the byte reached the PC.
   Normally these are milliseconds apart. Under heavy load rows were once written 3-8.5 s late
   (CLAUDE.md §6.22).
4. **Timing gaps:**
   - After the PC clock is set back, a lift shows UNKNOWN until its next row (≤ 60 s).
   - A silence of more than 12 h between two lines cannot be dated (UNKNOWN).
   - A clock set *forward* is not detected: the row's time is what the PC clock said then.
5. **Time zone:** taken from the Gateway when the Viewer starts (UTC+7, no DST in Thailand).
   A change of time zone needs a Viewer restart.
6. **First read after start:** a log whose newest row is far back takes up to ~2 s once (16 MB
   cap). Beyond 16 MB with no row and no proof → UNKNOWN.
7. **Boards without identity:** a board built without `LIFT_ID` (`LIFT=0`) is never proven →
   UNKNOWN. All four boards send `LIFT=n` today.

## 7. Install plan (only after the owner approves; Viewer only)

1. Pick a minute outside the watchdog windows (:01-04, :16-19, :31-34, :46-49).
2. Back up the running files (`lift_view.py`, `board.html`) next to them as `*.bak-20261221`
   and check their SHA-256 against §1.
3. Copy `viewer/lift_view.py` and `viewer/st_age.py` from the branch into the Viewer's folder.
   `board.html` stays.
4. Check the copies against the SHA-256 values in §2.
5. Restart **only** the Viewer process (pid 7544), the way it was started (limit 2).
6. Check:
   - `curl http://127.0.0.1:8765/api/now` gives `st_sampled_at`, and the three fields for lifts
     1, 2, 3, 5;
   - every old field is still there;
   - `capture_status.py` still reports ALL CAPTURING.

## 8. Rollback

1. Stop the Viewer process.
2. Copy `lift_view.py.bak-20261221` back over `lift_view.py`, and delete `st_age.py`.
   (`board.html` was not changed.)
3. Check:
   ```powershell
   Get-FileHash lift_view.py -Algorithm SHA256   # must be 6EB9195F...F9859926
   Get-FileHash board.html -Algorithm SHA256     # must be E723D61C...6381ABD
   ```
4. Start the Viewer the original way and check that `/api/now` has no `st_` fields.

Capture is not involved in either direction.
