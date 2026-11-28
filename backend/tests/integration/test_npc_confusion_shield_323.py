"""The target of a compulsory Confusion hit can be an NPC with Shield."""
import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('entry', ['end-turn', 'legacy-ai'])
@pytest.mark.parametrize('mode', ['no-slot', 'automatic', 'allow', 'counter', 'mundane', 'magical'])
async def test_confusion_random_melee_offers_npc_shield(client, db_session, fighter_battle,
        combat_turn_intent, recorded_dice, entry, mode):
    session, hero, combat, headers = fighter_battle
    ready = mode in {'allow', 'counter'}
    has_slot = mode not in {'no-slot', 'mundane', 'magical'}
    if ready:
        hero.char_class, hero.subclass, hero.level = 'Wizard', None, 5
        hero.known_spells = hero.prepared_spells = ['Counterspell']
        hero.spell_slots = {'3rd': 1}
        hero.class_resources = {}
    initial = session.game_state['enemies'][0]
    actor = {**initial, 'conditions': ['confused'], 'actions': [
        {'name': 'Club', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6',
            'damage_type': 'bludgeoning', 'reach': 5}],
        'condition_durations': confusion(8, target_id='other-guard', end_save_d20=16)}
    npc = {'id': 'other-guard', 'name': 'Other guard', 'hp_current': 40, 'conditions': [],
        'char_class': 'Wizard', 'level': 3, 'known_spells': ['Shield'], 'prepared_spells': ['Shield'],
        'derived': {'hp_max': 40, 'ac': 15, 'speed': 30}, 'spell_slots': {'1st': int(has_slot)},
        'class_resources': {}, 'equipment': {}}
    if mode in {'mundane', 'magical'}:
        actor['actions'][0]['magical'] = mode == 'magical'
        npc['resistances'] = ['nonmagical_bludgeoning']
    session.game_state = {**session.game_state, 'enemies': [actor, npc]}
    combat.turn_order = [*combat.turn_order, {'character_id': npc['id'], 'name': npc['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 4, 'y': 5},
        npc['id']: {'x': 7, 'y': 5}}
    if entry == 'legacy-ai':
        # The hero acts next so that the NPC spell has not already expired at its own start.
        combat.turn_order = [combat.turn_order[1], combat.turn_order[0], combat.turn_order[2]]
    await db_session.commit()

    queue, rolls = recorded_dice
    queue(d20=[12], damage=[4])
    path = '/ai-turn' if entry == 'legacy-ai' else '/end-turn'
    body = ({'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
        if entry == 'legacy-ai' else await combat_turn_intent(session.id))
    url = f'/game/combat/{session.id}'

    async def post(endpoint, data, status=200):
        response = await client.post(url + endpoint, json=data, headers=headers)
        assert response.status_code == status, response.text
        return response.json()

    reply = await post(path, body)
    selected = None
    if ready:
        prompt = reply.get('reaction_prompt')
        assert prompt and prompt['caster_id'] == npc['id'], reply
        assert prompt['spell_name'] == '护盾术' and prompt['reactor_character_id'] == hero.id
        assert reply['pending_counterspell'] and rolls == [(20, 12)]
        assert await post(path, body) == reply
        snapshot = await client.get(url, headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        persisted = snapshot.json()['turn_states'][hero.id]['pending_spell_reaction']
        assert persisted['pending_reaction_id'] == prompt['pending_reaction_id']
        await db_session.refresh(session)
        saved = next(row for row in session.game_state['enemies'] if row['id'] == npc['id'])
        assert saved['hp_current'] == 40 and saved['spell_slots'] == {'1st': 0}
        assert 'shield_spell' not in saved['conditions']
        await db_session.refresh(combat)
        assert get_turn_state(combat, npc['id'])['reaction_used']
        selected = counter_choice(hero, combat, prompt, 'counterspell' if mode == 'counter' else 'decline',
            **({'spell_slot_level': 3} if mode == 'counter' else {}))
        if mode == 'counter' and entry == 'end-turn':
            original_positions = combat.entity_positions
            combat.entity_positions = {**original_positions, npc['id']: {'x': 8, 'y': 5}}
            await db_session.commit()
            await post('/reaction', selected, status=409)
            await db_session.refresh(hero)
            await db_session.refresh(session)
            assert hero.spell_slots == {'3rd': 1} and rolls == [(20, 12)]
            still_paid = next(row for row in session.game_state['enemies'] if row['id'] == npc['id'])
            assert still_paid == saved
            combat.entity_positions = original_positions
            await db_session.commit()
        counter = await post('/reaction', selected)
        assert (counter.get('reaction_effect') or {}).get('counterspelled') is (mode == 'counter')
        await db_session.refresh(hero)
        assert hero.spell_slots == {'3rd': int(mode != 'counter')}
        assert await post('/reaction', selected) == counter
    await db_session.refresh(session)
    await db_session.refresh(combat)
    npc = next(row for row in session.game_state['enemies'] if row['id'] == npc['id'])
    logged = [row.dice_result['confusion_attack'] for row in await logs(db_session, session)
        if (row.dice_result or {}).get('confusion_attack')]
    assert len(logged) == 1
    attack, = logged
    assert attack['target_id'] == npc['id']
    assert attack['attack']['d20'] == 12 and attack['attack']['attack_total'] == 17
    blocked = mode in {'automatic', 'allow'}
    damage = 0 if blocked else 2 if mode == 'mundane' else 4
    assert (npc['hp_current'], attack['damage']) == (40 - damage, damage)
    assert (attack['attack']['target_ac'], attack['hit'], rolls) == (
        (20, False, [(20, 12)]) if blocked else (15, True, [(20, 12), (6, 4)]))
    assert npc['spell_slots'] == {'1st': 0}
    assert bool(get_turn_state(combat, npc['id']).get('reaction_used')) is has_slot
    assert ('shield_spell' in npc['conditions']) is blocked
    if selected or entry == 'end-turn':
        replay = await post(path, body)
        if selected:
            assert not replay.get('reaction_prompt') and replay['confusion_turn']['attack'] == attack
            assert await post(path, body) == replay
        else:
            assert replay == reply
