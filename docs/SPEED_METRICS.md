# Real-visitor speed numbers (built in #10, see docs/ANALYTICS.md)

Built version (2026-11-13): Umami Cloud event `perf` with numbers as properties (not GoatCounter buckets), sample = config
`analytics.perf.sample` (default all visits), sent after 10 s of moving frames or on page hide. Original proposal below.

Goal: know if the map is smooth on visitors' real devices, not only on our test PCs. No money, no new sign-ups beyond #10.

## What (anonymous, per visit, sent once)
- Frame times while the map moves: p50, p95, long frames (> 50 ms), number of moving frames. Same numbers as `web/hud.js`.
- Context: browser engine + major version, OS family, phone / desktop, devicePixelRatio, canvas backing size (MP), screen
  frame interval (60 / 120 Hz), final adaptive-quality step (`tinyMap.quality`), WebGL2 yes/no, life on/off.
- Load: time to first frame, handoff, sharp view (`TF.marks`).
- Nothing else: no IP stored by us, no cookies, no user id, no position on the map, no free text.

## When
Once per visit, after ~20 s of moving (or on `pagehide`), with `navigator.sendBeacon`. Sample e.g. 20 % of visits.

## Where
Ties to #10 GoatCounter (free, cookieless, already planned): send each number as a GoatCounter **event** with a coarse
bucket in the name, e.g. `perf/firefox/desktop/p95-17-25ms`, `perf/safari/phone/quality-1`. GoatCounter then shows counts
per bucket; no extra service. (Alternative later: a tiny Cloudflare Worker + KV on the free plan, only if buckets are too
coarse.)

## Privacy
Buckets only, no identifiers, no cookies, sampled; mention it in `datenschutz.html` in one line ("anonymous speed
statistics, no cookies"). Owner decides before anything is built (#10).
