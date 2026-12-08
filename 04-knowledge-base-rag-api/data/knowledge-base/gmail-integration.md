---
document_id: gmail-integration
title: "Gmail integration"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - gmail
  - integrations
  - schedules
supersedes: null
---

# Gmail integration

FlowDesk's Gmail integration provides a New matching email trigger and a Send email action on all plans. A connection represents one Google account. Which mailbox is watched and which account sends mail depend on the account used for that connection, not on the person who last edited the workflow.

## Connecting an account

Any workspace member can create a Gmail connection. Complete authorization using the Google account intended for the automation. Other workspace members may use the connection in their workflows while its stored OAuth tokens remain hidden. Confirm the account identity before enabling a production workflow.

A connection is scoped to one workspace. Connecting the same Google account in another workspace creates a separate authorization record there; it does not merge subscriptions, histories, or execution allowances. Team members should not assume that a connection with a familiar display name belongs to the same workspace they used previously.

A connection check without launching a workflow does not consume an execution unit. A manually launched workflow used for testing does consume one unit when accepted. Verify authorization first, then use a small representative workflow run when checking field mappings and action behavior.

## New matching email trigger

The trigger checks for new matching mail on an interval permitted by the workspace plan. The shortest interval is 15 minutes on Free, 5 minutes on Team, and 1 minute on Business. Choosing annual payment does not change these intervals. External delays and execution capacity can affect when downstream work finishes.

The first enable operation establishes the starting point. Messages older than that point are not imported. An email being present in the mailbox is therefore not sufficient to make it a new FlowDesk event. FlowDesk does not offer a historical backfill operation for this trigger.

Disabling and later enabling the trigger establishes a new starting point. Messages arriving while it was disabled are not caught up automatically. Re-enabling is suitable for resuming new-event monitoring, not for replaying the entire gap. Consider the gap before pausing a time-sensitive workflow.

## Sending email

The Send email action uses its selected connection. Review the connected account and mapped recipient fields before enabling automatic delivery. A successful earlier step in an execution is not rolled back simply because a later step fails. Manually rerunning the whole workflow can reach the send action again.

Supported temporary action failures may be retried automatically inside the execution, with no more than two retries after the first attempt and subject to the ten-minute execution deadline. A manual rerun is a new execution with another quota reservation. Do not treat those two mechanisms as interchangeable when checking duplicate mail.

An exhausted monthly execution quota blocks new runs, not the Google mailbox itself. FlowDesk does not delete incoming mail because it cannot admit an execution. The integration's absence of historical backfill means that a later reconnect or re-enable should not be presented as a promise to recover every message missed during an interruption.

## Enabling a workflow

1. Select the intended workspace and confirm you can edit the workflow.
2. Create or select the connection for the correct Google account.
3. Choose the New matching email trigger and an interval allowed by the plan.
4. Review matching criteria and the values mapped into later actions.
5. Confirm that execution payloads are appropriate for everyone in the workspace to view.
6. Enable the workflow, noting that the starting point is established now.
7. Send a new, clearly identifiable matching message after enabling.
8. Inspect the resulting execution and any outgoing action result.

> A message received before enablement is not a reliable trigger test. Send a new message after the workflow is enabled instead of repeatedly changing old mail.

Use a small message containing fictional content for the first test. If the workflow sends Slack notifications or updates HubSpot contacts, verify those mappings as well. A Gmail connection test alone does not establish that another application's action can succeed.

## Missing messages

When a message did not create the expected run, first compare its arrival time with the trigger's enable point. Check whether the trigger was disabled when the message arrived. Then check plan interval, matching criteria, selected account, workflow state, workspace capacity, and monthly executions.

If an execution exists, inspect its actual failure rather than assuming the trigger missed the message. A run can have been accepted and then wait for a slot, fail an action, or reach its active deadline. Acceptance and downstream completion are separate events.

The absence of an old execution from the interface may also reflect retention. Free retains seven days of execution history, Team thirty, and Business ninety. Missing retained history does not prove that no earlier email action occurred. Check external application records when reviewing a potentially repeated delivery.

## Downgrades and schedules

Gmail remains included on Free, Team, and Business. A downgrade therefore does not remove Gmail by itself. However, a workflow using another unavailable integration or trigger may still be disabled. A workflow with a schedule shorter than the new minimum is suspended until its owner corrects the interval.

A Business workflow polling every minute must be adjusted after moving to Team or Free. FlowDesk does not silently convert the interval. Resolve any over-limit membership or saved definitions as well; otherwise the workspace remains read-only for ordinary changes and new launches.

Already admitted executions finish when the plan changes. New work is subject to the new plan's quota and concurrency. When recorded usage already exceeds the new monthly ceiling, a valid Gmail connection and corrected schedule do not by themselves permit new admissions.

## Staff changes and revoked connections

Removing the creator of a Gmail connection revokes it. Their workflow definitions transfer to the Owner, but their Google authorization does not transfer. Executions using the revoked record fail with `CONNECTION_REVOKED`. Create a replacement connection with the continuing account and explicitly choose it in each affected definition.

The creator, Owner, or Admin can revoke a connection. Recreating a similarly named connection does not silently substitute for the old reference. Review both trigger and send action connections during a handover; they may intentionally use different accounts.

## Privacy

Email subjects, bodies, recipients, and mapped values can appear in execution inputs and outputs. All workspace roles can view accessible execution history. Stored OAuth tokens are hidden, but ordinary email content is not made private merely because it came through an OAuth connection.

Exported workspace archives omit OAuth tokens but include available execution history. Treat an archive containing email payloads as sensitive. For retention and removal, consult [Data retention](retention-regions.md); for role boundaries, consult [Roles and permissions](roles-permissions.md).

## Example: testing without importing old mail

A studio connects the shared inquiry mailbox and saves a workflow that notifies Slack. The mailbox already contains hundreds of old matching messages. Enabling the trigger establishes the starting point now; those older messages are not imported, and the integration has no historical backfill operation.

For a useful test, the studio sends a new fictional inquiry after enabling. It records the time and checks the selected account, matching criteria, and plan interval. On Free the shortest polling interval is fifteen minutes, so the team should not infer failure simply because no downstream result appears after a few seconds.

If an execution is admitted, review its steps. A Slack access error is a downstream problem, not evidence that Gmail failed to produce an event. If no execution is found, also consider history retention before drawing conclusions about an old message. Free history covers seven days from completion.

The team later disables the trigger for a maintenance window. Re-enabling creates a new starting point. Messages from the gap do not catch up automatically. A reconnect or a similarly named replacement connection should not be presented to colleagues as a historical recovery mechanism.

During a change of staff, removing the original connection creator revokes their authorization. The workflow remains under the Owner, but must be updated to select the continuing account's connection. Confirm whether sending mail should still use the same mailbox; replacing a credential can change the external identity performing an action.

If the workspace moves from Business to Team, Gmail remains included, but a one-minute schedule is suspended until adjusted to Team's minimum. If the same definition also updates HubSpot, Team still includes that action; Free would not. Review the whole definition rather than only the trigger's integration name.

Before manually repeating a run, inspect earlier actions. An already delivered email or Slack notification is not undone by a later failed step. Automatic supported action retries are inside the original execution, while a manual test or rerun consumes a fresh execution unit when accepted.
