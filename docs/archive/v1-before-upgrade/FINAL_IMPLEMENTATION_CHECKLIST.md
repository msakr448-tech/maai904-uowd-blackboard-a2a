# MAAI904 Final Implementation Checklist — 29 Nov 2026

## Implemented and verified

- [x] Three personas: seeded Student/Staff logins and public Visitor access, without university SSO
- [x] Verified exact FAQ fast path using original source provenance, without LLM invocation
- [x] Two-task Supervisor planning, A2A research delegation, concurrent tasks and merge gate
- [x] Independent department-agent Blackboard findings with immutable provenance
- [x] Real Blackboard operations: read/write/update/status, optimistic versions and audit
- [x] In-memory Pub/Sub events and separate optional Blackboard HTTP A2A service
- [x] Optional source-captured website page text index and strict HTTPS allowlist ingestion script
- [x] External website links dataset as navigation evidence (NOT a substitute for page text)
- [x] Live operator queue, presence heartbeat, WebSocket messages and offline ticket fallback
- [x] Server-side persona filtering, department-restricted queues, signed guest live access
- [x] Automated suite of 29 tests, including original 19 regression tests
- [x] Revised architecture and a draft 6-page implementation report and demo deck

## Pending before submission / limitations

- [ ] Run public website ingestion on a machine that can access approved UOWD pages; validate/review the captured excerpts. The project package has no live crawled website content because network DNS was unavailable.
- [ ] Capture **actual** tool screenshots from running the application locally: login, approved FAQ, two-agent trace/Blackboard, Registry operator queue and reply, offline case, access-denied example.
- [ ] Rehearse and time the **10–12 minute** live demo, and test both independent browsers; do not claim the duration has been proven.
- [ ] Enter real team names and factual contributions in the presentation and final report.
- [ ] Run a full HTTP split-service integration in your Docker environment. The HTTP A2A implementation is included, but this environment did not execute Docker Compose.
- [ ] If required for production, replace demo identities, local SQLite and in-memory events with university-approved SSO, case platform, PostgreSQL, TLS and durable broker.

## 6-minute functional walkthrough (rehearse and expand to 10–12 minutes)

1. Sign in as Student and ask exact verified IT FAQ; show zero Supervisor cycles.
2. Ask "How do I submit an appeal and can I pay my master's fees in instalments?"; inspect two separate task results on Blackboard.
3. As Visitor, ask a student-only FAQ and explain the access boundary.
4. Open Registry staff browser `/live_operator.html` and show it online.
5. In Student chat, request a Registry person, accept the operator request and exchange a live message.
6. Explain how a local case is created when no operator is online, using a fresh session or unit test.
7. Show failing/unknown question being flagged and handled without invented answers.
8. Show A2A calls, source provenance, concurrency, test evidence and remaining integration limits.

## Evidence to collect (filenames)

- `01-demo-authentication.png`
- `02-faq-fast-path.png`
- `03-supervisor-two-task-plan.png`
- `04-blackboard-task-a-and-b.png`
- `05-registry-human-operator.png`
- `06-student-human-reply.png`
- `07-offline-ticket-created.png`
- `08-test-suite-29-passed.png`

Only use genuine screenshots from your local execution. Do not present simulated or AI-generated images as observed system output.
