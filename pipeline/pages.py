"""#6 launch pages: fills web/index.html + web/about.html (+ #7 impressum.html, datenschutz.html) from config (ui.about,
ui.share, ui.loader, ui.legal, deploy.site_url).

Pages carry marker pairs <!--tf:key-->default<!--/tf-->; render_page swaps the part between them, so an unrendered
file still works (defaults) and rendering twice gives the same result. Used live by 07_serve, as files by 08_deploy.
Text in config may use **bold** and [text](url).
#7b: every local src/href/url() to a file (JS, CSS, fonts, icons, tiles/<d>_ui images) gets ?v=<content hash>, so a
new deploy can never mix a new page with old cached scripts (HTML itself is always revalidated).
T43 German mode: index + about carry an inline script (lang_head: picks the language, window.TFL.t = English -> German
from config i18n.de); build-time texts are rendered in both languages (dual: <span class="l-en">/<span class="l-de">, CSS
shows the one of <html lang>); the long card texts (i18n.de_cards) are a separate file (cards_file) the page fetches
only in German.
CI/CD (DECISIONS T40): 08_deploy sets PUB = the manifest (config/published.json); tiles/<folder>/<file> refs then point
to the folder's hashed copy on the R2 tile host (no ?v=: the folder name carries the hash) and nothing is read from out/.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from pathlib import Path
from typing import Any

from common import file_hash, path

MARK = re.compile(r"<!--tf:(\w+)-->.*?<!--/tf-->", re.S)
# a mark inside an attribute value (title="...", style="...") is replaced by the bare value (a comment there is literal text)
ATTR_MARK = re.compile(r"(=\"[^\"<>]*)<!--tf:(\w+)-->[^\"]*?<!--/tf-->")
PAGES = ("index.html", "about.html", "impressum.html", "datenschutz.html")
LEGAL = {"impressum.html": "impressum", "datenschutz.html": "datenschutz"}   # page -> ui.legal.pages key
PUB: dict[str, Any] | None = None   # 08_deploy --site: published manifest (config/published.json)
REF = re.compile(r"""((?:src|href)=")([^"#?:]+)(")|(url\()([^)"'?:]+)(\))""")   # local refs only (no scheme, no query yet)


def inline(text: str) -> str:
    """Escape, then **bold** and [text](url) (links open in a new tab)."""
    t = html.escape(text, quote=False)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)",
                  lambda m: f'<a href="{html.escape(m[2])}" target="_blank" rel="noopener">{m[1]}</a>', t)


def de(cfg: dict[str, Any], text: str) -> str:
    """T43: German for an English text (i18n.de + de_pages + de_cards; missing = the English)."""
    I = cfg.get("i18n") or {}
    for k in ("de", "de_pages", "de_cards"):
        if text in (I.get(k) or {}):
            return I[k][text]
    return text


def dual(en: str, de_: str) -> str:
    """Both languages of a rendered bit of HTML; the CSS of lang_head shows the one of <html lang>."""
    return en if en == de_ else f'<span class="l-en">{en}</span><span class="l-de" lang="de">{de_}</span>'


def cards_json(cfg: dict[str, Any]) -> bytes:
    """T43: the German card texts (i18n.de_cards), fetched by the page only in German."""
    return json.dumps((cfg.get("i18n") or {}).get("de_cards") or {}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def cards_url(cfg: dict[str, Any]) -> str:
    return f'{cfg["i18n"]["cards_file"]}?v={hashlib.sha1(cards_json(cfg)).hexdigest()[:cfg["deploy"]["hash_len"]]}'


# T43 language pick + English -> German lookup (window.TFL). __DE__ / __KEY__ / __URL__ filled by lang_head.
LANG_JS = r"""(function(){var D=__DE__,K=__KEY__,U=__URL__,ls=[],C=null,q=null,s=null,T0=null,h=document.documentElement;
try{q=new URLSearchParams(location.search).get("lang")}catch(e){}if(q!=="de"&&q!=="en")q=null;
try{s=localStorage.getItem(K)}catch(e){}if(s!=="de"&&s!=="en")s=null;
function br(){var a=navigator.languages&&navigator.languages.length?navigator.languages:[navigator.language||""];
for(var i=0;i<a.length;i++){var x=String(a[i]).slice(0,2).toLowerCase();if(x==="de"||x==="en")return x}return"en"}
var L={lang:q||s||br(),q:q};
L.t=function(x,v){var r=x;if(L.lang==="de"&&x!=null&&Object.prototype.hasOwnProperty.call(D,x))r=D[x];
if(v)for(var k in v)r=String(r).split("{"+k+"}").join(v[k]);return r};
L.on=function(f){ls.push(f)};
function fire(){for(var i=0;i<ls.length;i++)try{ls[i](L.lang)}catch(e){console.warn(e)}}
L.cards=function(){if(L.lang!=="de"||C||!U)return C;C=fetch(U).then(function(r){return r.ok?r.json():Promise.reject(r.status)})
.then(function(j){for(var k in j)D[k]=j[k];fire()}).catch(function(e){C=null;console.warn("no lang file:",e)});return C};
L.apply=function(){h.lang=L.lang;if(T0===null)T0=document.title;document.title=L.t(T0);
var es=document.querySelectorAll("[data-i18n]"),i,e,o;for(i=0;i<es.length;i++){e=es[i];o=e._en;
if(!o)o=e._en={t:e.getAttribute("data-i18n")==="t"?e.textContent:null,ti:e.getAttribute("title"),a:e.getAttribute("aria-label")};
if(o.t!=null)e.textContent=L.t(o.t);if(o.ti!=null)e.setAttribute("title",L.t(o.ti));if(o.a!=null)e.setAttribute("aria-label",L.t(o.a))}
es=document.querySelectorAll("a[href]");for(i=0;i<es.length;i++){e=es[i];if(e._h==null)e._h=e.getAttribute("href");
if(!/^(\.\/|[\w-]+\.html)(#.*)?$/.test(e._h))continue;o=e._h.split("#");
e.setAttribute("href",L.q?o[0]+"?lang="+L.q+(o[1]!=null?"#"+o[1]:""):e._h)}};
L.set=function(l){if(l===L.lang||(l!=="de"&&l!=="en"))return;L.lang=l;try{localStorage.setItem(K,l)}catch(e){}
if(L.q){L.q=null;try{var u=new URL(location.href);u.searchParams.delete("lang");history.replaceState(history.state,"",u)}catch(e){}}
L.apply();L.cards();fire()};
h.lang=L.lang;L.cards();window.TFL=L})();"""


def lang_head(cfg: dict[str, Any], cards: bool = True) -> list[str]:
    """T43: <html lang> before the body is parsed (no flash of the other language) + window.TFL (cards=False: no card file)."""
    I = cfg["i18n"]
    js = (LANG_JS.replace("__DE__", json.dumps(I.get("de") or {}, ensure_ascii=False, separators=(",", ":")))
          .replace("__KEY__", json.dumps(I["storage_key"])).replace("__URL__", json.dumps(cards_url(cfg) if cards else None)))
    return ['<style>html[lang="de"] .l-en, html:not([lang="de"]) .l-de { display: none !important; }</style>',
            f"<script>{js}</script>"]


def pub_url(ref: str) -> str | None:
    """Published mode: tiles/<folder>/<file> -> its URL on the R2 tile host (None: not published / not in the folder)."""
    if not PUB or not ref.startswith("tiles/"):
        return None
    name, _, rest = ref[len("tiles/"):].partition("/")
    f = PUB["folders"].get(name)
    if not f or ("list" in f and rest not in f["list"]):
        return None
    return f"{PUB['base'].rstrip('/')}/{f['dir']}/{rest}"


def tile_exists(cfg: dict[str, Any], ref: str) -> bool:
    """tiles/<folder>/<file> exists: in the manifest (published mode) or in out/tiles."""
    return pub_url(ref) is not None if PUB else (path(cfg, "tiles") / ref[len("tiles/"):]).is_file()


def version_refs(cfg: dict[str, Any], text: str) -> str:
    """#7b: local refs to existing files (not pages) get ?v=<content hash>; tiles/... = out/tiles, rest = web/."""
    web, tiles, n = path(cfg, "web"), path(cfg, "tiles"), cfg["deploy"]["hash_len"]

    def sub(m: re.Match[str]) -> str:
        pre, ref, post = (m[1], m[2], m[3]) if m[1] else (m[4], m[5], m[6])
        if PUB and ref.startswith("tiles/"):
            u = pub_url(ref)
            return f"{pre}{u}{post}" if u else m[0]
        f = (tiles / ref[len("tiles/"):]) if ref.startswith("tiles/") else web / ref
        if ref.endswith(".html") or not f.is_file():
            return m[0]
        return f"{pre}{ref}?v={file_hash(f, n)}{post}"
    return REF.sub(sub, text)


def legal_links(cfg: dict[str, Any], skip: str = "") -> str:
    """'impressum · datenschutz' (the current page is left out)."""
    L = cfg["ui"]["legal"]
    return " · ".join(f'<a href="{pg}">{html.escape(txt)}</a>' for pg, txt in zip(LEGAL, L["links"]) if pg != skip)


def legal_text(L: dict[str, Any], text: str) -> str:
    """inline() per line (<br> = line break) + {name}, {address}, {email} from ui.legal."""
    t = "<br>".join(inline(x) for x in text.split("<br>"))
    mail = html.escape(L["email"])
    return (t.replace("{name}", html.escape(L["name"])).replace("{address}", "<br>".join(html.escape(x) for x in L["address"]))
            .replace("{email}", f'<a href="mailto:{mail}">{mail}</a>'))


def legal_body(cfg: dict[str, Any], page: str) -> str:
    L = cfg["ui"]["legal"]
    P, E = L["pages"][LEGAL[page]], L["en"]   # E: page UI in English (switch on EN); the legal text stays German
    back = f'<p class="back"><a href="./">{dual(html.escape(E["back"]), html.escape(L["back"]))}</a></p>'
    out = [back, f'<h1 lang="de">{html.escape(P["h1"])}</h1>', f'<p class="tag" lang="en">{inline(P["note"])}</p>',
           f'<p class="l-en gonly" lang="en">{inline(E["german_only"])}</p>', '<div lang="de">']
    for s in P["sections"]:
        if s.get("when") and not L.get(s["when"]):
            continue
        out.append(f'<h2>{legal_text(L, s["h"])}</h2>')
        out += [f"<p>{legal_text(L, x)}</p>" for x in s.get("p", [])]
        if s.get("list"):
            out.append('<ul class="credits">' + "".join(f"<li>{legal_text(L, x)}</li>" for x in s["list"]) + "</ul>")
    out.append(f'<p class="stand">{html.escape(L["stand"])}</p></div>')
    out.append(f'<footer><p><a href="about.html">{dual(html.escape(E["about"]), html.escape(L["about"]))}</a> · '
               f'{legal_links(cfg, page)}</p>{back}</footer>')
    return "\n" + "\n".join(out) + "\n"


HEART = re.compile("\u2764\ufe0f?")


def made_by(a: dict[str, Any], heart: str = "") -> str:
    """heart = aria-label: the first ❤ becomes the feedback box button (ui.feedback; map page only)."""
    name = html.escape(a["author"])
    if a.get("link"):
        name = f'<a href="{html.escape(a["link"])}" target="_blank" rel="noopener">{name}</a>'
    out = html.escape(a["made_by"], quote=False).replace("{author}", name)
    if heart:
        out = HEART.sub(lambda m: f'<button type="button" class="fbh" data-fb aria-haspopup="dialog" aria-expanded="false" '
                                  f'aria-label="{html.escape(heart)}" title="{html.escape(heart)}">{m[0]}</button>', out, count=1)
    return out


def say_hi(en: str, de_: str, cls: str) -> str:
    """ui.feedback.link: the "say hi" link-styled button; cls fba = own line under "made with ❤ by" (place a),
    fbb = small, in the top row beside "?" (place b). Both are rendered; #title[data-hi] shows one."""
    b = '<button type="button" class="fbl" data-fb aria-haspopup="dialog" aria-expanded="false">{}</button>'
    return f'<span class="fbw {cls}">{dual(b.format(html.escape(en)), b.format(html.escape(de_)))}</span>'


FB_ICON = ('<svg width="18" height="18" viewBox="0 0 9 9" aria-hidden="true"><path d="M1 0h7v1h-7zM0 1h1v5h-1zM8 1h1v5h-1zM1 6h7v1h-7z'
           'M2 3h1v1h-1zM4 3h1v1h-1zM6 3h1v1h-1zM2 7h2v1h-2zM2 8h1v1h-1z" fill="currentColor"/></svg>')   # speech bubble, 9 px grid


def feedback_btn(t: str) -> str:
    """ui.feedback.button: the column button (last in #ctrl); title / aria-label translated by TFL (data-i18n)."""
    t = html.escape(t)
    return (f'<button class="tb sq" id="fbBtn" data-fb data-i18n title="{t}" aria-label="{t}" aria-haspopup="dialog" '
            f'aria-expanded="false">{FB_ICON}</button>')


def progress_data(cfg: dict[str, Any], district: str) -> dict[str, Any] | None:
    if PUB:
        return PUB.get("progress")
    f = path(cfg, "tiles") / f"{district}_ui" / "progress.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def og_rel(cfg: dict[str, Any], district: str) -> tuple[str, Path]:
    f = cfg["ui"]["share"]["og"]["file"]
    return f"tiles/{district}_ui/{f}", path(cfg, "tiles") / f"{district}_ui" / f


def body_font(cfg: dict[str, Any]) -> dict[str, Any]:
    F = cfg["ui"]["fonts"]
    return F["body_options"][F["body"]]


def font_vars(o: dict[str, Any]) -> dict[str, str]:
    """CSS vars of one body font: family, size factor, line-height factor, letter-spacing, size snap (px grid)."""
    return {"--tf-body": f'"{o["family"]}", {o["fallback"]}', "--tf-bs": str(o["scale"]), "--tf-lh": str(o.get("lh", 1)),
            "--tf-ls": f'{o.get("ls", 0)}em', "--tf-snap": f'{o.get("snap") or 0.01}px'}


def fonts_head(cfg: dict[str, Any]) -> list[str]:
    """Running-text font (ui.fonts.body): @font-face for every option (browsers only fetch the one in use), the chosen one as
    CSS vars (font_vars), preloaded. ?font=<key>|<name> swaps it live (kept in sessionStorage; ?font=default resets)."""
    F = cfg["ui"]["fonts"]
    faces, live = [], {}
    for name, o in F["body_options"].items():
        for w, f in o["files"].items():
            faces.append(f'@font-face {{ font-family: "{o["family"]}"; src: url(vendor/fonts/{f}) format("woff2"); '
                         f'font-weight: {w}; font-display: swap; }}')
        live[name] = live[str(o["key"])] = font_vars(o)
    root = "; ".join(f"{k}: {v}" for k, v in live[F["body"]].items())
    first = next(iter(body_font(cfg)["files"].values()))
    js = ("(function(){try{var F=" + json.dumps(live) + ",q=new URLSearchParams(location.search).get('font'),S=sessionStorage;"
          "if(q!==null){if(F[q])S.setItem('tf_font',q);else S.removeItem('tf_font');}var f=F[S.getItem('tf_font')];"
          "if(f){var r=document.documentElement.style;for(var k in f)r.setProperty(k,f[k]);}}catch(e){}})();")
    return [f'<link rel="preload" href="vendor/fonts/{first}" as="font" type="font/woff2" crossorigin>',
            "<style>\n" + "\n".join(faces) + f"\n:root {{ {root}; }}\n</style>",
            f"<script>{js}</script>"]


def head(cfg: dict[str, Any], district: str, page: str, bg_ui: str | None = None) -> str:
    a, sh, site = cfg["ui"]["about"], cfg["ui"]["share"], cfg["deploy"]["site_url"].rstrip("/")
    bg = cfg["ui"]["background"]
    bg_col = bg["styles"][bg["style"]]["bg"]
    legal = cfg["ui"]["legal"]
    title = a["title"] if page == "index.html" else legal["pages"][LEGAL[page]]["title"] if page in LEGAL else a["page_title"]
    url = site + "/" + ("" if page == "index.html" else page)
    rel, og_file = og_rel(cfg, district)
    if PUB:   # hashed folder on the tile host
        img = pub_url(rel) or f"{site}/{rel}"
    else:
        ver = hashlib.sha1(og_file.read_bytes()).hexdigest()[:8] if og_file.exists() else "0"
        img = f"{site}/{rel}?v={ver}"
    w, h = sh["og"]["size"]
    e = lambda s: html.escape(str(s))  # noqa: E731
    card = sh.get("card_description") or sh["description"]   # T43: one preview card for everyone (EN + DE)
    tags = [
        f'<title>{e(title)}</title>',
        f'<meta name="description" content="{e(sh["description"])}">',
        f'<link rel="canonical" href="{e(url)}">',
        f'<meta name="theme-color" content="{e(sh["theme_colour"])}">',
        '<link rel="icon" href="favicon.ico" sizes="16x16 32x32 48x48">',
        '<link rel="icon" href="icons/icon.svg" type="image/svg+xml">',
        '<link rel="apple-touch-icon" href="icons/apple-touch-icon.png">',
        '<meta property="og:type" content="website">',
        f'<meta property="og:site_name" content="{e(a["title"])}">',
        f'<meta property="og:title" content="{e(title)}">',
        f'<meta property="og:description" content="{e(card)}">',
        f'<meta property="og:url" content="{e(url)}">',
        f'<meta property="og:image" content="{e(img)}">',
        f'<meta property="og:image:type" content="image/{"png" if rel.endswith(".png") else "jpeg"}">',
        f'<meta property="og:image:width" content="{w}">',
        f'<meta property="og:image:height" content="{h}">',
        f'<meta property="og:image:alt" content="{e(a["hero_alt"])}">',
        f'<meta property="og:locale" content="{"de_DE" if page in LEGAL else "en"}">',
        *(['<meta property="og:locale:alternate" content="de_DE">'] if page not in LEGAL else []),
        *(['<meta name="robots" content="noindex, follow">'] if page in LEGAL and legal.get("noindex") else []),
        '<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{e(title)}">',
        f'<meta name="twitter:description" content="{e(card)}">',
        f'<meta name="twitter:image" content="{e(img)}">',
        f'<meta name="twitter:image:alt" content="{e(a["hero_alt"])}">',
        f'<style>:root {{ --tf-bg: {e(bg_col)}; }}</style>',
        *fonts_head(cfg),
        *lang_head(cfg, cards=page not in LEGAL),   # legal pages: the switch changes only their UI (the text is German)
    ]
    if page == "index.html":   # #6 first frame: page colour of the default background + its low-res picture right away
        img = bg["styles"][bg["style"]].get("image")
        ui = bg_ui or f"{district}_ui"   # #24 city mode: the city-wide picture (T39)
        lo = f"tiles/{ui}/bg_{img}_lo.webp"
        tags.append(f'<style>html, body {{ background: {e(bg_col if bg_col.startswith("#") else "#ece6d4")}; }}</style>')
        if img and tile_exists(cfg, lo):   # TF (index.html) takes this exact URL (incl. ?v=) for #bglo
            co = " crossorigin=\"anonymous\"" if PUB else ""   # tile host: CORS image (WebGL texture), same mode as TF's <img>
            tags.append(f'<link rel="preload" as="image" href="{lo}" fetchpriority="high"{co} data-tf="bglo">')
    return "\n" + "\n".join(tags) + "\n"


def about_body(cfg: dict[str, Any], district: str, progress_ui: str | None = None) -> str:
    """T43: the whole body twice (English, German), the CSS of lang_head shows one."""
    return ('\n<div class="l-en">' + about_lang(cfg, district, progress_ui, str) +'</div>\n<div class="l-de" lang="de">'
            + about_lang(cfg, district, progress_ui, lambda s: de(cfg, s)) + "</div>\n")


def about_lang(cfg: dict[str, Any], district: str, progress_ui: str | None, T: Any) -> str:
    a = {k: T(v) if isinstance(v, str) and k not in ("author", "link", "title") else v for k, v in cfg["ui"]["about"].items()}
    pr = progress_data(cfg, progress_ui or district)   # #24 city mode: the city's progress (tiles/<city>_ui)
    rel, _ = og_rel(cfg, district)
    out = [f'<p class="back"><a href="./">{html.escape(a["back"])}</a></p>']
    if tile_exists(cfg, rel):
        w, h = cfg["ui"]["share"]["og"]["size"]
        out.append(f'<img class="hero" src="{rel}" width="{w}" height="{h}" alt="{html.escape(a["hero_alt"])}">')
    out.append(f'<h1>{html.escape(a["title"])}</h1>')
    out.append(f'<p class="tag">{inline(a["tagline"])}</p>')
    if pr and a.get("progress"):   # owner 2026-12-18: no progress line/bar on the about page (progress: null)
        txt = a["progress"].replace("{done}", str(pr["done"])).replace("{total}", str(pr["total"])).replace("{pct}", str(pr["pct"]))
        pct = max(0.0, min(100.0, float(pr["pct"])))
        out.append(f'<p class="prog">{inline(txt)}</p><div class="bar"><i style="width:{pct}%"></i></div>')
    bf = f'{body_font(cfg)["name"]} ({body_font(cfg)["licence"]})'
    for s in a["sections"]:
        out.append(f'<h2>{inline(T(s["h"]))}</h2>')
        out += [f"<p>{inline(T(p))}</p>" for p in s.get("p", [])]
        if s.get("steps"):
            out.append("<ol>" + "".join(f"<li>{inline(T(x))}</li>" for x in s["steps"]) + "</ol>")
        if s.get("list"):   # T43: id only on the English copy; about.html's script moves it to the shown copy
            cid = ' id="credits"' if T is str else ""
            out.append(f'<ul class="credits"{cid}>' +"".join(f"<li>{inline(T(x).replace('{body_font}', bf))}</li>" for x in s["list"]) + "</ul>")
    links = " · ".join(f'<a href="{html.escape(l["url"])}" target="_blank" rel="noopener">{html.escape(l["text"])}</a>'
                       for l in a.get("links", []))
    out.append(f'<footer><p>{made_by(a)}</p>{f"<p>{links}</p>" if links else ""}<p class="legal">{legal_links(cfg)}</p>'
               f'<p class="back"><a href="./">{html.escape(a["back"])}</a></p></footer>')
    return "\n" + "\n".join(out) + "\n"


def lang_switch(cfg: dict[str, Any]) -> str:
    """EN | DE switch of the text pages (same look as the map's #langSw, page.css); the choice is shared with the map (TFL)."""
    S = cfg["i18n"]["switch"]
    return ('<div id="langSw" role="group" aria-label="language" data-i18n>'
            f'<button type="button" data-l="en" lang="en">{html.escape(S["en"])}</button>'
            f'<button type="button" data-l="de" lang="de">{html.escape(S["de"])}</button></div>'
            '<script>(function(){var bs=document.querySelectorAll("#langSw button"),i;'
            'function mark(){for(i=0;i<bs.length;i++){var on=bs[i].getAttribute("data-l")===TFL.lang;bs[i].className=on?"on":"";'
            'bs[i].setAttribute("aria-pressed",on?"true":"false")}}'
            'document.getElementById("langSw").addEventListener("click",function(e){var b=e.target.closest("button");'
            'if(b)TFL.set(b.getAttribute("data-l"))});TFL.on(mark);mark()})();</script>')


def parts(cfg: dict[str, Any], district: str, page: str, progress_ui: str | None = None,
          bg_ui: str | None = None) -> dict[str, str]:
    a, L = cfg["ui"]["about"], cfg["ui"]["loader"]
    ad = {**a, "made_by": de(cfg, a["made_by"])}
    F = cfg["ui"].get("feedback") or {}
    on = bool(F.get("enabled")) and page == "index.html"
    fb = F["text"]["heart"] if on else ""   # feedback box: the ❤ is its button
    fl = F["text"]["link"] if on and F.get("link") else ""   # + "say hi" link (owner 2026-12-18, try)
    place = str(F.get("link_place", "a"))
    if place not in ("a", "b"):
        raise SystemExit(f"ui.feedback.link_place must be a or b, not {place!r}")
    p = {"head": head(cfg, district, page, bg_ui), "title": html.escape(a["title"]),
         "tagline": dual(inline(a["tagline"]), inline(de(cfg, a["tagline"]))),
         "made_by": dual(made_by(a, fb), made_by(ad, de(cfg, fb) if fb else "")),
         "hi_place": place,
         "hi_hd": say_hi(fl, de(cfg, fl), "fbb") if fl else "", "hi_by": say_hi(fl, de(cfg, fl), "fba") if fl else "",
         "feedback_btn": feedback_btn(F["text"]["button"]) if on and F.get("button") else "",
         "chip_about": html.escape(a["chip_about"]),
         "chip_label": html.escape(a["chip_about_label"]), "loader_text": dual(html.escape(L["text"]), html.escape(de(cfg, L["text"]))),
         "lang_en": html.escape(cfg["i18n"]["switch"]["en"]), "lang_de": html.escape(cfg["i18n"]["switch"]["de"]),
         "loader_pass": str(int(L["pass_ms"])), "recenter_title": html.escape(cfg["ui"]["recenter"]["title"]), "dice_title": html.escape(cfg["ui"]["dice"]["title"]),
         "locate_title": html.escape(cfg["ui"]["locate"]["title"]), "legal_links": legal_links(cfg)}
    if page == "about.html" or page in LEGAL:
        p["lang_sw"] = lang_switch(cfg)
    if page == "about.html":
        p["about"] = about_body(cfg, district, progress_ui)
    if page in LEGAL:
        p["legal"] = legal_body(cfg, page)
    return p


def render_page(cfg: dict[str, Any], district: str, page: str, progress_ui: str | None = None,
                bg_ui: str | None = None) -> str:
    src = (path(cfg, "web") / page).read_text(encoding="utf-8")
    P = parts(cfg, district, page, progress_ui, bg_ui)
    out = ATTR_MARK.sub(lambda m: m[1] + P[m[2]] if m[2] in P else m[0], src)
    out = MARK.sub(lambda m: f"<!--tf:{m[1]}-->{P[m[1]]}<!--/tf-->" if m[1] in P else m[0], out)
    return version_refs(cfg, out)
