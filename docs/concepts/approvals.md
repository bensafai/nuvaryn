# Approvals

In Phase 1 every plan with at least one action waits for a person. This is not a setting you can
switch off: the contract's `approval` field accepts only `"required"`. An empty plan ends the run as
`completed_noop` and creates no approval.

## The life of an approval

```text
            run ends with a plan
                    |
                    v
                 pending ----------------------> expired (superseded by a newer plan,
                 /     \                                  or past expires_at)
                v       v
           approved   rejected
               |
               v
   one execution per action, in order
```

The run-end transaction writes the plan, its approval and the run's final state together. If a newer
plan for the same work item arrives while an older one is still pending, the older approval expires
with the reason `superseded`. You never approve a plan that a later run already replaced.

## Approving exactly what you saw

A decision must carry the **plan hash**, a SHA-256 of the canonical plan. `nvrn approvals show`
prints it, and the control API returns it. The decision is one conditional update:

```text
UPDATE approvals SET state = 'approved', decided_by = ..., decided_at = ...
 WHERE id = :id AND state = 'pending' AND expires_at > :now
   AND :hash = (the stored plan's hash)
```

If no row changes, the service reads the approval again and tells you exactly why: `conflict`
(someone already decided), `expired`, or `plan_hash_mismatch`. Two people pressing approve and
reject at the same moment get one winner and one clear refusal, never two decisions.

The same transaction that approves also inserts one `executions` row per action, so an approval and
its executions can never get out of step.

## Who decided

Every decision records who made it. On the CLI that is `cli.operator_identity` (your OS user name
by default, required where there is none, as in a container with an arbitrary UID). On the control API it is the name of the token in `api.tokens`, and only tokens with
the `approve` scope may decide. A `read` token gets `403 insufficient_scope`.

## Deciding

```text
nvrn approvals list
nvrn approvals show 12
nvrn approvals approve 12 --plan-hash 9f2c... --reason "looks right"
nvrn approvals reject 12 --plan-hash 9f2c... --reason "wrong label"
```

Or over HTTP with an approve-scoped token:

```text
POST /api/v1/approvals/12/decision
Authorization: Bearer <token>
{"decision": "approve", "plan_hash": "9f2c...", "reason": "looks right"}
```

Approvals expire after `approvals.expiry_h` hours (default 72). A decision after that fails even if
the sweep job has not marked the row yet.
