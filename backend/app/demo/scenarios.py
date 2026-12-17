"""Synthetic outages with ground truth: which fault caused each alert, and where it began.

Used by the demo seed, the "simulate an outage" button and the evaluations. Alerts from a
fault spread along real dependency edges with a delay, using the generic symptom text that
monitoring tools produce, so different faults can look alike.
"""

import random
from dataclasses import dataclass
from datetime import datetime, timedelta

# service -> (owning team, services it calls)
SERVICES: dict[str, tuple[str, list[str]]] = {
    "edge-gateway": ("Platform", ["web-bff"]),
    "web-bff": ("Web", ["checkout", "search", "auth", "catalog"]),
    "checkout": ("Commerce", ["payments", "inventory", "auth", "orders-db"]),
    "payments": ("Commerce", ["payments-db", "card-processor"]),
    "inventory": ("Commerce", ["inventory-db", "kafka"]),
    "search": ("Discovery", ["search-index"]),
    "catalog": ("Discovery", ["catalog-db"]),
    "auth": ("Identity", ["session-cache", "users-db"]),
    "notifications": ("Growth", ["kafka", "email-provider"]),
    "orders-worker": ("Commerce", ["kafka", "orders-db"]),
    "payments-db": ("Data", []),
    "orders-db": ("Data", []),
    "inventory-db": ("Data", []),
    "catalog-db": ("Data", []),
    "users-db": ("Data", []),
    "session-cache": ("Data", []),
    "search-index": ("Data", []),
    "kafka": ("Data", []),
    "card-processor": ("Commerce", []),
    "email-provider": ("Growth", []),
}
DEPENDS_ON = {name: deps for name, (_, deps) in SERVICES.items()}


@dataclass(frozen=True, slots=True)
class Fault:
    key: str
    root: str
    runbook: str
    # (severity, title, description); {n} is replaced by a changing number
    signals: list[tuple[str, str, str]]


FAULTS: list[Fault] = [
    Fault("pool", "payments-db", "Postgres connection exhaustion", [
        ("critical", "Connection pool exhausted: {n} of 200 slots in use", "FATAL: remaining connection slots are reserved"),
        ("high", "Clients waiting for a database connection: {n}", "pgbouncer cl_waiting above threshold"),
        ("high", "Idle in transaction sessions: {n}", "Sessions holding connections without running a query"),
    ]),
    Fault("lag", "orders-db", "Postgres replication lag", [
        ("high", "Replica lag is {n} seconds", "replay_lag on the read replica exceeds 30s"),
        ("medium", "WAL retained by replication slot: {n} GB", "The slot is not advancing"),
        ("medium", "Read replica returning stale rows", "Read-after-write check failed {n} times"),
    ]),
    Fault("locks", "inventory-db", "Postgres lock contention", [
        ("critical", "Queries blocked on locks: {n}", "pg_stat_activity wait_event_type is Lock"),
        ("high", "Deadlocks detected: {n} in 5 minutes", "ERROR: deadlock detected"),
        ("high", "Longest transaction has run for {n} seconds", "ALTER TABLE is holding AccessExclusiveLock"),
    ]),
    Fault("disk", "catalog-db", "Database disk full", [
        ("critical", "Disk usage at {n}% on data volume", "No space left on device is expected soon"),
        ("critical", "Database switched to read-only", "PANIC: could not write to file, {n} writes rejected"),
        ("medium", "Autovacuum is falling behind", "{n} million dead tuples"),
    ]),
    Fault("slow-query", "users-db", "Slow query regression", [
        ("high", "Mean query time is {n}0 ms", "Sequential scan on users after the statistics changed"),
        ("high", "Database CPU at {n}%", "One statement accounts for most of the load"),
        ("medium", "Buffer cache hit ratio down to {n}%", "Reads are going to disk"),
    ]),
    Fault("evict", "session-cache", "Redis memory pressure", [
        ("critical", "Redis memory at {n}% of maxmemory", "Keys are being evicted"),
        ("high", "Evicted keys: {n} per second", "allkeys-lru is dropping live sessions"),
        ("medium", "Cache hit rate fell to {n}%", "Misses are going to the database"),
    ]),
    Fault("consumer-lag", "kafka", "Kafka consumer lag", [
        ("high", "Consumer group lag is {n} messages", "Offsets are not advancing on orders.events"),
        ("high", "Consumer group rebalancing repeatedly", "{n} rebalances in 10 minutes"),
        ("medium", "Oldest unprocessed message is {n} seconds old", "Processing is behind"),
    ]),
    Fault("broker", "kafka", "Kafka broker down", [
        ("critical", "Under-replicated partitions: {n}", "Broker 2 left the in-sync replica set"),
        ("critical", "Broker 2 is not responding", "No heartbeat for {n} seconds"),
        ("high", "Producer request timeouts: {n}", "NotLeaderForPartition errors"),
    ]),
    Fault("heap", "search-index", "Search cluster heap pressure", [
        ("critical", "Search cluster status is red", "{n} primary shards unassigned"),
        ("high", "JVM heap at {n}% on search node", "Long garbage collection pauses"),
        ("high", "Circuit breaker tripped: {n} searches rejected", "Data too large for the field data breaker"),
    ]),
    Fault("processor", "card-processor", "Card processor outage", [
        ("critical", "Card authorisation failures at {n}%", "Upstream returned 503 Service Unavailable"),
        ("high", "Processor API latency is {n}00 ms", "Requests are nearing the client timeout"),
        ("high", "Webhook deliveries from processor delayed", "{n} events pending"),
    ]),
    Fault("oom", "inventory", "Pods killed for memory", [
        ("critical", "Pod restarted {n} times: OOMKilled", "Container exceeded its memory limit"),
        ("high", "Container memory at {n}% of limit", "Steady growth since the last deploy"),
        ("high", "Ready replicas below minimum: {n}", "Deployment cannot keep enough pods running"),
    ]),
    Fault("deploy", "checkout", "Bad deploy rollback", [
        ("critical", "Error rate jumped to {n}% after deploy", "New release raises TypeError in the cart total"),
        ("high", "Canary failed: {n} errors per minute", "Canary is worse than baseline"),
        ("medium", "Unhandled exceptions: {n}", "TypeError: cannot read properties of undefined"),
    ]),
    Fault("tls", "edge-gateway", "Expired TLS certificate", [
        ("critical", "TLS handshake failures: {n} per second", "certificate has expired"),
        ("critical", "Public endpoint failing {n} probes", "x509: certificate has expired or is not yet valid"),
    ]),
    Fault("signing", "auth", "Token signing key rotation", [
        ("critical", "Token validation failures at {n}%", "JWT signature mismatch, unknown kid"),
        ("high", "Login success rate fell to {n}%", "Users are being signed out"),
        ("medium", "Key set refresh failed {n} times", "JWKS endpoint returned an old key set"),
    ]),
    Fault("bounce", "email-provider", "Email delivery failures", [
        ("high", "Email bounce rate at {n}%", "550 rejected: sender reputation"),
        ("high", "Mail provider throttling: {n} rejected", "429 Too Many Requests from the mail API"),
        ("medium", "Password reset emails delayed {n} seconds", "Outbound mail queue is growing"),
    ]),
    Fault("ddos", "edge-gateway", "Traffic spike and rate limiting", [
        ("critical", "Request rate is {n}x normal", "Most traffic comes from a few networks"),
        ("high", "Rate limiter rejected {n} requests", "429 responses climbing"),
        ("high", "Open connections at {n}% of limit", "Gateway workers are saturated"),
    ]),
]  # fmt: skip

# What callers of a broken dependency report. Deliberately generic.
SYMPTOMS = [
    ("high", "HTTP 5xx rate at {n}%", "Error budget is burning fast"),
    ("high", "p99 latency is {n}0 ms", "Latency objective breached"),
    ("medium", "Upstream timeouts: {n}", "context deadline exceeded while calling {dep}"),
    ("medium", "Circuit breaker open for {dep}", "{n} consecutive failures"),
    ("medium", "Retry rate up {n}x", "Retries to {dep} are climbing"),
]
# Background noise. Two kinds do have a fitting runbook, which the evaluation accepts.
NOISE_RUNBOOKS = {
    "Certificate expires": "Expired TLS certificate",
    "Disk usage": "Database disk full",
}
NOISE = [
    ("low", "Certificate expires in {n} days", "Renewal is scheduled"),
    ("low", "Nightly job finished {n} minutes late", "No retries needed"),
    ("low", "Disk usage at {n}% on log volume", "Log rotation will reclaim space"),
    ("low", "Dependency scan found {n} advisories", "None are exploitable"),
    ("medium", "Node clock drift is {n} ms", "NTP resync requested"),
    ("low", "Backup took {n} minutes", "Longer than the weekly average"),
]


@dataclass(frozen=True, slots=True)
class SimAlert:
    external_id: str
    service: str
    severity: str
    title: str
    description: str
    occurred_at: datetime
    truth: str  # ground-truth incident label; never sent to the system


def callers_of(service: str) -> list[str]:
    return [s for s, deps in DEPENDS_ON.items() if service in deps]


def _fill(rng: random.Random, text: str, dep: str = "") -> str:
    return text.replace("{n}", str(rng.randint(3, 97))).replace("{dep}", dep)


def fault_alerts(
    rng: random.Random, fault: Fault, start: datetime, label: str, minutes: float = 12
) -> list[SimAlert]:
    out: list[SimAlert] = []

    def emit(service: str, template: tuple[str, str, str], dep: str, begin: float) -> None:
        severity, title, description = template
        offset = begin
        while offset < minutes * 60:
            out.append(SimAlert(
                f"{label}-{len(out)}", service, severity, _fill(rng, title, dep),
                _fill(rng, description, dep), start + timedelta(seconds=offset), label,
            ))  # fmt: skip
            offset += rng.uniform(20, 90)

    def detection_delay() -> float:
        # Monitors poll on their own schedules, so a caller's alert can beat the root's.
        return rng.uniform(0, 120)

    for signal in fault.signals:
        emit(fault.root, signal, "", detection_delay())

    # Breadth-first spread to callers: likely one hop up, less likely further away.
    frontier, reached, depth = [fault.root], {fault.root}, 0
    while frontier and depth < 3:
        depth += 1
        following = []
        for dep in frontier:
            for caller in callers_of(dep):
                if caller in reached or rng.random() > (0.9, 0.6, 0.4)[depth - 1]:
                    continue
                reached.add(caller)
                following.append(caller)
                for template in rng.sample(SYMPTOMS, rng.randint(1, 3)):
                    emit(caller, template, dep, depth * rng.uniform(20, 90) + detection_delay())
        frontier = following
    return out


def noise_alerts(rng: random.Random, start: datetime, minutes: float, n: int) -> list[SimAlert]:
    out = []
    picks = rng.sample([(s, t) for s in SERVICES for t in NOISE], n)
    for i, (service, (severity, title, description)) in enumerate(picks):
        label = f"noise-{i}"
        at = start + timedelta(minutes=rng.uniform(0, minutes))
        for k in range(rng.randint(1, 3)):
            out.append(SimAlert(
                f"{label}-{k}", service, severity, _fill(rng, title), _fill(rng, description),
                at + timedelta(minutes=k * rng.uniform(1, 8)), label,
            ))  # fmt: skip
    return out


@dataclass(frozen=True, slots=True)
class World:
    alerts: list[SimAlert]
    faults: dict[str, Fault]


def make_world(
    seed: int, start: datetime, *, faults: int = 4, minutes: float = 120, noise: int = 12
) -> World:
    """Two hours of production: several faults, possibly overlapping, plus background noise."""
    rng = random.Random(seed)
    chosen = {f"fault-{i}": f for i, f in enumerate(rng.sample(FAULTS, faults))}
    alerts = noise_alerts(rng, start, minutes, noise)
    for label, fault in chosen.items():
        begin = start + timedelta(minutes=rng.uniform(0, minutes - 15))
        alerts += fault_alerts(rng, fault, begin, label)
    return World(sorted(alerts, key=lambda a: (a.occurred_at, a.external_id)), chosen)
