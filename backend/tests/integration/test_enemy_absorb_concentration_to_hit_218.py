"""The enemy concentration DC sees only truly applied damage before its next hit."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_actual_halved_damage_controls_enemy_concentration_dc(client, db_session, incoming_battle, recorded_dice):
    db = db_session
    session, hero, combat, headers, decision = incoming_battle
    hero.concentration = None
    hero.known_spells = hero.prepared_spells = []
    hero.cantrips = ['Fire Bolt']
    hero.level = 17
    hero.ability_scores = {**hero.ability_scores, 'int': 16}
    hero.derived = {**calc_derived('Wizard', hero.level, hero.ability_scores), 'hp_max': 30, 'ac': 14}
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(char_class='Wizard', known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
        equipment={}, class_resources={}, concentration='Bless', spell_slots={'1st': 1}, actions=[{'name': 'Archive guard strike',
            'type': 'melee weapon attack', 'attack_bonus': 5, 'damage_dice': '1d8',
            'damage_type': 'slashing', 'natural': True}])
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    await db.commit()
    dice, rolls = recorded_dice
    dice(d20=[12, 11, 11, 12, 12], damage=[7, 7, 7, 7, 4, 3, 4])
    url = f'/game/combat/{session.id}'
    intent = {'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'caster_id': hero.id, 'target_ids': ['enemy'], 'spell_name': 'Fire Bolt', 'spell_level': 0}
    proposal = await request(client, 'full-split-roll', url+'/spell-roll', headers, intent)
    confirm = {'pending_spell_id': proposal['pending_spell_id']}
    absorbed = await request(client, 'full-split-confirm', url+'/spell-confirm', headers, confirm)
    assert absorbed['damage'] == 14 and not absorbed.get('pending_counterspell')
    assert absorbed == await request(client, 'full-split-confirm-replay', url+'/spell-confirm', headers, confirm)
    await db.refresh(session)
    await db.refresh(combat)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == 86 and enemy['spell_slots'] == {'1st': 0} and enemy['concentration'] == 'Bless'
    logs = (await db.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    concentration, = [entry.dice_result for entry in logs if (entry.dice_result or {}).get('type') == 'concentration']
    assert concentration['dc'] == 10 and concentration['d20'] == 11 and not concentration['broke']
    cast_id = enemy['class_resources']['absorb_elements']['cast_id']
    assert 'fire_resistance' in enemy['conditions'] and get_turn_state(combat, 'enemy')['reaction_used']
    end = {'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    await request(client, 'full-end-turn', url+'/end-turn', headers, end)
    await db.refresh(session)
    await db.refresh(combat)
    enemy = session.game_state['enemies'][0]
    assert enemy['class_resources']['absorb_elements']['cast_id'] == cast_id
    assert 'fire_resistance' not in enemy['conditions'] and not get_turn_state(combat, 'enemy')['reaction_used']
    attack = await request(client, 'full-ai-turn', url+'/ai-turn', headers,
        {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)})
    assert not attack.get('reaction_prompt') and attack['damage'] == 11
    await db.refresh(hero)
    await db.refresh(session)
    assert hero.hp_current == 19 and 'absorb_elements' not in session.game_state['enemies'][0]['class_resources']
    assert enemy['spell_slots'] == {'1st': 0} and decision.await_count == 1
    assert rolls == [(20, 12), (20, 11), (10, 7), (10, 7), (10, 7), (10, 7), (20, 11),
        (20, 12), (8, 4), (6, 3), (20, 12), (8, 4)]
