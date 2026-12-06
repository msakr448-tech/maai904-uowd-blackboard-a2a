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

## A. Academic early warning (`academic`, `app/agents/academic.py`)

Spots students who may not be progressing and recommends an intervention for their academic advisor. It applies the
brief's iterative pattern to the university. All student data is synthetic and the guidance is illustrative, not
official policy; the output is always a recommendation for an advisor, never an automated decision.

| Agent | Role (brief's pattern) | Activated by | Reads | Writes | Tools / logic | Interactions |
|---|---|---|---|---|---|---|
| **EngagementMonitorAgent** | monitoring: observes and writes observations | trigger: `student_context` present, `engagement` absent (once). Request: provides `engagement_update` | `student_context` | observation `engagement` (attendance_pct, avg_mark, missing_assessments, lms_logins_week, absence_reason), observation `engagement_update` | simulated learning-analytics feed (`app/services/engagement.py`), early-alert thresholds | **publishes `academic.engagement.alert`** on Pub/Sub when a threshold is crossed |
| **AcademicRiskAgent** | risk assessment: preliminary hypothesis | trigger: `engagement` present, `risk_hypothesis` absent this epoch (re-runs each epoch) | engagement, engagement_update, student | hypothesis `risk_hypothesis` with claim `academic.at_risk` = raised / not raised | combined early-warning score (attendance, marks, missing work, LMS activity), support-concern keywords | reconsiders (v2) when the next checkpoint arrives |
| **AcademicPolicyAgent** | knowledge: relevant guidance and contributing factors | trigger: `risk_hypothesis` present, `policy_knowledge` absent this epoch. A2A skill `analyze` | snapshots, hypothesis, student record | knowledge `policy_knowledge` (guidance items, matched criteria, contributing factors) | TF-IDF retrieval over curated guidance (`data/curated/academic_policies.yaml`) + criteria evaluation | serves **direct A2A `analyze` requests** from AcademicStandingAgent |
| **AcademicStandingAgent** (LangGraph) | assessment: develops the assessment, asks for more information, reconsiders | **Pub/Sub `academic.engagement.alert`** (hybrid flow) or trigger: engagement + risk_hypothesis + policy_knowledge present | everything above | analysis `standing_assessment` (`sufficient`, headline, statements, findings), hypothesis `standing_hypothesis` (claim), **request `engagement_update`** | **LangGraph state graph** `load -> delegate -> assess -> request_more / conclude` (built-in runner when LangGraph is absent); optional LLM narrative | **delegates to AcademicPolicyAgent over A2A**, then writes the combined findings; revises its entries (v2) after new observations |
| **InterventionAgent** | recommendation: proposes a response for advisor review | trigger: sufficient `standing_assessment`, no open requests; stall handler of the domain | standing_assessment | solution `intervention` (headline, actions, urgency, escalate_to_advisor) | intervention rules (advisor referral, study plan, Student Services referral when the student raised a concern) | accepted by the controller when the problem is complete |
| **AdvisorBriefCrew** (CrewAI) | briefing for the advisor who acts on the intervention | trigger: `intervention` and `standing_assessment` present, `advisor_brief` absent this epoch | all findings | analysis `advisor_brief` (SBAR text, framework, model, flagged numbers) | CrewAI crew, sequential: *student-success analyst* -> *advisor briefing writer*; LLM via LiteLLM (Ollama / Groq / Gemini); deterministic SBAR fallback | `app/agents/frameworks/crew.py` |
| **StudentRecordAgent** (Node.js) | demonstrates "agents implemented in different languages" | trigger: `student_context` present, `student_record` absent (scheduled over HTTP from its remote Agent Card) | student_context | knowledge `student_record` (cumulative GPA, credits, previous terms, flags) | Node.js lookup over a synthetic student-records extract (`agents_node/student_record_agent.mjs`) | optional: runs when started and listed in `A2A_REMOTE_AGENTS`; the academic agents use the record when present |
| **Controller** | Blackboard controller: "checks whether sufficient knowledge has been accumulated" | - | everything | control `agenda`, `sufficiency`, `completion`; accepts the final intervention | `domains.ACADEMIC` completion criteria | see [WORKFLOW.md](WORKFLOW.md) |

## B. UOWD SmartAssist (`inquiry`, `app/agents/inquiry.py` and friends)

| Agent | Role mapping | Activated by | Writes | Tools / logic | Interactions |
|---|---|---|---|---|---|
| **context_agent** | monitoring | trigger: `user_message` present (once) | observation `context` (audience, language, standalone question, follow-up resolution) | regex follow-up detection; optional LLM rewrite | reads the restricted `user_message` |
| **safety_agent** | monitoring | trigger: `user_message` present (once) | analysis `safety` (injection, PII redaction, restricted decision, risk rules), observation `urgent` | OWASP-style injection rules, redaction, reviewed risk rules | **publishes `safety.alert.urgent`** |
| **faq_agent** | knowledge | trigger: context + safety (once) | knowledge `faq_match` | exact match on verified, current, audience-approved FAQs | a match makes retrieval unnecessary (department agents' trigger requires `faq_match` absent) |
| **intent_router_agent** | hypothesis | trigger: context + safety, `dept_route` absent | hypotheses `dept_candidate` (competing, all kept), `dept_route` (mode single / multi / handoff / risk / urgent / blocked, claim `route.primary_department`), `handoff_intent`, `smalltalk` | retrieval-vote router, keyword intents, special intents, optional LLM tie-break | its mode decides which agents become eligible |
| **risk_review_agent** | risk assessment | trigger: `safety.risk.requires_human == true` | analysis `independent_risk_review` | reviewed deterministic rules | also callable by A2A (`review`) |
| **supervisor_agent** | planner | trigger: `dept_route.mode == multi` (each epoch) | control `supervisor_plan`, analysis `supervisor_join` | clause split + optional schema-validated LLM span planning | **delegates two research tasks over direct A2A in parallel**; in a later epoch re-delegates only tasks that lacked verified evidence |
| **&lt;department&gt;_department_agent** (18) | knowledge source | trigger: department in `dept_route`, mode single (each epoch); A2A skills `lookup`, `research` | knowledge `evidence` / `task_<id>_result` (with an answer claim) | hybrid BM25 + TF-IDF (+ optional dense) retrieval, optional LLM relevance check | revise their evidence in later epochs with the query variant |
| **website_knowledge_agent** | knowledge | trigger: mode single (each epoch) | knowledge `web_evidence` | retrieval over captured public pages (only if `scripts/ingest_uowd_pages.py` was run) | also a delegation target |
| **link_agent** | knowledge | trigger: `dept_route` present (each epoch) | knowledge `links` | links dataset search | - |
| **ticket_status_agent** | knowledge | trigger: special intent `ticket_status` | knowledge `ticket_status` | department case queues | reads restricted `user_message` for the user id |
| **query_rewriter_agent** | observation | **request only**: provides `query_variant` | observation `query_variant`, widened `dept_route` | optional LLM rewrite, synonym expansion | answers the verifier's request -> new epoch |
| **composer_agent** | assessment / drafting | trigger: route + evidence/faq/smalltalk/supervisor_join, `answer_draft` absent this epoch; request: provides `answer_draft` | solution `answer_draft` (revised per epoch) | grounded drafting: direct FAQ, multi-task merge, single-department RAG (optional LLM, temperature 0, JSON) with extractive fallback | after a verifier rejection it stays extractive for the rest of the problem |
| **verifier_agent** | analysis + **arbiter** | trigger: `answer_draft` present, `grounding` absent this epoch; arbiter for `route.*` and `answer:*` conflicts | analysis `grounding`, hypothesis `evidence_route`, **requests** `query_variant` / `answer_draft`; accepts/rejects entries | citation, audience, freshness, contact and textual-support checks | rejects unsupported LLM drafts (kept on the board), escalates conflicting official answers to staff, accepts the evidence-backed route hypothesis |
| **escalation_agent** | recommendation | trigger: grounding or handoff_intent, no open requests (each epoch); **Pub/Sub `safety.alert.urgent`**; stall handler | solution `final`, solution `urgent_ticket` | decision policy (answer, direct FAQ, merged answer, live hand-off, risk hand-off, conflict hand-off, ticket raise, referral, refusal) | raises tickets through the case service; publishes `gap.detected` |

## C. ID card and certificate verification (`identity`, `document`; `app/agents/vision.py`, `workflows.py`)

| Agent | Role | Activated by | Writes | Tools / logic |
|---|---|---|---|---|
| **ocr_agent** | observation | `id_card_image` or `document_image` on the board | `id_card_ocr` / `document_ocr` (number, name, QR, signature check) | Tesseract OCR, OpenCV QR, HMAC signature check |
| **registry_records_agent** | assessment | `document_ocr` present | `registry_match` (record found, signature valid, name / award similarity) | lookup in the Registry's signed issued-documents records |
| **forensics_agent** | assessment | `document_image` present | `forensics` (document type, tamper probability, signals) | random-forest classifier on image-forensics features (`scripts/train_doc_models.py`), rule-based fallback |
| **vlm_agent** | assessment | `document_image` present | `vlm_opinion` | optional local vision-language model (Ollama); reports "not installed" otherwise |
| **document_verification_agent** | solution | `forensics` and `registry_match` present | `final` (VALID / SUSPICIOUS / INVALID, evidence) and a Registry review case when not VALID | decision rules: the Registry signature is authoritative, forensics is advisory |
| **liveness_agent** | assessment | `live_frames` present | `liveness` | head-turn challenge, motion and single-face checks (needs face models) |
| **face_match_agent** | assessment | `liveness` present | `face_match` | SFace embeddings (or fallback) live vs card vs registry photo |
| **id_verification_agent** | solution | `liveness` or `face_match` present | `final` (verified or not, reasons) | combines card, liveness and face match |

Details, results and limits: [VERIFICATION.md](VERIFICATION.md).

### Verification centre: employer graduation verification (`graduation`, `app/agents/graduation.py`)

| Agent | Role | Activated by | Writes | Tools / logic |
|---|---|---|---|---|
| **consent_agent** | assessment | `verification_request` present, `consent_status` absent this epoch; also `provides` `consent_status`, so a request re-runs it | `consent_status` (pending / granted / declined / expired, scope, valid until) | reads the graduate's decision (`graduate_consent`) and the consent deadline from the board |
| **graduation_records_agent** | assessment | `consent_status.state` = granted, `graduation_record` absent this epoch | `graduation_record` (restricted: found, name / award / year match, record valid) | Registry issued-degree records; it never runs before consent |
| **graduation_reply_agent** | solution | `consent_status` present, `final` absent this epoch | `final` (awaiting consent, declined, expired, confirmed with award and date only, or not confirmed with nothing disclosed) | minimal-disclosure rules; a "not confirmed" reply raises a Registry review case |

The graduate's decision is written by the `verification_gateway` principal, which then asks for `consent_status`
again; the fulfilled request opens a new epoch, exactly like the academic early-warning iteration.

## D. Infrastructure and observers

| Agent | What it does |
|---|---|
| **blackboard** | the Blackboard server itself (`BlackboardAgent`); 14 operations; see [BLACKBOARD_OPERATIONS.md](BLACKBOARD_OPERATIONS.md) |
| **knowledge_gap_agent** | Pub/Sub subscriber to `gap.detected`: stores a redacted gap for the department's review |
| **telemetry_agent** | Pub/Sub subscriber to `*`: per-topic counters for observability |
| **notification_agent** | (archived features only) e-mail notifications on ticket events |

## E. Principals that are not knowledge sources

| Principal | Used by | Rights |
|---|---|---|
| `controller` | the Blackboard Controller | all domains, control entries, arbiter, problem status |
| `gateway_agent` | SmartAssist chat intake and the Verification page | create inquiry, identity and document problems; write the (restricted) user message and uploaded images |
| `academic_gateway` | early-warning intake | create academic problems, write the student context |
| `console` | Blackboard console / operations playground | read everything, create problems, post requests and observations |
| `human_reviewer` | console conflict resolution | arbiter, may version any entry |

## F. Adding an agent

1. Subclass `KnowledgeSource`, set `name`, `domains`, `trigger` (or `provides` / `subscribes`), `skills`, and implement
   `activate()` (and `fulfil()` / `arbitrate()` / `on_event()` if needed).
2. Give it an access policy in `app/blackboard/acl.py`.
3. Register it in `app/agents/registry.py` - or run it anywhere (any language) and list it in `A2A_REMOTE_AGENTS`.
The controller needs no change: it schedules from the Agent Card.
