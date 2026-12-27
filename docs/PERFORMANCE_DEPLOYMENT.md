# Performance deployment and evidence

This document defines how latency and rendering changes are measured,
deployed, and rolled back. Measurements in this repository are local
synthetic evidence unless a result explicitly includes a VPS host, date,
commit, and resource counters.

## Performance contracts

### Live data

- Each panel exposes `GET /api/events` below its configured public prefix.
  The torrent-panel console prefixes also forward `/api/events` through Caddy.
- Event responses use `text/event-stream`, `Cache-Control: no-store`, and a
  periodic `heartbeat` frame. Payloads contain only the same sanitized fields
  accepted by the panel UI.
- All panels share the `snapshot`, `section`, `freshness`, `job`, and
  `heartbeat` protocol. An unchanged section emits only a lightweight
  `freshness` signal; `heartbeat` is a transport keepalive. A reconnect
  receives a full `snapshot`, and consumers retain polling as a fallback.
  Prowlarr and torrent sections, Cloud directory changes and bounded
  background jobs all use this common format.
- A freshness signal reports collector activity, not necessarily an upstream
  refresh. Prowlarr continues to display its last successful source timestamp;
  Cloud updates the age of the last directory scan without applying a full
  listing payload.
- Caddy bypasses compression for `*/api/events` and sets
  `flush_interval -1` for every proxied event route. All other compression,
  `basic_auth`, CSP, HSTS, and browser security headers remain in force.
- Caddy serves the dashboard over **HTTP/1.1 only** (`servers { protocols h1 }`
  in the global options block): in production HTTP/2 halved large-download
  throughput (21.5 Mo/s vs 43 Mo/s over Caddy loopback, 15 vs 24 Mo/s from the
  Mac). Browser downloads now get the HTTP/1.1 rate. Re-enable h2/h3 only after
  measuring that large downloads do not regress.

### HTTP caching

- APIs and `config.js` are `no-store` so a reconnect never reuses stale state
  or CSRF configuration.
- Caddy does not infer immutable caching from a query parameter. Each panel
  validates the requested bundle version against its current content hash and
  applies private immutable caching only to the exact active version.
- HTML remains dynamically revalidated. The browser must always discover the
  current bundle version before reusing an earlier immutable response.

### Homepage

The qBittorrent, Prowlarr, and Jellyfin widgets remain native because that is
the only supported configuration that preserves leech progress/size, Prowlarr
activity, Jellyfin media blocks, and now-playing. The existing Homepage
`customapi` contract is used only for the compatible storage card, which now
reads the sanitized torrent-panel storage aggregate instead of calling the
rclone RC endpoint directly. Custom API intervals remain supported and are
not treated as an SSE substitute.

## Reproducible local benchmark

The benchmark uses the project Python environment, real `SharedSectionHub` and
`AsyncTTLCache` classes, a local mock upstream, Chrome, and the loaded panel
bundles. Its baseline monitoring implementation is read from Git HEAD into an
isolated temporary module. It never contacts a real panel, qBittorrent,
Prowlarr, Jellyfin, rclone, or the VPS.

~~~sh
.venv/bin/python scripts/perf/dashboard_perf.py \
  --iterations 5 \
  --delay-ms 100 \
  --caddy-bin /path/to/caddy \
  --output /tmp/dashboard-perf.json
~~~

The result contains:

- paired baseline/current latency for four synthetic upstream calls executed
  serially and concurrently;
- the actual `AsyncTTLCache` upstream call count when eight consumers share an
  in-flight read, plus its immediate cache-hit latency;
- the actual `SharedSectionHub` fan-out and call count for two subscribers and
  four sections;
- real Torrent monitoring aggregation loaded both from Git HEAD and from the
  working tree, using the same mocked dependency delays;
- browser-only timing for full 300-row replacement versus keyed in-place
  updates;
- the pass/fail result and duration of the existing real-browser panel
  fluidity contract;
- static checks for SSE flushing, cache headers, security headers, Homepage
  feature parity, storage aggregation reuse, rclone RC availability, and
  cache-busting asset URLs;
- an optional real `caddy adapt` parse when `--caddy-bin` or `CADDY_BIN` is set.

Use `--skip-browser` on hosts without Chrome. The synthetic speedup is an
architecture check, not a claim about production panel latency.

The bundle-level SSE test is separate:

~~~sh
node scripts/perf/live_integration.test.js
~~~

It loads the three generated bundles in Chrome and verifies Torrent section
updates, independent Prowlarr health/history updates, and Cloud preservation of
the current page and offset after a directory event. Unchanged freshness
signals must not replace full section payloads.

## VPS measurement procedure

Run the same procedure before and after the deployment, on the same host and
network conditions. Record the Git commit and UTC timestamps for both runs.

1. Capture idle and active CPU, memory, block I/O, and network counters for the
   three panels with `docker stats --no-stream`. Capture host free space and
   iowait before and after the run.
2. Measure at least 30 warm requests and 10 cold requests for each page and
   API section through Caddy. Keep p50 and p95; do not publish only averages.
3. Exercise one mutation per panel and verify that its related data is
   invalidated and refreshed without a full-process reload.
4. Open `/api/events` for each panel through Caddy and inject a sanitized test
   change. Record time from source update to the browser's visible update,
   separating collection delay from render delay.
5. Make one secondary dependency artificially slow without changing production
   services. The primary section must remain usable while the slow section is
   pending.
6. Run the browser suites at 1600, 1440, 1024, 768, and 375 px with
   `FLUIDITY_SCREENSHOTS=1` and inspect every generated image.
7. Store counters and latency tables in the deployment record. Include the
   commands used, sample count, failures, and observed limits. Never infer a
   VPS result from the local synthetic report.

The browser QA command is:

~~~sh
FLUIDITY_SCREENSHOTS=1 FLUIDITY_WIDTHS=1600,1440,1024,768,375 \
  node common/tests/browser_fluidity.test.js
~~~

## rclone freshness and sizing

The production mount (`rclone/override.conf`) uses rclone v1.76.1
(`/home/debian/bin/rclone-1.76.1`), `--dir-cache-time 15m`,
`--vfs-cache-mode writes`, `--cache-dir /dev/shm/rclone` capped at 2G,
`--vfs-read-chunk-size 16M`, `--vfs-read-chunk-streams 4`, `--buffer-size 32M`,
and the rc listener on the Docker bridge (`172.17.0.1:5572`). The dashboard
uses targeted `vfs/refresh` for the directories it changes. Do not restart
rclone on a schedule, and never remove the rc flags.

Why `writes` and not `full` on tmpfs: the old cache on `/dev/sda1` stalled
58-169 s from the first MiB written. `--vfs-cache-mode full` must not be used
here: it downloads whole files into the cache (4 Go for a single film), open
files cannot be evicted and `--vfs-cache-max-size 2G` is not enough to stop
`/dev/shm` (3.8G on the 8G VPS) from filling during concurrent downloads,
producing `no space left on device` errors, stalls and 50-169 s
time-to-first-byte. The tmpfs cache is therefore kept only for files opened
for writing through the mount; Gofile imports keep using `rclone rcat` so they
bypass the VFS cache entirely.

Large Cloud Panel downloads no longer read through the shared FUSE mount at
all: Cloud Panel keeps a pool of local `rclone serve http` daemons
(`CLOUD_PANEL_RCLONE_STREAM_STREAMS`, default 8, one persistent SSH connection
each) and proxies each download as a single HTTP Range request to one daemon
chosen round-robin; concurrent downloads spread across the pool. Measured on
the VPS: one daemon served a 256 MiB range at ~46 Mo/s with 0.14 s TTFB, two
daemons in parallel ~45 Mo/s aggregate. Small 8 MiB block requests per daemon
were slower (~25 Mo/s) because each request pays ~0.7-1 s of VFS/SFTP open
latency, hence one ranged request per download. Fallback order if the pool
fails before the first byte: one `rclone cat` process
(`CLOUD_PANEL_RCLONE_STREAM_BUFFER_SIZE`, default 32M) then the local FUSE
read. Tune with `CLOUD_PANEL_RCLONE_STREAM_ENABLED` and
`CLOUD_PANEL_RCLONE_STREAM_MIN_BYTES` (default 16 MiB; smaller files/ranges
keep the FUSE path).

For backends without change notifications (SFTP ignores `poll-interval`),
externally created or moved files may remain invisible for up to the
`--dir-cache-time` window (15 min). If that is unacceptable, first test a
shorter cache duration on a controlled mount and record listing latency.
External writers can also request a targeted refresh of the paths they modify.

Do not raise the VFS cache maximum or age without measuring the active working
set, free space on the host, upload/download peaks, and eviction activity.
Preserve enough temporary space for uploads, atomic writes, and Docker.

## Rollout

1. Record the currently deployed commit and take the normal application-state
   backup before changing services.
2. Build and test the three panels. Confirm every HTML file names the current
   content-hash bundle version. Deploy the panels before enabling a Caddy rule
   that expects a new event route.
3. Install the Caddyfile in a staging path, run `caddy validate`, then
   `caddy adapt`. Reload Caddy after validation. Keep the previous Caddyfile
   available for rollback.
4. Deploy Homepage configuration only after verifying the panel storage API
   returns a successful sanitized response from the Homepage container.
5. Leave rclone and autossh running. There is no performance justification in
   this change for restarting the mount or tunnel; their existing configuration
   stays in place.
6. Run the cold/warm measurements, SSE freshness test, mutation checks, panel
   tests, and five-width visual QA. Compare the result with the recorded
   baseline and document any site-specific remote latency.

## Rollback

Restore the previous panel images and generated bundles first. Restore the
previous Caddyfile and reload Caddy; do not restart Caddy or rclone when a
reload is sufficient. Restore the previous Homepage service configuration if
the aggregate endpoint is unavailable. Revert panel data volumes only when a
failed migration changed their schema; the performance change does not require
a data migration.

After rollback, confirm `healthz`, `readyz`, the primary navigation, one safe
read per panel, and one CSRF-protected mutation. Keep the failed measurement
report and logs so the next attempt starts from evidence.
