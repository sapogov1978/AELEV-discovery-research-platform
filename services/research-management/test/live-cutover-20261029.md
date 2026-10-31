# Переключение локальной установки 2026-10-29

Проверка подтверждает физическое переключение самостоятельных `policy-management` и `discovery-scope` в Compose-группу `aelev_research_management` по ADR-0176 без изменения предметных контрактов, канонических данных или recovery-бюджета.

## Резервные доказательства до переключения

Проверенные копии сохранены локально в `/tmp/aelev-research-management-cutover-20261029`; они не входят в Git и не содержатся в образах.

| Файл | SHA-256 |
| --- | --- |
| `policy-management.before.dump` | `145d3af9dceb6de8bed778284e54ed8afdeb33fe9c58bdf3e8c8a9ef959beb79` |
| `discovery-scope.before.dump` | `c3ea0c71b9ab03387951060e6e2c550a33029a538967ae3fc761e24311c2fef0` |
| `recovery-state.before.json` | `59a587ac364431d21775d8cb6456ebe809a847de65768f32f8cf3148d6bc42cb` |

Неотслеживаемые старые `.env`, secrets, виртуальные окружения, UI-сборки и кэши перенесены в `old-worktrees` внутри той же резервной папки. 617 MiB эксплуатационного `policy-management/runtime`, включая историю ротаций, перенесены в `services/research-management/policy-management/runtime` и остаются исключёнными из Git.

## Сохранность данных

Повторно подключены прежние точные тома `aelev-policy-management_database-data`, `aelev-policy-management_status-data`, `aelev-policy-management_telemetry-data`, `aelev-discovery-scope_database-data`, `aelev-discovery-scope_status-data` и `aelev-discovery-scope_telemetry-data`.

| Владелец | Alembic | Каноническое состояние | Outbox backlog |
| --- | --- | --- | --- |
| Policy Management | `20261014_0007` | 1 версия, 1 `ACTIVE` | 0 `PENDING`; 5354 прежних `PUBLISHED` сохранены |
| Discovery Scope | `20261028_0001` | revision 2, `INTERNET_AND_USER_LIST`, list version 3, 4 active sites | 0 неопубликованных |

## Runtime и восстановление

В общей группе работают 15 постоянных ролей: 9 Policy Management и 6 Discovery Scope; все имеют `running/healthy`. `http://127.0.0.1:18087/readyz` и `http://127.0.0.1:18187/readyz` вернули `ready`, UI на портах 18088 и 18089 вернули `ok`. Старые контейнеры проектов `aelev-policy-management` и `aelev-discovery-scope` отсутствуют.

Финальная длительная проверка выявила ложный `unhealthy` outbox: периодическая проба каждый раз создавала новый Python/SQLAlchemy-процесс и при нагрузке превышала пятисекундный timeout, хотя владельческий heartbeat оставался `ONLINE` и backlog был нулевым. Проба заменена на freshness-проверку закрытого heartbeat-файла того же outbox-процесса в tmpfs без Python и сети; после выкладки пять последовательных циклов завершились с `ExitCode=0`, `FailingStreak=0`. Затем отдельный серверный процесс PostgreSQL завершился с кодом 2: контейнер БД не перезапускался и не был OOM-killed, PostgreSQL прервал соединения, выполнил WAL recovery и вернулся через 12 секунд, но прежний outbox завершился с `OperationalError`. Recovery правильно запустил тот же контейнер и записал attempts 1; запись сохранена как фактическая история. Outbox исправлен: process-local liveness отделена от DB readiness, повреждённый пул отбрасывается, а соединение с обязательной проверкой схемы неограниченно повторяется раз в 5 секунд без выхода процесса. Outbox, API и status publisher согласованно обновлены до одного image `sha256:9103120e53147e37cdbbe4d123a38bfa9510edea2e995b5d23c08a584a29e5fe`; PostgreSQL, UI и telemetry sender не пересоздавались. Все три новые инкарнации переданы Recovery, outbox сохранил attempts 1, API и status publisher — attempts 0.

Recovery history девяти целей Policy Management перенесена точным relocation с сохранением attempts: `localization-consumer=1`, `translation-consumer=1`, `telemetry-sender=11`, остальные цели равны 0. Шесть целей Discovery Scope зарегистрированы с attempts 0. После отдельного proof-bound release все 15 целей имеют `automatic=true`, `blocked=false`, `code=HEALTHY`; старых ключей Policy/Scope в журнале нет. `timer-status` вернул `RECOVERY_TIMER_ACTIVE` для прежнего `com.aelev.recovery.ce2caefb6b740573`.

Первая попытка общей композиции закрыто остановилась до создания контейнеров из-за пересечения новой приватной сети с прежней. Владельческие сети получили стабильные физические имена и явный external-режим; повторный запуск использовал прежние сети. Созданная первой попыткой пустая сеть `aelev_research_management_policy-management-telemetry` была проверена как `{}` по списку контейнеров и удалена без данных.

## Проверки исходников

- `python3.13 -m py_compile` для `recovery.py`, `recovery_cli.py` и `recovery_host.py` — успешно;
- recovery unit tests — 95 passed, 1 skipped;
- Research Management composition — 5 passed;
- Discovery Engine composition — 14 passed;
- полный Policy Management pytest в закреплённом Docker test image — успешно, ожидаемые Kafka integration tests пропущены;
- Discovery Scope — 17 pytest, Ruff, Pyright без ошибок, 6 UI tests и production build — успешно.

Platform UI требует access token для чтения `/api/modules`; в этой проверке подтверждены healthy собственные status publishers обоих владельцев и готовность самой Platform UI, но защищённое операторское представление без токена не обходилось.
