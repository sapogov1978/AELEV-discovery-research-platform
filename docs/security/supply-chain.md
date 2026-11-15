# Контроль цепочки поставки

Исправление GHSA-mf5v-w3w3-f6cg для Zone, Base, Advance и Policy Management закрепляет согласованную patch-линию OpenTelemetry 1.45.2; [отчёт от 14 ноября](../audit/dependency-remediation-20261114.json) фиксирует проверку locks, установленные версии и native regression отдельно от будущего DRP release, обновления инфраструктурной зависимости и рабочего rollout. Пропуски Docker/БД не считаются успешными проверками.

Зависимости Python и UI фиксируются `poetry.lock` и `package-lock.json`; полный перечень проектов проверяет `tools/ci_inventory.py`. GitHub Actions закрепляются полным commit SHA, SAST и secret scan выполняются из репозитория, а dependency audit работает по экспортированному lock-набору и `npm audit`.

Известный долг Bandit хранится в `docs/audit/bandit-baseline.json`: каждый Medium закреплён по пути владельца, правилу и SHA-256 фрагмента кода без номеров строк. Изменённый фрагмент, новая копия или другой файл требуют отдельного review независимо от общего числа. Любой High, неполный отчёт или ошибка анализатора блокируют gate. Наличие в baseline фиксирует известный долг и не является признанием безопасности конкретного места; снижение долга выполняется отдельными владельческими исправлениями.

Release-кандидат не допускается к production только по зелёному unit CI. Для каждого публикуемого runtime-образа площадка обязана сохранить OCI digest, CycloneDX или SPDX SBOM, отчёт image vulnerability scan, подпись keyless/организационным ключом и результат admission-проверки подписи. Отсутствие любого артефакта оставляет release в состоянии `BLOCKED`; mutable tag не заменяет digest.

CI собирает семь владельческих UI-образов и запускает Trivy 0.76.1, чей исполняемый архив закреплён SHA-256. `tools/image_evidence.py` сначала закрепляет фактический immutable image ID, затем формирует полный vulnerability report, CycloneDX SBOM и `evidence.json` с хешами обоих файлов. Любой High/Critical блокирует job; пустой scan, отсутствующий перечень пакетов или несовпадающий image ID также считаются отказом. Отчёты сохраняются как GitHub artifacts даже при найденной уязвимости. Команда для локального образа: `python tools/image_evidence.py --image IMAGE --output NEW_DIRECTORY --trivy PATH_TO_TRIVY`.

UI-образы получают security patches из прежней Alpine 3.22, сохраняя закреплённые Node/Nginx build-входы и конечный UID 101. Точные версии пакетов фиксируются в SBOM конкретного результата сборки; повторный выпуск с новыми пакетами имеет новый image ID и проходит scan снова.

Registry release digest, независимая signing identity и проверка подписи ещё не подключены. Локальный image ID и отчёт уязвимостей не являются подписью опубликованного OCI release; production admission остаётся отдельным отрицательным/непроверенным полем. Охват backend/infra images расширяется по владельческим release-рецептам, а успешная UI matrix не выдаётся за scan всего продукта.

Каталоги `vendor` допускаются только как закреплённые service-local входы с hash в lock/build recipe. Неиспользуемая версия не должна копироваться в runtime image; её удаление либо сохранение как rollback artifact оформляется владельцем с точным назначением и проверкой отсутствия выбора в активном lock.
