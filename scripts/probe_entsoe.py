"""Probe the ENTSO-E Transparency Platform for balancing-reserve data (FCR / aFRR / mFRR).

Purpose: find out which document types actually return data for which bidding zones,
before building the real fetcher. Prints a compact report. The token is read from the
ENTSOE_API_TOKEN environment variable and is never printed.
"""
import os, sys, time, datetime as dt
import xml.etree.ElementTree as ET
import requests

API = "https://web-api.tp.entsoe.eu/api"
TOKEN = os.environ.get("ENTSOE_API_TOKEN", "").strip()
if not TOKEN:
    print("ENTSOE_API_TOKEN is not set"); sys.exit(1)

AREAS = {
    "SE1": "10Y1001A1001A44P", "SE2": "10Y1001A1001A45N",
    "SE3": "10Y1001A1001A46L", "SE4": "10Y1001A1001A47J",
    "DK1": "10YDK-1--------W", "DK2": "10YDK-2--------M",
    "FI": "10YFI-1--------U", "DE_LU": "10Y1001A1001A82H",
}
PRODUCTS = {"FCR": ("A52", "A95"), "aFRR": ("A51", "A96"), "mFRR": ("A47", "A97")}

end = dt.datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
start = end - dt.timedelta(days=1)
fmt = lambda d: d.strftime("%Y%m%d%H%M")

def strip(tag): return tag.split("}")[-1]

def summarize(text):
    root = ET.fromstring(text)
    if strip(root.tag) == "Acknowledgement_MarketDocument":
        reason = next((e.text for e in root.iter() if strip(e.tag) == "text"), "")
        code = next((e.text for e in root.iter() if strip(e.tag) == "code"), "")
        return f"ACK {code}: {(reason or '')[:90]}"
    series = [e for e in root.iter() if strip(e.tag) == "TimeSeries"]
    npts = 0; first = last = None; tags = set(); unit = ""; res = ""
    for ts in series:
        for e in ts.iter():
            t = strip(e.tag)
            if t.endswith("measure_Unit.name") or t == "quantity_Measure_Unit.name": unit = e.text or unit
            if t == "currency_Unit.name": unit = (unit + " " + (e.text or "")).strip()
            if t == "resolution": res = e.text or res
            if t == "start" and e.text: first = min(first or e.text, e.text)
            if t == "end" and e.text: last = max(last or e.text, e.text)
            if t == "Point":
                npts += 1
                for c in e: tags.add(strip(c.tag))
    return f"{len(series)} series, {npts} points, {first}..{last}, res={res}, unit={unit}, point-fields={sorted(tags)}"

def call(params, tries=3):
    for i in range(tries):
        out = call_once(params)
        if not (out.startswith("HTTP 5") or out.startswith("EXC")): return out
        time.sleep(3*(i+1))
    return out

def call_once(params):
    p = dict(params); p["securityToken"] = TOKEN
    p["periodStart"] = fmt(start); p["periodEnd"] = fmt(end)
    try:
        r = requests.get(API, params=p, timeout=30)
    except Exception as e:
        return f"EXC {type(e).__name__}"
    if r.status_code != 200 and not r.text.lstrip().startswith("<"):
        return f"HTTP {r.status_code}"
    try:
        s = summarize(r.text)
    except Exception as e:
        s = f"unparsed ({type(e).__name__})"
    return f"HTTP {r.status_code} {s}"


lines = []
def run(label, params):
    res = call(params)
    line = f"{label} -> {res}"
    print(line, flush=True); lines.append(line); time.sleep(0.5)

SEL = ["SE1", "SE2", "SE3", "SE4", "DK1", "FI", "DE_LU"]
# A15 procured capacity, one day, per product and offset 0
for a in SEL:
    for pname, (proc, biz) in PRODUCTS.items():
        run(f"{a:6} {pname:5} A15 daily   ", dict(documentType="A15", processType=proc, area_Domain=AREAS[a], **{"type_MarketAgreement.Type": "A01"}))
# A15 with other agreement types for FCR (maybe not daily)
for a in ["SE4", "FI", "DK1"]:
    for mt in ["A02", "A03", "A04"]:
        run(f"{a:6} FCR   A15 mkt={mt}", dict(documentType="A15", processType="A52", area_Domain=AREAS[a], **{"type_MarketAgreement.Type": mt}))
# A81 amounts and A89 prices without businessType, controlArea_Domain
for a in SEL:
    for dtp in ["A81", "A89"]:
        run(f"{a:6} all   {dtp} daily ", dict(documentType=dtp, controlArea_Domain=AREAS[a], **{"type_MarketAgreement.Type": "A01"}))

summ = os.environ.get("GITHUB_STEP_SUMMARY")
if summ:
    with open(summ, "a", encoding="utf-8") as f:
        f.write("### ENTSO-E probe v2 (yesterday)\n```\n" + "\n".join(lines) + "\n```\n")
