"""Native Ready missile aftermath remains a child of the already paid AI move."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_paid_ready_missile_concentration_reuses_exact_enemy_move_and_ready_receipts(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, caster, combat, headers, _, ward = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    caster.equipment = {}
    ward.char_class, ward.level = 'Fighter', 9
    ward.known_spells, ward.prepared_spells, ward.spell_slots = [], [], {}
    ward.class_resources = {'indomitable_remaining': 1}
    ward.concentration = 'Bless'
    set_character_control(session, ward, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1}, concentration='Bless')
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 10, 'y': 5}}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[1, 20, 20], damage=[3])
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Magic Missile', 'spell_level': 1})
    await request(client, 'b195-ready', url + '/ready-action', headers, ready)
    for turn in (1, 2):
        ended = await request(client, f'b195-end-{turn}', url + '/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, 'b195-ai', url + '/ai-turn', headers, ai)
    assert opening['reaction_prompt']['trigger'] == 'readied_spell'
    release = {**ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell'),
        'ready_spell_target_ids': ['target', ward.id, ward.id]}
    stage = await request(client, 'b195-release', url + '/reaction', headers, release)
    assert stage['pending_movement'] and stage['pending_concentration'] and not stage['pending_counterspell']
    fresh = await request(client, 'b195-fresh-concentration', url, headers)
    prompt = fresh['turn_states'][ward.id]['pending_indomitable']
    assert stage['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
    waiting = await request(client, 'b195-replay-wait-ai', url + '/ai-turn', headers, ai)
    assert waiting['pending_movement'] and waiting['pending_concentration'] and not waiting['pending_counterspell']
    assert waiting['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert await request(client, 'b195-replay-exact-wait-ai', url + '/ai-turn', headers, ai) == waiting
    assert rolls == [(4, 3), (20, 1)]
    for row in (session, combat, ward):
        await db_session.refresh(row)
    assert ward.hp_current == 92 and ward.class_resources['indomitable_remaining'] == 1
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5}

    command = {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
    origin = f"ai-enemy-ready-spell-origin:{ai['combat_id']}:{ai['expected_turn_token']}"
    fingerprint = combat_receipt(session, origin).fingerprint
    state = read_gameplay_state(session)
    state.adjudication.combat_commands[origin].fingerprint = '0' * 64
    write_gameplay_state(session, state)
    await db_session.commit()
    await request(client, 'b195-bad-origin-ai', url + '/ai-turn', headers, ai, status=409)
    await request(client, 'b195-bad-origin-child', url + '/reaction', headers, command, status=409)
    assert rolls == [(4, 3), (20, 1)]
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    state.adjudication.combat_commands[origin].fingerprint = fingerprint
    write_gameplay_state(session, state)
    await db_session.commit()
    done = await request(client, 'b195-indomitable', url + '/reaction', headers, command)
    assert not done['pending_movement'] and not done['pending_concentration']
    final = await request(client, 'b195-ai-finish', url + '/ai-turn', headers, ai)
    assert final['ready_action_results'][0]['damage'] == 8
    assert final['entity_positions']['target'] == {'x': 6, 'y': 5}
    assert rolls == [(4, 3), (20, 1), (20, 20), (20, 20)] and planner.await_count == 1
    await db_session.refresh(ward)
    assert ward.hp_current == 92 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 0
    assert await request(client, 'b195-ai-finish-replay', url + '/ai-turn', headers, ai) == final
    assert await request(client, 'b195-child-finish-replay', url + '/reaction', headers, command) == done
