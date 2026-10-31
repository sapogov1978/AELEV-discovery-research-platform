# Вычислительная станция Deep Screening

Этот каталог предоставляет одинаковые с Advance Screening и Translator действия `doctor`, `prepare`, `start`, `status` и `stop` для отдельного вычислительного bundle. Он запускает только точный образ Deep Screening из [compose.compute.yml](../compose.compute.yml); образ непосредственно реализует `/v1/status` и `/v1/infer`. `AELEV_DSS_COMPUTE_MODE=LOCAL_RELEASE` использует только внутреннюю управляющую сеть, а `REMOTE_PILOT` явно подключает [удалённый overlay](../compose.compute.remote-pilot.yml) с исходящим доступом и read-only credential. Отдельный совместимый engine не выбирается и не запускается.

Скопируйте [пример настроек](../deployment/model-module.env.example) в закрытый файл станции, замените все `REPLACE_WITH_*`, выберите ровно один `LOCAL_RELEASE` или `REMOTE_PILOT` и укажите immutable image reference `name@sha256:...`. Неизвестный, отсутствующий или повторённый режим закрыто отклоняется. На macOS/Linux используйте:

```sh
sh compute-runtime/bootstrap.sh doctor --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh prepare --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh start --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh status --env-file compute-runtime/compute.env
sh compute-runtime/bootstrap.sh stop --env-file compute-runtime/compute.env
```

На Windows используйте те же действия через `compute-runtime\bootstrap.ps1`. Требуются Python 3.13, локальный Docker в режиме Linux containers, собственная mTLS identity и совместимый с архитектурой станции точный образ. Для `REMOTE_PILOT` GPU не требуется: исходники и проверки отдельного шлюза находятся в [compute-module/remote-pilot](../compute-module/remote-pilot/README.md), а станции требуются опубликованный immutable image, региональный Model Studio Base URL, файл API key и точный разрешённый SPIFFE URI SAN клиентского удостоверения основного runtime. Пока manifest digest, выдача identity и живое испытание выпуска не приняты, `prepare` и `start` не являются основанием для `RESUME`.

Переключение режима начинается не здесь: сначала поставьте worker Deep Screening на `PAUSE` и дождитесь нулевой активности. После `stop` измените режим, image и digest как одну ревизию, выполните `doctor`, `prepare`, `start`, проверьте `status` и `/model/status`, затем явно выполните `RESUME`. Station entry никогда не переключает режим после ошибки самостоятельно.
