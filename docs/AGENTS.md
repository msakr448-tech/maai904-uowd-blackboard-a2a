# Agents

Every agent is an independent A2A server (`A2AAgent`) with its own Agent Card at
`/a2a/<name>/.well-known/agent-card.json`. Knowledge sources (`app/agents/base.py: KnowledgeSource`) publish their
scheduling metadata in the card under `x-blackboard`:

* `trigger` - when the controller may activate it opportunistically (`requires`, `absent`, `any_of`, `contains`,
  `not_contains`, `no_open_requests`, `epoch_scoped`, `priority`);
* `provides` - topics it can contribute when another agent *requests* them;
* `subscribes` - Pub/Sub topics that wake it directly (event-driven activation);
* `arbiter_for` - conflict claim keys it can arbitrate;
* `access` - its Blackboard access policy (from `app/blackboard/acl.py`).

Agents never touch the database. Each reads and writes the Blackboard through A2A with its own credential, so every
contribution carries authenticated provenance. Helper methods: `read`, `latest`, `write`, `revise` (new version of its
own entry with optimistic locking and retry), `request` (ask the society for more knowledge), `set_status` (arbiters),
`claim`, `publish` (Pub/Sub), `delegate` (direct A2A).

The console's **Agents** page shows all of this live, including each agent's state, task count and last activity.

---

## A. Reference scenario of the brief (`cardio`, `app/agents/cardio.py`)

All patient data is synthetic; every output is decision support for a qualified clinician.

| Agent | Role in the brief | Activated by | Reads | Writes | Tools / logic | Interactions |
|---|---|---|---|---|---|---|
| **MonitoringAgent** | Monitoring agent: "reads wearable sensor data and writes observations" | trigger: `patient_context` present, `vitals` absent (once). Request: provides `vitals_repeat` | `patient_context` | observation `vitals` (heart_rate, blood_pressure, ecg_status, spo2, activity...), observation `vitals_repeat` | simulated wearable feed (`app/services/sensors.py`), abnormality thresholds | **publishes `cardio.vitals.abnormal`** on Pub/Sub when a threshold is crossed |
| **RiskAssessmentAgent** | Risk assessment agent: "adds a preliminary risk assessment" | trigger: `vitals` present, `risk_hypothesis` absent this epoch (re-runs each epoch) | vitals, vitals_repeat, patient | hypothesis `risk_hypothesis` with claim `cardio.cardiovascular_risk` = raised / not raised | partial NEWS2 (HR, systolic BP, SpO2), ACC/AHA BP category, ECG flag, red-flag symptoms | reconsiders (v2) when a repeat reading arrives |
| **MedicalKnowledgeAgent** | Medical knowledge agent: "relevant clinical guidelines, potential contributing factors" | trigger: `risk_hypothesis` present, `clinical_knowledge` absent this epoch. A2A skill `analyze` | readings, hypothesis, patient history | knowledge `clinical_knowledge` (guidance items, matched criteria, contributing factors) | TF-IDF retrieval over curated guideline summaries (`data/curated/cardio_guidelines.yaml`) + criteria evaluation | serves **direct A2A `analyze` requests** from DiagnosisAgent |
| **DiagnosisAgent** (LangGraph) | Diagnosis agent: "develops a diagnostic assessment"; can "request further observations" and "reconsider its hypothesis" | **Pub/Sub `cardio.vitals.abnormal`** (hybrid flow, section 7) or trigger: vitals + risk_hypothesis + clinical_knowledge present | everything above | analysis `diagnostic_assessment` (`sufficient`, headline, statements, findings), hypothesis `diagnostic_hypothesis` (claim), **request `vitals_repeat`** | **LangGraph state graph** `load -> delegate -> assess -> request_more / conclude` (built-in runner when LangGraph is absent); optional LLM narrative |  **delegates to MedicalKnowledgeAgent over A2A**, then writes the combined findings; revises its entries (v2) after new observations |
| **RecommendationAgent** | Recommendation agent: "proposes an appropriate response for clinician review" | trigger: sufficient `diagnostic_assessment`, no open requests; stall handler of the domain | diagnostic_assessment | solution `recommendation` (headline, actions, urgency, escalate_to_clinician) | escalation policy rules | its recommendation is accepted by the controller when the problem is complete |
| **ClinicalBriefCrew** (CrewAI) | handover for the clinician who reviews the recommendation | trigger: `recommendation` and `diagnostic_assessment` present, `clinician_brief` absent this epoch | all findings | analysis `clinician_brief` (SBAR text, framework, model, flagged numbers) | CrewAI crew, sequential: *clinical data analyst* -> *clinical handover writer*; LLM via LiteLLM (Ollama / Groq / Gemini); deterministic SBAR fallback | `app/agents/frameworks/crew.py` |
| **PatientHistoryAgent** (Node.js) | demonstrates "agents implemented in different languages" | trigger: `patient_context` present, `patient_history` absent (scheduled over HTTP from its remote Agent Card) | patient_context | knowledge `patient_history` (conditions, medications, prior ECG) | Node.js lookup over a synthetic record (`agents_node/patient_history_agent.mjs`) | optional: runs when started and listed in `A2A_REMOTE_AGENTS`; the cardio agents use its history when present |
| **Controller** | Blackboard controller: "checks whether sufficient knowledge has been accumulated" | - | everything | control `agenda`, `sufficiency`, `completion`; accepts the final recommendation | `domains.CARDIO` completion criteria | see [WORKFLOW.md](WORKFLOW.md) |

## B. UOWD SmartAssist (`inquiry`, `app/agents/inquiry.py` and friends)

| Agent | Role mapping | Activated by | Writes | Tools / logic | Interactions |
|---|---|---|---|---|---|
| **context_agent** | monitoring | trigger: `user_message` present (once) | observation `context` (audience, language, standalone question, follow-up resolution) | regex follow-up detection; optional LLM rewrite | reads the restricted `user_message` |
| **safety_agent** | monitoring | trigger: `user_message` present (once) | analysis `safety` (injection, PII redaction, restricted decision, risk rules), observation `urgent` | OWASP-style injection rules, redaction, reviewed risk rules | **publishes `safety.alert.urgent`** |
| **faq_agent** | knowledge | trigger: context + safety (once) | knowledge `faq_match` | exact match on verified, current, audience-approved FAQs | a match makes retrieval unnecessary (department agents' trigger requires `faq_match` absent) |
| **intent_router_agent** | hypothesis | trigger: context + safety, `dept_route` absent | hypotheses `dept_candidate` (competing, all kept), `dept_route` (mode single / multi / handoff / risk / urgent / blocked, claim `route.primary_department`), `handoff_intent`, `smalltalk` | retrieval-vote router, keyword intents, special intents, optional LLM tie-break | its mode decides which agents become eligible |
| **risk_review_agent** | risk assessment | trigger: `safety.risk.requires_human == true` | analysis `independent_risk_review` | reviewed deterministic rules | also callable by A2A (`review`) |
| **supervisor_agent** | diagnosis / planner | trigger: `dept_route.mode == multi` (each epoch) | control `supervisor_plan`, analysis `supervisor_join` | clause split + optional schema-validated LLM span planning | **delegates two research tasks over direct A2A in parallel**; in a later epoch re-delegates only tasks that lacked verified evidence |
| **&lt;department&gt;_department_agent** (18) | medical-knowledge equivalent | trigger: department in `dept_route`, mode single (each epoch); A2A skills `lookup`, `research` | knowledge `evidence` / `task_<id>_result` (with an answer claim) | hybrid BM25 + TF-IDF (+ optional dense) retrieval, optional LLM relevance check | revise their evidence in later epochs with the query variant |
| **website_knowledge_agent** | knowledge | trigger: mode single (each epoch) | knowledge `web_evidence` | retrieval over captured public pages (only if `scripts/ingest_uowd_pages.py` was run) | also a delegation target |
| **link_agent** | knowledge | trigger: `dept_route` present (each epoch) | knowledge `links` | links dataset search | - |
| **ticket_status_agent** | knowledge | trigger: special intent `ticket_status` | knowledge `ticket_status` | department case queues | reads restricted `user_message` for the user id |
| **query_rewriter_agent** | observation | **request only**: provides `query_variant` | observation `query_variant`, widened `dept_route` | optional LLM rewrite, synonym expansion | answers the verifier's request -> new epoch |
| **composer_agent** | diagnosis | trigger: route + evidence/faq/smalltalk/supervisor_join, `answer_draft` absent this epoch; request: provides `answer_draft` | solution `answer_draft` (revised per epoch) | grounded drafting: direct FAQ, multi-task merge, single-department RAG (optional LLM, temperature 0, JSON) with extractive fallback | after a verifier rejection it stays extractive for the rest of the problem |
| **verifier_agent** | analysis + **arbiter** | trigger: `answer_draft` present, `grounding` absent this epoch; arbiter for `route.*` and `answer:*` conflicts | analysis `grounding`, hypothesis `evidence_route`, **requests** `query_variant` / `answer_draft`; accepts/rejects entries | citation, audience, freshness, contact and textual-support checks | rejects unsupported LLM drafts (kept on the board), escalates conflicting official answers to staff, accepts the evidence-backed route hypothesis |
| **escalation_agent** | recommendation | trigger: grounding or handoff_intent, no open requests (each epoch); **Pub/Sub `safety.alert.urgent`**; stall handler | solution `final`, solution `urgent_ticket` | decision policy (answer, direct FAQ, merged answer, live hand-off, risk hand-off, conflict hand-off, ticket raise, referral, refusal) | raises tickets through the case service; publishes `gap.detected` |

## C. Infrastructure and observers

| Agent | What it does |
|---|---|
| **blackboard** | the Blackboard server itself (`BlackboardAgent`); 14 operations; see [BLACKBOARD_OPERATIONS.md](BLACKBOARD_OPERATIONS.md) |
| **knowledge_gap_agent** | Pub/Sub subscriber to `gap.detected`: stores a redacted gap for the department's review |
| **telemetry_agent** | Pub/Sub subscriber to `*`: per-topic counters for observability |
| **notification_agent** | (archived features only) e-mail notifications on ticket events |

## D. Principals that are not knowledge sources

| Principal | Used by | Rights |
|---|---|---|
| `controller` | the Blackboard Controller | all domains, control entries, arbiter, problem status |
| `gateway_agent` | SmartAssist chat intake | create inquiry problems, write the (restricted) user message |
| `cardio_gateway` | reference-scenario intake | create cardio problems, write the patient context |
| `console` | Blackboard console / operations playground | read everything, create problems, post requests and observations |
| `human_reviewer` | console conflict resolution | arbiter, may version any entry |

## E. Adding an agent

1. Subclass `KnowledgeSource`, set `name`, `domains`, `trigger` (or `provides` / `subscribes`), `skills`, and implement
   `activate()` (and `fulfil()` / `arbitrate()` / `on_event()` if needed).
2. Give it an access policy in `app/blackboard/acl.py`.
3. Register it in `app/agents/registry.py` - or run it anywhere (any language) and list it in `A2A_REMOTE_AGENTS`.
The controller needs no change: it schedules from the Agent Card.
