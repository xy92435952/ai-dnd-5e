"""Staged B06b: released Banishment waits for its defender, inside the original move."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_ready_spell_hit_service import FRAME
from services.combat_move_continuation_service import PENDING_MOVE
from services.dnd_rules import calc_derived
from tests.integration.test_banishment_cast import setup as setup_cast
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(client, db, battle, monkeypatch, turn_intent, *, caster_kind='character', jumping=False, spell_level=4):
    session, caster, combat, headers, _, ward = battle
    url, _ = await setup_cast(db, battle, monkeypatch)
    ward.char_class, ward.level, ward.is_player = 'Fighter', 9, True
    ward.ability_scores = {**ward.ability_scores, 'cha': 10}
    if jumping:
        ward.ability_scores['str'] = 20
    ward.derived = calc_derived('Fighter', 9, ward.ability_scores)
    ward.class_resources = {'indomitable_remaining': 1}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, ward.id: {'x': 8, 'y': 5}, 'target': {'x': 5, 'y': 4}}
    await db.commit()
    if caster_kind == 'character':
        ready = await client.post(url+'/ready-action', headers=headers, json={'entity_id': caster.id,
            'action_type': 'spell', 'target_id': ward.id, 'trigger': 'target_moves',
            'spell_name': '驱逐术', 'spell_level': spell_level, 'expected_turn_token': f'1:0:{caster.id}'})
        assert ready.status_code == 200, ready.text
        end = await client.post(url+'/end-turn', headers=headers, json=await turn_intent(session.id))
        assert end.status_code == 200, end.text
        source = caster.id
    else:
        from services.combat_ready_action_service import build_ready_spell_payload
        from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
        enemy = {'id': 'target', 'name': 'Prepared banisher', 'hp_current': 100,
            'known_spells': ['驱逐术'], 'spell_slots': {'4th': 1},
            'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16}, 'conditions': [],
            'concentration': build_ready_spell_concentration_name('驱逐术')}
        ready = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'], target_id=ward.id,
            target_name=ward.name, spell_name='驱逐术', spell_level=4,
            slot_already_consumed=True, slot_key='4th', slots_remaining=1)
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        combat.current_turn_index = 1
        combat.turn_states = {**(combat.turn_states or {}), 'target': {'action_used': True, 'ready_action': ready}}
        await db.commit()
        source = 'target'
    body = {'entity_id': ward.id, 'to_x': 6, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}
    if jumping:
        body['jump_mode'] = 'standing'
    return url, body, source


async def start(client, db, battle, monkeypatch, turn_intent, *, caster_kind='character', jumping=False):
    url, body, source = await setup(client, db, battle, monkeypatch, turn_intent, caster_kind=caster_kind, jumping=jumping)
    session, _, combat, headers, _, ward = battle
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_indomitable']
    assert FRAME not in str(snapshot) and 'continuation' not in prompt
    await db.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 5}
    assert combat.turn_states[source]['reaction_used'] and combat.turn_states[source][FRAME]['initial_save']
    assert combat.turn_states[ward.id][PENDING_MOVE]
    assert (await client.post(url+'/move', headers=headers, json=body)).json() == waiting.json()
    return url, body, source, prompt


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('choice,reroll', [('decline', 20), ('indomitable', 20), ('indomitable', 3)])
async def test_ready_initial_save_and_original_move_replay(client, db_session, shield_battle,
        monkeypatch, combat_server_dice, combat_turn_intent, caster_kind, choice, reroll):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[2, reroll])
    url, body, source, prompt = await start(client, db_session, shield_battle, monkeypatch,
        combat_turn_intent, caster_kind=caster_kind)
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': choice,
        'pending_reaction_id': prompt['pending_reaction_id']}
    first = await client.post(url+'/reaction', headers=headers, json=answer)
    assert first.status_code == 200 and not first.json()['pending_movement'], first.text
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == first.json()
    replay = await client.post(url+'/move', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    for obj in (session, caster, combat, ward):
        await db_session.refresh(obj)
    saved = choice == 'indomitable' and reroll == 20
    assert ward.hp_current == 100
    assert ward.class_resources['indomitable_remaining'] == (0 if choice == 'indomitable' else 1)
    assert (ward.id in combat.entity_positions) == saved
    if saved:
        assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    assert combat.turn_states[ward.id]['movement_used'] == (2 if saved else 1)
    assert FRAME not in combat.turn_states[source] and PENDING_MOVE not in combat.turn_states[ward.id]
    assert caster.spell_slots['4th'] == (1 if caster_kind == 'character' else 2)
    if caster_kind == 'enemy':
        assert session.game_state['enemies'][0]['spell_slots']['4th'] == 1


async def arm_banishment(db, session, combat, source_id, ward, monkeypatch):
    from models import Character
    from services import rule_support_service as support
    from services.character_control_service import set_character_control
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    original = support.spell_support
    monkeypatch.setattr(support, 'spell_support', lambda name, spell:
        support.support_entry('simplified', 'B06b TEST ONLY', combat_mode='action')
        if spell.get('name_en') == 'Banishment' else original(name, spell))
    ward.char_class, ward.level = 'Fighter', 9
    ward.ability_scores = {**ward.ability_scores, 'cha': 10}
    ward.derived = {**calc_derived('Fighter', 9, ward.ability_scores), 'hp_max': 100, 'base_speed': 60}
    ward.class_resources = {**(ward.class_resources or {}), 'indomitable_remaining': 1}
    set_character_control(session, ward, user_id=ward.user_id)
    marker = build_ready_spell_concentration_name('驱逐术')
    source = await db.get(Character, source_id)
    if source:
        source.level, source.concentration = 9, marker
        source.known_spells = source.prepared_spells = ['驱逐术']
        source.spell_slots = {'4th': 1}
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemy = next(e for e in enemies if e['id'] == source_id)
        enemy.update(known_spells=['驱逐术'], spell_slots={'4th': 1}, concentration=marker)
        session.game_state = {**session.game_state, 'enemies': enemies}
    ready = build_ready_spell_payload(actor_id=source_id, actor_name='Prepared banisher',
        target_id=ward.id, target_name=ward.name, spell_name='驱逐术', spell_level=4,
        slot_already_consumed=True, slot_key='4th', slots_remaining=1)
    combat.turn_states = {**combat.turn_states, source_id: {'ready_action': ready, 'action_used': True}}
    await db.commit()


@pytest.mark.parametrize('root_kind', ['maneuver', 'ready'])
@pytest.mark.parametrize('saved', [False, True])
async def test_reaction_mover_save_resumes_root(client, db_session, maneuver_battle,
        monkeypatch, combat_server_dice, root_kind, saved):
    from tests.integration.test_reaction_move_indomitable_hazards import prepare_root
    session, combat, hero, ward, headers, _, _ = maneuver_battle
    url, endpoint, body, damage = await prepare_root(client, db_session, maneuver_battle, root_kind)
    combat.grid_data = {}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 1, 'y': 1}}
    await arm_banishment(db_session, session, combat, 'target', ward, monkeypatch)
    combat_server_dice(d20=[2, 20 if saved else 3])
    waiting = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_indomitable']
    reply = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    result = await client.post(url+'/reaction', headers=headers, json=reply)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert (ward.id in combat.entity_positions) is saved
    assert ward.class_resources['indomitable_remaining'] == 0
    assert not any(s.get(PENDING_MOVE) or s.get(FRAME) for s in combat.turn_states.values())
    if saved:
        assert combat.entity_positions[ward.id] == {'x': 3, 'y': 6}
    else:
        assert 'banished' in str(replay.json())


@pytest.mark.parametrize('caster_kind', ['enemy', 'character'])
@pytest.mark.parametrize('reenter,banish_root', [(False, False), (True, False), (True, True)])
async def test_nested_ready_passenger_save_preserves_parent(client, db_session, maneuver_battle,
        monkeypatch, combat_server_dice, caster_kind, reenter, banish_root):
    from tests.integration.test_ready_move_defenses import setup_chain
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, source, ready_actor, path, _ = await setup_chain(
        client, db_session, maneuver_battle, caster_kind=caster_kind, reenter=reenter)
    if banish_root:
        ward = hero
    await arm_banishment(db_session, session, combat, source, ward, monkeypatch)
    combat_server_dice(d20=[2, 3])
    waiting = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    reply = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    result = await client.post(url+'/reaction', headers=headers, json=reply)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert ward.id not in combat.entity_positions and 'grappled' not in ward.conditions
    assert ward.class_resources['indomitable_remaining'] == 0
    assert not any(s.get(PENDING_MOVE) or s.get(FRAME) for s in combat.turn_states.values())


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_choice_commit_fault_is_atomic(client, db_session, shield_battle, monkeypatch,
        combat_server_dice, combat_turn_intent, caster_kind, after_commit):
    from services import state_revision_service
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[2, 3, 3])
    url, body, source, prompt = await start(client, db_session, shield_battle, monkeypatch,
        combat_turn_intent, caster_kind=caster_kind)
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    commit = state_revision_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ready save response lost')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='ready save response lost'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    for obj in (ward, combat):
        await db_session.refresh(obj)
    assert ward.class_resources['indomitable_remaining'] == (0 if after_commit else 1)
    assert (ward.id not in combat.entity_positions) is after_commit
    retry = await client.post(url+'/reaction', headers=headers, json=answer)
    assert retry.status_code == 200 and not retry.json()['pending_movement'], retry.text
    assert (await client.post(url+'/move', headers=headers, json=body)).status_code == 200
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.class_resources['indomitable_remaining'] == 0 and ward.id not in combat.entity_positions
    assert FRAME not in combat.turn_states[source] and PENDING_MOVE not in combat.turn_states[ward.id]
