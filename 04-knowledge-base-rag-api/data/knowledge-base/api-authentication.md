---
document_id: api-authentication
title: "API authentication and rate limits"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - api
  - authentication
  - rate-limits
supersedes: null
---

# API authentication and rate limits

The public FlowDesk API is available on Team and Business. It supports reading workflows and executions and launching enabled workflows. Public API keys do not provide billing changes, invitations, full workspace export, or workspace deletion.

## Authentication

Send the workspace API key as a Bearer credential. A key belongs to one workspace and retains its creator association. Owner and Admin can create or revoke keys; the Member role cannot. The key's effective rights remain bounded by its creator's current role and the workspace's current plan.

```http
Authorization: Bearer <your-workspace-api-key>
```

Use a secret variable in your own client rather than copying a real credential into a shared code sample. Do not paste keys into workflow payloads or support screenshots. Execution inputs and outputs are visible to workspace participants while retained, so an ordinary payload field is not secret storage.

Removing a creator revokes their keys. Moving a workspace to Free makes existing keys unusable immediately, but does not delete their saved records automatically. A key visible in settings is not proof that the current plan allows API calls. When access fails after a change, check both the creator and the workspace plan.

## Request limits

| Plan | Public API requests per fixed UTC minute per workspace |
|---|---:|
| Team | 60 |
| Business | 300 |

All keys share one workspace counter. It is not a per-user, per-key, or per-workflow allowance. Splitting traffic across several keys does not raise the ceiling. The window follows a fixed calendar minute in UTC, rather than a rolling sixty-second interval starting with the first request.

An exceeded request limit returns HTTP 429 with `RATE_LIMITED`. `Retry-After` indicates the time until the next window begins. Respect that delay rather than issuing immediate parallel retries. Retrying earlier can continue to encounter the same limit without doing useful work.

Incoming webhooks use a separate counter with lower Team and Business limits. API traffic does not consume the webhook request allowance, and webhook traffic does not consume the public API allowance. Both kinds of accepted workflow launch still use the same workspace monthly execution quota.

## Requests and executions

An API request is not automatically an execution. Reading a workflow does not launch it. A launch rejected before admission uses no execution unit. An accepted launch reserves one unit, including when the execution waits for an active slot. A valid idempotent replay returns the original admission rather than creating another run.

Team has 10,000 executions per UTC calendar month and Business has 50,000. The API request rate resets by minute; monthly execution quota resets at 00:00 UTC on the first day of the month. Waiting for a minute reset cannot solve `EXECUTION_QUOTA_EXCEEDED`, and an execution quota reset does not remove the request limit.

A launch must target an enabled workflow and satisfy the current plan's feature rules. A stored API key cannot force a workflow using an unavailable capability to run. Already admitted executions finish when a plan changes, while new admissions use current capacities and rights.

## Idempotent launches

Use `Idempotency-Key` when a launch may need to be resubmitted after an uncertain network response. The key is retained for 24 hours. Repeating the key with the same request body returns the original execution; repeating it with a different body returns HTTP 409 instead of creating a second run.

```http
Authorization: Bearer <your-workspace-api-key>
Idempotency-Key: order-583-attempt-1
Content-Type: application/json
```

Use a distinct business-operation key for a distinct launch. Keep the body stable when retrying the same operation. A key is not a reusable instruction to run any future payload once. After the retention period, do not assume that the old admission record still protects a new submission from creating another execution.

Authentication, body size and request-rate checks precede replay resolution; replay resolution precedes workflow availability and execution-quota checks. A replay still consumes request allowance. Once those earlier checks pass, an unchanged replay of an already accepted launch can return the original execution even if monthly executions have since been exhausted.

The request order does not permit invalid credentials to retrieve an old result. It also does not promise unlimited replay traffic. Rate limiting remains in force before replay, so callers must respect `Retry-After` even when they expect an existing execution back.

## Idempotency is not action rollback

Launch idempotency prevents duplicate admission of the same identified operation while its record is retained. It does not undo an external action that has already happened. It does not make a new manual execution identical to the earlier launch, and it does not guarantee that an external application cannot process a repeated action twice.

If a workflow sent a Slack message and later failed at a HubSpot step, inspect the execution before manually rerunning it. The new run can reach the message action again. An automatic retry of a supported temporary failure inside the first execution is a different mechanism with no additional execution unit.

For an uncertain HTTP response, preserve the original key and body rather than generating a new key on every physical network attempt. Record the returned execution identifier when available and inspect its state before initiating a new business operation.

## Webhook credentials are different

Incoming webhook endpoints require `X-FlowDesk-Webhook-Secret`, not a public API Bearer key. Their optional deduplication header is `X-FlowDesk-Event-ID`, scoped to one workflow. Do not interchange these headers with `Idempotency-Key`; they describe different interfaces.

The webhook body limit is 256 KiB, equal to 262,144 bytes. The documentation does not establish that number as a universal public API request-body limit. Check the requirements of the interface being used instead of applying a webhook-specific limit to all HTTP operations.

## Investigating failures

For a 429, record the plan, workspace, UTC window, and `Retry-After`. Count traffic across every key, not just the caller currently reporting trouble. For execution exhaustion, inspect monthly usage rather than increasing the number of keys. For a replay conflict, compare the original and current bodies before trying another key.

For access failures after a member departure, check whether that person created the key. For failures after cancellation takes effect, check whether the workspace is now Free. For enabled workflow problems, inspect plan features, connection validity, and capacity. [Error reference](error-reference.md) and [Plan changes](plan-changes.md) explain those outcomes without treating every HTTP failure as the same retryable condition.

## Example: an uncertain launch response

A client sends a launch with an idempotency key and loses its network connection before reading the response. It cannot conclude that no execution was admitted. The appropriate replay keeps the original key and body, rather than inventing a different key for each physical attempt.

If the original operation exists and the replay reaches idempotency resolution within twenty-four hours, the client receives the original execution. No new execution unit is added. Authentication, body checks, and request limits still apply first, so the client must handle a 429 before it can obtain that result.

Suppose Team's monthly quota becomes exhausted between the first request and the replay. A valid unchanged existing replay can still return the original admission after earlier checks pass. This is not permission to create a new launch past the ceiling; a new operation would face the current quota check.

If the client changes the body but keeps the old key, the result is HTTP 409. Treat that as a request-identity conflict. A different business operation needs a different key, while a retry of the same uncertain operation should preserve the original body.

The client should also inspect the original execution before manually rerunning it. Admission idempotency does not roll back external actions. A successful Slack send followed by a later HubSpot failure can leave a real message in the channel even though the overall run failed.

For traffic planning, count all API keys in the workspace. Team's sixty-request ceiling is shared; a second key does not supply another sixty requests. Webhook traffic has its own counter, but moving a launch to a webhook interface also changes authentication and event identity requirements.

Finally, if the creator leaves or the workspace moves to Free, investigate access before treating the problem as a transient network issue. Removing the creator revokes their keys, while Free disables API use without automatically deleting records. Repeating an invalid credential more often cannot restore either role or plan rights.
