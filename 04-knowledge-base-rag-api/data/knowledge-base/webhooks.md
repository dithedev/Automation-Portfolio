---
document_id: webhooks
title: "Webhooks"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - webhooks
  - authentication
  - idempotency
supersedes: null
---

# Webhooks

Incoming webhook triggers let an external service start a FlowDesk workflow by sending an HTTPS POST. The capability is included in Team and Business, but not Free. A successful webhook request admits work into the workspace; downstream actions may run after the HTTP response has been returned.

## Authentication and body

Send the workflow's secret in `X-FlowDesk-Webhook-Secret`. A public API Bearer key is not a substitute. Protect the endpoint and secret in the sender's configuration, and keep real secrets out of logs, support threads, and sample payloads.

```http
POST <your-workflow-webhook-url>
X-FlowDesk-Webhook-Secret: <your-workflow-secret>
X-FlowDesk-Event-ID: invoice-583-created
Content-Type: application/json

{"invoice_id":"583","event":"created"}
```

The maximum body size is 256 KiB, or 262,144 bytes. This is a byte limit, not a character count. Non-ASCII text may require multiple bytes per character. A body larger than the limit is rejected with `WEBHOOK_PAYLOAD_TOO_LARGE` before an execution is created.

An incorrect secret produces HTTP 401 and does not create an execution. Authentication is checked before replay resolution. Knowing a previously accepted event identifier is not enough to retrieve its admission result without valid authentication.

## Request limits

| Plan | Incoming webhook requests per fixed UTC minute per workspace |
|---|---:|
| Team | 30 |
| Business | 120 |

All incoming webhook endpoints in a workspace share this counter. The scope is not one workflow URL. A busy workflow can therefore affect other webhook triggers in the same workspace. The window is a fixed UTC calendar minute.

The public API has a separate counter: 60 requests per minute on Team and 300 on Business. An API rate limit and a webhook rate limit may both be described as `RATE_LIMITED`, but they measure different traffic. An exceeded request limit returns HTTP 429 with `Retry-After` until the next window.

A retry is still an incoming request and is checked against the request limit before deduplication. Event identifiers prevent duplicate executions; they are not a way to bypass traffic limits. A sender should respect the delay rather than immediately retrying a whole batch in parallel.

## Acceptance and execution quota

A successful admission returns HTTP 202 with `execution_id`. That response confirms acceptance, not completion of each action. Inspect the execution to find out whether Gmail, Slack, or HubSpot work succeeded. A failed downstream action does not retroactively mean the original admission was rejected.

Admission reserves one monthly execution unit, including when the run waits for an active slot. Accepted runs that fail, time out, or are cancelled remain counted. Requests rejected before execution creation do not use a unit. Team's monthly ceiling is 10,000 and Business's is 50,000 per UTC calendar month.

If active slots are full, accepted work may queue for up to 15 minutes. Team allows five concurrent active executions and Business twenty. A queue timeout leaves the monthly unit used. The ten-minute active execution deadline begins separately from that queue wait.

## Idempotent events

To identify repeat delivery, send `X-FlowDesk-Event-ID`. For the same workflow, the same event ID and unchanged body within 24 hours return the original execution identifier without a new execution or quota unit. The identifier's scope is one workflow, not every workflow in the workspace.

The same event ID with a different body returns HTTP 409. It is treated as a conflict rather than as a new version of an already accepted event. Preserve the original body while retrying an uncertain delivery, and use a different identifier for a genuinely different business event.

Without an event ID, every accepted request creates a new execution. Identical-looking JSON bodies do not alone establish replay identity. Once the 24-hour record has expired, the sender should not assume that reusing an old ID remains protected against another admission.

Invalid requests do not reserve an event ID. For example, a request with an incorrect secret creates no execution and does not occupy its supplied identifier. Correcting authentication and resending can still admit the event if all current admission checks pass.

## Check order

The request passes authentication first, followed by body-size and request-rate checks. Replay resolution comes next. Only after replay resolution does a new admission check workflow availability and execution quota.

This order means that an unchanged replay of a previously admitted event can return its original execution after monthly quota has become exhausted. It still needs valid authentication, an acceptable body, and room under the request limit. It also means a rate-limited replay can receive 429 without creating a second execution.

A valid existing replay returns the existing admission even if a workflow has subsequently become unavailable, once the earlier checks pass. This does not authorize new launches of the unavailable workflow. New identifiers, changed bodies, and expired replay records do not inherit the original admission.

## Delivery practices

Keep a stable event ID and body while the outcome of one delivery is uncertain. Retain the returned execution identifier to distinguish reception from business completion. If a downstream action fails, review the run before manually starting it again: a new manual execution can repeat actions that already succeeded.

A sender should not report HTTP 202 as proof that a contact was updated or a message was sent. The durable business outcome is in the execution's step results. Conversely, a missing client response does not prove FlowDesk rejected a request; a network interruption can happen after admission.

Do not send an API key in place of the webhook secret, and do not paste the webhook secret into the JSON body. Body data can be visible in execution history to workspace members. The authentication header and ordinary event content serve different purposes.

## Plan changes and recovery

Moving to Free removes incoming webhook availability and disables workflows using the trigger. Preserved endpoint configuration or saved connections do not override that exclusion. Already admitted executions finish, while new launches are evaluated against current rights and capacity.

For `EXECUTION_QUOTA_EXCEEDED`, wait for the next monthly UTC reset or upgrade to a plan with remaining capacity. For `RATE_LIMITED`, follow `Retry-After`. For `WORKSPACE_OVER_LIMIT`, the Owner must resolve member and saved-workflow excesses or change the plan. These recovery steps address different conditions and are not interchangeable.

## Example: a repeated invoice event

An external sender posts an invoice-created event with an event ID and receives HTTP 202 plus an execution identifier. The event was admitted and reserves one quota unit, even if it now waits for a concurrency slot. The sender should store that identifier as evidence of acceptance rather than treating it as a delivery receipt for every downstream action.

If the sender retries the same ID and unchanged body within twenty-four hours, the original execution is returned after the earlier request checks pass. That replay does not consume another execution unit. It does count toward the incoming webhook request limit, so retries must still respect `Retry-After`.

If the sender instead adds a field to the body while preserving the ID, the replay conflicts with HTTP 409. Do not silently mutate one identified event during uncertain delivery. Distinguish a corrected new business event from a physical retry of an already admitted one.

Two different workflows can receive the same event ID because replay scope is one workflow. That does not mean they share one execution: each workflow's accepted event creates its own run. The workspace monthly quota is shared across those admissions even though identity records are scoped separately.

A request with the wrong secret creates no execution and reserves no event ID. Once the sender fixes authentication, the request is evaluated normally. A previously accepted ID is likewise not a credential: replay requires the correct secret.

If a sender omits event IDs and posts the same JSON twice, both accepted requests can create runs. The fact that the resulting two Slack messages look identical is not proof of an automatic step retry. Compare execution identifiers and ingress event handling before deciding what to fix.

For a large payload, count bytes rather than visible characters. The 256 KiB limit is exactly 262,144 bytes, and Unicode content may use more bytes than its character count suggests. An oversized rejected request does not consume an execution unit; a smaller corrected submission is still subject to authentication, rate, identity, workflow availability, and quota checks.
