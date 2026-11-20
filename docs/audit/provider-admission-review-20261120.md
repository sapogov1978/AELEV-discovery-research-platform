# Проверка допуска трёх provider-выпусков, 2026-11-20

Результат — `AUDIT_PACKAGE_COMPLETE_ADMISSION_OPEN`. Точные source/image/evidence bindings прежних выпусков повторно сверены; новый security review выявил четыре HIGH package findings на каждой из шести платформенных ветвей и несоответствие одного прежнего CVE disposition официальной записи. Новый выпуск, security exception, `QUALITY_ADMITTED` или production readiness этим документом не объявляются. Проверяемые hashes, все findings, platform manifests, source paths и границы проверки находятся в [машиночитаемом отчёте](provider-admission-review-20261120.json).

Уточнение координатора: сохранённый Trivy `Metadata.ImageID` местами содержит digest release index, поэтому в новых строках он назван `retained_scanner_image_id`; скопированные исторические таблицы и исходные bytes сохранены. [Дополнительная OCI-привязка и шесть ARM64-диагностик](provider-security-native-20261120.md) отдельно подтверждают config digests и фактический Expat2.7.1. Эти наблюдения не закрывают security admission и не подменяют полную установку/current-policy quality.

Область согласована 2026-11-20 в 20:38:17 UTC: независимый audit/freshness package без OpenAI-вызовов, Docker, изменений provider source/dependencies, выпуска удостоверений, переключения runtime или `RESUME`. Исходный прогноз — 60–90 минут; дополнительный host-only rescan — 20–30 минут. Дополнительный шаг сверки applicability и оформления отчёта — 15–20 минут. Следующий суточный review назначен на 2026-11-21 в 20:38:17 UTC. Следующая реализация исправлений требует отдельного выбора подхода root reviewer.

## История проверена до реализации

Все три локальных `main` чистые. После source commit выпуска менялась только документация; runtime/dependency/provider lock/profile hashes совпадают. Remote fetch и новая registry/Cosign verification в этой фазе не выполнялись: повторно проверены байты 43 сохранённых файлов и их соответствие опубликованным release reports, включая manifest, подпись, provenance, SBOM, native scans/probes и quality evidence. Старая проверка подписи не обозначена как новая. Такой разбор сохраняет различие между [проверкой конкретного image digest и identity](https://docs.sigstore.dev/cosign/verifying/verify/) и [происхождением артефакта](https://slsa.dev/spec/v1.2/provenance).

| Provider | Выпуск / artifact source | Immutable image digest |
|---|---|---|
| Translation | `v0.2.1` / `846381021f53421d6046d8622c2b12e61277ffd7` | `sha256:9d1929bbf30c510f902b3ff2a80a905025ffe42ec915102d316385c02a9bcd9a` |
| Advance | `v0.1.5` / `e7fb2530bb2e2b3ef187501b33c715a836cc1f9e` | `sha256:e39ff8422fd0dcdea3d947c28d2db41e9618713b1a43c3118554b361a4db8662` |
| Deep | `v0.2.4` / `af4968b7cca397261a98d1b2c5d22cff6e3b1260` | `sha256:f9f732515f66855d4b3744b682276e1d99ff3f2f9fa1d327e0353109a22ab213` |

Полные registry refs, exact tag workflow identities и issuer `https://token.actions.githubusercontent.com`, оба platform manifest/attestation digest и release descriptor digest содержатся в JSON. Они согласованы с зафиксированным snapshot [platform lock](../../dependencies/platform.lock.json). Translation не использует screening `release.json`: его opaque contract нельзя заменять схемой Advance/Deep.

Исходные отчёты владельцев: [Translation v0.2.1](https://github.com/sapogov1978/AELEV-translation-provider/blob/8c2534f2e956278ec2b67eb9c47df26e9aed7d2b/docs/audit/provider-release-v0.2.1-20261113.md), [Advance v0.1.5](https://github.com/sapogov1978/AELEV-advance-screening-provider/blob/e1ef027816665195dfc910a428a1e0daefd50775/docs/audit/provider-release-v0.1.5-20261113.md), [Deep v0.2.4](https://github.com/sapogov1978/AELEV-deep-screening-provider/blob/7ab9cb50d3204013412588d833b38bd5d2597fae/docs/audit/provider-release-v0.2.4-20261113.md). Все quality results здесь исторические и не запускались повторно.

## Что уже доказано и не повторяется

| Сохранённое доказательство | Достаточная область прежнего результата | Что оно не допускает автоматически |
|---|---|---|
| [Native provider identity, 2026-11-14](native-provider-identity-20261114.json) | Все три exact image: SPIRE SVID renewal, withdrawal/recovery, anonymous/foreign rejection | Новую постоянную установку, текущие grants и owner quality admission |
| Infra `docs/audit/translator-psycopg-main-20261114.json` | Финальный подписанный main worker `sha256:03191fa5d88e855e370f21cf4fc785f9f035d460449375566e480681ad01958d` уже получил scoped image admission | Общую production-приёмку; более ранний worker-candidate report заменён этим результатом |
| Infra `docs/audit/translator-network-queue-20261117.json` | Реальный SQL/Kafka/HTTPS worker→provider, normal/priority, crash после ACK и replay без повторного вычисления | Текущую локализацию действующей policy и полный каскад |

Точные локальные refs и SHA-256 этих трёх отчётов записаны в JSON. Native identity delivery следует существующему [SPIFFE Workload API](https://spiffe.io/docs/latest/spiffe-specs/spiffe_workload_api/); новый issuer не создаётся. Физическое размещение на разных компьютерах остаётся пользовательским `TODO-MVP` и не возвращается как блокер.

Историческое качество имеет ограниченную область: Translation — 20 реальных запросов на repository-owned synthetic segments; Advance и Deep — по одному реальному regression с настоящими материалами, собранными evaluator через owner code. Это не deployed Gateway collection и не действующая очередь новой установки. Исторический Advance `policy_ref` — `sha256:42ab853736a92014343b4b5c50e42ea9c632611519634f151e260148a7bb8be5`; Deep instruction — `sha256:e9a44c04721b1f328146ea920ddc30f291303bcb61faf65584f66db95fe1305c`. Эти значения не подставляются как текущие scopes.

## Fresh security: метод и границы

Повторно использован прежний Trivy `0.76.1` для Darwin arm64. Cached archive и binary проверены по официальным release checksums до запуска; binary SHA-256 — `5c03401caf9d3cc04d9e0c7f3abd102e97518e8237465cce702162b605535e8d`. Ничего не устанавливалось в систему. Использованы отдельные private cache, пустой Docker config и пустой ignore file; credentials не применялись. Исходные scans и signed SBOM сохранены.

Первый запуск [Trivy SBOM](https://trivy.dev/docs/latest/target/sbom/) на шести оригинальных signed SPDX вернул ноль findings, но распознал только 16 PyPI packages из 114 компонентов и `OS family=none`. Все шесть результатов сохранены как `COVERAGE_INCOMPLETE`; ноль не является security pass.

Для исправления покрытия применён документированный [Trivy convert](https://trivy.dev/docs/latest/configuration/reporting/#converting) к полному прежнему native JSON. До конвертации проверены его exact image reference/index digest, image ID, architecture и platform manifest. Затем отдельно сверено точное равенство имён и версий **96 Debian + 16 PyPI packages** между native JSON и signed inventory; PyPI names сопоставлены по [официальной нормализации](https://packaging.python.org/en/latest/specifications/name-normalization/). Новый derived SPDX явно unsigned; он не заменяет и не доподписывает прежнюю attestation. Compiled `python 3.13.7` и root `sbom` FILE остаются за пределами OS/PyPI scan. Все шесть derived scans сохранили Debian `12.15` и полный inventory. Это обновлённый inventory scan, а не новый native image/filesystem gate; metadata не переписывалась для выдачи одного за другое.

Одна и та же [Trivy DB](https://trivy.dev/docs/latest/configuration/db/) использована для всех ветвей: `UpdatedAt=2026-11-20T18:59:53.336130625Z`, `NextUpdate=2026-11-21T18:59:53.336130255Z`, DB SHA-256 `1c7f2883070385e7540c75c0bb31bbb6840edc05c76785a3075ff49933028d56`. Это snapshot, а не бессрочный допуск.

| На каждой платформе каждого provider | CRITICAL | HIGH | MEDIUM | LOW | UNKNOWN |
|---|---:|---:|---:|---:|---:|
| Прежний native scan | 1 | 35 | 106 | 88 | 4 |
| Новый полный derived inventory scan | 1 | 38 | 109 | 90 | 12 |

Из 39 нынешних HIGH/CRITICAL package findings 35 совпадают с неизменёнными прежними rules, четыре новых не имеют disposition. Это сравнение правил, не новый security admission. Все lower/UNKNOWN findings также сохранены; текущий gate не превращает их в ноль. Полный raw delta и 13 новых CVE identifiers приведены в JSON.

## Новые и несогласованные findings

**CVE-2025-6020 — OPEN.** Все шесть inventory содержат `libpam-modules`, `libpam-modules-bin`, `libpam-runtime`, `libpam0g` версии `1.5.2-6+deb12u2`, четыре HIGH findings. [Официальный Debian tracker](https://security-tracker.debian.org/tracker/CVE-2025-6020) сейчас явно считает Bookworm revision уязвимым: исправление применилось некорректно при сборке. В сохранённой записи нет исправленной Bookworm revision. [Upstream advisory](https://github.com/linux-pam/linux-pam/security/advisories/GHSA-f9p8-gjr4-j9gx) указывает fixed upstream `1.7.1`. Условия эксплуатации связаны с `pam_namespace`, polyinstantiated directories, контролируемыми пользователем путями и гонками между mount namespaces.

Точные прежние probes на обоих interpreters/архитектурах подтверждают UID `10001`, capabilities `0`, read-only root, no-new-privileges, empty fstab и отсутствие application process/dynamic-native APIs; при импорте engine definitions в записанной ELF inventory нет PAM paths. Однако probe не проверял отдельный запрет `pam_*` symbols, полную PAM configuration и весь lifetime настоящего запроса. Это факты для следующего applicability review, а не exhaustive proof или новое исключение.

Вариант исправления с сохранением принятой Bookworm/PAM 1.5.2 линии — отдельно проверить backport официальных fixes [475bd60](https://github.com/linux-pam/linux-pam/commit/475bd60c552b98c7eddb3270b0b4196847c0072e), [592d84e](https://github.com/linux-pam/linux-pam/commit/592d84e1265d04c3104acee815a503856db503a1), [976c200](https://github.com/linux-pam/linux-pam/commit/976c20079358d133514568fc7fd95c02df8b5773) и доказать их применение сборкой/проверками. Patch bytes/hashes сохранены; backport не применён, не собран, не выбран. Переход на upstream 1.7.1 также не согласован. Любое изменение package bytes потребует новых native amd64/arm64 image, SBOM, provenance, signature, digest и release/security/quality gates.

**CVE-2026-76844 — STALE_OR_MISMATCHED_POLICY.** Одинаковый `tools/provider_security.py` SHA-256 `3aaa2da1a623de6b4024ae96a672e42cef2933be771b3c540a479fa858c2e010` во всех provider относит этот ID к zlib `gz*write`. [Текущая официальная запись](https://security-tracker.debian.org/tracker/CVE-2026-76844) описывает `webpack-dev-middleware` path traversal, `NOT-FOR-US`. Старое raw finding сохранено вместе с exact scan hashes; ID исчез из fresh scan. Нельзя считать прежнюю расшифровку актуальной. Policy не менялась, новое исключение не добавлялось. Отдельный существующий zlib `CVE-2026-85091` не смешивается с этим ID.

**Compiled CPython — отдельный OPEN review.** OS/PyPI rescan не проверяет весь CPython `3.13.7` и его bundled code. Прежний runtime review покрывает конкретные TLS context lifetime/wrap_bio условия и исключение четырёх compromised CA roots. Актуальный первичный список из четырёх fingerprints совпал со всеми 12 retained native probes; это не означает установку Python security patches. [Python 3.13.18](https://www.python.org/downloads/release/python-31318/) содержит дополнительные исправления Expat, tarfile, email, tempfile и cookiejar. Compiled `pyexpat` присутствует в retained ELF inventory; его точная версия и reachable XML/import paths требуют отдельной проверки. Deep `media.py` передаёт проверенные supplied bytes как opaque file/image parts и не распаковывает XLSX/PDF локально; этот факт не является полной проверкой зависимостей/документов. `3.13.18` — документированный кандидат той же minor line, не согласованное обновление pinned `3.13.7`.

Fresh OpenSSL findings тоже сохранены. [Advisory 2026-11-17](https://openssl-library.org/news/secadv/20261117.txt) для `CVE-2026-107493` требует non-NULL caller-supplied X509_INFO stack; собственные TLS CA loaders OpenSSL используют NULL. Public fixes уже есть, релизы запланированы на 2026-12-01; для 3.0 указана premium-support `3.0.24`. Они не установлены. Дополнительные DANE/DTLS случаи требуют exact-role review и не исключаются данным отчётом.

## Точные входы для окончательной установки

Используются существующие [opaque compute contract](../api/model-compute.md), [Advance owner validator](../../services/discovery-engine/advance-screening/src/advance_screening/compute_admission.py), [Deep owner validator](../../services/discovery-engine/deep-screening/src/deep_screening/compute_admission.py) и [private assembly contract](../api/platform-assembly.md). Новый общий quality schema не создаётся, содержимое provider implementation не становится частью consumer contract.

Advance/Deep запись требует exact owner/task, `image_digest`, `release_digest`, SHA-256 самих bytes, `admission_id`, `approved_by`, `approved_at`, `expires_at`, evidence digests `release`/`quality`/`deployment` и status `QUALITY_ADMITTED`. Advance scope содержит фактический `policy_refs`, Deep — `instruction_digests`; wildcard и перенос исторического scope недопустимы. Срок должен удовлетворять `approved_at <= now < expires_at`. До настоящего current-policy/instruction + runtime evidence эти файлы здесь не создаются и не обозначаются готовыми.

Assembler получает owner-prepared файлы как opaque `instances[ID].private_files['secrets/...']={source,sha256,mode}` под новым private `input_root`, с mode `0600`/`0640`; admission/identity/grant проверяет существующий владелец. Consumer secret root содержит только собственный identity material, не OpenAI key provider. Для Translator остаются отдельные provider/worker pins, identities, caller policy/egress grant, provider-owned credential file ref и actual owner localization/semantic evidence. Значения credentials не читались и не публиковались.

| Оставшийся gate | Что требуется | Зависимость от общего runtime |
|---|---|---|
| Current provider security | Решение по PAM и stale CVE rule, отдельный compiled CPython review, применимый native image gate | Нет, можно продолжать независимо после root review выбранного подхода |
| Current owner quality/admission | Действующие policy/instruction, реальные owner-collected queue materials небольшой зоны, exact release/quality/deployment digests и конечный owner-approved срок | Да |
| New installation identity/grants | Свежая native identity delivery и конкретные caller/egress grants по прежним helpers | Да; повторять закрытые component proofs не требуется |
| Full current-policy E2E | Полный inventory start/readiness, localization и Base→Advance→Deep, достоверные UI/metrics и recovery evidence | Да, root integration |

Проверка совместимости перед оформлением: Kafka-only domain transport, независимые владельцы/replicas, distributed и single-machine placement, opaque provider boundary, сохранение очередей и прежних stack pins не изменены. Security findings не скрыты и не разрешают автоматически выбрать обновление или возобновить обработку. Этот package отделяет уже закрытые component proofs от обязательных доказательств новой установки.
