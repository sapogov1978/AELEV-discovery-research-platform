# Changelog

## 2026-11-06

- Инфраструктурный репозиторий переименован в `sapogov1978/AELEV-platform-infrastructure`; сервисы и Compose находятся в его корне. DRP подключает выпуск `0.2.0` формата 2 с документацией и описью, сохраняя поддержку формата 1 и прежний локальный путь с данными. Обновлены диаграммы, точные ссылки, происхождение ADR и операторские пакеты моделей.

- Закреплён инфраструктурный `0.1.2` с полным покрытием локально собираемых runtime-образов, включая MinIO; сборка объектного хранения проверена без запуска сервисов. Прикладные группы также проверены на отсутствие пропущенных локальных образов.

- Закреплён инфраструктурный патч `0.1.1`, исправляющий первый запуск MinIO из чистого checkout без перезаписи существующей конфигурации. Проекция документации и установочные описи ссылаются на новый точный commit.
- Восстановление исходного ZIP в Windows CI отключает Git auto-CRLF для архивирования, чтобы транспорт возвращал исходные байты и тот же SHA-256, что и опубликованный выпуск.
- Регрессионная проверка выполняет настоящий Git fetch/archive локальной фикстуры при включённом auto-CRLF и проверяет одновременно точные байты ZIP и нормализацию переданного ключа без сетевых обращений.
- Импорт установочной зависимости поддерживает и прямой запуск `./drp`, и пакетный запуск quickstart-тестов через `python -m unittest`; оба режима используют один модуль зависимости.

## 2026-11-05

- Канонический инфраструктурный код выделен в самостоятельный репозиторий Platform Infrastructure с собственными ADR, документацией, Graphify, RMS Memory и CI. DRP закрепляет точный выпуск и автоматически получает проверенный пакет; прежние локальные пути, identities, данные и очереди сохраняются.
- Подготовка и сборка инфраструктуры перенесены к её владельцу, DRP запрашивает технические возможности через публичный установочный CLI. `./drp down` останавливает только прикладные сервисы; общий инфраструктурный экземпляр и остальные потребители остаются работать.
- Исходники внешней модели в операторской папке поставляются скрытым неизменяемым пакетом с происхождением; единственный `Install.cmd` сохраняет запуск без Git и отдельного доступа оператора к инфраструктурному репозиторию.
- После выделения 156 ссылок из документации и диаграмм переведены на точные файлы закреплённого инфраструктурного commit; исторические ADR сохраняют полный текст решений, статусы и обновлённые контрольные суммы проекции.
- CI-вход нормализует закрытый deploy key в LF с завершающим переводом строки и выдаёт только классифицированную причину отказа SSH, без содержимого ключа или необработанного вывода транспорта.

- По подтверждению владельца удалён локальный корневой `dist` с устаревшими невыданными установочными пакетами; в инструкции закреплено, что эта исключённая из Git папка не требуется для запуска продукта или входов из `models` и восстанавливается необязательной упаковкой.

- Исправлен обнаруженный в CI нестабильный тест наблюдения Advance: подмена ожидания ограничена Docker transport и больше не меняет глобальный `time.sleep`, используемый `subprocess` при разрешении Compose; runtime и его таймауты не менялись.

- Все актуальные установочные входы моделей переименованы в `Install.cmd`; генератор, отдельная упаковка, Windows-проверки чистого клона и документация используют английское имя. Проверка описей дополнительно запрещает оставленные старые CMD-входы рядом с актуальным файлом.

- Для отслеживаемых Windows-входов моделей явно сохранены CRLF в Git и исходном ZIP; Git отличает эти окончания строк от пробелов в конце строки.

- Операторская выдача моделей использует только названия из канонических model lock: Index-Translate-9B, Qwen3-8B и Qwen3.8-Max; имена внутренних сервисов удалены из окна и названий папок. В Git добавлены готовые `models/<модель>/Установить.cmd` с автоматической подготовкой Python и внутренних файлов из чистого клона/ZIP без системных Git/Python или ручного сборщика; CI проверяет эти реальные входы и актуальность производных описей.

- Исправлена совместимость запуска из PowerShell 7: дочерний Windows PowerShell получает собственный штатный `PSModulePath`, поэтому `Get-Acl` не пытается загружать несовместимый модуль PowerShell Core; системная среда и ExecutionPolicy не меняются.

- Windows-настройка ACL использует существующий тип файлового security descriptor и явный конструктор `FileSystemAccessRule`; диагностика ошибок PowerShell проверяется только на пустой синтетической CI-фикстуре и не раскрывает рабочее подключение.

- Фактический Windows CI выявил синтаксическую ошибку в настройке закрытых ACL: скрипт исправлен и передаётся PowerShell в UTF-16 без смены ExecutionPolicy; добавлены проверки отказа при дрейфе ACL и запуска канонических входов встроенным Python без системного launcher.

- Операторская Windows-поставка исправлена: одна папка установки имеет единственный внешний `Установить.cmd`, встроенный Python 3.13.7 AMD64/ARM64 и скрытые внутренние файлы. Владельческие проверка/подготовка/запуск выполняются автоматически, адресное подключение готовится до передачи оператору; добавлены защита от параллельного и повторного старта и отдельная Windows CI-проверка. Tar-архивы исходников остаются только техническим экспортом.

- Подготовлены воспроизводимые исходные пакеты трёх отдельных модельных станций с Git provenance, полным SHA-256 manifest и проверкой архивов без извлечения; рабочие секреты, состояние, образы и веса в поставку не входят. Добавлен порядок установки Translator, Advance и Deep Screening с явными внешними prerequisites и блокировкой недопущенного локального выпуска Deep Screening; очереди и runtime не переключаются.

- Bandit baseline закрепляет каждую Medium-находку по owner-пути, правилу и SHA-256 фрагмента кода: замена старой проблемы новой при том же общем числе больше не проходит. Ошибки анализатора, пустое сканирование и High закрыто блокируются; отрицательные тесты проверяют также отсутствие/снижение recovery branch coverage.

- Проверка прежнего Platform UI image выявила 64 High и 3 Critical в Alpine-библиотеках; семь владельческих Nginx UI-образов устанавливают доступные security patches в прежней OS-ветке и завершают сборку под UID 101. Node/Nginx build-входы шести UI закреплены по уже используемым immutable digest без замены версий стека.
- Добавлена CI matrix сборки/Trivy-проверки семи UI-образов и сохранения CycloneDX SBOM с hash-bound evidence; локальный исправленный Platform UI прошёл scan без уязвимостей. Подпись опубликованного release и production admission остаются отдельными воротами.

- После первого удалённого CI исправлены пути импорта Python и дочерних health-проб, загрузка Swagger assets из канонических checksum-pinned Dockerfile, классификация тестов модельного эксперимента и устаревшие ожидания бесконечного restart в проверках Kafka/MinIO; opt-in SPIRE E2E явно передаёт операторское подтверждение socket.
- Для привилегированных `recovery.py`, `recovery_cli.py` и `recovery_host.py` измерено покрытие строк и ветвей; отдельный CI gate сохраняет JUnit/JSON и проверяет пороги каждого модуля, пропавший или пустой модуль блокирует результат.
- Исправлен устаревший SHA-256 standalone-контракта Translator: генератор нейтрализации теперь обновляет существующий checksum; публичная схема не изменена. Производные Swagger assets проверяются по каноническим build-checksums и не попадают в Git.
- Реальный Linux CI выявил несовместимость повторной подписи leaf с OpenSSL 3.0: Telemetry Delivery теперь всегда создаёт CSR прежним ключом и сохраняет прежние проверки scope, цепочки и намерений перед публикацией.
- Аналогичное исправление CSR применено к оператору PostgreSQL: прежний ключ, расширения, SQL verify-full, проверка кандидата и журналирование намерения сохраняются.

- Преобразованы замечания архитектурного аудита F-01…F-10 и ворота G0…G3 в явную remediation matrix без изменения исходного заключения и без ложного объявления внешних проверок пройденными.
- GitHub audit расширен до исчерпывающей matrix из 28 Python-проектов и семи UI-пакетов с тестами, сборками, lock/dependency audit, Bandit, локальным Semgrep, secret scan, container-user gate и проверкой quickstart; внешние Actions закреплены полными commit SHA.
- Добавлены модель угроз и trust DFD, обязательная форма SLI/SLO, capacity/chaos model, single-owner tenancy, supply-chain policy и runbook полного cascade/restore с измеряемыми RPO/RTO.
- Standalone SPIFFE defaults и сетевые E2E переведены на `drp.local`; совместимые `AELEV_*` identifiers явно отделены от identity продукта.
- UI и Keycloak runtime фиксируют непривилегированные UID, а остальные Dockerfile без final `USER` классифицированы исполняемым точным реестром исключений.
- SPIRE operator helpers закрыто требуют одноразовое подтверждение root-equivalent Docker socket, запускаются без сети и с пределом процессов; постоянные роли socket не получают.
- Устранена неоднозначность одинаковых ADR numbers через namespace `DRP-ADR-NNNN` и основной маршрут из 24 канонических решений без переписывания принятых ADR.

## 2026-11-02

- Добавлена единая команда `./drp up` для воспроизводимого запуска продукта после чистого clone: она создаёт локальную исключённую из Git конфигурацию и PKI, собирает образы, выполняет владельческие миграции и provision-задачи, запускает интерфейсы и API и проверяет их доступность; LLM-модели, модельные workers и Translator API/очереди/worker в профиль не входят.
- Добавлены команды `./drp init`, `build`, `status`, `down` и `plan`, инструкция первого входа и ADR-0010; существующие credentials и volumes не перезаписываются и не удаляются.
- Зафиксирована и реализована владельческая последовательность левого меню Platform UI: «Управление политикой», «Область исследования», «Загрузка зон», «Базовый отсев», «Продвинутый отсев», «Глубокий скрининг»; оболочка остаётся универсальной и сортирует опубликованные декларации без встроенного каталога сервисов.
- Изолированы локальные identity-state Keycloak и техническое состояние Platform UI: новые установки используют собственные DRP volumes и сети, первоначальный оператор получает профиль `DRP Operator`, а прежние тома и секреты AELEV не изменяются.
- Исправлен проверочный образ Platform UI: он включает проекцию `operator-ui-kit`, поэтому штатная проверка подтверждает исходники целиком, а отчёт не сохраняет абсолютный путь рабочей станции.
- Zone Ingestion, Base Screening и Deep Screening используют отдельные Compose projects `drp-*`, поэтому чистая DRP-установка не подключает status/data volumes и остановленные контейнеры исходного AELEV-стенда.

## 2026-11-01

- Made the standalone product boundary explicitly purpose-neutral in the vision, axioms, system overview, audit scope, executable prompt, examples, and fixtures; added a fail-closed audit gate for trading and financial-market semantics without treating Kafka broker/exchange terminology as an application domain.
- Isolated the Deep Screening local operator and telemetry CIDRs from the retained AELEV Docker networks so the standalone inspection stack cannot replace an inactive source-stack network by name.
- Added 21 owner-level Mermaid architecture diagrams, four clickable composition diagrams, and nine upper-level architecture views covering context, ownership, deployment, storage, trust, UI publication, recovery, model lifecycle, and observability.
- Added a dependency-free Mermaid completeness and click-target validator to the local and GitHub audit workflow, corrected standalone terminology coverage, and linked diagrams from architecture and service documentation.
- Added repository-local Graphify instructions and skill assets, and configured an isolated RMS Memory project under the `DRP` key without changing AELEV.
- Added and locally installed a repository-owned pre-commit hook that updates and stages Graphify artifacts before each commit while failing closed on update errors or unstaged structural sources.
- Replaced the rejected summarized architecture snapshot with 158 individually identified ADRs: eight standalone product decisions, 69 decisions referenced directly by service documentation, and 81 supersedence/dependency records, including 34 historical files under `obsolete`.
- Restored every service ADR link to its exact target and added machine-readable ADR provenance, source/standalone SHA-256 values, statuses, supersedence relationships, and a generated complete index.
- Restored twelve source contract documents to their normative detail, authored product-specific complete Internal Events and Platform UI Modules contracts, and retained the Model Compute contract as the fourteenth normative API document.
- Added behavior-to-owner-to-ADR-to-contract-to-artifact-to-test traceability with a fail-closed architecture validator in local and GitHub audit workflows.
- Expanded the standalone ownership, storage, deployment, UI, cascade, model-evaluation, policy-management, and readiness architecture documentation without changing AELEV.
- Kept the initial commit as an auditable rejected snapshot instead of rewriting Git history.

- Created the standalone Discovery Research Platform audit snapshot from the infrastructure, Research Management, and Discovery Engine trees.
- Added a product-local vision, axioms, system overview, architecture, API documentation, ADR set, audit boundary, and validation tooling.
- Excluded the source repository's unrelated shared domain catalog and retained only service-owned executable artifacts.
- Removed unrelated application-domain branding, examples, schemas, and test fixtures from the standalone snapshot while leaving the source AELEV repository unchanged.
- Added dependency-free boundary, JSON, Markdown-link, and Python syntax checks with a standalone audit workflow.
- Rebranded visible UI, API, dashboard, container, and identity labels as DRP while retaining compatibility-critical technical identifiers.
- Validated 83 Python tests, 340 UI tests, seven UI production builds, contract manifests, JSON, links, and the standalone boundary.
