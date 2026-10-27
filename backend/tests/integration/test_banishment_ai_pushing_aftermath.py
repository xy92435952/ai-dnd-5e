"""A paid AI push triggers a human Ready move and its saved ray injury."""
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from services.combat_ready_action_service import build_ready_spell_payload, build_ready_move_payload
from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
from tests.integration.test_ai_pushing import setup_push, maneuver_battle, trip_battle, battle  # noqa: F401
from tests.integration.test_reaction_move_defenses import answer
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.ready_trigger_helpers import release_saved_ready

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('who', ['hero', 'actor'])
async def test_paid_ai_push_keeps_original_plan_through_absent_passenger_save(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, who):
    session, combat, hero, actor, headers, *_ = maneuver_battle
    url, root, decision, plan = await setup_push(db_session, maneuver_battle, monkeypatch)
    hero.level, hero.subclass = 13, 'Champion'
    hero.derived = {**calc_derived('Fighter', 13, hero.ability_scores, 'Champion'), 'hp_max': 100, 'ac': 10}
    hero.hp_current, hero.concentration = 100, 'Bless'
    hero.class_resources = {'indomitable_remaining': 2}
    hero.known_spells = []
    hero.conditions, hero.condition_durations = [], {}
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 9, 'y': 7},
        'ready-mage': {'x': 1, 'y': 1}}
    name = '灼热射线'
    caster = {'id': 'ready-mage', 'name': 'Prepared mage', 'level': 5, 'hp_current': 100,
        'derived': {'hp_max': 100, 'ac': 12, 'spell_attack_bonus': 7, 'spell_save_dc': 13},
        'conditions': [], 'class_resources': {}, 'known_spells': [name], 'spell_slots': {'2nd': 1},
        'concentration': build_ready_spell_concentration_name(name)}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], caster]}
    ready = build_ready_spell_payload(actor_id=caster['id'], actor_name=caster['name'], target_id=hero.id,
        target_name=hero.name, spell_name=name, spell_level=2, slot_already_consumed=True,
        slot_key='2nd', slots_remaining=1)
    ready['character_level'] = 5
    combat.turn_states = {**combat.turn_states, caster['id']: {'action_used': True, 'ready_action': ready},
        hero.id: {**combat.turn_states[hero.id], 'action_used': True, 'reaction_used': False,
            'ready_action': build_ready_move_payload(actor_id=hero.id, actor_name=hero.name,
                target_id='target', target_name='Enemy', move_from={'x': 9, 'y': 7},
                move_to={'x': 8, 'y': 7}, move_distance=1)}}
    combat.turn_order = [*combat.turn_order, {'character_id': caster['id'], 'is_enemy': True}]
    await db_session.commit()
    combat_server_dice(d20=[15, 15, 1], damage=[3])
    first = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    combat_server_dice(d20=[15, 1], damage=[3])
    paid = await release_saved_ready(client, url, headers)
    assert paid.status_code == 200 and paid.json()['pending_save'], paid.text
    for entity in (hero, actor, combat, session):
        await db_session.refresh(entity)
    pending = deepcopy(combat.turn_states[hero.id]['pending_indomitable'])
    assert pending['continuation']['source'] == 'ray_spell'
    hp = hero.hp_current, next(e['hp_current'] for e in session.game_state['enemies'] if e['id'] == 'target')
    assert hp == (94, 79)
    absent = hero if who == 'hero' else actor
    await mark_absent(db_session, session, combat, absent)
    await remove_position(db_session, combat, absent.id)
    if who == 'hero':
        hero.concentration = 'Web'
        await db_session.commit()
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    else:
        combat_server_dice(d20=[15], damage=[3])
    choice = answer(combat, hero, pending, 'indomitable' if who == 'hero' else 'decline')
    closed = await client.post(url+'/reaction', headers=headers, json=choice)
    assert closed.status_code == 200 and not closed.json()['pending_save'] and closed.json()['ai_turn_resumable'], closed.text
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    completed = await client.post(url+'/ai-turn', headers=headers, json=root)
    assert completed.status_code == 200 and completed.json()['damage'] == 21, completed.text
    assert decision.await_count == 1
    assert (await client.post(url+'/ai-turn', headers=headers, json=root)).status_code == 409
    old = await client.post(url+'/reaction', headers=headers, json=choice)
    assert old.status_code == 200 and not old.json()['pending_save'], old.text
    for entity in (hero, actor, combat, session):
        await db_session.refresh(entity)
    assert hero.hp_current == hp[0] - (12 if who == 'actor' else 0)
    assert next(e['hp_current'] for e in session.game_state['enemies'] if e['id'] == 'target') == hp[1]
    assert hero.concentration == ('Web' if who == 'hero' else None)
    assert hero.class_resources['indomitable_remaining'] == 2
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert absent.id not in combat.entity_positions
    assert all(not state.get('pending_movement_continuation') for state in combat.turn_states.values())
