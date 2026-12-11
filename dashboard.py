#!/usr/bin/env python3
"""Builds site/index.html (the dashboard) from data/state.json and keeps data/history.json."""
import datetime as dt
import json
import os
from urllib.parse import urlparse

STATE_FILE = os.getenv("STATE_FILE", "data/state.json")
HISTORY_FILE = os.getenv("HISTORY_FILE", "data/history.json")
OUT_DIR = os.getenv("DASH_DIR", "site")
TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard_template.html")


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def status_of(r):
    if r.get("verdict") == "PASS":
        return "indexed"
    if r.get("checked"):
        return "not_indexed"
    if r.get("error"):
        return "error"
    return "unchecked"


def main():
    state = load(STATE_FILE, {})
    urls = state.get("urls", {})
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    sites = {}
    rows = []
    for u, r in urls.items():
        site = r.get("site", "?")
        st = status_of(r)
        s = sites.setdefault(site, {"total": 0, "indexed": 0, "not_indexed": 0,
                                    "unchecked": 0, "error": 0, "indexnow_today": 0})
        s["total"] += 1
        s[st] += 1
        if (r.get("indexnow") or "").startswith(today):
            s["indexnow_today"] += 1
        rows.append([
            u, site, st,
            r.get("coverage", "") or (r.get("error", "")[:80] if st == "error" else ""),
            (r.get("checked") or "")[:10],
            (r.get("last_crawl") or "")[:10],
            (r.get("indexnow") or "")[:10],
        ])

    # history (one snapshot per day, last 180 days)
    hist = load(HISTORY_FILE, {})
    hist[today] = {k: {"total": v["total"], "indexed": v["indexed"],
                       "not_indexed": v["not_indexed"]} for k, v in sites.items()}
    hist = dict(sorted(hist.items())[-180:])
    os.makedirs(os.path.dirname(HISTORY_FILE) or ".", exist_ok=True)
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(hist, f, indent=1)

    quota = {k: v.get("used", 0) for k, v in state.get("quota", {}).items()
             if v.get("date") == today}
    repo = os.getenv("GITHUB_REPOSITORY", "")
    data = {
        "last_run": state.get("last_run", ""),
        "sites": sites,
        "rows": sorted(rows, key=lambda x: (x[1], x[2] != "not_indexed", x[0])),
        "history": hist,
        "quota": quota,
        "quota_max": int(os.getenv("INSPECT_PER_SITE", "1800")),
        "actions_url": f"https://github.com/{repo}/actions/workflows/indexer.yml" if repo else "",
        "hosts": sorted({urlparse(r[0]).hostname or "" for r in rows}),
    }
    with open(TEMPLATE, encoding="utf-8") as f:
        html = f.read()
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    html = html.replace("/*__DATA__*/null", payload)
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    with open(os.path.join(OUT_DIR, ".nojekyll"), "w") as f:
        f.write("")
    print(f"Dashboard built: {OUT_DIR}/index.html ({len(rows)} URLs, {len(sites)} properties)")


if __name__ == "__main__":
    main()
