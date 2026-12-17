# Sentinel

Sentinel turns a flood of monitoring alerts into a few incidents, works out where the fault started, and suggests the steps from your own runbooks.

![An incident: the fault spreading between services, with the likely cause](docs/incident.png)

| What was measured | Result |
|---|---|
| Alerts ingested, one API and one worker process, 2 CPUs shared with Postgres and the load generator | **15,050 per second** |
| Alerts lost, out of 509,950 | **0** |
| Alert received to incident assigned, at 500 alerts/s | **p50 27 ms, p95 39 ms** |
| Fewer things to look at (alerts to incidents) | **95.4%** |
| Grouping quality (B-cubed F1); plain deduplication scores 0.35 | **0.86** |
| Right root service named first | **86%** |
| Tests | **86**, with 97% backend line coverage |

Quality figures come from 200 held-out **synthetic** outages. [docs/METRICS.md](docs/METRICS.md) explains how each number is measured, and what it does not show.

## Run it

**With Docker**

```sh
docker compose up --build
```

Open http://localhost:8080 and sign in as `admin@demo.dev` with password `sentinel-demo`. Press **Simulate an outage** and watch incidents appear.

**Without Docker** you need Python 3.12+, Node 22+ and Postgres 16 (no extensions):

```sh
psql postgres -c "CREATE ROLE sentinel LOGIN PASSWORD 'sentinel'" \
              -c "CREATE DATABASE sentinel OWNER sentinel" \
              -c "CREATE DATABASE sentinel_test OWNER sentinel"
make install seed
make api      # terminal 1
make worker   # terminal 2
make web      # terminal 3, then open http://localhost:5173
```

On Linux, run the `psql` command as the `postgres` user: `sudo -u postgres psql ...`.

`make test`, `make check`, `make eval` and `make load` run the tests, linters, AI evaluations and load test. The load test needs one more database, `sentinel_load`.

**To use Claude** for the analysis, set `SENTINEL_ANTHROPIC_API_KEY` in `.env` (Docker) or `backend/.env`, then restart the worker. With no key, a built-in rule engine writes the analysis, and the page says so.

## How it works

```
monitoring ──POST /v1/alerts/batch──▶ API ──one transaction──▶ Postgres (alerts + job)
                                                                  │ NOTIFY
                        runbook search + Claude ◀── Worker ◀──────┘
                                                      │ incidents, analysis
browser ◀──server-sent events── API ◀───NOTIFY────────┘
```

| Part | Choice |
|---|---|
| Backend | Python, FastAPI, SQLAlchemy 2 (async), Pydantic |
| Data and queue | Postgres 16: tables, job queue, full-text search and pub/sub |
| AI | Alert correlation, hybrid runbook retrieval, Claude with structured output and checked citations |
| Frontend | React 19, TypeScript (strict), TanStack Query, types generated from the API contract |

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the decisions and [docs/INTERVIEW.md](docs/INTERVIEW.md) to prepare to talk about them.

## Layout

```
backend/app/api/        HTTP endpoints
backend/app/ai/         embeddings, correlation, retrieval, analysis
backend/app/queue.py    the job queue
backend/app/worker.py   background jobs
backend/evals/          AI quality evaluations
backend/tests/          unit, API, concurrency and isolation tests
frontend/src/           React app
loadtest/               load test
```
