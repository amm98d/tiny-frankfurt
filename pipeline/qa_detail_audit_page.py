"""#1 detail audit page: verdicts (written after looking at the crops) -> out/qa/detail_audit.html + summary PNG."""
from __future__ import annotations

import html
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

# rank (first-impression impact, 1 = biggest), key(s), title, verdict, what we see, fix, effort
# effort: S = < 2 h, M = ~half a day, L = 1+ day. "Before AI" = drawn into Z4b, so the Qwen redraw keeps it.
V: list[dict] = [
    dict(rank=1, keys=["markings", "crossings"], title="Street markings: zebras, lane lines, kerbs", verdict="missing",
         see="Roads are blank grey bands. Zebras and lane lines are gone (a few dashes survive on Mainkai). B had all of them from OSM. Roads are a big share of the picture, so this reads as 'unfinished' even when zoomed out.",
         fix="Draw B's OSM classes marking / kerb (code exists: Z2 `osm_keep`) into Z4b before AI, crisp white. If Qwen drops thin lines, stamp them again on AIC3 (after AI).", effort="S"),
    dict(rank=2, keys=["eiserner_steg"], title="Eiserner Steg: iron truss missing", verdict="wrong",
         see="AIC3 draws a plain flat beam. The two truss arches (the whole point of the bridge) are lost already in Z (Google mesh is thin + see-through, Kuwahara/majority wipes it). Piers are small red blobs. B had a lattice side but no arches either.",
         fix="Hand-made 3D model (2 riveted lattice arches + deck, ~30 lines of bpy, real size from OSM), render with our camera, depth-composite into Z4b before AI; prompt line 'iron lattice truss footbridge' for that window. Love locks: only possible as a 1-px colour speckle on the railing at max zoom.", effort="M"),
    dict(rank=3, keys=["rail", "tram"], title="Rail yard + tram tracks", verdict="missing",
         see="The Südbahnhof rail yard is one flat brown slab with 2-3 random lines (big area, bottom right). Tram tracks in streets are gone. Google and B both show many parallel tracks.",
         fix="Same as #1: draw OSM rail + tram (B's `rail` class, dark rails + sleepers) into Z4b before AI; optional post-stamp.", effort="S"),
    dict(rank=4, keys=["roofs"], title="Flat roofs: no AC boxes, skylights, solar", verdict="missing",
         see="Big flat roofs (MyZeil, Kleinmarkthalle, offices) are empty white/beige slabs. From above, roofs are most of the city, so empty roofs look plain. B (T37) had HVAC boxes, stair housings, skylights, solar arrays.",
         fix="Composite B's T37 roof objects (AOV `ro`, class roofobj) into Z4b before AI, in Z4b colours (solar = dark blue). AI then redraws them as boxes. Pitched roofs are OK.", effort="S"),
    dict(rank=5, keys=["ships", "quays"], title="River: ships, piers, quays", verdict="weak",
         see="The Main is the largest single area and reads as one dark flat slab. Only one tour ship survives (as a white bar); piers / landing stages are gone; the museum ships and Primus tour boats along Mainkai are missing. Quay promenades are OK-ish.",
         fix="Composite B's T39 boats (moorings, snapped to quay) + piers into Z4b before AI; add a short list of known moorings (tour boats Mainkai, museum ships) in config. Optional: a touch lighter water + the faint AI ripples (owner picks).", effort="M"),
    dict(rank=6, keys=["roemer", "justitia", "cafes"], title="Römerberg: Justitia fountain, market, parasols", verdict="missing",
         see="The Römer itself reads OK (arched windows, roofs). But the square is an empty diamond grid: the Justitia fountain (visible in Google) is gone, no parasols / stalls. Nikolaikirche tower became a bright red block. B had parasols + a fountain rim.",
         fix="Small Justitia fountain model or sprite (octagon basin + column), B's parasols at Römerberg/Paulsplatz into Z4b before AI; fix Nikolaikirche colour (red sandstone + grey spire) via landmark colour override.", effort="S"),
    dict(rank=7, keys=["lamps", "furniture", "parking", "adcolumns"], title="Street life: lamps, cars, parasols, benches, ads", verdict="missing",
         see="None of B's T39 street objects are in AIC3 (B: ~2.3k lamps, ~3.3k cars per square). Small at zoom-out, but this is what makes people zoom in and explore.",
         fix="Two options (try on 1 window): (a) composite B's street objects into Z4b before AI (AI may smear 2-px sprites), (b) stamp crisp B sprites on top of AIC3 after AI (depth-tested with our depth). Probably (a) for cars/parasols, (b) for lamps/benches.", effort="M"),
    dict(rank=8, keys=["alte_bruecke", "other_bridges"], title="Bridges: piers, Alte Brücke towers", verdict="weak",
         see="Decks are good and crisp. Piers are mushy or dropped (Ignatz-Bubis: piers gone; Alte Brücke: sandstone piers + tower stubs are vague blobs). Untermainbrücke is OK (piers kept). Holbeinsteg is cut off at the pilot edge (check in the city run).",
         fix="Composite B's LoD2 bridge piers into Z4b (clean shapes, Z4b colours) before AI. Holbeinsteg cables: same idea as #2 (small model).", effort="S"),
    dict(rank=9, keys=["dom", "paulskirche", "museums", "other_landmarks"], title="Landmarks: Dom, Paulskirche, museums", verdict="OK",
         see="Dom is good (red sandstone, roof shape, windows). Paulskirche shape good but its copper-green dome is drawn grey-white. Schirn rotunda + glass roofs, MyZeil glass funnel: flat white. Liebfrauenkirche, Leonhardskirche, Portikus: good.",
         fix="Landmark colour overrides before AI (copper green for Paulskirche dome; glass blue-grey for Schirn rotunda / MyZeil).", effort="S"),
    dict(rank=10, keys=["bike"], title="Bike lanes (Frankfurt's red lanes)", verdict="wrong",
         see="Google shows the real red bike lanes; Z4b keeps them as ragged red streaks; AIC3 turns them into random red smears (also on bridges), or drops them.",
         fix="Before AI: replace Google red on roads by crisp OSM cycle lanes (cycleway / cycleway:*=lane) in one red; Google red elsewhere -> road grey.", effort="S"),
    dict(rank=11, keys=["stops", "ubahn"], title="Tram/bus stops, U-Bahn entrances", verdict="missing",
         see="No shelters, platforms or blue U signs. Small, but very 'Frankfurt' when zoomed in.",
         fix="Post-AI sprites: shelter (B has 3D shelters) + small blue 'U' sign at OSM subway_entrance (19 visible in pilot).", effort="S"),
    dict(rank=12, keys=["fountains"], title="Other fountains", verdict="weak",
         see="Pond fountains become a white blob; small square fountains (Stoltze, Fraa Rauscher) disappear under trees or are not drawn.",
         fix="Fountain rims from OSM (B already draws them) into Z4b before AI. Low priority.", effort="S"),
    dict(rank=13, keys=["footpaths", "parks", "trees"], title="Footpaths, parks, lawns, trees", verdict="OK",
         see="AI trees are the strongest part of AIC3 (round, outlined, varied greens). Lawns and the Mainufer promenade read well. Thin park footpaths are mostly gone (hidden by trees anyway). Trees sometimes cover whole streets.",
         fix="Nothing needed. Optional: draw OSM footways through parks before AI.", effort="-"),
    dict(rank=14, keys=["allotments"], title="Schrebergärten", verdict="n/a",
         see="No allotments in the pilot (nearest one is SE of the pilot, outside). Check in the city run.",
         fix="Later (#6): small sheds + hedged plots from OSM landuse=allotments.", effort="M"),
]

EXTRA = ["Ebbelwei-Expreß (colourful party tram) parked near Römer / on its loop — instant 'Frankfurt'.",
         "White Primus-Linie tour boats on the Main (also good for the later animation, #10).",
         "Love-lock colour speckle along the Eiserner Steg railing (max zoom easter egg).",
         "Market stalls on Römerberg / Konstablerwache, Kleinmarkthalle glass roof."]

COLOR = {"missing": "#e5484d", "wrong": "#f76b15", "weak": "#ffc53d", "OK": "#46a758", "n/a": "#8b8d98"}

# finding rank -> (sample file stem, reference column) for the summary PNG
# (sample, reference column, source crop size, scale, short fix)
SUMMARY = {1: ("tram_1", "B", (150, 100), 2, "Draw OSM markings/kerbs crisp into Z4b before AI (Z2 code exists)"),
           2: ("eiserner_steg_0", "Google", (300, 200), 1, "Small 3D truss model -> composite into Z4b before AI"),
           3: ("rail_0", "Google", (150, 100), 2, "Draw OSM rail + tram tracks into Z4b before AI"),
           4: ("roofs_2", "B", (150, 100), 2, "Reuse B's roof boxes / skylights / solar in Z4b before AI"),
           5: ("ships_2", "Google", (150, 100), 2, "Reuse B's boats + piers, add tour/museum ships"),
           6: ("justitia_0", "Google", (150, 100), 2, "Justitia fountain sprite + B's parasols; fix tower colour"),
           7: ("cafes_2", "B", (150, 100), 2, "B's street objects: before AI (cars) or stamped after AI (lamps)"),
           8: ("alte_bruecke_0", "Google", (150, 100), 2, "Reuse B's LoD2 bridge piers in Z4b before AI")}


def build(root: Path, out: Path) -> None:
    import sys

    sys.path.insert(0, str(root / "pipeline"))
    from qa_detail_audit import crop, font, google_mosaic, load_rgb  # noqa: E402
    import common  # noqa: E402

    found = json.loads((out / "found.json").read_text(encoding="utf-8"))
    rel = out.name
    sec = []
    for v in sorted(V, key=lambda v: v["rank"]):
        imgs = "".join(
            f'<a href="{rel}/{s["file"]}"><img loading="lazy" src="{rel}/{s["file"]}" alt="{html.escape(s["label"])}"></a>'
            for k in v["keys"] for s in found.get(k, []))
        sec.append(f"""<section id="{v['keys'][0]}"><h2>#{v['rank']} {html.escape(v['title'])}</h2>
<p><span class="b" style="background:{COLOR[v['verdict']]}">{v['verdict']}</span> <span class="e">effort {v['effort']}</span></p>
<p>{html.escape(v['see'])}</p><p><b>Fix:</b> {html.escape(v['fix']).replace('`', '')}</p>{imgs or '<p><i>not in the pilot</i></p>'}</section>""")
    toc = "".join(f'<li><a href="#{v["keys"][0]}">{html.escape(v["title"])}</a> <span class="b" style="background:{COLOR[v["verdict"]]}">{v["verdict"]}</span> {v["effort"]}</li>'
                  for v in sorted(V, key=lambda v: v["rank"]))
    page = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>#1 Detail audit</title><style>
body{{background:#18181b;color:#e4e4e7;font:15px/1.45 system-ui,sans-serif;margin:0;padding:12px;max-width:900px}}
h1{{font-size:20px}}h2{{font-size:17px;margin:28px 0 6px}}a{{color:#8ab4ff}}img{{width:100%;margin:6px 0;border-radius:4px;image-rendering:pixelated}}
.b{{color:#000;border-radius:4px;padding:1px 6px;font-weight:600;font-size:13px}}.e{{color:#a1a1aa;font-size:13px}}li{{margin:4px 0}}
</style></head><body><h1>#1 Detail audit — pilot (AIC3 vs Z4b vs Google vs B)</h1>
<p>Each picture: AIC3 (top left), Z4b (top right), raw Google render (bottom left), old style B (bottom right), 2x nearest. Red ticks = the OSM feature. Tap = full size.
Ranked by first-impression impact. Effort: S &lt; 2 h, M ~ half day, L 1+ day.</p>
<a href="detail_audit_summary.png"><img src="detail_audit_summary.png" alt="summary"></a>
<ol>{toc}</ol>
<p><b>Main lesson:</b> Qwen only redraws what it sees. Everything thin or small (markings, tracks, truss, roof boxes, street objects) dies in Z/Z4b already. So: draw it crisp into Z4b before AI, and stamp the tiniest things after AI.</p>
{''.join(sec)}
<section><h2>Extra ideas (more 'Frankfurt' at first glance)</h2><ul>{''.join(f'<li>{html.escape(x)}</li>' for x in EXTRA)}</ul></section>
<section><h2>Where the samples are</h2><a href="{rel}/overview.png"><img src="{rel}/overview.png"></a></section>
</body></html>"""
    (out.parent / "detail_audit.html").write_text(page, encoding="utf-8")

    # summary PNG: top 8, AIC3 | reference, 2 columns x 4 rows
    cfg = common.load_config()
    meta = json.loads((root / "out" / "mosaic" / "pilot_AIC3.json").read_text())
    mos = {k: load_rgb(root / "out" / "mosaic" / f"pilot_{k}.tif") for k in ("AIC3", "B")}
    mos["Google"] = google_mosaic(cfg, meta["origin_px"], meta["size_px"])
    by_file = {s["file"][:-4]: s for lst in found.values() for s in lst}
    cw, ch, cap = 150, 100, 48  # output cell = 2x this
    tw = 2 * (2 * cw) + 6
    th = 2 * ch + cap + 22
    S = Image.new("RGB", (2 * tw + 18, 4 * th + 12 * 5 + 40), (24, 24, 28))
    d = ImageDraw.Draw(S)
    d.text((10, 8), "tiny.frankfurt #1 detail audit — top 8 (AIC3 left | reference right)", fill=(255, 255, 255), font=font(20))
    vr = {v["rank"]: v for v in V}
    for i in range(8):
        r = i + 1
        stem, ref, (sw, sh), sc, short = SUMMARY[r]
        s, v = by_file[stem], vr[r]
        x0, y0 = 6 + (i % 2) * (tw + 6), 40 + (i // 2) * (th + 12)
        for j, k in enumerate(("AIC3", ref)):
            a = crop(mos[k], s["px"][0], s["px"][1], sw, sh)
            S.paste(Image.fromarray(a).resize((2 * cw, 2 * ch), Image.NEAREST if sc == 2 else Image.BOX), (x0 + j * (2 * cw + 6), y0 + 22))
            d.text((x0 + j * (2 * cw + 6) + 4, y0 + 24), k, fill=(255, 220, 120), font=font(14))
        d.text((x0, y0), f"#{r} {v['title']}"[:52], fill=(255, 255, 255), font=font(16))
        d.rounded_rectangle((x0, y0 + 26 + 2 * ch, x0 + 74, y0 + 46 + 2 * ch), 4, fill=COLOR[v["verdict"]])
        d.text((x0 + 5, y0 + 28 + 2 * ch), v["verdict"], fill=(0, 0, 0), font=font(14))
        d.text((x0 + 82, y0 + 28 + 2 * ch), f"effort {v['effort']}" + ("   (1x, wide)" if sc == 1 else ""), fill=(200, 200, 210), font=font(14))
        d.text((x0, y0 + 50 + 2 * ch), "Fix: " + short, fill=(190, 200, 255), font=font(14))
    S.save(out.parent / "detail_audit_summary.png", optimize=True)
    print(out.parent / "detail_audit.html", out.parent / "detail_audit_summary.png", S.size)


if __name__ == "__main__":
    r = Path(__file__).resolve().parents[1]
    build(r, r / "out" / "qa" / "detail_audit")
