"""Real AI Thunderwave, followed by elemental damage from a displaced creature's new tile."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


FIRE = {'type': 'hazard', 'label': 'Fire contact', 'damage_dice': '1d6',
    'damage_type': 'fire', 'save_dc': 15, 'save_ability': 'dex', 'half_on_save': True}


async def open_ai_thunderwave(client, db, shield_battle, recorded_dice, monkeypatch, *,
        mode='auto', actor='enemy', save_choice=False, observe_original=False):
    from services import ai_combat_agent

    session, hero, combat, host, _, ward = shield_battle
    target_id = 'target'
    enemy_caster = 'wave-caster'
    delegated = actor == 'delegated'
    source_id = hero.id if delegated else enemy_caster
    target = {'id': target_id, 'name': 'Displaced elemental ward', 'level': 5, 'char_class': 'Wizard',
        'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10},
        'ability_scores': {'con': 10, 'dex': 10}, 'conditions': [], 'condition_durations': {},
        'immunities': ['thunder'], 'known_spells': ['Absorb Elements'], 'prepared_spells': ['Absorb Elements'],
        'spell_slots': {'1st': int(mode != 'exhausted')}, 'equipment': {}}
    caster_enemy = {'id': enemy_caster, 'name': 'Thunder caster', 'level': 5, 'char_class': 'Wizard',
        'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15, 'spell_ability': 'int'},
        'ability_scores': {'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        'conditions': [], 'condition_durations': {}, 'known_spells': ['Thunderwave'], 'prepared_spells': ['Thunderwave'],
        'spell_slots': {'1st': 2}, 'equipment': {}}
    hero.cantrips = []
    hero.known_spells = hero.prepared_spells = ['Thunderwave'] if delegated else []
    hero.spell_slots = {'1st': 2} if delegated else {}
    if observe_original:
        hero.char_class, hero.subclass, hero.level = 'Wizard', None, 5
        hero.known_spells = hero.prepared_spells = ['Counterspell']
        hero.spell_slots = {'3rd': 1}
    hero.class_resources = {'indomitable_remaining': int(save_choice)}
    hero.hp_current, ward.hp_current = 100, 100
    hero.derived = {**hero.derived, 'hp_max': 100}
    ward.known_spells, ward.prepared_spells, ward.spell_slots = [], [], {}
    session.game_state = {**session.game_state, 'enemies': [target] if delegated else [caster_enemy, target]}
    combat.turn_order = [{'character_id': source_id, 'name': 'Thunder caster', 'is_enemy': not delegated,
         'is_player': delegated}, {'character_id': target_id, 'name': target['name'], 'is_enemy': True}]
    if not delegated:
        combat.turn_order += [{'character_id': hero.id, 'name': hero.name, 'is_player': True}]
    combat.turn_order += [{'character_id': ward.id, 'name': ward.name}]
    combat.entity_positions = {source_id: {'x': 2, 'y': 5}, target_id: {'x': 3, 'y': 5},
        ward.id: {'x': 15, 'y': 10}}
    if not delegated:
        combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 5, 'y': 6}}
    combat.grid_data = {'4_5': FIRE}
    combat.turn_states = {}
    if mode == 'spent':
        save_turn_state(combat, target_id, {'reaction_used': True})
    observer, guest = (None, None)
    if mode not in {'auto', 'exhausted', 'spent'}:
        observer, guest = await add_counter_guest(db, session, combat, hero, position=15)
        set_character_control(session, ward, user_id=hero.user_id)
    await db.commit()
    url = f'/game/combat/{session.id}'
    if delegated:
        await request(client, 'delegate thunder caster', f'/game/sessions/{session.id}/characters/{hero.id}/controller',
            host, {'kind': 'ai', 'policy': 'assist'})
    plan = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Thunderwave',
        'target_id': target_id if delegated else hero.id, 'spell_level': 1,
        'aoe_center': '4_5', 'area_include_origin': False, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    roll, rolls = recorded_dice
    roll(d20=[1, 1 if save_choice else 20, 1] if not delegated else [1, 1], damage=[4, 4, 5])
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, 'original Thunderwave', url + '/ai-turn', host, command)
    return SimpleNamespace(session=session, combat=combat, hero=hero, ward=ward, host=host, observer=observer,
        guest=guest, url=url, command=command, opening=opening, plan=plan, rolls=rolls, source_id=source_id,
        target_id=target_id, actor=actor)


def npc(battle, ident=None):
    return next(e for e in battle.session.game_state['enemies'] if e['id'] == (ident or battle.target_id))


@pytest.mark.integration
@pytest.mark.parametrize('actor,mode,remaining', [('enemy', 'auto', 98), ('enemy', 'spent', 95),
    ('enemy', 'exhausted', 95), ('enemy', 'decline', 98), ('enemy', 'counter', 95),
    ('delegated', 'auto', 98), ('delegated', 'counter', 95)])
async def test_ai_thunderwave_environmental_absorb(client, db_session, shield_battle, recorded_dice,
        monkeypatch, actor, mode, remaining):
    wave = await open_ai_thunderwave(client, db_session, shield_battle, recorded_dice, monkeypatch,
        actor=actor, mode=mode)
    expected_rolls = [(20, 1)] + ([(20, 20)] if actor == 'enemy' else []) + [(8, 4), (8, 4), (6, 5), (20, 1)]
    await refresh(db_session, wave.session, wave.combat, wave.hero)
    assert wave.rolls == expected_rolls and wave.plan.await_count == 1
    assert bool(wave.opening.get('pending_counterspell')) == bool(wave.observer), (
        npc(wave)['hp_current'], npc(wave)['spell_slots'], wave.opening)
    terminal = wave.opening
    if wave.observer:
        assert wave.opening['pending_movement']
        assert npc(wave)['hp_current'] == 100 and npc(wave)['spell_slots'] == {'1st': 0}
        assert get_turn_state(wave.combat, wave.target_id)['reaction_used']
        assert wave.combat.entity_positions[wave.target_id] == {'x': 4, 'y': 5}
        prompt = await guest_prompt(client, 'observer fire contact', wave.url, wave.guest, wave.observer, wave.target_id)
        command = choice(wave.observer, wave.combat, prompt, 'decline' if mode == 'decline' else 'counterspell')
        response = await request(client, 'fire contact decision', wave.url + '/reaction', wave.guest, command)
        assert await request(client, 'exact fire contact replay', wave.url + '/reaction', wave.guest, command) == response
        terminal = await request(client, 'original AI turn replay', wave.url + '/ai-turn', wave.host, wave.command)
        assert terminal == await request(client, 'exact AI terminal replay', wave.url + '/ai-turn', wave.host, wave.command)
        assert response['target_results'] == terminal['target_results']
        assert response['reaction_effect']['absorb_elements']['counterspelled'] == (mode == 'counter')
        assert response['hazard']['rolled_damage'] == 5 and response['hazard']['saving_throw']['d20'] == 1
        await refresh(db_session, wave.session, wave.combat, wave.hero, wave.observer)
        assert wave.observer.spell_slots == {'3rd': int(mode == 'decline')}
    elif mode == 'auto':
        terminal = await request(client, 'automatic terrain defense replay', wave.url + '/ai-turn', wave.host, wave.command)
        assert terminal['target_results'] == wave.opening['target_results']
    assert npc(wave)['hp_current'] == remaining, (mode, npc(wave)['spell_slots'], wave.rolls)
    assert npc(wave)['spell_slots'] == {'1st': int(mode == 'spent')}
    assert wave.combat.entity_positions[wave.target_id] == {'x': 5, 'y': 5}
    assert not terminal.get('pending_movement') and not terminal.get('pending_counterspell')
    row = next(r for r in terminal['target_results'] if r['target_id'] == wave.target_id)
    assert row['damage'] == 0 and row['save']['d20'] == 1
    movement = row['forced_movement']
    assert movement['path'] == [{'x': 4, 'y': 5}, {'x': 5, 'y': 5}]
    hazard, = movement['hazards']
    assert (hazard['rolled_damage'], hazard['saving_throw']['d20'], hazard['final_damage']) == (5, 1, 100-remaining)
    if actor == 'enemy':
        assert npc(wave, wave.source_id)['spell_slots'] == {'1st': 1}
        assert wave.hero.hp_current == 96
    else:
        assert wave.hero.spell_slots == {'1st': 1}
    assert wave.rolls == expected_rolls and wave.plan.await_count == 1


@pytest.mark.integration
async def test_ai_thunderwave_keeps_original_cast_counter_and_two_terrain_observers(client, db_session,
        shield_battle, recorded_dice, monkeypatch):
    wave = await open_ai_thunderwave(client, db_session, shield_battle, recorded_dice, monkeypatch,
        mode='counter', observe_original=True)
    assert wave.opening['pending_counterspell'] and wave.rolls == []
    first = await guest_prompt(client, 'observer of Thunderwave', wave.url, wave.host, wave.hero, wave.source_id)
    original = choice(wave.hero, wave.combat, first, 'decline')
    await request(client, 'decline Thunderwave', wave.url + '/reaction', wave.host, original)
    first_contact = await guest_prompt(client, 'first fire observer', wave.url, wave.host, wave.hero, wave.target_id)
    first_choice = choice(wave.hero, wave.combat, first_contact, 'decline')
    handoff = await request(client, 'let next observer decide', wave.url + '/reaction', wave.host, first_choice)
    assert handoff['pending_counterspell'] and not handoff.get('reaction_prompt')
    assert (await request(client, 'same paid cast waiting', wave.url + '/ai-turn', wave.host,
        wave.command))['pending_counterspell']
    second_contact = await guest_prompt(client, 'next fire observer', wave.url, wave.guest, wave.observer, wave.target_id)
    second_choice = choice(wave.observer, wave.combat, second_contact, 'counterspell')
    nested = await request(client, 'second observer counters', wave.url + '/reaction', wave.guest, second_choice)
    assert nested['pending_counterspell'] and not nested.get('reaction_prompt')
    board = await request(client, 'counter of the second observer', wave.url, wave.host)
    nested_prompt = board['turn_states'][wave.hero.id]['pending_spell_reaction']
    assert nested_prompt['caster_id'] == wave.observer.id and nested_prompt['spell_level'] == 3
    nested_choice = choice(wave.hero, wave.combat, nested_prompt, 'decline')
    terminal = await request(client, 'resolve second observer counter', wave.url + '/reaction', wave.host, nested_choice)
    assert terminal['reaction_effect']['absorb_elements']['counterspelled'] and not terminal.get('pending_movement')
    for headers, payload in ((wave.host, original), (wave.host, first_choice),
            (wave.guest, second_choice), (wave.host, nested_choice)):
        replay = await request(client, 'exact preceding choice replay', wave.url + '/reaction', headers, payload)
        assert replay['target_results'] == terminal['target_results'] and not replay.get('pending_counterspell')
    replay = await request(client, 'exact original cast replay', wave.url + '/ai-turn', wave.host, wave.command)
    assert replay['target_results'] == terminal['target_results']
    await refresh(db_session, wave.session, wave.combat, wave.hero, wave.observer)
    assert wave.rolls == [(20, 1), (20, 20), (8, 4), (8, 4), (6, 5), (20, 1)]
    assert npc(wave)['hp_current'] == 95 and npc(wave)['spell_slots'] == {'1st': 0}
    assert npc(wave, wave.source_id)['spell_slots'] == {'1st': 1}
    assert wave.hero.spell_slots == {'3rd': 1} and wave.observer.spell_slots == {'3rd': 0}
    assert wave.plan.await_count == 1


@pytest.mark.integration
async def test_ai_thunderwave_keeps_prior_paid_human_save(client, db_session, shield_battle,
        recorded_dice, monkeypatch):
    wave = await open_ai_thunderwave(client, db_session, shield_battle, recorded_dice, monkeypatch,
        mode='decline', save_choice=True)
    assert wave.opening['pending_save'] and wave.rolls == [(20, 1), (20, 1)]
    board = await request(client, 'original human Constitution save', wave.url, wave.host)
    saved = board['turn_states'][wave.hero.id]['pending_indomitable']
    selection = {'character_id': wave.hero.id, 'combat_id': wave.combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': saved['pending_reaction_id']}
    paid = await request(client, 'decline Indomitable from original save', wave.url + '/reaction', wave.host, selection)
    assert paid['pending_counterspell'] and not paid.get('reaction_prompt')
    assert (await request(client, 'replay same round before terrain decision', wave.url + '/ai-turn',
        wave.host, wave.command))['pending_movement']
    prompt = await guest_prompt(client, 'observer after original human save', wave.url, wave.guest,
        wave.observer, wave.target_id)
    terrain_choice = choice(wave.observer, wave.combat, prompt, 'decline')
    terminal = await request(client, 'resolve terrain after save', wave.url + '/reaction', wave.guest, terrain_choice)
    replay = await request(client, 'earlier Indomitable receipt reaches terminal', wave.url + '/reaction',
        wave.host, selection)
    assert not replay.get('pending_movement') and replay['target_results'] == terminal['target_results']
    assert replay['reaction_effect']['save']['d20'] == 1
    await refresh(db_session, wave.session, wave.combat, wave.hero)
    assert wave.hero.hp_current == 92 and wave.hero.class_resources['indomitable_remaining'] == 1
    assert npc(wave)['hp_current'] == 98 and npc(wave)['spell_slots'] == {'1st': 0}
    assert npc(wave, wave.source_id)['spell_slots'] == {'1st': 1}
    assert wave.rolls == [(20, 1), (20, 1), (8, 4), (8, 4), (6, 5), (20, 1)] and wave.plan.await_count == 1
