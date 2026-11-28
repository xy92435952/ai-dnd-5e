"""A paid boss miss and its Riposte share the saved enemy Shield continuation."""
from copy import deepcopy

import pytest

from services.combat_turn_state_service import get_turn_state
from services.enemy_shield_service import enemy_shield_payment_choice
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_battle_master_riposte import prepare
from tests.integration.test_enemy_riposte_weapon_absorb_303 import add_operators
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_incoming_attack_timing import incoming_battle, legendary_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['legendary-no-slot', 'legendary-counter-gwf', 'lair-automatic'])
async def test_enemy_shield_interrupts_a_boss_riposte_before_any_damage(
        client, db_session, legendary_battle, boss_window_intent, recorded_dice, mode):
    session, hero, combat, host, planner = legendary_battle
    await prepare(db_session, legendary_battle, level=3)
    observer, fighter, viewer = await add_operators(db_session, session, combat, hero)
    counter = mode == 'legendary-counter-gwf'
    lair = mode == 'lair-automatic'
    eligible = mode != 'legendary-no-slot'
    kind = 'lair' if lair else 'legendary'
    hero.fighting_style = 'Great Weapon Fighting' if counter else 'Defense'
    hero.feats = []
    hero.equipment = {'weapons': [{'name': 'Greatsword' if counter else 'Longsword', 'equipped': True}]}
    observer.spell_slots = {'3rd': int(counter)}
    enemy, = deepcopy(session.game_state['enemies'])
    enemy_id = enemy['id']
    if lair:
        enemy['lair_actions'] = [deepcopy(enemy['legendary_actions'][0])]
    enemy.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': int(eligible)}, equipment={}, class_resources={}, conditions=[])
    enemy['derived'].update(ac=15, resistances=[], damage_resistances=[])
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    forecast = {'d20': 13, 'attack_total': 18, 'hit': True, 'target_ac': 15}
    assert enemy_shield_payment_choice(session, combat, enemy, forecast) == (('1st', 1) if eligible else None)

    dice, rolls = recorded_dice
    dice(d20=[1, 13], damage=[1, 2, 6, 4] if counter else [6, 4])
    url = f'/game/combat/{session.id}'
    route = f'{url}/{kind}-action'
    command = await boss_window_intent(session.id, kind,
        {'source_id' if lair else 'actor_id': enemy_id, 'action_id': 'tail', 'target_id': hero.id}, declare=True)
    opening = await request(client, 'boss-riposte-shield-boss-start', route, host, command)
    assert opening['attack']['d20'] == 1 and not opening['attack']['hit']
    board = await request(client, 'boss-riposte-shield-fighter-board', url, fighter)
    prompt = board['turn_states'][hero.id]['pending_riposte']
    assert prompt['trigger'] == 'melee_attack_missed' and rolls == [(20, 1)]
    riposte = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': enemy_id,
        'reaction_type': 'riposte', 'pending_reaction_id': prompt['pending_reaction_id']}
    staged = await request(client, 'boss-riposte-shield-riposte-start', url + '/reaction', fighter, riposte)
    for obj in (session, combat, hero):
        await db_session.refresh(obj)
    live, = session.game_state['enemies']
    actual = (live['hp_current'], live['spell_slots'], bool(get_turn_state(combat, enemy_id).get('reaction_used')),
        bool(staged.get('pending_counterspell')), rolls)
    first_rolls = [(20, 1), (20, 13)]
    expected = (100 if eligible else 87, {'1st': 0}, eligible, counter,
        first_rolls if eligible else [*first_rolls, (8, 6), (8, 4)])
    assert actual == expected, ('Eligible NPC Shield was skipped during a paid boss Riposte.', mode, actual)
    assert hero.hp_current == 30 and hero.class_resources['superiority_dice_remaining'] == 2
    turn = get_turn_state(combat, hero.id)
    assert turn['reaction_used'] and turn['action_used'] and turn['bonus_action_used'] and turn['attacks_made'] == 2
    if lair:
        assert session.game_state['lair_action_used_round'] == combat.round_number
        assert live['legendary_action_uses_remaining'] == 3
    else:
        assert live['legendary_action_uses_remaining'] == 2

    if counter:
        effect = staged['reaction_effect']
        assert staged.get('pending_defense') and not staged.get('pending_damage')
        assert effect['damage'] is None and effect.get('damage_roll') is None and effect.get('riposte') is None
        assert effect['attack']['d20'] == 13 and effect['attack']['attack_total'] == 18
        held_parent = await request(client, 'boss-riposte-shield-boss-held', route, host, command)
        assert held_parent.get('pending_counterspell') and held_parent.get('pending_defense')
        assert not held_parent.get('pending_damage')
        assert held_parent['attack'] == opening['attack']
        assert await request(client, 'boss-riposte-shield-riposte-held', url + '/reaction', fighter, riposte) == staged
        board = await request(client, 'boss-riposte-shield-counter-board', url, viewer)
        shield = board['turn_states'][observer.id]['pending_spell_reaction']
        assert shield['caster_id'] == enemy_id and shield['spell_level'] == 1
        child = counter_choice(observer, combat, shield, 'counterspell', spell_slot_level=3)
        cleared = await request(client, 'boss-riposte-shield-counterspell', url + '/reaction', viewer, child)
        assert cleared.get('pending_save') and not cleared.get('pending_counterspell')
        assert not cleared.get('reaction_prompt')  # Weapon choice belongs to the fighter.
        assert rolls == [*first_rolls, (6, 1), (6, 2)]
        board = await request(client, 'boss-riposte-shield-weapon-board', url, fighter)
        weapon_prompt = board['turn_states'][hero.id]['pending_weapon_dice']
        assert [die['value'] for die in weapon_prompt['dice']] == [1, 2]
        pending_parent = await request(client, 'boss-riposte-shield-boss-weapon-held', route, host, command)
        assert pending_parent['attack'] == opening['attack']
        assert pending_parent.get('pending_save') and not pending_parent.get('pending_counterspell')
        weapon = {**riposte, 'pending_reaction_id': weapon_prompt['pending_reaction_id'],
            'reaction_type': 'gwf_reroll', 'gwf_dice': [1]}
        weapon_result = await request(client, 'boss-riposte-shield-weapon-retry', url + '/reaction', fighter, weapon)
        assert weapon_result['weapon_dice_choice']['rolls'] == [1, 6] and not weapon_result.get('pending_save')
        assert await request(client, 'boss-riposte-shield-weapon-replay', url + '/reaction', fighter, weapon) == weapon_result
        child_result = await request(client, 'boss-riposte-shield-counter-terminal', url + '/reaction', viewer, child)
        assert not child_result.get('pending_save') and not child_result.get('reaction_prompt')
        assert await request(client, 'boss-riposte-shield-counter-exact', url + '/reaction', viewer, child) == child_result
        assert rolls == [*first_rolls, (6, 1), (6, 2), (6, 6), (8, 4)]

    result = await request(client, 'boss-riposte-shield-riposte-terminal', url + '/reaction', fighter, riposte)
    root = await request(client, 'boss-riposte-shield-boss-terminal', route, host, command)
    assert root['attack'] == opening['attack']
    for receipt in (result, root):
        assert not any(receipt.get(key) for key in ('pending_save', 'pending_counterspell', 'pending_defense', 'pending_damage', 'reaction_prompt'))
    effect = result['reaction_effect']
    blocked = eligible and not counter
    damage = 0 if blocked else 14 if counter else 13
    assert effect['trigger_attack'] == opening['attack'] and effect['damage'] == damage
    attack = effect['attack']
    assert (attack['d20'], attack['attack_total'], attack['target_ac'], attack['hit']) == (13, 18, 20 if blocked else 15, not blocked)
    if eligible:
        shield = attack['defender_reaction']
        assert shield['counterspelled'] is counter and shield['hit_blocked'] is blocked
    assert effect.get('damage_roll') is None if blocked else effect['riposte']['total'] == 4

    end = await snapshot(db_session, session, combat, hero, observer)
    live, = session.game_state['enemies']
    assert live['hp_current'] == 100 - damage and ('shield_spell' in live['conditions']) is blocked
    assert observer.spell_slots == {'3rd': 0} and live['spell_slots'] == {'1st': 0}
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert planner.await_count == 0
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await request(client, 'boss-riposte-shield-boss-exact', route, host, command) == root
    assert await request(client, 'boss-riposte-shield-riposte-exact', url + '/reaction', fighter, riposte) == result
    assert await snapshot(db_session, session, combat, hero, observer) == end




@pytest.mark.parametrize('source', ['opportunity', 'ready'])
async def test_enemy_that_missed_with_a_reaction_cannot_shield_the_riposte(
        client, db_session, incoming_battle, recorded_dice, source):
    from tests.integration.test_movement_incoming_reactions import prepare as prepare_move
    from tests.integration.test_ready_incoming_reactions import prepare_ready

    session, hero, combat, host, planner = incoming_battle
    launch_move = prepare_move if source == 'opportunity' else prepare_ready
    movement = await launch_move(db_session, incoming_battle)
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['riposte']}
    enemy, = deepcopy(session.game_state['enemies'])
    enemy.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': 1}, equipment={}, class_resources={}, conditions=[])
    enemy['derived'].update(ac=15, resistances=[], damage_resistances=[])
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    forecast = {'d20': 11, 'attack_total': 18, 'hit': True, 'target_ac': 15}
    assert enemy_shield_payment_choice(session, combat, enemy, forecast) == ('1st', 1)

    dice, rolls = recorded_dice
    dice(d20=[1, 11], damage=[6, 4])
    url = f'/game/combat/{session.id}'
    first = await request(client, 'movement-riposte-shield-move-start', url + '/move', host, movement)
    prompt = first['reaction_prompt']
    assert first['pending_movement'] and prompt['trigger'] == 'melee_attack_missed'
    assert prompt['attack']['d20'] == 1 and rolls == [(20, 1)]
    await db_session.refresh(combat)
    assert get_turn_state(combat, enemy['id'])['reaction_used']
    assert enemy_shield_payment_choice(session, combat, enemy, forecast) is None
    riposte = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': enemy['id'],
        'reaction_type': 'riposte', 'pending_reaction_id': prompt['pending_reaction_id']}
    answer = await request(client, 'movement-riposte-shield-riposte', url + '/reaction', host, riposte)
    effect = answer['reaction_effect']
    assert effect['attack']['d20'] == 11 and effect['attack']['attack_total'] == 18
    assert effect['attack']['hit'] and effect['damage'] == 13 and not effect.get('enemy_shield')
    assert not any(answer.get(key) for key in ('pending_movement', 'pending_save', 'pending_counterspell'))
    terminal = await request(client, 'movement-riposte-shield-move-terminal', url + '/move', host, movement)
    assert terminal['movement_used'] == (2 if source == 'opportunity' else 1)
    assert terminal['entity_positions'][hero.id] == {'x': movement['to_x'], 'y': movement['to_y']}
    assert await request(client, 'movement-riposte-shield-move-exact', url + '/move', host, movement) == terminal
    assert await request(client, 'movement-riposte-shield-riposte-exact', url + '/reaction', host, riposte) == answer
    for actor in (session, combat, hero):
        await db_session.refresh(actor)
    live, = session.game_state['enemies']
    assert live['hp_current'] == 87 and live['spell_slots'] == {'1st': 1} and 'shield_spell' not in live['conditions']
    assert hero.class_resources['superiority_dice_remaining'] == 3 and get_turn_state(combat, hero.id)['reaction_used']
    assert rolls == [(20, 1), (20, 11), (8, 6), (10, 4)] and planner.await_count == 0
