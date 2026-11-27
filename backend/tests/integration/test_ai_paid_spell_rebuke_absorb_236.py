"""The original enemy spell is paid before its target's Rebuke and Absorb chain."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import choice as hit_choice, shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration

SPELLS = {
    'single': ('火焰射线', 0, [15], [3, 3], [(20, 15), (10, 3), (10, 3)], (94, 100)),
    'acid': ('酸液飞溅', 0, [1, 2], [2, 3], [(20, 1), (20, 2), (6, 2), (6, 3)], (95, 95)),
    'missile': ('魔法飞弹', 1, [], [3], [(4, 3)], (92, 96)),
    'area': ('闪电箭', 3, [4, 17], [3] * 8, [(20, 4), (20, 17)] + [(6, 3)] * 8, (76, 88)),
}


async def prepare(case, client, db, shield_battle, recorded_dice, monkeypatch, *, mode='counter-absorb'):
    from services import ai_combat_agent

    session, hero, combat, host, _, ward = shield_battle
    spell, level, attacks, damage, original_rolls, paid_hp = SPELLS[case]
    observer, guest = (None, None)
    eligible = mode != 'exhausted'
    queue, rolls = recorded_dice
    hero.known_spells = hero.prepared_spells = ['Hellish Rebuke']
    hero.cantrips = []
    hero.spell_slots = {'1st': 2}
    hero.hp_current, ward.hp_current = 100, 100
    hero.derived = {**hero.derived, 'hp_max': 100}
    hero.class_resources, ward.class_resources = {'indomitable_remaining': 0}, {}
    hero.equipment, ward.equipment = {}, {}
    ward.known_spells = ward.prepared_spells = []
    ward.spell_slots = {}
    source = 'target'
    paid_slots = {'1st': int(eligible)}
    opening_slots = dict(paid_slots)
    if level == 3:
        opening_slots['3rd'], paid_slots['3rd'] = 1, 0
    elif level == 1:
        opening_slots['1st'] += 1
    enemy = {'id': source, 'name': 'Enemy paid spell mage', 'hp_current': 100,
        'level': 5, 'char_class': 'Wizard', 'equipment': {'gear': ['Component Pouch']},
        'ability_scores': {'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        'known_spells': [spell, 'Absorb Elements'], 'prepared_spells': [spell, 'Absorb Elements'],
        'spell_slots': opening_slots, 'conditions': [], 'condition_durations': {},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15, 'spell_attack_bonus': 6,
                    'spell_ability': 'int'}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [{'character_id': source, 'is_enemy': True},
        {'character_id': hero.id, 'is_player': True}, {'character_id': ward.id, 'is_player': True}]
    combat.entity_positions = {source: {'x': 2, 'y': 5}, hero.id: {'x': 4 if case == 'area' else 6, 'y': 5},
        ward.id: {'x': 6 if case == 'area' else 7, 'y': 5}}
    if mode in {'decline-both', 'counter-absorb'}:
        observer, guest = await add_counter_guest(db, session, combat, hero, position=5)
        combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 5, 'y': 7}}
        set_character_control(session, ward, user_id=hero.user_id)
    command = {'action_type': 'spell', 'action_name': spell, 'spell_level': level,
        'target_id': hero.id, '_planned': True}
    if case == 'acid':
        command['_acid_targets'] = [hero.id, ward.id]
    elif case == 'missile':
        command['_missile_targets'] = [hero.id, ward.id, hero.id]
    elif case == 'area':
        command.update(aoe_center='5_5', area_include_origin=False)
    plan = AsyncMock(return_value=command)
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    await db.commit()
    queue(d20=attacks, damage=damage)
    url = f'/game/combat/{session.id}'
    ai_request = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    label = f'{case}-paid-{mode}'
    original = await request(client, label + '-ai', url + '/ai-turn', host, ai_request)
    original_counter = None
    if original.get('pending_counterspell'):
        assert observer is not None and not rolls
        actor_view = await request(client, label + '-original-counter-board', url, guest)
        prompt = actor_view['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == source and prompt['spell_level'] == level
        original_counter = choice(observer, combat, prompt, 'decline')
        original = await request(client, label + '-original-counter', url + '/reaction', guest, original_counter)
    await refresh(db, session, combat, hero, ward)
    assert (hero.hp_current, ward.hp_current) == paid_hp, (original, rolls)
    assert rolls == original_rolls
    assert next(e for e in session.game_state['enemies'] if e['id'] == source)['spell_slots'] == paid_slots
    assert not get_turn_state(combat, source).get('reaction_used')
    board = await request(client, label + '-injured-board', url, host)
    incoming = board['turn_states'][hero.id]['pending_attack_reaction']
    assert incoming['resolution_stage'] == 'after_damage' and incoming['attacker_id'] == source
    assert any(option['type'] == 'hellish_rebuke' for option in incoming['options'])
    return (url, ai_request, hit_choice(hero, combat, incoming, 'hellish_rebuke'), observer,
        {'session': session, 'combat': combat, 'hero': hero, 'ward': ward, 'host': host,
         'guest_headers': guest, 'source': source, 'plan': plan, 'original_rolls': list(rolls),
         'paid_hp': paid_hp, 'paid_slots': paid_slots, 'original_counter': original_counter,
         'original': original})


def assert_spell_facts(case, response, hero_id, ward_id):
    dice = response['dice_result']['dice']
    assert dice['base_roll']['rolls'] == SPELLS[case][3]
    if case == 'single':
        assert response['attack_result']['d20'] == 15
        assert response['target_id'] == hero_id and response['damage'] == 6
        return
    rows = response['target_results']
    assert [row['target_id'] for row in rows] == [hero_id, ward_id]
    expected = {'acid': [5, 5], 'missile': [8, 4], 'area': [24, 12]}
    assert [row['damage'] for row in rows] == expected[case]
    if case == 'missile':
        assert [(row['index'], row['target_id'], row['damage']) for row in dice['missiles']] == [
            (1, hero_id, 4), (2, ward_id, 4), (3, hero_id, 4)]
    else:
        assert [row['save']['d20'] for row in rows] == ([1, 2] if case == 'acid' else [4, 17])


CASES = [
    (case, mode)
    for case, interactive in [('single', 'decline-both'), ('acid', 'counter-absorb'),
                              ('missile', 'decline-both'), ('area', 'counter-absorb')]
    for mode in ('automatic', interactive)
] + [('single', 'exhausted')]


@pytest.mark.parametrize('case,mode', CASES, ids=[f'{case}-{mode}' for case, mode in CASES])
async def test_paid_enemy_spell_rebuke_keeps_the_original_damage_and_absorb(
        client, db_session, shield_battle, recorded_dice, monkeypatch, case, mode):
    url, ai_request, rebuke, observer, initial = await prepare(case, client, db_session,
        shield_battle, recorded_dice, monkeypatch, mode=mode)
    session, combat, hero, ward, host, guest = (initial[key] for key in
        ('session', 'combat', 'hero', 'ward', 'host', 'guest_headers'))
    source, plan = initial['source'], initial['plan']
    label = f'{case}-rebuke-absorb-{mode}'
    queue, rolls = recorded_dice
    queue(d20=[1], damage=[3, 4])
    waiting = await request(client, label + '-rebuke', url + '/reaction', host, rebuke)
    prior_counter = None
    if observer:
        assert waiting.get('pending_counterspell') and rolls == initial['original_rolls']
        first = await guest_prompt(client, label + '-rebuke-board', url, guest, observer, hero.id)
        prior_counter = choice(observer, combat, first, 'decline')
        waiting = await request(client, label + '-rebuke-counter', url + '/reaction', guest, prior_counter)

    expected_rolls = [*initial['original_rolls'], (10, 3), (10, 4), (20, 1)]
    await refresh(db_session, session, combat, hero, ward)
    assert rolls == expected_rolls and plan.await_count == 1
    assert (hero.hp_current, ward.hp_current) == initial['paid_hp']
    assert hero.spell_slots == {'1st': 1}
    enemy, = session.game_state['enemies']
    assert not enemy['spell_slots']['1st'], {'hp': enemy['hp_current'], 'slots': enemy['spell_slots']}
    assert bool(get_turn_state(combat, source).get('reaction_used')) is (mode != 'exhausted')
    answer = None
    if observer:
        assert waiting.get('pending_counterspell') and enemy['hp_current'] == 100
        assert len(read_gameplay_state(session).adjudication.instant_counter_windows) == 1
        second = await guest_prompt(client, label + '-absorb-board', url, guest, observer, source)
        assert second['pending_reaction_id'] != first['pending_reaction_id']
        host_board = await request(client, label + '-host-board', url, host)
        assert (host_board['turn_states'].get(observer.id) or {}).get('pending_spell_reaction') is None
        held = await request(client, label + '-held-root', url + '/ai-turn', host, ai_request)
        assert held.get('pending_counterspell') and held.get('reaction_prompt') is None
        assert_spell_facts(case, held, hero.id, ward.id)
        held_rebuke = await request(client, label + '-held-rebuke', url + '/reaction', host, rebuke)
        assert held_rebuke.get('pending_counterspell') and held_rebuke.get('reaction_prompt') is None
        answer = (choice(observer, combat, second, 'counterspell', spell_slot_level=3)
            if mode == 'counter-absorb' else choice(observer, combat, second, 'decline'))
        await request(client, label + '-ineligible-owner', url + '/reaction', host, answer, status=403)
        assert rolls == expected_rolls
        settled = await request(client, label + '-absorb-counter', url + '/reaction', guest, answer)
        assert not settled.get('pending_counterspell')

    final = await request(client, label + '-final-rebuke', url + '/reaction', host, rebuke)
    effect = final['reaction_effect']
    expected_damage = 7 if mode in {'exhausted', 'counter-absorb'} else 3
    assert effect['damage_dealt'] == expected_damage and effect['target_id'] == source
    assert effect['damage_roll']['rolls'] == [3, 4] and effect['save']['d20'] == 1
    if mode != 'exhausted':
        absorption = effect['enemy_absorption']
        assert absorption['target_id'] == source and absorption['damage_type'] == 'fire'
        assert absorption['slot_used'] == '1st' and absorption['counterspelled'] is (mode == 'counter-absorb')
    else:
        assert 'enemy_absorption' not in effect
    terminal = await request(client, label + '-terminal-root', url + '/ai-turn', host, ai_request)
    assert not terminal.get('pending_counterspell') and not terminal.get('reaction_prompt')
    assert_spell_facts(case, terminal, hero.id, ward.id)
    assert await request(client, label + '-exact-terminal-root', url + '/ai-turn', host, ai_request) == terminal
    assert await request(client, label + '-exact-final-rebuke', url + '/reaction', host, rebuke) == final
    if observer:
        for index, command in enumerate((prior_counter, answer)):
            saved = await request(client, f'{label}-final-choice-{index}', url + '/reaction', guest, command)
            assert not saved.get('pending_counterspell') and saved['reaction_effect'] == effect
            assert await request(client, f'{label}-exact-choice-{index}', url + '/reaction', guest, command) == saved
        if initial['original_counter']:
            parent = await request(client, label + '-ai-original-counter-replay', url + '/reaction',
                guest, initial['original_counter'])
            assert not parent.get('pending_counterspell')
            assert_spell_facts(case, parent, hero.id, ward.id)
            assert await request(client, label + '-exact-ai-original-counter-replay', url + '/reaction',
                guest, initial['original_counter']) == parent
        elif case in {'missile', 'area'}:
            pytest.fail('The original paid cast did not open its own Counterspell choice')
        await db_session.refresh(observer)
        assert observer.spell_slots == {'3rd': int(mode != 'counter-absorb')}

    await refresh(db_session, session, combat, hero, ward)
    enemy, = session.game_state['enemies']
    assert enemy['hp_current'] == 100 - expected_damage
    assert not enemy['spell_slots']['1st']
    assert (hero.hp_current, ward.hp_current) == initial['paid_hp']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == expected_rolls and plan.await_count == 1
    capture(label + '-facts', {'enemy_hp': enemy['hp_current'], 'target_hp': initial['paid_hp'],
        'enemy_slots': enemy['spell_slots'], 'rebuke': effect, 'rolls': rolls})
