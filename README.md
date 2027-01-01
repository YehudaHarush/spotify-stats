# Tally

A private web app that counts what you play on Spotify. You import your full listening history once, and an hourly job adds new plays after that. It is built for one person: only your Spotify account can log in.

- Pages for every track, artist and album: times streamed, minutes, hours, days, first and last play
- Top lists by streams or minutes, for 4 weeks, 6 months, a year, all time or any dates
- Listening by hour of day and by month
- A recap of every finished month: a grid of months, a full-screen story and a share card
- Listening streaks, personal records and milestones, with the day behind each one
- Share cards as PNG
- A weekly backup outside the database
- A status page and e-mail alerts when the sync fails or plays may be missing

**Stack:** Python (FastAPI, Jinja), PostgreSQL, plain CSS and JavaScript. Hosted on Google Cloud Run with Cloud Scheduler, and Neon for the database.

## Read this first: Spotify's terms

The hourly sync uses Spotify's Web API. Spotify's [Developer Policy](https://developer.spotify.com/personal/documentation/policy) (section III.13) forbids analysing Spotify content and creating listening metrics from it. The [Developer Terms](https://developer.spotify.com/personal/documentation/terms) (section IV.3) forbid keeping a permanent database of it. Neither has an exception for personal apps, as far as we could find, so Spotify could block the app's access. Imported history would stay in your database, and imports would keep working. The app credits Spotify in text and links back to it, but does not include the logo that Spotify's design guidelines ask for.

## Set it up

You need a Spotify Premium account (Spotify requires it for API access) and about 30 minutes.

### 1. Request your history

Open [Spotify account privacy](https://www.spotify.com/account/privacy/), select **Extended streaming history** and request it. Confirm the e-mail Spotify sends you. The file can take up to 30 days. Do the other steps meanwhile.

Choose the right package: "Account data" covers only one year, has no track IDs, and is refused by the import.

### 2. Create the database (Neon)

1. Sign up at [neon.com](https://neon.com) and create a project. Pick the AWS Frankfurt region, which is close to the default Cloud Run region.
2. Click **Connect**, turn **Connection pooling** off, and keep the connection string ready. You paste it in step 5.

The app creates its own tables on first start.

### 3. Create the alert (Healthchecks.io)

1. Sign up at [healthchecks.io](https://healthchecks.io) and add a check with **Period 1 hour** and **Grace time 1 hour**.
2. Confirm that your e-mail address is on its Integrations page.
3. Keep the ping URL ready. Treat it as a secret.

This check e-mails you when the app reports a failure, and also when the app goes silent, for example because the scheduler stopped.

### 4. Prepare Google Cloud

1. In the [Google Cloud console](https://console.cloud.google.com/projectcreate), create a project and link a billing account. A payment card is required even if you stay inside the free tier.
2. Under [Budgets & alerts](https://console.cloud.google.com/billing/budgets), click **Create new budget** and select **Spend cap enforcement**. Choose this project, the service **Cloud Run**, and an amount of 2 USD. If Cloud Run is not listed yet, do this right after step 5.

A [spend cap](https://docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps) pauses the app when its estimated cost for the month passes the amount, and e-mails you. It is not instant, so a small overrun is possible and is charged. It covers only Cloud Run, which is the only part that visitors can use up. The app is also limited to one small server at a time. Kept busy day and night for a whole month, that server would cost about 65 USD, so the cap stops it long before that.

New Google accounts start with a 90-day free trial, during which nothing is charged. **Before it ends, upgrade to a paid billing account** in the console. Otherwise Google stops the app and later deletes it. After the upgrade you pay only for use above the free allowances. The database is not affected, because it is in Neon, but the weekly backups are in this Google project and would be deleted with it.

### 5. Deploy

Open [Cloud Shell](https://shell.cloud.google.com) and run this with your project ID:

```bash
git clone https://github.com/YehudaHarush/spotify-stats
cd spotify-stats
PROJECT_ID=your-project-id ./deploy/gcp.sh
```

The script first prints the app address and the **Redirect URI**. When it asks for the Spotify values, create the Spotify app:

1. Open the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and click **Create app**.
2. Enter any name and description. Do not use "Spotify" in the name.
3. Under **Redirect URIs**, add the address that the script printed. It must match exactly and ends in `/auth/callback`.
4. If the form asks which APIs you plan to use, choose **Web API**. Accept the terms and click **Save**.
5. Copy the **Client ID**. Click **View client secret** to see the **Client Secret**.

Paste the values into the script. Secrets are hidden while you type and go straight to Google Secret Manager. If you do not know your Spotify user ID, press Enter.

### 6. Allow your own account

1. Open the app address and log in with Spotify. The app refuses you and shows your user ID.
2. Copy the ID into the command that the script printed at the end, and run it:

   ```bash
   gcloud run services update tally --project=your-project-id --region=europe-west1 \
     --update-env-vars=ALLOWED_SPOTIFY_USER_ID=your-id
   ```
3. Log in again.

If Spotify answers with HTTP 403, check that the account has Premium. If you log in with a different account than the one that created the Spotify app, add it under **User Management** in the Dashboard.

### 7. Check the sync and import your history

1. On the **Status** page, click **Sync now**. Your last plays appear.
2. An hour later, check that a new run is listed there. In Cloud Scheduler you can also click **Force run** on `tally-sync`.
3. When Spotify's ZIP arrives, choose it on the **Status** page. Upload the whole ZIP, so that no period is missing.

### Put it on your phone (optional)

On an iPhone, open the app address in Safari, tap **Share**, then **Add to Home Screen**, and keep **Open as Web App** on. The app needs an internet connection. The home screen app may ask you to log in once more.

## Living with it

- **Every six months, reconnect Spotify** on the Status page. Spotify ends each login after 180 days, and refreshing it does not extend that. You get a reminder 14 and 3 days before.
- **After an alert about a possible gap**, request a new history export and import it. That fills the gap.
- **To release a new version**, push to `main`. GitHub runs the tests and, if they all pass, releases the code to Cloud Run (`.github/workflows/release.yml`). This needs `./deploy/connect_github.sh` once, in Cloud Shell. In a fork, pass your own `REPO_ID` and change the project values in the workflow.
- **To change settings, secrets or the hourly job**, run `git pull` and `./deploy/gcp.sh` in Cloud Shell.
- **To add the alert URL later**, run `./deploy/gcp.sh` again. It asks for every value that is still missing.
- **Always use the address that the script printed.** Cloud Run may show a second address for the same service, and logging in does not work there.

### Backups

Every Sunday at 04:20 Israel time, the app copies its data to a private Cloud Storage bucket in your Google project, named `your-project-id-tally-backups`. `deploy/gcp.sh` creates the bucket and the weekly job, and starts a first backup. **Back up now** on the Status page makes an extra one.

- Each backup is a ZIP with one CSV file per table, so you can also open it without this app.
- Backups are deleted after a year. The app can add backups but cannot read, change or delete them.
- The saved Spotify login is not included.
- You get an e-mail when a backup fails, or when none has run for 8 days. This uses the Healthchecks.io alert.
- Deleting synced plays in the app does not remove them from existing backups.

To see or download backups, open [Cloud Storage](https://console.cloud.google.com/storage/browser) or use the commands below.

**To restore**, create a new, empty Neon project and copy its connection string, as in step 2. Then run this in Cloud Shell, in the `spotify-stats` folder:

```bash
gcloud storage ls gs://your-project-id-tally-backups
gcloud storage cp gs://your-project-id-tally-backups/tally-DATE.zip .
python3 -m venv ~/tally-venv && ~/tally-venv/bin/pip install -q -r requirements.txt
~/tally-venv/bin/python -m scripts.restore_backup tally-DATE.zip
```

The script asks for the new connection string, loads everything or nothing, and compares the row counts. It refuses a database that already has listening data. To move the app to the new database, save the string as a new version of the secret and release again:

```bash
read -rsp "New connection string: " url && printf '%s' "$url" | gcloud secrets versions add tally-database-url --data-file=- --project=your-project-id
PROJECT_ID=your-project-id ./deploy/gcp.sh
```

Then log in and connect Spotify again.

### Costs

Expected: zero to a few cents a month.

| Service | Free allowance (checked December 2026) | This app |
|---|---|---|
| Cloud Run | 180,000 vCPU-seconds, 2 million requests | One short run an hour, plus your visits |
| Cloud Scheduler | 3 jobs per billing account | 2 jobs |
| Cloud Storage | None in this region. About 0.02 USD per GB a month | About 5 MB a backup for 234,000 plays, so about one cent a month after a full year |
| Secret Manager | 6 active secret versions | 5 |
| Artifact Registry | 0.5 GB | About 70 MB per release. Delete old images after several releases |
| Neon | 1 GB storage, 100 CU-hours a month | About 90 MB for 234,000 plays, and roughly 15 CU-hours |
| Healthchecks.io | 20 checks | 1 |

Google lists outbound data to the Middle East at 0.15 USD per GB, and its pages differ on whether the first GB each month is free there. One person's use of this app is far below 1 GB.

## Speed

- Tabs and filters change inside the page (`app/static/app.js`). A page that was seen before shows at once and is refreshed in the background.
- A service worker (`app/static/sw.js`) keeps the last pages in your browser, so the app opens at once while the server is still waking up. Logging out deletes them.
- The server keeps query results in memory for up to five minutes and drops them after every sync, import or login (`app/cache.py`). This relies on there being a single instance.
- To measure with invented data, create an empty local database whose name ends in `_perf` and run `python -m scripts.make_load_data postgresql://.../stats_perf 150000`. The script refuses any other name, and any database that already has plays.

## How it counts

- A **stream** is a play of at least 30 seconds. **Minutes** add up every play, including short ones. First and last play also include short ones.
- **One song on several releases is one track**, matched by title and artist. A remaster or live version has a different title, so it stays separate.
- **Artists are album artists**, because that is all the export contains. Guest artists are not counted, and compilations usually belong to "Various Artists".
- **An artist whose name Spotify changed**, for example from Hebrew to English, stays one artist. Two names are merged only if Spotify links them (the same track or the same artist ID) and they sound alike (`app/aliases.py`). The name with more streams is shown, and search finds both. Importing an export again also merges artists that were split before.
- Podcasts and audiobooks are skipped.
- A **streak** is a run of days with at least one stream. One missed day ends it. Today counts as missed only once it is over.
- **Milestones** are 10, 25, 50, 75 and 100 streams of a track, and 50, 100, 250, 500 and 1,000 of an artist (`LEVELS` in `app/records.py`). Home shows a card for the latest one, from 25 for a track and 100 for an artist, until you open it or two weeks pass. An import recalculates every record, but shows no cards for the past.
- Times are stored in UTC and shown in Israel time. Hours and months follow the timestamp Spotify gives, which in the export is the end of the play.

### Two sources, no duplicates

The export has the real listening time. The hourly sync does not, so its rows use the full song length and are marked as estimated.

When an imported file covers a period, its rows replace the synced rows of that period. The two sources can give one play different timestamps, so at the edges of the period plays are paired by song and closeness in time, one to one. Uploading the same file twice, or syncing the same list twice, changes nothing.

### Known limits

- The API returns only the last 50 plays. If more than 50 songs are played between two syncs, or the sync is down for hours, plays are lost until the next import. The app warns when a sync finds 50 new plays.
- Songs you skip early are counted at full length if Spotify lists them, until an import corrects them.
- Spotify does not document whether its API timestamp is the start or the end of a play. The app handles both. If one song plays on repeat exactly at the edge of an import, one play there may be miscounted.
- Upload every audio file of an export together. A period without its file is treated as not covered.
- Covers load gradually, up to 500 albums per sync, most played first.

## Security

- Every page needs a login, and only the Spotify user in `ALLOWED_SPOTIFY_USER_ID` gets one.
- The app asks Spotify for one permission: `user-read-recently-played`.
- The refresh token is encrypted (Fernet) in the database, and its key is in Secret Manager. Access tokens are never saved.
- The hourly endpoint accepts only a Google-signed token from the scheduler's own service account.
- IP addresses and other details in the export are removed by your browser before upload. The server also ignores them.
- Backups are in a private bucket that cannot be made public by mistake.
- **Disconnect Spotify** on the Status page deletes the token and, if you choose, all synced plays.

If you change the token key, connect Spotify again.

## Run it on your computer

Needs Python 3.12 or later, and Docker for PostgreSQL.

```bash
docker run -d --name tally-db -p 5432:5432 -e POSTGRES_USER=tally -e POSTGRES_PASSWORD=tally postgres:17
python -m venv .venv
.venv\Scripts\activate            # macOS or Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
```

Copy `.env.example` to `.env` and set `DATABASE_URL=postgresql://tally:tally@127.0.0.1:5432/tally`, a `SESSION_SECRET` (the file shows how to make one) and `DEV_LOGIN=1`. Then:

```bash
python -m scripts.make_sample_data sample/history.zip
uvicorn app.main:create_app --factory --env-file .env
```

Open <http://127.0.0.1:8000>, click **Enter without Spotify**, and import `sample/history.zip` on the Status page. The sample is invented data. Use a separate database for it.

To use real Spotify login locally, also fill in the Spotify values and `TOKEN_KEY`, and add `http://127.0.0.1:8000/auth/callback` as a Redirect URI. Spotify does not accept `localhost`.

### Tests

```bash
docker exec tally-db createdb -U tally stats_test
# PowerShell: $env:TEST_DATABASE_URL="postgresql://tally:tally@127.0.0.1:5432/stats_test"
export TEST_DATABASE_URL=postgresql://tally:tally@127.0.0.1:5432/stats_test
playwright install chromium       # for the browser tests, which are skipped without it
python -m pytest
```

The tests wipe their database, so they refuse any database whose name does not end in `_test`. Spotify is replaced by a stand-in (`tests/fake_spotify.py`).

## Code map

| File | What it does |
|---|---|
| `app/migrations/` | Database schema. New files run once, in order, at start |
| `app/importer.py` | Reads export files |
| `app/reconcile.py` | Decides which synced rows an export replaces |
| `app/sync.py`, `app/spotify.py` | Hourly sync, artwork, Spotify client |
| `app/backup.py`, `scripts/restore_backup.py` | Weekly backup, and how to load one |
| `app/account.py` | Encrypted login and token refresh |
| `app/stats.py` | All statistics, as SQL. The view `v_plays` is handy for your own queries |
| `app/cache.py` | Query results kept in memory |
| `app/main.py`, `app/web.py`, `app/templates/`, `app/static/` | Pages and access control |
| `deploy/gcp.sh`, `deploy/connect_github.sh` | Setup, scheduled jobs, and the one-time link for releases from GitHub |

The bundled [Rubik](https://github.com/googlefonts/rubik) font (OFL) and [fflate](https://github.com/101arrowz/fflate) (MIT) keep their own licences, in `app/static`.
