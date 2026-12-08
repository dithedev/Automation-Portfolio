---
document_id: plan-changes
title: "Upgrades, downgrades, and prorating"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - plans
  - upgrades
  - downgrades
supersedes: null
---

# Upgrades, downgrades, and prorating

Plan changes affect more than price. Review membership, saved definitions, feature access, scheduling, execution usage, and retained history before confirming a change. Only the workspace Owner can change the subscription.

## Effective dates

| Change | When it takes effect |
|---|---|
| Free to Team or Business | Immediately after successful payment; a new paid period begins |
| Team to Business, same payment cycle | Immediately after successful prorated payment |
| Business to Team | End of the current paid period |
| Paid plan cancellation | End of the current paid period; workspace moves to Free |
| Monthly to annual, or annual to monthly | Next renewal |
| Plan and cycle changed together | Next renewal for the combined change |

An Owner may cancel a scheduled change before its effective time. Until a scheduled downgrade or cancellation takes effect, current paid-plan rights remain. A failed renewal follows the separate seven-day grace policy in [Billing](billing-cycles.md#failed-renewals).

## Prorated upgrades

For an immediate Team-to-Business upgrade, the renewal boundary stays the same and so does the monthly or annual cycle. The charge is the difference between the full prices for that cycle, multiplied by the remaining fraction of the current paid period measured in UTC seconds. The result is rounded to cents, and the displayed quote precedes the charge.

For a monthly period with exactly half its UTC duration remaining, the pre-tax difference is (79 − 24) × 0.5 = USD 27.50. For an annual period with exactly half remaining, it is (790 − 240) × 0.5 = USD 275.00. These examples concern a precisely stated fraction; counting approximate calendar days may give a different fraction.

The new execution ceiling preserves already used monthly units. A Team workspace that used 9,000 October executions and upgrades to Business has 41,000 remaining under the new 50,000 ceiling. It does not receive 50,000 additional units. The UTC quota reset remains unchanged.

## Over-limit workspaces

When the lower plan begins, accepted members and saved workflows are checked against its allowances. If either count is too high, the workspace becomes read-only for ordinary modifications and new executions. No member is removed automatically. No workflow is deleted automatically.

The Owner can still export data, remove members, delete excess workflows, disable automations, and change billing. These operations allow recovery without needing to restart a paid plan. Ordinary operation resumes after both member and workflow counts are within the new limits, provided other admission conditions such as execution quota are satisfied.

A Free workspace with four accepted members and six saved workflows exceeds both capacities. Removing one member fixes only membership. Deleting one workflow then fixes saved capacity. Disabled and archived workflows count until deleted, so changing their states is not sufficient to reduce the total.

This condition differs from monthly execution exhaustion. Usage at or above the new execution ceiling blocks new runs but does not, by itself, make ordinary editing read-only. Resolve the resource identified by the actual error rather than assuming every capacity issue has the same recovery path.

## Features and schedules

When a lower plan excludes an integration or trigger, affected workflows are disabled. They cannot bypass the restriction through a manual launch. For example, moving Team to Free removes HubSpot, public API, and incoming webhook availability. Preserved connections do not make those excluded features usable.

Schedules shorter than the new plan minimum are suspended until corrected by the workflow owner. A one-minute Business schedule cannot continue on Team's five-minute minimum. Correct the schedule deliberately; FlowDesk does not silently choose a replacement cadence. Gmail polling follows the applicable plan interval as well.

If capacity is valid and a workflow uses only included capabilities with a valid schedule, it can continue on the lower plan. A downgrade is therefore neither a promise that every workflow continues nor an automatic stop for every workflow. Review each definition's trigger, integration, and schedule.

## Existing work and keys

Executions already admitted when a plan changes are allowed to finish. New admissions use the new concurrency ceiling and current monthly usage. Lowering concurrency does not cancel accepted work just to reach the new active limit immediately; subsequent work is constrained by the lower allowance.

API keys remain stored when moving to Free, but stop working immediately because Free lacks public API access. They are not automatically deleted by the plan change. The same applies to preserved connection records for unavailable integrations: a record's existence and permission to use its capability are separate questions.

Deleting a user is different from downgrading. Member removal revokes that user's created connections and keys. A plan change alone does not transfer external authorization, remove members, or rewrite a workflow to use another person's credentials.

## History after a downgrade

Execution history changes to the new plan's period immediately. Business retains 90 days, Team 30 days, and Free 7 days, measured from execution completion. At the transition, records outside the shorter window become unavailable and are removed from working systems within 24 hours.

A later upgrade does not restore history that became unavailable before the upgrade. If the team needs older execution details, export while those details remain accessible and allow for export preparation. An export omits expired history and secrets; it is not a separate permanent copy of every historical record.

Business's 180-day administrative audit history is not execution payload history. Do not use that period to infer that old execution inputs remain accessible after changing plans. [Data retention](retention-regions.md#execution-history) separates the record types and deletion schedules.

## Preparing the transition

1. Read the target plan's member, saved-workflow, execution, and schedule limits.
2. Count accepted users, including the Owner, and saved workflows in every state.
3. Inventory definitions using HubSpot, incoming webhooks, or public API launch paths.
4. Adjust short schedules while the team still has ordinary edit access.
5. Export needed history early enough for preparation and download.
6. Confirm the effective date and payment cycle in Billing.
7. After the change, inspect the workspace's capacity state before sending new events.

> Cancelling a subscription does not delete the workspace. Deleting a workspace, by contrast, removes access immediately and invalidates existing export links.

If the team wishes only to stop future charges, use cancellation. If it wishes to request the first-purchase refund, follow the eligibility policy. If it intends to leave and remove data, finish any export download before the Owner confirms deletion.

## Example: reducing Business to Team

A Business workspace has twelve accepted users, forty saved workflows, and a one-minute Gmail schedule. The Owner schedules Team for the end of the paid period. Until that date, Business rights remain. The scheduled change can be cancelled before it takes effect.

When Team begins, saved capacity is valid because forty is below fifty. Membership is not valid because twelve exceeds ten. Ordinary editing and new executions become read-only. The Owner can remove excess members or change billing, but merely archiving definitions does not fix the membership problem.

The one-minute schedule is also below Team's five-minute minimum. Once ordinary access permits the workflow owner to correct it, the interval needs an explicit adjustment. Resolving the member count alone does not automatically reinterpret the cadence, and a valid Gmail connection does not override the schedule restriction.

HubSpot remains available because Team includes it. Public API and incoming webhooks also remain included, although their request ceilings fall to Team's limits. New execution admissions use Team's active capacity and monthly ceiling while already admitted work finishes.

Suppose the workspace has used 12,000 executions in the current usage month. Even after membership and scheduling are resolved, new runs remain blocked because usage exceeds Team's 10,000 ceiling. That monthly condition does not itself require deleting more definitions. The team can wait for the next UTC reset or select sufficient plan capacity.

History has another independent effect. A run completed forty days ago becomes unavailable when Team's thirty-day period starts. The definition still existing and the annual invoice still retained do not preserve that payload. Business purchased again the following day does not restore it.

A transition checklist should therefore have separate entries for members, saved workflows, feature access, schedule intervals, execution usage, request traffic, and historical content. Fixing one entry can be necessary without being sufficient. This also helps support colleagues understand why a workspace remains unable to admit new work after one apparently successful correction.
