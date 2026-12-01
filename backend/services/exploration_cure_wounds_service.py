"""2014 Cure Wounds for a living creature at a trusted exploration position."""
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import partial

from fastapi import HTTPException

from models import GameLog
from schemas.narrative_cantrip import (
    ExplorationHealing, ExplorationHealingSlot, ExplorationHealingTarget, ExplorationHealingTargetResult,
    ExplorationTwinnedHealing,
)
from schemas.physical_damage import TouchPosition
from services.artificer_initiate_service import FEAT_SOURCES, SOURCE_ID, action_options, spend
from services.banishment_continuation_service import scope
from services.banishment_world_service import present_in_scene
from services.cantrip_source_service import bind_spell, spell_derived
from services.character_roster import CharacterRoster
from services.combat_action_rules_service import action_blocking_reasons
from services.combat_ai_spell_effect_service import apply_enemy_healing
from services.combat_spell_resolution_service import build_spell_resolution_context
from services.dnd_rules import apply_character_healing, can_receive_ordinary_healing, get_life_state
from services.exploration_disguise_service import visible_subject_point, world_appearance_actor
from services.exploration_interval_service import advance_exploration_interval
from services.exploration_narrative_cantrip_service import assert_ready, positioned_scene, reachable, result
from services.exploration_positioned_spell_service import PositionedCast, cast_positioned_spell
from services.exploration_sleep_service import slot_access
from services.exploration_world_npc_service import (
    WorldSceneNpc, authored_world_npc, authored_world_profiles, npc_matches_scene, save_affected_world_npcs, world_npc_bindings,
)
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.magic_initiate_spell_service import consume_magic_initiate_spell_use
from services.metamagic_service import DISTANT_TOUCH_RANGE_FT, require_metamagic_choice, spend_metamagic, tune_spell
from services.spell_material_service import material_error, plan_session_spell_material
from services.spell_service import spell_service
from services.world_entity_reconciliation import enemy_life_state, enemy_world_health


SPELL_NAME = '治愈创伤'


@dataclass(frozen=True)
class HealingTarget:
    name: str
    point: TouchPosition
    actor: object
    npc: WorldSceneNpc | None = None

    @property
    def actor_id(self):
        return str(self.actor['id'] if self.npc else self.actor.id)


def receipt_key(request):
    return f'exploration-cure-wounds:{request.request_id}'


def _magic_initiate_ability(caster):
    from services.character_feat_service import magic_initiate_learning
    from services.dnd_data import SPELLCASTING_ABILITY
    from services.spell_reference_service import character_spell_index

    index = character_spell_index(caster)
    identity = index.identity_id(SPELL_NAME)
    return next((ability for entry in magic_initiate_learning(caster.feats or [])
        if identity and index.identity_id(entry.get('spell')) == identity
        and (ability := SPELLCASTING_ABILITY.get(entry['spellcasting_class']))), None)


def casting_options(caster):
    slots = caster.spell_slots or {}
    options = []
    _, magic = slot_access(caster, 1, SPELL_NAME)
    if magic and _magic_initiate_ability(caster):
        options.append(ExplorationHealingSlot(level=1, resource='magic_initiate', remaining=1))
    for level in range(1, 10):
        count = slots.get(spell_service.slot_key(level), 0)
        if count > 0 and slot_access(caster, level, SPELL_NAME)[0]:
            options.append(ExplorationHealingSlot(level=level, resource='slot', remaining=count))
    feat = action_options(caster)
    if feat and feat['spell'] == SPELL_NAME:
        options.extend(ExplorationHealingSlot(**row) for row in feat['options'] if row['resource'] in FEAT_SOURCES)
    return options


async def _targets(db, session, caster, *, party=None, range_ft=5):
    state = read_gameplay_state(session)
    scene, origin = positioned_scene(session, caster, state)
    party = await CharacterRoster(db, session).party() if party is None else party
    found = {}
    party_ids = {str(actor.id) for actor in party}
    for actor in party:
        identity = str(actor.id)
        point = scene.positions.get(identity)
        if (point and str(actor.session_id) == str(session.id) and present_in_scene(actor, session)
                and reachable(scene, origin, point, range_ft) and get_life_state(actor) != 'dead'
                and 'dead' not in (actor.conditions or ()) and can_receive_ordinary_healing(actor)):
            found[identity] = HealingTarget(actor.name, point, actor)

    bindings, published = world_npc_bindings(session), None
    for identity, entity in state.world.entities.items():
        if entity.kind != 'npc' or identity in party_ids:
            continue
        perceptible = world_appearance_actor(session, scene, entity, bindings)
        point = visible_subject_point(session, state, caster, scene, origin, entity, world_actor=perceptible)
        if point is None or not reachable(scene, origin, point, range_ft):
            continue
        matches = bindings.get(identity, ())
        if matches:
            candidate = matches[0]  # The perception check already requires a unique binding.
        else:
            if published is None:
                published = await authored_world_profiles(db, session)
            candidate = authored_world_npc(session, entity, published.get(identity), scene)
        if candidate is None or not npc_matches_scene(candidate, entity, session):
            continue
        actor = deepcopy(candidate.actor)
        _, statblock = (published or {}).get(identity, ({}, {}))
        maximum = (actor.get('hp_max') or (actor.get('derived') or {}).get('hp_max') or entity.state.get('hp_max')
            or (statblock or {}).get('hp_max') or (statblock or {}).get('hp'))
        if (type(maximum) is not int or maximum <= 0 or entity.state.get('dead') is True
                or enemy_life_state(actor) == 'dead' or 'dead' in (actor.get('conditions') or ())
                or not can_receive_ordinary_healing(actor)):
            continue
        actor['hp_max'] = maximum
        found[identity] = HealingTarget(entity.name, point, actor, replace(candidate, actor=actor))
    return origin, found


async def _select(db, session, caster, request):
    range_ft = DISTANT_TOUCH_RANGE_FT if request.metamagic == 'distant' else 5
    origin, targets = await _targets(db, session, caster, range_ft=range_ft)
    requested_ids = [request.target_id]
    if request.second_target_id is not None:
        requested_ids.append(request.second_target_id)
    if any(identity not in targets for identity in requested_ids):
        raise HTTPException(400, f'请选择可治疗的生物（同位面、{range_ft} 尺内且没有实体阻隔）。')
    selected = [(identity, targets[identity]) for identity in requested_ids]
    if len({target.actor_id for _, target in selected}) != len(selected):
        raise HTTPException(400, '孪生治愈创伤需要两个不同的生物目标。')
    return origin, selected


def _target_facts(origin, selected):
    _, primary = selected[0]
    facts = {'origin': origin.model_dump(), 'actual_center': primary.point.model_dump(), 'healing_target': primary.actor_id}
    if len(selected) == 2:
        _, second = selected[1]
        facts['healing_second'] = {'actor_id': second.actor_id, 'point': second.point.model_dump()}
    return facts


async def project_cure_wounds(db, session, caster, view):
    slots = casting_options(caster)
    if not slots:
        return
    party = await CharacterRoster(db, session).party()
    spell = spell_service.get(SPELL_NAME)
    others = [*party, *((session.game_state or {}).get('enemies') or ())]
    try:
        _, targets = await _targets(db, session, caster, party=party)
        view.cure_wounds_slots = slots
        view.cure_wounds_targets = [ExplorationHealingTarget(id=key, name=target.name) for key, target in targets.items()]
        assert_ready(session, caster)
    except HTTPException as exc:
        view.cure_wounds_disabled_reason = str(exc.detail)
        return
    try:
        require_metamagic_choice(caster, 'distant')
    except HTTPException:
        pass
    else:
        _, distant = await _targets(db, session, caster, party=party, range_ft=DISTANT_TOUCH_RANGE_FT)
        view.cure_wounds_distant_targets = [ExplorationHealingTarget(id=key, name=target.name) for key, target in distant.items()]
    for level in sorted({slot.level for slot in slots}):
        try:
            require_metamagic_choice(caster, 'twinned', spell_level=level)
        except HTTPException:
            continue
        view.cure_wounds_twinned_levels.append(level)
    component_errors = [material_error(caster, spell, others=others, spell_resource=slot.resource) for slot in slots]
    if all(component_errors):
        view.cure_wounds_disabled_reason = component_errors[0]


async def _prepare(db, session, caster, request):
    assert_ready(session, caster)
    resource, level = request.resource, request.spell_level
    if not any(option.resource == resource and option.level == level for option in casting_options(caster)):
        raise HTTPException(400, '没有可用于本次治愈创伤的所选施法来源或资源。')

    spell = tune_spell(caster, spell_service.get(SPELL_NAME), request.metamagic, spell_level=level)
    origin, selected = await _select(db, session, caster, request)
    _, primary = selected[0]
    spell = bind_spell(caster, spell, spell_name=SPELL_NAME,
        source_id=SOURCE_ID if resource in FEAT_SOURCES else None)
    derived = spell_derived(caster, spell)
    if resource == 'magic_initiate':
        derived = {**derived, 'spell_ability': _magic_initiate_ability(caster)}
    context = build_spell_resolution_context(derived)
    material = await plan_session_spell_material(db, session, caster, spell,
        target_ids=[target.actor_id for _, target in selected],
        spell_resource=resource)

    if resource == SOURCE_ID:
        pay = partial(spend, caster, SPELL_NAME)
    elif resource == 'magic_initiate':
        pay = partial(consume_magic_initiate_spell_use, caster)
    else:
        slots, error = spell_service.consume_slot(dict(caster.spell_slots or {}), level)
        if error:
            raise HTTPException(400, error)
        pay = partial(setattr, caster, 'spell_slots', slots)

    def pay_cast():
        pay()
        spend_metamagic(caster, request.metamagic, spell_level=level)

    facts = {**_target_facts(origin, selected), 'spell_modifier': context['spell_mod'],
        'bonus_healing': bool(context['bonus_healing'])}
    return PositionedCast(origin, primary.point, material, facts, pay_cast, target_identity=primary.actor_id,
        additional_targets=tuple((target.actor_id, target.point) for _, target in selected[1:]))


def _heal_npc(session, requested_id, target, amount):
    actor = target.actor
    before = actor['hp_current']
    apply_enemy_healing(actor, amount)
    actor['life_state'] = enemy_life_state(actor)
    if target.npc.offboard:
        candidate = replace(target.npc, preserve_identity=True)
        save_affected_world_npcs(session, {target.actor_id: (requested_id, candidate)}, {target.actor_id})
    else:
        game = session.game_state or {}
        session.game_state = {**game, 'enemies': [
            actor if str(row.get('id')) == target.actor_id else row for row in game.get('enemies') or ()
        ]}
    state = read_gameplay_state(session)
    entity = state.world.entities[requested_id]
    entity.state = {**entity.state, **enemy_world_health(actor)}
    write_gameplay_state(session, state)
    return actor['hp_current'] - before


def _apply_healing(session, identity, target, rolled):
    if target.npc:
        restored = _heal_npc(session, identity, target, rolled)
    else:
        applied = apply_character_healing(target.actor, rolled)
        before = applied.get('wild_shape_hp_before', applied['hp_before'])
        after = applied.get('wild_shape_hp_after', applied['hp_after'])
        restored = after - before
    return ExplorationHealingTargetResult(target_id=identity, restored_hp=max(0, restored))


async def finish_cure_wounds(db, session, caster, request, saved, outcome):
    from services.exploration_appearance_observer_service import observe_active_disguises

    timing = await advance_exploration_interval(db, session, receipt_key(request), casting=True,
        defer_disguise_observation=True)
    elapsed = timing['elapsed_rounds'] * 6
    status = 'countered' if outcome == 'countered' else 'interrupted'
    narration = '治愈创伤被反制。' if status == 'countered' else '施法条件已变化，本次未产生治疗。'
    details = {}
    if (outcome == 'resolved' and elapsed and not timing['interrupted'] and not session.combat_active
            and not action_blocking_reasons(caster) and scope(session) == saved['anchor']):
        try:
            origin, selected = await _select(db, session, caster, request)
        except HTTPException as exc:
            if exc.status_code not in {400, 409}:
                raise
        else:
            facts = _target_facts(origin, selected)
            if all(saved.get(key) == value for key, value in facts.items()):
                rolled, dice = spell_service.resolve_heal(SPELL_NAME, request.spell_level,
                    saved['spell_modifier'], saved['bonus_healing'])
                healed = [_apply_healing(session, identity, target, rolled) for identity, target in selected]
                status = 'resolved'
                if request.metamagic == 'twinned':
                    details['twinned_healing'] = ExplorationTwinnedHealing(targets=healed, dice=dice)
                    amounts = '，'.join(f'{target.name}恢复 {row.restored_hp} HP'
                        for (_, target), row in zip(selected, healed, strict=True))
                    narration = f'{caster.name}施放孪生治愈创伤，{amounts}。'
                else:
                    details['healing'] = ExplorationHealing(**healed[0].model_dump(), dice=dice)
                    narration = f'{caster.name}施放治愈创伤，{selected[0][1].name}恢复 {healed[0].restored_hp} HP。'
    db.add(GameLog(session_id=session.id, role='system', log_type='system',
        content='治愈创伤已结算。' if status == 'resolved' else narration))
    if elapsed:
        await observe_active_disguises(db, session)
    return result(session, request, status, narration, elapsed_seconds=elapsed, **details)


async def cast_cure_wounds(db, session, caster, request, user_id):
    return await cast_positioned_spell(db, session, caster, request, user_id, key=receipt_key(request),
        label=SPELL_NAME, prepare=_prepare, finish=finish_cure_wounds)
