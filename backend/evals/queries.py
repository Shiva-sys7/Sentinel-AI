"""Hand-labelled search questions: (question, runbook title).

KEYWORD questions share terms with the runbook. PARAPHRASE questions describe the problem in
other words, which is where a purely lexical search is expected to struggle.
"""

KEYWORD = [
    ("too many clients already error from postgres", "Postgres connection exhaustion"),
    ("pgbouncer clients waiting for a connection", "Postgres connection exhaustion"),
    ("standby replay lag growing", "Postgres replication lag"),
    ("replication slot keeping WAL on the primary", "Postgres replication lag"),
    ("deadlocks and blocked sessions", "Postgres lock contention"),
    ("migration holding a lock", "Postgres lock contention"),
    ("no space left on device", "Database disk full"),
    ("data volume nearly full", "Database disk full"),
    ("sequential scan instead of index lookup", "Slow query regression"),
    ("top statement in pg_stat_statements", "Slow query regression"),
    ("redis evicting keys at maxmemory", "Redis memory pressure"),
    ("consumer group keeps rebalancing", "Kafka consumer lag"),
    ("poison message dead letter topic", "Kafka consumer lag"),
    ("under-replicated partitions", "Kafka broker down"),
    ("unassigned shards cluster red", "Search cluster heap pressure"),
    ("card authorisation failing with 503", "Card processor outage"),
    ("failover to secondary payment processor", "Card processor outage"),
    ("OOMKilled containers restarting", "Pods killed for memory"),
    ("canary worse than baseline after release", "Bad deploy rollback"),
    ("certificate has expired handshake", "Expired TLS certificate"),
    ("unknown kid signature mismatch", "Token signing key rotation"),
    ("SPF DKIM DMARC check", "Email delivery failures"),
    ("429 responses from a few networks", "Traffic spike and rate limiting"),
    ("shard garbage collection pauses", "Search cluster heap pressure"),
]

PARAPHRASE = [
    ("database will not let any more apps in", "Postgres connection exhaustion"),
    ("app hangs trying to get hold of a DB handle", "Postgres connection exhaustion"),
    ("customer edits their profile and still sees the old value", "Postgres replication lag"),
    ("copy of the database is behind the original", "Postgres replication lag"),
    ("everything is stuck behind one ALTER TABLE", "Postgres lock contention"),
    ("two updates keep killing each other", "Postgres lock contention"),
    ("storage ran out and inserts are refused", "Database disk full"),
    ("same traffic but the database got way slower overnight", "Slow query regression"),
    ("missing index suspected", "Slow query regression"),
    ("shoppers are randomly logged out", "Redis memory pressure"),
    ("cache is throwing things away too soon", "Redis memory pressure"),
    ("events are being handled hours after they were sent", "Kafka consumer lag"),
    ("one of the streaming nodes died", "Kafka broker down"),
    ("product lookup is rejecting requests, java memory is maxed", "Search cluster heap pressure"),
    ("nobody can pay", "Card processor outage"),
    ("avoid double charging people when we resend", "Card processor outage"),
    ("leak makes the service crash every hour", "Pods killed for memory"),
    ("errors started right after we shipped", "Bad deploy rollback"),
    ("undo the last release", "Bad deploy rollback"),
    ("browser says the site is not secure", "Expired TLS certificate"),
    (
        "people with correct passwords cannot get in since we changed keys",
        "Token signing key rotation",
    ),
    ("reset password message never arrives", "Email delivery failures"),
    ("our newsletter got us blacklisted", "Email delivery failures"),
    ("bots are hammering the site", "Traffic spike and rate limiting"),
]
