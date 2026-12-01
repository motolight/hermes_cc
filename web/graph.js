import { statusLabel, timestamp } from './ui.js';

const WIDTH = 1000;
const HEIGHT = 575;
const animatedEvents = new Set();
const liveStates = new Set(['active', 'running', 'working', 'generating', 'tool', 'in_progress', 'queued', 'stalled']);
const eventIcons = { delegation: 'arrow', handoff: 'arrow', message: 'communications', wake: 'activity', tool: 'terminal', result: 'check', feedback: 'communications', error: 'alert', approval: 'task' };
const isTopology = agent => agent.kind === 'pi-runtime' || agent.kind === 'pi-role';
const isExecutor = agent => agent.kind !== 'profile' && !isTopology(agent) &&
  (agent.active ?? liveStates.has(agent.status));
const isDefaultProfile = agent => agent.kind === 'profile' && (agent.profile || agent.name) === 'default';
const piRouteModes = [
  { mode: 'recent-pi', dataKey: 'recentPi', label: ['Latest observed Pi route', 'Последний маршрут Pi'],
    heading: ['Latest observed Pi route', 'Последний наблюдавшийся маршрут Pi'] },
  { mode: 'recent-pi-delegation', dataKey: 'recentPiDelegation', label: ['Latest Open Agents route', 'Последний маршрут Open Agents'] },
];

function values(entities, key) {
  return [...new Set(entities.map(item => item[key]).filter(Boolean).map(String))].sort();
}

// The v2 collector reports delegation as data.edges: card and Pi-job endpoints,
// with the employee on one side. The topology needs agent endpoints, so every
// endpoint resolves to a profile identity before the edge is drawn.
const v2EdgeKinds = {delegate: 'delegation', handoff: 'dependency', dm: 'message', pi_job: 'delegation'};
const profileNamePattern = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const openJobStatuses = new Set(['queued', 'running', 'dispatched', 'dispatching']);
const terminalCallStatuses = new Set(['completed', 'done', 'failed', 'error', 'canceled', 'cancelled', 'archived', 'ended']);

function isCurrentPendingCall(agent, inventory) {
  if (agent.kind !== 'subagent' || isExecutor(agent) || agent.observed !== true ||
      agent.call_pending !== true || agent.current_call !== true || terminalCallStatuses.has(agent.status)) return false;
  const parent = inventory.get(agent.parent);
  // This is visibility evidence for an outstanding current call, not evidence
  // that the child's process is running. Unknown alone never earns a live node.
  return parent?.kind === 'pi_job' && parent.active === true && openJobStatuses.has(parent.status);
}
// v2 states drive the node ring; the legacy status stays the fallback.
const v2NodeStates = {working: 'working', waiting_pi: 'waiting', blocked: 'blocked', stalled: 'stalled', idle: 'idle'};

function nodeState(agent) {
  // An id can reach the layout before its record does, and a layout must not crash on a node
  // it cannot describe: an unknown record is simply an unknown state.
  return v2NodeStates[String(agent?.state || '').toLowerCase()] ||
    String(agent?.status || '').replace(/[^a-z_]/g, '') || 'unknown';
}

function profileId(name) {
  return typeof name === 'string' && profileNamePattern.test(name) ? `profile:${name}` : null;
}

// ---- hierarchy: one lead → employees → Pi jobs → subagents, laid out as a tree ----
//
// The v3 snapshot gives every executor a `parent` and a `depth`, so the topology is no
// longer a set of edges to be inferred — it is a tree the collector already knows. When
// that parentage is present the graph becomes the team: the lead on the left, each
// employee under it, each running Pi job under the employee that dispatched it, and each
// subagent under its Pi job. Completed work stays on the canvas so the hierarchy reads
// whole; only the *live* work is animated.

// Parent → children over the agents that actually carry resolvable parentage. Returns
// null when the snapshot has no tree (the v2 shape), so the free-form layout is kept.
function hierarchyOf(data) {
  const agents = (data.agents || []).filter(agent => agent && typeof agent.id === 'string' && agent.id);
  const ids = new Set(agents.map(agent => agent.id));
  const children = new Map();
  let parented = 0;
  for (const agent of agents) {
    const parent = typeof agent.parent === 'string' && ids.has(agent.parent) && agent.parent !== agent.id
      ? agent.parent : null;
    if (!parent) continue;
    parented += 1;
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(agent.id);
  }
  if (!parented) return null;
  return {byId: new Map(agents.map(agent => [agent.id, agent])), children, ids};
}

// Roots are the agents no other agent claims as a parent — the lead, plus any orphaned
// Pi job that reports itself at the top of the tree. The default profile leads, then the
// other roots in name order so the map is stable across polls.
function hierarchyRoots(hierarchy) {
  const childIds = new Set([...hierarchy.children.values()].flat());
  const roots = [...hierarchy.ids].filter(id => !childIds.has(id));
  return roots.sort((a, b) => {
    const rank = id => {
      const agent = hierarchy.byId.get(id);
      if (isDefaultProfile(agent)) return 0;
      if (agent?.kind === 'profile') return 1;
      return 2;
    };
    return rank(a) - rank(b) || String(hierarchy.byId.get(a)?.name || a)
      .localeCompare(String(hierarchy.byId.get(b)?.name || b));
  });
}

// Depth-first order over the tree, visiting each node once even if the data ever carried
// a cycle. Used to list the roster in the same order the map draws it.
function hierarchyOrder(hierarchy) {
  const order = [];
  const seen = new Set();
  const walk = id => {
    if (seen.has(id)) return;
    seen.add(id);
    const agent = hierarchy.byId.get(id);
    if (agent) order.push(agent);
    for (const child of hierarchy.children.get(id) || []) walk(child);
  };
  for (const root of hierarchyRoots(hierarchy)) walk(root);
  // Anything unreachable through a parent link (defensive) still belongs to the team.
  for (const agent of hierarchy.byId.values()) if (!seen.has(agent.id)) order.push(agent);
  return order;
}

// How big a card is once the browser has drawn it, measured in a real browser at natural scale on
// the live roster: 160x144 for a working card, 132x80 for a folded one, 164 wide for the lead.
// These numbers are the drawing box and the layout reserve at the same time, and they have to be
// the same thing: the free-form picture spaces cards by the reserve plus GAP, and every connecting
// line is trimmed at the reserve. A reserve smaller than the drawing made cards touch in the
// picture and put arrowheads underneath opaque cards, where a direction is drawn but cannot be seen.
const CARD_WORKING = {w: 160, h: 144};
const CARD_LEAD = {w: 164, h: 144};
const CARD_FOLDED = {w: 132, h: 80};

// The stage the graph lives in is a card inside a scrolling document: it grows with the picture
// up to the longest stretch a reader should scroll past, and it never grows wider than the page.
// Both limits are shared by the layout, which chooses its shape from them, and by the controller,
// which scales the world to them.
const STAGE = {min: 420, max: 2600, pad: 24};
// The width the tree plans itself for. Measured from the live stage as soon as one exists; the
// first paint has nothing to measure and assumes a full-width card on a normal window.
let stageWidth = 900;

function departmentColumns(width, owners) {
  const available = typeof window === 'undefined' ? width : Math.min(width, window.innerWidth - 48);
  return Math.min(available >= 720 ? 3 : available >= 500 ? 2 : 1, Math.max(1, owners));
}

// Rebuild the world on a column breakpoint, not just its transform. DOM changes
// run on the next animation frame, outside the ResizeObserver delivery cycle.
export function observeGraphResize(stage, {columns, owners, onReflow, onFit}) {
  let frame = null;
  let observedWidth = null;
  let disposed = false;
  const observer = new ResizeObserver(() => {
    const width = stage.clientWidth;
    if (disposed || !width || width === observedWidth) return;
    observedWidth = width;
    stageWidth = width;
    if (frame !== null) return;
    frame = requestAnimationFrame(() => {
      frame = null;
      if (disposed) return;
      stageWidth = stage.clientWidth || stageWidth;
      if (columns && departmentColumns(stageWidth, owners) !== columns) onReflow();
      else onFit();
    });
  });
  observer.observe(stage.querySelector('.hcc-graph-ruler') || stage);
  return () => {
    disposed = true;
    observer.disconnect();
    if (frame !== null) cancelAnimationFrame(frame);
  };
}

// Fixed owner lanes preserve reporting order while spending page height on readability.
function layoutTree(shown, hierarchy) {
  // Entire owner branches reserve their own space. State updates never move nodes.
  const present = new Set(shown.map(agent => agent.id));
  const byId = new Map(shown.map(agent => [agent.id, agent]));
  const sort = ids => ids.slice().sort((a,b) => String(byId.get(a)?.name || a).localeCompare(String(byId.get(b)?.name || b)) || a.localeCompare(b));
  const kids = id => sort((hierarchy.children.get(id) || []).filter(child => present.has(child)));
  const lead = hierarchyRoots(hierarchy).find(id => present.has(id) && isDefaultProfile(byId.get(id)));
  const owners = sort(shown.filter(agent => agent.id !== lead && (agent.parent === lead || !present.has(agent.parent))).map(agent => agent.id));
  const columns = departmentColumns(stageWidth, owners.length);
  const width = columns * 294 + 36;
  const coords = new Map();
  const folded = new Set(shown.filter(agent => agent.kind !== 'profile').map(agent => agent.id));
  if (lead) coords.set(lead, {x: width / 2, y: 110});
  let rowTop = lead ? 260 : 40;
  const visited = new Set(lead ? [lead] : []);
  const placeBranch = (id, x, top, depth) => {
    if (visited.has(id)) return top;
    visited.add(id);
    const h = folded.has(id) ? 132 : 176;
    coords.set(id, {x: x + Math.min(depth,3) * 8, y: top + h / 2});
    let next = top + h + 28;
    for (const child of kids(id)) next = placeBranch(child, x, next, depth + 1);
    return next;
  };
  for (let i = 0; i < owners.length; i += columns) {
    let next = rowTop;
    owners.slice(i,i + columns).forEach((id,column) => { next = Math.max(next,placeBranch(id,165 + column * 294,rowTop,0)); });
    rowTop = next + 24;
  }
  for (const agent of shown) if (!visited.has(agent.id)) rowTop = placeBranch(agent.id,width / 2,rowTop,0) + 32;
  return {coords,folded,columns,owners:owners.length,width,height: Math.max(HEIGHT,rowTop + 40)};
}

export function treeWorld(shown, hierarchy = hierarchyOf({agents: shown})) {
  if (!hierarchy) return null;
  const {width, height, coords, folded} = layoutTree(shown, hierarchy);
  return {width, height, coords, folded};
}

// The neutral connector that says "reports to". Parent → child, drawn behind the counted
// edges; it lights up only while the child is doing work, so the running chain from a
// delegating employee through its Pi job and subagent is the one that moves.
function hierarchyConnectors(shown, hierarchy, coords) {
  const present = new Set(shown.map(agent => agent.id));
  const out = [];
  for (const agent of shown) {
    if (!agent.parent || !present.has(agent.parent) || !coords.has(agent.id)) continue;
    out.push({from: agent.parent, to: agent.id, active: false,
      kind: agent.kind});
  }
  return out;
}

// A node's live reading: what it is doing, how long it has been in that state, and how
// stale its last progress is. Only shown when the snapshot actually carries the field, so
// the v2 shape keeps its compact card.
const activityStates = {
  executing_command: ['Running a command', 'Выполняет команду'],
  processing_context: ['Processing context', 'Обрабатывает контекст'],
  waiting_subagent: ['Waiting on a subagent', 'Ждёт подагента'],
  waiting_pi: ['Waiting on Pi', 'Ждёт Pi'],
  thinking: ['Thinking', 'Думает'],
  generating: ['Generating', 'Генерирует'],
  tool: ['Using a tool', 'Использует инструмент'],
  working: ['Working', 'Работает'],
  running: ['Running', 'Выполняется'],
  active: ['Active', 'Активен'],
  blocked: ['Blocked', 'Заблокирован'],
  stalled: ['Stalled', 'Завис'],
  idle: ['Idle', 'Бездействует'],
  completed: ['Completed', 'Завершён'],
  waiting_inference_slot: ['Waiting for inference', 'Ждёт слот модели'],
  waiting_external: ['Waiting externally', 'Внешнее ожидание'],
  suspected_stall: ['Possible stall', 'Возможно зависание'],
  unknown: ['Unknown activity', 'Активность неизвестна'],
};

function ageSeconds(value) {
  const at = timestamp(value);
  return Number.isFinite(at) && at <= Date.now() ? (Date.now() - at) / 1000 : null;
}

const TRANSFER_WINDOW = 45000;
function withinTransferWindow(record) {
  const age = Date.now() - timestamp(record.at);
  return Number.isFinite(age) && age >= 0 && age < TRANSFER_WINDOW;
}

function recentTransfer(edge) {
  return edge.active !== false && withinTransferWindow(edge);
}

function activityOf(agent) {
  const activity = agent.activity && typeof agent.activity === 'object' ? agent.activity : null;
  const measured = activity?.state && activity.state !== 'unknown' ? activity.state : null;
  const state = String(measured || agent.state || agent.status || 'unknown').toLowerCase();
  const label = activityStates[state];
  const detail = typeof activity?.detail === 'string' ? activity.detail.trim() : '';
  return {
    state, detail,
    label: label ? label : prettifyState(state),
    duration: Number.isFinite(agent.state_duration_s) ? agent.state_duration_s : ageSeconds(activity?.since_ts),
    progressAge: Number.isFinite(agent.last_progress_age_s) ? agent.last_progress_age_s : ageSeconds(activity?.last_progress_ts || agent.last_progress_at),
  };
}

function prettifyState(state) {
  if (!state || state === 'unknown') return ['', ''];
  const words = state.replace(/_/g, ' ').trim();
  return [words.charAt(0).toUpperCase() + words.slice(1), words];
}

function humanDuration(seconds, t) {
  if (!Number.isFinite(seconds) || seconds < 0) return '';
  const value = Math.round(seconds);
  if (value < 60) return t(`${value}s`, `${value} c`);
  const minutes = Math.floor(value / 60);
  if (minutes < 60) return t(`${minutes}m`, `${minutes} мин`);
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return t(`${hours}h`, `${hours} ч`);
  return t(`${Math.floor(hours / 24)}d`, `${Math.floor(hours / 24)} сут`);
}

// The task a node stands for. A Pi job is bound to the exact card it ran (any status);
// an employee profile is bound to the card it is working on right now.
const activeTaskStates = ['running', 'in_progress', 'blocked', 'review'];

function taskFor(agent, tasks) {
  if (agent.kind !== 'profile' && agent.bound_task?.id) return tasks.find(task => task.id === agent.bound_task.id || taskHistoryKey(task) === agent.bound_task.id) || agent.bound_task;
  if (Object.hasOwn(agent,'current_task') && agent.current_task == null) return null;
  if (agent.current_task?.id) return tasks.find(task => task.id === agent.current_task.id || taskHistoryKey(task) === agent.current_task.id) || agent.current_task;
  if (agent.kind === 'pi_job' && agent.task) {
    const needle = tailOf(agent.task);
    const exact = tasks.find(task => task.id === agent.task || taskHistoryKey(task) === agent.task);
    const candidates = tasks.filter(task => tailOf(task.id) === needle);
    return exact || (candidates.length === 1 ? candidates[0] : null);
  }
  return tasks.find(task => activeTaskStates.includes(task.status) && (
    (agent.session && task.session === agent.session) ||
    task.assignee === agent.id ||
    (agent.kind === 'profile' && agent.profile && task.assignee === agent.profile))) || null;
}

// A board-prefixed task id ('dept-hcc:t_3d779010') and the bare id inside a card
// endpoint ('card:t_3d779010') name the same card, and a Pi job is written in full by
// the collector but bare inside a wake message. Both spellings have to resolve: an
// endpoint that misses its record drops a real delegation from the topology.
function tailOf(value) {
  return String(value).slice(String(value).lastIndexOf(':') + 1);
}

// Tasks and Pi jobs are indexed under every spelling they arrive with.
function endpointIndex(data) {
  const tasks = new Map();
  const jobs = new Map();
  const add = (map, id, value) => {
    if (typeof id !== 'string' || !id) return;
    if (!map.has(id)) map.set(id, value);
    const tail = tailOf(id);
    if (tail && tail !== id) { if (!map.has(tail)) map.set(tail,value); else if (map.get(tail) !== value) map.set(tail,null); }
  };
  for (const task of data.tasks || []) add(tasks, task?.id, task);
  for (const job of data.pi_jobs || []) add(jobs, job?.job_id, job);
  return {tasks, jobs};
}

// One v2 edge endpoint → profile node id, or null when it is not an employee.
function v2Endpoint(value, index) {
  if (typeof value !== 'string' || !value) return null;
  const [prefix, ...rest] = value.split(':');
  const tail = rest.join(':');
  if (!tail) return profileId(value);
  if (prefix === 'profile') return profileId(tail);
  if (prefix === 'card') return profileId(index.tasks.get(tail)?.assignee);
  if (prefix === 'pi_job') return profileId(index.jobs.get(tail)?.profile);
  return null;
}

// What an edge stands for, so the line can say it. A Pi job is not a thing a reader can
// recognise by its id, so the job is followed to the card it ran, and a line that leads
// to no card says nothing beyond what it is.
function edgeSubject(value, index) {
  const [prefix, ...rest] = String(value || '').split(':');
  const tail = rest.join(':');
  if (prefix === 'card') return index.tasks.get(tail)?.title || '';
  if (prefix === 'pi_job') return index.tasks.get(index.jobs.get(tail)?.task || '')?.title || '';
  return '';
}

// Parallel delegations between the same pair collapse into one edge carrying the
// number of cards behind it; self-loops (a profile delegating to its own card)
// carry no topology and are dropped.
function v2Links(data, inventory, index) {
  const groups = new Map();
  const resolve = value => inventory.has(value) ? value : v2Endpoint(value, index);
  for (const edge of data.edges || []) {
    const from = resolve(edge?.from), to = resolve(edge?.to);
    if (!from || !to || from === to || !inventory.has(from) || !inventory.has(to)) continue;
    const kind = linkKind(edge.kind || v2EdgeKinds[edge.type] || edge.type);
    const key = `${from}\u0000${to}\u0000${kind}`;
    const group = groups.get(key) || {from,to,kind,count:0,at:null,subject:'',active:false};
    group.count += 1;
    if (!group.at || timestamp(edge.at) >= timestamp(group.at)) {
      group.at = edge.at; group.active = edge.active;
      group.subject = edge.detail || edgeSubject(edge.to,index) || edgeSubject(edge.from,index);
    }
    groups.set(key,group);
  }
  return [...groups.values()];
}

// A conversation reaches the graph from two collector streams: the sessions report it
// in `events`, the Kanban boards report the same talk in `communications` — comments,
// delegations and wake-ups. The message feed reads both, and a topology that reads
// only one of them draws a working team as a set of isolated nodes.
const conversationKinds = new Set(['message', 'delegation', 'delegate', 'handoff', 'result', 'feedback', 'wake']);
// A wake-up aimed at a Pi job names the job it delivered inside its body.
const wakeJob = /\bpb-[\w-]{4,}\b/;

// A record with no channel of its own is a conversation when its endpoints, its kind
// and its text say so — the same rule the message feed applies.
const isConversation = record => record.channel ? record.channel === 'communication'
  : Boolean(record.from && record.to && conversationKinds.has(record.kind) && (record.body || record.detail));

function communicationRecords(data) {
  const records = [];
  const ids = new Set();
  for (const record of [...(data.events || []), ...(data.communications || [])]) {
    if (!record || !isConversation(record)) continue;
    const id = typeof record.id === 'string' && record.id ? record.id : null;
    if (id) {
      if (ids.has(id)) continue;
      ids.add(id);
    }
    records.push(record);
  }
  return records;
}

// A board record says "pixel" where a session event says "profile:pixel", the bridge is
// a node rather than a name, and a wake-up addressed to a Pi job says who it woke only
// through the job id in its body. Endpoints have to arrive as node ids before the map
// can draw them; the records are copied rather than rewritten, because the message feed
// filters on the spellings the collector sent.
// A roster id arrives in the spelling the collector used for it first: a Board that
// names its members `atlas` must not be rewritten into a `profile:atlas` no node carries.
function communicationEndpoint(value, index, inventory, bridge) {
  if (typeof value !== 'string' || !value) return null;
  if (inventory.has(value)) return value;
  if (value === 'pi' || value.startsWith('pi:')) return bridge;
  return v2Endpoint(value, index);
}

// A wake-up says who it woke only through the job it delivered, and the job says which
// profile it ran.
function wakeTarget(record, index) {
  return profileId(index.jobs.get(wakeJob.exec(String(record.body || ''))?.[0] || '')?.profile);
}

function anchoredCommunications(records, index, inventory, bridge) {
  return records.map(record => ({...record,
    from: communicationEndpoint(record.from_id || record.from, index, inventory, bridge),
    to: communicationEndpoint(record.to_id || record.to, index, inventory, bridge)
      || (record.kind === 'wake' ? wakeTarget(record, index) : null),
    // A wake-up names its card through the job it carried; every other record names it
    // itself. Held separately, because the feed reads the collector's own fields.
    graphSubject: record.kind === 'wake'
      ? index.tasks.get(index.jobs.get(wakeJob.exec(String(record.body || ''))?.[0] || '')?.task || '')?.title || ''
      : record.title || ''}));
}

// Employees hand work to each other by talking on the board, so a message, a delegation
// or a wake-up from one profile to another is topology. Only endpoints the inventory
// already lists form an edge: a name the roster does not know must not invent a node out
// of chat traffic.
function conversationLinks(events, inventory) {
  const groups = new Map();
  for (const event of events) {
    if (!conversationKinds.has(event.kind) || !event.from || !event.to || event.from === event.to) continue;
    if (!inventory.has(event.from) || !inventory.has(event.to)) continue;
    const kind = linkKind(event.kind);
    const key = `${event.from}\u0000${event.to}\u0000${kind}`;
    const group = groups.get(key) || {from: event.from, to: event.to, kind, count: 0, subject: ''};
    group.count += 1;
    // The stream is sorted newest first, so the first subject seen is the current one.
    group.subject ||= event.graphSubject || '';
    if (!group.at || timestamp(event.at) > timestamp(group.at)) { group.at = event.at; group.active = event.active; }
    groups.set(key, group);
  }
  return [...groups.values()];
}

// Open Pi jobs per employee, so a profile waiting on Pi reads as such on the node.
function openPiJobs(data) {
  const counts = new Map();
  for (const job of data.pi_jobs || []) {
    const id = profileId(job?.profile);
    if (!id || !(job.open ?? openJobStatuses.has(job.status))) continue;
    const entry = counts.get(id) || {open: 0, stalled: 0};
    entry.open += 1;
    if (job.watchdog?.state === 'suspected_stall') entry.stalled += 1;
    counts.set(id, entry);
  }
  return counts;
}

// Only a directly parented Pi session with the same explicit job identity is
// a mirror. Standalone sessions and ambiguous ownership keep their own cards.
function canonicalDepartment(data) {
  const inventory = new Map((data.agents || []).map(agent => [agent.id,agent]));
  const aliases = new Map();
  for (const agent of inventory.values()) {
    const parent = inventory.get(agent.parent);
    if (agent.kind === 'pi' && typeof agent.jobId === 'string' && agent.jobId &&
        parent?.kind === 'pi_job' && parent.jobId === agent.jobId && parent.id === `pi_job:${agent.jobId}`) aliases.set(agent.id,parent.id);
  }
  const canonical = id => aliases.get(id) || id;
  if (!aliases.size) return {data,canonical};
  const records = items => (items || []).map(item => {
    const from = item.from_id || item.from,to = item.to_id || item.to;
    if ((aliases.has(from) || aliases.has(to)) && canonical(from) === canonical(to)) return null;
    return {...item,from:canonical(item.from),to:canonical(item.to),from_id:canonical(item.from_id),to_id:canonical(item.to_id)};
  }).filter(Boolean);
  const agents = data.agents.filter(agent => !aliases.has(agent.id)).map(agent =>
    aliases.has(agent.parent) ? {...agent,parent:canonical(agent.parent)} : agent);
  return {canonical,data:{...data,agents,edges:records(data.edges),links:records(data.links),piLinks:records(data.piLinks),
    events:records(data.events),communications:records(data.communications)}};
}

// A board scope is based on explicit task/job references, never on a person's
// current assignment alone: one employee can work on several boards at once.
function departmentModel(ctx, f, hierarchy) {
  const {data,canonical} = canonicalDepartment(ctx.data);
  if (data !== ctx.data) hierarchy = hierarchyOf(data) || hierarchy;
  const inventory = new Map((data.agents || []).filter(agent => !isTopology(agent)).map(agent => [agent.id,agent]));
  const index = endpointIndex(data);
  const resolve = value => inventory.has(value) ? value : v2Endpoint(value,index);
  const owner = id => {
    const seen = new Set();
    while (id && !seen.has(id)) {
      seen.add(id);
      const agent = inventory.get(id);
      if (agent?.kind === 'profile') return id;
      id = agent?.parent;
    }
    return null;
  };
  const boardOfTask = value => {
    if (value && typeof value === 'object') return value.board || index.tasks.get(value.id)?.board || null;
    if (typeof value !== 'string') return null;
    const ref = value.startsWith('card:') ? value.slice(5) : value;
    return index.tasks.get(ref)?.board || (data.boards || []).find(board => ref.startsWith(`${board.slug}:`))?.slug || null;
  };
  const boardOfJob = value => {
    const job = index.jobs.get(String(value || '').replace(/^pi_job:/,''));
    return job?.board || boardOfTask(job?.task) || null;
  };
  const boardOf = item => item?.board || boardOfTask(item?.current_task) || boardOfTask(item?.bound_task)
    || boardOfTask(item?.task_id || item?.task || item?.thread)
    || boardOfJob(item?.job_id || item?.jobId || (item?.kind === 'pi_job' ? item.id : null))
    || boardOfTask(item?.from) || boardOfTask(item?.to) || boardOfJob(item?.from_id || item?.from) || boardOfJob(item?.to_id || item?.to) || null;
  const inBoard = item => !f.board || boardOf(item) === f.board;
  const owns = id => !f.profile || owner(resolve(id)) === f.profile;
  const participant = item => !f.profile || [item.from_id || item.from,item.to_id || item.to,item.assignee].some(id => id && owns(id))
    || (item.profile && owns(item.profile));
  const tasks = (data.tasks || []).filter(inBoard);
  const communications = anchoredCommunications(communicationRecords(data).filter(item => inBoard(item) && participant(item)),index,inventory,null);
  const events = communications.sort((a,b) => (timestamp(b.at)||0) - (timestamp(a.at)||0));
  const rawEdges = (data.edges || []).filter(item => inBoard(item) && participant(item));
  const links = [...(data.links || []).filter(item => inBoard(item) && participant(item)),
    ...(data.piLinks || []).filter(item => inBoard(item) && participant(item)),
    ...conversationLinks(events,inventory),...v2Links({...data,edges:rawEdges},inventory,index)];
  const boardMembers = new Set();
  if (f.board) {
    for (const agent of inventory.values()) if (inBoard(agent)) boardMembers.add(agent.id);
    for (const task of tasks) { const id = resolve(task.assignee); if (inventory.has(id)) boardMembers.add(id); }
    for (const item of [...events,...rawEdges]) for (const value of [item.from_id || item.from,item.to_id || item.to]) {
      const id = resolve(value); if (inventory.has(id)) boardMembers.add(id);
    }
  }
  const kindOk = agent => !f.kind || (f.kind === 'profile' ? agent.kind === 'profile' : agent.kind !== 'profile');
  const ordered = hierarchyOrder(hierarchy).filter(agent => inventory.has(agent.id));
  const scope = ordered.filter(agent => kindOk(agent) && owns(agent.id) && (!f.board || boardMembers.has(agent.id)));
  const pendingIds = new Set(scope.filter(agent => isCurrentPendingCall(agent,inventory)).map(agent => agent.id));
  // A result and its completed sender can arrive in the same snapshot. Keep the
  // witnessed transfer's endpoints for its brief display window, independently of
  // executor activity. Scope still applies to both ends; ancestry is added below.
  const scopeIds = new Set(scope.map(agent => agent.id));
  const transferEndpoints = new Set();
  const signals = [
    ...links.filter(link => recentTransfer(link) && !['configured','historical'].includes(linkKind(link.kind))),
    ...events.filter(event => conversationKinds.has(event.kind) && withinTransferWindow(event)),
  ];
  for (const signal of signals) {
    if (signal.from === signal.to || !scopeIds.has(signal.from) || !scopeIds.has(signal.to)) continue;
    transferEndpoints.add(signal.from);
    transferEndpoints.add(signal.to);
  }
  const seeds = scope.filter(agent => f.showHistory || agent.kind === 'profile' || isExecutor(agent) || pendingIds.has(agent.id) || transferEndpoints.has(agent.id));
  const shownIds = new Set(seeds.map(agent => agent.id));
  for (const agent of seeds) {
    let parent = agent.parent;
    const seen = new Set();
    while (inventory.has(parent) && !seen.has(parent)) { seen.add(parent); shownIds.add(parent); parent = inventory.get(parent).parent; }
  }
  const maskTask = agent => {
    if (!f.board) return agent;
    const task = taskFor(agent,data.tasks || []);
    if (task?.board === f.board) return agent;
    return {...agent,current_task:null,bound_task:null,task:null,lastAction:null,activity:agent.activity ? {...agent.activity,detail:''} : agent.activity};
  };
  const shown = ordered.filter(agent => shownIds.has(agent.id)).map(maskTask);
  const chosen = shown.find(agent => agent.id === canonical(f.selected)) || shown.find(agent => agent.id === f.profile) || shown[0];
  const scopedJobs = (data.pi_jobs || []).filter(item => inBoard(item) && (!f.profile || owns(item.profile)));
  return {agents:shown,shown,chosen,events,tasks,entities:[...shown,...tasks,...events],
    piJobs:openPiJobs({...data,pi_jobs:scopedJobs}),edges:visibleEdges(shown,links),hierarchy,
    executorCount:data.agents.filter(isExecutor).length,pendingIds,archivedCount:scope.filter(agent => agent.kind !== 'profile' && !isExecutor(agent) && !pendingIds.has(agent.id)).length,
    board:f.board || null,profile:f.profile || null,scopeTaskCount:tasks.length};
}

function graphModel(ctx) {
  const f = ctx.filters('graph');
  const routeMode = piRouteModes.find(option => option.mode === f.mode);
  const route = routeMode && ctx.data[routeMode.dataKey];
  if (route?.nodes?.length) {
    const agents = route.nodes;
    const shown = agents.slice(0, 24);
    const chosen = agents.find(agent => agent.id === f.routeViews?.[f.mode]?.selected) || shown[0];
    if (!shown.includes(chosen)) shown[shown.length - 1] = chosen;
    return { agents, shown, chosen, edges: visibleEdges(shown, route.links, {perKind: false}),
      events: [], tasks: [], route, routeMode };
  }
  const hierarchy = hierarchyOf(ctx.data);
  if (hierarchy) return departmentModel(ctx,f,hierarchy);
  const live = ctx.data.agents.filter(agent => agent.kind === 'profile' || (!isTopology(agent) && agent.parent) || isExecutor(agent));
  const inventory = new Map((ctx.data.piAgents || []).filter(isTopology).map(agent => [agent.id, agent]));
  for (const agent of live) inventory.set(agent.id, agent);
  const index = endpointIndex(ctx.data);
  const bridge = (ctx.data.piAgents || []).find(agent => agent.kind === 'pi-runtime')?.id || null;
  const communications = anchoredCommunications(communicationRecords(ctx.data), index, inventory, bridge);
  const entities = [...live, ...ctx.data.tasks, ...communications];
  const matching = item => ['project', 'team', 'session'].every(key => !f[key] || item[key] === f[key]);
  const scoped = Boolean(f.project || f.team || f.session);
  const events = communications.filter(matching).sort((a, b) => (timestamp(b.at) || 0) - (timestamp(a.at) || 0));
  const tasks = ctx.data.tasks.filter(matching);
  const relevant = new Set([...events.flatMap(item => [item.from, item.to]), ...tasks.map(item => item.assignee)]);
  // The conversation links are taken before the board edges are read on purpose: a
  // conversation only connects members the roster already lists, and a board edge with an
  // unknown employee invents a node for it. Chat traffic must never grow a node.
  const links = [...ctx.data.links, ...conversationLinks(events, inventory),
    ...(ctx.data.piLinks || []), ...v2Links(ctx.data, inventory, index)];
  const connected = new Map();
  for (const link of ctx.data.links) {
    if (link.from && link.to && link.from !== link.to) {
      connected.set(link.from, (connected.get(link.from) || 0) + 2);
      connected.set(link.to, (connected.get(link.to) || 0) + 1);
    }
  }
  const score = agent => (connected.get(agent.id) || 0) + Number(agent.kind === 'profile') * 2 + Number(liveStates.has(agent.status));
  const priority = agent => isDefaultProfile(agent) ? 2 : Number(isTopology(agent));
  const eligible = [...inventory.values()]
    .filter(agent => !scoped || matching(agent) || relevant.has(agent.id) || relevant.has(agent.profile))
    .sort((a, b) => priority(b) - priority(a) || score(b) - score(a) || a.name.localeCompare(b.name));
  const agents = eligible.filter(agent => !f.kind || (f.kind === 'profile' ? agent.kind === 'profile' : isExecutor(agent)));
  const chosen = agents.find(agent => agent.id === f.selected) || agents[0];
  const shown = agents.slice(0, 24);
  if (chosen && !shown.includes(chosen)) shown[shown.length - 1] = chosen;
  const piJobs = openPiJobs(ctx.data);

  return {agents, shown, chosen, events, tasks, entities, piJobs, edges: visibleEdges(shown, links)};
}

function visibleEdges(shown, links, {perKind = true} = {}) {
  const population = new Set(shown.map(agent => agent.id));
  const edges = new Map();
  for (const link of links) {
    if (!population.has(link.from) || !population.has(link.to) || link.from === link.to) continue;
    // A pair of agents can delegate to each other and talk and wake each other at the
    // same time; each of those is a fact of its own, so each gets its own line. A
    // recorded route draws one line per pair, as it always has.
    const key = perKind ? `${link.from}\u0000${link.to}\u0000${link.kind}` : `${link.from}\u0000${link.to}`;
    const current = edges.get(key);
    const count = link.count || 1;
    // Repeats of the same relationship — the same pair and kind reported by two sources
    // — are one line, drawn with the count the busiest source saw.
    if (!current) edges.set(key, {...link, count, rank: edgeRanks[edgeClass(null, link)] ?? 0});
    else if (timestamp(link.at) > timestamp(current.at) || count > current.count) Object.assign(current, link, {count: Math.max(count, current.count)});
  }
  return [...edges.values()];
}

// Card boxes are drawn at three sizes, and a layout is only honest if no two of them share
// pixels. The free-form field is a picture (pentagon, orbit, columns) drawn before the card
// grew its task and activity lines, so positions are measured after the fact and pushed apart.
// The box a card occupies, which is also the box the layout keeps clear of it: a card gets its
// reserve from the same numbers the browser draws with, so nothing can overlap in the picture
// while the geometry says it does not. Exported for the oracle, because a line trimmed against a
// box that is not the drawn box ends up under an opaque label, and the check has to measure the
// same rectangle the renderer does.
const nodeBox = (core) => core ? CARD_LEAD : CARD_WORKING;

export function cardBox(core = false, folded = false) {
  return folded ? CARD_FOLDED : nodeBox(core);
}
// The clear band the free-form picture keeps between two cards. It has to stay wider than the
// margin a connecting line is trimmed by, or the line's end — and the arrow on it — would be
// pushed into a third card standing on the far side of the gutter.
const GAP = 20;

function overlaps(a, b) {
  return Math.abs(a.x - b.x) * 2 < (a.w + b.w) + 2 * GAP
    && Math.abs(a.y - b.y) * 2 < (a.h + b.h) + 2 * GAP;
}

// One collision at a time, cleared by the cheapest move that also stays on the canvas. Adding
// up the push from every neighbour instead lets two opposite nudges cancel out while the boxes
// are still inside each other, which is how two cards get printed on the same pixel.
function separate(node, placed) {
  const floor = {x: node.w / 2 + 8, y: node.h / 2 + 8};
  const free = (point) => point.x >= floor.x && point.y >= floor.y
    && !placed.some(other => overlaps({x: point.x, y: point.y, w: node.w, h: node.h}, other));
  for (let step = 0; step < 40; step += 1) {
    const clash = placed.find(other => overlaps(node, other));
    if (!clash) return true;
    const pitchX = (node.w + clash.w) / 2 + GAP;
    const pitchY = (node.h + clash.h) / 2 + GAP;
    const candidate = [
      {x: clash.x + pitchX, y: node.y}, {x: node.x, y: clash.y + pitchY},
      {x: clash.x - pitchX, y: node.y}, {x: node.x, y: clash.y - pitchY},
      {x: clash.x + pitchX, y: clash.y + pitchY}, {x: clash.x - pitchX, y: clash.y - pitchY},
    ].find(free);
    if (!candidate) return false;
    node.x = candidate.x;
    node.y = candidate.y;
  }
  return !placed.some(other => overlaps(node, other));
}

// The escape hatch: a lattice whose pitch cannot produce a colliding pair, walked from its first
// free cell. Reaching it means the picture was too crowded to untangle, and a tidy grid is
// still a truer picture than two cards on top of each other.
const lattice = {stepX: nodeBox(true).w + GAP, stepY: nodeBox(true).h + GAP};
const latticeColumns = Math.max(1, Math.floor((WIDTH - 16) / lattice.stepX));

function firstFreeCell(node, placed) {
  for (let index = 0; ; index += 1) {
    const cell = {
      x: 8 + lattice.stepX / 2 + (index % latticeColumns) * lattice.stepX,
      y: 8 + lattice.stepY / 2 + Math.floor(index / latticeColumns) * lattice.stepY,
      w: node.w, h: node.h,
    };
    if (!placed.some(other => overlaps(cell, other))) return cell;
  }
}

function deOverlap(positions) {
  const placed = [];
  return positions.map((position, index) => {
    const node = {x: position.x, y: position.y, ...nodeBox(index === 0)};
    if (!separate(node, placed)) {
      const cell = firstFreeCell(node, placed);
      node.x = cell.x;
      node.y = cell.y;
    }
    placed.push(node);
    return {x: node.x, y: node.y};
  });
}

// The stage was drawn at one fixed size; a roster that needed room takes it, so the fit and
// the scroll surface follow the placed cards instead of clipping them.
function worldDims(coords) {
  let width = WIDTH;
  let height = HEIGHT;
  for (const {x, y} of coords.values()) {
    width = Math.max(width, Math.ceil(x + nodeBox(true).w / 2 + 24));
    height = Math.max(height, Math.ceil(y + nodeBox(true).h / 2 + 24));
  }
  return {width, height};
}

export function placeAgents(agents, edges = []) {
  return deOverlap(plainLayout(agents, edges));
}

function plainLayout(agents, edges = []) {
  if (!agents.length) return [];
  if (agents.length === 1) return [{ x: 500, y: 285 }];
  if (agents.some(agent => agent.kind === 'pi' || isTopology(agent))) {
    const runtimeIds = new Set(agents.filter(agent => agent.kind === 'pi-runtime').map(agent => agent.id));
    const piIds = new Set(agents.filter(agent => agent.kind === 'pi').map(agent => agent.id));
    const runtimeRuns = new Set(edges.filter(edge => edge.kind === 'execution' &&
      runtimeIds.has(edge.from) && piIds.has(edge.to)).map(edge => edge.to));
    const childLevel = new Map();
    for (const {from, to, kind} of edges) {
      if (piIds.has(from) && kind !== 'message') childLevel.set(to, runtimeRuns.has(from) ? 4 : 3);
    }
    const levels = agents.map(agent => {
      if (agent.kind === 'profile') return 0;
      if (agent.kind === 'pi-runtime') return 2;
      if (agent.kind === 'pi') return runtimeRuns.has(agent.id) ? 3 : 2;
      if (agent.kind === 'pi-role') return 3;
      return childLevel.get(agent.id) || (agent.kind === 'subagent' ? 2 : 1);
    });
    const columns = new Map();
    for (const level of levels) columns.set(level, (columns.get(level) || 0) + 1);
    const ordered = [...columns.keys()].sort((a, b) => a - b);
    if (ordered.length > 1 && [...columns.values()].every(count => count <= 5)) {
      const rowByLevel = new Map();
      return levels.map(level => {
        const count = columns.get(level);
        const row = rowByLevel.get(level) || 0;
        rowByLevel.set(level, row + 1);
        return { x: 145 + ordered.indexOf(level) * 710 / (ordered.length - 1),
          y: 283 + (row - (count - 1) / 2) * Math.min(142, 426 / Math.max(1, count - 1)) };
      });
    }
  }
  if (agents.length <= 6) {
    const outer = [
      { x: 235, y: 142 }, { x: 765, y: 143 },
      { x: 207, y: 382 }, { x: 792, y: 373 }, { x: 502, y: 473 },
    ];
    return [{ x: 500, y: 281 }, ...outer.slice(0, agents.length - 1)];
  }
  if (agents.length <= 13) {
    const orbital = agents.slice(1).map((_, index) => {
      const theta = 2 * Math.PI * index / (agents.length - 1) - Math.PI / 2;
      return { x: 500 + 380 * Math.cos(theta), y: 280 + 193 * Math.sin(theta) };
    });
    return [{ x: 500, y: 274 }, ...orbital];
  }
  // The stack runs down from a readable top row instead of being centred on the old canvas: a
  // card is 136 tall, so the previous pitch printed one row straight through the next. The
  // world grows with the roster (worldDims) rather than clipping it.
  return agents.map((_, index) => {
    const row = Math.floor(index / 5);
    const columns = Math.min(5, agents.length - row * 5);
    return { x: 500 + (index % 5 - (columns - 1) / 2) * 186, y: 150 + row * (nodeBox(false).h + GAP) };
  });
}

// The sideways direction of a route. Two nodes on one row are joined by a horizontal
// line, so a fan that shifts points along x would stack those lines exactly; only a
// displacement across the route separates them, whatever bearing the route takes. The
// frame belongs to the pair, not to one line's direction: two profiles that talk both
// ways would otherwise each step to their own left and land on the same side anyway.
function routeNormal(a, b) {
  const [p, q] = a.x < b.x || (a.x === b.x && a.y <= b.y) ? [a, b] : [b, a];
  const dx = q.x - p.x;
  const dy = q.y - p.y;
  const length = Math.hypot(dx, dy) || 1;
  return {x: -dy / length, y: dx / length};
}

// Where a line reaches the border of the card drawn at `at`, seen from `from`. Two limits keep the
// end honest: it never passes the midpoint between the centres, and the margin stays small, so the
// point can never be pushed far enough to fall underneath a *neighbouring* card instead.
function borderPoint(from, at, box, margin) {
  const dx = from.x - at.x;
  const dy = from.y - at.y;
  if (!dx && !dy) return {x: at.x, y: at.y};
  const reach = Math.min(
    (box.w / 2 + margin) / (Math.abs(dx) || 1e-6),
    (box.h / 2 + margin) / (Math.abs(dy) || 1e-6));
  const t = Math.max(0, Math.min(reach, .5));
  return {x: at.x + dx * t, y: at.y + dy * t};
}

// The two ends of one drawn line, measured against the two card rectangles. Exported for the
// oracle: an attribute-level check cannot see a line that was trimmed out of existence, so the
// geometry itself is what has to be asserted.
export function edgeEnds(from, to, boxFrom, boxTo) {
  return {start: borderPoint(to, from, boxFrom, 2), head: borderPoint(from, to, boxTo, 6)};
}

function closeAxisPath(a, b, bend, boxes) {
  const dx = b.x - a.x, dy = b.y - a.y;
  const verticalGap = Math.abs(dy) - (boxes.from.h + boxes.to.h) / 2;
  const horizontalGap = Math.abs(dx) - (boxes.from.w + boxes.to.w) / 2;
  const vertical = verticalGap >= 16 && verticalGap <= 64 && Math.abs(dx) <= Math.min(boxes.from.w,boxes.to.w) / 4;
  const horizontal = horizontalGap >= 16 && horizontalGap <= 64 && Math.abs(dy) <= Math.min(boxes.from.h,boxes.to.h) / 4;
  if (!vertical && !horizontal) return null;
  const cross = vertical ? 'x' : 'y';
  const size = vertical ? 'w' : 'h';
  const low = Math.max(a[cross] - boxes.from[size] / 2,b[cross] - boxes.to[size] / 2) + 12;
  const high = Math.min(a[cross] + boxes.from[size] / 2,b[cross] + boxes.to[size] / 2) - 12;
  if (high <= low) return null;
  // Fan the attachment ports themselves in a narrow gutter. Bending control
  // points sideways there made a 20px return arrow point away from its target.
  // A bounded monotonic offset keeps distinct fan lanes inside both card faces.
  const radius = (high - low) / 2;
  const lane = (low + high) / 2 + radius * Math.tanh(routeNormal(a,b)[cross] * bend / radius);
  const direction = Math.sign(vertical ? dy : dx);
  const start = vertical
    ? {x:lane,y:a.y + direction * (boxes.from.h / 2 + 6)}
    : {x:a.x + direction * (boxes.from.w / 2 + 6),y:lane};
  const head = vertical
    ? {x:lane,y:b.y - direction * (boxes.to.h / 2 + 6)}
    : {x:b.x - direction * (boxes.to.w / 2 + 6),y:lane};
  const alongX = head.x - start.x, alongY = head.y - start.y;
  return `M ${start.x} ${start.y} C ${start.x + alongX / 3} ${start.y + alongY / 3}, ${head.x - alongX / 3} ${head.y - alongY / 3}, ${head.x} ${head.y}`;
}

// Lines are drawn as cubic curves that stop at the borders of the two cards they join, so the
// arrowhead lands in the gutter and never underneath an opaque label. A fixed retraction along the
// chord cannot do this: cards are 160px wide while a tree band stacks rows 148px apart, so two
// neighbours sit closer than either card is wide, and a fixed trim ate those lines whole.
function curve(a, b, bend = 0, boxes = null) {
  const close = boxes && closeAxisPath(a,b,bend,boxes);
  if (close) return close;
  const offset = routeNormal(a, b);
  const cx = offset.x * bend;
  const cy = offset.y * bend;
  const ends = boxes ? edgeEnds(a, b, boxes.from, boxes.to)
    : {start: {x: a.x, y: a.y - 18}, head: {x: b.x, y: b.y - 18}};
  const dx = ends.head.x - ends.start.x;
  const dy = ends.head.y - ends.start.y;
  const shift = Math.max(-36, Math.min(36, dx * -.13));
  return `M ${ends.start.x} ${ends.start.y} C ${ends.start.x + dx * .37 + shift + cx} ${ends.start.y + dy * .08 + cy}, ${ends.start.x + dx * .67 + shift + cx} ${ends.head.y - dy * .08 + cy}, ${ends.head.x} ${ends.head.y}`;
}

export {curve as edgePath};

// Sibling stacks can put a real card between a job and a later child. Route
// those near-axis transfers through a free side gutter, preserving a normal
// final approach to the target. Other curves keep their existing geometry.
function departmentEdgePath(a,b,bend,boxes,obstacles,dims) {
  const dx=b.x-a.x,dy=b.y-a.y;
  const vertical=Math.abs(dx)<=Math.min(boxes.from.w,boxes.to.w)/4;
  const horizontal=Math.abs(dy)<=Math.min(boxes.from.h,boxes.to.h)/4;
  if (!vertical && !horizontal) return curve(a,b,bend,boxes);
  const axis=vertical?'y':'x',cross=vertical?'x':'y',size=vertical?'h':'w',crossSize=vertical?'w':'h';
  const direction=Math.sign(b[axis]-a[axis]);
  const startAxis=a[axis]+direction*(boxes.from[size]/2+6);
  const endAxis=b[axis]-direction*(boxes.to[size]/2+6);
  const lo=Math.min(startAxis,endAxis),hi=Math.max(startAxis,endAxis);
  const crossLo=Math.min(a[cross]-boxes.from[crossSize]/2,b[cross]-boxes.to[crossSize]/2);
  const crossHi=Math.max(a[cross]+boxes.from[crossSize]/2,b[cross]+boxes.to[crossSize]/2);
  const axisMin=rect=>rect[axis]-rect[size]/2,axisMax=rect=>rect[axis]+rect[size]/2;
  const crossMin=rect=>rect[cross]-rect[crossSize]/2,crossMax=rect=>rect[cross]+rect[crossSize]/2;
  const between=obstacles.filter(rect=>axisMin(rect)<hi && axisMax(rect)>lo && crossMin(rect)<crossHi && crossMax(rect)>crossLo);
  if (!between.length || !direction) return curve(a,b,bend,boxes);
  const all=[...obstacles,{...a,...boxes.from},{...b,...boxes.to}];
  const clear=points=>points.slice(1).every((point,i)=>all.every(rect=>{
    const before=points[i],left=rect.x-rect.w/2-4,right=rect.x+rect.w/2+4,top=rect.y-rect.h/2-4,bottom=rect.y+rect.h/2+4;
    return point.x===before.x ? !(point.x>left && point.x<right && Math.max(point.y,before.y)>top && Math.min(point.y,before.y)<bottom)
      : !(point.y>top && point.y<bottom && Math.max(point.x,before.x)>left && Math.min(point.x,before.x)<right);
  }));
  const lower=Math.min(crossLo,...between.map(crossMin)),upper=Math.max(crossHi,...between.map(crossMax));
  const neighbours=obstacles.filter(rect=>axisMin(rect)<hi && axisMax(rect)>lo);
  const sideOrder=bend>0?[1,-1]:[-1,1];
  for (const side of sideOrder) {
    const min=side<0 ? Math.max(6,lower-28,...neighbours.filter(rect=>crossMax(rect)<lower).map(rect=>crossMax(rect)+8)) : upper+8;
    const max=side<0 ? lower-8 : Math.min((vertical?dims.width:dims.height)-6,upper+28,...neighbours.filter(rect=>crossMin(rect)>upper).map(rect=>crossMin(rect)-8));
    if (max<=min) continue;
    const lane=(min+max)/2+(max-min)/4*Math.tanh(bend/50);
    const port=Math.min(boxes.from[crossSize],boxes.to[crossSize])/2-16;
    const offset=port*Math.tanh(bend/Math.max(port,1));
    const point=(along,across)=>vertical?{x:across,y:along}:{x:along,y:across};
    const start=point(startAxis,a[cross]+offset),head=point(endAxis,b[cross]+offset);
    const points=[start,point(startAxis+direction*8,start[cross]),point(startAxis+direction*8,lane),
      point(endAxis-direction*8,lane),point(endAxis-direction*8,head[cross]),head];
    if (clear(points)) return points.map((point,i)=>`${i?'L':'M'} ${point.x} ${point.y}`).join(' ');
  }
  return curve(a,b,bend,boxes);
}

function filterSelect(key, en, ru, options, ctx) {
  const { esc, t } = ctx;
  return `<select class="hcc-select" id="hcc-graph-${key}" data-graph-filter="${key}" aria-label="${t(en, ru)}"><option value="">${t(en, ru)}</option>${options.map(value => `<option value="${esc(value)}" ${ctx.filters('graph')[key] === value ? 'selected' : ''}>${esc(value)}</option>`).join('')}</select>`;
}

// One place names the kinds a line can carry, so the legend, the tooltip on the line
// and the packet travelling along it cannot drift apart.
const edgeKindLabels = {
  observed: ['Observed relationship', 'Подтверждённая связь'],
  delegation: ['Delegation', 'Делегирование'],
  message: ['Message', 'Сообщение'],
  dependency: ['Card handoff', 'Передача карточки'],
  configured: ['Configured role', 'Роль из конфигурации'],
  integration: ['Verified integration', 'Проверенная интеграция'],
  wake: ['Wake-up', 'Пробуждение'],
  // The Pi runtime running a session is its own fact, not a vague "observed relationship": it is
  // the one line that says a card on the map is being executed right now by the bridge.
  execution: ['Runtime run', 'Запуск рантайма'],
  historical: ['Recorded route', 'Записанный маршрут'],
};
// Two kinds can connect the same pair at once; this is the order they are judged by.
// A running session outruns every recorded statement about it, a verified integration is the
// strongest thing a line can say about history, and an observed or configured link is the weakest,
// so a plain message never hides one of those.
const edgeRanks = {execution: 7, integration: 6, delegation: 5, dependency: 4, wake: 3, message: 2, configured: 1, historical: 1, observed: 0};

// The collector spells some kinds in more than one way, and a handoff means the same
// line whether it arrives as a board edge or as a board message.
const linkAliases = {delegate: 'delegation', handoff: 'dependency', dm: 'message', pi_job: 'delegation', task: 'delegation', feedback: 'message', result: 'message'};

function linkKind(kind) {
  const value = Object.hasOwn(linkAliases, kind) ? linkAliases[kind] : kind;
  return Object.hasOwn(edgeKindLabels, value) ? value : 'observed';
}

function edgeClass(model, edge) {
  return model?.route ? 'historical' : linkKind(edge.kind);
}

// The line is the only thing a hover reaches on the map, so what it means, how many
// records stand behind it and which one it was last drawn from belong in its title.
function edgeLabel(edge, kind, names, ctx) {
  const tally = edge.count > 1 ? ` ×${ctx.fmt(edge.count)}` : '';
  // A tooltip is not a card view: the subject is a pointer to the work, not its title.
  const words = Array.from(edge.subject || '');
  const subject = words.length
    ? ` · ${words.length > 72 ? `${words.slice(0, 71).join('')}…` : words.join('')}` : '';
  return `${names.get(edge.from) || edge.from} → ${names.get(edge.to) || edge.to}`
    + `: ${ctx.t(...edgeKindLabels[kind])}${tally}${subject}`;
}

// More than one kind can connect the same pair at once, and a single line cannot tell
// all of them at once: the strongest relationship keeps the route between the two, and
// the rest step aside from it, alternating to either side and further out.
function fanBend(index) {
  if (!index) return 0;
  const step = 26 + 24 * Math.floor((index - 1) / 2);
  return index % 2 ? step : -step;
}

function edgeFanBends(edges) {
  const pairs = new Map();
  for (const edge of edges) {
    const key = [edge.from, edge.to].sort().join('\u0000');
    const group = pairs.get(key) || [];
    group.push(edge);
    pairs.set(key, group);
  }
  const bends = new Map();
  for (const group of pairs.values()) {
    group.sort((a, b) => (b.rank ?? 0) - (a.rank ?? 0) || String(a.kind).localeCompare(String(b.kind)));
    group.forEach((edge, index) => bends.set(edge, fanBend(index)));
  }
  return bends;
}

// Every line states its direction with an arrowhead at the target end, in the colour of the
// kind it carries, so a reader can tell who delegated to whom without playing the animation.
const arrowKinds = {
  observed: 'var(--edge)', delegation: 'var(--violet)', delegate: 'var(--violet)',
  message: 'var(--green)', dependency: 'var(--amber)', configured: 'var(--muted)',
  integration: 'var(--edge-hot)', wake: 'var(--wake)', historical: 'var(--amber)',
  execution: 'var(--accent)',
};
const arrowMarkers = Object.entries(arrowKinds).map(([kind, color]) =>
  `<marker id="hcc-arrow-${kind}" viewBox="0 0 12 12" refX="10" refY="6" markerWidth="12" markerHeight="12" markerUnits="userSpaceOnUse" orient="auto"><path d="M0 .6 12 6 0 11.4 2.8 6Z" fill="${color}"/></marker>`).join('');

function mapSvg(model, coords, ctx, dims = {width: WIDTH, height: HEIGHT}, connectors = [], activePairs = new Set(), boxes = null) {
  const names = new Map(model.shown.map(agent => [agent.id, agent.name]));
  const treeMode = Boolean(model.hierarchy) && !model.route;
  const bends = edgeFanBends(model.edges);
  // Every line is trimmed to the two cards it joins, so it stays visible in the gutter between
  // them. A node the caller has no rectangle for keeps the drawn size of an ordinary card.
  const pair = (from, to) => ({from: boxes?.get(from) || cardBox(false), to: boxes?.get(to) || cardBox(false)});
  // A packet must travel the line that is really drawn, so it borrows that line's fan.
  const rectangles = model.shown.map(agent => ({id:agent.id,...coords.get(agent.id),...(boxes?.get(agent.id) || cardBox(false))}));
  const paths = model.edges.map(edge => {
    const kind = edgeClass(model, edge);
    const bend = bends.get(edge) || 0;
    // The line runs from border to border of the two cards, so both its ends and its arrowhead
    // land in the gutter, where they can actually be seen.
    return {kind, count: edge.count || 1, subject: edge.subject || '', bend,
      live: !model.route && recentTransfer(edge),
      label: edgeLabel(edge, kind, names, ctx),
      path: treeMode ? departmentEdgePath(coords.get(edge.from),coords.get(edge.to),bend,pair(edge.from,edge.to),rectangles.filter(rect=>rect.id!==edge.from && rect.id!==edge.to),dims)
        : curve(coords.get(edge.from),coords.get(edge.to),bend,pair(edge.from,edge.to))};
  });
  const pathOf = new Map(model.edges.map((edge,i) => [`${edge.from}\u0000${edge.to}\u0000${edgeClass(model,edge)}`,paths[i].path]));
  // How many cards sit behind an aggregated edge, printed on the link itself.
  const tallies = model.edges.filter(edge => (edge.count || 1) > 1 && coords.has(edge.from) && coords.has(edge.to))
    .map(edge => {
      const a = coords.get(edge.from);
      const b = coords.get(edge.to);
      // A cubic whose control points step `bend` aside passes 3/4 of that at the middle.
      const offset = routeNormal(a, b);
      const bend = (bends.get(edge) || 0) * .75;
      return {count: edge.count, kind: edgeClass(model, edge),
        x: (a.x + b.x) / 2 + offset.x * bend, y: (a.y + b.y) / 2 - 14 + offset.y * bend};
    });
  const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const packets = reduced ? [] : model.events.filter(event => event.id && !animatedEvents.has(event.id) &&
    withinTransferWindow(event) &&
    event.from !== event.to &&
    coords.has(event.from) && coords.has(event.to) && pathOf.has(`${event.from}\u0000${event.to}\u0000${linkKind(event.kind)}`)).slice(0, 6);
  // A line the snapshot still marks as live also carries a packet along the curve that is
  // really drawn, so the direction the arrowhead states is the direction the traffic moves, and
  // the flow stays visible even when the newest recorded transfer is older than a minute. An
  // archived line never moves: only active transfers animate.
  const flowing = reduced ? [] : paths.filter((edge,index) => edge.live && !animatedEvents.has(`edge:${model.edges[index].from}:${model.edges[index].to}:${edge.kind}:${model.edges[index].at}`) && !['configured','historical'].includes(edge.kind)).slice(0,14);
  // The "reports to" connectors: a soft orthogonal elbow from a parent to its child, lit
  // only while the child is working so the live chain is the one that glows.
  const hierarchyPaths = treeMode ? connectors.filter(link =>
    coords.has(link.from) && coords.has(link.to)).map(link => {
    const a = coords.get(link.from);
    const b = coords.get(link.to);
    const childBox = boxes?.get(link.to) || cardBox(false);
    const parentBox = boxes?.get(link.from) || cardBox(false);
    const isStaff = model.shown.find(agent => agent.id === link.to)?.kind === 'profile';
    const d = isStaff
      ? `M ${a.x} ${a.y + parentBox.h / 2} V 220 H ${b.x - childBox.w / 2 - 18} V ${b.y} H ${b.x - childBox.w / 2 - 4}`
      : `M ${a.x} ${a.y + parentBox.h / 2} V ${a.y + parentBox.h / 2 + 16} H ${b.x - childBox.w / 2 - 12} V ${b.y} H ${b.x - childBox.w / 2 - 4}`;
    return `<path class="hier-line" d="${d}"/>`;
  }).join('') : '';
  // The free-form field is drawn around the picture the layout makes, so its grid, orbits and
  // edge ticks follow the world size instead of stopping at the old 1000x575 canvas.
  const cx = dims.width / 2;
  const cy = dims.height / 2 - 20;
  const ring = Math.min(dims.width / WIDTH, dims.height / HEIGHT);
  const field = treeMode
    ? `<rect x="0" y="0" width="${dims.width}" height="${dims.height}" fill="url(#hcc-grid)" stroke="none"/>`
    : `<g class="hcc-orbits">
      <rect x="5" y="5" width="${dims.width - 10}" height="${dims.height - 10}" fill="url(#hcc-grid)" stroke="none" mask="url(#hcc-field-mask)"/>
      <ellipse cx="${cx}" cy="${cy}" rx="${(dims.width * .324).toFixed(0)}" ry="${(dims.height * .35).toFixed(0)}" class="orbit-dash"/>
      <ellipse cx="${cx}" cy="${cy}" rx="${(dims.width * .398).toFixed(0)}" ry="${(dims.height * .417).toFixed(0)}"/>
      <circle cx="${cx}" cy="${cy}" r="${(83 * ring).toFixed(0)}" class="orbit-dash"/>
      <circle cx="${cx}" cy="${cy}" r="${(118 * ring).toFixed(0)}" stroke-opacity=".48"/>
      <path d="M${cx} 25v43M${cx} ${dims.height - 68}v43M105 ${cy}h44M${dims.width - 149} ${cy}h44"/>
    </g>`;
  return `<svg class="hcc-world-svg" width="${dims.width}" height="${dims.height}" viewBox="0 0 ${dims.width} ${dims.height}" aria-hidden="true">
    <defs><pattern id="hcc-grid" width="76" height="76" x="6" y="16" patternUnits="userSpaceOnUse"><path class="grid-line" d="M76 0H0v76" fill="none"/></pattern>
      <radialGradient id="hcc-orbit-fade"><stop offset="0%" stop-color="white"/><stop offset="88%" stop-color="white" stop-opacity=".3"/><stop offset="100%" stop-color="white" stop-opacity="0"/></radialGradient>
      <mask id="hcc-field-mask"><ellipse cx="${dims.width / 2}" cy="${dims.height / 2}" rx="${dims.width / 2 + 9}" ry="${dims.height / 2 + 18}" fill="url(#hcc-orbit-fade)"/></mask>
      ${arrowMarkers}
    </defs>
    ${field}
    ${treeMode ? `<g class="hcc-hierarchy">${hierarchyPaths}</g>` : ''}
    <g class="hcc-edge-glow">${paths.filter(edge => edge.live && !['configured', 'historical'].includes(edge.kind)).map(edge => `<path d="${edge.path}"/>`).join('')}</g>
    <g class="hcc-edges">${paths.map(edge => `<g class="hcc-edge${model.route ? '' : edge.live ? ' is-live' : ' is-past'}" data-graph-link="${edge.kind}" data-graph-from="${ctx.esc(model.edges[paths.indexOf(edge)].from)}" data-graph-to="${ctx.esc(model.edges[paths.indexOf(edge)].to)}"><title>${ctx.esc(edge.label)}</title><path class="hcc-edge-hit" d="${edge.path}"/><path d="${edge.path}" class="kind-${edge.kind}" marker-end="url(#hcc-arrow-${arrowKinds[edge.kind] ? edge.kind : 'observed'})"/></g>`).join('')}</g>
    <g class="hcc-edge-tallies">${tallies.map(tally => `<text x="${tally.x.toFixed(1)}" y="${tally.y.toFixed(1)}" class="tally-${tally.kind}">${ctx.esc(String(tally.count))}</text>`).join('')}</g>
    ${flowing.map((edge, index) => `<circle class="hcc-packet kind-${edge.kind}" r="4" opacity="0" data-flow-edge="${index}"><animate attributeName="opacity" values="0;1;1;0" keyTimes="0;.14;.8;1" dur="1.8s" begin="${(index * .27).toFixed(2)}s" repeatCount="2"/><animateMotion path="${edge.path}" dur="${(1.8 + (index % 5) * .26).toFixed(2)}s" begin="${(index * .27).toFixed(2)}s" repeatCount="2"/></circle>`).join('')}
    ${packets.map((event, index) => `<circle class="hcc-packet kind-${linkKind(event.kind)}" r="3.5" opacity="0" data-packet-index="${model.events.indexOf(event)}"><animate attributeName="opacity" values="0;1;1;0" keyTimes="0;0.12;0.82;1" begin="${index * .19}s" dur="1.9s" fill="remove"/><animateMotion path="${pathOf.get(`${event.from}\u0000${event.to}\u0000${linkKind(event.kind)}`)}" begin="${index * .19}s" dur="1.9s" fill="remove"/></circle>`).join('')}
  </svg>`;
}

// A task's recorded history, opened from a node. The sidecar returns chronological entries;
// older events are dropped by budget, so "more exist" is stated when flagged. The reader can
// also narrow the log to the events that are still running, which is the part that answers
// "what is happening on this task right now".
const historyKinds = {
  comment: ['Comment', 'Комментарий'], assignment: ['Assignment', 'Назначение'],
  assign: ['Assignment', 'Назначение'], status: ['Status change', 'Смена статуса'],
  delegate: ['Pi delegation', 'Делегирование Pi'], delegation: ['Pi delegation', 'Делегирование Pi'],
  feedback: ['Pi feedback', 'Ответ Pi'], wake: ['Wake', 'Пробуждение'],
  rework: ['Rework', 'Возврат на доработку'], attempt: ['Attempt', 'Попытка'],
  job: ['Pi job', 'Задание Pi'], task: ['Task', 'Задача'], message: ['Message', 'Сообщение'],
};

function historyKindLabel(kind, t) {
  const entry = historyKinds[String(kind || '').toLowerCase()] || prettifyState(kind);
  return entry[0] ? t(entry[0], entry[1]) : t('Event', 'Событие');
}

// "Still running" means the bridge saw this row on a Pi job that is still open: the job itself, a
// wake-up it has not consumed, feedback it has not handed back. The wire's own flag cannot simply
// be copied — the sidecar marks every row of an open card active, which describes the *card*, not
// the event, so a "created" line or a comment would claim to be executing. The bridge closes its
// own rows with active=false once the job finishes or is cancelled, so the flag is honoured here,
// not ignored, and a finished job's rows fall back to plain history.
const entryLive = entry => Boolean(entry?.active) && entry?.source === 'bridge';

// How many rows of a long log are drawn before the reader asks for the rest. The whole payload
// is already in hand — the sidecar answers one card in one call — so this is disclosure, not a
// second request, and a long log never silently stops.
const HISTORY_PAGE = 60;

// The card facts above the log reach the dialog in two shapes. `/task/history` names the card by
// a reference — a string such as `dept-hcc:t_02cf3238` — and states its status, assignee and
// comment tally beside it, at the top level of the answer; a kanban task record carries the same
// facts on the object, with its comments as a list. Reaching for them in one place only showed
// "Unknown / — / 0" over every real card, because the facts were one level further out than the
// reader looked. Both shapes normalize to the same three facts here, and a fact the payload never
// stated is left out instead of being drawn as a state or a zero.
function taskFacts(payload) {
  if (!payload || Array.isArray(payload)) return null;
  const row = payload.task && !Array.isArray(payload.task) ? payload.task : null;
  const stated = payload.stats?.comments;
  const tally = stated === null || stated === undefined || stated === '' ? NaN : Number(stated);
  const comments = Array.isArray(row?.comments) ? row.comments.length
    : Number.isFinite(tally) ? tally : null;
  const status = row?.status || payload.status || null;
  const assignee = row?.assignee || payload.assignee || null;
  return status || assignee || comments !== null ? {status, assignee, comments} : null;
}

export function renderTaskHistory(payload, ctx, {mode = 'all', limit = HISTORY_PAGE} = {}) {
  const { esc, icon } = ctx;
  const t = (en, ru) => ctx.t(en, ru);
  const entries = Array.isArray(payload) ? payload
    : Array.isArray(payload?.entries) ? payload.entries : null;
  if (!entries) {
    return `<p class="hcc-muted">${t('No task history is available for this node.', 'История задачи для этого узла недоступна.')}</p>`;
  }
  const activeCount = entries.filter(entryLive).length;
  const shown = mode === 'active' ? entries.filter(entryLive) : entries;
  // Newest first: the answer to "what is happening on this card" is at the top, and the reader
  // who wants the beginning scrolls or presses for the older page.
  const ordered = shown.slice().reverse();
  const visible = limit > 0 ? ordered.slice(0, limit) : ordered;
  const rows = visible.map(entry => { const running = entryLive(entry); return `<div class="hcc-message-card${running ? ' is-live' : ''}">
    <span>${icon(eventIcons[entry.kind] ? entry.kind : 'message', 13)}</span>
    <div><strong>${esc(historyKindLabel(entry.kind, t))}</strong>
      <div><strong>${esc(entry.actor || entry.target || '')}</strong>${running ? ` · <em>${t('still running', 'ещё выполняется')}</em>` : ''}</div>
      ${entry.text ? `<div class="node-activity">${esc(entry.text)}</div>` : ''}
      <div class="node-activity">${esc(ctx.rel(entry.at))}</div></div>
  </div>`; }).join('');
  const older = ordered.length - visible.length;
  // One press reveals one more page, so the button may only promise a page.
  const more = older > 0 ? `<button type="button" class="hcc-button" data-hist-more>${icon('clock', 14)}${t(`Show ${Math.min(HISTORY_PAGE, older)} older events`, `Показать ещё ${ctx.fmt(Math.min(HISTORY_PAGE, older))} более ранних`)}</button>` : '';
  // The reader is told whether this list is the whole log. `count` is what the sidecar delivered
  // after its own budgets, so it never reports more rows than it sent; the reachable signal for a
  // shortened log is `truncated`, and a truncated answer never claims to be complete.
  const delivered = Number.isFinite(Number(payload?.count)) ? Number(payload.count) : entries.length;
  const withheld = Math.max(0, delivered - entries.length);
  const tally = withheld > 0
    ? t(`Showing ${ctx.fmt(entries.length)} of ${ctx.fmt(delivered)} events this card has.`, `Показано ${ctx.fmt(entries.length)} из ${ctx.fmt(delivered)} событий карточки.`)
    : t(`Complete log: all ${ctx.fmt(entries.length)} events collected for this card.`, `Полный лог: все ${ctx.fmt(entries.length)} собранных событий карточки.`);
  const caveat = payload?.truncated
    ? t(' A source of this card is longer than the sidecar budget, so the oldest events may be missing.', ' Один из источников карточки длиннее бюджета sidecar, самые ранние события могли не поместиться.')
    : '';
  const summary = `<p class="hcc-muted hcc-history-summary">${withheld === 0 && payload?.truncated
    ? t(`${ctx.fmt(entries.length)} events are listed. A source of this card is longer than the sidecar budget, so the oldest events may be missing.`, `Перечислено ${ctx.fmt(entries.length)} событий. Один из источников карточки длиннее бюджета sidecar, самые ранние события могли не поместиться.`)
    : tally + caveat}</p>`;
  const filter = `<div class="hcc-segments hcc-history-filter" role="group" aria-label="${t('Task history filter', 'Фильтр истории задачи')}">
    <button type="button" data-hist-mode="active" aria-pressed="${mode === 'active'}"${activeCount ? '' : ' disabled'}>${icon('activity', 14)}${t('Active', 'Активное')} · ${ctx.fmt(activeCount)}</button>
    <button type="button" data-hist-mode="all" aria-pressed="${mode !== 'active'}">${icon('clock', 14)}${t('History', 'История')} · ${ctx.fmt(entries.length)}</button>
  </div>`;
  const facts = taskFacts(payload);
  const dash = '—';
  const meta = facts ? `<dl class="hcc-selected-meta"><div><dt>${t('Status', 'Статус')}</dt><dd>${facts.status ? ctx.status(facts.status) : dash}</dd></div><div><dt>${t('Assignee', 'Исполнитель')}</dt><dd>${esc(facts.assignee || dash)}</dd></div><div><dt>${t('Comments', 'Комментарии')}</dt><dd>${esc(facts.comments === null ? dash : ctx.fmt(facts.comments))}</dd></div></dl>` : '';
  return `${meta}${filter}${summary}${shown.length
    ? rows : `<p class="hcc-muted">${t(mode === 'active' ? 'Nothing is running on this task right now.' : 'No events recorded.', mode === 'active' ? 'Сейчас на задаче ничего не выполняется.' : 'Событий нет.')}</p>`}${more}`;
}

function graphTime(value, ctx, routeTime = false) {
  const time = timestamp(value);
  if (!Number.isFinite(time)) return '';
  const label = new Intl.DateTimeFormat(ctx.lang, {dateStyle: 'medium', timeStyle: 'medium'}).format(time);
  return `<time datetime="${new Date(time).toISOString()}"${routeTime ? ' data-pi-route-time' : ''}>${ctx.esc(label)}</time>`;
}

// The task-history endpoint takes a board slug and the bare card id, but a v3 card id already
// carries its board (`dept-hcc:t_02cf3238`). Composing `board:id` out of that would ask for a
// card that does not exist and the dialog would open empty, so the prefix is stripped here
// rather than doubled. A record with no board or no id is not a key at all.
export function taskHistoryKey(task) {
  if (!task?.board || !task?.id) return null;
  const id = String(task.id);
  const prefix = `${task.board}:`;
  return `${prefix}${id.startsWith(prefix) ? id.slice(prefix.length) : id}`;
}

function departmentRole(agent,ctx) {
  const raw = typeof agent.department_role === 'string' ? agent.department_role.trim() : '';
  if (raw) {
    let text = raw;
    for (const name of [...new Set([agent.name,agent.profile].filter(Boolean))].sort((a,b) => b.length-a.length)) {
      const prefix = text.slice(0,name.length);
      const rest = text.slice(name.length);
      if (prefix.toLocaleLowerCase() === name.toLocaleLowerCase() && /^[\s:—–-]/.test(rest)) text = rest.replace(/^[\s:—–-]+/,'');
    }
    return text || raw;
  }
  if (isDefaultProfile(agent)) return ctx.t('Department lead · default','Руководитель · default');
  if (agent.kind === 'profile' && ['Employee','employee','profile'].includes(agent.role || agent.kind)) return ctx.t('Employee','Сотрудник');
  if (agent.kind === 'pi_job') return ctx.t('Pi job','Pi-задание');
  if (agent.kind === 'subagent') return ctx.t('Pi subagent','Подагент Pi');
  return agent.role || agent.kind || '—';
}

function departmentFilters(ctx) {
  const {esc,t} = ctx;
  const f = ctx.filters('graph');
  const select = (key,en,ru,rows) => `<label class="hcc-dept-filter"><span>${t(en,ru)}</span><select class="hcc-select" id="hcc-graph-${key}" data-graph-filter="${key}" aria-label="${t(en,ru)}"><option value="">${t(en,ru)}</option>${rows.map(([value,label]) => `<option value="${esc(value)}"${f[key] === value ? ' selected' : ''}>${esc(label)}</option>`).join('')}</select></label>`;
  const boards = (ctx.data.boards || []).filter(board => board?.slug).map(board => [board.slug,`${board.name || board.slug}${board.archived ? t(' · archived',' · архив') : ''}`]);
  const profiles = ctx.data.agents.filter(agent => agent.kind === 'profile').map(agent => [agent.id,isDefaultProfile(agent) ? t('Lead','Руководитель') : agent.name]);
  return select('board','All boards','Все доски',boards) + select('profile','All employees','Все сотрудники',profiles);
}

function latestDepartmentTransfer(ctx,model) {
  const inventory = new Map((ctx.data.agents || []).map(agent => [agent.id,agent]));
  const event = model.events.find(item => item.from !== item.to && inventory.has(item.from) && inventory.has(item.to) && Number.isFinite(timestamp(item.at)));
  if (!event) return '';
  const name = id => { const agent = inventory.get(id); return isDefaultProfile(agent) ? ctx.t('Lead','Руководитель') : agent.name; };
  const reference = event.task_id || event.task || event.thread;
  const task = model.tasks.find(item => item.id === reference || taskHistoryKey(item) === reference);
  const key = taskHistoryKey(task || (event.board && typeof reference === 'string' ? {board:event.board,id:reference} : null));
  const action = key ? `data-graph-task="${ctx.esc(key)}"` : `data-graph-event="${model.events.indexOf(event)}"`;
  return `<button type="button" class="hcc-dept-transfer" ${action}><span>${ctx.icon(eventIcons[event.kind] || 'communications',14)}${ctx.t('Latest transfer','Последняя передача')}</span><strong>${ctx.esc(name(event.from))} → ${ctx.esc(name(event.to))}</strong><time>${ctx.esc(ctx.rel(event.at))}</time>${ctx.icon('arrow',13)}</button>`;
}

function departmentReading(agent,model) {
  const reading = activityOf(agent);
  return model.pendingIds?.has(agent.id)
    ? {...reading,label:['Awaiting result','Ожидается результат'],duration:ageSeconds(agent.startedAt),sinceCall:true}
    : reading;
}

function departmentStatus(agent,model,ctx) {
  return `<span class="hcc-status state-${ctx.esc(nodeState(agent))}"><i></i>${ctx.esc(ctx.t(...departmentReading(agent,model).label))}</span>`;
}

function selectedPanel(agent, model, ctx) {
  const { esc, t, icon, avatar, status } = ctx;
  if (!agent) return `<p class="hcc-empty-text">${t('Select a node to inspect it.', 'Выберите узел для просмотра.')}</p>`;
  const activity = model.events.find(event => event.from === agent.id || event.to === agent.id);
  const task = currentTask(agent, model.tasks);
  const taskObj = taskFor(agent, model.tasks);
  const jobs = model.piJobs?.get(agent.id);
  const reading = model.hierarchy ? activityOf(agent) : null;
  const historyKey = taskHistoryKey(taskObj);
  return `<div class="hcc-selected-agent">
    <div class="hcc-selected-summary">${avatar(agent, 48)}<div><strong>${esc(!model.route && isDefaultProfile(agent) ? t('Lead','Руководитель') : agent.name)}</strong><small>${esc(departmentRole(agent,ctx))}${agent.profile ? ` · ${esc(agent.profile)}` : ''}</small></div></div>
    <dl class="hcc-selected-meta">
      <div><dt>${model.route ? t('Recorded status', 'Статус в записи') : t('Status', 'Статус')}</dt><dd>${status(nodeState(agent))}</dd></div>
      ${model.pendingIds?.has(agent.id) ? `<div><dt>${t('Observed call','Наблюдаемый вызов')}</dt><dd>${t('Awaiting evidence of execution or a result.','Ожидаются сведения о выполнении или результате.')}</dd></div>` : ''}
      ${jobs ? `<div><dt>${t('Open Pi jobs', 'Открытые задания Pi')}</dt><dd>${esc(ctx.fmt(jobs.open))}</dd></div>` : ''}
      <div><dt>${t('Model', 'Модель')}</dt><dd>${esc(agent.model || '—')}</dd></div>
      <div><dt>${model.route ? t('Recorded task', 'Задача в записи') : t('Current task', 'Текущая задача')}</dt><dd>${esc(task || '—')}</dd></div>
      <div><dt>${t('Last action', 'Последнее действие')}</dt><dd>${esc(agent.lastAction || agent.activity?.detail || activity?.title || '—')}</dd></div>
      ${reading && (reading.label[0] || reading.duration != null) ? `<div><dt>${t('Activity', 'Активность')}</dt><dd>${esc([reading.label[0] ? t(reading.label[0], reading.label[1]) : '', reading.duration != null ? t(`for ${humanDuration(reading.duration, t)}`, `уже ${humanDuration(reading.duration, t)}`) : ''].filter(Boolean).join(' · '))}</dd></div>` : ''}
      <div><dt>${model.route ? t('Recorded at', 'Время записи') : t('Last activity', 'Последняя активность')}</dt><dd>${model.route ? graphTime(agent.updatedAt || agent.startedAt, ctx) || '—' : esc(ctx.rel(agent.updatedAt || agent.last_progress_at || activity?.at))}</dd></div>
    </dl>
    ${!model.route && historyKey ? `<button type="button" class="hcc-quiet-button" data-graph-task="${esc(historyKey)}" data-graph-task-title="${esc(taskObj.title || taskObj.id)}">${icon('clock', 14)}${t('Task activity', 'Активность задачи')} ${icon('arrow', 13)}</button>` : ''}
    <button type="button" class="hcc-quiet-button" data-graph-detail>${t('Inspect agent', 'Сведения об агенте')} ${icon('arrow', 14)}</button>
  </div>`;
}

// A card names the card it works on — board plus title — because a bare task id means
// nothing to a reader. An employee shows the card they are on now; a Pi job stays pinned to
// the exact card it ran even after that card closed, since that is what the node is for.
function currentTask(agent, tasks) {
  if (agent.kind === 'profile' && Object.hasOwn(agent,'current_task') && agent.current_task == null) return undefined;
  const card = taskFor(agent,tasks);
  if (card) return card.board ? `${card.board} · ${card.title || card.id}` : card.title || card.id;
  if (typeof agent.task !== 'string') return undefined;
  return agent.task;
}

// The topology strip counts the execution records it actually drew — non-profile runs the
// bridge observed — while the Team Monitor chip counts working profiles. Two different
// metrics, so they must not be sold with the same wording.
function graphNavigation(ctx, mode, counts) {
  const {t, fmt, icon} = ctx;
  const f = ctx.filters('graph');
  return `<div class="hcc-graph-nav">
    <div class="hcc-segments" role="group" aria-label="${t('Graph mode','Режим графа')}">
      <button type="button" id="hcc-graph-mode-live" data-graph-mode="live" aria-pressed="${mode === 'live'}">${icon('graph', 16)}${t('Live topology','Живая карта')}</button>
      ${piRouteModes.filter(option => ctx.data[option.dataKey]?.nodes?.length).map(option => `<button type="button" id="hcc-graph-mode-${option.mode}" data-graph-mode="${option.mode}" aria-pressed="${mode === option.mode}">${icon('activity', 16)}${t(...option.label)}</button>`).join('')}
      <button type="button" id="hcc-graph-mode-history" data-graph-mode="history" aria-pressed="${mode === 'history'}">${icon('clock', 16)}${t('Run history','История запусков')} <small>${fmt(ctx.data.runs.length)}</small></button>
    </div>
    ${mode === 'live' ? `<div class="hcc-graph-counters">
      <button type="button" data-graph-kind="profile" aria-pressed="${f.kind === 'profile'}">${t('Profiles','Профили')} <strong>${fmt(counts.profiles)}</strong></button>
      <button type="button" data-graph-kind="executor" aria-pressed="${f.kind === 'executor'}">${t('Pi executors','Pi-исполнители')} <strong>${fmt(counts.executors)}</strong></button>
      <button type="button" data-graph-issues>${t('Needs attention','Требуют внимания')} <strong>${fmt(ctx.data.issues.length)}</strong></button>
    </div>` : ''}
  </div>`;
}

function historyModel(ctx) {
  const f = ctx.filters('graph');
  const query = String(f.historyQuery || '').toLocaleLowerCase();
  const rows = ctx.data.runs.filter(row => !query || [row.name, row.task, row.profile, row.session, row.status, row.model]
    .some(value => String(value || '').toLocaleLowerCase().includes(query)));
  const page = Math.max(0, Math.min(Number(f.historyPage) || 0, Math.ceil(rows.length / 25) - 1));
  return {rows, page, pageRows: rows.slice(page * 25, (page + 1) * 25)};
}

function renderHistory(ctx) {
  const {t, esc, icon, status, rel, avatar} = ctx;
  const f = ctx.filters('graph');
  const model = historyModel(ctx);
  return `${graphNavigation(ctx, 'history')}<section class="hcc-panel hcc-graph-history">
    <header class="hcc-panel-title"><h2>${icon('clock', 16)}${t('Historical runs and sessions','Завершённые запуски и сессии')}</h2><span class="hcc-count">${ctx.fmt(model.rows.length)}</span></header>
    <div class="hcc-graph-history-search"><label for="hcc-history-search">${t('Search history','Поиск по истории')}</label><input id="hcc-history-search" type="search" value="${esc(f.historyQuery)}" placeholder="${t('Session, profile, model, task','Сессия, профиль, модель, задача')}"></div>
    ${model.pageRows.length ? model.pageRows.map((run, index) => `<button type="button" class="hcc-history-run" data-graph-run="${index}">
      ${avatar(run, 30)}<span><strong>${esc(run.task || run.name)}</strong><small>${esc([run.profile, run.model, run.session].filter(Boolean).join(' · '))}</small></span>
      ${status(run.status)}<span class="hcc-history-time">${esc(rel(run.updatedAt))}</span>${icon('arrow', 15)}
    </button>`).join('') : `<p class="hcc-empty">${t('No archived runs match the current search.','По текущему запросу в истории ничего не найдено.')}</p>`}
    <footer><button type="button" class="hcc-quiet-button" data-history-page="-1" ${model.page === 0 ? 'disabled' : ''}>${t('Previous','Назад')}</button><span>${model.rows.length ? model.page * 25 + 1 : 0}–${Math.min((model.page + 1) * 25, model.rows.length)} / ${model.rows.length}</span><button type="button" class="hcc-quiet-button" data-history-page="1" ${(model.page + 1) * 25 >= model.rows.length ? 'disabled' : ''}>${t('Next','Дальше')}</button></footer>
  </section>`;
}

function graphMessageCards(model, coords, ctx, dims = {width: WIDTH, height: HEIGHT}) {
  const newest = new Set();
  return model.events.filter(event => {
    if (!event.body || !coords.has(event.from) || !coords.has(event.to) || event.from === event.to || newest.has(event.to)) return false;
    const age = Date.now() - timestamp(event.at);
    if (!Number.isFinite(age) || age < 0 || age > 45000) return false;
    newest.add(event.to);
    return true;
  }).slice(0, 3).map(event => {
    // A card sits beside the node it belongs to, so it stays inside the world that node was
    // placed in instead of the canvas the picture was drawn on.
    const target = coords.get(event.to);
    const x = Math.max(109,Math.min(dims.width - 110,target.x));
    const node = model.shown.find(agent => agent.id === event.to);
    const y = target.y + (model.hierarchy ? (node?.kind === 'profile' ? 102 : 80) : 90);
    return `<button type="button" class="hcc-map-message" style="left:${x}px;top:${y}px" data-graph-event="${model.events.indexOf(event)}">
      <span>${ctx.icon('communications', 13)} ${ctx.esc(event.title)} <small>${ctx.esc(ctx.rel(event.at))}</small></span>
      <strong>${ctx.esc(event.body)}</strong>
    </button>`;
  }).join('');
}

// The task chip is one line wide, and the board prefix is the part that would survive being
// cut — but the title is what a reader compares between employees. So the board gives way
// first and the title is only shortened when it is the title that does not fit.
function taskChip(task, ctx) {
  const { esc } = ctx;
  const [board, ...rest] = String(task).split(' · ');
  if (!rest.length) return esc(task);
  return `<small class="node-task-board">${esc(board)}</small><span class="node-task-title">${esc(rest.join(' · '))}</span>`;
}

export function renderGraph(ctx) {
  const { esc, t, icon, avatar, rel, status } = ctx;
  const f = ctx.filters('graph');
  if (f.mode === 'history') return renderHistory(ctx);
  const model = graphModel(ctx);
  const graphView = model.route ? f.routeViews?.[f.mode] : f;
  const treeMode = Boolean(model.hierarchy) && !model.route;
  const tree = treeMode ? layoutTree(model.shown, model.hierarchy) : null;
  const coords = tree ? tree.coords
    : new Map(placeAgents(model.shown, model.edges).map((pos, i) => [model.shown[i].id, pos]));
  const dims = tree ? {width: tree.width, height: tree.height} : worldDims(coords);
  const connectors = treeMode ? hierarchyConnectors(model.shown, model.hierarchy, coords) : [];
  // A line has to stop at the border of the card it is drawn to, and the card that is drawn is
  // not always the box the layout reserved: CSS is wider, and a folded card is shorter.
  const boxes = new Map(model.shown.map((agent, index) =>
    [agent.id, treeMode ? {w: 246, h: tree.folded.has(agent.id) ? 132 : 176} : cardBox(index === 0, false)]));
  const activePairs = new Set();
  const active = model.agents.filter(agent => isExecutor(agent) || (agent.kind === 'profile' && ['working','waiting_pi','generating','executing_command','processing_context'].includes(agent.state || agent.activity?.state))).length;
  const profiles = ctx.data.agents.filter(agent => agent.kind === 'profile').length;
  const focusOwners = model.shown.filter(agent => agent.kind === 'profile' && !isDefaultProfile(agent) && (['working','waiting_pi','blocked','stalled'].includes(agent.state) || model.shown.some(child => child.parent === agent.id && isExecutor(child))));
  const names = new Map(model.shown.map(agent => [agent.id, agent.name]));
  const heading = (name, glyph, right = '') => `<header class="hcc-panel-title"><h2>${icon(glyph, 15)}${name}</h2>${right}</header>`;
  const tool = (action, glyph, en, ru) => `<button type="button" class="hcc-icon" data-graph-action="${action}" aria-label="${t(en, ru)}" title="${t(en, ru)}">${icon(glyph, 15)}</button>`;
  const legend = kind => `<span class="kind-${kind}"><i></i>${t(...edgeKindLabels[kind])}</span>`;
  return `
    ${graphNavigation(ctx, model.routeMode?.mode || 'live', {profiles, executors: model.executorCount ?? ctx.data.agents.filter(isExecutor).length})}
    ${model.route ? '' : `<div class="hcc-graph-tools">
      ${treeMode ? departmentFilters(ctx) : `<span>${icon('filter',15)}${t('Scope','Фильтры')}</span>`}
      ${model.hierarchy ? `<button type="button" class="hcc-quiet-button" data-graph-history-toggle aria-pressed="${Boolean(f.showHistory)}">${icon('clock',13)}${t('Completed executors','Завершённые исполнители')} · ${ctx.fmt(model.archivedCount || 0)}</button>` : ''}
      ${!treeMode && values(model.entities,'project').length > 1 ? filterSelect('project','All projects','Все проекты',values(model.entities,'project'),ctx) : ''}
      ${!treeMode && values(model.entities,'team').length > 1 ? filterSelect('team','All teams','Все команды',values(model.entities,'team'),ctx) : ''}
      ${!treeMode && values(model.entities,'session').length > 1 ? filterSelect('session','All sessions','Все сессии',values(model.entities,'session'),ctx) : ''}
      <div class="hcc-legend">
        ${treeMode ? `<span class="kind-ownership"><i></i>${t('Reporting line','Подчинение')}</span><span class="kind-message"><i></i>${t('Recent signal <45s','Свежий сигнал <45с')}</span>` : ''}
        ${legend('observed')}
        ${legend('delegation')}
        ${legend('message')}
        ${model.edges.some(edge => edgeClass(model, edge) === 'wake') ? legend('wake') : ''}
        ${model.edges.some(edge => edge.kind === 'integration') ? legend('integration') : ''}
        ${model.edges.some(edge => edge.kind === 'dependency') ? legend('dependency') : ''}
        ${model.edges.some(edge => edge.kind === 'configured') ? legend('configured') : ''}
      </div>
    </div>`}
    ${treeMode && f.board ? `<p class="hcc-dept-coverage">${t('Board cards loaded','Загружено карточек доски')} · <strong>${ctx.fmt(model.scopeTaskCount)}</strong>${Number.isFinite(ctx.data.boards?.find(board => board.slug === f.board)?.total) ? ` / ${ctx.fmt(ctx.data.boards.find(board => board.slug === f.board).total)}` : ''}${ctx.data.boardDetail?.failed ? ` · ${t('Board read failed','Не удалось прочитать доску')}` : ''}</p>` : ''}
    ${treeMode ? latestDepartmentTransfer(ctx,model) : ''}
    ${treeMode && focusOwners.length ? `<div class="hcc-dept-focus"><span>${t('In focus','В фокусе')}</span>${focusOwners.map(agent => `<button type="button" data-graph-focus="${esc(agent.id)}">${avatar(agent,20)}${esc(agent.name)}<small>${esc(t(...activityOf(agent).label))}</small>${icon('arrow',12)}</button>`).join('')}</div>` : ''}
    <div class="hcc-graph-layout" style="--side-width:${Number(graphView?.sideWidth) || 288}px">
      <section class="hcc-panel hcc-graph-card${treeMode ? ' is-department' : ''}${model.route ? ' is-historical' : ''}">
        ${model.route ? heading(t(...(model.routeMode.heading || model.routeMode.label)), 'clock',
          `<span class="hcc-graph-subline hcc-route-time">${t('Historical', 'Архивная запись')} ${graphTime(model.route.at, ctx, true)}</span>`)
          : heading(t('Department workspace', 'Рабочая карта департамента'), 'graph', `<span class="hcc-graph-subline hcc-live${active ? ' has-active' : ''}"><i></i><span data-graph-active-count="${active}">${ctx.fmt(active)} ${t('active', 'активно')}</span> · ${ctx.fmt(model.agents.length)} ${t('total', 'всего')}</span>`)}
        <div class="hcc-graph-stage" tabindex="0" aria-label="${model.route
          ? t('Historical route. Arrow keys pan, Ctrl plus wheel zooms.', 'Архивный маршрут. Стрелки перемещают граф, Ctrl + колесо масштабирует.')
          : t('Interactive topology. Arrow keys pan, Ctrl plus wheel zooms.', 'Интерактивная топология. Стрелки перемещают граф, Ctrl + колесо масштабирует.')}">
          ${model.route && model.edges.length ? `<ul class="hcc-route-links" aria-label="${t('Recorded links', 'Связи в записи')}">${model.edges.map(edge => `<li>${esc(names.get(edge.from))} ${t('to', '→')} ${esc(names.get(edge.to))}</li>`).join('')}</ul>` : ''}
          <div class="hcc-world" data-graph-columns="${tree?.columns || 0}" data-graph-owners="${tree?.owners || 0}" style="width:${dims.width}px;height:${dims.height}px">
            ${mapSvg(model, coords, ctx, dims, connectors, activePairs, boxes)}

            ${model.shown.map((agent, index) => {
              const pos = coords.get(agent.id);
              const task = currentTask(agent, model.tasks);
              const jobs = model.piJobs?.get(agent.id);
              // Executors have a compact fixed box regardless of their activity state.
              const compact = Boolean(tree?.folded?.has(agent.id));
              const description = model.route ? statusLabel(agent.status, t)
                : agent.kind === 'pi-role' ? t('Configured role', 'Роль из конфигурации')
                : departmentRole(agent,ctx);
              const taskObj = taskFor(agent, model.tasks);
              const historyKey = taskHistoryKey(taskObj);
              if (!treeMode) return `<button type="button" class="hcc-node ${index === 0 ? 'is-core' : ''} ${agent.id === model.chosen?.id ? 'is-selected' : ''}" style="left:${pos.x}px;top:${pos.y}px" data-graph-agent="${esc(agent.id)}" aria-pressed="${agent.id === model.chosen?.id}">${avatar(agent, index === 0 ? 72 : 50)}<span class="node-label"><strong>${esc(agent.name)}</strong><small>${esc(description)}</small></span>${task ? `<span class="node-task">${taskChip(task, ctx)}</span>` : ''}</button>`;
              const stateReading = departmentReading(agent,model);
              return `<article class="hcc-dept-node ${isDefaultProfile(agent) ? 'is-lead' : ''} ${agent.id === model.chosen?.id ? 'is-selected' : ''}${compact ? ' is-executor' : ''}" style="left:${pos.x}px;top:${pos.y}px" data-graph-node-id="${esc(agent.id)}" data-graph-node-kind="${esc(agent.kind)}" data-state="${esc(stateReading.state)}">
                <button type="button" class="hcc-dept-person" data-graph-agent="${esc(agent.id)}" aria-pressed="${agent.id === model.chosen?.id}">${avatar(agent,38)}<span class="node-label"><strong title="${esc(agent.name)}">${esc(isDefaultProfile(agent) ? t('Lead','Руководитель') : agent.name)}</strong><small>${esc(description)}</small></span><span class="node-status state-${esc(nodeState(agent))}"></span></button>
                <div class="hcc-dept-state"><i></i><span>${esc(t(...stateReading.label))}</span><time title="${stateReading.sinceCall ? t('Since the call','С момента вызова') : t('Time in current state','Время в текущем состоянии')}">${esc(stateReading.duration == null ? '—' : humanDuration(stateReading.duration,t))}</time></div>
                ${!compact ? `<div class="hcc-dept-progress">${t('Last progress','Продвижение')} <strong>${stateReading.progressAge == null ? t('unknown','неизвестно') : esc(humanDuration(stateReading.progressAge,t)) + t(' ago',' назад')}</strong>${jobs ? `<span title="${t('Open Pi jobs','Открытые Pi-задания')}">Pi · ${ctx.fmt(jobs.open)}</span>` : ''}</div>` : ''}
                ${historyKey ? `<button type="button" class="hcc-dept-task" data-graph-task="${esc(historyKey)}" data-graph-task-title="${esc(taskObj.title || taskObj.id)}" title="${esc(task)}"><small>${esc(taskObj.board || t('Task','Задача'))}${icon('arrow',12)}</small><strong>${esc(taskObj.title || taskObj.id)}</strong></button>` : `<div class="hcc-dept-task is-empty"><small>${t('Current task','Текущая задача')}</small><strong>${esc(task || (agent.kind === 'profile' ? t('No active assignment','Нет активного назначения') : t('No linked task','Задача не привязана')))}</strong></div>`}
              </article>`;
            }).join('')}
            ${graphMessageCards(model, coords, ctx, dims)}
          </div>
          ${model.agents.length ? '' : `<div class="hcc-stage-empty">${icon('graph', 33)}<strong>${ctx.loading ? t('Reading the agent inventory','Получаем список исполнителей') : t('No matching records in this snapshot','В текущем снимке нет подходящих записей')}</strong><span>${ctx.loading ? t('Waiting for the authenticated WebUI proxy.','Ожидаем ответ серверного прокси WebUI.') : t('Check source availability or clear the filters.', 'Проверьте доступность источников или сбросьте фильтры.')}</span></div>`}
          ${model.agents.length > model.shown.length ? `<span class="hcc-stage-note">${model.shown.length} / ${model.agents.length} ${t('shown', 'показано')}</span>` : ''}
          <!-- Fitting writes the stage's own height. The ruler is the element whose width the fit
               actually depends on, so watching it never reacts to a height the fit just wrote. -->
          <div class="hcc-graph-ruler" aria-hidden="true"></div>
          <div class="hcc-stage-tools">${tool('out','minus','Zoom out','Уменьшить')}<output aria-live="off">100%</output>${tool('in','plus','Zoom in','Увеличить')}${tool('fit','fit','Fit topology','Вписать граф')}${tool('full','expand','Fullscreen','Полноэкранный режим')}</div>
        </div>
      </section>
      <div class="hcc-resizer" role="separator" aria-orientation="vertical" aria-label="${t('Resize inspector', 'Изменить ширину панели')}" aria-valuemin="220" aria-valuemax="440" aria-valuenow="${Number(graphView?.sideWidth) || 288}" tabindex="0"></div>
      <aside class="hcc-graph-side">
        <section class="hcc-panel">${heading(t('Agent inspector', 'Карточка агента'), 'activity')}${selectedPanel(model.chosen, model, ctx)}</section>
        <section class="hcc-panel">${heading(model.route ? t('Observed participants', 'Участники маршрута') : t('Agents in scope', 'Агенты в выборке'), 'team', `<span class="hcc-count">${model.agents.length}</span>`)}
          ${model.agents.length ? `<div class="hcc-agent-rows">${model.agents.map(agent => `<button type="button" class="hcc-agent-row" data-graph-agent="${esc(agent.id)}">${avatar(agent, 25)}<span><strong>${esc(treeMode && isDefaultProfile(agent) ? t('Lead','Руководитель') : agent.name)}</strong><small>${esc(treeMode ? departmentRole(agent,ctx) : agent.role || agent.kind || '—')}</small></span>${treeMode ? departmentStatus(agent,model,ctx) : status(agent.status)}</button>`).join('')}</div>` : `<p class="hcc-empty-text">${t('No matching agents.', 'Подходящих агентов нет.')}</p>`}
        </section>
      </aside>
    </div>
    ${model.route ? '' : `<section class="hcc-panel hcc-recent">
      ${heading(t('Recent handoffs', 'Недавние передачи'), 'activity', `<button type="button" class="hcc-quiet-button" data-graph-activity>${t('Open feed', 'Открыть ленту')} ${icon('arrow', 13)}</button>`)}
      ${model.events.length ? `<div class="hcc-event-list">${model.events.slice(0, 3).map((event, i) => `<button type="button" data-graph-event="${i}">
        <span class="hcc-event-icon">${icon(eventIcons[event.kind] || 'activity', 15)}</span>
        <span><strong>${esc(event.title || event.kind)}</strong><small>${esc(rel(event.at))}${event.body ? ` · ${esc(event.body)}` : ''}</small></span>
      </button>`).join('')}</div>` : `<p class="hcc-empty-text">${t('No events from the current sources and filters.', 'В текущих источниках и фильтрах нет событий.')}</p>`}
    </section>`}`;
}

export function bindGraph(ctx) {
  const container = ctx.root.querySelector('.hcc-content');
  const filters = ctx.filters('graph');
  const { esc, t, detail } = ctx;
  container.querySelectorAll('[data-graph-mode]').forEach(button => {
    button.onclick = () => { filters.mode = button.dataset.graphMode; ctx.update(); };
  });
  if (filters.mode === 'history') {
    const history = historyModel(ctx);
    const search = container.querySelector('#hcc-history-search');
    const updateSearch = event => {
      if (event.isComposing) return;
      filters.historyQuery = search.value;
      filters.historyPage = 0;
      ctx.update();
    };
    search.oninput = updateSearch;
    search.oncompositionend = updateSearch;
    container.querySelectorAll('[data-history-page]').forEach(button => {
      button.onclick = () => { filters.historyPage = history.page + Number(button.dataset.historyPage); ctx.update(); };
    });
    container.querySelectorAll('[data-graph-run]').forEach(button => {
      button.onclick = () => {
        const run = history.pageRows[Number(button.dataset.graphRun)];
        const href = ctx.safeHref(run.href);
        detail(run.task || run.name, `<dl><dt>${t('Profile','Профиль')}</dt><dd>${esc(run.profile || '—')}</dd>
          <dt>${t('Session','Сессия')}</dt><dd>${esc(run.session || '—')}</dd><dt>${t('Status','Статус')}</dt><dd>${ctx.status(run.status)}</dd>
          <dt>${t('Last activity','Последнее действие')}</dt><dd>${esc(ctx.rel(run.updatedAt))}</dd></dl>
          ${href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${t('Open native session','Открыть сессию')}</a>` : ''}`);
      };
    });
    return;
  }
  const model = graphModel(ctx);
  const f = model.route ? ((filters.routeViews ||= {})[filters.mode] ||= {}) : filters;
  container.querySelectorAll('[data-graph-kind]').forEach(button => {
    button.onclick = () => { f.kind = f.kind === button.dataset.graphKind ? '' : button.dataset.graphKind; delete f.zoom; ctx.update(); };
  });
  const issues = container.querySelector('[data-graph-issues]');
  if (issues) issues.onclick = () => {
    // The roster now lives on this same page under the graph, so the counter has to move the
    // reader there instead of switching tabs and leaving the click without feedback.
    ctx.filters('team').teamScope = 'issues';
    ctx.navigate('team');
    requestAnimationFrame(() => container.ownerDocument.querySelector('.hv-team')
      ?.scrollIntoView({behavior: 'smooth', block: 'start'}));
  };
  const historyToggle = container.querySelector('[data-graph-history-toggle]');
  if (historyToggle) historyToggle.onclick = () => { f.showHistory = !f.showHistory; delete f.zoom; ctx.update(); };
  const stage = container.querySelector('.hcc-graph-stage');
  const graphCard = container.querySelector('.hcc-graph-card');
  const layout = container.querySelector('.hcc-graph-layout');
  const separator = container.querySelector('.hcc-resizer');
  const world = stage.querySelector('.hcc-world');
  let zoom = f.zoom || 1;
  let x = f.x || 0;
  let y = f.y || 0;
  let drag;
  let resize;
  const pointers = new Map();
  let pinch;

  function remember() { Object.assign(f, { zoom, x, y }); }
  // A bounded stage hides a tall tree. With a live roster of forty-odd agents the old fit hit
  // its legibility floor and then clipped everything under it: the reader saw a handful of
  // cards with no sign that the rest of the team existed. Page length is now the resource the
  // graph spends on legibility - the card grows to hold the world it draws, and only when even
  // the longest allowed card cannot hold it at a readable size does it shrink to fit instead.
  // Nothing disappears behind the stage edge without the reader zooming in on purpose.
  function worldSize() {
    const svg = world.querySelector('.hcc-world-svg');
    return {width: Number(svg?.getAttribute('width')) || WIDTH,
      height: Number(svg?.getAttribute('height')) || HEIGHT};
  }
  function paint() {
    const {height} = worldSize();
    world.style.transform = `translate(${x}px, ${y}px) scale(${zoom})`;
    stage.style.setProperty('--graph-h',
      `${Math.round(Math.min(model.hierarchy ? Infinity : STAGE.max, Math.max(STAGE.min, height * zoom + STAGE.pad)))}px`);
    stage.querySelector('output').textContent = `${Math.round(zoom * 100)}%`;
  }
  // The stage is a card in a scrolling document, so the graph spends page length on legibility:
  // the card grows to hold the world it draws, bounded by the longest card a reader should have
  // to scroll past. Width is the axis nobody can scroll to reach, so a world wider than the stage
  // is the one case that must shrink, and the scale that keeps both axes inside is never pushed
  // back up again — a bigger zoom than the stage can hold is a graph with cards behind its edge.
  let fitted = '';
  function fit() {
    const {width, height} = worldSize();
    // Fitting writes the height of the very element the observer below watches, so refitting an
    // unchanged world would rearm the observer for nothing and the browser would report a
    // ResizeObserver loop for the frame. The Fit button clears this first.
    const key = `${stage.clientWidth}\u0000${width}\u0000${height}`;
    if (key === fitted) return;
    fitted = key;
    const room = model.hierarchy ? Infinity : (STAGE.max - STAGE.pad) / height;      // scale a longest-possible card holds
    const want = Math.min(stage.clientWidth / width, 1); // natural size, never wider than the stage
    // The layout asks how wide a stage it is planning for, and this is the only place that knows.
    // The first paint plans for an assumed width and every repaint after it plans for the real one.
    stageWidth = stage.clientWidth || stageWidth;
    // The floor is a deliberate trade: below a fifth of natural size the map is unreadable anyway,
    // so a stage narrower than the world at that scale keeps the tree legible and lets the reader
    // pan to the part they want instead of shrinking the whole picture into a smear.
    zoom = Math.max(.2, Math.min(1.5, Math.min(want, room)));
    x = Math.max((stage.clientWidth - width * zoom) / 2, 12);
    y = 12;
    paint();
  }
  function zoomAt(scale, cx, cy) {
    const next = Math.max(.2, Math.min(3, scale));
    x = cx - (cx - x) * next / zoom;
    y = cy - (cy - y) * next / zoom;
    zoom = next;
    remember();
    paint();
  }
  if (f.zoom) paint(); else fit();
  const stopResize = observeGraphResize(stage, {
    columns: Number(world.dataset.graphColumns) || 0,
    owners: Number(world.dataset.graphOwners) || 0,
    // Keep selection, explicit zoom and pan in their existing filter state. The
    // persistent fullscreen shell also survives this ordinary content update.
    onReflow: () => ctx.update(),
    onFit: () => { if (!f.zoom) { fitted = ''; fit(); } },
  });
  for (const packet of stage.querySelectorAll('[data-packet-index]')) animatedEvents.add(model.events[Number(packet.dataset.packetIndex)].id);
  for (const edge of model.edges) if (recentTransfer(edge)) animatedEvents.add(`edge:${edge.from}:${edge.to}:${edgeClass(model,edge)}:${edge.at}`);
  if (animatedEvents.size > 1500) {
    for (const eventId of [...animatedEvents].slice(0, 500)) animatedEvents.delete(eventId);
  }

  container.querySelectorAll('[data-graph-filter]').forEach(select => {
    select.onchange = () => {
      f[select.dataset.graphFilter] = select.value;
      delete f.selected; delete f.x; delete f.y;
      delete f.zoom;
      ctx.update();
    };
  });
  container.querySelectorAll('[data-graph-focus]').forEach(button => {
    button.onclick = () => {
      f.selected = button.dataset.graphFocus;
      ctx.update();
      const target = [...ctx.root.querySelectorAll('[data-graph-node-id]')].find(node => node.dataset.graphNodeId === f.selected);
      target?.scrollIntoView({behavior: 'smooth',block: 'center',inline: 'nearest'});
      target?.querySelector('[data-graph-agent]')?.focus({preventScroll:true});
    };
  });
  container.querySelectorAll('[data-graph-agent]').forEach(button => {
    button.onclick = () => {
      f.selected = button.dataset.graphAgent;
      ctx.update();
      const updated = [...ctx.root.querySelectorAll('[data-graph-agent]')].find(node => node.dataset.graphAgent === f.selected);
      updated?.focus({ preventScroll: true });
      if (model.hierarchy) {
        const agent = model.agents.find(item => item.id === f.selected);
        if (agent) {
          const dialog = detail(agent.name, selectedPanel(agent,model,ctx));
          if (agent.kind === 'profile') ctx.enrichEmployee?.(dialog,agent);
          dialog?.querySelector('[data-graph-detail]')?.remove();
          dialog?.querySelectorAll('[data-graph-task]').forEach(taskButton => {
            taskButton.onclick = () => {
              const key = taskButton.dataset.graphTask;
              const split = key.lastIndexOf(':');
              ctx.openTask(key.slice(0,split),key.slice(split + 1),taskFor(agent,model.tasks));
            };
          });
        }
      }
    };
  });
  const inspect = container.querySelector('[data-graph-detail]');
  if (inspect && model.chosen) inspect.onclick = () => {
    const agent = model.chosen;
    const href = ctx.safeHref(agent.href);
    const related = model.events.filter(event => event.from === agent.id || event.to === agent.id).slice(0, 8);
    detail(agent.name, `
      <dl><dt>${t('Role', 'Роль')}</dt><dd>${esc(departmentRole(agent,ctx))}</dd>
      <dt>${t('Profile', 'Профиль')}</dt><dd>${esc(agent.profile || '—')}</dd>
      <dt>${t('Model', 'Модель')}</dt><dd>${esc(agent.model || '—')}</dd>
      <dt>${model.route ? t('Recorded status', 'Статус в записи') : t('Status', 'Статус')}</dt><dd>${ctx.status(agent.status)}</dd>
      ${model.route ? `<dt>${t('Recorded at', 'Время записи')}</dt><dd>${graphTime(agent.updatedAt || agent.startedAt, ctx) || '—'}</dd>` : ''}
      <dt>${t('Session', 'Сессия')}</dt><dd>${esc(agent.session || '—')}</dd></dl>
      ${agent.detail ? `<p>${esc(agent.detail)}</p>` : ''}
      ${href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${t('Open native session', 'Открыть сессию')}</a>` : ''}
      ${model.route ? '' : `<h3>${t('Recent activity', 'Недавняя активность')}</h3>
      ${related.length ? related.map(event => `<div class="hcc-source-row"><strong>${esc(event.title || event.kind)}</strong><small>${esc(ctx.rel(event.at))}</small></div>`).join('') : `<p class="hcc-muted">${t('No recent events.', 'Недавних событий нет.')}</p>`}`}`);
  };
  const activity = container.querySelector('[data-graph-activity]');
  if (activity) activity.onclick = () => ctx.navigate('communications');
  container.querySelectorAll('[data-graph-task]').forEach(button => {
    button.onclick = () => {
      const key = button.dataset.graphTask;
      const separator = key.lastIndexOf(':');
      const task = model.tasks.find(item => taskHistoryKey(item) === key);
      ctx.openTask(key.slice(0,separator),key.slice(separator + 1),task);
    };
  });
  container.querySelectorAll('[data-graph-event]').forEach(button => {
    button.onclick = () => {
      const event = model.events[Number(button.dataset.graphEvent)];
      detail(event.title || event.kind, `<dl><dt>${t('From', 'От')}</dt><dd>${esc(model.agents.find(agent => agent.id === event.from)?.name || event.from || '—')}</dd><dt>${t('To', 'Кому')}</dt><dd>${esc(model.agents.find(agent => agent.id === event.to)?.name || event.to || '—')}</dd><dt>${t('Time', 'Время')}</dt><dd>${graphTime(event.at, ctx) || '—'}</dd></dl>${event.body || event.detail ? `<p class="hcc-message-body">${esc(event.body || event.detail)}</p>` : ''}`);
    };
  });
  stage.querySelectorAll('[data-graph-action]').forEach(button => {
    button.onclick = async () => {
      switch (button.dataset.graphAction) {
        case 'fit': delete f.zoom; fitted = ''; fit(); break;
        case 'in': zoomAt(zoom * 1.22, stage.clientWidth / 2, stage.clientHeight / 2); break;
        case 'out': zoomAt(zoom / 1.22, stage.clientWidth / 2, stage.clientHeight / 2); break;
        case 'full':
          try {
            if (document.fullscreenElement) await document.exitFullscreen();
            else await (ctx.root.querySelector('.hcc-main') || graphCard).requestFullscreen();
          } catch {
            detail(t('Fullscreen', 'Полноэкранный режим'), `<p>${t('Fullscreen is unavailable in this browser context.', 'Полноэкранный режим недоступен в этом контексте браузера.')}</p>`);
          }
          delete f.zoom;
          requestAnimationFrame(fit);
          break;
      }
    };
  });
  stage.onwheel = event => {
    // The card can be a pageful of graph tall, so an unmodified wheel belongs to the page and
    // only the deliberate gesture (Ctrl/Cmd, or a pinch) scales the topology.
    if ((!event.ctrlKey && !event.metaKey) || event.target.closest('.hcc-stage-tools')) return;
    event.preventDefault();
    const box = stage.getBoundingClientRect();
    zoomAt(zoom * Math.exp(-event.deltaY * .0019), event.clientX - box.left, event.clientY - box.top);
  };
  stage.onkeydown = event => {
    const directions = { ArrowLeft: [28, 0], ArrowRight: [-28, 0], ArrowUp: [0, 28], ArrowDown: [0, -28] };
    if (event.target !== stage || !Object.hasOwn(directions, event.key)) return;
    event.preventDefault();
    const [dx, dy] = directions[event.key];
    x += dx;
    y += dy;
    remember();
    paint();
  };
  stage.onpointerdown = event => {
    if (event.button !== 0 || event.target.closest('button,.hcc-stage-tools')) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    stage.setPointerCapture(event.pointerId);
    stage.classList.add('is-panning');
    if (pointers.size === 1) drag = { px: event.clientX, py: event.clientY, x, y };
  };
  stage.onpointermove = event => {
    if (!pointers.has(event.pointerId)) return;
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.size >= 2) {
      const [a, b] = pointers.values();
      const distance = Math.hypot(a.x - b.x, a.y - b.y);
      const box = stage.getBoundingClientRect();
      if (pinch && distance) zoomAt(zoom * distance / pinch, (a.x + b.x) / 2 - box.left, (a.y + b.y) / 2 - box.top);
      pinch = distance;
    } else if (drag) {
      x = drag.x + event.clientX - drag.px;
      y = drag.y + event.clientY - drag.py;
      remember();
      paint();
    }
  };
  stage.onpointerup = stage.onpointercancel = event => {
    pointers.delete(event.pointerId);
    pinch = null;
    const remaining = pointers.values().next().value;
    drag = remaining ? { px: remaining.x, py: remaining.y, x, y } : null;
    if (!remaining) stage.classList.remove('is-panning');
  };

  function resizeTo(width) {
    f.sideWidth = Math.max(220, Math.min(440, width));
    layout.style.setProperty('--side-width', `${f.sideWidth}px`);
    separator.setAttribute('aria-valuenow', f.sideWidth);
  }
  separator.onpointerdown = event => {
    resize = { x: event.clientX, width: f.sideWidth || 288 };
    separator.setPointerCapture(event.pointerId);
  };
  separator.onpointermove = event => { if (resize) resizeTo(resize.width + resize.x - event.clientX); };
  separator.onpointerup = separator.onpointercancel = () => { resize = null; };
  separator.onkeydown = event => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    resizeTo((f.sideWidth || 288) + (event.key === 'ArrowLeft' ? 20 : -20));
  };
  return stopResize;
}
