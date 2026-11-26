"""Native player Counterspell of automatic NPC Shield for two paid spell parents."""
from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import Character, GameLog, User
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def capture(label, body, *, status=None, request=None):
    if directory := os.environ.get('C188_EVIDENCE_DIR'):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / f'{label}.json').write_text(json.dumps({
            'status': status, 'request': request, 'body': body}, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8', newline='\n')


def assert_public(body):
    if isinstance(body, dict):
        private = {'pending_defense_cast', 'pending_snapshot', 'cast_state', 'instant_counter_windows',
                   'missile_sequence', 'pending_spell_hit', 'pending_enemy_spell_shield', 'enemy_spell_shield_effects'}
        assert not private.intersection(body), sorted(private.intersection(body))
        for child in body.values():
            assert_public(child)
    elif isinstance(body, list):
        for child in body:
            assert_public(child)


async def request(client, label, url, headers, payload=None, *, status=200):
    response = (await client.get(url, headers=headers) if payload is None else
                await client.post(url, headers=headers, json=payload))
    body = response.json()
    capture(label, body, status=response.status_code, request=payload)
    assert response.status_code == status, (label, response.status_code, body)
    if status == 200:
        assert_public(body)
    return body


def enemy_row(enemy_id, name, *, shield):
    return {'id': enemy_id, 'name': name, 'char_class': 'Wizard', 'level': 5, 'hp_current': 100,
        'known_spells': ['Shield'] if shield else [], 'prepared_spells': ['Shield'] if shield else [],
        'spell_slots': {'1st': 1} if shield else {}, 'conditions': [], 'condition_durations': {},
        'equipment': {}, 'class_resources': {},
        'derived': {'hp_max': 100, 'ac': 15, 'speed': 30, 'spell_save_dc': 14}}


async def configure_casters(db, battle, *, missile):
    session, caster, combat, _, origin = battle
    original_id = session.game_state['enemies'][0]['id']
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.cantrips = ['Fire Bolt']
    caster.known_spells = caster.prepared_spells = ['Magic Missile', *([] if missile else ['Counterspell'])]
    caster.spell_slots = {'1st': 3} if missile else {'1st': 3, '3rd': 1}
    enemies = [enemy_row(original_id, 'First Enemy Abjurer', shield=True)]
    positions = {**combat.entity_positions, original_id: {'x': 9, 'y': 5}}
    operator = caster
    if missile:
        other = Character(id=str(uuid4()), session_id=session.id, user_id=session.user_id, is_player=False,
            name='Party Counterspell Wizard', race='Human', char_class='Wizard', level=5, hp_current=100,
            ability_scores=deepcopy(caster.ability_scores), derived=deepcopy(caster.derived),
            known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1},
            conditions=[], condition_durations={}, class_resources={}, equipment={})
        db.add(other)
        set_character_control(session, other, user_id=session.user_id)
        operator = other
        session.game_state = {**session.game_state, 'companion_ids': [other.id]}
        enemies += [enemy_row('plain', 'Plain Target', shield=False), enemy_row('second-shield', 'Second Enemy Abjurer', shield=True)]
        positions.update({other.id: {'x': 7, 'y': 6}, 'plain': {'x': 8, 'y': 6}, 'second-shield': {'x': 10, 'y': 5}})
        combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'name': other.name},
            *[{'character_id': enemy['id'], 'name': enemy['name'], 'is_enemy': True} for enemy in enemies[1:]]]
    targets = [enemy['id'] for enemy in enemies]
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = positions
    origin.update(spell_name='魔法飞弹' if missile else '火焰射线', spell_level=int(missile), target_ids=targets)
    await db.commit()
    return operator, targets


async def saved(db, session, combat, caster, operator):
    for record in (session, combat, caster, operator):
        await db.refresh(record)
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all()
    return deepcopy({'enemies': {row['id']: row for row in session.game_state['enemies']},
        'game_state': session.game_state, 'combat_revision': session.combat_revision,
        'turn_states': combat.turn_states, 'caster_slots': caster.spell_slots, 'operator_slots': operator.spell_slots,
        'logs': sorted(logs)})


def summary(state, targets, rolls):
    return {'hp': [state['enemies'][key]['hp_current'] for key in targets],
        'slots': [state['enemies'][key]['spell_slots'] for key in targets],
        'shield': ['shield_spell' in state['enemies'][key]['conditions'] for key in targets],
        'reaction_used': [bool(state['turn_states'].get(key, {}).get('reaction_used')) for key in targets],
        'caster_slots': state['caster_slots'], 'operator_slots': state['operator_slots'], 'rolls': list(rolls)}


async def own_counter_prompt(client, label, url, headers, operator, target):
    board = await request(client, label, url, headers)
    prompt = board['turn_states'][operator.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == target and prompt['spell_level'] == 1
    assert [option['spell_slot_level'] for option in prompt['options']] == [3]
    return prompt


async def declare(client, label, url, headers, body, rolls):
    prepared = await request(client, f'{label}-spell-roll', url + '/spell-roll', headers, body)
    assert not rolls
    confirm = {'pending_spell_id': prepared['pending_spell_id']}
    waiting = await request(client, f'{label}-original-confirm', url + '/spell-confirm', headers, confirm)
    return confirm, waiting


@pytest.mark.parametrize('mode', ['counter', 'decline'])
async def test_fire_bolt_original_caster_answers_paid_enemy_shield(
        client, db_session, spell_battle, recorded_dice, mode):
    session, caster, combat, headers, body = spell_battle
    operator, targets = await configure_casters(db_session, spell_battle, missile=False)
    target, = targets
    assert operator.id == caster.id
    label = 'fire-' + mode
    url = f'/game/combat/{session.id}'
    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3])
    confirm, waiting = await declare(client, label, url, headers, body, rolls)
    assert waiting.get('pending_counterspell') and waiting['pending_save'], waiting
    before = await saved(db_session, session, combat, caster, operator)
    pause = summary(before, targets, rolls)
    capture(f'{label}-waiting-state', pause)
    assert pause == {'hp': [100], 'slots': [{'1st': 0}], 'shield': [False], 'reaction_used': [True],
        'caster_slots': {'1st': 3, '3rd': 1}, 'operator_slots': {'1st': 3, '3rd': 1}, 'rolls': [(20, 10)]}
    assert before['turn_states'][caster.id]['action_used'] and not before['turn_states'][caster.id]['reaction_used']
    (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert [(frame.caster_id, frame.side, frame.spell_level) for frame in window.stack] == [(target, 'enemy', 1)]
    projected = await own_counter_prompt(client, f'{label}-authorized-board', url, headers, operator, target)
    command = choice(operator, combat, projected, 'decline' if mode == 'decline' else 'counterspell',
                     **({} if mode == 'decline' else {'spell_slot_level': 3}))
    assert await request(client, f'{label}-waiting-parent-replay', url + '/spell-confirm', headers, confirm) == waiting
    await request(client, f'{label}-wrong-caster', url + '/reaction', headers,
                  {**command, 'target_id': str(uuid4())}, status=409)
    if mode == 'counter':
        stranger = User(id=str(uuid4()), username=f'c188-{uuid4().hex[:10]}', password_hash='unused')
        db_session.add(stranger)
        await db_session.commit()
        denied = {'Authorization': f'Bearer {create_token(stranger.id, stranger.username)}'}
        await request(client, f'{label}-unauthorized-choice', url + '/reaction', denied, command, status=403)
    assert await saved(db_session, session, combat, caster, operator) == before

    finished = await request(client, f'{label}-original-child', url + '/reaction', headers, command)
    root = await request(client, f'{label}-terminal-parent', url + '/spell-confirm', headers, confirm)
    blocked = mode == 'decline'
    assert all(not response.get('pending_counterspell') and not response.get('pending_save')
               for response in (root, finished))
    assert root['damage'] == finished['damage'] == (0 if blocked else 6)
    attack = root['dice_result']['attack']
    assert attack['d20'] == 10 and 15 <= attack['attack_total'] < 20
    assert attack['hit'] is (not blocked) and attack['target_ac'] == (20 if blocked else 15)
    assert rolls == ([(20, 10)] if blocked else [(20, 10), (10, 3), (10, 3)])
    terminal = await saved(db_session, session, combat, caster, operator)
    final = summary(terminal, targets, rolls)
    capture(f'{label}-summary', final)
    assert final['hp'] == [100 if blocked else 94] and final['shield'] == [blocked]
    assert final['slots'] == [{'1st': 0}] and final['reaction_used'] == [True]
    assert operator.spell_slots == {'1st': 3, '3rd': int(blocked)}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await request(client, f'{label}-terminal-parent-repeat', url + '/spell-confirm', headers, confirm) == root
    for suffix in ('replay', 'repeat'):
        assert await request(client, f'{label}-terminal-child-{suffix}', url + '/reaction', headers, command) == finished
    assert await saved(db_session, session, combat, caster, operator) == terminal


@pytest.mark.parametrize('mode', ['counter-first', 'decline-both'])
async def test_split_magic_missile_preflights_every_shield_before_one_shared_die(
        client, db_session, spell_battle, recorded_dice, mode):
    session, caster, combat, headers, body = spell_battle
    operator, targets = await configure_casters(db_session, spell_battle, missile=True)
    first, plain, second = targets
    label = 'missile-' + mode
    url = f'/game/combat/{session.id}'
    set_dice, rolls = recorded_dice
    set_dice(d20=[1], damage=[3])
    confirm, declaration = await declare(client, label, url, headers, body, rolls)
    assert declaration['pending_save'] and not rolls
    original_state = await saved(db_session, session, combat, caster, operator)
    initial = summary(original_state, targets, rolls)
    assert initial == {'hp': [100] * 3, 'slots': [{'1st': 1}, {}, {'1st': 1}], 'shield': [False] * 3,
        'reaction_used': [False] * 3, 'caster_slots': {'1st': 2}, 'operator_slots': {'3rd': 1}, 'rolls': []}
    original_prompt = await own_counter_prompt(client, f'{label}-original-declaration-board', url, headers,
                                               operator, caster.id)
    assert original_prompt['spell_name'] in {'Magic Missile', '魔法飞弹'}
    original_decision = choice(operator, combat, original_prompt, 'decline')
    continued = await request(client, f'{label}-original-declaration-declined', url + '/reaction', headers,
                              original_decision)
    assert continued.get('pending_counterspell') and continued['pending_save'], continued
    waiting = await request(client, f'{label}-root-after-original-decline', url + '/spell-confirm', headers, confirm)
    assert waiting.get('pending_counterspell') and waiting['pending_save'], waiting
    before = await saved(db_session, session, combat, caster, operator)
    pause = summary(before, targets, rolls)
    capture(f'{label}-first-waiting-state', pause)
    assert pause == {'hp': [100] * 3, 'slots': [{'1st': 0}, {}, {'1st': 1}], 'shield': [False] * 3,
        'reaction_used': [True, False, False], 'caster_slots': {'1st': 2}, 'operator_slots': {'3rd': 1}, 'rolls': []}
    assert await request(client, f'{label}-first-waiting-parent-replay', url + '/spell-confirm', headers, confirm) == waiting
    projected = await own_counter_prompt(client, f'{label}-first-authorized-board', url, headers, operator, first)
    counter = mode == 'counter-first'
    decision = choice(operator, combat, projected, 'counterspell' if counter else 'decline',
                      **({'spell_slot_level': 3} if counter else {}))
    one = await request(client, f'{label}-first-child', url + '/reaction', headers, decision)
    if counter:
        done = one
        commands = [decision]
    else:
        assert one['pending_counterspell'] and not rolls
        second_wait = await saved(db_session, session, combat, caster, operator)
        second_pause = summary(second_wait, targets, rolls)
        capture(f'{label}-second-waiting-state', second_pause)
        assert second_pause == {'hp': [100] * 3, 'slots': [{'1st': 0}, {}, {'1st': 0}],
            'shield': [True, False, False], 'reaction_used': [True, False, True],
            'caster_slots': {'1st': 2}, 'operator_slots': {'3rd': 1}, 'rolls': []}
        middle = await request(client, f'{label}-second-waiting-parent-replay', url + '/spell-confirm', headers, confirm)
        assert middle['pending_counterspell'] and not rolls
        new = await own_counter_prompt(client, f'{label}-second-authorized-board', url, headers, operator, second)
        assert new['pending_reaction_id'] != projected['pending_reaction_id']
        second_decision = choice(operator, combat, new, 'decline')
        done = await request(client, f'{label}-second-child', url + '/reaction', headers, second_decision)
        commands = [decision, second_decision]

    root = await request(client, f'{label}-terminal-parent', url + '/spell-confirm', headers, confirm)
    assert all(not response.get('pending_counterspell') and not response.get('pending_save')
               for response in (root, done))
    expected = [4 if counter else 0, 4, 0]
    assert root['damage'] == done['damage'] == sum(expected)
    assert root['dice_result']['attack'] is None
    assert root['dice_detail']['base_roll']['rolls'] == [3]
    assert root['dice_detail']['base_roll']['notation'] == '1d4+1'
    assert [m['damage'] for m in root['dice_detail']['missiles']] == expected
    assert [m['damage'] for m in done['dice_detail']['missiles']] == expected
    assert rolls == [(4, 3)]
    terminal = await saved(db_session, session, combat, caster, operator)
    final = summary(terminal, targets, rolls)
    capture(f'{label}-summary', final)
    assert final['hp'] == [100 - value for value in expected]
    assert final['shield'] == [not counter, False, True]
    assert final['slots'] == [{'1st': 0}, {}, {'1st': 0}]
    assert final['reaction_used'] == [True, False, True]
    assert final['caster_slots'] == {'1st': 2} and final['operator_slots'] == {'3rd': int(not counter)}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await request(client, f'{label}-terminal-parent-repeat', url + '/spell-confirm', headers, confirm) == root
    for index, command in enumerate([*commands, original_decision], 1):
        result = await request(client, f'{label}-terminal-child-{index}-replay', url + '/reaction', headers, command)
        assert result['damage'] == sum(expected) and not result.get('pending_counterspell')
        assert result['dice_detail']['missiles'] == root['dice_detail']['missiles']
        assert await request(client, f'{label}-terminal-child-{index}-repeat', url + '/reaction', headers, command) == result
    assert await saved(db_session, session, combat, caster, operator) == terminal and rolls == [(4, 3)]
