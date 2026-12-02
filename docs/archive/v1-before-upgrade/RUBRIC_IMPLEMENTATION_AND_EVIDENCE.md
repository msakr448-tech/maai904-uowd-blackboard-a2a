# MAAI904 Assessment 2 — rubric mapping (focused release)

Project Idea 2: Blackboard System on Top of A2A. Required deliverables: a 10–12-minute live demonstration, presentation with architecture diagram, code repository and actual tool screenshots, and a 5–7-page implementation summary. A team of two must show actual contributions. The rubric weights below are not predicted marks.

| Criterion | Weight | Current implementation and evidence | Final acceptance needed |
|---|---:|---|---|
| Functionality & coordination | 30% | Direct FAQ, Supervisor decomposition, independent task A/B research, attributed Blackboard writes, iterative retry, risk and human handoff; regression suite and full split HTTP smoke check | Demonstrate each selected scenario using the browser and real Ollama |
| Architecture & design | 25% | Separate Blackboard service option, A2A-style cards/JSON-RPC, controller, source provenance, versioning, conflict retention, concurrency, permissions, local Pub/Sub, separate FAQ and case stores | Explain network boundary, limitations and actual traces; no claim of production certification |
| Presentation clarity | 20% | Five-page UI; current technical notes, architecture diagrams; earlier report/slides retained as drafts | Update presentation and 5–7-page report to current UI; capture real screenshots; rehearse 10–12 minutes |
| Innovation & realism | 15% | Three personas, sourced FAQ/website design, live operator chat, offline case, structured risk and review, independent FAQ approval, private guest case tracking, measured model calls/tokens | Run public website import, verify actual citations and live operator workflow; verify Ollama counters |
| Team contribution | 10% | Clear separable work packages: orchestration/data and UI/governance/testing | Add actual names, commit history and factual individual contributions |

## Blackboard concept checklist

The independent shared workspace and knowledge-source agents implement the lecturer's concepts: read/write/update, hypotheses/solutions/status, control component, iterative problem-solving, evidence provenance, optimistic version locking, audit, role-restricted access, competing-evidence retention, direct A2A delegation, and event notifications. The storage choice is SQLite for a single-host classroom prototype; independent HTTP service execution is supported and tested. Pub/Sub is process-local (not Kafka/Redis). The use of exactly two complementary tasks is our design for multi-aspect queries, not an explicit lecturer requirement. Model training, biometrics, production SSO, real university ticket APIs and n8n are not required.

## Evidence included and not included

- `TEST_OUTPUT.txt`: genuine regression output for this release (LLM disabled; archived legacy tests intentionally skipped).
- `HTTP_SMOKE_OUTPUT.txt`: actual offline main app + standalone Blackboard network scenario; two specialist contributions and final result.
- `diagrams/`: backend concept diagrams and their editable source. `ARCHITECTURE_IMPLEMENTED.md` describes the current focused implementation and flow.
- `archive/`: earlier report and slide drafts, not current final evidence. Refresh them after running the new UI.
- No fabricated browser screenshots, model token counts or live website results. Browser policy prevented a genuine local browser walkthrough in the packaging environment. Capture your own screenshots once the new release is running.

See the scenario table and final-machine checklist in `README.md` for exact setup and walkthrough commands. Record the demo only after all local checks are complete.
