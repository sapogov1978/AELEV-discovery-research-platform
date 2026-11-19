# Production-ready: цель и порядок исполнения

Цель создана по поручению владельца 19 ноября 2026 Europe/Belgrade. Область — Translation Provider, Advance Provider, Deep Provider, Platform Infrastructure и Discovery Research Platform; головной AELEV исключён. Завершение означает доказанный допуск программного продукта в согласованной области, а не наличие исходников, успешный push либо health отдельного контейнера.

## Шесть обязательных результатов

| № | Результат | Критерий завершения |
|---|---|---|
| 1 | Полный запуск через общий установщик | Все выбранные runtime-роли и зависимости готовятся и запускаются публичными владельческими процедурами; доставляются отдельные credentials, SPIRE/PKI, OIDC, egress grants и ресурсы; каждая роль/реплика может размещаться независимо |
| 2 | Прикладной допуск провайдеров и сквозной проход | Действующая политика и небольшая реальная зона проходят перевод, Base, Advance и Deep; сохранены реальные документы, точные запросы/ответы, provenance и переходы владельческих очередей |
| 3 | Достоверные операторские интерфейсы | UI и метрики сверены с фактическим состоянием; потеря связи и восстановление видимы; авторизация и предусмотренный Swagger/OpenAPI проверены на работающей системе |
| 4 | Восстановление цепочки | Проверены применимые crash/replay, повторная доставка, leases/offsets/outbox, backup/restore и длительный прогон; уже доказанные компонентные механизмы переиспользуются с точной границей evidence |
| 5 | Допуск окончательных артефактов | Exact-source audit/security gates, принятый профиль безопасности, image/source bindings и независимый verifier относятся к окончательным версиям |
| 6 | Выпуски и чистая установка | После допущенных провайдеров выпускаются инфраструктура и DRP, обновляются locks; чистый checkout автоматически устанавливает полную систему и подтверждает повтор/восстановление |

Оба режима используют одни сетевые контракты. Local размещает всё на одном физическом компьютере; distributed следует явному inventory. Физическая многоузловая приёмка остаётся в [TODO-MVP](../../TODO-MVP.md) и не блокирует текущий допуск. Независимость ролей и реплик сохраняется по [DRP-ADR-0015](../adr/20261113-0015-independent-component-placement.md). Принятый стек, Kafka-only domain transport, канонические данные, история и границы владельцев сохраняются. Успешный запуск не выдаёт `RESUME`; рабочее переключение и canonical queue activity требуют соответствующей явно разрешённой области.

## Обязательный цикл каждого действия

1. Проверить CHANGELOG, Git history, применимые ADR и актуальные evidence: было ли это сделано ранее и к каким точным версиям относится результат.
2. До изменения предъявить конкретный scope, ожидаемый проверяемый результат, ссылки на официальную и внутреннюю документацию и прогноз времени.
3. Проверить совместный scope на конфликты и регрессии: ownership, transport/endpoints, configuration/secret permissions, storage/identity, versions, lifecycle, observability, repeat/recovery и release bindings. При конфликте изменить подход и план. Если за три итерации совместимый подход не выбран, остановить зависимую реализацию и провести интервью с вопросами и предложениями. Успех отдельного теста не отменяет найденный конфликт.
4. Реализовать совместимый подход и выполнить значимые проверки зелёной фазы. Отрицательные случаи, необходимые для контракта, входят в проверку. Сбой не объявлять PASS и не обходить gate.
5. При успешной проверке сохранить точные результаты и границы доказательства, обновить CHANGELOG/документацию/graph и перейти к следующему незакрытому пункту. Новый дефект получает новый предварительный scope; повторная реализация уже закрытого механизма не является самостоятельной целью.

Правило суточного пересмотра подхода сохраняется; создание этой цели не начинает новый 24-часовой интервал. Текущий ранее установленный срок — 19 ноября 2026, 11:42:27 UTC / 12:42:27 Europe/Belgrade. Разовые предыдущие пропуски не переносятся на следующие интервалы.

## Уже подтверждено

- Три подписанных component release закреплены в [первом installer scope](installer-scope-20261116.md); их component evidence не подменяет functional-owner admission и общий E2E.
- [Полный инфраструктурный clean-room](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/9ae915f22f8da12d0146fa05747d0efd439ea14f/docs/audit/full-local-2d597d8-20261118.md) подтвердил 12 функций exact functional source `2d597d8`, не последующих изменений целиком.
- [Общий SQL workflow](owner-sql-workflow-20261118.md) подтвердил шесть native builds, 12 private workspaces, 16 canonical tasks/replay и шесть heads. Этот блок не повторяется без новой причины.
- [Защищённый Kafka-профиль](https://github.com/sapogov1978/AELEV-platform-infrastructure/blob/9ae915f22f8da12d0146fa05747d0efd439ea14f/kafka/test/network-profile-result-20261118.md) подтвердил native mTLS/ACL, опубликованный endpoint, publisher probe, restart/restore. Полный publisher/runtime и прикладной consumer workflow этим не закрыты.
- [Prepared workflow](prepared-workflow-20261116.md), [private inputs](platform-owner-inputs-20261117.md), [readiness gates](platform-runtime-gates-20261117.md) и [SPIRE bootstrap reuse](platform-bootstrap-reuse-20261117.md) уже существуют. Новый общий установщик использует их публичные interfaces.

## Первый исполнительный блок

Прогноз, объявленный до реализации: 10–15 минут на эту карту и 60–90 минут на native Kafka owner-workflow qualification. История `db06e6f`, `024d600`, `d080c33`, `3792fcd`, `9ae915f` и исходный `dfc9ac4` проверена до изменения; шесть topic-provisioners уже входят в catalog 86 исследовательских ролей. Первое действие добавляет проверочный сценарий, не вторую реализацию подготовки topics или брокера.

Сценарий использует действующий [workflow API](../api/platform-workflow.md), шесть canonical owner recipes и существующий network broker profile. Отдельные deployment/runtime identities и минимальные topic ACL проверяются реальным клиентом. Клиенты используют published/advertised endpoint с другой bridge network; Kafka не получает DRP resource catalog. Replay обязан сохранять target receipts и topic identities/configuration. Неправильные credentials/hostname/права и configuration drift должны закрыто отказывать. Private evidence и временная PKI остаются вне Git; cleanup проверяет provenance до первого удаления. OpenAI, canonical `RESUME` и production switch не входят в этот блок.

Официальные основания: [Kafka 3.9 TLS/PEM](https://kafka.apache.org/39/security/encryption-and-authentication-using-ssl/), [principals и ACL](https://kafka.apache.org/39/security/authorization-and-acls/), [librdkafka TLS/configuration](https://docs.confluent.io/platform/current/clients/librdkafka/html/md_CONFIGURATION.html), [Compose merge](https://docs.docker.com/reference/compose-file/merge/). Exact-source, owner boundaries, receipt replay и запрет неподтверждённого cleanup — правила продукта; они не выдаются за требования Apache или Docker.

Предварительная совместная проверка выявила конфликт operator-owned source files и UID `10001`; пять native Linux OS cases подтвердили его до изменения поведения. Вариант 2 использует существующий SQL handoff pattern PMS для раздельных offline admin/runtime identities с ключами `0600`, а Scope/Deep подключают собственную объявленную secret group для `0640`. SDK permissions не ослабляются. Прогноз уточнения до реализации — 30–45 минут плюс общий native workflow. Каталог сохраняет 48 runtime IDs и получает две owner operation (итого 40); это подготовка credentials, а не новые постоянные сервисы.

Первый общий native trial выполнил обе PMS identity-задачи, затем остановился на Compose profile coupling: зависимость unprofiled роли от `provision`-preparer оказалась invalid при выключенном профиле. Исходный FAIL и cleanup сохранены. Вариант 3 оставляет подготовку в явном workflow DAG по существующему SQL pattern и убирает только новые автоматические `depends_on`; до повтора проверяется default model без wildcard. Прогноз до коррекции — 10–15 минут. Это третья итерация подхода; новый архитектурный конфликт останавливает блок для интервью.

Первый блок завершился [native PASS](owner-kafka-workflow-20261119.md): шесть provisioners, две identity-задачи, 21 topic, replay и 12 ACL denials. Это Kafka-фаза пункта 1; весь пункт ещё открыт. Следующая область — остальные inputs/identity/dependencies runtime-ролей, затем полный подготовленный запуск.

## Следующий этап Base

Base получил [native component PASS](base-operator-network-20261119.md) по [заранее закреплённому плану](base-operator-network-plan-20261119.md): canonical API/UI/sender с собственной SQL и раздельными networks, HTTPS/JWT/SSE/Swagger HTTP routes, TLS failures, реальный supervised scrape и loss/recovery. Published sender принял четыре signal kinds по mTLS, сохранил 14 pending records/22 851 bytes после restart; отсутствующий Gateway явно оставил full-delivery gate открытым. 453 host/438 actual native image tests прошли с отдельным учётом skips, 175 native installer tests и type/style/SAST checks прошли. 100 source bindings, 53 backend image files, три UI configs, 12 соседних ролей и 88 role IDs сверены. Первый native retry исправил только expected SDK envelope digest в оснастке и использовал прежнюю SQL fixture. Все 8505 private fixture files проверены перед удалением; свой Engine/watch остановлены, 159 остальных контейнеров сохранены. Dependencies и canonical queues не изменялись. Полная Platform UI publication, Keycloak/browser login, доставка в Delivery Gateway, admission и все шесть результатов цели открыты. Следующий независимый owner scope проходит тот же history-first протокол.

## Операторский транспорт Advance

Для Advance [план](advance-operator-network-plan-20261119.md) закреплён до source edits: 2–3 часа, четыре core network roles и отдельный model connector observation. История R20 sender route и SQL/TLS подготовки изучена; SDK использует существующий source+overlay contract. [Native component PASS](advance-operator-network-20261119.md) подтвердил canonical API с собственной SQL, UI/sender на раздельных networks, HTTPS/JWT/Swagger, TLS faults, настоящий scrape up/down/up и четыре mTLS receipts с повтором до/после restart; 9 pending records/15 557 bytes сохранены. 364 host/357 packaged Advance, 438 packaged Base и 175 installer tests прошли со skips отдельно; typing, whole-owner Ruff 113 files, Bandit, 20 Compose combinations, 144 source bindings и actual runtime bytes сверены. Для SDK добавлен отдельный explicit managed-lifecycle overlay: только restart восьми runtime, шесть operations и legacy source/wrapper defaults сохранены. Recovery enrollment/handoff остаются открытыми. Прежний mapping не менялся: `MISSING/NOT_CONFIGURED` — OFFLINE, выбранный выпуск без worker/потеря API — UNKNOWN. SQL snapshot v4 и runtime v5 имеют отдельные catalog hashes; 496 Python files и три runtime image IDs совпали. Private files byte-архивированы до удаления, свой Engine/watch остановлены, 159 остальных контейнеров сохранены. Full Platform UI/OIDC/Delivery Gateway, provider/source admission и все шесть результатов открыты; canonical queues не возобновлялись.

## Операторский транспорт Zone

Независимо от открытого интервью начат [Zone transport scope](../../services/discovery-engine/zone-ingestion/SPEC.md#независимый-операторский-транспорт): пять уже существующих ролей, без новых runtime dependencies. История и прежний worker-egress E2E проверены до изменения; E2E не покрывает operator route. Прогноз — 60–90 минут code/checks и 60–90 native canonical API/SQL/routed proof. Состояние Scope/Deep source/locks сохраняется до ответа; эта работа не считается согласием на ASGI migration.

Блок завершился [native operator workflow PASS](zone-operator-network-20261119.md): три canonical роли с настоящей SQL, раздельные сети, JWT/SSE/Swagger выдача, actual scrape и потеря/восстановление API. 55 owner и 175 installer tests прошли; 77 source bindings закреплены, соседние роли и 159 остальных контейнеров сохранены. Найденный GID merge конфликт исправлен совместно в невыпущенных PMS/Zone profiles с официальным основанием и red/green regression. SQL/Kafka/SPIRE algorithms не переписывались. Полный пяти-ролевой Zone startup, browser login/Platform UI publication, telemetry/Kafka-reader admission и сквозной проход реальной зоны остаются открытыми. Следующая независимая область — history-first проверка ещё не закрытого operator workflow владельца; перед активацией компилируются все runtime/operation references, source замораживается read-only, проверяется UID/GID доступ к inputs.

## Операторский транспорт PMS

Следующая предварительная проверка выявила отдельное решение для stdlib HTTP API Scope/Deep. [Три подхода и конкретный compatibility scope](operator-api-server-review-20261119.md) вынесены на интервью до dependency/code правок; оценка предпочтительного ASGI-варианта — 6–8 часов. Это не отменяет PMS PASS и не переписывает ранее закрытые SPIRE/SQL/Kafka блоки.

Блок завершился [native component PASS](pms-operator-network-20261119.md): три раздельные сети и опубликованный endpoint, 40 owner/174 tools tests, четыре Compose combinations, 14 соседних ролей сохранены. Полный runtime, canonical API entrypoint, artifact admission и успешная доставка метрик не подтверждаются этим компонентным сценарием; параметры полного owner workflow остаются следующим уровнем проверки. Следующий history-first scope — операторский transport следующего владельца, без повторной реализации SQL/Kafka/SPIRE.

Первый native сетевой проход выявил IP-SAN конфликт Nginx 1.29.0. Вариант 2 сохраняет выбранный IP endpoint, но требует отдельно объявленный DNS SAN для upstream verification; он передаётся также Prometheus. [Официальное основание и границы](../../services/research-management/policy-management/SPEC.md#независимый-операторский-транспорт), прогноз дополнения — 15–20 минут. Два более ранних FAIL оснастки (права временных каталогов и strict CA keyUsage) сохранены отдельно; они не являются вариантами продуктовой архитектуры.

До изменения проверены CHANGELOG и histories API/UI/status/telemetry в DRP до `1325a00`, исходный PMS `98e6d00`, действующие SPIRE bootstrap и certificate lifecycle. SPIRE/SQL/Kafka уже реализованы и не переписываются. Найден отдельный пробел: HTTP-only API и фиксированные Docker aliases UI/probes/scrape.

План, объявленный до реализации: 90–120 минут на согласованный owner-local HTTPS listener, UI upstream verification, exact routed probes, scrape configuration и checks. [SPEC](../../services/research-management/policy-management/SPEC.md#независимый-операторский-транспорт) содержит официальные ссылки Uvicorn 0.35.0/Nginx/Prometheus/Python/Compose и совместные границы. Внутренние основания — ADR-0015, существующие probe, PKI lifecycle и owner contracts.

Первая проверка scope исключила переиспользование private Kafka/SQL keys, новое PKI issuance, автоматический restart/RESUME и обязательное соседство proxy. Выбран явный network profile с отдельным API certificate directory и public CA inputs; local limited profile сохранён. Новый server leaf требует существующего lifecycle gate и адресного rolling restart, без ложного обещания hot reload. Сначала transport/negative/replay и полное сравнение Compose; затем native listener/UI/scrape qualification. Функциональный E2E, постоянные identities, исходные release gates и оставшиеся владельцы остаются отдельными результатами.

Статус шести результатов: открыты. Выполненный ограниченный блок имеет собственный evidence report; наличие этой карты не объявляет общую приёмку завершённой.
