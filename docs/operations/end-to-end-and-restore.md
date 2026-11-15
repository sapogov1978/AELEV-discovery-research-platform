# Сквозная проверка и restore-drill

Runbook отделяет воспроизводимость локального запуска от полного доказательства продукта. `./drp up` проверяет инфраструктуру, API, UI и владельческие публикации без внешних compute providers; полный Discovery cascade требует отдельно допущенных provider releases и не может быть объявлен пройденным по одному health check.

## Чистая установка

1. На машине без прежних DRP volumes клонировать точный commit, проверить prerequisites из README и выполнить `./drp up`.
2. Сохранить commit SHA, OS/architecture, версии Docker/Compose, время начала/окончания и вывод `./drp status` без secret values.
3. Войти как локальный оператор, открыть шесть экранов в нормативном порядке и подтвердить, что model-dependent роли явно недоступны, а не ложно `ONLINE`.
4. Проверить `./drp down`, повторный `./drp up` и сохранение прежних credentials/volumes без пересоздания.

## Полный поток

1. Подготовить точную policy и research scope, active CZDS grant либо утверждённый immutable temporary zone file и закреплённые model releases.
2. Передать zone file только через Zone Ingestion и сохранить event ID, digest и revision.
3. Для Zone, Base, Advance и Deep Screening сохранить входной event, owner inbox/outbox, terminal state, timestamps и точный release/config digest.
4. Подтвердить Research Package по package ID, version, provenance links и digest; прямой переход между стадиями либо чтение чужого storage является провалом.
5. Повторить тот же вход и доказать idempotency без второй канонической версии или двойного учёта.

## Restore-drill

1. Для каждого owner store создать штатную зашифрованную копию и зафиксировать последний подтверждённый checkpoint до инъекции.
2. В изолированном новом volume восстановить точную generation, schema head, counts/digests, inbox/outbox и recovery history; production volume не используется как цель испытания.
3. Запустить только read-only verification, затем bounded owner smoke. `RESUME` не входит в restore proof и требует отдельного решения.
4. Измерить фактические RPO и RTO от timestamps/checkpoints, зафиксировать потерянные либо неизвестные элементы; `0` без независимого доказательства запрещён.
5. Уничтожение временного стенда выполняется только после сохранения отчёта; канонические данные и исходные backup не удаляются.

## Критерий результата

Доказательство считается положительным только при точном commit/image digest, чистой исходной среде, terminal результате всех обязательных шагов, отсутствии secret material в отчёте и измеренных RPO/RTO. Пропущенный compute provider, registry, внешний issuer, restore либо stage обозначается `NOT_RUN` и оставляет соответствующие ворота открытыми.
