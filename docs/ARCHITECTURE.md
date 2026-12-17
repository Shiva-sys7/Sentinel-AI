# Architecture

## The path of an alert

1. A monitoring tool posts up to 500 alerts with an API key.
2. The API takes rate-limit tokens, inserts the alerts and queues a `correlate` job **in one transaction**, then answers 202.
3. A worker claims the job and takes a per-tenant lock. It assigns each alert to an incident and commits the incidents, counts, timeline and follow-up jobs together.
4. An `analyze` job gathers evidence, finds runbooks, asks Claude (or the rule engine), checks the answer and stores it.
5. Each commit sends a `NOTIFY`. Every API process listens and tells its browsers which incident changed. The browser refetches it.

## Decisions

### Postgres is also the queue
A separate broker would mean writing to two systems that cannot commit together: an alert could be saved but never queued, or queued but never saved. Here one transaction covers both. Workers claim with `FOR UPDATE SKIP LOCKED`, hold a 60-second lease with a heartbeat, retry with jittered backoff and park a job as `dead` after 5 attempts. `attempts` is a fencing token, so a worker that lost its lease cannot mark the job done.

*Cost:* queue load lands on the main database. *Move to Kafka or SQS when* queue traffic competes with user queries, or other teams need to consume the stream.

### A flood becomes one job
A partial unique index allows one *queued* `correlate` job per tenant, so 1,000 batches do not create 1,000 jobs. Two races had to be closed:

- **Stranded alerts.** With `ON CONFLICT DO NOTHING`, a worker could finish the existing job before our alerts were committed, and nothing would ever process them. `DO UPDATE` locks the job row until we commit.
- **Skipped job.** Because producers hold that lock, `SKIP LOCKED` kept passing over the job until the next one-second poll. If a job is ready but locked, the worker now waits in line. At 500 alerts/s this cut p95 from 1,163 ms to 39 ms.

### One correlator per tenant at a time
Two workers correlating the same outage would each open an incident. A transaction-level advisory lock per tenant prevents it. Tenants run in parallel. One very large tenant is therefore limited to one correlator. The next step would be to partition by connected group of services.

### Correlation is a transparent score
An exact repeat (same service and title once numbers are blanked) within 20 minutes joins its incident. Anything else is scored against each incident of the last 10 minutes:

`0.1 × text similarity + 0.5 × dependency-graph closeness + 0.4 × recency ≥ 0.7`

A grid search on separate dev data chose the weights. Responders can see the score, and it takes microseconds with no model call. The ablation in METRICS.md shows the dependency graph and recency do the work. Text similarity adds almost nothing with the built-in embedder.

### Retrieval
Runbooks are split by section. Full-text ranking and exact cosine similarity each produce a top 20, and reciprocal rank fusion merges them by position, so their scales never need calibrating. Matches below a similarity cutoff are dropped, because wrong steps are worse than none.

Vectors are plain bytes compared in NumPy. Measured median: 6 ms for 1,000 chunks and 74 ms for 10,000. *Add pgvector with an HNSW index when* a tenant passes roughly 10,000 chunks.

### Claude is checked, and optional
- Structured output fixes the shape. Code then checks the content: invented citations are dropped, and an answer naming an unaffected service is rejected.
- Alert text can be written by outsiders. It is sent as JSON data, the system prompt says to ignore instructions in it, and the output can only be displayed. Nothing executes it.
- Common secrets and emails are redacted before text is sent. This is pattern matching, so it reduces risk and does not remove it.
- Timeouts, refusals, errors and a spent daily token budget all fall back to the rule engine, and the page says so. The budget is checked before each call, so concurrent calls can overshoot it slightly.
- Analyses run again only at 10, 50, 250 and 1,000 alerts, so cost does not grow with the size of a flood.
- No database connection is held during the model call.

### Live updates carry no data
Events say only "incident X changed". The browser refetches through the normal, authorised API. A lost, repeated or reordered event cannot corrupt the page, and events need no separate access rules. Bursts merge into one refetch per 400 ms. Server-sent events fit because traffic flows one way and browsers reconnect by themselves.

### Editing
Each incident has a `version`. An update must name the version it read, otherwise it gets 409 and the page loads the newer one. New alerts do not bump the version, or every busy incident would reject its own responders.

### Security
- Sessions are random tokens stored as hashes, so signing out works at once, unlike a JWT. Cookies are HttpOnly and SameSite=Strict, and writes also need a custom header that other sites cannot send.
- Passwords use Argon2id. Unknown emails take the same time as wrong passwords, and attempts are limited per address and account.
- Every query filters by tenant. Another tenant's id returns 404. One test tries all the cross-tenant routes.

### Fast incident pages
Counting alerts on every view took 846 ms (p50, 10 connections) for an incident with 293,000 alerts. The worker now keeps counts per 10 seconds in the same transaction that assigns alerts. The same view takes 55 ms.

## If something breaks

| Failure | What happens |
|---|---|
| Worker crashes mid-job | Its transaction rolls back. After at most 60 s another worker takes the job. |
| Sender retries a batch | `(tenant, external_id)` is unique, so duplicates are ignored and counted. |
| Claude is down | The rule engine answers, labelled as such. |
| Database restarts | API requests fail, `/readyz` returns 503, and workers retry every second. |
| Event listener drops | It reconnects and tells every browser to refetch. |
| A job always fails | It is parked as `dead` after 5 tries and counted in `sentinel_queue_depth`. |

## Known limits

- Two incidents are never merged. If a distant symptom alerts before the cause, one outage can become two incidents (1.29 per fault on test data).
- No email, Slack or paging integration, and no single sign-on.
- Tenant isolation lives in application code. Postgres row-level security would be a second barrier.
- Old alerts are kept forever. Monthly partitions on `alerts` would make removal cheap.
- The redelivery of an `analyze` job can write a second analysis. The page shows the newest.
