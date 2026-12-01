# Hermes Command Center — handoff ветки `hermes-dept-handoff`

В ветке `codex/live-department` находится HCC 0.4.0. Основной экран «ИТ-департамент»
показывает руководителя и 14 сотрудников. Карточка задачи открывает общую хронологию
Kanban, Pi и субагентов. Контракты карты, истории и счётчиков досок приведены в
[спецификации наблюдаемости](docs/OBSERVABILITY-SPEC.md).

## Исходное состояние 0.3.2

Ветка содержит актуальные исходники HCC (frontend + sidecar) на 2026-12-01, состояние
после паузы разработки по владельцу. Приёмка 0.3.2 не пройдена; список незакрытых
дефектов — внизу. Разработка/проверки в этой ветке не велись: только перенос исходников.

## Структура

- `web/`, `extension.json`, `manifest.json` — frontend (расширение Hermes WebUI, релиз 0.3.2).
- `sidecar/` — backend-обслуживатель (read-only наблюдатель: kanban DB, pi-bridge state,
  session-jsonl, vLLM metrics; никаких записей никуда, кроме собственного snapshot).
- `tests/` — френд-тесты (`.mjs`, Node harness) + `tests/sidecar/` (pytest).
- `docs/HCC-REDESIGN.md` — закон-спека приёмки (8 требований, сценарий демо).
- `docs/OBSERVABILITY-SPEC.md` — контракт данных snapshot.
- `docs/HANDOFF-DEFECTS.md` — дефекты.
- `deployment.example.json` — шаблон конфигурации sidecar (реальный `deployment.json`
  приватный, в ветку не входит).

## Рабочие копии на сервере (источники этой ветки)

| Компонент | Путь | Ветка/HEAD |
|---|---|---|
| frontend | `/home/hermes/.hermes/webui/extensions/hermes-command-center` | master `181f78a` (0.3.2) |
| sidecar | `/home/hermes/.hermes/webui/.hermes-command-center/live` | master `889d847` |
| доска задач/дефектов | Hermes kanban board `dept-hcc` (карточки `t_fd57bf33`, `t_d36b9ab6`) | — |

## Порядок развёртывания

1. Frontend: содержимое `web/` + `extension.json` + `manifest.json` → в
   `~/.hermes/webui/extensions/hermes-command-center/`; перезагрузка WebUI не обязательна
   (расширение статическое), достаточно hard-refresh страницы.
2. Sidecar: содержимое `sidecar/` → в рабочий каталог live-копии; скопировать
   `deployment.example.json` → `deployment.json`, подставив реальные `python`,
   `unit_path`, `vllm_origin` (http-адрес vLLM с GPU-хостов), `gpu_ssh_user`.
3. `systemctl --user restart hermes-command-center` — юнит systemd (`--user`).
4. Проверка: `curl http://127.0.0.1:17882/health`; UI — в Hermes WebUI, раздел
   Command Center (проксирует sidecar токеном `token-v1`, токен лежит в
   `~/.hermes/webui/sidecar-auth/`, в репозиторий не входит).

## Как принимать (обязательный сценарий)

Не API и не тесты: реальный браузер + живой WebUI + маленькая межагентная задача
(создать пару карточек на kanban-доске: сотрудник A оставляет вопрос сотруднику B;
B делегирует долгий Pi-джоб). На живом экране проверить: иерархию лид→14 сотрудников→
Pi-джобы→субагенты, анимированные передачи, строку задачи/состояние/длительность под
сотрудником, историю по клику, различие активных/исторических связей, счётчики 1:1 с
kanban.db, сохранность GPU/vLLM-мониторинга. Детали: docs/HCC-REDESIGN.md.

## Незакрытые дефекты — кратко (полные тела: docs/HANDOFF-DEFECTS.md)

Frontend (карточка `t_fd57bf33`):
1. ярусная иерархия вместо веера; 2. нет анимации потока на активных рёбрах;
3. drawer задачи не закрывается и перекрывает другие вкладки; 4. правый край Mission
Control обрезан; 5. Current task пуст у занятого сотрудника; 6. дёрганье счётчика
active; 7. нет единой хронологической ленты задачи с фильтром активное/история.

Данные sidecar (карточка `t_d36b9ab6`):
1. current task не связан с kanban-карточкой; 2. делегирования Hermes→Pi не в comms
и edges; 3. счётчики Mission Control не сходятся с kanban.db, capyhub скрыт;
4. в gpu[] нет host; 5. activity state нестабилен (active↔unknown).
