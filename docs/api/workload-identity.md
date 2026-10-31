# Workload identity

Production workloads use exact SPIFFE URI identities issued through SPIRE and mTLS. Trusting a CA alone is insufficient: server and client authorization verify the exact allowed URI SAN, audience, scope and expiry.

Human identities use Keycloak/OIDC separately. Browser tokens are never reused as machine credentials.
