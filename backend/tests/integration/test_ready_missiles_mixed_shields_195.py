"""A Ready Missile split keeps both the NPC and party member's defenses."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.dnd_rules import calc_derived
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import choice as shield_choice, shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('can_counter', [True, False], ids=['decline-npc-counterspell', 'immediate-npc-shield'])
async def test_ready_missiles_offers_party_shield_after_npc_shield_before_any_damage(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, can_counter):
    session, caster, combat, headers, _, ward = shield_battle
    label = 'mixed-195-decline' if can_counter else 'mixed-195-immediate'
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
                                              monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    caster.equipment = {}
    ward.known_spells = ward.prepared_spells = ['Shield', 'Counterspell'] if can_counter else ['Shield']
    ward.spell_slots, ward.equipment = {'1st': 1, '3rd': 1}, {}
    set_character_control(session, ward, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(name='Moving Shield wizard', char_class='Wizard', level=5, equipment={},
        class_resources={}, known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1},
        concentration='Bless')
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 18, 'y': 5}}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[], damage=[])
    declare = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Magic Missile', 'spell_level': 1})
    await request(client, f'{label}-declare', url + '/ready-action', headers, declare)
    for turn in (1, 2):
        ended = await request(client, f'{label}-end-{turn}', url + '/end-turn', headers,
                              await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    await db_session.refresh(combat)
    ai = {'expected_turn_token': turn_token(combat), 'combat_id': combat.id}
    opening = await request(client, f'{label}-ai', url + '/ai-turn', headers, ai)
    assert opening['pending_movement'] and opening['reaction_prompt']['trigger'] == 'readied_spell'
    allocation = ['target', ward.id, 'target']
    release = {**ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell'),
               'ready_spell_target_ids': allocation}
    secondary = await request(client, f'{label}-release', url + '/reaction', headers, release)
    if can_counter:
        assert secondary['pending_counterspell'] and secondary['reaction_prompt']['caster_id'] == 'target'
        decline = counter_choice(ward, combat, secondary['reaction_prompt'], 'decline')
        secondary = await request(client, f'{label}-first-shield', url + '/reaction', headers, decline)
    assert secondary['pending_movement'] and secondary['pending_defense'] and not secondary['pending_counterspell']
    own = secondary['reaction_prompt']
    assert own['reactor_character_id'] == ward.id and {item['type'] for item in own['options']} == {'shield'}
    for actor in (session, combat, caster, ward):
        await db_session.refresh(actor)
    npc = session.game_state['enemies'][0]
    assert npc['spell_slots'] == {'1st': 0} and 'shield_spell' in npc['conditions']
    assert ward.hp_current == npc['hp_current'] == 100 and not rolls
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
    saved = combat.turn_states[caster.id]['pending_ready_spell_hit']['context']['pending']
    assert [row['caster_id'] for row in saved['enemy_spell_shield_effects']] == ['target']
    assert saved['missile_sequence']['darts'] == allocation and 'shared_damage' not in saved['missile_sequence']
    paused = await request(client, f'{label}-wait-ai-replay', url + '/ai-turn', headers, ai)
    assert paused['reaction_prompt']['pending_reaction_id'] == own['pending_reaction_id']

    protect = shield_choice(ward, combat, own)
    done = await request(client, f'{label}-ward-shield', url + '/reaction', headers, protect)
    assert not done['pending_movement']
    terminal = await request(client, f'{label}-ai-finish', url + '/ai-turn', headers, ai)
    result, = terminal['ready_action_results']
    assert result['damage'] == 0 and result['target_new_hp'] == 100
    assert [dart['target_id'] for dart in result['dice_detail']['missiles']] == allocation
    assert all(dart['spell_blocked'] for dart in result['dice_detail']['missiles'])
    assert result['dice_detail']['enemy_shields'][0]['caster_id'] == 'target'
    for actor in (session, combat, caster, ward):
        await db_session.refresh(actor)
    assert session.game_state['enemies'][0]['concentration'] == 'Bless'
    assert ward.spell_slots == {'1st': 0, '3rd': 1} and ward.hp_current == 100
    assert caster.spell_slots == {'1st': 2} and caster.concentration is None
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert not movement_frame(combat, 'target', 0)
    assert await request(client, f'{label}-ai-replay', url + '/ai-turn', headers, ai) == terminal
    assert planner.await_count == 1 and not rolls
