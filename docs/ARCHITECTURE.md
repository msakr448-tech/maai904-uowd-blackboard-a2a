# Architecture

![System architecture](diagrams/architecture.png)

The step-by-step pipeline for both problem types is in [diagrams/pipeline.png](diagrams/pipeline.png).

UOWD SmartAssist is a **hybrid multi-agent system** built exactly on the recommendation of *Project idea 2*:
A2A for direct communication and task delegation, Publish/Subscribe for event notifications, and a Blackboard for
shared knowledge and collaborative reasoning - with a Blackboard Controller coordinating the problem-solving process.

The same platform solves two kinds of problems:

| Domain (`kind`) | What it is | Why it is here |
|---|---|---|
| `inquiry` | UOWD SmartAssist: student / staff / visitor questions answered from approved knowledge or handed to staff | the project's application |
| `academic` | Academic early warning: students who may not be progressing, from simulated attendance, marks, missing work and LMS activity | applies the brief's iterative pattern (observe, hypothesise, add knowledge, assess, ask for more, reconsider, recommend) to a second university problem |

The Blackboard, the controller, the A2A layer and the broker are domain-agnostic; a domain only adds knowledge
sources (agents) and a completion specification (`app/blackboard/domains.py`).

## 1. Components

```mermaid
flowchart TB
    subgraph host["Agents host (app.main) - web UI, controller, Python agents"]
        UI["Web UI: SmartAssist chat, staff desk, Blackboard console"]
        GW["gateway_agent / academic_gateway (problem intake)"]
        C["Blackboard Controller Agent"]
        KS["Knowledge sources: 13 UOWD agents + 18 department agents + 5 reference-scenario agents"]
        OBS["Pub/Sub observers: knowledge_gap_agent, telemetry_agent"]
    end
    BB[("Blackboard server (app.blackboard.standalone)\nversioned, audited, access-controlled\nSQLite: blackboard.db")]
    PS[["Pub/Sub broker (app.pubsub.service)\ndurable event log, SSE\nSQLite: pubsub.db"]]
    NODE["StudentRecordAgent (Node.js, agents_node/)"]
    UI --> GW
    GW -- "A2A create_problem / write_blackboard" --> BB
    C -- "A2A get_snapshot, set_problem_status, update_knowledge" --> BB
    C -- "A2A activation tasks (non-blocking message/send)" --> KS
    C -- "A2A activation (HTTP)" --> NODE
    KS -- "A2A read / write / update" --> BB
    NODE -- "A2A read / write (HTTP)" --> BB
    KS -- "A2A delegation (e.g. Standing -> Policy)" --> KS
    BB -- "publish bb.* change notifications" --> PS
    KS -- "publish domain events (academic.engagement.alert, safety.alert.urgent)" --> PS
    PS -- "notify subscribers" --> C
    PS -- "event-driven activation" --> KS
    PS -- "notify" --> OBS
    PS -- "SSE live stream" --> UI
```

In the **single-process mode** (`python run.py`) all of this runs in one process: the Blackboard is still an A2A
agent reached only through `message/send` (dispatched in-process, identical wire format), and the broker is embedded.
In the **split mode** (`python scripts/run_split.py`) the broker, the Blackboard server, the Node.js agent and the
agents host are four processes with **four ports and three separate databases**; the agents host cannot read
Blackboard data except through A2A (verified by `tests/test_split_deployment.py`, which checks that the agents
host's database contains zero Blackboard rows).

## 2. Three mechanisms, kept genuinely distinct

| | Direct A2A (`app/a2a`) | Pub/Sub (`app/pubsub`) | Blackboard (`app/blackboard`) |
|---|---|---|---|
| Purpose | point-to-point requests, task delegation | event distribution | shared, persistent problem state |
| Addressing | the sender names the destination agent | the publisher names a topic only | agents know the Blackboard |
| Delivery | JSON-RPC `message/send`, `tasks/get`, `tasks/cancel`; blocking or non-blocking tasks | asynchronous fan-out to every matching subscription, durable ordered log, replay by sequence number | 14 typed operations, validated and access-controlled |
| State kept | task lifecycle (`a2a_tasks`) | event log (`ps_events`) | entries, versions, conflicts, claims, audit (`bb_*`) |
| Used for | controller -> agent activations, supervisor -> department research, Standing -> Policy analysis, every Blackboard operation | Blackboard change notifications, task lifecycle events, `academic.engagement.alert`, `safety.alert.urgent`, `gap.detected`, ticket events | observations, hypotheses, knowledge, analysis, solutions, requests, controller decisions |

They interact without collapsing into one another: the Blackboard *publishes* notifications after committing a change
(it never calls subscribers), subscribers react by *submitting A2A tasks* (so their work is tracked like any other
activation), and every piece of knowledge is *stored* only on the Blackboard.

## 3. The Blackboard server

`app/blackboard/agent.py` (A2A front-end), `schemas.py` (operation schemas), `store.py` (persistence and rules),
`acl.py` (access policy). See [BLACKBOARD_OPERATIONS.md](BLACKBOARD_OPERATIONS.md) for every operation with real
request/response examples.

**Data model.**

| Table | Holds |
|---|---|
| `bb_problems` | problem id, kind, lifecycle status, current epoch, cycles, completion report, creator |
| `bb_entries` | one row per **version** of a contribution: `lineage_id` (stable id of the contribution), `version`, `parent_id` (previous version), `knowledge_type`, `topic`, `source_agent` (authenticated), `data`, `confidence`, `status` + `status_reason/by/at`, `epoch`, `derived_from` (evidence links), `context` (A2A task / message id, activation route, cycle, Pub/Sub event sequence), `sensitivity`, `claim_key/claim_value` |
| `bb_conflicts` | competing lineages for one claim, status (open / resolved / converged / escalated / dismissed), resolution and who decided |
| `bb_claims` | activation claims (unique per problem and key) |
| `bb_audit` | every action including refusals (`write_denied`, `impersonation_denied`, `claim_denied`, ...) |

**Engineering considerations of section 8, and where they are implemented.**

| Consideration | Implementation |
|---|---|
| Version control | `store.update`: every data change inserts version *n+1* and marks version *n* `superseded`; nothing is deleted. `get_history` returns the chain. Agents call `revise()` to reconsider their own contribution. |
| Concurrency control | every mutation runs in `BEGIN IMMEDIATE`; `update_knowledge` **requires** `expected_version` and fails with `VERSION_CONFLICT` for stale writers (12 concurrent writers -> exactly one wins, tested); idempotent duplicate detection; activation claims for mutual exclusion between controller-scheduled and event-driven runs. |
| Knowledge provenance | `source_agent` = authenticated A2A caller; `context` = A2A task/message ids, transport, activation route and reason, cycle, request id, Pub/Sub event sequence; `derived_from` = the entries an inference used; full audit log. |
| Conflict resolution | contributions may assert `{"claim": {"key", "value"}}`. Two live entries with the same key and different values open a conflict automatically; both stay live. Arbiters resolve (winner `accepted`, others `rejected` with rationale, kept for audit), escalate to a human, or the conflict **converges** when revised versions agree. Only an author may revise its own entry - others must write a competing entry. |
| Event notifications | after each committed change: `bb.problem.created/status`, `bb.entry.created/versioned/status`, `bb.request.opened/fulfilled`, `bb.conflict.opened/resolved`. |
| Access control | per-agent credentials; domain scoping (chatbot agents cannot read student early-warning cases); per-type write rights; arbiter rights for accept/reject/resolve; `restricted` entries readable only by authorised principals; closed problems reject late contributions. |

## 4. A2A layer

* `protocol.py` - JSON-RPC 2.0 binding, Agent Cards (with `securitySchemes`), DataParts, task states.
* `server.py` - `AgentRegistry.dispatch`: authenticates the caller, runs `handle()` blocking or on a worker pool,
  persists the task (`a2a_tasks`), publishes `a2a.task.<state>` events, supports `tasks/get` and `tasks/cancel`
  (cooperative for running tasks). `current_call()` gives agents the authenticated caller and task id.
* `client.py` - `send` (blocking), `submit` (non-blocking), `get_task`, `cancel_task`; chooses in-process or HTTP per
  destination; signs every message with the caller's credential.
* `directory.py` - where each agent lives; discovers remote Agent Cards (`A2A_REMOTE_AGENTS`), so the controller
  schedules agents in other processes or languages from their cards.
* `auth.py` - per-agent credential `HMAC-SHA256(A2A_SHARED_KEY, "a2a-agent:" + name)` in `X-A2A-Agent`/`X-A2A-Token`
  headers (HTTP) or message metadata (in-process). HTTP calls without a valid credential receive 401.

**Design decision.** A2A leaves authentication to standard HTTP schemes declared in the Agent Card. Deriving
per-agent keys from one master secret keeps the classroom deployment to one `.env` value while still binding every
request to a named principal. A production system would issue independent credentials (OAuth2 client credentials
or mTLS); only `auth.py` would change.

## 5. Pub/Sub broker

`app/pubsub/broker.py` (`LocalBroker`), `remote.py` (`RemoteBroker`), `service.py` (standalone service).
Wildcard topics, a durable ordered log with replay (`events(after=seq)`), asynchronous delivery on a dispatcher
thread and worker pool (a failing subscriber is counted and isolated), SSE streams for the console and for other
processes. `RemoteBroker` publishes over HTTP and consumes the broker's SSE stream on a bridge thread, resuming from
the last sequence number after a disconnect. Topic catalogue: `app/blackboard/events.py`.

## 6. Controller

`app/blackboard/controller.py`. Detailed cycle in [WORKFLOW.md](WORKFLOW.md). Key properties:

* **Event-driven:** it subscribes to `bb.*` and `a2a.task.*` for its problem, so it reacts to changes it did not
  cause (agents woken by Pub/Sub events) and waits for in-flight activations before judging sufficiency.
* **Schedules from Agent Cards only:** triggers, `provides`, `subscribes` and `arbiter_for` are read from
  `x-blackboard` card metadata - identical for local, remote and non-Python agents.
* **Iterative:** requests for more information are routed to providers; a fulfilled request opens a new *epoch* in
  which epoch-scoped agents reconsider with the new knowledge (bounded by `BB_MAX_EPOCHS`).
* **Judges sufficiency explicitly:** after every quiet cycle it evaluates the domain's completion criteria, writes
  them to the board (`control/sufficiency`), and on success accepts the final solution and records `control/completion`.
* **Never blocks forever:** per-task timeouts with cancellation, a stall handler per domain, cycle and time budgets.

## 7. Storage

SQLite in WAL mode (`app/db.py`). The brief suggests PostgreSQL or MongoDB for shared knowledge storage. SQLite was
kept because the project must run on a student laptop without extra services, and because its `BEGIN IMMEDIATE`
transactions give the serialisable writes the optimistic-locking design relies on. All SQL is behind the store
module; moving the Blackboard server to PostgreSQL means replacing `app/db.py` (`INSERT OR IGNORE` and the upsert in
`a2a/server.py` are the only dialect-specific statements). In split mode each service owns its own database file,
which already gives the separation a multi-node deployment needs.

## 8. Web layer

`app/main.py` (SmartAssist pages, staff desk, live support, tickets - unchanged features) and `app/console_api.py`
(Blackboard console). The web server is not privileged: it uses A2A as the `console`, `gateway_agent`,
`academic_gateway` or `human_reviewer` principal like any agent. `/api/events` streams the broker live to the console.

## 9. Security boundaries (summary)

* Users: scrypt-hashed passwords, signed session cookies, role checks (student / staff / admin) - unchanged.
* Agents: per-agent credentials, provenance bound to the caller, domain and type ACL, restricted reads.
* Console: staff and administrators only (or `CONSOLE_PUBLIC=true` on a private demo machine); restricted personal
  data is shown redacted.
* LLM: optional, local (Ollama), temperature 0, JSON-mode, every output validated - unsupported generated text is
  rejected by the verifier (tested with a deliberately misbehaving fake model).
