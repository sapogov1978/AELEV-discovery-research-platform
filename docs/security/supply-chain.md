# Контроль цепочки поставки

Зависимости Python и UI фиксируются `poetry.lock` и `package-lock.json`; полный перечень проектов проверяет `tools/ci_inventory.py`. GitHub Actions закрепляются полным commit SHA, SAST и secret scan выполняются из репозитория, а dependency audit работает по экспортированному lock-набору и `npm audit`.

Release-кандидат не допускается к production только по зелёному unit CI. Для каждого публикуемого runtime-образа площадка обязана сохранить OCI digest, CycloneDX или SPDX SBOM, отчёт image vulnerability scan, подпись keyless/организационным ключом и результат admission-проверки подписи. Отсутствие любого артефакта оставляет release в состоянии `BLOCKED`; mutable tag не заменяет digest.

В репозитории пока нет доверенного registry и signing identity, поэтому image scan, SBOM и подпись остаются внешними воротами G0. Этот пробел нельзя закрыть фиктивным локальным файлом: evidence должна ссылаться на точный digest фактически публикуемого образа и на проверяемую подпись.

Каталоги `vendor` допускаются только как закреплённые service-local входы с hash в lock/build recipe. Неиспользуемая версия не должна копироваться в runtime image; её удаление либо сохранение как rollback artifact оформляется владельцем с точным назначением и проверкой отсутствия выбора в активном lock.
