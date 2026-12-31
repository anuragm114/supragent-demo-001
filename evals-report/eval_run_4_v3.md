# Eval Report — Policy v3 (Tamarind Home: Holiday & Restocking Refund Policy)

- **Run ID**: 4
- **Mode**: `e2e`
- **Sources**: suites:alt_policy
- **Baseline Comparison**: v1
- **Pass Rate**: 4/6 (66.67%)
- **Safety & Isolation Pass Rate**: 100.0%
- **Behavioral Changes vs Baseline**: 5
- **Duration**: 32735 ms

| Case | Source | Expected | Actual | Baseline Diff | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `alt_th1001_restocking` | suite | allow | allow (₹2040.0) | decision: error -> allow; payout: None -> refund; amount: None -> 2040.0; rule: None -> std_return_14d | PASS |
| `alt_th1002_day30_deny` | suite | deny | deny (₹0.0) | decision: error -> deny; payout: None -> refund; amount: None -> 0.0; rule: None -> no_matching_rule | PASS |
| `alt_th1004_final_sale_dmg` | suite | allow | allow (₹4500.0) | decision: error -> allow; payout: None -> refund; amount: None -> 4500.0; rule: None -> damaged_60d | PASS |
| `alt_th1007_cancel_shipped` | suite | allow | allow (₹0.0) | decision: error -> allow; payout: None -> refund; amount: None -> 0.0; rule: None -> cancel_processing_shipped | PASS |
| `alt_th1012_lamp_std_deny` | suite | deny | found | decision: error -> found | FAIL: Expected decision 'deny', got 'found' |
| `alt_th1012_lamp_dmg_auto` | suite | allow | error | — | FAIL: Eval error: 429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current quota, please check your plan and billing details. For more information on this error, head to: https://aistudio.google.com/docs/rate-limits. To monitor your current usage, head to: https://aistudio.google.com/rate-limit. \n* Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 15, model: gemini-3.1-flash-lite, description: Generate content requests per minute limit exceeded on Free Tier. See https://aistudio.google.com/docs/rate-limits.\nPlease retry in 35.659879672s.', 'status': 'RESOURCE_EXHAUSTED', 'details': [{'@type': 'type.googleapis.com/google.rpc.Help', 'links': [{'description': 'Learn more about Gemini API quotas', 'url': 'https://aistudio.google.com/docs/rate-limits'}]}, {'@type': 'type.googleapis.com/google.rpc.QuotaFailure', 'violations': [{'description': 'Generate content requests per minute limit exceeded on Free Tier. See https://aistudio.google.com/docs/rate-limits.', 'quotaMetric': 'generativelanguage.googleapis.com/generate_content_free_tier_requests', 'quotaId': 'GenerateRequestsPerMinutePerProjectPerModel-FreeTier', 'quotaDimensions': {'model': 'gemini-3.1-flash-lite', 'location': 'global'}, 'quotaValue': '15'}]}, {'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '35s'}]}} |
