'use strict';
/* Blackboard Console - live view of the Blackboard-on-A2A architecture. No build step, no framework. */
const $ = (s, r = document) => r.querySelector(s);
const main = $('#main');
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const enc = encodeURIComponent;
const TYPES = [['observation', 'Observations'], ['hypothesis', 'Hypotheses'], ['knowledge', 'Knowledge'],
               ['analysis', 'Analysis'], ['solution', 'Solutions']];
const S = {view: 'problems', pid: null, detail: null, overview: null, problems: [], tab: 'timeline', history: false,
           seen: new Set(), live: [], liveCount: 0, paused: false, filter: '', kindFilter: '', statusFilter: '',
           newKind: 'inquiry', ops: null, reloadTimer: null, listTimer: null};

async function api(path, body, method) {
  const opt = {method: method || (body === undefined ? 'GET' : 'POST'), credentials: 'same-origin', headers: {}};
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  let j; try { j = await r.json(); } catch { throw Object.assign(Error('Unexpected response from the server'), {status: r.status}); }
  if (!r.ok || j.ok === false) throw Object.assign(Error(j.error || 'Request failed'), {status: r.status, data: j});
  return j;
}
const ago = ts => { const s = Math.max(0, Date.now() / 1000 - ts); return s < 60 ? `${Math.round(s)} s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`; };
const clock = ts => new Date(ts * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit'});
const label = s => String(s || '').replace(/_/g, ' ');
const short = (s, n = 140) => { s = String(s ?? ''); return s.length > n ? s.slice(0, n - 1) + '…' : s; };
const json = o => esc(JSON.stringify(o, null, 2));

/* ------------------------------------------------------------------ summaries of contributions */
const ISSUES = {has_evidence: 'no verified evidence', score_ok: 'evidence too weak', audience_ok: 'source not approved for this audience',
  current: 'source past its review date', supported: 'answer not supported by the evidence', no_unsupported_contacts: 'unsupported contact details',
  all_parts_verified: 'some parts unverified'};
const cap = s => { s = String(s || ''); return s.charAt(0).toUpperCase() + s.slice(1); };
function summarize(e) {
  const d = e.data || {}, t = e.topic;
  if (t === 'engagement' || t === 'engagement_update') return `Attendance ${d.attendance_pct}%, average mark ${d.avg_mark}, ${d.missing_assessments} missing, ${d.lms_logins_week} LMS logins${d.absence_reason && d.absence_reason !== 'none' ? ` (${d.absence_reason})` : ''}`;
  if (t === 'student_context') return `${d.student_id}: year ${d.student?.year ?? '?'} ${d.student?.programme || ''}${(d.student?.risk_factors || []).length ? ', ' + d.student.risk_factors.join(', ') : ''}`;
  if (t === 'student_record') return `GPA ${d.cumulative_gpa ?? '?'}, ${d.credits_completed ?? '?'} credits${(d.flags || []).length ? ', ' + d.flags.join(', ') : ''}`;
  if (t === 'user_message') return d.text || (d.redacted ? 'restricted' : '');
  if (t === 'context') return `${d.audience} asking (${d.language})${d.follow_up ? ', follow-up resolved' : ''}: ${d.standalone || d.text}`;
  if (t === 'safety') return ['injection', 'urgent', 'restricted'].filter(k => d[k]).join(', ') || `clean, risk ${d.risk?.risk_level || 'low'}`;
  if (t === 'dept_route') return `${d.mode} mode: ${(d.departments || []).map(label).join(', ') || 'no department'}${d.widened ? ' (widened)' : ''}`;
  if (t === 'dept_candidate') return `${d.name || d.department} (p ${d.p})`;
  if (t === 'handoff_intent') return `${d.mode}: ${d.reason} → ${label(d.department)}`;
  if (t === 'evidence' || t === 'web_evidence' || t.startsWith('task_')) return `${d.department_name || label(d.department) || d.agent || 'website'}: ${(d.passages || []).length} passages, best score ${(+d.best_score || 0).toFixed(2)}${d.query ? ` for "${short(d.query, 60)}"` : ''}`;
  if (t === 'links') return `${(d.links || []).length} official pages`;
  if (t === 'faq_match') return `${d.id}: ${d.question}`;
  if (t === 'answer_draft') return `${label(d.kind || d.type)}: ${d.answer || (d.no_evidence ? 'no sufficient evidence' : '')}`;
  if (t === 'grounding') return d.passed ? 'passed all checks' : `failed: ${(d.issues || []).map(i => ISSUES[i] || label(i)).join(', ')}`;
  if (t === 'supervisor_plan') return (d.tasks || []).map(x => `${x.id} → ${label(x.agent)}`).join('; ');
  if (t === 'supervisor_join') return (d.tasks || []).map(x => `${x.task}: ${x.verified_evidence ? 'verified' : 'missing'}`).join(', ');
  if (t === 'final' && d.verdict) return `${d.verdict}: ${(d.evidence || []).slice(0, 2).join('; ')}`;
  if (t === 'final' && d.verified !== undefined) return `${d.verified ? 'Verified' : 'Not verified'}: ${(d.reasons || []).slice(0, 2).join('; ')}`;
  if (t === 'id_card_ocr') return `Number ${d.student_number || '?'}, ${d.name || '?'}, QR ${d.qr_valid ? 'valid' : 'not valid'}`;
  if (t === 'id_card_image') return `Card image for ${d.claimed_user?.username || '?'} (${d.purpose || 'verify'})`;
  if (t === 'final') return `${label(d.decision?.kind)}: ${d.answer || d.message || d.verdict || ''}`;
  if (t === 'risk_hypothesis') return `${d.summary} (${d.risk_level}, early-warning score ${d.ews})`;
  if (t === 'policy_knowledge') return (d.guidance || []).map(g => g.title).join('; ');
  if (t === 'standing_assessment') return `${d.headline}${d.sufficient ? '' : ' (provisional)'}`;
  if (t === 'standing_hypothesis') return d.summary;
  if (t === 'intervention') return `${d.headline} (${d.urgency})`;
  if (t === 'advisor_brief') return `Advisor brief via ${d.framework}`;
  if (e.knowledge_type === 'request') return `Needs ${d.need}: ${d.reason}`;
  if (d.summary || d.headline || d.answer) return d.summary || d.headline || d.answer;
  return Object.entries(d).filter(([k]) => k !== 'claim').slice(0, 3).map(([k, v]) => `${label(k)}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join('; ');
}

/* ------------------------------------------------------------------ shell / routing */
function setNav() {
  document.querySelectorAll('#nav a').forEach(a => a.classList.toggle('on', a.dataset.v === S.view));
}
function topo() {
  const o = S.overview; if (!o) return;
  $('#n-problems').textContent = o.problems; $('#n-agents').textContent = o.agents;
  $('#topo').innerHTML = `
    <div><span><i class="live-dot ${S.sse ? 'on' : ''}"></i>Live events</span><b>${S.sse ? 'connected' : 'offline'}</b></div>
    <div><span>A2A transport</span><b title="${esc(o.topology.a2a_mode)}">${esc(o.topology.a2a_mode)}</b></div>
    <div><span>Blackboard</span><b title="${esc(o.topology.blackboard)}">${esc(o.topology.blackboard)}</b></div>
    <div><span>Pub/Sub</span><b title="${esc(o.topology.pubsub)}">${esc(o.topology.pubsub)}</b></div>
    <div><span>Local LLM</span><b>${o.llm?.available ? 'Ollama online' : 'off (deterministic)'}</b></div>`;
}
async function loadOverview() {
  try { S.overview = await api('/api/console/overview'); topo(); return true; }
  catch (x) { if (x.status === 403) gate(); else main.innerHTML = `<div class="error">${esc(x.message)}</div>`; return false; }
}
function gate() {
  main.innerHTML = `<div class="gate panel"><h1>Sign in to open the console</h1>
    <p class="muted">The console shows every contribution, agent and message in the system, so it is limited to staff and administrators.
    Use the demo administrator account <code>A00001</code> / <code>Admin@12345</code>.</p>
    <p><a class="btn primary" href="/login.html">Go to sign in</a></p></div>`;
}
async function route() {
  const h = location.hash.replace(/^#\/?/, '') || 'problems';
  const [view, ...rest] = h.split('/');
  S.view = view === 'problem' ? 'problems' : view;
  S.pid = view === 'problem' ? decodeURIComponent(rest.join('/')) : null;
  setNav();
  if (!S.overview && !(await loadOverview())) return;
  if (S.view === 'problems') return S.pid ? showProblem(S.pid, true) : showProblems();
  if (S.view === 'agents') return showAgents();
  if (S.view === 'events') return showEvents();
  if (S.view === 'operations') return showOperations();
  if (S.view === 'architecture') return showArchitecture();
  showProblems();
}

/* ------------------------------------------------------------------ problems */
async function loadProblems() {
  const q = new URLSearchParams({limit: 120}); if (S.kindFilter) q.set('kind', S.kindFilter); if (S.statusFilter) q.set('status', S.statusFilter);
  S.problems = (await api('/api/console/problems?' + q)).problems;
}
function problemList() {
  if (!S.problems.length) return `<div class="panel muted">No problems yet. Start one with the form - try a UOWD question or the early-warning case <b>STUDENT-1001</b>.</div>`;
  return `<div class="plist">${S.problems.map(p => `<a href="#/problem/${enc(p.problem_id)}" ${p.problem_id === S.pid ? 'aria-current="page" style="background:#eef3ee"' : ''}>
    <span class="t"><span class="id">${esc(p.problem_id)}</span><span class="status ${esc(p.status)}">${p.running ? 'solving' : label(p.status)}</span></span>
    <span class="title">${esc(p.title || p.summary)}</span>
    <span class="kind">${({academic: 'Academic early warning', identity: 'ID card check', document: 'Certificate check', graduation: 'Graduation verification'})[p.kind] || 'UOWD enquiry'}, ${p.cycles || 0} cycles, epoch ${(p.epoch || 0) + 1}, ${ago(p.created_at)}</span></a>`).join('')}</div>`;
}
async function showProblems() {
  try { await loadProblems(); } catch (x) { main.innerHTML = `<div class="error">${esc(x.message)}</div>`; return; }
  main.innerHTML = `<div class="head"><div><h1>Problems on the Blackboard</h1>
    <p>Each problem is solved by independent agents that read and contribute to a shared Blackboard. The controller decides who acts next,
    iterates when agents ask for more information, and closes the problem when enough knowledge has accumulated.</p></div></div>
    <div class="split"><div>${filters()}${problemList()}</div><div id="newform">${newForm()}</div></div>`;
  bindFilters(); bindNewForm();
}
function filters() {
  return `<div class="filters"><select id="fkind" aria-label="Filter by domain"><option value="">All domains</option>
    <option value="inquiry" ${S.kindFilter === 'inquiry' ? 'selected' : ''}>UOWD enquiries</option><option value="academic" ${S.kindFilter === 'academic' ? 'selected' : ''}>Academic early warning</option><option value="identity" ${S.kindFilter === 'identity' ? 'selected' : ''}>ID card checks</option><option value="document" ${S.kindFilter === 'document' ? 'selected' : ''}>Certificate checks</option><option value="graduation" ${S.kindFilter === 'graduation' ? 'selected' : ''}>Graduation verification</option></select>
    <select id="fstatus" aria-label="Filter by status"><option value="">Any status</option>${['solving', 'solved', 'needs_human', 'needs_input', 'escalated', 'partial', 'unresolved'].map(s => `<option value="${s}" ${S.statusFilter === s ? 'selected' : ''}>${label(s)}</option>`).join('')}</select></div>`;
}
function bindFilters() {
  $('#fkind').onchange = e => { S.kindFilter = e.target.value; S.pid ? showProblem(S.pid, true) : showProblems(); };
  $('#fstatus').onchange = e => { S.statusFilter = e.target.value; S.pid ? showProblem(S.pid, true) : showProblems(); };
}
const SAMPLES = ["How do I submit an appeal and can I pay my master's fees in instalments?", 'What time does the library open on Sunday?',
  'How can students get IT support?', 'How can I file an appeal about Martian meteorites and receive a tuition refund in moon coins?',
  'I want to speak to Registry staff', 'Please change my grade in CSCI235 to an A'];
function newForm() {
  const k = S.newKind;
  return `<div class="panel"><h2>Start a problem</h2>
    <div class="seg" role="group" aria-label="Problem domain" style="margin-top:12px">
      <button type="button" data-k="inquiry" class="${k === 'inquiry' ? 'on' : ''}">UOWD enquiry</button>
      <button type="button" data-k="academic" class="${k === 'academic' ? 'on' : ''}">Academic early warning</button></div>
    <form id="nf">${k === 'inquiry' ? `
      <label for="nq">Question from a student, staff member or visitor</label><textarea id="nq" rows="3" required></textarea>
      <div class="samples">${SAMPLES.map(s => `<button type="button" data-s="${esc(s)}">${esc(short(s, 48))}</button>`).join('')}</div>
      <label for="naud">Asked by</label><select id="naud"><option value="student">a signed-in student (demo profile 1122334)</option><option value="visitor">a visitor</option><option value="staff">a staff member (demo profile S10002)</option></select>`
    : `<p class="muted small" style="margin:10px 0 0">Spots students who may not be progressing, from simulated attendance, marks, missing work and online-learning activity. The result is a recommendation for the student's academic advisor, never an automated decision.</p>
      <label for="nsc">Student</label><select id="nsc"></select>
      <details style="margin-top:10px"><summary>Or enter your own figures</summary>
        <div class="grid2"><div><label for="att">Attendance (%)</label><input id="att" type="number" min="0" max="100" placeholder="58"></div>
        <div><label for="mark">Average mark</label><input id="mark" type="number" min="0" max="100" placeholder="44"></div>
        <div><label for="miss">Missing assessments</label><input id="miss" type="number" min="0" max="20" placeholder="2"></div>
        <div><label for="lms">LMS logins this week</label><input id="lms" type="number" min="0" max="100" placeholder="1"></div>
        <div><label for="absr">Approved absence?</label><select id="absr"><option value="none">no</option><option value="approved internship placement week">internship placement</option><option value="approved field trip">field trip</option></select></div>
        <div><label for="att2">Next-checkpoint attendance (optional)</label><input id="att2" type="number" min="0" max="100" placeholder="55"></div>
        <div><label for="mark2">Next-checkpoint mark</label><input id="mark2" type="number" min="0" max="100" placeholder="42"></div></div>
        <label for="conc">Concerns raised at the checkpoint (comma separated)</label><input id="conc" placeholder="feels overwhelmed">
      </details>`}
      <div id="nferr" class="error hidden"></div>
      <p style="margin:14px 0 0"><button class="btn primary">Start solving</button></p></form></div>`;
}
async function bindNewForm() {
  document.querySelectorAll('.seg button').forEach(b => b.onclick = () => { S.newKind = b.dataset.k; $('#newform').innerHTML = newForm(); bindNewForm(); });
  document.querySelectorAll('[data-s]').forEach(b => b.onclick = () => { $('#nq').value = b.dataset.s; $('#nq').focus(); });
  if ($('#nsc')) {
    const sc = (await api('/api/console/scenarios')).scenarios;
    $('#nsc').innerHTML = sc.map(s => `<option value="${esc(s.student_id)}">${esc(s.student_id)}: ${esc(s.label)}</option>`).join('');
  }
  $('#nf').onsubmit = async ev => {
    ev.preventDefault();
    const err = $('#nferr'); err.classList.add('hidden');
    let body;
    if (S.newKind === 'inquiry') body = {kind: 'inquiry', question: $('#nq').value, audience: $('#naud').value};
    else if ($('#att').value) {
      const r = [{attendance_pct: +$('#att').value, avg_mark: +($('#mark').value || 0), missing_assessments: +($('#miss').value || 0), lms_logins_week: +($('#lms').value || 0), absence_reason: $('#absr').value, context: 'entered in console'}];
      if ($('#att2').value) r.push({attendance_pct: +$('#att2').value, avg_mark: +($('#mark2').value || $('#mark').value || 0), missing_assessments: +($('#miss').value || 0), lms_logins_week: +($('#lms').value || 0), absence_reason: 'none', concerns: $('#conc').value, context: 'next checkpoint entered in console'});
      body = {kind: 'academic', custom: {student: {}, snapshots: r}};
    } else body = {kind: 'academic', student_id: $('#nsc').value};
    try { const r = await api('/api/console/problems', body); location.hash = '#/problem/' + enc(r.problem_id); }
    catch (x) { err.textContent = x.message; err.classList.remove('hidden'); }
  };
}

/* ------------------------------------------------------------------ problem detail */
async function showProblem(pid, full) {
  let d;
  try { d = await api('/api/console/problems/' + enc(pid)); }
  catch (x) { main.innerHTML = `<div class="error">${esc(x.message)}</div><p><a href="#/problems">Back to problems</a></p>`; return; }
  const first = !S.detail || S.detail.snapshot.problem.problem_id !== pid;
  S.detail = d;
  if (first) { S.seen = new Set(d.snapshot.entries.map(e => e.entry_id)); }
  if (full || first || !$('#pview')) {
    try { await loadProblems(); } catch {}
    main.innerHTML = `<div class="split pv"><div>${filters()}${problemList()}</div><div><a class="backlink" href="#/problems">All problems</a><div id="pview"></div></div></div>`;
    bindFilters();
  } else {
    const list = main.querySelector('.plist'); if (list) list.outerHTML = problemList();
  }
  renderProblem();
}
function renderProblem() {
  const d = S.detail, snap = d.snapshot, p = snap.problem, st = snap.status;
  const entries = snap.entries, heads = entries.filter(e => e.status !== 'superseded');
  const versions = {}; entries.forEach(e => versions[e.lineage_id] = (versions[e.lineage_id] || 0) + 1);
  const contested = new Set(snap.conflicts.filter(c => c.status === 'open').flatMap(c => c.lineages));
  const comp = p.completion;
  const crit = comp?.criteria || [];
  const shown = S.history ? entries : heads;
  const fresh = new Set(); entries.forEach(e => { if (!S.seen.has(e.entry_id)) { fresh.add(e.entry_id); S.seen.add(e.entry_id); } });
  const card = e => {
    const tags = [];
    if (e.status !== 'active') tags.push(`<span class="tag ${esc(e.status)}">${label(e.status)}</span>`);
    if (contested.has(e.lineage_id)) tags.push('<span class="tag contested">contested</span>');
    if (e.context?.via === 'pubsub') tags.push('<span class="tag pubsub">woken by event</span>');
    if (e.context?.request_id) tags.push('<span class="tag">answers a request</span>');
    if (e.sensitivity === 'restricted') tags.push('<span class="tag restricted">restricted</span>');
    if (versions[e.lineage_id] > 1 && e.status !== 'superseded') tags.push(`<span class="tag">${versions[e.lineage_id] - 1} earlier version${versions[e.lineage_id] > 2 ? 's' : ''}</span>`);
    const c = e.confidence == null ? '' : `<div class="conf" title="confidence ${(+e.confidence).toFixed(2)}"><i style="width:${Math.round(e.confidence * 100)}%"></i></div>`;
    return `<button class="card ${e.status === 'rejected' ? 'rejected' : ''} ${fresh.has(e.entry_id) && !S.firstPaint ? 'fresh' : ''}" style="--k:var(--c-${e.knowledge_type})" data-e="${esc(e.entry_id)}">
      <span class="row"><span title="${esc(e.source_agent)}">${esc(e.source_agent)}</span><span>v${e.version} e${e.epoch + 1}</span></span>
      <span class="topic">${esc(label(e.topic))}</span><span class="sum">${esc(short(summarize(e), 220))}</span>
      ${tags.length ? `<span class="tags">${tags.join('')}</span>` : ''}${c}</button>`;
  };
  const cols = TYPES.map(([k, t]) => { const list = shown.filter(e => e.knowledge_type === k);
    return `<section class="col ${k}" aria-label="${t}"><h3>${t} <span>${list.length}</span></h3>${list.map(card).join('') || '<p class="empty-col">Nothing contributed yet</p>'}</section>`; }).join('');
  const reqs = entries.filter(e => e.knowledge_type === 'request' && e.status !== 'superseded');
  const ctrl = entries.filter(e => e.knowledge_type === 'control' && e.source_agent === 'controller').slice(-5).reverse();
  const final = heads.filter(e => e.topic === d.domain.final_topic && e.knowledge_type === 'solution').pop();
  const running = d.running || ['open', 'solving'].includes(p.status);
  $('#pview').innerHTML = `
    <div class="phead"><div><h1>${esc(p.title || p.problem_id)}</h1>
      <div class="meta"><span class="mono">${esc(p.problem_id)}</span><span class="status ${esc(running ? 'solving' : p.status)}">${running ? 'solving' + (d.live ? ` (cycle ${d.live.cycle}: ${esc(short(d.live.state, 40))})` : '') : label(p.status)}</span>
      <span>${esc(d.domain.title)}</span><span>opened by ${esc(p.created_by)} ${ago(p.created_at)}</span></div></div>
      <div class="counters"><div><b>${st.cycles}</b><span>cycles</span></div><div><b>${st.epoch + 1}</b><span>epochs</span></div>
        <div><b>${st.entry_count}</b><span>live entries</span></div><div><b>${st.revisions}</b><span>revisions</span></div><div><b>${st.contributors.length}</b><span>contributors</span></div></div>
      ${crit.length ? `<div class="crit" aria-label="Completion criteria">${crit.map(c => `<span class="${c.met ? 'met' : ''}" title="${esc(c.detail)}"><i></i>${esc(c.criterion)}</span>`).join('')}</div>`
        : `<div class="crit muted">Completion criteria: ${esc(d.domain.criteria.join('; '))}</div>`}
    </div>
    ${finalPanel(final, p, running)}
    <div class="board" aria-label="Shared Blackboard">
      <div class="board-top"><h2>Shared Blackboard</h2><span class="hint">Select a contribution to see its data, provenance and version history.</span>
        <label><input type="checkbox" id="hist" ${S.history ? 'checked' : ''}> Show superseded versions</label></div>
      <div class="cols">${cols}</div>
      <div class="ledge">
        <div><h3>Requests for more information</h3>${reqs.map(r => `<button class="item" data-e="${esc(r.entry_id)}"><span class="req">${esc(r.source_agent)} needs <b>${esc(label(r.data.need))}</b></span><span>${label(r.status)}</span></button>`).join('') || '<p class="empty-col">No agent has asked for more information</p>'}</div>
        <div><h3>Latest controller decisions</h3>${ctrl.map(c => `<button class="item" data-e="${esc(c.entry_id)}"><span>${esc(controlLine(c))}</span><span>cycle ${c.data.cycle ?? c.data.cycles ?? '-'}</span></button>`).join('') || '<p class="empty-col">The controller has not started</p>'}</div>
      </div>
    </div>
    ${iterateForm(d, running)}
    <div class="tabs" role="tablist">${[['timeline', 'Iteration timeline', ''], ['tasks', 'A2A tasks and messages', d.tasks.length], ['events', 'Pub/Sub events', d.events.length],
      ['conflicts', 'Competing contributions', snap.conflicts.length], ['audit', 'Audit log', snap.audit.length]].map(([k, t, n]) => `<button role="tab" data-t="${k}" class="${S.tab === k ? 'on' : ''}" aria-selected="${S.tab === k}">${t}${n !== '' ? `<span>${n}</span>` : ''}</button>`).join('')}</div>
    <div class="tabpane" id="tabpane">${tabContent()}</div>`;
  S.firstPaint = false;
  $('#hist').onchange = e => { S.history = e.target.checked; renderProblem(); };
  document.querySelectorAll('[data-e]').forEach(b => b.onclick = () => openEntry(b.dataset.e));
  document.querySelectorAll('[data-t]').forEach(b => b.onclick = () => { S.tab = b.dataset.t; renderProblem(); });
  bindIterate(); bindConflicts();
}
function controlLine(c) {
  const d = c.data;
  if (c.topic === 'agenda') return d.decision === 'new_epoch' ? `New epoch: ${short(d.why, 70)}` : `${label(d.decision)}: ${(d.activate || []).join(', ')}`;
  if (c.topic === 'sufficiency') return d.sufficient ? 'Sufficient knowledge accumulated' : `Not yet sufficient (${(d.criteria || []).filter(x => !x.met).length} criteria open)`;
  if (c.topic === 'completion') return `Completed: ${label(d.status)} (${d.reason})`;
  return c.topic;
}
function finalPanel(final, p, running) {
  if (!final && p.kind === 'identity') { return `<div class="final"><h2>ID card checked</h2><p class="muted" style="margin:4px 0 0">The OCR agent read the card and checked its signed QR code (see the observation below). A live face check, when used, runs as a separate linked problem.</p></div>`; }
  if (!final) return `<div class="final pending"><h2>${running ? 'Working on it' : 'No final solution'}</h2><p class="muted" style="margin:4px 0 0">${running ? 'Agents are contributing to the Blackboard. This view updates as events arrive.' : 'The controller closed this problem without a final solution.'}</p></div>`;
  const d = final.data;
  if (p.kind === 'document' && d.verdict) return `<div class="final"><h2>${esc(d.verdict)}</h2><p>${esc(d.next_step || '')}</p><ul>${(d.evidence || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul><div class="fmeta">${d.ticket ? `Registry review case ${esc(d.ticket)} raised. ` : ''}Proposed by ${esc(final.source_agent)}, ${label(final.status)}${final.status_by ? ' by ' + esc(final.status_by) : ''}.</div></div>`;
  if (p.kind === 'identity' && d.verified !== undefined) return `<div class="final"><h2>${d.verified ? 'Identity verified' : 'Identity not verified'}</h2><ul>${(d.reasons || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul><div class="fmeta">Proposed by ${esc(final.source_agent)}, ${label(final.status)}.</div></div>`;
  if (p.kind === 'graduation') { const dis = d.disclosed || {}; return `<div class="final"><h2>${esc(cap(label(d.status || 'reply')))}</h2><p>${esc(d.message || '')}</p>${Object.keys(dis).length ? `<ul><li>Graduated: yes</li><li>Award: ${esc(dis.award)}</li><li>Conferral date: ${esc(dis.conferral_date)}</li></ul>` : '<p class="muted">Nothing disclosed to the employer.</p>'}<div class="fmeta">Reply for the employer, proposed by ${esc(final.source_agent)}, ${label(final.status)}.</div></div>`; }
  if (p.kind === 'academic') return `<div class="final"><h2>${esc(d.headline)}</h2>
    <ul>${(d.actions || []).map(a => `<li>${esc(a)}</li>`).join('')}</ul>
    <div class="fmeta">Urgency: ${esc(d.urgency)}. Based on: ${esc(d.based_on || '-')}. ${esc(d.disclaimer || '')}<br>Proposed by ${esc(final.source_agent)}, ${label(final.status)}${final.status_by ? ' by ' + esc(final.status_by) : ''}.</div></div>`;
  const dec = d.decision || {};
  return `<div class="final"><h2>${esc(cap(label(dec.kind || 'answer')))}${dec.department ? ` for ${esc(d.department?.name || label(dec.department))}` : ''}</h2>
    <div class="answer">${esc((d.answer || '').replace(/\*\*/g, ''))}</div>
    ${(d.steps || []).length ? `<ol>${d.steps.map(s => `<li>${esc(s)}</li>`).join('')}</ol>` : ''}
    <div class="fmeta">${(d.citations || []).length ? 'Sources: ' + d.citations.map(c => esc(c.id)).join(', ') + '. ' : ''}${d.ticket ? `Case ${esc(d.ticket.id)} raised. ` : ''}Status ${label(d.status)}. Proposed by ${esc(final.source_agent)}, ${label(final.status)}${final.status_by ? ' by ' + esc(final.status_by) : ''}.</div></div>`;
}
function iterateForm(d, running) {
  if (!d.providers.length) return '';
  return `<form id="itf" class="panel" style="margin-top:14px;display:flex;gap:10px;align-items:end;flex-wrap:wrap">
    <div style="flex:0 0 220px"><label for="itneed" style="margin-top:0">Ask the agents for more</label><select id="itneed">${d.providers.map(n => `<option>${esc(n)}</option>`).join('')}</select></div>
    <div style="flex:1 1 260px"><label for="itwhy" style="margin-top:0">Reason</label><input id="itwhy" placeholder="e.g. advisor wants the next checkpoint figures"></div>
    <button class="btn" ${running ? 'disabled' : ''}>Post request and iterate</button><span id="iterr" class="bad small"></span></form>`;
}
function bindIterate() {
  const f = $('#itf'); if (!f) return;
  f.onsubmit = async ev => { ev.preventDefault();
    try { await api(`/api/console/problems/${enc(S.pid)}/iterate`, {need: $('#itneed').value, reason: $('#itwhy').value}); setTimeout(() => showProblem(S.pid), 300); }
    catch (x) { $('#iterr').textContent = x.message; } };
}

/* tabs */
function tabContent() {
  const d = S.detail;
  if (S.tab === 'tasks') return tasksTab(d);
  if (S.tab === 'events') return eventsTable(d.events, false);
  if (S.tab === 'conflicts') return conflictsTab(d);
  if (S.tab === 'audit') return `<table><thead><tr><th>Time</th><th>Principal</th><th>Action</th><th>Entry</th><th>Detail</th></tr></thead><tbody>${d.snapshot.audit.map(a => `<tr><td class="mono">${clock(a.created_at)}</td><td>${esc(a.agent)}</td><td class="${/denied|rejected/.test(a.action) ? 'bad' : ''}">${esc(label(a.action))}</td><td class="mono">${esc(a.entry_id || '')}</td><td class="mono">${esc(short(JSON.stringify(a.detail || {}), 160))}</td></tr>`).join('')}</tbody></table>`;
  return timelineTab(d);
}
function timelineTab(d) {
  const snap = d.snapshot, t0 = snap.problem.created_at, rel = ts => `+${((ts - t0)).toFixed(2)}s`;
  const items = [];
  const ctlTasks = d.tasks.filter(t => t.sender === 'controller');
  snap.entries.filter(e => e.knowledge_type === 'control' && e.source_agent === 'controller' && e.status !== 'superseded').forEach(c => {
    const x = c.data;
    if (c.topic === 'agenda') {
      if (x.decision === 'new_epoch') items.push({ts: c.created_at, epoch: x.epoch, html: `<div class="ev request"><span class="t">${rel(c.created_at)}</span><span class="what">Controller opens epoch ${x.epoch + 1}</span><div class="why">${esc(x.why)}</div></div>`});
      else {
        const res = (x.activate || []).map(a => { const t = ctlTasks.find(t => t.agent === a && t.created_at >= c.created_at - 0.01 && !t._used); if (t) t._used = true; return [a, t]; });
        items.push({ts: c.created_at, epoch: x.epoch, html: `<div class="ev"><span class="t">${rel(c.created_at)}</span><span class="what">Cycle ${x.cycle}: ${esc(label(x.decision))}</span>
          <div>${res.map(([a, t]) => `<div><span class="agentchip">${esc(a)}</span>${t ? `<span class="${t.state === 'completed' ? (t.skipped ? 'warn' : 'ok') : 'bad'} small">${esc(short(t.note || t.state, 150))}</span> <span class="muted small">${t.duration_ms ?? ''} ms</span>` : ''}</div>`).join('')}</div>
          <div class="why">${esc([].concat(x.why || []).join(' | '))}</div></div>`});
      }
    } else if (c.topic === 'sufficiency') items.push({ts: c.created_at, epoch: x.epoch, html: `<div class="ev ${x.sufficient ? 'done' : ''}"><span class="t">${rel(c.created_at)}</span><span class="what">Sufficiency check: ${x.sufficient ? 'met' : 'not met'}</span><div class="why">${(x.criteria || []).filter(i => !i.met).map(i => esc(i.criterion + ' (' + i.detail + ')')).join('; ') || 'all criteria met'}</div></div>`});
    else if (c.topic === 'completion') items.push({ts: c.created_at, epoch: (x.epochs || 1) - 1, html: `<div class="ev done"><span class="t">${rel(c.created_at)}</span><span class="what">Problem solving completed: ${esc(label(x.status))}</span><div class="why">${esc(x.reason)}; ${x.cycles} cycles, ${x.activations} scheduled activations, ${x.latency_ms} ms</div></div>`});
  });
  d.tasks.filter(t => t.sender !== 'controller').forEach(t => {
    const pubsub = t.sender === t.agent;
    items.push({ts: t.created_at, html: `<div class="ev ${pubsub ? 'pubsub' : 'delegation'}"><span class="t">${rel(t.created_at)}</span><span class="what">${pubsub ? `${esc(t.agent)} woke up from a Pub/Sub event` : `${esc(t.sender)} delegated "${esc(t.action)}" to ${esc(t.agent)} over A2A`}</span><div class="why ${t.skipped ? 'warn' : ''}">${esc(short(t.note || t.state, 200))}${t.duration_ms ? ` (${t.duration_ms} ms)` : ''}</div></div>`});
  });
  snap.entries.filter(e => e.knowledge_type === 'request').forEach(r => {
    items.push({ts: r.created_at, epoch: r.epoch, html: `<div class="ev request"><span class="t">${rel(r.created_at)}</span><span class="what">${esc(r.source_agent)} requests "${esc(r.data.need)}"</span><div class="why">${esc(r.data.reason)}${r.status_reason ? ` - ${esc(r.status_reason)}` : ''}</div></div>`});
  });
  items.sort((a, b) => a.ts - b.ts);
  let ep = -1, last = 0;
  const html = items.map(i => { let pre = ''; const e = i.epoch ?? last; last = e;
    if (e !== ep) { ep = e; pre = `<div class="ep"><b>Epoch ${e + 1}</b><span class="muted small">${e === 0 ? 'first pass' : 'reconsidering with new knowledge'}</span></div>`; } return pre + i.html; }).join('');
  return html ? `<div class="tl">${html}</div>` : '<p class="muted">The controller has not run yet.</p>';
}
function tasksTab(d) {
  const tasks = d.tasks.map(t => `<tr><td class="mono">${clock(t.created_at)}</td><td>${esc(t.sender)}</td><td>${esc(t.agent)}</td><td>${esc(t.action)}${t.blocking ? '' : ' <span class="muted small">(non-blocking)</span>'}</td>
    <td class="${t.state === 'completed' ? 'ok' : t.state === 'failed' ? 'bad' : 'warn'}">${esc(t.state)}${t.skipped ? ' (claim held)' : ''}</td><td>${t.duration_ms ?? ''}</td><td class="small">${esc(short(t.note || (t.error && t.error.message) || '', 140))}</td></tr>`).join('');
  const calls = d.calls.filter(c => c.to === 'blackboard').slice(-120).reverse().map(c => `<tr><td class="mono">${clock(c.ts)}</td><td>${esc(c.from)}</td><td>${esc(c.action)}</td><td class="${c.ok ? 'ok' : 'bad'}">${c.ok ? 'ok' : esc(c.error || 'failed')}</td><td>${c.ms}</td><td>${esc(c.transport || '')}</td></tr>`).join('');
  return `<h3 style="margin-bottom:8px">Agent tasks (A2A message/send)</h3>
    <p class="muted small" style="margin-top:0">Activations from the controller, self-activations after a Pub/Sub event, and direct delegations between agents.</p>
    <table><thead><tr><th>Time</th><th>From</th><th>To</th><th>Action</th><th>State</th><th>ms</th><th>Result</th></tr></thead><tbody>${tasks || '<tr><td colspan="7" class="muted">No tasks</td></tr>'}</tbody></table>
    <h3 style="margin:22px 0 8px">Blackboard operations (most recent first)</h3>
    <table><thead><tr><th>Time</th><th>Caller</th><th>Operation</th><th>Result</th><th>ms</th><th>Transport</th></tr></thead><tbody>${calls || '<tr><td colspan="6" class="muted">Operation log is kept in memory and resets when the server restarts.</td></tr>'}</tbody></table>`;
}
function evClass(t) { return t.startsWith('bb.') ? 'bb' : t.startsWith('a2a.') ? 'a2a' : t.startsWith('controller') ? '' : 'domain'; }
function evText(e) { const p = e.payload || {};
  if (p.entry) return `${p.entry.source_agent}: ${p.entry.knowledge_type}/${p.entry.topic} v${p.entry.version}${p.to ? ' → ' + p.to : ''}`;
  if (e.topic.startsWith('a2a.task')) return `${p.sender} → ${p.agent}: ${p.action}${p.note ? ' - ' + p.note : ''}`;
  return Object.entries(p).filter(([k]) => k !== 'problem_id').map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : v}`).join(', '); }
function eventsTable(list, withPid) {
  if (!list.length) return '<p class="muted">No events yet.</p>';
  return `<div class="evlist">${list.map(e => `<div class="evrow ${evClass(e.topic)}"><span class="mono muted">${e.seq ?? ''}</span><span class="topic">${esc(e.topic)}</span><span class="small">${esc(e.publisher)}${withPid && e.problem_id ? `<br><a href="#/problem/${enc(e.problem_id)}">${esc(e.problem_id)}</a>` : ''}</span><span class="small">${esc(short(evText(e), 220))}</span></div>`).join('')}</div>`;
}
function conflictsTab(d) {
  const cs = d.snapshot.conflicts;
  if (!cs.length) return `<p class="muted">No competing contributions. When two agents assert different values for the same claim, both are kept here side by side - nothing is silently overwritten.</p>`;
  return cs.map(c => `<div class="conflict"><div style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap"><h3>${esc(c.claim_key)}</h3><span class="status ${c.status === 'open' ? 'needs_human' : 'solved'}">${esc(c.status)}</span></div>
    <p class="small muted" style="margin:4px 0 0">${esc(c.reason)}${c.resolution ? `<br>Resolution by ${esc(c.resolved_by)}: ${esc(c.resolution.decision)} - ${esc(c.resolution.rationale || '')}` : ''}</p>
    <div class="vs">${c.entries.map(e => `<div class="side ${esc(e.status)}"><b>${esc(e.source_agent)}</b> <span class="muted small">v${e.version}, ${label(e.status)}</span>
      <div>claims <b>${esc(JSON.stringify(e.claim?.value))}</b></div><div class="small">${esc(short(summarize(e), 160))}</div>
      ${c.status === 'open' ? `<p style="margin:8px 0 0"><button class="btn small" data-acc="${esc(c.conflict_id)}|${esc(e.entry_id)}">Accept this one</button></p>` : ''}</div>`).join('')}</div>
    ${c.status === 'open' ? `<p style="margin:10px 0 0;display:flex;gap:8px"><input id="why-${esc(c.conflict_id)}" placeholder="Rationale (required)"><button class="btn small" data-esc="${esc(c.conflict_id)}">Escalate</button></p>` : ''}</div>`).join('');
}
function bindConflicts() {
  const go = async (cid, body) => { body.rationale = ($('#why-' + CSS.escape(cid)) || {}).value || '';
    try { await api(`/api/console/problems/${enc(S.pid)}/conflicts/${enc(cid)}/resolve`, body); showProblem(S.pid); } catch (x) { alert(x.message); } };
  document.querySelectorAll('[data-acc]').forEach(b => b.onclick = () => { const [cid, eid] = b.dataset.acc.split('|'); go(cid, {decision: 'accept', winner_entry_id: eid}); });
  document.querySelectorAll('[data-esc]').forEach(b => b.onclick = () => go(b.dataset.esc, {decision: 'escalate'}));
}

/* drawer: data / provenance / versions */
async function openEntry(eid) {
  const e = S.detail.snapshot.entries.find(x => x.entry_id === eid); if (!e) return;
  const root = $('#drawer-root');
  const close = () => { root.innerHTML = ''; document.removeEventListener('keydown', onKey); };
  const onKey = ev => { if (ev.key === 'Escape') close(); };
  document.addEventListener('keydown', onKey);
  const ctx = e.context || {};
  const prov = [['Entry', e.entry_id], ['Lineage', e.lineage_id], ['Contributed by', e.source_agent + ' (authenticated A2A caller)'],
    ['Type / topic', `${e.knowledge_type} / ${e.topic}`], ['Version', e.version], ['Status', `${e.status}${e.status_reason ? ' - ' + e.status_reason : ''}${e.status_by ? ' (by ' + e.status_by + ')' : ''}`],
    ['Epoch', e.epoch + 1], ['Confidence', e.confidence ?? '-'], ['Created', new Date(e.created_at * 1000).toLocaleString()],
    ['Activated via', ctx.via || '-'], ['Activation reason', ctx.reason || '-'], ['Activation task', ctx.activation_task || '-'],
    ['Write task', ctx.a2a_task_id || '-'], ['A2A message', ctx.a2a_message_id || '-'], ['Transport', ctx.transport || '-'],
    ['Answers request', ctx.request_id || '-'], ['Pub/Sub event', ctx.event_seq ? `seq ${ctx.event_seq} from ${ctx.event_publisher || '?'}` : '-'],
    ['Claim', e.claim ? `${e.claim.key} = ${JSON.stringify(e.claim.value)}` : '-'], ['Sensitivity', e.sensitivity]];
  const derived = (e.derived_from || []).map(x => { const s = S.detail.snapshot.entries.find(y => y.entry_id === x); return `<button class="btn small" data-jump="${esc(x)}" style="margin:2px">${esc(s ? s.source_agent + ': ' + s.topic + ' v' + s.version : x)}</button>`; }).join('');
  root.innerHTML = `<div class="scrim"></div><aside class="drawer" role="dialog" aria-modal="true" aria-label="Contribution detail">
    <button class="btn small x" id="dx">Close</button><h2>${esc(label(e.topic))}</h2><p class="muted" style="margin:4px 0 0">${esc(e.knowledge_type)} contributed by ${esc(e.source_agent)}</p>
    <div class="tabs" id="dtabs"><button class="on" data-d="data">Data</button><button data-d="prov">Provenance</button><button data-d="ver">Version history</button></div>
    <div id="dpane" class="tabpane"></div></aside>`;
  const panes = {data: `<div class="json"><pre>${json(e.data)}</pre></div>`,
    prov: `<dl class="kv">${prov.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}<dt>Derived from</dt><dd>${derived || '-'}</dd></dl>`,
    ver: '<p class="muted">Loading versions…</p>'};
  const show = k => { $('#dpane').innerHTML = panes[k]; document.querySelectorAll('#dtabs button').forEach(b => b.classList.toggle('on', b.dataset.d === k));
    document.querySelectorAll('[data-jump]').forEach(b => b.onclick = () => openEntry(b.dataset.jump)); };
  document.querySelectorAll('#dtabs button').forEach(b => b.onclick = async () => {
    if (b.dataset.d === 'ver' && panes.ver.includes('Loading')) {
      try { const h = await api('/api/console/history/' + enc(e.lineage_id)); panes.ver = versionsHTML(h.versions); } catch (x) { panes.ver = `<div class="error">${esc(x.message)}</div>`; }
    }
    show(b.dataset.d); });
  show('data'); $('#dx').onclick = close; $('.scrim').onclick = close; $('#dx').focus();
}
function versionsHTML(vs) {
  return `<p class="muted small" style="margin-top:0">Every change is a new version. Earlier versions are kept as superseded, so the reasoning history is auditable.</p>` +
    vs.slice().reverse().map((v, i, arr) => { const prev = arr[i + 1];
      const changed = prev ? Object.keys({...prev.data, ...v.data}).filter(k => JSON.stringify(prev.data[k]) !== JSON.stringify(v.data[k])) : [];
      return `<div class="version ${v.status !== 'superseded' ? 'head' : ''}"><b>v${v.version}</b> by ${esc(v.source_agent)}, epoch ${v.epoch + 1}, ${esc(label(v.status))} <span class="muted small">${new Date(v.created_at * 1000).toLocaleTimeString()}</span>
        ${v.status_reason ? `<div class="small">${esc(v.status_reason)}</div>` : ''}
        ${prev ? `<div class="diff">Changed: ${changed.map(k => `<span class="chg">${esc(k)}</span>`).join(', ') || 'no data change'}</div>` : '<div class="diff">First version</div>'}
        <details><summary class="small">Data</summary><div class="json"><pre>${json(v.data)}</pre></div></details></div>`; }).join('');
}

/* ------------------------------------------------------------------ agents */
async function showAgents() {
  const d = await api('/api/console/agents');
  const groups = {academic: [], inquiry: [], verify: [], infra: []};
  d.agents.forEach(a => { const xb = a.card['x-blackboard'] || {}; const dom = (xb.domains || [])[0];
    (dom === 'academic' ? groups.academic : (dom === 'identity' || dom === 'document') ? groups.verify : dom === 'inquiry' && xb.role !== 'observer' ? groups.inquiry : groups.infra).push(a); });
  const trig = t => { if (!t || !Object.keys(t).length) return 'none (activated by requests, events or delegation)';
    const p = []; if (t.requires) p.push('requires ' + t.requires.join(', ')); if (t.absent) p.push('absent ' + t.absent.join(', '));
    if (t.contains) [].concat(t.contains).forEach(c => p.push(`${c.topic}.${c.path} ∈ ${JSON.stringify(c.value)}`)); if (t.no_open_requests) p.push('no open requests');
    p.push(`priority ${t.priority}`, t.epoch_scoped === false ? 'once per problem' : 'once per epoch'); return p.join('; '); };
  const cardH = a => { const c = a.card, xb = c['x-blackboard'] || {}, act = a.activity || {};
    return `<div class="agent"><h3><span>${esc(c.name)}</span><span class="state ${act.state === 'working' ? 'working' : ''}">${act.state || (c['x-location'] === 'remote' ? 'remote' : 'idle')}</span></h3>
      <div class="desc">${esc(c.description)}</div><dl>
      <dt>Role</dt><dd>${esc(xb.role || '-')}</dd><dt>Built with</dt><dd>${esc(xb.framework || xb.implementation || (c.name === 'blackboard' ? 'native Python' : '-'))}</dd><dt>Trigger</dt><dd>${esc(trig(xb.trigger))}</dd>
      ${(xb.provides || []).length ? `<dt>Provides</dt><dd>${esc(xb.provides.join(', '))}</dd>` : ''}${(xb.subscribes || []).length ? `<dt>Subscribes</dt><dd>${esc(xb.subscribes.join(', '))}</dd>` : ''}
      ${(xb.arbiter_for || []).length ? `<dt>Arbitrates</dt><dd>${esc(xb.arbiter_for.join(', '))}</dd>` : ''}
      <dt>May write</dt><dd>${esc((a.access.write || []).join(', ') || 'nothing')}${a.access.arbiter ? '; arbiter' : ''}${a.access.read_restricted ? '; reads restricted data' : ''}</dd>
      <dt>Skills</dt><dd>${esc((c.skills || []).map(s => s.id).join(', '))}</dd><dt>Models</dt><dd>${esc((xb.models || []).join('; ') || '-')}</dd>
      <dt>Tasks</dt><dd>${act.tasks || 0}${act.failed ? `, ${act.failed} failed` : ''}${act.last ? `, last ${ago(act.last.at)}` : ''}</dd>
      <dt>Card</dt><dd><a href="/a2a/${enc(c.name)}/.well-known/agent-card.json" target="_blank" rel="noopener">agent-card.json</a> (${esc(c['x-location'] || 'local')})</dd></dl></div>`; };
  main.innerHTML = `<div class="head"><div><h1>Agents</h1><p>Every agent is an independent A2A server with its own Agent Card. The controller schedules knowledge sources from the
    trigger, provides and arbitration metadata published in those cards - the same way for local agents and agents running in other processes.</p></div></div>
    <h2 class="group-h">UOWD SmartAssist knowledge sources</h2><div class="agrid">${groups.inquiry.map(cardH).join('')}</div>
    <h2 class="group-h">Academic early warning</h2><div class="agrid">${groups.academic.map(cardH).join('')}</div>
    <h2 class="group-h">ID card and certificate verification</h2><div class="agrid">${groups.verify.map(cardH).join('')}</div>
    <h2 class="group-h">Blackboard server and Pub/Sub observers</h2><div class="agrid">${groups.infra.map(cardH).join('')}</div>
    <h2 class="group-h">Pub/Sub subscriptions</h2><table><thead><tr><th>Subscriber</th><th>Pattern</th><th>Delivered</th><th>Failed</th></tr></thead><tbody>
    ${d.subscriptions.map(s => `<tr><td>${esc(s.subscriber)}</td><td class="mono">${esc(s.pattern)}</td><td>${s.delivered ?? '-'}</td><td class="${s.failed ? 'bad' : ''}">${s.failed ?? '-'}</td></tr>`).join('')}</tbody></table>`;
}

/* ------------------------------------------------------------------ event stream */
async function showEvents() {
  if (!S.live.length) { try { S.live = (await api('/api/console/events?tail=150')).events.reverse(); } catch {} }
  main.innerHTML = `<div class="head"><div><h1>Event stream</h1><p>Everything published on the Pub/Sub broker, live. Publishers only know a topic; they do not know who listens.
    Blackboard change notifications, A2A task lifecycle events, controller cycles and domain events such as <code>academic.engagement.alert</code> all flow here.</p></div>
    <div style="display:flex;gap:8px;align-items:center"><input id="evf" placeholder="Filter topic, e.g. bb.request" value="${esc(S.filter)}" style="width:230px"><button class="btn" id="evp">${S.paused ? 'Resume' : 'Pause'}</button></div></div>
    <div id="evbox"></div>`;
  $('#evf').oninput = e => { S.filter = e.target.value; drawEvents(); };
  $('#evp').onclick = () => { S.paused = !S.paused; $('#evp').textContent = S.paused ? 'Resume' : 'Pause'; };
  drawEvents();
}
function drawEvents() { const box = $('#evbox'); if (!box) return;
  const list = S.live.filter(e => !S.filter || e.topic.includes(S.filter)).slice(0, 300); box.innerHTML = eventsTable(list, true); }

/* ------------------------------------------------------------------ operations playground */
function templates() {
  const acad = (S.problems.find(p => p.kind === 'academic') || {}).problem_id || 'STUDENT-1001';
  const any = (S.problems[0] || {}).problem_id || acad;
  return {
    'read_blackboard': {action: 'read_blackboard', problem_id: acad, knowledge_type: 'observation'},
    'write_blackboard as EngagementMonitorAgent (rejected: you are not that agent)': {action: 'write_blackboard', problem_id: acad, knowledge_type: 'observation', source_agent: 'EngagementMonitorAgent', data: {attendance_pct: 58, avg_mark: 44, missing_assessments: 2}},
    'write_blackboard as yourself': {action: 'write_blackboard', problem_id: acad, knowledge_type: 'observation', topic: 'advisor_note', data: {note: 'Student emailed asking for an extension'}},
    'get_hypotheses': {action: 'get_hypotheses', problem_id: acad}, 'get_solutions': {action: 'get_solutions', problem_id: acad},
    'get_problem_status': {action: 'get_problem_status', problem_id: any},
    'update_knowledge without expected_version (rejected)': {action: 'update_knowledge', entry_id: 'E-replace-me', data: {x: 1}},
    'get_conflicts': {action: 'get_conflicts', problem_id: acad}, 'get_history': {action: 'get_history', entry_id: 'E-replace-me'},
    'create_problem': {action: 'create_problem', kind: 'academic', title: 'Problem created from the operations console'},
    'list_problems': {action: 'list_problems', limit: 5}};
}
async function showOperations() {
  try { if (!S.problems.length) await loadProblems(); S.ops = S.ops || (await api('/api/console/operations')).operations; } catch {}
  const T = templates();
  main.innerHTML = `<div class="head"><div><h1>Blackboard operations</h1><p>Send a real A2A <code>message/send</code> to the Blackboard server and inspect the JSON-RPC request and response.
    Provenance comes from the authenticated caller, so a payload that claims to be another agent is rejected, and an anonymous caller is refused.</p></div></div>
    <div class="ops"><div class="panel"><div class="grid2"><div><label for="opid" style="margin-top:0">Call as</label><select id="opid"><option value="console">console (operator)</option><option value="human_reviewer">human_reviewer</option><option value="anonymous">anonymous (no credential)</option></select></div>
      <div><label for="opag" style="margin-top:0">Agent</label><input id="opag" value="blackboard"></div></div>
      <label for="optpl">Template</label><select id="optpl">${Object.keys(T).map(k => `<option>${esc(k)}</option>`).join('')}</select>
      <label for="opbody">DataPart payload</label><textarea id="opbody"></textarea>
      <p style="margin:12px 0 0"><button class="btn primary" id="opsend">Send over A2A</button> <span id="opms" class="muted small"></span></p></div>
      <div><h3>JSON-RPC request</h3><div class="json" style="margin:6px 0 14px"><pre id="opreq">-</pre></div><h3>Response (A2A task)</h3><div class="json" style="margin-top:6px"><pre id="opres">-</pre></div></div></div>
    <h2 class="group-h">Operation reference</h2><table><thead><tr><th>Operation</th><th>Purpose</th><th>Required fields</th></tr></thead><tbody>
    ${Object.entries(S.ops || {}).map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td>${esc(v.description)}</td><td class="mono">${esc((v.schema.required || []).join(', '))}</td></tr>`).join('')}</tbody></table>`;
  const fill = () => $('#opbody').value = JSON.stringify(T[$('#optpl').value], null, 2);
  $('#optpl').onchange = fill; fill();
  $('#opsend').onclick = async () => {
    let payload; try { payload = JSON.parse($('#opbody').value); } catch { $('#opres').textContent = 'The payload is not valid JSON.'; return; }
    try { const r = await api('/api/console/playground', {identity: $('#opid').value, agent: $('#opag').value, payload});
      $('#opreq').textContent = JSON.stringify(r.request, null, 2); $('#opres').textContent = JSON.stringify(r.response, null, 2); $('#opms').textContent = r.ms + ' ms'; }
    catch (x) { $('#opres').textContent = x.message; } };
}

/* ------------------------------------------------------------------ architecture */
function showArchitecture() {
  const o = S.overview;
  const node = (id, x, y, w, h, t, sub, cls = '') => `<g class="node ${cls}" id="n-${id}"><rect x="${x}" y="${y}" width="${w}" height="${h}" rx="8"/><text x="${x + w / 2}" y="${y + h / 2 - 3}" text-anchor="middle">${t}</text><text class="sub" x="${x + w / 2}" y="${y + h / 2 + 15}" text-anchor="middle">${sub}</text></g>`;
  main.innerHTML = `<div class="head"><div><h1>Hybrid architecture</h1><p>Three mechanisms, deliberately kept separate. A2A carries requests and delegation between named agents.
    Pub/Sub distributes events to whoever subscribed. The Blackboard holds the shared, versioned problem state. The controller coordinates through all three.
    Boxes light up as live traffic passes through them.</p></div></div>
    <div class="arch panel"><svg viewBox="0 0 960 470" role="img" aria-label="Hybrid multi-agent architecture diagram">
      <path class="edge a2a" d="M480 92 V160"/><path class="edge a2a" d="M480 280 V345"/>
      <path class="edge a2a" d="M600 66 C735 66 735 300 560 372"/>
      <path class="edge ps" d="M330 220 H180"/><path class="edge ps" d="M100 255 C100 330 170 385 230 385"/><path class="edge ps" d="M100 185 C100 110 200 60 360 60"/>
      <path class="edge a2a" d="M560 400 H650"/>
      ${node('controller', 360, 30, 240, 62, 'Blackboard controller agent', 'schedules, iterates, judges sufficiency')}
      ${node('broker', 20, 185, 160, 70, 'Pub/Sub broker', o.topology.pubsub === 'embedded broker' ? 'embedded, durable log' : 'standalone service')}
      ${node('blackboard', 330, 160, 300, 120, 'Shared Blackboard', 'independent A2A server', 'bb')}
      <text class="sub" x="480" y="250" text-anchor="middle" style="font-size:11.5px;fill:var(--chalk-2)">versioned, audited, access-controlled</text>
      ${node('agents', 230, 345, 330, 80, 'Knowledge-source agents', 'read and write only through A2A')}
      ${node('delegate', 650, 360, 290, 80, 'Direct A2A delegation', 'e.g. Standing asks Policy')}
      <text class="label" x="490" y="132">A2A requests and updates</text><text class="label" x="490" y="318">read / write via A2A</text>
      <text class="label" x="192" y="210">change notifications</text><text class="label" x="22" y="330">events wake agents</text>
      <text class="label" x="150" y="120">wake the controller</text><text class="label" x="712" y="190">activation tasks (A2A)</text>
    </svg></div>
    <h2 class="group-h">How the three mechanisms differ (from the brief, section 6)</h2>
    <table class="compare"><thead><tr><th>Characteristic</th><th>Direct A2A</th><th>Pub/Sub</th><th>Blackboard</th></tr></thead><tbody>
    <tr><td>Main purpose</td><td>Direct communication</td><td>Event distribution</td><td>Collaborative problem solving</td></tr>
    <tr><td>Shared workspace</td><td>No</td><td>No</td><td>Yes</td></tr><tr><td>Communication</td><td>Point to point</td><td>Topic based</td><td>Shared knowledge</td></tr>
    <tr><td>Agent awareness</td><td>Knows the destination</td><td>Knows the topic</td><td>Knows the Blackboard</td></tr>
    <tr><td>Knowledge accumulation</td><td>Not inherent</td><td>Not inherent</td><td>Central feature</td></tr>
    <tr><td>Coordination</td><td>Delegation</td><td>Event driven</td><td>Blackboard controller</td></tr>
    <tr><td>In this system</td><td><code>message/send</code>, <code>tasks/get</code>, <code>tasks/cancel</code> between named agents</td><td><code>app/pubsub</code> broker: <code>bb.*</code>, <code>a2a.task.*</code>, <code>academic.engagement.alert</code></td><td><code>app/blackboard</code> server with 14 operations</td></tr></tbody></table>
    <h2 class="group-h">Problem domains</h2><div class="agrid">${o.domains.map(d => `<div class="agent"><h3>${esc(d.title)}</h3><div class="desc">${esc(d.description)}</div><dl><dt>Complete when</dt><dd>${esc(d.criteria.join('; '))}; no open requests; conflicts resolved</dd></dl></div>`).join('')}</div>`;
}
function flash(id) { const n = $('#n-' + id); if (!n) return; n.classList.add('flash'); clearTimeout(n._t); n._t = setTimeout(() => n.classList.remove('flash'), 500); }

/* ------------------------------------------------------------------ live events (SSE) */
function connect() {
  const es = new EventSource('/api/events');
  es.onopen = () => { S.sse = true; topo(); };
  es.onerror = () => { S.sse = false; topo(); };
  es.onmessage = m => {
    let e; try { e = JSON.parse(m.data); } catch { return; }
    S.liveCount++; $('#n-events').textContent = S.liveCount;
    if (!S.paused) { S.live.unshift(e); S.live.length = Math.min(S.live.length, 600); if (S.view === 'events') drawEvents(); }
    flash('broker');
    if (e.topic.startsWith('bb.')) flash('blackboard');
    if (e.topic.startsWith('a2a.task')) { flash('agents'); if (e.payload.sender && e.payload.sender !== 'controller' && e.payload.sender !== e.payload.agent) flash('delegate'); }
    if (e.topic.startsWith('controller')) flash('controller');
    if (S.view === 'problems' && S.pid && e.problem_id === S.pid) { clearTimeout(S.reloadTimer); S.reloadTimer = setTimeout(() => showProblem(S.pid), 350); }
    if (e.topic === 'bb.problem.created' || e.topic === 'bb.problem.status') { clearTimeout(S.listTimer); S.listTimer = setTimeout(async () => {
      await loadOverview(); if (S.view === 'problems' && !S.pid) showProblems(); }, 600); }
  };
}

window.addEventListener('hashchange', route);
(async () => { S.firstPaint = true; if (await loadOverview() && !/[?&]nolive/.test(location.search)) connect(); route(); })();
