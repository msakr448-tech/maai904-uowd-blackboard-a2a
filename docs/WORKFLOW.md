# Problem-solving workflow

## 1. Life of a problem

1. **Intake.** A gateway principal creates the problem on the Blackboard (`create_problem`) and posts the first
   observation: the user's message (`gateway_agent`, restricted) or the student context (`academic_gateway`).
2. **Control loop.** The controller runs cycles until the domain's completion criteria are met (below).
3. **Completion.** The controller accepts the final solution, writes `control/completion` and sets the problem status
   (`solved`, `needs_human`, `needs_input`, `escalated`, `partial` or `unresolved`).
4. **Later iterations.** Anyone with rights (e.g. an operator in the console) may post a new request; the controller
   runs again from the current state, and epoch-scoped agents reconsider.

## 2. One control cycle

```mermaid
flowchart TD
    S([cycle starts: woken by a bb.* or a2a.task.* event, or after a dispatch]) --> R[read Blackboard state via A2A get_snapshot]
    R --> E{fulfilled request\nsince last epoch?}
    E -- yes --> N[open a new epoch\nwrite control/agenda 'new_epoch'] --> S
    E -- no --> Q{open request?}
    Q -- yes --> P[route to an agent whose card provides the need\nunanswerable requests are cancelled with a reason]
    Q -- no --> C{open conflict with\nan arbiter available?}
    C -- yes --> A[activate the arbiter for that conflict]
    C -- no --> T{agents whose trigger\nmatches the board?}
    T -- yes --> B[take the lowest priority value; equal priorities in parallel]
    P --> D[dispatch as non-blocking A2A tasks\nwrite control/agenda with the reasons]
    A --> D
    B --> D
    D --> W[wait for a2a.task completion events\npoll tasks/get as fallback, cancel on timeout] --> S
    T -- no --> QU[quiesce: drain Pub/Sub, wait for in-flight\nevent-driven activations]
    QU -- board changed --> S
    QU -- quiet --> SU{completion criteria met?\nwrite control/sufficiency}
    SU -- yes --> F([accept final solution, write control/completion, set status])
    SU -- no, stall handler unused --> H[activate the domain's stall handler] --> D
    SU -- no --> U([finish unresolved])
```

Every decision is recorded on the Blackboard, so the iteration timeline in the console is reconstructed from the
board itself, not from logs.

## 3. Four ways an agent is activated

| Route | Example | Mechanism |
|---|---|---|
| Opportunistic trigger | AcademicRiskAgent once `engagement` exists | controller -> agent, A2A task |
| Request for more information | EngagementMonitorAgent fulfils AcademicStandingAgent's `engagement_update` request | Blackboard request entry -> controller routes to a `provides` agent -> A2A task |
| Conflict arbitration | verifier_agent resolves a `route.primary_department` conflict | controller -> arbiter, A2A task |
| Event | AcademicStandingAgent on `academic.engagement.alert`; escalation_agent on `safety.alert.urgent` | Pub/Sub delivery -> the agent submits an A2A task to itself (tracked like any task) |

Routes 1 and 4 can race for the same unit of work; the activation claim (`claim_activation`) guarantees it runs
once. The console shows the losing attempt as "claim held".

## 4. Iteration (epochs)

An *epoch* is one pass of reasoning with a given body of knowledge. Agents whose triggers are `epoch_scoped` may run
once per epoch; `absent` conditions are evaluated within the current epoch. When an agent posts a `request` and a
provider fulfils it, the Blackboard marks the request `fulfilled` and the controller opens the next epoch. Agents
then **reconsider**: `revise()` creates version *n+1* of their own entry (unchanged conclusions are not re-versioned).
`BB_MAX_EPOCHS` (default 3) bounds the loop; requests that no agent can provide are cancelled with a reason.

## 5. Completion criteria

`app/blackboard/domains.py`. Checked after every quiet cycle and written to `control/sufficiency`.

| `academic` | `inquiry` |
|---|---|
| engagement observations present | request context established |
| risk hypothesis proposed | safety and risk screening completed |
| academic guidance contributed | a final solution or human hand-off decision exists |
| standing assessment developed | |
| the assessment says the information is **sufficient** | |
| intervention proposed | |
| no unanswered requests | no unanswered requests |
| conflicts resolved / converged (or escalated in the final intervention) | conflicts resolved (or escalated in the final hand-off) |

Stall handlers: `InterventionAgent` (academic) and `escalation_agent` (inquiry) - both produce a safe outcome that
hands the case to a human.

## 6. Walkthrough: STUDENT-1001 (academic early warning)

Order of contributions captured from a real run (single-process mode, no LLM).

| Cycle / epoch | What happened | Mechanism |
|---|---|---|
| c1, e1 | Controller activates **EngagementMonitorAgent** (trigger: student_context). It writes `engagement`: attendance 58%, average mark 44, 2 missing assessments, 1 LMS login, and publishes `academic.engagement.alert`. | A2A task, Pub/Sub |
| c2, e1 | **AcademicRiskAgent** adds hypothesis "Possible academic risk / Further review by an academic advisor required" (risk high, early-warning score 8). | trigger |
| (event) | **AcademicStandingAgent wakes up from the event**, delegates `analyze` to **AcademicPolicyAgent**, writes a *provisional* assessment and hypothesis, and **requests `engagement_update`**: one weekly snapshot is not sufficient. | Pub/Sub -> A2A delegation -> Blackboard request |
| c3, e1 | **AcademicPolicyAgent** contributes guidance (attendance expectations, combined early-warning score, satisfactory progress, online engagement, missing assessments, confirming an early alert). | trigger |
| c4, e1 | Controller routes the open request to **EngagementMonitorAgent** (`provides: engagement_update`): week 7 checkpoint - attendance 55%, mark 42, 3 missing, no LMS logins; the student told the tutor they feel overwhelmed and are thinking of withdrawing. Request -> fulfilled. | request routing |
| c5, e2 | Controller **opens epoch 2** - new knowledge fulfilled AcademicStandingAgent's request. | iteration |
| c6-c8, e2 | Risk (v2), Policy (v2) and **Standing reconsider (v2: "Student at risk of not meeting academic progress requirements / Requires academic advisor review")**. | triggers, versioning |
| c9, e2 | **InterventionAgent**: refer to the academic advisor, agree a study plan, explain options for the missing work, warm referral to Student Services because of the concern raised; contact within 48 hours. | trigger |
| c10, e2 | **AdvisorBriefCrew** (CrewAI) writes the SBAR brief for the advisor. | trigger |
| end | Controller: all criteria met -> accepts the intervention, writes `completion`, status **solved**. | sufficiency |

STUDENT-1002 shows **competing hypotheses**: the risk agent says *at risk* (attendance 62%), the standing agent says
the absence was an *approved internship week* (*not at risk*). Both stay on the board as an open conflict; after the
next checkpoint (attendance 92%) the risk agent reconsiders and the conflict **converges** - nothing was overwritten.

## 7. Walkthrough: a UOWD enquiry with iteration

*"How can I file an appeal about Martian meteorites and receive a tuition refund in moon coins?"* (student)

1. context_agent, safety_agent (cycle 1, in parallel) -> faq_agent (no exact FAQ) -> intent_router_agent: mode
   **multi** (registry + finance).
2. supervisor_agent plans two tasks and **delegates them over A2A in parallel** to registry and finance department
   agents, which write `task_A_result` / `task_B_result`; link_agent adds links; composer_agent drafts.
3. verifier_agent: no verified evidence -> **request `query_variant`**.
4. query_rewriter_agent fulfils it -> **epoch 2** -> supervisor reconsiders (plan v2, re-delegates only the missing
   tasks with refined queries) -> composer v2 -> verifier v2.
5. escalation_agent: nothing verifiable -> "request a human specialist" hand-off, `gap.detected` published,
   knowledge_gap_agent logs it for the departments. Status `needs_human`.

## 8. Failure handling

| Situation | Behaviour |
|---|---|
| Agent raises an error | task `failed`, recorded with the error; the society continues |
| Agent unreachable / remote card not discoverable | activation recorded as `unreachable`; remote agents without a card are simply not scheduled |
| Activation exceeds `A2A_TASK_TIMEOUT` | `tasks/cancel` sent, recorded as `timeout` |
| Ollama unavailable | every agent falls back to deterministic logic; nothing crashes |
| Pub/Sub broker down (split mode) | publishers log a warning and deliver locally; the bridge reconnects and replays from the last sequence |
| Late contribution after completion | refused with `PROBLEM_CLOSED` (except admins / arbiters) |
| No agent can answer a request | the controller cancels the request with a reason |
| Nothing can make progress | stall handler, then `unresolved` with the unmet criteria on the board |
