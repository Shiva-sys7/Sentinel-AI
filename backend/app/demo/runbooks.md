# Postgres connection exhaustion | payments-db
Use this when Postgres refuses new connections or clients queue for a pool slot.
## Symptoms
Errors say "remaining connection slots are reserved" or "too many clients already". Applications time out while acquiring a connection, even though queries themselves are fast.
## Mitigation
1. Count sessions by state in pg_stat_activity and find the application holding the most.
2. Terminate sessions that have been idle in transaction for more than five minutes.
3. Lower the pool size on the noisiest application and restart it.
4. Confirm that cl_waiting in pgbouncer returns to zero.
## Prevention
Set idle_in_transaction_session_timeout, and keep the sum of all pool sizes below max_connections.

# Postgres replication lag | orders-db
Use this when a standby falls behind the primary or users do not see their own recent changes.
## Symptoms
replay_lag grows, reads from the standby are out of date, and WAL piles up on the primary.
## Mitigation
1. Route reads that must be current to the primary.
2. Look for a long query on the standby that blocks replay, and cancel it.
3. Check network throughput and disk writes on the standby.
4. Drop a replication slot only if its consumer is gone for good.
## Prevention
Alert on slot size, and split bulk updates into small batches.

# Postgres lock contention | inventory-db
Use this when queries hang while CPU stays low, or deadlocks are reported.
## Symptoms
Many sessions wait on a Lock event. A schema migration or a long transaction is usually at the front of the queue.
## Mitigation
1. Find the blocking session with pg_blocking_pids.
2. Cancel the blocker with pg_cancel_backend, and terminate it only if that fails.
3. Pause the migration job so it does not retry.
4. Confirm that the number of waiting sessions falls.
## Prevention
Set lock_timeout on every migration, and update rows in a consistent order.

# Database disk full | catalog-db
Use this when a data volume is nearly full or the database stops accepting writes.
## Symptoms
"No space left on device" in the log, and the server goes read-only.
## Mitigation
1. Expand the volume first; it is the fastest safe fix.
2. Find what grew: tables, indexes, WAL or temporary files.
3. Never delete files from the WAL directory by hand.
4. Vacuum bloated tables once there is room.
## Prevention
Alert on days until full instead of a fixed percentage.

# Slow query regression | users-db
Use this when query time or database CPU rises with no change in traffic.
## Symptoms
One statement dominates total time. Its plan changed from an index lookup to a sequential scan.
## Mitigation
1. Find the top statement by total time in pg_stat_statements.
2. Run EXPLAIN (ANALYZE, BUFFERS) on it and compare with the expected plan.
3. Run ANALYZE on the table to refresh planner statistics.
4. Create any missing index with CREATE INDEX CONCURRENTLY.
## Prevention
Review plans for new queries, and raise the statistics target on skewed columns.

# Redis memory pressure | session-cache
Use this when Redis nears maxmemory or drops keys that are still needed.
## Symptoms
Evictions rise, hit rate falls, and people get logged out because their session vanished.
## Mitigation
1. Check INFO memory and the eviction counter.
2. Find oversized keys with redis-cli --bigkeys.
3. Raise maxmemory if the host has room, or add a shard.
4. Expire or delete the key family that grew.
## Prevention
Give every key a time to live, and keep sessions apart from disposable cache entries.

# Kafka consumer lag | kafka
Use this when messages are processed late or a consumer group stops making progress.
## Symptoms
Lag climbs, the group keeps rebalancing, and downstream data is delayed.
## Mitigation
1. Describe the consumer group and see which partitions are behind.
2. Look for a poison message that fails again and again, and move it to the dead letter topic.
3. Add consumers, up to the number of partitions.
4. Raise max.poll.interval.ms if slow handlers cause the rebalances.
## Prevention
Make handlers idempotent and fast, and alert on the age of the oldest message.

# Kafka broker down | kafka
Use this when a broker stops responding or partitions lose replicas.
## Symptoms
Under-replicated partitions, NotLeaderForPartition errors, and producers timing out.
## Mitigation
1. Confirm which broker is missing and check its host and disk.
2. Restart the broker if the host is healthy.
3. Wait for the in-sync replica set to recover before touching another broker.
4. Trigger preferred leader election to even out load.
## Prevention
Use three replicas with min.insync.replicas of two, and spread brokers over zones.

# Search cluster heap pressure | search-index
Use this when the search cluster turns red or yellow, or rejects queries.
## Symptoms
High JVM heap, long garbage collection pauses, tripped circuit breakers and unassigned shards.
## Mitigation
1. Check cluster health and ask why shards are unassigned.
2. Clear the field data cache.
3. Disable expensive aggregations behind their feature flag.
4. Add a data node, then let shards rebalance.
## Prevention
Keep shards between 10 and 50 GB, and cap aggregation buckets.

# Card processor outage | card-processor
Use this when the external card network or payment provider is failing.
## Symptoms
Customers cannot pay by card. Authorisations fail or time out with 503 from the provider, while our own services look healthy.
## Mitigation
1. Check the provider's status page and open a ticket.
2. Switch traffic to the secondary processor with the payments_failover flag.
3. Keep idempotency keys on retries so nobody is charged twice.
4. Reconcile pending payments once the provider recovers.
## Prevention
Test failover every quarter, and alert on authorisation rate per provider.

# Pods killed for memory | inventory
Use this when containers restart with OOMKilled.
## Symptoms
Memory climbs steadily until the container is killed, restarts, and climbs again.
## Mitigation
1. Compare the start of the growth with recent deploys, and roll back if they line up.
2. Raise the memory limit to buy time.
3. Capture a heap profile before the next restart.
4. Scale out so remaining pods can carry the load.
## Prevention
Load test for leaks before release, and alert on the growth rate of memory.

# Bad deploy rollback | checkout
Use this when errors begin right after a release.
## Symptoms
A new exception appears, the canary looks worse than baseline, and the timing matches a deploy.
## Mitigation
1. Roll back to the last good release; do not debug in production first.
2. Pause the pipeline so the bad version cannot ship again.
3. Confirm that the error rate returns to baseline.
4. Check whether a schema change also has to be reversed.
## Prevention
Promote canaries automatically only when they match baseline, and put risky changes behind flags.

# Expired TLS certificate | edge-gateway
Use this when browsers or clients refuse to connect securely.
## Symptoms
Visitors see a security warning. Handshakes fail with "certificate has expired".
## Mitigation
1. Check the served certificate with openssl s_client.
2. Issue a new certificate and reload the gateway.
3. Verify from outside the network, including the intermediate chain.
4. Find out why automatic renewal did not run.
## Prevention
Alert at 21, 14 and 7 days before expiry, from an external probe.

# Token signing key rotation | auth
Use this when valid users are rejected after signing keys change.
## Symptoms
Signature mismatch or unknown kid errors, and a sudden drop in successful logins.
## Mitigation
1. Put the previous public key back in the published key set.
2. Force services to refresh their cached key set.
3. Confirm that validation failures stop.
4. Retire the old key only after the longest token lifetime has passed.
## Prevention
Always publish a new key before signing with it, and overlap old and new keys.

# Email delivery failures | email-provider
Use this when customers do not receive mail or the mail provider rejects it.
## Symptoms
Bounces, throttling from the mail API, and late password reset messages.
## Mitigation
1. Pause bulk and marketing sends to protect account mail.
2. Check SPF, DKIM and DMARC records for recent changes.
3. Slow the send rate to fit the provider's limit.
4. Replay failed account messages from the queue.
## Prevention
Send marketing from a separate domain, and watch sender reputation.

# Traffic spike and rate limiting | edge-gateway
Use this when request volume is far above normal, whether from an attack or a launch.
## Symptoms
Connections near the limit, many 429 responses, and traffic concentrated in a few networks.
## Mitigation
1. Decide whether the traffic is real by checking user agents, networks and paths.
2. Block or challenge abusive networks at the edge.
3. Serve cached pages for anonymous visitors.
4. Scale out the gateway.
## Prevention
Set limits per client, and rehearse load shedding before launches.
