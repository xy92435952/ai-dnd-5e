"""Enemy Shield can interrupt a real readied Ray of Frost on an ordinary Dash."""
from copy import deepcopy

import pytest

from api.combat.schemas import MoveRequest, ReactionRequest, ReadyActionRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from services.ray_of_frost_service import sources
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ('frost-shield', 'frost-exhausted', 'fire-shield'))
async def test_ready_single_attack_enemy_shield_preserves_original_ai_dash(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'ready-single-attack-{mode}'
    slot = int(mode != 'frost-exhausted')
    frost = mode.startswith('frost')
    spell_name = 'Ray of Frost' if frost else 'Fire Bolt'
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    for hero in (caster, observer):
        hero.char_class, hero.subclass, hero.level = 'Wizard', None, 5
        hero.ability_scores, hero.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
        hero.class_resources, hero.equipment = {}, {}
    caster.known_spells, caster.prepared_spells, caster.cantrips, caster.spell_slots = [], [], [spell_name], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.cantrips, observer.spell_slots = [], {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Moving Shield Wizard', char_class='Wizard', level=5, ability_scores=scores, size='Medium',
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': slot}, equipment={},
        class_resources={}, conditions=[], condition_durations={}, concentration=None)
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5}}
    combat.grid_data = {}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[10], damage=[3, 4])
    original_ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': spell_name, 'spell_level': 0})
    held = await request(client, f'{label}-actual-ready', url+'/ready-action', headers, original_ready)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used'] and not rolls
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    saved_ready = combat.turn_states[caster.id]['ready_action']
    assert ready_spell_concentration_matches(saved_ready, caster.concentration)
    assert saved_ready['spell_identity'] == {
        'version': 1, 'spell_id': f"5e_2014:spell:{'ray-of-frost' if frost else 'fire-bolt'}",
    }
    assert saved_ready['cantrip_casting']['spell_attack_bonus'] == 6
    for index in (1, 2):
        advanced = await request(client, f'{label}-end-party-{index}', url+'/end-turn', headers,
            await combat_turn_intent(session.id))
        assert advanced['next_turn_index'] == index
    await db_session.refresh(combat)
    original_ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, f'{label}-original-ai', url+'/ai-turn', headers, original_ai)
    prompt = opening['reaction_prompt']
    assert opening['pending_movement'] and prompt['trigger'] == 'readied_spell'
    assert prompt['reactor_character_id'] == caster.id and prompt['target_id'] == enemy_id and not rolls
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.entity_positions[enemy_id] == {'x': 7, 'y': 5} and combat.turn_states[enemy_id]['movement_used'] == 1
    assert session.game_state['enemies'][0]['hp_current'] == 100
    root_frame = movement_frame(combat, enemy_id, 0)
    move = MoveRequest.model_validate(root_frame['request'])
    assert move.entity_id == enemy_id and move.expected_turn_token == original_ai['expected_turn_token']
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id=enemy_id, combat=combat)
    sight_to_source = resolve_counterspell_eligibility(reactor=observer, caster_id=caster.id, combat=combat)
    assert sight['distance_ft'] == 55 and sight['can_counterspell']
    assert sight_to_source['distance_ft'] == 65 and not sight_to_source['can_counterspell']
    eligible = enemy_shield_payment_choice(session, combat, session.game_state['enemies'][0],
        {'hit': True, 'd20': 10, 'attack_total': 16, 'target_ac': 15})
    assert eligible == (('1st', 1) if slot else None)

    release = ready_choice(caster, combat, prompt, 'ready_spell')
    stage = await request(client, f'{label}-real-ready-release', url+'/reaction', headers, release)
    assert await request(client, f'{label}-same-ready-release', url+'/reaction', headers, release) == stage
    for row in (session, combat, caster):
        await db_session.refresh(row)
    assert combat.turn_states[caster.id]['reaction_used'] and caster.concentration is None and not caster.spell_slots
    native, = stage['movement_result']['ready_action_results']
    attack = native['attack_result']
    assert attack['d20'] == 10 and attack['attack_total'] == 16 and attack['target_ac'] == 15 and attack['hit']
    canonical = [(f"ready:{original_ready['request_id']}", caster.id,
        ReadyActionRequest(**original_ready).model_dump(exclude_none=True)),
        (f'move:{move.request_id}', enemy_id, move_command_payload(move)),
        (f"reaction:{release['pending_reaction_id']}", caster.id,
            reaction_command_payload(ReactionRequest(**release)))]
    fingerprints = {}
    for key, actor, payload in canonical:
        record = combat_receipt(session, key)
        assert record and record.actor_character_id == actor and record.combat_id == combat.id, key
        assert record.fingerprint == combat_command_fingerprint(payload), key
        fingerprints[key] = record.fingerprint
    enemy = session.game_state['enemies'][0]
    observed = {'spell': spell_name, 'eligible': eligible, 'hp': enemy['hp_current'], 'slots': enemy['spell_slots'],
        'reacted': bool(combat.turn_states[enemy_id]['reaction_used']), 'frost_sources': sources(enemy),
        'actual_attack': attack, 'actual_damage': native['damage'], 'dice': rolls.copy(),
        'held_has_native_declaration_origin': 'ready_declaration_origin' in saved_ready,
        'position': combat.entity_positions[enemy_id], 'movement_used': combat.turn_states[enemy_id]['movement_used'],
        'pending_counterspell': bool(stage.get('pending_counterspell')), 'pending_movement': bool(stage.get('pending_movement')),
        'original_fingerprints': fingerprints, 'original_ai': original_ai}
    capture(f'{label}-observed', observed)

    if slot:
        assert stage.get('pending_counterspell') and stage.get('pending_movement'), observed
        assert observed['hp'] == 100 and observed['slots'] == {'1st': 0} and observed['reacted']
        assert observed['position'] == {'x': 7, 'y': 5} and observed['movement_used'] == 1
        assert not observed['frost_sources'] and rolls == [(20, 10)]
        ai_wait = await request(client, f'{label}-exact-ai-wait', url+'/ai-turn', headers, original_ai)
        assert ai_wait['pending_counterspell'] and ai_wait['pending_movement']
        shield = stage['reaction_prompt']
        assert shield['caster_id'] == enemy_id and shield['reactor_character_id'] == observer.id
        decline = counter_choice(observer, combat, shield, 'decline')
        settled = await request(client, f'{label}-shield-decline', url+'/reaction', headers, decline)
        assert settled['reaction_effect']['hit_blocked'] and not settled.get('pending_movement')
        assert await request(client, f'{label}-same-shield-decline', url+'/reaction', headers, decline) == settled
        await db_session.refresh(session)
        await db_session.refresh(combat)
        enemy = session.game_state['enemies'][0]
        assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': 0} and not sources(enemy)
        assert combat.entity_positions[enemy_id] == {'x': 6, 'y': 5} and rolls == [(20, 10)]
    else:
        assert not observed['pending_counterspell'] and not observed['pending_movement']
        assert observed['hp'] == 93 and observed['slots'] == {'1st': 0} and not observed['reacted']
        assert observed['position'] == {'x': 6, 'y': 5} and observed['movement_used'] == 2
        slow, = sources(enemy)
        assert slow['caster_id'] == caster.id and rolls == [(20, 10), (8, 3), (8, 4)]
    assert planner.await_count == 1
    assert await request(client, f'{label}-same-declaration', url+'/ready-action', headers, original_ready) == held
