"""A paid enemy Absorb Elements can add damage to its real next melee spell."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_absorb_elements_service import eligible_absorb_rider
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode, spell, die, expected', [
    ('melee-hit', '灵能之触', 12, 12),
    ('melee-concentration', '灵能之触', 12, 30),
    ('melee-miss', '灵能之触', 1, 0),
    ('shocking-hit', 'Shocking Grasp', 12, 7),
    ('shocking-no-slot', 'Shocking Grasp', 12, 4),
    ('ranged-hit', 'Fire Bolt', 12, 4),
])
async def test_real_enemy_spell_only_uses_absorbed_fire_on_next_melee_hit(
        client, db_session, incoming_battle, recorded_dice, monkeypatch, mode, spell, die, expected):
    if directory := os.environ.get('B226_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, hero, combat, headers, decision = incoming_battle
    has_absorb = mode != 'shocking-no-slot'
    leveled = spell == '灵能之触'
    shocking = spell == 'Shocking Grasp'
    concentrating = mode == 'melee-concentration'
    initial_hp = 50 if concentrating else 30
    hero.hp_current = initial_hp
    hero.concentration = 'Bless' if concentrating else None
    hero.level, hero.cantrips = 3, ['Fire Bolt']
    hero.known_spells = hero.prepared_spells = ['Absorb Elements'] if shocking else []
    hero.spell_slots = {'1st': 1} if shocking else {}
    hero.ability_scores = {**hero.ability_scores, 'int': 18, 'con': 10}
    hero.derived = {**calc_derived('Wizard', 3, hero.ability_scores), 'hp_max': initial_hp, 'ac': 14}
    original_enemy = deepcopy(session.game_state['enemies'][0])
    scores = {'str': 10, 'dex': 10, 'con': 10, 'int': 12, 'wis': 10, 'cha': 18}
    original_enemy.update(name='Melee spellcaster', char_class='Sorcerer', subclass='Divine Soul', level=3,
        ability_scores=scores, cantrips=[spell] if not leveled else [],
        known_spells=['Absorb Elements', *([spell] if leveled else [])],
        prepared_spells=['Absorb Elements', *([spell] if leveled else [])],
        equipment={}, class_resources={}, conditions=[], condition_durations={},
        spell_slots={'1st': int(has_absorb) + int(leveled)},
        derived={**calc_derived('Sorcerer', 3, scores, 'Divine Soul'), 'hp_max': 100, 'ac': 10})
    session.game_state = {**session.game_state, 'enemies': [original_enemy]}
    combat.current_turn_index = 1
    await db_session.commit()
    decision.return_value = {'action_type': 'spell', 'action_name': spell, 'spell_level': int(leveled),
        'target_id': hero.id, 'reason': 'Use the prepared spell.', '_planned': True}
    rng, rolls = recorded_dice
    damage_dice = ([9, 9, 9] if concentrating else [2, 3, 4] if leveled else [4]) if die != 1 else []
    consumes = mode in {'melee-hit', 'melee-concentration', 'shocking-hit'}
    rng(d20=[14, 13, die, *([12] if mode == 'ranged-hit' else []), *([14] if concentrating else [])],
        damage=[6, *damage_dice, *([3] if consumes else [])])
    url = f'/game/combat/{session.id}'

    async def native(label, route, payload):
        return await request(client, f'melee-spell-{mode}-{label}', url + route, headers, payload)

    intent = {'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'caster_id': hero.id, 'target_ids': ['enemy'], 'spell_name': 'Fire Bolt', 'spell_level': 0}
    declared = await native('physical-fire-bolt', '/spell-roll', intent)
    confirm = {'pending_spell_id': declared['pending_spell_id']}
    paid = await native('confirm', '/spell-confirm', confirm)
    assert paid['damage'] == (3 if has_absorb else 6) and not paid.get('pending_counterspell')
    assert await native('exact-absorption-replay', '/spell-confirm', confirm) == paid
    for row in (session, combat):
        await db_session.refresh(row)
    enemy = session.game_state['enemies'][0]
    assert enemy['spell_slots'] == {'1st': int(leveled)}
    assert get_turn_state(combat, 'enemy')['reaction_used'] is has_absorb
    cast_id = (enemy['class_resources'].get('absorb_elements') or {}).get('cast_id')
    assert bool(cast_id) is has_absorb
    assert ('fire_resistance' in enemy['conditions']) is has_absorb
    end = {'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    await native('start-enemy-turn', '/end-turn', end)
    for row in (session, combat):
        await db_session.refresh(row)
    enemy = session.game_state['enemies'][0]
    rider = eligible_absorb_rider(enemy, combat)
    assert (rider or {}).get('cast_id') == cast_id and 'fire_resistance' not in enemy['conditions']
    assert not get_turn_state(combat, 'enemy')['reaction_used']
    acted = await native('native-enemy-spell', '/ai-turn',
        {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)})
    for row in (session, combat, hero):
        await db_session.refresh(row)
    settled_enemy = session.game_state['enemies'][0]
    capture(f'melee-spell-{mode}-observed', {'damage': acted.get('damage'), 'dice': rolls,
        'defender_hp': hero.hp_current, 'npc_remaining_slots': settled_enemy['spell_slots'], 'cast_id': cast_id,
        'npc_spell': (acted.get('spell_result') or {}).get('spell'), 'defender_reactions': hero.spell_slots})
    spell_result = acted['spell_result']
    assert spell_result['type'] == 'ai_spell' and spell_result['tactical_decision']['action_name'] == spell
    assert not acted.get('pending_defense') and not acted.get('reaction_prompt')
    if concentrating:
        log_rows = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
        check, = [row.dice_result for row in log_rows if (row.dice_result or {}).get('type') == 'concentration']
        assert (check['dc'], check['d20'], check['broke']) == (15, 14, True)
        assert hero.concentration is None
    assert decision.await_count == 1 and acted['damage'] == expected and hero.hp_current == initial_hp - expected
    assert settled_enemy['spell_slots'] == {'1st': 0}
    assert not settled_enemy['class_resources'].get('absorb_elements')
    assert bool(get_turn_state(combat, 'enemy').get('leveled_action_spell_cast')) is leveled
    assert bool(get_turn_state(combat, hero.id).get('pending_attack_reaction')) is False
    assert hero.spell_slots == ({'1st': 1} if shocking else {})
    if shocking:
        assert spell_result['target_state']['condition_durations']['shocking_grasp']['prevents_reactions']
    details = (acted.get('dice_result') or {}).get('dice') or acted.get('dice_detail') or {}
    assert bool(details.get('absorb_elements')) is consumes
    if consumes:
        assert details['absorb_elements']['damage'] == 3 and details['absorb_elements']['damage_type'] == 'fire'
        assert [(row['damage_type'], row['damage'], row['magical']) for row in details['damage_components']] == [
            ('necrotic' if leveled else 'lightning', sum(damage_dice), True), ('fire', 3, True)]
    assert rolls == [(20, 14), (20, 13), (10, 6), (20, die),
        *([(20, 12)] if mode == 'ranged-hit' else []),
        *((10 if leveled or mode == 'ranged-hit' else 8, amount) for amount in damage_dice),
        *([(6, 3)] if consumes else []), *([(20, 14)] if concentrating else [])]
