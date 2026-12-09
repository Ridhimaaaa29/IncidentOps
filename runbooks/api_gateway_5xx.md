---
runbook_id: RB-GW-002
service: api-gateway
severity: P2
risk_level: medium
---
# API Gateway Bad Config / Canary Rollback
- **Symptoms:** Sudden spike in 502/503 responses right after a config push or canary deployment.
- **Dry-Run Check:** `gateway_config_diff --service api-gateway --dry-run`
- **Remediation Command (rollback):** `kubectl rollout undo deployment/api-gateway -n prod`
- **Revert Command:** `kubectl rollout history deployment/api-gateway -n prod`
- **Verification Metric:** `gateway_502_rate < 0.5%` and `p99_latency_ms < 250` for 3 minutes.