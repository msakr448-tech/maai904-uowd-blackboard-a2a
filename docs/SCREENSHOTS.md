# Screenshots: the system working and the tests

All screenshots were taken from a fresh local run (`scripts/init_demo_env.py`, then `python run.py`, no language
model) by logging in with the demo accounts and using the pages as a user would. The files are in
[screenshots/walkthrough/](screenshots/walkthrough).

## 1. Student

| # | Screen | What it shows |
|---|---|---|
| 01 | [Login](screenshots/walkthrough/01-login.png) | Student, staff/admin and visitor sign-in |
| 02 | [Support desk](screenshots/walkthrough/02-student-chat-empty.png) | The student's chat page, quick questions and support options |
| 03 | [Answer with sources](screenshots/walkthrough/03-student-chat-answer.png) | "How do I submit an academic appeal?" answered from the Registry FAQ, with sources and links |
| 04 | [Request form](screenshots/walkthrough/04-request-form.png) | Submitting a complaint (type, department or "let the assistant choose", subject, details) |
| 05 | [Request submitted](screenshots/walkthrough/05-request-submitted.png) | The complaint is routed automatically to Registry as case REG-261203-0C65 |
| 11 | [Safety](screenshots/walkthrough/11-chat-safety.png) | A prompt-injection attempt is refused; "I want to hurt myself" gives emergency numbers and raises an urgent Wellbeing case |
| 12 | [FAQ and multi-part question](screenshots/walkthrough/12-chat-multipart.png) | A direct FAQ answer, and a two-part question answered where evidence was verified, with human support offered for the rest |

## 2. Staff and admin (human in the loop)

| # | Screen | What it shows |
|---|---|---|
| 06 | [Registry queue](screenshots/walkthrough/06-staff-queue.png) | Registry staff see the student's complaint with its category and the category counts |
| 07 | [Case opened](screenshots/walkthrough/07-staff-case-open.png) | Department, category, the student's message, reply box, status and category controls |
| 08 | [Reply sent](screenshots/walkthrough/08-staff-reply-sent.png) | Staff reply saved; status now "in progress" |
| 09 | [Student sees the reply](screenshots/walkthrough/09-student-sees-reply.png) | Back on the student account: the staff reply appears under My support cases |
| 10 | [Admin, all departments](screenshots/walkthrough/10-admin-all-departments.png) | Admin sees cases of every department, filters by category or department and can transfer a case |

## 3. Blackboard console (how the agents solved it)

| # | Screen | What it shows |
|---|---|---|
| 13 | [Problems](screenshots/walkthrough/13-console-problems.png) | Every problem on the Blackboard with its status |
| 14 | [STUDENT-1001 board](screenshots/walkthrough/14-console-student-1001-board.png) | Academic early warning: 11 cycles, 2 epochs, contributions in the brief's columns, the request for more information fulfilled, intervention accepted |
| 15 | [Iteration timeline](screenshots/walkthrough/15-console-iteration-timeline.png) | Pub/Sub wake-up, A2A delegation, request for the next checkpoint, epoch 2 and reconsideration |
| 16 | [Competing hypotheses](screenshots/walkthrough/16-console-competing-hypotheses.png) | STUDENT-1002: "raised" against "not raised" kept side by side, then converged after the next checkpoint |
| 17 | [Chat question board](screenshots/walkthrough/17-console-chat-question-board.png) | The appeal question: competing department hypotheses, evidence, grounding check and accepted final answer |
| 18 | [Agents](screenshots/walkthrough/18-console-agents.png) | The 40 agents with their Agent Card data: role, framework, trigger, write rights, tasks |
| 19 | [Event stream](screenshots/walkthrough/19-console-event-stream.png) | Live Pub/Sub events: Blackboard changes, A2A task lifecycle, controller decisions |
| 20 | [Architecture](screenshots/walkthrough/20-console-architecture.png) | The running deployment as the console sees it |

## 4. Tests

| # | Screen | What it shows |
|---|---|---|
| 21 | [Summary](screenshots/walkthrough/21-tests-summary.png) | 78 passed, 5 skipped, by test file |
| 22 | [Test list, part 1](screenshots/walkthrough/22-tests-list-part1.png) | Every test and its result |
| 23 | [Test list, part 2](screenshots/walkthrough/23-tests-list-part2.png) | Every test and its result |
| 24 | [Agents built with different frameworks](screenshots/walkthrough/24-console-agents-frameworks.png) | AcademicStandingAgent (LangGraph), AdvisorBriefCrew (CrewAI) and StudentRecordAgent (Node.js, remote) side by side, with their triggers, write rights and task counts |

The five skipped tests at the time were three archived biometric-login features (switched off) and two checks that need the
optional LangGraph and CrewAI packages; GitHub Actions installs those and runs them in its `frameworks` job.

## 5. ID card and certificate verification

Added later; 14 screenshots with results in [VERIFICATION.md](VERIFICATION.md) (files in
[screenshots/verification/](screenshots/verification)). Since then the suite is 84 passed, 3 skipped.

## Additional test evidence (team review, 5 December)

| # | Screenshot | What it shows |
|---|---|---|
| E1 | [read_blackboard](screenshots/evidence/01-read-blackboard.png) | successful authenticated read from the operations console |
| E2 | [write_blackboard](screenshots/evidence/02-write-blackboard.png) | an advisor note written as an observation |
| E3 | [anonymous read refused](screenshots/evidence/03-anonymous-read-refused.png) | no or invalid agent credential, no knowledge returned |
| E4 | [STUDENT-1001 A2A tasks](screenshots/evidence/04-student-1001-a2a-tasks-crewai-ollama.png) | Node.js record, direct policy delegation, CrewAI brief with Ollama qwen2.5:3b-instruct |
| E5 | [STUDENT-1003 on track](screenshots/evidence/05-student-1003-on-track.png) | 8 cycles, 1 epoch, no intervention |
| E6 | [custom high-risk case](screenshots/evidence/06-custom-high-risk-two-epochs.png) | 40% attendance, mark 30, 5 missing: 11 cycles, 2 epochs |
| E7 | [operator requests an update](screenshots/evidence/07-operator-requests-engagement-update.png) | human-triggered reconsideration |
| E8 | [epoch 3 timeline](screenshots/evidence/08-epoch-3-timeline.png) | renewed activations, delegation, sufficiency check, completion |
| E9 | [Registry + Finance answer](screenshots/evidence/09-registry-finance-merged-answer.png) | two departments and the verified merged answer on the Blackboard |
| E10 | [follow-up memory](screenshots/evidence/10-follow-up-second-instalment.png) | "What about the second instalment?" stays in the fee context |
| E11 | [live Registry chat](screenshots/evidence/11-live-registry-chat.png) | staff and student in the same live session |
| E12 | [offline case closed](screenshots/evidence/12-offline-case-closed.png) | case created when no operator is online, closed by staff |
| E13 | [FAQ proposal pending](screenshots/evidence/13-faq-proposal-pending.png) | knowledge-gap proposal awaiting independent approval |
| E14 | [FAQ approved and used](screenshots/evidence/14-faq-approved-and-used.png) | four-eyes approval, then retrieval in a new chat |
