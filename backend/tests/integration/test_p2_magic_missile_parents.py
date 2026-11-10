"""Independent P2 parent boundaries; enemy/legacy Ready are trusted saved frames."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_ready_action_service import build_ready_spell_payload
from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start, choice  # noqa: F401
from tests.integration.test_magic_missile_shield import missile_battle  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


def shared_die(monkeypatch, value=2):
    calls = []

    def roll(low, high):
        calls.append((low, high))
        assert calls == [(1, 4)], 'The saved cast must roll one shared d4 only'
        return value

    monkeypatch.setattr('services.dnd_dice.random.randint', roll)
    return calls


async def test_enemy_ready_restores_allocated_darts_through_second_target_shield(
        client, db_session, missile_battle, monkeypatch):
    session, caster, combat, headers, _, mover = missile_battle
    caster.hp_current = 100
    caster.derived = {**caster.derived, 'hp_max': 100}
    mover.known_spells = []
    allocation = [mover.id, caster.id, mover.id]
    # Enemies have no public Ready declaration endpoint. This models an already
    # paid v2 payload, then exercises the real movement/reaction parent routes.
    ready = build_ready_spell_payload(actor_id='target', actor_name='Ready missile mage',
        target_id=mover.id, target_name=mover.name, spell_name='魔法飞弹', spell_level=1,
        trigger_match='any_movement', slot_already_consumed=True,
        slot_key='1st', slots_remaining=1)
    ready.update(character_level=5, _release_target_ids=allocation)
    enemy = {'id': 'target', 'name': 'Ready missile mage', 'hp_current': 100, 'level': 5,
        'known_spells': ['魔法飞弹'], 'spell_slots': {'1st': 1},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 14}, 'conditions': [],
        'concentration': build_ready_spell_concentration_name('魔法飞弹')}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    combat.turn_states = {**(combat.turn_states or {}),
        'target': {'action_used': True, 'ready_action': ready}}
    combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 8, 'y': 5},
        'target': {'x': 5, 'y': 6}}
    await db_session.commit()
    calls = shared_die(monkeypatch)
    url = f'/game/combat/{session.id}'
    movement = {'entity_id': mover.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    waiting = await client.post(url+'/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    assert waiting.json()['reaction_prompt']['reactor_character_id'] == caster.id
    await refresh(db_session, caster, mover)
    assert caster.hp_current == mover.hp_current == 100 and calls == []
    public = (await client.get(url, headers=headers)).json()
    prompt = public['turn_states'][caster.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'magic_missile'
    answer = choice(caster, combat, prompt, 'shield')
    response = await client.post(url+'/reaction', headers=headers, json=answer)
    assert response.status_code == 200, response.text
    finished = await client.post(url+'/move', headers=headers, json=movement)
    assert finished.status_code == 200 and not finished.json().get('pending_movement'), finished.text
    outcome = finished.json()['ready_action_results'][0]
    assert outcome['actor_id'] == 'target' and outcome['damage'] == 6
    assert {r['target_id']: r['damage'] for r in outcome['target_results']} == {mover.id: 6, caster.id: 0}
    assert [r['target_id'] for r in outcome['dice_detail']['missiles']] == allocation
    assert [r['damage'] for r in outcome['dice_detail']['missiles']] == [3, 0, 3]
    assert calls == [(1, 4)]
    await refresh(db_session, session, caster, mover, combat)
    assert mover.hp_current == 94 and caster.hp_current == 100
    assert caster.spell_slots['1st'] == 2
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert session.game_state['enemies'][0].get('concentration') is None
    assert combat.turn_states['target']['reaction_used']
    assert combat.entity_positions[mover.id] == {'x': 7, 'y': 5}
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == response.json()
    assert (await client.post(url+'/move', headers=headers, json=movement)).json() == finished.json()


async def test_initial_counterspell_pause_keeps_all_allocations_and_one_paid_cast(
        client, db_session, missile_battle, monkeypatch):
    session, caster, combat, headers, body, reactor = missile_battle
    reactor.known_spells = reactor.prepared_spells = ['Counterspell']
    reactor.spell_slots = {'3rd': 2}
    set_character_control(session, reactor, user_id=caster.user_id)
    allocation = ['target', reactor.id, 'target']
    body['target_ids'] = allocation
    await db_session.commit()
    calls = shared_die(monkeypatch)
    url, command, waiting = await start(client, missile_battle)
    assert waiting.get('pending_save') and calls == []
    await refresh(db_session, caster, combat)
    saved = combat.turn_states[caster.id]['pending_spell']
    assert saved['cast_costs_paid'] and caster.spell_slots['1st'] == 2
    assert saved['magic_missile_plan']['dart_target_ids'] == allocation
    assert not saved.get('missile_sequence')
    public = await client.get(url, headers=headers)
    assert public.status_code == 200 and 'magic_missile_plan' not in public.text
    prompt = public.json()['turn_states'][reactor.id]['pending_spell_reaction']
    answer = {'character_id': reactor.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    response = await client.post(url+'/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and not response.json().get('pending_save'), response.text
    result = response.json()
    assert result['damage'] == 9
    assert [r['target_id'] for r in result['dice_detail']['missiles']] == allocation
    assert {r['target_id']: r['damage'] for r in result['target_results']} == {'target': 6, reactor.id: 3}
    await refresh(db_session, session, caster, reactor, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 94 and reactor.hp_current == 97
    assert caster.spell_slots['1st'] == 2 and reactor.spell_slots == {'3rd': 2}
    assert not combat.turn_states[reactor.id].get('reaction_used')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == result
    parent = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert parent.status_code == 200 and parent.json()['damage'] == 9
    assert parent.json()['dice_detail']['missiles'] == result['dice_detail']['missiles']
    assert calls == [(1, 4)]


async def test_legacy_paid_ready_without_v2_marker_keeps_its_original_damage_policy(
        client, db_session, missile_battle, combat_turn_intent, monkeypatch):
    session, caster, combat, headers, _, mover = missile_battle
    mover.known_spells = []
    combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell', 'target_id': mover.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': '魔法飞弹', 'spell_level': 1,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert declared.status_code == 200, declared.text
    await refresh(db_session, caster, combat)
    assert caster.spell_slots['1st'] == 2
    states = deepcopy(combat.turn_states)
    # Trusted historical-fixture conversion only: a pre-v2 paid Ready lacked
    # this marker. No user downgrade endpoint or catalog-derived migration.
    assert states[caster.id]['ready_action'].pop('magic_missile_policy')['version'] == 2
    combat.turn_states = states
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    await db_session.refresh(combat)
    values = iter([1, 2, 4])
    calls = []

    def roll(low, high):
        calls.append((low, high))
        assert (low, high) == (1, 4)
        return next(values)

    monkeypatch.setattr('services.dnd_dice.random.randint', roll)
    movement = {'entity_id': mover.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    finished = await post_with_ready_release(client, url, '/move', headers=headers, json=movement)
    assert finished.status_code == 200 and not finished.json().get('pending_movement'), finished.text
    outcome = finished.json()['ready_action_results'][0]
    assert outcome['damage'] == 10 and 'missiles' not in outcome['dice_detail']
    assert outcome['dice_detail']['base_roll']['rolls'] == [1, 2, 4]
    assert calls == [(1, 4)] * 3
    await refresh(db_session, caster, mover, combat)
    assert mover.hp_current == 90 and caster.spell_slots['1st'] == 2
    assert caster.concentration is None and combat.turn_states[caster.id]['reaction_used']
    assert (await client.post(url+'/move', headers=headers, json=movement)).json() == finished.json()
