# Шлюз удалённого пилота Deep Screening

Этот компонент является точным владельческим вычислительным модулем режима `REMOTE_PILOT`. Он принимает только внутренние `/v1/status` и `/v1/infer` Deep Screening, а официальный Alibaba Model Studio Responses API остаётся внутренней деталью образа и не становится контрактом основного runtime.

Шлюз закрепляет `qwen3.8-max-0902`, `reasoning.effort=xhigh`, один последовательный вызов и строгий JSON Schema результата `SENSOR_SURFACE`. Периодическая проверка `GET /api/v1/models` подтверждает credential и доступность точной ревизии без платного inference. `READY` публикуется только после успешной проверки; отсутствие ключа, отказ авторизации, квота и недоступность провайдера дают `BLOCKED` с точным кодом.

Перед внешним вызовом шлюз повторно проверяет владельческий конверт, target boundary, закрытые limits, digests и фактически прочитанные документы. Внешняя модель получает фиксированную системную инструкцию шлюза и только digest внутренней инструкции; сам внутренний текст, свободные комментарии, описания и identifiers операторской директивы наружу не передаются. Сохраняются только положительный вердикт и допущенные публичные URL. Очевидные credentials закрыто отклоняются, адреса электронной почты и телефонные номера в публичном тексте заменяются маркерами. URL с query, IP literals, локальные доменные суффиксы, соседние paths и другой origin исключаются. Ответ модели повторно проверяется по документам, target boundary и evidence digest до возврата основному runtime.

Шлюз не выполняет автоматический retry и не меняет режим вычисления. Timeout или сетевой разрыв после возможной отправки превращается в `REVIEW` с причиной `DSS_REMOTE_PROVIDER_RESULT_UNKNOWN`; задание не выдаётся за обработанное и не отправляется провайдеру повторно. Ошибка credential или квоты блокирует модуль до следующей успешной периодической проверки.

## Сборка и проверка

Зависимости определены только [pyproject.toml](pyproject.toml) и [poetry.lock](poetry.lock). Локальные проверки:

```sh
poetry install --with dev --no-root
poetry run ruff check .
poetry run ruff format --check .
poetry run pyright
poetry run pytest
docker build -t aelev-deep-screening-remote-pilot:candidate .
```

Локальный tag и Docker image ID не являются допуском. После проверки образ публикуется в разрешённый registry, его manifest digest фиксируется как `name@sha256:...`, а тот же владельческий digest передаётся в `AELEV_DSS_MODEL_MODULE_RELEASE_DIGEST`. Station entry не принимает mutable tag.

## Секреты и удостоверения

Provider API key существует только в абсолютном read-only файле `AELEV_DSS_REMOTE_PROVIDER_API_KEY_FILE`; symlink, пустой, содержащий пробелы или слишком большой файл отклоняется. Ключ перечитывается при каждой проверке и ротация не требует пересборки образа. Значение ключа, provider response body и полный вход не журналируются.

Production-вход требует `server.crt`, `server.key` и `client-ca.crt` в `AELEV_DSS_MODEL_MODULE_TLS_ROOT`; клиент основного runtime получает отдельные `client.crt`, `client.key` и `ca.crt`. `AELEV_DSS_MODEL_MODULE_ALLOWED_CLIENT_SPIFFE_ID` закрепляет один точный URI SAN основного runtime: другой сертификат того же доверенного CA, отсутствие URI SAN или несколько URI SAN закрыто отклоняются. Незашифрованный режим допустим только при явном `AELEV_DSS_MODEL_MODULE_INSECURE_LOCAL=true`, loopback bind и без настройки identity.
