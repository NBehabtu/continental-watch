#!/usr/bin/env python3
"""Builds the data files for Continental Watch.

Runs in GitHub Actions every 30 minutes (see .github/workflows/pages.yml) and writes:
  data/news.json    headlines from every feed listed in index.html (FEEDS block)
  data/events.json  GDELT conflict and unrest events in Africa, last 24 hours
  data/air.json     military aircraft over Africa from adsb.lol
  data/meta.json    when it ran and which sources answered

Standard library only. Any source that fails is recorded in meta.json and skipped;
the page then falls back to fetching that source itself.
"""
import csv
import html
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "_site", "data")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36 ContinentalWatch/1.0"
NOW = datetime.now(timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)


def get(url, timeout=25, binary=False):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    return data if binary else data.decode("utf-8", "replace")


def ms(dt):
    return int(dt.timestamp() * 1000)


# ---------- news feeds ----------
def feeds_from_index():
    src = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    block = src.split("/*FEEDS*/", 1)[1].split("/*END FEEDS*/", 1)[0]
    rows = re.findall(r"\['([^']+)','([^']+)','([^']+)','(af|in|an|w)','(en|fr)',([0-2])(?:,'[A-Z]{3}')?\]", block)
    return [{"id": r[0], "name": r[1], "url": r[2]} for r in rows]


TAG = re.compile(r"<[^>]+>")
SPACE = re.compile(r"\s+")


def clean(s, limit=None):
    s = html.unescape(TAG.sub(" ", html.unescape(s or "")))
    s = SPACE.sub(" ", s).strip()
    s = re.sub(r"The post .* appeared first on .*$", "", s, flags=re.I).strip()
    s = re.sub(r"(Continue reading|Read more)\.*\s*$", "", s, flags=re.I).strip()
    if limit and len(s) > limit:
        s = s[: limit - 1].rsplit(" ", 1)[0] + "…"
    return s


def parse_date(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d
    except (TypeError, ValueError, IndexError):
        pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def local(tag):
    return tag.rsplit("}", 1)[-1]


def first(el, names, attr_link=False):
    for c in el:
        n = local(c.tag)
        if n in names:
            if n == "link" and c.get("href") and c.get("rel", "alternate") == "alternate":
                return c.get("href")
            if c.text and c.text.strip():
                return c.text.strip()
    return ""


MRSS = "{http://search.yahoo.com/mrss/}"
IMG_IN_HTML = re.compile(r"""<img[^>]+src=["']([^"']+)["']""", re.I)


def image_of(it, desc):
    best, best_w = "", -1
    for c in it.iter():
        tag = c.tag if isinstance(c.tag, str) else ""
        url = c.get("url") or ""
        if tag in (MRSS + "content", MRSS + "thumbnail") and url:
            if c.get("medium") not in (None, "image") and not re.search(r"\.(jpe?g|png|webp)", url, re.I):
                continue
            w = int(c.get("width") or 0)
            if w > best_w:
                best, best_w = url, w
        elif local(tag) == "enclosure" and url and (c.get("type") or "").startswith("image"):
            if best_w < 0:
                best, best_w = url, 0
    if not best:
        m = IMG_IN_HTML.search(desc or "")
        best = m.group(1) if m else ""
    return best if best.startswith("https://") else ""


def author_of(it):
    for c in it:
        n = local(c.tag)
        if n == "creator" and c.text:
            return c.text.strip()
        if n == "author":
            name = first(c, ("name",))
            return (name or (c.text or "")).strip()
    return ""


def parse_feed(raw):
    items = []
    try:
        root = ET.fromstring(raw)
        for it in root.iter():
            if local(it.tag) not in ("item", "entry"):
                continue
            x = first(it, ("description", "summary", "encoded", "content"))
            items.append({
                "t": first(it, ("title",)),
                "u": first(it, ("link",)) or first(it, ("guid", "id")),
                "d": first(it, ("pubDate", "date", "published", "updated", "issued")),
                "x": x,
                "i": image_of(it, x),
                "a": author_of(it),
            })
    except ET.ParseError:
        # Lenient fallback for feeds with broken XML.
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        for block in re.findall(r"<item[\s>].*?</item>", text, flags=re.S | re.I):
            def g(tag):
                m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", block, flags=re.S | re.I)
                v = m.group(1) if m else ""
                return re.sub(r"^<!\[CDATA\[|\]\]>$", "", v.strip())
            items.append({"t": g("title"), "u": g("link"), "d": g("pubDate") or g("dc:date"), "x": g("description")})
    return items


def fetch_feed(f):
    try:
        raw = get(f["url"], 25, binary=True)
        out = []
        for it in parse_feed(raw)[:25]:
            t = clean(it["t"])
            u = (it["u"] or "").strip()
            if not t or not u.startswith("http"):
                continue
            d = parse_date(it["d"])
            row = {"u": u, "t": t, "x": clean(it["x"], 260), "d": ms(d) if d else NOW_MS, "f": f["id"]}
            if it.get("i"):
                row["i"] = it["i"]
            if it.get("a") and not it["a"].startswith("http"):
                row["a"] = clean(it["a"])[:80]
            out.append(row)
        if not out:
            raise ValueError("no items")
        return f["id"], {"ok": True, "n": len(out)}, out
    except Exception as e:  # noqa: BLE001 - one bad feed must not stop the rest
        return f["id"], {"ok": False, "err": str(e)[:120]}, []


# Feeds that publish no images: read each article's own preview image (og:image), the one
# shown when the link is shared, and cache it between runs (.cache is kept by actions/cache).
OG_FEEDS = {"aljazeera", "eco_mea", "eco_intl", "eco_leaders", "dw_top", "npr_world", "wapo_world"}
OG_TAG = re.compile(r"""<meta[^>]+(?:property|name)=["'](?:og:image|twitter:image)(?::src)?["'][^>]*>""", re.I)
OG_CONTENT = re.compile(r"""content=["']([^"']+)["']""", re.I)
CACHE = os.path.join(ROOT, ".cache", "og.json")


def og_image(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            head = r.read(400_000).decode("utf-8", "replace")
    except urllib.error.HTTPError:
        return url, ""          # refused or gone: don't ask again
    except Exception:  # noqa: BLE001
        return url, None        # network trouble: try again next run
    for m in OG_TAG.finditer(head):
        c = OG_CONTENT.search(m.group(0))
        if c:
            img = html.unescape(c.group(1)).strip()
            if img.startswith("//"):
                img = "https:" + img
            if img.startswith("https://"):
                return url, img
    return url, ""


def add_preview_images(items):
    try:
        cache = json.load(open(CACHE, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        cache = {}
    todo = [it["u"] for it in items if it["f"] in OG_FEEDS and not it.get("i") and it["u"] not in cache][:180]
    with ThreadPoolExecutor(6) as ex:
        for u, img in ex.map(og_image, todo):
            if img is not None:
                cache[u] = img
    found = 0
    for it in items:
        if not it.get("i") and cache.get(it["u"]):
            it["i"] = cache[it["u"]]
            found += 1
    current = {it["u"] for it in items}
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    with open(CACHE, "w", encoding="utf-8") as fh:
        json.dump({u: v for u, v in cache.items() if u in current}, fh)
    per = {}
    for it in items:
        if it["f"] in OG_FEEDS:
            p = per.setdefault(it["f"], [0, 0])
            p[0] += 1
            p[1] += 1 if it.get("i") else 0
    print("preview images:", ", ".join(f"{k} {v[1]}/{v[0]}" for k, v in sorted(per.items())), f"· fetched {len(todo)} new pages")
    return found


def build_news():
    feeds = feeds_from_index()
    stats, items = {}, []
    with ThreadPoolExecutor(8) as ex:
        for fid, st, out in ex.map(fetch_feed, feeds):
            stats[fid] = st
            items.extend(out)
    items.sort(key=lambda i: -i["d"])
    try:
        add_preview_images(items)
    except Exception as e:  # noqa: BLE001
        print("preview images failed:", e)
    return items, stats


# ---------- GDELT conflict and unrest events ----------
# FIPS 10-4 country codes used by GDELT, mapped to ISO 3166 alpha-3.
FIPS = {
    "AG": "DZA", "AO": "AGO", "BN": "BEN", "BC": "BWA", "UV": "BFA", "BY": "BDI", "CM": "CMR", "CV": "CPV",
    "CT": "CAF", "CD": "TCD", "CN": "COM", "CF": "COG", "CG": "COD", "IV": "CIV", "DJ": "DJI", "EG": "EGY",
    "EK": "GNQ", "ER": "ERI", "WZ": "SWZ", "ET": "ETH", "GB": "GAB", "GA": "GMB", "GH": "GHA", "GV": "GIN",
    "PU": "GNB", "KE": "KEN", "LT": "LSO", "LI": "LBR", "LY": "LBY", "MA": "MDG", "MI": "MWI", "ML": "MLI",
    "MR": "MRT", "MP": "MUS", "MO": "MAR", "MZ": "MOZ", "WA": "NAM", "NG": "NER", "NI": "NGA", "RW": "RWA",
    "TP": "STP", "SG": "SEN", "SE": "SYC", "SL": "SLE", "SO": "SOM", "SF": "ZAF", "OD": "SSD", "SU": "SDN",
    "TZ": "TZA", "TO": "TGO", "TS": "TUN", "UG": "UGA", "WI": "ESH", "ZA": "ZMB", "ZI": "ZWE",
}
# CAMEO root codes kept: protest, coerce, assault, fight, unconventional mass violence.
ROOTS = {"14", "17", "18", "19", "20"}
GDELT = "https://storage.googleapis.com/data.gdeltproject.org/gdeltv2/"


def slug_title(u):
    p = urllib.parse.urlparse(u)
    segs = [s for s in p.path.split("/") if s]
    best = ""
    for s in segs:
        s = re.sub(r"\.(s?html?|php|aspx?|cms)$", "", s, flags=re.I)
        words = [w for w in re.split(r"[-_+]+", s) if w and not re.fullmatch(r"[0-9a-f]{6,}|\d+", w, flags=re.I)]
        if len(words) > len(best.split()):
            best = " ".join(words)
    if len(best.split()) < 3:
        return ""
    best = urllib.parse.unquote(best)
    return best[:1].upper() + best[1:]


def build_events(hours=24):
    last = get(GDELT + "lastupdate.txt", 20)
    m = re.search(r"(\d{14})\.export\.CSV\.zip", last)
    if not m:
        raise ValueError("no export listed")
    latest = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    names = [(latest - timedelta(minutes=15 * i)).strftime("%Y%m%d%H%M%S") + ".export.CSV.zip" for i in range(hours * 4)]

    def one(n):
        try:
            return get(GDELT + n, 40, binary=True)
        except Exception:  # noqa: BLE001
            return None

    agg, ok = {}, 0
    with ThreadPoolExecutor(8) as ex:
        blobs = list(ex.map(one, names))
    for b in blobs:
        if not b:
            continue
        try:
            z = zipfile.ZipFile(io.BytesIO(b))
            with z.open(z.namelist()[0]) as fh:
                for row in csv.reader(io.TextIOWrapper(fh, "utf-8", errors="replace"), delimiter="\t"):
                    if len(row) < 61 or row[28] not in ROOTS:
                        continue
                    iso = FIPS.get(row[53])
                    if not iso or row[51] == "1":  # skip events placed only at a country's centre
                        continue
                    try:
                        lat, lon = float(row[56]), float(row[57])
                    except ValueError:
                        continue
                    key = (round(lat, 2), round(lon, 2), row[28])
                    a = agg.get(key)
                    if a is None:
                        a = agg[key] = {"lat": round(lat, 3), "lon": round(lon, 3), "iso": iso, "place": row[52][:90],
                                        "type": row[28], "n": 0, "m": 0, "urls": [], "last": ""}
                    a["n"] += 1
                    a["m"] += int(row[31]) if row[31].isdigit() else 0
                    u = row[60].strip()
                    if u.startswith("http") and u not in a["urls"] and len(a["urls"]) < 6:
                        a["urls"].append(u)
                    a["last"] = max(a["last"], row[59])
            ok += 1
        except (zipfile.BadZipFile, OSError, IndexError):
            continue
    if not ok:
        raise ValueError("no export files downloaded")
    events = sorted(agg.values(), key=lambda a: -a["m"])[:900]
    for a in events:
        a["arts"] = [{"u": u, "t": slug_title(u), "s": urllib.parse.urlparse(u).netloc.removeprefix("www.")} for u in a.pop("urls")]
        try:
            a["last"] = ms(datetime.strptime(a["last"], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc))
        except ValueError:
            a["last"] = NOW_MS
    return events, ok, len(names)


# ---------- military aircraft ----------
def in_africa(lat, lon):
    if not (-38 <= lat <= 37.6 and -26 <= lon <= 58):
        return False
    if lon > 34.5 and lat > 29.5:   # Levant, Iraq
        return False
    if lon > 43 and lat > 12.6:     # Arabian Peninsula, Gulf
        return False
    if lon > 39.6 and lat > 16.5:   # Saudi Red Sea coast
        return False
    return True


AIR_SOURCES = ["https://api.adsb.lol/v2/mil", "https://opendata.adsb.fi/api/v2/mil"]


def build_air():
    raw, seen, now, used = [], set(), None, []
    for src in AIR_SOURCES:
        try:
            j = json.loads(get(src, 25))
        except Exception as e:  # noqa: BLE001
            print(f"aircraft source failed: {src}: {str(e)[:80]}")
            continue
        used.append(src)
        now = now or j.get("now")
        for a in j.get("ac", j.get("aircraft", [])):
            h = str(a.get("hex", "")).lower()
            if h and h not in seen:
                seen.add(h)
                raw.append(a)
    if not used:
        raise ValueError("no aircraft source answered")
    if isinstance(now, (int, float)) and now < 1e11:
        now = int(now * 1000)
    j = {"ac": raw, "now": now}
    out = []
    for a in j.get("ac", []):
        lat, lon = a.get("lat"), a.get("lon")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or not in_africa(lat, lon):
            continue
        out.append({
            "hex": a.get("hex", ""), "flight": (a.get("flight") or "").strip(), "t": a.get("t") or "",
            "r": a.get("r") or "", "lat": round(lat, 4), "lon": round(lon, 4),
            "alt": a.get("alt_baro"), "gs": a.get("gs"), "track": a.get("track"), "seen": a.get("seen"),
        })
    print(f"military aircraft worldwide: {len(raw)} from {len(used)} source(s), over Africa: {len(out)}")
    return out, j.get("now") or NOW_MS


# ---------- NPR podcasts ----------
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


def pods_from_index():
    src = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    block = src.split("/*PODS*/", 1)[1].split("/*END PODS*/", 1)[0]
    return [{"id": a, "name": b, "url": c} for a, b, c in re.findall(r"\['([a-z0-9]+)','([^']+)','(https://[^']+)'\]", block)]


def seconds(v):
    v = (v or "").strip()
    if v.isdigit():
        return int(v)
    total = 0
    for part in v.split(":"):
        if not part.isdigit():
            return 0
        total = total * 60 + int(part)
    return total


def fetch_pod(p):
    try:
        ch = ET.fromstring(get(p["url"], 25, binary=True)).find("channel")
        img = next((c.get("href") for c in ch if c.tag == ITUNES + "image" and c.get("href")), "") or (ch.findtext("image/url") or "")
        eps = []
        for it in ch.findall("item")[:15]:
            enc = it.find("enclosure")
            audio = (enc.get("url") if enc is not None else "") or ""
            if not audio.startswith("https://"):
                continue
            d = parse_date(it.findtext("pubDate"))
            ep = {"t": clean(it.findtext("title")), "d": ms(d) if d else NOW_MS, "a": audio,
                  "dur": seconds(it.findtext(ITUNES + "duration")),
                  "x": clean(it.findtext(ITUNES + "summary") or it.findtext("description"), 280),
                  "u": (it.findtext("link") or "").strip()}
            ii = it.find(ITUNES + "image")
            if ii is not None and (ii.get("href") or "").startswith("https://"):
                ep["img"] = ii.get("href")
            eps.append(ep)
        if not eps:
            raise ValueError("no episodes")
        return {"id": p["id"], "name": p["name"], "img": img if img.startswith("https://") else "", "eps": eps}, None
    except Exception as e:  # noqa: BLE001
        return None, f"{p['id']}: {str(e)[:100]}"


def build_podcasts():
    shows, errs = [], []
    with ThreadPoolExecutor(4) as ex:
        for show, err in ex.map(fetch_pod, pods_from_index()):
            if show:
                shows.append(show)
            else:
                errs.append(err)
    for e in errs:
        print("podcast failed:", e)
    if not shows:
        raise ValueError("no podcast feed answered")
    return shows


def write(name, obj):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))


def main():
    os.makedirs(OUT, exist_ok=True)
    meta = {"generated": NOW.isoformat(), "gen_ms": NOW_MS}
    t0 = time.time()
    try:
        items, stats = build_news()
        write("news.json", {"items": items})
        meta["feeds"] = stats
    except Exception as e:  # noqa: BLE001
        meta["feeds"] = {}
        meta["news_err"] = str(e)[:200]
    try:
        events, ok, total = build_events()
        write("events.json", {"events": events})
        meta["events"] = {"ok": True, "n": len(events), "files": ok, "of": total}
    except Exception as e:  # noqa: BLE001
        meta["events"] = {"ok": False, "err": str(e)[:200]}
    try:
        ac, now = build_air()
        write("air.json", {"ac": ac, "now": now})
        meta["air"] = {"ok": True, "n": len(ac), "now": now}
    except Exception as e:  # noqa: BLE001
        meta["air"] = {"ok": False, "err": str(e)[:200]}
    try:
        shows = build_podcasts()
        write("podcasts.json", {"shows": shows})
        meta["pods"] = {"ok": True, "n": len(shows)}
    except Exception as e:  # noqa: BLE001
        meta["pods"] = {"ok": False, "err": str(e)[:200]}
    meta["seconds"] = round(time.time() - t0, 1)
    write("meta.json", meta)
    ok_feeds = sum(1 for s in meta["feeds"].values() if s.get("ok"))
    for fid, st in meta["feeds"].items():
        if not st.get("ok"):
            print(f"feed failed: {fid}: {st.get('err')}")
    print(f"feeds {ok_feeds}/{len(meta['feeds'])} · events {meta['events']} · air {meta['air']} · podcasts {meta['pods']} · {meta['seconds']}s")


if __name__ == "__main__":
    main()
