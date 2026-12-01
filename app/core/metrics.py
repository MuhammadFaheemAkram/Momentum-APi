"""
PROMETHEUS METRICS (Phase 8): GET /metrics, scraped every ~15 s by Prometheus.

Logs answer "what happened to THIS request?". Metrics answer "how is the
system doing?": numbers over time, cheap enough to keep forever and draw
graphs or alerts from ("p95 latency of /sync/push above 500 ms for 5 min").

Android analogy: Firebase Performance's network traces, but you own the
data and the server PULLS it (Prometheus calls /metrics; nothing is pushed).

THREE KINDS USED HERE
---------------------
    Counter    only goes up: requests served, push results by status.
               Prometheus computes the RATE (per second) from two scrapes.
    Histogram  counts observations into BUCKETS: "how many requests took
               <= 0.05 s, <= 0.1 s, ...". Percentiles (p50/p95/p99) are
               estimated from the buckets, across every instance at once.
    Gauge      a value right NOW: jobs waiting in the queue. Computed at
               scrape time from Redis and PostgreSQL (live_gauges below).

LABELS AND CARDINALITY
----------------------
Every label combination is its own time series. `route` is the TEMPLATE
("/api/v1/habits/{habit_id}"), never the real path: one series per endpoint,
not one per habit id (millions of series would sink Prometheus). Never put a
user id, email or request id in a label.

SEVERAL PROCESSES (uvicorn --workers 2, as in docker-compose.yml)
----------------------------------------------------------------
Each worker process has its own counters in its own memory. A scrape lands
on ONE process at random, so without help the numbers jump around and
undercount. prometheus_client's MULTIPROCESS MODE: when the env variable
PROMETHEUS_MULTIPROC_DIR is set (before the app starts), every process
writes its values to files in that directory, and /metrics adds them up.
The directory must be emptied when the server starts (the Dockerfile does).
Measured in Phase 8: see docs/PHASE_8_SUMMARY.md.
"""

import os

from prometheus_client import REGISTRY, CollectorRegistry, Counter, Histogram, generate_latest, multiprocess
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

# --------------------------------------------------------------------- HTTP

HTTP_REQUESTS = Counter(
    "momentum_http_requests",  # exposed as momentum_http_requests_total
    "HTTP requests served.",
    ["method", "route", "status"],
)
HTTP_LATENCY = Histogram(
    "momentum_http_request_duration_seconds",
    "Time until the response starts, by endpoint.",
    ["method", "route"],
    # Up to 10 s: the pool timeout (DB_POOL_TIMEOUT_SECONDS) answers 503 at 10 s.
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)

# --------------------------------------------------------------------- sync

SYNC_PUSH_MUTATIONS = Histogram(
    "momentum_sync_push_mutations",
    "Mutations per POST /sync/push (the size of an offline backlog).",
    buckets=(1, 2, 5, 10, 20, 50, 100, 200),
)
SYNC_PUSH_RESULTS = Counter(
    "momentum_sync_push_results",
    "Push results by status (APPLIED, MERGED, CONFLICT, REJECTED); replayed = a retried mutationId.",
    ["status", "replayed"],
)
SYNC_PULL_CHANGES = Histogram(
    "momentum_sync_pull_changes",
    "Changes per GET /sync/changes page.",
    buckets=(0, 1, 5, 20, 100, 250, 500, 1000),
)

# --------------------------------------------------------------------- cache

READ_CACHE = Counter(
    "momentum_read_cache",
    "Read-model cache lookups: hit, miss, or error (Redis unavailable).",
    ["result"],
)


# --------------------------------------------------------------------- output


def route_label(scope: dict) -> str:
    """
    The matched route's full TEMPLATE ("/api/v1/habits/{habit_id}"), or
    "unmatched" (404s: any path a scanner tries).

    FastAPI 0.165 gives the route as its ROUTER declared it, WITHOUT the
    include_router prefix: "/habits/{habit_id}". (Found by the first test:
    the label was "/habits/{habit_id}", the same as a route declared at
    the root would have.) The real path ends with exactly as many segments
    as the template has, so the prefix is what comes before them. This
    holds because the prefix ("/api/v1") has no {parameters}.
    """
    template = getattr(scope.get("route"), "path_format", None)
    if template is None:
        return "unmatched"
    prefix = scope["path"].rsplit("/", template.count("/"))[0]
    return prefix + template


class _Snapshot(Collector):
    """Gauges whose values were measured just now (see live_gauges in app/api/routes/health.py)."""

    def __init__(self, gauges: list[GaugeMetricFamily]):
        self.gauges = gauges

    def collect(self):
        return iter(self.gauges)


def render(live: list[GaugeMetricFamily]) -> bytes:
    """
    The /metrics body: this server's counters and histograms (every process's,
    in multiprocess mode) + the live gauges.

    The live gauges are NOT normal Gauge objects: in multiprocess mode every
    Gauge is stored in the files and needs a rule to combine processes. A
    value measured once, now, by the process answering the scrape, needs
    none, so it's built directly as a metric "family".
    """
    # The SAME test prometheus_client uses (the variable is PRESENT, even empty),
    # so the values and the output never disagree about the mode.
    if "PROMETHEUS_MULTIPROC_DIR" in os.environ:
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    else:
        registry = REGISTRY  # one process (fastapi dev, tests): its own memory
    snapshot = CollectorRegistry()
    snapshot.register(_Snapshot(live))
    return generate_latest(registry) + generate_latest(snapshot)
