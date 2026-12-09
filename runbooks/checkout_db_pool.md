---
runbook_id: RB-DB-001
service: checkout-service
severity: P1
risk_level: high
---
# Checkout DB Connection Pool Exhaustion
- **Symptoms:** Elevated 503/504 errors, p99 latency spike, `FATAL: sorry, too many clients already` or connection pool wait timeouts.
- **Dry-Run Check:** `pg_stat_activity_check --service checkout-service --dry-run`
- **Remediation Command (restart):** `kubectl rollout restart deployment/checkout-service -n prod`
- **Revert Command:** `kubectl rollout undo deployment/checkout-service -n prod`
- **Verification Metric:** `http_5xx_rate < 1.0%` and `db_pool_wait_ms < 50` for 3 minutes.