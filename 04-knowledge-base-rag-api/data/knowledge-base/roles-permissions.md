---
document_id: roles-permissions
title: "Roles and permissions"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - roles
  - permissions
  - membership
supersedes: null
---

# Roles and permissions

FlowDesk separates workspace membership from role permissions. Every accepted user counts toward the plan's member capacity, including the Owner and Admins. The Member role is one role within that total; the word “member” in a capacity table does not mean only users carrying that role label.

## Permissions

| Operation | Owner | Admin | Member |
|---|---|---|---|
| View workspace workflows and execution history | Yes | Yes | Yes |
| Create workflows | Yes | Yes | Yes |
| Edit or delete another person's workflows | Yes | Yes | No |
| Edit, run, or delete own workflows | Yes | Yes | Yes |
| Invite or remove Members | Yes | Yes | No |
| Assign or remove Admin role | Yes | No | No |
| Change subscription or request refund | Yes | No | No |
| Request full workspace export | Yes | No | No |
| Create and revoke API keys | Yes | Yes | No |
| Delete workspace or transfer ownership | Yes | No | No |

Permissions remain subject to the workspace plan and state. An Admin on Free cannot use public API features excluded from Free. A Member who owns a workflow cannot manually launch it to bypass an unavailable HubSpot action. Likewise, role permission to create a workflow does not override saved-workflow capacity.

## One Owner

A workspace has exactly one Owner. To transfer ownership, the current Owner reauthenticates and selects an existing accepted member. Pending invitees are not eligible until they have joined. After the transfer, the former Owner becomes Admin and the recipient becomes the only Owner.

Ownership transfer changes FlowDesk permissions. It does not transfer the authorization of an external Google, Slack, or HubSpot account. Connections retain their creator association. Plan an operational handover separately if the former Owner will leave the workspace and their connections must be replaced.

An Owner cannot delete their personal account while leaving owned workspaces without an Owner. Transfer or delete each owned workspace first. An Admin cannot solve this requirement by assigning themselves ownership, changing billing, or deleting the workspace on the Owner's behalf.

## Inviting colleagues

Owner and Admin can invite users into the Member role. An invitation expires after seven days. Sending it reserves no member place, and acceptance checks the current limit. A user needs an available place when they accept, even if there was a place when the invitation was sent.

The plan ceilings are three accepted members on Free, ten on Team, and thirty on Business. The Owner is already one of them. A Free Owner can therefore have at most two other accepted users. Purchasing an annual cycle instead of monthly does not add places, and individual extra places are not sold.

Only the Owner can assign or remove the Admin role. An Admin may manage Members but cannot use that power to remove another Admin's elevated role. For a change involving an Admin, involve the Owner rather than repeatedly attempting the Member-removal operation.

## Workflow ownership

A Member can create and manage their own definitions, including editing, running, and deleting them. Owner and Admin can manage definitions created by other people. All three roles can view workspace workflows and accessible execution history, so private payloads should not be stored with an assumption that only the workflow creator can read them.

When a participant is removed, their workflows remain and transfer to the Owner. They still count toward saved capacity. This protects definitions from disappearing automatically, but it does not guarantee every workflow continues: its connection may have been revoked as part of the same departure.

A manual rerun is subject to role rights and execution admission rules. It uses another execution unit if admitted. Having rights to inspect a failed run does not turn the rerun into an automatic step retry, and neither action permits bypassing a plan restriction.

## Connections

Any member can create an external connection. Workspace members can use that connection in their workflows, while stored credentials remain hidden. The connection creator, Owner, and Admin can revoke it. A Member cannot revoke another person's connection solely because their workflow uses it.

Shared use has operational consequences. For example, a Gmail action using a colleague's connection operates through that connected Google account. Before sharing a connection broadly inside a workspace, consider what the supported actions can do and what execution content will become visible to colleagues.

Revoking a connection stops future authorized use of that record. It does not erase emails or messages already delivered to external systems. To continue an affected workflow, create a replacement connection with the intended account and explicitly select it. A new connection does not automatically take over the old record's references.

## API keys

Only Owner and Admin can create or revoke public API keys. A key is tied to its workspace and creator and is limited by the creator's current role. Keys do not grant billing, invitation, full export, or workspace-deletion access. Public API actions are limited to reading workflows and executions and launching enabled workflows within available permissions.

All keys in a workspace share its API request counter. Creating a second key does not double request capacity. Moving to Free makes stored keys unusable immediately, without automatically deleting them. Removing the creator revokes keys they created; it is a different event from a plan downgrade.

An API key is not a webhook secret. Webhook endpoints require their own workflow secret in `X-FlowDesk-Webhook-Secret`. Giving an external sender an API key where a webhook secret is expected neither provides valid authentication nor reduces the risk of that API credential being exposed.

## Removal and handover

Before removing a user, identify their workflows, connections, and keys. If continuity is needed, arrange replacement connections and update workflows before revocation. Ask the Owner to handle elevated-role changes and any billing responsibility. Inspect a small representative execution after the handover rather than assuming visible definitions imply working credentials.

Removing a user is not a data-export action. Only the Owner can request the complete workspace archive. Execution history follows the plan's retention period regardless of who created the run. Changing the workflow owner does not extend that period.

## Over-limit recovery

A downgrade that leaves too many accepted users or saved workflows makes ordinary modifications and new runs read-only. The Owner can export, remove excess members, delete excess definitions, disable automations, and change billing. These are recovery exceptions, rather than general elevation for Admins or Members.

Monthly execution exhaustion alone does not remove ordinary edit rights. Check the actual state and code before assuming that every disabled action is a role problem. [Plan changes](plan-changes.md#over-limit-workspaces) and [Usage limits](usage-limits.md#monthly-execution-quota) explain the distinct conditions.

## Example: an Admin coordinating a handover

An Admin can help a team remove a departing Member, maintain another person's workflow, and create replacement API keys within available plan rights. That operational responsibility does not include changing the subscription, requesting a refund, obtaining the full workspace export, or making themselves Owner.

If the departing person is an Admin, the Owner must handle removal of the elevated role. The permission to remove Members does not grant an Admin the right to change another Admin's status. If ownership itself must change, the current Owner reauthenticates and selects an accepted member.

During a handover, review external connections separately from workflow ownership. A definition can transfer to the Owner when its creator leaves, while its selected Gmail connection is revoked because the same departing person created that record. The definition's continued presence is not a guarantee of continued authorization.

The Admin can create the intended replacement connection and choose it in definitions they are allowed to maintain. They should inspect a small run and verify the connected external account. A shared connection may legitimately act as a different account from the person who last edited the workflow.

Members can view available execution inputs and outputs even when they do not own the definition. The handover should not rely on a private payload visible only to the original creator. Sensitive field mappings require review before enabling work for a shared workspace.

If the team has downgraded and become over-limit, the Owner's recovery rights remain important. Admin operational permissions should not be assumed to expand into Owner-only recovery and export actions. Identify the actual workspace state instead of interpreting every blocked edit as a lost role assignment.

After the handover, record which connections and keys replaced the departed user's credentials. Do not record the raw secrets in a shared note. Nonsecret identifiers, intended external account names, and affected workflow names are enough to explain the operational relationship without turning the handover document into another credential store.
