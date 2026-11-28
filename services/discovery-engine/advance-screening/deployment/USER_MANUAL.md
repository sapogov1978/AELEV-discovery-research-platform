# Руководство вычислительной установки Advance Screening

## Что предоставляет оператору владелец

- точный `name@sha256:...` black-box image;
- закрытый `compute.env` без provider/model параметров;
- серверную mTLS identity в `AELEV_ASC_COMPUTE_TLS_ROOT`;
- принятые memory/pids limits;
- ожидаемый release digest и отдельный quality/admission record.

## Запуск

```sh
python3 compute-runtime/station.py doctor --env-file compute-runtime/compute.env
python3 compute-runtime/station.py prepare --env-file compute-runtime/compute.env
python3 compute-runtime/station.py start --env-file compute-runtime/compute.env
python3 compute-runtime/station.py status --env-file compute-runtime/compute.env
```

Нужен локальный Docker в режиме Linux containers. Remote Docker, mutable tag, дополнительные services и provider overrides закрыто отклоняются. Provider image сам реализует `GET /healthz`, `GET /readyz` и `POST /v1/analyze`; DRP не устанавливает weights, engine или training runtime.

## Подключение core

Core получает только `AELEV_ASC_COMPUTE_ENDPOINT`, ожидаемый release descriptor digest и client mTLS files. Сначала выполните read-only status probe и один bounded inference при `PAUSED`. `READY` не заменяет quality admission. `RESUME` выполняется отдельно через Process Control после проверки очереди и активных аренд.

## Замена

Выполните `PAUSE`, дождитесь нуля активных аренд, сохраните журналы и данные, затем `stop` старого provider. Новый image/digest проходит `doctor`, status validation и bounded live-test. Не удаляйте старые данные, volumes или secrets ради переключения.
