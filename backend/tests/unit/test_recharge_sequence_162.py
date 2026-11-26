"""Saved monster Recharge damage, defenses, and authoritative continuation."""
from copy import deepcopy
from types import ModuleType
from unittest.mock import AsyncMock
import sys

import pytest
from fastapi import HTTPException

from services.combat_recharge_sequence_service import get_recharge_frame, save_recharge_frame
from tests.unit.test_ai_turn_special import FakeCharacter, FakeCharacterDb, FakeCombat, FakeSession


@pytest.fixture
def battle(monkeypatch, patch_revisioned_commit_for_fake_db):
    import api.combat.ai_turn_special as special
    patch_revisioned_commit_for_fake_db(special)
    first, second = FakeCharacter(30), FakeCharacter(30)
    second.id, second.name = 'ally', 'Ally'
    enemy = {'id': 'dragon-1', 'name': 'Dragon', 'hp_current': 50,
        'recharge_abilities': [{'id': 'breath', 'name': 'Fire Breath', 'available': True,
            'threshold': 5, 'damage_dice': '2d6', 'damage_type': 'fire', 'save': 'dex',
            'save_dc': 13, 'half_on_save': True, 'area': '15 ft cone', 'max_targets': 2}]}
    combat = FakeCombat()
    combat.id, combat.turn_states = 'combat162', {'dragon-1': {'action_used': False}}
    combat.entity_positions = {'dragon-1': {'x': 0, 'y': 0}, first.id: {'x': 2, 'y': 0}, second.id: {'x': 3, 'y': 0}}
    db, session = FakeCharacterDb([first, second]), FakeSession([enemy])
    rolls = []
    def damage(notation):
        rolls.append(('damage', notation))
        return {'notation': notation, 'rolls': [6, 6], 'total': 12}
    def save(target, ability, dc):
        rolls.append(('save', target['id']))
        success = target['id'] == second.id
        return {'ability': ability, 'dc': dc, 'd20': 20 if success else 1,
            'modifier': 0, 'total': 20 if success else 1, 'success': success}
    monkeypatch.setattr(special, 'roll_dice', damage)
    monkeypatch.setattr(special, 'roll_saving_throw', save)
    monkeypatch.setattr(special, 'resolve_ai_end_of_turn', AsyncMock(return_value=[]))
    async def advance(combat, *_args):
        combat.current_turn_index = 1
        return {}
    monkeypatch.setattr(special, 'advance_ai_turn', advance)
    offer_module = ModuleType('services.combat_recharge_absorb_service')
    calls = []
    async def offer(db, session, combat, frame, target_event):
        calls.append(target_event['target_id'])
        if target_event['target_id'] == first.id and not target_event.get('defense_resolved'):
            return {'trigger': 'incoming_attack', 'resolution_stage': 'before_damage',
                'pending_reaction_id': 'original-defense', 'reactor_character_id': first.id,
                'target_id': first.id, 'options': [{'type': 'absorb_elements', 'spell_slot_level': 3}]}
        return None
    offer_module.offer_recharge_absorb = offer
    monkeypatch.setitem(sys.modules, offer_module.__name__, offer_module)
    args = dict(session_id=session.id, db=db, session=session, combat=combat,
        turn_order=combat.turn_order, next_index=1, actor_id=enemy['id'], actor_name=enemy['name'],
        is_enemy=True, enemy=enemy, enemies=[enemy],
        all_characters=[{'id': c.id, 'name': c.name, 'hp_current': 30} for c in (first, second)],
        positions=combat.entity_positions, decided_target_id=first.id, decided_reason='saved original',
        decision={'action_type': 'special', 'action_name': 'Fire Breath'})
    return special, args, first, second, rolls, calls


@pytest.mark.asyncio
async def test_all_saves_and_shared_roll_precede_defense_then_all_hp_precede_concentration(battle, monkeypatch):
    special, args, first, second, rolls, offers = battle
    response = await special.handle_ai_special_action(**args)
    assert response.get('pending_damage') and response.get('pending_defense')
    assert first.hp_current == second.hp_current == 30
    assert rolls == [('damage', '2d6'), ('save', first.id), ('save', second.id)]
    frame = get_recharge_frame(args['combat'])
    assert [r['damage'] for r in frame['targets']] == [12, 6]
    assert args['enemy']['recharge_abilities'][0]['available'] is False
    assert args['combat'].turn_states['dragon-1']['action_used']
    again = await special.resume(args['db'], args['session'], args['combat'])
    assert again['reaction_prompt']['pending_reaction_id'] == 'original-defense'
    assert len(rolls) == 3 and first.hp_current == second.hp_current == 30
    frame['targets'][0]['defense_resolved'] = True
    save_recharge_frame(args['combat'], frame)
    checks = []
    async def concentration(actor, damage, *_args, **_kwargs):
        checks.append((actor.id, damage, first.hp_current, second.hp_current))
        return None
    monkeypatch.setattr('services.combat_concentration_service.do_concentration_check', concentration)
    final = await special.resume(args['db'], args['session'], args['combat'])
    assert first.hp_current == 18 and second.hp_current == 24
    assert checks == [(first.id, 12, 18, 24), (second.id, 6, 18, 24)]
    assert [r['damage'] for r in final['target_results']] == [12, 6]
    assert final['damage'] == 18 and len(rolls) == 3
    assert get_recharge_frame(args['combat']) is None
    assert args['combat'].current_turn_index == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('mutation', ['turn', 'save'])
async def test_original_parent_facts_cannot_be_replaced_after_paid_defense(battle, mutation):
    special, args, first, second, rolls, _ = battle
    await special.handle_ai_special_action(**args)
    frame = get_recharge_frame(args['combat'])
    if mutation == 'turn':
        args['combat'].current_turn_index = 1
    else:
        frame['targets'][1]['save_result']['success'] = False
    before = deepcopy((first.hp_current, second.hp_current, rolls, args['enemy']))
    with pytest.raises(HTTPException) as error:
        await special.resume(args['db'], args['session'], args['combat'])
    assert error.value.status_code == 409
    assert (first.hp_current, second.hp_current, rolls, args['enemy']) == before
