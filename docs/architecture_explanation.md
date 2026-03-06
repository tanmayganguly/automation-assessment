# Task 4 — Architecture Design Explanation

## Overview

The system is a **distributed, horizontally-scalable web automation platform** built around a message-queue backbone. Every tier is independently deployable, independently scalable, and independently observable.

---

## Tier-by-Tier Breakdown

### Tier 1 — Ingestion Layer

**Components:** API Gateway (FastAPI + nginx), Job Scheduler (Celery Beat), Auth Service

Jobs enter the system exclusively through the API Gateway, which enforces authentication (JWT / OAuth2), rate-limiting, and request validation. The Job Scheduler handles cron-triggered and one-off tasks, writing job records to PostgreSQL before publishing them to the queue. Separating the scheduler from workers means the queue is always the single source of truth for pending work.

---

### Tier 2 — Message Bus (RabbitMQ)

**Components:** RabbitMQ Primary + Mirror, Dead-Letter Exchange, Priority Queues

RabbitMQ is deployed as a **Quorum Queue** cluster (minimum 3 nodes) to guarantee message durability and survive single-node failures. Messages are routed via topic exchanges to three priority lanes (high/normal/low) so urgent jobs are never blocked behind bulk tasks.

The **Dead-Letter Exchange (DLX)** captures messages that fail delivery or are nacked after maximum retry attempts. Failed messages are held in a DLQ for manual inspection or automated re-dispatch with exponential backoff.

---

### Tier 3 — Worker Node Pool

**Components:** Crawler Worker, Scraper Worker, Parser Worker, Auto-Scaler, Rate Limiter

Workers are stateless Kubernetes pods that consume from RabbitMQ. Three worker types are deployed:

- **Crawler Worker** — Playwright browser automation, CAPTCHA solving, page interaction
- **Scraper Worker** — DOM extraction, image encoding, text harvesting
- **Parser Worker** — Structuring raw data into normalized DB records

**KEDA (Kubernetes Event-Driven Autoscaler)** watches RabbitMQ queue depth via the RabbitMQ scaler plugin and adjusts `Deployment` replicas dynamically. This provides cost-efficient scaling: zero workers at idle, N workers at peak.

A shared **Redis token-bucket rate limiter** prevents any single target domain from being hammered — workers check quota before starting a crawl.

---

### Tier 4 — Persistence Layer

**Components:** PostgreSQL Primary + Read Replica, Redis Cache, S3/MinIO Object Store

| Store | What's stored | Why |
|-------|--------------|-----|
| PostgreSQL Primary | Jobs, results metadata, worker logs | ACID, relational queries, JSONB flexibility |
| PostgreSQL Read Replica | Analytics queries, dashboard reads | Offload read load from primary |
| Redis | Dedup set, session state, rate counters | Sub-ms latency for hot data |
| MinIO (S3-compat) | Raw HTML, screenshots, base64 blobs | Cheap, scalable binary storage |

PostgreSQL uses **streaming WAL replication** to the read replica with automatic promotion via `pg_auto_failover` or Patroni when the primary is unreachable.

---

### Tier 5 — Observability Stack

**Components:** Health Monitor, Load Monitor, Error Logger, Distributed Tracer, Alertmanager

| Service | Tooling | Metric type |
|---------|---------|-------------|
| System Health | Prometheus + Blackbox Exporter | `/healthz`, `/ready` endpoints |
| Current Load | Prometheus + Grafana | CPU, memory, queue depth, throughput |
| Error Logging | Sentry + ELK (Elasticsearch, Logstash, Kibana) | Structured logs, stack traces |
| Tracing | Jaeger + OpenTelemetry SDK | Distributed spans across all services |
| Alerting | Alertmanager → Slack / PagerDuty | SLO breach alerts, on-call paging |

All services emit **OpenTelemetry** metrics, logs, and traces using a unified SDK. This enables correlation: a single failed job can be traced from its API submission through RabbitMQ, into the worker, through the DB write, all in one Jaeger UI view.

---

## Failover & Recovery

| Failure Scenario | Recovery Mechanism |
|-----------------|-------------------|
| RabbitMQ node crashes | Quorum Queue elects new leader automatically; clients reconnect |
| PostgreSQL primary down | Streaming replica promoted in < 30 s via Patroni |
| Redis primary down | Redis Sentinel promotes a replica with no manual steps |
| Worker pod crashes | K8s restart policy (exponential backoff); message re-queued after visibility timeout |
| Job repeatedly fails | DLX captures after 5 nacks; stored in DLQ for inspection |
| Target site unreachable | Circuit breaker trips after N failures; worker skips domain for T minutes |
| Datacenter AZ failure | Workers and DB replicas spread across 3 AZs; traffic rerouted |
| Data loss | Daily PostgreSQL snapshots to S3; point-in-time recovery |

---

## Design Decisions & Trade-offs

**Why RabbitMQ over Kafka?**  
Kafka excels at high-throughput event streaming with long retention. RabbitMQ is a better fit for task queues: it natively supports priority queues, per-message TTL, dead-lettering, and consumer acknowledgments — all critical for reliable job dispatch.

**Why Kubernetes + KEDA over bare EC2 auto-scaling?**  
KEDA scales directly on RabbitMQ queue depth (the true demand signal) rather than CPU/memory proxy metrics. This gives faster, more accurate scale-out.

**Why PostgreSQL + Redis + S3 over a single store?**  
Each store is optimized for its access pattern. Using one store for everything forces trade-offs; using three purpose-fit stores gives the best of each world without coupling.

**Why OpenTelemetry?**  
Vendor-neutral instrumentation means the observability backend (Jaeger, Grafana Tempo, Datadog) can be swapped without re-instrumenting code.
