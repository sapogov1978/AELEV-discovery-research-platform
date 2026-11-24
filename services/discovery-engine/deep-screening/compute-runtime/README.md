# Вычислительная станция Deep Screening

Каталог предоставляет одинаковые действия `doctor`, `prepare`, `start`, `status` и `stop` для одного непрозрачного вычислительного выпуска. По [ADR-0012](../../../../docs/adr/20261109-0012-opaque-compute-providers.md) DRP не выбирает модель, движок, provider API, веса, prompts или параметры обучения. Готовый image непосредственно реализует владельческий `/v1/status` и `/v1/infer`.

Скопируйте [пример настроек](../deployment/model-module.env.example) в закрытый `compute-runtime/compute.env`, замените `REPLACE_WITH_*` и укажите immutable image reference `name@sha256:...`. Compose передаёт только `AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG`; модельные параметры, command и entrypoint принадлежат поставщику и не переопределяются. На macOS/Linux используйте:

```sh
sh compute-runtime/bootstrap.sh doctor --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh prepare --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh start --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh status --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh stop --env-file compute-runtime/compute.env
```

На Windows используйте те же действия через `compute-runtime\bootstrap.ps1`. Требуются Python 3.13, локальный Docker в режиме Linux containers, собственная mTLS identity и совместимый с архитектурой станции точный image. Station запрещает remote Docker, mutable tags и дополнительные сервисы, не выполняет `RESUME` и не объявляет выпуск допущенным. До закрепления digest, выдачи identity и ограниченного live-test worker остаётся выключенным.

Для явно выбранной LOCAL-квалификации разрешён существующий native Docker image ID `sha256:<64 hex>` с флагом `--allow-local-image-ids` у тех же команд. `doctor`/`prepare`/`start` проверяют фактический `inspect.Id`, Linux/архитектуру и owner/opaque labels; `prepare` не делает pull, `start` использует `--pull never`. Такой ID записывается как `LOCAL_DOCKER_IMAGE_ID`, а не как registry manifest digest; локальная проверка не выдаёт production admission. Без флага сохраняется требование `name@sha256:...`.



Настройки сопровождения передаются явно: `AELEV_DSS_MODEL_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG` содержит абсолютный путь внутри read-only client root. JSON имеет ровно `{consumer_owner, report, certificates}`, где `report` — объявленный абсолютный путь к публичной квитанции, а `certificates` — полный набор владельческих идентификаторов и абсолютных leaf-путей. Общего имени файла или certificate id нет. Требуются `ready`, `renewal_healthy`, совпадение consumer_owner, checked_at не старше 180 секунд, не будущий конечный last_success_at, фактические SHA-256/expiry и запас leaf/CA более 30 дней. Прежний формат отчёта сохраняется; настройки и identity-policy неизменяемы, а отчёт и leaf обновляются оператором владельца. Подробности — [ADR-0016](../../../../docs/adr/20261124-0016-owner-managed-mtls-without-spire.md).

Для provider задайте отдельный серверный TLS root с `server.crt`, `server.key`, `client-ca.crt`, неизменяемой `identity.json` и явно объявленным `AELEV_DSS_MODEL_MODULE_CERTIFICATE_LIFECYCLE_CONFIG` (абсолютный путь внутри контейнера). Compose передаёт его как `AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG`. Для runtime-клиента используются `client.crt`, `client.key`, `ca.crt` и отдельная клиентская настройка выше. Ключи issuer не передаются; минимальный каталог подключается read-only, чтобы атомарная замена leaf была видна новым соединениям. Station не выпускает сертификаты, не выдаёт admission и не выполняет RESUME.
