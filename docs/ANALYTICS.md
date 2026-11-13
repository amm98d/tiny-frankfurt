# Analytics (#10, Umami Cloud)

Cookieless visitor stats + real-visitor speed. Decision: DECISIONS T32. Config: `analytics` in `config/project.yaml`.
Privacy text: `ui.legal.pages.datenschutz` (flag `ui.legal.umami`).

## When it runs
- Only on `tinyfrankfurt.de`, `www.tinyfrankfurt.de`, `tinyfrankfurt.pages.dev` (exact host), or anywhere with `?umami=1`.
  `?umami=0` = off. Localhost, tunnels and preview deploys send nothing.
- Never when the browser sends Do-Not-Track or Global Privacy Control (script not even loaded).
- Loads after the map handoff + an idle moment (`web/stats.js`, then `cloud.umami.is/script.js`): first paint untouched.
- Exclude your own visits: on the live site run `localStorage.setItem("umami.disabled", 1)` in the console.

## Events (`umami.track(name, props)`)
| name | props | when |
|---|---|---|
| (pageview) | Umami default | page load |
| `label` | `poi` = landmark name | landmark label tapped (opens its card) |
| `dice` | `spot` = landmark name | dice rolled (card opens on arrival) |
| `wiki` | `poi` | Wikipedia link in a landmark card clicked |
| `station` | `name` | station tapped (station card opens) |
| `line` | `ref` = line(s), e.g. `U4` or `S1,S2` | transit line or line badge tapped |
| `life` / `labels` / `lines` | `state` = on / off | layer toggle clicked |
| `fullscreen` | `state` = on / off | browser fullscreen changed (Fullscreen API; no button on the page) |
| `perf` | see below | once per visit |

"Card open" = `label`, `dice` or `station`.

## `perf` (real-visitor speed, docs/SPEED_METRICS.md)
Frame times while the map is moved (same rule as `web/hud.js`: a frame counts while the last map input is <= 1 s old),
measured via the shared frame loop (`TF.frame`, job `stats`) only during input. Sent once after 10 s of such frames, or on
page hide if >= 30 frames. Sample share: `analytics.perf.sample`.

Props: `p50`, `p95` (ms), `long` (frames > 50 ms), `frames`, `browser` (family + major), `os`, `dpr`, `input`
(mouse / touch / keys), `quality` (viewer quality step, 0 = full), `gpu` (WebGL renderer string, max 100 chars),
`life` (on / off), `district`.

## Test
`?umami=1` on a local 07_serve page; Playwright can intercept `**/api/send` and read `payload.name` / `payload.data`.
