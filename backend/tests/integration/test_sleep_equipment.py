from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post, turn

pytestmark = pytest.mark.integration


@pytest.fixture
async def sleep_targets(db_session, spell_battle):
    session, caster, combat, headers, body = spell_battle
    caster.known_spells = caster.prepared_spells = ['Sleep']
    ward = Character(id=str(uuid4()), session_id=session.id, name='Ward', race='Human',
        char_class='Fighter', level=3, is_player=False, hp_current=7,
        ability_scores=caster.ability_scores, derived={'hp_max': 20, 'ac': 12},
        equipment={'gear': [{'name': 'Torch', 'held': True, 'quantity': 2}, {'name': 'Rope'}],
            'shield': {'name': 'Shield', 'equipped': True}})
    db_session.add(ward)
    enemy = {'id': 'target', 'name': 'Goblin', 'hp_current': 3, 'derived': {'hp_max': 3, 'ac': 10, 'subclass_effects': {'weapon_bond': True}},
        'equipment': {'weapons': [{'name': 'Dagger', 'equipped': True, 'instance_id': 'sleep-bound'},
            {'name': 'Dart', 'equipped': False, 'quantity': 4}]},
        'class_resources': {'weapon_bonds': [{'weapon_id': 'sleep-bound', 'name': 'Dagger'}]}}
    immune = {'id': 'immune', 'name': 'Skeleton', 'hp_current': 1, 'creature_type': 'undead',
        'equipment': {'weapons': [{'name': 'Club', 'equipped': True}]}, 'derived': {'hp_max': 1}}
    session.game_state = {**session.game_state, 'companion_ids': [ward.id], 'enemies': [enemy, immune]}
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 5, 'y': 6},
        'immune': {'x': 7, 'y': 5}}
    await db_session.commit()
    return session, caster, combat, headers, body, ward


@pytest.mark.parametrize('mode', ['confirm', 'direct', 'ai'])
async def test_sleep_drops_distinct_held_objects_once_and_preserves_packed_items(
        client, db_session, sleep_targets, combat_server_dice, monkeypatch, mode):
    session, caster, combat, headers, body, ward = sleep_targets
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[20], damage=[2])
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    command = {**body, 'spell_name': 'Sleep', 'aoe_center': '6_5'}
    if mode == 'confirm':
        proposal = await post(client, url, headers, 'spell-roll', command)
        path, command = 'spell-confirm', {'pending_spell_id': proposal['pending_spell_id']}
    elif mode == 'ai':
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={
            'action_type': 'spell', 'action_name': 'Sleep', 'target_id': 'target',
            'spell_level': 1, 'aoe_center': '6_5', '_planned': True}))
        control = f'/game/sessions/{session.id}/characters/{caster.id}'
        await post(client, control, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        path, command = 'ai-turn', turn(combat)
    else:
        path = 'spell'
    cast = await post(client, url, headers, path, command)
    if mode != 'ai':
        assert cast['dice_detail']['sleep_pool'] == 10
    await db_session.refresh(session)
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    enemy, immune = session.game_state['enemies']
    assert all('unconscious' in target and 'prone' in target for target in (enemy['conditions'], ward.conditions))
    assert immune['equipment']['weapons'][0]['equipped']
    items = session.game_state.get('ground_items', [])
    assert {entry['item']['name'] for entry in items} == {'Dagger', 'Torch'}
    assert len(items) == 2 and all(entry['source'] == 'unconscious' for entry in items)
    by_name = {entry['item']['name']: entry for entry in items}
    assert by_name['Dagger']['item']['instance_id'] == 'sleep-bound'
    assert by_name['Dagger']['position'] == {'x': 6, 'y': 5}
    assert by_name['Torch']['position'] == {'x': 5, 'y': 6}
    assert all(not entry['item']['held'] and not entry['item']['equipped'] for entry in items)
    assert enemy['equipment']['weapons'] == [{'name': 'Dart', 'equipped': False, 'quantity': 4}]
    assert ward.equipment['gear'] == [
        {'name': 'Torch', 'held': False, 'equipped': False, 'quantity': 1}, {'name': 'Rope'}]
    assert ward.equipment['shield']['equipped']
    assert caster.spell_slots == {'1st': 2}
    if mode == 'ai':
        control = f'/game/sessions/{session.id}/characters/{caster.id}'
        await post(client, control, headers, 'controller', {'kind': 'human'})
    view = (await client.get(url, headers=headers)).json()
    assert {item['name'] for item in view['ground_items']} == {'Dagger', 'Torch'}
    assert all(set(item) == {'id', 'item_id', 'name', 'category', 'position'} for item in view['ground_items'])
    if mode != 'ai':
        assert await post(client, url, headers, path, command) == cast
        await db_session.refresh(session)
        assert session.game_state['ground_items'] == items


async def test_wake_requires_physical_contact_and_does_not_pick_up_a_sleepers_items(
        client, db_session, sleep_targets):
    session, caster, combat, headers, _, ward = sleep_targets
    ward.conditions = ['unconscious', 'prone']
    ward.condition_durations = {'unconscious': 10, 'magical_sleep': {'source_id': 'target'}}
    movement = turn(combat)
    command = {**movement, 'entity_id': caster.id, 'target_id': ward.id,
        'request_id': str(uuid4()), 'action_text': '协助'}
    url = f'/game/combat/{session.id}'
    for new_position, grid in [
        ({'x': 5, 'y': 6, 'z': 6}, {}),
        ({'x': 6, 'y': 6}, {'5_6': 'wall', '6_5': 'wall'}),
    ]:
        combat.entity_positions = {**combat.entity_positions, ward.id: new_position}
        combat.grid_data = grid
        await db_session.commit()
        declined = await client.post(url+'/action', headers=headers, json=command)
        assert declined.status_code == 400, declined.text
        await db_session.refresh(combat)
        await db_session.refresh(ward)
        assert not get_turn_state(combat, caster.id)['action_used'] and 'unconscious' in ward.conditions
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 5, 'y': 6, 'z': 5}}
    combat.grid_data = {}
    await db_session.commit()
    items = deepcopy(ward.equipment)
    result = await post(client, url, headers, 'action', command)
    assert result['action'] == 'wake'
    assert await post(client, url, headers, 'action', command) == result
    await db_session.refresh(ward)
    assert ward.conditions == ['prone'] and not ward.condition_durations
    assert ward.equipment == items



async def test_sleep_drops_and_spell_payment_roll_back_together_if_ledger_write_fails(
        client, db_session, sleep_targets, combat_server_dice, monkeypatch):
    from services import combat_held_item_service as items

    session, caster, combat, headers, body, ward = sleep_targets
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[20], damage=[2])
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    proposal = await post(client, url, headers, 'spell-roll', {**body, 'spell_name': 'Sleep', 'aoe_center': '6_5'})
    pending = {'pending_spell_id': proposal['pending_spell_id']}
    original_drop = items.drop_held_item

    def fail_second_drop(*, entity, **kwargs):
        if isinstance(entity, Character):
            raise RuntimeError('test interruption after first sleep drop')
        return original_drop(entity=entity, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(items, 'drop_held_item', fail_second_drop)
        with pytest.raises(RuntimeError, match='test interruption after first sleep drop'):
            await client.post(url+'/spell-confirm', headers=headers, json=pending)
    for obj in (session, caster, ward, combat):
        await db_session.refresh(obj)
    assert not session.game_state.get('ground_items')
    assert caster.spell_slots == {'1st': 3}
    assert not get_turn_state(combat, caster.id)['action_used']
    assert 'unconscious' not in (ward.conditions or [])
    assert 'unconscious' not in session.game_state['enemies'][0].get('conditions', [])
    result = await post(client, url, headers, 'spell-confirm', pending)
    assert await post(client, url, headers, 'spell-confirm', pending) == result
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert len(session.game_state['ground_items']) == 2 and caster.spell_slots == {'1st': 2}


async def test_waking_a_sleeping_opponent_has_its_own_replayable_action(client, db_session, sleep_targets):
    session, caster, combat, headers, _, ward = sleep_targets
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(conditions=['unconscious', 'prone'], condition_durations={
        'unconscious': 10, 'magical_sleep': {'source_id': caster.id, 'spell_name': 'Sleep'}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 6, 'y': 5},
        ward.id: {'x': 5, 'y': 6}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    intent = {**turn(combat), 'request_id': str(uuid4()), 'target_id': 'target', 'action_text': '唤醒'}
    # A selected creature can have awakened since the public board was read.
    # That request must neither attack it nor become an ordinary Help action.
    for override, code in (
        ({'target_id': ward.id}, 409),
        ({'entity_id': 'target'}, 403),
        ({'combat_id': 'wrong-battle'}, 409),
        ({'expected_turn_token': None}, 422),
    ):
        rejected = await client.post(url+'/action', headers=headers, json={**intent, **override})
        assert rejected.status_code == code, rejected.text
    for obj in (session, combat):
        await db_session.refresh(obj)
    assert not get_turn_state(combat, caster.id)['action_used']
    assert 'unconscious' in session.game_state['enemies'][0]['conditions']

    result = await post(client, url, headers, 'action', intent)
    assert result['action'] == 'wake' and result['target_state']['conditions'] == ['prone']
    assert result['turn_state']['action_used'] and result.get('attack_result') is None
    assert await post(client, url, headers, 'action', intent) == result
    await db_session.refresh(session)
    await db_session.refresh(combat)
    enemy = session.game_state['enemies'][0]
    assert enemy['conditions'] == ['prone'] and not enemy['condition_durations']
    assert not get_turn_state(combat, 'target').get('being_helped')
    stale = await client.post(url+'/action', headers=headers, json={**intent, 'request_id': str(uuid4())})
    assert stale.status_code == 409
