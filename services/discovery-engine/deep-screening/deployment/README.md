# Вычислительный модуль Deep Screening

Эта поставка запускает точный вычислительный образ Deep Screening. По [ADR-0169](../../../../docs/adr/20261028-0169-deep-screening-engine-neutral-compute-release.md) Compose не выбирает внутренний движок или дополнительный engine API: образ обязан непосредственно реализовать владельческий контракт `/v1/status` и `/v1/infer`, серверную mTLS identity и собственную проверку готовности. По [ADR-0179](../../../../docs/adr/20261029-0179-deep-screening-explicit-compute-modes.md) `LOCAL_RELEASE` запускается на владельческой вычислительной станции, а `REMOTE_PILOT` запускает отдельный точный владельческий шлюз к официальному удалённому выпуску того же семейства.

Возможности не задаются доверенной переменной окружения. Их публикует вычислительный выпуск, а основной соединитель принимает их только при точном совпадении owner `deep-screening`, задачи `SENSOR_SURFACE`, digest, свежести и настроенного режима. `LOCAL_RELEASE` требует `INFERENCE`/`LORA_ADAPTER`; `REMOTE_PILOT` требует `INFERENCE`/`REMOTE_PILOT` и не имеет права заявлять владельческую LoRA. Пока точного образа выбранного режима и решения о его испытании нет, этот рецепт не является работающей моделью и не должен запускаться с образом основного сервиса.

Основной сервис не запускает этот модуль автоматически. Скопируйте `model-module.env.example` в закрытый `compute-runtime/compute.env`, выберите `AELEV_DSS_COMPUTE_MODE`, укажите точный immutable image reference, тот же digest и принятые для выпуска пределы памяти и процессов и доставьте серверные `server.crt`, `server.key`, `client-ca.crt`. Для `REMOTE_PILOT` используется реализованный [владельческий шлюз](../compute-module/remote-pilot/README.md): дополнительно задайте точный региональный Base URL, один точный SPIFFE URI SAN основного runtime в `AELEV_DSS_MODEL_MODULE_ALLOWED_CLIENT_SPIFFE_ID` и смонтируйте API key только как read-only обычный файл `api-key`; remote overlay подключается station entry автоматически. Другой сертификат того же CA не авторизуется. Предварительная проверка, получение образа и запуск выполняются одинаково на поддерживаемых станциях через [единый вход](../compute-runtime/README.md):

```sh
sh compute-runtime/bootstrap.sh doctor --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh prepare --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh start --env-file compute-runtime/compute.env
```

На стороне основного сервиса задайте тот же `AELEV_DSS_COMPUTE_MODE`, точный HTTPS endpoint и digest выпуска, доставьте клиентское удостоверение в `secrets/model-client` и добавьте `compose.model-connector.yml` к обычному запуску. Остановка модуля не останавливает API/UI и не теряет входящие принятия, но состояние сервиса становится отрицательным, а обработка остаётся недоступной. Смена режима выполняется только после `PAUSE`, завершения активной аренды и `stop`; station entry не выбирает fallback.
