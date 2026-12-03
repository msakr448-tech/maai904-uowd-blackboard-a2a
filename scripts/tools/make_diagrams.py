"""Generates docs/diagrams/architecture.svg and pipeline.svg.  Usage: python scripts/tools/make_diagrams.py docs/diagrams"""
import html, sys
OUT = sys.argv[1]
INK, MUTED, LINE, BG = "#1f2a24", "#5b6a61", "#9aa79f", "#ffffff"
C = {"user": ("#eef2f7", "#4a6a8f"), "app": ("#eef5f0", "#3d7a57"), "bb": ("#fdf3e3", "#b07a1f"),
     "ps": ("#f4eefa", "#7a55a8"), "ext": ("#f6f1ee", "#8a5f4a"), "ctl": ("#e9f3f3", "#2f7a7a"), "gray": ("#f3f4f3", "#7d8a82")}
FONT = "font-family='Inter, Segoe UI, Helvetica, Arial, sans-serif'"

def esc(s): return html.escape(s)

def box(x, y, w, h, kind, title, lines=(), title_size=15, size=12.5, r=10):
    fill, stroke = C[kind]
    out = [f"<rect x='{x}' y='{y}' width='{w}' height='{h}' rx='{r}' fill='{fill}' stroke='{stroke}' stroke-width='1.6'/>"]
    ty = y + 24
    out.append(f"<text x='{x+14}' y='{ty}' {FONT} font-size='{title_size}' font-weight='650' fill='{INK}'>{esc(title)}</text>")
    for i, ln in enumerate(lines):
        out.append(f"<text x='{x+14}' y='{ty+20+i*17}' {FONT} font-size='{size}' fill='{MUTED}'>{esc(ln)}</text>")
    return "\n".join(out)

def label(x, y, s, size=12, anchor="start", color=MUTED, weight=400):
    return f"<text x='{x}' y='{y}' {FONT} font-size='{size}' text-anchor='{anchor}' fill='{color}' font-weight='{weight}'>{esc(s)}</text>"

def arrow(pts, color=INK, dash=False, both=False, w=1.6):
    d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    da = " stroke-dasharray='6 5'" if dash else ""
    ms = " marker-start='url(#a0)'" if both else ""
    mid = "a1" if color == INK else "a2"
    return f"<path d='{d}' fill='none' stroke='{color}' stroke-width='{w}'{da} marker-end='url(#{mid})'{ms.replace('a0', mid + 's')}/>"

def svg(w, h, body, title):
    defs = f"""<defs>
<marker id='a1' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='7' markerHeight='7' orient='auto'><path d='M0,0 L10,5 L0,10 z' fill='{INK}'/></marker>
<marker id='a1s' viewBox='0 0 10 10' refX='1' refY='5' markerWidth='7' markerHeight='7' orient='auto'><path d='M10,0 L0,5 L10,10 z' fill='{INK}'/></marker>
<marker id='a2' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='7' markerHeight='7' orient='auto'><path d='M0,0 L10,5 L0,10 z' fill='#7a55a8'/></marker>
<marker id='a2s' viewBox='0 0 10 10' refX='1' refY='5' markerWidth='7' markerHeight='7' orient='auto'><path d='M10,0 L0,5 L10,10 z' fill='#7a55a8'/></marker></defs>"""
    return (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {w} {h}' width='{w}' height='{h}'>{defs}"
            f"<rect width='{w}' height='{h}' fill='{BG}'/><title>{esc(title)}</title>{body}</svg>")

PS = "#7a55a8"
# ------------------------------------------------------------------ architecture
b = []
b.append(label(40, 46, "UOWD SmartAssist - Blackboard on A2A: system architecture", 22, color=INK, weight=700))
b.append(label(40, 72, "In the distributed deployment (scripts/run_split.py) the agents host, Blackboard server, broker and Node.js agent are separate processes, each with its own database.", 13))
# users
b.append(box(40, 100, 300, 78, "user", "Students, staff, visitors", ["chat, request / complaint form,", "my support cases"]))
b.append(box(370, 100, 300, 78, "user", "Staff desk and admin", ["case queue by category and department,", "replies to students (human in the loop)"]))
b.append(box(700, 100, 300, 78, "user", "Blackboard console", ["live board, versions, conflicts,", "events, agents, 14 operations"]))
b.append(box(1030, 100, 330, 78, "gray", "External A2A clients", ["scripts/a2a_client_demo.py, requests.http", "(authenticated JSON-RPC)"]))
for x in (190, 520, 850): b.append(arrow([(x, 178), (x, 226)]))
b.append(label(205, 208, "HTTPS", 11))
# app host
b.append(f"<rect x='40' y='226' width='960' height='392' rx='14' fill='#fafcfa' stroke='{C['app'][1]}' stroke-width='1.6'/>")
b.append(label(60, 254, "Agents host and web app  (app/main.py, port 8000)", 16, color=INK, weight=650))
b.append(box(60, 270, 290, 98, "app", "Web UI and APIs", ["SmartAssist pages, /api/chat,", "/api/requests, staff queue,", "console API (reads via A2A only)"]))
b.append(box(370, 270, 300, 98, "ctl", "Blackboard Controller", ["event-driven cycles and epochs;", "picks agents from Agent Cards:", "triggers, requests, conflicts"]))
b.append(box(690, 270, 290, 98, "app", "A2A registry and client", ["JSON-RPC message/send, tasks/get,", "tasks/cancel; per-agent HMAC", "credentials; a2a_tasks log"]))
b.append(box(60, 388, 445, 212, "app", "UOWD SmartAssist agents  (domain: inquiry)", [
    "context_agent, safety_agent - who is asking; injection, PII, risk",
    "faq_agent - exact match on approved FAQs",
    "intent_router_agent - competing department hypotheses",
    "supervisor_agent - splits multi-part questions, delegates in parallel",
    "18 department agents, website, link agents - retrieval",
    "composer_agent - grounded, cited answer draft",
    "verifier_agent (arbiter) - checks sources, asks for rewrites",
    "escalation_agent - answer, raise a case or hand off to staff"], size=11.5))
b.append(box(520, 388, 460, 212, "app", "Academic early-warning agents  (domain: academic)", [
    "EngagementMonitorAgent - attendance, marks, missing work, LMS",
    "AcademicRiskAgent - at-risk hypothesis (early-warning score)",
    "AcademicPolicyAgent - academic-progress guidance; A2A 'analyze'",
    "AcademicStandingAgent - LangGraph: load > delegate > assess",
    "      > request more information, or conclude",
    "InterventionAgent - recommendation for the academic advisor",
    "AdvisorBriefCrew - CrewAI: analyst + writer > SBAR brief",
    "observers: knowledge_gap, telemetry, ticket_status"], size=11.5))
# right column services
b.append(box(1030, 226, 330, 150, "bb", "Blackboard server  (A2A, port 8001)", [
    "independent A2A agent 'blackboard'", "14 operations incl. the 6 of the brief", "versions + optimistic locking,",
    "provenance, claims, conflicts,", "access control, audit log"]))
b.append(box(1030, 396, 330, 102, "ps", "Pub/Sub broker  (port 8002)", ["durable event log (ps_events),", "topic wildcards, SSE stream,", "bb.*, a2a.task.*, domain events"]))
b.append(box(1030, 518, 330, 100, "ext", "StudentRecordAgent  (Node.js, 8010)", ["separate language and process;", "found through its remote Agent Card;", "writes student_record via A2A"]))
# arrows app <-> blackboard (A2A)
b.append(arrow([(1000, 300), (1030, 300)], both=True))
b.append(arrow([(1000, 430), (1030, 430)], color=PS, dash=True, both=True))
b.append(arrow([(1360, 568), (1382, 568), (1382, 330), (1362, 330)], color=INK))
b.append(label(1388, 455, "A2A", 11))
b.append(arrow([(1290, 376), (1290, 396)], color=PS, dash=True))
# storage + LLM row
b.append(box(40, 650, 300, 80, "gray", "Databases (SQLite, one per service)", ["bb_entries, bb_conflicts, bb_audit,", "a2a_tasks, ps_events, tickets, users"], size=12))
b.append(box(370, 650, 300, 80, "gray", "Optional local LLM (Ollama)", ["qwen2.5:3b-instruct; every output is", "validated; deterministic fallbacks"], size=12))
b.append(box(700, 650, 300, 80, "gray", "Curated university knowledge", ["department FAQs, links, website pages,", "academic_policies.yaml"], size=12))
b.append(box(1030, 650, 330, 80, "gray", "Optional frameworks", ["langgraph, crewai", "(requirements-frameworks.txt)"], size=12))
# legend
ly = 770
b.append(arrow([(40, ly), (100, ly)], both=True)); b.append(label(110, ly + 4, "A2A JSON-RPC (authenticated): reads, writes, activations, delegation"))
b.append(arrow([(560, ly), (620, ly)], color=PS, dash=True, both=True)); b.append(label(630, ly + 4, "Pub/Sub events: board changes, task lifecycle, academic.engagement.alert, safety.alert.urgent"))
open(f"{OUT}/architecture.svg", "w").write(svg(1420, 800, "\n".join(b), "System architecture"))

# ------------------------------------------------------------------ pipeline
b = []
W = 1500
b.append(label(40, 46, "How a problem is solved: the Blackboard pipeline", 22, color=INK, weight=700))
b.append(label(40, 72, "No agent calls the next one in a fixed order. The controller reads the board after every change and activates whichever agents can contribute.", 13))
# controller loop (top)
steps = [("1  Problem opened", ["gateway writes the first", "observation to the board"]),
         ("2  Controller reads board", ["live entries, open requests,", "open conflicts, events"]),
         ("3  Picks eligible agents", ["Agent Card triggers, requests", "they 'provide', subscriptions"]),
         ("4  Activates them via A2A", ["agents read, then write new", "versioned, attributed entries"]),
         ("5  Checks sufficiency", ["domain completion criteria", "all met?"]),
         ("6  Closes the problem", ["accepts the final solution,", "writes 'completion'"])]
x0, y0, bw, gap = 40, 100, 214, 25
for i, (t, ls) in enumerate(steps):
    x = x0 + i * (bw + gap)
    b.append(box(x, y0, bw, 84, "ctl" if 1 <= i <= 4 else "bb", t, ls, title_size=14, size=12))
    if i < len(steps) - 1:
        b.append(arrow([(x + bw, y0 + 42), (x + bw + gap, y0 + 42)]))
lx = x0 + 4 * (bw + gap) + bw / 2
b.append(arrow([(lx, y0 + 84), (lx, y0 + 118), (x0 + 1 * (bw + gap) + bw / 2, y0 + 118), (x0 + 1 * (bw + gap) + bw / 2, y0 + 84)]))
b.append(label((lx + x0 + 1 * (bw + gap) + bw / 2) / 2, y0 + 112, "not yet: new cycle; when a request is fulfilled, a new epoch and agents reconsider", 12, "middle"))

def lane(y, title, sub, items, kind):
    out = [f"<rect x='40' y='{y}' width='{W-80}' height='250' rx='14' fill='#fbfcfb' stroke='{LINE}' stroke-width='1.2'/>",
           label(60, y + 28, title, 16, color=INK, weight=650), label(60, y + 48, sub, 12.5)]
    n = len(items); bw2 = 186; g2 = (W - 80 - 40 - n * bw2) / (n - 1)
    for i, (t, ls, k) in enumerate(items):
        x = 60 + i * (bw2 + g2)
        out.append(box(x, y + 66, bw2, 112, k or kind, t, ls, title_size=13.5, size=11.5))
        if i < n - 1:
            out.append(arrow([(x + bw2, y + 122), (x + bw2 + g2, y + 122)]))
    return "\n".join(out), 60, bw2, g2

# lane A: chat enquiry
ya = 260
items = [("Question", ["student / staff / visitor", "asks in chat", "> user_message", "(restricted)"], "user"),
         ("Screen", ["context_agent: who and", "what; safety_agent:", "injection, PII, risk,", "urgent > Pub/Sub alert"], None),
         ("Route", ["faq_agent: exact FAQ;", "intent_router: department", "hypotheses (competing", "ones kept)"], None),
         ("Gather evidence", ["department agents search", "approved knowledge;", "supervisor delegates", "parts in parallel (A2A)"], None),
         ("Draft and verify", ["composer drafts a cited", "answer; verifier checks", "sources, audience,", "freshness, support"], None),
         ("Decide", ["escalation_agent: answer,", "raise a case, or hand", "off to live staff", "> 'final'"], "bb"),
         ("Staff loop", ["case lands in the right", "department queue with", "its category; staff reply", "reaches the student"], "user")]
s, lx0, bw2, g2 = lane(ya, "A. Chat enquiry (domain: inquiry)", "Answers university questions from approved knowledge, or routes them to the right department.", items, "app")
b.append(s)
vx = lx0 + 4 * (bw2 + g2) + bw2 / 2; rx = lx0 + 3 * (bw2 + g2) + bw2 / 2
b.append(arrow([(vx, ya + 178), (vx, ya + 222), (rx, ya + 222), (rx, ya + 178)], dash=True))
b.append(label((vx + rx) / 2, ya + 240, "weak evidence: verifier requests a query rewrite > query_rewriter_agent > new epoch", 12, "middle"))

# lane B: academic early warning
yb = 540
items = [("Student case", ["academic_gateway writes", "student_context;", "Node.js agent adds", "the student record"], "user"),
         ("Observe", ["EngagementMonitorAgent:", "attendance 58%, mark 44,", "2 missing > publishes", "engagement alert"], None),
         ("Hypothesise", ["AcademicRiskAgent:", "'possible academic risk'", "(early-warning score);", "claim: at risk"], None),
         ("Add knowledge", ["AcademicPolicyAgent:", "matching academic-", "progress guidance and", "criteria met"], None),
         ("Assess (LangGraph)", ["AcademicStandingAgent,", "woken by the event,", "delegates 'analyze' over", "A2A, then assesses"], None),
         ("Recommend", ["InterventionAgent:", "refer to the advisor,", "study plan, Student", "Services if needed"], "bb"),
         ("Brief (CrewAI)", ["AdvisorBriefCrew:", "analyst + writer produce", "an SBAR brief for", "the advisor"], None)]
s, lx0, bw2, g2 = lane(yb, "B. Academic early warning (domain: academic)", "Spots students who may not be progressing; the result is a recommendation for their academic advisor, never an automated decision.", items, "app")
b.append(s)
ax = lx0 + 4 * (bw2 + g2) + bw2 / 2; ox = lx0 + 1 * (bw2 + g2) + bw2 / 2
b.append(arrow([(ax, yb + 178), (ax, yb + 222), (ox, yb + 222), (ox, yb + 178)], dash=True))
b.append(label((ax + ox) / 2, yb + 240, "one weekly snapshot is not enough: request engagement_update > monitor adds the next checkpoint > epoch 2 > agents reconsider (v2)", 12, "middle"))
b.append(label(40, 822, "Every write goes through the Blackboard server over A2A with the agent's own credential, so each entry carries its author, version, the entries it was derived from and how the agent was activated.", 12.5))
open(f"{OUT}/pipeline.svg", "w").write(svg(W, 845, "\n".join(b), "Problem-solving pipeline"))
print("ok")
