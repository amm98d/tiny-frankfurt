# #28 Trains at Frankfurt (Main) Hbf: fact sheet

Public sources only (2026-11). Uncertain items are marked *(est.)*. Config: `trains` in `config/project.yaml`.

## Station
- Upper hall: terminus, platforms **1–24 + 1a** (1a only via 1). Every train comes in and leaves on the **west** side, so
  through trains reverse. Five hall roofs, about 186 m long. The platforms run far past them: OSM gives 235–420 m usable
  per platform.
- S-Bahn: almost all lines use the tunnel station (Hbf tief, platforms 101–104), which is not drawn. Only the **S7**
  (Riedstadt-Goddelau – Stadion – Hbf) ends upstairs, plus some S2/S8/S9 trips.
- Traffic: about 342 long-distance and 290 regional trains a day (up to ~1,170 upper-hall trains on peak days).
- Owner: **no time of day**, and the station must visibly live within 1–2 s of looking (round 3). A compressed clock
  like the street life: ICE/IC 150/h, regional 220/h, S7 30/h asked (the switches allow ~70 %). Trains stop only 1–3 s.
  Typically ~19 trains are moving (~10 within 700 m of the hall) and ~8 are in the platform area. The page opens busy.
- Each car is drawn as the chord between its two ends on the track, at the exact track angle, with a small dark gangway
  between cars. Coupled cars run in one straight line and bend on curves.

## Trains drawn (type, length, look)
| Type | Length | Look |
|---|---|---|
| ICE 4 | 200 / 346 / 374 m (7 / 12 / 13 cars) | white, red band, dark window strip |
| ICE 3 / 3neo | 200 m, 400 m coupled | white, red band, long nose |
| ICE 1 | ~358 m (2 power cars + 12 coaches) | white, red band |
| ICE T | 185 m, 370 m coupled | white, red band |
| IC2 | ~140 m (loco + double-deck coaches) | white with red |
| TGV Duplex | ~200 m, rare | grey with dark violet |
| DB Regio RE/RB | 130–180 m (BR 146 + double-deck coaches) | red, light-grey stripe |
| VIAS FLIRT | 50–100 m | white + dark blue *(colours est.)* |
| HLB LINT | 42 m, 84 m coupled | white + blue, lime front *(est.)* |
| vlexx LINT 54 | 54 m, 108 m coupled | white + green *(est.)* |
| S7 ET 430 | 69 m, 138 m coupled | white with red |

## Platforms and directions
Tracks and platforms are from OSM (`railway=platform_edge` refs, `railway=rail`). Routes are found on the real track graph,
and arrivals and departures keep right (OSM `railway:preferred_direction`).
- **South** over the Main-Neckar bridge: Darmstadt / Mannheim; via Frankfurt Süd to Hanau / Fulda. Reached from 4–13.
- **South-west** (Taunus-Eisenbahn): Niederrad, Stadion, airport, Mainz / Wiesbaden. Reached from 1–8 and 1a.
- **North-west** (Main-Weser-Bahn): Frankfurt West, Friedberg, Gießen, Kassel. Reached from 11–16.
- **West** (Main-Lahn-Bahn, Homburger Damm): Höchst, Wiesbaden, Limburg. Reached from 15–24.
- Long-distance trains use 4–13 (mostly 6–9; Wikipedia: north–south long-distance on 6–9). Regional trains use 1–3 and
  14–24 *(est.)*. S7 uses 1a–3 *(est.; no source gives its track)*.

## Rhythm and dwell
- Approach about 65 km/h; long, gentle braking into the platform and pulling away, so trains are slow near the hall.
- Stop at the platform: 1–3 s (owner round 3; real waits are minutes, nobody watches that long).
- No two trains use one switch or one platform at the same time (booked per train).

## Not real (yet)
- No time of day: no night lull, no night trains (Nightjet dropped). Only the looks, tracks and directions are real.
- The two-trains-per-track use of tracks 10, 11 and 14–17 (since 2025) is not modelled.
- Trains appear and vanish at the edge of the centre map piece, about 1.5 km out.

## Sources
[de.wikipedia Frankfurt (Main) Hbf](https://de.wikipedia.org/wiki/Frankfurt_(Main)_Hauptbahnhof) ·
[en.wikipedia](https://en.wikipedia.org/wiki/Frankfurt_(Main)_Hauptbahnhof) ·
[S-Bahn Rhein-Main](https://de.wikipedia.org/wiki/S-Bahn_Rhein-Main) ·
[hessenschau: two trains per track](https://www.hessenschau.de/wirtschaft/am-frankfurter-hauptbahnhof-halten-kuenftig-zwei-zuege-an-einem-gleis-v1,bahn-zweizuegig-frankfurt-100.html) ·
[DB: new track 25](https://www.deutschebahn.com/de/presse/presse-regional/pr-frankfurt-de/presseinformationen-regional/Mehr-Platz-und-Flexibilitaet-fuer-den-Hauptbahnhof-Neues-Gleis-25-staerkt-zukuenftig-Bahnknoten-Frankfurt-14090570) ·
OpenStreetMap (tracks, platform edges, line names).
