# Audit scope

The audit repository contains the complete tracked source snapshot for `services/infrastructure`, `services/research-management`, and `services/discovery-engine`, including the in-scope uncommitted working-tree additions present at extraction time.

The source repository remains unchanged. No source file, branch, remote, container, volume, queue, database, or runtime process was removed, reset, started, stopped, or reconfigured by the extraction.

The source repository's global shared domain catalog is excluded because the copied services are already self-contained and the catalog contains unrelated bounded contexts. Service-local digest-pinned contract artifacts remain the executable contract inputs of this snapshot.

Source-compatible technical identifiers such as environment-variable prefixes, HTTP header names, package namespaces, archive metadata keys, and vendored artifact names are retained where changing them would alter executable contracts. They are compatibility identifiers, not the standalone product name or application-domain semantics. New public documentation and visible product branding use Discovery Research Platform (DRP).
