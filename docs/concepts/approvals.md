# Approvals

In Phase 1 every plan with at least one action waits for a person. This is not a setting you can
switch off: the contract's `approval` field accepts only `"required"`. An empty plan ends the run as
`completed_noop` and creates no approval.

## The life of an approval

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/diagrams/approval-execution-dark.svg">
  <img src="../assets/diagrams/approval-execution-light.svg" alt="Approval and execution lifecycle: Approving a plan creates its executions in the same transaction.">
</picture>

The run-end transaction writes the plan, its approval and the run's final state together. If a newer
plan for the same work item arrives while an older one is still pending, the older approval expires
with the reason `superseded`. The same happens when the newer run ends as `completed_noop`: the agent
saw newer input and found nothing to do. A newer run that fails leaves the older approval pending.
You never approve a plan that a later run already replaced.

A rejection ends this plan only. It is not fed back to the agent, so a later run may propose the
same plan again, within the cooldown and the daily cap.

## Approving exactly what you saw

A decision must carry the **plan hash**, a SHA-256 of the canonical plan. `nvrn approvals show`
prints it, and the control API returns it. The decision is one conditional update:

```text
UPDATE approvals SET state = 'approved', decider = ..., decided_at = ...
 WHERE id = :id AND state = 'pending' AND expires_at > :now
   AND :hash = (the stored plan's hash)
```

If no row changes, the service reads the approval again and tells you exactly why:
`already_decided`, `expired` with its cause (`timeout` or `superseded`), or `plan_hash_mismatch`. Two people pressing approve and
reject at the same moment get one winner and one clear refusal, never two decisions.

The same transaction that approves also inserts one `executions` row per action, so an approval and
its executions can never get out of step. It also fixes what will run: the parameters, the effect
class and the attempt limit are those of this moment. The executor code is the one deployed when the
action runs. An agent
that is configured but disabled keeps its declared classes. For an agent that is no longer configured
every action counts as `unsafe`. If you correct a wrong effect class later, abandon the actions approved under the old
one.

"All or nothing" is about the decision. Execution is per action, so an approved plan can end partly
done. `nvrn executions list` shows the state of each action.

The conclusion is the model's explanation. It is shown to you but is not covered by the hash.
Parameters and conclusions may contain text from untrusted input. The CLI escapes control and
invisible characters. The API returns them unchanged, so escape them in your own interface.

## Who decided

Every decision records who made it. On the CLI that is `cli.operator_identity` (your OS user name
by default, required where there is none, as in a container with an arbitrary UID). On the control API it is the name of the token in `api.tokens`, and only tokens with
the `approve` scope may decide. A `read` token gets `403 insufficient_scope`. The CLI name is what the
operator's machine says, not proof of who decided. Token scopes do not restrict the CLI.

## Deciding

```text
nvrn approvals list
nvrn approvals show 12
nvrn approvals approve 12 --plan-hash sha256:9f2c... --reason "looks right"
nvrn approvals reject 12 --plan-hash sha256:9f2c... --reason "wrong label"
```

Or over HTTP with an approve-scoped token:

```text
POST /api/v1/approvals/12/decision
Authorization: Bearer <token>
{"decision": "approve", "plan_hash": "sha256:9f2c...", "reason": "looks right"}
```

Approvals expire after `approvals.expiry_h` hours (default 72). A decision after that fails even if
the sweep job has not marked the row yet.
