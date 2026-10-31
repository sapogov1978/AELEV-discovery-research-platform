# Translation contracts

Translator is a domain-neutral Kafka service. Requests carry exact source text, source/target languages, immutable identity and digest; results correlate the request and preserve success/failure plus measured execution duration when known.

Translator does not know the caller's policy version, screening stage, downstream use, or model family. A provider adapter remains internal to Translator. Operator preview also travels through Kafka and cannot bypass the normal request/result contracts.
