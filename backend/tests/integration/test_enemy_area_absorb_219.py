"""Two authored enemies defend an ordinary Fireball before its shared damage is applied."""
import json
import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from api.combat.schemas import ReactionRequest, SpellConfirmRequest, SpellRollRequest
from models import CombatState, Module, Session, User
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.langgraph_client import langgraph_client
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_enemy_absorb_native_218 import ABSORB_ELEMENTS, MONSTER_ID, authored_package
from tests.integration.test_enemy_spell_shield_counters_188 import saved
from tests.integration.test_fireball_149_acceptance import assert_public, dictionaries
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
SECOND_ID = 'elemental-archive-sentry'
SHARED_DICE = [1, 2, 3, 4, 4, 3, 2, 5]
INITIATIVE = [(20, 19), (20, 9), (20, 7)]
CAST_ROLLS = [*INITIATIVE, (20, 4), (20, 17), *((6, value) for value in SHARED_DICE)]


def area_package(mode):
    first, package = authored_package('exhausted' if mode == 'exhausted' else 'prepared-lowest-slot')
    second_ring = int(mode == 'two-wardens')
    second = {**first, 'id': SECOND_ID, 'name': 'Elemental archive sentry', 'spell_slots': {'1st': second_ring}}
    content = package['content']
    content['monsters'] = [first, second]
    content['scenes'][0]['description'] = 'An open hall with a wide passage between the party and both wardens.'
    content['scenes'][0]['combat_start'] = {
        'party': [{'x': 2, 'y': 5, 'z': 0}],
        'enemies': {MONSTER_ID: [{'x': 8, 'y': 5, 'z': 0}], SECOND_ID: [{'x': 9, 'y': 6, 'z': 0}]},
    }
    return package


def native_facts(state, ids):
    return {
        'hp': [state['enemies'][identity]['hp_current'] for identity in ids],
        'slots': [state['enemies'][identity]['spell_slots'] for identity in ids],
        'reaction_used': [bool(state['turn_states'].get(identity, {}).get('reaction_used')) for identity in ids],
        'fire_resistance': ['fire_resistance' in state['enemies'][identity]['conditions'] for identity in ids],
        'caster_slots': state['caster_slots'],
    }


@pytest.mark.parametrize('mode', ['decline', 'counterspell', 'two-wardens', 'direct-decline', 'exhausted'])
async def test_enemy_absorb_before_any_fireball_injury(
        client, db_session, sample_user, sample_character, upload_env, recorded_dice, monkeypatch, mode):
    if directory := os.environ.get('C219_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    caster = sample_character
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    scores = dict(str=10, dex=10, con=14, int=16, wis=10, cha=10)
    caster.ability_scores, caster.derived = scores, calc_derived('Wizard', 5, scores)
    caster.hp_current = 30
    caster.known_spells = caster.prepared_spells = ['Fireball', 'Counterspell']
    caster.spell_slots = {'3rd': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    caster.class_resources, caster.conditions = {}, []
    outsider = User(id=str(uuid4()), username=f'c219-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add(outsider)
    await db_session.commit()
    outsider_headers = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}

    package = area_package(mode)
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200 and imported.json()['status'] == 'done', imported.text
    upload_env[1].assert_not_called()
    module = await db_session.get(Module, imported.json()['id'])
    assert module.parsed_content['authored_schema_version'] == 1
    original_sources = module.parsed_content['monsters']
    assert [monster['id'] for monster in original_sources] == [MONSTER_ID, SECOND_ID]
    assert all(monster['prepared_spells'] == [ABSORB_ELEMENTS] for monster in original_sources)
    initial_slots = [monster['spell_slots'] for monster in original_sources]
    capture(f'{mode}-author-upload', original_sources, status=imported.status_code, request=package)

    headers = auth(sample_user)
    session_body = {'module_id': module.id, 'player_character_id': caster.id, 'companion_ids': []}
    created = await request(client, f'{mode}-session', '/game/sessions', headers, session_body)
    session = await db_session.get(Session, created['session_id'])
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration',
        'narrative': 'Both wardens enter the open hall.',
        'needs_check': {'required': False},
        'player_choices': [],
        'state_delta': {
            'combat_trigger': True,
            'initial_enemies': [{'monster_id': MONSTER_ID}, {'monster_id': SECOND_ID}],
            'time_cost_minutes': 0,
        },
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    rng, rolls = recorded_dice
    rng(d20=[19, 9, 7, 4, 17], damage=SHARED_DICE)
    entry = {'session_id': session.id, 'character_id': caster.id, 'action_text': 'Enter the wide archive hall.',
             'idempotency_key': str(uuid4())}
    opened = await request(client, f'{mode}-entry', '/game/action', headers, entry)
    assert opened['combat_triggered']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    first, second = session.game_state['enemies']
    ids = [first['id'], second['id']]
    assert [row['source_monster_id'] for row in (first, second)] == [MONSTER_ID, SECOND_ID]
    assert [row['spell_slots'] for row in (first, second)] == initial_slots
    assert all(row['prepared_spells'] == [ABSORB_ELEMENTS] for row in (first, second))
    assert [row['character_id'] for row in combat.turn_order] == [caster.id, *ids]
    assert [combat.entity_positions[identity]['x'] for identity in [caster.id, *ids]] == [2, 8, 9]
    assert rolls == INITIATIVE
    url = f'/game/combat/{session.id}'

    async def native(name, route='', body=None, *, identity=headers, status=200):
        result = await request(client, f'{mode}-{name}', url + route, identity, body, status=status)
        if status == 200:
            assert_public(result)
            private = {'pending_enemy_spell_absorb', 'area_absorb_roll_origin', 'area_absorb_origins',
                       'enemy_absorb_target_absent'}
            for row in dictionaries(result):
                assert not private.intersection(row), private.intersection(row)
        return result

    proposal = {'caster_id': caster.id, 'target_ids': [], 'spell_name': 'Fireball', 'spell_level': 3,
                'aoe_center': '8_5', 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
                'request_id': str(uuid4())}
    roll_key = f"spell-roll:{proposal['request_id']}"
    direct = mode == 'direct-decline'
    if direct:
        step = await native('original-direct', '/spell', proposal)
        await db_session.refresh(session)
        prepared = combat_receipt(session, roll_key).response
    else:
        prepared = await native('original-proposal', '/spell-roll', proposal)
        unopened = await saved(db_session, session, combat, caster, caster)
        assert native_facts(unopened, ids) == {
            'hp': [100, 100], 'slots': initial_slots, 'reaction_used': [False, False],
            'fire_resistance': [False, False], 'caster_slots': {'3rd': 2},
        }
        assert await native('original-proposal-replay', '/spell-roll', proposal) == prepared
        assert rolls == INITIATIVE
        assert await saved(db_session, session, combat, caster, caster) == unopened
    roll_fp = origin(session, combat, roll_key, caster.id,
                     SpellRollRequest(**proposal).model_dump(exclude={'d20_value', 'second_d20_value', 'ray_targeting',
                         'spell_damage_type', 'area_include_origin', 'area_face_offset_ft'}))

    cmd = {'pending_spell_id': prepared['pending_spell_id']}
    confirm_key = f"spell-confirm:{cmd['pending_spell_id']}"
    parent_route, parent_body = ('/spell', proposal) if direct else ('/spell-confirm', cmd)
    if not direct:
        step = await native('original-confirm', parent_route, parent_body)
    opening = await saved(db_session, session, combat, caster, caster)
    fingerprint = origin(session, combat, confirm_key, caster.id,
                         SpellConfirmRequest(**cmd).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'}))
    assert rolls == CAST_ROLLS
    capture(f'{mode}-observed-original-confirm', {
        **native_facts(opening, ids), 'pending_counterspell': bool(step.get('pending_counterspell')),
        'damage': step.get('damage'), 'original_target_results': step.get('target_results'),
        'dice': list(rolls), 'proposal_fingerprint': roll_fp, 'confirm_fingerprint': fingerprint,
    })
    assert await native('original-confirm-replay', parent_route, parent_body) == step
    assert await saved(db_session, session, combat, caster, caster) == opening and rolls == CAST_ROLLS

    accepted = []
    when_eligible = [] if mode == 'exhausted' else ids if mode == 'two-wardens' else ids[:1]
    for index, defending_id in enumerate(when_eligible):
        paused = await saved(db_session, session, combat, caster, caster)
        assert step.get('pending_counterspell') and step['pending_save'] and step['pending_defense'], step
        assert native_facts(paused, ids)['hp'] == [100, 100]
        assert native_facts(paused, ids)['caster_slots'] == {'3rd': 1}
        assert paused['turn_states'][defending_id]['reaction_used']
        assert paused['enemies'][defending_id]['spell_slots']['1st'] == 0
        assert 'fire_resistance' not in paused['enemies'][defending_id]['conditions']
        assert not paused['turn_states'][caster.id]['reaction_used'] and rolls == CAST_ROLLS
        windows = read_gameplay_state(session).adjudication.instant_counter_windows
        (window,) = windows.values()
        assert [(frame.caster_id, frame.side, frame.spell_level) for frame in window.stack] == [
            (defending_id, 'enemy', 1)]
        stored_cast = window.pending_snapshot
        assert stored_cast['area_sequence']['targets'] == ids
        assert stored_cast['area_sequence']['index'] == index
        assert stored_cast['area_sequence']['shared_damage']['raw'] == sum(SHARED_DICE)
        assert stored_cast['area_sequence']['shared_damage']['dice']['base_roll']['rolls'] == SHARED_DICE
        original_saves = stored_cast['save_resolution']['phase']['results']
        assert [(original_saves[key]['d20'], original_saves[key]['success']) for key in ids] == [(4, False), (17, True)]

        board = await native(f'authorized-board-{index}')
        prompt = board['turn_states'][caster.id]['pending_spell_reaction']
        assert step['reaction_prompt'] == prompt and prompt['caster_id'] == defending_id
        assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] in {'Absorb Elements', '吸收元素'}
        assert prompt['spell_level'] == 1 and [row['spell_slot_level'] for row in prompt['options']] == [3]
        if accepted:
            earlier = await native('earlier-child-follows-second', '/reaction', accepted[0])
            assert earlier == step and earlier['reaction_prompt'] == prompt
            parent = await native('replay-current-parent', parent_route, parent_body)
            reaction_fields = {'caster_turn_state', 'pending_reaction_id', 'reaction_resolved', 'reaction_type'}
            assert parent == {key: value for key, value in earlier.items() if key not in reaction_fields}
        response = 'counterspell' if mode == 'counterspell' else 'decline'
        reaction = choice(caster, combat, prompt, response,
                          **({'spell_slot_level': 3} if response == 'counterspell' else {}))
        await native(f'wrong-defender-{index}', '/reaction',
                     {**reaction, 'target_id': ids[1 - index]}, status=409)
        anchors = []
        if mode == 'counterspell':
            await native('unauthorized-reactor', '/reaction', reaction, identity=outsider_headers, status=403)
            anchors.extend([('confirm', confirm_key, fingerprint), ('proposal', roll_key, roll_fp)])
        if accepted:
            prior = accepted[0]
            key = f"reaction:{prior['pending_reaction_id']}"
            prior_fingerprint = origin(session, combat, key, caster.id,
                                       reaction_command_payload(ReactionRequest(**prior)))
            anchors.append(('earlier-child', key, prior_fingerprint))
        for name, key, original in anchors:
            state = read_gameplay_state(session)
            state.adjudication.combat_commands[key].fingerprint = '0' * 64
            write_gameplay_state(session, state)
            await db_session.commit()
            altered = await saved(db_session, session, combat, caster, caster)
            await native(f'changed-{name}-origin', '/reaction', reaction, status=409)
            assert await saved(db_session, session, combat, caster, caster) == altered and rolls == CAST_ROLLS
            state = read_gameplay_state(session)
            state.adjudication.combat_commands[key].fingerprint = original
            write_gameplay_state(session, state)
            await db_session.commit()
        assert await saved(db_session, session, combat, caster, caster) == paused and rolls == CAST_ROLLS
        step = await native(f'child-{index}', '/reaction', reaction)
        accepted.append(reaction)

    terminal = await native('terminal-parent', parent_route, parent_body)
    assert not terminal.get('pending_counterspell') and not terminal.get('pending_save')
    final = await saved(db_session, session, combat, caster, caster)
    assert all(not actor.get('pending_defense_cast') for actor in final['turn_states'].values())
    damages = {'decline': [12, 12], 'counterspell': [24, 12],
               'two-wardens': [12, 6], 'direct-decline': [12, 12], 'exhausted': [24, 12]}[mode]
    rows = terminal['target_results']
    assert [row['target_id'] for row in rows] == ids
    assert [(row['save']['ability'], row['save']['d20'], row['save']['success'], row['damage']) for row in rows] == [
        ('dex', 4, False, damages[0]), ('dex', 17, True, damages[1])]
    assert terminal['damage'] == sum(damages)
    assert terminal['dice_result']['dice']['base_roll']['rolls'] == SHARED_DICE
    expected_slots = [{**slot, **({'1st': 0} if key in when_eligible else {})}
                      for slot, key in zip(initial_slots, ids, strict=True)]
    assert native_facts(final, ids) == {
        'hp': [100 - damage for damage in damages], 'slots': expected_slots,
        'reaction_used': [key in when_eligible for key in ids],
        'fire_resistance': [key in when_eligible and mode != 'counterspell' for key in ids],
        'caster_slots': {'3rd': int(mode != 'counterspell')},
    }
    effects = terminal['dice_result'].get('enemy_absorptions', [])
    assert [effect['reactor_id'] for effect in effects] == when_eligible
    for effect, original, reduced in zip(effects, (24, 12), damages):
        assert (effect['type'], effect['source'], effect['slot_used'], effect['damage_type']) == (
            'absorb_elements', 'enemy_spell', '1st', 'fire')
        assert effect['counterspelled'] is (mode == 'counterspell') and not effect['cancelled']
        assert (effect['original_damage'], effect['reduced_damage'], effect['damage_prevented']) == (
            original, reduced, original - reduced)
    for index, reaction in enumerate(accepted):
        origin(session, combat, f"reaction:{reaction['pending_reaction_id']}", caster.id,
               reaction_command_payload(ReactionRequest(**reaction)))
        child = await native(f'child-{index}-terminal-replay-1', '/reaction', reaction)
        assert not child.get('pending_save') and not child.get('pending_counterspell')
        assert child['target_results'] == rows
        assert await native(f'child-{index}-terminal-replay-2', '/reaction', reaction) == child
    for retry in (1, 2):
        assert await native(f'terminal-parent-replay-{retry}', parent_route, parent_body) == terminal
    proposal_replay = await native('terminal-proposal-replay', '/spell-roll', proposal)
    if direct:
        assert terminal['spell_result'] == terminal['dice_result']
        assert proposal_replay['pending_spell_id'] == prepared['pending_spell_id']
        assert await native('terminal-proposal-second-replay', '/spell-roll', proposal) == proposal_replay
        assert combat_receipt(session, roll_key).fingerprint == roll_fp
    else:
        assert proposal_replay == prepared
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await saved(db_session, session, combat, caster, caster) == final and rolls == CAST_ROLLS
    capture(f'{mode}-observed-terminal', {
        **native_facts(final, ids), 'damage': terminal['damage'], 'effects': effects,
        'original_dex_rolls': [row['save']['d20'] for row in rows], 'dice': list(rolls),
    })
