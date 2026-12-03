# WaitWise

WaitWise helps people decide when to visit a place. This milestone is the web application and PostgreSQL persistence: a searchable place directory, a place page with recent reports and a current wait estimate, and a form that saves an observed wait.

Places shipped with the seed command are fictional. The place page labels them as demo data.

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

The app reads `DATABASE_URL` from the environment. Copying `.env` and sourcing it is what configures that variable. Flask also loads `.env` when `python-dotenv` is installed, and Alembic loads the same file before it connects.

Open [http://127.0.0.1:5001/](http://127.0.0.1:5001/).

## Routes

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/` | Lists places. Optional `q` searches names, case-insensitive. |
| GET | `/places/<place_id>` | Shows the place, recent reports, the current wait estimate, and the report form. Unknown ids return 404. |
| POST | `/places/<place_id>/reports` | Accepts `wait_minutes` as a whole number from 0 through 240. A valid report is stored with server-side UTC timestamps and the browser is redirected to the place page. Invalid input redisplays a field error and writes nothing. |

The current estimate is the median of reports observed in the last hour. The page shows the sample count and the latest observation time in the place's time zone. If that hour has no reports, the estimate is unavailable.

## Seed data

```bash
flask --app waitwise seed
```

The command loads fictional restaurants, clinics, government offices, and coffee shops, including observations from the last hour so a current estimate is visible. Each seed report has a stable key. Running the command again updates those same rows and does not insert duplicates. Reports submitted through the form use source `crowd` and are left as they are.

## Restart Flask without losing reports

Ctrl-C stops only the Flask process. PostgreSQL keeps running in Docker, and the `waitwise-postgres` volume keeps the tables and reports.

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

## Data stored for later milestones

Places store an IANA time zone, optional opening hours, optional provider metadata, and a demo flag. Wait reports store the wait in minutes, timezone-aware `observed_at` and `received_at` timestamps, and a source of `seed` or `crowd`. The database checks that a wait is from 0 through 240 minutes, enforces the place foreign key, and indexes reports by place and observation time. Schema changes go through Alembic rather than being created at app startup.

## Design notes

PostgreSQL is the shared store for this web process and for the later collector and analyzer. Reports have to outlive a Flask restart, and the same rows need timezone-aware timestamps and a real constraint on wait minutes. Alembic applies that schema to an empty database in one repeatable step, so local Docker and a later production database follow the same migration instead of a one-off `create_all`.
