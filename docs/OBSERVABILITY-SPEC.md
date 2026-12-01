# OBSERVABILITY-SPEC: наблюдаемость департамента в HCC

Принципы: только ЧТЕНИЕ существующих событий (БД Kanban, файлы Pi Bridge, sessions.json,
логи). Никаких вторых оркестраторов, демонов-сборщиков и LLM-вызовов. HCC сохраняет
все текущие панели (GPU, vLLM, topology, history) — работай ДОПОЛНЕНИЕМ, не заменой.
UI-ориентир: agentteams.live (живой граф команды: узлы-агенты со статусами, рёбра
делегирования, лента активности, трата токенов по задачам; красный = stuck).

## Источники (readonly)
- Kanban: `~/.hermes/kanban/boards/<slug>/kanban.db` + default `~/.hermes/kanban.db`
  (таблица tasks: title/body/status/assignee/comments-события: worker_result, [bind ...]).
- Pi jobs: `~/.local/state/pi-bridge/jobs/*/job.json` (status, origin.profile, wake.routed/
  delivered, delivery, pi_thinking, timestamps, watchdog.state/last_activity_age_s) и logs/*.
- Сессии/токены: `~/.hermes/sessions/sessions.json` (input_tokens, output_tokens,
  total_tokens, cost_status per profile:session key), файлы сессий при необходимости.
- Активность: `~/.hermes/profiles/<p>/logs/agent.log` (mtime + последние tool-строки),
  `/proc/<pid>/cmdline` потомков воркеров (текущая команда), sessions.json active_turn_token.
- Reasoning: profile config `agent.reasoning_effort` + `pi_thinking` джоба.

## Контракт snapshot v2 (sidecar /snapshot, обратно совместимо: старые ключи не трогать)
- `agents[]`: + `reasoning`, `tokens:{in,out,total,updated_ts}`, `state`:
  `idle|working|waiting_pi|blocked|stalled|unknown` (выводится: active turn / blocked card /
  waiting на Pi job / нет новых записей agent.log > stall_window_s при активном назначении).
- `edges[]` типы: `delegate` (делегатор→карточка: фактический создатель `createdBy`, иначе автор
  самого раннего внешнего `[bind ...]`; self-loop делегатор==assignee не выпускается),
  `pi_job` (profile→Pi job, из origin.profile),
  `handoff` (комментарий-возврат [bind ...]), `dm` (message_agent, если событие читается —
  иначе тип опционален).
- `pi_jobs[]`: job_id, profile, board/task (из task_preview `[kanban:...]`), status,
  pi_thinking, queue/wait/run длительности, wake.routed, delivery.attempted, watchdog.
- `tasks[]`: board, id, title, status, assignee, createdBy, pi_jobs[], артефакты (пути из результатов),
  история событий (comments с ts), `returned_for_rework: bool`.
- `employee/<name>` (новый endpoint `/employee/<name>`): текущая задача (board,id,title),
  запускаемая команда (cmdline потомка или «Pi: job …»), длительность текущего шага,
  `last_progress_ts` (последняя activity-запись), tokens, reasoning, открытые карточки.
- `stalls[]`: {kind: card|pi_job|session|worker, id, profile, since_ts, reason}
  (порог stall_window_s по умолчанию: worker 900s, pi_job — watchdog.stalled-state,
  card in_progress без событий 1800s). Пороги — в конфиг HCC, не хардкод.
- Фильтры: query `?board=<slug>&profile=<name>` для /snapshot — фильтрация сервером,
  AND-семантика, без фильтра — всё.
- v2.1 добавляет `boards[]` и `communications[]` (см. ниже); старые ключи не изменены.

## UI (extension hermes-command-center, новый tab «Команда»)
- Граф: узел Lead в центре, 14 сотрудников; цвет/форма = state (working пульсирует,
  stalled красный), толщина ребра = активность. Клик по узлу → боковая панель: поля
  /employee + список его карточек и Pi jobs со статусами (кликабельно → детали).
- Лента событий справа: тикеры карточек/delegations/wake/returns (сортировка по ts, newest first).
- Верхняя панель: фильтр по проекту (доска) и сотруднику; бейдж «stalled: N» → открывает stalls.
- Полные тексты результатов Pi (из job result files) раскрываются по клику без обрезки.
- GPU/vLLM/прежние view — без изменений.

## Таксономия состояний исполнителя (added 2026-11-29, owner requirement)
Каждый исполнитель (Hermes-профиль, Pi-джоб и вложенный Pi-субагент) имеет activity:
`{state, detail, since_ts, last_progress_ts, nested: [...]}` — ровно один state из:
- `generating` — открыт inference-стрим исполнителя (ESTAB-сокет к LLM-endpoint из
  его PID, растущий bytes_received) ИЛИ vLLM /metrics num_requests_running>0 в
  сочетании с activity по session-jsonl за последние секунды. detail: endpoint/model.
- `processing_context` — CPU-активность процесса, рост session-jsonl, но без
  открытого inference-сокета (инструментальные результаты/сборка запроса).
- `executing_command` — у PID есть дочерний НЕ-pi процесс: detail=cmdline,
  since_ts=старт дочернего (длительность).
- `waiting_subagent` — дочерний pi-процесс (вложенный субагент из
  ~/.pi/agent/sessions/**/subagents/*.jsonl), родитель без own-стрима; nested[]
  показывает рекурсивно состояния детей.
- `waiting_inference_slot` — bridge job.json queue.state=queued (позиция/класс)
  или vLLM num_requests_waiting>0 при пустом собственном сокете.
- `waiting_external` — ESTAB/SYN-SENT сокеты к не-endpoint-хостам, блокировка в
  syscall с сетевым ожиданием, ожидание approve/clarify (из session-jsonl).
- `suspected_stall` — pi-bridge watchdog state∈{suspected,stalled} ИЛИ нет
  last_progress_ts-продвижения > N минут при живом процессе (порог в конфиг HCC).
- `unknown` — нет достоверных данных (PID нет, файлов нет) — показывать честно.
last_progress_ts — max(mtime session-jsonl, последней tool/turn-записи, runner.log).
time-in-state = now - since_ts последнего перехода. Источники только программные
(/proc, ss, sqlite/JSON read-only, vLLM /metrics), ноль токенов. GPU-данные HCC —
с LLM-сервера .123 (4×3090), не локальный GPU. UI: на узле значок state + время в
состоянии; клик — nested-дерево субагентов.

## Snapshot v2.1: счётчики досок и лента коммуникации (added 2026-11-29, owner requirement)

Два новых ключа добавлены аддитивно; ни один из прежних не изменился.

### `boards[]` — единственный источник ответа на «сколько сделано»

`tasks[]` — окно свежести, а не перепись: максимум `MAX_TASKS` (180) карточек, не
более `MAX_TASKS_PER_BOARD` (100) с одной доски, отсортированных по `updated_at`.
Доска, чьи карточки устарели или не влезли в лимит, исчезает из `tasks[]` целой
пачкой, поэтому «сколько сделано» из неё не вычисляется в принципе. `boards[]`
считает карточки отдельно от окна:

```
boards[] = [{
  slug, name, archived,
  counts: {<status>: n},   // SELECT status, COUNT(*) FROM tasks GROUP BY status
  total: sum(counts.values()),
  open:  n по статусам, которые ещё не завершили жизнь карточки
}]
```

- `counts` — результат `GROUP BY status` по всей доске, без collection-cap: он
  остаётся точным, когда бы доска ни перестала попадать в `tasks[]`. Статусы вне
  `TASK_STATUSES` суммируются в `unknown`, так что одна мусорная строка не
  обнуляет счётчик; не-целочисленный или отрицательный `COUNT(*)` даёт 0.
- `open` — все статусы кроме `done` и `archived` (`OPEN_STATUSES`) плюс
  `unknown`: всё, что диспетчеру ещё нужно двигать.
- Архивная доска (tombstone `board.json` c `archived: true`) остаётся в
  `boards[]` с `archived: true` и точными счётчиками, но её карточки в `tasks[]`
  не читаются: доска не перестаёт существовать от архивирования.
- `name` берётся из `board.json` (`display_text`, одна строка, `BOARD_NAME_LIMIT`
  = 120 знаков); без метаданных или при пустом значении — slug. Нечитаемый
  `board.json` не перечёркивает остальные доски: запись пропускается и
  поднимает `limited`. Неправильная схема или недоступная БД — та же судьба:
  записи в `boards[]` нет, источник `kanban` становится `partial`.

При выборе доски Mission Control запрашивает `GET /kanban/board?slug=<slug>` через
авторизованный прокси HCC. Ответ включает те же счётчики и до 100 карточек этой
доски. Интерфейс показывает число полученных карточек и общее число на доске.
При неполной выборке ответ содержит `truncated` и причины в `limits`.

### `communications[]` — «кто кому написал», чего нет ни в одной карточке

Лента показывает свежие записи первыми. `collect_comms` читает комментарии карточек
и сигналы пробуждения Pi Bridge. `team_communications` добавляет этапы заданий
и вызовы субагентов. Нативные Pi-события в `events[]` связываются с той же передачей
по идентификатору, поэтому на карте она отображается один раз.

```
communications[] = [{
  id, channel: "communication", kind, at,
  from, to, from_id?, to_id?, job_id?, body, title, thread, task, board, profile, source
}]
```
- `kind` комментария: `message` — обычный текст; `[bind …]`-комментарии
  классифицируются по глаголу после `[bind`: `готово` → `result`,
  `возврат` → `feedback`, `wake` → `wake`, `делегирован` → `delegation`, любой
  другой `[bind …]` (приёмка, проверка, takeover…) → `delegation`.
- `from` у комментария содержит записанного автора. Для обычного сообщения получателем
  служит первый явный `@профиль`. Для передачи через `[bind делегирован …]` получателя
  задаёт идентификатор Pi-задания из заголовка. При отсутствии адресата `to` равно
  `null`. При сопоставлении события Pi поля `from_id` и `to_id` указывают на узлы
  конкретного сотрудника, задания или субагента согласно данным Bridge и транскрипта.
- `task`/`thread` — адрес карточки-адресата `board:task`, `board` — доска: по ним
  работает `?board=`. У Bridge-события карточка и доска берутся из ссылки
  `[kanban:<board>/<task>]` в тексте задания, если она там есть, иначе `null`.
  `body` комментария — сам текст; `body` Bridge-события — синтетическая сводка
  (`Pi job <id> wake <profile> (<status>)`). `title` — метка `kind`.
- `at` — ISO8601 UTC (`created_at` комментария; `delivery.at`, иначе
  `finished_at`/`updated_at` задания). `id` уникальны: `<board>:<task>:c<rowid>` и
  `wake:<job_id>`.
- `body` проходит `display_text` (400 знаков, одна строка). Комментарий, в котором
  кроме секрета ничего нет, выходит с `body: null` — заглушка цензуры не должна
  выглядеть как содержательное сообщение.
- Окна и лимиты: события не старше `WINDOW_SECONDS` (7 суток), не более
  `MAX_COMMS_EVENTS` (120) событий, `MAX_COMMENTS_TOTAL` (400) комментариев,
  `MAX_COMMENTS_PER_BOARD` (300) с доски и `MAX_WAKE_JOBS` (80) каталогов
  заданий (`enumerate_jobs` отдаёт их newest-first по mtime `job.json`); тело
  комментария SQLite отдаёт как `substr(body, 1, 2048)` (`COMMENT_SCAN_CHARS`).
  Что-то пропущено → `partial`; ни доски, ни заданий не прочитано → `unavailable`.
- `boards[]` и `communications[]` не участвуют в байтовом усечении
  `encode_snapshot` (в отличие от `tasks[]`/`events[]`): иначе счётчики пропадали
  бы ровно под тем давлением, из-за которого они и нужны. Оба списка ограничены
  на сборке, поэтому бюджет `MAX_SNAPSHOT_BYTES` они могут лишь сжать за счёт
  остальных списков.
- `?board=` теперь сужает и `boards[]` (остаётся одна запрошенная запись с
  полными счётчиками), и `communications[]`; `?profile=` сужает
  `communications[]` по автору/origin-профилю.
- Новые `kind` не плодят рёбра топологии: `derive_edges` строит `dm`-рёбра только
  из `kind == "message_agent"`, а карточные `[bind …]`-комментарии уже дают
  `handoff`-рёбра из `tasks[].comments`.

## Snapshot v3: иерархия, типизированные рёбра, история карточки (added 2026-11-30, owner requirement)

`GET /snapshot` получает `snapshot_version: 3`; все ключи v2/v2.1 сохранены дословно,
старый UI продолжает читать тело. Сборка — `sidecar/team.py` (граф) и
`sidecar/taskhistory.py` (история), маршрут — `sidecar/server.py`.

### Узлы `agents[]`
- У каждого узла добавлены `parent` (id узла-родителя или `null`) и `depth` (0 у лида).
  Иерархия фактическая, из свидетельств сессий: lead → сотрудники, сотрудник → его
  Pi-джобы, Pi-сессия и сабагент → свой джоб. Обход цепочки ограничен
  `MAX_PARENT_CHAIN` (16); цикл в цепочке не замыкает родство (`parent` становится `null`).
- `kind: "pi_job"` — по узлу на каждую запись `pi_jobs[]` (newest-first, компактная
  запись джоба); `kind: "subagent"` — ≤`MAX_SUBAGENTS_PER_JOB` (10) на джоб и
  ≤`MAX_SUBAGENT_NODES` (60) всего, только если родительский `pi_job` попал в тело.
  Зеркальные узлы (`MIRROR_NODE_KINDS`) при усечении оплачиваются источником `team`,
  а не `hermes`, и уходят раньше настоящих профилей; оплачиваются по тому, чем они
  являются, а не по источнику записи, из которой скопированы — иначе `subagent`-узел
  попадал в окно `pi` (идентичность у него общая с run-записью), укладывался в его
  конец и исчезал целиком, пока породившие его джобы оставались в теле.
- Узлы рисуются ровно в том количестве, какое тело может подтвердить: `pi_job`-узлы
  берутся из переживших усечение `pi_jobs[]` (два списка, усечённые одной долей байтов,
  сохраняют одно *число* записей, но не те же *записи* — 18 узлов рядом с 18 строками о
  других джобах хуже, чем меньше и тех и других), а `subagent` — только для джоба,
  узел которого нарисован. Тело, усечённое по байтам, не показывает половину дерева.
- Узлы джоба и сабагента несут `jobId`: родитель сабагента — `pi_job:<jobId>` узла, а
  не общий префикс идентичности (идентичность сабагента — его собственный транскрипт,
  `subagent:<sha>`, к id джоба отношения не имеет).
- Родитель `pi_job`-узла — `profile:<profile>` из `origin.profile`; если моста к профилю
  в источниках нет, владелец доказывается лентой: `[bind … <job_id>]` в комментарии
  карточки (делегатор = автор) или живой Pi-сессией этого джоба (`resolve_job_owners`,
  поле `profile_source`: `bridge` | `kanban` | `session`). Ни одно свидетельство не
  указало владельца — узел остаётся корнем с `profile: null` (так устроено у
  webui-джобов: `origin` хранит chat_id/platform/ui_session_id и не хранит профиль).
- Жизненный цикл: `state_since`, `state_duration_s`, `last_progress_at`,
  `last_progress_age_s` — из `activity.since_ts` / `activity.last_progress_ts` того же
  прохода таксономии; нет evidence → `null`, возраст никогда не отрицательный
  (часы источника впереди snapshot-момента читаются как «только что»). Профили получают
  их из activity-прохода, зеркала — из активности джоба (`sync_activity`).

### Рёбра `edges[]` (≤`MAX_EDGES` = 200, `from != to`)
```
edges[] = [{from, to, kind, type, active, at, task_id, detail}]
```
- `kind`: `task` — человек → карточка (фактическая передача: `createdBy`, иначе автор
  самого раннего чужого `[bind …]`; делегатор = исполнитель → ребра нет);
  `message` — автор комментария → упомянутый `@профиль` (или `message_agent`-событие);
  `delegate` — профиль → `pi_job:<job_id>`; `wake` — `pi_job:<job_id>` → разбуженный
  профиль.
- `type` — зеркало для v2-читателя: `handoff`, `dm`, `pi_job`; у `wake` — `null`, потому
  что v2 не знал направления «джоб будит человека», а обратная стрелка читалась бы как
  «джоб принадлежит человеку». `derive_edges()` — проекция `graph_edges()` без рёбер с
  `type: null`; имя v2 входит в идентичность ребра, поэтому `delegate`- делегирование
  карточки и `handoff`-bind сосуществуют, как в v2.
- Для связи назначения или делегирования `active` отражает состояние карточки или
  джоба. Для сообщения и доставленного пробуждения учитывается время события.
  На карте анимация передачи действует при возрасте события от 0 до 45 секунд
  (верхняя граница исключена). `at` содержит время UTC или `null`, `task_id` —
  ссылку `board:task` или `null`. В `detail` записана подпись связи.
- Концы ребра — id узлов графа: `profile:<name>`, `card:<board>:<task>`,
  `pi_job:<job_id>`, `wake:<profile>`, `user`. Голого имени профиля в `edges[]` нет
  (`_endpoint()`); `derive_edges()` для v2-читателя снимает `profile:` (`v2_endpoint()`),
  поэтому `communications`/`links` читаются ровно как в v2. Ребро не рисуется, если
  конец — человек вне ростера (`roster[]`): карточку мог создать служебный автор
  (`auto-decomposer`), узла под него snapshot не выдумывает. `live_edges(edges, nodes,
  cards)` выкидывает рёбра, чей record-конец не попал в тело (усечение, `?board=`,
  `?profile=`) — как `links` у усечённых узлов; человек задаётся id узла, поэтому висячих
  рёбер не остаётся.

### История карточки (`sidecar/taskhistory.py`)
- Авторизованный `GET /task/history?board=<slug>&id=<task_id>` возвращает последнюю
  страницу истории. Внутри страницы записи идут от старых к новым. Значение
  `next_cursor` передаётся как параметр `cursor` для загрузки более ранней страницы.
  Ответ различает неизвестную доску и карточку (`404`), неверные параметры дают `400`.
- Запись содержит `at, kind, actor, target, text, source, active, ref`. История
  объединяет события и комментарии Kanban, этапы Pi и доставку wake, а также
  подтверждённые вызовы и ответы субагентов из транскрипта соответствующего задания.
  Для комментария без адресата поле получателя остаётся пустым. Текст сохраняет
  переносы строк, ограничение 16 384 символа помечается `text_truncated`.
  Ограничения чтения источников отражаются в `source_limits`.
- `history` в snapshot — превью ≤8 самых свежих карточек из `tasks[]` (`newest_at`),
  ≤10 записей и ≤40 KiB на карточку, ключ — `board:task`; превью карточки, которой нет в
  `tasks[]`, не существует (`set(history) ⊆ tasks[].id`). `truncated: true` — окно срезано.

### Бюджет
- `MAX_OUTPUT_EVENTS` 250 → 140, `MAX_OUTPUT_USAGE` 800 → 400.
- `encode_snapshot` сначала оплачивает байты `history`, потом делит остаток между
  списками источников (бинарный поиск по доле, усечённый источник → `partial`): превью,
  которое ждало бы «что останется», не попадало бы в тело вовсе. Если даже минимальная
  доля не оставляет места превью, уходит `history`, а записи, знакомые v2-читателю,
  остаются; если не помещается и фиксированный конверт — 503 `snapshot_exceeds_size_budget`
  (тот же ответ, если карточка в `/task/history` не влезает в бюджет).
- `HISTORY_TIME_LIMIT` = 3 с и на превью в snapshot, и на `/task/history` (на живых
  данных сборка 8 превью занимает 0,3 с).
- Усечённое тело чинит дерево (`team.settle_parents`): `parent` — обещание, что читатель
  держит этот узел, поэтому узел, чей родитель не попал в тело, показывается корнем
  фрагмента (`parent: null`, `depth` пересчитан по показанной цепочке). Записи самого
  snapshot при этом не переписываются — починенные узлы возвращаются копиями, и то же
  тело можно закодировать заново уже с целым деревом.
- Окно `pi` не пустеет целиком: живая Pi-сессия — единственный в теле ответ на «кто
  сейчас выполняется», а записей в этом окне обычно две-три, и доля списка такой длины
  не оставляет ни одной. Одна (самая свежая) запись остаётся, как остаётся датчик, а
  источник всё равно помечен `partial`.

## Telegram (отдельный маленький патч Pi Bridge)
- Проследить путь текста результата до Telegram; обеспечить полную доставку длинных
  сообщений чанками (лимит Telegram 4096, реза по словам, нумерация «i/n») на том слое,
  где это штатно (если Hermes-платформа не чанкует webhook-доставку — чанковать в
  bridge deliver, с тестом). Карточка Kanban и WebUI-сессия получают полный текст как сейчас.

## Acceptance
- C1 (sidecar): pytest новых collector-тестов зелёные; /snapshot отдаёт поля v2 на живых
  данных; фильтрация работает; unit-тесты stall-логики; `systemctl --user restart
  hermes-command-center` — панель GPU/vLLM не сломалась (сравнить /snapshot до/после:
  старые ключи сохранены).
- C2 (extension): tab рендерится в WebUI, граф из ≥15 узлов, клик-панель, фильтры, лента;
  ручная проверка скриншотом/DOM; сборка/установка extension по его существующему манифесту.
- C3 (bridge): сообщение >4096 доставлено целиком (E2E-проверка на живом роуте с
  throwaway-текстом в тестовый чат НЕ делать; достаточно: юнит-тесты чанков + integration
  тест mock-транспорта + один реальный прогон jobs без реального TG, где транспорт
  подменён). Ничего в wake.json/delivery-логике f58c73d не менять.
- C4 (snapshot v2.1): целевые тесты `tests/test_kanban_v2.py` и `tests/test_comms.py`
  зелёные; `/snapshot` на живых данных отдаёт `boards[]` с точными `GROUP BY`
  счётчиками (в т.ч. для досок, целиком выпавших из `tasks[]`) и
  `communications[]` не длиннее 120 событий newest-first; `?board=` сужает оба
  списка, старые ключи snapshot не изменились.
- C5 (snapshot v3): `tests/test_team_v3.py` зелёные (весь набор — 116 тестов на
  `/home/hermes/.hermes/hermes-agent/venv/bin/python`); живой `/snapshot` на реальных
  данных отдаёт `snapshot_version: 3`, иерархию (`depth` = `parent.depth + 1`), зеркала
  `pi_jobs[]` один-в-один, рёбра четырёх видов и 8 превью истории ≈40 KiB внутри
  500 KiB (self-check `/tmp/hcc_v3_selfcheck.py`, 0 падений). Sidecar не
  перезапускался: живой :17882 до перезапуска v3 не отдаёт; `wake.json` и
  `env_snapshot` не читались.
- Общий регламент: только релевантные целевые тесты, полные suite НЕ запускать.
  Каждый коммит — атомарный. НЕ трогать ~/.hermes/config.yaml, wake.json, профили Hermes.
