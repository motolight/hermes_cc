const list = (value) => Array.isArray(value) ? value : [];
const valueOf = (value) => typeof value === 'number' && Number.isFinite(value) ? value : null;
const timestamp = (value) => value == null || value === '' ? NaN : new Date(value).getTime();
const latest = (rows, key) => [...rows].sort((a, b) => (timestamp(b[key]) || 0) - (timestamp(a[key]) || 0));
const states = {
  running: ['Running', 'Работает'], active: ['Active', 'Активен'], busy: ['Busy', 'Занят'],
  waiting: ['Waiting', 'Ожидает'], queued: ['Queued', 'В очереди'], pending: ['Pending', 'Ожидает'],
  blocked: ['Blocked', 'Заблокировано'], failed: ['Failed', 'Ошибка'], error: ['Error', 'Ошибка'],
  done: ['Done', 'Готово'], completed: ['Completed', 'Завершено'], succeeded: ['Succeeded', 'Успешно'],
  idle: ['Idle', 'Свободен'], offline: ['Offline', 'Не в сети'], unavailable: ['Unavailable', 'Недоступно'],
  ready: ['Ready', 'Готов'], online: ['Online', 'В сети'], ok: ['Available', 'Доступно'],
  connected: ['Connected', 'Подключено'], unknown: ['Unknown', 'Неизвестно'],
  configured: ['Configured', 'Настроена'], observed: ['Observed', 'Наблюдалось'],
  todo: ['To do', 'К выполнению'], backlog: ['Backlog', 'Бэклог'], in_progress: ['In progress', 'В работе'],
  cancelled: ['Cancelled', 'Отменено'], canceled: ['Canceled', 'Отменено'],
  working: ['Working', 'В работе'], generating: ['Generating', 'Генерация'], tool: ['Using tool', 'Использует инструмент'],
  stalled: ['Possibly stalled', 'Возможное зависание'], ended: ['Ended', 'Завершено'], paused: ['Paused', 'Приостановлено'],
  interrupted: ['Interrupted', 'Прервано'], review: ['In review', 'На проверке'], complete: ['Completed', 'Завершено'],
  triage: ['Triage', 'На разборе'], scheduled: ['Scheduled', 'Запланировано'], archived: ['Archived', 'В архиве'],
};
const kinds = {
  message: ['Message', 'Сообщение'], delegation: ['Delegation', 'Делегирование'], delegate: ['Delegation', 'Делегирование'],
  handoff: ['Handoff', 'Передача задачи'], status: ['Status change', 'Изменение статуса'], task: ['Task', 'Задача'],
  event: ['Event', 'Событие'], start: ['Started', 'Запуск'], finish: ['Finished', 'Завершение'], result: ['Result', 'Результат'],
  error: ['Error', 'Ошибка'], context: ['Context', 'Контекст'], artifact: ['Artifact', 'Артефакт'],
  log: ['Log entry', 'Запись журнала'], stream: ['Session event', 'Событие сессии'], agent: ['Agent', 'Агент'],
  main: ['Coordinator', 'Координатор'], coordinator: ['Coordinator', 'Координатор'],
  worker: ['Worker', 'Исполнитель'], subagent: ['Subagent', 'Субагент'],
  profile: ['Profile', 'Профиль'], session: ['Session', 'Сессия'], execution: ['Execution', 'Выполнение'],
  executor: ['Executor', 'Исполнитель'], pi: ['Pi Bridge', 'Pi Bridge'], feedback: ['Feedback', 'Обратная связь'],
  wake: ['Wake-up', 'Пробуждение'],
  pi_runtime: ['Pi runtime', 'Среда Pi'], pi_role: ['Open Agents role', 'Роль Open Agents'],
  tool: ['Tool event', 'Событие инструмента'], tool_call: ['Tool call', 'Вызов инструмента'],
  tool_result: ['Tool result', 'Результат инструмента'],
  approval: ['Approval', 'Согласование'],
  comment: ['Comment', 'Комментарий'], created: ['Task created', 'Задача создана'],
  claimed: ['Assignment', 'Назначение'], promoted: ['Status change', 'Изменение статуса'],
  bound: ['Worker attached', 'Воркер подключён'], job: ['Pi job', 'Задание Pi'],
  rework: ['Returned for rework', 'Возврат на доработку'],
};

function label(ctx, value, dictionary = states) {
  const key = String(value || '').toLowerCase().replace(/[ -]/g, '_');
  return Object.hasOwn(dictionary, key) ? ctx.t(...dictionary[key]) : (value || ctx.t('Unknown', 'Неизвестно'));
}

function num(ctx, value, unit = '', digits = 0) {
  if (valueOf(value) === null) return '—';
  const options = {maximumFractionDigits: digits};
  const formatted = ctx.fmt ? ctx.fmt(value, options) : new Intl.NumberFormat(ctx.t('en-US', 'ru-RU'), options).format(value);
  return `${formatted}${unit ? ` ${unit}` : ''}`;
}

function shortDate(ctx, value, withDate = false) {
  if (!Number.isFinite(timestamp(value))) return '—';
  const options = {hour: '2-digit', minute: '2-digit'};
  if (withDate) Object.assign(options, {month: 'short', day: 'numeric'});
  return new Intl.DateTimeFormat(ctx.t('en-US', 'ru-RU'), options).format(new Date(value));
}

function dateLabel(ctx, value) {
  return Number.isFinite(timestamp(value))
    ? new Intl.DateTimeFormat(ctx.t('en-US', 'ru-RU'), {weekday: 'long', month: 'long', day: 'numeric'}).format(new Date(value))
    : ctx.t('Time unavailable', 'Время неизвестно');
}

function display(ctx, value) {
  return value == null || value === '' ? '—' : ctx.esc(String(value));
}

function safeLink(value) {
  if (typeof value !== 'string') return '';
  const href = value.trim();
  if (/[\u0000-\u001f\u007f\\]/.test(href)) return '';
  try {
    if (/^\/(?![/\\])/.test(href)) {
      const local = 'https://local.invalid';
      const parsed = new URL(href, local);
      return parsed.origin === local && !parsed.username && !parsed.password ? href : '';
    }
    const parsed = new URL(href);
    return ['http:', 'https:'].includes(parsed.protocol) && !parsed.username && !parsed.password ? parsed.href : '';
  } catch {
    return '';
  }
}

function link(ctx, value, text) {
  const href = safeLink(value);
  return href ? `<a class="hv-link" href="${ctx.esc(href)}" target="_blank" rel="noopener noreferrer">${ctx.esc(text)} <span aria-hidden="true">↗</span></a>` : '';
}

function textBlock(ctx, value) {
  if (value == null || value === '') return '';
  const text = typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value);
  return `<p class="hv-detail-copy">${ctx.esc(text)}</p>`;
}

function status(ctx, value) {
  return ctx.status(value || 'unknown');
}

// Run-style records carry a generic name ("Kanban worker", "WebUI"); the employee
// profile behind them is the name an operator actually recognises.
const profileBackedKinds = new Set(['worker', 'session', 'delegation']);
const typedIdPrefixes = new Set(['worker', 'session', 'profile', 'pi', 'pi_job', 'subagent', 'delegation']);

function findAgent(ctx, id) {
  const records = [...list(ctx.data.agents), ...list(ctx.data.runs)];
  return records.find((agent) => agent.id === id)
    || records.find((agent) => agent.name === id)
    || records.find((agent) => agent.profile === id);
}

// Resolve an event endpoint — typed id, bare profile name or record — to a name.
function agentName(ctx, value) {
  const raw = value == null ? '' : String(value);
  if (!raw) return '';
  const agent = findAgent(ctx, raw);
  if (agent) {
    const profile = typeof agent.profile === 'string' ? agent.profile : '';
    return profile && profileBackedKinds.has(agent.kind) ? profile : agent.name || raw;
  }
  const [prefix, ...rest] = raw.split(':');
  const tail = rest.join(':');
  if (!tail || !typedIdPrefixes.has(prefix)) return raw;
  if (prefix === 'profile') return tail;
  if (prefix === 'pi_job') return list(ctx.data.pi_jobs).find((job) => job?.job_id === tail)?.profile || tail;
  return raw;
}

// A finished delegation or subagent run often survives only in the event log: its
// record is gone, so its endpoint has no name to resolve. The message stream is read
// by people, so an unreadable identifier becomes the kind of thing it is; the
// technical log keeps the identifiers, which is exactly what that stream is for.
const partyLabels = {
  delegation: ['Delegation', 'Делегирование'],
  subagent: ['Subagent', 'Субагент'],
  worker: ['Worker run', 'Запуск воркера'],
  session: ['Session', 'Сессия'],
  pi: ['Pi Bridge', 'Pi-мост'],
  pi_job: ['Pi job', 'Pi-задание'],
  card: ['Task card', 'Карточка задачи'],
};

function partyLabel(ctx, value) {
  const [prefix, ...rest] = String(value ?? '').split(':');
  // "pi:0e17…" and a bare "pi" name the same kind of party. The board stream writes
  // the bare form, so both spellings must resolve.
  const label = partyLabels[prefix];
  return label ? ctx.t(...label) : '';
}

// Endpoint label for a stream control: a resolved name when there is one, and in the
// message stream a kind label instead of a bare identifier.
function endpointLabel(ctx, id, name, channel) {
  if (name) return name;
  const named = agentName(ctx, id);
  if (channel !== 'communication' || named !== String(id)) return named;
  return partyLabel(ctx, id) || named;
}

function empty(ctx, title, description) {
  return `<div class="hv-empty"><span class="hv-empty-icon" aria-hidden="true">◇</span><strong>${ctx.esc(title)}</strong><p>${ctx.esc(description)}</p></div>`;
}

function stat(ctx, name, number, note, tone = '', choice = null) {
  const tag = choice ? 'button' : 'div';
  const attrs = choice ? ` type="button" id="hv-${choice.key}-${choice.value}" data-hv-choice="${choice.key}" data-hv-value="${choice.value}" aria-pressed="${choice.selected}"` : '';
  return `<${tag} class="hv-stat ${tone ? `hv-tone-${tone}` : ''}"${attrs}><span>${ctx.esc(name)}</span><strong>${ctx.esc(number)}</strong><small>${ctx.esc(note)}</small></${tag}>`;
}

function toggle(ctx, key, title, checked, value = '') {
  const id = value ? `hv-${key}-${value}` : `hv-${key}`;
  return `<label class="hv-toggle"><input type="checkbox" id="${ctx.esc(id)}" data-hv-toggle="${key}" value="${ctx.esc(value)}"${checked ? ' checked' : ''}><span>${ctx.esc(title)}</span></label>`;
}

function segment(ctx, key, current, options, title) {
  return `<div class="hv-segment" role="group" aria-label="${ctx.esc(title)}">${options.map(([value, name]) =>
    `<button type="button" id="hv-${key}-${value}" data-hv-choice="${key}" data-hv-value="${value}" aria-pressed="${current === value}">${ctx.esc(name)}</button>`).join('')}</div>`;
}

function panel(ctx, title, body, detail = '') {
  return `<section class="hv-panel"><header class="hv-panel-head"><h2>${ctx.esc(title)}</h2>${detail ? `<span>${ctx.esc(detail)}</span>` : ''}</header>${body}</section>`;
}

function tags(ctx, values) {
  return values.filter((value) => value != null && value !== '').map((value) => `<span class="hv-tag">${ctx.esc(String(value))}</span>`).join('');
}

function optionsFor(rows, key, format = (value) => value) {
  return [...new Set(rows.map((row) => row[key]).filter((value) => value != null && value !== ''))]
    .map((value) => [String(value), format(value)])
    .sort((a, b) => String(a[1]).localeCompare(String(b[1])));
}

function select(ctx, filter, key, name, options, all = ctx.t('All', 'Все')) {
  const rows = filter[key] && !options.some(([value]) => value === filter[key])
    ? [[filter[key], filter[key]], ...options] : options;
  return `<label class="hv-select"><span>${ctx.esc(name)}</span><select id="hv-filter-${key}" data-hv-filter="${key}" aria-label="${ctx.esc(name)}">${all ? `<option value="">${ctx.esc(all)}</option>` : ''}${rows.map(([value, title]) => `<option value="${ctx.esc(value)}" ${filter[key] === value ? 'selected' : ''}>${ctx.esc(title)}</option>`).join('')}</select></label>`;
}

function toolbar(ctx, filter, placeholder, controls) {
  return `<div class="hv-toolbar"><label class="hv-search"><span aria-hidden="true">${ctx.icon?.('search', 17) || '⌕'}</span><input type="search" id="hv-filter-query" data-hv-filter="query" value="${ctx.esc(filter.query || '')}" placeholder="${ctx.esc(placeholder)}" aria-label="${ctx.esc(placeholder)}"></label>${controls.join('')}</div>`;
}

function match(row, filter, keys, searchable) {
  const query = (filter.query || '').trim().toLocaleLowerCase();
  return keys.every((key) => !filter[key] || String(row[key]) === filter[key])
    && (!query || searchable.some((value) => String(value ?? '').toLocaleLowerCase().includes(query)));
}

function dataEmpty(ctx, rows, title, explanation) {
  if (rows.length) return empty(ctx, ctx.t('No matching results', 'Ничего не найдено'), ctx.t('Adjust the filters or search terms.', 'Измените фильтры или поисковый запрос.'));
  return empty(ctx, title, explanation);
}

function fields(ctx, pairs) {
  return `<dl class="hv-fields">${pairs.map(([name, value]) => `<div${typeof value === 'string' && value.length > 100 ? ' class="hv-field-wide"' : ''}><dt>${ctx.esc(name)}</dt><dd>${display(ctx, value)}</dd></div>`).join('')}</dl>`;
}

function section(ctx, title, body) {
  return body ? `<section class="hv-detail-section"><h3>${ctx.esc(title)}</h3>${body}</section>` : '';
}

function inspectButton(ctx, key, position, title) {
  return `<button type="button" class="hv-inline-action" data-hv-inspect="${key}:${position}">${display(ctx, title)} <span aria-hidden="true">↗</span></button>`;
}

function observedDuration(ctx, agent, live) {
  const start = timestamp(agent.startedAt);
  const end = timestamp(agent.endedAt || agent.completedAt) || (live ? Date.now() : timestamp(agent.updatedAt));
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return '—';
  const seconds = Math.floor((end - start) / 1000);
  const parts = [[Math.floor(seconds / 3600), ctx.t('h', 'ч')], [Math.floor(seconds / 60) % 60, ctx.t('m', 'мин')], [seconds % 60, ctx.t('s', 'с')]];
  return (seconds < 60 ? parts.slice(2) : parts.slice(0, 2).filter(([value]) => value)).map(([value, unit]) => `${value} ${unit}`).join(' ');
}

const activeStates = new Set(['running', 'active', 'busy', 'in_progress', 'working', 'generating', 'tool']);
const waitingStates = new Set(['waiting', 'queued', 'pending', 'blocked']);
const attentionStates = new Set(['blocked', 'stalled', 'interrupted', 'failed', 'error', 'offline']);
// Live v2 agents carry an explicit activity state beside the legacy status, and
// that state is the live signal. Both vocabularies map onto the same groups so a
// v2 snapshot never leaves the Team page empty.
const stateGroups = { working: 'active', waiting_pi: 'waiting', blocked: 'issues', stalled: 'issues', idle: 'idle' };
const stateChips = { working: 'working', waiting_pi: 'waiting', blocked: 'blocked', stalled: 'stalled', idle: 'idle' };
const stateLabels = {
  idle: ['Idle', 'Свободен'], working: ['Working', 'В работе'], waiting_pi: ['Waiting for Pi', 'Ожидает Pi'],
  blocked: ['Blocked', 'Заблокирован'], stalled: ['Possibly stalled', 'Возможное зависание'],
  unknown: ['Unknown', 'Неизвестно'],
};
// agent.activity.state taxonomy, exactly as the v2 collector reports it.
const activityLabels = {
  generating: ['Generating', 'Генерация'],
  processing_context: ['Processing context', 'Обработка контекста'],
  executing_command: ['Executing command', 'Выполняет команду'],
  waiting_subagent: ['Waiting for a subagent', 'Ожидание субагента'],
  waiting_inference_slot: ['Waiting for an inference slot', 'Ожидание слота инференса'],
  waiting_external: ['Waiting for an external event', 'Ожидание внешнего события'],
  suspected_stall: ['Suspected stall', 'Возможное зависание'],
};

function isCurrentWork(agent) {
  return agent.active ?? (activeStates.has(agent.status) || waitingStates.has(agent.status) || agent.status === 'stalled');
}

// The Pi runtime record is the bridge that carries Pi work, not an executor of it:
// the collector publishes it with active:false and a status that aggregates runtime
// readiness ("working" means some Pi execution is in progress). Listing it is right
// — the Team scope covers gateways and Pi roles — but counting it as a worker would
// bill one Pi run as two active executors. Pi roles stay: they are inventory for
// records that really execute.
const infrastructureKinds = new Set(['pi-runtime', 'pi']);

function isExecutorRecord(agent) {
  return !infrastructureKinds.has(agent.kind);
}

// v2 state when the snapshot provides one, otherwise the legacy status vocabulary.
function stateOf(agent) {
  const state = String(agent.state || '').toLowerCase();
  return Object.hasOwn(stateGroups, state) ? stateGroups[state] : '';
}

function isWorkingNow(agent) {
  const state = stateOf(agent);
  return state ? state === 'active' : activeStates.has(agent.status);
}

function isWaitingNow(agent) {
  const state = stateOf(agent);
  return state ? state === 'waiting' : waitingStates.has(agent.status);
}

function needsAttention(agent) {
  return Boolean(agent.issue) || stateOf(agent) === 'issues' || attentionStates.has(agent.status);
}

function statusValue(agent) {
  return stateChips[String(agent.state || '').toLowerCase()] || agent.status;
}

// agent.activity is a structured record; rendering it directly put
// "[object Object]" into every list that showed the last action.
function activityText(ctx, activity) {
  if (!activity || typeof activity !== 'object' || Array.isArray(activity)) return '';
  const state = String(activity.state || '').toLowerCase();
  const detail = typeof activity.detail === 'string' ? activity.detail.trim() : '';
  const known = Object.hasOwn(activityLabels, state) ? ctx.t(...activityLabels[state])
    : state && state !== 'unknown' ? state : '';
  return known && detail ? `${known}: ${detail}` : known || detail;
}

function lastAction(ctx, agent) {
  return agent.lastAction || activityText(ctx, agent.activity);
}

function teamRecords(data) {
  const agents = list(data.agents);
  const installed = list(data.piAgents);
  const current = [...agents.filter((agent) => agent.kind === 'profile' || isCurrentWork(agent)), ...installed];
  const currentIds = new Set(current.map((agent) => agent.id));
  const history = [...list(data.runs), ...agents.filter((agent) => !currentIds.has(agent.id))];
  const issues = new Map(current.filter(needsAttention).map((agent) => [agent.id, agent]));
  for (const agent of list(data.issues)) {
    if (currentIds.has(agent.id) || agent.kind !== 'session') issues.set(agent.id, agent);
  }
  return {agents, installed, current, executors: current.filter(isExecutorRecord), history,
    issues: [...issues.values()]};
}

function issueReason(ctx, agent) {
  return agent.issue?.reason || (typeof agent.issue === 'string' ? agent.issue : null)
    || (attentionStates.has(agent.status) ? label(ctx, agent.status) : null);
}

function currentTask(agent) {
  const task = agent.current_task || agent.task;
  return task && typeof task === 'object' ? task : null;
}

function agentDetails(ctx, agent) {
  const state = String(agent.state || '').toLowerCase();
  const activity = activityText(ctx, agent.activity);
  const task = currentTask(agent);
  const ref = taskReference(task?.board, task?.id);
  return `${status(ctx, statusValue(agent))}${fields(ctx, [
    [ctx.t('Kind', 'Тип'), label(ctx, agent.kind, kinds)], [ctx.t('Role', 'Роль'), agent.role],
    ...(Object.hasOwn(stateLabels, state)
      ? [[ctx.t('State', 'Состояние'), ctx.t(...stateLabels[state])]] : []),
    [ctx.t('Model', 'Модель'), agent.model], [ctx.t('Profile', 'Профиль'), agent.profile],
    [ctx.t('Task', 'Задача'), task?.title || (typeof agent.task === 'string' ? agent.task : null)], [ctx.t('Project', 'Проект'), agent.project],
    [ctx.t('Team', 'Команда'), agent.team], [ctx.t('Session', 'Сессия'), agent.session],
    [ctx.t('Started', 'Запуск'), shortDate(ctx, agent.startedAt, true)], [ctx.t('Last activity', 'Последняя активность'), shortDate(ctx, agent.issue?.lastActivityAt || agent.lastActivityAt || agent.updatedAt, true)],
    [ctx.t('Elapsed', 'Длительность'), observedDuration(ctx, agent, isCurrentWork(agent))],
    [ctx.t('Last action', 'Последнее действие'), lastAction(ctx, agent)],
    ...(activity && agent.lastAction ? [[ctx.t('Activity', 'Активность'), activity]] : []),
    [ctx.t('Pi job', 'Задание Pi'), agent.jobId],
  ])}${section(ctx, ctx.t('Needs attention', 'Требует внимания'), issueReason(ctx, agent) ? fields(ctx, [
    [ctx.t('Reason', 'Причина'), issueReason(ctx, agent)], [ctx.t('Since', 'С какого времени'), shortDate(ctx, agent.issue?.at || agent.issue?.since, true)],
  ]) : '')}${textBlock(ctx, agent.detail)}<div class="hv-links">${ref ? taskButton(ctx, ref, ctx.t('Open task history', 'Открыть историю задачи')) : ''}${link(ctx, agent.href || agent.sessionHref, ctx.t('Open native session', 'Открыть сессию'))}</div>`;
}

function teamView(ctx, filter) {
  const {agents, installed, current, executors, history, issues} = teamRecords(ctx.data);
  const currentIds = new Set(current.map((agent) => agent.id));
  const groups = {
    live: current,
    // v2 keeps the live signal on the employee profile, so profiles count too.
    active: executors.filter(isWorkingNow),
    waiting: executors.filter(isWaitingNow),
    issues,
    history,
  };
  const mode = filter.teamScope || 'live';
  const choices = [
    ['live', ctx.t('Team now', 'Команда сейчас'), ctx.t('Gateways, Pi roles and current work', 'Гейтвеи, роли Pi и текущая работа'), 'accent'],
    ['active', ctx.t('Active executors', 'Активные исполнители'), ctx.t('Working or running', 'Работают или выполняются'), 'green'],
    ['waiting', ctx.t('Waiting', 'Ожидают'), ctx.t('Queued, waiting or blocked', 'В очереди, ожидают или заблокированы'), 'amber'],
    ['issues', ctx.t('Needs attention', 'Требуют внимания'), ctx.t('Issues in the current team', 'Проблемы текущей команды'), 'red'],
    ['history', ctx.t('History', 'История'), ctx.t('Past executions and sessions', 'Прошлые запуски и сессии'), 'violet'],
  ];
  const all = groups[mode];
  const results = latest(all, 'updatedAt').filter((row) => match(row, filter, ['kind'], [
    row.name, row.id, row.role, currentTask(row)?.title || row.task, currentTask(row)?.board, row.project, row.team, row.model, row.profile, row.session, row.lastAction, issueReason(ctx, row),
  ]) && (!filter.status || statusValue(row) === filter.status));
  if (mode === 'live') results.sort((a, b) => Number(b.kind === 'profile') - Number(a.kind === 'profile'));
  const limit = filter.teamLimit || 50;
  const rows = results.slice(0, limit).map((agent) => {
    const source = {history: ['runs', history], issues: ['issues', issues]}[mode] ||
      (installed.includes(agent) ? ['piAgents', installed] : ['agents', agents]);
    const [key, records] = source;
    const position = records.indexOf(agent);
    const lastActivity = shortDate(ctx, agent.issue?.lastActivityAt || agent.lastActivityAt || agent.updatedAt, true);
    const issue = issueReason(ctx, agent);
    const since = shortDate(ctx, agent.issue?.at || agent.issue?.since, true);
    // The structured activity says what the agent is doing right now, so it reads
    // beside the last completed action instead of hiding behind it: an agent that
    // finished a tool call and is already processing the next context shows both.
    const actionLine = lastAction(ctx, agent);
    const activityLine = activityText(ctx, agent.activity);
    const workLine = [actionLine, activityLine !== actionLine ? activityLine : ''].filter(Boolean).join(' · ');
    const task = currentTask(agent);
    const taskTitle = task?.title || (typeof agent.task === 'string' ? agent.task : null) || agent.title;
    return `<article class="hv-team-entry">
      <button type="button" class="hv-team-row" data-hv-inspect="${key}:${position}">
        <span class="hv-agent-head">${ctx.avatar(agent)}<span class="hv-agent-title"><strong>${display(ctx, agent.name || agent.id)}</strong><small>${display(ctx, agent.role || label(ctx, agent.kind, kinds))}</small></span></span>
        <span class="hv-team-work"><strong>${display(ctx, taskTitle)}</strong><small>${display(ctx, [task?.board, workLine].filter(Boolean).join(' · '))}</small></span>
        <span class="hv-team-model">${display(ctx, agent.model)}</span><span class="hv-team-duration">${ctx.esc(observedDuration(ctx, agent, currentIds.has(agent.id) && isCurrentWork(agent)))}</span>
        <time class="hv-team-time">${ctx.esc(lastActivity)}</time>${status(ctx, statusValue(agent))}<span class="hv-team-arrow" aria-hidden="true">↗</span>
      </button>
      ${mode === 'issues' ? `<div class="hv-issue-line"><strong>${display(ctx, issue)}</strong><span>${ctx.esc(ctx.t('Since', 'С какого времени'))} · ${ctx.esc(since)}</span><span>${ctx.esc(ctx.t('Last activity', 'Последняя активность'))} · ${ctx.esc(lastActivity)}</span>${link(ctx, agent.href || agent.sessionHref, ctx.t('Open session', 'Открыть сессию')) || (agent.session ? `<span>${display(ctx, agent.session)}</span>` : '')}</div>` : ''}
    </article>`;
  }).join('');
  const heading = [ctx.t('Agent', 'Агент'), ctx.t('Task / last action', 'Задача и последнее действие'), ctx.t('Model', 'Модель'), ctx.t('Elapsed', 'Время'), ctx.t('Last active', 'Активность'), ctx.t('State', 'Состояние')];
  const table = `<div class="hv-team-table"><div class="hv-team-row hv-team-labels" aria-hidden="true">${heading.map((title) => `<span>${ctx.esc(title)}</span>`).join('')}</div>${rows}</div>`;
  return `<div class="hv-page hv-team"><div class="hv-stats hv-team-stats">
    ${choices.map(([value, name, note, tone]) => stat(ctx, name, groups[value].length, note, tone, {key: 'teamScope', value, selected: mode === value})).join('')}
  </div>${toolbar(ctx, filter, ctx.t('Search agents, tasks, models…', 'Поиск по агентам, задачам, моделям…'), [
    select(ctx, filter, 'status', ctx.t('Status', 'Статус'), optionsFor(all.map((agent) => ({status: statusValue(agent)})), 'status', (value) => label(ctx, value))),
    select(ctx, filter, 'kind', ctx.t('Kind', 'Тип'), optionsFor(all, 'kind', (value) => label(ctx, value, kinds))),
  ])}${panel(ctx, choices.find(([value]) => value === mode)[1], results.length ? table + (results.length > limit ? `<div class="hv-expand"><button type="button" class="hv-inline-action" data-hv-more="teamLimit">${ctx.esc(ctx.t('Show more', 'Показать ещё'))}</button></div>` : '') : dataEmpty(ctx, all, mode === 'issues' ? ctx.t('No current issues', 'Нет текущих проблем') : ctx.t('No records in this view', 'Нет записей в этом разделе'), ctx.t('Records appear here when connected sources report them.', 'Записи появятся, когда их передадут подключённые источники.')), `${Math.min(limit, results.length)} / ${results.length}`)}</div>`;
}

function eventDetails(ctx, event) {
  const thread = event.thread || event.chainId;
  // A board comment's chain continues in the session stream and the other way round, so
  // the related list reads both collections and keeps each record's own inspector key.
  const stream = [...list(ctx.data.events).map((row, index) => ({row, key: 'events', index})),
    ...list(ctx.data.communications).map((row, index) => ({row, key: 'communications', index}))];
  const related = thread ? latest(stream.filter(({row}) => row !== event && (row.thread || row.chainId) === thread && communicationChannel(row) === communicationChannel(event)), 'at').reverse() : [];
  const chain = related.map(({row, key, index}) => `<li><time>${ctx.esc(shortDate(ctx, row.at, true))}</time>${inspectButton(ctx, key, index, row.title || label(ctx, row.kind, kinds))}<small>${eventRoute(ctx, row)}</small></li>`).join('');
  const task = eventTaskReference(event);
  return `${fields(ctx, [
    [ctx.t('Event', 'Событие'), label(ctx, event.kind, kinds)],
    [ctx.t('Time', 'Время'), shortDate(ctx, event.at, true)],
    [ctx.t('From', 'От кого'), eventParty(ctx, event, 'from')],
    [ctx.t('To', 'Кому'), eventParty(ctx, event, 'to')],
    [ctx.t('Project', 'Проект'), event.project], [ctx.t('Team', 'Команда'), event.team], [ctx.t('Session', 'Сессия'), event.session],
    [ctx.t('Thread', 'Цепочка'), thread], [ctx.t('Task', 'Задача'), event.task], [ctx.t('Board', 'Доска'), event.board],
    [ctx.t('Pi job', 'Задание Pi'), event.job_id || event.jobId],
  ].filter(([, value]) => value))}${textBlock(ctx, event.body || event.detail)}${event.reason !== event.body && event.reason !== event.detail ? section(ctx, ctx.t('Reason', 'Причина'), textBlock(ctx, event.reason)) : ''}
    ${section(ctx, ctx.t('Related messages', 'Сообщения цепочки'), chain ? `<ol class="hv-detail-list hv-chain">${chain}</ol>` : '')}
    <div class="hv-links">${task?.board ? taskButton(ctx, task, ctx.t('Open task history', 'Открыть историю задачи')) : ''}${link(ctx, event.href, ctx.t('Open native session', 'Открыть сессию'))}${link(ctx, event.replyHref, ctx.t('Open conversation with recipient', 'Открыть диалог с получателем'))}</div>`;
}

function communicationChannel(event) {
  if (event.channel) return event.channel;
  // Sources without a channel fall back to the contract's communication kinds.
  return event.from && event.to && ['message', 'delegation', 'delegate', 'handoff', 'result', 'error', 'feedback', 'wake'].includes(event.kind) && (event.body || event.detail)
    ? 'communication' : 'technical';
}

function taskReference(board, value) {
  if (typeof value !== 'string' || !value) return null;
  const separator = value.indexOf(':');
  if (separator > 0) {
    const slug = value.slice(0, separator);
    const id = value.slice(separator + 1);
    if (id && (!board || slug === board)) return {board: slug, id, key: value};
    return null;
  }
  return {board, id: value, key: board ? `${board}:${value}` : value};
}

function eventTaskReference(event) {
  const id = event.task_id || event.task;
  return event.board || (typeof id === 'string' && id.includes(':')) ? taskReference(event.board, id) : null;
}

function taskButton(ctx, ref, title) {
  return `<button type="button" class="hv-inline-action" data-hv-task="${ctx.esc(ref.key)}">${display(ctx, title)} <span aria-hidden="true">↗</span></button>`;
}

// External triggers arrive without a sender; an empty endpoint would otherwise
// drop out of the route and leave the reader guessing.
function eventParty(ctx, event, side) {
  const id = side === 'from' ? event.from : event.to;
  const other = side === 'from' ? (event.to_id || event.to) : (event.from_id || event.from);
  const typed = side === 'from' ? event.from_id : event.to_id;
  if (typeof typed === 'string' && typed.startsWith('profile:')) return agentName(ctx, typed);
  if (typeof typed === 'string' && typed.startsWith('pi_job:')) {
    return `${ctx.t('Pi job', 'Задание Pi')} ${typed.slice('pi_job:'.length)}`;
  }
  const named = (side === 'from' ? event.fromName : event.toName) || agentName(ctx, id);
  // agentName echoes an identifier back when no record carries it; a route must not.
  if (named && named !== String(id ?? '')) return named;
  const unknown = side === 'from' ? ctx.t('Sender unknown', 'Отправитель неизвестен') : ctx.t('Recipient unspecified', 'Адресат не указан');
  return partyLabel(ctx, typed || id) || named || (other ? unknown : '');
}

function eventRoute(ctx, event) {
  return [eventParty(ctx, event, 'from'), eventParty(ctx, event, 'to')].filter(Boolean)
    .map((item) => display(ctx, item)).join(' <span aria-hidden="true">→</span> ');
}

// A conversation reaches the console through two collector streams: `events` carries what
// the sessions and the Pi bridge reported, `communications` carries the records read off
// the Kanban boards — comments and wake-ups. Neither stream is the whole feed on its own,
// so the message view reads their union. Identifiers are namespaced per source; if an id
// ever did collide, the event copy wins because it carries resolved names.
function communicationStream(data, channel) {
  const rows = [];
  const ids = new Set();
  const collect = (items, key) => {
    items.forEach((row, index) => {
      if (communicationChannel(row) !== channel) return;
      const id = typeof row.id === 'string' && row.id ? row.id : null;
      if (id) {
        if (ids.has(id)) return;
        ids.add(id);
      }
      rows.push({row, key, index});
    });
  };
  collect(list(data.events), 'events');
  if (channel === 'communication') collect(list(data.communications), 'communications');
  return rows.sort((a, b) => (timestamp(b.row.at) || 0) - (timestamp(a.row.at) || 0));
}

// A board record names "pixel" where a session event names "profile:pixel"; one
// participant has to be one filter option, not one option per spelling.
function endpointKey(ctx, id) {
  const raw = id == null ? '' : String(id);
  if (!raw) return '';
  const agent = findAgent(ctx, raw);
  if (agent && agent.id != null) return String(agent.id);
  return raw.includes(':') ? raw : `profile:${raw}`;
}

function eventRow(ctx, event, key, index) {
  const tone = event.kind === 'error' ? 'red' : event.kind === 'result' ? 'green' : ['handoff', 'delegation', 'delegate'].includes(event.kind) ? 'violet' : 'accent';
  const body = event.body || event.detail || event.reason;
  const preview = typeof body === 'string' && body.length > 420 ? `${body.slice(0, 420)}…` : body;
  return `<button type="button" class="hv-event hv-tone-${tone}" data-hv-inspect="${key}:${index}">
      <time>${ctx.esc(shortDate(ctx, event.at))}</time><span class="hv-event-mark" aria-hidden="true"></span><span class="hv-event-main">
        <span class="hv-event-route">${eventRoute(ctx, event)}</span><span class="hv-event-title">${display(ctx, event.title || label(ctx, event.kind, kinds))}</span>
        ${preview ? `<span class="hv-event-preview">${display(ctx, preview)}</span>` : ''}
      </span><span class="hv-event-tags">${tags(ctx, [event.active === true ? ctx.t('Active', 'Активное') : null, label(ctx, event.kind, kinds), event.board || event.project, event.team])}</span><span class="hv-event-arrow" aria-hidden="true">↗</span>
    </button>`;
}

function communicationView(ctx, filter) {
  const channel = filter.channel || 'communication';
  const stream = communicationStream(ctx.data, channel);
  const visible = stream.map(({row}) => row);
  const byEndpoint = new Map();
  for (const {row} of stream) {
    for (const side of ['from', 'to']) {
      const id = row[side];
      const typedId = row[`${side}_id`];
      const name = typedId ? eventParty(ctx, row, side) : row[`${side}Name`];
      const key = endpointKey(ctx, typedId || id);
      if (!key) continue;
      const known = byEndpoint.get(key);
      if (!known || (!known.name && name)) byEndpoint.set(key, {id: String(id || typedId), name});
    }
  }
  const endpoints = [...byEndpoint.entries()]
    .map(([key, {id, name}]) => [key, endpointLabel(ctx, id, name, channel)]).sort((a, b) => String(a[1]).localeCompare(String(b[1])));
  const results = stream.filter(({row}) => match(row, filter, ['kind', 'session', 'board'], [row.title, row.body, row.detail, row.reason, eventParty(ctx, row, 'from'), eventParty(ctx, row, 'to'), row.project, row.team, row.session, row.thread, row.task, row.board, row.job_id || row.jobId])
    && (!filter.agent || [endpointKey(ctx, row.from_id || row.from), endpointKey(ctx, row.to_id || row.to)].includes(filter.agent)));
  // The message feed is read as conversations, so records of one thread stay together
  // inside their day; the technical log keeps the plain chronological order.
  const days = new Map();
  for (const item of results) {
    const day = dateLabel(ctx, item.row.at);
    if (!days.has(day)) days.set(day, []);
    days.get(day).push(item);
  }
  const tasks = new Map(list(ctx.data.tasks).map((task) => [String(task.id), task]));
  let rows = '';
  for (const [day, items] of days) {
    const threads = new Map();
    items.forEach((item, position) => {
      const thread = channel === 'communication' ? String(item.row.thread || item.row.task || '') : '';
      const key = thread || `record:${position}`;
      if (!threads.has(key)) threads.set(key, {thread, items: []});
      threads.get(key).items.push(item);
    });
    rows += `<h3 class="hv-date-divider">${ctx.esc(day)}</h3>`;
    for (const group of threads.values()) {
      const topic = group.thread && group.items.length > 1 ? tasks.get(group.thread)?.title || group.thread : '';
      rows += topic ? `<h4 class="hv-thread"><span>${display(ctx, topic)}</span><small>${ctx.fmt(group.items.length)}</small></h4>` : '';
      rows += group.items.map(({row, key, index}) => eventRow(ctx, row, key, index)).join('');
    }
  }
  const modes = [['communication', ctx.t('Agent messages', 'Сообщения агентов')], ['technical', ctx.t('Technical log', 'Технический журнал')]];
  const unreadable = !ctx.demo && !ctx.loading && !ctx.data.access;
  const sourceIds = channel === 'communication' ? ['hermes', 'pi', 'comms'] : ['hermes', 'pi'];
  const incomplete = !ctx.demo && !visible.length && list(ctx.data.sources).some(source =>
    sourceIds.includes(source.id) && source.status !== 'available');
  const noEvents = unreadable ? empty(ctx, ctx.t('Event stream unavailable', 'Лента событий недоступна'),
    ctx.t('Waiting for a successful update from WebUI and HCC.', 'Ожидается успешное обновление от WebUI и HCC.'))
    : incomplete ? empty(ctx, ctx.t('No events in the available records', 'В доступных записях нет событий'),
      ctx.t('Some Hermes or Pi records could not be collected.', 'Часть записей Hermes или Pi недоступна для сбора.'))
    : dataEmpty(ctx, visible, ctx.t('No events in this stream', 'Нет событий в этом потоке'),
      ctx.t('Records appear here when connected sources report them.', 'Записи появятся, когда их передадут подключённые источники.'));
  return `<div class="hv-page"><div class="hv-view-switch">${segment(ctx, 'channel', channel, modes, ctx.t('Event stream', 'Поток событий'))}</div>${toolbar(ctx, filter, ctx.t('Search events and agents…', 'Поиск по событиям и агентам…'), [
    select(ctx, filter, 'kind', ctx.t('Event', 'Событие'), optionsFor(visible, 'kind', (value) => label(ctx, value, kinds))),
    select(ctx, filter, 'agent', ctx.t('Agent', 'Агент'), endpoints),
    visible.some(row => row.board) ? select(ctx, filter, 'board', ctx.t('Board', 'Доска'), optionsFor(visible, 'board')) : '',
    select(ctx, filter, 'session', ctx.t('Session', 'Сессия'), optionsFor(visible, 'session')),
  ])}${panel(ctx, modes.find(([value]) => channel === value)[1], results.length ? `<div class="hv-timeline">${rows}</div>` : noEvents,
    unreadable || incomplete ? '' : `${results.length} / ${visible.length}`)}</div>`;
}

const lanes = [
  ['triage', 'Triage', 'На разборе', 'violet'], ['todo', 'To do', 'К выполнению', 'dim'],
  ['scheduled', 'Scheduled', 'Запланировано', 'amber'], ['ready', 'Ready', 'Готово к запуску', 'accent'],
  ['running', 'Running', 'В работе', 'accent'], ['blocked', 'Blocked', 'Заблокировано', 'red'],
  ['review', 'Review', 'На проверке', 'violet'], ['done', 'Done', 'Готово', 'green'],
  ['archived', 'Archived', 'В архиве', 'dim'], ['other', 'Other', 'Другие', 'dim'],
];

function lane(value) {
  const normalized = String(value ?? '').toLowerCase().replace(/[ -]/g, '_');
  if (lanes.some(([key]) => key === normalized)) return normalized;
  if (['backlog', 'open', 'new'].includes(normalized)) return 'todo';
  if (['active', 'busy', 'in_progress', 'doing', 'claimed', 'assigned', 'working'].includes(normalized)) return 'running';
  if (['waiting', 'queued', 'pending', 'retrying', 'paused'].includes(normalized)) return 'scheduled';
  if (['failed', 'error', 'timed_out', 'stalled', 'interrupted'].includes(normalized)) return 'blocked';
  if (['completed', 'succeeded', 'success', 'closed', 'resolved', 'complete'].includes(normalized)) return 'done';
  return 'other';
}

function taskDependencies(value) {
  if (Array.isArray(value)) return {count: value.length, items: value};
  if (valueOf(value) !== null) return {count: value, items: []};
  if (value && typeof value === 'object') {
    const items = list(value.items || value.tasks || value.blockedBy);
    return {count: valueOf(value.count) ?? items.length, items};
  }
  return {count: null, items: []};
}

function taskDetails(ctx, task) {
  const tasks = list(ctx.data.tasks);
  const taskDeps = taskDependencies(task.dependsOn);
  const dependencies = (value) => taskDependencies(value).items.map((dependency) => {
    const record = dependency && typeof dependency === 'object' ? dependency : {id: dependency};
    const id = record.id ?? record.taskId;
    const ref = taskReference(task.board, id);
    const related = ref ? tasks.find((item) => taskReference(item.board, item.id)?.key === ref.key) : null;
    const href = record.href || record.url || related?.href || safeLink(id);
    const title = related?.title || record.title || id || ctx.t('Task', 'Задача');
    const action = ref && (related || (typeof ctx.taskDetail === 'function' && record.available !== false))
      ? taskButton(ctx, ref, title)
      : link(ctx, href, title) || display(ctx, title);
    return `<li><div class="hv-detail-meta">${action}${related?.status || record.status ? status(ctx, related?.status || record.status) : ''}</div></li>`;
  }).join('');
  const attempts = list(task.attempts).map((attempt) => {
    if (!attempt || typeof attempt !== 'object') return `<li>${textBlock(ctx, attempt)}</li>`;
    const started = attempt.startedAt ? shortDate(ctx, attempt.startedAt, true) : null;
    const ended = attempt.endedAt ? shortDate(ctx, attempt.endedAt, true) : null;
    return `<li><div class="hv-detail-meta">${attempt.status ? status(ctx, attempt.status) : ''}<strong>${display(ctx, attempt.title || attempt.id)}</strong><time>${ctx.esc([started, ended].filter(Boolean).join(' → ') || shortDate(ctx, attempt.at, true))}</time></div>
      ${textBlock(ctx, attempt.result || attempt.summary || attempt.body)}${textBlock(ctx, attempt.error || attempt.reason || attempt.blockedReason)}
      <div class="hv-detail-meta">${tags(ctx, [attempt.assignee || attempt.worker || attempt.profile, attempt.step, attempt.outcome, attempt.session, attempt.job])}${link(ctx, attempt.sessionHref, ctx.t('Open session', 'Открыть сессию'))}</div></li>`;
  }).join('');
  const details = [
    [ctx.t('Task ID', 'ID задачи'), task.id], [ctx.t('Assignee', 'Назначено'), agentName(ctx, task.assignee)],
    [ctx.t('Executor', 'Исполнитель'), agentName(ctx, task.executor || task.activity?.profile)],
    [ctx.t('Project', 'Проект'), task.project], [ctx.t('Board', 'Доска'), task.board], [ctx.t('Namespace', 'Пространство имён'), task.tenant],
    [ctx.t('Created', 'Создана'), task.createdAt && shortDate(ctx, task.createdAt, true)],
    [ctx.t('Started', 'Запуск'), task.startedAt && shortDate(ctx, task.startedAt, true)],
    [ctx.t('Completed', 'Завершена'), task.completedAt && shortDate(ctx, task.completedAt, true)],
    [ctx.t('Last update', 'Обновление'), task.updatedAt && shortDate(ctx, task.updatedAt, true)],
    [ctx.t('Session', 'Сессия'), safeLink(task.session) ? null : task.session], [ctx.t('Current run', 'Текущая попытка'), task.currentRunId],
    [ctx.t('Created by', 'Автор'), task.createdBy], [ctx.t('Model override', 'Модель задания'), task.modelOverride],
    [ctx.t('Provider override', 'Провайдер задания'), task.providerOverride], [ctx.t('Block type', 'Тип блокировки'), task.blockKind],
    [ctx.t('Dependencies', 'Зависимости'), taskDeps.count], [ctx.t('Attempts', 'Попытки'), Array.isArray(task.attempts) ? task.attempts.length : task.attempts],
  ].filter(([, value]) => value != null && value !== '');
  const linked = list(task.links).map((item) => {
    if (!item || typeof item !== 'object') return '';
    const name = item.title || item.label || item.id || item.url || item.href;
    return name ? `<li><div class="hv-detail-meta">${link(ctx, item.href || item.url, String(name)) || display(ctx, name)} ${tags(ctx, [item.kind || item.type])}</div></li>` : '';
  }).join('');
  const listSection = (title, body) => section(ctx, title, body ? `<ul class="hv-detail-list">${body}</ul>` : '');
  const activity = task.activity;
  const latestEvent = activity?.latestEvent;
  const activityContent = activity && typeof activity === 'object' ? fields(ctx, [
    [ctx.t('Started', 'Запуск'), activity.startedAt && shortDate(ctx, activity.startedAt, true)],
    [ctx.t('Last heartbeat', 'Последний сигнал активности'), activity.heartbeatAt && shortDate(ctx, activity.heartbeatAt, true)],
    [ctx.t('Last action', 'Последнее действие'), latestEvent?.summary || latestEvent?.kind],
    [ctx.t('Last action time', 'Время последнего действия'), latestEvent?.at && shortDate(ctx, latestEvent.at, true)],
  ].filter(([, value]) => value)) : textBlock(ctx, activity);
  return `${fields(ctx, details)}
    ${section(ctx, ctx.t('Activity', 'Текущая деятельность'), activityContent)}
    ${section(ctx, ctx.t('Description', 'Описание'), textBlock(ctx, task.description))}
    ${section(ctx, ctx.t('Acceptance criteria', 'Критерии выполнения'), textBlock(ctx, task.criteria))}
    ${section(ctx, ctx.t('Blocking reason', 'Причина блокировки'), textBlock(ctx, task.blockedReason))}
    ${section(ctx, ctx.t('Result', 'Результат'), textBlock(ctx, task.result))}
    ${listSection(ctx.t('Dependencies', 'Зависимости'), dependencies(task.dependsOn))}
    ${listSection(ctx.t('Dependent tasks', 'Зависимые задачи'), dependencies(task.dependents))}
    ${listSection(ctx.t('Execution attempts', 'Попытки выполнения'), attempts)}
    ${listSection(ctx.t('Related records', 'Связанные записи'), linked)}
    ${section(ctx, ctx.t('Collection limits', 'Лимиты сбора'), list(task.limits).length ? textBlock(ctx, task.limits.join(', ')) : '')}
    <div class="hv-links">${link(ctx, task.href, ctx.t('Open native task', 'Открыть задачу'))}${link(ctx, task.sessionHref || task.session, ctx.t('Open session', 'Открыть сессию'))}
      ${link(ctx, task.prHref || task.pr, ctx.t('Open pull request', 'Открыть пул-реквест'))}${link(ctx, task.jobHref || task.job, ctx.t('Open job', 'Открыть задание'))}
    </div>`;
}

const TASK_HISTORY_PAGE = 60;

function taskHeading(ctx, task) {
  const assignee = agentName(ctx, task.assignee);
  return `${task.status ? status(ctx, task.status) : ''}${task.board ? `<span>${display(ctx, task.board)}</span>` : ''}${assignee ? `<span>${display(ctx, assignee)}</span>` : ''}`;
}

function nativeTimeline(task) {
  return [
    ...list(task.comments).filter(item => item && typeof item === 'object').map(item =>
      ({at: item.at, kind: 'comment', actor: item.author, text: item.body, source: 'kanban'})),
    ...list(task.events || task.history).filter(item => item && typeof item === 'object').map(item =>
      ({at: item.at || item.createdAt || item.updatedAt, kind: item.kind || item.type, actor: item.actor || item.author,
        text: item.summary || item.text || item.detail || item.body, source: 'kanban'})),
  ];
}

function timelineRows(ctx, entries) {
  const sourceNames = {kanban: 'Kanban', bridge: 'Pi Bridge', comms: ctx.t('Communications', 'Коммуникации')};
  const date = new Intl.DateTimeFormat(ctx.t('en-US', 'ru-RU'), {dateStyle: 'medium', timeStyle: 'medium'});
  return entries.map(item => {
    const from = agentName(ctx, item.actor);
    const to = agentName(ctx, item.target);
    const time = timestamp(item.at);
    const direction = [from, to && to !== from ? to : null].filter(Boolean).map(name => display(ctx, name)).join(' <span aria-hidden="true">→</span> ');
    const timeLabel = Number.isFinite(time) ? date.format(time) : '—';
    const calendar = Number.isFinite(time) ? ` datetime="${new Date(time).toISOString()}"` : '';
    return `<li class="hv-timeline-entry${item.active === true ? ' is-active' : ''}">
      <div class="hv-detail-meta"><strong>${display(ctx, label(ctx, item.kind, kinds))}</strong><time${calendar}>${ctx.esc(timeLabel)}</time></div>
      ${direction ? `<div class="hv-timeline-party">${direction}</div>` : ''}
      ${textBlock(ctx, item.text)}
      <div class="hv-detail-meta">${tags(ctx, [sourceNames[item.source] || item.source, item.active === true ? ctx.t('Active', 'Активное') : null, item.text_truncated ? ctx.t('Text shortened', 'Текст сокращён') : null])}</div>
    </li>`;
  }).join('');
}

function taskTimeline(ctx, state, task) {
  const title = ctx.t('Task timeline', 'История задачи');
  if (state.loading && !state.payload) {
    return `<h3>${ctx.esc(title)}</h3><p class="hv-detail-loading" role="status">${ctx.esc(ctx.t('Loading task history…', 'Загружается история задачи…'))}</p>`;
  }
  const fallback = state.failed || ctx.demo ? nativeTimeline(task) : [];
  const log = state.payload?.entries?.length ? state.payload.entries : fallback;
  const active = log.filter(item => item.active === true);
  const past = log.filter(item => item.active !== true);
  const items = state.mode === 'active' ? active : state.mode === 'history' ? past : log;
  const visible = latest(items, 'at').slice(0, state.limit);
  const filters = [['all', ctx.t('All', 'Все'), log.length], ['active', ctx.t('Active', 'Активное'), active.length], ['history', ctx.t('History', 'История'), past.length]];
  const controls = state.payload ? `<div class="hv-segment" role="group" aria-label="${ctx.esc(ctx.t('Task history filter', 'Фильтр истории задачи'))}">
    ${filters.map(([value, name, count]) => `<button type="button" data-hv-task-scope="${value}" aria-pressed="${state.mode === value}">${ctx.esc(name)} · ${num(ctx, count)}</button>`).join('')}</div>` : '';
  const notes = [];
  if (state.preview) notes.push(state.loading ? ctx.t('Loading the full timeline…', 'Загружается полная история…') : ctx.t('Showing the history preview from the snapshot.', 'Показан предпросмотр истории из снимка.'));
  if (state.failed) notes.push(ctx.t('The complete timeline is unavailable.', 'Полная история недоступна.'));
  if (state.failed && !state.payload && fallback.length) notes.push(ctx.t('Showing records from the Kanban card.', 'Показаны записи из карточки канбана.'));
  if (state.incomplete) notes.push(ctx.t('Source limits may have omitted events or shortened their text.', 'Из-за лимитов источника часть событий могла быть пропущена, а их текст сокращён.'));
  if (state.cursor) notes.push(ctx.t('Older events are available.', 'Доступны более ранние события.'));
  const noEvents = {
    all: ctx.t('No events recorded.', 'Событий нет.'),
    active: ctx.t('No active events in the loaded history.', 'В загруженной истории нет активных событий.'),
    history: ctx.t('No historical events in the loaded history.', 'В загруженной истории нет завершённых событий.'),
  };
  const more = !state.preview && (items.length > visible.length || state.cursor);
  return `<h3>${ctx.esc(title)}</h3>${controls}
    ${notes.length ? `<p class="hv-detail-loading" role="status">${display(ctx, notes.join(' '))}</p>` : ''}
    ${visible.length ? `<ol class="hv-detail-list hv-task-timeline">${timelineRows(ctx, visible)}</ol>` : !state.failed || state.payload ? `<p class="hv-detail-loading">${display(ctx, noEvents[state.mode])}</p>` : ''}
    ${state.failed ? `<button type="button" class="hv-inline-action" data-hv-task-retry>${ctx.esc(ctx.t('Retry history', 'Повторить загрузку истории'))}</button>`
    : more ? `<button type="button" class="hv-inline-action" data-hv-task-more${state.loading ? ' disabled' : ''}>${ctx.esc(state.loading ? ctx.t('Loading…', 'Загрузка…') : ctx.t('Show older events', 'Показать более ранние события'))}</button>` : ''}`;
}

function missionCard(ctx, task, position) {
  const dependencies = taskDependencies(task.dependsOn).count;
  const attempts = Array.isArray(task.attempts) ? task.attempts.length : valueOf(task.attempts);
  const preview = (typeof task.activity === 'string' ? task.activity : task.activity?.latestEvent?.summary) || task.description;
  return `<button type="button" class="hv-task" data-hv-inspect="tasks:${position}"><span class="hv-task-top"><span>${display(ctx, task.id)}</span>${status(ctx, task.status)}</span><strong>${display(ctx, task.title)}</strong>
    ${preview ? `<span class="hv-task-preview">${display(ctx, preview)}</span>` : ''}
    <span class="hv-task-tags">${tags(ctx, [agentName(ctx, task.assignee), task.board, task.project !== task.board ? task.project : null])}</span>
    <span class="hv-task-meta">${tags(ctx, [dependencies ? `${ctx.t('Dependencies', 'Зависимости')} · ${dependencies}` : null, attempts ? `${ctx.t('Attempts', 'Попытки')} · ${attempts}` : null, task.updatedAt ? shortDate(ctx, task.updatedAt, true) : null])}</span></button>`;
}

function boardOverview(ctx, boards, filter) {
  return boards.map(board => {
    const counts = Object.entries(board.counts || {}).filter(([, count]) => valueOf(count) > 0);
    const done = board.counts?.done ?? 0;
    const archived = board.archived ? `<span class="hv-tag">${ctx.esc(ctx.t('Archived', 'В архиве'))}</span>` : '';
    const selected = filter.board === board.slug;
    return `<button type="button" class="hv-project" data-hv-board="${ctx.esc(board.slug)}" aria-pressed="${selected}">
      <strong>${display(ctx, board.name || board.slug)}</strong>${archived}
      ${board.name && board.name !== board.slug ? `<small>${display(ctx, board.slug)}</small>` : ''}
      <small>${ctx.esc(ctx.t('Completed', 'Завершено'))} ${num(ctx, done)} / ${num(ctx, board.total)} · ${ctx.esc(ctx.t('Open', 'Открыто'))} ${num(ctx, board.open)}</small>
      <span class="hv-task-tags">${tags(ctx, counts.map(([key, count]) => `${label(ctx, key)} ${num(ctx, count)}`))}</span>
      ${board.total > 0 ? `<progress value="${done}" max="${board.total}" aria-label="${ctx.esc(ctx.t('Tasks completed', 'Задач завершено'))}"></progress>` : ''}
    </button>`;
  }).join('');
}

function missionView(ctx, filter) {
  const tasks = list(ctx.data.tasks);
  const filtered = latest(tasks, 'updatedAt').filter((row) => match(row, filter, ['status', 'board', 'team', 'project', 'assignee'], [row.id, row.title, row.description, agentName(ctx, row.assignee), row.project, row.team, row.board]));
  const boards = list(ctx.data.boards);
  const boardOptions = new Map(optionsFor(tasks, 'board'));
  for (const {slug, name} of boards) boardOptions.set(slug, name && name !== slug ? `${name} (${slug})` : slug);
  const selectedBoard = boards.find(board => board.slug === filter.board);
  const shown = filtered.filter(task => lane(task.status) !== 'archived' || filter.showArchived || filter.status === 'archived');
  const counts = new Map(lanes.map(([key]) => [key, shown.filter(task => lane(task.status) === key)]));
  const columns = lanes.filter(([key]) => counts.get(key).length || (filter.showEmpty && key !== 'other' && (key !== 'archived' || filter.showArchived)));
  const widths = [['compact', ctx.t('Compact', 'Узкие')], ['standard', ctx.t('Standard', 'Обычные')], ['wide', ctx.t('Wide', 'Широкие')]];
  const width = widths.some(([value]) => value === filter.width) ? filter.width : 'standard';
  const mode = filter.missionLayout || 'columns';
  const layout = [['columns', ctx.t('Columns', 'Колонки')], ['list', ctx.t('List', 'Список')]];
  const board = columns.map(([key, en, ru, tone]) => {
    const items = counts.get(key);
    const cards = items.map(task => missionCard(ctx, task, tasks.indexOf(task))).join('');
    return `<section class="hv-lane hv-tone-${tone}"><header><span aria-hidden="true"></span><h3>${ctx.esc(ctx.t(en, ru))}</h3><small>${items.length}</small></header><div>${cards || `<p class="hv-lane-empty">${ctx.esc(ctx.t('No tasks', 'Нет задач'))}</p>`}</div></section>`;
  }).join('');
  const hasCards = shown.length || (mode === 'columns' && columns.length);
  const cardList = mode === 'list'
    ? `<div class="hv-mission-list">${shown.map(task => missionCard(ctx, task, tasks.indexOf(task))).join('')}</div>`
    : `<div class="hv-board-scroll"><div class="hv-board hv-board-${width}" id="hv-board" data-board="${ctx.esc(filter.board || '')}" tabindex="0" role="region" aria-label="${ctx.esc(ctx.t('Kanban columns', 'Колонки канбана'))}">${board}</div></div>`;
  const boardDetail = ctx.data.boardDetail;
  const notice = boardDetail?.failed ? ctx.t('Board read failed. Showing the available cards.', 'Не удалось прочитать доску. Показаны доступные карточки.')
    : boardDetail?.pending && !boardDetail.rows ? ctx.t('Loading board cards…', 'Загружаются карточки доски…')
    : boardDetail?.partial ? ctx.t('Showing the available portion of this board.', 'Показана доступная часть доски.') : '';
  const emptyList = selectedBoard?.total > 0 && !tasks.some(task => task.board === selectedBoard.slug)
    ? empty(ctx, ctx.t('No cards in the current snapshot', 'В текущем снимке нет карточек'), ctx.t('Board totals are available above.', 'Общие счётчики доски доступны выше.'))
    : dataEmpty(ctx, tasks, ctx.t('No Kanban tasks', 'Нет задач в канбане'), ctx.t('Tasks appear here when a Hermes Kanban source is available.', 'Задачи появятся здесь, когда станет доступен источник канбана Hermes.'));
  const boardTotal = selectedBoard?.total ?? (!filter.board && boards.length ? boards.reduce((total, item) => total + (valueOf(item.total) ?? 0), 0) : null);
  const loaded = filter.board ? tasks.filter(task => task.board === filter.board).length : tasks.length;
  const countLabel = boardTotal === null ? '' : `${ctx.t('Cards in snapshot', 'Карточек в снимке')} ${num(ctx, loaded)} / ${num(ctx, boardTotal)}`;
  return `<div class="hv-page">${toolbar(ctx, filter, ctx.t('Search tasks and assignees…', 'Поиск по задачам и исполнителям…'), [
    select(ctx, filter, 'status', ctx.t('Status', 'Статус'), optionsFor(tasks, 'status', (value) => label(ctx, value))),
    select(ctx, filter, 'board', ctx.t('Board', 'Доска'), [...boardOptions].sort((a, b) => a[1].localeCompare(b[1]))),
    tasks.some(task => task.team) ? select(ctx, filter, 'team', ctx.t('Team', 'Команда'), optionsFor(tasks, 'team')) : '',
    select(ctx, filter, 'project', ctx.t('Project', 'Проект'), optionsFor(tasks, 'project')),
    select(ctx, filter, 'assignee', ctx.t('Assignee', 'Исполнитель'), optionsFor(tasks, 'assignee', (value) => agentName(ctx, value))),
    mode === 'columns' ? select(ctx, {width}, 'width', ctx.t('Column width', 'Ширина колонок'), widths, '') : '',
  ])}${boards.length ? panel(ctx, ctx.t('Kanban boards', 'Доски канбана'), `<div class="hv-projects">${boardOverview(ctx, boards, filter)}</div>`) : ''}
  ${panel(ctx, selectedBoard?.name || filter.board || ctx.t('Task cards', 'Карточки задач'), `<div class="hv-board-options">
    ${segment(ctx, 'missionLayout', mode, layout, ctx.t('Task layout', 'Вид карточек'))}
    ${mode === 'columns' ? toggle(ctx, 'showEmpty', ctx.t('Show empty columns', 'Показывать пустые колонки'), filter.showEmpty) : ''}
    ${toggle(ctx, 'showArchived', ctx.t('Show archived tasks', 'Показывать архивные карточки'), filter.showArchived)}
    ${mode === 'columns' && hasCards ? `<div class="hv-board-navigation"><button type="button" data-hv-board-step="-1" aria-controls="hv-board" aria-label="${ctx.esc(ctx.t('Scroll left', 'Прокрутить влево'))}" title="${ctx.esc(ctx.t('Scroll left', 'Прокрутить влево'))}">←</button><button type="button" data-hv-board-step="1" aria-controls="hv-board" aria-label="${ctx.esc(ctx.t('Scroll right', 'Прокрутить вправо'))}" title="${ctx.esc(ctx.t('Scroll right', 'Прокрутить вправо'))}">→</button></div>` : ''}
    </div>` + (notice ? `<p class="hv-note" role="status">${ctx.esc(notice)}</p>` : '') +
    (hasCards ? cardList : boardDetail?.pending && !boardDetail.rows ? '' : emptyList), shown.length !== loaded
    ? [countLabel, `${ctx.t('Shown', 'Показано')} ${num(ctx, shown.length)}`].filter(Boolean).join(' · ')
    : countLabel)}</div>`;
}

function sum(rows, key) {
  const measured = rows.map((row) => valueOf(row[key])).filter((value) => value !== null);
  return measured.length ? measured.reduce((total, value) => total + value, 0) : null;
}

function chart(ctx, rows, series, unit = '', maxGap = Infinity) {
  const points = rows.filter((row) => Number.isFinite(timestamp(row.at))).sort((a, b) => timestamp(a.at) - timestamp(b.at));
  const values = points.flatMap((row) => series.map(([key]) => valueOf(row[key])).filter((value) => value !== null));
  if (!values.length) return empty(ctx, ctx.t('No chart data', 'Нет данных для графика'), ctx.t('This view needs timestamped measurements.', 'Для графика нужны измерения с указанием времени.'));
  const width = 760;
  const height = 168;
  const left = 69;
  const right = width - 15;
  const top = 13;
  const bottom = height - 24;
  const start = timestamp(points[0].at);
  const end = timestamp(points.at(-1).at);
  const lowest = values.reduce((min, value) => Math.min(min, value), 0);
  const highest = values.reduce((max, value) => Math.max(max, value), lowest + 1);
  const compact = new Intl.NumberFormat(ctx.t('en-US', 'ru-RU'), { notation: 'compact', maximumFractionDigits: 1 });
  const x = (at) => start === end ? (left + right) / 2 : left + ((timestamp(at) - start) / (end - start)) * (right - left);
  const y = (value) => bottom - ((value - lowest) / (highest - lowest)) * (bottom - top);
  const direction = ctx.t('Time', 'Время');
  const activeSeries = series.filter(([key]) => points.some((row) => valueOf(row[key]) !== null));
  const grid = [0, 0.25, 0.5, 0.75, 1].map((fraction) => {
    const value = lowest + fraction * (highest - lowest);
    return `<line x1="${left}" x2="${right}" y1="${y(value)}" y2="${y(value)}"/><text x="${left - 8}" y="${y(value) + 4}" text-anchor="end">${ctx.esc(compact.format(value))}</text>`;
  }).join('');
  const pointStride = Math.ceil(points.length / 36);
  const traces = activeSeries.map(([key, title, tone]) => {
    let firstPoint = true;
    let previous = null;
    let path = '';
    const nodes = points.map((row, index) => {
      const value = valueOf(row[key]);
      if (value === null) {
        previous = null;
        return '';
      }
      const pointX = x(row.at);
      const pointY = y(value);
      const stamp = timestamp(row.at);
      const connected = previous !== null && stamp - previous < maxGap;
      const point = !connected || index % pointStride === 0 || index === points.length - 1;
      path += `${connected ? 'L' : 'M'}${pointX.toFixed(2)} ${pointY.toFixed(2)} `;
      previous = stamp;
      if (!point) return '';
      const tooltip = `${title} · ${num(ctx, value, unit, 2)} · ${shortDate(ctx, row.at, true)}`;
      const tabindex = firstPoint ? 0 : -1;
      firstPoint = false;
      return `<circle cx="${pointX}" cy="${pointY}" r="3.5" tabindex="${tabindex}" role="img" aria-label="${ctx.esc(tooltip)}" data-hv-point="${ctx.esc(tooltip)}"><title>${ctx.esc(tooltip)}</title></circle>`;
    }).join('');
    return `<g class="hv-trace hv-tone-${tone}"><path d="${path}"/>${nodes}</g>`;
  }).join('');
  const legend = series.map(([key, title, tone]) => `<span class="hv-tone-${tone}"><i aria-hidden="true"></i>${ctx.esc(title)}${activeSeries.some(([item]) => key === item) ? '' : ` · ${ctx.esc(ctx.t('unavailable', 'нет данных'))}`}</span>`).join('');
  return `<div class="hv-chart"><svg viewBox="0 0 ${width} ${height}" aria-label="${ctx.esc(series.map(([, title]) => title).join(', '))}"><g class="hv-chart-grid">${grid}<text x="${left}" y="${height - 5}">${ctx.esc(shortDate(ctx, start, true))}</text><text x="${right}" y="${height - 5}" text-anchor="end">${ctx.esc(start === end ? direction : shortDate(ctx, end, true))}</text></g>${traces}</svg><div class="hv-chart-foot"><div class="hv-legend">${legend}${unit ? `<span>${ctx.esc(unit)}</span>` : ''}</div><output class="hv-chart-tip" aria-live="polite"></output></div></div>`;
}

function timeRanges(ctx) {
  return [['1h', ctx.t('1 hour', '1 час')], ['24h', ctx.t('24 hours', '24 часа')], ['7d', ctx.t('7 days', '7 дней')], ['30d', ctx.t('30 days', '30 дней')]];
}

const rangeWindow = {'1h': 3600000, '24h': 86400000, '7d': 604800000, '30d': 2592000000};

function observationRange(filter) {
  return filter.range || '24h';
}

function historyGap(history) {
  const seconds = valueOf(history?.coverage?.bucketSeconds);
  return seconds > 0 ? seconds * 2000 : Infinity;
}

function observationData(ctx, filter) {
  const range = observationRange(filter);
  const data = ctx.data.history;
  if (data?.range === range) return data;
  if (typeof ctx.loadHistory !== 'function') {
    return {range, usage: [], gpus: Object.fromEntries(list(ctx.data.gpus).map((gpu) => [gpu.id, list(gpu.history)])), engine: list(ctx.data.metrics?.history)};
  }
  if (!ctx.demo && ctx.data.access === false && !ctx.loading) return {range, proxyUnavailable: true};
  return null;
}

function observationState(ctx, history) {
  if (!history) return empty(ctx, ctx.t('Loading history', 'Загружается история'), ctx.t('Reading the HCC telemetry store.', 'Читается хранилище телеметрии HCC.'));
  if (history.proxyUnavailable) return empty(ctx, ctx.t('History unavailable', 'История недоступна'), ctx.t('Check the WebUI proxy status in Data sources.', 'Проверьте состояние прокси WebUI в разделе источников данных.'));
  if (history.error) return `<div class="hv-history-status">${empty(ctx, ctx.t('History unavailable', 'История недоступна'), ctx.t('The HCC history request failed.', 'Не удалось получить историю HCC.'))}
    <button type="button" data-hv-history-retry class="hv-inline-action">${ctx.esc(ctx.t('Retry', 'Повторить'))}</button></div>`;
  return '';
}

function observationNote(ctx, history) {
  const dates = [history?.startedAt && shortDate(ctx, history.startedAt, true), history?.lastAt && shortDate(ctx, history.lastAt, true)].filter(Boolean);
  const coverage = history?.coverage;
  const checks = [
    ['bucketSeconds', ctx.t('Interval', 'Интервал'), ctx.t('s', 'с')],
    ['counterResets', ctx.t('Counter resets', 'Сбросы счётчиков')],
    ['scopeChanges', ctx.t('Coverage changes', 'Изменения охвата')],
    ['limitedObservations', ctx.t('Limited observations', 'Неполные наблюдения')],
    ['conflictingSeries', ctx.t('Counter conflicts', 'Конфликты счётчиков')],
  ];
  const notes = dates.length ? [`${ctx.t('HCC collection', 'Сбор HCC')} · ${dates.join(' → ')}`] : [];
  for (const [key, name, unit] of checks) {
    if (valueOf(coverage?.[key]) > 0) notes.push(`${name} · ${num(ctx, coverage[key], unit)}`);
  }
  if (coverage?.sizePrunedBefore) notes.push(`${ctx.t('Older samples pruned', 'Старые замеры удалены')} · ${shortDate(ctx, coverage.sizePrunedBefore, true)}`);
  return notes.length ? `<p class="hv-note">${notes.map((note) => ctx.esc(note)).join(' · ')}</p>` : '';
}

function usageDetails(ctx, row) {
  const raw = [
    [ctx.t('Time', 'Время'), shortDate(ctx, row.at, true)], [ctx.t('Agent', 'Агент'), agentName(ctx, row.agent)],
    [ctx.t('Project', 'Проект'), row.project], [ctx.t('Model', 'Модель'), row.model],
    [ctx.t('Task', 'Задача'), row.task], [ctx.t('Session', 'Сессия'), row.session],
  ];
  return `${fields(ctx, raw)}${fields(ctx, usageDimensions(ctx).map(([key, title, unit]) => [title, num(ctx, row[key], unit, 2)]))}${link(ctx, row.href, ctx.t('Open native session', 'Открыть сессию'))}`;
}

function usageDimensions(ctx) {
  return [
    ['input', ctx.t('Input tokens', 'Входные токены'), ''], ['output', ctx.t('Output tokens', 'Выходные токены'), ''],
    ['cached', ctx.t('Cached tokens', 'Токены из кеша'), ''], ['reasoning', ctx.t('Reasoning tokens', 'Токены рассуждения'), ''],
    ['requests', ctx.t('Requests', 'Запросы'), ''], ['ttftMs', ctx.t('Time to first token', 'Время до первого токена'), ctx.t('ms', 'мс')],
    ['tokensPerSecond', ctx.t('Generation rate', 'Скорость генерации'), ctx.t('tok/s', 'ток/с')],
    ['durationMs', ctx.t('Duration', 'Длительность'), ctx.t('ms', 'мс')], ['contextTokens', ctx.t('Context tokens', 'Токены контекста'), ''],
    ['errors', ctx.t('Errors', 'Ошибки'), ''], ['retries', ctx.t('Retries', 'Повторы'), ''], ['orchestration', ctx.t('Orchestration', 'Оркестрация'), ''],
  ];
}

function usageView(ctx, filter) {
  const usage = list(ctx.data.usage);
  const filtered = latest(usage, 'at').filter((row) => match(row, filter, ['agent', 'project', 'model', 'task', 'session'], [agentName(ctx, row.agent), row.model, row.project, row.task, row.session]));
  const history = observationData(ctx, filter);
  const observed = list(history?.usage);
  const tokenSeries = [
    ['input', ctx.t('Input', 'Вход'), 'accent'], ['output', ctx.t('Output', 'Выход'), 'green'],
    ['cached', ctx.t('Cache', 'Кеш'), 'amber'], ['reasoning', ctx.t('Reasoning', 'Рассуждение'), 'violet'],
  ];
  const tokenTotals = (value, note) => usageDimensions(ctx).slice(0, 5).map(([key, title], index) => stat(ctx, title, num(ctx, value(key)), note, tokenSeries[index]?.[2] || 'accent')).join('');
  const headline = engineStats(ctx, ctx.data.metrics, ['throughput', 'running', 'waiting', 'ttftMs']);
  const perRequest = list(ctx.data.requestMetrics);
  const completed = list(ctx.data.runs).filter(row => row.completedMetrics);
  const attribution = perRequest.length ? requestTable(ctx, perRequest) : `<p class="hv-note">${ctx.esc(ctx.t(
    'The vLLM Prometheus endpoint reports aggregate counters and gauges. It does not expose active request IDs or a mapping to Hermes sessions, agents or Pi jobs. Request-level throughput, TTFT and token attribution are unavailable.',
    'Prometheus vLLM отдаёт агрегированные счётчики и показатели. В них нет ID активных запросов или связи с сессиями Hermes, агентами и заданиями Pi. Скорость генерации, TTFT и токены по запросам недоступны.',
  ))}</p>`;
  const headers = [ctx.t('Last activity', 'Последняя активность'), ctx.t('Scope', 'Агент и контекст'), ctx.t('Model', 'Модель'), ctx.t('Input', 'Вход'), ctx.t('Output', 'Выход'), ctx.t('Requests', 'Запросы'), ''];
  const body = filtered.map((row) => `<tr><td>${ctx.esc(shortDate(ctx, row.at, true))}</td><td><strong>${display(ctx, agentName(ctx, row.agent))}</strong><small>${display(ctx, row.project || row.task || row.session)}</small></td><td>${display(ctx, row.model)}</td><td>${ctx.esc(num(ctx, row.input))}</td><td>${ctx.esc(num(ctx, row.output))}</td><td>${ctx.esc(num(ctx, row.requests))}</td><td><button class="hv-row-action" type="button" aria-label="${ctx.esc(ctx.t('Inspect usage record', 'Открыть запись использования'))}" data-hv-inspect="usage:${usage.indexOf(row)}">↗</button></td></tr>`).join('');
  const records = filtered.length ? `<div class="hv-table-wrap"><table class="hv-table"><thead><tr>${headers.map((title) => `<th>${ctx.esc(title)}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>` : dataEmpty(ctx, usage, ctx.t('No usage records', 'Нет записей об использовании'), ctx.t('Connect a Hermes source with usage telemetry to see measurements here.', 'Здесь появятся измерения из источника телеметрии Hermes.'));
  const observedPanel = observationState(ctx, history) || `<div class="hv-metrics hv-token-stats">${tokenTotals((key) => sum(observed, key), ctx.t('Observed counter increase', 'Измеренный прирост счётчика'))}</div>
    ${chart(ctx, observed, tokenSeries, '', historyGap(history))}${observationNote(ctx, history)}
    <p class="hv-note">${ctx.esc(ctx.t('HCC adds increments between counter samples after collection starts. Each point shows increments in its interval.', 'HCC суммирует приросты между замерами после начала сбора. Каждая точка показывает прирост за свой интервал.'))}</p>`;
  const baseline = history?.baseline || {};
  const baselinePanel = usageDimensions(ctx).slice(0, 5).some(([key]) => valueOf(baseline[key]) !== null)
    ? panel(ctx, ctx.t('Cumulative counters at start of HCC collection', 'Накопленные счётчики на старте сбора HCC'), `<div class="hv-metrics hv-token-stats">${tokenTotals((key) => baseline[key], ctx.t('Initial value', 'Начальное значение'))}</div>`, shortDate(ctx, history?.baselineAt, true))
    : '';
  const unplaced = history?.unplaced || {};
  const unplacedPanel = usageDimensions(ctx).slice(0, 5).some(([key]) => valueOf(unplaced[key]) > 0)
    ? panel(ctx, ctx.t('Counter increases with unknown timing', 'Прирост счётчиков без известного времени'), `<div class="hv-metrics hv-token-stats">${tokenTotals((key) => unplaced[key], ctx.t('Excluded from timed history', 'Не включены в историю по времени'))}</div>`)
    : '';
  return `<div class="hv-page"><div class="hv-stats">${headline}</div>
    ${panel(ctx, ctx.t('Per-request telemetry', 'Телеметрия по запросам'), attribution)}
    ${completed.length ? panel(ctx, ctx.t('Completed Open Agents runs', 'Завершённые запуски Open Agents'),
      `<p class="hv-note">${ctx.esc(ctx.t('Reported by completed Pi tool results. Duration is the whole tool call.', 'Данные из завершённых вызовов Pi. Длительность относится ко всему вызову инструмента.'))}</p>
      <div class="hv-table-wrap"><table class="hv-table"><thead><tr>${[ctx.t('Subagent','Субагент'), ctx.t('Pi job','Задание Pi'), ctx.t('Input','Вход'), ctx.t('Output','Выход'), ctx.t('Cache read','Чтение кеша'), ctx.t('Elapsed','Длительность')]
        .map(title => `<th>${ctx.esc(title)}</th>`).join('')}</tr></thead><tbody>${completed.slice(0, 40).map(row => `<tr><td><strong>${display(ctx, row.name)}</strong><small>${display(ctx, row.model)}</small></td><td>${display(ctx, row.jobId)}</td>
        ${['input','output','cached','durationMs'].map(key => `<td>${ctx.esc(num(ctx, row.completedMetrics[key], key === 'durationMs' ? ctx.t('ms','мс') : ''))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`) : ''}
    <div class="hv-view-switch">${segment(ctx, 'range', observationRange(filter), timeRanges(ctx), ctx.t('Observation period', 'Период наблюдения'))}</div>
    ${panel(ctx, ctx.t('Observed token use', 'Измеренный расход токенов'), observedPanel)}
    ${baselinePanel}${unplacedPanel}
    ${panel(ctx, ctx.t('Cumulative Hermes session usage', 'Накопленные токены сессий Hermes'), `<p class="hv-note">${ctx.esc(ctx.t('Each record shows lifetime session counters. Last activity identifies the record and is independent of when the tokens were used.', 'Строки содержат накопленные счётчики сессий. Дата последней активности относится к записи и не определяет, когда были потрачены токены.'))}</p>
    ${toolbar(ctx, filter, ctx.t('Search usage by agent or task…', 'Поиск по агентам и задачам…'), [
    select(ctx, filter, 'agent', ctx.t('Agent', 'Агент'), optionsFor(usage, 'agent', (value) => agentName(ctx, value))),
    select(ctx, filter, 'project', ctx.t('Project', 'Проект'), optionsFor(usage, 'project')),
    select(ctx, filter, 'model', ctx.t('Model', 'Модель'), optionsFor(usage, 'model')),
  ])}${records}`, `${filtered.length} / ${usage.length}`)}</div>`;
}

function gpuMetric(ctx, name, value, unit, progress, tone) {
  const measured = valueOf(progress);
  const width = measured === null ? 0 : Math.min(100, Math.max(0, measured));
  return `<div class="hv-gpu-metric hv-tone-${tone}"><span>${ctx.esc(name)}</span><strong>${ctx.esc(num(ctx, value, unit, 1))}</strong>${measured !== null ? `<span class="hv-gauge" aria-hidden="true"><i style="width:${width}%"></i></span>` : ''}</div>`;
}

const gpuTones = ['accent', 'violet', 'amber', 'green', 'red'];

function gpuHistory(ctx, history, gpus, filter) {
  const samples = history.gpus && typeof history.gpus === 'object' ? history.gpus : {};
  const ids = [...new Set([...gpus.map((gpu) => String(gpu.id)), ...Object.keys(samples)])];
  if (!ids.length) return empty(ctx, ctx.t('No GPU devices', 'Нет данных об устройствах GPU'), ctx.t('GPU histories appear once the sampler has readings.', 'История появится, когда сборщик получит показания GPU.'));
  const devices = new Map(gpus.map(gpu => [String(gpu.id), gpu]));
  const deviceRows = ids.map((id, index) => {
    const host = devices.get(id)?.host;
    return [id, `GPU ${id}${host ? ` · ${host}` : ''}`, gpuTones[index % gpuTones.length]];
  });
  const hidden = list(filter.hiddenGpu);
  const shown = deviceRows.filter(([id]) => !hidden.includes(id));
  const choices = deviceRows.map(([id, title, tone]) => `<span class="hv-gpu-toggle hv-tone-${tone}">${toggle(ctx, 'hiddenGpu', title, !hidden.includes(id), id)}</span>`).join('');
  const plots = [
    ['utilization', ctx.t('GPU utilization', 'Загрузка GPU'), '%'],
    ['memoryUsed', ctx.t('Used VRAM', 'Занято VRAM'), 'MiB'],
    ['temperature', ctx.t('Temperature', 'Температура'), '°C'],
    ['power', ctx.t('Power', 'Мощность'), ctx.t('W', 'Вт')],
  ].map(([key, title, unit]) => {
    const byTime = new Map();
    const start = Date.now() - rangeWindow[observationRange(filter)];
    for (const [id] of shown) {
      for (const sample of list(samples[id])) {
        const at = timestamp(sample.at);
        if (!Number.isFinite(at) || (ctx.demo && at < start)) continue;
        if (!byTime.has(at)) byTime.set(at, {at});
        byTime.get(at)[`gpu-${id}`] = sample[key];
      }
    }
    const lines = shown.map(([id, name, tone]) => [`gpu-${id}`, name, tone]);
    return panel(ctx, title, chart(ctx, [...byTime.values()], lines, unit, historyGap(history)));
  }).join('');
  return `<div class="hv-gpu-toggles" role="group" aria-label="${ctx.esc(ctx.t('Visible GPUs', 'Отображаемые GPU'))}">${choices}</div>
    ${shown.length ? `<div class="hv-split hv-history-grid">${plots}</div>` : empty(ctx, ctx.t('All GPUs hidden', 'Все GPU скрыты'), ctx.t('Select a device to display its history.', 'Выберите устройство, чтобы увидеть его историю.'))}`;
}

function gpuCard(ctx, gpu, position) {
  const percent = valueOf(gpu.memoryUsed) !== null && valueOf(gpu.memoryTotal) > 0 ? gpu.memoryUsed / gpu.memoryTotal * 100 : null;
  const memory = `${num(ctx, gpu.memoryUsed)} / ${num(ctx, gpu.memoryTotal, 'MiB')}`;
  return `<article class="hv-gpu"><header><span class="hv-gpu-icon" aria-hidden="true">${ctx.icon?.('chip', 18) || '▧'}</span><div><h3>${display(ctx, gpu.name || gpu.id)}</h3><small>GPU ${display(ctx, gpu.id)} · ${ctx.esc(memory)}</small>
    ${gpu.host ? `<small class="hv-gpu-host">${ctx.esc(ctx.t('Host', 'Хост'))} · ${display(ctx, gpu.host)}</small>` : ''}</div><button class="hv-row-action" type="button" data-hv-inspect="gpus:${position}" aria-label="${ctx.esc(ctx.t('Inspect GPU', 'Открыть данные GPU'))}">↗</button></header><div class="hv-gpu-metrics">${gpuMetric(ctx, ctx.t('Utilization', 'Загрузка'), gpu.utilization, '%', gpu.utilization, 'accent')}${gpuMetric(ctx, ctx.t('VRAM usage', 'Использование VRAM'), percent, '%', percent, 'violet')}${gpuMetric(ctx, ctx.t('Temperature', 'Температура'), gpu.temperature, '°C', null, 'amber')}${gpuMetric(ctx, ctx.t('Power', 'Мощность'), gpu.power, ctx.t('W', 'Вт'), null, 'green')}</div></article>`;
}

function gpuDetails(ctx, gpu) {
  return `${fields(ctx, [
    [ctx.t('GPU identifier', 'Идентификатор GPU'), gpu.id],
    [ctx.t('Host', 'Хост'), gpu.host],
    [ctx.t('Utilization', 'Загрузка'), num(ctx, gpu.utilization, '%', 1)],
    [ctx.t('Used VRAM', 'Занято VRAM'), num(ctx, gpu.memoryUsed, 'MiB', 1)],
    [ctx.t('Total VRAM', 'Всего VRAM'), num(ctx, gpu.memoryTotal, 'MiB', 1)],
    [ctx.t('Temperature', 'Температура'), num(ctx, gpu.temperature, '°C', 1)],
    [ctx.t('Power', 'Мощность'), num(ctx, gpu.power, ctx.t('W', 'Вт'), 1)],
  ])}${textBlock(ctx, gpu.detail)}`;
}

function serviceDetails(ctx, service) {
  const detailText = (value) => Array.isArray(value) ? value.join('\n') : value;
  return `${status(ctx, service.status)}${fields(ctx, [
    [ctx.t('Identifier', 'Идентификатор'), service.id],
    [ctx.t('Last update', 'Обновление'), shortDate(ctx, service.updatedAt || service.at, true)],
    [ctx.t('Last successful collection', 'Последний успешный сбор'), shortDate(ctx, service.lastSuccessAt || service.lastSuccessfulAt, true)],
  ])}${section(ctx, ctx.t('Status details', 'Причина статуса'), textBlock(ctx, ctx.t(service.detail, service.detailRu || service.detail)))}
    ${section(ctx, ctx.t('Missing data', 'Отсутствующие данные'), textBlock(ctx, detailText(service.missing)))}
    ${section(ctx, ctx.t('Collection limits', 'Лимиты сбора'), textBlock(ctx, detailText(service.limits)))}
    ${section(ctx, ctx.t('Impact on measurements', 'Влияние на показатели'), textBlock(ctx, detailText(service.impact)))}
    ${section(ctx, ctx.t('Recommended action', 'Что можно сделать'), textBlock(ctx, detailText(service.recommendation)))}
    ${link(ctx, service.href, ctx.t('Open source', 'Открыть источник'))}`;
}

function engineMetrics(ctx) {
  return [
    ['throughput', ctx.t('Generation throughput', 'Скорость генерации'), ctx.t('tok/s', 'ток/с'), 'green', ctx.t('Generation tokens per second across vLLM', 'Выходные токены в секунду по всему vLLM')],
    ['running', ctx.t('Active requests', 'Активные запросы'), '', 'accent', ctx.t('Currently running in vLLM', 'Сейчас выполняются в vLLM')],
    ['waiting', ctx.t('Waiting requests', 'Запросы в очереди'), '', 'amber', ctx.t('Currently queued in vLLM', 'Сейчас ждут в vLLM')],
    ['kvCache', ctx.t('KV cache usage', 'Загрузка KV-кеша'), '%', 'violet', ctx.t('Reported by vLLM', 'По данным vLLM')],
    ['ttftMs', ctx.t('Time to first token', 'Время до первого токена'), ctx.t('ms', 'мс'), 'violet', ctx.t('Mean of recorded TTFT observations', 'Среднее по зарегистрированным наблюдениям TTFT')],
  ];
}

function engineStats(ctx, metrics = {}, keys) {
  const definitions = new Map(engineMetrics(ctx).map((row) => [row[0], row]));
  return keys.map((metric) => {
    const [key, title, unit, tone, note] = definitions.get(metric);
    const missing = valueOf(metrics?.[key]) === null;
    return stat(ctx, title, num(ctx, metrics?.[key], unit, 2), missing ? ctx.t('No vLLM observation in the latest collection', 'В последнем сборе нет наблюдения vLLM') : note, tone);
  }).join('');
}

function engineHistory(ctx, history) {
  const definitions = new Map(engineMetrics(ctx).map((row) => [row[0], row]));
  const rows = list(history.engine);
  return [
    [ctx.t('Generation throughput', 'Скорость генерации'), ['throughput']],
    [ctx.t('Time to first token, mean', 'Время до первого токена, среднее'), ['ttftMs']],
    [ctx.t('KV cache usage', 'Загрузка KV-кеша'), ['kvCache']],
    [ctx.t('Request queue and concurrency', 'Очередь и параллельные запросы'), ['running', 'waiting']],
  ].map(([title, keys]) => {
    const metrics = keys.map((key) => definitions.get(key));
    return panel(ctx, title, chart(ctx, rows, metrics.map(([key, name, , tone]) => [key, name, tone]), metrics[0][2], historyGap(history)));
  }).join('');
}

function requestTable(ctx, rows) {
  const labels = [ctx.t('Request', 'Запрос'), ctx.t('State', 'Состояние'), ctx.t('Session', 'Сессия'), ctx.t('Output tokens', 'Выходные токены'), ctx.t('Generation rate', 'Скорость генерации'), 'TTFT'];
  const body = rows.map((row) => `<tr><td>${display(ctx, row.requestId || row.id)}</td><td>${status(ctx, row.status)}</td><td>${display(ctx, row.session || row.job)}</td><td>${ctx.esc(num(ctx, row.output))}</td><td>${ctx.esc(num(ctx, row.tokensPerSecond, ctx.t('tok/s', 'ток/с'), 1))}</td><td>${ctx.esc(num(ctx, row.ttftMs, ctx.t('ms', 'мс'), 1))}</td></tr>`).join('');
  return `<div class="hv-table-wrap"><table class="hv-table"><thead><tr>${labels.map((name) => `<th>${ctx.esc(name)}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function infrastructureView(ctx, filter) {
  const gpus = list(ctx.data.gpus);
  const services = list(ctx.data.services);
  const sources = list(ctx.data.sources);
  const engine = engineStats(ctx, ctx.data.metrics, ['throughput', 'running', 'waiting', 'kvCache', 'ttftMs']);
  const powerSources = gpus.filter((gpu) => valueOf(gpu.power) !== null);
  const power = num(ctx, sum(powerSources, 'power'), ctx.t('W', 'Вт'), 1);
  const powerNote = powerSources.length ? `${powerSources.length} / ${gpus.length} GPU` : ctx.t('No power measurements', 'Нет замеров мощности');
  const serviceRows = (items, key) => items.map((row, index) => `<button class="hv-service" type="button" data-hv-inspect="${key}:${index}"><span class="hv-service-icon" aria-hidden="true">${ctx.icon?.(key === 'sources' ? 'database' : 'activity', 17) || '◇'}</span><span class="hv-service-main"><strong>${display(ctx, row.label || row.name || row.id)}</strong>${typeof row.detail === 'string' ? `<small>${display(ctx, ctx.t(row.detail, row.detailRu || row.detail))}</small>` : ''}</span>${status(ctx, row.status)}<span class="hv-service-arrow" aria-hidden="true">↗</span></button>`).join('');
  const gpuPanel = panel(ctx, ctx.t('GPU telemetry', 'Телеметрия GPU'), gpus.length
    ? `<div class="hv-gpus">${gpus.map((gpu, index) => gpuCard(ctx, gpu, index)).join('')}</div>`
    : empty(ctx, ctx.t('No GPU samples', 'Нет данных GPU'), ctx.t('No source has reported GPU measurements.', 'Источники пока не передали измерения GPU.')));
  const servicePanel = panel(ctx, ctx.t('Services', 'Сервисы'), services.length
    ? `<div class="hv-services">${serviceRows(services, 'services')}</div>`
    : empty(ctx, ctx.t('No service status', 'Нет статусов сервисов'), ctx.t('Service health depends on the configured Hermes sources.', 'Статусы сервисов зависят от настроенных источников Hermes.')));
  const sourcePanel = panel(ctx, ctx.t('Data sources', 'Источники данных'), sources.length
    ? `<div class="hv-services">${serviceRows(sources, 'sources')}</div>`
    : empty(ctx, ctx.t('No source status', 'Нет статусов источников'), ctx.t('Source health appears after the next successful refresh.', 'Статусы источников появятся после обновления.')));
  const history = observationData(ctx, filter);
  const historyContent = observationState(ctx, history) || `${observationNote(ctx, history)}
    ${panel(ctx, ctx.t('GPU history', 'История GPU'), gpuHistory(ctx, history, gpus, filter))}
    ${panel(ctx, ctx.t('vLLM history', 'История vLLM'), `<div class="hv-split hv-history-grid">${engineHistory(ctx, history)}</div>`)}`;
  return `<div class="hv-page"><div class="hv-stats hv-infra-stats">${engine}${stat(ctx, ctx.t('Total GPU power', 'Суммарная мощность GPU'), power, powerNote, 'green')}</div>
    ${gpuPanel}<div class="hv-view-switch">${segment(ctx, 'range', observationRange(filter), timeRanges(ctx), ctx.t('History period', 'Период истории'))}</div>
    ${historyContent}<div class="hv-split">${servicePanel}${sourcePanel}</div></div>`;
}

const renderers = {
  team: teamView,
  communications: communicationView,
  missions: missionView,
  usage: usageView,
  infrastructure: infrastructureView,
};

const inspectors = {
  agents: [(ctx, row) => row.name || row.id || ctx.t('Agent', 'Агент'), agentDetails],
  piAgents: [(ctx, row) => row.name || row.id || 'Pi', agentDetails],
  runs: [(ctx, row) => row.name || row.title || row.id || ctx.t('Run', 'Запуск'), agentDetails],
  issues: [(ctx, row) => row.name || row.id || ctx.t('Agent', 'Агент'), agentDetails],
  events: [(ctx, row) => row.title || label(ctx, row.kind, kinds), eventDetails],
  communications: [(ctx, row) => row.title || label(ctx, row.kind, kinds), eventDetails],
  tasks: [(ctx, row) => row.title || row.id || ctx.t('Task', 'Задача'), taskDetails],
  usage: [(ctx) => ctx.t('Usage record', 'Запись об использовании'), usageDetails],
  gpus: [(ctx, row) => row.name || row.id || 'GPU', gpuDetails],
  sources: [(ctx, row) => row.label || row.id || ctx.t('Source', 'Источник'), serviceDetails],
  services: [(ctx, row) => row.name || row.id || ctx.t('Service', 'Сервис'), serviceDetails],
};

export function renderView(view, ctx) {
  return Object.hasOwn(renderers, view) ? renderers[view](ctx, ctx.filters(view)) : '';
}

let inspectorSequence = 0;
let releaseInspector;

export function invalidateInspector() {
  inspectorSequence += 1;
  releaseInspector?.();
  releaseInspector = null;
}

function taskHistorySignal(data, ref) {
  const task = list(data.tasks).find(row => taskReference(row.board, row.id)?.key === ref.key);
  const events = [...list(data.events), ...list(data.communications)].filter(item => eventTaskReference(item)?.key === ref.key);
  return JSON.stringify([task?.title, task?.updatedAt, task?.status, task?.assignee, data.taskPreviews?.[ref.key]?.entries,
    events.map(item => [item.id, item.active, item.at, item.kind])]);
}

function mergeTimeline(first, second) {
  const rows = new Map();
  for (const item of [...first, ...second]) {
    rows.set(JSON.stringify([item.at, item.kind, item.source, item.ref, item.text]), item);
  }
  return [...rows.values()];
}

export function openTask(ctx, board, id, task) {
  const ref = taskReference(board || task?.board, id || task?.id);
  if (!ref) return;
  invalidateInspector();
  const sequence = inspectorSequence;
  const initial = task || list(ctx.data.tasks).find(row => taskReference(row.board, row.id)?.key === ref.key);
  let record = {...initial, id: ref.key, board: ref.board};
  const preview = ctx.data.taskPreviews?.[ref.key];
  const previewPayload = Array.isArray(preview?.entries) ? preview : null;
  const history = {mode: 'all', limit: TASK_HISTORY_PAGE, loading: false, failed: false, incomplete: false,
    payload: previewPayload, preview: Boolean(previewPayload), cursor: null, hasOlder: false};
  let signal = taskHistorySignal(ctx.data, ref);
  let refreshPending = false;
  let retryRefresh = false;
  const title = () => record.title || ref.id;
  const dialog = ctx.detail(title(), `<div class="hv-task-heading">${taskHeading(ctx, record)}</div>
    <section class="hv-task-history hv-detail-section" aria-label="${ctx.esc(ctx.t('Task timeline', 'История задачи'))}"></section>
    <details class="hv-task-details hv-detail-section"><summary>${ctx.esc(ctx.t('Task details', 'Подробности задачи'))}</summary><div></div></details>`);
  const timeline = dialog?.querySelector('.hv-task-history');
  const details = dialog?.querySelector('.hv-task-details > div');
  if (!timeline || !details) return;
  dialog.scrollTop = 0;

  const isCurrent = () => sequence === inspectorSequence && dialog.open && dialog.contains(timeline);
  const drawHeading = () => {
    const heading = dialog.querySelector('#hcc-inspector-title');
    if (heading) heading.textContent = title();
    dialog.querySelector('.hv-task-heading').innerHTML = taskHeading(ctx, record);
  };
  const drawTimeline = () => {
    const scroll = dialog.scrollTop;
    const current = timeline.contains(ctx.root.activeElement) ? ctx.root.activeElement : null;
    timeline.innerHTML = taskTimeline(ctx, history, record);
    for (const control of timeline.querySelectorAll('[data-hv-task-scope]')) {
      control.onclick = () => {
        history.mode = control.dataset.hvTaskScope;
        history.limit = TASK_HISTORY_PAGE;
        drawTimeline();
      };
    }
    const retry = timeline.querySelector('[data-hv-task-retry]');
    if (retry) retry.onclick = () => loadHistory(retryRefresh);
    const more = timeline.querySelector('[data-hv-task-more]');
    if (more) more.onclick = () => {
      const count = history.payload.entries.filter(item => history.mode === 'all' || (item.active === true) === (history.mode === 'active')).length;
      history.limit += TASK_HISTORY_PAGE;
      if (count < history.limit && history.cursor) void loadHistory();
      else drawTimeline();
    };
    if (current) {
      const scope = timeline.querySelector(`[data-hv-task-scope="${history.mode}"]`);
      (current.hasAttribute('data-hv-task-more') && !more?.disabled ? more || scope : scope)?.focus({preventScroll: true});
    }
    dialog.scrollTop = scroll;
  };
  async function loadHistory(refresh = false) {
    if (history.loading) return;
    if (!ref.board || typeof ctx.taskHistory !== 'function') {
      history.failed = true;
      drawTimeline();
      return;
    }
    const cursor = refresh ? null : history.cursor;
    history.loading = true;
    history.failed = false;
    drawTimeline();
    try {
      const payload = await ctx.taskHistory(ref.board, ref.id, cursor);
      if (!isCurrent()) return;
      if (!Array.isArray(payload?.entries)) throw new Error('Invalid timeline');
      const entries = payload.entries.filter(item => item && typeof item === 'object');
      const next = typeof payload.next_cursor === 'string' && payload.next_cursor !== cursor ? payload.next_cursor : null;
      const keepOlder = refresh && history.hasOlder;
      if (!keepOlder) history.cursor = next;
      if (cursor) history.hasOlder = true;
      history.incomplete ||= list(payload.source_limits).length > 0 || (payload.truncated === true && !next);
      const prior = list(history.payload?.entries);
      // Refresh only the newest window. Keep previously loaded rows beyond that window
      // and the cursor that can continue from their oldest entry.
      const before = entries.reduce((minimum, item) => Math.min(minimum, timestamp(item.at) || 0), Infinity);
      const retained = cursor ? prior : keepOlder ? prior.filter(item => timestamp(item.at) <= before) : [];
      history.payload = {...payload, entries: mergeTimeline(retained, entries)};
      history.preview = false;
      if (!cursor) {
        record = {...record, title: payload.title || record.title, status: payload.status || record.status,
          assignee: Object.hasOwn(payload, 'assignee') ? payload.assignee : record.assignee};
        drawHeading();
      }
    } catch {
      history.failed = true;
      retryRefresh = refresh;
    } finally {
      history.loading = false;
      if (isCurrent()) {
        drawTimeline();
        if (refreshPending) {
          refreshPending = false;
          void loadHistory(true);
        }
      }
    }
  }
  const drawDetails = (notice = '') => {
    details.innerHTML = notice + taskDetails(ctx, record);
    bindInspector(details, ctx);
    details.querySelector('[data-hv-task-detail-retry]')?.addEventListener('click', loadDetails);
  };
  let detailRequest = 0;
  async function loadDetails(quiet = false) {
    const request = ++detailRequest;
    if (typeof ctx.taskDetail !== 'function') {
      drawDetails();
      return;
    }
    if (quiet !== true) drawDetails(`<p class="hv-detail-loading" role="status">${ctx.esc(ctx.t('Loading Kanban details…', 'Загружаются подробности Kanban…'))}</p>`);
    try {
      const value = await ctx.taskDetail(ctx.demo ? ref.id : ref.key);
      if (!isCurrent() || request !== detailRequest) return;
      if (!value || typeof value !== 'object') throw new Error('Invalid task');
      record = {...record, ...value};
      drawHeading();
      drawDetails();
      if (ctx.demo || history.failed) drawTimeline();
    } catch {
      if (!isCurrent() || request !== detailRequest) return;
      drawDetails(`<div class="hv-detail-loading"><p role="status">${ctx.esc(ctx.t('Kanban details are unavailable.', 'Подробности Kanban недоступны.'))}</p>
        <button type="button" class="hv-inline-action" data-hv-task-detail-retry>${ctx.esc(ctx.t('Retry details', 'Повторить загрузку подробностей'))}</button></div>`);
    }
  }
  const refreshOnSnapshot = ({detail: data}) => {
    if (!data || !isCurrent()) return;
    const next = taskHistorySignal(data, ref);
    if (next === signal) return;
    signal = next;
    void loadDetails(true);
    if (history.loading) refreshPending = true;
    else void loadHistory(true);
  };
  if (!ctx.demo && ref.board) {
    ctx.root.addEventListener?.('hcc:snapshot', refreshOnSnapshot);
    releaseInspector = () => ctx.root.removeEventListener?.('hcc:snapshot', refreshOnSnapshot);
  }
  void loadHistory();
  void loadDetails();
  dialog.querySelector('[data-inspector-close]')?.focus({preventScroll: true});
}

function bindInspector(scope, ctx) {
  for (const button of scope.querySelectorAll('[data-hv-inspect]')) {
    const [key, position] = button.dataset.hvInspect.split(':');
    if (!Object.hasOwn(inspectors, key)) continue;
    const rows = key === 'runs' ? teamRecords(ctx.data).history : key === 'issues' ? teamRecords(ctx.data).issues : list(ctx.data[key]);
    const row = rows[Number(position)];
    if (!row) continue;
    const identity = row.id ?? [row.session, row.agent, row.model, row.task, row.at].filter((value) => value != null).join('/');
    if (!button.id && scope.matches('.hcc-content')) button.id = `hv-inspect-${key}-${identity || position}`;
    button.addEventListener('click', () => {
      if (key === 'tasks') openTask(ctx, row.board, row.id, row);
      else openInspector(ctx, key, row);
    });
  }
  for (const button of scope.querySelectorAll('[data-hv-task]')) {
    const id = button.dataset.hvTask;
    button.addEventListener('click', () => openTask(ctx, undefined, id));
  }
}

function openInspector(ctx, key, row) {
  invalidateInspector();
  const [title, contents] = inspectors[key];
  const dialog = ctx.detail(title(ctx, row), contents(ctx, row));
  if (dialog) {
    dialog.scrollTop = 0;
    bindInspector(dialog, ctx);
    if (!dialog.contains(ctx.root.activeElement)) dialog.querySelector('[data-inspector-close]')?.focus({preventScroll: true});
  }
}

export function bindView(view, ctx) {
  const scope = ctx.root.querySelector('.hcc-content');
  if (!scope || !Object.hasOwn(renderers, view)) return;
  const rendered = {...ctx, data: ctx.data};
  const filter = ctx.filters(view);
  if (['usage', 'infrastructure'].includes(view) && typeof ctx.loadHistory === 'function') {
    const range = observationRange(filter);
    if (ctx.data.history?.range !== range) void ctx.loadHistory(range);
    scope.querySelector('[data-hv-history-retry]')?.addEventListener('click', () => ctx.loadHistory(range, true));
  }
  for (const control of scope.querySelectorAll('[data-hv-filter]')) {
    const key = control.dataset.hvFilter;
    if (key === 'query') {
      const refreshResults = (event) => {
        filter.query = control.value;
        filter.teamLimit = 50;
        if (event.isComposing) return;
        const {selectionStart, selectionEnd, selectionDirection} = control;
        ctx.update();
        const refreshed = ctx.root.querySelector('.hcc-content [data-hv-filter="query"]');
        refreshed?.focus({preventScroll: true});
        refreshed?.setSelectionRange(selectionStart, selectionEnd, selectionDirection);
      };
      control.addEventListener('input', refreshResults);
      control.addEventListener('compositionend', refreshResults);
    } else {
      control.addEventListener('change', () => {
        filter[key] = control.value;
        filter.teamLimit = 50;
        if (key === 'board') filter.boardScroll = 0;
        ctx.update();
      });
    }
  }
  for (const button of scope.querySelectorAll('[data-hv-choice]')) {
    button.addEventListener('click', () => {
      const {hvChoice: key, hvValue: value} = button.dataset;
      if (button.getAttribute('aria-pressed') === 'true') return;
      filter[key] = value;
      if (key === 'teamScope') Object.assign(filter, {status: '', kind: '', teamLimit: 50});
      if (key === 'channel') Object.assign(filter, {kind: '', agent: '', session: '', board: ''});
      ctx.update();
    });
  }
  for (const control of scope.querySelectorAll('[data-hv-toggle]')) {
    control.addEventListener('change', () => {
      const key = control.dataset.hvToggle;
      if (key === 'hiddenGpu') {
        const hidden = new Set(list(filter.hiddenGpu));
        if (control.checked) hidden.delete(control.value);
        else hidden.add(control.value);
        filter.hiddenGpu = [...hidden];
      } else {
        filter[key] = control.checked;
      }
      ctx.update();
    });
  }
  for (const button of scope.querySelectorAll('[data-hv-board]')) {
    button.addEventListener('click', () => {
      filter.board = filter.board === button.dataset.hvBoard ? '' : button.dataset.hvBoard;
      filter.boardScroll = 0;
      ctx.update();
      const current = [...ctx.root.querySelectorAll('[data-hv-board]')].find(item => item.dataset.hvBoard === button.dataset.hvBoard);
      current?.focus({preventScroll: true});
    });
  }
  scope.querySelector('[data-hv-more]')?.addEventListener('click', () => {
    filter.teamLimit = (filter.teamLimit || 50) + 50;
    ctx.update();
  });
  bindInspector(scope, rendered);
  for (const point of scope.querySelectorAll('[data-hv-point]')) {
    const tip = point.closest('.hv-chart')?.querySelector('.hv-chart-tip');
    if (!tip) continue;
    const show = () => { tip.textContent = point.dataset.hvPoint; };
    const hide = () => { tip.textContent = ''; };
    point.addEventListener('pointerenter', show);
    point.addEventListener('pointerleave', hide);
    point.addEventListener('focus', show);
    point.addEventListener('blur', hide);
    point.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'ArrowLeft' ? point.previousElementSibling : point.nextElementSibling;
      if (!next?.hasAttribute('data-hv-point')) return;
      point.setAttribute('tabindex', '-1');
      next.setAttribute('tabindex', '0');
      next.focus();
    });
  }
  const board = scope.querySelector('#hv-board');
  if (board) {
    const arrows = [...scope.querySelectorAll('[data-hv-board-step]')];
    const updateArrows = () => {
      const end = board.scrollWidth - board.clientWidth;
      for (const arrow of arrows) arrow.setAttribute('aria-disabled', String(arrow.dataset.hvBoardStep === '1' ? board.scrollLeft >= end - 1 : board.scrollLeft <= 1));
    };
    for (const arrow of arrows) {
      arrow.addEventListener('click', () => {
        if (arrow.getAttribute('aria-disabled') === 'true') return;
        board.scrollBy({left: Number(arrow.dataset.hvBoardStep) * board.clientWidth * 0.75});
      });
    }
    board.scrollLeft = filter.boardScroll || 0;
    board.addEventListener('scroll', updateArrows, {passive: true});
    const resize = typeof ResizeObserver === 'function' ? new ResizeObserver(updateArrows) : null;
    resize?.observe(board);
    updateArrows();
    return () => {
      resize?.disconnect();
      if ((filter.board || '') === board.dataset.board) filter.boardScroll = board.scrollLeft;
    };
  }
}
