"""Online alert correlation: decide, alert by alert, which incident each one belongs to.

Pure logic with no I/O, so the evaluation harness runs exactly the production code.

1. Same fingerprint as a recent incident: attach (exact repeats, the bulk of any flood).
2. Otherwise score each recent incident on three signals and take the best above a threshold:
     text similarity  +  distance in the service dependency graph  +  recency
   An alert that names one of the incident's services counts as directly connected. Low
   severity alerts get little credit for being nearby, since routine noise is everywhere.
3. Otherwise open a new incident.

Every decision keeps its score and reason, so responders can see why an alert was grouped.
"""

import hashlib
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from app.ai.embeddings import Vector

_VOLATILE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"  # uuid
    r"|\b0x[0-9a-f]+\b"
    r"|\b(?=[0-9a-f]*\d)[0-9a-f]{7,}\b"  # commit / container ids
    r"|\d+(?:\.\d+)?"
)
MAX_FINGERPRINTS = 200


def fingerprint(service: str, title: str) -> str:
    """Stable id for "the same alert again": numbers and ids are blanked out."""
    normal = " ".join(_VOLATILE.sub("#", title.lower()).split())
    return hashlib.sha256(f"{service}\x00{normal}".encode()).hexdigest()[:24]


class ServiceGraph:
    """Undirected hop distance between services, up to two hops."""

    def __init__(self, depends_on: dict[str, list[str]]) -> None:
        self.depends_on = depends_on
        adjacent: dict[str, set[str]] = {}
        for service, deps in depends_on.items():
            for dep in deps:
                adjacent.setdefault(service, set()).add(dep)
                adjacent.setdefault(dep, set()).add(service)
        self._adjacent = adjacent
        names = sorted(depends_on.keys() | adjacent.keys(), key=len, reverse=True)
        # Longest first, so "payments-db" is not read as a mention of "payments".
        self._names = (
            re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, names)) + r")(?![\w-])")
            if names
            else None
        )

    def mentioned(self, text: str) -> frozenset[str]:
        return frozenset(self._names.findall(text)) if self._names else frozenset()

    def hops(self, start: str, targets: set[str], limit: int = 2) -> int | None:
        if start in targets:
            return 0
        seen, frontier = {start}, deque([(start, 0)])
        while frontier:
            node, distance = frontier.popleft()
            if distance == limit:
                continue
            for neighbour in self._adjacent.get(node, ()):
                if neighbour in targets:
                    return distance + 1
                if neighbour not in seen:
                    seen.add(neighbour)
                    frontier.append((neighbour, distance + 1))
        return None


@dataclass(frozen=True, slots=True)
class Weights:
    """Chosen by grid search on the dev split only (evals/tune.py)."""

    text: float = 0.1
    topology: float = 0.5
    recency: float = 0.4
    low_severity: float = 0.3  # multiplies the topology signal for low severity alerts
    threshold: float = 0.7
    window: timedelta = timedelta(minutes=10)  # for similar alerts
    repeat_window: timedelta = timedelta(minutes=20)  # for exact repeats, so flapping joins up


@dataclass(slots=True)
class Candidate:
    id: uuid.UUID
    centroid: Vector
    count: int
    services: set[str]
    fingerprints: set[str]
    first_at: datetime
    last_at: datetime


@dataclass(frozen=True, slots=True)
class Incoming:
    service: str
    fingerprint: str
    vector: Vector
    occurred_at: datetime
    low_severity: bool = False
    mentions: frozenset[str] = frozenset()  # known services named in the alert text


@dataclass(frozen=True, slots=True)
class Decision:
    incident_id: uuid.UUID
    is_new: bool
    reason: str
    score: float


@dataclass
class Correlator:
    graph: ServiceGraph
    weights: Weights = field(default_factory=Weights)
    candidates: list[Candidate] = field(default_factory=list)

    def _gap(self, c: Candidate, at: datetime) -> timedelta:
        """Zero when the alert falls inside the incident's span (late or out-of-order alerts)."""
        if at > c.last_at:
            return at - c.last_at
        return max(c.first_at - at, timedelta(0))

    def score(self, c: Candidate, alert: Incoming) -> float:
        w = self.weights
        norm = float(np.linalg.norm(c.centroid))
        text = max(0.0, float(c.centroid @ alert.vector) / norm) if norm else 0.0
        hops = self.graph.hops(alert.service, c.services)
        topology = {0: 1.0, 1: 0.7, 2: 0.3, None: 0.0}[hops]
        if alert.mentions & c.services:
            topology = 1.0
        if alert.low_severity:
            topology *= w.low_severity
        recency = 1.0 - self._gap(c, alert.occurred_at) / w.window
        return w.text * text + w.topology * topology + w.recency * recency

    def assign(self, alert: Incoming) -> Decision:
        w, at = self.weights, alert.occurred_at
        repeats = [
            c
            for c in self.candidates
            if alert.fingerprint in c.fingerprints and self._gap(c, at) <= w.repeat_window
        ]
        if repeats:
            best = max(repeats, key=lambda c: c.last_at)
            self._absorb(best, alert)
            return Decision(best.id, False, "repeat", 1.0)

        scored = [
            (self.score(c, alert), c) for c in self.candidates if self._gap(c, at) <= w.window
        ]
        if scored:
            score, best = max(scored, key=lambda pair: pair[0])
            if score >= w.threshold:
                self._absorb(best, alert)
                return Decision(best.id, False, "similar", round(score, 3))

        fresh = Candidate(
            id=uuid.uuid4(),
            centroid=alert.vector.copy(),
            count=1,
            services={alert.service},
            fingerprints={alert.fingerprint},
            first_at=alert.occurred_at,
            last_at=alert.occurred_at,
        )
        self.candidates.append(fresh)
        return Decision(fresh.id, True, "new", 0.0)

    def _absorb(self, c: Candidate, alert: Incoming) -> None:
        # The centroid averages *distinct* alerts. Counting repeats would let one noisy check
        # drag it toward itself.
        if alert.fingerprint not in c.fingerprints and len(c.fingerprints) < MAX_FINGERPRINTS:
            n = len(c.fingerprints)
            c.centroid = (c.centroid * n + alert.vector) / (n + 1)
            c.fingerprints.add(alert.fingerprint)
        c.count += 1
        c.services.add(alert.service)
        c.first_at = min(c.first_at, alert.occurred_at)
        c.last_at = max(c.last_at, alert.occurred_at)
