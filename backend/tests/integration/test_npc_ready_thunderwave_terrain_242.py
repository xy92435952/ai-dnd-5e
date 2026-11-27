"""Native movement releases an already-paid NPC Thunderwave from a saved turn."""
from copy import deepcopy

import pytest

from services.combat_area_cast_service import capture_area_cast
from services.combat_ready_action_service import build_ready_spell_payload
from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from services.spell_service import spell_service
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import guest_prompt
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_indomitable_hazards import HAZARD
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


NPC = 'stored-thunderwave-caster'
WAVE = '雷鸣波'
FIRST_TILE = {'x': 6, 'y': 5}
LAST_TILE = {'x': 7, 'y': 5}
ROLLS = [(20, 1), (8, 4), (8, 4), (6, 5), (20, 1)]


async def saved_npc_wave(db, battle, combat_turn_intent, mode):
    session, combat, mover, observer, target_id, _, _, queue_dice, rolls = battle
    target, = deepcopy(session.game_state['enemies'])
    target['spell_slots'] = {'1st': int(mode != 'exhausted')}
    target['resistances'] = ['thunder']
    derived = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}
    caster = {'id': NPC, 'name': 'Saved wave caster', 'hp_current': 100, 'level': 5,
        'known_spells': [WAVE], 'spell_slots': {'1st': 1}, 'derived': derived,
        'concentration': build_ready_spell_concentration_name(WAVE), 'conditions': []}
    ready = build_ready_spell_payload(actor_id=NPC, actor_name=caster['name'],
        target_id=mover.id, target_name=mover.name, spell_name=WAVE, spell_level=1,
        trigger_match='any_movement', slot_already_consumed=True, slot_key='1st', slots_remaining=1)
    ready.update(area_spell_policy=1, aoe_direction='1_0', area_include_origin=False,
        area_face_offset_ft=0, area_cast_snapshot=capture_area_cast(caster, spell_service.get(WAVE), 1, derived))
    if mode == 'unpaid':
        ready.pop('slot_already_consumed')
    if mode not in {'decline', 'counter'}:
        observer.known_spells = observer.prepared_spells = []
        observer.spell_slots = {}
    session.game_state = {**session.game_state, 'enemies': [caster, target]}
    combat.turn_order = [row for row in combat.turn_order if row['character_id'] != NPC]
    combat.turn_order = [*combat.turn_order,
        {'character_id': NPC, 'name': caster['name'], 'initiative': 1, 'is_enemy': True}]
    combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order) if row['character_id'] == mover.id)
    combat.turn_states = {NPC: {'action_used': True, 'ready_action': ready},
        **({target_id: {'reaction_used': True}} if mode == 'spent' else {})}
    combat.entity_positions = {NPC: {'x': 4, 'y': 5}, target_id: {'x': 5, 'y': 5},
        mover.id: {'x': 3, 'y': 8}, observer.id: {'x': 12, 'y': 5}}
    combat.grid_data = {**combat.grid_data, '6_5': {**HAZARD, 'damage_type': 'fire'}}
    await db.commit()
    queue_dice(d20=[1, 1], damage=[4, 4, 5])
    rolls.clear()
    move = await combat_turn_intent(session.id, {'entity_id': mover.id, 'to_x': 3, 'to_y': 10})
    return f'/game/combat/{session.id}', move


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['automatic', 'exhausted', 'spent', 'unpaid', 'decline', 'counter'])
async def test_saved_npc_ready_wave_keeps_original_paid_move_and_terrain(
        client, db_session, authentic_absorber, combat_turn_intent, mode):
    battle = authentic_absorber
    session, combat, mover, observer, target_id, host, guest, _, rolls = battle
    url, move = await saved_npc_wave(db_session, battle, combat_turn_intent, mode)
    opening = await request(client, 'saved-npc-wave-move', url + '/move', host, move)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    caster, target = session.game_state['enemies']
    assert caster['spell_slots'] == {'1st': 1}
    if mode == 'unpaid':
        assert not rolls and target['hp_current'] == 100
        assert not opening['pending_movement'] and not get_turn_state(combat, NPC).get('reaction_used')
        assert opening['ready_action_results'][0]['reason'] == 'enemy_ready_spell_slots_not_supported'
        return
    assert rolls == ROLLS
    assert get_turn_state(combat, NPC)['reaction_used'] and caster.get('concentration') is None
    assert not get_turn_state(combat, NPC).get('ready_action')
    if mode in {'decline', 'counter'}:
        assert opening.get('pending_counterspell') and opening.get('pending_movement'), (
            mode, target['hp_current'], target['spell_slots'], combat.entity_positions[target_id])
        assert not opening.get('reaction_prompt')
        assert target['hp_current'] == 96 and target['spell_slots'] == {'1st': 0}
        assert combat.entity_positions[target_id] == FIRST_TILE
        assert combat.entity_positions[mover.id] == {'x': 3, 'y': 9}
        window, = windows(session).values()
        assert window.caster_id == target_id and window.pending_snapshot['saving_throw']['d20'] == 1
        assert await request(client, 'saved-npc-wave-waiting-move', url + '/move', host, move) == opening
        prompt = await guest_prompt(client, 'saved-npc-wave-observer', url, guest, observer, target_id)
        respond = (choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
            if mode == 'counter' else choice(observer, combat, prompt, 'decline'))
        await request(client, 'saved-npc-wave-observer-unauthorized', url + '/reaction', host, respond, status=403)
        if mode == 'counter':
            gameplay = read_gameplay_state(session)
            original = deepcopy(gameplay)
            key = f"move:{move['request_id']}"
            gameplay.adjudication.combat_commands[key].fingerprint = 'altered'
            write_gameplay_state(session, gameplay)
            await db_session.commit()
            await request(client, 'saved-npc-wave-altered-move', url + '/reaction', guest, respond, status=409)
            await db_session.refresh(session)
            await db_session.refresh(observer)
            assert observer.spell_slots == {'3rd': 1} and rolls == ROLLS
            assert session.game_state['enemies'][1]['hp_current'] == 96
            write_gameplay_state(session, original)
            await db_session.commit()
        settled = await request(client, 'saved-npc-wave-observer-action', url + '/reaction', guest, respond)
        assert await request(client, 'saved-npc-wave-observer-replay', url + '/reaction', guest, respond) == settled
        assert settled['target_state']['target_id'] == target_id
        await db_session.refresh(session)
        await db_session.refresh(combat)
        caster, target = session.game_state['enemies']
    damage = 2 if mode in {'automatic', 'decline'} else 5
    assert (target['hp_current'], target['spell_slots']) == (
        96 - damage, {'1st': int(mode == 'spent')}), (mode, target['hp_current'], target['spell_slots'])
    assert get_turn_state(combat, target_id)['reaction_used'] is (mode != 'exhausted')
    assert combat.entity_positions[target_id] == LAST_TILE
    assert combat.entity_positions[mover.id] == {'x': 3, 'y': 10}
    terminal = await request(client, 'saved-npc-wave-terminal', url + '/move', host, move)
    assert terminal['movement_used'] == 2 and not terminal.get('pending_movement')
    assert not terminal.get('pending_counterspell')
    resolved, = terminal['ready_action_results']
    assert resolved['actor_id'] == NPC
    target_result, = resolved['target_results']
    assert (target_result['target_id'], target_result['damage'], target_result['save']['d20']) == (
        target_id, 4, 1)
    assert target_result['forced_movement']['distance_ft'] == 10
    injury, = target_result['forced_movement']['hazards']
    assert (injury['rolled_damage'], injury['saving_throw']['d20'], injury['final_damage']) == (5, 1, damage)
    assert await request(client, 'saved-npc-wave-terminal-replay', url + '/move', host, move) == terminal
    assert rolls == ROLLS
