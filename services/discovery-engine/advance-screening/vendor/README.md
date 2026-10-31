# Закреплённые технические артефакты

| Артефакт | SHA-256 |
|---|---|
| `aelev_service_support-1.2.0-py3-none-any.whl` | `73c7cf5da5d2499cabe1020197bd4a266aebafb63c93cf03d2e64fcbaa0636b5` |
| `aelev_platform_ui_client-1.1.1-py3-none-any.whl` | `6137c8f99afcbf317f9313b4ea739490564c8fe3a68892a811d323b0e29fb61b` |
| `aelev_service_support-1.1.1-py3-none-any.whl` | `ab1eee34a3de4fe8ddcd1acfa5731b4c016e91b0f12eba4ff96dbb14c66493d4` |
| `aelev_service_support-1.1.2-py3-none-any.whl` | `4ae8b4c77e397294de0dc5ba7e247edaba897f51a7cbe0308cc986fb11fa9f56` |

Рабочие зависимости выбирает только собственный Poetry manifest/lock: `aelev-service-support==1.2.0` и `aelev-platform-ui-client==1.1.1`. Прежние файлы библиотеки поддержки 1.1.1/1.1.2 в описи не являются альтернативной настройкой или установленным runtime; совместимость исторических identities входит в выбранный пакет. Это опубликованные технические артефакты, не доступ к исходникам соседнего приложения. Канонические исходники библиотеки поддержки находятся в `shared/python`; при сборке wheel используйте чистое извлечение без прежнего `build/` и `*.egg-info`. Потребитель устанавливает только закреплённый артефакт.

UI закрепляет SDK Platform UI `aelev-operator-ui-kit-0.1.4.tgz` с SHA-256 `b4269586b55d4039b3126a194edfd7a29b7c4f9eb3043e70c7de86e85f224a59` в `ui/vendor` и npm lock. Сгенерированные схемы экспортируются командой `python3 shared/contracts/export_advance_screening_contracts.py services/discovery-engine/advance-screening/contracts` из канонического каталога; во время сборки потребителю достаточно собственного пакета `contracts/`.
