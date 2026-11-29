#!/usr/bin/env python3
"""Read-only measurement of five candidate open feeds from a GitHub runner (29 Nov 2026).

Prints volumes for the borough so each feed is judged on real numbers before a
collector is built. Writes raw samples under dry_run_samples/new_feeds/.
Publishes nothing and writes no state.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

UA = "RochdaleDailyBot/1.0 (+https://rochdaledaily.co.uk/about.html)"
S = requests.Session()
S.headers["User-Agent"] = UA
OUT = Path("dry_run_samples/new_feeds")
OUT.mkdir(parents=True, exist_ok=True)
NOW = datetime.now(timezone.utc)
LAT, LON = "53.6097", "-2.1561"


def get(name, url, save=True, **kw):
    try:
        r = S.get(url, timeout=30, **kw)
    except Exception as exc:  # noqa: BLE001
        print(f"  {name}: FETCH FAILED {type(exc).__name__}: {exc}"[:300])
        return None
    print(f"  {name}: HTTP {r.status_code} {r.headers.get('content-type','')[:40]} {len(r.content)} bytes")
    if save:
        (OUT / re.sub(r"[^A-Za-z0-9_.-]", "_", name)).write_text(r.text[:1_500_000], encoding="utf-8")
    return r


def robots(host):
    r = get(f"robots_{host}", f"https://{host}/robots.txt")
    if r is not None and r.status_code == 200:
        lines = [l for l in r.text.splitlines() if l.lower().startswith(("disallow", "user-agent", "crawl-delay"))]
        print("   robots:", " | ".join(lines[:40]))


def ea_rivers():
    print("\n=== ea_river_levels ===")
    base = "https://environment.data.gov.uk/flood-monitoring"
    r = get("ea_stations", f"{base}/id/stations", params={"lat": LAT, "long": LON, "dist": 12, "parameter": "level"})
    if r is None or r.status_code != 200:
        return
    stations = r.json().get("items", [])
    print(f"  level stations within 12 km: {len(stations)}")
    since = (NOW - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for st in stations:
        ref = st.get("stationReference") or st.get("notation")
        d = get(f"ea_station_{ref}", f"{base}/id/stations/{ref}", save=False)
        scale = {}
        if d is not None and d.status_code == 200:
            item = d.json().get("items", {})
            if isinstance(item, list):
                item = item[0] if item else {}
            sc = item.get("stageScale")
            if isinstance(sc, dict):
                scale = sc
        high = scale.get("typicalRangeHigh")
        hist = get(f"ea_readings_{ref}", f"{base}/id/stations/{ref}/readings",
                   params={"since": since, "_sorted": "", "parameter": "level", "_limit": 10000}, save=False)
        vals = []
        if hist is not None and hist.status_code == 200:
            vals = [(x.get("dateTime", "")[:10], x.get("value")) for x in hist.json().get("items", [])
                    if isinstance(x.get("value"), (int, float))]
        days_above = sorted({day for day, v in vals if high is not None and v > high})
        latest = vals[0] if vals else None
        print(f"   {st.get('label')} | river {st.get('riverName')} | town {st.get('town')} | ref {ref} | "
              f"typical high {high} | readings 30d {len(vals)} | latest {latest} | days above typical high: {len(days_above)} {days_above[:10]}")
        time.sleep(0.3)
    f = get("ea_floods_25km", f"{base}/id/floods", params={"lat": LAT, "long": LON, "dist": 25})
    if f is not None and f.status_code == 200:
        items = f.json().get("items", [])
        print(f"  active flood alerts/warnings within 25 km now: {len(items)}")
        for it in items[:10]:
            print("   ", it.get("severity"), "|", it.get("description"), "|", it.get("timeRaised"))


def fixmystreet():
    print("\n=== fixmystreet ===")
    robots("www.fixmystreet.com")
    for name, url in [("fms_rss_rochdale", "https://www.fixmystreet.com/rss/reports/Rochdale"),
                      ("fms_rss_rochdale_council", "https://www.fixmystreet.com/rss/reports/Rochdale+Borough+Council")]:
        r = get(name, url)
        if r is None or r.status_code != 200:
            continue
        items = re.findall(r"<item>(.*?)</item>", r.text, re.S)
        dates = re.findall(r"<pubDate>(.*?)</pubDate>", r.text)
        titles = [re.sub(r"<!\[CDATA\[|\]\]>", "", t) for t in re.findall(r"<title>(.*?)</title>", r.text)][1:]
        print(f"   items {len(items)} | newest {dates[1] if len(dates) > 1 else dates[:1]} | oldest {dates[-1] if dates else None}")
        for t in titles[:12]:
            print("    -", t[:140])


def price_paid():
    print("\n=== land_registry_price_paid ===")
    robots("landregistry.data.gov.uk")
    url = "https://landregistry.data.gov.uk/data/ppi/transaction-record.json"
    since = (NOW - timedelta(days=120)).strftime("%Y-%m-%d")
    r = get("ppd_rochdale", url, params={"propertyAddress.district": "ROCHDALE", "min-transactionDate": since,
                                          "_pageSize": 200, "_sort": "-transactionDate"})
    if r is not None and r.status_code == 200:
        try:
            items = r.json().get("result", {}).get("items", [])
        except ValueError:
            items = []
        print(f"   records since {since} (first page of 200): {len(items)}")
        months = {}
        for it in items:
            d = str(it.get("transactionDate", ""))[:7]
            months[d] = months.get(d, 0) + 1
        print("   by month (this page):", dict(sorted(months.items())))
        for it in items[:5]:
            a = it.get("propertyAddress", {})
            print("    -", it.get("transactionDate"), it.get("pricePaid"), a.get("street"), a.get("town"), a.get("postcode"))


def whatdotheyknow():
    print("\n=== whatdotheyknow ===")
    robots("www.whatdotheyknow.com")
    for slug in ["rochdale_metropolitan_borough_council", "rochdale_borough_council", "greater_manchester_police",
                 "rochdale_boroughwide_housing"]:
        r = get(f"wdtk_{slug}", f"https://www.whatdotheyknow.com/feed/body/{slug}")
        if r is None or r.status_code != 200:
            continue
        entries = re.findall(r"<entry>(.*?)</entry>", r.text, re.S)
        updated = re.findall(r"<updated>(.*?)</updated>", r.text)
        titles = re.findall(r"<title[^>]*>(.*?)</title>", r.text, re.S)[1:]
        print(f"   {slug}: entries {len(entries)} | newest {updated[1] if len(updated) > 1 else updated[:1]} | oldest {updated[-1] if updated else None}")
        for t in titles[:10]:
            print("    -", re.sub(r"\s+", " ", t)[:150])


def enw():
    print("\n=== electricity_north_west ===")
    base = "https://electricitynorthwest.opendatasoft.com/api/explore/v2.1/catalog/datasets"
    seen = set()
    for term in ["fault", "power cut", "outage", "incident", "interruption", "live"]:
        r = get(f"enw_{term}", base, params={"where": f'search("{term}")', "limit": 50}, save=False)
        if r is None or r.status_code != 200:
            continue
        for ds in r.json().get("results", []):
            ident = ds.get("dataset_id")
            if ident in seen:
                continue
            seen.add(ident)
            meta = ds.get("metas", {}).get("default", {})
            print(f"   [{term}] {ident} | {meta.get('title')} | modified {meta.get('modified')} | records {meta.get('records_count')}")


def main():
    print(f"New feeds probe {NOW.isoformat()}")
    for fn in (ea_rivers, fixmystreet, price_paid, whatdotheyknow, enw):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            print(f"  {fn.__name__} crashed: {type(exc).__name__}: {exc}"[:300])


if __name__ == "__main__":
    main()
