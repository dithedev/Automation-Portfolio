---
document_id: refunds-cancellation
title: "Refunds and cancellation"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - refunds
  - cancellation
  - billing
supersedes: null
---

# Refunds and cancellation

Cancelling a subscription, requesting a refund, and deleting a workspace are different operations. Select the operation that matches the intended outcome. Cancellation stops future renewal; a refund returns an eligible payment after review; deletion ends workspace access immediately and begins data removal.

## Cancellation

Only the Owner can cancel the workspace subscription. The cancellation takes effect at the end of the current paid period, when the workspace moves to Free. Paid rights remain until that effective time. The Owner can cancel the pending change before it takes effect.

Cancellation does not automatically refund the unused part of a period. It also does not delete workflows, remove members, erase external accounts, or delete the Owner's personal account. The workspace remains, subject to Free capacities and feature availability after the transition.

Before confirming cancellation, review accepted members, saved definitions, integrations, schedules, and history. Free allows three members including the Owner and five saved workflows. HubSpot, public API, and webhook triggers are not included. A workspace exceeding membership or definition capacity becomes over-limit rather than having people or workflows automatically removed.

## First-purchase refund

The ordinary refund policy applies only to the first paid purchase for a workspace. Both conditions must be met: the request is sent within 14 × 24 hours of payment, and no more than 100 executions have been used since that purchase. The refund covers the entire initial payment when approved.

The time condition uses elapsed hours, not fourteen calendar dates in a particular local timezone. The usage threshold includes successful and failed executions. Accepted runs remain used even if later cancelled. An automatic step retry does not add an execution, but a manual rerun does. Use the same execution accounting as the workspace quota.

The boundary of 100 executions is inclusive: exactly 100 satisfies the usage condition. It does not remove the time condition. A request after the permitted elapsed time fails ordinary eligibility even with no runs, and a request within the time window fails ordinary eligibility after 101 used executions.

Renewals, subsequent upgrades, and partially used later periods are not covered by this first-purchase policy. A recently renewed annual subscription is not treated as a new initial purchase. A workspace's first upgrade from Team to Business is still an upgrade, rather than another first paid purchase.

## Duplicate-charge exception

A confirmed duplicate charge for the same invoice is refundable regardless of charge age or execution usage. This is an exception for duplicate collection, not a general exception for every invoice a customer disputes. Identify the invoice and the two charges so that billing support can verify that they concern the same invoice.

Correcting a duplicate charge does not change the current subscription. The workspace continues on its existing plan. This differs from an approved ordinary first-purchase refund, which moves the workspace to Free immediately. Do not assume that every returned payment has the same access consequence.

The ordinary refund limits do not remove mandatory rights under applicable law. This page describes FlowDesk's synthetic product policy and does not determine a customer's legal circumstances. Billing support can distinguish a policy request, a duplicate charge, and another applicable basis for a claim.

## Requesting a refund

1. Ask the workspace Owner to open Billing → Contact billing support.
2. Identify the workspace and the relevant invoice.
3. State whether the request concerns the first paid purchase or duplicate collection.
4. For a first purchase, include the payment time and execution usage since purchase.
5. For a duplicate, identify both charge records without sending payment credentials.
6. Wait for approval before assuming the subscription or charge has changed.

An Admin can help collect execution information but cannot request the workspace refund through their operational role. The Owner controls billing. Do not share an API key, OAuth token, card security code, or webhook secret as evidence of a payment problem.

After approval, funds normally take 5–10 bank business days to arrive. These are banking business days, not necessarily consecutive calendar days. The return interval starts after approval; it is not a guarantee that support will approve a request within that interval.

## Access after an approved refund

An ordinary approved first-purchase refund moves the workspace to Free immediately, rather than preserving paid access until the former renewal date. Existing saved content is not automatically deleted. New Free limits are applied, and over-limit member or workflow counts place ordinary changes and new runs into read-only restriction.

Review history before making a refund request if the team needs older execution details. Free's seven-day history becomes the applicable window when the plan changes. Details outside that window become unavailable immediately and are deleted from working systems within 24 hours. A later paid purchase does not restore those details.

A confirmed duplicate-charge refund leaves the plan unchanged, so it does not itself trigger a shorter history window. Likewise, cancellation alone does not shorten history before the paid period ends. Effective access depends on the specific action, not simply on the presence of a billing support conversation.

## Examples

A workspace buys Team for the first time and requests a refund after ten days with 80 used executions. It meets the stated time and usage conditions, subject to approval. If approved, the entire initial payment is returned and the workspace moves to Free immediately.

A workspace requests its first-purchase refund after ten days with 101 used executions. The request is within the time window but exceeds the usage threshold. The ordinary policy does not cover it. Deleting history or workflow definitions does not reduce the count of executions already used.

A Business subscriber reports that one renewal invoice was collected twice months ago. The ordinary first-purchase conditions do not apply to that renewal. Nevertheless, confirmed duplicate collection is covered by the duplicate-charge exception, independently of usage, and correcting it does not downgrade the workspace.

## Before leaving FlowDesk

If the goal is to preserve content, the Owner can request an export on any plan. Preparation may take up to 24 hours, and the completed link expires after 24 hours. Download the archive before deleting the workspace; deletion invalidates export links immediately even if their normal expiry has not arrived.

If the goal is only to avoid the next subscription payment, schedule cancellation. If the goal is to remove the workspace, use the separate deletion procedure after preserving needed content. See [Account deletion and data export](account-export-deletion.md) for access loss and retention, and [Plan changes](plan-changes.md) for the operational effects of moving to Free.

## Example: choosing the right billing action

An Owner wants to stop future payments but continue using the already paid Team period. Cancellation is the matching operation. It schedules Free at period end and preserves current rights until then. It does not need to delete the workspace or ask for an immediate first-purchase refund to stop the next renewal.

Another Owner bought Team for the first time ten days ago and has used exactly one hundred executions since purchase. That usage is within the inclusive threshold. The elapsed-time condition must also hold, and the request still requires approval. Successful, failed, and cancelled admitted runs all use the same counting rule.

If that Owner manually launches another execution before sending the request, the usage condition may no longer be met. Deleting the resulting history does not reverse the admission count. A connection-only check, by contrast, would not create an additional execution.

A third Owner notices two collections against one old renewal invoice. The ordinary first-purchase policy is not the appropriate rule for a renewal. The duplicate-charge exception covers confirmed duplication independently of age and usage. Correcting that duplicate leaves the current plan intact, rather than forcing a transition to Free.

After an ordinary refund approval, an immediate Free transition can make older history unavailable and disable excluded features. If the team needs content, arrange the export before requesting an operation whose approval changes access. An export is not a refund prerequisite, but its preparation time matters for preserving useful records.

If the team instead deletes the workspace, access stops immediately and export links cease to work. That action is not an alternative shortcut to billing approval. The deletion timeline and the payment-refund timeline address different outcomes.

For every request, identify the relevant payment and operation explicitly: first purchase, renewal, upgrade, duplicate collection, cancellation, or deletion. This avoids judging eligibility from an ambiguous statement such as “I paid recently” and prevents treating every form of returned money as having the same consequence for automations.
