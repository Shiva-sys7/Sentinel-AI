// Load generator. Prints one JSON line. Called by run.py.
import autocannon from "autocannon";

const [mode, url, secret, seconds, connections, batch, rate] = process.argv.slice(2);
const run = Math.random().toString(36).slice(2, 8);
const SERVICES = ["checkout", "payments", "payments-db", "search", "search-index", "auth", "kafka"];
const TITLES = [
  "HTTP 5xx rate at #%",
  "p99 latency is # ms",
  "Upstream timeouts: #",
  "Queries blocked on locks: #",
  "Consumer group lag is # messages",
];
let sent = 0;

function body() {
  const now = new Date().toISOString();
  const alerts = Array.from({ length: Number(batch) }, () => {
    const n = sent++;
    return {
      external_id: `${run}-${n}`,
      service: SERVICES[n % SERVICES.length],
      severity: ["critical", "high", "medium"][n % 3],
      title: TITLES[n % TITLES.length].replace("#", String(n % 97)),
      description: "context deadline exceeded while calling a dependency",
      occurred_at: now,
    };
  });
  return JSON.stringify({ alerts });
}

const ingest = mode === "ingest";
const result = await autocannon({
  url,
  connections: Number(connections),
  duration: Number(seconds),
  ...(Number(rate) ? { overallRate: Number(rate) } : {}),
  requests: [
    ingest
      ? {
          method: "POST",
          headers: { authorization: `Bearer ${secret}`, "content-type": "application/json" },
          setupRequest: (r) => ({ ...r, body: body() }),
        }
      : { method: "GET", headers: { cookie: `sentinel_session=${secret}` } },
  ],
});
const { p50, p97_5, p99, max } = result.latency;
console.log(
  JSON.stringify({
    requests: result["2xx"],
    failed: result.non2xx + result.errors + result.timeouts,
    requests_per_second: Math.round(result["2xx"] / result.duration),
    latency_ms: { p50, p97_5, p99, max },
  }),
);
