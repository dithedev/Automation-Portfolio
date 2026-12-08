---
document_id: troubleshooting
title: "Troubleshooting common problems"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-10-15T10:00:00Z
authority: guide
topics:
  - troubleshooting
  - operations
supersedes: null
---

# Troubleshooting common problems

Start an investigation with the workspace, the requested operation, and any execution identifier. “The automation did not work” can mean that a request was rejected, a run was queued, an action failed, a feature became unavailable, or old history is no longer retained. Those situations call for different checks.

## Before changing anything

Record the exact error code and the UTC time of the attempt. Check whether the workspace is the one you intended and whether its plan recently changed. If you have an execution identifier, inspect its steps before manually repeating the entire workflow. Earlier actions may already have sent messages or changed external records.

Avoid broad changes such as replacing every connection or sending the same event repeatedly without an identifier. Those actions can obscure the original cause or create duplicate business work. A connection check without launching a workflow is useful for authorization; it is not proof that every mapped action will succeed.

## New runs are blocked

For `EXECUTION_QUOTA_EXCEEDED`, compare the used count with the current plan's monthly ceiling. A usage month is a UTC calendar month, not the paid billing period. An invoice renewal does not itself replenish executions. Wait for the reset on the first day at 00:00 UTC or choose an upgrade with remaining capacity.

For `WORKSPACE_OVER_LIMIT`, count accepted members including the Owner and saved workflows including drafts, disabled, and archived definitions. This often follows a downgrade. The Owner can remove excess members, delete excess workflows, export, disable automations, or change billing. Both membership and definition excesses must be resolved.

For `FEATURE_NOT_AVAILABLE`, inspect the trigger and all actions. Free includes Gmail and Slack, but not HubSpot, public API, or incoming webhook triggers. A preserved connection record does not make an excluded capability usable. A valid Slack action cannot compensate for an unavailable webhook trigger at the start of the same workflow.

## Work waits or times out

A queued execution has already been admitted and already uses a monthly unit. Active capacity is one on Free, five on Team, and twenty on Business. Work can wait up to fifteen minutes before `QUEUE_TIMEOUT`. Check whether existing runs are spending time waiting on external services.

The active execution deadline is ten minutes, excluding the initial queue wait. `EXECUTION_TIMEOUT` therefore describes a different clock from `QUEUE_TIMEOUT`. Supported automatic step recovery and external rate-limit waits fit within the active deadline; a retry does not restart it.

Do not estimate capacity from the monthly execution ceiling alone. A burst of long-running work can fill active slots even when monthly quota remains. Repeated manual submissions add admissions and may worsen the queue. Inspect the original execution and the external action that is taking time.

## HTTP requests fail

An HTTP 429 with `RATE_LIMITED` concerns the relevant request counter. Team's public API allows sixty requests per UTC minute, while incoming webhooks allow thirty in a separate counter. Business allows three hundred and one hundred twenty respectively. Respect the returned `Retry-After`.

For webhook authentication, use the workflow secret in `X-FlowDesk-Webhook-Secret`; an API Bearer key is not accepted in its place. An incorrect secret returns 401 without creating an execution. Check the size in bytes as well: webhook bodies may be at most 256 KiB, or 262,144 bytes.

For HTTP 409 on a replay, compare the identifier and body with the original. An existing idempotency identifier with a different body is a conflict. Do not switch to a fresh identifier merely to hide an uncertain earlier admission; first determine whether the original operation already exists.

## Gmail

### Check access

Confirm the connected Google account and whether the connection was revoked. Removing its creator revokes it even if the workflow definition is still present under the Owner. Replace the connection explicitly if needed; recreating a similar display name does not rewrite references.

### Check timing

The trigger begins from its enable point and does not import older mail. Disabling and enabling again creates a new starting point and does not catch up messages from the gap. Send a new matching message after enablement when testing. Review the plan's polling interval and any schedule suspension following a downgrade.

## Slack

### Check access

For `SLACK_CHANNEL_NOT_ACCESSIBLE`, confirm that the application can enter the selected channel. Invite it to a private destination. An external account authorization is not equivalent to access to every channel, and a FlowDesk plan upgrade does not fix missing channel membership.

### Check delivery

Inspect the message identifier recorded by a successful send. If the overall workflow failed later, a manual rerun may send again. Slack direct messages and incoming Slack message triggers are not supported by the documented integration, so changing permissions cannot enable those operations.

## HubSpot

### Check access

HubSpot requires Team or Business. Confirm plan eligibility and external account permissions. A downgrade to Free disables affected definitions while preserving connection records. A revoked connection is distinct from a plan exclusion.

### Check matching

The email is trimmed and lowercased before matching. Exactly one match updates, no match creates, and multiple matches produce `CONTACT_AMBIGUOUS` without a write. Resolve duplicates before rerunning. Empty incoming fields preserve current values rather than clearing them.

## Old history is missing

Execution history lasts seven days on Free, thirty on Team, and ninety on Business from completion. A downgrade shortens availability immediately. Records outside the new window become unavailable and are removed from working systems within twenty-four hours. A later upgrade does not restore them.

An export contains only available history, not expired records. A prepared export is downloadable for twenty-four hours after it is ready and requires authentication. Workspace deletion invalidates links immediately; it does not wait for normal link expiry. Administrative audit history is not a substitute for execution payload history.

## Collecting useful information

For escalation, record the error code, affected workflow and execution identifiers, operation, current plan, recent changes, and whether earlier actions succeeded. Mention whether the problem concerns a new admission, an existing replay, or a manual rerun. Exclude credentials and avoid copying private customer payloads unnecessarily.

The [Error reference](error-reference.md) gives individual code meanings. The [Usage limits](usage-limits.md), [Plan changes](plan-changes.md), and integration pages provide the rules behind these checks. Consult the relevant policy before changing production definitions simply because an example describes a superficially similar symptom.

## Example: several symptoms after one downgrade

A Business workspace moves to Team and reports three symptoms: new runs are blocked, a schedule no longer operates, and a forty-day-old execution is missing. Treat these as potentially independent consequences of the same plan change rather than searching for one universal repair button.

First count accepted members and saved definitions. Twelve accepted users exceed Team's ten-place limit and can make ordinary modifications and new admissions read-only. The Owner can remove excess users or change billing. Disabling definitions does not reduce member count.

Next inspect the schedule. A one-minute interval is shorter than Team's five-minute minimum and is suspended until the workflow owner corrects it. Resolving member capacity does not automatically rewrite that interval. If the team needs the original cadence, it must choose a plan that includes it.

Finally compare the missing execution's completion time with Team's thirty-day history. A forty-day-old detail becomes unavailable when the lower plan starts. Reconnecting Slack or creating a new API key cannot retrieve expired execution payloads, and upgrading later does not restore details already made unavailable.

If new runs remain blocked after capacity and schedule corrections, check monthly executions. Usage above Team's 10,000 ceiling still prevents admission. Waiting for the first-day UTC reset can solve that condition, but cannot fix an excess member count or excluded feature.

At each step, write down the actual code and whether an execution identifier was produced. An ingress rejection, an admitted run waiting for a slot, and a completed run outside retention have different evidence. This helps avoid consuming more quota with manual retries while the real issue remains unchanged.

Do not include credentials when sharing the investigation. A concise record of current plan, effective change date, resource counts, schedule, used executions, and completion age can explain the symptoms without exposing customer mail, contact properties, or authentication secrets. Consult the corresponding policy page when a change affects access or data preservation.

## Incident handover checklist

1. Identify the affected operation.
   - Record whether it is a new admission, an existing replay, or a manual rerun.
   - Preserve the exact error code and nonsecret execution identifier when available.
2. Check the workspace context.
   - Confirm plan and the effective date of any recent change.
   - Compare accepted members and saved definitions with separate capacities.
   - Distinguish monthly execution usage from the current request window.
3. Inspect external effects before repeating work.
   - Look for a successful Slack message identifier or a completed contact action.
   - Check whether a replacement connection is explicitly selected.
   - Keep credentials and private payloads out of the handover message.

A useful handover explains what was attempted, which checks succeeded, and what remains uncertain. An execution that exists but failed late is different from a request rejected before admission. Documenting that difference helps the next colleague avoid repeating earlier successful writes while investigating a later failure.
