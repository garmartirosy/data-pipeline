"""
Goal Timeline Datasets

Saves the data behind the goal timeline (localsite/timeline/embed.js) as static CSV files.

The timeline lists its datasets in a Google Sheet, one tab per goal. For each dataset on each
tab, this script asks Google Data Commons for the values of every country, then saves one CSV
per dataset in a folder named after the tab:

    community-timelines/goals/water/country/sdg_SH_H2O_SAFE.URBANISATION--U.csv
    community-timelines/goals/water/datasets.csv     <- the tab's list of datasets and files

Only Python's standard library is used, so there is nothing to install.

Usage (from data-pipeline/timelines/goals):
    python goal_timelines.py                  # all seven tabs
    python goal_timelines.py --tabs water     # one or more tabs, comma-separated
    python goal_timelines.py --list           # only list each tab's datasets (no key, no downloads)

The Data Commons key is read from the DC_API_KEY environment variable. Without it, the key the
timeline already uses is read from localsite/js/earthscape.js in the same webroot. The key is
never printed or written to a file.
"""

import argparse
import csv
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
WEBROOT = SCRIPT_DIR.parent.parent.parent  # data-pipeline/timelines/goals -> webroot
DEFAULT_OUT = WEBROOT / "community-timelines" / "goals"
EARTHSCAPE_JS = WEBROOT / "localsite" / "js" / "earthscape.js"

# The timeline's Google Sheet tabs, as published CSV. Keep in step with updateDcidSelectFromSheet()
# in localsite/js/earthscape.js, which picks one of these URLs for each goal.
# Folder names follow the tab names in the Google Sheet.
SHEET_A = "https://docs.google.com/spreadsheets/d/1IGyvcMV5wkGaIWM5dyB-vQIXXZFJUMV3WRf_UmyLkRk"
SHEET_B = "https://docs.google.com/spreadsheets/d/e/2PACX-1vRTBiwDM6b0i_jnaE37fq_GFxCyigP0OondJk17dMRgE8QFiIMNHabFymizwIUYOAVdxh6nj6ZueBak"
TABS = {
    "emissions":    {"goal": "air",        "url": f"{SHEET_A}/export?format=csv&gid=0"},
    "health":       {"goal": "health",     "url": f"{SHEET_A}/pub?gid=1911215802&single=true&output=csv"},
    "jobs":         {"goal": "jobs",       "url": f"{SHEET_B}/pub?gid=1835621753&single=true&output=csv"},
    "economy":      {"goal": "economy",    "url": f"{SHEET_B}/pub?gid=2098911331&single=true&output=csv"},
    "biodiversity": {"goal": "biodiverse", "url": f"{SHEET_B}/pub?gid=288814302&single=true&output=csv"},
    "water":        {"goal": "water",      "url": f"{SHEET_A}/pub?gid=2049347939&single=true&output=csv"},
    "population":   {"goal": "population", "url": f"{SHEET_B}/pub?gid=471398138&single=true&output=csv"},
}

# Scopes this script can pull. States and counties can be added later.
SCOPE_EXPRESSIONS = {
    "country": "Earth<-containedInPlace+{typeOf:Country}",
}

DC_API = "https://api.datacommons.org/v2"
PAUSE_SECONDS = 1.0  # between Data Commons requests, to stay under its rate limit


# ---------- small helpers ----------

def http(url, body=None, tries=7):
    """GET (or POST JSON when body is given) and return the response text.
    Retries busy or failed responses, waiting longer each time (Data Commons answers 429 when asked too often)."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    for attempt in range(1, tries + 1):
        request = urllib.request.Request(url, data=data, headers=headers, method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < tries:
                retry_after = e.headers.get("Retry-After", "") if e.headers else ""
                time.sleep(int(retry_after) if retry_after.isdigit() else min(5 * 2 ** attempt, 120))
                continue
            raise
        except urllib.error.URLError:
            if attempt < tries:
                time.sleep(2 ** attempt)
                continue
            raise


def hide_key(text, key):
    """Error messages can include the request URL, so take the key out before printing."""
    return str(text).replace(key, "<key>") if key else str(text)


def find_api_key():
    key = os.environ.get("DC_API_KEY", "").strip()
    if key:
        return key
    if EARTHSCAPE_JS.exists():
        match = re.search(r'const\s+api_key\s*=\s*["\']([^"\']+)["\']', EARTHSCAPE_JS.read_text(encoding="utf-8"))
        if match:
            return match.group(1)
    return None


def safe_file_name(dcid):
    """sdg/SH_H2O_SAFE.URBANISATION--U -> sdg_SH_H2O_SAFE.URBANISATION--U"""
    return re.sub(r"[^A-Za-z0-9._-]", "_", dcid)


def write_csv_if_changed(path, header, rows):
    """Writes the file only when its contents differ, so unchanged data makes no git change."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    text = buffer.getvalue()
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return True


# ---------- the Google Sheet ----------

def read_tab(url):
    """The tab's datasets, read the same way as getSheetDatasets() in earthscape.js:
    rows need a DCID and a Title, and Scope can hold several comma-separated scopes."""
    rows = list(csv.DictReader(io.StringIO(http(url))))
    datasets = []
    for row in rows:
        dcid = (row.get("DCID") or "").strip()
        title = (row.get("Title") or "").strip()
        if not dcid or not title:
            continue
        scopes = [s.strip().lower() for s in (row.get("Scope") or "").replace('"', "").split(",") if s.strip()]
        datasets.append({"dcid": dcid, "title": title, "scopes": scopes, "data_type": (row.get("DataType") or "").strip()})
    return datasets


# ---------- Data Commons ----------

def fetch_observations(key, dcid, scope):
    """Every observation of one variable for every place in the scope.
    Uses the first facet (source) Data Commons lists for each place, as the timeline does."""
    url = f"{DC_API}/observation?key={urllib.parse.quote(key)}"
    body = {
        "date": "",  # empty means all dates
        "variable": {"dcids": [dcid]},
        "entity": {"expression": SCOPE_EXPRESSIONS[scope]},
        "select": ["date", "entity", "value", "variable"],
    }
    response = json.loads(http(url, body))
    by_entity = response.get("byVariable", {}).get(dcid, {}).get("byEntity", {}) or {}
    facets = response.get("facets", {}) or {}
    series = {}
    used_facets = set()
    for place, entry in by_entity.items():
        ordered = entry.get("orderedFacets") or []
        if not ordered:
            continue
        series[place] = ordered[0].get("observations") or []
        used_facets.add(ordered[0].get("facetId"))
    sources = [facets[f] for f in used_facets if f in facets]
    return series, sources


def fetch_names(key, places, names):
    """Adds the names of places not yet in the names dict, 500 at a time."""
    missing = sorted(p for p in places if p not in names)
    for start in range(0, len(missing), 500):
        batch = missing[start:start + 500]
        url = f"{DC_API}/node?key={urllib.parse.quote(key)}"
        response = json.loads(http(url, {"nodes": batch, "property": "->name"}))
        for place in batch:
            nodes = response.get("data", {}).get(place, {}).get("arcs", {}).get("name", {}).get("nodes") or []
            names[place] = nodes[0].get("value", "") if nodes else ""
        time.sleep(PAUSE_SECONDS)


def describe_sources(sources):
    """One line per source: import name, unit and provenance URL."""
    import_names = sorted({s.get("importName", "") for s in sources if s.get("importName")})
    units = sorted({s.get("unit", "") for s in sources if s.get("unit")})
    urls = sorted({s.get("provenanceUrl", "") for s in sources if s.get("provenanceUrl")})
    return "; ".join(import_names), "; ".join(units), "; ".join(urls)


# ---------- main ----------

def main():
    parser = argparse.ArgumentParser(description="Save the goal timeline's Data Commons datasets as CSV files.")
    parser.add_argument("--tabs", default=",".join(TABS), help="Comma-separated tabs (default: all). " + ", ".join(TABS))
    parser.add_argument("--scope", default="country", choices=sorted(SCOPE_EXPRESSIONS), help="Places to pull (default: country)")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output folder (default: community-timelines/goals in the webroot)")
    parser.add_argument("--list", action="store_true", help="Only list each tab's datasets for the scope. Needs no key.")
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # show each line as it happens, also in the admin's run log

    tabs = [t.strip().lower() for t in args.tabs.split(",") if t.strip()]
    unknown = [t for t in tabs if t not in TABS]
    if unknown:
        parser.error(f"Unknown tab(s): {', '.join(unknown)}. Choose from: {', '.join(TABS)}")

    key = None
    if not args.list:
        key = find_api_key()
        if not key:
            sys.exit("No Data Commons key: set DC_API_KEY, or clone localsite beside data-pipeline.")
        if not Path(args.out).parent.exists():
            sys.exit(f"Output repository not found: {Path(args.out).parent}\n"
                     "Clone community-timelines beside data-pipeline, or pass --out.")

    out = Path(args.out)
    names = {}
    totals = {"datasets": 0, "files_written": 0, "no_data": 0, "errors": 0}

    for tab in tabs:
        try:
            datasets = [d for d in read_tab(TABS[tab]["url"]) if args.scope in d["scopes"]]
        except Exception as e:
            print(f"[{tab}] could not read the Google Sheet tab: {e}")
            totals["errors"] += 1
            continue
        print(f"[{tab}] {len(datasets)} {args.scope} datasets")

        if args.list:
            for d in datasets:
                print(f"    {d['dcid']}  |  {d['title']}")
            totals["datasets"] += len(datasets)
            continue

        manifest = []
        for d in datasets:
            totals["datasets"] += 1
            file_name = safe_file_name(d["dcid"]) + ".csv"
            file_path = out / tab / args.scope / file_name
            status, rows, first, last, places = "ok", [], "", "", 0
            source, unit, provenance = "", "", ""
            try:
                series, sources = fetch_observations(key, d["dcid"], args.scope)
                time.sleep(PAUSE_SECONDS)
                if not series:
                    status = "no data"
                    totals["no_data"] += 1
                else:
                    fetch_names(key, series.keys(), names)
                    for place in sorted(series):
                        for obs in sorted(series[place], key=lambda o: str(o.get("date", ""))):
                            rows.append([place, names.get(place, ""), obs.get("date", ""), obs.get("value", "")])
                    dates = sorted(str(r[2]) for r in rows)
                    first, last, places = dates[0], dates[-1], len(series)
                    source, unit, provenance = describe_sources(sources)
                    if write_csv_if_changed(file_path, ["place", "name", "date", "value"], rows):
                        totals["files_written"] += 1
            except Exception as e:
                status = "error: " + hide_key(e, key)
                totals["errors"] += 1
            print(f"    {status if status in ('ok', 'no data') else 'ERROR':7}  {places:4} places  "
                  f"{first[:4]:>4}-{last[:4]:<4}  {d['dcid']}" + ("" if status in ("ok", "no data") else f"  ({status})"))
            manifest.append([
                d["dcid"], d["title"], f"{args.scope}/{file_name}" if status == "ok" else "",
                len(rows), places, first, last, d["data_type"], unit, source, provenance, status,
            ])

        write_csv_if_changed(
            out / tab / "datasets.csv",
            ["dcid", "title", "file", "rows", "places", "first_date", "last_date",
             "data_type", "unit", "source", "provenance_url", "status"],
            manifest,
        )

    if args.list:
        print(f"\n{totals['datasets']} {args.scope} datasets in {len(tabs)} tab(s).")
        return 0
    print(f"\n{totals['datasets']} datasets: {totals['files_written']} files written or changed, "
          f"{totals['no_data']} with no {args.scope} data, {totals['errors']} errors.")
    print(f"Output: {out}")
    return 1 if totals["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
