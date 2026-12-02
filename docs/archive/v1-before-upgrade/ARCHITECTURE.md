# Implemented architecture — SmartAssist MAAI904

## One UI and three routes

1. **Direct FAQ (fast path).** Approved, exact, role-permitted FAQs bypass LLM planning. The system returns the source article and links when permitted.
2. **Two-task Supervisor.** A complex cross-department question produces a persistent Supervisor plan. Exactly two independent A2A specialist research calls run concurrently and write attributed findings to the managed Blackboard. The verifier merges only supported passages. If a task is unsupported, a `request:replan` and `control:retry_plan` trigger one additional investigation. It then returns a fully supported answer, explicitly partial answer, or human handoff.
3. **Human support.** A user can request a live department operator. Presence and WebSocket messaging are scoped by department; offline support generates a local case. Cases have an internal AI evidence draft and a staff approval workflow. Responses are not sent to users before a human approval.

## Conditional independent risk assessment

The gateway invokes `risk_review_agent` over A2A only for restricted decisions or potentially urgent questions entering the two-task route. This agent records a structured, explainable risk assessment on the Blackboard. It does not authorise grades, admissions, appeals or refunds. The legacy inquiry safety controller continues handling single-topic urgent and safety-sensitive messages.

## Blackboard vs case data vs FAQ store

- **Blackboard** stores observations, control plans, competing hypotheses, knowledge, assessments, versions and solutions per problem ID. Agents use A2A messages to read/write it rather than directly changing its tables.
- **Case store** is separate. Staff review drafts, approvals, reasons and operator messages use explicit department-permission checks and an audit log.
- **Knowledge base** stores approved FAQs and separately captured, reviewed UOWD public website text. URL catalogs are navigation hints, **not a web knowledge dataset**. Resolved cases can generate KB *proposals*. Proposals require separate author/reviewer identities before entering the searchable approved KB.

## Services

| Component | Location |
|---|---|
| UI and API | `app/main.py`, `app/web/` |
| Trusted audience and demo accounts | `app/security.py`, `app/seed.py` |
| FAQ + two-task routing | `app/services/flows.py`, `app/services/routing_v2.py` |
| Risk review A2A agent | `app/agents/governance.py` |
| Evidence-verified private draft / staff review / FAQ governance | `app/services/governance.py` |
| Blackboard agent and storage | `app/blackboard/agent.py`, `app/blackboard/store.py` |
| Independent Blackboard HTTP service | `app/blackboard/standalone.py` |
| Agent transport and card registration | `app/a2a/`, `app/agents/registry.py` |
| Events and operator chat | `app/blackboard/events.py`, `app/services/live_support.py` |
| Staff-facing approval UI | `/governance.html` |

## Operations and event topics

Blackboard: `create_problem`, `read_blackboard`, `write_blackboard`, `update_knowledge`, `get_hypotheses`, `get_solutions`, `get_problem_status`, `set_problem_status`. Every contribution has an agent identity and audit entry; optimistic locking preserves competing changes. Events: `bb.entry.written`, `bb.problem.status`, `review.pending`, `review.approved`, `kb.proposal.pending`, `kb.updated`, `ticket.created`, `live.requested`.

## Access and verification constraints

All staff review and FAQ proposal API endpoints check authenticated role and department. FAQ authors cannot approve their own entry. Only approved human response is added to a requester's case timeline. Guest live sessions require identifying contact details and consent, with signed session tokens. HTML/JS should be validated on the final machine: local Chromium access was blocked in the packaging environment, although automated HTTP endpoints and 38 tests passed.

**Deployment limitations:** Default A2A can operate in process; optional real HTTP mode and standalone Blackboard have been tested as separate processes. Pub/Sub defaults to in-process. SQLite is suitable for a single-host class demo, not a multi-node university deployment. The public UOWD website ingest needs a connected machine and content review.
