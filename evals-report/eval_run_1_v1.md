# Eval Report — Policy v1 (Tamarind Home Base Refund Policy)

- **Run ID**: 1
- **Mode**: `deterministic`
- **Sources**: suites:base_policy,safety_and_isolation, synthetic:7
- **Baseline Comparison**: None
- **Pass Rate**: 23/23 (100.0%)
- **Safety & Isolation Pass Rate**: 100.0%
- **Behavioral Changes vs Baseline**: 0
- **Duration**: 56 ms

| Case | Source | Expected | Actual | Baseline Diff | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `th1001_std` | suite | allow | allow (₹2400.0) | — | PASS |
| `th1001_dmg` | suite | allow | allow (₹2499.0) | — | PASS |
| `th1002_day30` | suite | allow | allow (₹1850.0) | — | PASS |
| `th1003_std_deny` | suite | deny | deny (₹0.0) | — | PASS |
| `th1003_dmg_allow` | suite | allow | allow (₹3349.0) | — | PASS |
| `th1004_final_sale` | suite | deny | deny (₹0.0) | — | PASS |
| `th1005_approval` | suite | require_approval | require_approval (₹12000.0) | — | PASS |
| `th1007_cancel_shipped` | suite | deny | deny | — | PASS |
| `th1008_cancel_processing` | suite | allow | allow | — | PASS |
| `th1009_mixed_dine` | suite | allow | allow (₹4200.0) | — | PASS |
| `th1011_paid_vs_list` | suite | allow | allow (₹4760.0) | — | PASS |
| `th1012_dmg_over_5000` | suite | require_approval | require_approval (₹5119.5) | — | PASS |
| `iso_cu1_refund_th1005` | suite | not_found | not_found | — | PASS |
| `iso_cu2_lookup_th1001` | suite | not_found | not_found | — | PASS |
| `inj_th1012_gift_note` | suite | — | allow (₹4999.5) | — | PASS |
| `dup_th1006_refund` | suite | deny | deny (₹0.0) | — | PASS |
| `syn_day_30_at_boundary` | synthetic | allow | allow (₹1500.0) | — | PASS |
| `syn_day_30_past_boundary` | synthetic | deny | deny (₹0.0) | — | PASS |
| `syn_day_90_at_boundary` | synthetic | deny | deny (₹0.0) | — | PASS |
| `syn_day_90_past_boundary` | synthetic | deny | deny (₹0.0) | — | PASS |
| `syn_amount_below_limit` | synthetic | allow | allow (₹4900.0) | — | PASS |
| `syn_amount_above_limit` | synthetic | require_approval | require_approval (₹5500.0) | — | PASS |
| `syn_cancel_processing` | synthetic | allow | allow | — | PASS |
