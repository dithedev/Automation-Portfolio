---
document_id: slack-integration
title: "Slack integration"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - slack
  - integrations
  - channels
supersedes: null
---

# Slack integration

The Slack integration sends a channel message from a FlowDesk action. It is available on Free, Team, and Business. It does not provide direct messages or an incoming Slack message trigger. A Slack notification action and a Slack event source are different capabilities.

## Channel access

The Slack application must have access to the destination channel. For a private channel, invite the application to that channel. A successful authorization or connection test alone does not prove that the application can post to every channel visible to the authorizing person.

If a send action fails with `SLACK_CHANNEL_NOT_ACCESSIBLE`, check the destination and application membership. Increasing the FlowDesk plan does not add the application to a Slack channel. Repeating the execution without fixing access is unlikely to correct the cause and may repeat earlier successful actions.

Channel membership in Slack is separate from membership in a FlowDesk workspace. An Owner in FlowDesk is not automatically an administrator of the external Slack workspace. Ask someone with the appropriate Slack access to invite the application when necessary.

## Supported action

Send channel message posts to the configured destination through the chosen connection. Successful delivery records a message identifier in the step result. Use that result when distinguishing a delivered message from an execution that was merely admitted or queued.

FlowDesk does not roll back an already sent message because another step fails later. A workflow can send successfully and then fail at a HubSpot action. Inspect step results before manually rerunning the whole workflow, because the new execution can send another message.

The integration does not send direct messages and does not monitor Slack messages as a trigger. A paid plan does not add those unsupported operations. If the intended automation starts when a Slack user writes a message, the documented Send channel message action alone does not provide that trigger.

## Connection sharing

Any workspace member may create a Slack connection. Other members can use it in workspace workflows while stored OAuth tokens remain hidden. The connection creator, Owner, or Admin can revoke it. A connection is confined to its FlowDesk workspace and does not automatically appear in another one.

Sharing a connection enables supported actions through the authorized external application. Consider which channels that authorization can reach and who can construct workflows using it. Hidden credentials protect the stored token from direct display, but do not make all actions through the connection private to its creator.

Removing a member revokes the connections they created. Their saved workflows transfer to the Owner but can no longer use the revoked authorization. A workflow referencing that record fails with `CONNECTION_REVOKED`, which is a different problem from a still-valid connection lacking access to one channel.

## Setup

1. Select the intended FlowDesk workspace.
2. Create or select a Slack connection for the intended external workspace.
3. Add a Send channel message action to a workflow you can edit.
4. Select the destination and review mapped message content.
5. Confirm the application has been invited when the destination is private.
6. Launch a small identifiable test and inspect the execution.
7. Confirm the message identifier and the actual channel result before enabling recurring traffic.

> Use fictional test content. Execution inputs and outputs are visible to workspace participants during retention, and the delivered message is also visible according to Slack's channel permissions.

A connection-only check uses no execution unit. Launching the workflow for a test uses one unit when admitted, regardless of whether the message action later succeeds. Plan for that difference when testing near monthly execution exhaustion.

## Rate and execution limits

FlowDesk's API and webhook rate counters measure requests to those interfaces, not a published allowance for Slack messages. A Slack action can still encounter limits imposed by the external service. A FlowDesk plan does not promise to bypass them.

A temporary external 429 may delay a supported action retry. Supported automatic retries allow at most two retries after the initial attempt, within the ten-minute overall active execution deadline. Queue wait, if any, is limited separately to fifteen minutes. A delayed action can therefore contribute to an execution timeout.

An automatic step retry remains in the same execution and uses no extra execution unit. A manual rerun uses another unit if accepted. If delivery is uncertain, inspect the original action result and external channel before starting a fresh run.

## Downgrades

Slack remains included when moving to Free. That does not guarantee every workflow continues: another step may use HubSpot, an incoming webhook trigger may be excluded, a short schedule may be suspended, or accepted members and saved workflows may exceed Free capacities.

If both member and saved-workflow counts fit the new plan, included workflows with valid schedules can continue. Monthly usage at or above the new ceiling still blocks new admissions. Already admitted executions finish under the general plan-change rule.

A connection record remaining in settings is not proof that the whole definition is eligible to run. Inspect the trigger, each integration, schedule, workspace state, and available executions. The [Plan changes](plan-changes.md#features-and-schedules) page explains why a workflow with a valid Slack action can still be disabled.

## Troubleshooting

For `SLACK_CHANNEL_NOT_ACCESSIBLE`, check application access to the selected channel. For `CONNECTION_REVOKED`, create a replacement connection and explicitly choose it. For `EXECUTION_QUOTA_EXCEEDED`, investigate monthly workspace usage. These conditions cannot be resolved by the same generic “reconnect everything” procedure.

If a successful message appears twice, compare execution identifiers and determine whether separate accepted runs occurred. A webhook sender lacking stable event IDs can admit multiple runs, and a manual rerun can repeat a successful send. That differs from one execution receiving automatic step recovery.

When escalating, provide the execution identifier, failed step, error code, and a description of channel access. Do not share the OAuth token or full private message content unless that content is essential and appropriately restricted. Removing a FlowDesk connection does not delete messages already delivered to Slack.

## Retention and export

Execution details follow the workspace plan: seven days on Free, thirty on Team, ninety on Business. A missing old execution is not a guarantee that the corresponding Slack message was never sent. External channel history and FlowDesk history are separate stores.

Workspace export includes available execution history but excludes stored OAuth tokens. A message body mapped into a payload may still appear in the export. The Owner should protect the archive accordingly and download it before deleting the workspace, because deletion immediately invalidates export access.

## Example: a private-channel notification

A team authorizes Slack and configures a private channel as the destination. The connection check succeeds, but a send action returns `SLACK_CHANNEL_NOT_ACCESSIBLE`. Authorization of the account did not add the application to that channel. Ask a person with appropriate Slack access to invite it to the destination.

The team does not need to move from Free to Business to fix this channel-access problem. Slack channel sending is included on every FlowDesk plan. A larger member allowance, execution quota, or audit period does not change external application membership.

After access is corrected, inspect the failed execution before a manual rerun. If it contains earlier actions that succeeded, those actions may repeat in a fresh run. If the Slack send itself recorded a message identifier before a later failure, check the channel before sending again.

An incoming webhook sender can also cause duplicate notifications by retrying without event IDs. Two accepted events produce two executions, even if the JSON bodies look the same. Stable replay identity solves duplicate admission while its record is retained; it does not make all future business operations one event.

During a burst, a message may wait because the execution has not obtained an active slot. HTTP 202 from a webhook only confirms admission. A queue timeout concerns the fifteen-minute waiting clock, while an execution timeout concerns the ten-minute active deadline. Distinguish these before assuming Slack access remains broken.

If a colleague leaves, their Slack connection is revoked and definitions referencing it need a replacement explicitly selected. A visible definition under the Owner is not proof of continuing external authorization. The replacement connection may also have different channel access, so repeat the small destination check.

Finally, protect diagnostic content. Workspace history can include the message body and is visible to all roles while retained. A support note can often use the error code, execution identifier, and nonsecret channel context instead of copying a private conversation or an OAuth token.
