#!/usr/bin/env python3
"""Second read-only probe (29 Nov 2026): ENW record shapes + borough counts; Land Registry CSV route."""
import json, re, requests
S = requests.Session(); S.headers["User-Agent"] = "RochdaleDailyBot/1.0 (+https://rochdaledaily.co.uk/about.html)"
BOROUGH_PC = re.compile(r"\b(OL1[0-2]|OL1[56]|M24)\s?\d?", re.I)
BASE = "https://electricitynorthwest.opendatasoft.com/api/explore/v2.1/catalog/datasets/{}/records"
def main():
    for ds in ["live_incidents", "sp-enw-live-neop", "psi"]:
        print(f"\n=== enw {ds} ===")
        out, off = [], 0
        while True:
            r = S.get(BASE.format(ds), params={"limit": 100, "offset": off}, timeout=30)
            print("  HTTP", r.status_code, "offset", off)
            if r.status_code != 200: print(r.text[:300]); break
            j = r.json(); res = j.get("results", []); out += res
            off += 100
            if off >= j.get("total_count", 0) or off >= 600: break
        print("  total", len(out))
        if out: print("  fields:", sorted(out[0].keys()))
        for rec in out[:2]: print("  sample:", json.dumps(rec)[:900])
        hits = [rec for rec in out if BOROUGH_PC.search(json.dumps(rec))]
        print("  records naming a borough postcode district (OL10/11/12/15/16, M24):", len(hits))
        for rec in hits[:6]: print("   hit:", json.dumps(rec)[:500])
    print("\n=== land registry csv ===")
    for u in ["https://prod.publicdata.landregistry.gov.uk/pp-monthly-update-new-version.csv",
              "http://prod.publicdata.landregistry.gov.uk.s3-website-eu-west-1.amazonaws.com/pp-monthly-update-new-version.csv"]:
        try:
            r = S.get(u, timeout=60, stream=True)
            head = next(r.iter_content(4000), b"").decode("utf-8", "replace")
            print("  ", u, "HTTP", r.status_code, r.headers.get("content-length"), "|", head[:300].replace("\n", " / "))
        except Exception as e:
            print("  ", u, "FAILED", type(e).__name__, str(e)[:200])
if __name__ == "__main__":
    main()
