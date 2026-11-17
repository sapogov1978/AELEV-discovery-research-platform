# SPIRE: проверка истории и подключение прежнего bootstrap

Результат блока — `BOOTSTRAP_COMPONENT_QUALIFIED_LOCALLY`, [точные hashes и ограничения](platform-bootstrap-reuse-20261117.json). Изменён только DRP installer candidate; инфраструктурный lifecycle/SDK и три AI provider repositories не изменены. Push, release, рабочее переключение и `RESUME` не выполнялись.

## Что существовало ранее

SPIRE export/import и отдельный Agent были реализованы и проверены 23 октября. Проверены сохранённые `spire/test/bootstrap-export-result-20261023.md`, прежние Advance bootstrap-channel results, код и история удаления. DRP revision `f090391c63e4d1c006032b7922b59144615cb70b` содержит исходные reader/decoder и Source с export до и после чтения; `322fd65bc7649bfcb06174dd6f72d1e89075fa7c` удалил их вместе с модельным установщиком. В актуальных DRP/Infrastructure branches общий workflow этот механизм не вызывал; инфраструктурные node-artifact/node-execution уже существовали.

Неподходящий временный draft нового bootstrap transport сохранён отдельно и исключён из реализации. Его synthetic Docker copy не доказывал реальный Agent, а cached export receipt терял повторную текущую проверку регистрации. Новый adapter переносит прежний four-file reader/decoder, обобщает approved resource owner и учитывает уже существующее `policy_mountpoints`. Fresh export до/после, native install и SSH policy прежние. Происхождение функций, полный scope и официальные основания: [API](../api/platform-bootstrap.md).

## Проверки

- Все 166 tools-тестов PASS, включая 16 новых. Проверены старые four-file negative vectors, permissions/symlinks, чужие hashes/owner/node, expiry, отзыв после чтения и при повторе, fresh observation UUID, конфликты/DAG/полное coverage, definition drift, timeout валидатора, отдельные SSH bindings/roots и dispatch в общем workflow. Completed repeat не авторизует/не копирует даже после моделируемого expiry; unknown/failure не повторяет mutation.
- Strict mypy трёх runtime helpers, Ruff/Black и `git diff --check` PASS. Архитектурная трассируемость, Markdown links, secrets и container-security checks PASS. Bandit 1.8.6 проверил 468 files без новых запрещённых findings; scanner scope и baseline не расширялись.
- Native Python 3.13.7/ARM64, existing exact SPIRE runtime/installer, отдельный ранее созданный пустой Engine. Через существующие SDK выполнены approved request delivery → authorize → fresh export/read/export → four-file delivery → native Agent install. Два Agent соответствуют двум declared node IDs, фактически работают на одном тестовом Engine. Оба получили настоящие X.509-SVID; native `aelev_spire.exporter.verify` проверил цепочку, ключ, срок и единственную ожидаемую SPIFFE URI. Private key bytes не включены в отчёт.
- Для обоих Agent initial/repeat/status дали одинаковый public result, container ID и `StartedAt` сохранились. Штатный оператор отозвал одну тестовую регистрацию; две новые попытки export были отвергнуты. Node SDK намеренно не допускает `revoke`; его allowlist ради qualification не менялась.
- Cleanup удалил только три своих контейнера, 19 своих томов и три своих сети. Независимая сверка metadata/hashes подтвердила совпадение baseline/after тестового Engine для containers, volumes, networks и images, а также совпадение helpers native proof с финальным кодом. Это не утверждение о восстановлении прежнего shared image-cache incident.

Первые trials остаются отдельно: канонический Linux socket path в fixture был исправлен с symlink `/var/run` на `/run` того же Engine, не меняя endpoint компонентов; discovery path проверочного скрипта исправлен на SDK `generation/payload`; попытка revoke через запрещающий его SDK заменена штатной командой оператора только для собственной test scope. Эти trials не засчитаны успешными и не потребовали изменения infrastructure API. Финальная qualification и повторная metadata verification указаны в JSON receipt.

## Граница результата

Реальный SSH transfer в этом native trial не выполнялся; unit test проверяет независимые bindings/roots, а transport использует существующий pinned SDK. Физическое размещение остаётся в согласованном TODO-MVP. Десятиминутное истечение смоделировано в regression test; живое ожидание 600 секунд не заявляется. Production PKI, consumer quality/admission, единая конфигурация всех owners и полный platform E2E этим блоком не закрыты. Native fixture использует вручную ограниченный component Context и не выдаёт его за root release preflight.

Перед реализацией объявлены 60–90 минут кода/проверок и 20–30 минут native proof. Сверка полного scope не выявила необходимости менять Kafka transport, service storage ownership, стек, опубликованные адреса, старые eager/await gates или разрешения очередей. Следующий интеграционный этап должен использовать этот adapter вместе с владельческими configuration/readiness APIs; повторная реализация SPIRE bootstrap для него не требуется.
