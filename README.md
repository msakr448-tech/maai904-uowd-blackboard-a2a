# UOWD SmartAssist - a Blackboard system on top of A2A

MAAI904 - Agentic AI and Autonomous Software Systems - *Project idea 2*

A hybrid multi-agent system in which independent agents solve problems together through a **shared Blackboard**
that runs as an **independent A2A server**, coordinated by a **Blackboard Controller**, with **Publish/Subscribe**
event notifications and **direct A2A delegation** between agents - the "recommended advanced architecture" of the
brief.

It solves two kinds of problems on the same platform:

* **UOWD SmartAssist** - student, staff and visitor questions answered from approved university knowledge, or handed
  to the right department (live chat or case) when a person is needed.
* **Academic early warning** - spotting students who may not be progressing, from (simulated) attendance, marks,
  missing work and online-learning activity, and recommending an intervention for their academic advisor. It follows
  the iterative pattern of the brief: observe, hypothesise, add knowledge, assess, ask for more information when it is
  not enough, reconsider, recommend.
* **ID card and certificate verification** - checks a student or staff ID card (signed QR code + text recognition)
  and UOWD degree certificates (Registry signature + image forensics), sending anything doubtful to the Registry.
  See [docs/VERIFICATION.md](docs/VERIFICATION.md).
* **Verification centre** - staff check the identity of a person at the desk (ID card + optional live face check +
  a recorded human decision), and employers ask UOWD to confirm a graduation. Nothing is shared until the graduate
  consents, and then only the award and conferral date when the stated details match the Registry record.

The **Blackboard console** (`/console.html`) shows what happens inside: the board itself, every contribution with its
provenance and version history, the controller's decisions cycle by cycle, A2A tasks, Pub/Sub events, competing
hypotheses and the final solution - live.

![System architecture](docs/diagrams/architecture.png)

![Problem-solving pipeline](docs/diagrams/pipeline.png)

| Document | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | components, how A2A, Pub/Sub and the Blackboard interact, data model, design decisions |
| [docs/AGENTS.md](docs/AGENTS.md) | every agent: role, activation, inputs, outputs, tools, interactions |
| [docs/WORKFLOW.md](docs/WORKFLOW.md) | the control cycle, iteration, completion criteria, two walkthroughs |
| [docs/BLACKBOARD_OPERATIONS.md](docs/BLACKBOARD_OPERATIONS.md) | the 14 operations with real request/response examples |
| [docs/GAP_ANALYSIS.md](docs/GAP_ANALYSIS.md) | what the previous version lacked and how it was addressed |
| [docs/COMPLIANCE_CHECKLIST.md](docs/COMPLIANCE_CHECKLIST.md) | every requirement of the brief mapped to code and tests |
| [docs/TESTING.md](docs/TESTING.md) | tests, results, manual checks, limitations |
| [docs/diagrams/](docs/diagrams) | architecture and pipeline diagrams (SVG and PNG) |
| [docs/VERIFICATION.md](docs/VERIFICATION.md) | ID card and certificate verification: how it works, results with screenshots, what does not work yet |
| [docs/SCREENSHOTS.md](docs/SCREENSHOTS.md) | screenshots of the website working (student, staff, admin, console) and of the test run |
| [docs/screenshots/](docs/screenshots) | the console: problem view, problem list, architecture, agents, operations |

## 1. Prerequisites

* Python 3.11 (recommended; 3.10-3.13 work). VS Code and a browser.
* For ID card and certificate verification: [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) (Windows
  installer; add it to PATH). Optional for the live face check: `python scripts/download_models.py` once, and a webcam.
* Optional: [Ollama](https://ollama.com/download) for the local language model. Every agent has a deterministic
  fallback, so the system runs completely without it.
* Optional: [Node.js](https://nodejs.org) 18+ for the Node.js agent in the split deployment.
* Optional: LangGraph and CrewAI (`requirements-frameworks.txt`) - see "Agent frameworks" below.

## 2. Install (Windows PowerShell)

Get the code, either by extracting the ZIP or by cloning the repository:

```powershell
git clone https://github.com/msakr448-tech/maai904-uowd-blackboard-a2a.git
cd maai904-uowd-blackboard-a2a
```

Open the folder in VS Code and open a PowerShell terminal there.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/init_demo_env.py
```

`init_demo_env.py` creates `.env` with random `SECRET_KEY` and `A2A_SHARED_KEY` values; keep it private.
On macOS/Linux use `python3.11 -m venv .venv`, `source .venv/bin/activate` and `python` instead of the full path.
If you already have a `.env` from the previous version, it keeps working; compare it with `.env.example` for the new
optional settings.

## 3. Run

### A. Single process (simplest)

```powershell
.\.venv\Scripts\python.exe run.py
```

Open http://127.0.0.1:8000. All agents, the controller, the Blackboard A2A server and an embedded Pub/Sub broker run
in one process; agents still talk to the Blackboard only through A2A messages.

### B. Distributed deployment (one command)

```powershell
.\.venv\Scripts\python.exe scripts/run_split.py
```

Starts four processes and waits for each to be healthy:

| Service | Port | Database |
|---|---|---|
| Pub/Sub broker (`app.pubsub.service`) | 8002 | `runtime/pubsub.db` |
| Blackboard server (`app.blackboard.standalone`) | 8001 | `runtime/blackboard.db` |
| StudentRecordAgent - Node.js (`agents_node/`), skipped if `node` is not installed | 8010 | none |
| Agents host + controller + web UI (`run.py`) | 8000 | `runtime/app.db` |

`Ctrl+C` stops everything. `--fresh` deletes the three databases first; `--no-node` skips the Node.js agent.

### C. Distributed deployment by hand (four terminals)

```powershell
# Terminal 1 - Pub/Sub broker
$env:DB_PATH="runtime/pubsub.db"; .\.venv\Scripts\python.exe -m uvicorn app.pubsub.service:app --port 8002
# Terminal 2 - Blackboard server
$env:DB_PATH="runtime/blackboard.db"; $env:PUBSUB_URL="http://127.0.0.1:8002"; $env:PUBSUB_IDENTITY="blackboard"
.\.venv\Scripts\python.exe -m uvicorn app.blackboard.standalone:app --port 8001
# Terminal 3 - Node.js agent (optional; reads A2A_SHARED_KEY from .env)
$env:BLACKBOARD_URL="http://127.0.0.1:8001"; node agents_node/student_record_agent.mjs
# Terminal 4 - agents host + web UI
$env:DB_PATH="runtime/app.db"; $env:BLACKBOARD_A2A_BASE="http://127.0.0.1:8001"; $env:PUBSUB_URL="http://127.0.0.1:8002"
$env:A2A_REMOTE_AGENTS="StudentRecordAgent=http://127.0.0.1:8010"; .\.venv\Scripts\python.exe run.py
```

Open a fresh terminal afterwards to return to single-process mode (or remove those environment variables).

### Optional: agent frameworks (LangGraph and CrewAI)

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-frameworks.txt
```

Agents in this society are built with different frameworks - the Blackboard only sees their A2A messages:

| Agent | Built with |
|---|---|
| AcademicStandingAgent | **LangGraph** - its reasoning is a state graph: load -> delegate (A2A) -> assess -> ask for the next checkpoint, or conclude |
| AdvisorBriefCrew | **CrewAI** - a crew of a *student-success analyst* and an *advisor briefing writer* that writes an SBAR brief for the academic advisor |
| StudentRecordAgent | **Node.js** |
| all other agents | native Python knowledge sources |

Without these packages the two agents run on built-in equivalents and say so (`reasoning_graph.framework`,
`advisor_brief.framework`), so nothing breaks. The CrewAI crew needs a language model: local Ollama by default
(`LLM_ENABLED=true`), or set `CREWAI_LLM=groq/llama-3.1-8b-instant` with `GROQ_API_KEY`, or
`CREWAI_LLM=gemini/gemini-1.5-flash` with `GEMINI_API_KEY`. Numbers in the generated brief that are not in the source
findings are flagged. The console's **Agents** page shows what each agent is built with.

### Optional: local language model

```powershell
ollama pull qwen2.5:3b-instruct
```

In `.env` set `LLM_ENABLED=true` (models are already set to `qwen2.5:3b-instruct`). The console's left rail shows
*Local LLM: Ollama online* when it is reachable. The model is used for follow-up rewriting, routing tie-breaks,
grounded drafting, query rewriting, ticket summaries and the advisor narrative; every generated output is validated, and
the verifier rejects text not supported by the cited evidence.

## 4. Demo accounts

| Role | Username | Password |
|---|---|---|
| Student | `1122334` | `Student@12345` |
| Student 2 | `7654321` | `Student@12345` |
| Registry staff | `S10001` | `Staff@12345` |
| IT Services staff | `S10002` | `Staff@12345` |
| Wellbeing staff | `S10003` | `Staff@12345` |
| Finance staff | `S10004` | `Staff@12345` |
| Admissions staff | `S10005` | `Staff@12345` |
| Administrator (all departments) | `A00001` | `Admin@12345` |
| Visitor | Continue as Visitor | - |

All accounts and cases are local demonstration data. **Staff only see their own department's cases**; the
administrator sees every department. Staff and administrators land on the Staff desk; the Blackboard console is in the
top menu. On a private demo machine you can set `CONSOLE_PUBLIC=true` in `.env`.

## 5. Student request -> staff case (how to test it)

1. Open http://127.0.0.1:8000/login.html, choose **Student**, sign in as `1122334` / `Student@12345`.
2. In the chat sidebar click **Submit a request or complaint**. Choose the type (Complaint, Service request,
   Appeal / dispute, General enquiry), the department - or *Not sure - let the assistant choose* - and write a subject
   and details. Submit. The reply gives the case number and the department it went to.
   (Cases are also created from the chat itself, e.g. "please change my grade in CSCI235 to an A". If the assistant
   shows a form instead, nothing is sent until you submit that form.)
3. **My support cases** lists your cases with their category, department and status.
4. **Sign out**, choose **Staff / admin**, sign in as the staff member of that department (for Registry: `S10001`).
   The **Staff desk -> Cases** tab shows the case. Use the category chips (Urgent, Complaint, Appeal, Service request,
   General enquiry) to filter, open the case, reply, change its status or correct its category.
5. Sign in as the administrator `A00001` to see every department's cases, filter by department, and transfer a case
   that was sent to the wrong team. The student sees staff replies under **My support cases**.

## 6. A ten-minute demonstration

1. **Sign in** as `A00001` and open **Blackboard console** from the top menu. The left rail shows the topology (transport, Blackboard,
   broker, LLM) and the live-events indicator.
2. **Architecture** - the hybrid diagram (boxes light up with live traffic) and the brief's comparison table.
3. **Problems -> Start a problem -> Academic early warning -> STUDENT-1001 -> Start solving.** Watch contributions land
   on the board in the brief's columns. Open the **Iteration timeline**: the engagement monitor publishes
   `academic.engagement.alert`, the standing agent wakes from the event and delegates to the policy agent over A2A,
   finds one weekly snapshot insufficient and asks for the next checkpoint; the monitor provides it; the controller
   opens **epoch 2**; agents reconsider; the intervention is accepted when every completion criterion is met, and the
   CrewAI crew writes the advisor brief.
4. Click **standing assessment** -> *Version history* shows v1 (provisional) and v2 (confirmed) and what changed;
   *Provenance* shows the authenticated contributor, activation route (Pub/Sub or controller), A2A task ids and the
   entries it was derived from.
5. Start **STUDENT-1002** -> *Competing contributions*: the risk agent says "at risk", the standing agent says the
   absence was an approved internship week; both stay on the board until the next checkpoint makes them **converge**.
6. Start a **UOWD enquiry**: "How do I submit an appeal and can I pay my master's fees in instalments?" - the
   supervisor delegates two tasks over A2A in parallel; then "How can I file an appeal about Martian meteorites and
   receive a tuition refund in moon coins?" - the verifier requests a query rewrite and the society iterates.
7. **Ask the agents for more** (under the board) on a finished early-warning problem: post an `engagement_update` request and
   watch a new epoch run.
8. **Blackboard operations** - send the `write_blackboard` example as `console`: it is refused because
   you are not `EngagementMonitorAgent`; call as `anonymous`: refused; `get_problem_status`: allowed.
9. **Agents** - every agent's card: trigger, provides, subscriptions, write rights, models, task counts.
10. **SmartAssist chat** (`/chat.html`) as a student: answers carry sources; staff/admin see *See how the agents
    solved this*, which opens the problem in the console. *Request human support* still connects to the live queue.

From a terminal you can also run a section-3 style exchange as an external A2A client:
`.\.venv\Scripts\python.exe scripts/a2a_client_demo.py` (add `--base http://127.0.0.1:8001` in split mode).

## 6b. Face sign-in and the document verification dashboard

Two extra modules share the same database, accounts and agents. The full description is in
[docs/PLATFORM.md](docs/PLATFORM.md).

**Face sign-in**

1. Download the face models once with `python scripts/download_models.py`, then restart the app. Without the models,
   face sign-in is switched off on purpose.
2. Sign in as the student `1122334` / `Student@12345`, open **Face sign-in**, tick the consent box, take three
   photos and click **Create template**.
3. Sign out. On the sign-in page click **Sign in with your face**, enter `1122334` and follow the prompts: look
   straight, turn left, turn right.
4. Sign in as the admin `A00001` / `Admin@12345` and open **Biometrics admin**. It shows enrolments, the
   authentication log and locked accounts. After 5 failed attempts an account is locked for 15 minutes; the admin
   can unlock it.

**Adding yourself as a test student:** `python scripts/add_student.py --id <student no> --name "<name>" --password "<password>"`. Then sign in and enrol your face on the Face sign-in page. Your personal data stays in your local database and is never written to the repository.

**Document verification**

1. Sign in as Registry staff, `S10001` / `Staff@12345`, and open **Document verification**.
2. Click a SPECIMEN sample, or upload a PDF, JPG or PNG and type in the details.
3. You get one of three results (Likely authentic, Potentially fraudulent, or Inconclusive), with a confidence
   score, the reasons, the suspicious areas and the next steps.
4. From there you can download the PDF report and approve, reject or escalate the document.

**Verification centre**

1. Open **Verify a graduate** without signing in (`/employer-verify.html`). Enter an organisation, a contact, the
   student number `1122334`, the name `Aisha Rahman`, the degree `Bachelor of Computer Science`, the year `2024` and a
   reason, tick the declaration and submit. Note the reference and the access code: the request is awaiting consent.
2. Sign in as the graduate `1122334` / `Student@12345`, open **Verification centre** and click **Agree to share**
   (or **Decline**).
3. Back on the employer page, check the request with the reference and the access code: it is confirmed with the
   award and conferral date only. A request whose details do not match the record is answered "not confirmed",
   discloses nothing and creates a Registry case.
4. Sign in as Registry staff `S10001` / `Staff@12345`, open **Verification centre**: **Desk identity check** checks a
   card (use **Use the issued card (demo)**), runs an optional live face check against the person's face sign-in
   template and records the staff decision; **Employer requests** lists every request with its Blackboard problem.
   A request that could not be confirmed shows a **Registry review** panel: Registry staff can confirm the degree as
   held in the Registry record, or keep the answer "not confirmed"; the employer's status updates either way.

**Evaluation**

* `python scripts/evaluate_documents.py --n 20` runs the full document pipeline on a held-out test set and writes
  the results to `docs/evaluation/document_verification.md`.
* `python scripts/evaluate_face.py` measures face matching on the LFW benchmark. It needs the face models and
  internet access the first time.

## 7. Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Expected: every test passes and a few are skipped by design (one skipped test covers the archived account-recovery feature; two check the real LangGraph
and CrewAI libraries and run when `requirements-frameworks.txt` is installed - GitHub Actions runs them in a separate job). The suite includes a
full distributed test that starts the broker, the Blackboard server, the Node.js agent (if installed) and the agents
host as separate processes. Stop any running servers first only if they use the same ports as your `.env` (the tests
pick free ports themselves). Details: [docs/TESTING.md](docs/TESTING.md).

## 8. Project structure

```
app/
  a2a/            A2A protocol: JSON-RPC binding, registry/server, client, per-agent auth, agent directory
  blackboard/     Blackboard server: operations (agent.py), schemas, store, access policy, controller, domains
  pubsub/         Pub/Sub broker: embedded broker, remote client, standalone service
  agents/         knowledge sources: inquiry.py (UOWD), academic.py (early warning, LangGraph standing agent),
                  frameworks/ (LangGraph graph runner, CrewAI AdvisorBriefCrew), supervisor, website,
                  governance (risk review), observers, workflows; registry.py assembles the society
  services/       SmartAssist services: flows (problem intake), evidence helpers, tickets, live support,
                  governance, academic_cases, engagement (simulated learning-analytics feed)
  console_api.py  Blackboard console API (reads the Blackboard only through A2A)
  main.py         web server: SmartAssist pages and APIs, A2A endpoint, event stream
  web/            console.html + assets/js/console.js + assets/css/console.css; SmartAssist pages
agents_node/      StudentRecordAgent - an A2A agent written in Node.js
data/curated/     department FAQs, departments, links, academic_policies.yaml
scripts/          init_demo_env.py, run_split.py, a2a_client_demo.py, ingest_uowd_pages.py, Ollama setup
tests/            78 tests (unit, integration, multi-process)
docs/             documentation listed above; docs/archive/v1-before-upgrade holds the previous docs
```

## 9. Configuration

All settings come from `.env` or environment variables; see `.env.example`.

| Variable | Default | Meaning |
|---|---|---|
| `SECRET_KEY`, `A2A_SHARED_KEY` | generated | session signing; master secret for per-agent A2A credentials (same value in every service) |
| `LLM_ENABLED`, `OLLAMA_URL`, `LLM_MODEL`, `LLM_FAST_MODEL` | `false`, local, `qwen2.5:3b-instruct` | optional local LLM |
| `BLACKBOARD_A2A_BASE` | empty | URL of the independent Blackboard server (empty = in-process A2A server) |
| `PUBSUB_URL` | empty | URL of the standalone broker (empty = embedded broker) |
| `A2A_REMOTE_AGENTS` | empty | `name=url,...` agents in other processes or languages |
| `A2A_MODE`, `A2A_BASE` | `inproc` | send A2A calls to local agents over HTTP too (`http`) |
| `BB_MAX_CYCLES`, `BB_MAX_EPOCHS`, `BB_CONTROLLER_TIMEOUT`, `BB_QUIESCENCE_MS`, `A2A_TASK_TIMEOUT` | 40, 3, 180 s, 350 ms, 120 s | controller budgets |
| `VERIFICATION_FEATURES` | `true` | ID card and certificate verification (Verification page, 8 agents) and the Verification centre (3 agents) |
| `CONSOLE_PUBLIC` | `false` | console without login (private demo machines only) |
| `LOG_LEVEL` | `INFO` | Python logging level |

## 10. Limitations

* The academic early-warning scenario uses synthetic students and illustrative (not official) academic-progress
  guidance; its output is a recommendation for an academic advisor, never an automated decision about a student.
* SQLite is used instead of PostgreSQL/MongoDB so the project runs on a laptop without extra services; each service
  owns its own database file in split mode. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) section 7.
* Per-agent credentials derive from one master secret; production would use OAuth2 client credentials or mTLS.
* Docker Compose files are provided but were not run in the packaging environment; the same topology is verified by
  `scripts/run_split.py` and the multi-process test.
* The knowledge base is the project's curated FAQ data, not live university policy.
* The live face check needs face models downloaded with `scripts/download_models.py` and a webcam; it has no web page
  yet. ID card and certificate checks work without them. See [docs/VERIFICATION.md](docs/VERIFICATION.md).
