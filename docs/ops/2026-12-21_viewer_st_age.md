# Viewer: ST age for the HUD on Dell .100 — round 2 (21 Dec 2026)

> **Status: developed and tested in a separate checkout only. Not installed, not merged.**
> The running Viewer, Capture, `log_lift.py`, COM ports, firmware, SSH, the firewall, Scheduled
> Tasks, accounts and security policy were not stopped, restarted, run or changed. Tests used
> simulated logs and a simulated clock only. Operational details (process IDs, local and release
> paths, raw probe output) are in a local report outside Git, not here.
> **Waiting for the owner's approval before installing, or restarting only the Viewer.**

Branch `feat/viewer-st-age`. Round 1 ended at `194c3bb`; the Dell reviewed it and did not approve.
Round 2 starts at `fd32357`.

## 0. Corrections to round 1

Round 1 made two claims that were wrong. Both are withdrawn:

| Round 1 said | What is true |
|---|---|
| The running Viewer serves files from a temporary working folder. | Not verified, and the evidence says otherwise. The listener belongs to a Python process started by the Task Scheduler service in Session 0. That matches the Dell's record: a release folder run by a LOCAL SERVICE task. The release ID is the first 12 hex digits of the SHA-256 of the baseline `lift_view.py` (`6eb9195fe529…`), so that file is very likely the release's `lift_view.py`. This account cannot read the task or the release folder, so the owner must confirm (§1). |
| The live `/api/now` sends `lift` as a string (`"1"`). | **Wrong.** The raw JSON has `"lift": 1`, a JSON number. Round 1 printed a list of `repr()` strings and misread it. |

## 1. Real system — read-only checks (kept apart from the simulated results)

| Check | Result |
|---|---|
| Listener | `127.0.0.1:8765` only. Its owner is a `python.exe` that the Task Scheduler service started in Session 0. Not opened to the LAN. |
| Scheduled Task, principal, action, working directory | **Not readable from this account** (task hidden, `schtasks` access denied). |
| Release folder, manifest SHA-256, the 34 files, launcher imports, ACLs | **Not readable from this account** (access denied on list, ACL and hash). |
| Process owner | **Not readable** (`GetOwner` access denied). |
| Type of `lift` in the live `/api/now` | **JSON number** for 1, 2, 3, 5. This used the Dell's read-only loopback GET (`python -I -B -`); only the type, the ID and whether the time fields exist were printed. |
| Time fields in the live `/api/now` | Absent: no `st_sampled_at` and no per-lift ST keys. This is expected; the change is not installed. |

**What the owner needs to run** (elevated, read-only, writes one report outside Git):
`scripts/inspect_viewer_release.ps1 -TaskName … -ReleaseRoot … -ReleaseId … -ManifestSha256 … -Port 8765 -OutDir …`
(the exact command line is in the local report). It reports:
- the task's action, working directory, principal, triggers, last run and running instance PID;
- the listener's PID and its parent chain;
- the manifest SHA-256 against the expected value;
- the SHA-256 of every release file against the manifest's list;
- the launcher's import and path lines;
- the ACLs a rollback must restore.

It uses only `Get-*`, `Export-ScheduledTask`, `Get-FileHash`, `Get-Acl` and the Task Scheduler COM
`GetRunningTasks`.

## 2. The fields (contract)

Top level:
- `now`: Thai local time, as before;
- `st_sampled_at`: the same instant in UTC with milliseconds (`YYYY-MM-DDTHH:mm:ss.sssZ`). The clock is read once per report.

Per lift (1, 2, 3, 5; lift 4 stays off; `lift` stays a JSON number):

| Field | Meaning |
|---|---|
| `last_valid_st_at` | UTC time, with milliseconds, at which `log_lift.py` **stamped a validated ST row** for this lift. |
| `last_valid_st_age_s` | `st_sampled_at` − `last_valid_st_at` in whole milliseconds ÷ 1000. |
| `st_freshness` | `VALID` if the age is under 90 s, `STALE` from 90 s. `UNKNOWN` (both values above `null`) when the time cannot be proven. |

> ⚠️ This is **when the logger wrote a validated row**. It does not certify the car's physical
> position. The row says what the contacts read when the logger received it. It does not show
> whether the car is still there, or whether the floor decode is right (§3.4 of CLAUDE.md is
> separate).

## 3. Round 2 fixes (Dell findings 1–6)

| # | Finding at `194c3bb` | Fix |
|---|---|---|
| 1 | Midnight re-dating: changing only the mtime, or adding a beacon the next day, turned a 1-day-old ST (correctly STALE 86405) into `VALID 5`. | Lines are dated **forward from the session header**, the only line with a full date. A step back of more than 12 h is the next day. A step back under 10 min across midnight is the clock set back a little. Any other step back is the clock set back (same day). The mtime **never dates a row**: it is only a check that the newest line, dated this way, agrees with the file (−2 s … +120 s). Disagreement → `UNKNOWN`. A stop line whose time disagrees with its lines → `UNKNOWN`. |
| 2 | Cache reuse: after a beacon with an earlier time was appended, the running Tracker said `VALID 50` while a new one said `UNKNOWN`. | One forward state machine, fed the same lines whether it reads all at once or by appends. Only appended bytes are read, and only if the 4 KB before the old end is unchanged and the file is the same file. Otherwise it starts again from the header. Tests compare a running Tracker, a new Tracker and a fresh parse after a backwards beacon, a 13 h silence and a new session. |
| 3 | Header proof: a `lift=2` header in lift 1's log was missed when it was more than 64 KiB back (→ `VALID`). | The newest header is searched within 64 MiB, in chunks clamped to that budget. A header for another lift → `UNKNOWN`. No header within the budget → `UNKNOWN`. The search is done once, then only appends are read. |
| 4 | Setting the system clock back 120 s held the 2 s cache for ~122 s. | Both cache layers (the report and the per-lift cache) age on `time.monotonic()`. A wall-clock jump of more than 2 s against the monotonic clock is detected separately and drops both caches. Tested with a simulated clock; the machine's time was not touched. |
| 5 | `board.html` hash: a fresh checkout failed 60/61. | Git stored LF (`8b8289ff…`) while the served file is CRLF (`e723d61c…`). The blob is now stored with the real bytes (`viewer/.gitattributes` `* -text`, renormalized). The test checks **both** the file on disk and the `HEAD` blob. A baseline that cannot be read now fails the test instead of being skipped. |
| 6 | Four lifts at once, large first read. | A background thread does the first read in 256 KiB steps and pauses while a report is built. Until a lift's log is read, it is `UNKNOWN` ("the log is still being read"). The answer never waits for a large log. |

Also changed:
- `st_age.py` is loaded by file path from the Viewer's own folder, so `sys.path` and the import order of `lift_now` / `lift_decode` are exactly as in the baseline;
- the type of `lift` is checked directly (the old test converted it with `str()` before comparing).

## 4. How a row is accepted

1. **A valid row.** A complete line; `board_ms` fits in uint32; the mask is 13 hex digits; the pin
   list equals the mask. Beacons and markers are never rows.
2. **Current session for this lift.** It comes after the newest `capture started … lift=n`, found
   within the budget.
3. **Proven identity.** A `LIFT=n` beacon came after the last break, with nothing since saying the
   board might be another. Breaks are `link lost`, `rebound`, `searching`, `busy`, `wrong board`
   and the stop line. When another lift's beacon or `wrong board` comes, rows since the last
   `LIFT=n` beacon are dropped.
4. **A proven date** (§3 row 1), and the mtime agrees with the newest line.
5. **Not after `st_sampled_at`.**

Beacons, heartbeats, `now`, `as_of`, HTTP time and the mtime never make an old row new.

## 5. Tests — before and after

`tests/test_viewer_st.py` (65 checks) and `tests/test_viewer_st_r2.py` (Dell cases 1–6, 26
checks), with Python 3.12.5 like the release.

| Suite | `194c3bb` (before) | `fd32357`+ (after) |
|---|---|---|
| `test_viewer_st_r2.py` | **FAIL, 14**: 1a (mtime moved → VALID 5) ×3, 1b (next-day beacon → VALID 5) ×2, 2 (cache ≠ fresh reader) ×2, 3 (`lift=2` header 86 KiB back → VALID; row after a stop line taken) ×2, 4 (clock set back: cache held) ×3, 6 (the ST part adds 4.8 s to the first answer, 2 s later) ×2 | **PASS 26/26** |
| `test_viewer_st.py` | (round-1 suite at `194c3bb`: 60/61 in a fresh checkout — the `board.html` blob) | **PASS 65/65** in the worktree and in a fresh clone |

**Mutation check.** 16 single changes to the new code. All 16 are caught:
- the mtime check, the next-day step and the small step back across midnight;
- the header budget, another lift's header, and cache reuse without the prefix hash;
- the proof cleared on a break and on a stop line, the stop-time check, and pending rows on another lift's beacon;
- rows without proof, the 90 s boundary and future rows;
- the report cache on the wall clock, clock-jump detection, and `lift` as a string.

Five of them were missed at first, and each led to a new test.

## 6. Four lifts, large logs, the Dell's 4.55 s budget

Simulated session logs of 13 MB (lifts 1, 2, 5) and 20 MB (lift 3), close to today's real
sessions. They cover 11 days of parked spells and single-step trips, crossing midnight. The
Viewer was started through an isolated launcher (`python -I -B`, ephemeral loopback port) and
read with a simulated receiver.

| Viewer on the same simulated logs | First answer | Later answers |
|---|---|---|
| Baseline `b7c9b01` (no ST) | 8.25–8.50 s | 8.0–8.3 s (one run 10.1 s) |
| This branch | 7.88–8.09 s (all four `UNKNOWN` while being read) | 7.8–8.1 s (all four `VALID` once read) |
| `194c3bb` (round 1) | 13.0 s | 8.2–12.2 s |

⚠️ **Both are over the Dell's 4.55 s budget on these simulated logs.**
- The time is the existing `lift_now.status()` work on long sessions, which the baseline Viewer does too.
- The ST part adds nothing measurable.
- Reported as asked, without changing any timeout or the real system.
- Whether the live Viewer is this slow on the real logs was not measured, because that would mean timing the live service.

## 7. Limits

1. A silence of a whole day **between two lines**, with no midnight-sized step, cannot be seen.
   The mtime check catches it only when it is the newest gap.
2. The time is when the logger wrote the row. Under heavy load rows were once written 3–8.5 s late
   (CLAUDE.md §6.22).
3. A clock set forward is not detected inside the log; the row keeps the time the PC clock said.
4. Time zone is read when the Viewer starts (UTC+7, no DST).
5. The header must be within 64 MiB of the end. Today's sessions are 12–20 MB.
6. A board without `LIFT=n` is never proven → `UNKNOWN`. All four boards send it today.
7. The real `run_viewer.py` could not be read. The tests use a stand-in launcher that loads
   `lift_view.py` by path. `st_age.py` must sit **next to** `lift_view.py`.

## 8. Install plan (next round, only after the owner approves; Viewer only)

The release is a folder `<release-root>\<release-id>\`. It holds `run_viewer.py` and copies of the
modules, has a manifest `release-<release-id>.json` with SHA-256 values, and is run by a LOCAL
SERVICE Scheduled Task. The exact names are in the local report.

1. The owner runs `inspect_viewer_release.ps1` elevated. Go on only if:
   - the manifest SHA-256 matches and all files match the manifest;
   - the release's `lift_view.py` is `6eb9195f…f9859926`;
   - the launcher loads `lift_view.py` from its own folder.
   Save the ACL (SDDL) output.
2. Build a **new** release folder next to the old one. Do not edit the old one:
   - copy the old release folder;
   - replace `lift_view.py` and add `st_age.py` from this branch;
   - keep `board.html`.
   Release ID = first 12 hex of the new `lift_view.py` SHA-256 (`bdc2a7cfc710`). Write its
   manifest in the same format, and give the folder and files **the same ACLs as the old ones**.
3. Check every SHA-256 against the new manifest.
4. Choose a minute outside the watchdog windows (:01-04, :16-19, :31-34, :46-49).
5. Point the Viewer task's action at the new launcher. This is a task change and needs the owner's explicit approval.
6. End **only** the Viewer's running instance. Find it at that moment from the task's running instance and the listener's owner; never use a fixed PID. Let the task start it again.
7. Check:
   - `GET /api/now` on loopback gives 200, and `lift` is still a number;
   - `st_sampled_at` is there, and the three fields are there for 1, 2, 3, 5;
   - every old field is still there;
   - `capture_status.py` still says ALL CAPTURING;
   - the Dell's receiver accepts it.

## 9. Rollback

1. Point the task's action back at the old release's launcher. The old folder was never changed.
2. End only the Viewer's running instance (found at that moment) and let the task start it.
3. Check:
   - the old manifest SHA-256 and the old files' hashes still match;
   - `/api/now` has no `st_` fields;
   - the ACLs equal the saved SDDL.
4. The new release folder can stay for later, or be removed with the owner's OK.

Capture is not touched in either direction.

## 10. SHA-256 (this branch)

| File | SHA-256 |
|---|---|
| `viewer/lift_view.py` | `bdc2a7cfc7104593c713f57e2ac327f6ede6da73173648cbfc62a480fdcf7e6a` |
| `viewer/st_age.py` | `4812cee3d682c0766ff845a3c816f392a6ca99ba4459c844e9735aaba5f81dce` |
| `viewer/board.html` (Git blob = file on disk, CRLF) | `e723d61cc95136b9b7e9df14cd13f453bbe1768c7071163ea6371d6cd3381abd` |
| baseline `lift_view.py` (`b7c9b01`) | `6eb9195fe5292becd657b98c5f62edc983642a7057ba99c7af17d070f9859926` |
| `board.html` as stored at `194c3bb` (LF, wrong) | `8b8289fffaaa9093be7d001736651de733e3675bac37fbda0a888b4556cd6a31` |

The full simulated response is in `docs/ops/2026-12-21_viewer_st_age_sample.json`:

```json
{"now": "2026-12-21 16:00:00", "st_sampled_at": "2026-12-21T09:00:00.500Z",
 "lifts": [
  {"lift": 1, "last_valid_st_at": "2026-12-21T08:58:30.501Z", "last_valid_st_age_s": 89.999, "st_freshness": "VALID"},
  {"lift": 2, "last_valid_st_at": "2026-12-21T08:58:30.500Z", "last_valid_st_age_s": 90.0,   "st_freshness": "STALE"},
  {"lift": 3, "last_valid_st_at": null,                       "last_valid_st_age_s": null,   "st_freshness": "UNKNOWN"},
  {"lift": 5, "last_valid_st_at": "2026-12-21T09:00:00.000Z", "last_valid_st_age_s": 0.5,    "st_freshness": "VALID"}]}
```

(Only the relevant keys are shown here; `lift` is a JSON number, as in the full file and the live Viewer.)
