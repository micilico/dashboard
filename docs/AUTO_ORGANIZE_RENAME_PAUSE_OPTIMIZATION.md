# Auto-organize rename and pause latency

Local, fake-only optimisation. No real qBittorrent, rclone or VPS service was contacted.

## Diagnostic from existing metrics

On the VPS example (pause 1.45 s, rename 6.18 s, move 42 ms), the move is not the bottleneck. The code already splits rename time into:

| Metric | Meaning | Real or attributed |
| --- | --- | --- |
| `pausePostSeconds` | POST `/torrents/pause` duration | Real upstream time |
| `pauseWaitSeconds` | POST return to first fresh `torrents` read reporting a paused state, including scheduled sleeps | Real elapsed, mostly our polling cadence when qBittorrent settles quickly |
| `renameMetrics.postSeconds` | Sum of `renameFile`/`renameFolder` POST durations | Real upstream time |
| `renameMetrics.waitSeconds` | Per rename: post-POST `files()` prefetch through confirmation read, including sleeps | Real elapsed; dominated by scheduled confirmation sleeps when many polls are needed |
| `renameMetrics.sleepSeconds` | Sum of scheduled confirmation sleeps only | Attributed waiting imposed by this code, not upstream work |
| `renameMetrics.filesCalls` / `extraPolls` | Manifest reads and sleeps before confirmation | Call counts used to separate upstream latency from cadence |
| `pausedDurationSeconds` | Confirmed pause to confirmed forced resume | Workflow pause window, not the pause POST itself |

Reading the VPS numbers through this split: a 1.45 s pause phase with a fast POST necessarily spent most of its time in `pauseWaitSeconds` scheduled sleeps plus full-list reads. A 6.18 s rename phase likewise cannot be inferred to be POST time without `postSeconds`; when `sleepSeconds` is a large share, the confirmation cadence (0.1, 0.2, 0.4, 0.75, 1.0, 2.0 capped at 0.5 s by callers) is the controllable part.

## Change made

Only the confirmation cadence for pause settling and rename metadata catch-up changed. `_fast_confirmation_delay` now uses (0.02, 0.05, 0.1, 0.2, 0.35, 0.5) seconds, still capped by the caller ceiling of 0.5 s. Generic adaptive polling elsewhere is unchanged.

No confirmation was removed or weakened:

- pause is still confirmed from a fresh forced torrent read before any mutation;
- every rename is still confirmed from a post-POST `files()` read before chaining or `setLocation`;
- timeouts still raise the same 409 errors and roll back;
- staged collision handling, revalidation and forced-resume confirmation are untouched.

A manifest-reuse variant was evaluated and rejected: seeding a wait with the pre-POST payload cannot confirm the new path, so it adds a poll instead of removing one. Confirmation still requires a post-POST read.

## Reproducible fake measurements

Scripts and outputs are kept outside the repo during development; the regression tests are in `torrent-panel/tests/test_rename_pause_optimization.py`.

Scheduled sleep totals for one rename confirmation (fake manifests, no upstream delay):

| Metadata lag (extra polls) | Before | After |
| --- | ---: | ---: |
| 1 | 0.100 s | 0.020 s |
| 3 | 0.700 s | 0.170 s |
| 6 | 2.200 s | 1.220 s |

Pause settling wall time in the same fake harness (full-list reads are instant in the fake):

| Reads before paused state | Before | After |
| --- | ---: | ---: |
| 2 | 0.100 s | 0.021 s |
| 3 | 0.313 s | 0.072 s |
| 5 | 1.205 s | 0.376 s |

With fixed fake upstream delays (files 120 ms, rename POST 350 ms, pause POST 200 ms, full list 550 ms), total `apply_organization_plan` wall time:

| Rename lag polls | Before | After | Saving |
| ---: | ---: | ---: | ---: |
| 0 | 1.388 s | 1.386 s | ~0 s (already immediate) |
| 1 | 1.610 s | 1.528 s | 0.082 s |
| 3 | 2.454 s | 1.924 s | 0.530 s |
| 5 | 3.697 s | 2.718 s | 0.979 s |

Call counts are unchanged in every scenario (`files`, rename POSTs, pause POST, list reads, location POST). The gain is purely earlier first rechecks.

## Limits

- If the VPS rename time is mostly real POST time (`postSeconds` close to 6.18 s) or each `files()` read is slow on the tunnel/FUSE path, this cadence change will not reproduce the fake gains. Compare `postSeconds`, `sleepSeconds`, `filesCalls` and `pauseWaitSeconds` on the next VPS run to confirm attribution.
- More frequent early polls add at most a few short-lived reads in the first 0.5 s; upstream call counts in the fake scenarios are unchanged because confirmation arrives on the same poll number, sooner.
- Long metadata lags still ramp to the existing 0.5 s ceiling, bounding request rate.
