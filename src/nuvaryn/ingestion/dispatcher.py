"""Dispatcher: turns received trigger events into work items and queued runs.

One transaction per event: self-authored drop first, then binding, then per agent the work key,
the guard, the work item version, coalescing, the daily cap and the cooldown. Webhook and schedule
events through the contracts' trigger bindings.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from nuvaryn import hooks
from nuvaryn.agents.ports import AgentContract, binds, contract_hash
from nuvaryn.ingestion.domain.dispatch import (
    AgentDecision,
    agent_decision,
    evaluate_guard,
    event_outcome,
    self_authored_reason,
    unbound_reason,
)
from nuvaryn.ingestion.domain.events import AgentOutcome as AgentOutcomeKind
from nuvaryn.ingestion.domain.events import GuardEvent
from nuvaryn.ingestion.domain.work_keys import (
    WorkKeyError,
    event_fields,
    manual_work_key,
    render_work_key,
)
from nuvaryn.orchestration.ports import (
    AgentOutcome,
    Clock,
    DispatchLedger,
    DispatchSession,
    NewRun,
    TriggerEventRow,
    WorkItemRules,
    WorkItemState,
    admit,
    budget_day,
    is_capped,
)
from nuvaryn.runtime.logging import bind_run
from nuvaryn.types import Micros, usd_to_nanos

if TYPE_CHECKING:
    from nuvaryn.settings.models import Settings

log = logging.getLogger(__name__)
# Event outcomes the `event_dropped` hook reports.
DROPPED_OUTCOMES = frozenset(
    {"dropped_self_authored", "dropped_unbound", "skipped_guard", "capped"}
)

type Guard = Callable[[GuardEvent], bool]


@dataclass(frozen=True, slots=True)
class DispatchPolicy:
    """The dispatch rules from settings."""

    rules: WorkItemRules = field(default_factory=WorkItemRules)
    self_event_drop: bool = True
    bot_identities: Mapping[str, Collection[str]] = field(default_factory=dict[str, list[str]])
    budget_timezone: str = "UTC"
    guard_warn_ms: int = 50

    @classmethod
    def from_settings(cls, settings: Settings) -> DispatchPolicy:
        d = settings.dispatch
        return cls(
            rules=work_item_rules(settings),
            self_event_drop=settings.ingestion.self_event_drop,
            bot_identities=settings.ingestion.bot_identities,
            budget_timezone=settings.budget.timezone,
            guard_warn_ms=d.guard_warn_ms,
        )


def work_item_rules(settings: Settings) -> WorkItemRules:
    d = settings.dispatch
    return WorkItemRules(
        cooldown_us=d.cooldown_s * 1_000_000 if d.cooldown_enabled else 0,
        daily_cap=d.daily_run_cap if d.cap_enabled else None,
        coalescing=d.coalescing,
    )


class Dispatcher:
    def __init__(
        self,
        ledger: DispatchLedger,
        contracts: Mapping[str, AgentContract],
        clock: Clock,
        actor: str,
        *,
        policy: DispatchPolicy | None = None,
        guards: Mapping[str, Guard | None] | None = None,
    ) -> None:
        self._ledger = ledger
        self._policy = policy or DispatchPolicy()
        self._guards = guards or {}
        self._contracts = contracts
        self._clock = clock
        self._actor = actor

    async def dispatch_pending(self, batch: int = 100) -> int:
        """Dispatch received events in id order until none is left. Returns how many.

        An event that fails is logged and stays `received` for the next pass, so it does not hold
        up the events behind it. A ledger that cannot be read at all raises."""
        done = after = 0
        while True:
            self._hook_events: list[hooks.HookEvent] = []
            events: Sequence[TriggerEventRow] = ()
            try:
                async with self._ledger.transaction() as session:
                    events = await session.next_received_events(1, after)
                    if not events:
                        return done
                    await self._dispatch(session, events[0])
            except Exception:
                if not events:
                    raise
                after = events[0].id
                log.exception("event %s not dispatched, next try on the next pass", after)
                continue
            for hook in self._hook_events:
                if isinstance(hook, hooks.RunDispatched):  # a hook failure logs run and trace ID
                    with bind_run(run_id=hook.run_id, trace_id=events[0].trace_id):
                        await hooks.fire(hook)
                else:
                    await hooks.fire(hook)
            done += 1
            if done >= batch:
                return done

    async def _dispatch(self, session: DispatchSession, event: TriggerEventRow) -> None:
        now = self._clock.now()
        # Fired on claim, not on receipt, so no hook runs in the webhook request path.
        self._hook_events.append(
            hooks.EventReceived(event.id, event.source, event.delivery_id, event.event_type)
        )
        bots = self._policy.bot_identities.get(f"{event.source}:{event.source_instance}", ())
        dropped = self_authored_reason(event.actor, bots, enabled=self._policy.self_event_drop)
        if dropped is not None:
            await self._set_outcome(session, event.id, "dropped_self_authored", dropped, now)
            return
        agents, reason = self._bound(event)
        if not agents:
            await self._set_outcome(session, event.id, "dropped_unbound", reason, now)
            return
        outcomes: dict[str, AgentOutcomeKind] = {
            agent: await self._dispatch_agent(session, event, self._contracts[agent])
            for agent in agents
        }
        state, summary = event_outcome(outcomes)
        await self._set_outcome(session, event.id, state, summary, now)

    async def _set_outcome(
        self, session: DispatchSession, event_id: int, state: str, reason: str, now: Micros
    ) -> None:
        await session.set_event_outcome(event_id, state, reason, now)
        if state in DROPPED_OUTCOMES:
            self._hook_events.append(hooks.EventDropped(event_id, state, reason))

    def _bound(self, event: TriggerEventRow) -> tuple[list[str], str]:
        """The agents the event binds, and why none when the list is empty."""
        if event.source == "manual":
            reason = unbound_reason(event.target_agent, self._contracts)
            if reason is not None or event.target_agent is None:
                return [], reason or ""
            return [event.target_agent], ""
        agents = [
            name
            for name, contract in sorted(self._contracts.items())
            if binds(contract, event.source, event.source_instance, event.event_type)
        ]
        return agents, f"no enabled agent binds {event.source} event {event.event_type!r}"

    async def _dispatch_agent(
        self, session: DispatchSession, event: TriggerEventRow, contract: AgentContract
    ) -> AgentOutcomeKind:
        payload = event.payload or {}
        try:
            if event.source == "manual":
                work_key = manual_work_key(contract.name, str(payload.get("key", "default")))
            else:
                fields = event_fields(event.source, event.source_instance, payload)
                work_key = render_work_key(contract.work_key, fields)
        except WorkKeyError:
            skipped = AgentDecision("skipped_guard", False, "work_key_unresolvable")
            return await self._skip(session, event, contract.work_key, contract.name, skipped)
        skipped = self._guard(contract.name, event)
        if skipped is not None:
            return await self._skip(session, event, work_key, contract.name, skipped)
        item = await session.upsert_work_item(contract.name, work_key)
        version = await session.bump_pending_version(item.id)
        state = WorkItemState(
            version,
            item.processed_version,
            item.last_run_started_at,
            item.runs_day,
            item.runs_today,
        )
        rules = self._policy.rules
        while True:
            now = self._clock.now()
            today = budget_day(now, self._policy.budget_timezone)
            active = await session.active_run(item.id)
            decision = agent_decision(
                active.state if active else None,
                capped=is_capped(state, today, rules),
                coalescing=rules.coalescing,
            )
            run_id = active.id if active and decision.joins_run else None
            admission = admit(state, today, now, rules)
            if decision.outcome == "dispatched" and admission is not None:
                run_id = await session.create_run(
                    NewRun(
                        work_item_id=item.id,
                        agent_name=contract.name,
                        contract_hash=contract_hash(contract),
                        contract_version=contract.version,
                        worst_case_nanos=usd_to_nanos(contract.limits.worst_case_usd),
                        max_attempts=contract.limits.max_attempts,
                        not_before=admission.not_before,
                        trace_id=event.trace_id,
                        actor=self._actor,
                        input_version=None if rules.coalescing else version,
                    )
                )
                if run_id is None:  # a concurrent creator won: re-evaluate as step 4
                    continue
                self._hook_events.append(
                    hooks.RunDispatched(run_id, contract.name, work_key, (event.id,))
                )
                await session.count_run(item.id, today, admission.item.runs_today)
            await session.record_agent_outcome(
                AgentOutcome(
                    event_id=event.id,
                    agent_name=contract.name,
                    work_key=work_key,
                    work_item_id=item.id,
                    item_version=version,
                    outcome=decision.outcome,
                    reason=decision.reason,
                    run_id=run_id,
                )
            )
            return decision.outcome

    async def _skip(
        self,
        session: DispatchSession,
        event: TriggerEventRow,
        work_key: str,
        agent: str,
        decision: AgentDecision,
    ) -> AgentOutcomeKind:
        """Record a skipped agent: its row only, no work item."""
        await session.record_agent_outcome(
            AgentOutcome(
                event_id=event.id,
                agent_name=agent,
                work_key=work_key,
                work_item_id=None,
                item_version=None,
                outcome=decision.outcome,
                reason=decision.reason,
                run_id=None,
            )
        )
        return decision.outcome

    def _guard(self, agent: str, event: TriggerEventRow) -> AgentDecision | None:
        guard = self._guards.get(agent)
        if guard is None:
            return None
        view = GuardEvent(
            source=event.source,
            source_instance=event.source_instance,
            event_type=event.event_type,
            actor=event.actor,
            event_time=event.event_time,
            payload=event.payload or {},
        )
        started = time.perf_counter()
        decision = evaluate_guard(guard, view)
        elapsed_ms = (time.perf_counter() - started) * 1000
        if elapsed_ms > self._policy.guard_warn_ms:
            log.warning(
                "guard of %s took %.0f ms, a guard is expected to be pure", agent, elapsed_ms
            )
        if decision is not None and decision.reason == "guard_error":
            log.warning("guard of %s raised on event %s", agent, event.id)
        return decision
