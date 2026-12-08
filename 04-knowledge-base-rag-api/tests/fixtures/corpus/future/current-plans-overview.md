---
document_id: plans-overview
title: "Plans overview"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: 2026-12-01T00:00:00Z
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - plans
  - prices
  - features
supersedes: null
---

# Plans overview

FlowDesk offers Free, Team, and Business subscriptions. A subscription covers one workspace. Prices are in US dollars and exclude taxes. Included members are part of the workspace allowance, rather than a per-person invoice quantity. Additional member places and paid execution overages are not available as separate purchases.

## Plan table

| Included item | Free | Team | Business |
|---|---:|---:|---:|
| Monthly payment, USD per workspace | 0 | 24 | 79 |
| Annual payment, USD per workspace | 0 | 240 | 790 |
| Monthly equivalent of annual price, USD | 0 | 20 | approximately 65.83 |
| Members, including Owner | 3 | 10 | 30 |
| Saved workflows | 5 | 50 | 200 |
| Executions per UTC calendar month | 500 | 10,000 | 50,000 |
| Concurrent active executions | 1 | 5 | 20 |
| Execution history | 7 days | 30 days | 90 days |
| Shortest schedule interval | 15 minutes | 5 minutes | 1 minute |
| Administrative audit history | Not included | Not included | 180 days |

The annual Business payment is exactly USD 790. Its monthly equivalent is 790 divided by 12 and rounded for comparison. Multiplying the rounded USD 65.83 display value by 12 does not produce the contractual annual total. Annual payment is collected at once, not in twelve monthly instalments.

The executions row is a monthly allowance even for annual subscriptions. It is not an allowance per member, workflow, connection, or external application. Usage resets on the first day of each month at 00:00 UTC. An unused balance does not carry over.

## Feature availability

| Capability | Free | Team | Business |
|---|---|---|---|
| Gmail trigger and send action | Included | Included | Included |
| Slack channel send action | Included | Included | Included |
| HubSpot contact actions | Not included | Included | Included |
| Public API | Not included | Included | Included |
| Incoming webhook triggers | Not included | Included | Included |
| Workspace export by Owner | Included | Included | Included |
| Stored secret hiding | Included | Included | Included |

A feature being included does not remove external access requirements. A Slack private channel still needs the application to be invited. A connected Google account still determines which mailbox a Gmail trigger watches. HubSpot actions still operate with the permissions of the connected HubSpot account.

API and webhook request rates are separate from monthly executions and from each other. Team includes 60 API requests per UTC minute and 30 incoming webhook requests per UTC minute. Business includes 300 and 120 respectively. All keys or webhook endpoints within their applicable workspace scope share the corresponding counter. See [API authentication](../../../../data/knowledge-base/api-authentication.md#request-limits) and [Webhooks](../../../../data/knowledge-base/webhooks.md#request-limits).

## Choosing a plan

Free is suitable when a small team needs Gmail and Slack automation within three member places, five saved workflows, and 500 monthly executions. A team requiring an HTTP webhook trigger needs a paid plan even if it expects fewer than 500 runs. Execution volume alone is not sufficient to decide whether a feature will be available.

Team adds HubSpot, public API access, incoming webhooks, higher concurrency, and larger capacities. Its ten member places include the Owner. A workspace with an Owner and nine other accepted users is at the Team member limit. Pending invitations do not count, but each accepted user needs capacity at acceptance.

Business increases member capacity to 30 and monthly executions to 50,000, supports one-minute schedules, and provides 180 days of administrative audit history. Execution history remains a different record with a 90-day period. A request for a six-month-old execution payload is not satisfied by the existence of a six-month administrative audit log.

None of the plans offers paid execution overages. If a workspace exhausts its monthly quota, new runs are rejected until the next UTC reset or an upgrade provides remaining capacity. Already admitted executions finish. Buying an annual rather than monthly cycle for the same plan does not increase the monthly allowance.

## Capacities that apply to every plan

A workflow may contain at most 50 action steps. One active execution has a 10-minute overall deadline, excluding queue wait. A queued execution may wait up to 15 minutes. These are common limits; Business does not increase them. Supported automatic retries remain bounded by the execution deadline.

Saved capacity includes draft, disabled, and archived workflows. Deleting a workflow frees a place; disabling it does not. An execution admitted for a workflow consumes a quota unit even if it later fails or is cancelled. Automatic step retries do not create additional execution units, while a manual rerun does.

## Comparing payment cycles

For Team, twelve monthly payments at USD 24 total USD 288 before taxes, compared with a USD 240 annual payment. For Business, twelve monthly payments at USD 79 total USD 948, compared with a USD 790 annual payment. These comparisons assume no plan changes during the period and do not determine refund eligibility.

The annual option reduces the subscription price for the year but does not alter the feature list, member count, execution counting rules, or retention duration of the chosen plan. Refund conditions depend on the purchase type, elapsed time, and execution usage, rather than solely on whether annual payment was chosen.

An Owner can schedule a monthly-to-annual or annual-to-monthly change for the next renewal. A Team-to-Business upgrade can take effect immediately with the same cycle after the prorated difference is paid. A request that also changes cycle is scheduled at renewal instead of treated as an immediate same-cycle upgrade.

## Before reducing your plan

Review saved workflows, accepted members, integrations, schedules, and history before a downgrade takes effect. More members or workflows than the new allowance causes an over-limit read-only workspace. A workflow using an unavailable integration or trigger is disabled even when the workspace is otherwise within capacity.

Schedules shorter than the new minimum are suspended until corrected by the workflow owner. Retention also shortens: older execution details outside the new period become unavailable immediately, and later upgrading does not bring them back. Export desired history while it is still accessible.

For the effective date and recovery rules, consult [Plan changes](../../../../data/knowledge-base/plan-changes.md). For cancellation and the separate first-purchase refund conditions, consult [Refunds and cancellation](../../../../data/knowledge-base/refunds-cancellation.md). Deleting an account or workspace is a separate action described in [Account deletion and data export](../../../../data/knowledge-base/account-export-deletion.md).

## Example: comparing three operational needs

A small studio needs two colleagues beside its Owner, Gmail inquiry monitoring, and Slack channel notifications. Free can satisfy those stated feature and membership requirements, provided it stays within five saved workflows, 500 monthly executions, and a fifteen-minute minimum interval. The team should still consider whether that polling interval and seven-day execution history fit its operations.

A second studio has the same three people and expects only 200 monthly runs, but it must receive events through an HTTP webhook and update HubSpot contacts. Those requirements need Team or Business despite the small execution volume. A lower run estimate does not remove a feature requirement.

A third team needs twenty-five accepted users and one-minute schedules. Team's ten-member limit and five-minute minimum interval are insufficient. Business supplies thirty places and a one-minute minimum. Its ninety-day execution history is useful for operations, but its one-hundred-eighty-day audit history remains a separate record category.

For each studio, compare monthly and annual prices only after selecting a plan that contains the necessary features. Team annual payment is USD 240 at once; the USD 20 equivalent is not a monthly invoice. Business annual payment is USD 790 at once, with the displayed equivalent rounded to approximately USD 65.83.

Then consider bursts as well as total volume. A plan with enough executions for a month can still accumulate queue entries when simultaneous work exceeds active capacity. Five Team slots do not guarantee that every incoming event starts at once, and Business does not remove the common ten-minute active deadline.

Finally, confirm who will maintain connections. A plan's inclusion of an integration does not guarantee a particular external account remains authorized after its creator leaves. Plan selection, external permissions, and operational handover are separate parts of the decision.

If a requirement is not defined by the documented feature set, do not purchase solely on an assumption that the most expensive plan must include it. Slack direct messages, for example, are outside the supported channel-send integration on every plan. A larger quota cannot supply an unsupported operation.
