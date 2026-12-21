#!/usr/bin/env python3
"""
Fetch Swedish ancillary-services capacity-market data (FCR, aFRR, mFRR) from
Svenska kraftnät's open data portal (data.svk.se, licence CC BY 4.0), aggregate it
to monthly values and write
  docs/data.js                 (loaded by the web page)
  data/monthly.csv             (long format, for audit)
  data/fcr-cache.json          (FCR is discontinued by SvK, so it is aggregated once and cached)

The script FAILS LOUDLY (exit code 1) when anything looks different from what is
expected (licence, fields, zones, products, units, row counts, stale data), so the
GitHub Action turns red and an issue is opened instead of publishing broken data.
"""
import csv, datetime, hashlib, json, os, sys, time
import requests

API = "https://data.svk.se/api/3/action/"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = {"User-Agent": "bouncy-ancillary-services/1.0 (+https://github.com/bouncyenergy/ancillary-services)"}
PAGE = 32000
ZONES = ["SE1", "SE2", "SE3", "SE4"]
FIELDS = "start_time_sweden,start_time_utc,bidding_zone,reserve_product,reserve_direction,price,price_unit,volume,volume_unit"

# series id -> (label, dataset, reserve_product, reserve_direction)
SERIES = [
    ("fcrn",      "FCR-N",      "fcr",  "FCRN",               "symmetric"),
    ("fcrd_up",   "FCR-D up",   "fcr",  "FCRD",               "up"),
    ("fcrd_down", "FCR-D down", "fcr",  "FCRD",               "down"),
    ("afrr_up",   "aFRR CM up",    "afrr", "aFRRCapacityMarket", "up"),
    ("afrr_down", "aFRR CM down",  "afrr", "aFRRCapacityMarket", "down"),
    ("mfrr_up",   "mFRR CM up",    "mfrr", "mFRRCapacityMarket", "up"),
    ("mfrr_down", "mFRR CM down",  "mfrr", "mFRRCapacityMarket", "down"),
]
DATASETS = {  # name on data.svk.se -> minimum plausible row count, frozen (no longer updated by SvK)
    "afrr": ("afrr_capacity_market", 50000, False),
    "mfrr": ("mfrr_capacity_market", 100000, False),
    "fcr":  ("fcr_capacity_market", 1000000, True),
}
FCR_ZONES_IN_DATA = set(ZONES) | {"DK2"}   # FCR is a joint market with DK2; DK2 rows are ignored


def fail(msg):
    print("ERROR: " + msg, file=sys.stderr)
    sys.exit(1)


def get(action, params, tries=3):
    last = None
    for i in range(tries):
        try:
            r = requests.get(API + action, params=params, headers=UA, timeout=120)
            if r.status_code == 200:
                j = r.json()
                if j.get("success"):
                    return j["result"]
                last = f"success=false: {str(j.get('error'))[:200]}"
            else:
                last = f"HTTP {r.status_code}"
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        time.sleep(4 * (i + 1))
    fail(f"{action} {params.get('id') or params.get('resource_id')}: {last}")


def resource_for(name):
    pkg = get("package_show", {"id": name})
    if pkg.get("license_id") != "CC-BY-4.0":
        fail(f"{name}: licence is now '{pkg.get('license_id')}', expected CC-BY-4.0 - check the terms before publishing")
    res = [r for r in pkg.get("resources", []) if r.get("datastore_active")]
    if len(res) != 1:
        fail(f"{name}: expected exactly 1 datastore resource, found {len(res)}")
    return res[0]["id"]


def fetch_rows(rid):
    first = get("datastore_search", {"resource_id": rid, "limit": 1})
    total = first["total"]
    have = {f["id"] for f in first["fields"]}
    need = set(FIELDS.split(","))
    if not need <= have:
        fail(f"resource {rid}: missing fields {sorted(need - have)}")
    rows, off = [], 0
    while off < total:
        res = get("datastore_search", {"resource_id": rid, "limit": PAGE, "offset": off, "sort": "_id asc", "fields": FIELDS})
        recs = res["records"]
        if not recs:
            break
        rows.extend(recs)
        off += len(recs)
    if len(rows) != total:
        fail(f"resource {rid}: fetched {len(rows)} rows but total says {total}")
    return rows, total


def aggregate(rows, dsname, zones_allowed):
    """-> {(series_id, zone): {month: [pv, v, set(hours)]}}"""
    want = {(p, d): sid for sid, _, ds, p, d in SERIES if ds == dsname}
    agg, bad, n = {}, 0, 0
    for r in rows:
        key = (r["reserve_product"], r["reserve_direction"])
        z = r["bidding_zone"]
        if key not in want:
            fail(f"{dsname}: unexpected product/direction {key}")
        if z not in zones_allowed:
            fail(f"{dsname}: unexpected bidding zone '{z}'")
        if r["price_unit"] != "EUR-MW" or r["volume_unit"] != "MW":
            fail(f"{dsname}: unexpected units {r['price_unit']}/{r['volume_unit']}")
        n += 1
        p, v = r["price"], r["volume"]
        if p is None or v is None:
            bad += 1
            continue
        p, v = float(p), float(v)
        if not (-1000 < p < 50000) or v < 0:
            fail(f"{dsname}: implausible value price={p} volume={v}")
        if z not in ZONES:
            continue
        mo = r["start_time_sweden"][:7]
        cell = agg.setdefault((want[key], z), {}).setdefault(mo, [0.0, 0.0, set()])
        cell[0] += p * v
        cell[1] += v
        cell[2].add(r["start_time_utc"])
    if n == 0 or bad / n > 0.01:
        fail(f"{dsname}: {bad} of {n} rows without price/volume")
    return agg


def to_series(agg, ids):
    """Collapse aggregation into {sid: {zone: {month: (price, vol, hours)}}} incl. 'SE' = all four zones."""
    out = {}
    for sid in ids:
        out[sid] = {}
        months = set()
        for z in ZONES:
            for mo, (pv, v, hrs) in agg.get((sid, z), {}).items():
                out[sid].setdefault(z, {})[mo] = (pv / v if v > 0 else None, v / len(hrs) if hrs else None, len(hrs))
                months.add(mo)
        for mo in months:
            pv = sum(agg.get((sid, z), {}).get(mo, [0, 0, set()])[0] for z in ZONES)
            v = sum(agg.get((sid, z), {}).get(mo, [0, 0, set()])[1] for z in ZONES)
            hrs = set().union(*[agg.get((sid, z), {}).get(mo, [0, 0, set()])[2] for z in ZONES])
            out[sid].setdefault("SE", {})[mo] = (pv / v if v > 0 else None, None, len(hrs))   # no SE volume: FCR volume is a joint-market total
    return out


def month_range(a, b):
    y, m = int(a[:4]), int(a[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= b:
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def trim_partial_last_month(series_out, months):
    """Frozen (discontinued) FCR datasets end mid-month; drop that incomplete last month."""
    for s in series_out:
        if s["dataset"] != "fcr":
            continue
        h = s["zones"]["SE"]["h"]
        idx = max(i for i, x in enumerate(h) if x > 0)
        y, m = int(months[idx][:4]), int(months[idx][5:7])
        days = (datetime.date(y + (m == 12), m % 12 + 1, 1) - datetime.date(y, m, 1)).days
        if h[idx] < 0.9 * days * 24:
            for d in s["zones"].values():
                d["p"][idx] = None; d["v"][idx] = None; d["h"][idx] = 0


def main():
    today = datetime.datetime.now(datetime.timezone.utc).date()
    this_month = today.strftime("%Y-%m")
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    cache_path = os.path.join(ROOT, "data", "fcr-cache.json")
    cache = json.load(open(cache_path)) if os.path.exists(cache_path) else None
    result, totals = {}, {}

    for key, (name, min_rows, frozen) in DATASETS.items():
        rid = resource_for(name)
        if frozen and cache:
            head = get("datastore_search", {"resource_id": rid, "limit": 1})
            if head["total"] == cache["total"]:
                print(f"{key}: unchanged ({head['total']} rows), using cache")
                result.update({sid: {z: {m: tuple(x) for m, x in zm.items()} for z, zm in zs.items()} for sid, zs in cache["series"].items()})
                totals[key] = head["total"]
                continue
        rows, total = fetch_rows(rid)
        if total < min_rows:
            fail(f"{key}: only {total} rows (expected at least {min_rows})")
        print(f"{key}: {total} rows")
        ids = [s[0] for s in SERIES if s[2] == key]
        agg = aggregate(rows, key, FCR_ZONES_IN_DATA if key == "fcr" else set(ZONES))
        ser = to_series(agg, ids)
        result.update(ser)
        totals[key] = total
        if frozen:
            json.dump({"total": total, "series": {s: {z: {m: list(x) for m, x in zm.items()} for z, zm in zs.items()} for s, zs in ser.items()}},
                      open(cache_path, "w"), separators=(",", ":"))

    # Month axis: everything up to the last COMPLETE month
    all_m = sorted({m for sid in result for z in result[sid] for m in result[sid][z] if m < this_month})
    months = month_range(all_m[0], all_m[-1])
    series_out, last_month = [], {}
    for sid, label, ds, _, direction in SERIES:
        zs = {}
        for z in ["SE"] + ZONES:
            zm = result.get(sid, {}).get(z, {})
            zs[z] = {
                "p": [None if zm.get(m) is None or zm[m][0] is None else round(zm[m][0], 2) for m in months],
                "v": [None if zm.get(m) is None or zm[m][1] is None else round(zm[m][1], 1) for m in months],
                "h": [0 if zm.get(m) is None else zm[m][2] for m in months],
            }
        series_out.append({"id": sid, "label": label, "dataset": ds, "direction": direction, "zones": zs})
    trim_partial_last_month(series_out, months)
    for s in series_out:
        have = [m for m, h in zip(months, s["zones"]["SE"]["h"]) if h > 0]
        if not have:
            fail(f"series {s['id']}: no data")
        last_month[s["id"]] = have[-1]

    # Freshness: the continuously updated datasets must reach the last complete month
    expected_last = (today.replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
    for sid in ("afrr_down", "mfrr_up", "mfrr_down"):
        if last_month[sid] < expected_last:
            fail(f"{sid}: data ends {last_month[sid]} but should reach {expected_last} - dataset possibly discontinued")

    payload = {
        "source": "Svenska kraftnät, Electricity market - Open data (data.svk.se), CC BY 4.0",
        "months": months,
        "series": series_out,
        "lastMonth": last_month,
    }
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(body.encode()).hexdigest()
    path = os.path.join(ROOT, "docs", "data.js")
    updated = today.isoformat()
    if os.path.exists(path):
        old = open(path, encoding="utf-8").read()
        if f'"digest":"{digest}"' in old:
            print("No change in data.")
            return
    payload["updated"] = updated
    payload["digest"] = digest
    with open(path, "w", encoding="utf-8") as f:
        f.write("window.ANCILLARY = " + json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + ";\n")

    with open(os.path.join(ROOT, "data", "monthly.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["month", "series", "zone", "price_eur_per_mw", "avg_volume_mw", "hours"])
        for s in series_out:
            for z, d in s["zones"].items():
                for i, m in enumerate(months):
                    if d["h"][i]:
                        w.writerow([m, s["id"], z, d["p"][i], d["v"][i], d["h"][i]])
    print(f"Wrote docs/data.js ({len(months)} months {months[0]}..{months[-1]}), last month per series: {last_month}")


if __name__ == "__main__":
    main()
