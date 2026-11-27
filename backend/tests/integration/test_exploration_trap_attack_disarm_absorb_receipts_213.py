"""Native attack and failed-disarm traps preserve the exact injury and command ancestry."""
from copy import deepcopy
import json
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from schemas.gameplay import WorldEntity
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.exploration_reaction_service import pending_exploration_reaction
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from services.langgraph_client import langgraph_client
from services.long_casting_clock_service import world_tick
from tests.integration.test_exploration_trap_absorb_receipts_212 import (
    add_observer, action_fingerprint, action_receipt, change_action_fingerprint, check_public,
)
from tests.integration.test_mending_targets import scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401
from tests.integration.test_world_banishment_absorb_164 import saved_state


pytestmark = pytest.mark.integration
TRAP_PRIVATE = '_exploration_trap_absorb'
NEXT = {'text': 'Examine the unlatched furnace', 'kind': 'explore'}
ENEMY = 'furnace-counter-mage'


def setup_wizard(wizard, known):
    wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
    wizard.ability_scores = {'str': 10, 'dex': 10, 'con': 14, 'int': 16, 'wis': 10, 'cha': 10}
    wizard.derived = {**calc_derived('Wizard', 5, wizard.ability_scores), 'hp_max': 30}
    wizard.hp_current, wizard.equipment, wizard.class_resources = 30, {}, {}
    wizard.conditions, wizard.condition_durations = [], {}
    wizard.known_spells = wizard.prepared_spells = list(known)
    wizard.spell_slots = {'1st': 2, '3rd': 1} if 'Absorb Elements' in known else {
        '3rd': 1} if 'Counterspell' in known else {}


def prepare_counter(session):
    enemy = {'id': ENEMY, 'source_monster_id': ENEMY, 'name': 'Furnace counter mage',
        'hp_current': 10, 'char_class': 'Wizard', 'known_spells': ['Counterspell'],
        'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
        'derived': {'spell_ability': 'int', 'ability_modifiers': {'int': 3}},
        'conditions': [], 'equipment': {}, 'class_resources': {}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    current = read_gameplay_state(session)
    current.world.entities[ENEMY] = WorldEntity(id=ENEMY, kind='npc', name=enemy['name'])
    write_gameplay_state(session, current)


def check_trap_dice(body, trap_id, actor, target, *, attack, injury, hit):
    rows = [row for row in body['dice_display'] if row.get('kind') in {
        'attack_roll', 'ability_check', 'saving_throw', 'damage'}]
    if attack:
        roll, *rows = rows
        assert roll['kind'] == 'attack_roll' and roll['target_id'] == target
        assert roll['trap_id'] == trap_id and roll['hit'] is hit and roll['raw'] == (15 if hit else 1)
        assert roll['total'] == (23 if hit else 9)
    else:
        disarm, *rows = rows
        assert disarm['kind'] == 'ability_check' and disarm['actor_id'] == actor and disarm['trap_id'] == trap_id
        assert disarm['raw'] == (2 if hit else 20) and disarm['success'] is not hit
        assert disarm['triggered'] is hit and disarm['dc'] == 15
        if hit:
            save, *rows = rows
            assert save['kind'] == 'saving_throw' and save['raw'] == 4
            assert not save['success'] and save['target_id'] == target and save['dc'] == 15
    if hit:
        damage, = rows
        assert damage['kind'] == 'damage' and damage['total'] == injury
        assert damage['rolls'] == [6] and damage['raw'] == 6 and damage['damage_type'] == 'fire'
        assert damage['target_id'] == target
    else:
        assert not rows


@pytest.mark.parametrize('mode', (
    'attack-absorb', 'attack-decline', 'attack-counter-counter', 'attack-miss',
    'disarm-guest-absorb', 'disarm-guest-decline', 'disarm-success',
))
async def test_native_authored_trap_sources_preserve_real_actor_damage_and_receipts(
        client, db_session, sample_user, sample_session, sample_character,
        recorded_dice, monkeypatch, mode):
    session, actor = sample_session, sample_character
    if directory := os.environ.get('C213_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    attack = mode.startswith('attack')
    nested = mode == 'attack-counter-counter'
    controlled_guest = 'guest' in mode or nested
    hit = mode not in {'attack-miss', 'disarm-success'}
    accepts = hit and 'decline' not in mode
    expected_damage = 3 if accepts else 6 if hit else 0
    auth = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    setup_wizard(actor, ['Counterspell'] if nested else [] if controlled_guest else ['Absorb Elements'])
    victim, victim_auth = (await add_observer(db_session, session, actor)) if controlled_guest else (actor, auth)
    if controlled_guest:
        setup_wizard(victim, ['Absorb Elements'])
    if nested:
        prepare_counter(session)
    location = ({victim.id: {'x': 20, 'y': 5}, ENEMY: {'x': 12, 'y': 5}} if nested
        else {victim.id: {'x': 6 if controlled_guest else 5, 'y': 5}})
    scene(session, actor, location)
    await db_session.commit()
    url = f'/game/sessions/{session.id}'
    child_path = url + '/exploration-reaction'
    initial_tick = world_tick(session)
    actor_id, victim_id = actor.id, victim.id

    async def native(tag, path, body=None, *, user=auth, status=200):
        result = await request(client, f'{mode}-{tag}', path, user, body, status=status)
        if status == 200:
            check_public(result)
        return result

    async def snapshot():
        frozen = await saved_state(db_session, session, victim)
        if controlled_guest:
            await db_session.refresh(actor)
        return frozen, deepcopy((actor.hp_current, actor.spell_slots))

    trap_id = str(uuid4())
    trap = {'id': trap_id, 'name': 'Cinder latch', 'attack_bonus': 8, 'save_ability': 'dex',
            'save_dc': 15, 'disarm_dc': 15, 'trigger_on_failed_disarm': True, 'half_on_save': False,
            'damage_type': 'fire', 'damage_dice': '1d6'}
    proposal = {'actor_id': actor.id, 'target_id': victim.id, 'trap': trap}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The cinder latch catches the nearest hand.',
        'needs_check': {'required': False},
        'state_delta': {'trap_attacks' if attack else 'trap_disarms': [proposal]},
        'player_choices': [NEXT],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    raw_d20 = [15 if hit else 1] if attack else [2, 4] if hit else [20]
    rng, rolls = recorded_dice
    rng(d20=raw_d20, damage=[6] if hit else [])
    original_rolls = [(20, die) for die in raw_d20] + ([(6, 6)] if hit else [])
    root = {'session_id': session.id, 'character_id': actor.id, 'idempotency_key': str(uuid4()),
            'action_text': 'I inspect the latch mechanism.'}

    initial = await native('actual-action', '/game/action', root)
    beginning = await snapshot()
    assert await native('same-waiting-action', '/game/action', root) == initial
    assert await snapshot() == beginning and rolls == original_rolls
    assert action_receipt(session, root)['fingerprint'] == action_fingerprint(session, root)
    persisted = pending_exploration_reaction(session)
    opening = {'hp': victim.hp_current, 'slots': victim.spell_slots, 'dice': list(rolls),
        'public_prompt': initial['exploration_reaction_prompt'], 'raw_prompt': persisted,
        'trap_state': (session.game_state.get('trap_states') or {}).get(trap_id)}
    capture(f'{mode}-opening', opening)
    if hit:
        assert opening['hp'] == 30 and persisted and persisted['type'] == 'absorb_elements', opening
        assert victim.spell_slots == {'1st': 2, '3rd': 1} and not budget(session).used
        assert not initial['player_choices'] and world_tick(session) == initial_tick
        origin = persisted[TRAP_PRIVATE]
        assert origin['trap']['id'] == trap_id and origin['target_id'] == victim.id
        assert origin['resolution']['damage_roll']['rolls'] == [6] and origin['resolution']['final_damage'] == 6
        assert origin['source_kind'] == ('trap_attack' if attack else 'trap_disarm')
        if attack:
            assert origin['resolution']['attack']['d20'] == 15 and origin['resolution']['hit']
            assert not initial['dice_display']
        else:
            original_check, = initial['dice_display']
            assert original_check['kind'] == 'ability_check' and original_check['actor_id'] == actor_id
            assert original_check['raw'] == 2 and original_check['triggered']
            assert origin['resolution']['save']['d20'] == 4 and not origin['resolution']['saved']
            prior_check = opening['trap_state']
            assert prior_check['last_actor_id'] == actor_id and prior_check['last_check']['total'] == 2
        if controlled_guest:
            assert initial['exploration_reaction_prompt'] is None
            host_view = await native('host-view-waiting', url)
            assert not host_view['game_state'].get('pending_exploration_reaction')
        view = await native('victim-view-waiting', url, user=victim_auth)
        prompt = view['game_state']['pending_exploration_reaction']
        assert prompt['id'] == persisted['id'] and prompt['reactor_character_id'] == victim_id
        assert prompt['damage_before'] == 6 and prompt['damage_after'] == 3
        assert [option['spell_slot_level'] for option in prompt['options']] == [1, 3]
        choice = {'prompt_id': prompt['id'], 'character_id': victim_id,
            'reaction_type': 'absorb_elements' if accepts else 'decline',
            **({'spell_slot_level': 3} if accepts else {})}
        if controlled_guest:
            await native('actor-cannot-decide-for-victim', child_path, choice, status=403)
            assert await snapshot() == beginning and rolls == original_rolls

        if mode in {'attack-absorb', 'disarm-guest-absorb'}:
            original_row = read_gameplay_state(session).adjudication.exploration_consequences
            assert original_row.id == origin['source_action_id'] and original_row.waiting_prompt_id == prompt['id']
            edited = read_gameplay_state(session)
            step = edited.adjudication.exploration_consequences.steps[original_row.cursor - 1]
            assert step['kind'] == ('trap_attack' if attack else 'trap_disarm')
            step['kind'] = 'trap_trigger'
            write_gameplay_state(session, edited)
            await db_session.commit()
            bad_source = await snapshot()
            await native('aliased-stored-source-denied', child_path, choice, user=victim_auth, status=409)
            assert await snapshot() == bad_source and rolls == original_rolls
            edited = read_gameplay_state(session)
            edited.adjudication.exploration_consequences = original_row
            write_gameplay_state(session, edited)
            await db_session.commit()
            if not attack:
                edited = read_gameplay_state(session)
                step = edited.adjudication.exploration_consequences.steps[original_row.cursor - 1]
                step['payload']['actor_id'] = victim_id
                write_gameplay_state(session, edited)
                await db_session.commit()
                bad_actor = await snapshot()
                await native('wrong-disarm-actor-denied', child_path, choice, user=victim_auth, status=409)
                assert await snapshot() == bad_actor and rolls == original_rolls
                edited = read_gameplay_state(session)
                edited.adjudication.exploration_consequences = original_row
                write_gameplay_state(session, edited)
                await db_session.commit()
            fingerprint = action_fingerprint(session, root)
            await change_action_fingerprint(db_session, session, root, '0' * 64)
            invalid = await snapshot()
            await native('changed-parent-fingerprint-denied', child_path, choice, user=victim_auth, status=409)
            assert await snapshot() == invalid and rolls == original_rolls
            await change_action_fingerprint(db_session, session, root, fingerprint)

        done = await native('actual-absorb-choice', child_path, choice, user=victim_auth)
        if nested:
            paid = done
            await snapshot()
            assert victim.hp_current == actor.hp_current == 30 and victim.spell_slots == {'1st': 2, '3rd': 0}
            assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
            assert rolls == original_rolls and 'absorb_elements' not in victim.class_resources
            assert await native('same-paid-choice', child_path, choice, user=victim_auth) == paid
            board = await native('host-witnesses-enemy-counter', url)
            counter = board['game_state']['pending_exploration_reaction']
            assert counter['type'] == 'counterspell' and counter['caster_id'] == ENEMY
            assert counter['reactor_character_id'] == actor_id and counter['target_character_id'] == victim_id
            assert [item['spell_slot_level'] for item in counter['options']] == [3]
            current, = windows(session).values()
            saved_original = current.cast_state['original_absorb_pending'][TRAP_PRIVATE]
            assert saved_original['resolution']['attack']['d20'] == 15
            parent_before_counter = await native('root-follows-authorized-counter', '/game/action', root)
            assert parent_before_counter['exploration_reaction_prompt']['id'] == counter['id']
            counter_choice = {'prompt_id': counter['id'], 'character_id': actor_id,
                              'reaction_type': 'counterspell', 'spell_slot_level': 3}
            await native('victim-cannot-counter-for-actor', child_path, counter_choice, user=victim_auth, status=403)
            done = await native('actual-counter-counter', child_path, counter_choice)
            for index in (1, 2):
                assert await native(f'terminal-counter-replay-{index}', child_path, counter_choice) == done
        assert not done['exploration_reaction_prompt'] and done['target_state']['hp_current'] == 30 - expected_damage
        if accepts and not nested:
            assert done['reaction_effect']['slot_level'] == 3 and done['reaction_effect']['damage_dice'] == '3d6'
        terminal_before_replays = await snapshot()
        alternative = {**choice, 'spell_slot_level': 1} if accepts else {**choice, 'reaction_type': 'absorb_elements'}
        await native('changed-terminal-choice-denied', child_path, alternative, user=victim_auth, status=409)
        children = [await native(f'terminal-absorb-replay-{index}', child_path, choice, user=victim_auth)
            for index in (1, 2)]
        assert children[0] == children[1] and not children[0]['exploration_reaction_prompt']
        if not nested:
            assert children[0] == done
    else:
        assert not persisted and not initial['exploration_reaction_prompt']
        terminal_before_replays = beginning

    parents = [await native(f'terminal-root-replay-{index}', '/game/action', root) for index in (1, 2)]
    assert parents[0] == parents[1] and parents[0]['player_choices'] == [NEXT]
    assert parents[0]['narrative'] == initial['narrative'] and not parents[0]['exploration_reaction_prompt']
    check_trap_dice(parents[0], trap_id, actor_id, victim_id, attack=attack, injury=expected_damage, hit=hit)
    assert await snapshot() == terminal_before_replays and rolls == original_rolls
    state = session.game_state['trap_states'][trap_id]
    if attack:
        assert state['last_target_id'] == victim_id and state['last_attack']['hit'] is hit
        assert state['last_attack']['damage'] == expected_damage
    else:
        assert state['last_actor_id'] == actor_id and state['last_check']['success'] is not hit
        assert state['disarmed'] is not hit and state['triggered'] is hit
        if hit:
            assert state['last_target_id'] == victim_id and state['last_trigger']['damage'] == expected_damage
            assert state['last_check']['total'] == 2
    assert victim.hp_current == 30 - expected_damage and victim.spell_slots == {'1st': 2, '3rd': int(not accepts)}
    if controlled_guest:
        assert actor.hp_current == 30 and actor.spell_slots == ({'3rd': 0} if nested else {})
    assert ('absorb_elements' in victim.class_resources) is accepts
    if accepts:
        assert victim.class_resources['absorb_elements']['damage_dice'] == '3d6' and 'fire_resistance' in victim.conditions
    assert set(budget(session).used) == ({victim_id, actor_id, ENEMY} if nested else {victim_id} if accepts else set())
    assert world_tick(session) == initial_tick and not pending_exploration_reaction(session) and not windows(session)
    assert not read_gameplay_state(session).adjudication.exploration_consequences
    dm.assert_awaited_once()
    capture(f'{mode}-terminal', {'hp': victim.hp_current, 'slots': victim.spell_slots, 'dice': rolls,
        'trap': state, 'actor_id': actor_id, 'victim_id': victim_id, 'actor_hp': actor.hp_current,
        'reaction_ids': list(budget(session).used), 'rider': victim.class_resources.get('absorb_elements')})
