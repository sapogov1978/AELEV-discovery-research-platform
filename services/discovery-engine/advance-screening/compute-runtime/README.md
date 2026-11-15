# Вычислительная станция Advance Screening

Станция запускает один непрозрачный provider image по [ADR-0012](../../../../docs/adr/20261109-0012-opaque-compute-providers.md). DRP не поставляет реализацию модели, веса, движок, prompts, training runtime или provider SDK. Image непосредственно реализует owner `advance-screening`, task `SITE_RELEVANCE`, `/v1/status` и `/v1/infer`.

Скопируйте `deployment/compute.env.example` в закрытый файл, укажите immutable `name@sha256:...`, ресурсы и каталог серверной mTLS identity. Затем используйте одинаковые действия:

```sh
sh compute-runtime/bootstrap.sh doctor --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh prepare --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh start --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh status --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh stop --env-file compute-runtime/compute.env
```

Station требует локальный Docker с Linux containers, один exact image и закрытый provider contract label. `environment`, `command` и `entrypoint` у image запрещены. Station не выполняет `RESUME` и не заменяет admission или live-test.

Для нативной доставки задайте `AELEV_ASC_COMPUTE_SVID_VOLUME` (существующий публичный compute SVID volume) и `AELEV_ASC_COMPUTE_IDENTITY_FILE` (абсолютный путь к неизменяемой политике по [общему контракту](../../../../docs/api/model-compute.md#состояние)). Ко всем пяти действиям добавляется `--native-svid-volume`, например `sh compute-runtime/bootstrap.sh doctor --env-file compute-runtime/compute.env --native-svid-volume`; Windows использует `compute-runtime\bootstrap.ps1` с теми же аргументами. Этот режим выбирает [overlay](../deployment/compose.compute.spire.yml): весь SVID volume read-only с `nocopy`, policy bind read-only поверх `identity.json`, API credential только у провайдера. `doctor`/`prepare`/`start` проверяют файл политики и SPIRE owner/role внешнего тома без создания ресурсов; `stop`/`status` не требуют сохранившегося policy-файла. Режим каталога остаётся явной файловой доставкой и не включает PEM автоматически.

Новая установка требует SPIRE с резервированием пустой точки `identity.json` (контракт инфраструктуры 1.1.6) и Compose с поддержкой `!override`/`!reset`. Установщик не создаёт identity, API-ключ или admission. Credential-файл должен быть доступен UID 10001 через выбранную read group; его содержимое station не читает. Control SVID основного worker подключается отдельным [core overlay](../deployment/compose.compute-client.spire.yml); серверный SVID и API-ключ туда не передаются.
