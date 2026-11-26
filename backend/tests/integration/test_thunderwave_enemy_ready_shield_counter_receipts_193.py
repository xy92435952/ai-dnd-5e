"""Native Thunderwave keeps its paid shared dice and Ready defense receipts."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from api.combat.schemas import ReactionRequest, SpellConfirmRequest, SpellRollRequest
from models import GameLog, User
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
DICE = [(20, 20), (20, 1), (8, 5), (8, 7), (20, 10), (8, 3)]
FIRST = {'x': 4, 'y': 5}
LAST = {'x': 5, 'y': 5}


async def cast_wave(client, db_session, push_battle, combat_turn_intent, recorded_dice, label, controller,
                    cast_mode, can_counter):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    enemy_id = 'target'
    source = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(name='Shield wizard', char_class='Wizard', level=5, size='Medium',
                  equipment={}, class_resources={}, conditions=[], condition_durations={},
                  ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
                  known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    caster.known_spells = caster.prepared_spells = ['Thunderwave', *(['Counterspell'] if can_counter else [])]
    caster.spell_slots = {'1st': 3, **({'3rd': 1} if can_counter else {})}
    sentinel.class_resources = {'indomitable_remaining': 0}
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6},
                               enemy_id: {'x': 3, 'y': 5}, source.id: {'x': 5, 'y': 4}}
    combat.turn_order = [*combat.turn_order, {'character_id': source.id, 'name': source.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    declaration = await combat_turn_intent(session.id, {'entity_id': source.id, 'action_type': 'attack',
        'target_id': enemy_id, 'trigger': 'target_moves', 'trigger_match': 'enters_reach'})
    armed = await request(client, f'{label}-real-ready', url + '/ready-action', headers, declaration)
    assert armed['turn_state']['action_used'] and not armed['turn_state']['reaction_used']
    ended = await request(client, f'{label}-end-ready-turn', url + '/end-turn', headers,
                          await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    if controller == 'ai':
        control = await request(client, f'{label}-real-handoff', f'/game/sessions/{session.id}/characters/{source.id}/controller',
                                headers, {'kind': 'ai', 'policy': 'assist'})
        assert control['character_id'] == source.id and control['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    assert combat.turn_states[source.id]['ready_action']['trigger_match'] == 'enters_reach'

    rng, rolls = recorded_dice
    rng(d20=[20, 1, 10], damage=[5, 7, 3])
    command = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()),
               'area_face_offset_ft': 5}
    if cast_mode == 'split':
        prepared = await request(client, f'{label}-native-spell-roll', url + '/spell-roll', headers, command)
        route, payload = '/spell-confirm', {'pending_spell_id': prepared['pending_spell_id']}
    else:
        route, payload = '/spell', command
    root = await request(client, f'{label}-original-wave', url + route, headers, payload)
    assert [r['target_id'] for r in root['target_results']] == [sentinel.id, enemy_id]
    rows = {r['target_id']: r for r in root['target_results']}
    assert rows[sentinel.id]['save']['ability'] == rows[enemy_id]['save']['ability'] == 'con'
    assert rows[sentinel.id]['save']['d20'] == 20 and rows[sentinel.id]['save']['success']
    assert rows[enemy_id]['save']['d20'] == 1 and not rows[enemy_id]['save']['success']
    assert rows[sentinel.id]['damage'] == 6 and rows[enemy_id]['damage'] == 12
    for item in (session, combat, caster, sentinel):
        await db_session.refresh(item)
    assert sentinel.hp_current == 94 and combat.entity_positions[sentinel.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions[source.id] == {'x': 5, 'y': 4}
    assert caster.spell_slots == {'1st': 2, **({'3rd': 1} if can_counter else {})}
    stage, release_body = root, None
    if controller == 'human':
        assert root['pending_movement']
        board = await request(client, f'{label}-owned-ready-board', url, headers)
        prompt = board['turn_states'][source.id]['pending_ready_trigger']
        assert prompt['trigger'] == 'readied_attack'
        assert prompt['target_id'] == enemy_id and prompt['reactor_character_id'] == source.id
        assert rows[enemy_id]['forced_movement']['distance_ft'] == 5
        assert combat.entity_positions[enemy_id] == {'x': 4, 'y': 5}
        assert session.game_state['enemies'][0]['hp_current'] == 88
        assert await request(client, f'{label}-exact-wave-before-weapon-release', url + route, headers, payload) == root
        release_body = ready_choice(source, combat, prompt)
        stage = await request(client, f'{label}-original-ready-release', url + '/reaction', headers, release_body)

    confirm = payload if cast_mode == 'split' else {'pending_spell_id': root['pending_spell_id']}
    return source, command, confirm, route, payload, root, release_body, stage, rolls


async def saved(db, fixture):
    session, caster, combat, _, _, sentinel = fixture
    for item in (session, caster, combat, sentinel):
        await db.refresh(item)
    logs = (await db.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars().all()
    return {'game': deepcopy(session.game_state), 'positions': deepcopy(combat.entity_positions),
            'turns': deepcopy(combat.turn_states), 'caster_slots': deepcopy(caster.spell_slots), 'sentinel_hp': sentinel.hp_current,
            'logs': sorted((row.id, row.content, row.log_type) for row in logs)}


def mechanics(snapshot, fixture, source, rolls):
    _, caster, _, _, _, sentinel = fixture
    npc = snapshot['game']['enemies'][0]
    turns = snapshot['turns']
    return {'npc_hp': npc['hp_current'], 'npc_slots': npc['spell_slots'], 'shield': 'shield_spell' in npc.get('conditions', []),
            'npc_position': snapshot['positions']['target'], 'sentinel_position': snapshot['positions'][sentinel.id],
            'sentinel_hp': snapshot['sentinel_hp'], 'caster_slots': snapshot['caster_slots'],
            'caster_action_spent': turns[caster.id]['action_used'], 'caster_reaction_spent': turns[caster.id]['reaction_used'],
            'npc_reaction_spent': turns.get('target', {}).get('reaction_used', False),
            'ready_reaction_spent': turns[source.id]['reaction_used'], 'dice': rolls.copy()}


def wave_facts(response, sentinel):
    rows = response['target_results']
    assert [row['target_id'] for row in rows] == [sentinel.id, 'target']
    assert [(r['save']['ability'], r['save']['d20'], r['save']['success'], r['damage']) for r in rows] == [
        ('con', 20, True, 6), ('con', 1, False, 12)]
    assert 'forced_movement' not in rows[0]
    return rows[1]


@pytest.mark.parametrize('controller,cast_mode,decision', [
    ('human', 'direct', 'counterspell'), ('human', 'direct', 'decline'),
    ('ai', 'split', 'counterspell'), ('ai', 'split', 'automatic'),
])
async def test_thunderwave_keeps_original_shared_damage_and_enemy_ready_shield_receipts(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, monkeypatch, controller, cast_mode, decision):
    session, caster, combat, headers, _, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    label = f'{controller}-{decision}'
    if directory := os.environ.get('C193_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    can_counter = decision != 'automatic'
    source, command, confirm, route, payload, root, release_body, stage, rolls = await cast_wave(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, label, controller, cast_mode, can_counter)
    assert rolls == DICE
    prepare_body = SpellRollRequest(**command).model_dump(
        exclude={'d20_value', 'second_d20_value', 'ray_targeting', 'spell_damage_type'})
    confirm_body = SpellConfirmRequest(**confirm).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'})
    origins = [
        (f"spell-roll:{command['request_id']}", caster.id, prepare_body),
        (f"spell-confirm:{confirm['pending_spell_id']}", caster.id, confirm_body),
    ]
    if release_body:
        origins.append((f"reaction:{release_body['pending_reaction_id']}", source.id,
                        reaction_command_payload(ReactionRequest(**release_body))))
    fingerprints = {key: combat_command_fingerprint(body) for key, _, body in origins}
    paid, child = None, None
    if can_counter:
        assert stage.get('pending_counterspell') and stage['pending_movement'] and stage['pending_defense']
        persisted = await saved(db_session, push_battle)
        before = mechanics(persisted, push_battle, source, rolls)
        capture(f'{label}-waiting-state', before)
        assert before == {'npc_hp': 88, 'npc_slots': {'1st': 0}, 'shield': False, 'npc_position': FIRST,
            'sentinel_position': {'x': 3, 'y': 6}, 'sentinel_hp': 94, 'caster_slots': {'1st': 2, '3rd': 1},
            'caster_action_spent': True, 'caster_reaction_spent': False,
            'npc_reaction_spent': True, 'ready_reaction_spent': True, 'dice': DICE}
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'target' and window.cast_state['movement_owner_id'] == 'target'
        assert window.cast_state['parent_id'] == source.id
        bound = {p['key']: (p['actor_id'], combat_command_fingerprint(p['payload']))
                 for p in window.cast_state['movement_receipts']}
        for key, actor, _ in origins:
            original = combat_receipt(session, key)
            assert original.combat_id == combat.id and original.actor_character_id == actor
            assert original.fingerprint == fingerprints[key]
            assert bound[key] == (actor, fingerprints[key])
        capture(f'{label}-bound-fingerprints', fingerprints)
        waiting = await request(client, f'{label}-paid-original-wave', url + route, headers, payload)
        target = wave_facts(waiting, sentinel)
        assert waiting['pending_counterspell'] and waiting['pending_movement']
        assert target['hp_current'] == 88 and target['position'] == FIRST
        assert target['forced_movement']['distance_ft'] == 5
        assert await request(client, f'{label}-exact-paid-original-wave', url + route, headers, payload) == waiting
        if release_body:
            assert await request(client, f'{label}-exact-paid-ready', url + '/reaction', headers, release_body) == stage
        board = await request(client, f'{label}-reload-shield', url, headers)
        owned = board['turn_states'][caster.id]['pending_spell_reaction']
        assert owned['trigger'] == 'spell_cast' and owned['caster_id'] == 'target' and owned['spell_level'] == 1
        assert board['entities']['target']['hp_current'] == 88
        for private in ('parent_frame', 'movement_receipts', 'instant_counter_windows'):
            assert private not in str(board) and private not in str(waiting)
        paid = counter_choice(caster, combat, owned, decision,
                              **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
        for field in ('target_id', 'pending_reaction_id'):
            await request(client, f'{label}-forged-{field}', url + '/reaction', headers,
                          {**paid, field: str(uuid4())}, status=409)
        if label == 'human-counterspell':
            outsider = User(id=str(uuid4()), username=f'c193-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(outsider)
            await db_session.commit()
            auth = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
            await request(client, f'{label}-outsider-counter', url + '/reaction', auth, paid, status=403)
            await request(client, f'{label}-outsider-wave', url + route, auth, payload, status=403)
        assert await saved(db_session, push_battle) == persisted and rolls == DICE

        if decision == 'counterspell':
            for number, (key, _, _) in enumerate(origins):
                domain = read_gameplay_state(session)
                domain.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, domain)
                await db_session.commit()
                damaged = await saved(db_session, push_battle)
                await request(client, f'{label}-stale-saved-receipt-{number}', url + '/reaction', headers, paid, status=409)
                assert await saved(db_session, push_battle) == damaged and rolls == DICE
                domain = read_gameplay_state(session)
                domain.adjudication.combat_commands[key].fingerprint = fingerprints[key]
                write_gameplay_state(session, domain)
                await db_session.commit()
        child = await request(client, f'{label}-actual-counter-child', url + '/reaction', headers, paid)
        assert child['reaction_effect']['counterspelled'] is (decision == 'counterspell')
        assert not child['pending_movement'] and not child['pending_counterspell']
    else:
        assert not stage['pending_movement'] and not stage.get('pending_counterspell')

    terminal = await request(client, f'{label}-terminal-wave', url + route, headers, payload)
    assert not terminal['pending_movement'] and not terminal.get('pending_counterspell')
    target = wave_facts(terminal, sentinel)
    hit = decision == 'counterspell'
    assert target['hp_current'] == (83 if hit else 88) and target['position'] == LAST
    push = target['forced_movement']
    assert push['distance_ft'] == 10 and push['path'] == [FIRST, LAST]
    (ready,) = push['ready_action_results']
    roll = ready['attack_result']
    assert ready['actor_id'] == source.id and ready['target_id'] == 'target' and ready['turn_state']['reaction_used']
    assert roll['d20'] == 10 and roll['attack_total'] == 17 and roll['hit'] is hit
    assert roll['target_ac'] == (15 if hit else 20) and ready['damage'] == (5 if hit else 0)
    effect = ready['reaction_effect']
    assert effect['caster_id'] == 'target' and effect['slot_used'] == '1st' and effect['slot_level'] == 1
    assert effect['counterspelled'] is hit and effect['hit_blocked'] is not hit
    if hit:
        assert ready['damage_roll']['rolls'] == [3]
        (fee,) = [event for event in effect['counterspell_events'] if event['kind'] == 'paid']
        assert fee['caster_id'] == caster.id and fee['slot_level'] == 3
    if child:
        assert wave_facts(child, sentinel)['forced_movement'] == push

    frozen = await saved(db_session, push_battle)
    facts = mechanics(frozen, push_battle, source, rolls)
    capture(f'{label}-terminal-state', facts)
    assert facts == {'npc_hp': 83 if hit else 88, 'npc_slots': {'1st': 0}, 'shield': not hit, 'npc_position': LAST,
        'sentinel_position': {'x': 3, 'y': 6}, 'sentinel_hp': 94,
        'caster_slots': {'1st': 2, **({'3rd': int(not hit)} if can_counter else {})},
        'caster_action_spent': True, 'caster_reaction_spent': hit,
        'npc_reaction_spent': True, 'ready_reaction_spent': True, 'dice': DICE}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    for key, actor, _ in origins:
        record = combat_receipt(session, key)
        assert record.actor_character_id == actor and record.fingerprint == fingerprints[key]
        assert not record.response.get('pending_movement')

    replayed = [('wave', route, payload, terminal)]
    if release_body:
        release_terminal = await request(client, f'{label}-terminal-ready-release', url + '/reaction', headers, release_body)
        assert not release_terminal['pending_movement'] and wave_facts(release_terminal, sentinel)['forced_movement'] == push
        replayed.append(('ready', '/reaction', release_body, release_terminal))
    if paid:
        replayed.append(('counter', '/reaction', paid, child))
    for title, path, body, expected in replayed:
        for index in range(2):
            assert await request(client, f'{label}-exact-terminal-{title}-{index}', url + path, headers, body) == expected
    preparation_receipt = await request(client, f'{label}-terminal-spell-roll', url + '/spell-roll', headers, command)
    assert preparation_receipt['pending_spell_id'] == confirm['pending_spell_id']
    assert await request(client, f'{label}-terminal-spell-roll-repeat', url + '/spell-roll', headers, command) == preparation_receipt
    assert await saved(db_session, push_battle) == frozen and rolls == DICE
