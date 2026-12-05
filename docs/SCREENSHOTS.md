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
