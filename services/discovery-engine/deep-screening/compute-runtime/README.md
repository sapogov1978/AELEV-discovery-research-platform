# Вычислительная станция Deep Screening

Каталог предоставляет одинаковые действия `doctor`, `prepare`, `start`, `status` и `stop` для одного непрозрачного вычислительного выпуска. По [ADR-0012](../../../../docs/adr/20261109-0012-opaque-compute-providers.md) DRP не выбирает модель, движок, provider API, веса, prompts или параметры обучения. Готовый image непосредственно реализует владельческий `/v1/status` и `/v1/infer`.

Скопируйте [пример настроек](../deployment/model-module.env.example) в закрытый `compute-runtime/compute.env`, замените `REPLACE_WITH_*` и укажите immutable image reference `name@sha256:...`. Compose не передаёт в image `environment`, `command` или `entrypoint`: внутренняя конфигурация принадлежит поставщику. На macOS/Linux используйте:

```sh
sh compute-runtime/bootstrap.sh doctor --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh prepare --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh start --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh status --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh stop --env-file compute-runtime/compute.env
```

На Windows используйте те же действия через `compute-runtime\bootstrap.ps1`. Требуются Python 3.13, локальный Docker в режиме Linux containers, собственная mTLS identity и совместимый с архитектурой станции точный image. Station запрещает remote Docker, mutable tags и дополнительные сервисы, не выполняет `RESUME` и не объявляет выпуск допущенным. До закрепления digest, выдачи identity и ограниченного live-test worker остаётся выключенным.

Для нативной доставки задайте `AELEV_DSS_MODEL_MODULE_SVID_VOLUME` (существующий публичный compute SVID volume) и `AELEV_DSS_MODEL_MODULE_IDENTITY_FILE` (абсолютный путь к неизменяемой политике по [общему контракту](../../../../docs/api/model-compute.md#состояние)). Ко всем пяти действиям добавляется `--native-svid-volume`, например `sh compute-runtime/bootstrap.sh doctor --env-file compute-runtime/compute.env --native-svid-volume`. Режим выбирает [overlay](../compose.compute.spire.yml): весь SVID volume read-only с `nocopy`, policy bind read-only поверх `identity.json`, API credential только у провайдера. `doctor`/`prepare`/`start` проверяют файл политики и SPIRE owner/role внешнего тома без создания ресурсов; `stop`/`status` не требуют сохранившегося policy-файла. Режим каталога остаётся явной файловой доставкой и не включает PEM автоматически.

Новая установка требует SPIRE с резервированием пустой точки `identity.json` (контракт инфраструктуры 1.1.6) и Compose с поддержкой `!override`/`!reset`. Station не создаёт identity, API-ключ или admission. Credential-файл должен быть доступен UID 10001 через выбранную read group; его содержимое station не читает. Control SVID основного API и worker подключается отдельным [core overlay](../deployment/compose.compute-client.spire.yml); серверный SVID и API-ключ туда не передаются. Consumer и outbox не получают это подключение.
