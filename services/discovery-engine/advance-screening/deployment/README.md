# Поставка Advance Screening

Core запускается обычным `compose.yml`; непрозрачный provider — отдельным [compose.compute.yml](compose.compute.yml). Provider recipe содержит ровно один exact image; единственная разрешённая переменная окружения — `AELEV_PROVIDER_CERTIFICATE_LIFECYCLE_CONFIG`, остальные environment overrides, command и entrypoint запрещены.

Скопируйте [compute.env.example](compute.env.example) в закрытый файл станции, заполните immutable image, TLS root, путь к отдельному ignored provider secret, его read group, egress-сеть и resource limits, затем используйте [station entry](../compute-runtime/README.md). Значение credential и внутренняя model configuration не входят в DRP; recipe монтирует только generic read-only файл `/run/secrets/provider/credential.env`.

Миграция с прежнего compute runtime сохраняет PostgreSQL, Kafka offsets, очередь, operator history, secrets и volumes. Старые provider processes останавливаются только после `PAUSE` и нуля активных аренд. Station не выполняет `RESUME`.
