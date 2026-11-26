"""An active player Scorching Ray pauses for the actual NPC Shield before later rays."""
from unittest.mock import AsyncMock

import pytest

from api.combat.schemas import ReactionRequest, SpellConfirmRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_reaction_command_service import reaction_command_payload
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('targeting,slot', [
    pytest.param('planned', 1, id='planned-split'),
    pytest.param('sequential', 1, id='sequential-other-npc'),
    pytest.param('planned', 0, id='planned-zero-slot-control'),
])
async def test_active_ray_waits_for_eligible_individual_enemy_shield_before_second_damage(
        client, db_session, spell_battle, recorded_dice, monkeypatch, targeting, slot):
    session, caster, combat, headers, body = spell_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Scorching Ray', 'Counterspell']
    caster.spell_slots = {'2nd': 2, '3rd': 1}
    caster.equipment = {}
    first = enemy_row('target', 'First Ray Target', shield=True)
    second = enemy_row('second-shield', 'Second Ray Shield Wizard', shield=True)
    second['spell_slots'] = {'1st': slot}
    session.game_state = {**session.game_state, 'enemies': [first, second]}
    combat.entity_positions = {**combat.entity_positions,
        'target': {'x': 7, 'y': 5}, 'second-shield': {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'second-shield', 'name': second['name'], 'is_enemy': True}]
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))

    rng, rolls = recorded_dice
    rng(d20=[14, 10, 14], damage=[2, 3, 4, 5, 1, 6])
    label = f'active-{targeting}-slot-{slot}'
    url = f'/game/combat/{session.id}'
    split = ['target', 'second-shield', 'target']
    body.update(spell_name='Scorching Ray', spell_level=2, ray_targeting=targeting,
                target_ids=split if targeting == 'planned' else ['target'])
    proposed = await request(client, f'{label}-real-roll', url + '/spell-roll', headers, body)
    assert 'ray_sequence' not in str(proposed)
    declared = await saved(db_session, session, combat, caster, caster)
    assert not rolls and declared['caster_slots'] == {'2nd': 2, '3rd': 1}
    assert [entry['hp_current'] for entry in declared['enemies'].values()] == [100, 100]
    assert combat_receipt(session, f"spell-roll:{body['request_id']}").actor_character_id == caster.id
    eligible = ('1st', 1) if slot else None
    assert enemy_shield_payment_choice(session, combat, declared['enemies']['second-shield'],
        {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16}) == eligible

    confirm = {'pending_spell_id': proposed['pending_spell_id']}
    begun = await request(client, f'{label}-real-confirm', url + '/spell-confirm', headers, confirm)
    stage = begun
    chosen = None
    if targeting == 'sequential':
        prompt = begun['reaction_prompt']
        assert prompt['trigger'] == 'ray_target_choice' and prompt['ray_progress'] == {'current': 2, 'total': 3}
        assert 'second-shield' in {option['target_id'] for option in prompt['options']}
        after_first = await saved(db_session, session, combat, caster, caster)
        assert after_first['caster_slots'] == {'2nd': 1, '3rd': 1}
        assert after_first['turn_states'][caster.id]['action_used'] and not after_first['turn_states'][caster.id]['reaction_used']
        assert [entry['hp_current'] for entry in after_first['enemies'].values()] == [95, 100]
        assert rolls == [(20, 14), (6, 2), (6, 3)]
        chosen = pick_ray(caster, combat, prompt, 'ray_target', 'second-shield')
        stage = await request(client, f'{label}-real-second-target', url + '/reaction', headers, chosen)
        await db_session.refresh(session)
        receipt = combat_receipt(session, f"reaction:{chosen['pending_reaction_id']}")
        assert receipt.actor_character_id == caster.id
        assert receipt.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**chosen)))

    state = await saved(db_session, session, combat, caster, caster)
    assert state['caster_slots'] == {'2nd': 1, '3rd': 1}
    assert state['turn_states'][caster.id]['action_used'] and not state['turn_states'][caster.id]['reaction_used']
    confirmed = combat_receipt(session, f"spell-confirm:{confirm['pending_spell_id']}")
    assert confirmed.actor_character_id == caster.id
    assert confirmed.fingerprint == combat_command_fingerprint(
        SpellConfirmRequest(**confirm).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'}))
    response_dice = stage.get('dice_detail') or (stage.get('dice_result') or {}).get('dice') or {}
    live_pending = state['turn_states'][caster.id].get('pending_spell') or {}
    sequence = live_pending.get('ray_sequence') or {}
    results = sequence.get('results') or response_dice.get('rays') or []
    facts = {'hp': {key: enemy['hp_current'] for key, enemy in state['enemies'].items()},
        'slots': {key: enemy['spell_slots'] for key, enemy in state['enemies'].items()},
        'caster_slots': state['caster_slots'], 'action_used': state['turn_states'][caster.id]['action_used'],
        'caster_reaction_used': state['turn_states'][caster.id]['reaction_used'],
        'pending_counterspell': stage.get('pending_counterspell', False),
        'active_prompt': (stage.get('reaction_prompt') or {}).get('trigger'), 'eligible_payment': eligible,
        'sequence_index': sequence.get('index'), 'planned_order': split, 'results': results, 'dice': rolls,
        'roll_request_id': body['request_id'], 'confirmed_pending_spell_id': confirm['pending_spell_id'],
        'confirmed_fingerprint': confirmed.fingerprint}
    capture(f'{label}-observed', facts)
    if slot:
        assert facts['pending_counterspell'], facts
        assert facts['hp'] == {'target': 95, 'second-shield': 100}
        assert facts['slots'] == {'target': {'1st': 1}, 'second-shield': {'1st': 0}}
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
    else:
        assert not facts['pending_counterspell'] and facts['hp'] == {'target': 88, 'second-shield': 91}
        assert [(ray['target_id'], ray['attack_roll']['d20'], ray['damage']) for ray in results] == [
            ('target', 14, 5), ('second-shield', 10, 9), ('target', 14, 7)]
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10), (6, 4), (6, 5), (20, 14), (6, 1), (6, 6)]
        assert await request(client, f'{label}-exact-confirm', url + '/spell-confirm', headers, confirm) == stage
        assert await saved(db_session, session, combat, caster, caster) == state
