---
document_id: product-overview
title: "Product overview and glossary"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - product
  - glossary
supersedes: null
---

# Product overview and glossary

FlowDesk connects events and actions so that a team can automate recurring operational work. A workflow can watch for a matching Gmail message, pass selected information to another step, and send a message to a Slack channel. On a plan that includes HubSpot, a workflow can find a contact by email or create or update a contact. These are automations running inside a workspace, rather than tasks assigned in a project management board.

## Workspaces and ownership

A workspace is the boundary for membership, saved workflows, connections, subscriptions, and execution usage. Two workspaces belonging to the same person remain separate. A spare execution allowance in one workspace cannot pay for a run in another. Likewise, connecting a Google account in one workspace does not create a connection in a second workspace. Check the workspace name before changing billing or reconnecting an external account.

Each workspace has exactly one Owner. The Owner occupies one of the available member places and controls billing, workspace export, workspace deletion, and ownership transfer. Admins help manage operations and membership. Members can build and maintain their own workflows. Role names describe permissions inside FlowDesk; they do not grant additional permissions in Google, Slack, or HubSpot. See [Roles and permissions](roles-permissions.md#permissions) for the complete division of responsibilities.

A pending invitation is an invitation awaiting acceptance. It is not a member and does not reserve a place. An accepted invitation creates membership only if a place is available at that time. If several invitations are outstanding, the number of emails sent is therefore not a reliable measure of available capacity.

## Workflows and executions

A workflow is a saved definition that connects a trigger with actions. An enabled workflow accepts new events. A disabled workflow remains saved but does not accept trigger events. Draft, disabled, and archived workflows still occupy the saved-workflow allowance until deleted. Disabling a workflow is useful for pausing automation, but it does not free a workflow place.

An execution is one admitted run of a workflow. It is not a step, an HTTP request, or a workflow definition. A workflow containing several actions still creates one execution for a single admitted run. The same workflow can create many executions over time. Execution admission reserves one unit of the workspace's monthly quota, including when the run must wait for a concurrency slot.

A step is an action within an execution. Supported automatic retries of a temporary step failure remain part of the original execution. A manual rerun starts a new execution and uses another quota unit. This distinction matters when investigating a failed delivery: repeating the whole run can repeat actions that succeeded before the failure. Review execution outputs before choosing to rerun.

## Connections and external applications

A connection stores authorization for an external account in one workspace. Any member can create a connection, and other members can select it in workspace workflows. Stored credentials are not displayed to those other members. Sharing a connection is nevertheless a meaningful grant of operational access because a workflow may perform an allowed action through that connection.

Removing a member revokes the connections and API keys they created. Their saved workflows transfer to the Owner, but external account authorization does not transfer with the workflow. A workflow still pointing at a revoked connection fails with `CONNECTION_REVOKED`. Replacing a departed colleague's authorization requires creating a new connection and selecting it explicitly in the affected workflows.

FlowDesk's supported actions and each external application's own access rules both apply. Adding a paid FlowDesk plan does not add the Slack application to a private channel. Nor does it grant a connected Google account access to someone else's mailbox. Review the relevant integration page before treating an authorization problem as a plan problem.

## Plans, periods, and usage

The available plans are Free, Team, and Business. Pricing is per workspace, not per member. Included member places are limits, rather than separate billable seats. There are no paid execution overages or separately purchasable member places. [Plans overview](plans-overview.md#plan-table) lists prices and included allowances.

A billing period is the paid monthly or annual subscription period. A usage month is a calendar month in UTC. These terms describe different clocks. A paid workspace can renew in the middle of a month while its execution quota still resets on the first day of the next month at 00:00 UTC. Annual payment does not provide a year's executions as one immediately usable pool.

The monthly equivalent of an annual price helps compare payment options. It is not a monthly charge under an annual subscription. Business annual billing collects USD 790 in one payment; the approximate USD 65.83 monthly equivalent is rounded for display. The displayed equivalent should not replace the annual total when reconciling an invoice.

## Common words in different contexts

| Word | Context | Meaning |
|---|---|---|
| Member | Workspace membership | An accepted user, including the Owner |
| Member | Role label | The role below Admin and Owner |
| Limit | Monthly executions | How many runs may be admitted in a usage month |
| Limit | Concurrency | How many admitted runs may actively execute together |
| Limit | API requests | How many requests may arrive in a UTC minute |
| Retry | Step recovery | Another supported attempt inside the same execution |
| Retry | Manual rerun | A new execution started by a user |
| Archive | Workflow state | A saved definition that still counts toward capacity |
| Archive | Workspace export | A downloadable ZIP file |

When reporting an issue, identify which meaning applies. “We hit the limit” can describe four different situations, each with a different resolution. A queue timeout does not necessarily mean the monthly quota is exhausted, and an API 429 does not mean an execution was created.

## First workflow checklist

1. Select the intended workspace and check your role.
2. Check that its plan includes the proposed trigger and integration.
3. Create the required external connection using the account that should perform the action.
4. Save a workflow with a supported trigger and no more than 50 action steps.
5. Review where its execution inputs and outputs may contain sensitive content.
6. Enable the workflow and send a small, identifiable event.
7. Open the resulting execution and inspect each action before sending a larger batch.

> Execution inputs and outputs are visible to workspace participants within the history retention period. A value pasted into an ordinary payload is not hidden merely because it resembles a password or token.

For a Gmail trigger, enabling establishes a starting point; it does not import older messages. For an incoming webhook, a successful HTTP 202 means that an execution was accepted, not that every downstream action has completed. For Slack, confirm that the application can access the selected channel before relying on a successful connection test.

## Choosing a help page

Use [Usage limits](usage-limits.md) for execution counting, scheduling, concurrency, and queue behavior. Use [Billing](billing-cycles.md) for payment cycles and [Plan changes](plan-changes.md) for the effects of an upgrade or downgrade. Use [Export and deletion](account-export-deletion.md) when leaving a workspace or preserving its content. The [Error reference](error-reference.md) explains named errors without requiring you to infer their meaning from a short notification.

FlowDesk documentation describes workspace behavior. External account credentials, a customer's current invoice, and the contents of a private workspace are not supplied by these help pages. When asking a colleague for help, share the relevant error code and workspace context, while keeping API keys and authorization secrets out of the message.

## Example: a shared customer-intake automation

An agency wants new inquiry emails to appear in a shared Slack channel. On Free, a three-person workspace can use a Gmail trigger and a Slack send action, provided the definition and monthly usage fit the included capacities. The Owner and two colleagues fill all three member places. Calling the two colleagues “the team” does not leave another three places beside them.

The Gmail connection selects which Google account receives inquiries. The Slack connection selects the external workspace authorization, and the application must be able to reach the destination channel. These two connections can have different creators. Removing one creator can affect only part of the automation, so review connections individually during staff changes.

The team first tests each connection without launching the full workflow. Those checks use no execution quota. It then enables the trigger and sends a new fictional inquiry. The resulting execution uses one unit even though it contains several steps. A message sent before enablement is not imported just because it matches the intended subject.

Later the agency adds a HubSpot contact action. This changes feature requirements: Free no longer includes every capability in the definition. Team or Business is required for HubSpot. Reducing the number of actions or expected inquiries cannot make the excluded integration available on Free.

When an email action succeeds but the contact action fails, the team reviews the execution before repeating the entire operation. A new manual run can send another Slack notification. The fact that the business outcome is incomplete does not mean no external side effect has happened.

Finally, the agency separates a second client into another workspace. It creates the needed connections there and checks that workspace's subscription. The first workspace's unused quota and existing authorization records do not automatically follow. This separation is useful for organizing people and resources, but it requires planning each workspace's capacity and access independently.

For everyday conversation, distinguish the workflow definition, the individual execution, and the external message. All three may have similar names, but they are separate objects with different lifetimes. Deleting one definition does not retract an already delivered message or return its past execution units.
