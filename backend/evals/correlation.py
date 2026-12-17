"""Correlation and root-cause quality on synthetic outages with known ground truth.

Weights are tuned on DEV seeds only. The reported numbers come from TEST seeds, which
evals/tune.py never sees.
"""

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from app.ai.analysis import AlertGroup, Evidence, rank_root_services
from app.ai.correlation import Correlator, Incoming, ServiceGraph, Weights, fingerprint
from app.ai.embeddings import LocalEmbedder
from app.demo.scenarios import DEPENDS_ON, NOISE_RUNBOOKS, SimAlert, World, make_world

START = datetime(2026, 1, 5, tzinfo=UTC)
DEV, TEST = range(0, 40), range(1000, 1200)
GRAPH = ServiceGraph(DEPENDS_ON)
EMBEDDER = LocalEmbedder()


@dataclass(slots=True)
class Prepared:
    world: World
    incoming: list[Incoming]


def prepare(seeds: range) -> list[Prepared]:
    out = []
    for seed in seeds:
        world = make_world(seed, START)
        vectors = EMBEDDER.embed_sync([f"{a.title} {a.description}" for a in world.alerts])
        out.append(
            Prepared(
                world,
                [
                    Incoming(
                        a.service,
                        fingerprint(a.service, a.title),
                        v,
                        a.occurred_at,
                        a.severity == "low",
                        GRAPH.mentioned(f"{a.title} {a.description}"),
                    )
                    for a, v in zip(world.alerts, vectors, strict=True)
                ],
            )
        )
    return out


def cluster(p: Prepared, weights: Weights) -> list[str]:
    correlator = Correlator(GRAPH, weights)
    return [str(correlator.assign(a).incident_id) for a in p.incoming]


def by_fingerprint(p: Prepared) -> list[str]:
    """Baseline: what plain deduplication does."""
    return [a.fingerprint for a in p.incoming]


def by_service(p: Prepared) -> list[str]:
    """Baseline: one incident per service while it keeps alerting (10-minute gap closes it)."""
    last: dict[str, tuple[datetime, int]] = {}
    out = []
    for a in p.incoming:
        at, n = last.get(a.service, (a.occurred_at, 0))
        if a.occurred_at - at > Weights().window:
            n += 1
        last[a.service] = (a.occurred_at, n)
        out.append(f"{a.service}/{n}")
    return out


def score(prepared: list[Prepared], method: Callable[[Prepared], list[str]]) -> dict[str, float]:
    """B-cubed precision and recall, averaged over alerts, plus incident counts."""
    precision = recall = 0.0
    alerts = incidents = faults = fragments = 0
    for p in prepared:
        predicted, truth = method(p), [a.truth for a in p.world.alerts]
        sizes, true_sizes = Counter(predicted), Counter(truth)
        both = Counter(zip(predicted, truth, strict=True))
        for (c, t), n in both.items():
            precision += n * n / sizes[c]
            recall += n * n / true_sizes[t]
        alerts += len(truth)
        incidents += len(sizes)
        faults += len(p.world.faults)
        fragments += sum(1 for _, t in both if t in p.world.faults)
    precision, recall = precision / alerts, recall / alerts
    return {
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall),
        "noise_reduction": 1 - incidents / alerts,
        "incidents_per_fault": fragments / faults,
        "alerts": alerts,
        "incidents": incidents,
    }


def evidence(alerts: list[SimAlert]) -> Evidence:
    groups: dict[str, list[SimAlert]] = defaultdict(list)
    for a in alerts:
        groups[fingerprint(a.service, a.title)].append(a)
    return Evidence(
        [
            AlertGroup(
                g[0].service,
                g[0].title,
                g[0].description,
                g[0].severity,
                len(g),
                min(a.occurred_at for a in g),
            )
            for g in groups.values()
        ],
        DEPENDS_ON,
        [],
    )


def main_incidents(prepared: list[Prepared], weights: Weights) -> list[tuple[str, list[SimAlert]]]:
    """For each real fault, the predicted incident that holds most of its alerts."""
    out = []
    for p in prepared:
        groups: dict[str, list[SimAlert]] = defaultdict(list)
        for c, a in zip(cluster(p, weights), p.world.alerts, strict=True):
            groups[c].append(a)
        for label, fault in p.world.faults.items():
            best = max(groups.values(), key=lambda g: sum(a.truth == label for a in g))
            out.append((fault.root, best))
    return out


def all_incidents(prepared: list[Prepared], weights: Weights) -> list[tuple[str | None, Evidence]]:
    """Every predicted incident, noise included, with the runbook that fits it (or None)."""
    out: list[tuple[str | None, Evidence]] = []
    for p in prepared:
        groups: dict[str, list[SimAlert]] = defaultdict(list)
        for c, a in zip(cluster(p, weights), p.world.alerts, strict=True):
            groups[c].append(a)
        for alerts in groups.values():
            label = Counter(a.truth for a in alerts).most_common(1)[0][0]
            fitting = (
                p.world.faults[label].runbook
                if label in p.world.faults
                else next(
                    (r for k, r in NOISE_RUNBOOKS.items() if alerts[0].title.startswith(k)), None
                )
            )
            out.append((fitting, evidence(alerts)))
    return out


def root_cause(incidents: list[tuple[str, list[SimAlert]]]) -> dict[str, float]:
    rules: dict[str, Callable[[Evidence], str]] = {
        "first_alert": lambda e: min(e.groups, key=lambda g: g.first_at).service,
        "loudest_service": lambda e: max(
            e.services, key=lambda s: sum(g.count for g in e.groups if g.service == s)
        ),
        "sentinel": lambda e: rank_root_services(e)[0],
    }
    found = [(root, evidence(alerts)) for root, alerts in incidents]
    return {name: sum(r(e) == root for root, e in found) / len(found) for name, r in rules.items()}


def ablations(w: Weights) -> dict[str, Weights]:
    total = w.text + w.topology + w.recency

    def without(**zeroed: float) -> Weights:
        # Rescale what is left so that one threshold still means the same thing.
        cut = replace(w, **zeroed)
        k = total / (cut.text + cut.topology + cut.recency)
        return replace(cut, text=cut.text * k, topology=cut.topology * k, recency=cut.recency * k)

    return {
        "without_text": without(text=0.0),
        "without_topology": without(topology=0.0),
        "without_recency": without(recency=0.0),
    }
