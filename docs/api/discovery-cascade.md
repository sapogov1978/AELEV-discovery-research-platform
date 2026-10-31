# Контракт каскада Discovery

| Переход | Семейство событий | Ключ |
|---|---|---|
| Zone Ingestion -> Base Screening | delegation snapshot/delta/lifecycle | domain or zone identity |
| Base -> Advance | admitted material and revocation | site identity |
| Advance -> Deep | accepted site and revocation | `site_id` |
| Discovery Scope -> Deep | target admission/mode/revocation | `target_id` |
| Deep -> external boundary | research package and revocation | `target_id` |
| Deep -> Zone Ingestion | temporary zone file submission | temporary file identity |

`target_id` identifies the exact normalized target URL including path. `origin_id` identifies only the technical origin boundary. Admission for one target never authorizes a sibling path.

Base Screening never emits a link frontier. Deep Screening may follow links only inside the admitted target boundary and fixed research limits. A discovered new domain is emitted only as a temporary zone file submission and cannot directly create Base Screening work.
