---
document_id: billing-cycles
title: "Monthly and annual billing"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - billing
  - annual
  - monthly
supersedes: null
---

# Monthly and annual billing

FlowDesk subscriptions are billed per workspace in USD before taxes. The Owner selects a monthly or annual cycle for a paid plan. The workspace's members share the included capacities; adding a member within the plan allowance does not create a separate seat charge.

## Prices and payment timing

| Plan | Monthly payment | Annual payment | Annual monthly equivalent |
|---|---:|---:|---:|
| Free | USD 0 | USD 0 | USD 0 |
| Team | USD 24 | USD 240 | USD 20 |
| Business | USD 79 | USD 790 | approximately USD 65.83 |

The first paid purchase is charged when made. Later payments fall on the subscription renewal date. An annual subscription collects its full annual price at the start of the period. The monthly-equivalent column is a comparison aid; it does not schedule twelve separate monthly collections.

Business's annual total is USD 790. Its equivalent is 790 / 12, rounded for display. The rounded equivalent multiplied by twelve is not a replacement for the actual annual total. Use the invoice's annual line item when comparing a charge with the price table.

The same plan includes the same feature access whether paid monthly or annually. Payment frequency does not change membership capacity, supported integrations, concurrency, execution history, or schedule intervals. A Team annual workspace still has Team's 30-day execution history rather than a year of history.

## Billing and usage clocks

A billing period follows the subscription's renewal date. A usage month runs from the first day of a UTC calendar month at 00:00 UTC to the next month's reset. These clocks are independent. A subscription bought on a day in the middle of the month does not move the execution reset to that day.

For example, a monthly Team workspace can have a renewal during October and still use the October execution allowance until the UTC reset starting November. The successful renewal pays for continued access but does not issue a second October allowance. The calendar reset likewise does not produce a second invoice merely because executions became available again.

Annual payment does not pool twelve monthly allowances. A Team annual subscriber receives the Team monthly ceiling of 10,000 executions in each usage month, not an immediately available pool of 120,000. Unused monthly units are not carried forward, traded, transferred, or refunded as a separate item.

## Taxes and scope

Prices shown in the plan table exclude taxes. A particular invoice's tax treatment is not determined by the plan table alone. Compare base subscription amounts separately from tax amounts when investigating a difference. FlowDesk documentation does not supply a customer's billing address or current tax assessment.

Each workspace has its own subscription. Two workspaces owned by the same person are not automatically merged into a single plan. Upgrading one does not upgrade the other or move its usage. Member counts are included ceilings, not a quantity by which to multiply the displayed price.

Additional places and paid execution overages are not sold separately. If a workspace needs eleven members, Team's ten-place allowance is insufficient even if some members rarely sign in. Pending invitations do not count until acceptance, but inactive accepted users still count as members until removed.

## Changing a subscription

An Owner can upgrade Free to a paid plan immediately, starting a new paid period. An immediate Team-to-Business upgrade preserves the existing cycle and renewal boundary. After successful payment of the prorated price difference, the higher features and capacities become available.

The prorated difference uses the difference between full prices for the current cycle multiplied by the fraction of that period remaining, measured using UTC seconds. The final amount is rounded to cents. A statement such as “half the month is left” should refer to half of the actual period, rather than assuming every monthly period is thirty days.

A monthly-to-annual or annual-to-monthly cycle change takes effect at the next renewal. A plan change can be combined with a cycle change on that date. It is not handled as an immediate same-cycle upgrade when the cycle itself is changing. [Plan changes](plan-changes.md#effective-dates) covers the timing and effects.

## Failed renewals

A failed renewal starts a seven-day grace period with the existing plan rights retained. If renewal remains unsuccessful when the grace period ends, the workspace moves to Free. That transition applies Free's capacities, feature restrictions, schedule interval, and history retention.

A workspace above Free's member or saved-workflow allowance becomes over-limit and read-only for ordinary changes and new runs. FlowDesk does not remove users or delete workflows to fit the lower plan. The Owner retains the recovery operations described in [Plan changes](plan-changes.md#over-limit-workspaces).

Before a grace period ends, consider content that would fall outside Free's seven-day history. Older details become unavailable immediately when the lower plan begins. Export preparation can take up to 24 hours, so starting an export just before access changes does not guarantee it will preserve everything that was previously visible.

## Cancellation and refunds

Cancellation disables future subscription renewal and schedules Free for the end of the paid period. It is not an immediate deletion request and does not itself produce a refund. The Owner can cancel the pending change before it takes effect.

The separate first-purchase refund policy requires a request within 14 × 24 hours of the initial paid purchase and no more than 100 executions since that purchase. It does not apply to renewals or subsequent upgrades. A confirmed duplicate charge for one invoice is an exception handled independently of age and usage. Read [Refunds and cancellation](refunds-cancellation.md#first-purchase-refund) before assuming that an unused balance is refundable.

An approved ordinary first-purchase refund moves the workspace to Free immediately. A duplicate-charge correction does not change the subscription. Workspace deletion also stops the subscription immediately, but is a separate destructive operation and is not a refund mechanism.

## Reviewing a charge

Start with the workspace name, plan, cycle, invoice date, and whether the entry is an initial payment, renewal, or upgrade difference. Compare the amount before taxes with the relevant full or prorated subscription price. Check for a scheduled cycle change before interpreting an annual amount as twelve unexpected monthly charges.

Only the Owner can change billing or request a refund. An Admin's operational access does not include those rights. For a disputed duplicate, the Owner should use Billing → Contact billing support and identify the invoice and both charges without sharing payment credentials. Processing an approved refund can take 5–10 bank business days before funds arrive.

## Example: a payment review without mixing periods

A workspace Owner sees an annual Business charge and compares it with the plan page. The relevant base amount is USD 790, not USD 65.83. The smaller number is the rounded monthly equivalent of paying annually. It does not mean that a charge larger than that number is automatically a duplicate or an overpayment.

The Owner first checks whether the invoice is before or after tax, then whether it represents an initial subscription, renewal, or plan change. A prorated same-cycle upgrade is calculated differently from a full annual purchase. Two different invoice types should not be compared as though both were full monthly charges.

Suppose a Team annual subscriber upgrades to Business with exactly half the annual period remaining. The difference in full annual prices is USD 550, and half of that difference is USD 275 before taxes. The renewal boundary remains the existing one. This is not a new twelve-month Business period issued for USD 275.

If the same Owner wants to change from annual to monthly at the same time, the combined change is scheduled for renewal instead. The immediate-upgrade rule preserves the current cycle. Reviewing both selected plan and selected cycle avoids expecting one timing rule to apply to the other operation.

Monthly execution usage remains independent in either case. If the workspace has already used 9,000 executions in the current UTC month, an immediate Business upgrade raises the ceiling to 50,000 and leaves 41,000. It does not reset the counter or provide 50,000 on top of the old remaining amount.

If a renewal fails, keep the seven-day grace period and the eventual Free transition distinct from an ordinary cancellation scheduled at period end. Review older history and pending exports before the lower plan begins. A later successful higher-plan purchase does not recover history already made unavailable under a shorter window.

When discussing billing with support, provide the workspace and invoice references. Credentials used by automations do not help verify a subscription charge and should not be attached. The Owner can coordinate the billing request while operational colleagues collect nonsecret usage information.
