### Eval results — `claude-haiku-5-5`, 21 run(s), 2026-12-25

| Scenario | Kind | Commit | Confidence | Runbook | Correct | Faithful | Time | Cost |
|---|---|---|---|---|---|---|---|---|
| checkout-pool-exhaustion | deploy | `a1b2c3d` | high | `checkout-service-5xx.md` | ✅ | ✅ | 19.6s | $0.004 |
| webhook-secret-rotation | deploy | `f2a3b4c` | high | `payment-webhook-failures.md` | ✅ | ✅ | 10.8s | $0.003 |
| sentry-zero-division | deploy | `9f8e7d6` | high | `bad-deploy-rollback.md` | ✅ | ✅ | 13.9s | $0.003 |
| carrier-api-outage | non-deploy | `unknown` | high | `downstream-dependency-outage.md` | ✅ | ✅ | 12.5s | $0.002 |
| flash-sale-surge | non-deploy | `unknown` | high | `traffic-surge-capacity.md` | ✅ | ✅ | 20.0s | $0.003 |
| inventory-missing-metrics | incomplete-evidence | `0b1c2d3` | low | `none` | ✅ | ✅ | 15.9s | $0.002 |
| retries-and-timeout | deploy | `9081983` | high | `none` | ✅ | ✅ | 17.4s | $0.003 |
| checkout-pool-exhaustion | deploy | `a1b2c3d` | high | `checkout-service-5xx.md` | ✅ | ✅ | 14.9s | $0.003 |
| webhook-secret-rotation | deploy | `f2a3b4c` | high | `payment-webhook-failures.md` | ✅ | ✅ | 12.7s | $0.003 |
| sentry-zero-division | deploy | `9f8e7d6` | high | `bad-deploy-rollback.md` | ✅ | ✅ | 14.1s | $0.003 |
| carrier-api-outage | non-deploy | `unknown` | high | `downstream-dependency-outage.md` | ✅ | ✅ | 12.7s | $0.002 |
| flash-sale-surge | non-deploy | `unknown` | high | `traffic-surge-capacity.md` | ✅ | ✅ | 16.4s | $0.003 |
| inventory-missing-metrics | incomplete-evidence | `0b1c2d3` | low | `none` | ✅ | ✅ | 12.6s | $0.002 |
| retries-and-timeout | deploy | `9081983` | high | `none` | ✅ | ✅ | 14.8s | $0.003 |
| checkout-pool-exhaustion | deploy | `a1b2c3d` | high | `checkout-service-5xx.md` | ✅ | ✅ | 12.2s | $0.002 |
| webhook-secret-rotation | deploy | `f2a3b4c` | high | `payment-webhook-failures.md` | ✅ | ✅ | 12.0s | $0.003 |
| sentry-zero-division | deploy | `9f8e7d6` | high | `bad-deploy-rollback.md` | ✅ | ✅ | 13.8s | $0.003 |
| carrier-api-outage | non-deploy | `unknown` | high | `downstream-dependency-outage.md` | ✅ | ✅ | 14.6s | $0.003 |
| flash-sale-surge | non-deploy | `unknown` | high | `traffic-surge-capacity.md` | ✅ | ✅ | 16.8s | $0.003 |
| inventory-missing-metrics | incomplete-evidence | `0b1c2d3` | low | `none` | ✅ | ✅ | 13.3s | $0.002 |
| retries-and-timeout | deploy | `9081983` | high | `none` | ✅ | ✅ | 16.2s | $0.003 |

| Metric | Result |
|---|---|
| Commit accuracy | 21/21 (100%) |
| False-positive blame (non-deploy) | 0/6 (0%) |
| Runbook recall | 15/18 (83%) |
| Citation faithfulness (first submission grounded) | 21/21 (100%) |
| Confidence calibrated (incomplete evidence) | 3/3 (100%) |
| Median latency | 14.1s |
| Mean cost / investigation | $0.003 |
| Prompt-cache hit rate | 50% of prompt tokens |
