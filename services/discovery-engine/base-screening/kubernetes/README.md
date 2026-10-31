# Kubernetes-проверка Base Screening

Каталог содержит только Kind-конфигурацию и изолированный `network-e2e.yaml` для проверки default-deny, запрета прямого публичного egress, mTLS-доступа к Public Egress Gateway, блокировки внутренних и metadata-адресов и отказа при недоступности gateway. Это не production-манифест сервиса; рабочее развёртывание должно предоставить эквивалентные ограничения платформы и точную identity Base Screening.

Сценарий запускается через `test/run-kind-network-e2e.sh` и использует тестовый grant из `test/fixtures`.
