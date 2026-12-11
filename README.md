# Auto Indexer

A GitHub Action that runs every day and, for **every property in your Google Search Console**:

1. Finds all sitemaps (from Search Console, robots.txt, or /sitemap.xml) and **resubmits them to Google**.
2. Reads every URL in them.
3. Checks each URL's Google index status with the official **URL Inspection API**: up to 1,800 per property per day (Google's limit is 2,000).
4. Sends new, changed and not-indexed URLs to **IndexNow** (Bing, Yandex, Seznam, Naver, Yep). These are usually indexed within hours.
5. Writes `data/report.md`, which lists every page Google has **not** indexed, grouped by reason.

It remembers progress in `data/state.json`, so it never wastes quota re-checking the same page.
New pages are checked first, then changed pages, then not-indexed pages every 3 days, then indexed pages every 30 days.

Everything uses official APIs within their limits, so it carries no ban risk.

> Google has no public API to "Request indexing" for normal pages. For your most important not-indexed pages, open the report and press **Request indexing** in Search Console. You get about 10 a day per property.

---

## Setup (all doable from your phone)

### 1. Create the repo
Create a new GitHub repo (**public** on the free plan so the dashboard works; see "Your dashboard") and upload these files, keeping the folders:
```
indexer.py
dashboard.py
dashboard_template.html
requirements.txt
README.md
.github/workflows/indexer.yml
data/.gitkeep
```

### 2. Google service account (one time)
1. Go to https://console.cloud.google.com → create a project (e.g. `auto-indexer`).
2. **APIs & Services → Library** → enable **Google Search Console API**.
3. **IAM & Admin → Service Accounts → Create**. Name it `indexer` and skip the roles.
4. Open it → **Keys → Add key → JSON**. A `.json` file downloads.
5. Copy the service account email (like `indexer@auto-indexer.iam.gserviceaccount.com`).

### 3. Give it access to your sites
In **Search Console**, for **each** property: **Settings → Users and permissions → Add user**, paste the email, and choose **Full** permission.
(Full is needed so it can submit sitemaps. Any property you add later is picked up automatically once you add this user to it.)

### 4. IndexNow key
1. Make up a key: 32 letters/numbers, e.g. `a3f9c1d27b8e4f6a9c0d1e2f3a4b5c6d`.
2. On **every domain**, upload a file named `<key>.txt` to the root, containing only the key.
   Example: `https://taperwrap.app/a3f9c1d27b8e4f6a9c0d1e2f3a4b5c6d.txt`
   (If a domain is missing the file, the report tells you; the other domains keep working.)

### 5. Add the secrets
Repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Name | Value |
|---|---|
| `GSC_SERVICE_ACCOUNT` | the whole content of the downloaded `.json` file |
| `INDEXNOW_KEY` | your key from step 4 |

### 6. Run it
**Actions → Auto Indexer → Run workflow**. After that it runs every day at 06:30 PKT.
Results appear in the run's **Summary** and in `data/report.md`.

To run only some sites, type them in the "sites" box, e.g. `taperwrap.app,voxcraft.site`.

---

## Your dashboard

After every run, the Action publishes a dashboard page (**Index Watch**) to GitHub Pages. It shows:
- **Totals:** indexed, not indexed and not-checked-yet counts, plus the change since the last run.
- **Trend:** a chart of indexed pages over time.
- **Sites:** one card per domain with its index %, daily quota used and IndexNow pings.
- **Pages:** every page, filterable by site, status, Google's reason and search text.
- **Request button:** each not-indexed page has one. It opens Google's URL Inspection for that page, where you press **Request indexing**. The dashboard then marks the page as requested for 7 days.
- **Run now:** a button that opens the Actions page so you can start a run immediately.

**Turn it on (one time):** Repo → **Settings → Pages → Source: GitHub Actions**. Your link is `https://<your-username>.github.io/<repo-name>/` and also appears on every run under "github-pages".

> GitHub Pages on a **private** repo needs a paid GitHub plan. On the free plan, make the repo **public**. Your secrets stay hidden, and the page only shows your public page URLs and their index status. The dashboard is also set to `noindex`, so search engines won't list it.

## Settings (optional, in the workflow `env:`)
| Variable | Default | Meaning |
|---|---|---|
| `INSPECT_PER_SITE` | 1800 | Google inspections per property per day (max 2000) |
| `MAX_MINUTES` | 25 | Time limit for inspections per run; the next run continues |
| `RECHECK_NOT_INDEXED_DAYS` | 3 | How often not-indexed pages are re-checked |
| `RECHECK_INDEXED_DAYS` | 30 | How often indexed pages are re-checked |
| `INDEXNOW_RESUBMIT_DAYS` | 7 | How often not-indexed pages are re-pinged on IndexNow |

## Tips to get Google to index faster
- Link new pages from your homepage or other strong pages. This is the biggest factor.
- Keep `<lastmod>` accurate in sitemaps. Google trusts it when it's honest.
- "Crawled – currently not indexed" usually means thin or duplicate content. Improve the page rather than re-requesting it.
- "Discovered – currently not indexed" usually means a crawl budget or internal-link problem.
