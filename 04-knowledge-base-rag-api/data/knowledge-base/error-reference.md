---
document_id: error-reference
title: "Error code reference"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - errors
  - reference
supersedes: null
---

# Error code reference

An error code identifies the failed condition more precisely than a generic notification. Record the code together with the workspace and, if one exists, the execution identifier. Some failures happen before a run is created; others terminate an already counted execution.

## EXECUTION_QUOTA_EXCEEDED

The workspace has reached its current monthly execution ceiling. Free includes 500, Team 10,000, and Business 50,000 executions per UTC calendar month. New runs are rejected. Already admitted work is allowed to finish, and editing is not blocked solely by this quota condition.

Wait until the first day of the next month at 00:00 UTC or upgrade to a plan with remaining capacity. Payment renewal alone does not reset the counter. An upgrade preserves already used units and raises the total ceiling. Deleting workflows or execution details does not refund prior usage.

A request rejected before admission uses no execution unit. A valid replay of an existing admission can still return its original result after quota exhaustion, provided earlier authentication, body, and request-rate checks pass. Use [Webhooks](webhooks.md#check-order) for that check order rather than assuming every request after exhaustion is a new run.

## WORKSPACE_OVER_LIMIT

The workspace has more accepted members or saved workflows than its current plan permits. This commonly follows a downgrade. Draft, disabled, and archived definitions still count, and the Owner counts as a member. New runs and ordinary modifications are read-only until both excesses are resolved.

The Owner may export, remove excess members, delete excess workflows, disable automations, and change billing. FlowDesk does not automatically remove people or delete definitions. Reducing only one over-limit resource does not resolve the other.

This differs from monthly execution exhaustion. Do not delete useful definitions merely because the actual problem is an exhausted execution allowance. Likewise, waiting for next month's quota reset will not reduce accepted member count.

## FEATURE_NOT_AVAILABLE

A requested capability is excluded from the current plan. HubSpot, public API, and incoming webhook triggers require Team or Business. Gmail and Slack are included on all plans, but unsupported operations such as Slack direct messages are not added by choosing a higher plan.

Change the definition to use included capabilities or select an eligible plan. A saved connection is not evidence of feature eligibility. Manual launch does not bypass an excluded action or trigger. Review the entire definition, because an included action can appear in a workflow with an excluded trigger.

## CONNECTION_REVOKED

An execution references a connection that has been revoked. Revocation may be explicit or follow removal of the connection's creator. The workflow can still exist because definitions transfer to the Owner when a user leaves, while external authorization does not transfer.

Create a new connection with the intended external account and explicitly select it in affected definitions. A new record with a familiar name does not replace references automatically. Review successful earlier actions before a manual rerun, because they may run again.

The connection creator, Owner, and Admin can revoke a connection. This error is distinct from a valid Slack connection lacking access to one particular channel or from a current plan excluding the integration altogether.

## SLACK_CHANNEL_NOT_ACCESSIBLE

The Slack application cannot access the configured destination. For a private channel, invite the application. A successful connection authorization does not establish access to every destination visible to the authorizing person.

Changing FlowDesk subscription does not add Slack channel membership. Correct the destination or application access, then inspect the original run before repeating it. If a message identifier already exists for an earlier successful send in the workflow, another full run can create a second message.

## CONTACT_AMBIGUOUS

The HubSpot operation found multiple contacts matching the normalized email. Normalization trims leading and trailing whitespace and lowercases the address. The ambiguous operation performs no write; it does not pick a first or newest contact automatically.

Resolve duplicate contact records in the external account and then review whether a new manual execution is appropriate. A retry against unchanged duplicates does not identify the correct person. Earlier successful actions in the original execution may still have taken effect.

## RATE_LIMITED

The relevant FlowDesk request counter has exceeded its per-minute allowance. Public API requests share a workspace counter across all keys: sixty on Team and three hundred on Business. Incoming webhooks share a separate workspace counter: thirty on Team and one hundred twenty on Business.

The response uses HTTP 429 and supplies `Retry-After` until the next fixed UTC minute window. Respect the delay. A replay is checked against request rate before its existing admission is returned, so idempotency does not grant unlimited requests.

An external application's own 429 can delay an action inside an admitted execution. That is not proof that FlowDesk's ingress counter was exceeded. Inspect where the response originated before changing client traffic or the workspace plan.

## QUEUE_TIMEOUT

The admitted execution could not obtain an active slot within fifteen minutes. Its execution unit remains counted. Free allows one active execution, Team five, and Business twenty. Monthly quota remaining does not ensure an immediate slot during a burst.

Inspect long-running work and external delays before launching again. A manual rerun creates another execution if accepted. The queue wait is separate from the ten-minute active execution deadline described by `EXECUTION_TIMEOUT`.

## EXECUTION_TIMEOUT

An execution reached its ten-minute active lifetime limit. Initial queue wait is excluded, but action attempts, supported retry delay, and external-service waits after execution starts are included. An automatic retry does not extend this overall deadline.

Reduce work or address the source of delay. Check which prior actions completed before repeating the workflow. Failure at the deadline does not undo messages, mail, or contact updates already delivered externally.

## WEBHOOK_PAYLOAD_TOO_LARGE

The incoming webhook body exceeded 256 KiB, which equals 262,144 bytes. This check concerns encoded bytes, not the count of visible characters. Reduce the body and resend only after verifying the original request was rejected before execution creation.

An oversized rejected request does not use an execution unit or reserve its event identifier. Do not treat this webhook-specific limit as a published maximum for every public API request. Consult the relevant interface's documentation.

## Reading codes with request context

A missing execution identifier alongside an ingress rejection is different from an execution identifier whose step later failed. HTTP 202 means admission, not end-to-end business success. A successful idempotent replay identifies the original run rather than a new completed run.

For support, share the code, operation, workspace plan, relevant UTC time, and nonsecret identifiers. Exclude API keys, webhook secrets, and OAuth tokens. Use [Troubleshooting](troubleshooting.md) for a step-by-step investigation and the integration page for external access requirements.

## Example: using the code to choose a recovery path

A caller reports a 429 before receiving an execution identifier. Check the interface and request counter first. A public API caller on Team shares sixty requests per UTC minute across keys; an incoming webhook sender shares thirty across endpoints in its own counter. The appropriate immediate action is to respect `Retry-After`, not to wait until the next monthly quota reset.

Another caller has an execution identifier and `QUEUE_TIMEOUT`. That run was admitted, waited without obtaining a slot for fifteen minutes, and remains counted. The absence of a successful business result does not turn it into a rejected ingress request. Review active work before creating another run.

A third caller reports `EXECUTION_TIMEOUT` after actions began. The active lifetime is ten minutes excluding initial queue wait. External rate delays and supported step retries share that active deadline. Review which actions completed so that a manual rerun does not unknowingly repeat their side effects.

For `CONNECTION_REVOKED`, create and select a legitimate replacement connection. For `SLACK_CHANNEL_NOT_ACCESSIBLE`, investigate access to the particular channel using the still-valid connection. Both may sound like an authorization problem, but the corrective action and affected scope differ.

For `CONTACT_AMBIGUOUS`, resolve matching contact duplicates before repeating the action. Do not interpret the error as a reason to increase concurrency or subscription tier. HubSpot access can be included while one particular input remains impossible to resolve safely.

For `WORKSPACE_OVER_LIMIT`, inspect both member and saved-definition counts after a plan change. The Owner's recovery operations are deliberate exceptions to read-only behavior. An ordinary Member's inability to edit at that time is not necessarily a bug in their workflow ownership.

Keep a small incident record containing the code, workspace, operation, UTC attempt time, and nonsecret execution reference. That record remains useful even when several symptoms occur together. A screenshot of an entire sensitive payload is usually less precise about which admission or execution condition failed.
