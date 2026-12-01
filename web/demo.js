const HOUR = 3600000;
const bootTime = Date.now();
const names = ['Hermes Core', 'Atlas', 'Nova', 'Sable', 'Relay', 'Kite'];
const ids = ['core', 'atlas', 'nova', 'sable', 'relay', 'kite'];
const roles = ['Coordinator', 'Research profile', 'Engineering profile', 'Review subagent', 'Pi executor', 'Build subagent'];
const kinds = ['profile', 'profile', 'profile', 'subagent', 'pi', 'subagent'];
const models = ['Qwen Flash-Next', 'Qwen Flash-Next', 'Qwen Coder', 'Qwen Coder', 'Qwen Flash-Next', 'Qwen Coder'];
const colors = ['blue', 'violet', 'green', 'violet', 'amber', 'blue'];
const statuses = ['working', 'generating', 'tool', 'stalled', 'working', 'done'];
const projects = ['Observatory', 'Observatory', 'Home Lab', 'Observatory', 'Home Lab', 'Home Lab'];
const taskNames = [
  'Review overnight diagnostics', 'Index model telemetry', 'Validate inference adapter',
  'Inspect reliability report', 'Collect GPU baseline', 'Build integration bundle',
  'Verify sample dashboards', 'Publish test evidence', 'Document service checks',
  'Prepare fallback config', 'Audit event attribution', 'Summarize usage by model',
];
const handoffs = [
  ['core', 'atlas', 'delegation', 'Telemetry index assigned', 'Read the latest sample generation metrics and produce a local index.'],
  ['nova', 'kite', 'message', 'Build artifacts ready', 'Integration fixtures passed the local packaging step.'],
  ['relay', 'nova', 'result', 'GPU baseline returned', 'Four devices sampled with memory, utilization, temperature and power.'],
  ['atlas', 'core', 'message', 'Initial diagnostics delivered', 'The local sample contains short and long context inference measurements.'],
  ['nova', 'relay', 'delegation', 'Baseline collection delegated', 'Collect a snapshot of the synthetic lab fleet.'],
  ['sable', null, 'approval', 'Reliability review requested', 'Review evidence is ready for approval.'],
  ['kite', null, 'tool', 'Integration fixture built', 'The fixture builder completed with exit code zero.'],
  ['core', 'sable', 'delegation', 'Review assigned', 'Check retry reporting and source availability copy.'],
];

const squadRoster = ['default', 'worker_atlas', 'worker_nova', 'worker_sable', 'worker_kite', 'worker_forge',
  'worker_ledger', 'worker_ranger', 'worker_beacon', 'worker_drift', 'worker_ember', 'worker_quartz', 'worker_shard', 'worker_pilot'];
const squadStates = {
  worker_atlas: 'working', worker_nova: 'waiting_pi', worker_sable: 'stalled', worker_kite: 'working',
  worker_forge: 'idle', worker_ledger: 'waiting_pi', worker_ranger: 'blocked', worker_beacon: 'working',
  worker_drift: 'idle', worker_ember: 'unknown', worker_quartz: 'idle', worker_shard: 'waiting_pi', worker_pilot: 'idle',
};
const squadRoles = {
  worker_atlas: 'Telemetry worker', worker_nova: 'Inference adapter', worker_sable: 'Reliability review',
  worker_kite: 'Packaging worker', worker_forge: 'Benchmark worker', worker_ledger: 'Usage reporting',
  worker_ranger: 'Dependency audit', worker_beacon: 'Dashboard QA', worker_drift: 'Config drafts',
  worker_ember: 'Unresponsive worker', worker_quartz: 'Night sweep', worker_shard: 'Evidence archivist', worker_pilot: 'Smoke runner',
};

// Synthetic Team-tab fixtures: roster, edges, pi jobs and stall witnesses that
// stay consistent with the tasks above (same boards, ids and assignees).
function squadFixture(now) {
  const jobs = [
    {job_id: 'pj-4101', profile: 'worker_nova', board: 'observatory', task: 'OBS-112', status: 'running', open: true,
      pi_thinking: 'diffing adapter output', created_at: now - 322000, started_at: now - 296000, updated_at: now - 8000,
      durations: {queue: 2.4, wait: 6.1, run: 41.7}, wake_routed: 'worker_nova', wake_delivered: false, delivery_attempted: true,
      watchdog: {state: 'watching', since_ts: now - 296000}, artifacts: []},
    {job_id: 'pj-4102', profile: 'worker_ledger', board: 'observatory', task: 'OBS-117', status: 'running', open: true,
      pi_thinking: 'stalled after a retry', created_at: now - 512000, started_at: now - 486000, updated_at: now - 320000,
      durations: {queue: 3.1, wait: 9.4, run: 472.6}, wake_routed: null, wake_delivered: false, delivery_attempted: false,
      watchdog: {state: 'suspected_stall', since_ts: now - 320000}, artifacts: ['/var/lib/hermes/demo/usage-draft.md']},
    {job_id: 'pj-4103', profile: 'worker_kite', board: 'home-lab', task: 'OBS-115', status: 'queued', open: true,
      pi_thinking: null, created_at: now - 54000, started_at: null, updated_at: now - 54000,
      durations: {queue: 51.8, wait: null, run: null}, wake_routed: null, wake_delivered: false, delivery_attempted: false,
      watchdog: null, artifacts: []},
    {job_id: 'pj-4104', profile: 'worker_shard', board: 'observatory', task: 'OBS-118', status: 'running', open: true,
      pi_thinking: 'indexing evidence bundle', created_at: now - 190000, started_at: now - 168000, updated_at: now - 12000,
      durations: {queue: 1.8, wait: 4.2, run: 156.4}, wake_routed: 'worker_shard', wake_delivered: false, delivery_attempted: true,
      watchdog: {state: 'watching', since_ts: now - 168000}, artifacts: []},
    {job_id: 'pj-4099', profile: 'worker_atlas', board: 'observatory', task: 'OBS-111', status: 'done', open: false,
      pi_thinking: null, created_at: now - 2420000, started_at: now - 2402000, updated_at: now - 2236000,
      durations: {queue: 2.2, wait: 5.6, run: 163.8}, wake_routed: 'worker_atlas', wake_delivered: true, delivery_attempted: true,
      watchdog: null, artifacts: ['/var/lib/hermes/demo/index.json']},
  ];
  const edges = [{from: 'default', to: 'worker_atlas', type: 'handoff'}];
  for (const job of jobs) {
    edges.push({from: 'default', to: job.profile, type: 'delegate'});
    edges.push({from: job.profile, to: `pi_job:${job.job_id}`, type: 'pi_job'});
    if (job.task) edges.push({from: job.profile, to: `card:${job.task}`, type: 'pi_job'});
  }
  edges.push({from: 'worker_atlas', to: 'worker_beacon', type: 'dm'});
  edges.push({from: 'worker_beacon', to: 'card:OBS-116', type: 'delegate'});
  const stalls = [
    {kind: 'pi_job', id: 'pj-4102', profile: 'worker_ledger', since_ts: now - 320000, reason: 'The job has been running over the 300s threshold without a wake delivery.'},
    {kind: 'card', id: 'OBS-114', profile: 'worker_sable', since_ts: now - 290000, reason: 'The card stayed in running without a task event.'},
  ];
  return {employees: squadRoster, edges, pi_jobs: jobs, stalls};
}

function squadAgents(now) {
  return squadRoster.filter(name => name !== 'default').map((name, index) => ({
    id: `squad-${name}`, name, kind: 'profile', profile: name, role: squadRoles[name], state: squadStates[name],
    reasoning: squadStates[name] === 'stalled' ? 'Waiting on evidence that never arrived.'
      : squadStates[name] === 'blocked' ? 'The native dependency has not been released.' : null,
    tokens: {in: 12400 + index * 2110, out: 3100 + index * 640, total: 15500 + index * 2750, updated_ts: now - (7 + index * 9) * 1000},
    active: true, project: index % 3 ? 'Observatory' : 'Home Lab', team: 'Platform',
    startedAt: now - (400 + index * 130) * 1000, updatedAt: now - (6 + index * 11) * 1000,
  }));
}

function demoGpu(index, now) {
  const history = Array.from({ length: 42 }, (_, step) => {
    const angle = (step + index * 3) / 3.2;
    const utilization = Math.round(48 + Math.sin(angle) * 20 + Math.cos(angle * .43) * 11 + index * 4);
    return { at: now - (41 - step) * 45000, utilization,
      memoryUsed: 5500 + utilization * 162 + index * 310,
      temperature: 39 + Math.round(utilization * .39), power: 49 + Math.round(utilization * 2.3) };
  });
  return { id: String(index), name: 'NVIDIA GeForce RTX 3090', memoryTotal: 24576, ...history.at(-1), history };
}

export function demoData() {
  const now = Date.now();
  const tick = Math.floor((now - bootTime) / 12000);
  const squad = squadFixture(now);
  const agents = [...ids.map((id, i) => ({
    id, name: names[i], kind: kinds[i], role: roles[i], model: models[i], color: colors[i], profile: i < 3 ? names[i] : names[i === 3 ? 0 : 2],
    status: statuses[i], task: taskNames[i], project: projects[i], team: i < 4 ? 'Platform' : 'Operations',
    active: i !== 5, lastAction: ['Routed a review', 'Indexing telemetry', 'Read adapter diagnostics', 'Awaiting a tool result', 'Baseline collection started', 'Returned build report'][i],
    issue: i === 3 ? {reason: 'The test worker has been waiting on a tool response.', at: now - 29000, lastActivityAt: now - 18000} : null,
    session: `DEMO-${211 + i}`, startedAt: bootTime - (93 + i * 69) * 1000, updatedAt: now - (5 + i * 8) * 1000,
  })), ...squadAgents(now)];
  const events = Array.from({ length: 20 }, (_, index) => {
    const [from, to, kind, title, detail] = handoffs[(index + tick) % handoffs.length];
    const agent = agents.find(item => item.id === from);
    return { from, to, kind, title, detail, id: `demo-event-${tick - index}`, thread: index % 3 ? 'demo-telemetry' : 'demo-build',
      channel: kind === 'tool' ? 'technical' : 'communication', body: kind === 'tool' ? null : detail,
      at: bootTime + (tick - index) * 12000, project: agent.project, team: agent.team, session: agent.session };
  });
  const priority = ['running', 'running', 'running', 'review', 'running', 'done', 'todo', 'blocked', 'ready', 'scheduled', 'triage', 'done'];
  const tasks = taskNames.map((title, i) => ({
    id: `OBS-${110 + i}`, title, status: priority[i], assignee: i < 8 ? ids[i % ids.length] : null,
    project: projects[i % projects.length], team: i % 3 ? 'Platform' : 'Operations',
    board: projects[i % projects.length] === 'Observatory' ? 'observatory' : 'home-lab',
    description: 'Synthetic work item for the Command Center walkthrough.',
    dependsOn: i === 7 ? ['OBS-113', 'OBS-115'] : i === 10 ? ['OBS-112'] : [],
    updatedAt: bootTime - i * 710000, attempts: i === 5 ? [{ status: 'done', at: bootTime - 2300000 }] : [],
    session: i < 6 ? agents[i].session : null,
  }));
  const usage = Array.from({ length: 126 }, (_, i) => {
    const agent = agents[i % agents.length];
    const curve = 1.12 + Math.sin(i * .57) * .43 + Math.cos(i * .18) * .31;
    return { at: now - (i * 1.37 + .02) * HOUR, agent: agent.id, project: agent.project, model: agent.model,
      task: tasks[i % tasks.length].id, session: agent.session,
      input: Math.round(curve * 17500 + (i % 9) * 823), output: Math.round(curve * 2700 + i % 8 * 117),
      cached: i % 5 === 0 ? null : Math.round(curve * 3600), reasoning: i % 4 === 0 ? null : Math.round(curve * 670),
      requests: 4 + i % 12, ttftMs: Math.round(245 * curve + i % 6 * 15), tokensPerSecond: 43 + (i * 11 % 29),
      durationMs: 42000 + (i * 13 % 47) * 1000, contextTokens: 6000 + (i * 1031 % 19000),
      errors: Number(i % 17 === 2), retries: Number(i % 17 === 3), orchestration: i % 2 ? Math.round(curve * 570) : null };
  });
  // The board conversation: comments and wake-ups read off the Kanban boards. These
  // carry their own ids and never overlap the session stream, so the message feed has
  // to be the union of the two collections rather than either one alone.
  const communications = [
    {id: 'kanban-c-1', channel: 'communication', kind: 'message', at: now - 6 * 60000, from: 'atlas', to: 'core',
      body: 'Telemetry bind is ready for review; the sample set covers both boards.',
      thread: 'OBS-110', task: 'OBS-110', board: 'observatory', profile: 'Atlas'},
    {id: 'kanban-c-2', channel: 'communication', kind: 'wake', at: now - 9 * 60000, from: 'pi', to: 'atlas',
      body: 'Wake-up: a reviewer left a comment on the card.',
      thread: 'OBS-110', task: 'OBS-110', board: 'observatory', profile: 'Atlas'},
    {id: 'kanban-c-3', channel: 'communication', kind: 'feedback', at: now - 12 * 60000, from: 'sable', to: 'core',
      body: 'Evidence is missing for the second handoff; sending the card back.',
      thread: 'OBS-117', task: 'OBS-117', board: 'observatory', profile: 'Sable'},
    {id: 'kanban-c-4', channel: 'communication', kind: 'message', at: bootTime - 40 * HOUR, from: 'relay', to: 'kite',
      body: 'Baseline collection finished; the report is archived under the run id.',
      thread: 'OBS-112', task: 'OBS-112', board: 'home-lab', profile: 'Relay'},
  ];
  return {
    agents: agents.filter(agent => agent.active), runs: [agents.at(-1)], issues: agents.filter(agent => agent.issue), events, communications, tasks, usage,
    links: [
      { from: 'core', to: 'atlas', kind: 'delegation' }, { from: 'core', to: 'nova', kind: 'observed' },
      { from: 'core', to: 'sable', kind: 'delegation' }, { from: 'nova', to: 'relay', kind: 'delegation' },
      { from: 'relay', to: 'sable', kind: 'delegation' },
    ],
    gpus: Array.from({ length: 4 }, (_, i) => demoGpu(i, now)),
    employees: squad.employees, edges: squad.edges, pi_jobs: squad.pi_jobs, stalls: squad.stalls,
    services: [
      { id: 'webui', name: 'Hermes WebUI', status: 'online', detail: 'Synthetic service status' },
      { id: 'hermes', name: 'Hermes Gateway', status: 'online', detail: 'Synthetic service status' },
      { id: 'pi', name: 'Pi Bridge', status: 'online', detail: 'Synthetic service status' },
      { id: 'kanban', name: 'Hermes Kanban', status: 'online', detail: 'Synthetic service status' },
      { id: 'vllm', name: 'vLLM', status: 'online', detail: 'Synthetic service status' },
    ],
    metrics: { running: 4, waiting: 1, kvCache: 39.2, throughput: 148.6, ttftMs: 284.7 },
    sources: [{ id: 'demo', label: 'DEMO', status: 'available', detail: 'Synthetic data for the interface preview.', detailRu: 'Синтетические данные для просмотра интерфейса.' }],
  };
}

const hoursByRange = {'1h': 1, '24h': 24, '7d': 168, '30d': 720};

export function demoHistory(range) {
  const {gpus} = demoData();
  const end = Date.now();
  const duration = (hoursByRange[range] || 24) * HOUR;
  const points = Array.from({length: 48}, (_, i) => {
    const progress = i / 47;
    const signal = .8 + .32 * Math.sin(i * .62) + .13 * Math.cos(i * .27);
    return {at: end - duration * (1 - progress), signal};
  });
  const data = {
    range, startedAt: points[0].at, lastAt: end, baselineAt: points[0].at,
    baseline: {input: 1980000, output: 247000, cached: 440000, reasoning: 51800, requests: 412},
    coverage: {retentionDays: 31, sampleSeconds: 60, bucketSeconds: Math.round(duration / 47000), counterResets: 0, scopeChanges: 0, limitedObservations: 0},
    usage: points.map(({at, signal}, i) => ({
      at, input: Math.round(signal * 17500), output: Math.round(signal * 2400),
      cached: Math.round(signal * 6100), reasoning: Math.round(Math.max(0, signal - .22) * 550), requests: 4 + i % 6,
    })),
    engine: points.map(({at, signal}, i) => ({
      at, throughput: 153 * signal, ttftMs: 208 + 145 * (1.4 - signal),
      kvCache: 36 + 11 * signal, running: 1 + i % 6, waiting: i % 5 === 0 ? 2 : i % 2,
    })),
    gpus: Object.fromEntries(gpus.map((gpu, index) => [gpu.id, points.map(({at}, i) => {
      const s = .63 + .2 * Math.sin(i * .42 + index) + .11 * Math.cos(i * .19 + index * 2);
      return {at, utilization: Math.round(s * 100), memoryUsed: Math.round(8900 + s * 6500 + index * 750),
        temperature: 38 + Math.round(s * 30) + index, power: 66 + Math.round(s * 164) + index * 13};
    })])),
  };
  return data;
}

export function demoTaskDetail(id) {
  const tasks = demoData().tasks;
  const task = tasks.find(item => item.id === id);
  if (!task) throw new Error('No fixture matches this task.');
  return {...task, criteria: 'Record the measurement source and link each reproducible verification step.',
    description: 'Validate the synthetic observatory data through the native workflow.\n\nVerify that counters preserve their scope across a retry, then attach the input and output token measurements.',
    comments: [{id:'demo-comment',author:'Nova',body:'The metrics shape has been reviewed. Use the new snapshot for the retry.',at:task.updatedAt}],
    events: [{id:'demo-update',kind:'updated',summary:'Synthetic task evidence updated',at:task.updatedAt}],
    dependsOn: task.dependsOn.map(id => tasks.find(other => other.id === id)).filter(Boolean),
    dependents: tasks.filter(other => other.dependsOn.includes(id)),
    blockedReason: task.status === 'blocked' ? 'Waiting on a native dependency to finish.' : null,
    result: task.status === 'done' ? 'The demo fixture records the completed baseline review.' : null,
    limits: [], links: []};
}
