#!/usr/bin/env node
// Harness for the Command Center web modules: renders every tab through the
// extension's own code with a browser-free context, in both locales, over the
// shipped demo fixture and over a captured live snapshot.
//
//   node tests/verify-live-snapshot.mjs [path/to/snapshot.json]
//
// The live snapshot is a machine-local capture of the authenticated sidecar and
// is deliberately not committed; its checks are skipped when the file is absent.
// Default path: $HCC_SNAPSHOT or /home/hermes/snapshot.live.json.

import {existsSync, readFileSync} from 'node:fs';

const web = new URL('../web/', import.meta.url);
const snapshotPath = process.argv[2] || process.env.HCC_SNAPSHOT || '/home/hermes/snapshot.live.json';

// The modules read the page location at import time and the motion preference
// while laying out the topology, so those globals come first.
globalThis.document = {baseURI: 'http://127.0.0.1:8787/extensions/hermes-command-center/index.html'};
globalThis.matchMedia = () => ({matches: false, addEventListener() {}, removeEventListener() {}});

const {icon, esc, avatar, relTime, statusChip, safeHref} = await import(new URL('ui.js', web));
const {renderView} = await import(new URL('views.js', web));
const {renderGraph, observeGraphResize, placeAgents, renderTaskHistory, taskHistoryKey, treeWorld, cardBox, edgeEnds, edgePath} = await import(new URL('graph.js', web));
const {readLive} = await import(new URL('live.js', web));
const {demoData} = await import(new URL('demo.js', web));

const viewNames = ['team', 'communications', 'missions', 'usage', 'infrastructure'];
const profilePattern = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const openJobStatuses = ['queued', 'running', 'dispatched', 'dispatching'];
const communicationKinds = ['message', 'delegation', 'delegate', 'handoff', 'result', 'error', 'feedback', 'wake'];
let checks = 0;
const failures = [];
const notes = [];

function check(name, ok, detail = '') {
  checks += 1;
  if (!ok) failures.push(detail ? `${name} — ${detail}` : name);
}
function heading(title) {
  process.stdout.write(`\n${title}\n${'-'.repeat(title.length)}\n`);
}

function context(data, lang, {demo = false, teamScope = null} = {}) {
  const filters = teamScope ? {team: {teamScope}} : {};
  const t = (en, ru) => lang === 'ru' ? ru : en;
  const fmt = (value, options) => typeof value === 'number' && Number.isFinite(value)
    ? new Intl.NumberFormat(lang, options).format(value)
    : '—';
  return {
    root: {querySelector: () => null, querySelectorAll: () => [], activeElement: null},
    t, esc, fmt, icon, avatar, safeHref,
    detail: () => null,
    data, demo, loading: false,
    filters: (view) => (filters[view] ||= {}),
    status: (value) => statusChip(value, t),
    rel: (stamp) => relTime(stamp, lang),
    navigate() {}, update() {},
    loadHistory: async () => null,
    taskDetail: async () => { throw new Error('Task detail is unavailable in the harness'); },
  };
}

// Every rendered tab must stay free of leaked object coercions and blank fields —
// but a snapshot can carry one of these literals as data, which is exactly what
// happened when a Kanban comment quoted a report containing "[object Object]". To
// tell the two apart, every page renders twice: over the data as it arrives, and
// over a copy where the long text fields that contain a literal are masked. Enum
// values, identifiers and short labels keep their content, so the masked pass takes
// the same branches and only literals the renderer produced itself survive it.
const leakLiterals = ['[object Object]', 'undefined', 'NaN'];
const maskedFrom = 32;
const leakPattern = (literal) => new RegExp(literal.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'g');
const carriesLiteral = (value) => leakLiterals.some(literal => value.includes(literal));

function maskLeakText(value, cache = new Map()) {
  if (typeof value === 'string') {
    return value.length > maskedFrom && carriesLiteral(value) ? '~ masked snapshot text ~' : value;
  }
  if (!value || typeof value !== 'object') return value;
  if (cache.has(value)) return cache.get(value);
  if (Array.isArray(value)) {
    const list = [];
    cache.set(value, list);
    for (const item of value) list.push(maskLeakText(item, cache));
    return list;
  }
  const copy = {};
  cache.set(value, copy);
  for (const [key, item] of Object.entries(value)) copy[key] = maskLeakText(item, cache);
  return copy;
}

// Where the data itself carries a literal, so a passing run can say what it forgave.
function literalPaths(value, path = '$', found = []) {
  if (found.length >= 3) return found;
  if (typeof value === 'string') {
    if (carriesLiteral(value)) found.push(path);
  } else if (value && typeof value === 'object') {
    for (const [key, item] of Object.entries(value)) {
      literalPaths(item, Array.isArray(value) ? `${path}[${key}]` : `${path}.${key}`, found);
    }
  }
  return found;
}

const countMatches = (markup, literal) => (markup.match(leakPattern(literal)) || []).length;
const snippet = (markup, at) => markup.slice(Math.max(0, at - 90), at + 26).replace(/\s+/g, ' ');

function renderAll(label, data, isDemo) {
  const html = {};
  const masked = maskLeakText(data);
  const forgiven = new Map();
  for (const lang of ['en', 'ru']) {
    for (const [name, render] of [...viewNames.map((view) => [view, (ctx) => renderView(view, ctx)]),
      ['graph', renderGraph]]) {
      let markup = '';
      let fromCode = '';
      try {
        markup = render(context(data, lang, {demo: isDemo}));
        fromCode = render(context(masked, lang, {demo: isDemo}));
      } catch (error) {
        check(`${label}/${name} (${lang}) renders`, false, error.message);
        continue;
      }
      html[`${name}.${lang}`] = markup;
      check(`${label}/${name} (${lang}) renders`, markup.length > 0);
      const offenders = leakLiterals.map((literal) => {
        const produced = countMatches(fromCode, literal);
        if (produced) {
          return `${literal} x${produced} from the renderer: …${snippet(fromCode, fromCode.indexOf(literal))}…`;
        }
        const total = countMatches(markup, literal);
        if (total) forgiven.set(name, (forgiven.get(name) || 0) + total);
        return '';
      }).filter(Boolean);
      check(`${label}/${name} (${lang}) has no leaked values`, offenders.length === 0, offenders.join(' | '));
    }
  }
  const sources = literalPaths(data);
  for (const [page, total] of forgiven) {
    notes.push(`${label}/${page}: ${total} leak literal(s) come from snapshot text`
      + `${sources.length ? ` at ${sources.join(', ')}` : ''} — data, not coercion`);
  }
  return html;
}

function channelOf(event) {
  return event.channel ||
    (event.from && event.to && communicationKinds.includes(event.kind) && (event.body || event.detail)
      ? 'communication' : 'technical');
}

// The topology the snapshot justifies, computed here from raw JSON so the
// rendered graph is measured against the data rather than against itself.
function expectedDepartmentAliases(raw) {
  const agents=new Map((raw.agents || []).map(agent=>[agent.id,agent]));
  return new Map([...agents.values()].filter(agent=>agent.kind==='pi' && typeof agent.jobId==='string' && agent.jobId &&
    agent.parent===`pi_job:${agent.jobId}` && agents.get(agent.parent)?.kind==='pi_job' && agents.get(agent.parent)?.jobId===agent.jobId)
    .map(agent=>[agent.id,agent.parent]));
}

function expectedProfileLinks(raw, visible) {
  const aliases=expectedDepartmentAliases(raw);
  const inventory = new Set([...(raw.agents || []),...(raw.piAgents || [])].map(agent => agent.id));
  const card = value => {
    const candidates = (raw.tasks || []).filter(task => task.id === value || `${task.board}:${task.id}` === value || task.id.split(':').at(-1) === value);
    return candidates.length === 1 ? candidates[0] : null;
  };
  const jobs = new Map((raw.pi_jobs || []).map(job => [job.job_id,job]));
  const profile = name => inventory.has(name) ? name : inventory.has(`profile:${name}`) ? `profile:${name}` : null;
  const endpoint = value => {
    if (inventory.has(value)) return aliases.get(value) || value;
    if (String(value).startsWith('card:')) return profile(card(value.slice(5))?.assignee);
    if (String(value).startsWith('pi_job:')) return profile(jobs.get(value.slice(7))?.profile);
    return profile(value);
  };
  const kindAliases = {delegate:'delegation',handoff:'dependency',dm:'message',pi_job:'delegation',task:'delegation',feedback:'message',result:'message'};
  const links = new Map();
  for (const edge of raw.edges || []) {
    const from = endpoint(edge.from), to = endpoint(edge.to);
    if (!from || !to || from === to || !visible.has(from) || !visible.has(to)) continue;
    const input = edge.kind || edge.type;
    const kind = kindAliases[input] || input || 'observed';
    links.set(`${from}>${to}>${kind}`,kind);
  }
  return links;
}

const canvasNodes = html => new Set([
  ...[...html.matchAll(/data-graph-node-id="([^"]+)"/g)].map(match => match[1]),
  ...[...html.matchAll(/class="hcc-node[^"]*"[^>]*?data-graph-agent="([^"]+)"/g)].map(match => match[1]),
]);

function openJobsByProfile(raw) {
  const counts = new Map();
  for (const job of raw.pi_jobs || []) {
    if (!profilePattern.test(job.profile || '')) continue;
    if (!(job.open ?? openJobStatuses.includes(job.status))) continue;
    counts.set(job.profile, (counts.get(job.profile) || 0) + 1);
  }
  return counts;
}

// A wake-up reaches an employee either by name or, when it was delivered to a Pi job,
// through that job's profile. The expectation is built the same way the line is: from the
// record, the roster, and the job the body names.
function wakeLines(raw) {
  const jobs = new Map((raw.pi_jobs || []).map(job => [job.job_id, job]));
  const ids = new Set([...(raw.agents || []), ...(raw.piAgents || [])].map(agent => agent.id));
  const bridge = (raw.piAgents || []).find(agent => agent.kind === 'pi-runtime')?.id || null;
  const anchor = value => (ids.has(value) ? value
    : (value === 'pi' || String(value).startsWith('pi:') ? bridge
      : (ids.has(`profile:${value}`) ? `profile:${value}` : null)));
  const lines = [];
  for (const record of [...(raw.events || []), ...(raw.communications || [])]) {
    if (!record || record.kind !== 'wake') continue;
    const jobId = ((/\bpb-[\w-]{4,}\b/).exec(String(record.body || '')) || [])[1];
    const job = jobId ? jobs.get(jobId) : null;
    const from = anchor(record.from);
    const to = anchor(record.to) || (job ? `profile:${job.profile}` : null);
    if (from && to && ids.has(to) && from !== to) lines.push({from, to, jobId});
  }
  return lines;
}

function verifyGraph(graphHtml, raw) {
  // Edge markup nests: each line is a group holding its tooltip, an invisible hit band
  // and the visible stroke.
  const edgesGroup = /<g class="hcc-edges">([\s\S]*?)<\/g>\s*<g class="hcc-edge-tallies">/.exec(graphHtml);
  const drawn = edgesGroup ? [...edgesGroup[1].matchAll(/class="kind-([a-z_]+)"/g)].map(match => match[1]) : [];
  const titled = edgesGroup ? [...edgesGroup[1].matchAll(/<title>/g)].length : -1;
  check('edges are drawn', Boolean(edgesGroup), edgesGroup ? 'group found' : 'no edge group');
  check('every drawn line explains itself', titled === drawn.length,
    `${drawn.length} lines, ${titled} tooltips`);
  const nodes = canvasNodes(graphHtml);
  const links = expectedProfileLinks(raw,nodes);
  const drawnEndpoints = new Set([...graphHtml.matchAll(/data-graph-link="([^"]+)" data-graph-from="([^"]+)" data-graph-to="([^"]+)"/g)].map(match => `${match[2]}>${match[3]}>${match[1]}`));
  check('employee links reach the topology',
    [...links.keys()].every(key => drawnEndpoints.has(key)),
    `missing grounded directed links: ${[...links.keys()].filter(key => !drawnEndpoints.has(key)).join(', ') || 'none'}`);
  for (const kind of new Set(links.values())) {
    check(`edge kind ${kind} is drawn`, drawn.includes(kind), drawn.join(','));
  }
  // A Pi link is only drawable when both of its ends are on the canvas. The sidecar does emit
  // links from a runtime that is not itself a node (`pi:runtime` running a session), and a line
  // from nowhere is not a missing edge — it is a line nobody could draw. So the kinds that have
  // nowhere to start are reported as skipped instead of failing the run.
  const piLinks = raw.piLinks || [];
  const drawnPiLinks = new Set(piLinks.map(link => link.kind));
  // A team that wakes each other up has to look awake: the wake-ups the snapshot carries
  // must reach the topology and be named in the legend, or the graph reads as idling.
  const wakes = wakeLines(raw);
  // Only a line whose two nodes are actually on the canvas can be required: the map shows
  // a limited number of nodes, and a truncated one is not a missing edge.
  for (const kind of drawnPiLinks) {
    const anchored = piLinks.filter(link => link.kind === kind
      && nodes.has(link.from) && nodes.has(link.to));
    if (!anchored.length) {
      notes.push(`Pi link kind ${kind}: every one of its ${
        piLinks.filter(link => link.kind === kind).length} links starts or ends outside the map`);
      continue;
    }
    check(`Pi link kind ${kind} is still drawn`, drawn.includes(kind), drawn.join(','));
  }
  const drawable = wakes.filter(wake => nodes.has(wake.from) && nodes.has(wake.to));
  if (drawable.length) {
    check('wake-ups reach the topology', drawn.includes('wake'),
      `${drawable.length} wake-ups between drawn nodes on the wire, drawn: ${drawn.join(',')}`);
    if (graphHtml.includes('hcc-legend')) {
      check('wake-ups are in the legend', /class="kind-wake"><i>/.test(graphHtml), 'legend entry');
    }
  }
  const openJobs = openJobsByProfile(raw);
  const badge = /class="node-pi[^"]*"[^>]*>[^<]*<svg/.test(graphHtml) || /title="Open Pi jobs">Pi · /.test(graphHtml);
  check('open Pi jobs badge matches the jobs on the wire', badge === (openJobs.size > 0),
    `badge ${badge}, profiles with open jobs ${[...openJobs.keys()]}`);
  check('node coordinates stay finite', !/left:NaN|top:NaN/.test(graphHtml));
  // Direction is a property of the picture, not of the reader's memory: a line states at its
  // target end which way the relation runs, and the marker it names has to exist in the drawing.
  const arrows = edgesGroup
    ? [...edgesGroup[1].matchAll(/class="kind-([a-z_]+)" marker-end="url\(#(hcc-arrow-[a-z_]+)\)"/g)] : [];
  const defined = new Set([...graphHtml.matchAll(/<marker id="(hcc-arrow-[a-z_]+)"/g)].map(m => m[1]));
  check('every line states its direction', edgesGroup ? arrows.length === drawn.length : true,
    `${arrows.length} arrowheads for ${drawn.length} lines`);
  check('every arrowhead is actually drawn', arrows.every(([, , id]) => defined.has(id)),
    [...new Set(arrows.map(m => m[2]).filter(id => !defined.has(id)))].join(', '));
  // A new kind of line has to be given a colour for its arrowhead; this fails loudly so the
  // legend, the stroke and the arrow cannot drift into three different stories.
  const unnamed = [...new Set(arrows.filter(([, kind, id]) => id !== `hcc-arrow-${kind}`).map(m => m[1]))];
  check('every kind of line names its own arrowhead', unnamed.length === 0, unnamed.join(', '));
  // Only what the snapshot still marks as active may move, so every line must be classed one way
  // or the other, and a packet may only travel a line that is really drawn.
  const states = edgesGroup ? [...edgesGroup[1].matchAll(/class="hcc-edge (is-live|is-past)"/g)].map(m => m[1]) : [];
  check('every line is either live or archived', edgesGroup ? states.length === drawn.length : true,
    `${states.length} states for ${drawn.length} lines`);
  const drawnPaths = new Set([...(edgesGroup?.[1] || '').matchAll(/<path d="(M[^"]*)"/g)].map(m => m[1]));
  const travelled = [...graphHtml.matchAll(/data-flow-edge="\d+"[^>]*><animate[^>]*\/><animateMotion path="(M[^"]*)"/g)].map(m => m[1]);
  check('a travelling packet follows a line that is really drawn',
    travelled.every(path => drawnPaths.has(path)), `${travelled.length} packets`);
  // Every node on the topology must be grounded in the snapshot. The inventory
  // grounds its own members; an edge endpoint grounds exactly one node — the
  // profile the graph grows to carry that edge (a delegation from "user" earns a
  // `profile:user` node, because the edge itself is the evidence). A name that
  // appears in neither the inventory nor any raw endpoint stays an invention. Pi
  // route nodes are snapshot-sourced too, so they count as grounded.
  const attrValue = (value) => value.replace(/&quot;/g, '"').replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&#39;/g, "'");
  const grounded = new Set([...(raw.agents || []), ...(raw.piAgents || [])].map(agent => agent.id));
  for (const route of [raw.recentPi, raw.recentPiDelegation]) {
    for (const node of route?.nodes || []) if (node?.id) grounded.add(node.id);
  }
  const kindOf = new Map([...graphHtml.matchAll(/data-graph-agent="([^"]*)"[^>]*data-graph-node-kind="([^"]*)"/g)]
    .map(match => [attrValue(match[1]), attrValue(match[2])]));
  const drawnIds = [...new Set([...graphHtml.matchAll(/data-graph-agent="([^"]*)"/g)].map(match => attrValue(match[1])))];
  const invented = drawnIds.filter(id => !grounded.has(id))
    .map(id => `${id}${kindOf.has(id) ? ` (kind ${kindOf.get(id)})` : ''}`);
  check('no unresolved endpoint is invented', drawnIds.length > 0 && invented.length === 0,
    drawnIds.length ? `invented node(s): ${invented.slice(0, 5).join(', ') || 'none'}` : 'no nodes rendered');

  // A snapshot that carries a parent chain is drawn as a tree, and the tree is the reason
  // the whole roster shows: an idle member is still part of the structure, so it must be on
  // the canvas and hanging off its parent, not filtered out for being busy or not.
  const aliases=expectedDepartmentAliases(raw);
  const canonicalAgents=(raw.agents || []).filter(agent=>!aliases.has(agent.id)).map(agent=>({...agent,parent:aliases.get(agent.parent) || agent.parent}));
  const parented = canonicalAgents.filter(agent => agent?.id && agent.parent);
  const connectorGroup = /<g class="hcc-hierarchy">([\s\S]*?)<\/g>/.exec(graphHtml);
  const connectors = connectorGroup
    ? [...connectorGroup[1].matchAll(/class="hier-line[^"]*"/g)].length : 0;
  if (parented.length) {
    check('reporting connectors are drawn', Boolean(connectorGroup), 'hierarchy group');
    const hangable = parented.filter(agent => nodes.has(agent.id) && nodes.has(agent.parent));
    check('every parented member hangs off its drawn parent', connectors === hangable.length,
      `${connectors} connectors for ${hangable.length} parented members on the canvas`);
    const absent = (raw.agents || []).filter(agent => agent?.id && agent.kind === 'profile' && !nodes.has(agent.id)).map(agent => agent.id);
    const activeAbsent = canonicalAgents.filter(agent => agent?.parent && agent.active === true && !nodes.has(agent.id)).map(agent => agent.id);
    check('every active executor remains on the canvas',activeAbsent.length === 0,activeAbsent.join(', '));
    check('the whole staff roster is on the canvas', absent.length === 0,
      `missing: ${absent.slice(0, 5).join(', ') || 'none'}`);
    check('a connector never invents an endpoint',
      connectors === hangable.length && connectors > 0, `${connectors} connectors`);
  } else {
    check('without parentage the map stays free-form', !connectorGroup,
      'hierarchy group drawn over a parentless snapshot');
  }
}

// --- shared oracles -----------------------------------------------------------

// "Active executors" counts the records that execute work and report it live: an
// employee profile's v2 `state` is the authority, and the older status vocabulary is
// the fallback for records without one. The Pi bridge — published as `pi-runtime`, or
// `pi` under the older spelling — carries work rather than doing it, and a Pi role is
// inventory until something is dispatched from it.
const liveStatuses = new Set(['running', 'active', 'busy', 'in_progress', 'working', 'generating', 'tool']);
const waitingStatuses = new Set(['waiting', 'queued', 'pending', 'blocked', 'stalled']);
const v2Groups = {working: 'active', waiting_pi: 'waiting', blocked: 'issues', stalled: 'issues', idle: 'idle'};

function isActiveExecutor(agent) {
  if (agent.kind === 'pi-runtime' || agent.kind === 'pi') return false;
  const group = v2Groups[String(agent.state || '').toLowerCase()] || '';
  return group ? group === 'active' : liveStatuses.has(agent.status);
}

function expectedActiveNames(data) {
  return [...(data.agents || []), ...(data.piAgents || [])]
    .filter(agent => agent.kind === 'profile'
      || (agent.active ?? (liveStatuses.has(agent.status) || waitingStatuses.has(agent.status))))
    .filter(isActiveExecutor)
    .map(agent => agent.name || agent.id);
}

const activeRows = (markup) => [...markup.matchAll(/<span class="hv-agent-title"><strong>([^<]*)<\/strong>/g)]
  .map(match => match[1]);

// The chip and the list it summarizes must agree with each other and with the data.
function verifyCounters(html, oracleData, renderData, prefix) {
  const expected = expectedActiveNames(oracleData);
  const rows = activeRows(renderView('team', context(renderData, 'en', {teamScope: 'active'})));
  for (const [lang, name] of [['en', 'Active executors'], ['ru', 'Активные исполнители']]) {
    const counter = html[`team.${lang}`]?.match(new RegExp(`<span>${name}</span><strong>(\\d+)<\/strong>`));
    check(`${prefix} counters follow agent state (${lang})`, counter?.[1] === String(expected.length),
      `expected ${expected.length} [${expected.join(', ')}], got ${counter?.[1] ?? 'no chip'}`);
  }
  check(`${prefix} the active scope lists exactly those executors`,
    rows.length === expected.length && rows.every(row => expected.includes(row)),
    `expected [${expected.join(', ')}], rendered [${rows.join(', ')}]`);
}

const stripTags = (value) => String(value ?? '').replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
const plain = (markup) => String(markup).replace(/<[^>]*>/g, '')
  .replace(/&amp;/g, '&').replace(/&quot;/g, '"').replace(/&lt;/g, '<')
  .replace(/&gt;/g, '>').replace(/&#39;/g, "'");
const declaredDeps = (task) => {
  const value = task.dependsOn;
  if (Array.isArray(value)) return value.length;
  if (value && typeof value === 'object') return (value.items || value.tasks || value.blockedBy || []).length;
  return typeof value === 'number' && Number.isFinite(value) ? value : 0;
};

// --- communications: the message feed ---------------------------------------

// The message feed is the union of two collector streams, and the expectation here is
// built from both raw collections: `events` carries what the sessions and the Pi bridge
// reported, `communications` carries the conversation read off the Kanban boards — board
// comments and wake-ups. A feed that reads only one of the two streams comes up short
// against this count; it is never told what the render produced.
function feedOf(raw, channel = 'communication') {
  const rows = [];
  const ids = new Set();
  for (const [source, items] of [['events', raw.events], ['communications', raw.communications]]) {
    for (const row of items || []) {
      if (channelOf(row) !== channel) continue;
      const id = typeof row.id === 'string' && row.id ? row.id : null;
      if (id) {
        if (ids.has(id)) continue;
        ids.add(id);
      }
      rows.push({row, source});
    }
  }
  return rows;
}

const commsKindLabels = {
  message: ['Message', 'Сообщение'], wake: ['Wake-up', 'Пробуждение'],
  delegation: ['Delegation', 'Делегирование'], delegate: ['Delegate', 'Делегирование'],
  handoff: ['Handoff', 'Передача задачи'], result: ['Result', 'Результат'],
  feedback: ['Feedback', 'Обратная связь'], error: ['Error', 'Ошибка'],
  approval: ['Approval', 'Согласование'],
};

const selectOptions = (markup, key) => {
  const select = markup.match(new RegExp(`<select id="hv-filter-${key}"[\\s\\S]*?<\\/select>`))?.[0] || '';
  return [...select.matchAll(/<option value="([^"]*)"[^>]*>([^<]*)<\/option>/g)]
    .map(([, value, label]) => [plain(value), plain(label)]);
};

const localDay = (value) => {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toLocaleDateString('en-CA') : '';
};

// One participant, one option: a board record names "pixel" where a session event names
// "profile:pixel", and the participant filter must not grow one option per spelling.
function canonicalEndpoint(raw, id) {
  const value = id == null ? '' : String(id);
  if (!value) return '';
  const records = [...(raw.agents || []), ...(raw.runs || [])];
  const hit = records.find(agent => agent.id === value) || records.find(agent => agent.name === value)
    || records.find(agent => agent.profile === value);
  if (hit && hit.id != null) return String(hit.id);
  return value.includes(':') ? value : `profile:${value}`;
}

function verifyCommsFeed(html, raw, data, prefix) {
  const feed = feedOf(raw);
  const board = feed.filter(({source}) => source === 'communications');
  const markup = html['communications.en'] || '';
  const markupRu = html['communications.ru'] || '';
  const rows = (page) => (page.match(/class="hv-event hv-tone-/g) || []).length;
  const boardRows = (page) => (page.match(/data-hv-inspect="communications:\d+"/g) || []).length;
  check(`${prefix} the feed is the union of both message sources`, rows(markup) === feed.length,
    `${rows(markup)} row(s) for ${feed.length} record(s) out of ${(raw.events || []).length} events and `
    + `${(raw.communications || []).length} board records`);
  check(`${prefix} the board conversation reaches the feed`,
    boardRows(markup) === board.length, `${boardRows(markup)} of ${board.length} board record(s)`);
  const text = plain(markup);
  const unread = board.map(({row}) => String(row.body || '').slice(0, 60)).filter(Boolean)
    .filter(body => !text.includes(body));
  check(`${prefix} every board record is readable in the feed`, unread.length === 0,
    unread.slice(0, 2).join(' | ') || `${board.length} board record(s) quoted`);
  for (const [lang, page] of [['en', markup], ['ru', markupRu]]) {
    const kinds = [...new Set(feed.map(({row}) => row.kind).filter(Boolean))];
    const offered = new Set(selectOptions(page, 'kind').map(([, label]) => label));
    const missingKinds = kinds.filter((kind) => {
      const name = commsKindLabels[kind];
      return !(name ? offered.has(name[lang === 'ru' ? 1 : 0]) : offered.has(String(kind)));
    });
    check(`${prefix} the event filter offers every kind in the feed (${lang})`,
      kinds.length > 0 && missingKinds.length === 0, missingKinds.join(', ') || `${kinds.length} kind(s)`);
  }
  const expectedEndpoints = [...new Set(feed.flatMap(({row}) => [canonicalEndpoint(raw, row.from_id || row.from), canonicalEndpoint(raw, row.to_id || row.to)])
    .filter(Boolean))].sort();
  const renderedEndpoints = [...new Set(selectOptions(markup, 'agent').map(([value]) => value).filter(Boolean))].sort();
  check(`${prefix} the agent filter lists one option per participant`,
    expectedEndpoints.length > 0 && renderedEndpoints.join('|') === expectedEndpoints.join('|'),
    `only in data: ${expectedEndpoints.filter(value => !renderedEndpoints.includes(value)).slice(0, 3).join(', ')}`
    + `; only on the page: ${renderedEndpoints.filter(value => !expectedEndpoints.includes(value)).slice(0, 3).join(', ')}`);
  // The message feed is read as conversations: records of one thread stay together inside
  // their day, under the task they belong to. Day and thread both matter — a feed grouped
  // by thread alone, or left in plain chronological order, breaks this expectation.
  const taskTitle = new Map((raw.tasks || []).map(task => [String(task.id), task.title]));
  const groups = new Map();
  for (const {row} of feed) {
    const thread = String(row.thread || row.task || '');
    if (!thread) continue;
    const key = `${localDay(row.at)}\u0000${thread}`;
    groups.set(key, (groups.get(key) || 0) + 1);
  }
  const expectedHeads = [...groups.entries()].filter(([, total]) => total > 1)
    .map(([key, total]) => {
      const thread = key.split('\u0000')[1];
      return `${stripTags(plain(taskTitle.get(thread) ?? thread)) || thread} × ${total}`;
    }).sort();
  const headers = (page) => [...page.matchAll(/<h4 class="hv-thread"><span>([\s\S]*?)<\/span><small>(\d+)<\/small><\/h4>/g)]
    .map(match => `${stripTags(plain(match[1]))} × ${match[2]}`).sort();
  check(`${prefix} threaded records group under their task`,
    headers(markup).join('|') === expectedHeads.join('|'),
    `expected ${expectedHeads.length} header(s) [${expectedHeads.slice(0, 2).join(' | ')}], `
    + `rendered ${headers(markup).length} [${headers(markup).slice(0, 2).join(' | ')}]`);
  check(`${prefix} threaded records group under their task (ru)`,
    headers(markupRu).join('|') === expectedHeads.join('|'), `rendered ${headers(markupRu).length}`);
  // The union belongs to the message feed; the technical log keeps its own records.
  const technicalExpected = [...(raw.events || []), ...(raw.communications || [])]
    .filter(row => channelOf(row) === 'technical').length;
  const ctx = context(data, 'en');
  ctx.filters('communications').channel = 'technical';
  const technical = rows(renderView('communications', ctx));
  check(`${prefix} the technical log keeps its own records`, technical === technicalExpected,
    `${technical} of ${technicalExpected}`);
}

// The board: lanes count their own cards, every card is legible, a dependency chip
// repeats a blocker the snapshot really declares, and the preview line is never a
// structured record coerced to text. The board is the Missions tab.
function verifyTasks(html, raw, prefix) {
  const markup = html['missions.en'] || '';
  const lanes = [...markup.matchAll(/<section class="hv-lane[^"]*"><header>[\s\S]*?<h3>([^<]*)<\/h3><small>(\d+)<\/small><\/header><div>([\s\S]*?)<\/div><\/section>/g)];
  check(`${prefix} lanes are labelled and counted`, lanes.length > 0, 'no lanes rendered');
  const laneCards = (body) => (body.match(/class="hv-task"/g) || []).length;
  const miscounted = lanes.filter(([, , count, body]) => String(laneCards(body)) !== count)
    .map(([, name, count, body]) => `${name}: header ${count}, cards ${laneCards(body)}`);
  check(`${prefix} every lane count matches its cards`, miscounted.length === 0, miscounted.join(', '));
  const cards = [...markup.matchAll(/class="hv-task"[\s\S]*?<\/button>/g)].map((match) => match[0]);
  check(`${prefix} every card carries a title and a status`,
    cards.length > 0 && cards.every((card) => /class="hcc-status[^"]*"/.test(card) && /<strong>[^<—]/.test(card)),
    `${cards.length} card(s)`);
  const chips = cards.map((card) => [stripTags(card.match(/class="hv-task-top"><span>([^<]*)/)?.[1]),
    card.match(/Dependencies · (\d+)/)?.[1]]).filter(([, count]) => count != null);
  const wrongDeps = chips.filter(([id, count]) => {
    const task = (raw.tasks || []).find((item) => String(item.id) === id);
    return !task || declaredDeps(task) !== Number(count);
  }).map(([id, count]) => `${id}: chip ${count} of ${declaredDeps((raw.tasks || []).find((item) => String(item.id) === id) || {})}`);
  check(`${prefix} dependency chips repeat a declared blocker`, wrongDeps.length === 0,
    wrongDeps.join(', ') || `${chips.length} chip(s), all declared`);
  // Today the collector sends no `activity` and no `description` on live tasks, so a
  // board may legitimately render no preview line at all. What must never happen is a
  // structured record reaching the card as text: the card interpolates `activity` with
  // no shape check, so the day the collector starts shipping a record there, this fails.
  const previews = [...markup.matchAll(/class="hv-task-preview">([\s\S]*?)<\/span>/g)].map((m) => stripTags(m[1]));
  check(`${prefix} no card previews a coerced record`,
    previews.every((line) => line && !line.includes('[object Object]') && line !== 'undefined'),
    `${previews.length} preview line(s)`);
}

// --- polling guards -----------------------------------------------------------

// The refresh loop is DOM- and timer-driven, so the harness cannot drive it, but
// two of its invariants are ordering contracts inside poll() and are worth
// pinning to the source.
heading('Polling guards (app.js)');
const appSource = readFileSync(new URL('app.js', web), 'utf8');
const pollStart = appSource.indexOf('async function poll(');
const pollBody = pollStart < 0 ? '' : appSource.slice(pollStart, appSource.indexOf('\n}\n', pollStart));
const guardRelease = pollBody.indexOf('state.polling = false');
const epochCheck = pollBody.indexOf('if (epoch !== state.epoch');
check('poll() body is found in app.js', pollBody.length > 0, 'did the refresh loop move?');
check('the polling guard is released before the epoch check',
  guardRelease >= 0 && epochCheck >= 0 && guardRelease < epochCheck,
  `guard ${guardRelease}, epoch ${epochCheck}`);
check('returning to the tab forces an immediate read',
  /visibilitychange[^\n]*poll\(true\)/.test(appSource));

// --- demo fixture ------------------------------------------------------------

heading('Demo fixture');
const demoHtml = renderAll('demo', demoData(), true);
check('demo team lists the roster', demoHtml['team.en'] && demoHtml['team.en'].includes('worker_atlas'));
check('demo graph draws its links', demoHtml['graph.en']?.includes('class="hcc-edges">'));
// One tab, one graph: the navigation must not grow a second page that draws the team.
check('the team tab is the only route to the graph',
  !/\n\s*(graph|squad):\s*\[/.test(appSource) &&
    /if \(state\.view === 'team'\)[\s\S]*?renderGraph\(ctx\)[\s\S]*?renderView\('team'/.test(appSource) &&
    (appSource.match(/renderGraph\(ctx\)/g) || []).length === 1,
  'the unified team page must render the graph and the roster in one route');
verifyCounters(demoHtml, demoData(), demoData(), 'demo');
verifyTasks(demoHtml, demoData(), 'demo');
verifyCommsFeed(demoHtml, demoData(), demoData(), 'demo');

// Fixed semantic probes run even when an authenticated snapshot is unavailable.
heading('Department ownership, task identity, and transient signals');
{
  const data = demoData();
  const now = new Date().toISOString();
  data.agents = [
    {id:'profile:default',profile:'default',name:'Lead',kind:'profile',status:'idle'},
    {id:'profile:a',profile:'a',name:'A',kind:'profile',parent:'profile:default',state:'blocked',status:'idle',current_task:null},
    {id:'profile:b',profile:'b',name:'B',kind:'profile',parent:'profile:default',state:'working',status:'working',current_task:{id:'board:active',board:'board',title:'Correct task',status:'running'}},
    {id:'pi_job:open',name:'Open job',kind:'pi_job',parent:'profile:b',status:'running',active:true},
    {id:'pi_job:old',name:'Old job',kind:'pi_job',parent:'profile:a',status:'completed',active:false,current_task:null,bound_task:{id:'board:done',board:'board',title:'Archived binding',status:'done'}},
    {id:'subagent:nested',name:'Nested',kind:'subagent',parent:'pi_job:open',status:'running',active:true},
  ];
  data.tasks=[{id:'board:blocked',board:'board',assignee:'a',status:'blocked',title:'Must not become current'}, {id:'board:active',board:'board',assignee:'b',status:'running',title:'Correct task'}];
  data.piAgents=[];data.piLinks=[];data.links=[];data.pi_jobs=[];data.events=[];data.communications=[];
  data.edges=[
    {from:'profile:b',to:'pi_job:open',kind:'delegate',active:true,at:now},
    {from:'pi_job:open',to:'subagent:nested',kind:'delegate',active:true,at:now},
    {from:'profile:b',to:'profile:a',kind:'handoff',active:false,at:new Date(Date.now()-3600000).toISOString()},
    {from:'profile:ghost',to:'profile:a',kind:'delegate',active:true,at:now},
    {from:'profile:a',to:'profile:a',kind:'message',active:true,at:now},
    {from:'profile:a',to:'profile:b',kind:'message',active:true,at:new Date(Date.now()+3600000).toISOString()},
  ];
  const ctx=context(data,'en');
  const html=renderGraph(ctx);
  const nodes=canvasNodes(html);
  check('default canvas includes staff, working jobs and nested executors',nodes.size===5 && nodes.has('subagent:nested') && !nodes.has('pi_job:old'));
  check('unknown sender never creates an employee',!html.includes('profile:ghost'));
  const taskA=/<article[^>]*data-graph-node-id="profile:a"[\s\S]*?<\/article>/.exec(html)?.[0] || '';
  check('explicit null current_task overrides blocked-card fallback',taskA.includes('No active assignment') && !taskA.includes('data-graph-task'));
  check('exact current task is clickable on its actual owner',/data-graph-task="board:active"/.test(html));
  check('a real recorded handoff is drawn as a dependency',html.includes('data-graph-link="dependency" data-graph-from="profile:b" data-graph-to="profile:a"'));
  check('only the two timely directed transfers animate',(html.match(/data-flow-edge=/g)||[]).length===2);
  check('a parent reporting line never moves',!/<path class="hier-line is-live/.test(html));
  check('transfers have a finite animation',!html.includes('repeatCount="indefinite"'));
  ctx.filters('graph').showHistory=true;
  const history=renderGraph(ctx);
  check('completed executors remain explicitly accessible',canvasNodes(history).has('pi_job:old') && canvasNodes(history).size===6);
  check('completed executor retains its proven task history',history.includes('data-graph-task="board:done"'));
  const base=treeWorld(data.agents), changed=treeWorld(data.agents.map(agent=>({...agent,status:'working',active:true})));
  check('node geometry is independent of observed activity',JSON.stringify([...base.coords])===JSON.stringify([...changed.coords]));
  // Board/profile filters intersect, and keep only verified ancestors as context.
  data.boards=[{slug:'alpha',name:'Alpha board',total:7},{slug:'beta',name:'Beta board',total:3},{slug:'empty',name:'Empty snapshot board',total:16}];
  data.agents.push({id:'profile:c',profile:'c',name:'Idle C',kind:'profile',parent:'profile:default',state:'idle',status:'idle',current_task:null});
  data.agents[0].current_task={id:'beta:lead',board:'beta',title:'OTHER BOARD LEAD TASK',status:'running'};
  data.agents[2]={...data.agents[2],name:'mercury',department_role:'mercury — Релизы и приёмка',current_task:{id:'beta:b',board:'beta',title:'OTHER BOARD CURRENT TASK',status:'running'}};
  data.agents[3].bound_task={id:'alpha:job',board:'alpha',title:'Alpha job task',status:'running'};
  data.agents[5].bound_task=data.agents[3].bound_task;
  data.agents[4].bound_task={id:'beta:old',board:'beta',title:'OTHER BOARD OLD TASK',status:'done'};
  data.tasks=[{id:'alpha:a',board:'alpha',assignee:'a',title:'Alpha old assignment',status:'done'},{id:'beta:b',board:'beta',assignee:'b',title:'OTHER BOARD CURRENT TASK',status:'running'}];
  data.edges=[{from:'profile:b',to:'pi_job:open',kind:'delegate',board:'alpha',at:now,active:true},{from:'pi_job:open',to:'subagent:nested',kind:'delegate',board:'alpha',at:now,active:true},{from:'profile:a',to:'profile:b',kind:'handoff',board:'beta',detail:'OTHER BOARD LINK',at:now,active:true}];
  data.communications=[{id:'alpha-message',channel:'communication',kind:'message',board:'alpha',task:'alpha:a',from:'profile:a',to:'profile:b',at:now,title:'Alpha transfer',body:'ALPHA MESSAGE'}, {id:'beta-message',channel:'communication',kind:'message',board:'beta',task:'beta:b',from:'profile:a',to:'profile:b',at:now,title:'Other transfer',body:'OTHER BOARD MESSAGE'}];
  Object.assign(ctx.filters('graph'),{board:'alpha',profile:'',showHistory:false});
  const alpha=renderGraph(ctx);
  check('department filters use authoritative board inventory and include idle staff',alpha.includes('value="empty"') && alpha.includes('value="profile:c"'));
  check('board scope preserves verified owners and their nested execution',canvasNodes(alpha).size===5 && canvasNodes(alpha).has('profile:default') && canvasNodes(alpha).has('profile:b') && canvasNodes(alpha).has('subagent:nested'));
  check('board scope excludes foreign task labels, messages and directed edges',!alpha.includes('OTHER BOARD') && !alpha.includes('data-graph-link="dependency" data-graph-from="profile:a" data-graph-to="profile:b"'));
  check('board coverage distinguishes snapshot window from full board',/hcc-dept-coverage[\s\S]*?<strong>1<\/strong> \/ 7/.test(alpha));
  check('latest scoped transfer opens its explicitly linked task',/<button[^>]*class="hcc-dept-transfer"[^>]*data-graph-task="alpha:a"/.test(alpha));
  check('department role omits the repeated employee name',alpha.includes('<small>Релизы и приёмка</small>') && !alpha.includes('mercury — Релизы'));
  check('profile count label precedes its numeral',/data-graph-kind="profile"[^>]*>Profiles <strong>4<\/strong>/.test(alpha));
  Object.assign(ctx.filters('graph'),{profile:'profile:a'});
  const alphaA=renderGraph(ctx);
  check('board and employee filters use intersection with ancestors only',[...canvasNodes(alphaA)].sort().join('|')==='profile:a|profile:default');
  check('historical assignment does not become an employee current task',!/<article[^>]*data-graph-node-id="profile:a"[\s\S]*?data-graph-task=[\s\S]*?<\/article>/.test(alphaA));
  Object.assign(ctx.filters('graph'),{profile:'profile:c'});
  const empty=renderGraph(ctx);
  check('empty intersection does not keep a misleading Lead node',canvasNodes(empty).size===0 && empty.includes('No matching records in this snapshot'));
  Object.assign(ctx.filters('graph'),{board:'',profile:'profile:c'});
  check('an idle employee remains selectable without a board scope',[...canvasNodes(renderGraph(ctx))].sort().join('|')==='profile:c|profile:default');
  Object.assign(ctx.filters('graph'),{board:'empty',profile:''});
  const emptyBoard=renderGraph(ctx);
  check('a board outside the snapshot remains selectable and honestly empty',canvasNodes(emptyBoard).size===0 && /hcc-dept-coverage[\s\S]*?<strong>0<\/strong> \/ 16/.test(emptyBoard));

}

heading('Completed transfer endpoints survive only their signal window');
{
  const realNow = Date.now;
  const sentAt = realNow() - 1000;
  let clock = sentAt + 1000;
  Date.now = () => clock;
  try {
    const data = demoData();
    const binding = {id:'alpha:result',board:'alpha',title:'Finished nested work',status:'done'};
    data.agents = [
      {id:'profile:default',profile:'default',name:'Lead',kind:'profile',status:'idle'},
      {id:'profile:a',profile:'a',name:'Owner A',kind:'profile',parent:'profile:default',status:'idle',current_task:null},
      {id:'profile:b',profile:'b',name:'Other owner B',kind:'profile',parent:'profile:default',status:'idle',current_task:null},
      {id:'pi_job:finished',name:'Finished job',kind:'pi_job',parent:'profile:a',status:'completed',state:'completed',active:false,current_task:null,bound_task:binding},
      {id:'subagent:finished',name:'Finished child',kind:'subagent',parent:'pi_job:finished',status:'completed',state:'completed',active:false,current_task:null,bound_task:binding},
    ];
    data.boards=[{slug:'alpha',name:'Alpha',total:1},{slug:'beta',name:'Beta',total:0}];
    data.tasks=[{...binding,assignee:'a'}];
    data.piAgents=[];data.piLinks=[];data.links=[];data.pi_jobs=[];data.edges=[];data.events=[];
    // Delivered is a recorded event, not an executing child: active:false must stay false.
    data.communications=[{id:'return:finished-child',channel:'communication',kind:'result',at:new Date(sentAt).toISOString(),active:false,
      from:'pi',to:'pi',from_id:'subagent:finished',to_id:'pi_job:finished',board:'alpha',task:'alpha:result',title:'Child returned its result',body:'Finished result'}];
    const ctx=context(data,'en');
    const fresh=renderGraph(ctx);
    check('fresh result retains both completed endpoints with history hidden',canvasNodes(fresh).has('subagent:finished') && canvasNodes(fresh).has('pi_job:finished') && !ctx.filters('graph').showHistory);
    check('retained result endpoints keep their verified owner and Lead',canvasNodes(fresh).has('profile:a') && canvasNodes(fresh).has('profile:default'));
    const child=/<article[^>]*data-graph-node-id="subagent:finished"[\s\S]*?<\/article>/.exec(fresh)?.[0] || '';
    check('retaining a result sender never marks completed work active',child.includes('data-state="completed"') && child.includes('Completed') && fresh.includes('data-graph-active-count="0"'));
    const reverse=/<g[^>]*data-graph-from="subagent:finished" data-graph-to="pi_job:finished"[\s\S]*?<\/g>/.exec(fresh)?.[0] || '';
    const reversePath=/<path d="([^"]*)" class="kind-message"/.exec(reverse)?.[1];
    const packetPath=/<circle[^>]*data-packet-index="0"[\s\S]*?<animateMotion path="([^"]*)"/.exec(fresh)?.[1];
    check('the result packet follows the child-to-job directed line',Boolean(reversePath) && packetPath===reversePath);
    clock=sentAt+44999;
    check('completed endpoints persist up to the transfer TTL',canvasNodes(renderGraph(ctx)).has('subagent:finished'));
    clock=sentAt+45000;
    const expired=renderGraph(ctx);
    check('at TTL expiry completed endpoints and reverse packet disappear',!canvasNodes(expired).has('subagent:finished') && !canvasNodes(expired).has('pi_job:finished') && !expired.includes('data-packet-index='));
    ctx.filters('graph').showHistory=true;
    const history=renderGraph(ctx);
    check('expired completed endpoints remain accessible through history without replay',canvasNodes(history).has('subagent:finished') && canvasNodes(history).has('pi_job:finished') && !history.includes('data-packet-index='));
    ctx.filters('graph').showHistory=false;
    clock=sentAt-1;
    check('future-dated results do not retain completed executors',!canvasNodes(renderGraph(ctx)).has('subagent:finished'));
    clock=sentAt+1000;
    Object.assign(ctx.filters('graph'),{board:'alpha',profile:'profile:a'});
    const matching=renderGraph(ctx);
    check('matching board and owner retain the result with ancestry only',[...canvasNodes(matching)].sort().join('|')==='pi_job:finished|profile:a|profile:default|subagent:finished');
    ctx.filters('graph').board='beta';
    check('a fresh result cannot override an unrelated board filter',canvasNodes(renderGraph(ctx)).size===0);
    Object.assign(ctx.filters('graph'),{board:'alpha',profile:'profile:b'});
    check('a fresh result cannot override an unrelated owner intersection',canvasNodes(renderGraph(ctx)).size===0);
    Object.assign(ctx.filters('graph'),{board:'alpha',profile:'profile:a',kind:'profile'});
    check('profile-only mode does not silently reintroduce completed executors',!canvasNodes(renderGraph(ctx)).has('subagent:finished') && !canvasNodes(renderGraph(ctx)).has('pi_job:finished'));
    delete ctx.filters('graph').kind;
    data.communications[0].from_id='subagent:unverified';
    const unverified=renderGraph(ctx);
    check('an unresolved result endpoint cannot retain the other completed endpoint',!canvasNodes(unverified).has('pi_job:finished') && !canvasNodes(unverified).has('subagent:unverified'));
  } finally { Date.now=realNow; }
}

heading('Attested pending calls stay visible without becoming active');
{
  const data=demoData();
  const binding={id:'alpha:pending',board:'alpha',title:'Current parent task',status:'running'};
  const child=(id,extra={})=>({id:`subagent:${id}`,name:id,kind:'subagent',parent:'pi_job:open-pending',status:'unknown',state:'unknown',active:false,
    activity:{state:'unknown'},observed:true,call_pending:true,current_call:true,bound_task:binding,...extra});
  const pending=child('pending-current',{startedAt:new Date(Date.now()-75000).toISOString()});
  const parent={id:'pi_job:open-pending',name:'Open parent',kind:'pi_job',parent:'profile:owner',status:'running',active:true,bound_task:binding};
  data.agents=[{id:'profile:default',profile:'default',name:'Lead',kind:'profile',status:'idle'},
    {id:'profile:owner',profile:'owner',name:'Owner',kind:'profile',parent:'profile:default',status:'idle',current_task:null},
    {id:'profile:other',profile:'other',name:'Other',kind:'profile',parent:'profile:default',status:'idle',current_task:null},
    parent,pending,child('past-turn',{current_call:false}),child('unobserved',{observed:false}),
    child('unknown-only',{call_pending:undefined,current_call:undefined}),child('finished',{status:'completed',state:'completed'})];
  data.boards=[{slug:'alpha',name:'Alpha',total:1},{slug:'beta',name:'Beta',total:0}];
  data.tasks=[{...binding,assignee:'owner'}];
  data.piAgents=[];data.piLinks=[];data.links=[];data.pi_jobs=[];data.events=[];data.communications=[];
  // The actual delegation is old: pending must survive its expired signal window,
  // but cannot manufacture ongoing transport or a live-process claim.
  data.edges=[{from:parent.id,to:pending.id,kind:'delegate',board:'alpha',active:true,at:new Date(Date.now()-120000).toISOString()}];
  const ctx=context(data,'en');
  ctx.filters('graph').selected=pending.id;
  const html=renderGraph(ctx);
  check('an attested current pending call stays visible beyond transfer TTL',canvasNodes(html).has(pending.id) && canvasNodes(html).has(parent.id));
  check('old-turn, unobserved, terminal and unknown-only calls remain hidden',!['past-turn','unobserved','finished','unknown-only'].some(id=>canvasNodes(html).has(`subagent:${id}`)));
  const pendingCard=/<article[^>]*data-graph-node-id="subagent:pending-current"[\s\S]*?<\/article>/.exec(html)?.[0] || '';
  check('pending visibility keeps unknown activity and does not increase activeCount',pendingCard.includes('data-state="unknown"') && html.includes('data-graph-active-count="1"') && pending.active===false);
  check('pending shows observed result wait and call age without claiming process phase',pendingCard.includes('Awaiting result') && pendingCard.includes('<time title="Since the call">1m</time>'));
  check('pending evidence alone creates no flow or packet',!html.includes('data-flow-edge=') && !html.includes('data-packet-index=') && !/<path class="hier-line is-live/.test(html));
  check('pending dossier explicitly says execution is unconfirmed',html.includes('Awaiting evidence of execution or a result.'));
  const archiveToggle=/data-graph-history-toggle[^>]*>([\s\S]*?)<\/button>/.exec(html)?.[1] || '';
  check('attested pending is not counted among hidden completed executors',/Completed executors · 4$/.test(plain(archiveToggle)));
  Object.assign(ctx.filters('graph'),{board:'alpha',profile:'profile:owner'});
  check('pending visibility respects matching board and verified owner',canvasNodes(renderGraph(ctx)).has(pending.id));
  ctx.filters('graph').board='beta';
  check('pending does not bypass an unrelated board filter',canvasNodes(renderGraph(ctx)).size===0);
  Object.assign(ctx.filters('graph'),{board:'alpha',profile:'profile:other'});
  check('pending does not bypass an unrelated owner intersection',canvasNodes(renderGraph(ctx)).size===0);
  Object.assign(ctx.filters('graph'),{board:'',profile:''});
  parent.active=false;
  check('pending requires a positively open parent',!canvasNodes(renderGraph(ctx)).has(pending.id));
  parent.active=true;parent.status='completed';
  check('terminal parent rejects inconsistent stale pending evidence',!canvasNodes(renderGraph(ctx)).has(pending.id));
  parent.status='running';pending.parent='pi_job:unverified';
  check('pending cannot invent a missing job parent',!canvasNodes(renderGraph(ctx)).has(pending.id));
  pending.parent=parent.id;pending.current_call=false;
  check('a call stops being retained when its current-turn attestation ends',!canvasNodes(renderGraph(ctx)).has(pending.id));
  pending.active=true;pending.status='running';pending.state='running';pending.activity={state:'running'};
  const live=renderGraph(ctx);
  check('independent backend active evidence still shows and counts a real executor',canvasNodes(live).has(pending.id) && live.includes('data-graph-active-count="2"'));
  pending.active=false;pending.status='unknown';pending.state='unknown';pending.activity={state:'unknown'};
  data.communications=[{id:'fresh-pending-result',channel:'communication',kind:'result',from_id:pending.id,to_id:parent.id,from:'pi',to:'pi',board:'alpha',task:'alpha:pending',at:new Date().toISOString(),active:false,title:'Observed result',body:'Result recorded'}];
  check('a real fresh return retains normal TTL behavior independently of pending flags',canvasNodes(renderGraph(ctx)).has(pending.id) && renderGraph(ctx).includes('data-packet-index='));
  data.communications=[];ctx.filters('graph').showHistory=true;
  check('unconfirmed past calls remain inspectable through explicit history',canvasNodes(renderGraph(ctx)).has('subagent:past-turn'));
}

heading('Short reciprocal transfers keep readable arrow directions');
{
  const points=path=>path.match(/-?\d+(?:\.\d+)?(?:e[+-]?\d+)?/gi).map(Number).reduce((out,value,i,all)=>{if(i%2===0)out.push({x:value,y:all[i+1]});return out;},[]);
  const sample=(p,t)=>({x:(1-t)**3*p[0].x+3*(1-t)**2*t*p[1].x+3*(1-t)*t*t*p[2].x+t**3*p[3].x,
    y:(1-t)**3*p[0].y+3*(1-t)**2*t*p[1].y+3*(1-t)*t*t*p[2].y+t**3*p[3].y});
  const box={w:246,h:132};
  const inside=(point,center,radius=0)=>Math.abs(point.x-center.x)<box.w/2+radius-1e-8 && Math.abs(point.y-center.y)<box.h/2+radius-1e-8;
  const badDirection=[],intrusions=[],collapsed=[];
  for(const vertical of [true,false]) for(const gap of [16,20,28,40,64]) {
    const a={x:200,y:200};
    const b=vertical ? {x:208,y:200+box.h+gap} : {x:200+box.w+gap,y:208};
    const lanes=[];
    for(const reverse of [false,true]) for(const bend of [0,26,-26,50,-50]) {
      const from=reverse?b:a,to=reverse?a:b;
      const p=points(edgePath(from,to,bend,{from:box,to:box}));
      const tangent={x:p[3].x-p[2].x,y:p[3].y-p[2].y};
      const magnitude=Math.hypot(tangent.x,tangent.y);
      const direction=Math.sign(vertical ? to.y-from.y : to.x-from.x);
      const along=vertical?tangent.y:tangent.x,across=vertical?tangent.x:tangent.y;
      if(!magnitude || along*direction<=0 || Math.abs(across)>1e-8)badDirection.push(`${vertical}/${gap}/${reverse}/${bend}`);
      // Both visible stroke and the radius-4 packet stay in the gutter. Also
      // inspect the actual 12px arrowhead footprint, not only its center point.
      for(let i=0;i<=30;i++) {
        const point=sample(p,i/30);
        if(inside(point,a,4)||inside(point,b,4))intrusions.push(`packet ${vertical}/${gap}/${bend}`);
      }
      const u={x:tangent.x/magnitude,y:tangent.y/magnitude};
      for(const [along,cross] of [[2,0],[-10,5.4],[-10,-5.4]]) {
        const point={x:p[3].x+u.x*along-u.y*cross,y:p[3].y+u.y*along+u.x*cross};
        if(inside(point,a)||inside(point,b))intrusions.push(`arrow ${vertical}/${gap}/${bend}`);
      }
      if(!reverse)lanes.push(sample(p,.5)[vertical?'x':'y']);
    }
    if(new Set(lanes.map(value=>value.toFixed(5))).size!==lanes.length)collapsed.push(`${vertical}/${gap}`);
  }
  check('short vertical and horizontal return arrows point into the target face',badDirection.length===0,badDirection.slice(0,3).join(', '));
  check('short-path packets and arrowheads stay outside both cards',intrusions.length===0,intrusions.slice(0,3).join(', '));
  check('independent short fan lanes never collapse to one route',collapsed.length===0,collapsed.join(', '));
  const long=points(edgePath({x:100,y:100},{x:500,y:400},26,{from:{w:160,h:144},to:{w:160,h:144}}));
  const expected=[{x:182,y:161.5},{x:222.08,y:196.22},{x:291.68,y:342.38},{x:414,y:335.5}];
  check('normal long curve and its fan retain their existing geometry',long.every((point,i)=>Math.abs(point.x-expected[i].x)<1e-8 && Math.abs(point.y-expected[i].y)<1e-8));
  const data=demoData(), at=new Date().toISOString();
  data.agents=[{id:'profile:default',profile:'default',name:'Lead',kind:'profile',status:'idle'},
    {id:'profile:owner',profile:'owner',name:'Owner',kind:'profile',parent:'profile:default',status:'idle'},
    {id:'pi_job:short',name:'Job',kind:'pi_job',parent:'profile:owner',status:'running',active:true},
    {id:'subagent:short',name:'Child',kind:'subagent',parent:'pi_job:short',status:'completed',active:false}];
  data.links=[];data.piLinks=[];data.piAgents=[];data.pi_jobs=[];data.edges=[];data.events=[];data.tasks=[];
  data.communications=[{id:'short-out',channel:'communication',kind:'delegation',at,from:'pi_job:short',to:'subagent:short',body:'Delegated'},
    {id:'short-return',channel:'communication',kind:'result',at,from:'subagent:short',to:'pi_job:short',body:'Returned',active:false}];
  const html=renderGraph(context(data,'en'));
  const group=(from,to)=>new RegExp(String.raw`<g[^>]*data-graph-from="${from}" data-graph-to="${to}"[\s\S]*?<\/g>`).exec(html)?.[0] || '';
  const outward=/<path d="([^"]*)" class="kind-delegation"/.exec(group('pi_job:short','subagent:short'))?.[1];
  const returned=/<path d="([^"]*)" class="kind-message"/.exec(group('subagent:short','pi_job:short'))?.[1];
  const packetPaths=[...html.matchAll(/<circle[^>]*data-packet-index="\d+"[\s\S]*?<animateMotion path="([^"]*)"/g)].map(match=>match[1]);
  check('both rendered short reciprocal packets use their exact visible shafts',Boolean(outward&&returned) && packetPaths.length===2 && packetPaths.includes(outward) && packetPaths.includes(returned));
  const outPoints=outward&&points(outward),returnPoints=returned&&points(returned);
  check('rendered child return has an upward arrow in its own separated lane',Boolean(outPoints&&returnPoints) && returnPoints[3].y<returnPoints[2].y && Math.abs(returnPoints[3].x-returnPoints[2].x)<1e-8 && Math.abs(outPoints[0].x-returnPoints[0].x)>20);
}

heading('Department Pi mirrors collapse without losing genuine children');
{
  const data=demoData(), at=new Date().toISOString();
  const jobId='pb-mercury-proven',job=`pi_job:${jobId}`,mirror='pi:b61efc98512541f5ba136a1f';
  const binding={id:'dept-demo:card',board:'dept-demo',title:'Mercury task',status:'running'};
  data.agents=[{id:'profile:default',profile:'default',name:'Lead',kind:'profile',status:'idle'},
    {id:'profile:mercury',profile:'mercury',name:'Mercury',kind:'profile',parent:'profile:default',status:'unknown',activity:{state:'waiting_subagent'}},
    {id:job,jobId,name:'Canonical job',kind:'pi_job',parent:'profile:mercury',status:'running',active:true,bound_task:binding},
    {id:mirror,jobId,name:'Pi Bridge',role:'Pi Bridge',kind:'pi',parent:job,status:'running',active:true,bound_task:binding},
    {id:'subagent:worker',jobId,name:'worker',kind:'subagent',parent:mirror,status:'completed',active:false,bound_task:binding}];
  data.boards=[{slug:'dept-demo',name:'Demo',total:1}];data.tasks=[{...binding,assignee:'mercury'}];
  data.piAgents=[];data.pi_jobs=[];data.links=[];data.piLinks=[];data.edges=[];data.events=[];
  data.communications=[{id:'mirror-out',channel:'communication',kind:'delegation',at,from:mirror,to:'subagent:worker',body:'Delegate',board:'dept-demo'},
    {id:'mirror-return',channel:'communication',kind:'result',at,from:'subagent:worker',to:mirror,body:'Return',active:false,board:'dept-demo'},
    {id:'mirror-self',channel:'communication',kind:'delegation',at,from:job,to:mirror,body:'Technical session alias',board:'dept-demo'}];
  const original=JSON.stringify(data),ctx=context(data,'en');
  const html=renderGraph(ctx);
  check('proven same-job session mirror collapses into one canonical job',canvasNodes(html).has(job) && !canvasNodes(html).has(mirror) && canvasNodes(html).size===4);
  check('a real child under the mirror remains attached and visible',canvasNodes(html).has('subagent:worker') && (html.match(/class="hier-line"/g)||[]).length===3);
  check('Pi alias transfers canonicalize in both directions',html.includes(`data-graph-from="${job}" data-graph-to="subagent:worker"`) && html.includes(`data-graph-from="subagent:worker" data-graph-to="${job}"`));
  check('collapsed execution aliases never create a self-transfer',!html.includes(`data-graph-from="${job}" data-graph-to="${job}"`) && !html.includes('Technical session alias'));
  check('mirrored active execution is counted only once',html.includes('data-graph-active-count="1"') && /data-graph-kind="executor"[^>]*>Pi executors <strong>1<\/strong>/.test(html));
  check('department canonicalization never rewrites shared source data',JSON.stringify(data)===original);
  const ownerRow=/<button[^>]*class="hcc-agent-row" data-graph-agent="profile:mercury"[\s\S]*?<\/button>/.exec(html)?.[0] || '';
  const leadRow=/<button[^>]*class="hcc-agent-row" data-graph-agent="profile:default"[\s\S]*?<\/button>/.exec(html)?.[0] || '';
  check('department sidebar matches the actual activity instead of raw unknown status',ownerRow.includes('Waiting on a subagent') && !ownerRow.includes('>Unknown<'));
  check('department sidebar labels the default profile as Lead',leadRow.includes('<strong>Lead</strong>') && !leadRow.includes('<strong>default</strong>'));
  Object.assign(ctx.filters('graph'),{board:'dept-demo',profile:'profile:mercury'});
  check('canonical alias events preserve board/profile scope',canvasNodes(renderGraph(ctx)).has('subagent:worker'));
  data.recentPi={nodes:data.agents.slice(2),links:[{from:job,to:mirror,kind:'execution'},{from:mirror,to:'subagent:worker',kind:'delegation'}],at};
  ctx.filters('graph').mode='recent-pi';
  check('separate observed-route history keeps the original Pi session',canvasNodes(renderGraph(ctx)).has(mirror));
  data.recentPi.nodes.push({...data.agents[1],status:'completed'});
  const historical=renderGraph(ctx);
  const recordedOwner=/<button[^>]*class="hcc-agent-row" data-graph-agent="profile:mercury"[\s\S]*?<\/button>/.exec(historical)?.[0] || '';
  check('historical route sidebar retains its recorded status',recordedOwner.includes('Completed') && !recordedOwner.includes('Waiting on a subagent'));
  Object.assign(ctx.filters('graph'),{mode:'live',board:'',profile:''});
  data.agents.push({id:'pi:standalone',name:'Independent Pi',kind:'pi',parent:null,status:'running',active:true},
    {id:'pi:mismatch',name:'Different job session',kind:'pi',parent:job,jobId:'pb-other',status:'running',active:true},
    {id:'pi:unattested',name:'Unattested session',kind:'pi',parent:job,status:'running',active:true});
  const independent=renderGraph(ctx);
  check('standalone, different-job and missing-job-evidence Pi cards are not collapsed',['pi:standalone','pi:mismatch','pi:unattested'].every(id=>canvasNodes(independent).has(id)));
  // Three genuine children in one owner lane: the third return must travel around
  // the first two cards, not through their bodies after the mirror is removed.
  data.agents=data.agents.filter(agent=>!['pi:standalone','pi:mismatch','pi:unattested'].includes(agent.id));
  data.agents[4]={...data.agents[4],name:'A worker'};
  data.agents.push({id:'subagent:middle',jobId,name:'B worker',kind:'subagent',parent:job,status:'running',active:true,bound_task:binding},
    {id:'subagent:last',jobId,name:'C worker',kind:'subagent',parent:job,status:'completed',active:false,bound_task:binding});
  data.communications.push({id:'third-return',channel:'communication',kind:'result',at,from:'subagent:last',to:mirror,body:'Third child returned',active:false,board:'dept-demo'},
    {id:'third-out',channel:'communication',kind:'delegation',at,from:mirror,to:'subagent:last',body:'Third child delegated',board:'dept-demo'});
  const routed=renderGraph(ctx);
  const rectangles=[...routed.matchAll(/<article[^>]*style="left:([0-9.]+)px;top:([0-9.]+)px" data-graph-node-id="([^"]+)" data-graph-node-kind="([^"]+)"/g)]
    .map(match=>({x:Number(match[1]),y:Number(match[2]),id:match[3],w:246,h:match[4]==='profile'?176:132}));
  const drawnPaths=[...routed.matchAll(/<g class="hcc-edge[^>]*data-graph-from="([^"]+)" data-graph-to="([^"]+)"[\s\S]*?<path d="([^"]*)" class="kind-[^"]+"/g)].map(match=>({from:match[1],to:match[2],path:match[3]}));
  const collisions=[];
  for(const edge of drawnPaths) {
    const numbers=edge.path.match(/-?\d+(?:\.\d+)?(?:e[+-]?\d+)?/gi).map(Number);
    const points=numbers.reduce((out,value,i)=>{if(i%2===0)out.push({x:value,y:numbers[i+1]});return out;},[]);
    const samples=[];
    if(edge.path.includes(' C ')) for(let i=0;i<=100;i++) {
      const t=i/100,p=points;samples.push({x:(1-t)**3*p[0].x+3*(1-t)**2*t*p[1].x+3*(1-t)*t*t*p[2].x+t**3*p[3].x,y:(1-t)**3*p[0].y+3*(1-t)**2*t*p[1].y+3*(1-t)*t*t*p[2].y+t**3*p[3].y});
    } else for(let j=1;j<points.length;j++) for(let i=0;i<=100;i++) samples.push({x:points[j-1].x+(points[j].x-points[j-1].x)*i/100,y:points[j-1].y+(points[j].y-points[j-1].y)*i/100});
    for(const point of samples) if(rectangles.some(rect=>Math.abs(point.x-rect.x)<rect.w/2+4-1e-8 && Math.abs(point.y-rect.y)<rect.h/2+4-1e-8)) {collisions.push(`${edge.from}->${edge.to}`);break;}
  }
  check('genuine sibling cards do not occlude directed shafts or radius-4 packets',drawnPaths.length===4 && collisions.length===0,collisions.join(', '));
  const third=drawnPaths.find(edge=>edge.from==='subagent:last' && edge.to===job);
  check('a blocked child return uses an external gutter',Boolean(third) && third.path.includes(' L '));
  const packets=[...routed.matchAll(/<circle[^>]*data-packet-index="\d+"[\s\S]*?<animateMotion path="([^"]*)"/g)].map(match=>match[1]);
  check('detoured packets reuse the exact rendered paths',packets.length===4 && packets.every(path=>drawnPaths.some(edge=>edge.path===path)));
}

heading('Department resize reflows before the next snapshot');
{
  const keys=['window','ResizeObserver','requestAnimationFrame','cancelAnimationFrame'];
  const previous=new Map(keys.map(key=>[key,{present:Object.hasOwn(globalThis,key),value:globalThis[key]}]));
  const frames=new Map();
  let frameId=0, observer, cleanup, inObserver=false, reflows=0, fits=0;
  const stage={clientWidth:900,querySelector:()=>null};
  globalThis.window={innerWidth:1440};
  globalThis.ResizeObserver=class {
    constructor(callback) { this.callback=callback; observer=this; }
    observe() {}
    disconnect() { this.disconnected=true; }
  };
  globalThis.requestAnimationFrame=callback=>{ const id=++frameId; frames.set(id,callback); return id; };
  globalThis.cancelAnimationFrame=id=>frames.delete(id);
  const flush=()=>{ const pending=[...frames.values()]; frames.clear(); pending.forEach(callback=>callback()); };
  const notify=(width,viewport)=>{
    stage.clientWidth=width; window.innerWidth=viewport;
    inObserver=true;
    try { observer.callback(); } finally { inObserver=false; }
  };
  try {
    const data=demoData();
    data.agents=Array.from({length:15},(_,i)=>({id:i ? `profile:r${i}` : 'profile:default',profile:i ? `r${i}` : 'default',name:`Staff ${i}`,kind:'profile',parent:i ? 'profile:default' : null,status:'idle'}));
    data.links=[];data.piLinks=[];data.piAgents=[];data.edges=[];data.events=[];data.communications=[];data.tasks=[];data.pi_jobs=[];
    const ctx=context(data,'en');
    ctx.filters('graph').selected='profile:r3';
    let html=renderGraph(ctx);
    let reentered=false;
    const mount=()=>{
      cleanup?.();
      const columns=Number(/data-graph-columns="(\d+)"/.exec(html)[1]);
      const owners=Number(/data-graph-owners="(\d+)"/.exec(html)[1]);
      cleanup=observeGraphResize(stage,{columns,owners,
        onReflow:()=>{ reentered ||= inObserver; reflows+=1; html=renderGraph(ctx); mount(); },
        onFit:()=>{ reentered ||= inObserver; if (!ctx.filters('graph').zoom) fits+=1; },
      });
    };
    mount();
    notify(900,1440);flush();
    check('desktop starts with three owner columns',html.includes('data-graph-columns="3"'));
    notify(302,390);
    check('resize batches work outside ResizeObserver',reflows===0 && frames.size===1);
    flush();
    check('mobile gets one owner column on the next frame without polling',reflows===1 && html.includes('data-graph-columns="1"') && !reentered);
    check('mobile width-fit keeps staff cards above 220px',246*Math.min(1,stage.clientWidth/treeWorld(data.agents).width)>220);
    check('resize preserves the selected employee',ctx.filters('graph').selected==='profile:r3' && /class="hcc-dept-node [^"]*is-selected[^"]*"[^>]*data-graph-node-id="profile:r3"/.test(html));
    Object.assign(ctx.filters('graph'),{zoom:1.6,x:-35,y:19});
    const manual=JSON.stringify(ctx.filters('graph'));
    const previousFits=fits;
    notify(530,600);notify(570,640);notify(610,680);
    check('successive width changes coalesce into one reflow frame',frames.size===1 && reflows===1);
    flush();
    check('manual zoom still permits immediate column reflow',reflows===2 && html.includes('data-graph-columns="2"'));
    check('manual zoom, pan and selection survive reflow unchanged',JSON.stringify(ctx.filters('graph'))===manual && fits===previousFits);
    notify(620,690);flush();
    check('width changes inside one breakpoint do not rebuild the graph',reflows===2 && fits===previousFits);
    notify(620,690);
    check('duplicate observer delivery queues no recursive work',frames.size===0 && !reentered);
    notify(900,1440);
    cleanup();
    check('unmount cancels a pending graph reflow',frames.size===0 && observer.disconnected===true);
    // Restore the shared layout width for the subsequent real-snapshot geometry checks.
    html=renderGraph(ctx);mount();notify(900,1440);flush();
  } finally {
    cleanup?.();
    for (const [key,saved] of previous) { if (saved.present) globalThis[key]=saved.value; else delete globalThis[key]; }
  }
}

// --- live snapshot ------------------------------------------------------------

if (!existsSync(snapshotPath)) {
  heading('Live snapshot');
  notes.push(`SKIPPED: no snapshot at ${snapshotPath}`);
} else {
  const raw = JSON.parse(readFileSync(snapshotPath, 'utf8'));
  const profiles = {
    single_profile_mode: false,
    profiles: (raw.agents || []).filter(agent => agent.kind === 'profile')
      .map(agent => ({name: agent.profile || agent.name, model: agent.model || null})),
  };
  globalThis.fetch = async (href) => {
    const path = new URL(href).pathname;
    const body = path.endsWith('/api/profiles') ? profiles : raw;
    return {ok: true, status: 200, statusText: 'OK', json: async () => body};
  };
  const data = await readLive();

  heading('Live mapping (readLive)');
  check('snapshot grants access', data.access === true);
  check('employees survive as names',
    data.employees.length === (raw.employees || []).length &&
    data.employees.every(name => typeof name === 'string' && name.trim()),
  `${data.employees.length} of ${(raw.employees || []).length}`);
  for (const key of ['agents', 'runs', 'events', 'communications', 'tasks', 'edges', 'pi_jobs', 'employees', 'piLinks']) {
    check(`${key} carried over`, data[key].length === (raw[key] || []).length,
      `${data[key].length} of ${(raw[key] || []).length}`);
  }
  check('metrics carried over', JSON.stringify(data.metrics) === JSON.stringify(raw.metrics));

  heading('Team tab');
  const liveHtml = renderAll('live', data, false);
  // "Active executors" counts the records that execute work and report it live. An
  // employee profile's v2 `state` is the authority for that; the older status
  // vocabulary is only the fallback for records that carry no state. The Pi runtime
  // bridge is listed on the page (the Team scope covers gateways and Pi roles) but it
  // carries work rather than doing it, and a Pi role is inventory until something is
  // dispatched from it.
  verifyCounters(liveHtml, raw, data, 'team');
  verifyTasks(liveHtml, raw, 'live');
  // agent.activity is a structured record; its state label and detail must reach
  // the Team rows as text. The label is the live signal, so it renders beside
  // lastAction rather than hiding behind it, and a record without lastAction
  // falls back to the activity text alone.
  const activity = (raw.agents || []).find(agent => agent.activity?.state === 'processing_context');
  if (activity) {
    check('activity record renders as text', liveHtml['team.en']?.includes('Processing context') &&
      liveHtml['team.en'].includes(activity.activity.detail),
      `agent ${activity.name}: label or detail missing from the team rows`);
    check('activity record renders as text (ru)', liveHtml['team.ru']?.includes('Обработка контекста'));
  } else {
    notes.push('team: no processing_context activity in this snapshot, text-render checks skipped');
  }
  // The shadowing class: lastAction used to swallow the activity line, leaving the
  // live state invisible for exactly the busiest agent.
  const shadowed = (raw.agents || []).find(agent => agent.lastAction &&
    agent.activity?.state === 'processing_context' && agent.activity.detail);
  if (shadowed) {
    // The join happens inside one row's work line, so requiring the exact
    // concatenation pins the activity to the agent that carries both fields.
    check('activity renders beside lastAction, not shadowed by it',
      liveHtml['team.en']?.includes(`${shadowed.lastAction} · Processing context`),
      `agent ${shadowed.name} carries both lastAction and live activity`);
  }
  // The actual department can be entirely idle between tasks. Exercise both
  // transitions on the same roster profile, independent of when CI collected it.
  const rosterProfile = data.agents.find(agent => agent.kind === 'profile');
  if (rosterProfile) {
    const renderState = (state, lang) => renderView('team', context({...data,
      agents:[{...rosterProfile,state}],piAgents:[],runs:[],issues:[]},lang));
    check('working state chip renders in both languages',
      renderState('working','en').includes('>Working<') && renderState('working','ru').includes('>В работе<'));
    check('an idle team has no working chip', !renderState('idle','en').includes('>Working<'));
  }
  // The team tab is the graph plus the monitor roster, so a name has to be reachable in one
  // of the two; nothing is allowed to disappear with the retired Team page.
  const roster = `${liveHtml['team.en'] || ''}${liveHtml['graph.en'] || ''}`;
  check('every employee is reachable on the team tab', (raw.employees || []).every(name => roster.includes(`>${name}<`)),
    'employee names missing from the team roster and the graph');

  heading('Communications tab');
  const routeOf = (html) => [...html.matchAll(/<span class="hv-event-route">([\s\S]*?)<\/span><span class="hv-event-title">/g)]
    .map((match) => plain(match[1]));
  // One route is "<from> → <to>"; labels are compared per side, so a name that merely
  // contains a kind label ("Async delegation") cannot stand in for the real thing.
  const routeSideNames = (route) => route.split('→').map((side) => side.trim());
  // The message feed is the union of the session stream and the board conversation, and
  // the expectation is computed from both raw collections, never from the render.
  const feed = feedOf(raw);
  const communication = feed.map(({row}) => row);
  const routes = routeOf(liveHtml['communications.en'] || '');
  check('every communication renders a route', routes.length === communication.length,
    `${routes.length} of ${communication.length} (`
    + `${(raw.events || []).filter(event => channelOf(event) === 'communication').length} from events, `
    + `${(raw.communications || []).filter(event => channelOf(event) === 'communication').length} from the boards)`);
  const rawIds = routes.filter(route => /(^|>|\s)(worker|session|profile|pi_job|pi|subagent|delegation|card):/.test(route));
  check('no typed identifier leaks into a route', rawIds.length === 0, rawIds.slice(0, 3).join(' | '));
  // The agent filter lists one option per endpoint, and it is the same stream: an
  // option labelled with a bare identifier is the same defect in a different control.
  const agentSelect = (liveHtml['communications.en'] || '').match(/<select id="hv-filter-agent"[\s\S]*?<\/select>/)?.[0] || '';
  const filterLabels = [...agentSelect.matchAll(/<option value="[^"]*"[^>]*>([^<]*)<\/option>/g)].map((match) => plain(match[1]));
  const rawFilterLabels = filterLabels.filter((label) => /(^|>|\s)(worker|session|profile|pi_job|pi|subagent|delegation|card):/.test(label));
  check('the agent filter never offers a bare identifier', filterLabels.length > 0 && rawFilterLabels.length === 0,
    rawFilterLabels.length ? rawFilterLabels.slice(0, 3).join(' | ') : `only the "All" option (${filterLabels.length})`);
  const records = [...(raw.agents || []), ...(raw.runs || [])];
  const resolves = (event, side) => {
    const typed = event[`${side}_id`];
    if (typeof typed === 'string' && typed.startsWith('pi_job:')) return true;
    const id = typed || (side === 'from' ? event.from : event.to);
    const name = side === 'from' ? event.fromName : event.toName;
    return Boolean(name) || (id != null && records.some(agent =>
      agent.id === id || agent.name === id || agent.profile === id));
  };
  const endpointOf = (event, side) => event[`${side}_id`] || event[side];
  const otherOf = (event, side) => endpointOf(event,side === 'from' ? 'to' : 'from');
  // A missing participant is labelled by its direction; an endpoint whose record
  // has been dropped reads as the kind of thing its identifier names.
  const partyLabels = {
    delegation: ['Delegation', 'Делегирование'], subagent: ['Subagent', 'Субагент'],
    worker: ['Worker run', 'Запуск воркера'], session: ['Session', 'Сессия'],
    pi: ['Pi Bridge', 'Pi-мост'], pi_job: ['Pi job', 'Pi-задание'], card: ['Task card', 'Карточка задачи'],
  };
  const routesRu = routeOf(liveHtml['communications.ru'] || '');
  for (const [side,en,ru] of [['from','Sender unknown','Отправитель неизвестен'],['to','Recipient unspecified','Адресат не указан']]) {
    const expected = communication.filter(event => !endpointOf(event,side) && !event[`${side}Name`] && otherOf(event,side)).length;
    const english = routes.reduce((count,route) => count + routeSideNames(route).filter(name => name === en).length,0);
    const russian = routesRu.reduce((count,route) => count + routeSideNames(route).filter(name => name === ru).length,0);
    check(`a missing ${side} participant has a truthful directional label`,english === expected,`${english} of ${expected}`);
    check(`a missing ${side} participant has a truthful directional label (ru)`,russian === expected,`${russian} of ${expected}`);
  }
  const typedJobs = [...new Set(communication.flatMap(event => [event.from_id,event.to_id]).filter(id => typeof id === 'string' && id.startsWith('pi_job:')))];
  check('typed Pi participants retain their exact job identity in both locales',typedJobs.every(id => routes.some(route => routeSideNames(route).includes(`Pi job ${id.slice(7)}`)) && routesRu.some(route => routeSideNames(route).includes(`Задание Pi ${id.slice(7)}`))),typedJobs.join(', '));
  const orphanPrefixes = [...new Set(communication.flatMap((event) => ['from', 'to']
    .filter((side) => endpointOf(event, side) && !resolves(event, side))
    .map((side) => String(endpointOf(event, side)).split(':')[0])
    .filter((prefix) => partyLabels[prefix])))];
  const unlabeled = orphanPrefixes.filter((prefix) => !routes.some((route) => routeSideNames(route).includes(partyLabels[prefix][0])));
  const unlabeledRu = orphanPrefixes.filter((prefix) => !routesRu.some((route) => routeSideNames(route).includes(partyLabels[prefix][1])));  if (!orphanPrefixes.length) notes.push('communications: no orphan endpoint in this snapshot, kind labels unexercised');
  check('an endpoint with no record reads as its kind', unlabeled.length === 0,
    `no label for ${unlabeled.join(', ')}`);
  check('an endpoint with no record reads as its kind (ru)', unlabeledRu.length === 0,
    `no label for ${unlabeledRu.join(', ')}`);
  check('routes keep both endpoints', routes.every(route => route.includes('→') || !route.includes('—')));
  verifyCommsFeed(liveHtml, raw, data, 'team');

  heading('Team tab · live graph');
  if (liveHtml['graph.en']) verifyGraph(liveHtml['graph.en'], raw);
  else check('graph renders for live data', false, 'render failed above');

  heading('Pi route placement');
  for (const field of ['recentPi', 'recentPiDelegation']) {
    const route = data[field];
    if (!route?.nodes?.length) { notes.push(`${field}: no route in this snapshot`); continue; }
    const positions = placeAgents(route.nodes, route.links);
    check(`${field} places every node`,
      positions.length === route.nodes.length && positions.every(pos => Number.isFinite(pos.x) && Number.isFinite(pos.y)),
      `${positions.length} of ${route.nodes.length}`);
    // A card is a box, so a placement is only usable when no two of them share pixels: route
    // playback draws every node it places, so an overlap here is a card printed over a card.
    const boxes = positions.map((pos, index) => ({x: pos.x, y: pos.y, w: index ? 152 : 164, h: index ? 136 : 158}));
    const clashes = [];
    boxes.forEach((box, index) => boxes.slice(index + 1).forEach((other, offset) => {
      if (Math.abs(box.x - other.x) * 2 < box.w + other.w
        && Math.abs(box.y - other.y) * 2 < box.h + other.h) {
        clashes.push(`${route.nodes[index].id} / ${route.nodes[index + 1 + offset].id}`);
      }
    }));
    check(`${field} places cards without overlapping them`, clashes.length === 0, clashes.slice(0, 4).join(', '));
  }

  heading('Department geometry remains readable and scrollable');
  {
    const shown = (data.agents || []).filter(agent => agent?.id);
    const world = treeWorld(shown);
    if (world) {
      const zoom = Math.min(1,900 / world.width);
      check('department width fits a readable 900px viewport',zoom >= .85,`${world.width}px, zoom ${zoom}`);
      check('every inventory node has finite coordinates',shown.every(agent => Number.isFinite(world.coords.get(agent.id)?.x) && Number.isFinite(world.coords.get(agent.id)?.y)));
      const overlaps = [];
      shown.forEach((a,i) => shown.slice(i+1).forEach(b => {
        const p = world.coords.get(a.id), q = world.coords.get(b.id);
        const ah = a.kind === 'profile' ? 176 : 132, bh = b.kind === 'profile' ? 176 : 132;
        if (Math.abs(p.x-q.x) < 246 && Math.abs(p.y-q.y)*2 < ah+bh) overlaps.push(`${a.id}/${b.id}`);
      }));
      check('actual department rectangles never overlap',overlaps.length === 0,overlaps.slice(0,4).join(', '));
      const changed = treeWorld(shown.map(agent => ({...agent,status:'working',active:true})));
      check('activity updates preserve node positions',JSON.stringify([...world.coords]) === JSON.stringify([...changed.coords]));
    }
    const band = count => treeWorld(Array.from({length:count},(_,i) => ({id:i ? `profile:p${i}` : 'profile:default',profile:i ? `p${i}` : 'default',kind:'profile',name:`P${i}`,parent:i ? 'profile:default' : null,status:'idle'})));
    const small=band(16), large=band(40);
    check('large staff lists spend page height without shrinking type',large.width === small.width && large.height > small.height,`${small.width}x${small.height} -> ${large.width}x${large.height}`);
    const source=readFileSync(new URL('graph.js',web),'utf8');
    check('department fit does not cap its height then shrink all text',/const room = model.hierarchy \? Infinity/.test(source) && /model.hierarchy \? Infinity : STAGE.max/.test(source));
  }

  heading('A connecting line ends in the gutter, never under a card');
  {
    // A card is opaque and painted above the lines, so an arrowhead that lands inside one states
    // nothing at all. Trimming every line by a fixed length cannot avoid that: cards are 160x144
    // and a working band stacks rows 170px apart, so neighbours can sit closer together than a
    // card is wide, and a fixed retraction then walks the end backwards into the card it was
    // pointing at — which is how most of the graph lost its directions once. Measure the ends of
    // every line the tree draws, against the rectangles as the browser draws them.
    const shown = (data.agents || []).filter(agent => agent && agent.id);
    const world = treeWorld(shown);
    if (!world) {
      notes.push('edge geometry: no parentage on the wire for this snapshot');
    } else {
      const population = new Set(shown.map(agent => agent.id));
      const core = shown[0]?.id;
      const boxOf = id => ({w:246,h:world.folded?.has(id) ? 132 : 176});
      const rects = shown.map(agent => {
        const point = world.coords.get(agent.id);
        const box = boxOf(agent.id);
        return {id: agent.id, x: point.x, y: point.y,
          left: point.x - box.w / 2, right: point.x + box.w / 2,
          top: point.y - box.h / 2, bottom: point.y + box.h / 2};
      });
      const rectOf = id => rects.find(rect => rect.id === id);
      const covers = (rect, at) => at.x > rect.left + 1 && at.x < rect.right - 1
        && at.y > rect.top + 1 && at.y < rect.bottom - 1;
      let lines = 0, shortest = Infinity;
      const own = [], intruders = [], stubs = [];
      for (const link of data.edges || []) {
        const from = link?.from, to = link?.to;
        if (!population.has(from) || !population.has(to) || from === to) continue;
        const ends = edgeEnds(rectOf(from), rectOf(to), boxOf(from), boxOf(to));
        const shaft = Math.hypot(ends.head.x - ends.start.x, ends.head.y - ends.start.y);
        lines += 1;
        shortest = Math.min(shortest, shaft);
        if (covers(rectOf(to), ends.head) || covers(rectOf(from), ends.start)) own.push(`${from}\u2192${to}`);
        const other = rects.find(rect => rect.id !== from && rect.id !== to && covers(rect, ends.head));
        if (other) intruders.push(`${from}\u2192${to} under ${other.id}`);
        if (shaft < 10) stubs.push(`${from}\u2192${to} ${shaft.toFixed(1)}px`);
      }
      check('no line ends inside the card it points at', own.length === 0, own.slice(0, 3).join(', '));
      check('no line end is hidden under a neighbouring card', intruders.length === 0,
        intruders.slice(0, 3).join(', '));
      check('every line keeps a shaft an arrow can sit on', stubs.length === 0,
        stubs.slice(0, 3).join(', '));
      notes.push(`edge geometry: ${lines} lines, shortest shaft ${Number.isFinite(shortest) ? shortest.toFixed(1) : 'n/a'}px`
        + (lines ? '' : ' (this snapshot draws no lines between placed agents)'));
    }
  }

  heading('Task history dialog');
  // The dialog renders nothing until it is clicked, which is how a broken one shipped green
  // once. Call its markup builder the way the click handler does, for both readings of the log.
  {
    const taskCtx = context(data, 'en');
    const [task] = data.tasks || [];
    const entries = (data.events || []).slice(-6).map(event => ({
      kind: event.kind, actor: event.from, target: event.to,
      text: event.body || event.detail || '', at: event.at, active: false,
    }));
    const historyPayload = {
      task: task ? {id: task.id, title: task.title, status: task.status, assignee: task.assignee, comments: []} : null,
      entries, truncated: false,
    };
    const dialog = renderTaskHistory(historyPayload, taskCtx, {mode: 'all'});
    const running = renderTaskHistory({task: null, entries, truncated: false}, taskCtx, {mode: 'active'});
    const rows = (markup) => (markup.match(/hcc-message-card/g) || []).length;
    check('the task dialog lists the events it was given', rows(dialog) === entries.length,
      `${rows(dialog)} of ${entries.length}`);
    check('the task dialog offers both readings of the log',
      dialog.includes('data-hist-mode="all"') && dialog.includes('data-hist-mode="active"'));
    check('the still-running reading never invents a row', rows(running) <= rows(dialog));
    // A kind the collector invented must still read as words, not as its database spelling.
    const kinds = [...dialog.matchAll(/hcc-message-card[\s\S]{0,900}?<strong>([^<]*)</g)]
      .map(match => match[1]);
    check('no task event is shown with its raw kind code',
      kinds.length === entries.length && kinds.every(kind => kind.length > 0 && !/^[a-z0-9_]+$/.test(kind)),
      kinds.slice(0, 3).join(' | '));
    check('a node without history says so instead of throwing',
      renderTaskHistory(null, taskCtx, {mode: 'all'}).includes('No task history is available'));
    // History can include a developer quoting a previous rendering defect.
    // Keep objects and structural fields intact when checking for fresh coercion.
    const maskedHistory = maskLeakText(historyPayload);
    const cleanDialog = renderTaskHistory(maskedHistory, taskCtx, {mode:'all'});
    const cleanRunning = renderTaskHistory({...maskedHistory,task:null}, taskCtx, {mode:'active'});
    for (const literal of leakLiterals) {
      check(`the task dialog leaks no ${literal}`, !cleanDialog.includes(literal) && !cleanRunning.includes(literal));
    }
    if (leakLiterals.some(literal => dialog.includes(literal) || running.includes(literal))) {
      notes.push(`task history contains quoted literals in ${literalPaths(historyPayload).join(', ')}`);
    }
  }

  heading('Card facts are read from the answer the sidecar really sends');
  {
    // The block above the log showed "Unknown / — / 0" over every live card. The reason was two
    // shapes for one thing: /task/history names the card with a *string* reference
    // ("dept-hcc:t_02cf3238") and states status, assignee and the comment tally at the top level of
    // its answer, while a kanban task record carries those facts on the object — and the fixture
    // this test had been using was only ever the object, so the defect was invisible here. Render
    // the live shape for the real cards of this snapshot and read the three facts back out of the
    // markup, which is the only place a reader can see them.
    const taskCtx = context(data, 'en');
    const entries = (data.events || []).slice(-4).map(event => ({
      kind: event.kind, actor: event.from, target: event.to,
      text: event.body || event.detail || '', at: event.at, active: false,
    }));
    const metaOf = (markup) => {
      const block = markup.match(/<dl class="hcc-selected-meta">[\s\S]*?<\/dl>/)?.[0] || '';
      const plain = (cell) => String(cell || '').replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim();
      const cells = [...block.matchAll(/<dd>([\s\S]*?)<\/dd>/g)].map(cell => cell[1]);
      const chip = /state-([a-z_]*)/.exec(cells[0] || '');
      return {block, state: chip ? chip[1] : null, status: plain(cells[0]),
        assignee: plain(cells[1]), comments: plain(cells[2])};
    };
    const cards = (data.tasks || []).filter(task => task?.board && task?.id).slice(0, 12);
    check('the snapshot carries cards to read the live payload shape against', cards.length > 0,
      `${cards.length} cards`);
    // Exactly the keys taskhistory.py puts in the answer, with `task` a string reference.
    const livePayload = task => ({
      board: task.board, task_id: String(task.id).split(':').pop(), task: taskHistoryKey(task),
      title: task.title || '', status: task.status, assignee: task.assignee || '',
      entries, count: entries.length, truncated: false,
      stats: {assembled: entries.length, noise: 0, jobs: 0, events: entries.length,
        comments: (task.comments || []).length},
    });
    const mismatched = [];
    const unknown = [];
    for (const task of cards) {
      const payload = livePayload(task);
      const meta = metaOf(renderTaskHistory(payload, taskCtx, {mode: 'all'}));
      if (meta.state !== String(task.status || '').toLowerCase()
        || meta.assignee !== String(task.assignee || '—')
        || meta.comments !== taskCtx.fmt((task.comments || []).length)) {
        mismatched.push(`${task.id}: ${meta.state}/${meta.assignee}/${meta.comments}, want `
          + `${String(task.status || '').toLowerCase()}/${task.assignee || '—'}/${taskCtx.fmt((task.comments || []).length)}`);
      }
      if (meta.block.includes('state-unknown') || /Unknown/.test(meta.block)) unknown.push(task.id);
    }
    check('the meta block states the status, assignee and comment tally the live payload carries',
      mismatched.length === 0, mismatched.slice(0, 3).join(' | '));
    check('a live card is never shown as "Unknown" because its facts stood one level further out',
      unknown.length === 0, unknown.slice(0, 3).join(' | '));

    // A running card, named the way the Lead named the defect: the chip must read the state and
    // the tally must be the number, not the defaults the string shape used to fall back to.
    const running = renderTaskHistory({
      board: 'dept-demo', task_id: 't_demo', task: 'dept-demo:t_demo', title: 'Ship the drawer',
      status: 'running', assignee: 'atlas', entries, count: entries.length, truncated: false,
      stats: {assembled: 4, noise: 0, jobs: 1, events: 3, comments: 7},
    }, taskCtx, {mode: 'all'});
    const runningMeta = metaOf(running);
    check('a running card shows its own state chip, not state-unknown',
      runningMeta.state === 'running' && !running.includes('state-unknown') && !/Unknown/.test(runningMeta.block),
      `state=${runningMeta.state}`);
    check('a running card shows its own assignee and comment tally',
      runningMeta.assignee === 'atlas' && runningMeta.comments === taskCtx.fmt(7),
      `${runningMeta.assignee} / ${runningMeta.comments}`);

    // The object shape stays supported: it is what the demo fixture and a kanban task record look
    // like, and a tally stated as a list of comments is a real number, not a missing one.
    const objectMeta = metaOf(renderTaskHistory({
      task: {id: 't_1', status: 'blocked', assignee: 'nova', comments: [{}, {}, {}, {}, {}]},
      entries, truncated: false,
    }, taskCtx, {mode: 'all'}));
    check('the object form of the card still states its facts',
      objectMeta.state === 'blocked' && objectMeta.assignee === 'nova' && objectMeta.comments === taskCtx.fmt(5),
      `${objectMeta.state} / ${objectMeta.assignee} / ${objectMeta.comments}`);
    // What is not stated is left unstated rather than invented: no facts, no block; a stated zero
    // is a zero, not a dash.
    check('a payload with no card facts draws no meta block',
      metaOf(renderTaskHistory({entries: [], count: 0, truncated: false}, taskCtx, {mode: 'all'})).block === '');
    check('a card stated to have no comments says zero rather than a dash',
      metaOf(renderTaskHistory({task: 'dept-demo:t_zero', status: 'done', assignee: 'atlas',
        stats: {comments: 0}, entries, count: entries.length, truncated: false}, taskCtx, {mode: 'all'})).comments === taskCtx.fmt(0));
  }

  heading('Task history is complete and only live work looks live');
  {
    // The sidecar marks every row of an *open card* active, which describes the card and not the
    // event: "created" and "left a comment" are never still running. And a log that stops in the
    // middle with no way to go further is not the full history the dialog promises.
    const taskCtx = context(data, 'en');
    const first = Date.parse('2026-01-01T00:00:00Z');
    const entries = Array.from({length: 140}, (_, index) => ({
      at: new Date(first + index * 60000).toISOString(),
      kind: index % 4 === 0 ? 'created' : index % 4 === 1 ? 'comment'
        : index % 4 === 2 ? 'status' : 'job',
      actor: 'worker', target: 'card', text: `event ${index}`,
      source: index % 4 === 3 ? 'bridge' : 'kanban',
      active: true, // an open card: the sidecar says so about all 140 rows
    }));
    const open = {entries, count: entries.length, truncated: false};
    const rows = (markup) => (markup.match(/hcc-message-card/g) || []).length;
    const badges = (markup) => (markup.match(/still running/g) || []).length;
    const openJobs = entries.filter(entry => entry.source === 'bridge').length;
    const paged = renderTaskHistory(open, taskCtx, {mode: 'all'});
    const whole = renderTaskHistory(open, taskCtx, {mode: 'all', limit: 0});
    const active = renderTaskHistory(open, taskCtx, {mode: 'active', limit: 0});
    check('a long log offers the rest of itself instead of stopping',
      rows(paged) < entries.length && /data-hist-more/.test(paged) && rows(whole) === entries.length,
      `${rows(paged)} shown first, ${rows(whole)} after asking`);
    check('only unfinished work is called still running',
      badges(whole) === openJobs && badges(active) === openJobs,
      `${badges(whole)} badges for ${openJobs} open jobs`);
    check('the active filter shows unfinished work and nothing else',
      rows(active) === openJobs, `${rows(active)} rows of ${entries.length}`);
    check('the dialog states whether what is on screen is the whole log',
      /Complete log/.test(whole) && !/Showing \d+ of/.test(whole), 'complete log claim');
    const partial = renderTaskHistory({entries: entries.slice(0, 10), count: 140, truncated: true},
      taskCtx, {mode: 'all', limit: 0});
    check('a list shorter than the card reports the difference',
      /Showing 10 of 140/.test(partial), 'counters');
    check('nothing in the dialog is cut off with no way back',
      !/not shown|не показаны/i.test(paged) && !/not shown|не показаны/i.test(whole));
    for (const literal of leakLiterals) {
      check(`the long task log leaks no ${literal}`,
        !whole.includes(literal) && !paged.includes(literal) && !active.includes(literal));
    }
  }

  heading('Flow moves only where work is happening');
  {
    const css = readFileSync(new URL('app.css', web), 'utf8');
    check('traffic has a flow animation to run', /@keyframes hcc-flow/.test(css));
    check('only a live line animates',
      /\.hcc-edge\.is-live[^{]*\{[^}]*animation: hcc-flow/.test(css));
    const past = /\.hcc-edge\.is-past[^{]*\{([^}]*)\}/.exec(css);
    check('an archived line never animates', Boolean(past) && !/animation/.test(past[1]),
      past ? past[1].trim() : 'no rule');
    check('an archived line is drawn dimmer than traffic', /opacity: \.[0-3]\d*[;\s}]/.test(past?.[1] || ''),
      past ? past[1].trim() : 'no rule');
    check('reduced motion stops the flow',
      /@media \(prefers-reduced-motion: reduce\)[\s\S]{0,400}animation-duration: \.01ms/.test(css));
  }

  heading('Task history route');
  {
    // The dossier composes `board:id` from a card, and the click handler splits it back at the
    // last colon. A v3 card id already carries its board, so composing the key naively asks the
    // endpoint for a card that does not exist and the dialog opens saying history is
    // unavailable — which is precisely how it shipped once, green, because nothing clicked it.
    const cards = (data.tasks || []).filter(task => task.id && task.board);
    const broken = [];
    for (const task of cards) {
      const key = taskHistoryKey(task);
      const cut = String(key).lastIndexOf(':');
      const board = String(key).slice(0, cut);
      const id = String(key).slice(cut + 1);
      const raw = String(task.id);
      const bare = raw.startsWith(`${task.board}:`) ? raw.slice(task.board.length + 1) : raw;
      if (board !== task.board || id !== bare || !id || id.includes(':')) broken.push(`${raw} -> ${key}`);
    }
    check('every card composes a history key the endpoint can read', broken.length === 0,
      `${cards.length} cards; ${broken.slice(0, 3).join(', ')}`);
    // The split is only unambiguous while a board slug holds no colon of its own.
    check('no board slug contains a colon', cards.every(task => !task.board.includes(':')),
      cards.map(task => task.board).filter(board => board.includes(':')).join(', '));
    check('a card with no board or no id composes no key',
      taskHistoryKey({board: 'dept-a', id: null}) === null && taskHistoryKey({id: 't_1'}) === null
        && taskHistoryKey(null) === null);
  }
}

// --- report -------------------------------------------------------------------

for (const note of notes) process.stdout.write(`\n${note}\n`);
process.stdout.write(`\n${failures.length ? `${failures.length} failed` : 'all green'} · ${checks} checks\n`);
for (const failure of failures) process.stdout.write(`  ✗ ${failure}\n`);
process.exit(failures.length ? 1 : 0);
