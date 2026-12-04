# Testing and verification

## 1. Automated tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q          # Windows
python -m pytest -q                                # macOS / Linux
```

Result in the packaging environment (Linux, Python 3.13, no Ollama): **84 passed, 3 skipped** in about 35 s.
Full list: [TEST_OUTPUT.txt](TEST_OUTPUT.txt). One skipped test belongs to the archived account-recovery feature
(`LEGACY_FEATURES=false`); two check the real LangGraph and CrewAI libraries and run in the GitHub Actions job that
installs them. ID card and certificate verification is tested in `test_vision_and_docs.py` (see
[VERIFICATION.md](VERIFICATION.md)).

| File | What it proves |
|---|---|
| `test_blackboard_operations.py` (10) | The six operations of the brief over real A2A calls; the brief's JSON examples verbatim; strict schema validation; impersonation refused and audited; unauthenticated and forged callers refused; write rights, domain scoping and restricted reads; author-only revision and arbiter-only decisions; requests fulfilled by matching contributions; closed problems reject late writes; operation schemas in the Agent Card |
| `test_versioning_concurrency_conflicts.py` (8) | Version chains and history; stale writers get `VERSION_CONFLICT`; 12 concurrent updates -> exactly one wins; 20 concurrent writes all kept; 8 racing activation claims -> one grant; competing hypotheses preserved, resolved by an arbiter, loser kept as `rejected`; automatic convergence; audit of writes and denials |
| `test_pubsub_and_a2a.py` (6) | Broker wildcards, durable replay, failing subscribers isolated; Blackboard change notifications; non-blocking task lifecycle (`submitted -> working -> completed`) with events and persistence; `tasks/cancel` and protocol errors; scheduling metadata in Agent Cards; direct delegation |
| `test_academic_early_warning.py` (6) | Sections 4 and 7 of the brief applied to academic early warning: exact observations and statements, Pub/Sub wake-up of the Standing agent, A2A delegation, request for more observations, new epoch, reconsidered versions, sufficiency criteria, accepted intervention; competing hypotheses that converge (STUDENT-1002); no iteration when not needed; custom snapshots; a human-initiated extra iteration; a re-run opens exactly one new epoch per new request |
| `test_split_deployment.py` (2) | Broker, Blackboard server, Node.js agent and agents host as **separate processes with separate databases**: the reference case solved over HTTP, Pub/Sub crossing processes, the Node.js agent contributing, zero Blackboard rows in the agents host's database, 401 for missing credentials on the Blackboard server and the broker |
| `test_llm_guardrails.py` (1) | A fake LLM that invents content: the verifier rejects the draft (kept on the board), requests an extractive draft, the society iterates and returns the cited answer |
| `test_new_routing_live.py`, `test_society.py`, `test_governance_and_iterations.py` (21) | The original SmartAssist behaviours, now produced by the controller-driven society: direct FAQ, two-department delegation with provenance, live hand-off, risk review hand-off, urgent P1 ticket, injection refusal without retrieval, referral with form, restricted-record case, account-recovery hand-off, iteration with query rewrite and reconsidered supervisor plan, staff review permissions, four-eyes FAQ approval |
| `test_api_904_security.py`, `test_governance_http_api.py`, `test_simplified_portal.py` (10) | HTTP boundaries: A2A endpoint 401 without / with forged credentials, console limited to staff/admin, staff department isolation, guest case tokens, review and approval APIs, model-usage accounting, evidence-selection guard |
| `test_case_categories.py` (4) | The reviewer's scenario: a student's Registry complaint is visible to Registry staff and to the administrator, not to IT staff; category classification, filtering and correction; admin-only transfer; automatic department routing; private case link for visitors |
| `test_frameworks.py` (7) | AcademicStandingAgent runs as a state graph and records its path (`load, delegate, assess, request_more` then `load, delegate, assess, conclude`); AdvisorBriefCrew writes an SBAR brief with provenance; Agent Cards name their framework; with the optional packages installed (CI job "frameworks") the real LangGraph graph compiles and routes and the real CrewAI crew is built with two agents and a sequential process |
| `test_routing_and_permissions.py` (3) | regressions found by running the live system: the verifier may record its evidence-route hypothesis; wellbeing / withdrawal and two-part questions reach the right departments |
| `test_pipeline_rules.py` (2) | Text normalisation and personal-data redaction |

### Changes to the original tests

Tests whose expectations described the old linear pipeline were updated to the new architecture, never weakened:
"direct FAQ uses 0 cycles" became "the FAQ agent answered and no retrieval agent ran"; the replan test now checks the
verifier's request, the new epoch and the supervisor's reconsidered plan; store-level tests moved to the new A2A
operation tests. `test_governance_http_api.py` had a **pre-existing ~2 % flaky failure** (a random hex token could be
all digits and correctly trip the personal-data filter); the token now never contains digits.

## 2. Manual verification performed

| Check | How | Result |
|---|---|---|
| Single-process app | `python run.py`, console API smoke script, chat API | all three early-warning scenarios and UOWD enquiries solved; HTTP A2A 401 for bad credentials |
| Split deployment (4 processes) | broker :8002, Blackboard :8001, Node agent :8010, app :8000 (same commands as `scripts/run_split.py`) | STUDENT-1001/1002 and a two-department enquiry solved; Node.js agent contributed; separate databases confirmed; urgent chat raised a P1 ticket through `safety.alert.urgent` across processes |
| External client | `python scripts/a2a_client_demo.py` | the brief's write/read exchange, plus impersonation, write-rights and domain refusals |
| Console UI | headless Chrome screenshots of problems, problem view (board, criteria, final, timeline), agents, architecture and operations pages at 1400-1500 px | rendered correctly; two layout issues found and fixed (cramped cards beside the list, diagram edge routing) |
| JavaScript | `node --check` on `console.js` and the Node agent | OK |

## 3. Not verified here (please check on your machine)

| Item | Why | What to do |
|---|---|---|
| LangGraph / CrewAI at runtime | the packaging environment cannot install packages | GitHub Actions job "frameworks" installs both and runs the whole suite; locally `pip install -r requirements-frameworks.txt` |
| CrewAI with a real model | needs Ollama or an API key | set `LLM_ENABLED=true` (Ollama) or `CREWAI_LLM` + key, run STUDENT-1001, open the `advisor brief` card |
| Real Ollama model | no Ollama in the packaging environment; the LLM path was verified with a fake model | `ollama pull qwen2.5:3b-instruct`, set `LLM_ENABLED=true`, ask a question, check *Local LLM: Ollama online* in the console rail |
| Windows / PowerShell commands | packaged on Linux | the README commands follow your original Windows instructions; `scripts/run_split.py` uses only portable Python |
| Docker Compose | Docker not available | `docker-compose.a2a.yml` mirrors the verified split topology but was not run |
| Browser interactions | screenshots were static (`?nolive` disables the event stream for capture) | open the console, start STUDENT-1001 and watch cards land live; click a card for the drawer; resolve a conflict |
| Broker outage recovery | implemented (local fallback, reconnect with replay) but not automated | stop the broker during a run and restart it |
| Live website ingestion | needs internet | `scripts/ingest_uowd_pages.py` (unchanged) |

## 4. Known limitations

* The academic early-warning scenario is a **simulation**: synthetic students, illustrative (not official) guidance,
  rule-based scoring. It demonstrates the architecture; an advisor always makes the decision.
* Credentials are derived from one master secret (see ARCHITECTURE.md section 4).
* SQLite instead of PostgreSQL/MongoDB (ARCHITECTURE.md section 7).
* `tasks/cancel` is cooperative for tasks already running (a submitted task is cancelled immediately).
* The in-memory call log in the console's "Blackboard operations" table resets when the server restarts; the
  Blackboard audit log, the task table and the event log are persistent.
* The knowledge base is the project's synthetic/curated FAQ set; some questions (e.g. subject withdrawal plus refund)
  have no verified answer and are correctly handed to staff - the same outcome as the original version.
