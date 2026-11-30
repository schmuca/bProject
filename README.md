# Allegiant Air ADS-B Fleet Tracker (`bProject`)

Automated ADS-B flight telemetry archive and live web overview for Allegiant Air's fleet (**131 tracked aircraft**), powered by `adsb.lol` and GitHub Actions.

- **Live Web Overview:** https://schmuca.github.io/bProject/
- **Raw Telemetry Archive:** `data/raw/YYYY-MM-DD.jsonl` (one JSON object per aircraft ping with all raw `adsb.lol` fields + fleet metadata)
- **Fleet Registry:** `fleet_registry.csv` (reconciled from Planespotters.net + FAA/`tar1090-db`)

---

## Reliable 10-Minute Polling (No-Code Setup)

GitHub Actions' built-in `schedule` trigger is best-effort and frequently delays or skips 10-minute runs on free repositories (sometimes only firing every 4–8 hours).

To get exact, reliable **every-10-minute** polling with zero coding (takes ~2 minutes, completely free):

1. **Create a GitHub token:**
   - Go to **GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
   - Under **Repository access**, select **Only select repositories** → `schmuca/bProject`.
   - Under **Repository permissions**, set **Actions** to **Read and write** (and **Contents** to **Read and write** if using `repository_dispatch`).
   - Click **Generate token** and copy it.
2. **Create a free job on [cron-job.org](https://cron-job.org):**
   - Click **Create Cronjob**.
   - **Title:** `Poll Allegiant ADS-B`
   - **URL:** `https://api.github.com/repos/schmuca/bProject/actions/workflows/poll.yml/dispatches`
   - **Schedule:** Every **10 minutes**
   - Under **Advanced**:
     - **Request method:** `POST`
     - **Headers:**
       - `Accept`: `application/vnd.github+json`
       - `Authorization`: `Bearer YOUR_GITHUB_TOKEN_HERE`
       - `User-Agent`: `cron-job-org`
     - **Request body:** `{"ref":"main"}`
   - Click **Create**.

Every 10 minutes, `cron-job.org` will trigger the GitHub Actions workflow directly, which polls `adsb.lol`, appends new telemetry to `data/raw/`, and refreshes the live web dashboard automatically.