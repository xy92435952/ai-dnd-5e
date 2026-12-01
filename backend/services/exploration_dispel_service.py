"""Target-local Dispel Magic in a positioned exploration scene."""

from copy import deepcopy
from dataclasses import dataclass, replace
from functools import partial

from fastapi import HTTPException

from models import GameLog
from schemas.narrative_cantrip import ExplorationDispelSlot, ExplorationDispelTarget
from schemas.physical_damage import TouchPosition
from services.banishment_continuation_service import scope
from services.banishment_world_service import present_in_scene
from services.cantrip_source_service import bind_spell, spell_derived
from services.character_roster import CharacterRoster
from services.combat_action_rules_service import action_blocking_reasons
from services.combat_spell_resolution_service import build_spell_resolution_context
from services.dispel_magic_service import apply_dispel_magic, dispel_path_blocked
from services.exploration_disguise_service import visible_subject_point, world_appearance_actor, SLOT_KEYS
from services.exploration_interval_service import advance_exploration_interval
from services.exploration_narrative_cantrip_service import assert_ready, positioned_scene, result
from services.exploration_positioned_spell_service import PositionedCast, cast_positioned_spell
from services.exploration_sleep_service import slot_access
from services.exploration_world_npc_service import WorldSceneNpc, save_affected_world_npcs, world_npc_bindings
from services.gameplay_domain import read_gameplay_state
from services.spell_material_service import plan_session_spell_material
from services.spell_service import spell_service


SPELL_NAME = '消除魔法'


@dataclass(frozen=True)
class DispelTarget:
    subject: object
    point: TouchPosition
    binding: WorldSceneNpc | None = None


def receipt_key(request):
    return f'exploration-dispel:{request.request_id}'


def _in_range(scene, origin, point):
    return (point is not None and point.x < scene.width and point.y < scene.height
        and max(5 * abs(origin.x - point.x), 5 * abs(origin.y - point.y), abs(origin.z - point.z)) <= 120
        and not dispel_path_blocked(scene.grid_data, origin.model_dump(), point.model_dump()))


async def _targets(db, session, caster):
    state = read_gameplay_state(session)
    scene, origin = positioned_scene(session, caster, state)
    found = {}
    party = await CharacterRoster(db, session).party()
    party_ids = {str(member.id) for member in party}
    for member in party:
        key = str(member.id)
        point = scene.positions.get(key)
        if str(member.session_id) == str(session.id) and present_in_scene(member, session) and _in_range(scene, origin, point):
            found[key] = DispelTarget(member, point)
    bindings = world_npc_bindings(session)
    for key, entity in state.world.entities.items():
        if entity.kind != 'npc' or key in party_ids:
            continue
        # The board has known party positions. NPCs require a trustworthy, perceivable location.
        actor = world_appearance_actor(session, scene, entity, bindings)
        point = visible_subject_point(session, state, caster, scene, origin, entity, world_actor=actor)
        if _in_range(scene, origin, point):
            rows = bindings.get(key, ())
            found[key] = DispelTarget(entity, point, rows[0] if rows else None)
    return origin, found


async def _target(db, session, caster, identity):
    origin, targets = await _targets(db, session, caster)
    target = targets.get(identity)
    if target is None:
        raise HTTPException(400, '所选生物没有可信的同位面站位、超出120尺，或被完全掩护。')
    return origin, target


async def project_dispel(db, session, caster, view):
    slots = caster.spell_slots or {}
    available = [ExplorationDispelSlot(level=level, remaining=slots[key])
        for level, key in enumerate(SLOT_KEYS, 1) if level >= 3 and slots.get(key, 0) > 0
        and slot_access(caster, level, SPELL_NAME)[0]]
    if not available:
        return
    try:
        _, targets = await _targets(db, session, caster)
        view.dispel_slots = available
        view.dispel_targets = [ExplorationDispelTarget(id=key, name=row.subject.name) for key, row in targets.items()]
        assert_ready(session, caster)
    except HTTPException as exc:
        view.disabled_reason = exc.detail


async def _prepare(db, session, caster, request):
    assert_ready(session, caster)
    if not slot_access(caster, request.spell_level, SPELL_NAME)[0]:
        raise HTTPException(400, '尚未学习或准备消除魔法。')
    spell = bind_spell(caster, spell_service.get(SPELL_NAME), spell_name=SPELL_NAME)
    origin, target = await _target(db, session, caster, request.target_id)
    slots, error = spell_service.consume_slot(dict(caster.spell_slots or {}), request.spell_level)
    if error:
        raise HTTPException(400, error)
    material = await plan_session_spell_material(db, session, caster, spell, target_ids=[request.target_id])
    modifier = build_spell_resolution_context(spell_derived(caster, spell))['spell_mod']
    return PositionedCast(origin, target.point, material, {'spell_modifier': modifier},
        partial(setattr, caster, 'spell_slots', slots))


def _write_bound_npc(session, selection, actor):
    binding = selection.binding
    if binding is None:
        return
    identity = str(actor['id'])
    if binding.offboard:
        save_affected_world_npcs(session, {identity: (selection.subject.id, replace(binding, actor=actor))}, {identity})
        return
    game = session.game_state or {}
    session.game_state = {**game, 'enemies': [
        actor if str(row.get('id')) == identity else row for row in game.get('enemies') or ()
    ]}


async def finish_dispel(db, session, caster, request, saved, outcome):
    from services import dnd_rules
    from services.exploration_appearance_observer_service import observe_active_disguises

    timing = await advance_exploration_interval(db, session, receipt_key(request), casting=True,
        defer_disguise_observation=True)
    elapsed = timing['elapsed_rounds'] * 6
    status = 'countered' if outcome == 'countered' else 'interrupted'
    narration = '消除魔法被反制。' if status == 'countered' else '施法条件已变化，未进行驱散。'
    outcomes = []
    if (outcome == 'resolved' and elapsed and not timing['interrupted'] and not session.combat_active
            and not action_blocking_reasons(caster) and scope(session) == saved['anchor']):
        try:
            origin, selection = await _target(db, session, caster, request.target_id)
        except HTTPException as exc:
            if exc.status_code not in {400, 409}:
                raise
        else:
            if (origin.model_dump(), selection.point.model_dump()) == (saved['origin'], saved['actual_center']):
                subject = selection.subject
                actor = deepcopy(selection.binding.actor) if selection.binding else subject
                # A positioned world NPC without a combat record can still carry a world-bound disguise.
                applied = await apply_dispel_magic(db, caster=caster, target=actor, spell_level=request.spell_level,
                    spell_mod=saved['spell_modifier'], roller=dnd_rules.roll_dice, session=session, disguise_subject=subject)
                if selection.binding:
                    _write_bound_npc(session, selection, actor)
                status, narration = 'resolved', applied.dice_detail['mechanical_summary']
                outcomes = applied.dice_detail['dispel_results']
    db.add(GameLog(session_id=session.id, role='system', log_type='system',
        content='消除魔法已结算。' if status == 'resolved' else narration))
    if elapsed:
        await observe_active_disguises(db, session)
    return result(session, request, status, narration, elapsed_seconds=elapsed, dispel_results=outcomes)


async def cast_dispel(db, session, caster, request, user_id):
    return await cast_positioned_spell(db, session, caster, request, user_id, key=receipt_key(request),
        label=SPELL_NAME, prepare=_prepare, finish=finish_dispel)
