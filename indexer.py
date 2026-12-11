#!/usr/bin/env python3
"""
Auto Indexer
------------
For every property in your Google Search Console:
  1. Finds its sitemaps (Search Console list + robots.txt + /sitemap.xml) and
     resubmits them to Google.
  2. Reads every URL in those sitemaps (sitemap indexes and .gz supported).
  3. Checks index status with the URL Inspection API, within Google's daily
     limit (2,000 per property per day; we default to 1,800 for safety).
  4. Pushes new, changed and not-indexed URLs to IndexNow
     (Bing, Yandex, Seznam, Naver, Yep...).
  5. Writes a report listing the pages Google has NOT indexed, with the reason,
     so you can press "Request indexing" on the most important ones by hand.

Progress is saved in data/state.json so each run continues where the last
one stopped and never wastes quota re-checking the same pages.
"""
import datetime as dt
import gzip
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote, urlparse

import requests
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials

# ---------------- settings (override with env vars) ----------------
SCOPES = ["https://www.googleapis.com/auth/webmasters"]
WM = "https://www.googleapis.com/webmasters/v3"
INSPECT_API = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
INDEXNOW_API = "https://api.indexnow.org/indexnow"

STATE_FILE = os.getenv("STATE_FILE", "data/state.json")
REPORT_FILE = os.getenv("REPORT_FILE", "data/report.md")
INSPECT_PER_SITE = int(os.getenv("INSPECT_PER_SITE", "1800"))  # Google max 2000/day/property
MAX_MINUTES = float(os.getenv("MAX_MINUTES", "25"))            # time box for inspections
RECHECK_NOT_INDEXED_DAYS = float(os.getenv("RECHECK_NOT_INDEXED_DAYS", "3"))
RECHECK_INDEXED_DAYS = float(os.getenv("RECHECK_INDEXED_DAYS", "30"))
INDEXNOW_RESUBMIT_DAYS = float(os.getenv("INDEXNOW_RESUBMIT_DAYS", "7"))
INSPECT_DELAY = float(os.getenv("INSPECT_DELAY", "0.15"))      # stays under 600/min
INDEXNOW_KEY = os.getenv("INDEXNOW_KEY", "").strip()
SITE_FILTER = [s.strip() for s in os.getenv("SITES", "").split(",") if s.strip()]
UA = {"User-Agent": "Mozilla/5.0 (compatible; AutoIndexer/1.0)"}


# ---------------- small helpers ----------------
def log(msg):
    print(msg, flush=True)


def now():
    return dt.datetime.now(dt.timezone.utc)


def iso(d=None):
    return (d or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def days_since(stamp):
    if not stamp:
        return 1e9
    try:
        d = dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return 1e9
    return (now() - d).total_seconds() / 86400


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE) or ".", exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    os.replace(tmp, STATE_FILE)


# ---------------- sitemap discovery ----------------
def fetch(url):
    r = requests.get(url, headers=UA, timeout=30)
    r.raise_for_status()
    data = r.content
    if url.endswith(".gz") or data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_sitemap(url, seen, depth=0):
    """Return {page_url: lastmod} for a sitemap or sitemap index."""
    out = {}
    if url in seen or depth > 4:
        return out
    seen.add(url)
    try:
        root = ET.fromstring(fetch(url))
    except Exception as e:  # noqa: BLE001
        log(f"   ! could not read sitemap {url}: {e}")
        return out
    is_index = _local(root.tag) == "sitemapindex"
    for node in root:
        loc, lastmod = None, ""
        for child in node:
            name = _local(child.tag)
            if name == "loc":
                loc = (child.text or "").strip()
            elif name == "lastmod":
                lastmod = (child.text or "").strip()
        if not loc:
            continue
        if is_index:
            out.update(parse_sitemap(loc, seen, depth + 1))
        else:
            out[loc] = lastmod
    return out


def site_bases(site):
    if site.startswith("sc-domain:"):
        d = site.split(":", 1)[1]
        return [f"https://{d}/", f"https://www.{d}/"]
    return [site if site.endswith("/") else site + "/"]


def robots_sitemaps(base):
    try:
        r = requests.get(base + "robots.txt", headers=UA, timeout=20)
        if r.ok:
            return [line.split(":", 1)[1].strip()
                    for line in r.text.splitlines()
                    if line.lower().startswith("sitemap:")]
    except requests.RequestException:
        pass
    return []


def url_exists(url):
    try:
        r = requests.get(url, headers=UA, timeout=20)
        return r.ok and b"<" in r.content[:500]
    except requests.RequestException:
        return False


def belongs(url, site):
    if site.startswith("sc-domain:"):
        d = site.split(":", 1)[1].lower()
        host = (urlparse(url).hostname or "").lower()
        return host == d or host.endswith("." + d)
    return url.startswith(site)


# ---------------- Google Search Console ----------------
def gsc_sites(s):
    r = s.get(f"{WM}/sites", timeout=30)
    r.raise_for_status()
    return [x for x in r.json().get("siteEntry", [])
            if x.get("permissionLevel") != "siteUnverifiedUser"]


def gsc_sitemaps(s, site):
    r = s.get(f"{WM}/sites/{quote(site, safe='')}/sitemaps", timeout=30)
    if not r.ok:
        return []
    return [x["path"] for x in r.json().get("sitemap", []) if x.get("path")]


def gsc_submit_sitemap(s, site, sitemap):
    r = s.put(f"{WM}/sites/{quote(site, safe='')}/sitemaps/{quote(sitemap, safe='')}", timeout=30)
    return r.status_code in (200, 204), r.status_code


def gsc_inspect(s, site, url):
    r = s.post(INSPECT_API, json={"inspectionUrl": url, "siteUrl": site}, timeout=60)
    if r.status_code == 429:
        return "QUOTA"
    if not r.ok:
        return {"error": f"{r.status_code}: {r.text[:160]}"}
    res = r.json().get("inspectionResult", {}).get("indexStatusResult", {})
    return {
        "verdict": res.get("verdict", ""),
        "coverage": res.get("coverageState", ""),
        "last_crawl": res.get("lastCrawlTime", ""),
    }


# ---------------- IndexNow ----------------
def indexnow_key_ok(host):
    try:
        r = requests.get(f"https://{host}/{INDEXNOW_KEY}.txt", headers=UA, timeout=20)
        return r.ok and INDEXNOW_KEY in r.text
    except requests.RequestException:
        return False


def indexnow_submit(host, urls):
    sent = 0
    for i in range(0, len(urls), 10000):
        chunk = urls[i:i + 10000]
        body = {
            "host": host,
            "key": INDEXNOW_KEY,
            "keyLocation": f"https://{host}/{INDEXNOW_KEY}.txt",
            "urlList": chunk,
        }
        r = requests.post(INDEXNOW_API, json=body, timeout=60,
                          headers={"Content-Type": "application/json; charset=utf-8"})
        if r.status_code in (200, 202):
            sent += len(chunk)
        else:
            log(f"   ! IndexNow {host}: HTTP {r.status_code} {r.text[:120]}")
            break
    return sent


# ---------------- main ----------------
def main():
    oauth = os.getenv("GSC_OAUTH", "").strip()
    raw = os.getenv("GSC_SERVICE_ACCOUNT", "").strip()
    if oauth:
        # Your own Google account (made by get_token.py) — preferred.
        o = json.loads(oauth)
        creds = Credentials(None, refresh_token=o["refresh_token"],
                            token_uri="https://oauth2.googleapis.com/token",
                            client_id=o["client_id"], client_secret=o["client_secret"],
                            scopes=SCOPES)
        log("Auth: your Google account (GSC_OAUTH)")
    elif raw:
        creds = service_account.Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
        log("Auth: service account (GSC_SERVICE_ACCOUNT)")
    else:
        sys.exit("Missing GSC_OAUTH secret. Run get_token.py in Termux to create it.")
    s = AuthorizedSession(creds)

    state = load_state()
    urls = state.setdefault("urls", {})
    quota = state.setdefault("quota", {})
    today = now().strftime("%Y-%m-%d")
    deadline = time.time() + MAX_MINUTES * 60
    out_of_time = False

    sites = gsc_sites(s)
    if SITE_FILTER:
        sites = [x for x in sites if x["siteUrl"] in SITE_FILTER
                 or x["siteUrl"].replace("sc-domain:", "") in SITE_FILTER]
    # Domain properties first so they own their URLs; URL-prefix duplicates are skipped.
    sites.sort(key=lambda x: (not x["siteUrl"].startswith("sc-domain:"), x["siteUrl"]))
    if not sites:
        log("No properties found. Add the service-account email as a Full user "
            "in each Search Console property (Settings > Users and permissions).")

    handled = set()
    summary = []

    for entry in sites:
        site = entry["siteUrl"]
        log(f"\n== {site} ({entry.get('permissionLevel')})")

        # 1) sitemaps
        sitemaps = list(dict.fromkeys(gsc_sitemaps(s, site)))
        for base in site_bases(site):
            for sm in robots_sitemaps(base):
                if sm not in sitemaps and belongs(sm, site):
                    sitemaps.append(sm)
        if not sitemaps:
            for base in site_bases(site):
                for name in ("sitemap.xml", "sitemap_index.xml"):
                    if url_exists(base + name):
                        sitemaps.append(base + name)
                        break
                if sitemaps:
                    break
        submitted = 0
        for sm in sitemaps:
            ok, code = gsc_submit_sitemap(s, site, sm)
            submitted += ok
            if not ok:
                log(f"   ! sitemap submit {sm}: HTTP {code}")
        log(f"   sitemaps: {len(sitemaps)} found, {submitted} (re)submitted to Google")

        # 2) collect URLs
        seen = set()
        found = {}
        for sm in sitemaps:
            found.update(parse_sitemap(sm, seen))
        found = {u: lm for u, lm in found.items() if belongs(u, site) and u not in handled}
        handled.update(found)
        log(f"   urls in sitemaps: {len(found)}")

        for u, lm in found.items():
            rec = urls.get(u)
            if rec is None:
                urls[u] = {"site": site, "lastmod": lm, "new": True}
            else:
                rec["site"] = site
                if lm and lm != rec.get("lastmod"):
                    rec["lastmod"] = lm
                    rec["changed"] = True

        # 3) inspect within quota
        q = quota.get(site, {})
        if q.get("date") != today:
            q = {"date": today, "used": 0}
        budget = max(0, INSPECT_PER_SITE - q["used"])

        def priority(u):
            r = urls[u]
            if "checked" not in r:
                return (0, 0)
            if r.get("changed"):
                return (1, 0)
            age = days_since(r.get("checked"))
            if r.get("verdict") != "PASS" and age >= RECHECK_NOT_INDEXED_DAYS:
                return (2, -age)
            if r.get("verdict") == "PASS" and age >= RECHECK_INDEXED_DAYS:
                return (3, -age)
            return (9, 0)

        queue = sorted((u for u in found if priority(u)[0] < 9), key=priority)
        inspected = 0
        for u in queue:
            if inspected >= budget:
                break
            if time.time() > deadline:
                out_of_time = True
                break
            res = gsc_inspect(s, site, u)
            if res == "QUOTA":
                log("   Google inspection quota reached for today on this property.")
                q["used"] = INSPECT_PER_SITE
                break
            inspected += 1
            q["used"] += 1
            rec = urls[u]
            if "error" in res:
                rec["error"] = res["error"]
            else:
                rec.update(res)
                rec.pop("error", None)
                rec["checked"] = iso()
                rec.pop("changed", None)
            if inspected % 100 == 0:
                log(f"   ...inspected {inspected}")
                save_state(state)
            time.sleep(INSPECT_DELAY)
        quota[site] = q
        log(f"   inspected this run: {inspected} (used today: {q['used']}/{INSPECT_PER_SITE})")

        site_urls = [urls[u] for u in found]
        summary.append({
            "site": site,
            "sitemaps": len(sitemaps),
            "total": len(found),
            "indexed": sum(1 for r in site_urls if r.get("verdict") == "PASS"),
            "not_indexed": sum(1 for r in site_urls if r.get("checked") and r.get("verdict") != "PASS"),
            "unchecked": sum(1 for r in site_urls if not r.get("checked")),
            "inspected": inspected,
            "pages": found,
        })
        save_state(state)

    # 4) IndexNow
    indexnow_lines = []
    if not INDEXNOW_KEY:
        indexnow_lines.append("IndexNow skipped: no INDEXNOW_KEY secret set.")
    else:
        by_host = {}
        for u in handled:
            r = urls[u]
            due = (r.get("new") or r.get("changed")
                   or (r.get("verdict") != "PASS"
                       and days_since(r.get("indexnow")) >= INDEXNOW_RESUBMIT_DAYS))
            if due:
                by_host.setdefault(urlparse(u).hostname, []).append(u)
        for host, host_urls in sorted(by_host.items()):
            if not indexnow_key_ok(host):
                indexnow_lines.append(f"- {host}: key file https://{host}/{INDEXNOW_KEY}.txt "
                                      f"not found — upload it to this site.")
                continue
            sent = indexnow_submit(host, host_urls)
            for u in host_urls[:sent]:
                urls[u]["indexnow"] = iso()
                urls[u].pop("new", None)
            indexnow_lines.append(f"- {host}: {sent}/{len(host_urls)} URLs sent")
            log(f"IndexNow {host}: {sent}/{len(host_urls)}")

    # prune URLs that left all sitemaps (only for sites processed this run)
    processed = {x["site"] for x in summary}
    for u in [u for u, r in urls.items() if r.get("site") in processed and u not in handled]:
        del urls[u]
    state["last_run"] = iso()
    save_state(state)

    # 5) report
    lines = [f"# Indexing report — {iso()}", ""]
    if out_of_time:
        lines += [f"_Time box of {MAX_MINUTES:g} min reached; next run continues._", ""]
    lines += ["| Property | URLs | Indexed | Not indexed | Not yet checked | Checked today |",
              "|---|---|---|---|---|---|"]
    for x in summary:
        lines.append(f"| {x['site']} | {x['total']} | {x['indexed']} | {x['not_indexed']} "
                     f"| {x['unchecked']} | {x['inspected']} |")
    lines += ["", "## IndexNow (Bing, Yandex & others)", ""] + (indexnow_lines or ["Nothing new to send."])
    lines += ["", "## Not indexed on Google — request these manually in Search Console", ""]
    for x in summary:
        bad = [(u, urls[u]) for u in x["pages"] if urls[u].get("checked") and urls[u].get("verdict") != "PASS"]
        if not bad:
            continue
        lines.append(f"### {x['site']} ({len(bad)})")
        groups = {}
        for u, r in bad:
            groups.setdefault(r.get("coverage") or "Unknown", []).append(u)
        for reason, us in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"**{reason}** — {len(us)}")
            lines += [f"- {u}" for u in us[:25]]
            if len(us) > 25:
                lines.append(f"- …and {len(us) - 25} more")
        lines.append("")
    report = "\n".join(lines) + "\n"
    os.makedirs(os.path.dirname(REPORT_FILE) or ".", exist_ok=True)
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write(report)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(report)
    log("\nDone. Report written to " + REPORT_FILE)


if __name__ == "__main__":
    main()
