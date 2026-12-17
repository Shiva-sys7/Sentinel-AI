# Interview guide

Know the code behind each answer: interviewers follow up. Open the file named in brackets and be ready to walk through it.

## Say this first

> "Sentinel is an incident-response platform. During an outage, monitoring can send thousands of alerts for one fault. Sentinel groups them into a few incidents, works out which service broke first, and suggests steps from the team's runbooks. The backend is Python and FastAPI on Postgres, the frontend is React and TypeScript, and Claude writes the analysis with citations that the code checks. On two CPUs it took in about 15,000 alerts a second without losing any, and on simulated outages it cut 95% of the noise."

## Resume bullets

- Built an incident-response platform (FastAPI, Postgres, React, TypeScript) that ingests 15,000 alerts/s on 2 CPUs with zero loss across 510,000 alerts.
- Designed an online correlation algorithm that reaches 0.86 B-cubed F1, against 0.35 for deduplication, on 200 held-out synthetic outages.
- Found a lock-contention bug through load testing and cut p95 alert-to-incident latency from 1,163 ms to 39 ms.
- Built a retrieval pipeline with citation checks and abstention, raising runbook-suggestion precision from 48% to 78% at the same coverage.

Keep "synthetic" in the second bullet. If an interviewer discovers it for themselves, it costs you more than it saves.

## System design

**Walk me through what happens to an alert.** [ingest.py, worker.py]
The API inserts the alert and a job in one transaction and answers 202. A worker claims the job, locks the tenant, assigns alerts to incidents and commits. That commit notifies the API processes, which tell browsers to refetch.

**Why not Kafka?** [queue.py]
Kafka and Postgres can't commit together, so I would need an outbox table anyway. Postgres alone handled about 15,000 alerts/s here. I would add Kafka when other teams need the stream, or when queue traffic hurts user queries.

**What guarantees does the queue give?**
At least once. Exactly-once delivery isn't possible across failures, so handlers are safe to repeat. Correlation only picks up alerts that have no incident, so a second run does nothing.

**A worker pauses for two minutes, then wakes. What happens?**
Its lease expired and someone else took the job, which raised `attempts`. The old worker's update requires its own `attempts` value, so it matches no row. That is a fencing token.

**How would you scale it 100 times?**
In order: more API replicas, since they are stateless. More workers, since tenants run in parallel. Partition `alerts` by month. Read replicas for dashboards. Split one big tenant's correlation by connected group of services. Only then a separate log such as Kafka.

**What is the bottleneck now?**
Correlation for a single tenant, because it is serialised. In the flood test ingestion ran ahead and the worker needed 2.6 seconds to catch up.

**Why server-sent events and not WebSockets?** [events.py]
Traffic flows one way, it is plain HTTP, and browsers reconnect by themselves. Events carry only ids, so a missed one is harmless.

## Concurrency and databases

**Tell me about a hard bug.** *(Your best story. Practise it.)* [queue.py]
Steady load showed p50 150 ms but p95 1,163 ms. A p95 just above one second pointed at my one-second poll. To avoid stranding alerts, producers lock the queued job row until they commit. Workers used `SKIP LOCKED`, so they skipped that locked row and went to sleep. Now, if a job is ready but locked, the worker waits in line. p95 fell to 39 ms, and a test reproduces it.

**Why `ON CONFLICT DO UPDATE` when nothing needs updating?**
For the row lock. With `DO NOTHING`, a worker could claim and finish the existing job before my alerts were visible, and nobody would process them.

**How do you stop two people overwriting each other?** [api/incidents.py]
Optimistic locking with a version column. The test fires 8 edits at once and expects one 200 and seven 409s. New alerts don't bump the version, or busy incidents would always conflict.

**Where could it deadlock?** [ingest.py]
Two batches inserting the same ids in opposite orders. I sort by id first, so locks are always taken in the same order.

**Why keyset pagination?**
OFFSET reads and discards every earlier row, and rows shift when new data arrives. "Number below X" uses the index and stays stable.

**How do you know your tests work?**
I removed each safeguard in turn: the row locks, the advisory lock, the sorting, the version check and the tenant filter. At first three removals went unnoticed, so I rewrote those tests to force the overlap.

## AI

**Where is the AI, exactly?**
Three places: grouping alerts by score, retrieving runbooks, and Claude writing the analysis. Only the last one calls a language model. With no key, rules write it, and the page says so.

**Why not let the model group the alerts?** [ai/correlation.py]
It runs for every alert. A score takes microseconds, gives the same answer each time, and can be explained. I use the model where language matters: one summary per incident.

**How do you handle hallucination?** [ai/analysis.py]
Structured output fixes the shape. Code checks the content: unknown citations are removed, and an unaffected root service is rejected. If no runbook is similar enough, it suggests none. It cannot prove the prose is right, so the page shows sources and asks for feedback.

**What about prompt injection?**
Alert text is untrusted. It goes in as JSON, the prompt says to ignore instructions in it, and the model has no tools. The worst result is a misleading paragraph. I wouldn't let it run commands without human approval.

**Why hybrid search, and what is RRF?** [ai/retrieval.py]
Keyword search finds exact error text, and vectors find similar wording. Reciprocal rank fusion adds 1/(60 + position) from each list, so I never compare two unrelated scales. On my 48 questions the gain was small, and I wouldn't call it proven.

**Is your embedding model good?**
No, and I measured that. It hashes words and letter groups, so it is free and repeatable, but finds only 42% of paraphrases first time. The interface accepts a neural model, and the evaluation would show the gain.

**What did the ablation teach you?**
That the dependency graph and recency do the work. Removing text similarity changed F1 from 0.864 to 0.862. I kept it small instead of claiming it mattered.

**How do you control cost?**
Repeats collapse into one line with a count. Analyses rerun only at 10, 50, 250 and 1,000 alerts. Each tenant has a daily token budget, after which rules take over.

**How accurate is Claude here?**
"I haven't measured it yet. The harness is ready and compares it with my rule baseline of 86%." Better: run `python -m evals.run --claude` before the interview and quote the result.

## Frontend

**How do you manage state?** [hooks.ts]
Server data lives in TanStack Query. Filters live in the URL, so views can be shared. Only form text is local. That left nothing for Redux to do.

**What happens during a flood of events?**
They merge into one refetch per 400 ms. A test sends 50 and expects one request.

**How do frontend and backend types stay in sync?**
TypeScript types are generated from the OpenAPI contract, and CI fails if the committed copy is out of date.

**Accessibility?**
Severity is shown by bar height and a word, not only colour. The chart has a table view. Everything works by keyboard, and J and K move through the list.

## Security

**Why sessions and not JWTs?** [deps.py]
I want sign-out and offboarding to work immediately. The cost is one indexed lookup per request.

**How is tenant data isolated?**
Every query filters by tenant, and another tenant's id gives 404. Next I would add Postgres row-level security as a second barrier.

**Why SHA-256 for API keys but Argon2 for passwords?** [security.py]
Passwords are guessable, so hashing must be slow. Keys hold 256 random bits, so guessing is hopeless and fast hashing is fine.

## Trade-offs and honesty

**What would you do differently?**
Support merging incidents. One outage still becomes 1.29 incidents on average. And I would get real alert data sooner, because I wrote both the generator and the algorithm.

**Has anyone used it?**
"No, it's a project. The load figures are measured, and the quality figures are from simulations."

**Did you use AI to build it?**
Answer truthfully, then show that you understand it. Change something before the interview, for example incident merging, so part of the code is clearly yours.

## Practise

1. Draw the diagram from the README from memory.
2. Explain `queue.py` line by line.
3. Remove `SKIP LOCKED`, run the tests and explain the failure.
4. Run `make eval` and `make load` on your own computer, and quote **your** numbers.
