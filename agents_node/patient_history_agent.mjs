// PatientHistoryAgent - an independent A2A agent written in Node.js (no dependencies, Node 18+).
//
// Demonstrates the brief's first advantage of an independent Blackboard server: "agents can be implemented using
// different frameworks and programming languages". This agent shares no code and no database with the Python
// system. It publishes an Agent Card, receives A2A JSON-RPC requests, authenticates callers with the same
// per-agent credential scheme, and reads/writes the Blackboard only through the Blackboard's A2A endpoint.
//
//   A2A_SHARED_KEY=<same value as .env>  BLACKBOARD_URL=http://127.0.0.1:8000  PORT=8010  node agents_node/patient_history_agent.mjs
//   then start the Python app with  A2A_REMOTE_AGENTS=PatientHistoryAgent=http://127.0.0.1:8010
import http from 'node:http';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import url from 'node:url';

const here = path.dirname(url.fileURLToPath(import.meta.url));
function loadEnv() { // read the project's .env so the shared key matches the Python services
  const f = path.join(here, '..', '.env');
  if (!fs.existsSync(f)) return;
  for (const line of fs.readFileSync(f, 'utf8').split(/\r?\n/)) {
    const m = line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*)\s*$/);
    if (m && process.env[m[1]] === undefined) process.env[m[1]] = m[2].replace(/^["']|["']$/g, '');
  }
}
loadEnv();
const NAME = 'PatientHistoryAgent';
const PORT = Number(process.env.NODE_AGENT_PORT || process.env.PORT_NODE || 8010);
const KEY = process.env.A2A_SHARED_KEY || process.env.SECRET_KEY || '';
const BB = (process.env.BLACKBOARD_URL || process.env.BLACKBOARD_A2A_BASE || 'http://127.0.0.1:8000').replace(/\/$/, '');
if (!KEY) { console.error('A2A_SHARED_KEY is required (same value as the Python services)'); process.exit(1); }

const token = agent => crypto.createHmac('sha256', KEY).update(`a2a-agent:${agent}`).digest('hex');
const verify = (agent, tok) => !!agent && !!tok && tok.length === 64 &&
  crypto.timingSafeEqual(Buffer.from(token(agent)), Buffer.from(String(tok)));
const id = p => p + crypto.randomBytes(6).toString('hex');

// Synthetic electronic health record extracts (demo data only)
const HISTORY = {
  'PATIENT-1001': {conditions: ['hypertension (diagnosed 2019)'], medications: ['amlodipine 5 mg daily'],
                   prior_ecg: 'sinus rhythm, 2025-03', smoking: 'former smoker', family_history: 'father: myocardial infarction at 61'},
  'PATIENT-1002': {conditions: [], medications: [], prior_ecg: 'normal, 2024-11', smoking: 'never', family_history: 'none recorded',
                   lifestyle: 'runs 4 times a week'},
  'PATIENT-1003': {conditions: [], medications: [], prior_ecg: 'not available', smoking: 'never', family_history: 'none recorded'},
};

const card = base => ({
  protocolVersion: '0.3.0', name: NAME, version: '1.0.0', url: `${base}/a2a/${NAME}`, preferredTransport: 'JSONRPC',
  description: 'Node.js agent: contributes the patient\'s recorded history (conditions, medications, prior ECG) from a synthetic health record.',
  provider: {organization: 'UOWD MAAI904 Blackboard-on-A2A project'},
  capabilities: {streaming: false, pushNotifications: false, stateTransitionHistory: false},
  securitySchemes: {agentToken: {type: 'apiKey', in: 'header', name: 'X-A2A-Token'}}, security: [{agentToken: []}],
  defaultInputModes: ['application/json'], defaultOutputModes: ['application/json'],
  skills: [{id: 'patient_history', name: 'Patient history', description: 'Recorded conditions, medications and prior ECG', tags: ['ehr', 'nodejs'], examples: []}],
  'x-blackboard': {role: 'knowledge', framework: 'Node.js', domains: ['cardio'], provides: ['patient_history'], subscribes: [], arbiter_for: [],
                   models: ['Node.js lookup over a synthetic health-record extract'], implementation: `Node.js ${process.version}`,
                   trigger: {kinds: ['cardio'], requires: ['patient_context'], absent: ['patient_history'], epoch_scoped: false, priority: 15}},
});

async function bb(data) { // A2A message/send to the Blackboard server, authenticated as this agent
  const rpc = {jsonrpc: '2.0', id: id('rpc-'), method: 'message/send', params: {configuration: {blocking: true}, message: {
    kind: 'message', messageId: id('msg-'), role: 'user', contextId: data.problem_id, parts: [{kind: 'data', data}],
    metadata: {sender: NAME}}}};
  const r = await fetch(`${BB}/a2a/blackboard`, {method: 'POST', body: JSON.stringify(rpc),
    headers: {'Content-Type': 'application/json', 'X-A2A-Agent': NAME, 'X-A2A-Token': token(NAME)}});
  const j = await r.json();
  if (j.error) throw new Error(j.error.message);
  const out = j.result.artifacts?.[0]?.parts?.[0]?.data || {};
  if (j.result.status.state === 'failed') throw new Error(out.error?.message || 'blackboard call failed');
  return out;
}

async function activate(data) {
  const pid = data.problem_id;
  const claim = await bb({action: 'claim_activation', problem_id: pid, key: `${NAME}:activate`});
  if (!claim.granted) return {agent: NAME, skipped: true, note: `claim held by ${claim.holder}`};
  const ctx = (await bb({action: 'read_blackboard', problem_id: pid, topic: 'patient_context'})).entries.pop();
  const patientId = ctx?.data?.patient_id;
  const rec = HISTORY[patientId] || {conditions: [], medications: [], prior_ecg: 'no record found'};
  await bb({action: 'write_blackboard', problem_id: pid, knowledge_type: 'knowledge', topic: 'patient_history',
            data: {patient_id: patientId, ...rec, source: 'synthetic EHR extract', implementation: 'Node.js'},
            confidence: HISTORY[patientId] ? 0.9 : 0.3, derived_from: ctx ? [ctx.entry_id] : [],
            context: {via: data.via || 'controller', reason: data.reason, cycle: data.cycle}});
  return {agent: NAME, problem_id: pid, note: `history for ${patientId}: ${(rec.conditions || []).join(', ') || 'no recorded conditions'} (Node.js)`};
}

const tasks = new Map();
function task(ctxId, state, result, err) {
  return {kind: 'task', id: id('task-'), contextId: ctxId, status: {state, timestamp: new Date().toISOString(), ...(err ? {message: {kind: 'message', role: 'agent', messageId: id('msg-'), parts: [{kind: 'text', text: err}]}} : {})},
          artifacts: [{artifactId: id('art-'), name: 'result', parts: [{kind: 'data', data: result}]}], history: [], metadata: {agent: NAME}};
}
const send = (res, code, body) => { res.writeHead(code, {'Content-Type': 'application/json'}); res.end(JSON.stringify(body)); };

http.createServer(async (req, res) => {
  const base = `http://${req.headers.host}`;
  if (req.method === 'GET' && (req.url === `/a2a/${NAME}/.well-known/agent-card.json` || req.url === '/.well-known/agent-card.json')) return send(res, 200, card(base));
  if (req.method === 'GET' && req.url === '/health') return send(res, 200, {status: 'ok', agent: NAME, runtime: process.version});
  if (req.method !== 'POST' || req.url !== `/a2a/${NAME}`) return send(res, 404, {error: 'not found'});
  const caller = req.headers['x-a2a-agent'];
  if (!verify(caller, req.headers['x-a2a-token'])) return send(res, 401, {jsonrpc: '2.0', id: null, error: {code: -32040, message: 'missing or invalid agent credential'}});
  let body = '';
  for await (const chunk of req) body += chunk;
  let rpc; try { rpc = JSON.parse(body); } catch { return send(res, 200, {jsonrpc: '2.0', id: null, error: {code: -32700, message: 'Parse error'}}); }
  if (rpc.method === 'tasks/get') { const t = tasks.get(rpc.params?.id); return send(res, 200, t ? {jsonrpc: '2.0', id: rpc.id, result: t} : {jsonrpc: '2.0', id: rpc.id, error: {code: -32001, message: 'Task not found'}}); }
  if (rpc.method === 'tasks/cancel') return send(res, 200, {jsonrpc: '2.0', id: rpc.id, error: {code: -32002, message: 'Task already completed'}});
  if (rpc.method !== 'message/send') return send(res, 200, {jsonrpc: '2.0', id: rpc.id, error: {code: -32601, message: 'Method not supported'}});
  const msg = rpc.params?.message || {};
  const data = Object.assign({}, ...(msg.parts || []).filter(p => p.kind === 'data').map(p => p.data));
  let t;
  try {
    if ((data.action || 'activate') !== 'activate') throw new Error(`unknown action ${data.action}`);
    t = task(msg.contextId, 'completed', await activate(data));   // completes synchronously (allowed by A2A)
  } catch (e) { t = task(msg.contextId, 'failed', {ok: false, error: {code: 'AGENT_ERROR', message: String(e.message || e)}}, String(e.message || e)); }
  tasks.set(t.id, t); if (tasks.size > 500) tasks.delete(tasks.keys().next().value);
  console.log(`${new Date().toISOString()} ${caller} -> ${NAME} ${data.action || 'activate'} ${data.problem_id}: ${t.status.state}`);
  send(res, 200, {jsonrpc: '2.0', id: rpc.id, result: t});
}).listen(PORT, process.env.NODE_AGENT_HOST || '127.0.0.1', () => console.log(`${NAME} (Node.js ${process.version}) listening on http://127.0.0.1:${PORT} - Blackboard at ${BB}`));
