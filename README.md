# WaitWise

WaitWise suggests when to visit a place. Search a city, neighborhood, or postal code, open a venue, and submit a wait. The place page shows recent reports, the median wait from the last hour, and a saved arrival window. Seed places are fictional and live on `/demo`. Venues from search are real OpenStreetMap places.

Python 3.13 and Docker are required. Flask uses port 5001 because AirPlay often takes 5000. Run commands from the repo root.

## Run locally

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

Open http://127.0.0.1:5001/. Demo places are at http://127.0.0.1:5001/demo. `.env` is gitignored and points at the local Docker database. Flask and Alembic load that file. `alembic upgrade head` updates an existing database and keeps the reports already stored. `docker compose down -v` deletes the volume.

Stop Flask with Ctrl-C. PostgreSQL keeps running. Start the app again with `flask --app waitwise run` after sourcing `.env`. `docker compose stop` stops PostgreSQL without deleting data.

## Pages and API

| Method | Path | |
| --- | --- | --- |
| GET | `/` | Location form. `location` is geocoded on submit. Several matches ask you to choose. `q` filters the venues by name. |
| GET | `/demo` | Seed places only. |
| GET | `/places/<id>` | Place, reports, estimate, forecast, and the report form. Unknown ids are an HTML 404. |
| POST | `/places/<id>/reports` | Form field `wait_minutes`, a whole number from 0 through 240. Valid reports redirect back. Invalid input shows an error and saves nothing. |
| GET | `/api/v1/places` | JSON list. `q` searches names. `slug` returns that place, or `[]`. |
| GET | `/api/v1/places/<id>` | JSON detail, including `estimate` and `forecast`. Unknown ids are `{"error": "Place not found."}` with status 404. |
| POST | `/api/v1/places/<id>/reports` | JSON `{"wait_minutes": <integer>}`. Success is 201. Bad JSON is 400 and saves nothing. |

The estimate is the median of reports from the last hour. The page shows the latest time in the place's time zone. The API returns minutes or `null`, and `latest_observed_at` in UTC. `%` and `_` are literal characters in search.

```bash
curl -sS "http://127.0.0.1:5001/api/v1/places?slug=harbor-and-rye"
curl -sS -H "Content-Type: application/json" \
  -d '{"wait_minutes": 15}' \
  "http://127.0.0.1:5001/api/v1/places/1/reports"
```

A string, boolean, decimal, missing field, or a value outside 0 through 240 is rejected. `source` is `crowd` for submitted reports and `seed` for demo rows.

## Location search

Search stays off until a geocoder is configured. Tests and the deploy smoke check do not call one.

LocationIQ, for the `waitwise` app:

```bash
heroku config:set GEOCODER_PROVIDER=locationiq -a waitwise
heroku config:set LOCATIONIQ_API_KEY=the-key-from-the-LocationIQ-dashboard -a waitwise
```

The key is sent only as the `key` parameter to `https://us1.locationiq.com/v1/search` (`format=json`, `addressdetails=1`, limit 5). It is not logged or shown. Empty results mean the location is unknown. A missing key shows the setup message and does not call LocationIQ. Result pages link to `https://locationiq.com` with the text `Search by LocationIQ.com`.

Nominatim, when you set the URL yourself:

```bash
heroku config:unset GEOCODER_PROVIDER -a waitwise
heroku config:set NOMINATIM_URL=https://nominatim.openstreetmap.org/search -a waitwise
```

`locationiq` wins if both are set. The public Nominatim host is limited to one request per second for the whole web process. The Procfile runs one Gunicorn worker. Leave it that way while that URL is set. Policy: https://operations.osmfoundation.org/policies/nominatim/

Turn search off:

```bash
heroku config:unset GEOCODER_PROVIDER LOCATIONIQ_API_KEY NOMINATIM_URL -a waitwise
```

Nearby search uses Overpass, within 1500 meters, at most 20 venues. Hours that cannot be parsed stay unknown, and a later refresh keeps the last valid week. Time zones come from `timezonefinder`. Venue data is © OpenStreetMap contributors, ODbL. Weather is from Open-Meteo (CC BY 4.0) and is stored for inspection. It is not used in the forecast.

The collector refreshes its curated places first, then up to 10 discovered venues, oldest attempt first. It publishes `place_inputs_refreshed` only after that venue's refresh commits.

## Seed, collector, and analyzer

```bash
flask --app waitwise seed
python -m waitwise.collector
python -m waitwise.analyzer
```

Seed loads fictional places and 14 days of history. Run it again and the same rows are updated. Crowd reports are left alone.

Stop Flask before the collector or analyzer. PostgreSQL keeps running. The collector exits 0 when places and weather are saved. A provider failure prints `status: failed` or `status: partial` and exits 1. Saved rows stay. Overpass is tried at `overpass-api.de`, then `overpass.openstreetmap.fr`. Open-Meteo is one request per saved place.

The analyzer writes one forecast per place. Run seed, then the analyzer, then open a demo place. The page shows the window in local time. The API `forecast` object is that same row, in UTC. A demo forecast is labeled as fictional. If the saved window has already started, run the analyzer again.

A slot is 30 minutes, inside the next 24 hours and inside known opening hours. The wait is the median for that local weekday and half-hour, or the weekday/weekend fallback, with at least 2 observations. The recommendation is the earliest slot tied for the lowest median. Too little history is `insufficient_history`. Unknown hours are `unknown_hours`.

## Tests

```bash
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest tests/unit -q
docker compose up -d --wait postgres-test rabbitmq
TEST_DATABASE_URL=postgresql+psycopg://waitwise:waitwise@127.0.0.1:55433/waitwise_test \
RABBITMQ_URL=amqp://waitwise:waitwise@127.0.0.1:5672/%2F \
  python -m pytest tests/integration -q
```

Unit tests do not set `TEST_DATABASE_URL` or `RABBITMQ_URL`, and they do not call Overpass or Open-Meteo. Integration tests accept only the URL above. They will not use `DATABASE_URL`. `postgres-test` is port 55433. RabbitMQ is `amqp://waitwise:waitwise@127.0.0.1:5672/%2F`. Provider calls in tests use `PlacesClientMock` and `WeatherClientMock`.

GitHub Actions (`.github/workflows/pipeline.yml`) runs the same two pytest commands on every push and pull request. The unit step does not receive the database or broker URL. Deploy production runs only after Tests succeeds on a push to `main`.

## Heroku

```text
web: gunicorn "waitwise:create_app()" --bind 0.0.0.0:$PORT
worker: python -m waitwise.analyzer_consumer
release: alembic upgrade head
```

A push to `main` deploys the tested commit with `.github/scripts/deploy_production.sh`. The script does not print `HEROKU_API_KEY`. Add-ons and config vars are left as they are. The release command is the only migration.

Repository Actions settings, created before the first merge to `main`:

| Name | Kind | Value |
| --- | --- | --- |
| `HEROKU_API_KEY` | Secret | Token from `heroku authorizations:create --description "waitwise GitHub Actions"` |
| `HEROKU_APP_NAME` | Variable | `waitwise` |
| `WAITWISE_WEB_URL` | Variable | Web URL from `heroku apps:info -a waitwise`, no trailing slash |

The secret is passed only to the deploy step. Pull requests run Tests and skip deploy. One production deploy runs at a time (`waitwise-production`). A newer release already on Heroku is not replaced by an older commit. Smoke checks, after the release succeeds, are `GET /healthz` and `GET /api/v1/places?slug=harbor-and-rye`, then that place's numeric URL. The check does not assume the demo place is id 1.

Manual recovery, if the workflow cannot publish:

```bash
heroku create YOUR-APP-NAME
heroku addons:create heroku-postgresql:essential-0 -a YOUR-APP-NAME -- --version=16
heroku pg:wait -a YOUR-APP-NAME
git push heroku <reviewed-commit>:main
heroku run -a YOUR-APP-NAME flask --app waitwise seed
heroku run -a YOUR-APP-NAME python -m waitwise.collector
heroku run -a YOUR-APP-NAME python -m waitwise.analyzer
```

Heroku's `postgres://` URL is rewritten to `postgresql+psycopg://` at startup. Leave it in Heroku config.

Scheduler jobs, separate from the web dyno:

```bash
heroku addons:create scheduler:standard -a waitwise
heroku addons:open scheduler -a waitwise
```

```text
python -m waitwise.collector
python -m waitwise.analyzer
```

Run the collector daily and the analyzer hourly. Keep both after the worker is up. A page view does not run the collector. A real scheduler run shows a `scheduler.` dyno and a `"worker":"collector"` or `"worker":"analyzer"` line near the scheduled time. A `run.` dyno is a command you started with `heroku run`.

```bash
heroku logs -n 1500 -a waitwise | grep 'scheduler\.'
heroku logs -n 1500 -a waitwise | grep '"worker":"analyzer"'
```

## Messages

With `RABBITMQ_URL` set, the collector publishes `place_inputs_refreshed` after a place and its hours commit. The queue is `waitwise.place_inputs_refreshed`. Weather is saved in a later step. A place that fails to save publishes nothing. If the broker confirm fails, the command prints `FAIL publish`, exits 1, and leaves the saved place in PostgreSQL.

The worker acknowledges a delivery only after the forecast commits. A bad payload or unknown place is discarded. The first database failure is requeued. A second failure is logged as `outcome=retry_exhausted` and dropped. An older forecast does not replace a newer one. Crowd reports and expired windows are picked up by the hourly analyzer. If `RABBITMQ_URL` is unset, the collector skips publishing and its exit status still depends on the place and weather steps.

```bash
docker compose up -d --wait rabbitmq
export RABBITMQ_URL=amqp://waitwise:waitwise@127.0.0.1:5672/%2F
python -m waitwise.analyzer_consumer
```

Run the collector in another shell. Match `event_id` in `published place_inputs_refreshed` to `consumed place_inputs_refreshed`. `insufficient_history` still means the forecast row was saved.

On Heroku, set `RABBITMQ_URL` from the broker add-on and scale the existing worker with `heroku ps:scale worker=1 -a waitwise`. Leave `RABBITMQ_QUEUE` unset.

## Monitoring

`GET /healthz` returns `{"status":"ok"}` when `SELECT 1` works, and 503 `{"status":"unavailable"}` when it does not. Point an external uptime check at that URL. `GET /metrics` requires `WAITWISE_METRICS_TOKEN` as a bearer token. The token is rejected from the query string, and the endpoint is closed when the token is unset.

```bash
heroku config:set WAITWISE_METRICS_TOKEN="$(openssl rand -hex 32)" -a waitwise
```

Keep one Gunicorn worker. `monitoring/config.alloy` scrapes `/metrics` and remote-writes to Grafana Cloud. Run Alloy on your machine. Import `monitoring/waitwise-dashboard.json`.

Collector and analyzer logs end with one JSON line: `worker`, `outcome` (`ok`, `partial`, or `failed`), `duration_seconds`, and `counts`. Judge the run by `outcome`. An analyzer line in the last hour means the hourly job ran.
