"""Real Ray of Sickness commands keep hit damage and the poison save separate."""
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from services import combat_ray_sickness_service as sickness
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


def spell_name():
    from services.spell_service import SPELL_REGISTRY
    return next(name for name, spell in SPELL_REGISTRY.items() if spell.get('name_en') == 'Ray of Sickness')


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


async def configure(db, battle, target_id='target'):
    session, caster, combat, _, _ = battle[:5]
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 9
    caster.derived = {**calc_derived('Wizard', 9, caster.ability_scores), 'hp_max': 100}
    caster.hp_current = 100
    caster.known_spells = caster.prepared_spells = [spell_name()]
    caster.spell_slots = {'1st': 3, '3rd': 1}
    caster.equipment = {}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 5, 'y': 5},
        target_id: {'x': 8, 'y': 5}}
    await db.commit()


async def cast(client, battle, *, target_id='target', level=1):
    session, caster, combat, headers, _ = battle[:5]
    url = f'/game/combat/{session.id}'
    body = {'caster_id': caster.id, 'spell_name': spell_name(), 'spell_level': level, 'target_ids': [target_id],
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json().get('attack_roll') is None
    endpoint, request = url+'/spell-confirm', {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(endpoint, headers=headers, json=request)
    assert result.status_code == 200, result.text
    return url, endpoint, request, result


@pytest.mark.parametrize('reject_direct_first,attack,save,level,damage_immune,condition_immune,damage,poison', [
    (False, 15, 1, 1, False, False, 6, True),
    (True, 15, 20, 1, False, False, 6, False),
    (False, 1, 1, 1, False, False, 0, False),
    (False, 15, 1, 1, True, False, 0, True),
    (False, 15, 1, 1, False, True, 6, False),
    (False, 15, 1, 1, True, True, 0, False),
    (True, 20, 20, 1, False, False, 12, False),
    (False, 15, 1, 3, False, False, 12, True),
])
async def test_actual_attack_and_independent_con_never_reduce_hit_damage(
        client, db_session, spell_battle, combat_server_dice, monkeypatch,
        reject_direct_first, attack, save, level, damage_immune, condition_immune, damage, poison):
    session, caster, combat, headers, _ = spell_battle
    enemy = {**session.game_state['enemies'][0], 'immunities': ['poison'] if damage_immune else [],
        'condition_immunities': ['poisoned'] if condition_immune else []}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await configure(db_session, spell_battle)
    combat_server_dice(d20=[attack, save], damage=[3])
    from services import dnd_dice
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    if reject_direct_first:
        before = deepcopy((session.game_state, session.combat_revision, caster.spell_slots, combat.turn_states))
        rejected = await client.post(f'/game/combat/{session.id}/spell', headers=headers, json={
            'caster_id': caster.id, 'spell_name': spell_name(), 'spell_level': level, 'target_ids': ['target'],
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
        assert rejected.status_code == 400 and 'spell-roll' in rejected.text, rejected.text
        await refresh(db_session, session, caster, combat)
        assert before == (session.game_state, session.combat_revision, caster.spell_slots, combat.turn_states)
        assert rolls.call_count == 0
    url, endpoint, request, result = await cast(client, spell_battle, level=level)
    await refresh(db_session, session, caster, combat)
    recipient = session.game_state['enemies'][0]
    assert recipient['hp_current'] == 100 - damage, result.text
    assert ('poisoned' in recipient.get('conditions', [])) is poison
    assert len(sickness.sources(recipient)) == int(poison)
    if poison:
        source = sickness.sources(recipient)[0]
        assert source['caster_id'] == caster.id
        assert source['source_control_save']['save_ability'] == 'con'
        assert source['source_control_save']['save_dc'] == caster.derived['spell_save_dc']
        assert recipient['condition_durations']['poisoned']['expires_on'] == 'caster_turn_end'
    assert caster.spell_slots == ({'1st': 2, '3rd': 1} if level == 1 else {'1st': 3, '3rd': 0})
    assert combat.turn_states[caster.id]['action_used']
    if attack == 1:
        assert rolls.call_count == 1  # Miss has neither damage nor rider CON.
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots))
    calls = rolls.call_count
    assert (await client.post(endpoint, headers=headers, json=request)).json() == result.json()
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    for private in ('ray_sickness_clock', 'source_control_save', 'condition_sources', 'rider_save_phase'):
        assert private not in snapshot.text and private not in result.text
    await refresh(db_session, session, caster, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots)
    assert rolls.call_count == calls


async def test_shield_blocked_final_hit_never_rolls_rider_save(
        client, db_session, shield_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle, ward.id)
    combat_server_dice(d20=[10], damage=[3])
    from services import dnd_dice
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url, endpoint, request, waiting = await cast(client, shield_battle, target_id=ward.id)
    assert waiting.json()['pending_defense'], waiting.text
    assert rolls.call_count == 1
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt)
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and result.json()['reaction_effect']['hit_blocked'], result.text
    await refresh(db_session, ward, caster)
    assert ward.hp_current == 100 and not sickness.sources(ward)
    assert ward.spell_slots == {'1st': 2} and caster.spell_slots['1st'] == 2
    assert rolls.call_count == 1
    root = await client.post(endpoint, headers=headers, json=request)
    assert root.status_code == 200 and root.json()['damage'] == 0
    assert rolls.call_count == 1


@pytest.mark.parametrize('condition_immune', [False, True])
async def test_condition_immunity_preserves_legendary_resistance_for_a_real_threat(
        client, db_session, spell_battle, combat_server_dice, condition_immune):
    session, caster, combat, headers, _ = spell_battle
    await configure(db_session, spell_battle)
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'condition_immunities': ['poisoned'] if condition_immune else [],
        'legendary_resistances': 1, 'legendary_resistances_remaining': 1}]}
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[3])
    _, endpoint, request, result = await cast(client, spell_battle)
    await refresh(db_session, session, caster, combat)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 94 and not sickness.sources(enemy), result.text
    assert enemy['legendary_resistances_remaining'] == int(condition_immune)
    assert 'poisoned' not in enemy.get('conditions', [])
    before = deepcopy((session.game_state, caster.spell_slots, combat.turn_states))
    assert (await client.post(endpoint, headers=headers, json=request)).json() == result.json()
    await refresh(db_session, session, caster, combat)
    assert before == (session.game_state, caster.spell_slots, combat.turn_states)


async def test_real_lay_on_hands_cure_clears_private_poison_before_later_clocks(
        client, db_session, shield_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    from services.combat_concentration_effect_service import _source_map
    session, caster, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle, ward.id)
    ward.char_class, ward.subclass, ward.level = 'Paladin', None, 9
    ward.derived = {**calc_derived('Paladin', 9, ward.ability_scores), 'hp_max': 100, 'ac': 10}
    ward.known_spells = []
    ward.class_resources = {'lay_on_hands_remaining': 45}
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[3])
    url, _, _, _ = await cast(client, shield_battle, target_id=ward.id)
    await refresh(db_session, ward)
    assert ward.hp_current == 94 and len(sickness.sources(ward)) == 1
    async def end():
        await db_session.refresh(combat)
        result = await client.post(url+'/end-turn', headers=headers, json={
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
        assert result.status_code == 200, result.text
        await refresh(db_session, session, ward, combat)
    await end()
    request = {'entity_id': ward.id, 'feature_name': 'lay_on_hands_cure_poison',
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    cured = await client.post(url+'/class-feature', headers=headers, json=request)
    assert cured.status_code == 200, cured.text
    await refresh(db_session, ward, combat)
    assert ward.hp_current == 94 and ward.class_resources['lay_on_hands_remaining'] == 40
    assert not _source_map(ward).get('poisoned') and 'poisoned' not in ward.conditions
    assert (await client.post(url+'/class-feature', headers=headers, json=request)).json() == cured.json()
    await end()
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', 'action_name': 'Dodge', '_planned': True}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    result = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert result.status_code == 200, result.text
    await end()  # Original caster's next end must not recreate the cured source.
    await refresh(db_session, ward)
    assert not _source_map(ward).get('poisoned') and 'poisoned' not in ward.conditions
    assert 'poisoned' not in ward.condition_durations
    assert ward.hp_current == 94 and ward.class_resources['lay_on_hands_remaining'] == 40


@pytest.mark.parametrize('kind', ['enemy', 'companion'])
async def test_actual_ai_damage_and_poison_come_from_one_original_spell(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, kind):
    from services import ai_combat_agent
    session, hero, combat, headers, _ = spell_battle
    await configure(db_session, spell_battle)
    hero_id, target_id = hero.id, 'target'
    if kind == 'enemy':
        hero.known_spells = hero.prepared_spells = []
        enemy = {**session.game_state['enemies'][0], 'known_spells': [spell_name()],
            'spell_slots': {'1st': 2}, 'level': 5,
            'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 7, 'spell_save_dc': 15}}
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        combat.current_turn_index = 1
        hero_id, target_id = 'target', hero.id
    else:
        set_character_control(session, hero, user_id=None)
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': spell_name(),
        'target_id': target_id, 'reason': 'independent hit CON', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[15, 1], damage=[3])
    request = {'expected_turn_token': turn_token(combat)}
    url = f'/game/combat/{session.id}'
    result = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert result.json()['dice_result']['spell']['name'] == spell_name(), result.text
    await refresh(db_session, session, hero, combat)
    recipient = hero if kind == 'enemy' else session.game_state['enemies'][0]
    hp = recipient.hp_current if kind == 'enemy' else recipient['hp_current']
    assert hp == 94 and len(sickness.sources(recipient)) == 1
    assert sickness.sources(recipient)[0]['caster_id'] == hero_id
    decision.assert_awaited_once()
    before = deepcopy((session.game_state, hero.hp_current, hero.class_resources,
                       hero.spell_slots, combat.turn_states, session.combat_revision))
    replay = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert replay.status_code == 409  # Unpaused AI roots keep the old-turn rejection contract.
    await refresh(db_session, session, hero, combat)
    assert before == (session.game_state, hero.hp_current, hero.class_resources,
                      hero.spell_slots, combat.turn_states, session.combat_revision)
    decision.assert_awaited_once()


async def human_save_battle(db, battle):
    session, caster, combat, _, _, ward = battle
    await configure(db, battle, ward.id)
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 9
    ward.derived = {**calc_derived('Fighter', 9, ward.ability_scores), 'hp_max': 100, 'ac': 10}
    ward.known_spells = []
    ward.class_resources = {'indomitable_remaining': 1}
    set_character_control(session, ward, user_id=caster.user_id)
    await db.commit()


@pytest.mark.parametrize('after_commit', [False, True])
async def test_hit_damage_is_saved_before_rider_choice_and_fault_recovery_never_redamages(
        client, db_session, shield_battle, combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service as boundary, dnd_dice
    session, caster, combat, headers, _, ward = shield_battle
    await human_save_battle(db_session, shield_battle)
    combat_server_dice(d20=[15, 1, 20], damage=[3])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url, endpoint, parent_request, waiting = await cast(client, shield_battle, target_id=ward.id)
    assert waiting.json()['pending_save'], waiting.text
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 94 and not sickness.sources(ward)
    assert caster.spell_slots['1st'] == 2
    assert ward.class_resources['indomitable_remaining'] == 1
    pending = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
              'pending_reaction_id': pending['pending_reaction_id']}
    original_commit = boundary.commit_revisioned
    async def fail(db, active_session, **kwargs):
        if db.sync_session.info.get(boundary.COMBAT_BATCH_KEY):
            return await original_commit(db, active_session, **kwargs)
        if after_commit:
            await original_commit(db, active_session, **kwargs)
        raise RuntimeError('Sickness rider commit fault')
    monkeypatch.setattr(boundary, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='Sickness rider commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(boundary, 'commit_revisioned', original_commit)
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 94 and caster.spell_slots['1st'] == 2
    assert ward.class_resources['indomitable_remaining'] == (0 if after_commit else 1)
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    calls = rolls.call_count
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()
    root = await client.post(endpoint, headers=headers, json=parent_request)
    assert root.status_code == 200 and not root.json().get('pending_save'), root.text
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 94 and not sickness.sources(ward)
    assert ward.class_resources['indomitable_remaining'] == 0 and caster.spell_slots['1st'] == 2
    assert rolls.call_count == calls
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == (3 if after_commit else 4)


async def test_pending_rider_choice_and_replay_follow_current_human_controller(
        client, db_session, shield_battle, combat_server_dice, sample_user):
    from api.auth import create_token
    from models import User, SessionMember
    session, caster, combat, headers, _, ward = shield_battle
    await human_save_battle(db_session, shield_battle)
    guest = User(id=str(uuid4()), username='sickness-current-controller', password_hash='unused')
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([guest,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id, role='player')])
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[3])
    url, _, _, waiting = await cast(client, shield_battle, target_id=ward.id)
    assert waiting.json()['pending_save'], waiting.text
    await refresh(db_session, session, ward, combat)
    prompt = combat.turn_states[ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
              'pending_reaction_id': prompt['pending_reaction_id']}
    set_character_control(session, ward, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    before = deepcopy((ward.hp_current, ward.class_resources, combat.turn_states, session.combat_revision))
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    await refresh(db_session, session, ward, combat)
    assert before == (ward.hp_current, ward.class_resources, combat.turn_states, session.combat_revision)
    done = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    await refresh(db_session, ward)
    assert ward.hp_current == 94 and len(sickness.sources(ward)) == 1
    assert ward.class_resources['indomitable_remaining'] == 1
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).json() == done.json()


async def test_ready_release_poison_expires_at_original_caster_next_end(
        client, db_session, shield_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle, ward.id)
    ward.known_spells = []
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': spell_name(), 'spell_level': 1,
        'expected_turn_token': turn_token(combat)})
    assert declared.status_code == 200, declared.text
    assert not sickness.sources(ward)
    original_dc = caster.derived['spell_save_dc']
    # The paid declaration owns its spell and caster facts, before its first roll.
    from services.spell_service import SPELL_REGISTRY
    monkeypatch.setitem(SPELL_REGISTRY, spell_name(), {**SPELL_REGISTRY[spell_name()],
        'damage_dice': '9d8', 'upcast_dice': '8d8'})
    caster.ability_scores = {**caster.ability_scores, 'int': 30}
    caster.derived = {**caster.derived, 'spell_save_dc': 99, 'spell_attack_bonus': 99}
    await db_session.commit()
    async def end():
        await db_session.refresh(combat)
        ended = await client.post(url+'/end-turn', headers=headers, json={
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
        assert ended.status_code == 200, ended.text
        await refresh(db_session, session, caster, ward, combat)
    await end()
    release = turn_token(combat)
    combat_server_dice(d20=[15, 1], damage=[3])
    move = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
            'expected_turn_token': release, 'request_id': str(uuid4())}
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    await refresh(db_session, session, caster, ward, combat)
    source = deepcopy(sickness.sources(ward)[0])
    assert source['ray_sickness_clock']['applied_turn_token'] == release
    assert source['source_control_save']['save_dc'] == original_dc
    assert ward.hp_current == 94 and caster.spell_slots['1st'] == 2
    assert combat.turn_states[caster.id]['reaction_used']
    assert (await client.post(url+'/move', headers=headers, json=move)).status_code == 200
    await refresh(db_session, ward)
    assert sickness.sources(ward) == [source] and ward.hp_current == 94
    await end()  # Target end must not clear caster-owned poison.
    assert sickness.sources(ward) == [source]
    decision = AsyncMock(return_value={'action_type': 'dodge', 'action_name': 'Dodge', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    advanced = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert advanced.status_code == 200, advanced.text
    await refresh(db_session, session, caster, ward, combat)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == caster.id
    assert len(sickness.sources(ward)) == 1  # Original caster start is not the deadline.
    await end()
    assert not sickness.sources(ward) and 'poisoned' not in ward.conditions


async def test_ready_bardic_decline_keeps_next_indomitable_visible_to_current_controller(
        client, db_session, shield_battle, combat_server_dice, sample_user):
    from api.auth import create_token
    from models import User, SessionMember
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, _, ward = shield_battle
    await human_save_battle(db_session, shield_battle)
    ward.class_resources = {**ward.class_resources,
        'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    guest = User(id=str(uuid4()), username='sickness-ready-current-controller', password_hash='unused')
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([guest,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id, role='player')])
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': spell_name(), 'spell_level': 1,
        'expected_turn_token': turn_token(combat)})
    assert declared.status_code == 200, declared.text
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await refresh(db_session, combat)
    combat_server_dice(d20=[15, 1, 20], damage=[3])
    moving = await post_with_ready_release(client, url, '/move', headers=headers, json={
        'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert moving.status_code == 200, moving.text
    await refresh(db_session, session, ward, caster, combat)
    bardic = combat.turn_states[ward.id]['pending_bardic_spell_save_reaction']
    assert ward.hp_current == 94 and caster.spell_slots['1st'] == 2
    set_character_control(session, ward, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': bardic['pending_reaction_id']}
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    next_choice = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert next_choice.status_code == 200, next_choice.text
    prompt = next_choice.json().get('reaction_prompt')
    assert prompt and prompt['reactor_character_id'] == ward.id, next_choice.text
    assert prompt['trigger'] == 'failed_saving_throw'
    assert 'continuation' not in next_choice.text and 'single_damage' not in next_choice.text
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == 94 and caster.spell_slots['1st'] == 2
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == 1
    reroll = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url+'/reaction', headers=headers, json=reroll)).status_code == 403
    done = await client.post(url+'/reaction', headers=guest_headers, json=reroll)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == 94 and not sickness.sources(ward)
    assert ward.class_resources['indomitable_remaining'] == 0
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == 1
    assert caster.spell_slots['1st'] == 2
    assert (await client.post(url+'/reaction', headers=guest_headers, json=reroll)).json() == done.json()


async def test_ordinary_hit_bardic_choice_precedes_poison_and_separate_damage_concentration(
        client, db_session, shield_battle, combat_server_dice, monkeypatch):
    from services import dnd_dice
    session, caster, combat, headers, _, ward = shield_battle
    await human_save_battle(db_session, shield_battle)
    ward.concentration = 'Bless'
    ward.class_resources = {**ward.class_resources,
        'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1, 20], damage=[3])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url, endpoint, original, waiting = await cast(client, shield_battle, target_id=ward.id)
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    defender = snapshot.json()['turn_states'][ward.id]
    prompt = defender.get('pending_bardic_spell_save_reaction') or defender.get('pending_indomitable')
    assert prompt and prompt['trigger'] == 'spell_save', snapshot.text
    assert prompt['die'] == 'd6' and 'continuation' not in snapshot.text
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == 94 and not sickness.sources(ward)
    assert ward.concentration == 'Bless' and caster.spell_slots['1st'] == 2
    assert len([call for call in rolls.call_args_list if call.args == (1, 20)]) == 2
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'bardic_spell_save',
        'pending_reaction_id': prompt['pending_reaction_id']}
    bardic = await client.post(url+'/reaction', headers=headers, json=answer)
    assert bardic.status_code == 200, bardic.text
    rider_prompt = bardic.json()['reaction_prompt']
    assert rider_prompt['trigger'] == 'failed_saving_throw'
    await refresh(db_session, ward, combat)
    rider = combat.turn_states[ward.id]['pending_indomitable']
    assert rider['continuation']['kind'] == 'spell_save'
    assert rider['save_result']['bardic_inspiration']['roll'] == 3
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == 0
    declined = await client.post(url+'/reaction', headers=headers, json={
        'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': rider_prompt['pending_reaction_id']})
    assert declined.status_code == 200, declined.text
    con_prompt = declined.json()['reaction_prompt']
    assert con_prompt['pending_reaction_id'] != rider_prompt['pending_reaction_id']
    await refresh(db_session, ward, combat)
    concentration = combat.turn_states[ward.id]['pending_indomitable']
    assert concentration['continuation']['kind'] == 'concentration'
    assert len(sickness.sources(ward)) == 1 and ward.hp_current == 94
    assert ward.class_resources['indomitable_remaining'] == 1
    reroll = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': con_prompt['pending_reaction_id']}
    done = await client.post(url+'/reaction', headers=headers, json=reroll)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == 94 and ward.concentration == 'Bless'
    assert len(sickness.sources(ward)) == 1
    assert ward.class_resources['indomitable_remaining'] == 0
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert caster.spell_slots['1st'] == 2
    calls = rolls.call_count
    assert (await client.post(url+'/reaction', headers=headers, json=reroll)).json() == done.json()
    earlier = await client.post(url+'/reaction', headers=headers, json=answer)
    root = await client.post(endpoint, headers=headers, json=original)
    assert earlier.status_code == root.status_code == 200
    assert not earlier.json().get('pending_save') and not root.json().get('pending_save')
    assert rolls.call_count == calls
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 1
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 4


async def test_real_exit_zero_reentry_and_world_action_keep_original_deadline(
        client, db_session, spell_battle, combat_server_dice):
    from types import SimpleNamespace
    from sqlalchemy import select
    from models import CombatState
    from schemas.gameplay import WorldEntity
    from services.character_roster import CharacterRoster
    from services.game_combat_setup_service import init_combat
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.long_casting_clock_service import enter_combat_clock, world_tick
    from tests.integration.test_mending_executor import equip
    from tests.integration.test_long_casting_player import start as start_mending
    session, caster, combat, headers, _ = spell_battle
    await configure(db_session, spell_battle)
    equip(caster)
    enemy = {**session.game_state['enemies'][0], 'source_monster_id': 'sickness-original-npc'}
    state = read_gameplay_state(session)
    state.world.entities['sickness-original-npc'] = WorldEntity(id='sickness-original-npc',
        name='Target', kind='npc', state={'hp_current': 100})
    write_gameplay_state(session, state)
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = list(reversed(combat.turn_order))
    combat.current_turn_index = 1
    enter_combat_clock(session, combat)
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[3])
    url, _, _, _ = await cast(client, spell_battle)
    await refresh(db_session, session, caster, combat)
    original = deepcopy(sickness.sources(session.game_state['enemies'][0])[0])
    advanced = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert advanced.status_code == 200, advanced.text
    await refresh(db_session, session, caster, combat)
    initial_tick = world_tick(session)
    assert combat.current_turn_index == 0 and combat.round_number == 2
    async def close(active):
        request = {'combat_id': active.id, 'request_id': str(uuid4())}
        result = await client.post(url+'/end', headers=headers, json=request)
        assert result.status_code == 200 and result.json()['combat_over'], result.text
        await refresh(db_session, session, caster)
        assert world_tick(session) == initial_tick
        assert (await client.post(url+'/end', headers=headers, json=request)).json() == result.json()
    await close(combat)
    saved = deepcopy(sickness.sources(session.game_state['enemies'][0])[0])
    assert saved['condition_instance_id'] == original['condition_instance_id']
    assert saved['ray_sickness_clock']['world_expires_at_tick'] == initial_tick + 1
    module = SimpleNamespace(parsed_content={'monsters': [{
        'id': 'sickness-original-npc', 'name': 'Target', 'hp': 100, 'type': 'humanoid'}]})
    await init_combat(session=session, db=db_session, module=module,
        characters=await CharacterRoster(db_session, session).party(),
        initial_enemies=[{'name': 'Target', 'hp': 100}])
    await db_session.commit()
    await refresh(db_session, session, caster)
    renewed = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    recipient = next(row for row in session.game_state['enemies'] if row['id'] == 'target')
    assert renewed.id != combat.id and sickness.sources(recipient) == [saved]
    assert 'ray_sickness_clock' not in (await client.get(url, headers=headers)).text
    await close(renewed)
    _, elapsed = await start_mending(client, session, caster, headers)
    assert elapsed['credited_rounds'] == 1
    await refresh(db_session, session, caster)
    assert world_tick(session) == initial_tick + 1
    assert all(not sickness.sources(row) for row in session.game_state['enemies'])
