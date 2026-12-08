---
document_id: hubspot-integration
title: "HubSpot integration"
language: en
version: "1.0"
status: active
effective_from: 2026-09-01T00:00:00Z
effective_to: null
updated_at: 2026-09-01T10:00:00Z
authority: canonical
topics:
  - hubspot
  - integrations
  - contacts
supersedes: null
---

# HubSpot integration

HubSpot contact actions are available on Team and Business. Free does not include them. The supported operations are Find contact by email and Create or update contact. They do not manage deals or companies and do not establish background two-way synchronization.

## Contact matching

FlowDesk normalizes the incoming email for contact matching by trimming leading and trailing whitespace and converting the address to lowercase. It does not infer that two different addresses belong to the same person. Review the mapped email rather than assuming a contact name is enough to identify an update target.

After normalization, one matching contact is updated. If no contact matches, Create or update contact creates one. If multiple contacts match, the operation fails with `CONTACT_AMBIGUOUS` and does not write changes. FlowDesk does not choose the most recently updated contact or an arbitrary first result.

| Matching result | Create or update outcome |
|---|---|
| Zero contacts | Create a contact |
| Exactly one contact | Update that contact |
| More than one contact | CONTACT_AMBIGUOUS; no write |

Resolving duplicates in the external account is different from retrying the FlowDesk step. A fresh attempt against the same unresolved duplicate condition remains ambiguous. Inspect the matching records and correct the intended identity before manually rerunning.

## Updating fields

Empty incoming fields do not erase existing contact values. If a mapping produces an empty value, FlowDesk preserves the current external value rather than treating the empty input as a deletion instruction. Do not use the action as a documented method for clearing a property.

Review which fields come from the trigger and which are fixed in the action. A successful contact update confirms that action's result, not the correctness of every upstream business assumption. The integration does not supply a general CRM deduplication service or merge policy beyond the matching behavior described here.

Contact deletion is not supported. Neither are deals, companies, or continuous two-way synchronization. A workflow that updates a contact after an incoming event is a discrete action chain, not a promise that future changes in either application will be mirrored automatically.

## Connections and permissions

Any workspace member can create a HubSpot connection, and other workspace members can use it in definitions. Stored tokens are hidden from other users. The external account's permissions still constrain what the connection can do. A paid FlowDesk plan alone does not grant privileges inside HubSpot.

The creator, Owner, or Admin may revoke a connection. Removing its creator revokes it automatically. Definitions created by that user transfer to the Owner, but their external authorization does not. A new connection must be selected explicitly in affected actions.

A connection test that does not launch a workflow uses no execution unit. A manually launched contact-update test does use a unit after admission, even when matching produces an ambiguity failure. Use fictional or appropriately permitted contact data when validating mappings.

## Setup

1. Confirm the workspace is on Team or Business.
2. Create or select the HubSpot connection with the intended external access.
3. Add Find contact by email or Create or update contact to a workflow you can edit.
4. Map the email deliberately and review normalized matching behavior.
5. Map only the fields that should be written; remember that empty values preserve existing properties.
6. Run a small representative event and inspect the action result.
7. Resolve any duplicate matches before repeating the operation.

> Do not assume that a failed overall execution means no earlier action wrote data. A Gmail or Slack action may have succeeded before a later contact action failed.

If testing through an incoming webhook, retain a stable event ID while a delivery response is uncertain. Once a run was admitted, a replay can return its existing identifier without a second execution. Manually rerunning the workflow is a new operation, not the same replay.

## External limits and retries

HubSpot can impose its own rate and access limits. FlowDesk does not promise to bypass those limits. A temporary external 429 may delay a supported action attempt and can consume enough time to reach the execution deadline.

Supported temporary step failures receive at most two automatic retries after the initial attempt, within the ten-minute active deadline. The original queue wait is separate and may last up to fifteen minutes. An automatic retry does not add an execution unit; a manual rerun does if admitted.

An ambiguity error is a data-selection problem, not an instruction to keep trying with more concurrency. Review the actual error code. Increasing the FlowDesk plan changes capacities but does not select the correct contact among duplicate external records.

## Downgrading to Free

Moving Team or Business to Free removes HubSpot availability. Affected workflows are disabled. A manual launch does not bypass the restriction. The connection record remains stored, but the excluded capability cannot be used while the workspace is on Free.

If the team needs continued HubSpot automation, retain an eligible plan or modify the workflow to use supported capabilities. Simply deleting unrelated workflows to fit Free's five-definition limit does not restore HubSpot. Capacity compliance and feature availability are separate checks.

Already admitted work finishes when the plan changes. New launches use the current plan. If the target workspace is also over its member or saved-workflow limit, the Owner must resolve those excesses before ordinary work resumes even for definitions that do not use HubSpot.

## Troubleshooting matching

When an expected contact was not updated, compare the email sent by the trigger with the mapped email reaching the HubSpot step. Trimmed whitespace and case normalization are supported; changing the address to a different mailbox is not a supported identity match. Names alone do not replace the email lookup.

For `CONTACT_AMBIGUOUS`, inspect duplicate records and resolve them externally, then review the prior execution before a manual rerun. Earlier successful steps may repeat. For `CONNECTION_REVOKED`, replace the connection rather than editing contact fields. For `FEATURE_NOT_AVAILABLE`, check the current workspace plan.

## History and customer content

Execution inputs and outputs may contain email addresses and contact properties. All workspace roles can inspect available history. Do not map sensitive data into ordinary payloads on the assumption that a hidden connection token makes the rest of the run private.

The Owner's export includes available execution history but omits OAuth tokens. Exporting or deleting the FlowDesk workspace does not delete contacts already written to HubSpot. Retention of external contact records is distinct from FlowDesk's execution history and deletion timeline.

## Example: contact intake with duplicates

A Team workflow receives a new inquiry and maps an email into Create or update contact. An address with spaces at its ends and mixed case is trimmed and lowercased for matching. This normalization is specific; it does not mean FlowDesk merges unrelated aliases or infers identity from a similar name.

If one contact matches, the action updates it. If none matches, it creates one. If two match, `CONTACT_AMBIGUOUS` stops that operation without writing. The workflow does not choose the first record returned by HubSpot or the record that happened to be changed most recently.

The team resolves duplicates in the external account before repeating the operation. Repeatedly submitting the same unresolved data cannot tell FlowDesk which person was intended. Review the rest of the execution as well: a Slack notification earlier in the workflow may already have been sent.

A mapped empty property preserves the current contact value rather than clearing it. If the source has no phone number, this action is not a documented command to erase the stored phone field. Review nonempty mappings carefully before a write, especially when source fields may contain stale information.

The team later moves to Free. The HubSpot connection record can remain, but affected workflows are disabled because Free excludes the integration. Manually launching the definition does not bypass the restriction, and deleting other definitions to fit capacity does not make HubSpot available.

If the plan remains Team but the connection creator leaves, the failure is different: revocation requires a new authorized connection to be explicitly selected. Distinguish `CONNECTION_REVOKED` from `FEATURE_NOT_AVAILABLE` before changing subscriptions or modifying contact data.

For operational reporting, keep FlowDesk execution history separate from the contacts already written externally. A later history expiry or workspace deletion does not delete those contacts from HubSpot. Likewise, a retained invoice does not preserve the expired execution payload for export. The action result, current plan, connection status, and external data condition each answer a different part of the investigation.
