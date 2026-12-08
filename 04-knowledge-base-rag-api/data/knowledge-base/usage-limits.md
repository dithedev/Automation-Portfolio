---
document_id: usage-limits
title: "Usage limits and quotas"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - usage
  - quotas
  - executions
supersedes: null
---

# Usage limits and quotas

FlowDesk limits several different resources: saved definitions, accepted members, admitted executions, actively running executions, request traffic, and retained history. These limits do not substitute for one another. Check the unit and workspace before changing an automation or subscription.

## Monthly execution quota

Free includes 500 executions, Team 10,000, and Business 50,000 per UTC calendar month per workspace. One unit is reserved when a run is admitted, including when that run enters a queue rather than starting immediately. Completion does not return the unit. Failed executions and executions cancelled after acceptance remain counted.

The quota resets at 00:00 UTC on the first day of the next month. It does not reset on the invoice date, after a connection is renewed, or when a workflow is deleted. Unused units expire at the reset and do not accumulate. Workspaces cannot pool their allowances.

Annual billing retains the same calendar-month quota. A Team workspace paying USD 240 annually cannot use twelve months of executions in its first month. Subscription duration and the usage counter are separate concepts described in [Monthly and annual billing](billing-cycles.md#billing-and-usage-clocks).

## Counting events

| Event | Additional execution units |
|---|---:|
| Admitted run with one action | 1 |
| Admitted run with fifty actions | 1 |
| Failed admitted execution | 1 in total |
| Cancelled admitted execution | 1 in total |
| Supported automatic step retry | 0 |
| Manual rerun of an execution | 1 |
| Connection check without launching a workflow | 0 |
| Rejected request before execution creation | 0 |
| Valid idempotent replay of the original admission | 0 |

A manual test run of an entire workflow is an execution. A connection check alone is not. These can both be described informally as “testing,” but their quota effects differ. Likewise, a retry button that starts a new execution is different from an automatic retry inside an existing run.

When monthly quota is exhausted, new executions are rejected with `EXECUTION_QUOTA_EXCEEDED`. Already admitted work continues, including work admitted into the queue. Editing workflow definitions is not blocked solely by execution exhaustion. FlowDesk does not charge for paid overages or silently continue beyond the plan allowance.

## Concurrency and queue time

The active-execution limits are 1 on Free, 5 on Team, and 20 on Business. If an admitted run cannot start because active capacity is occupied, it waits in the queue. The queue wait limit is 15 minutes. When that limit is reached, the execution fails with `QUEUE_TIMEOUT`; its reserved monthly unit remains used.

Concurrency is a limit on simultaneous active work, not a per-minute throughput promise. Five Team slots do not mean only five executions can ever finish in a minute. Nor do they guarantee a particular throughput, because actions depend on external applications and execution duration.

When planning a burst, consider both available monthly units and how quickly the active work can finish. Sending a large burst can create waiting work even when thousands of monthly units remain. A queue timeout should prompt inspection of running work and external delays before a manual rerun adds further admitted executions.

## Execution time and retries

Each execution has a maximum of 10 minutes of active lifetime. Time spent waiting for the initial concurrency slot is excluded. Once execution starts, action attempts, supported backoff, and integration delays fit within that same deadline. A retry does not grant an additional ten minutes.

A supported transient step failure may receive at most two automatic retries after the first attempt. That means at most three physical attempts for that step, subject to the execution deadline. A nonretryable authorization or configuration problem should be corrected rather than repeatedly submitted. Automatic step retry uses no additional execution unit.

A manual rerun is a fresh execution with a new quota reservation if admitted. Before rerunning a workflow that writes to another application, inspect which earlier actions already succeeded. FlowDesk's admission idempotency does not promise that manually repeating an entire workflow cannot send a second email or message.

## Saved workflows and schedule intervals

Free allows 5 saved workflows, Team 50, and Business 200. Drafts, disabled definitions, and archived definitions all count. Deletion releases capacity; changing state does not. The maximum definition size is 50 action steps on every plan.

The minimum schedule interval is 15 minutes on Free, 5 minutes on Team, and 1 minute on Business. A shorter interval is unavailable even if the workspace expects very low monthly usage. Gmail polling must respect the same plan interval. An annual payment does not change the minimum.

After a downgrade, a schedule shorter than the new minimum is suspended until the workflow owner corrects it. FlowDesk does not silently reinterpret a one-minute schedule as a fifteen-minute schedule. Review recurring automations before the lower plan starts so that the resulting cadence is intentional.

## Upgrading within a usage month

An upgrade raises the month's total execution ceiling but preserves usage already recorded. If a Free workspace has used 450 executions and upgrades to Team, the ceiling becomes 10,000 and 9,550 remain. It does not receive 10,000 new units in addition to the remaining 50 Free units.

If a Team workspace has used 9,000 executions and upgrades to Business, the new ceiling is 50,000 and 41,000 remain. If a downgrade leaves recorded usage equal to or greater than the new ceiling, new runs remain blocked until the next reset or a sufficient upgrade. Existing admissions are not cancelled simply because the plan changed.

## Request limits are separate

Team's public API limit is 60 requests per UTC minute per workspace; Business's is 300. Incoming webhook limits are 30 and 120 requests respectively in a separate counter. A single HTTP request may create an execution, return an existing execution, read information, or be rejected without creating anything.

HTTP 429 with `RATE_LIMITED` concerns request traffic. Waiting until the request window resets does not replenish monthly execution quota. In the opposite direction, the monthly quota reset does not authorize ignoring the current minute's request limit. Respect the returned `Retry-After` and investigate the appropriate counter.

## Reading the usage picture

Record the workspace, current plan, UTC usage month, used executions, and whether an execution identifier was returned. Then distinguish active execution count from queue entries. If the issue follows a downgrade, also check saved-workflow and member capacity, because `WORKSPACE_OVER_LIMIT` is not the same condition as monthly exhaustion.

For HTTP admission and replay details, see [Webhooks](webhooks.md#idempotent-events) and [API authentication](api-authentication.md#idempotent-launches). For a named failure, use [Error code reference](error-reference.md). For history that is no longer visible, consult [Data retention](retention-regions.md) rather than treating missing history as a returned execution unit.

## Example: reconciling a day of usage

A workspace admits twenty runs in the morning. Twelve succeed, five fail, and three are cancelled after acceptance. All twenty remain used executions. One of the failed runs received two supported automatic step retries; those retries remain inside its single execution and do not turn the day's usage into twenty-two.

The team later manually reruns two failed operations. If both new runs are admitted, total usage from these operations becomes twenty-two executions. Their business purpose may be recovery, but their admission is new. Inspect earlier step results before repeating any workflow that sends messages or writes contacts.

Meanwhile, someone performs four connection-only checks. These do not change execution usage. A launch rejected before creation also adds no unit. An API read contributes request traffic, not a workflow run. These distinctions explain why counting button clicks or HTTP requests does not reproduce monthly execution usage.

Next, a webhook sender replays an earlier accepted event with the same identifier and unchanged body inside its twenty-four-hour window. Once authentication, size, and request-limit checks pass, FlowDesk returns the original execution identifier. Request allowance is still used, but the execution count stays at twenty-two.

If the same sender omits its event identifier for a different delivery and submits an identical body twice, both accepted requests can create executions. Body similarity alone is not deduplication. The team should preserve stable business event identifiers rather than rely on visually identical content.

At the start of the next UTC calendar month, quota usage resets. This does not delete every execution from history at once, because history is measured from completion and uses its own day-based period. Nor does it move the subscription renewal date.

For a capacity report, record at least the used executions and their usage month separately from active slots and saved workflow counts. That separation helps explain why a workspace can have quota remaining while work waits, or have no remaining executions while still being allowed to edit definitions for next month's operations.
