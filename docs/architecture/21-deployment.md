# Развёртывание

Обязательная [матрица независимого размещения](independent-component-placement.md) по [DRP-ADR-0015](../adr/20261113-0015-independent-component-placement.md) распространяется на каждый компонент и каждую реплику. Полный локальный и распределённый режимы используют одинаковые контракты; ограниченный quickstart ниже не является приёмкой полного развёртывания.

Каноническая инфраструктура поставляется отдельным репозиторием Platform Infrastructure по [DRP-ADR-0011](../adr/20261105-0011-independent-infrastructure-dependency.md). DRP автоматически материализует точный выпуск по [lockfile](../../dependencies/infrastructure.lock.json), вызывает публичный установочный интерфейс и сохраняет прежние локальные пути состояния. `./drp down` останавливает только прикладные сервисы. [Порядок работы с отдельными репозиториями](../operations/multiple-repositories.md) определяет авторизацию, offline-пакет, общую установку и обновление; [диаграмма](diagrams/repositories.mmd) показывает границы поставки.

Инфраструктура, Research Management и Discovery Engine имеют отдельные Compose-входы. Внутри групп каждый сервис сохраняет собственные images, env-prefix, volumes, networks, secrets и lifecycle.

Рендеринг Compose не запускает контейнеры. Запуск выполняется только после подготовки owner-specific `.env`, секретов, сертификатов, существующих volumes и точных registry digests по локальному `USER_MANUAL.md`.

Новые инкарнации не получают неограниченный restart budget. Восстановление сохраняет историю попыток, не запускает или не сбрасывает цель во время импорта истории и требует явного владельческого разрешения для снятия защитной блокировки.

Непрозрачные вычислительные поставщики отделены от API, UI и очередей. DRP закрепляет только task contract и release digest, а внешний exact image подключается через владельческий station entry; отсутствие или неоднозначность поставщика закрыто блокирует только зависящую работу.

## Локальный quickstart

Команда `./drp up` является локальным координатором существующих владельческих Compose-рецептов: она создаёт только отсутствующую исключённую из Git конфигурацию, собирает образы, выполняет отдельные миграции и provision-задачи, поднимает API, UI и издателей состояния и затем проверяет все продуктовые экраны. Она не становится владельцем предметных данных или контрактов, не перезаписывает существующие credentials и не удаляет volumes при `./drp down`.

Advance и Deep используют обычные владельческие mTLS-профили с PEM, неизменяемой политикой identity и явно заданной конфигурацией существующего certificate lifecycle. SPIRE overlays, SVID volumes и агентская доставка удалены по [DRP-ADR-0016](../adr/20261124-0016-owner-managed-mtls-without-spire.md). Неполные inputs, неподтверждённый image и неготовое сопровождение отклоняются до зависимой обработки. Подготовка удостоверения или запуск процесса не выдают quality admission или `RESUME`.

Локальный профиль намеренно не запускает непрозрачные compute providers, worker-роли зависимых стадий и Translator API/очереди/worker. Это позволяет после clone проверить управление и интерфейсы продукта без вычислительных реализаций; зависимая обработка остаётся недоступной до отдельного владельческого подключения provider release. Нормативные ограничения зафиксированы в [ADR-0010](../adr/20261102-0010-local-product-quickstart.md).

## Композиции

`services/infrastructure/compose.yml`, `services/research-management/compose.yml` и `services/discovery-engine/compose.yml` являются независимыми входами. Групповой Compose использует owner files без копирования их service definitions; корень группы задаёт только собственное имя композиции и include wiring.

Самостоятельный и групповой запуск одной поставки должны разрешаться в одинаковые image, command, healthcheck, networks, volumes, secrets и limits. Различие автоматически создаваемого project name не переименовывает постоянные owner volumes или domain identities.

## Конфигурация и секреты

Каждый owner prefix, `.env.example`, secret directory и certificate lifecycle остаются внутри его дерева. `.env`, private keys, provider credentials, runtime databases и model weights не входят в Git или audit snapshot.

Самостоятельный trust domain локального профиля — `drp.local`. Префикс `AELEV_*` в части совместимых env/schema identifiers не является SPIFFE trust domain, product identity или общей областью данных; новые identity defaults не используют исходное имя.

Файл секрета монтируется read-only с проверкой owner/mode. Для атомарно обновляемых certificates и service configuration монтируется каталог, а не отдельный файл, чтобы replacement не оставлял runtime на отсоединённом inode.

## Профили запуска

Render `docker compose config` только проверяет структуру и не запускает контейнеры. Migration, topic provisioning, identity preparation и runtime являются разными ролями с разными credentials. Preparation profile не включается целиком в постоянный runtime.

Process Control state принадлежит сервису и не выводится из состояния контейнера. Healthy container может иметь предметную роль `PAUSED`; restart policy не заменяет owner command и не даёт `RESUME`.

## Обновление

Инфраструктурный пакет обновляется явно через `./drp deps --upgrade-from PREVIOUS_LOCK`. Команда проверяет прежнюю identity и опись, подготавливает проверенный новый пакет и durable-журнал только публичных файлов, заменяет их по прежним путям и последней фиксирует новую identity. Журнал обеспечивает продолжение и откат; незавершённый переход блокирует обычный запуск. Контейнеры, env, secrets, volumes и предметные очереди этой операцией не изменяются. Порядок восстановления guard после аварии и отката lockfile описан в [операторской процедуре](../operations/multiple-repositories.md#явное-обновление-зависимости).

DRP не создаёт и не обновляет модели, веса, training runtimes или установщики станций. Обновление compute выполняется как замена внешнего immutable provider image и owner-local release descriptor по [эксплуатационной инструкции](../operations/model-stations.md). До handoff worker остаётся `PAUSED`; очередь и история сохраняются. Новый release не получает `RESUME` из факта установки, `READY` или успешного smoke test.

Обновление закрепляет immutable image digest, schema/migration head, service-local contract compatibility, backup point и rollback artifact. Consumer совместимой новой major-версии развёртывается раньше publisher; старый путь удаляется только после подтверждённого drain.

CI проверяет полный scan и CycloneDX SBOM семи UI-образов по [правилам цепочки поставки](../security/supply-chain.md). Security patches устанавливаются в прежней OS-ветке, конечные роли работают под прежним непривилегированным UID; обновлённый образ имеет собственный digest и не заменяет запущенный экземпляр без владельческого release/handoff.

Перед заменой durable SQLite owner создаёт остановленную проверенную копию и доказывает restore. PostgreSQL migration выполняется отдельной ролью и проверяется readiness. Volume не удаляется, не переименовывается и не создаётся заново ради исправления release.

## Recovery handoff

Recovery controller регистрирует точную target incarnation, ожидаемый hash/owner и remaining budget. Перед заменой он переводит target в pause, ждёт нулевых active leases и сохраняет историю попыток. Import history выполняется без запуска или reset target.

Новая Compose incarnation получает управление только после проверки owner guard, dependencies и explicit handoff. Длительная host pause не расходует retry budget как серия быстрых отказов. Неизвестный результат stop/start сначала согласуется с фактическим эффектом.

## Средовые gates

Local render и unit tests не доказывают production admission. Production требует exact SPIFFE identities, PKI, registry digests, Kafka ACL/topics, database/object-store credentials, backup/restore, gateway grants, model hardware admission и bounded live tests.

Отсутствующий внешний gate оставляет зависимую роль недоступной, но не требует останавливать API, UI, inbox consumer или outbox, если их собственные dependencies готовы.

## Нормативные ссылки

- [ADR-0082](../adr/20261007-0082-self-contained-service-delivery.md)
- [ADR-0104](../adr/20261010-0104-owner-contained-compose-recipes.md)
- [ADR-0148](../adr/20261018-0148-bounded-local-infrastructure-recovery.md)
- [ADR-0170](../adr/20261028-0170-uniform-owner-compute-station-entry.md)
- [ADR-0171](../adr/20261028-0171-recovery-resume-and-compose-handoff.md)
- [ADR-0010 продукта](../adr/20261102-0010-local-product-quickstart.md)
- [Канонические aliases ADR](../adr/CANONICAL.md)
