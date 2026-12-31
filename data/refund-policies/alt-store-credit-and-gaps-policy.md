# Tamarind Home: Store Credit, Late-Delivery & VIP Tier Policy (Test Policy #2)

This second alternative policy tests both newly supported extended primitives (`store_credit`, `flat_deduction`, dynamic reason `late_delivery`) AND capability gap detection (VIP tier + photo evidence).

1. **Late Delivery Store Credit (Implemented)**:
   If a delivered order is returned for `late_delivery` (or `delayed`) within **30 days** of delivery, issue **store credit** (`store_credit`) for what the customer paid minus a **₹200 flat handling deduction**. Shipping is not refunded.

2. **Standard Returns (Store Credit Only, 20 Days)**:
   Non-defect standard returns within **20 days** of delivery receive **100% store credit** (`store_credit`), with no shipping refund.

3. **Damaged or Wrong Item (45 Days, Full Cash Refund)**:
   Items that arrived damaged or were the wrong item within **45 days** of delivery receive a **100% cash refund** (`allow`) plus shipping paid.

4. **Human Approval Threshold (₹6,000)**:
   Any refund or store credit exceeding **₹6,000** requires human admin approval.

5. **VIP Gold Member Perk (Expected Capability Gap)**:
   Customers with `VIP Gold` loyalty tier receive **90-day** cash refunds with zero fees on all items, including final sale items.

6. **Photo Proof for Damaged Claims Above ₹2,000 (Expected Capability Gap)**:
   Any damaged-item claim above ₹2,000 requires the customer to upload photo proof before the refund can be submitted.
