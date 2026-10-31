"""Private long-casting transaction primitives for audited server executors.

Call under the campaign lock, in the same transaction as the authoritative
action/time debit. This module does NOT authorize a spell, a ritual, a user,
or a target, and no player/AI start endpoint is enabled by it. Callers must
validate those before begin/credit/finish (including before receipt replay).

Credits represent completed six-second casting intervals issued by the game
action coordinator, never elapsed wall time, client seconds or extra actions.
The final executor must revalidate live targets/components/slot and atomically
pay and resolve. In particular, consumed-material timing remains spell-specific.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from schemas.long_casting import LongCastingRecord
from services.combat_command_service import combat_command_fingerprint
from services.concentration_identity_service import INSTANCE_KEY, record_concentration_transition
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.spell_casting_time_service import casting_definition
from services.spell_component_service import field
from services.spell_identity_service import identity_for_id

ACTIVE = {'casting', 'ready'}
PREFIX = '长时施法: '
TERMINAL_DETAIL_LIMIT = 16


def _ledger(session):
    return read_gameplay_state(session).adjudication.long_castings


def _save(session, record):
    state = read_gameplay_state(session)
    # Retention follows terminal writes, not original start order: a long-running
    # cast must not evict its own fresh receipt behind newer completed attempts.
    state.adjudication.long_castings.pop(record.id, None)
    state.adjudication.long_castings[record.id] = record
    detailed = [row for row in state.adjudication.long_castings.values()
                if row.phase not in ACTIVE and row.archived_rounds is None]
    for old in detailed[:-TERMINAL_DETAIL_LIMIT]:
        # Keep the request identity/fingerprint forever, but not hundreds of
        # interval IDs, private targets and a full effect receipt for every cast.
        old.archived_rounds = old.credited_rounds
        old.action_credits = {}
        old.target_ids = []
        old.schedule = None
        old.execution = None
        old.counter_window = None
        if old.phase == 'completed':
            old.receipt, old.receipt_evicted = None, True
    write_gameplay_state(session, state)


def _get(session, caster, casting_id):
    record = _ledger(session).get(casting_id)
    if record is None or record.caster_id != str(field(caster, 'id')):
        raise HTTPException(409, '找不到该角色的这次长时间施法，请刷新后检查。')
    return record


def _concentrating(caster, record):
    identity = (field(caster, 'class_resources', {}) or {}).get(INSTANCE_KEY) or {}
    return (field(caster, 'concentration') == record.concentration_name
            and identity.get('id') == record.concentration_instance_id)


def _clear_hold(caster, record):
    if _concentrating(caster, record):
        if isinstance(caster, dict):
            caster['concentration'] = None
        else:
            caster.concentration = None
        record_concentration_transition(caster, None)


async def begin_long_casting(db, session, caster, spell, *, request_id, spell_level, target_ids=(), ritual=False):
    """Start only the casting hold; no action credit, slot, material or effect.

    The request ID is a durable tombstone after interruption/completion: replay
    returns the existing record, and never restarts it or replaces concentration.
    """
    if type(request_id) is not str or not 1 <= len(request_id) <= 100:
        raise HTTPException(400, '长时间施法需要有效的请求编号。')
    definition = casting_definition(spell)
    if (not definition or definition['kind'] != 'long' or ritual is not False
            or type(spell_level) is not int or not definition['level'] <= spell_level <= 9
            or definition['level'] == 0 and spell_level != 0):
        raise HTTPException(409, '该施法时长、环级或仪式方式尚未通过此执行路径的核验。')
    targets = list(target_ids)
    if any(type(target) is not str or not 1 <= len(target) <= 100 for target in targets) or len(targets) > 100:
        raise HTTPException(400, '施法目标编号无效。')
    caster_id = str(field(caster, 'id'))
    fingerprint = combat_command_fingerprint({'caster_id': caster_id, 'spell_id': definition['spell_id'],
        'spell_level': spell_level, 'target_ids': targets, 'ritual': False})
    old = _ledger(session).get(request_id)
    if old:
        if old.fingerprint != fingerprint:
            raise HTTPException(409, '同一施法请求编号不能用于另一项施法。')
        return reconcile_long_casting(session, caster, request_id)
    for record in _ledger(session).values():
        if record.caster_id == caster_id and record.phase in ACTIVE:
            if reconcile_long_casting(session, caster, record.id).phase in ACTIVE:
                raise HTTPException(409, '请先结束当前正在进行的施法，再开始新的施法。')
    from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
    try:
        validate_can_take_action(caster)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    name = identity_for_id(definition['spell_id'])['canonical_name']
    # A fresh opaque suffix prevents a delayed old cleanup from interrupting a
    # later attempt at the same spell. It contains no target or inventory data.
    hold = f'{PREFIX}{name} ({uuid4().hex})'
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    await set_concentration_with_cleanup(db, session, caster, hold)
    concentration_id = (field(caster, 'class_resources', {}) or {})[INSTANCE_KEY]['id']
    record = LongCastingRecord(id=request_id, caster_id=caster_id, fingerprint=fingerprint,
        spell_id=definition['spell_id'], spell_name=name, spell_level=spell_level, target_ids=targets,
        required_rounds=definition['rounds'], concentration_name=hold, concentration_instance_id=concentration_id)
    _save(session, record)
    return record.model_copy(deep=True)


def interrupt_long_casting(session, caster_id, *, concentration_name, reason='concentration_ended'):
    """Linked cleanup: match the exact hold, never a later same-name attempt."""
    if concentration_name is not None and not concentration_name.startswith(PREFIX):
        return []
    # Unscoped cleanup means all of this caster's concentration effects. Avoid
    # upgrading/validating unrelated legacy state when there is no casting ledger.
    raw = ((session.game_state or {}).get('gameplay') or {}).get('adjudication') or {}
    if not raw.get('long_castings'):
        return []
    changed = []
    for record in _ledger(session).values():
        if (record.caster_id == str(caster_id) and record.phase in ACTIVE
                and (concentration_name is None or record.concentration_name == concentration_name)):
            record.phase = 'interrupted'
            record.interruption_reason = reason
            _save(session, record)
            changed.append(record.id)
    return changed


def reconcile_long_casting(session, caster, casting_id):
    """Persist a loss even for legacy callers that cleared only concentration."""
    record = _get(session, caster, casting_id)
    if record.phase in ACTIVE and not _concentrating(caster, record):
        interrupt_long_casting(session, record.caster_id, concentration_name=record.concentration_name)
        record = _get(session, caster, casting_id)
    return record


def cancel_long_casting(session, caster, casting_id, *, reason='cancelled'):
    record = _get(session, caster, casting_id)
    if record.phase in ACTIVE:
        interrupt_long_casting(session, record.caster_id, concentration_name=record.concentration_name, reason=reason)
        _clear_hold(caster, record)
    return _get(session, caster, casting_id)


def credit_long_casting_action(session, caster, casting_id, *, interval_id):
    """Record one already-paid casting interval; replay never grants another.

    The coordinator must use the SAME interval ID for additional actions in one
    turn and reconcile missed turns before calling this. It must persist action
    cost, game-time movement and this credit together. This is not an HTTP API.
    """
    if type(interval_id) is not str or not 1 <= len(interval_id) <= 200:
        raise HTTPException(400, '缺少有效的游戏施法时段编号。')
    record = reconcile_long_casting(session, caster, casting_id)
    if record.phase not in ACTIVE or interval_id in record.action_credits:
        return record
    if record.phase == 'ready':
        raise HTTPException(409, '施法时间已满足，请完成本次法术的最终结算。')
    from services.combat_action_rules_service import action_blocking_reasons
    if action_blocking_reasons(caster):
        return cancel_long_casting(session, caster, casting_id, reason='cannot_continue')
    record.action_credits[interval_id] = len(record.action_credits) + 1
    if len(record.action_credits) == record.required_rounds:
        record.phase = 'ready'
    _save(session, record)
    return record.model_copy(deep=True)


async def finish_long_casting(db, session, caster, casting_id, *, resolve):
    """Atomic executor boundary, with a durable receipt and no second payment.

    `resolve` is a trusted server executor, not a model/tool/client callback. It
    must validate live legal targets and costs BEFORE paying, then apply effects.
    Saved execution metadata selects its server adapter; callbacks cannot replace
    a registered spell with a different effect. A savepoint
    rolls back executor failure; the outer command owns commit and authorization.
    """
    record = reconcile_long_casting(session, caster, casting_id)
    if record.phase == 'completed':
        if record.receipt_evicted:
            raise HTTPException(409, '这次施法已经结算，详细回执已过期；请刷新当前状态，不会重复施法或扣费。')
        return deepcopy(record.receipt)
    if record.phase != 'ready':
        raise HTTPException(409, '本次施法尚未完成或已经中断；未支付法术费用。')
    if record.counter_window is not None:
        raise HTTPException(409, '请先完成反制选择；尚未结算原法术效果。')
    from services.combat_action_rules_service import action_blocking_reasons
    if action_blocking_reasons(caster):
        cancel_long_casting(session, caster, casting_id, reason='cannot_continue')
        raise HTTPException(409, '角色已无法继续这次施法；未支付法术费用。')
    from services.database_savepoint_service import transactional_savepoint
    from services.long_spell_execution_service import LongSpellRuleError, resolve_long_spell
    if record.execution is not None:
        resolve = resolve_long_spell
    try:
        async with transactional_savepoint(db):
            # Retire the casting hold before the executor starts a resulting spell's
            # concentration. Its linked cleanup must not interrupt this completion.
            record.phase, record.receipt = 'completed', {}
            _save(session, record)
            receipt = await resolve(db, session, caster, record.model_copy(deep=True))
            if not isinstance(receipt, dict):
                raise ValueError('A long-casting executor must return a receipt object')
            _clear_hold(caster, record)
            record.receipt = deepcopy(receipt)
            _save(session, record)
    except LongSpellRuleError as exc:
        # The savepoint removes partial effect/payment, preserving already-paid
        # time. Mechanical invalidation terminates the spell; DB faults propagate.
        await db.refresh(session)
        await db.refresh(caster)
        cancel_long_casting(session, caster, casting_id, reason='spell_state_changed')
        return {'status': 'interrupted', 'reason': str(exc)}
    return deepcopy(receipt)
