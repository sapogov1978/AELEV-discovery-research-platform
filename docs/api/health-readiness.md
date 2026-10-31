# Health and readiness

`/healthz` proves only that the process is alive. `/readyz` proves the owner's bounded dependencies and exact schema/migration state required to accept work. `/status` exposes versioned technical state without secrets or unbounded error text.

Health never substitutes for authorization, contract compatibility, active grant, provider quota, queue state, or end-to-end delivery.
