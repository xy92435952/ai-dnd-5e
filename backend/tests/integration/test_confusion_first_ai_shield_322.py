"""A saved first AI turn still uses Shield for its forced Confusion hit."""
import pytest

from services import dnd_dice

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_weapon_shield_counterspell_186 import ordered_counters, recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['shield', 'decline', 'no-slot', 'processed', 'counter-counter', 'allow-counter'])
async def test_saved_first_confused_ai_turn_can_wait_for_shield(
        client, db_session, fighter_battle, recorded_dice, monkeypatch, mode):
    session, ward, combat, headers = fighter_battle
    ward.char_class, ward.subclass = 'Wizard', None
    ward.derived = {**ward.derived, 'ac': 15, 'hp_max': 40}
    ward.hp_current = 36 if mode == 'processed' else 40
    ward.known_spells = ward.prepared_spells = ['Shield']
    ward.spell_slots = {'1st': 0 if mode == 'no-slot' else 1}
    ward.class_resources = {}
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'actions': [
        {'name': 'Club', 'type': 'melee', 'attack_bonus': 5, 'damage': '1d6',
            'damage_type': 'bludgeoning', 'reach': 5}],
        'condition_durations': confusion(8, target_id=ward.id, end_save_d20=16)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = list(reversed(combat.turn_order))
    token = turn_token(combat)
    if mode == 'processed':
        save_turn_state(combat, enemy['id'], {**get_turn_state(combat, enemy['id']),
            'confusion_turn': {'type': 'confusion_turn_start', 'condition': 'confused',
                'roll': 8, 'outcome': 'random_melee_attack', 'turn_token': token,
                'attack': {'type': 'confusion_random_melee_attack', 'applied': True, 'hit': True,
                    'target_id': ward.id, 'damage': 4}}})
    await db_session.commit()
    peer = await ordered_counters(db_session, session, combat, ward) if mode in {'counter-counter', 'allow-counter'} else None
    queue, rolls = recorded_dice
    queue(d20=[12], damage=[4])
    original_die = dnd_dice.random.randint

    def deterministic_die(low, high):
        if high == 10:
            rolls.append((10, 8))
            return 8
        return original_die(low, high)

    monkeypatch.setattr(dnd_dice.random, 'randint', deterministic_die)
    base = f'/game/combat/{session.id}'
    command = {'combat_id': combat.id, 'expected_turn_token': token}

    async def post(path, data):
        reply = await client.post(base + path, headers=headers, json=data)
        assert reply.status_code == 200, reply.text
        return reply.json()

    opened = await post('/ai-turn', command)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    if mode in {'no-slot', 'processed'}:
        assert not opened.get('reaction_prompt') and ward.hp_current == 36
        assert turn_token(combat) == f'1:1:{ward.id}'
        assert [roll for roll in rolls if roll[0] != 10] == ([(20, 12), (6, 4)] if mode == 'no-slot' else [])
        return
    trigger = opened.get('reaction_prompt')
    assert trigger and ward.hp_current == 40 and turn_token(combat) == token, (
        trigger, ward.hp_current, turn_token(combat), rolls)
    assert trigger['resolution_stage'] == 'before_hit_confirmation'
    assert opened['next_turn_index'] == 0 and rolls == [(20, 12)]
    assert await post('/ai-turn', command) == opened
    assert not any((log.dice_result or {}).get('type') == 'confusion_end_save' for log in await logs(db_session, session))
    use_shield = mode != 'decline'
    selected = {'character_id': ward.id, 'combat_id': combat.id, 'pending_reaction_id': trigger['pending_reaction_id'],
        'target_id': enemy['id'], 'reaction_type': 'shield' if use_shield else 'decline',
        **({'spell_slot_level': 1} if use_shield else {})}
    invalid = await client.post(base + '/reaction', headers=headers, json={**selected, 'target_id': ward.id})
    assert invalid.status_code == 409, invalid.text
    await db_session.refresh(ward)
    assert ward.hp_current == 40 and ward.spell_slots['1st'] == 1 and rolls == [(20, 12)]
    paid = await post('/reaction', selected)
    counter = None
    if peer:
        counter_prompt = paid['reaction_prompt']
        assert paid['pending_counterspell'] and counter_prompt['caster_id'] == 'move-counter'
        await db_session.refresh(combat)
        await db_session.refresh(ward)
        assert turn_token(combat) == token and ward.hp_current == 40 and ward.spell_slots['1st'] == 0
        assert rolls == [(20, 12)] and 'shield_spell' not in ward.conditions
        assert (await post('/ai-turn', command))['reaction_prompt'] == counter_prompt
        assert await post('/reaction', selected) == paid
        defend = mode == 'counter-counter'
        counter = counter_choice(peer, combat, counter_prompt, 'counterspell' if defend else 'decline',
            **({'spell_slot_level': 4} if defend else {}))
        done = await post('/reaction', counter)
        await db_session.refresh(peer)
        assert peer.spell_slots['4th'] == (0 if defend else 1)
    else:
        done = paid
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    blocked = mode in {'shield', 'counter-counter'}
    assert done['reaction_effect']['hit_blocked'] is blocked
    assert ward.hp_current == (40 if blocked else 36) and ward.spell_slots['1st'] == (0 if use_shield else 1)
    # The next actual turn belongs to the ward; that start expires a resolved Shield.
    assert 'shield_spell' not in ward.conditions
    assert turn_token(combat) == f'1:1:{ward.id}' and not get_turn_state(combat, ward.id).get('reaction_used')
    replay = await post('/ai-turn', command)
    assert replay['next_turn_index'] == 1 and replay['round_number'] == 1 and not replay.get('reaction_prompt')
    assert replay['confusion_turn']['attack']['hit'] is (not blocked)
    assert replay['confusion_turn']['attack']['attack']['attack_total'] == 17
    assert replay['confusion_end_save'] == done['confusion_end_save']
    assert replay['confusion_end_save']['save']['d20'] == 16
    assert await post('/ai-turn', command) == replay
    if counter:
        assert await post('/reaction', counter) == done
        assert (await post('/reaction', selected))['confusion_end_save'] == done['confusion_end_save']
    else:
        assert await post('/reaction', selected) == done
    assert rolls == ([(20, 12)] if blocked else [(20, 12), (6, 4)])
    logged = await logs(db_session, session)
    assert sum(bool((log.dice_result or {}).get('confusion_attack')) for log in logged) == 1
    assert sum((log.dice_result or {}).get('type') == 'confusion_end_save' for log in logged) == 1
