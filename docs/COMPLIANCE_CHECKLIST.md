# Requirements compliance checklist

Every requirement and recommendation in *Project idea 2 - Blackboard system on top of A2A*, mapped to the
implementation and to the automated test (or manual check) that verifies it. Status: **Met** = implemented and
verified; **Met (adapted)** = implemented with a documented technical decision.

## Section 1 - Understanding the Blackboard architecture

| Requirement | Implementation | Verified by | Status |
|---|---|---|---|
| Blackboard: shared repository of information, partial solutions, hypotheses and results | `app/blackboard/store.py`, `agent.py`; types observation, hypothesis, knowledge, analysis, solution, request, control | `test_blackboard_operations.py::test_all_six_operations` | Met |
| Knowledge sources: independent components contributing knowledge | `app/agents/*` - each an A2A server with its own card; Node.js agent | `test_pubsub_and_a2a.py::test_agent_cards_publish_scheduling_metadata`, `test_split_deployment.py` | Met |
| Control component decides which knowledge source is activated next from the board state | `app/blackboard/controller.py` (triggers, requests, conflicts, priorities) | `test_academic_early_warning.py::test_student_1001_iterative_hybrid_problem_solving` | Met |
| The brief's example roles (monitoring, risk assessment, knowledge, diagnosis, recommendation), applied to the university: EngagementMonitor, AcademicRisk, AcademicPolicy, AcademicStanding, Intervention agents | `app/agents/academic.py` | same test; console scenario STUDENT-1001 | Met |
| "Each agent reads the existing knowledge and adds its own contribution" | `KnowledgeSource.read/write/revise`; provenance per entry | same test (contributors list) | Met |

## Section 2 - Implementing Blackboard on top of A2A

| Requirement | Implementation | Verified by | Status |
|---|---|---|---|
| Blackboard as an **independent A2A server**, not direct database access | `app/blackboard/standalone.py`; agents only use A2A; the web layer too (`console_api.bb`) | `test_split_deployment.py::test_reference_case_across_processes` (agents host DB has 0 Blackboard rows) | Met |
| Advantage: agents in different frameworks / languages | `agents_node/student_record_agent.mjs` (Node.js) scheduled from its remote Agent Card | `test_split_deployment.py` (asserts its contribution when `node` is installed); manual run in split mode | Met |
| Advantage: the Blackboard controls access to shared knowledge | `acl.py`, authenticated caller, domain scoping, restricted reads | `test_blackboard_operations.py::test_write_rights_domains_and_restricted_reads`, `::test_unauthenticated_and_forged_callers_are_refused` | Met |
| Advantage: validate, version and audit every contribution | pydantic schemas, lineage versions, `bb_audit` | `::test_validation_rejects_malformed_requests`, `test_versioning_concurrency_conflicts.py::test_every_change_is_a_new_version_and_history_is_kept`, `::test_audit_log_records_every_action` | Met |
| Architecture diagram: controller <-> Blackboard via A2A; agents read/write through A2A | controller uses only A2A (`Controller.bb`); console architecture view | code inspection; console screenshots | Met |

## Section 3 - Blackboard operations

| Requirement | Implementation | Verified by | Status |
|---|---|---|---|
| `read_blackboard` | `BlackboardAgent._read_blackboard` (filters type, topic, author, status, epoch, history) | `::test_brief_example_requests_work_verbatim` | Met |
| `write_blackboard` | `_write_blackboard` | same | Met |
| `update_knowledge` | `_update_knowledge` (versions with mandatory optimistic lock; accept/reject/retract) | `test_versioning_concurrency_conflicts.py` | Met |
| `get_hypotheses` | `_get_hypotheses` (with competing-claim groups) | `::test_competing_hypotheses_are_preserved_and_resolved_explicitly` | Met |
| `get_solutions` | `_get_solutions` (with final) | `::test_all_six_operations` | Met |
| `get_problem_status` | `_get_problem_status` (status, epoch, cycles, counts, open requests and conflicts, completion) | same | Met |
| Application-defined operations through A2A messages and structured data | DataPart `{"action": ...}` in `message/send`; schemas published in the Agent Card | `::test_blackboard_agent_card_publishes_operation_schemas` | Met |
| The brief's JSON examples work as written (`STUDENT-1001`, `EngagementMonitorAgent`, ...) | problem ids may be chosen; topic defaults to the knowledge type | `::test_brief_example_requests_work_verbatim`; `scripts/a2a_client_demo.py`; `docs/BLACKBOARD_OPERATIONS.md` | Met |
| "The agents do not communicate directly; they collaborate through the shared workspace" | knowledge flows only via the board (delegation is the separate, explicit A2A leg of section 7) | code inspection | Met |

## Section 4 - Problem-solving process

The brief illustrates the process with a healthcare case; this project applies the same steps to a university problem
(academic early warning). Each step below is the brief's step with the university equivalent.

| Requirement | Implementation | Verified by | Status |
|---|---|---|---|
| Step 1: Monitoring writes observations - here attendance 58%, average mark 44, 2 missing assessments | `EngagementMonitorAgent.activate`, `services/engagement.py` | `test_student_1001...` asserts the exact values | Met |
| Step 2: Risk agent adds a hypothesis - here "Possible academic risk / Further review by an academic advisor required" | `AcademicRiskAgent` | asserts the exact statements | Met |
| Step 3: Knowledge agent adds guidance and contributing factors - here academic-progress guidance | `AcademicPolicyAgent` (retrieval + criteria) | `policy_knowledge` present in completion criteria | Met |
| Step 4: Assessment - here "Student at risk of not meeting academic progress requirements / Requires academic advisor review" | `AcademicStandingAgent` | asserts both statements | Met |
| Step 5: Recommendation - here "Refer to the student's academic advisor" with a study plan and follow-up | `InterventionAgent` | asserts the action | Met |
| Step 6: Controller checks sufficiency and completes | domain criteria, `control/sufficiency`, `control/completion`, acceptance of the recommendation | asserts all criteria met, recommendation accepted by `controller` | Met |
| Agents not executed in a predefined sequence | trigger/priority scheduling, event-driven activation, request routing | timeline shows the Standing agent woken by an event, outside the trigger order | Met |
| The assessing agent identifies insufficient information and requests further observations; monitoring contributes; the agent reconsiders | request `engagement_update` -> EngagementMonitorAgent `fulfil` -> epoch 2 -> AcademicStandingAgent v2 | asserts request fulfilled, epoch 2, assessment version 2 | Met |

## Section 5 - Implementation with A2A

| Requirement | Implementation | Verified by | Status |
|---|---|---|---|
| Independent AI agents (Python + CrewAI or LangGraph suggested) | Python knowledge sources; **AcademicStandingAgent's reasoning is a LangGraph state graph** (`academic.py`, `frameworks/graph.py`); **AdvisorBriefCrew is a CrewAI crew** of two agents (`frameworks/crew.py`); a Node.js agent; optional local LLM (Ollama) | `test_frameworks.py` (real libraries checked in the CI job that installs them) | Met |
| Agent communication: A2A protocol | JSON-RPC `message/send` (blocking / non-blocking), `tasks/get`, `tasks/cancel`, Agent Cards with security schemes | `test_pubsub_and_a2a.py::test_non_blocking_task_lifecycle_and_events`, `::test_cancel_and_protocol_errors` | Met |
| Blackboard server: A2A-compatible Python server | `app/blackboard/standalone.py` | `test_split_deployment.py` | Met |
| Shared knowledge storage: PostgreSQL or MongoDB | SQLite (WAL, `BEGIN IMMEDIATE`), separate DB per service in split mode | concurrency tests | Met (adapted) - see ARCHITECTURE.md section 7 for the decision and migration path |
| "Other agents use standard A2A communication to send requests to it" | every agent, the controller, the web layer and the external demo client | `scripts/a2a_client_demo.py`; HTTP tests | Met |

## Section 6 - Blackboard vs Pub/Sub vs A2A

| Requirement | Implementation | Verified by | Status |
|---|---|---|---|
| Three mechanisms with the characteristics in the comparison table | `app/a2a`, `app/pubsub`, `app/blackboard` - separate modules, separate stores, separate services in split mode | `test_split_deployment.py` (three separate databases); ARCHITECTURE.md section 2; console architecture page | Met |

## Section 7 - Hybrid architecture

| Requirement | Implementation | Verified by | Status |
|---|---|---|---|
| A2A for direct communication and task delegation | controller activations; supervisor -> departments; AcademicStanding -> AcademicPolicy | `test_new_routing_live.py::test_parallel_supervisor_agents_blackboard_provenance`; `test_student_1001...` (delegation tasks) | Met |
| Pub/Sub for event notifications | broker + `bb.*`, `a2a.task.*`, domain events | `test_pubsub_and_a2a.py::test_blackboard_publishes_change_notifications` | Met |
| Blackboard for shared knowledge and collaborative reasoning | Blackboard server | all | Met |
| Flow 1: Monitoring detects an abnormal event (early alert) and publishes it | `academic.engagement.alert` | `test_student_1001...` (event in log) | Met |
| Flow 2: the assessing agent (AcademicStanding) receives the event and reads the Blackboard | `AcademicStandingAgent.subscribes` -> self A2A task | asserts first assessment `context.via == "pubsub"` with event sequence | Met |
| Flow 3-4: it delegates analysis to the knowledge agent (AcademicPolicy) via A2A; findings returned | `delegate("AcademicPolicyAgent", {"action": "analyze"})` | asserts delegation tasks `AcademicStandingAgent -> AcademicPolicyAgent: analyze` | Met |
| Flow 5: it writes combined findings | `standing_assessment` with `delegated_to`, `derived_from` | console drawer / test snapshot | Met |
| Flow 6: Controller determines whether further analysis is needed | sufficiency check + request routing + epochs | asserts `fulfil_requests` and `new_epoch` agenda decisions | Met |
| Flow 7: Recommendation agent prepares the final result | `InterventionAgent` | asserts accepted intervention | Met |
| Hybrid diagram: Agent A publishes; broker and Blackboard; agents B, C, D collaborate; controller coordinates | same, across processes in split mode | `test_split_deployment.py` (Pub/Sub event crossing processes) | Met |

## Section 8 - Engineering considerations

| Requirement | Implementation | Verified by | Status |
|---|---|---|---|
| Version control: prevent agents overwriting each other's findings | versions per lineage, author-only revision, competing entries | `test_versioning_concurrency_conflicts.py::test_every_change_is_a_new_version...`, `test_blackboard_operations.py::test_only_authors_revise_and_only_arbiters_judge` | Met |
| Concurrency control: transactions or optimistic locking | both; mandatory `expected_version`; activation claims | `::test_stale_writer_gets_a_version_conflict`, `::test_concurrent_updates_exactly_one_wins`, `::test_concurrent_writes_are_all_preserved`, `::test_activation_claim_is_mutually_exclusive` | Met |
| Knowledge provenance: which agent contributed each finding | authenticated `source_agent`, context, `derived_from`, audit | `test_blackboard_operations.py::test_provenance_cannot_be_self_declared` | Met |
| Conflict resolution: competing hypotheses without silent overwriting | claims, `bb_conflicts`, arbiters, convergence, human resolution | `::test_competing_hypotheses_are_preserved_and_resolved_explicitly`, `::test_conflict_converges_when_an_agent_reconsiders`, `test_student_1002...` | Met |
| Event notifications when relevant entries change | `bb.*` events after commit; controller and agents subscribe | `test_pubsub_and_a2a.py::test_blackboard_publishes_change_notifications` | Met |
| Access control: agents only access authorised information | `acl.py`; 401 on HTTP without credentials | `test_blackboard_operations.py` (4 tests), `test_api_904_security.py::test_internal_a2a_endpoint_rejects_unsigned_calls` | Met |
| "Preserve competing hypotheses rather than treating every new contribution as the correct answer" | nothing is overwritten; resolution is explicit and audited | as above | Met |

## Additional requirements from the upgrade request

| Requirement | Where | Status |
|---|---|---|
| Iterative collaboration, revisiting findings, revising hypotheses | requests, epochs, `revise()` | Met |
| Task tracking and status management | `a2a_tasks`, task lifecycle events, console tasks tab | Met |
| Publish/Subscribe integration where appropriate | broker, observers, event-driven agents, live console | Met |
| Professional frontend visualising the architecture | `/console.html` (see README) | Met |
| Logging and debugging | Python logging (`LOG_LEVEL`), audit log, task log, event log, console | Met |
| Meaningful tests for critical components | 75 tests (see TESTING.md) | Met |
| Graceful handling when external services are missing | Ollama optional; remote agents optional; broker outage tolerated | Met |
| `.env.example`, no secrets committed | `.env.example`, `scripts/init_demo_env.py` | Met |
| Existing functionality preserved | see GAP_ANALYSIS.md "What was preserved" and the updated original tests | Met |
