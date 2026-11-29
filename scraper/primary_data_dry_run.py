#!/usr/bin/env python3
"""PROBE BRANCH ONLY: fetch NHS England A&E monthly CSVs, GP Friends and Family
Test files and GP appointments (GPAD) practice data, and save the rows for
Northern Care Alliance / Heywood, Middleton and Rochdale (sub-ICB 01D).
Read-only. Publishes nothing."""
from __future__ import annotations

import io
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import urljoin

import requests

subprocess.run([sys.executable, "-m", "pip", "install", "-q", "openpyxl", "xlrd", "pandas"], check=False)
import pandas as pd  # noqa: E402

UA = "RochdaleDailyBot/1.0 (+https://rochdaledaily.co.uk/about.html)"
S = requests.Session()
S.headers["User-Agent"] = UA
OUT = Path("dry_run_samples")
OUT.mkdir(exist_ok=True)


def links(url: str, pattern: str) -> list[str]:
    try:
        r = S.get(url, timeout=40)
    except Exception as exc:  # noqa: BLE001
        print(f"FETCH FAILED {url}: {exc}")
        return []
    print(f"{url} -> HTTP {r.status_code} {len(r.content)} bytes")
    hrefs = re.findall(r'href="([^"]+)"[^>]*>([^<]*)<', r.text)
    found = []
    for h, label in hrefs:
        full = urljoin(url, h)
        if re.search(pattern, full + " " + label, re.I):
            found.append(full)
            print(f"  link: {label.strip()[:80]} | {full}")
    return list(dict.fromkeys(found))


def ae() -> None:
    print("\n=== A&E monthly ===")
    pages = [
        "https://www.england.nhs.uk/statistics/statistical-work-areas/ae-waiting-times-and-activity/ae-attendances-and-emergency-admissions-2026-27/",
        "https://www.england.nhs.uk/statistics/statistical-work-areas/ae-waiting-times-and-activity/ae-attendances-and-emergency-admissions-2025-26/",
    ]
    rows = []
    for page in pages:
        for url in links(page, r"Monthly-AE.*\.csv|\.csv.*Monthly A&E"):
            try:
                r = S.get(url, timeout=40)
                df = pd.read_csv(io.BytesIO(r.content))
            except Exception as exc:  # noqa: BLE001
                print(f"  CSV FAILED {url}: {exc}")
                continue
            name_col = next((c for c in df.columns if "name" in c.lower() and "org" in c.lower()), None)
            if name_col is None:
                print(f"  no org name column in {url}: {list(df.columns)[:8]}")
                continue
            hit = df[df[name_col].astype(str).str.contains("NORTHERN CARE|ROCHDALE|PENNINE", case=False, na=False)].copy()
            hit.insert(0, "source_file", url.rsplit("/", 1)[-1])
            rows.append(hit)
            print(f"  {url.rsplit('/',1)[-1]}: {len(df)} rows, {len(hit)} matched")
            if "October-2026" in url or "October-2025" in url:
                (OUT / url.rsplit("/", 1)[-1]).write_bytes(r.content)
    if rows:
        allr = pd.concat(rows, ignore_index=True)
        allr.to_csv(OUT / "ae_nca_rows.csv", index=False)
        print(allr.to_string(max_cols=40, max_colwidth=40))


def fft() -> None:
    print("\n=== GP Friends and Family Test ===")
    page = "https://www.england.nhs.uk/fft/friends-and-family-test-data/"
    sub = links(page, r"fft-data-\d{4}|friends-and-family-test-data/fft-data|202[56]")
    gp_files = []
    for p in sub[:6]:
        gp_files += links(p, r"GP.*\.(xlsx|xls|csv)|\.(xlsx|xls|csv).*GP")
    gp_files = list(dict.fromkeys(gp_files))[:4]
    for url in gp_files:
        r = S.get(url, timeout=60)
        fn = url.rsplit("/", 1)[-1]
        print(f"  {fn}: HTTP {r.status_code} {len(r.content)} bytes")
        try:
            sheets = pd.read_excel(io.BytesIO(r.content), sheet_name=None, header=None)
        except Exception as exc:  # noqa: BLE001
            print(f"  read failed: {exc}")
            continue
        for sname, df in sheets.items():
            mask = df.astype(str).apply(lambda col: col.str.contains("01D|ROCHDALE|HEYWOOD|MIDDLETON|LITTLEBOROUGH|MILNROW", case=False, na=False)).any(axis=1)
            hits = df[mask]
            print(f"   sheet {sname}: {df.shape}, {len(hits)} borough rows")
            if len(hits):
                head = df.head(15)
                pd.concat([head, hits]).to_csv(OUT / f"fft_{fn}_{sname}.csv"[:120].replace(" ", "_"), index=False, header=False)


def gpad() -> None:
    print("\n=== Appointments in General Practice ===")
    base = "https://digital.nhs.uk/data-and-information/publications/statistical/appointments-in-general-practice"
    pubs = links(base, r"appointments-in-general-practice/(october|september|november)-2026")
    for pub in pubs[:2]:
        files = links(pub, r"Practice.*\.zip|\.zip.*Practice")
        for url in files[:2]:
            r = S.get(url, timeout=180)
            print(f"  {url.rsplit('/',1)[-1]}: HTTP {r.status_code} {len(r.content)} bytes")
            try:
                z = zipfile.ZipFile(io.BytesIO(r.content))
            except Exception as exc:  # noqa: BLE001
                print(f"  zip failed: {exc}")
                continue
            for member in z.namelist():
                print(f"   member {member}")
                if not member.lower().endswith(".csv"):
                    continue
                df = pd.read_csv(z.open(member), low_memory=False)
                cols = [c for c in df.columns if "SUB_ICB" in c.upper() and "CODE" in c.upper()]
                if not cols:
                    print(f"    columns: {list(df.columns)[:15]}")
                    continue
                hit = df[df[cols[0]].astype(str).str.contains("01D", na=False)]
                print(f"    {len(df)} rows, {len(hit)} in 01D; columns {list(df.columns)}")
                hit.to_csv(OUT / f"gpad_01D_{Path(member).stem}.csv"[:120], index=False)
        break


for fn in (ae, fft, gpad):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        print(f"{fn.__name__} crashed: {type(exc).__name__}: {exc}")
