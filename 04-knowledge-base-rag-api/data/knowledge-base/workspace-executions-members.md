---
document_id: workspace-executions-members
title: "Workspaces, executions, and members"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - workspace
  - executions
  - members
supersedes: null
---

# Workspaces, executions, and members

A workspace groups the people and resources involved in an automation. Its subscription determines available features and capacities. Usage belongs to the workspace that admitted an execution, even when the same person owns several workspaces or uses the same external application account in more than one.

## Membership and invitations

An accepted user is a member for capacity purposes. The Owner is included in that count. The role named Member is only one kind of membership; Admins and the Owner also consume places. Free includes 3 places, Team includes 10, and Business includes 30. These totals are not additional places beside the Owner.

An invitation remains pending until accepted and expires after seven days. Sending it does not reserve a place. FlowDesk checks the member limit at acceptance. A workspace with one remaining place can send more than one invitation, but those invitations cannot all create membership unless capacity becomes available. Removing an outstanding invitation is different from removing an accepted member.

Owner and Admin can invite or remove Members. Only the Owner can assign or remove the Admin role. The workspace must keep exactly one Owner. Before deleting their personal account, an Owner must transfer ownership or delete each workspace they own. A departing Owner cannot leave a workspace ownerless.

## Saved workflow capacity

A saved workflow uses capacity whether it is a draft, enabled, disabled, or archived. Only deleting it releases the place. This lets a team keep paused definitions, but a full collection of archived workflows can still prevent saving additional workflows. The limits are 5 on Free, 50 on Team, and 200 on Business.

Workflow capacity and execution capacity are independent. A workspace with one saved workflow may have exhausted its monthly executions. A workspace with many saved definitions may have used very few executions. Deleting a workflow does not refund execution units already used, and deleting old execution history is not a way to free a saved-workflow place.

Each definition supports at most 50 action steps on every plan. This is a limit on the structure of a workflow, not an included number of executions. Splitting a single operation across two separately launched workflows creates separate executions and must be considered when estimating monthly usage.

## Execution admission

An execution is created when FlowDesk accepts a run. At that point one unit of monthly quota is reserved. A run waiting for an active slot has already been admitted and already consumes its unit. Success, failure, and cancellation after admission leave that unit counted. Rejection before creation does not consume one.

Requests can be rejected before admission because a plan lacks the feature, authentication fails, a request is too large, a rate limit is exceeded, a workflow is unavailable, or execution quota is exhausted. A response reporting one of those conditions is not evidence that an execution exists. For incoming webhooks, successful admission returns HTTP 202 with an execution identifier.

The completion of an execution does not release monthly quota. Concurrency slots, by contrast, become available as active runs finish. Both counters can change independently. Waiting for one run to finish can solve a concurrency shortage without changing monthly execution usage.

## Active work and waiting work

Free allows 1 active execution, Team 5, and Business 20. Admitted runs beyond that active capacity wait in the queue. The maximum queue wait is 15 minutes; a run that cannot obtain a slot within that period fails with `QUEUE_TIMEOUT`. The reserved execution unit remains used.

Once active execution begins, a separate 10-minute overall execution deadline applies. Queue waiting does not consume those 10 minutes. Action retries and waits caused by an external service occur within that active execution deadline. Increasing the number of steps does not extend the deadline.

Consider a Team workspace whose five active slots are occupied. A sixth accepted event can wait. If a slot becomes available in time, it begins executing with its own active deadline. If not, its queue timeout ends the admitted run. Submitting the same business operation again as a new run does not revive the expired queue entry; it creates another execution if admission is possible.

## Connections and continuity

Connections belong to the workspace and retain their creator association. Any member can create one, and workspace members can use it in workflows. Only the creator, an Admin, or the Owner can revoke it. Stored OAuth tokens are not shown to other members, but allowed actions through the connection are available in workspace workflows.

Removing a member revokes their connections and keys. Workflows created by that person remain and transfer to the Owner. Workflow ownership transfer is therefore not the same as external authorization transfer. Review transferred workflows before continuing operations. Select replacement connections explicitly; recreating a connection does not silently rewrite all workflow definitions.

A connection test without launching a workflow does not consume execution quota. A manual run intended to test a workflow is still an execution and does consume quota once accepted. These two forms of testing should not be confused when a workspace is near its monthly allowance.

## Working after a downgrade

If a downgrade leaves more members or saved workflows than the new plan permits, the workspace becomes read-only for ordinary changes and new runs. Members are not automatically removed, and definitions are not automatically deleted. The Owner can export, remove excess members, delete excess workflows, disable automations, and change billing to resolve the condition.

Both capacity excesses must be resolved. Reducing ten members to three is not enough if a Free workspace still contains twelve saved workflows. Conversely, deleting excess definitions is not enough if membership remains over the new limit. [Plan changes](plan-changes.md#over-limit-workspaces) explains the permitted recovery operations.

An exhausted execution quota alone does not make ordinary editing read-only. It blocks new runs. A workspace can therefore prepare changes for the next usage month without first buying another plan, provided its member and workflow capacities are valid.

## Operational handover

Before a colleague leaves, the Owner should inventory workflows and connections that person created. Check whether the workflows send mail as that person's Google account or write to a channel through an application they authorized. Create a replacement connection with the intended continuing account and update each affected definition. A workflow remaining visible after departure does not imply its former external credentials remain usable.

During a handover, share execution identifiers rather than payloads containing private customer data. Inspect a small run before relying on the replacement connection in a recurring automation. A newly connected Gmail trigger begins from its own enable point; reconnecting is not a supported method of importing historical messages.

For detailed role permissions, see [Roles and permissions](roles-permissions.md). For quota counting and UTC resets, see [Usage limits](usage-limits.md). For how long completed execution details remain available, see [Data retention](retention-regions.md#execution-history).

## Example: moving an automation between colleagues

A ten-person Team workspace has an Owner, an Admin, and eight Members. A pending invitation does not create an eleventh accepted user, but acceptance cannot succeed while all ten places are occupied. The Admin should first determine whether a departing colleague has been removed rather than assuming an invitation sent yesterday reserved capacity.

The departing colleague created three workflows and two connections. Their definitions will remain under the Owner after removal, so deleting the person will not free three saved-workflow places. It does revoke their created connections and keys. Inventory the definitions that reference those credentials before making the membership change.

If the team needs continuity, create the intended replacement connection, select it in the affected actions, and inspect a representative run. Do not merely rename a connection to match the old one. The reference in a definition needs to point to the new record explicitly.

A manual run used for handover reserves an execution unit. If the team wants only to check account authorization first, use a connection check without launching the workflow. These checks serve different purposes: authorization alone cannot validate every mapped field or destination permission.

Suppose five executions are active during the handover test. A sixth admitted run waits for a Team slot. It has already used a monthly unit while waiting. If no slot appears within fifteen minutes, its queue timeout does not return the unit or mean the authorization change itself was invalid.

After the colleague is removed, the pending invitee may accept if capacity is available and the invitation is still within seven days. The new user does not inherit the former user's external authorization. They can create their own legitimate connections under their accepted membership.

Keep workflow capacity separate throughout this process. Team allows fifty saved definitions, including paused and archived ones. Removing an accepted member can resolve member pressure while leaving definition pressure unchanged. A complete resource review therefore records people, definitions, connections, and executions in their own units, instead of reducing everything to one informal count of active automations.
