# Scope: native operator network, 19 November 2026

**Component PASS; full-platform acceptance remains open.** The [pre-edit plan](scope-operator-network-plan-20261119.md) reused HTTP phase `eb093f4` and existing SQL/Kafka/identity procedures. Estimate: 60–90 minutes, including 30 minutes resolving configuration scope before transport code. Implementation/native checks took approximately 90 minutes; evidence sealing and final source checks added approximately 20 minutes. Deep was unchanged during this phase.

## Proven scope

- **121 host and 121 packaged ARM64 tests, no skips**, full owner Pyright/Ruff PASS. Native Python is 3.13.7; host Python is 3.13.16. The prior 19 captured HTTP cases remain green. One Starlette/AnyIO deprecation warning is retained.
- **21 native checks** use canonical Scope API, built Nginx UI, existing sender and disposable SQL/JWKS fixtures. API, UI, sender and SQL have disjoint networks; cross-role requests use published endpoints with verified HTTPS or SQL TLS. Each incarnation has project-scoped resources and separate private keys.
- Existing identity preparation/migration create the actual schema. JWT signature/audience/role checks refuse anonymous/wrong-audience/wrong-role requests directly and through UI. A real SQL command, identical replay and revision conflict preserve the signed actor despite a forged actor header.
- During SQL loss API/UI liveness stays 200 and readiness becomes 503; SQL restart preserves command/receipt. Wrong CA/hostname refuse TLS. Actual Nginx upstream CA/name failures produce metadata 502 and readiness 503 while health stays 200; restoration recovers service.
- Packaged publisher probes report API/UI ONLINE and outbox OFFLINE because outbox was not started. This is observation, not Platform UI publication. Actual supervised HTTPS scrape is `up`; **7 pending records / 2495 bytes** survive sender restart with identical IDs/headers/digests (`f6415008ba636bbe127b927a2f60f886ec7df7d232f4563e3b25de368e89d62c`). Central delivery was unavailable.
- Linux DAC proves UID 10001 (API/sender) and 101 (UI) read only their own `0600` keys, including refusal from the other UID with GID 0. Whole-directory public configuration rejects drift/symlinks/partial replay.

All **88 catalogue roles** retain IDs, owners and kinds: 48 runtime / 40 operations. SQL-only workflow explicitly selects base/database recipes and does not acquire the new operator-profile subnet requirement. Base defaults/endpoints/local compatibility remain unchanged; no schema/domain/Kafka/process-control rewrite occurred.

## Artifacts and limits

[Bindings](scope-operator-network-20261119.json) record frozen source, final selectors, native images, runtime versions and cleanup. Tested implementation/build bytes match source-v2; later documentation and public env-example additions (`production`, existing immutable sender selector) are identified separately.

Sender reuses digest `7729a8f72ad4f536cdaf38eba599c6ebe5f1d3ba293777e567a3656004441f82`: actual ARM64 `795bac50fd86b47f470bd9ddb6370ea6c2c94e4d7a397c003f3ffcb873479410`, Prometheus 3.13.5. API SQLite is **3.40.1**, OpenSSL **3.0.17**; sender SQLite **3.53.4**, OpenSSL **3.5.9**. Observed versions do not close security gates; Scope domain storage is SQL, publisher journal/security admission remains separate.

Initial failures are retained: first test image omitted Kafka/Alembic files (four failures), corrected frozen image passed 121; first sender fixture certificate omitted DNS SAN `localhost`, so scrape success did not establish delivery. Correcting only disposable credentials produced real pending records. No verification bypass, endpoint substitution or stack rollback occurred.

Evidence is outside Git at `infrastructure-acceptance-20261118-ibjg5ysk/scope-asgi-20261119`. SQL dump and sender SQLite backup precede cleanup; **119 private files** were byte-verified in a `0600` archive before extracted keys were removed. Own temporary containers/volumes were removed and Engine/watch stopped; minimum free disk **18.14 GiB**, above 15 GiB. Final comparison retains **158 unchanged other containers** and discloses a parallel foreign `schedule_service` replacement/additions; that project was not touched/restored. Initial strict-comparison failure is retained.

This does not prove real Keycloak/browser login, physical multi-host operation, full owner startup, real policy/zone E2E, Platform UI publication, Delivery Gateway admission, independent security verification or release. No OpenAI inference or canonical `RESUME`. Next approved scope: Deep ASGI parity/network, then integrated owner startup. Official/internal grounds: [pre-edit plan](scope-operator-network-plan-20261119.md), [SPEC](../../services/research-management/discovery-scope/SPEC.md), [operator guide](../../services/research-management/discovery-scope/USER_MANUAL.md).
