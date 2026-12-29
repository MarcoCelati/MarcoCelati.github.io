#!/usr/bin/env python3
"""
Commodity Atlas: daily market data update.

Downloads free, public commodity prices and writes data/market.json, which the
website's trackers read. The EIA price history needs a free API key in the
EIA_API_KEY environment variable (https://www.eia.gov/opendata/register.php). Run it with

    pip install -r scripts/requirements.txt
    python scripts/update_data.py

or let the GitHub Actions workflow in .github/workflows/ run it every day.

Sources
  * U.S. EIA spot price history (daily prices, published weekly)
      https://www.eia.gov/dnav/pet/pet_pri_spt_s1_d.htm
  * U.S. EIA daily prices page (previous business day's close)
      https://www.eia.gov/todayinenergy/prices.php
  * U.S. EIA weekly natural gas storage and Cushing crude stocks
  * World Bank Commodity Price Data, "Pink Sheet" (monthly)
      https://www.worldbank.org/en/research/commodity-markets
  * USDA Economic Research Service, U.S. Bioenergy Statistics (monthly)
      https://www.ers.usda.gov/data-products/us-bioenergy-statistics

Nothing is lost when a source is down: the previous values in market.json are
kept and the failure is recorded under "sources" so the site can say so.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "market.json"

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36 CommodityAtlasData/1.0")
# EIA refuses a script posing as a browser, so tell it plainly who is calling
API_UA = "CommodityDashboard/1.0 (+https://marcocelati.github.io)"

DAILY_START = dt.date(2015, 1, 1)     # how much daily history the site keeps
WEEKLY_START = dt.date(2004, 1, 1)
MONTHLY_START = "2000-01"
LONG_MONTHLY_START = {"urea": "1960-01", "wheat": "1960-01"}   # the urea-to-wheat tracker uses all World Bank history
SNAP_KEEP_DAYS = 150                  # raw values from the daily page
SPARK_KEEP_DAYS = 1100                # spark spread history (built up day by day)
HEAT_RATE = 7.0                       # MMBtu/MWh, the heat rate EIA uses for its spark spreads

# --------------------------------------------------------------------------
# What to download
# --------------------------------------------------------------------------

# key: (EIA category, series id, name, unit, decimals)
EIA_DAILY = {
    "wti":      ("pet", "RWTC", "WTI crude oil, Cushing, spot", "$/bbl", 2),
    "brent":    ("pet", "RBRTE", "Brent crude oil, spot", "$/bbl", 2),
    "gas_nyh":  ("pet", "EER_EPMRU_PF4_Y35NY_DPG", "Gasoline, New York Harbor, spot", "$/gal", 3),
    "gas_gc":   ("pet", "EER_EPMRU_PF4_RGC_DPG", "Gasoline, U.S. Gulf Coast, spot", "$/gal", 3),
    "ulsd_nyh": ("pet", "EER_EPD2DXL0_PF4_Y35NY_DPG", "Ultra-low-sulfur diesel, New York Harbor, spot", "$/gal", 3),
    "ulsd_gc":  ("pet", "EER_EPD2DXL0_PF4_RGC_DPG", "Ultra-low-sulfur diesel, U.S. Gulf Coast, spot", "$/gal", 3),
    "ho_nyh":   ("pet", "EER_EPD2F_PF4_Y35NY_DPG", "No. 2 heating oil, New York Harbor, spot", "$/gal", 3),
    "jet_gc":   ("pet", "EER_EPJK_PF4_RGC_DPG", "Jet fuel, U.S. Gulf Coast, spot", "$/gal", 3),
    "propane":  ("pet", "EER_EPLLPA_PF4_Y44MB_DPG", "Propane, Mont Belvieu, spot", "$/gal", 3),
    "hh":       ("ng", "RNGWHHD", "Natural gas, Henry Hub, spot", "$/MMBtu", 3),
}

EIA_WEEKLY = {
    "storage": ("ng", "NW2_EPG0_SWO_R48_BCF", "Working gas in storage, Lower 48", "Bcf", 0),
    "cushing": ("pet", "W_EPC0_SAX_YCUOK_MBBL", "Crude oil stocks at Cushing, Oklahoma", "million bbl", 3),
}

# Rows on EIA's daily prices page -> series keys above (or extra page-only keys).
# Product names are matched without their units, e.g. "Crude Oil ($/barrel)" -> "crude oil".
PAGE_ROWS = {
    ("crude oil", "wti"): "wti",
    ("crude oil", "brent"): "brent",
    ("crude oil", "louisiana light"): "lls",
    ("gasoline", "ny harbor"): "gas_nyh",        # the page quotes RBOB; history is conventional gasoline
    ("gasoline", "gulf coast"): "gas_gc",
    ("heating oil", "ny harbor"): "ho_nyh",
    ("3:2:1 crack spread", "gulf coast"): "eia_crack_gc",
    ("low-sulfur diesel", "ny harbor"): "ulsd_nyh",
    ("low-sulfur diesel", "gulf coast"): "ulsd_gc",
    ("propane", "mont belvieu, tx"): "propane",
}
# Page rows that quote exactly the same product as the history. The others (RBOB vs
# conventional gasoline, Henry Hub "for delivery today") are only used once at least
# three overlapping days let the script measure and remove the difference.
PAGE_SAME_PRODUCT = {"wti", "brent", "ulsd_nyh", "ulsd_gc", "ho_nyh", "propane"}

# World Bank Pink Sheet columns (matched after removing asterisks and spaces)
WORLD_BANK = {
    "wb_brent":  ("Crude oil, Brent", "Brent crude oil (monthly average)", "$/bbl"),
    "wb_wti":    ("Crude oil, WTI", "WTI crude oil (monthly average)", "$/bbl"),
    "ttf":       ("Natural gas, Europe", "Natural gas, Europe (TTF)", "$/MMBtu"),
    "hh_m":      ("Natural gas, US", "Natural gas, U.S. (Henry Hub)", "$/MMBtu"),
    "lng_japan": ("Liquefied natural gas, Japan", "LNG, Japan import price", "$/MMBtu"),
    "coal_au":   ("Coal, Australian", "Thermal coal, Australia (Newcastle)", "$/t"),
    "urea":      ("Urea", "Urea, Middle East", "$/t"),
    "dap":       ("DAP", "DAP, U.S. Gulf", "$/t"),
    "potash":    ("Potassium chloride", "Potash (potassium chloride)", "$/t"),
    "phosrock":  ("Phosphate rock", "Phosphate rock, Morocco", "$/t"),
    "maize":     ("Maize", "Corn (maize), U.S. Gulf", "$/t"),
    "wheat":     ("Wheat, US HRW", "Wheat, U.S. hard red winter", "$/t"),
    "soybeans":  ("Soybeans", "Soybeans", "$/t"),
    "soymeal":   ("Soybean meal", "Soybean meal", "$/t"),
    "soyoil":    ("Soybean oil", "Soybean oil", "$/t"),
    "palm":      ("Palm oil", "Palm oil", "$/t"),
    "sugar":     ("Sugar, world", "Sugar, world (ICE No. 11)", "$/kg"),
    "beef":      ("Beef", "Beef", "$/kg"),
}
WORLD_BANK_PAGE = "https://www.worldbank.org/en/research/commodity-markets"

ERS_PAGE = "https://www.ers.usda.gov/data-products/us-bioenergy-statistics"

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def log(msg: str) -> None:
    print(msg, flush=True)


def fetch(url: str, tries: int = 3, timeout: int = 60) -> bytes:
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": API_UA if url.startswith(("https://api.eia.gov/", "https://www.eia.gov/")) else UA,
                                                        "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if not data:
                raise ValueError("empty response")
            return data
        except Exception as exc:  # noqa: BLE001 - report any network problem
            last = exc
            if isinstance(exc, urllib.error.HTTPError):   # keep the server's explanation
                reason = " ".join(exc.read(300).decode("utf-8", "replace").split())
                key = os.environ.get("EIA_API_KEY", "").strip()
                last = f"{exc} {reason.replace(key, '***') if key else reason}"
            time.sleep(2 * (attempt + 1))
    # never let the API key reach logs or market.json, which are public
    safe = re.sub(r"api_key=[^&]*", "api_key=***", url)
    raise RuntimeError(f"could not download {safe}: {last}")


def to_float(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip().replace(",", "")
    if s in ("", "…", "...", "NA", "na", "n.a.", "--", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def iso(d: dt.date) -> str:
    return d.isoformat()


def parse_iso(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def prev_weekday(d: dt.date) -> dt.date:
    d -= dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def encode_dated(points, decimals):
    """[(date, value)] -> {"start", "dd" (day gaps), "v"}; compact and easy to decode."""
    points = sorted(points)
    if not points:
        return {"start": None, "dd": [], "v": []}
    start = points[0][0]
    dd, v, prev = [], [], start
    for d, val in points:
        dd.append((d - prev).days)
        v.append(round(val, decimals))
        prev = d
    dd[0] = 0
    return {"start": iso(start), "dd": dd, "v": v}


def decode_dated(enc):
    if not enc or not enc.get("start"):
        return []
    d = parse_iso(enc["start"])
    out = []
    for gap, val in zip(enc["dd"], enc["v"]):
        d = d + dt.timedelta(days=gap)
        out.append((d, val))
    return out


def month_key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def months_between(a: str, b: str) -> int:
    ya, ma = map(int, a.split("-"))
    yb, mb = map(int, b.split("-"))
    return (yb - ya) * 12 + (mb - ma)


def add_months(key: str, n: int) -> str:
    y, m = map(int, key.split("-"))
    total = y * 12 + (m - 1) + n
    return month_key(total // 12, total % 12 + 1)


def encode_monthly(points: dict, decimals=3):
    """{"YYYY-MM": value} -> {"start", "v"} with one value per month (None for gaps)."""
    keys = sorted(k for k, v in points.items() if v is not None)
    if not keys:
        return {"start": None, "v": []}
    start, end = keys[0], keys[-1]
    v = []
    for i in range(months_between(start, end) + 1):
        val = points.get(add_months(start, i))
        v.append(None if val is None else round(val, decimals))
    return {"start": start, "v": v}


# --------------------------------------------------------------------------
# EIA
# --------------------------------------------------------------------------

def eia_history(cat: str, sid: str, freq: str, max_age: int | None = 30):
    """One EIA series from the official API, oldest first."""
    key = os.environ.get("EIA_API_KEY", "").strip()
    if not key:
        raise RuntimeError("EIA_API_KEY is not set")
    query = urllib.parse.urlencode({
        "api_key": key, "sort[0][column]": "period", "sort[0][direction]": "desc", "length": 5000})
    series = f"{'PET' if cat == 'pet' else 'NG'}.{sid}.{freq.upper()}"
    rows = json.loads(fetch(f"https://api.eia.gov/v2/seriesid/{series}?{query}"))["response"]["data"]
    out = []
    for row in rows:
        v = to_float(row.get("value"))
        if v is not None:
            out.append((parse_iso(row["period"]), v))
    out.sort()
    if len(out) < 100:
        raise ValueError(f"{sid}: only {len(out)} rows")
    if max_age is not None and (dt.date.today() - out[-1][0]).days > max_age:
        raise ValueError(f"{sid}: newest value is {out[-1][0]}, too old")
    return out


class _TableParser(HTMLParser):
    """Collects every <table> as a list of rows of cell text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self._stack, self._row, self._cell = [], [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append([])
        elif tag == "tr" and self._stack:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None and self._stack:
            if any(c for c in self._row):
                self._stack[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def _norm(label: str) -> str:
    label = re.sub(r"\(.*?\)", "", label or "")
    return re.sub(r"\s+", " ", label).strip().lower()


def eia_daily_page():
    """Parse EIA's daily prices page. Returns the close date, petroleum rows and spark rows."""
    raw = fetch("https://www.eia.gov/todayinenergy/prices.php").decode("utf-8", "replace")
    parser = _TableParser()
    parser.feed(raw)
    tables = parser.tables

    petro = next((t for t in tables if t and "Wholesale Spot Petroleum Prices" in " ".join(t[0])), None)
    if not petro:
        raise ValueError("petroleum price table not found")
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{2,4})\s*Close", " ".join(petro[0]))
    if not m:
        raise ValueError("close date not found")
    mo, day, yr = (int(x) for x in m.groups())
    close = dt.date(yr + 2000 if yr < 100 else yr, mo, day)

    rows, product = {}, None
    for cells in petro[1:]:
        if len(cells) == 1:            # section header such as "Retail Petroleum Prices"
            product = None
            continue
        if cells[0].lower() == "product":
            continue
        if len(cells) >= 4:
            product, area, price, pct = cells[0], cells[1], cells[2], cells[3]
        elif len(cells) == 3 and product:
            area, price, pct = cells
        else:
            continue
        key = PAGE_ROWS.get((_norm(product), _norm(area)))
        if not key:
            continue
        p = to_float(price)
        if p is None:
            continue
        rows[key] = (p, to_float(pct.replace("+", "")) if pct else None)
    if "wti" not in rows or "brent" not in rows:
        log(f"petroleum table as received: {petro[:8]}")
        raise ValueError(f"WTI/Brent rows missing; table starts {petro[:4]}"[:290])

    spark = []
    spark_table = next((t for t in tables if any("Spark Spread" in c for r in t[:3] for c in r)), None)
    point_table = next((t for t in tables if t and "Gas Point Used" in " ".join(t[0])), None)
    if spark_table:
        data_rows = [r for r in spark_table if len(r) >= 6 and to_float(r[1]) is not None]
        points = [r for r in (point_table or [])[1:] if len(r) >= 3]
        for i, r in enumerate(data_rows):
            region = r[0]
            gas_pt = power_pt = ""
            if i < len(points) and points[i][0][:4].lower() == region[:4].lower():
                gas_pt, power_pt = points[i][1], points[i][2]
            spark.append({
                "name": region, "gasPoint": gas_pt, "powerPoint": power_pt,
                "gas": to_float(r[1]), "gasPct": to_float(r[2].replace("+", "")),
                "power": to_float(r[3]), "powerPct": to_float(r[4].replace("+", "")),
                "spark": to_float(r[5]),
            })
    hub = next((s for s in spark if "henry hub" in s["gasPoint"].lower()), None)
    if hub and hub["gas"] is not None:
        rows["hh"] = (hub["gas"], hub["gasPct"])
    return close, rows, spark


# --------------------------------------------------------------------------
# World Bank and USDA
# --------------------------------------------------------------------------

def world_bank():
    import openpyxl
    page = fetch(WORLD_BANK_PAGE).decode("utf-8", "replace")
    links = re.findall(r'https?://[^"\']*CMO-Historical-Data-Monthly\.xlsx', page)
    if not links:
        raise ValueError("Pink Sheet download link not found")
    book = openpyxl.load_workbook(io.BytesIO(fetch(links[0])), read_only=True, data_only=True)
    sheet = book["Monthly Prices"]
    rows = list(sheet.iter_rows(values_only=True))
    published = next((str(r[0]).replace("Updated on", "").strip() for r in rows[:6]
                      if r and r[0] and "Updated" in str(r[0])), "")
    header_i = next(i for i, r in enumerate(rows[:12]) if r and any(str(c or "").startswith("Crude oil") for c in r))
    header = [re.sub(r"[*\s]+", " ", str(c or "")).strip() for c in rows[header_i]]
    cols = {}
    for key, (label, _name, _unit) in WORLD_BANK.items():
        idx = next((i for i, h in enumerate(header) if h.lower() == label.lower()), None)
        if idx is None:
            raise ValueError(f"column {label!r} not found")
        cols[key] = idx
    series = {k: {} for k in WORLD_BANK}
    for r in rows[header_i + 2:]:
        m = re.match(r"^(\d{4})M(\d{2})$", str(r[0] or ""))
        if not m:
            continue
        mk = f"{m.group(1)}-{m.group(2)}"
        if mk < min(MONTHLY_START, *LONG_MONTHLY_START.values()):
            continue
        for key, idx in cols.items():
            if mk < LONG_MONTHLY_START.get(key, MONTHLY_START):
                continue
            val = to_float(r[idx])
            if val is not None:
                series[key][mk] = val
    latest = max(max(s) for s in series.values() if s)
    return series, published, latest


def usda_ethanol():
    import openpyxl
    page = fetch(ERS_PAGE).decode("utf-8", "replace")
    m = re.search(r'href="([^"]*us-bioenergy-statistics\.xlsx[^"]*)"', page)
    if not m:
        raise ValueError("bioenergy workbook link not found")
    url = m.group(1)
    if url.startswith("/"):
        url = "https://www.ers.usda.gov" + url
    book = openpyxl.load_workbook(io.BytesIO(fetch(url)), read_only=True, data_only=True)
    sheet = book["Table014"]
    ethanol, corn, gasoline = {}, {}, {}
    updated = ""
    for r in sheet.iter_rows(values_only=True):
        if not r:
            continue
        if r[0] and "Updated" in str(r[0]):
            updated = str(r[0]).replace("Updated", "").strip(" .")
        year = to_float(r[0])
        mon = MONTHS.get(str(r[1] or "").strip()[:3].lower())
        if not year or not mon:
            continue
        mk = month_key(int(year), mon)
        if mk < MONTHLY_START:
            continue
        for store, idx in ((corn, 2), (ethanol, 3), (gasoline, 5)):
            val = to_float(r[idx]) if len(r) > idx else None
            if val is not None:
                store[mk] = val
    if len(ethanol) < 24:
        raise ValueError("too few ethanol prices")
    return {"ethanol": ethanol, "corn_farm": corn, "gasoline_rack": gasoline}, updated, max(ethanol)


# --------------------------------------------------------------------------
# Cushing stocks vs the WTI 1-2 month futures spread (history to April 2024)
# --------------------------------------------------------------------------

def cushing_analysis(cushing_weekly):
    """EIA stopped publishing NYMEX futures in April 2024. Their history still shows how
    the 1-2 month spread behaved at each level of Cushing stocks, which the site uses as
    a live signal for contango vs backwardation."""
    m1 = dict(eia_history("pet", "RCLC1", "d", max_age=None))  # ended 2024
    m2 = dict(eia_history("pet", "RCLC2", "d", max_age=None))  # ended 2024
    pairs = []
    for week_end, stocks in cushing_weekly:
        if week_end < dt.date(2010, 1, 1):
            continue
        days = [week_end - dt.timedelta(days=k) for k in range(5)]
        spreads = [m1[d] - m2[d] for d in days if d in m1 and d in m2]
        if spreads:
            pairs.append((week_end, stocks, statistics.mean(spreads)))
    if len(pairs) < 200:
        raise ValueError("too few Cushing/spread pairs")
    edges = [0, 20, 25, 30, 35, 40, 50, 60, 200]
    bins = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        sub = [p for p in pairs if lo <= p[1] < hi and abs(p[2]) < 15]  # drops April 2020's -$40 outlier
        if not sub:
            continue
        back = sum(1 for p in sub if p[2] > 0) / len(sub)
        bins.append({"lo": lo, "hi": hi, "n": len(sub), "back": round(back, 3),
                     "median": round(statistics.median(p[2] for p in sub), 3)})
    return {
        "pairs": [[iso(d), round(s, 2), round(sp, 3)] for d, s, sp in pairs],
        "bins": bins,
        "period": [iso(pairs[0][0]), iso(pairs[-1][0])],
    }


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main() -> int:
    old = {}
    if OUT.exists():
        try:
            old = json.loads(OUT.read_text())
        except Exception:  # noqa: BLE001
            old = {}
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    old_series = old.get("series", {})
    out = {"version": 1, "updated": old.get("updated"), "sources": {}, "series": {}}
    sources = out["sources"]

    def mark(name, ok, latest=None, error=None, **extra):
        prev = old.get("sources", {}).get(name, {})
        sources[name] = {
            "ok": ok, "latest": latest if ok else prev.get("latest"),
            "lastSuccess": now.isoformat() if ok else prev.get("lastSuccess"),
            "error": None if ok else str(error)[:300], **extra,
        }
        log(f"{'OK  ' if ok else 'FAIL'} {name}: {latest if ok else error}")

    def keep_old(keys):
        for k in keys:
            if k in old_series:
                out["series"][k] = old_series[k]

    # ---- EIA daily history (weekly releases) ----
    history = {}
    try:
        for key, (cat, sid, name, unit, dec) in EIA_DAILY.items():
            pts = [(d, v) for d, v in eia_history(cat, sid, "d") if d >= DAILY_START]
            history[key] = pts
        mark("eia_history", True, iso(max(p[-1][0] for p in history.values())))
    except Exception as exc:  # noqa: BLE001
        history = {}
        mark("eia_history", False, error=exc)

    # ---- EIA daily prices page (latest close) ----
    snaps = old.get("snap", {})
    spark = old.get("spark", {"regions": [], "h": {}})
    page = old.get("page")
    try:
        close, rows, spark_rows = eia_daily_page()
        prev_day = prev_weekday(close)
        for key, (price, pct) in rows.items():
            lst = {d: (v, f) for d, v, f in snaps.get(key, [])}
            lst[iso(close)] = (price, "")
            if pct is not None and pct > -100 and iso(prev_day) not in lst:
                lst[iso(prev_day)] = (round(price / (1 + pct / 100), 4), "derived")
            cutoff = iso(close - dt.timedelta(days=SNAP_KEEP_DAYS))
            snaps[key] = sorted([d, v, f] for d, (v, f) in lst.items() if d >= cutoff)
        regions = []
        for r in spark_rows:
            slug = re.sub(r"[^a-z0-9]+", "-", r["name"].lower()).strip("-")
            regions.append({"key": slug, "name": r["name"], "gasPoint": r["gasPoint"], "powerPoint": r["powerPoint"]})
            h = {row[0]: row for row in spark["h"].get(slug, [])}
            if None not in (r["gas"], r["power"], r["spark"]):
                h[iso(close)] = [iso(close), r["gas"], r["power"], r["spark"]]
                if r["gasPct"] is not None and r["powerPct"] is not None and iso(prev_day) not in h:
                    g0 = r["gas"] / (1 + r["gasPct"] / 100)
                    p0 = r["power"] / (1 + r["powerPct"] / 100)
                    h[iso(prev_day)] = [iso(prev_day), round(g0, 3), round(p0, 2), round(p0 - HEAT_RATE * g0, 2)]
            cutoff = iso(close - dt.timedelta(days=SPARK_KEEP_DAYS))
            spark["h"][slug] = sorted((row for d, row in h.items() if d >= cutoff), key=lambda x: x[0])
        if regions:
            spark["regions"] = regions
        spark["heatRate"] = HEAT_RATE
        page = {"date": iso(close), "prices": {k: v[0] for k, v in rows.items()},
                "pct": {k: v[1] for k, v in rows.items()}}
        mark("eia_daily", True, iso(close))
    except Exception as exc:  # noqa: BLE001
        mark("eia_daily", False, error=exc)
    out["snap"], out["spark"], out["page"] = snaps, spark, page

    # ---- merge history with the daily page ----
    for key, (cat, sid, name, unit, dec) in EIA_DAILY.items():
        hist = history.get(key)
        if hist is None:
            prev = decode_dated(old_series.get(key)) if key in old_series else []
            n_pre = old_series.get(key, {}).get("prelim", 0) if key in old_series else 0
            hist = prev[:len(prev) - n_pre] if n_pre else prev
        if not hist:
            continue
        hist_map = dict(hist)
        last_hist = hist[-1][0]
        snap = [(parse_iso(d), v, f) for d, v, f in snaps.get(key, [])]
        # Calibrate the page against the official history where both exist (e.g. the page
        # quotes RBOB gasoline while the history is conventional gasoline).
        diffs = [hist_map[d] - v for d, v, f in snap if d in hist_map and not f]
        if len(diffs) < 3:
            diffs = [hist_map[d] - v for d, v, f in snap if d in hist_map]
        calibrated = len(diffs) >= 3
        adj = statistics.median(diffs[-20:]) if calibrated else 0.0
        if key in PAGE_SAME_PRODUCT or calibrated:
            extra = [(d, v + adj) for d, v, f in snap if d > last_hist]
        else:
            extra = []          # wait until the page can be calibrated against history
        pts = hist + extra
        entry = {"name": name, "unit": unit, "freq": "D", "src": "eia", "id": sid,
                 **encode_dated(pts, dec), "prelim": len(extra), "adj": round(adj, 4)}
        out["series"][key] = entry

    # ---- EIA weekly ----
    try:
        weekly = {}
        for key, (cat, sid, name, unit, dec) in EIA_WEEKLY.items():
            pts = [(d, v) for d, v in eia_history(cat, sid, "w") if d >= WEEKLY_START]
            if key == "cushing":
                pts = [(d, v / 1000) for d, v in pts]       # thousand -> million barrels
            weekly[key] = pts
            out["series"][key] = {"name": name, "unit": unit, "freq": "W", "src": "eia", "id": sid,
                                  **encode_dated(pts, dec), "prelim": 0}
        mark("eia_weekly", True, iso(max(p[-1][0] for p in weekly.values())))
        try:
            out["cushing"] = cushing_analysis(weekly["cushing"])
        except Exception as exc:  # noqa: BLE001
            log(f"WARN cushing analysis: {exc}")
            out["cushing"] = old.get("cushing")
    except Exception as exc:  # noqa: BLE001
        mark("eia_weekly", False, error=exc)
        keep_old(EIA_WEEKLY)
        out["cushing"] = old.get("cushing")

    # ---- World Bank (monthly) ----
    try:
        wb, published, latest = world_bank()
        for key, (label, name, unit) in WORLD_BANK.items():
            out["series"][key] = {"name": name, "unit": unit, "freq": "M", "src": "worldbank",
                                  "id": label, **encode_monthly(wb[key], 3)}
        mark("world_bank", True, latest, published=published)
    except Exception as exc:  # noqa: BLE001
        mark("world_bank", False, error=exc)
        keep_old(WORLD_BANK)

    # ---- USDA ERS (monthly ethanol) ----
    try:
        ers, updated, latest = usda_ethanol()
        meta = {"ethanol": ("Ethanol, Nebraska rack (incl. RIN)", "$/gal"),
                "corn_farm": ("Corn, price received by U.S. farmers", "$/bu"),
                "gasoline_rack": ("Gasoline, Nebraska rack", "$/gal")}
        for key, (name, unit) in meta.items():
            out["series"][key] = {"name": name, "unit": unit, "freq": "M", "src": "usda", "id": "Table 14",
                                  **encode_monthly(ers[key], 3)}
        mark("usda_ers", True, latest, published=updated)
    except Exception as exc:  # noqa: BLE001
        mark("usda_ers", False, error=exc)
        keep_old(["ethanol", "corn_farm", "gasoline_rack"])

    # ---- sanity checks: never publish obviously broken numbers ----
    bounds = {"$/bbl": (-100, 400), "$/gal": (-5, 15), "$/MMBtu": (-5, 100), "Bcf": (0, 6000),
              "million bbl": (0, 120), "$/t": (0, 5000), "$/kg": (0, 100), "$/bu": (0, 50)}
    for key, s in list(out["series"].items()):
        lo, hi = bounds.get(s["unit"], (-1e9, 1e9))
        vals = [v for v in s["v"] if v is not None]
        if not vals or any(v < lo or v > hi for v in vals[-60:]):
            log(f"WARN {key}: values out of range, keeping previous data")
            if key in old_series:
                out["series"][key] = old_series[key]
            else:
                del out["series"][key]

    # ---- write only when something changed ----
    comparable = lambda d: json.dumps({k: v for k, v in d.items() if k not in ("updated", "sources")}, sort_keys=True)
    changed = comparable(out) != comparable(old)
    if changed or not old:
        out["updated"] = now.isoformat()
    else:
        out["updated"] = old.get("updated") or now.isoformat()
    # keep source check times, but they alone don't make a new commit worthwhile
    if not changed and old:
        for name, info in sources.items():
            if info.get("ok"):
                info["lastSuccess"] = old.get("sources", {}).get(name, {}).get("lastSuccess", info["lastSuccess"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False))
    log(f"{'Updated' if changed else 'No changes in'} {OUT.relative_to(ROOT)} ({OUT.stat().st_size / 1024:.0f} KB)")
    failed = [n for n, s in sources.items() if not s["ok"]]
    for n in failed:
        print(f"::warning title=Data source failed::{n}: {sources[n]['error']}")
    return 1 if len(failed) == len(sources) else 0


if __name__ == "__main__":
    sys.exit(main())
