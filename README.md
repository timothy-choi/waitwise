# WaitWise

WaitWise helps people decide when to visit a place. The homepage searches a city, neighborhood, or postal code and lists nearby venues. A place page shows recent reports, a current wait estimate, and a form that saves an observed wait. A JSON API accepts the same kind of crowd report. A separate collector stores opening hours for real OpenStreetMap places and the current weather at those places. A separate analyzer saves one recommended arrival window per place.

Places shipped with the seed command are fictional. The demo directory and those place pages label them as demo data. Venues found by location search are real OpenStreetMap places and are not labeled as fictional.

## Prerequisites

- Python 3.11 or newer (`python3` on this machine is 3.13)
- Docker Desktop, with the `docker compose` command

Run the commands below from the repository root on macOS. Port 5000 is often taken by AirPlay Receiver, so Flask listens on port 5001.

## Set up and run

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
set -a
source .env
set +a
docker compose up -d --wait
alembic upgrade head
flask --app waitwise seed
flask --app waitwise run
```

`DATABASE_URL` in `.env` points at the local Docker database. `.env` is gitignored. `.env.example` is the tracked local example and contains no production credentials.

The app reads `DATABASE_URL` from the environment. Copying `.env` and sourcing it is what configures that variable. Flask also loads `.env` when `python-dotenv` is installed, and Alembic loads the same file before it connects. The collector and the analyzer use that same variable and do not need an API key.

Open [http://127.0.0.1:5001/](http://127.0.0.1:5001/). The homepage is a location form. Graders open the fictional directory with **Try the demo**, or at [http://127.0.0.1:5001/demo](http://127.0.0.1:5001/demo) after the seed command above. The demo page does not call Nominatim or Overpass. Existing place pages stay at `/places/<id>`.

## Upgrade an existing database

If PostgreSQL already has the M1 schema, apply the later migration instead of recreating the database:

```bash
source .venv/bin/activate
set -a
source .env
set +a
docker compose up -d --wait
alembic upgrade head
alembic check
```

`alembic upgrade head` adds provider columns on `places`, creates `weather_observations`, and creates `forecasts`. Existing places and wait reports stay in place. `alembic check` reports whether the models still match the database.

## Routes

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/` | Location form. A submitted `location` is geocoded. One match searches nearby venues. Several matches list choices with region and country. Optional `choice` selects one result. Optional `q` filters those venues by name. |
| GET | `/demo` | Fictional seed places only. Optional `q` searches those names. |
| GET | `/places/<place_id>` | Shows the place, recent reports, the current wait estimate, the saved arrival recommendation, and the report form. Unknown ids return an HTML 404. |
| POST | `/places/<place_id>/reports` | Accepts form field `wait_minutes` as a whole number from 0 through 240. A valid report is stored with server-side UTC timestamps and the browser is redirected to the place page. Invalid input redisplays a field error and writes nothing. |
| GET | `/api/v1/places` | JSON array of places. Optional `q` uses the literal name search across saved places. Optional `slug` returns that one place, or `[]`. `slug` is used when both are present. |
| GET | `/api/v1/places/<place_id>` | JSON place details, recent reports, the current wait estimate, and the saved `forecast`. Unknown ids return JSON `{"error": "Place not found."}` with status 404. |
| POST | `/api/v1/places/<place_id>/reports` | Accepts a JSON object `{"wait_minutes": <integer>}`. A valid crowd report is stored and returned with status 201. Invalid JSON is status 400 and writes nothing. |

The current estimate is the median of reports observed in the last hour. It includes the sample count and the latest observation time. The HTML page shows that time in the place's time zone. The API returns a number of minutes, or `null` when the hour has no reports, plus `latest_observed_at` in ISO 8601. If that hour has no reports, the estimate is unavailable.

HTML search and the API both treat the query as literal text. `%` and `_` are not wildcards.

### API examples

```bash
curl -sS -D - "http://127.0.0.1:5001/api/v1/places?slug=harbor-and-rye"
curl -sS -D - "http://127.0.0.1:5001/api/v1/places/1"
curl -sS -D - -H "Content-Type: application/json" \
  -d '{"wait_minutes": 15}' \
  "http://127.0.0.1:5001/api/v1/places/1/reports"
curl -sS -D - -H "Content-Type: application/json" \
  -d '{"wait_minutes": "15"}' \
  "http://127.0.0.1:5001/api/v1/places/1/reports"
```

A saved report looks like:

```json
{
  "id": 217,
  "place_id": 1,
  "wait_minutes": 15,
  "observed_at": "2026-12-03T18:45:00.000000+00:00",
  "received_at": "2026-12-03T18:45:00.000000+00:00",
  "source": "crowd"
}
```

Timestamps are UTC ISO 8601. `source` is `crowd` for form and API submissions, and `seed` for generated demo rows. The place detail response includes that report in `reports`, and its `estimate.minutes` is either a number or `null`.

These request bodies are rejected with status 400 and do not insert a row: missing `wait_minutes`, `null`, a boolean, a string, a decimal, a value outside 0 through 240, a non-object JSON body, malformed JSON, and a request that is not `application/json`. An unknown place id is status 404 for both the API and the HTML page. The HTML 404 is an HTML page. The API 404 is JSON.

## Find a place

The homepage accepts a city, neighborhood, or postal code. WaitWise geocodes that text only after the form is submitted, then searches for nearby venues. When more than one area matches, the page lists each choice with its region and country when the geocoder sent them. The name field on the result page filters that area's venues.

The page distinguishes these outcomes:

- Location search is not configured: neither LocationIQ nor a Nominatim URL is selected. The page says so and does not call a geocoder. `/demo` and saved place pages still open, and wait reports can still be submitted.
- Unknown location: the geocoder returned no match.
- No matching venues: the area was found and the venue search returned nothing, or the name filter matched nothing.
- Temporary provider failure: the configured geocoder or Overpass did not answer. Saved place pages still open, and wait reports can still be submitted.

A new real venue shows an unavailable current estimate until a crowd report arrives in the last hour, and an unavailable recommendation until its opening hours are known and the analyzer has enough reports. Searching the same venue again keeps its place id and its reports. Demo observations stay on `/demo`.

Use my location is a separate button. The browser asks for coordinates only after that click. The coordinates are posted to the server for one venue search and are not stored or placed in a URL. The page says that the lookup uses the visitor's location. Typed search and Try the demo stay available when location access is denied, the browser cannot provide a location, or the coordinates cannot be used. A location search discovers venues. It does not run the collector.

### Provider limits

Location search is off until Heroku config selects a provider. The Tests job and the deployment smoke check do not set these variables and do not call a geocoder or Overpass.

LocationIQ is the hosted geocoder. These are the config vars for the `waitwise` app:

```bash
heroku config:set GEOCODER_PROVIDER=locationiq -a waitwise
heroku config:set LOCATIONIQ_API_KEY=the-key-from-the-LocationIQ-dashboard -a waitwise
```

`GEOCODER_PROVIDER` must be the value `locationiq`. `LOCATIONIQ_API_KEY` is the key from the LocationIQ dashboard. The app sends it only as the `key` query parameter on `https://us1.locationiq.com/v1/search`, together with `format=json`, `addressdetails=1`, and a limit of 5. The key is not rendered, logged, or copied into an error message. An empty result stays an unknown location. A rate limit or other provider failure shows the temporary-unavailable message and leaves saved places in place. A missing key shows the configuration message and does not call LocationIQ. Pages that show LocationIQ results include a link whose text is `Search by LocationIQ.com` and whose target is `https://locationiq.com`. Do not commit the key.

Nominatim remains available for an explicit deployment. Leave `GEOCODER_PROVIDER` unset, or set it to `nominatim`, and set the search URL:

```bash
heroku config:unset GEOCODER_PROVIDER -a waitwise
heroku config:set NOMINATIM_URL=https://nominatim.example/search -a waitwise
```

The public Nominatim endpoint is `https://nominatim.openstreetmap.org/search`. Use it only with the single web worker already in the Procfile.

To turn location search off again:

```bash
heroku config:unset GEOCODER_PROVIDER -a waitwise
heroku config:unset LOCATIONIQ_API_KEY -a waitwise
heroku config:unset NOMINATIM_URL -a waitwise
```

Nominatim usage policy: https://operations.osmfoundation.org/policies/nominatim/

- Leaving the provider unset shows a configuration message and does not use an implicit public Nominatim URL.
- When `GEOCODER_PROVIDER=locationiq` is set, that choice wins even if `NOMINATIM_URL` is also set.
- When the public Nominatim host is selected, every Nominatim instance in the web process shares one request per second. The Procfile starts one Gunicorn web worker, so the limit covers the app. Do not add web workers while `NOMINATIM_URL` points at that host. Searches run only after a person submits the form. The page does not autocomplete.
- Results are cached for 10 minutes. At most 5 choices are shown.
- The request uses the WaitWise User-Agent. Do not send personal data; the query is the place text from the form.
- Venue data stays © OpenStreetMap contributors under the Open Database License, shown in the page footer. A self-hosted or other compatible Nominatim URL is the Nominatim configuration to use when the single-worker public limit is not the intended deployment.

Overpass venue search uses the same interpreters as the collector. `WAITWISE_OVERPASS_URLS` is a comma-separated override. The public `overpass-api.de` instance is aimed at OpenStreetMap community use and discourages interactive website traffic, so each search is one small cached query and the URL list can move to another interpreter.

- Radius is 1500 meters. `WAITWISE_SEARCH_RADIUS_METERS` cannot raise it above 1500.
- At most 20 venues. `WAITWISE_NEARBY_VENUE_LIMIT` cannot raise that cap.
- Query timeout is 25 seconds. Responses larger than 1 MB are rejected. Repeated coordinates are cached for 10 minutes.
- Amenities: cafe, restaurant, fast food, clinic, doctors, pharmacy, bank, and library.
- Unknown or unsupported opening hours are stored as unknown. A later refresh that cannot parse hours keeps the last valid week.
- Each venue's IANA time zone comes from its coordinates through the offline `timezonefinder` dataset. A coordinate with no usable zone is skipped.

The collector still refreshes the curated places first. It then refreshes up to 10 discovered venues that are not in that curated set. Venues that have never been attempted come first, then the oldest `refresh_attempted_at`, then the place id. Selecting a venue records that attempt even when Overpass omits it or the element cannot be saved. `refresh_succeeded_at` changes only when that venue's refresh commits. The collector publishes `place_inputs_refreshed` only after that commit. Updating the attempt time alone publishes nothing. A later search keeps both timestamps, the place id, the reports, and the last valid opening hours. If the discovered batch cannot be fetched, the curated rows that already committed stay, the command exits nonzero, and visitors can still open saved places.

## Seed data

```bash
flask --app waitwise seed
```

The command loads fictional restaurants, clinics, government offices, and coffee shops, including observations from the last hour so a current estimate is visible. It also stores 14 days of history at each place's open half-hours. Fourteen days puts two observations on each weekday, which is the minimum the forecast will use. Each seed report has a stable key. Running the command again updates those same rows and does not insert duplicates. Reports submitted through the form or the API use source `crowd` and are left as they are. The collector does not update seed places or seed reports.

## Collector

Stop Flask first (Ctrl-C in its terminal) so the collector is clearly a separate process. PostgreSQL keeps running.

```bash
source .venv/bin/activate
set -a
source .env
set +a
python -m waitwise.collector
```

The command exits 0 when every curated place, the discovered batch, and their weather observations are saved. When no discovered venues are waiting, it makes one places request, the same as before. A provider failure or a partial run prints `status: failed` or `status: partial` and exits 1. Rows that were already valid stay in the database. Run it again the same way; place rows are updated in place, and a weather observation with the same place, provider, and timestamp is not inserted twice.

The curated places are Blue Bottle Coffee on Sutter Street in San Francisco, Pike Place Chowder in Seattle, Seattle City Hall, and One Medical on Clay Street in San Francisco. Hours come from one Overpass request. The collector tries `https://overpass-api.de/api/interpreter` and, if that instance times out or returns an error, `https://overpass.openstreetmap.fr/api/interpreter`. Weather comes from one Open-Meteo request per saved place. Each request has a 5-second connect timeout and a 25-second read timeout, and responses larger than 1 MB are rejected. A failed endpoint is printed. Previously saved rows are kept when every endpoint fails.

Inspect the saved rows:

```bash
docker compose exec postgres psql -U waitwise -d waitwise -c \
  "SELECT id, name, provider, provider_id, time_zone, latitude, longitude, opening_hours FROM places WHERE provider = 'openstreetmap' ORDER BY name;"
docker compose exec postgres psql -U waitwise -d waitwise -c \
  "SELECT id, place_id, provider, observed_at, temperature_c, precipitation_mm, weather_code, wind_speed_kmh FROM weather_observations ORDER BY id;"
```

Opening hours use the same JSON shape as the seed data: a key for each weekday and a list of `[start, end]` spans. An empty list means that day is closed. A null `opening_hours` value means the hours are unknown. The supported text is a weekly schedule: `24/7`, day lists and ranges such as `Mo-Fr` or `Fr,Sa`, times `HH:MM-HH:MM` (`24:00` only as an end), comma-separated spans, and `off`. Holidays, months, sunrise/sunset, comments, and ranges that cross midnight are unsupported. If a later refresh fails or the hours are unsupported, the last parsed week is left as it was.

### Attribution

Place names, coordinates, and opening hours are © OpenStreetMap contributors and are available under the Open Database License. Location search uses Nominatim (https://operations.osmfoundation.org/policies/nominatim/). Venue facts are fetched from a public Overpass API interpreter (`https://overpass-api.de/api/interpreter`, then `https://overpass.openstreetmap.fr/api/interpreter` if the first one fails). See https://www.openstreetmap.org/copyright. Time-zone boundaries ship in `timezonefinder-data` and are also under the Open Database License.

Weather observations are from Open-Meteo.com under the CC BY 4.0 license: https://open-meteo.com/. The collector stores the current observation only. Weather is kept for inspection and is not an input to the arrival forecast.

## Forecast

Stop Flask first (Ctrl-C in its terminal). PostgreSQL keeps running. The analyzer reads and writes the same `DATABASE_URL`.

```bash
source .venv/bin/activate
set -a
source .env
set +a
python -m waitwise.analyzer
```

The command exits 0 when every place has a saved forecast. It prints `generated_at` once, then one line per place. Run it again the same way. Each place still has one row; `generated_at` and the recommendation are updated in place.

To reproduce the demo recommendation, seed first, then run the analyzer:

```bash
flask --app waitwise seed
python -m waitwise.analyzer
```

Restart Flask and open a demo place, or request its JSON:

```bash
flask --app waitwise run
curl -sS "http://127.0.0.1:5001/api/v1/places/1"
```

The HTML page shows the recommended arrival in the place's local time zone, the predicted wait, and the sample count. An ordinary window puts the time-zone abbreviation on the end time. When the two ends use different abbreviations, such as a fall-back hour, both ends show their abbreviation. A window that crosses midnight shows the date on both ends. A demo recommendation says it is based on fictional demo data. The API `forecast` object uses the same saved row. Its timestamps are UTC ISO 8601, matching `generated_at`, `recommended_start`, and `recommended_end` in PostgreSQL.

Inspect that row:

```bash
docker compose exec postgres psql -U waitwise -d waitwise -c \
  "SELECT place_id, generated_at, available, unavailable_reason, recommended_start, recommended_end, predicted_minutes, sample_count, bucket, uses_demo_data FROM forecasts ORDER BY place_id;"
```

Rules the analyzer uses:

- Look at arrival slots that fit entirely in the next 24 hours. Each slot is 30 minutes of elapsed time, aligned to the place's local `:00` or `:30`. The start is after now, and the end is at or before 24 hours from now. Boundaries are stored in UTC. `24:00` is the end of the local day. A daylight-saving gap is not turned into a slot; a repeated fall-back hour keeps both UTC instants.
- Keep a slot only when it has not started and every minute of it is inside known opening hours. An empty day list means closed. Unknown hours (`opening_hours` null) save reason `unknown_hours`.
- Estimate a slot with the median wait from the same local weekday and half-hour. Half-hours are `[HH:00, HH:30)` and `[HH:30, HH+1:00)`. The minimum is 2 observations. Below that, use the same half-hour across Monday–Friday, or across Saturday and Sunday. If that fallback also has fewer than 2 observations, skip the slot.
- Recommend the earliest supported slot among those tied for the lowest median. The row stores that wait, the sample count, and `same_weekday` or `fallback`.
- Real places ignore seed reports. Demo places may use them, and the page labels that recommendation as fictional demo data. Weather is not read.
- If no slot qualifies, the row is saved with `available` false and reason `no_open_slot` or `insufficient_history`. Replacing the row clears any previous window. The page and API also show an unavailable state when the saved window has already started (`window_started`) or when no forecast has been saved yet (`not_computed`).

## Restart Flask without losing reports

Ctrl-C stops only the Flask process. PostgreSQL keeps running in Docker, and the `waitwise-postgres` volume keeps the tables, reports, collected places, weather, and forecasts.

In a new terminal:

```bash
source .venv/bin/activate
set -a
source .env
set +a
flask --app waitwise run
```

Use the same database URL as before. Do not run `docker compose down -v` if you want to keep the data. That flag deletes the volume.

To stop PostgreSQL without deleting reports, run `docker compose stop`. Start it again with:

```bash
docker compose up -d --wait
```

`flask --app waitwise run --debug` reloads code on file changes and still uses this database.

## Unit tests

Install the development dependencies, then run the unit suite from the repository root:

```bash
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest tests/unit -q
```

`requirements-dev.txt` includes the runtime packages plus pytest. The unit tests cover opening-hour and weather cleaning, forecast rules, both wait validators, the JSON handlers, and the in-memory event broker. They use fixed timestamps and do not start PostgreSQL, RabbitMQ, or the live Overpass and Open-Meteo clients.

## Integration tests

The integration suite accepts only the local Compose database:

```text
postgresql+psycopg://waitwise:waitwise@127.0.0.1:55433/waitwise_test
```

Set that value as `TEST_DATABASE_URL`. The suite checks the host, port, and database name before it connects, and it never reads `DATABASE_URL` as a fallback. It refuses a missing or malformed URL, the development database, a different host or port, another database whose name contains `test`, and query options that change the connection target. The GitHub Actions workflow uses this same URL.

Start only the test database and the local broker, then run both suites from the repository root:

```bash
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
docker compose up -d --wait postgres-test rabbitmq
python -m pytest tests/unit -q
TEST_DATABASE_URL=postgresql+psycopg://waitwise:waitwise@127.0.0.1:55433/waitwise_test \
RABBITMQ_URL=amqp://waitwise:waitwise@127.0.0.1:5672/%2F \
  python -m pytest tests/integration -q
```

`postgres-test` listens on port 55433 and stores its data in the `waitwise-postgres-test` volume, not the development volume. `rabbitmq` listens on port 5672 with the local user and password `waitwise`. The suite applies the Alembic migrations to the test database and clears its tables before each test. Messaging tests publish and consume on the queue `waitwise_test.place_inputs_refreshed`, and they purge that queue before they publish. Provider responses come from `PlacesClientMock` and `WeatherClientMock`. `InMemoryBrokerFake` records published events in the collector test that does not open a broker. The unit suite does not connect to PostgreSQL or RabbitMQ. Neither suite calls Overpass or Open-Meteo.

## Continuous integration

`.github/workflows/pipeline.yml` runs on every push and every pull request. The Tests job uses a GitHub-hosted Ubuntu runner, installs Python from `.python-version` (3.13), and installs `requirements-dev.txt`. It starts a PostgreSQL 16 service container with test-only credentials, creates a disposable `waitwise_test` database, and waits until `pg_isready -U waitwise -d waitwise_test` succeeds. Host port 55433 is mapped to container port 5432. The same job starts a disposable RabbitMQ 3.13 service with the user and password `waitwise`, maps host port 5672 to container port 5672, and waits until `rabbitmq-diagnostics -q check_port_listener 5672` succeeds.

The job then runs two separate steps:

```bash
python -m pytest tests/unit -q
TEST_DATABASE_URL=postgresql+psycopg://waitwise:waitwise@127.0.0.1:55433/waitwise_test \
RABBITMQ_URL=amqp://waitwise:waitwise@127.0.0.1:5672/%2F \
  python -m pytest tests/integration -q
```

The unit step does not set `TEST_DATABASE_URL` or `RABBITMQ_URL`. The integration step uses the same database URL the local suite accepts, and the local broker URL above. The existing fixture checks that database target before it connects and then applies the Alembic migrations. A failing test fails the job. The workflow has read-only `contents` permission. The Tests job does not receive production credentials and does not call Overpass or Open-Meteo.

The Deploy production job runs only after Tests succeeds for a push whose ref is `refs/heads/main`. A pull request and a feature-branch push still run Tests. Deploy production is skipped for those events. The job setup, the serialization rule, and the failure checks are in Continuous delivery.

On GitHub, open the Actions tab, select the Pipeline workflow, and open the run for the commit or pull request. The Tests job lists the Unit tests and Integration tests steps, and each step log contains that suite's pytest result.

## Continuous delivery

Pushes to `main` deploy the commit that passed Tests to the existing Heroku app. The workflow file is `.github/workflows/pipeline.yml`. The deploy procedure is `.github/scripts/deploy_production.sh`. The script reads `HEROKU_API_KEY` from the environment, masks it, and does not print it. Only the Deploy the tested commit step passes that secret in. The Tests job and the checkout step do not reference it.

The production app, Postgres database, RabbitMQ worker, scheduler jobs, and monitoring stay in place. The deploy job publishes the tested commit. Add-ons, config vars, and dyno formation stay as they are. Migrations run only through the existing Procfile command `release: alembic upgrade head`. The script does not run a second migration. It waits until the release Heroku created for that build reports status `succeeded`.

### Repository Actions settings

This repository is private on GitHub Free. The deploy job does not use a GitHub Environment. Create the secret and variables on the repository before the first merge to `main`. The names are exact.

1. Open the repository on GitHub, then Settings, then Secrets and variables, then Actions.
2. On the Secrets tab, choose New repository secret. Name it `HEROKU_API_KEY`.
3. Create the token on your machine. The command prints the authorization, including the token. Paste the token into that repository secret. Revoke the authorization if the token appears in a shell transcript or a log.

```bash
heroku authorizations:create --description "waitwise GitHub Actions"
```

4. On the Variables tab, choose New repository variable. Name it `HEROKU_APP_NAME` and set the value to `waitwise`.
5. Add another repository variable named `WAITWISE_WEB_URL`. Set it to the Web URL from `heroku apps:info -a waitwise`, with no trailing slash. Copy that URL from the command. The workflow does not hardcode it.

| Name | Kind | Where | Value |
| --- | --- | --- | --- |
| `HEROKU_API_KEY` | Repository secret | Settings, Secrets and variables, Actions, Secrets | Heroku authorization token from the command above |
| `HEROKU_APP_NAME` | Repository variable | Settings, Secrets and variables, Actions, Variables | `waitwise` |
| `WAITWISE_WEB_URL` | Repository variable | Settings, Secrets and variables, Actions, Variables | Web URL from `heroku apps:info -a waitwise`, no trailing slash |

`HEROKU_API_KEY` is listed only on the Deploy the tested commit step. Feature-branch pushes and pull requests still run Tests, and the `refs/heads/main` gate skips Deploy production, so those runs do not execute the step that reads the secret.

The deploy step is the only step that reads these three names. It checks out the tested commit with full history and archives that commit. It requests signed upload URLs with `POST /apps/<app-name>/sources`, uploads the archive to the returned URL, and creates a Heroku build whose `source_blob.version` is `GITHUB_SHA`. The job accepts the release when that build succeeded, the build version is the tested SHA, and the release status is `succeeded`. When the slug records a commit, that commit must be the same SHA. The Procfile release process runs during that release. A failed release stays off the current slot.

Smoke checks run only after that successful release, or when Heroku's current release is already the tested commit. Each check is a GET, with a 20-second limit, and retries up to six times, ten seconds apart, while the web dyno boots.

- `GET /healthz` must return HTTP 200 and `{"status":"ok"}`.
- `GET /api/v1/places?slug=harbor-and-rye` must return HTTP 200 and a one-item array for the fictional demo place: `name` `Harbor & Rye`, `slug` `harbor-and-rye`, and `is_demo` true. The check then calls `GET /api/v1/places/<id>` with the id from that array. That response must use the same id, name, and slug, with `is_demo` true, an `estimate` object, and a `forecast` object. The forecast object includes `available`, `generated_at`, `recommended_start`, `recommended_end`, `minutes`, `sample_count`, `bucket`, `uses_demo_data`, `reason`, and `slots`. The numeric route is unchanged. The check does not assume the demo place is database id 1, and it does not call Nominatim or Overpass.

The place check expects the seeded Harbor & Rye slug. A database without that seed fails the place check after the release has already succeeded. The job summary records the tested commit SHA, the Heroku release version, the release status, the serialization decision, and both smoke-check results.

### One deploy at a time

Two rules keep an older queued commit from replacing a newer release.

1. The Deploy production job uses the concurrency group `waitwise-production` with `cancel-in-progress: false`. GitHub runs one production deploy at a time. A deploy that has started runs through its release migration. Later `main` pushes wait in the queue.
2. When a waiting job starts, it fetches `origin/main` and waits until Heroku has no pending build or release, for up to ten minutes. It then reads the current release. The commit on that release is the slug commit when Heroku recorded one. Otherwise it is the build `source_blob.version` for that slug. Otherwise it is a release description of the form `Deploy <sha>`. The same commit is not built again, and the smoke checks still run. A tested commit that is an ancestor of the current release is not uploaded. The job writes that decision to the summary and exits successfully. A tested commit that is a descendant is uploaded. If the two commits are not in the same history, or the current release has a slug and no resolvable commit, the job fails and does not upload.

The build poll is bounded at 15 minutes and the release poll at 10 minutes. The job itself stops after 45 minutes. A later job waits for a build that is still pending before it chooses, so a build left running by a cancelled runner is not overtaken by a second upload.

### What to check when a production run fails

Deployment fails before a release is accepted: the summary names the tested commit and says the release was not accepted. `heroku releases -a waitwise` still shows the previous release as current. The Actions log names the Heroku build ID and points to that build on Heroku. It does not download the build output or print an output-stream URL, a signed upload URL, a token, or a connection string. Fix the build in a new commit and push it to `main`. The manual commands in Production release on Heroku remain the recovery path.

The release migration fails: the build can succeed while the release status is `failed`. Heroku runs `alembic upgrade head` from the Procfile and leaves the previous release current. The Actions log names the release version and points to that release on Heroku. Run `heroku releases -a waitwise` for the release list. Fix the migration in a new commit. The next release runs `alembic upgrade head` from the Procfile again.

API error text and `git fetch` errors are still filtered before they are printed. The filter covers `postgres://`, `amqp://`, and `amqps://`.

Smoke checks fail: Heroku already reported the release `succeeded` for the tested commit, and the job still fails. The summary shows which GET failed. Confirm `WAITWISE_WEB_URL` matches the Web URL from `heroku apps:info -a waitwise`. Confirm `/healthz` returns `{"status":"ok"}` and `slug=harbor-and-rye` still resolves to Harbor & Rye. The checks stop after six attempts.

### How to verify the three runs

Feature branch: push this branch. Open Actions, then Pipeline, then the run for that push. Tests runs Unit tests and Integration tests. Deploy production is skipped because the ref is not `refs/heads/main`. Save the run link and both pytest summaries.

Pull request: open a pull request from the branch. The `pull_request` run shows the same split. Tests runs, and Deploy production is skipped. Save that run link.

First automatic deploy: merge the pull request into `main`. The push to `refs/heads/main` runs Tests, then Deploy production. Save the job summary with the tested commit SHA, the Heroku release version, and the two smoke-check results. `heroku releases -a waitwise` should list that version as current. This production observation is pending until that merge.

## Production release on Heroku

`.python-version` selects Python 3.13, the same major version used locally. Heroku installs the current supported 3.13 patch when the app is built. `requirements.txt` is the runtime set, including Gunicorn. The `Procfile` web process binds to Heroku's `PORT`:

```text
web: gunicorn "waitwise:create_app()" --bind 0.0.0.0:$PORT
worker: python -m waitwise.analyzer_consumer
release: alembic upgrade head
```

The release process applies Alembic migrations before the new web and worker processes start. The `worker` process is the analyzer consumer. The web process still starts one Gunicorn worker. These commands are the manual recovery path when the deploy job cannot publish a release, and they are how the app was first created. Use your own app name in place of `YOUR-APP-NAME`. The current app name is `waitwise`. The Heroku CLI must already be logged in. The Essential-0 Postgres plan is a paid add-on. This repository does not contain a production `DATABASE_URL` or `RABBITMQ_URL`.

```bash
heroku create YOUR-APP-NAME
heroku addons:create heroku-postgresql:essential-0 -a YOUR-APP-NAME -- --version=16
heroku pg:wait -a YOUR-APP-NAME
git push heroku <reviewed-commit>:main
```

Push the reviewed commit, not an uncommitted working tree. Heroku Postgres sets `DATABASE_URL` to a `postgres://` URL. The app rewrites that to `postgresql+psycopg://` at startup. Leave that value in the Heroku config, and do not copy it into Git.

After the release migration finishes, load the fictional demo data and run the two worker commands as separate one-off processes:

```bash
heroku run -a YOUR-APP-NAME flask --app waitwise seed
heroku run -a YOUR-APP-NAME python -m waitwise.collector
heroku run -a YOUR-APP-NAME python -m waitwise.analyzer
```

The web dyno stays available while those commands run. Seed Harbor & Rye with slug `harbor-and-rye`. Its numeric id is whatever the database assigns; the smoke check looks the slug up instead of assuming id 1. Graders can open that fictional directory at `/demo`.

### Scheduled collector and analyzer

Check the jobs that are already attached before adding any. Scheduler is not part of the web process, and a page view does not run the collector.

```bash
heroku addons -a waitwise
heroku addons:open scheduler -a waitwise
```

`heroku addons` lists the scheduler add-on when it is already attached. Open the dashboard and read the job list before creating anything. Keep one daily collector job and one hourly analyzer job:

```text
python -m waitwise.collector
python -m waitwise.analyzer
```

Each job is a separate one-off process. Add a command only when that command is missing. Do not add a second daily collector or a second hourly analyzer. The deployed worker, `python -m waitwise.analyzer_consumer`, already consumes `place_inputs_refreshed` and `wait.reported`. That same process is the outbox relay: one background thread publishes pending `wait.reported` rows, and the main thread consumes them. Do not add a dyno or a scheduler job for the relay.

A location search, including Use my location, discovers venues and saves them. The daily collector refreshes venues that are already saved. The hourly analyzer recomputes every place, which recovers a forecast when a `wait.reported` publish does not reach the broker. A saved demo recommendation disappears from the page after its arrival window starts, even though the row is still in PostgreSQL. Before grading, run the analyzer once by hand so the demo windows are in the future. Each one-shot run prints its usual status line and one JSON completion record. See Production monitoring for how to tell a failed run from a missed run.

Leave the Heroku config and the scheduler jobs unchanged while this change is still local. After the reviewed commit is deployed, confirm that Scheduler itself started a run. A `scheduler.` dyno in the log is that invocation. A `run.` dyno is a command an operator started with `heroku run`, so it does not show that the scheduled job fired. A page view does not print the collector or analyzer completion record.

```bash
heroku logs -n 1500 -a waitwise | grep 'scheduler\.'
heroku logs -n 1500 -a waitwise | grep '"worker":"collector"'
heroku logs -n 1500 -a waitwise | grep '"worker":"analyzer"'
```

The `scheduler.` line and the matching `"worker"` JSON line should be near the daily or hourly time configured in the dashboard. The collector line is the daily refresh of saved venues. The analyzer line is the hourly one-shot refresh.

Get the app's Web URL from `heroku apps:info -a YOUR-APP-NAME`. Set `BASE_URL` to that URL with no trailing slash. Heroku CLI commands keep using `YOUR-APP-NAME`.

```bash
heroku apps:info -a YOUR-APP-NAME
BASE_URL="https://the-web-url-from-apps-info"
heroku run -a YOUR-APP-NAME python -m waitwise.analyzer
curl -sS "$BASE_URL/api/v1/places/1"
```

`forecast.available` should be `true`, and `recommended_start` should be later than the current time. If the place page says the recommended window has already started, run the analyzer again and repeat the request.

### Production smoke checks

```bash
heroku apps:info -a YOUR-APP-NAME
BASE_URL="https://the-web-url-from-apps-info"
curl -sS -D - "$BASE_URL/"
curl -sS -D - "$BASE_URL/places/1"
curl -sS -D - "$BASE_URL/api/v1/places/1"
curl -sS -D - -H "Content-Type: application/json" \
  -d '{"wait_minutes": 15}' \
  "$BASE_URL/api/v1/places/1/reports"
heroku run -a YOUR-APP-NAME python -m waitwise.collector
heroku run -a YOUR-APP-NAME python -m waitwise.analyzer
```

The home page and place page should return HTML 200. The place JSON should return 200 and include `estimate` and `forecast`. The report request should return 201. The collector and analyzer should each print `status: ok`.

Check the same Gunicorn entry point locally before deploying. This uses the development database and does not create a Heroku app:

```bash
source .venv/bin/activate
set -a
source .env
set +a
gunicorn "waitwise:create_app()" --bind 127.0.0.1:8000
```

## Place refresh events

A place refresh is the successful commit of that place row, including its opening hours. The collector publishes `place_inputs_refreshed` after that commit. The payload carries `event_id`, `place_id`, and `refreshed_at` in UTC. For a discovered venue, `refresh_attempted_at` is stored when the venue is selected, and `refresh_succeeded_at` is stored only in the commit that publishes. An attempt update by itself does not publish. Weather is stored later and is not a forecast input, so a weather failure still leaves the event in place when the hours were saved. A place that fails to save publishes nothing.

The queue `waitwise.place_inputs_refreshed` is durable, and each message is persistent. The publisher waits for a broker confirm. When `RABBITMQ_URL` is unset, the collector does not publish and its exit status still depends only on the place and weather steps. When publishing is configured and a confirm fails, the command prints `FAIL publish`, exits nonzero, and leaves the committed place and weather rows in PostgreSQL. That run can therefore show a successful place commit and a failed publish. The next collector run saves the place again and publishes a new event id. The consumer writes one forecast per place, so the later event replaces the forecast only when its generation time is at least as new as the stored row.

The consumer is a separate long-running process:

```bash
python -m waitwise.analyzer_consumer
```

A committed crowd report and its `wait.reported` outbox row are saved in one PostgreSQL transaction. The HTML form and the JSON API return the redirect or status 201 when that transaction commits. They do not open RabbitMQ. The worker process relays the outbox with the existing publisher. `sent_at` is set only after the broker confirms. Retries keep the same `event_id`, wait out a backoff, and the consumer still acknowledges only after the forecast commits. An invalid report stores nothing in the outbox. When `RABBITMQ_URL` is unset, the report is saved and no outbox row is written. When a confirm fails, the report stays saved, the row stays unsent, and the log is `FAIL publish wait.reported event_id=<event-id> place_id=<place-id> outcome=broker_unavailable` with no broker URL or password. The hourly analyzer still recomputes that place.

It acknowledges a delivery only after the forecast transaction commits. `insufficient_history` is a successful save and is acknowledged. A malformed payload, an unexpected event, or an unknown place is discarded and is not requeued. The first failed forecast write is left unacknowledged and is requeued after a one-second pause. If that redelivered attempt fails again, the consumer rejects the delivery without requeue and logs `outcome=retry_exhausted` with the event id and place id. A later collector refresh publishes a new event for that place, and the hourly analyzer still recomputes it. Reprocessing the same place updates the existing forecast row. The same rules apply to `wait.reported`.

The one-shot analyzer and the consumer can overlap. Each save compares `generated_at`. An older in-flight result leaves the newer row unchanged. Run the collector and the consumer locally with the same database the web app uses:

```bash
source .venv/bin/activate
set -a
source .env
set +a
docker compose up -d --wait rabbitmq
export RABBITMQ_URL=amqp://waitwise:waitwise@127.0.0.1:5672/%2F
python -m waitwise.analyzer_consumer
```

In another shell, with the same `DATABASE_URL` and `RABBITMQ_URL`, run `python -m waitwise.collector`. The collector log contains:

```text
published place_inputs_refreshed event_id=<event-id> place_id=<place-id> refreshed_at=<utc>
```

The consumer log contains the same event id:

```text
consumed place_inputs_refreshed event_id=<event-id> place_id=<place-id> outcome=<outcome> generated_at=<utc>
```

`outcome` is `recommended` or an unavailable reason. A real place often has `outcome=insufficient_history` until crowd reports accumulate. That outcome means the forecast row was saved. `generated_at` is the time of that write.

### After the reviewed commit is deployed

These steps configure the broker and start the worker. They are not part of this change: do not provision the broker or change the Heroku app until the reviewed commit is ready. Keep the daily collector job and the hourly analyzer job.

1. Add a RabbitMQ broker to the Heroku app. Copy its AMQP URL into `RABBITMQ_URL`. Do not commit the URL. Leave `RABBITMQ_QUEUE` unset to use `waitwise.place_inputs_refreshed`.
2. Deploy the reviewed commit: `git push heroku <reviewed-commit>:main`.
3. Start the consumer: `heroku ps:scale worker=1 -a YOUR-APP-NAME`.
4. Trigger one collector run: `heroku run -a YOUR-APP-NAME python -m waitwise.collector`.
5. Trace one event id from the collector log to the worker log:

```bash
heroku logs -n 1500 -a YOUR-APP-NAME | grep 'published place_inputs_refreshed'
heroku logs -n 1500 -a YOUR-APP-NAME | grep 'event_id=THE-EVENT-ID'
BASE_URL="https://the-web-url-from-apps-info"
curl -sS "$BASE_URL/api/v1/places/PLACE_ID"
```

The consumed line repeats `THE-EVENT-ID` and includes `place_id`, `outcome`, and `generated_at`. The place API's `forecast.generated_at` matches that `generated_at`. When the outcome is `insufficient_history`, `forecast.available` is false and `forecast.reason` is `insufficient_history`. The matching timestamp shows that this event wrote a fresh forecast.

## Production monitoring

`GET /healthz` runs `SELECT 1`. It returns `{"status":"ok"}` with HTTP 200 when PostgreSQL answers, and `{"status":"unavailable"}` with HTTP 503 when it does not. The body does not include connection details or exception text. An external uptime check calls this URL directly. It does not depend on Grafana Alloy.

The web process records Prometheus request volume, server errors, and duration. Labels are the HTTP method, the Flask route template, and the status class (`2xx`, `4xx`, `5xx`). Place ids, raw paths, query strings, and report bodies are not labels. Requests to `/metrics` are left out of those series, so scrapes do not appear in the traffic charts.

`GET /metrics` serves the series. In production, set a dedicated scrape credential and send it as a bearer token:

```bash
heroku config:set WAITWISE_METRICS_TOKEN="$(openssl rand -hex 32)" -a YOUR-APP-NAME
```

Do not commit the token. The endpoint rejects a missing, wrong, or query-string token, and it also rejects every request when `WAITWISE_METRICS_TOKEN` is unset. The Procfile starts Gunicorn without `--workers`, so Gunicorn uses its default of one sync worker. The metrics live in that process. Do not raise the worker count without adding Prometheus multiprocess mode, or a scrape would see only one worker's series.

`monitoring/config.alloy` scrapes the production endpoint over HTTPS and forwards samples to Grafana Cloud with Prometheus remote write. Copy the token set above into `WAITWISE_METRICS_TOKEN`. `WAITWISE_METRICS_ADDRESS` is the Web hostname plus `:443`, with no scheme. The Grafana Cloud Prometheus page supplies the remote-write URL, username, and password. Run Alloy locally for the initial check. Do not add an Alloy dyno:

```bash
export WAITWISE_METRICS_ADDRESS="the-web-host-from-apps-info:443"
export WAITWISE_METRICS_TOKEN="the-token-set-on-the-app"
export GRAFANA_CLOUD_REMOTE_WRITE_URL="https://prometheus-example.grafana.net/api/prom/push"
export GRAFANA_CLOUD_REMOTE_WRITE_USERNAME="the-instance-id"
export GRAFANA_CLOUD_REMOTE_WRITE_PASSWORD="the-cloud-access-policy-token"
alloy run --server.http.listen-addr=127.0.0.1:12345 monitoring/config.alloy
```

Samples reach Grafana only while this process is running. Stopping Alloy stops new samples; it does not stop the web dyno or the uptime check. Import `monitoring/waitwise-dashboard.json` and choose the Grafana Cloud Prometheus data source. The panels are request volume, 5xx error rate, and p95 latency.

For the uptime check, add an HTTPS monitor outside Heroku and outside Alloy, such as Grafana Cloud Synthetic Monitoring or another external checker. Point it at `$BASE_URL/healthz`, expect HTTP 200, and expect the body to contain `"status":"ok"`. A one-minute or five-minute interval is enough. Do not point it at `/metrics`.

The collector and analyzer each print one JSON completion line after their existing status line. The fields are `timestamp` in UTC, `worker` (`collector` or `analyzer`), `outcome` (`ok`, `partial`, or `failed`), `duration_seconds`, and `counts`. Collector counts are `places_saved`, `weather_inserted`, `weather_existing`, and `failures`. `counts.failures` counts individual place, weather, or publish failures. It does not describe the run by itself: an early abort, such as the place provider failing before any record is attempted, has `counts.failures` of 0 and `outcome` of `failed`. Use `outcome` to judge the run. Analyzer counts are `places`, `forecasts_stored`, `available`, `unavailable`, `insufficient_history`, and `failures`. `forecasts_stored` increases only after a forecast commit succeeds. An analyzer run that stores `insufficient_history` still exits 0 with outcome `ok`. A partial run stores some rows, exits 1, keeps the existing `status: failed` or `status: partial` line, and sets outcome `partial`. A database error before any forecast commit exits 1 with outcome `failed`. A configured publish failure also exits 1. The place row from that refresh stays committed, and the completion outcome is `partial` when at least one place was saved.

Find the latest completion for each worker with:

```bash
heroku logs -n 1500 -a YOUR-APP-NAME | grep '"worker":"collector"'
heroku logs -n 1500 -a YOUR-APP-NAME | grep '"worker":"analyzer"'
```

The last successful run is the newest line whose outcome is `ok`. A failed run is a line with outcome `failed` or `partial`; the process also exited 1. A missed run has no completion line for that interval. The web process can still be healthy, because the workers are separate Scheduler commands.

This checks freshness while `/healthz` is healthy. A current analyzer line within the last hour means the hourly job ran. No analyzer line for several hours means the job was missed. A newest line with outcome `failed` or `partial` means the job ran and did not fully succeed:

```bash
curl -fsS "$BASE_URL/healthz"
heroku logs -n 1500 -a YOUR-APP-NAME | grep '"worker":"analyzer"'
```

### After the reviewed commit is deployed

These steps need the Heroku app, the scrape token, and Grafana Cloud. They are not part of the local test run.

1. A push to `main` deploys the tested commit after Tests succeeds. To publish a reviewed commit by hand, use `git push heroku <reviewed-commit>:main`.
2. Set `WAITWISE_METRICS_TOKEN` with the `heroku config:set` command above.
3. Start Alloy locally with the five environment variables.
4. Generate normal traffic: `curl -fsS "$BASE_URL/"` and `curl -fsS "$BASE_URL/places/1"`.
5. Import the dashboard and confirm the request, error, and latency panels show the Heroku series.
6. Save the external uptime result for `$BASE_URL/healthz` and the collector and analyzer completion lines from `heroku logs`.
7. Run the freshness check above and keep the `/healthz` response next to the newest analyzer line.

## Data stored for later milestones

Places store an IANA time zone, optional opening hours, optional provider metadata, and a demo flag. Collector rows also store `provider`, `provider_id`, `latitude`, and `longitude`. Wait reports store the wait in minutes, timezone-aware `observed_at` and `received_at` timestamps, and a source of `seed` or `crowd`. Weather rows store the provider name `open-meteo`, the observation time, the time the row was received, temperature, precipitation, a weather code, and wind speed. Forecast rows store one current result per place: `generated_at`, whether it is available, the recommended UTC window, predicted minutes, sample count, `same_weekday` or `fallback`, the supporting slot predictions, and `uses_demo_data`. The database checks that a wait is from 0 through 240 minutes, enforces place foreign keys, and indexes reports by place and observation time. Weather rows are unique for a place, provider, and observation time. Forecast rows are unique per place. Schema changes go through Alembic rather than being created at app startup.

## Design notes

PostgreSQL is the shared store for the web process, the collector, and the analyzer, which run as separate processes. Reports have to outlive a Flask restart, and the same rows need timezone-aware timestamps and a real constraint on wait minutes. Alembic applies that schema to an empty database, and later revisions upgrade a database that already has reports, so local Docker and a later production database follow the same migrations instead of a one-off `create_all`. The analyzer writes the forecast before a request arrives, so the place page and the API read one saved recommendation instead of recalculating it. The unit tests exercise those rules without a database. On Heroku, the release command applies the same Alembic chain before the Gunicorn web process starts, and the collector and analyzer remain separate one-off commands. The production deploy job publishes the tested commit and waits for that release to succeed. Migrations stay on the Procfile release command.

The API reuses the HTML search and the one-hour median. JSON reports require an actual integer, while the HTML form still accepts the same digits typed into a text field. The collector keeps fictional seed rows separate by writing only places with an OpenStreetMap provider id, and it refuses to replace a parsed opening-hours week with an unknown or unsupported value. When `RABBITMQ_URL` is set, a committed place refresh publishes `place_inputs_refreshed`, and a committed crowd report stores `wait.reported` in the PostgreSQL outbox. The worker relays that row and then writes the forecast. The hourly analyzer remains the recovery when the broker URL is unset or a confirm has not landed, and the refresh for expired windows.

## Rubric evidence

Save the command output, the Actions run link, or the Heroku release line named in each row. Production checks stay pending until they are observed on the live app or on a `main` deploy. Local commands below are safe to re-run. They do not deploy or change Heroku.

| # | Item | Where to look | Command or check | Evidence to save | Status |
| --- | --- | --- | --- | --- | --- |
| 1 | Web application and crowd reports | `waitwise/web.py`, `templates/`, `migrations/` | README set up, then directory, search, place page, a valid report, and an invalid report | Page responses and the saved report row | Production pages pending |
| 2 | Data collection | `waitwise/collector.py`, `tests/unit/test_providers.py` | `python -m waitwise.collector` against the documented local database | Collector status line and the stored hours | Production collector log pending |
| 3 | Forecast | `waitwise/forecast.py`, `waitwise/analyzer.py`, `tests/unit/test_forecast.py` | README forecast demo: analyzer output, forecast row, and place JSON for the same place id, `generated_at`, window, and minutes | Those three records side by side | Production forecast pending |
| 4 | Unit tests | `tests/unit/` | `env -u TEST_DATABASE_URL env -u RABBITMQ_URL python -m pytest tests/unit -q` | Pytest summary | Save the local output |
| 5 | PostgreSQL persistence | `compose.yaml`, `waitwise/models.py`, `migrations/`, `tests/integration/database.py` | `alembic upgrade head`, seed twice, stop Flask, start Flask, and confirm the report is still there | Migration revision, second seed, and the report after restart | Production database pending |
| 6 | REST collaboration | `waitwise/api.py`, `tests/integration/test_api_reports.py` | `GET /api/v1/places/1` and `POST /api/v1/places/1/reports` with an integer wait | Response status, place id, and report id | Production API pending |
| 7 | Public production environment | `Procfile`, `.python-version`, `requirements.txt`, Production release on Heroku | `heroku apps:info -a waitwise` and the manual recovery commands | App name, Web URL, and the current release | Production observation pending |
| 8 | Integration tests | `tests/integration/`, `tests/integration/database.py` | `TEST_DATABASE_URL=postgresql+psycopg://waitwise:waitwise@127.0.0.1:55433/waitwise_test RABBITMQ_URL=amqp://waitwise:waitwise@127.0.0.1:5672/%2F python -m pytest tests/integration -q` | Pytest summary, including a second run | Save the local output |
| 9 | Mocks, fakes, or spies | `tests/doubles.py`, `tests/unit/test_broker_fake.py`, `tests/integration/test_provider_doubles.py` | The unit command above and the integration command above | `InMemoryBrokerFake` from the unit suite, and `PlacesClientMock` and `WeatherClientMock` from the integration suite | Save both pytest summaries |
| 10 | Continuous integration | `.github/workflows/pipeline.yml` Tests job | Push a feature branch and open a pull request | Actions run links and both pytest steps | GitHub Actions observation pending |
| 11 | Production monitoring and instrumentation | `waitwise/health.py`, `waitwise/metrics.py`, `monitoring/` | README monitoring checks for `/healthz`, metrics auth, and worker JSON logs | Local health, metrics, and worker log lines | Production Grafana and uptime pending |
| 12 | Event collaboration through messaging | `waitwise/publishing.py`, `waitwise/analyzer_consumer.py`, `tests/integration/test_messaging.py`, `Procfile` | The integration command above, plus the local consumer in Place refresh events | Publisher confirm, ack after commit, and `outcome=retry_exhausted` lines | Production worker log pending |
| 13 | Continuous delivery | `.github/workflows/pipeline.yml` Deploy production job, `.github/scripts/deploy_production.sh` | Merge to `main` after the repository secret and variables in Continuous delivery are set | Job summary with the tested SHA, Heroku release version, and both smoke checks | Production observation pending |
