# HCC — handoff (пауза по владельцу, 2026-12-01 ~04:30 MSK)

Разработка HCC приостановлена по директиве владельца. Документ — точка передачи
другому исполнителю. Никаких новых задач/проверок до возобновления.

## Состояние кода (сохранено, всё закоммичено)

- Sidecar/live-репо: `~/.hermes/webui/.hermes-command-center/live`, HEAD `f1b92d2`
  (v3: board-scoped счётчики, task-history route, activity-таксономия, live tree),
  рабочее дерево чистое. Раньше: 84a4678, 36330ee, f64f8a0, 604f41c.
- UI/extension-репо: `~/.hermes/webui/extensions/hermes-command-center`, HEAD `181f78a`,
  релиз **0.3.2**, дерево чистое. Ключевые: 5e2ef46 (объединение Team+Graph), f1afee4
  (live reporting tree), 8191b84, 56915d7, 9fd7165.
- Ранг-контракт: `docs/HCC-REDESIGN.md` (коммит 876f42c) — закон приёмки, 8 требований +
  сценарий dept-demo. Спецификация данных: OBSERVABILITY-SPEC.md.
- Прод: sidecar-юнит `hermes-command-center` (:17882) на HEAD live; расширение 0.3.2
  активно в WebUI :8787.

## Незакрытые дефекты (браузерная приёмка Lead 2026-12-01 04:15, ПРОВАЛЕНА)

Карточка **t_fd57bf33 (pixel, UI, blocked)** — R1-d1:
1. ярусная иерархия (лид→сотрудники→jobs под владельцем) вместо веера;
2. анимация направленного потока на активных рёбрах (сейчас 0/14 анимированы);
3. drawer задачи не закрывается и перекрывает Comms/Infrastructure;
4. правый край Mission Control обрезан без скролла;
5. Current task под сотрудником пуст при живой работе;
6. дёрганье счётчика «active»;
7. единая хронологическая лента задачи (коммент+делеги+wake+статусы) + фильтр
   активное/история вместо текущих разрозненных секций.

Карточка **t_d36b9ab6 (atlas, данные, blocked)** — R2-d1:
1. current task↔kanban-карточка не связаны в /employee/snapshot;
2. делегирования Hermes→Pi не в comms-ленте и не в edges (kind=delegate, job id);
3. Mission Control: dept-hcc «10/10» при 15 в kanban.db, capyhub (16/16) не показан,
   «Hermes Kanban 23/23» неопознаваем — все счётчики 1:1 из kanban.db по доскам;
4. host (.123) не проставлен в gpu[];
5. нестабильность activity state (переходы active→unknown между тиками).

Доказательства: скриншоты `~/.hermes/browser_screenshot_{3a69f9ef,d51c6916,b880b98e,00755cb5,f49bf24e,1d6bcbc1}.png`.

## Что осталось запущенным на паузе

- Pi-джоб `pb-20261201T011530Z-b9bbd1` (pixel, R1-d1) — досидит до завершения
  намеренно (безопасное сохранение, вносит коммиты по R1-d1); после wake пикселю
  предписано только `[bind пауза]`-комментарий, новых делегирований нет.
- Worker Atlas остановлен (до запуска новой Pi-задачи); карточки обе blocked с причиной PAUSE.

## Возобновление

1. разморозить t_fd57bf33 / t_d36b9ab6 (комментарий Lead + unblock/ready);
2. порядок: R2-d1 (данные) → R1-d1 (UI поверх);
3. приёмка — браузерный сценарий dept-demo по HCC-REDESIGN.md (рецепт browser-приёмки
   в скилле hermes-bot-department «HCC browser acceptance»), не API и не тесты.
