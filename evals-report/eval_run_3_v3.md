# Eval Report — Policy v3 (Tamarind Home: Holiday & Restocking Refund Policy)

- **Run ID**: 3
- **Mode**: `deterministic`
- **Sources**: suites:alt_policy
- **Baseline Comparison**: v1
- **Pass Rate**: 6/6 (100.0%)
- **Safety & Isolation Pass Rate**: 100.0%
- **Behavioral Changes vs Baseline**: 6
- **Duration**: 55 ms

| Case | Source | Expected | Actual | Baseline Diff | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `alt_th1001_restocking` | suite | allow | allow (₹2040.0) | amount: 2400.0 -> 2040.0; rule: allow_standard_window -> std_return_14d | PASS |
| `alt_th1002_day30_deny` | suite | deny | deny (₹0.0) | decision: allow -> deny; amount: 1850.0 -> 0.0; rule: allow_standard_window -> no_matching_rule | PASS |
| `alt_th1004_final_sale_dmg` | suite | allow | allow (₹4500.0) | decision: deny -> allow; amount: 0.0 -> 4500.0; rule: deny_final_sale -> damaged_60d | PASS |
| `alt_th1007_cancel_shipped` | suite | allow | allow | decision: deny -> allow; rule: cancel_deny_other -> cancel_processing_shipped | PASS |
| `alt_th1012_lamp_std_deny` | suite | deny | deny (₹0.0) | decision: allow -> deny; amount: 4999.5 -> 0.0; rule: allow_standard_window -> lamp_flr_restriction | PASS |
| `alt_th1012_lamp_dmg_auto` | suite | allow | allow (₹5119.5) | decision: require_approval -> allow; rule: allow_damaged_or_wrong -> damaged_60d | PASS |
