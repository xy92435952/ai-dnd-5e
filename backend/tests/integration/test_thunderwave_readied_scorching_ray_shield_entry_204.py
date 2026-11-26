"""Isolate entry into the second ray Shield window from the third-ray stop handler."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import ReactionRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_ray_target_choice import choice as choose_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import saved, wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('targeting', ['planned', 'sequential'])
@pytest.mark.parametrize('slot', [1, 0], ids=['prepared-shield', 'no-slot-control'])
async def test_actual_thunderwave_pauses_a_blockable_ready_ray_at_the_correct_enemy(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, targeting, slot):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    label = f'{targeting}-{slot}'
    url = f'/game/combat/{session.id}'
    sequential = targeting == 'sequential'
    defender = 'backup' if sequential else 'target'
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for character in (hold, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.ability_scores = {**character.ability_scores, 'int': 16}
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    hold.name = 'Readied Ray Wizard'
    hold.known_spells = hold.prepared_spells = ['Scorching Ray']
    hold.cantrips, hold.spell_slots = [], {'2nd': 1}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}

    mover = deepcopy(session.game_state['enemies'][0])
    mover.update(name='Physical mover', char_class='Wizard', level=5, size='Medium',
        equipment={}, class_resources={}, conditions=[], condition_durations={}, concentration=None,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'])
    mover['derived']['ac'] = 15
    backup = {**deepcopy(mover), 'id': 'backup', 'name': 'Second Beam Wizard', 'hp_current': 100}
    mover['spell_slots'] = {'1st': slot if not sequential else 0}
    backup['spell_slots'] = {'1st': slot if sequential else 0}
    session.game_state = {**session.game_state, 'enemies': [mover, backup]}
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6}, 'target': {'x': 3, 'y': 5},
        'backup': {'x': 8, 'y': 5}, hold.id: {'x': 6, 'y': 4}, observer.id: {'x': 15, 'y': 17}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': backup['name'], 'is_enemy': True},
        {'character_id': observer.id, 'name': observer.name}, {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    for original_caster in (caster, hold):
        sight = resolve_counterspell_eligibility(reactor=observer, caster_id=original_caster.id, combat=combat)
        assert sight['distance_ft'] == 65 and not sight['can_counterspell']
    rng, rolls = recorded_dice
    rng(d20=[20, 1, 1, 10] if sequential else [20, 1, 10, 1, 1], damage=[5, 7, 3, 4])
    wave_dice = [(20, 20), (20, 1), (8, 5), (8, 7)]
    declare = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        'ray_targeting': targeting})
    held = await request(client, f'{label}-ready-declaration', url+'/ready-action', headers, declare)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used'] and not rolls
    ended = await request(client, f'{label}-end-holder-turn', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    await db_session.refresh(combat)
    raw = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()), 'area_face_offset_ft': 5}
    prep = await request(client, f'{label}-native-proposal', url+'/spell-roll', headers, raw)
    confirm = {'pending_spell_id': prep['pending_spell_id']}
    paid = await request(client, f'{label}-native-confirm', url+'/spell-confirm', headers, confirm)
    root = await saved(db_session, push_battle)
    assert root['positions']['target'] == {'x': 4, 'y': 5} and root['positions']['backup'] == {'x': 8, 'y': 5}
    assert [enemy['hp_current'] for enemy in root['game']['enemies']] == [88, 100]
    assert root['sentinel_hp'] == 94 and root['caster_slots'] == {'1st': 2} and rolls == wave_dice
    actual = root['game']['enemies'][int(sequential)]
    frame = movement_frame(combat, 'target', 0)
    assert frame['kind'] == 'area_push' and frame['source']['caster_id'] == caster.id
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id=defender, combat=combat)
    assert sight['distance_ft'] == 60 and sight['can_counterspell']
    eligibility = enemy_shield_payment_choice(session, combat, actual,
        {'d20': 10, 'attack_total': 16, 'target_ac': 15, 'hit': True})
    assert eligibility == (('1st', 1) if slot else None)

    board = await request(client, f'{label}-ready-prompt', url, headers)
    prompt = board['turn_states'][hold.id]['pending_ready_trigger']
    assert prompt['trigger'] == 'readied_spell' and prompt['target_id'] == 'target'
    released = ready_choice(hold, combat, prompt, 'ready_spell')
    stage = await request(client, f'{label}-real-release', url+'/reaction', headers, released)
    if sequential:
        chooser = stage['reaction_prompt']
        assert stage['pending_movement'] and chooser['trigger'] == 'ray_target_choice'
        assert chooser['ray_progress'] == {'current': 2, 'total': 3} and rolls == wave_dice + [(20, 1)]
        assert 'backup' in {row['target_id'] for row in chooser['options']}
        selection = choose_ray(hold, combat, chooser, 'ray_target', 'backup')
        stage = await request(client, f'{label}-native-second-target', url+'/reaction', headers, selection)
        await db_session.refresh(session)
        receipt = combat_receipt(session, f"reaction:{selection['pending_reaction_id']}")
        assert receipt.actor_character_id == hold.id
        assert receipt.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**selection)))

    current = await saved(db_session, push_battle)
    await db_session.refresh(hold)
    assert hold.spell_slots == {'2nd': 0} and hold.concentration is None
    original = await request(client, f'{label}-exact-confirm-after-ray', url+'/spell-confirm', headers, confirm)
    row = wave_facts(original, sentinel)
    actual_prompt = stage.get('reaction_prompt') or {}
    positions = {key: current['positions'][key] for key in ('target', 'backup')}
    enemies = current['game']['enemies']
    hit_frame = (combat.turn_states.get(hold.id) or {}).get(FRAME) or {}
    ray = ((hit_frame.get('context') or {}).get('pending') or {}).get('ray_sequence') or {}
    attack = ((hit_frame.get('context') or {}).get('pending') or {}).get('attack_roll')
    prior_choices = []
    for origin in ray.get('reactions', []):
        receipt = combat_receipt(session, origin['key'])
        body = (receipt.response if receipt else None) or {}
        prior_choices.append({'key': origin['key'], 'reaction_type': origin['payload']['reaction_type'],
            'target_id': origin['payload'].get('target_id'), 'receipt_fingerprint': receipt.fingerprint if receipt else None,
            'response_has_dice_result': 'dice_result' in body, 'response_has_dice_detail': 'dice_detail' in body,
            'response_pending_reaction': (body.get('reaction_prompt') or {}).get('trigger'),
            'response_dice_result': body.get('dice_result')})
    facts = {'mode': targeting, 'pushed_target': 'target', 'shield_defender': defender, 'payment_eligible': eligibility,
        'positions': positions, 'hp': {enemy['id']: enemy['hp_current'] for enemy in enemies},
        'slots': {enemy['id']: enemy['spell_slots'] for enemy in enemies}, 'wave_damage': row['damage'],
        'ray_index': ray.get('index'), 'saved_attack': attack, 'prior_beams': ray.get('results'), 'prior_choice_receipts': prior_choices,
        'current_prompt': {key: actual_prompt.get(key) for key in ('trigger', 'ray_progress', 'caster_id')},
        'pending_counterspell': bool(stage.get('pending_counterspell')), 'pending_movement': bool(stage.get('pending_movement')),
        'dice': rolls.copy()}
    capture(f'{label}-observed', facts)
    assert facts['wave_damage'] == 12 and current['caster_slots'] == {'1st': 2} and current['sentinel_hp'] == 94
    if slot:
        assert facts['pending_counterspell'] and facts['pending_movement'], facts
        assert facts['hp'] == {'target': 88, 'backup': 100} and facts['slots'][defender] == {'1st': 0}
        assert actual_prompt['caster_id'] == defender and positions['target'] == {'x': 4, 'y': 5}
        assert rolls == wave_dice + ([(20, 1)] if sequential else []) + [(20, 10)]
        assert attack['d20'] == 10 and attack['attack_total'] == 16 and attack['target_ac'] == 15
    elif sequential:
        assert not facts['pending_counterspell'] and facts['hp'] == {'target': 88, 'backup': 93}
        assert actual_prompt['trigger'] == 'ray_target_choice' and actual_prompt['ray_progress'] == {'current': 3, 'total': 3}
        assert positions['target'] == {'x': 4, 'y': 5} and len(ray['results']) == 2
        second = ray['results'][1]
        assert second['target_id'] == 'backup' and second['attack_roll']['attack_total'] == 16 and second['damage'] == 7
    else:
        assert not facts['pending_counterspell'] and not facts['pending_movement']
        assert facts['hp'] == {'target': 81, 'backup': 100} and positions['target'] == {'x': 5, 'y': 5}
        ready, = row['forced_movement']['ready_action_results']
        first = ready['dice_detail']['rays'][0]
        assert first['attack_roll']['attack_total'] == 16 and first['damage'] == 7
