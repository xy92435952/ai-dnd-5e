"""Actor-bound Disguise Self with a private, current-scene appearance view."""
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from schemas.gameplay import WorldEntity
from schemas.narrative_cantrip import DisguiseAppearance, DisguiseSlot, StoredDisguise, VisibleAppearance, VisibleBelonging
from services.banishment_continuation_service import scope
from services.banishment_world_service import AWAY, present_in_scene
from services.cantrip_source_service import bind_spell, spell_derived
from services.character_roster import CharacterRoster
from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from services.combat_fear_service import _sense_range, can_see_fear_source
from services.combat_held_item_service import can_reach_adjacent
from services.disguise_belongings_service import (
    disguise_item_options, validate_disguise_belongings, visible_disguise_belongings,
)
from services.dnd_rules import get_effective_derived, normalize_conditions
from services.eldritch_invocation_service import (
    MASK_OF_MANY_FACES, has_mask_of_many_faces,
)
from services.exploration_interval_service import advance_exploration_interval
from services.exploration_sleep_service import slot_access
from services.exploration_world_npc_service import npc_matches_scene, positioned_npc, world_npc_bindings
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_action_service import stop_casting_for_activity
from services.long_casting_clock_service import interrupt_casts_for_events, world_tick
from services.magic_initiate_spell_service import consume_magic_initiate_spell_use
from services.metamagic_learning_service import known_options
from services.metamagic_service import points, spend_metamagic, tune_spell
from services.spell_component_service import field
from services.spell_material_service import pay_spell_material, plan_session_spell_material
from services.spell_service import spell_service
from services.state_revision_service import advance_revisions
from services.stoneskin_presence_service import explicit_world_npc_id
from services.world_state_service import advance_world_time


SPELL_NAME = '易容术'
DISGUISE_DURATION_ROUNDS = 600
SLOT_KEYS = ('1st','2nd','3rd','4th','5th','6th','7th','8th','9th')
OUTFITS = {'traveler':'一身旅行斗篷', 'formal':'一件整洁的礼服', 'plain':'一套朴素的便装'}


def receipt_key(command):
    return f'exploration-disguise:{command.request_id}'


def active_disguise(session, state, actor_id):
    effect = state.adjudication.disguises.get(str(actor_id))
    return effect if effect and effect.expires_at_tick > world_tick(session) else None


def record_disguise(session, caster_id, spell_level, dc, appearance, *, duration_rounds=DISGUISE_DURATION_ROUNDS):
    state = read_gameplay_state(session)
    effect = StoredDisguise(cast_id=str(uuid4()), spell_level=spell_level, spell_save_dc=dc,
        expires_at_tick=world_tick(session) + duration_rounds, appearance=appearance)
    state.adjudication.disguises[str(caster_id)] = effect
    write_gameplay_state(session, state)
    return effect


def end_disguise(state, owner_key, cast_id):
    effect = state.adjudication.disguises.get(owner_key)
    if not effect or effect.cast_id != cast_id:
        return False
    del state.adjudication.disguises[owner_key]
    return True


def disguise_owner_key(subject, combat=None):
    identity = str(field(subject, 'id'))
    if isinstance(subject, WorldEntity):
        return f'world-npc:{identity}'
    return f'combat-npc:{combat.id}:{identity}' if isinstance(subject, dict) and combat else identity


def named_battle_npc(session, state, subject):
    identity = explicit_world_npc_id(state, subject, appearance_enemies(session))
    if not identity:
        return None
    npc = state.world.entities[identity]
    anchor = scope(session)
    if (not anchor['location_id'] or npc.location_id != anchor['location_id']
            or npc.state.get('current_plane', anchor['plane']) != anchor['plane']
            or npc.state.get('present') is False or npc.state.get('departed') is True
            or npc.state.get('banishment_status') in AWAY or not present_in_scene(subject, session)):
        return None
    return npc


def subject_disguise_entry(session, state, subject, combat=None):
    key = disguise_owner_key(subject, combat)
    effect = active_disguise(session, state, key)
    if effect is None and combat and isinstance(subject, dict):
        if npc := named_battle_npc(session, state, subject):
            key = disguise_owner_key(npc)
            effect = active_disguise(session, state, key)
    return key, effect


def subject_disguise(session, state, subject, combat=None):
    return subject_disguise_entry(session, state, subject, combat)[1]


def battle_disguise_owner(session, subject, combat):
    if isinstance(subject, dict):
        if npc := named_battle_npc(session, read_gameplay_state(session), subject):
            return disguise_owner_key(npc)
    return disguise_owner_key(subject, combat)


def retain_legacy_enemy_disguises(session, state, combat):
    """Promote effects from earlier saves while the original roster is still present."""
    effects = state.adjudication.disguises
    for actor in appearance_enemies(session):
        key = disguise_owner_key(actor, combat)
        legacy = active_disguise(session, state, key)
        if legacy is None or not any(str(row.get('character_id')) == str(actor['id']) for row in combat.turn_order or ()):
            continue
        if npc := named_battle_npc(session, state, actor):
            named_key = disguise_owner_key(npc)
            current = effects.get(named_key)
            if current is None or legacy.expires_at_tick >= current.expires_at_tick:
                effects[named_key] = legacy
            del effects[key]


def apparent_description(subject, effect, *, use_real=True):
    real = (field(subject, 'appearance_description') if use_real else None) or '惯常装束'
    if effect is None:
        return real
    appearance = effect.appearance
    parts = [appearance.appearance_description or OUTFITS.get(appearance.outfit, '常见装束')]
    if appearance.height_inches:
        parts.append('身形高挑' if appearance.height_inches > 0 else '身形矮小')
    if appearance.build != 'same':
        parts.append('体态纤细' if appearance.build == 'slimmer' else '体态宽厚')
    return '，'.join(parts) if len(parts) > 1 or appearance.outfit != 'ordinary' else real


def _visible_npc(npc, viewer):
    visibility = npc.visibility
    return (not npc.state.get('hidden') and npc.state.get('visible') is not False
        and npc.state.get('present') is not False and npc.state.get('present_in_scene') is not False
        and (visibility.scope == 'party'
            or visibility.scope == 'characters' and str(viewer.id) in visibility.character_ids))


def _npc_perception(actor, npc):
    if actor.get('invisible') or (npc is not None and npc.state.get('invisible')):
        return {**actor, 'conditions': [*(actor.get('conditions') or []), 'invisible']}
    return actor


def world_appearance_actor(session, scene, npc, bindings):
    if (npc.physical_creature or not positioned_npc(npc, scene)
            or scene.positions[npc.id].x >= scene.width or scene.positions[npc.id].y >= scene.height):
        return None
    matches = bindings.get(npc.id, ())
    if matches:
        if len(matches) != 1 or not npc_matches_scene(matches[0], npc, session):
            return None
        actor = matches[0].actor
        if actor.get('visible') is False or actor.get('hidden'):
            return None
    else:
        actor = {}
    return _npc_perception(actor, npc)


def visible_subject_point(session, state, viewer, scene, origin, subject, *, combat=None, world_actor=None):
    if isinstance(subject, WorldEntity):
        if combat or world_actor is None or not _visible_npc(subject, viewer):
            return None
        target = scene.positions[subject.id]
        source = world_actor
    elif not present_in_scene(subject, session):
        return None
    elif isinstance(subject, dict):
        if combat is None or subject.get('visible') is False or subject.get('hidden') or subject.get('present') is False:
            return None
        npc_id = explicit_world_npc_id(state, subject, appearance_enemies(session))
        npc = state.world.entities.get(npc_id)
        if npc is not None and not _visible_npc(npc, viewer):
            return None
        source = _npc_perception(subject, npc)
    elif str(subject.session_id) != str(session.id):
        return None
    else:
        source = subject
    if combat:
        from services.exploration_illusion_service import battle_position

        target = battle_position(session, state, subject, combat)
    elif not isinstance(subject, WorldEntity):
        target = scene.positions.get(str(subject.id))
        if target is not None and (target.x >= scene.width or target.y >= scene.height):
            target = None
    if target is None:
        return None
    if {'unconscious', 'petrified'}.intersection(normalize_conditions(viewer.conditions or [])):
        return None
    return target if can_see_fear_source(viewer, source, origin.model_dump(), target.model_dump(),
        scene.grid_data, optical_only=True) else None


def already_discerned(viewer, origin, target, effect):
    distance = max(5 * abs(origin.x - target.x), 5 * abs(origin.y - target.y), abs(origin.z - target.z))
    return str(viewer.id) in effect.discerned_by or 0 < _sense_range(viewer, 'truesight') >= distance


def disguise_slot_options(actor):
    from services.artificer_initiate_service import SOURCE_ID, SLOT_SOURCE, knows, remaining as initiate_remaining

    learned, free = slot_access(actor, 1, SPELL_NAME)
    options = []
    if has_mask_of_many_faces(actor):
        options.append(DisguiseSlot(level=1, resource=MASK_OF_MANY_FACES, remaining=None))
    if free:
        options.append(DisguiseSlot(level=1, resource='magic_initiate', remaining=1))
    initiate = knows(actor, SPELL_NAME)
    if initiate and initiate_remaining(actor):
        options.append(DisguiseSlot(level=1, resource=SOURCE_ID, remaining=1))
    for level, key in enumerate(SLOT_KEYS, 1):
        if (remaining := (actor.spell_slots or {}).get(key, 0)) <= 0:
            continue
        if learned:
            options.append(DisguiseSlot(level=level, resource='slot', remaining=remaining))
        if initiate:
            options.append(DisguiseSlot(level=level, resource=SLOT_SOURCE, remaining=remaining))
    return options


async def project_appearances(db, session, viewer, view, combat=None):
    from services.exploration_narrative_cantrip_service import assert_ready, positioned_scene

    state = read_gameplay_state(session)
    if session.combat_active:
        from services.combat_disguise_service import validate_disguise_battle
        from services.exploration_illusion_service import active_illusion_battle, battle_position, battle_illusion_options

        try:
            validate_disguise_battle(session, combat, viewer)
        except HTTPException:
            return
        view.combat_disguise_slots = disguise_slot_options(viewer)
        view.disguise_item_options = disguise_item_options(viewer)
        if not active_illusion_battle(session, state, combat):
            return
        if own := active_disguise(session, state, viewer.id):
            view.dismissible_disguise_id = own.cast_id
        if origin := battle_position(session, state, viewer, combat):
            await _project_visible_people(db, session, state, viewer, view, combat, origin, combat=combat)
        if view.visible_appearances or view.dismissible_disguise_id:
            view.battle = battle_illusion_options(session, viewer, combat)
        return
    if own := active_disguise(session, state, viewer.id):
        view.dismissible_disguise_id = own.cast_id
    try:
        scene, origin = positioned_scene(session, viewer, state)
    except HTTPException:
        return
    view.disguise_slots = disguise_slot_options(viewer)
    if view.disguise_slots:
        view.disguise_item_options = disguise_item_options(viewer)
        if points(viewer) > 0:
            learned_metamagic = known_options(viewer.char_class, viewer.level, viewer.class_resources)
            view.disguise_metamagic_options = [option for option in ('extended', 'subtle') if option in learned_metamagic]
    await _project_visible_people(db, session, state, viewer, view, scene, origin)
    if view.disguise_slots or view.dismissible_disguise_id or view.visible_appearances:
        try:
            assert_ready(session, viewer)
        except HTTPException as exc:
            view.disabled_reason = exc.detail


def appearance_enemies(session):
    return [enemy for enemy in (session.game_state or {}).get('enemies') or () if enemy.get('id') is not None]


async def _project_visible_people(db, session, state, viewer, view, scene, origin, *, combat=None):
    subjects = list(await CharacterRoster(db, session).party())
    bindings = {}
    if combat:
        subjects.extend(appearance_enemies(session))
    else:
        bindings = world_npc_bindings(session)
        subjects.extend(state.world.entities[key] for key in scene.positions if key in state.world.entities
            and state.world.entities[key].kind == 'npc')
    for subject in subjects:
        identity = str(field(subject, 'id'))
        if identity == str(viewer.id):
            continue
        world_actor = (world_appearance_actor(session, scene, subject, bindings)
            if isinstance(subject, WorldEntity) else None)
        target = visible_subject_point(session, state, viewer, scene, origin, subject, combat=combat, world_actor=world_actor)
        if target is None:
            continue
        effect = subject_disguise(session, state, subject, combat)
        discerned = effect is not None and already_discerned(viewer, origin, target, effect)
        visible_actor = world_actor if world_actor is not None else subject
        visible_effect = None if discerned else effect
        view.visible_appearances.append(VisibleAppearance(subject_id=identity, name=field(subject, 'name') or '未知生物',
            point=target, description=apparent_description(visible_actor, visible_effect),
            items=[VisibleBelonging(key=item.key, description=item.description)
                   for item in visible_disguise_belongings(identity, visible_actor, visible_effect)],
            can_touch=can_reach_adjacent(scene.grid_data, origin.model_dump(), target.model_dump()),
            discerned=discerned))


def interaction_target(session, state, actor, subject, command, *, combat=None, origin=None):
    from services.exploration_narrative_cantrip_service import assert_ready, positioned_scene

    if combat is None:
        assert_ready(session, actor)
    if command.operation == 'dismiss':
        if str(actor.id) != command.subject_id:
            raise HTTPException(403, '只能解消自己施放的易容术。')
        effect = active_disguise(session, state, actor.id)
        if not effect or effect.cast_id != command.effect_id or not present_in_scene(actor, session):
            raise HTTPException(409, '当前可解消的易容已变化。')
        return effect, None
    if subject is None or str(actor.id) == str(field(subject, 'id')):
        raise HTTPException(409, '当前无法观察该角色。')
    scene = combat
    world_actor = None
    if scene is None:
        scene, origin = positioned_scene(session, actor, state)
        if isinstance(subject, WorldEntity):
            world_actor = world_appearance_actor(session, scene, subject, world_npc_bindings(session))
    target = visible_subject_point(session, state, actor, scene, origin, subject, combat=combat, world_actor=world_actor)
    if target is None:
        raise HTTPException(409, '当前无法观察该角色。')
    if command.operation == 'touch' and not can_reach_adjacent(scene.grid_data, origin.model_dump(), target.model_dump()):
        raise HTTPException(409, '角色超出触及范围或被实体阻隔。')
    effect = subject_disguise(session, state, subject, combat)
    if effect and already_discerned(actor, origin, target, effect):
        raise HTTPException(409, '你已辨认出这次易容。')
    if command.item_key:
        visible_actor = world_actor if world_actor is not None else subject
        for item in visible_disguise_belongings(command.subject_id, visible_actor, effect):
            if command.item_key == item.key:
                return effect, item.touch_evidence
        raise HTTPException(409, '当前无法触碰这件随身物品，请重新选择。')
    return effect, None


def apply_appearance_interaction(state, actor, interaction, command):
    from services.exploration_illusion_service import investigate

    effect, touch_evidence = interaction
    if command.operation == 'dismiss':
        if not end_disguise(state, str(actor.id), effect.cast_id):
            raise HTTPException(409, '当前可解消的易容已变化。')
        return '你解消了易容术。', None
    if command.operation == 'touch':
        if command.item_key:
            if effect and touch_evidence:
                effect.discerned_by.append(str(actor.id))
                return f'{touch_evidence}。你识破了易容。', None
            return '触碰没有提供足够线索。', None
        if effect and (effect.appearance.height_inches or effect.appearance.build != 'same'):
            effect.discerned_by.append(str(actor.id))
            return '触碰时，实际轮廓与看到的不吻合。你识破了易容。', None
        return '触碰没有提供足够线索。', None
    check = investigate(state, actor, effect) if effect else None
    return ('你识破了这次易容。' if check and check['success'] else '你仔细查看，一时没发现异常。'), check


def disguise_save_dc(caster, spell, resource):
    from services.artificer_initiate_service import FEAT_SOURCES

    if resource in FEAT_SOURCES:
        intelligence = int((caster.ability_scores or {}).get('int', 10))
        return 8 + get_effective_derived(caster)['proficiency_bonus'] + (intelligence - 10) // 2
    if resource == MASK_OF_MANY_FACES:
        charisma = int(caster.ability_scores.get('cha', 10))
        return 8 + get_effective_derived(caster)['proficiency_bonus'] + (charisma - 10) // 2
    if resource == 'magic_initiate':
        from services.character_feat_service import magic_initiate_learning
        from services.dnd_data import SPELLCASTING_ABILITY
        from services.spell_reference_service import character_spell_index

        index = character_spell_index(caster)
        spell_id = index.identity_id(SPELL_NAME)
        for entry in magic_initiate_learning(caster.feats or []):
            if spell_id and index.identity_id(entry.get('spell')) == spell_id and (
                    ability := SPELLCASTING_ABILITY.get(entry['spellcasting_class'])):
                derived = get_effective_derived(caster)
                return 8 + derived['proficiency_bonus'] + (int(caster.ability_scores.get(ability, 10)) - 10) // 2
        raise HTTPException(400, '原魔法学徒来源缺少可核实的施法属性。')
    return spell_derived(caster, bind_spell(caster, spell, spell_name=SPELL_NAME))['spell_save_dc']


async def _prepare(db, session, caster, req):
    from services.artificer_initiate_service import SLOT_SOURCE
    from services.combat_disguise_service import validate_disguise_resource
    from services.exploration_narrative_cantrip_service import assert_ready, positioned_scene

    assert_ready(session, caster)
    _, origin = positioned_scene(session, caster, read_gameplay_state(session))
    spell = tune_spell(caster, spell_service.get(SPELL_NAME), req.metamagic)
    validate_disguise_belongings(caster, req.appearance)
    validate_disguise_resource(caster, req.spell_level, req.resource)
    slots = None
    if req.resource in {'slot', SLOT_SOURCE}:
        slots, error = spell_service.consume_slot(dict(caster.spell_slots or {}), req.spell_level)
        if error:
            raise HTTPException(400, error)
    material = await plan_session_spell_material(db, session, caster, spell,
        omit_verbal_somatic=req.metamagic == 'subtle', spell_resource=req.resource)
    return origin.model_dump(), slots, material, disguise_save_dc(caster, spell, req.resource)


async def finish_disguise_cast(db, session, caster, req, saved, outcome, *, private_user_id=None):
    from services.exploration_narrative_cantrip_service import positioned_scene, presentation, result
    from services.exploration_appearance_observer_service import observe_active_disguises
    from services.combat_action_rules_service import action_blocking_reasons

    timing = await advance_exploration_interval(db, session, receipt_key(req), casting=True,
        defer_disguise_observation=True)
    elapsed = timing['elapsed_rounds'] * 6
    state = read_gameplay_state(session)
    status = 'countered' if outcome == 'countered' else 'interrupted'
    narration = '易容术被反制。' if status == 'countered' else '施法条件已变化，易容术未生效。'
    details = {}
    if (outcome == 'resolved' and elapsed and not timing['interrupted'] and not session.combat_active
            and not action_blocking_reasons(caster) and scope(session) == saved['anchor']):
        try:
            _, origin = positioned_scene(session, caster, state)
        except HTTPException:
            origin = None
        if origin is not None and origin.model_dump() == saved['origin']:
            outfit = req.appearance.outfit
            if outfit is None:
                outfit, source = await presentation(req.intent, OUTFITS)
                details['selection'] = source
            appearance = (DisguiseAppearance.model_validate(saved['disguise_appearance'])
                if 'disguise_appearance' in saved else req.appearance)
            extended = req.metamagic == 'extended'
            effect = record_disguise(session, caster.id, req.spell_level, saved['spell_save_dc'],
                appearance.model_copy(update={'outfit':outfit}),
                duration_rounds=DISGUISE_DURATION_ROUNDS * (2 if extended else 1))
            status = 'resolved'
            narration = '易容术生效，持续两小时。' if extended else '易容术生效，持续一小时。'
            details['expires_at_tick'] = effect.expires_at_tick
    if req.metamagic != 'subtle' or private_user_id:
        visibility = {'visible_to_user_ids': [str(private_user_id)]} if req.metamagic == 'subtle' else None
        db.add(GameLog(session_id=session.id, role='system', log_type='system', content=narration, visibility=visibility))
    if elapsed:
        await observe_active_disguises(db, session)
    return result(session, req, status, narration, elapsed_seconds=elapsed, **details)


async def cast_disguise(db, session, caster, req, user_id):
    from services.exploration_narrative_cantrip_service import result
    from services.exploration_sleep_counterspell import begin_area_counterspell
    from services.instant_counterspell_service import record_resolution

    key, payload = receipt_key(req), req.model_dump(mode='json')
    if old := combat_receipt(session, key):
        if old.actor_character_id != str(caster.id) or old.combat_id != 'exploration':
            raise HTTPException(403, '该角色不能取回此施法。')
        return replay_combat_response(old, payload), None
    if (req.expected_world_tick, req.expected_session_revision) != (world_tick(session), int(session.session_revision or 0)):
        raise HTTPException(409, '场景或游戏时间已变化，请刷新。')
    original = await _prepare(db, session, caster, req)
    anchor = scope(session)
    due = advance_world_time(session, 0, source_action_id=key, coordinated=True, casting=True)
    await interrupt_casts_for_events(db, session, due['event_ids'])
    current = None
    if not due['interrupted'] and anchor == scope(session):
        try:
            current = await _prepare(db, session, caster, req) if due['event_ids'] else original
        except HTTPException as exc:
            if exc.status_code not in {400, 409}:
                raise
    if current is None or current[0] != original[0]:
        settled = result(session, req, 'interrupted', '施法前场景已变化，本次未支付资源。')
    else:
        origin, slots, material, dc = current
        await stop_casting_for_activity(db, session, caster, activity='other_action')
        appearance = validate_disguise_belongings(caster, req.appearance, bind=True)
        from services.artificer_initiate_service import SOURCE_ID, spend as spend_initiate
        if req.resource == SOURCE_ID:
            spend_initiate(caster, SPELL_NAME)
        elif req.resource == 'magic_initiate':
            consume_magic_initiate_spell_use(caster)
        elif slots is not None:
            caster.spell_slots = slots
        pay_spell_material(caster, material, session=session)
        spend_metamagic(caster, req.metamagic)
        saved = {'anchor':anchor, 'origin':origin, 'actual_center':origin, 'spell_save_dc':dc}
        if appearance.item_changes:
            saved['disguise_appearance'] = appearance.model_dump(mode='json')
        # A Subtle Disguise Self has no remaining material, verbal, or somatic component to notice.
        window = None if req.metamagic == 'subtle' else await begin_area_counterspell(db, session, caster, req, user_id, saved)
        if window and window.reactor_id:
            settled = result(session, req, 'pending_counterspell', '易容术等待反制选择。')
        else:
            settled = await finish_disguise_cast(db, session, caster, req, saved,
                window.outcome if window else 'resolved', private_user_id=user_id)
            if window:
                if settled['status'] == 'interrupted':
                    window.outcome = 'cancelled'
                record_resolution(db, session, window)
    stamp = await advance_revisions(db, session, session_changed=True, combat_changed=False)
    settled['session_revision'] = stamp.session_revision
    remember_combat_response(session, key=key, combat_id='exploration', actor_id=str(caster.id),
        payload=payload, response=settled)
    return settled, stamp
