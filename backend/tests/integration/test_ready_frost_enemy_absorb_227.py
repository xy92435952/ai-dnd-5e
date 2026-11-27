"""A real readied Ray of Frost keeps its damage and original caster's clock."""
from copy import deepcopy
import os

import pytest

from api.combat.schemas import MoveRequest, ReactionRequest, ReadyActionRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from services.ray_of_frost_service import sources, speed_reduction
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode, damage', [('decline', 6), ('counterspell', 12), ('exhausted', 12)])
async def test_readied_frost_absorb_keeps_original_dice_and_slow(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode, damage):
    if directory := os.environ.get('B227_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, caster, combat, headers, _, observer = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    for wizard, level in ((caster, 11), (observer, 5)):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, level
        wizard.ability_scores, wizard.derived = deepcopy(scores), calc_derived('Wizard', level, scores)
        wizard.equipment, wizard.class_resources = {}, {}
    caster.known_spells, caster.prepared_spells, caster.cantrips, caster.spell_slots = [], [], ['Ray of Frost'], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.cantrips, observer.spell_slots = [], {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    npc_slot = int(mode != 'exhausted')
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy.update(name='Ice ward', char_class='Wizard', level=5, ability_scores=deepcopy(scores),
        known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'], spell_slots={'1st': npc_slot},
        equipment={}, class_resources={}, conditions=[], condition_durations={})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5}}
    combat.grid_data = {}
    await db_session.commit()

    async def native(label, route, payload):
        return await request(client, f'ready-frost-{mode}-{label}', url + route, headers, payload)

    rng, rolls = recorded_dice
    rng(d20=[10], damage=[3, 5, 4])
    expected_dice = [(20, 10), (8, 3), (8, 5), (8, 4)]
    declaration = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Ray of Frost', 'spell_level': 0})
    declared = await native('authored-ready', '/ready-action', declaration)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used'] and not rolls
    for index in (1, 2):
        ended = await native(f'next-turn-{index}', '/end-turn', await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == index
    # Preserve originally declared total level/dice if the live character changes before release.
    await db_session.refresh(caster)
    caster.level = 3
    caster.derived = calc_derived('Wizard', 3, scores)
    await db_session.commit()
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await native('ordinary-ai-movement', '/ai-turn', ai)
    assert opening['pending_movement'] and opening['entity_positions']['target'] == {'x': 7, 'y': 5}
    assert opening['reaction_prompt']['trigger'] == 'readied_spell' and not rolls
    await db_session.refresh(combat)
    move = MoveRequest(**movement_frame(combat, 'target', 0)['request'])
    release = ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell')
    activated = await native('actual-ready-release', '/reaction', release)
    for row in (session, combat, caster):
        await db_session.refresh(row)
    enemy = session.game_state['enemies'][0]
    assert enemy['spell_slots'] == {'1st': 0}
    assert caster.spell_slots == {} and caster.concentration is None and rolls == expected_dice
    keys = [(f"ready:{declaration['request_id']}", caster.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        (f'move:{move.request_id}', 'target', move_command_payload(move)),
        (f"reaction:{release['pending_reaction_id']}", caster.id, reaction_command_payload(ReactionRequest(**release)))]
    for key, actor, payload in keys:
        receipt = combat_receipt(session, key)
        assert receipt.actor_character_id == actor and receipt.fingerprint == combat_command_fingerprint(payload)
    counter = None
    if npc_slot:
        assert activated['pending_counterspell'] and activated['pending_movement'] and activated['pending_defense']
        assert enemy['hp_current'] == 100 and not sources(enemy)
        hit = combat.turn_states[caster.id][FRAME]['context']['pending']
        original = hit['single_cast_snapshot']['spell']['ray_of_frost_damage_snapshot']
        assert original == {'version': 1, 'character_level': 11, 'damage_dice': '3d8', 'damage_type': 'cold'}
        assert hit['single_damage']['raw_damage'] == 12 and not hit['single_damage'].get('application')
        assert hit['attack_roll']['d20'] == 10 and hit['attack_roll']['attack_total'] == 17
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'target' and window.cast_state['movement_owner_id'] == 'target'
        waiting = await native('exact-waiting-ai', '/ai-turn', ai)
        assert waiting['pending_counterspell'] and waiting['pending_movement']
        assert await native('exact-waiting-release', '/reaction', release) == activated
        counter = counter_choice(observer, combat, activated['reaction_prompt'], mode,
            **({'spell_slot_level': 3} if mode == 'counterspell' else {}))
        settled = await native('counter-decision', '/reaction', counter)
        assert not settled.get('pending_counterspell') and not settled.get('pending_movement')
        assert await native('exact-counter-decision', '/reaction', counter) == settled
    else:
        assert not activated.get('pending_counterspell') and not activated.get('pending_movement')

    finished = await native('terminal-release', '/reaction', release)
    result, = finished['movement_result']['ready_action_results']
    assert result['damage'] == damage and result['attack_result']['d20'] == 10
    assert result['dice_detail']['damage_components'][0]['damage_type'] == 'cold'
    if npc_slot:
        absorb, = result['dice_detail']['enemy_absorptions']
        assert (absorb['damage_type'], absorb['original_damage'], absorb['reduced_damage']) == ('cold', 12, damage)
        assert absorb['counterspelled'] is (mode == 'counterspell')
    else:
        assert not result['dice_detail'].get('enemy_absorptions')
    for row in (session, combat, observer):
        await db_session.refresh(row)
    enemy = session.game_state['enemies'][0]
    slow, = sources(enemy)
    assert slow['caster_id'] == caster.id and speed_reduction(enemy) == 10
    assert slow['ray_frost_clock']['applied_turn_token'] == ai['expected_turn_token']
    assert enemy['hp_current'] == 100 - damage and combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == 2 and observer.spell_slots == {'3rd': int(mode != 'counterspell')}
    assert await native('exact-declaration', '/ready-action', declaration) == declared
    assert await native('exact-terminal-release', '/reaction', release) == finished
    if counter:
        terminal = await native('finish-original-ai', '/ai-turn', ai)
        assert terminal['next_turn_index'] == 0
        await db_session.refresh(session)
        assert not sources(session.game_state['enemies'][0])
        assert await native('exact-terminal-ai', '/ai-turn', ai) == terminal
    assert rolls == expected_dice and planner.await_count == 1
