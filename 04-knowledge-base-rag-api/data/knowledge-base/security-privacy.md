---
document_id: security-privacy
title: "Security and privacy"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - security
  - privacy
  - access
supersedes: null
---

# Security and privacy

FlowDesk uses workspace boundaries, role checks, protected stored credentials, and bounded retention to organize access to automation data. When planning a workflow, consider both the permissions needed to perform an action and the people who will be able to read its execution inputs and outputs.

## Workspace access

A workspace is the boundary for members, workflows, connections, subscription, and usage. A person participating in two workspaces does not merge their permissions or content. Choose the correct workspace before authorizing a connection, reviewing history, exporting, or changing a subscription.

Owner, Admin, and Member can view workspace workflows and available execution history. The creator of a workflow does not have exclusive visibility into its payloads. If an email body or contact property should not be visible to colleagues in that workspace, do not map it into ordinary execution content on the assumption that workflow ownership makes it private.

Role rights also differ for administrative actions. Only the Owner changes billing, requests refunds, exports the whole workspace, deletes it, or transfers ownership. Admins manage operational resources and Members within their documented rights. [Roles and permissions](roles-permissions.md#permissions) lists the full matrix.

## Transmission and storage

FlowDesk uses TLS for data in transit and encryption for stored data. These protections do not replace workspace access control or safe handling by people who can legitimately view data. Downloaded archives and copies pasted into another tool become additional copies that the team must protect appropriately.

Stored API credentials, OAuth tokens, and webhook secrets are not exposed to other members through the connection interface. However, ordinary payload fields are not automatically treated as secret storage. Pasting a key into an email body, mapped JSON field, or support note can expose it through execution history or an external destination.

A workflow can intentionally send data to Gmail, Slack, or HubSpot. The external destination's users and policies then affect that delivered copy. Revoking a FlowDesk connection does not retract a message already sent or erase a contact already updated.

## Connections

Any member can create a connection, and workspace members can use it in workflows. This enables collaboration but also means that authorizing an external account grants operational capability within the workspace. Review what the connected account can do and who can construct workflows using it.

The creator, Owner, or Admin can revoke a connection. Removing its creator revokes it automatically. Workflow definitions transfer to the Owner, while external authorization does not. Choose replacement connections explicitly when continuing operations after a departure.

Hidden token display is not equivalent to a private connection available only to its creator. A colleague may be able to perform the integration's supported actions without reading the raw token. Decide whether that operational sharing is appropriate before connecting a sensitive external account.

## API keys and webhook secrets

Public API keys use Bearer authentication and are available only on Team and Business. Only Owner and Admin create or revoke them. Keys retain creator and workspace association, and their effective permissions remain limited by the creator's current role. They do not grant workspace export, billing, invitations, or deletion operations.

Incoming webhook authentication uses a workflow-specific secret in `X-FlowDesk-Webhook-Secret`. An API key is not a substitute. Optional event IDs identify repeated business events but are not credentials. A sender still needs the correct secret even when replaying an already accepted event.

Keep secrets in the sender's appropriate secret configuration. Do not include real credentials in screenshots or code examples. If a credential has been exposed, revoke the affected record and update authorized callers instead of relying on deleting a visible screenshot to undo the exposure.

## Departure and role changes

Plan a handover before removing a user whose connections or keys support active work. Removing access also revokes their created credentials, while their definitions remain. A visible workflow can therefore be present but unusable after the handover.

Ownership transfer requires the current Owner to reauthenticate and choose an existing accepted user. The previous Owner becomes Admin. This operation changes workspace authority, not external account ownership. If the former Owner will later leave, replace their connections before relying on uninterrupted automation.

Account deletion revokes the person's access across all workspaces. It is broader than leaving one workspace. An Owner must transfer or delete every owned workspace first, so that no workspace is left without an Owner.

## Retention and deletion

Execution history lasts seven days on Free, thirty on Team, and ninety on Business, measured from completion. Business administrative audit events have a separate 180-day period. A longer audit period does not mean execution payloads remain available for the same duration.

Downgrading shortens execution-history availability immediately. Out-of-window records are removed from working systems within twenty-four hours, and upgrading later does not restore history already made unavailable. Export contains only history still accessible and excludes stored credentials.

Deleting a workspace removes access immediately. Content is removed from working systems within thirty days, followed by backup rotation taking up to thirty-five additional days. Invoices and payment records are retained separately for seven years. These records do not preserve deleted workflow payloads for user restoration.

## Export handling

Only the Owner can request the full workspace ZIP. Preparation can take up to twenty-four hours, and a ready archive requires authentication and expires after twenty-four hours. Deletion invalidates its links immediately, so finish downloading before deleting the workspace.

The archive includes definitions, member information, and available execution history. Stored API keys, OAuth tokens, and webhook secrets are omitted. Ordinary mapped content can still be sensitive: omitting credentials does not turn customer mail or contact records into public information.

Use an access-controlled location for the downloaded archive. If the purpose is to hand operations to another team, remember that the export does not transfer external authorization. The receiving team needs its own legitimate connections and must choose them explicitly in any recreated workflows.

## Region and administrative records

The documented data region is EU (Frankfurt), and selecting another region is not available. This product setting should not be interpreted as a published list of every external provider or every destination to which a user may send information through an integration.

Business includes 180 days of administrative audit history. That is a record of administrative events, separate from execution inputs and outputs. Consult [Data retention and regions](retention-regions.md) for the distinct record classes, deletion clocks, and invoice-retention exception.

When collecting diagnostic information, prefer nonsecret workspace, workflow, and execution identifiers together with exact error codes. Share a payload only when necessary and with people authorized to see it. Operational troubleshooting should not create a wider copy of sensitive data than the automation itself requires.

## Example: reviewing an automation before sharing access

A team wants a shared workflow to read inquiry emails, notify Slack, and update contacts. Before adding a colleague, review not only the stored tokens but also the email subjects, message text, and contact fields that execution history can expose. All accepted roles can view available history in the workspace.

The Gmail and HubSpot connections hide raw OAuth tokens, yet other workspace members can use those connections in definitions. Decide whether that operational sharing is appropriate for the connected accounts. A connection should not be described as private to its creator merely because the token itself is hidden.

The new colleague receives the Member role. They can manage their own workflows but cannot request the full workspace export, change billing, or create API keys. Giving them a connection does not change those role boundaries. Conversely, their ability to view execution payloads should be considered even if they never create a workflow.

If the team places an API credential into an ordinary mapped payload, it may appear in history or at an external destination. Encryption at rest does not make that field invisible to authorized workspace viewers. Use appropriate secret handling rather than relying on a field's name to make it confidential.

When someone leaves, inventory the connections and keys they created. Removing them revokes those credentials while preserving their definitions under the Owner. Replace required external authorization explicitly. A data export does not carry those tokens into a new workspace and cannot perform the authorization handover automatically.

For preservation, export only while needed history remains available, and protect the downloaded archive. It may contain personal information even though stored secrets are omitted. Delete or retain your own copies according to the team's responsibilities; FlowDesk's prepared-link expiry does not erase a ZIP already downloaded elsewhere.

When discussing region and storage protection with a customer, use the documented EU (Frankfurt) region, TLS, and encrypted storage statements. Do not turn them into an unlisted certification, uptime promise, or guarantee that an intentional integration can never send content outside the workspace.
