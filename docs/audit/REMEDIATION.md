# Состояние устранения замечаний архитектурного аудита

Документ не заменяет [заключение аудитора](DRP-architect-conclusion.md) и не меняет его оценки. Он связывает замечания F-01…F-10 с внесёнными controls, исполняемыми проверками и оставшимися внешними доказательствами. Статус `CLOSED_BY_CODE` означает закрытие репозиторного дефекта, `PARTIAL` — наличие контроля при незавершённом внешнем доказательстве, `OPEN_EXTERNAL` — действие на чистом или production-подобном стенде ещё не выполнено.

| Finding | Статус | Что сделано | Что остаётся |
|---|---|---|---|
| F-01 CI не исполняет полный test/security контур | PARTIAL | Исчерпывающий реестр 28 Python и 7 UI проектов, matrix tests/build, lock integrity, dependency audits, SAST, secret scan, quickstart, coverage и Trivy/SBOM семи UI-образов | расширить image scan на backend/infra images; release signing и registry admission |
| F-02 нет clean-machine E2E и restore drill | OPEN_EXTERNAL | Добавлен [единый runbook](../operations/end-to-end-and-restore.md) с критериями evidence и запретом фиктивного прохода | выполнить полный cascade с model stations и restore каждого owner store на чистом стенде, измерить RPO/RTO |
| F-03 нет threat/SLO/capacity/tenant модели | PARTIAL | Добавлены [модель угроз](../security/threat-model.md), [форма SLI/SLO](../operations/service-objectives.md), [capacity/chaos model](../operations/capacity-and-resilience.md) и [single-owner tenancy](../architecture/26-tenancy.md) | зафиксировать численные цели площадки и результаты load/chaos drills |
| F-04 остаточные identity исходного проекта | CLOSED_BY_CODE | Standalone defaults и network E2E используют `drp.local`; активных SPIFFE URI исходного trust domain нет. `AELEV_*` остаётся только совместимым техническим префиксом env/schema и не является trust identity | постепенная alias-migration префиксов может выполняться совместимо отдельными владельческими изменениями |
| F-05 неявный runtime user | CLOSED_BY_CODE | UI и Keycloak фиксируют non-root UID; `tools/check_container_security.py` требует non-root final user либо точное проверяемое исключение с причиной | rootless MinIO/PostgreSQL требует отдельной migration volume/bootstrap и не маскируется текущим изменением |
| F-06 SPIRE helpers монтируют Docker socket | PARTIAL | До первого Docker call требуется одноразовое root-equivalent approval; helpers получили `network=none`, `no-new-privileges`, cap drop и process limits; runtime socket не получает | полное удаление socket возможно только через отдельный ограниченный host API/authorization proxy и требует ADR |
| F-07 неполная supply-chain доказательность | PARTIAL | CI actions и Node/Nginx build-входы UI закреплены SHA/digest; UI image scan/SBOM привязан к фактическому image ID, 67 High/Critical прежнего Platform UI устранены обновлением системных пакетов; [supply-chain policy](../security/supply-chain.md) | backend/infra SBOM/image scan, подпись release/admission и очистка неактивных vendor artifacts по owner release |
| F-08 Bandit medium findings | PARTIAL | Bandit 1.8.6 закрепляет каждую из 92 Medium-находок по пути, правилу и SHA-256 кода; новая находка, дубликат, High, пустой отчёт или ошибка анализатора блокируют CI. Отрицательные тесты доказывают запрет замены старой находки новой при том же количестве | завершить индивидуальный security review и уменьшать baseline владельческими исправлениями; наличие baseline не означает отсутствие риска |
| F-09 неизвестно покрытие recovery-модулей | PARTIAL | Измерены строки/ветви `recovery.py` (78.12%/68.35%), `recovery_cli.py` (92.57%/83.33%) и `recovery_host.py` (81.67%/64.29%); 363 теста прошли, один внешний пропущен. Отдельный CI gate проверяет пороги каждого модуля и сохраняет JUnit/coverage JSON | расширять покрытие оставшихся ветвей; выполнить внешний fault-injection drill |
| F-10 совпадающие номера ADR | CLOSED_BY_CODE | Добавлен [канонический namespace](../adr/CANONICAL.md): `DRP-ADR-NNNN` для product-local решений, исходный `ADR-NNNN` для исторической серии; принятые ADR не переписаны | новые ссылки должны использовать однозначное имя |

## Ворота выпуска

| Gate | Текущее состояние | Условие закрытия |
|---|---|---|
| G0 — repository/CI | PARTIAL | удалённый workflow проходит все matrix jobs; для точных release images приложены scan/SBOM/signature evidence |
| G1 — clean E2E и restore | OPEN_EXTERNAL | чистая установка, полный zone→package flow, idempotent replay и restore drills с измеренными RPO/RTO |
| G2 — эксплуатационная зрелость | PARTIAL | утверждены численные SLO, capacity headroom и результаты chaos profiles на целевой площадке |
| G3 — identity и ADR навигация | CLOSED_BY_CODE | `drp.local` и канонические ADR aliases проходят repository gates |

Проект нельзя объявлять полностью прошедшим аудит, пока G0–G2 не подкреплены внешними evidence. Репозиторные controls делают отсутствие этих evidence видимым и воспроизводимым, но не подменяют фактический прогон.
