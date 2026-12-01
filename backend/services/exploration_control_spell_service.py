"""A positioned creature's authoritative 2014 Hideous Laughter resolution."""
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import partial

from fastapi import HTTPException

from models import GameLog
from schemas.narrative_cantrip import ExplorationLaughterResult, ExplorationLaughterSlot, ExplorationLaughterTarget
from schemas.physical_damage import TouchPosition
from services.banishment_continuation_service import scope
from services.cantrip_source_service import bind_spell, spell_derived
from services.character_roster import CharacterRoster
from services.combat_action_rules_service import action_blocking_reasons
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from services.combat_control_rules_service import control_immunity, spell_control_rule
from services.combat_spell_effect_service import apply_control_spell_to_target
from services.combat_spell_resolution_service import build_spell_resolution_context
from services.concentration_identity_service import concentration_expiration_tick
from services.dnd_rules import get_life_state
from services.exploration_disguise_service import visible_subject_point, world_appearance_actor
from services.exploration_interval_service import advance_exploration_interval
from services.exploration_narrative_cantrip_service import assert_ready, positioned_scene, reachable, result
from services.exploration_positioned_spell_service import PositionedCast, cast_positioned_spell
from services.exploration_sleep_service import slot_access
from services.exploration_world_npc_service import (
    WorldSceneNpc, authored_world_npc, authored_world_profiles, npc_matches_scene, save_affected_world_npcs, world_npc_bindings,
)
from services.gameplay_domain import read_gameplay_state
from services.magic_initiate_spell_service import consume_magic_initiate_spell_use, magic_initiate_spell_ability
from services.spell_material_service import material_error, plan_session_spell_material
from services.spell_service import spell_service
from services.world_entity_reconciliation import enemy_life_state


SPELL_NAME = '塔莎狂笑术'


@dataclass(frozen=True)
class ControlTarget:
    name: str
    point: TouchPosition
    actor_id: str
    npc: WorldSceneNpc | None = None


def receipt_key(request):
    return f'exploration-hideous-laughter:{request.request_id}'


def _payments(caster):
    slots = caster.spell_slots or {}
    choices = [ExplorationLaughterSlot(level=level, resource='slot', remaining=slots[key])
        for level in range(1, 10) if (key := spell_service.slot_key(level))
        and slots.get(key, 0) > 0 and slot_access(caster, level, SPELL_NAME)[0]]
    if slot_access(caster, 1, SPELL_NAME)[1] and magic_initiate_spell_ability(caster, SPELL_NAME):
        choices.append(ExplorationLaughterSlot(level=1, resource='magic_initiate', remaining=1))
    return choices


def _npc_can_resolve_save(actor, rule):
    derived = actor.get('derived') or {}
    scores = {**(derived.get('ability_scores') or {}), **(actor.get('ability_scores') or {})}
    wisdom_save = (derived.get('saving_throws') or {}).get('wis')
    wisdom_mod = (derived.get('ability_modifiers') or {}).get('wis')
    known_wisdom = any(type(value) is int for value in (wisdom_save, wisdom_mod, scores.get('wis')))
    intelligence = scores.get('int')
    return (type(intelligence) is int and 1 <= intelligence <= 30
        and (known_wisdom or bool(control_immunity(rule, actor))) and enemy_life_state(actor) != 'dead'
        and 'dead' not in (actor.get('conditions') or []))


async def _targets(db, session, caster, spell, *, party=None):
    state = read_gameplay_state(session)
    scene, origin = positioned_scene(session, caster, state)
    reach_ft = spell['range'] * 5
    rule = spell_control_rule(spell)
    party = await CharacterRoster(db, session).party() if party is None else party
    party_ids = {str(member.id) for member in party}
    found = {}
    for member in party:
        point = visible_subject_point(session, state, caster, scene, origin, member)
        if (point and reachable(scene, origin, point, reach_ft)
                and get_life_state(member) != 'dead' and 'dead' not in (member.conditions or [])):
            found[str(member.id)] = ControlTarget(member.name, point, str(member.id))

    bindings = world_npc_bindings(session)
    published = None
    for world_id, npc in state.world.entities.items():
        if npc.kind != 'npc' or world_id in party_ids:
            continue
        source = world_appearance_actor(session, scene, npc, bindings)
        point = visible_subject_point(session, state, caster, scene, origin, npc, world_actor=source)
        if not point or not reachable(scene, origin, point, reach_ft):
            continue
        if matches := bindings.get(world_id):
            candidate = matches[0]  # Perception already rejects ambiguous bindings.
        else:
            if published is None:
                published = await authored_world_profiles(db, session)
            candidate = authored_world_npc(session, npc, published.get(world_id), scene)
        if (candidate and npc_matches_scene(candidate, npc, session) and npc.state.get('dead') is not True
                and _npc_can_resolve_save(candidate.actor, rule)):
            found[world_id] = ControlTarget(npc.name, point, str(candidate.actor['id']), candidate)
    return origin, found


async def _select(db, session, caster, request, spell):
    origin, available = await _targets(db, session, caster, spell)
    target = available.get(request.target_id)
    if not target:
        raise HTTPException(400, '请选择30尺内可见、没有完全掩护且具有可信站位的生物。')
    return origin, target


async def project_laughter(db, session, caster, view):
    choices = _payments(caster)
    if not choices:
        return
    party = await CharacterRoster(db, session).party()
    spell = spell_service.get(SPELL_NAME)
    try:
        _, targets = await _targets(db, session, caster, spell, party=party)
        assert_ready(session, caster)
    except HTTPException as exc:
        view.hideous_laughter_disabled_reason = str(exc.detail)
        return
    participants = [*party, *((session.game_state or {}).get('enemies') or ())]
    component_errors = [material_error(caster, spell, others=participants, spell_resource=choice.resource)
        for choice in choices]
    view.hideous_laughter_slots = choices
    view.hideous_laughter_targets = [ExplorationLaughterTarget(id=key, name=row.name) for key, row in targets.items()]
    if all(component_errors):
        view.hideous_laughter_disabled_reason = component_errors[0]


async def _prepare(db, session, caster, request):
    assert_ready(session, caster)
    resource, rank = request.resource, request.spell_level
    if not any(slot.level == rank and slot.resource == resource for slot in _payments(caster)):
        raise HTTPException(400, '没有可用于本次塔莎狂笑术的施法来源或资源。')
    spell = bind_spell(caster, spell_service.get(SPELL_NAME), spell_name=SPELL_NAME)
    origin, target = await _select(db, session, caster, request, spell)
    material = await plan_session_spell_material(db, session, caster, spell,
        target_ids=[target.actor_id], spell_resource=resource)
    derived = spell_derived(caster, spell)
    if resource == 'magic_initiate':
        ability = magic_initiate_spell_ability(caster, SPELL_NAME)
        modifier = (int((caster.ability_scores or {}).get(ability, 10)) - 10) // 2
        dc = 8 + derived['proficiency_bonus'] + modifier
        pay = partial(consume_magic_initiate_spell_use, caster)
    else:
        dc = build_spell_resolution_context(derived)['spell_save_dc']
        slots, error = spell_service.consume_slot(dict(caster.spell_slots or {}), rank)
        if error:
            raise HTTPException(400, error)
        pay = partial(setattr, caster, 'spell_slots', slots)
    return PositionedCast(origin, target.point, material, {'spell_save_dc': dc, 'control_target': target.actor_id},
        pay, target_identity=target.actor_id, replaces_concentration=True)


async def _apply(db, session, caster, request, target, spell, dc):
    enemies = list((session.game_state or {}).get('enemies') or ())
    npc = target.npc
    npc_actor = deepcopy(npc.actor) if npc else None
    if npc and not npc.offboard:
        enemies = [npc_actor if str(row.get('id')) == target.actor_id else row for row in enemies]
    await set_concentration_with_cleanup(db, session, caster, SPELL_NAME, spell=spell, enemies=enemies)
    applied = await apply_control_spell_to_target(db, enemies, target.actor_id, session_id=str(session.id),
        condition_name=spell_control_rule(spell).condition, save_ability=spell['save'], spell_save_dc=dc,
        duration_rounds=spell['duration_rounds'], caster_id=str(caster.id), spell_name=SPELL_NAME,
        is_concentration=True, spell_level=request.spell_level, session=session,
        offboard_target=npc_actor if npc and npc.offboard else None)
    if npc and npc_actor != npc.actor:
        if npc.offboard:
            save_affected_world_npcs(session, {target.actor_id: (request.target_id,
                replace(npc, actor=npc_actor, preserve_identity=True))}, {target.actor_id})
        else:
            game = session.game_state or {}
            session.game_state = {**game, 'enemies': [
                npc_actor if str(row.get('id')) == target.actor_id else row for row in game.get('enemies') or ()
            ]}
    return applied


async def finish_laughter(db, session, caster, request, saved, outcome):
    from services.exploration_appearance_observer_service import observe_active_disguises

    timing = await advance_exploration_interval(db, session, receipt_key(request), casting=True,
        defer_disguise_observation=True)
    elapsed = timing['elapsed_rounds'] * 6
    status = 'countered' if outcome == 'countered' else 'interrupted'
    narration = '塔莎狂笑术被反制。' if status == 'countered' else '施法条件已变化，本次法术未生效。'
    details = {}
    if (outcome == 'resolved' and elapsed and not timing['interrupted'] and not session.combat_active
            and not action_blocking_reasons(caster) and scope(session) == saved['anchor']):
        spell = spell_service.get(SPELL_NAME)
        try:
            origin, target = await _select(db, session, caster, request, spell)
        except HTTPException as exc:
            if exc.status_code not in {400, 409}:
                raise
        else:
            if (target.actor_id, origin.model_dump(), target.point.model_dump()) == (
                    saved['control_target'], saved['origin'], saved['actual_center']):
                applied = await _apply(db, session, caster, request, target, spell, saved['spell_save_dc'])
                outcome = 'affected' if applied['applied'] else 'unaffected' if applied['immune'] else 'saved'
                status = 'resolved'
                narration = {'affected': '塔莎狂笑术生效，目标倒地并陷入失能。',
                    'unaffected': '塔莎狂笑术结算，目标未受影响。',
                    'saved': '目标通过了塔莎狂笑术的感知豁免。'}[outcome]
                expiration = concentration_expiration_tick(caster)
                if outcome == 'affected' and expiration is None:
                    narration = '塔莎狂笑术触发后专注结束，目标仍然倒地。'
                save = applied['save_detail'] or {}
                details['hideous_laughter'] = ExplorationLaughterResult(
                    target_id=request.target_id, outcome=outcome, save_total=save.get('total'), save_dc=save.get('dc'))
                details['expires_at_tick'] = expiration

    db.add(GameLog(session_id=session.id, role='system', log_type='system',
        content='塔莎狂笑术已结算。' if status == 'resolved' else narration))
    if elapsed:
        await observe_active_disguises(db, session)
    return result(session, request, status, narration, elapsed_seconds=elapsed, **details)


async def cast_laughter(db, session, caster, request, user_id):
    return await cast_positioned_spell(db, session, caster, request, user_id, key=receipt_key(request),
        label=SPELL_NAME, prepare=_prepare, finish=finish_laughter)
