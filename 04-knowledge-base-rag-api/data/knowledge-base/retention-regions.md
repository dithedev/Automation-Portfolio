---
document_id: retention-regions
title: "Data retention and regions"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - retention
  - regions
  - deletion
supersedes: null
---

# Data retention and regions

FlowDesk retains different kinds of information for different purposes. Execution history, administrative audit history, prepared exports, working-system content, backups, and billing records do not share one universal retention period. Identify the record class and the event that starts its clock.

## Execution history

| Plan | Accessible execution history from completion |
|---|---:|
| Free | 7 days |
| Team | 30 days |
| Business | 90 days |

These periods concern execution details, including inputs and outputs. They are not monthly execution allowances, payment cycles, or backup-restoration promises. Paying annually does not extend Team history to a year. A run's creation or admission time is not the stated completion-based history reference point.

History can include private email, channel-message content, or contact properties mapped through workflow actions. All workspace roles can view accessible execution history. Hidden stored connection tokens do not make ordinary mapped payloads private to the workflow creator.

## Plan changes

A downgrade applies the shorter history window immediately when the lower plan takes effect. Records older than the new period become unavailable at that time and are removed from working systems within 24 hours. A later upgrade does not restore records that became unavailable before it.

For example, a Business execution completed forty days before a move to Team falls outside Team's thirty-day period as soon as Team starts. A payment for Business the next day does not recover that execution detail. Similarly, moving to Free makes detail older than seven days unavailable immediately.

Export desired history while it is still accessible. Export preparation can take up to twenty-four hours, and export is not a method of recovering expired records. A pending export request should not be assumed to freeze every record's retention deadline.

## Administrative audit history

Business includes 180 days of administrative audit events. Free and Team do not include that feature. Administrative audit history is a different record category from execution payload history. A retained administrative event does not imply the associated execution body is retained.

When investigating an old configuration change, distinguish the administrative event from the content of a particular workflow run. Business's ninety-day execution period and one-hundred-eighty-day audit period can both be correct for the same workspace because they describe different things.

This document does not establish a customer-restoration service from expired records or backups. A record kept for operational rotation is not automatically available through the user interface, public API, export, or a support request.

## Prepared exports

The Owner can request a full workspace export on all plans. The ZIP includes JSON workflow definitions, the member list, and execution history still available within the applicable period. Stored API keys, OAuth tokens, and webhook secrets are not included.

Preparation can take up to 24 hours, with at most one unfinished export job per workspace. After readiness, the authenticated download link is valid for 24 hours and the archive is deleted after that same period. Readiness, rather than initial request, starts the archive's lifetime.

Workspace deletion invalidates export links immediately, even when the normal twenty-four-hour period has not elapsed. Requesting deletion does not create an export. Complete preparation and download before confirming deletion if content must be preserved.

## Workspace deletion

Deletion immediately removes access, stops the subscription, and prevents new runs. Removal of stored content follows a separate timeline: working systems remove deleted-workspace content within 30 days of the request. Backup rotation can take up to another 35 days after working-system removal.

The maximum combined period is therefore 65 days from the deletion request. It is incorrect to treat the thirty-five-day backup period as the entire deletion timeline, or to interpret the thirty-day working-system period as continued customer access. User access ends immediately at confirmation.

User restoration is not provided after workspace deletion. If the team wants a temporary pause, disable workflows instead. If it wants to stop the next bill without deleting content immediately, cancel the subscription and review the resulting Free limits at the end of the paid period.

## Billing-record exception

Invoices and payment records are retained separately for seven years. This exception applies to financial records, not to workflow definitions and execution payloads. A retained invoice does not mean a deleted workspace remains recoverable with all its former content.

An ordinary approved first-purchase refund moves the workspace to Free immediately and applies Free retention. Correcting a confirmed duplicate charge does not change the subscription. The fact that a financial record remains does not determine which operational plan is active after either action.

When preserving evidence of a billing issue, use invoice and charge references rather than exporting all customer payloads unnecessarily. Only the Owner can request a refund or full workspace export. Operational Admin access does not include those billing and bulk-export rights.

## Region

FlowDesk's documented data region is EU (Frankfurt). Customers cannot select a different region. This describes the product's data-region choice, rather than a promise that a user can never send data to an external service through an action.

Gmail, Slack, and HubSpot are external destinations selected through connections and workflow configuration. A message or contact already delivered there is not deleted by removing FlowDesk's connection or workspace. Those copies must be considered separately from FlowDesk's own storage timeline.

This page does not publish a list of subprocessors, a guaranteed service-recovery time, or a quantified uptime commitment. Do not derive such commitments from the region label, encryption statement, or the existence of backups. For published access and credential practices, use [Security and privacy](security-privacy.md).

## Planning preservation

Before a downgrade or cancellation becomes effective, identify which execution details the team needs and their age. Allow enough time for export preparation and download while those records are accessible. Store the resulting archive appropriately because it can contain member information and ordinary sensitive payloads despite excluding stored credentials.

Before deletion, confirm that no necessary export is still pending and no important link remains undownloaded. If someone is leaving, complete ownership transfer and replace their connections before removing the account. Data-preservation planning and external authorization handover are related tasks, but completing one does not automatically complete the other.

For the deletion procedure, use [Account deletion and data export](account-export-deletion.md#workspace-deletion). For the exact effective dates of subscription changes, use [Plan changes](plan-changes.md#effective-dates). For identifying a missing execution, compare its completion time with the currently applicable window rather than assuming every absent item indicates a failed trigger.

## Example: comparing four clocks for one workspace

A Business workspace has a run completed forty days ago, an administrative event from one hundred days ago, an export that became ready twelve hours ago, and an annual invoice from the previous year. These records have different applicable periods; their ages cannot be evaluated against one universal “retention days” setting.

While Business remains active, the forty-day-old execution falls within ninety-day history and the hundred-day-old administrative event falls within one-hundred-eighty-day audit history. The ready export's authenticated link has its own twenty-four-hour lifetime. The invoice is a separately retained financial record.

The workspace then moves to Team. The forty-day-old execution becomes unavailable because the execution window is now thirty days. A subsequent Business upgrade does not recover history already made unavailable. The existence of an invoice or administrative record does not preserve that payload for export.

Suppose the Owner instead deletes the workspace before downloading the ready ZIP. Access and the export link stop immediately, even though twelve hours remained under the link's ordinary lifetime. Deletion does not wait for normal archive expiry or complete an automatic download on the Owner's behalf.

Working-system removal then follows the thirty-day maximum, with backup rotation taking up to thirty-five more days after removal. The largest combined interval is sixty-five days from the request. This is a storage-removal schedule, not a sixty-five-day period of continued user access or self-service restoration.

Financial records remain separately for seven years. Their retention does not contradict deleting workflow definitions and execution payloads on another timeline. Identify the record type whenever asking what remains or what can be retrieved.

The region remains EU (Frankfurt), without a selectable alternative. Copies already sent to Gmail, Slack, HubSpot, or a downloaded ZIP are separate from FlowDesk's working-system history. Removing a FlowDesk workspace does not retract those delivered copies. Preservation and deletion planning should therefore account for both the product's own records and the external destinations the team deliberately used.
