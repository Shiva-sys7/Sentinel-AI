# Metrics

Raw output: [quality.json](metrics/quality.json) from `make eval`, and [performance.json](metrics/performance.json) from `make load`.

## Performance

One machine with 2 CPUs ran everything: one API process, one worker process, Postgres 16 with default settings, and the load generator. Expect different numbers on other hardware.

| Test | Result |
|---|---|
| **Steady**, 500 alerts/s for 30 s | HTTP p50 11 ms, p99 29 ms |
| Alert received to incident assigned | p50 27 ms, p95 39 ms, p99 101 ms |
| **Flood**, batches of 100, 8 connections, 30 s | 15,050 alerts/s accepted, HTTP p99 92 ms |
| Time to clear the backlog after the flood | 2.6 s |
| Incident list, 509,950 alerts stored, 10 connections | p50 21 ms, p99 30 ms |
| Incident with 291,400 alerts | p50 55 ms, p99 110 ms |
| Integrity | 509,950 sent, 509,950 in incidents, 0 dead jobs |

During the flood, alerts took a median of 392 ms to reach an incident (p95 2,700 ms). Ingestion stays fast because correlation falls behind and then catches up.

The load repeats 35 distinct alerts with changing numbers, as a real flood does. Thousands of *different* alerts would correlate more slowly.

### Two fixes the load test led to

| Problem | Before | After |
|---|---|---|
| Workers skipped a job that producers kept locked, then slept (alert to incident, p95) | 1,163 ms | 39 ms |
| Incident page recounted every alert (p50) | 846 ms | 55 ms |

## Grouping alerts

200 simulated two-hour periods, each with 4 faults and 12 noise sources: 67,076 alerts and 800 faults. Weights were chosen on 40 *other* periods.

| Method | Precision | Recall | F1 | Incidents per fault |
|---|---|---|---|---|
| Deduplicate by title | 0.95 | 0.22 | 0.35 | 6.6 |
| One incident per service | 0.90 | 0.45 | 0.60 | 2.8 |
| **Sentinel** | 0.84 | 0.89 | **0.86** | 1.3 |
| without text similarity | 0.84 | 0.89 | 0.86 | 1.3 |
| without recency | 0.89 | 0.70 | 0.78 | 1.9 |
| without the dependency graph | 0.63 | 0.96 | 0.76 | 1.1 |

**B-cubed** scores each alert, then averages. Precision: of the alerts grouped with this one, how many belong? Recall: of the alerts that belong with it, how many are here?

Sentinel turned 67,076 alerts into 3,089 incidents, 95.4% fewer. Deduplication alone gets 89%, so quote F1 as well: merging everything into one incident would score nearly 100% on reduction.

## Root cause

For the main incident of each of 800 faults, is the first-named service the one that broke?

| Rule | Correct |
|---|---|
| Loudest service | 77% |
| First service to alert | 81% |
| **Sentinel's rules** | **86%** |

**Claude has not been scored.** No API key was available when this was built. `python -m evals.run --claude` scores it on 40 incidents against the same rules. Until you run that, make no claim about its accuracy.

## Finding runbooks

48 questions written by hand over 16 runbooks. Half share words with the runbook, and half describe the problem in other words.

| Search | Recall@1, shared words | Recall@1, other words | MRR, all |
|---|---|---|---|
| Full text | 100% | 33% | 0.73 |
| Vector (built-in) | 100% | 38% | 0.73 |
| **Hybrid** | 100% | **42%** | **0.75** |

The built-in embedder compares letters and words, not meaning, so paraphrases are its weak spot. With 24 questions per group, 33% against 42% is two questions: hybrid is not proven better. A neural embedding model is the obvious improvement, and is supported but not yet measured.

### Knowing when to suggest nothing

Over all 3,089 incidents, 1,611 of which had a fitting runbook:

| | Suggestions that fit | Fitting runbooks found |
|---|---|---|
| Always suggest the best match | 48% | 92% |
| **With a similarity cutoff** | **78%** | **92%** |

The cutoff was chosen on dev data. While doing so I also widened the labels: "certificate expires in 12 days" now counts as fitting the TLS certificate runbook.

## What these numbers do not show

- The outages are synthetic, and the same project wrote both the generator and the algorithm. Faults spread along the dependency map that Sentinel reads, which favours it. Real maps are incomplete.
- Nobody has used this in production. Time to acknowledge and time to resolve in the demo are made up.
- The honest next step is to replay real, labelled incidents.
