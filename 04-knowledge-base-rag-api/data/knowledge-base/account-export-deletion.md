---
document_id: account-export-deletion
title: "Account deletion and data export"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - export
  - deletion
  - accounts
supersedes: null
---

# Account deletion and data export

Workspace export, workspace deletion, and personal-account deletion have different scopes. The Owner controls the first two. A personal account may belong to multiple workspaces, so leaving one workspace does not necessarily remove all of that person's access elsewhere.

## Workspace export

Export is available on every plan, including Free. Only the Owner can request a full workspace export. The result is a ZIP archive containing JSON workflow definitions, the member list, and execution history that is still available within the current retention window.

API keys, OAuth tokens, and webhook secrets are not included. The archive is therefore not a ready-to-run backup of external authorization. Recreating a workflow elsewhere requires creating new authorized connections and selecting them in the definitions. An exported member list does not grant membership in another workspace.

Expired execution history is not recoverable through export. If Team history has already expired after 30 days, requesting a ZIP does not retrieve those old inputs from a backup. Export reflects accessible information; it is not a separate exception to retention rules.

## Preparing and downloading

Export preparation can take up to 24 hours. Only one unfinished export job is allowed per workspace. Wait for that job to complete before requesting another. A request for an export is not the same as a completed archive ready for download.

A completed download link requires authentication and remains valid for 24 hours after the export becomes ready. The prepared archive is deleted 24 hours after readiness. The link lifetime does not begin at the original request time, and it does not extend the retention of the underlying execution history.

1. Sign in as the Owner of the intended workspace.
2. Request a workspace export.
3. Wait for preparation to finish.
4. Download the ZIP while its authenticated link is valid.
5. Check that the archive contains the definitions and available history you need.
6. Store your copy with access appropriate for member information and execution payloads.

> Finish the download before deleting the workspace. Workspace deletion invalidates existing export links immediately, even if the link would otherwise have time remaining.

Do not include the export URL or archive in a broad support thread. The ZIP may include customer content from execution inputs and outputs. Excluding stored OAuth tokens does not mean that every ordinary payload is harmless or free of sensitive values.

## Workspace deletion

Only the Owner can confirm workspace deletion. Confirmation stops the subscription, removes workspace access, and prevents new runs immediately. Deletion is not scheduled for the end of the paid period. It is also not an automatic refund request.

The workspace is not available for user restoration after deletion. Do not use deletion as a temporary pause. If the goal is simply to stop automation, disable the relevant workflows. If the goal is to stop future billing while retaining content, use subscription cancellation instead.

Requesting deletion does not start an export. A pending export may not have finished, and a ready link stops working once the workspace is deleted. Complete any preservation steps before confirming the destructive action. A copy of a workflow name is not a substitute for its exported configuration.

## Removal timeline

Content from a deleted workspace is removed from working systems within 30 days of the request. Backup rotation can take up to 35 additional days after working-system removal. The combined maximum is therefore 65 days from the deletion request, rather than a 35-day total.

Billing records and invoices are retained separately for seven years. That retention does not preserve deleted workflow definitions or execution payloads for customer restoration. The business need to retain an invoice is not a reason to infer that all workspace content remains available.

The workspace's ordinary execution-history limit applies before deletion as well. Business's 90-day history does not promise 90 days of access after a deletion request. Access stops immediately, while removal from working systems and backups follows the separate deletion timeline.

## Deleting a personal account

Before deleting a personal account, transfer ownership or delete every workspace it owns. A workspace must always have one Owner. Ownership transfer requires an existing accepted member and reauthentication by the current Owner; the former Owner becomes Admin after transfer.

Personal-account deletion revokes that person's access in all workspaces. A person who wishes only to leave one workspace should distinguish that action from deleting their account everywhere. Removing a member revokes the connections and API keys they created, so an account departure can affect automations other people maintain.

Workflow definitions created by a removed participant are retained and transfer to the Owner. Their external authorization does not transfer. A workflow referencing a revoked connection fails with `CONNECTION_REVOKED` until an appropriate new connection is selected. Review operational dependencies before removing the person.

## Plan changes and export scope

Execution history is measured from completion: seven days on Free, thirty on Team, and ninety on Business. A downgrade shortens availability immediately. Records outside the new period are removed from working systems within 24 hours, and upgrading later does not restore records already made unavailable.

If a Business workspace will move to Free, export needed older history while Business access still applies. Allow time for preparation and download. Requesting an export immediately before a transition should not be treated as a way to freeze all history indefinitely.

A read-only over-limit workspace still lets the Owner export, remove excess members, delete excess definitions, disable automations, and change billing. Other users do not gain export rights because the workspace is over-limit. Role checks and data-preservation planning remain necessary.

## Before confirming deletion

Check the workspace identity, whether a subscription is active, whether all necessary exports have finished downloading, and whether other people rely on its workflows. If the intention is to transfer operations, complete ownership transfer and connection replacement first. Deleting the former Owner's account before that work can revoke shared operational credentials.

For a cancellation without deletion, see [Refunds and cancellation](refunds-cancellation.md#cancellation). For history windows, backup retention, and the data region, see [Data retention and regions](retention-regions.md). For the permissions of an Admin or Member, see [Roles and permissions](roles-permissions.md#permissions).

## Example: closing a client workspace

An agency finishes a client engagement and wants to preserve workflow definitions and accessible history. The Owner requests an export while the workspace is still active. An Admin can help identify useful workflow and execution references, but cannot request the full archive through their operational role.

Preparation may take up to twenty-four hours. The Owner waits for readiness, downloads through the authenticated link, and checks the archive before deleting the workspace. Requesting export and deletion back to back risks losing access before the archive is ready. Deletion does not automatically wait for a pending export job.

The downloaded ZIP contains definitions, members, and available history. It excludes stored authorization secrets, so the archive alone does not let another workspace start sending mail through the old Google connection. Any legitimate recreated workflow needs separately authorized connections.

The agency should also distinguish content already absent under retention. A Team execution completed more than thirty days ago is not restored by requesting an export now. Upgrading just before closure cannot recover history already made unavailable. Export planning should happen while needed details are accessible.

After deletion confirmation, the subscription stops and access ends immediately. Working-system removal can take up to thirty days, followed by up to thirty-five days of backup rotation after removal. This period is not an opportunity for the client to restore the deleted workspace through the interface.

The agency may still have invoices retained as financial records for seven years. Those records do not substitute for the exported workflow content and do not preserve execution payloads for later download. Financial retention and operational preservation should be handled as separate tasks.

Finally, if the Owner will also delete their personal account, they must inspect every other workspace they own. Closing one client workspace does not transfer ownership elsewhere. Transfer or delete each remaining owned workspace before account deletion, and consider how revoking that person's connections will affect continuing colleagues.
