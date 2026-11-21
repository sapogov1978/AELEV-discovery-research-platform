# Поставка Advance Screening

## Явный IP-маршрут провайдера

При отсутствии подходящего операторского DNS задайте в отдельном ignored env инкарнации `AELEV_ASC_COMPUTE_DNS_NAME` и `AELEV_ASC_COMPUTE_NODE_ADDRESS`, затем выберите [compose.compute-client.hosts.yml](compose.compute-client.hosts.yml) последним. Первый input точно равен hostname существующего HTTPS endpoint, второй — назначенному IPv4/IPv6 адресу узла provider; порт URL равен опубликованному порту endpoint. Запрос provider SVID обязан включать этот hostname в `dns_names`. Владелец установки проверяет все четыре привязки до подготовки; Compose требует непустые inputs, но сам не сверяет URL/placement/SVID. Credentials и issuer keys в этот файл не входят.

Порядок для полной композиции: `compose.source.yml`, `deployment/compose.compute-client.spire.yml`, `deployment/compose.operator-network.yml`, `deployment/compose.instance-resources.yml`, затем `deployment/compose.compute-client.hosts.yml`; остальные нужные overlays также ставятся перед последним файлом. Worker получает только эту hostname/IP запись, прочие роли не меняются. При отдельном размещении API/worker их inputs и проекты подготавливаются независимо.

Без hosts profile новые inputs не требуются и старый DNS-маршрут сохраняется. Добавленный mapping не отключает проверку hostname/CA/SPIFFE и не предоставляет admission или `RESUME`. Правила и официальные основания приведены в [SPEC](../SPEC.md#явный-маршрут-к-compute-provider); предварительная оценка DRP scope — 35–50 минут с daemon-free full-model проверкой.

Независимые HTTPS/mTLS endpoints API/UI/status/sender настраиваются отдельным [operator-network profile](operator-network.md). Он сохраняет limited local recipe и compute/SPIRE overlays; входами SDK остаются canonical source и явный overlay.

Core запускается обычным `compose.yml`; непрозрачный provider — отдельным [compose.compute.yml](compose.compute.yml). Provider recipe содержит ровно один exact image и не задаёт ему `environment`, `command` или `entrypoint`.

Скопируйте [compute.env.example](compute.env.example) в закрытый файл станции, заполните immutable image, TLS root, путь к отдельному ignored provider secret, его read group, egress-сеть и resource limits, затем используйте [station entry](../compute-runtime/README.md). Значение credential и внутренняя model configuration не входят в DRP; recipe монтирует только generic read-only файл `/run/secrets/provider/credential.env`.

Миграция с прежнего compute runtime сохраняет PostgreSQL, Kafka offsets, очередь, operator history, secrets и volumes. Старые provider processes останавливаются только после `PAUSE` и нуля активных аренд. Station не выполняет `RESUME`.

В режиме `--native-svid-volume` отдельный [overlay провайдера](compose.compute.spire.yml) заменяет только mounts: `AELEV_ASC_COMPUTE_SVID_VOLUME` задаёт существующий внешний compute SVID volume, `AELEV_ASC_COMPUTE_IDENTITY_FILE` — read-only файл политики. [Пример](compute-identity.example.json) требует замены environment, trust domain и обеих точных identities на разрешённые оператором; он сам не выдаёт права. Внешний volume должен быть подготовлен агентом SPIRE с пустой точкой `identity.json` по контракту инфраструктуры 1.1.6. В режиме каталога тот же файл политики обязателен в TLS root; PEM задаётся явно только для local/test.

В core `AELEV_ASC_COMPUTE_CLIENT_SVID_VOLUME` и `AELEV_ASC_COMPUTE_CLIENT_IDENTITY_FILE` используются [отдельным overlay](compose.compute-client.spire.yml). Проверка перед переключением: `docker compose --env-file .env -f compose.source.yml -f deployment/compose.compute-client.spire.yml --profile runtime config --quiet`. Только worker получает control SVID; API читает его свежую владельческую проекцию. Overlay сохраняет подключения БД, telemetry, egress и admission, не передаёт core API-ключ провайдера и не запускает compute-процесс. `up` и переключение активной установки выполняются отдельным владельческим действием с сохранением Process Control.
