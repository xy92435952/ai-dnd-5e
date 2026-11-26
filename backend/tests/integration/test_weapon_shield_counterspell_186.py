"""Native weapon hit confirmation through an interruptible paid Shield."""
from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog
from services.character_control_service import set_character_control
from services.combat_active_hit_service import FRAME as ACTIVE_FRAME
from services.combat_movement_precision_service import FRAME as READY_FRAME
from services.gameplay_domain import read_gameplay_state
from services.magic_initiate_spell_service import MAGIC_INITIATE_RESOURCE_KEY as USES
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_ready_hit_maneuvers import maneuver_choice, stage
from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_shield_feat_weapon_parents_185 import give_feat
from tests.integration.test_spell_hit_shield import choice


pytestmark = pytest.mark.integration


@pytest.fixture
def recorded_dice(combat_server_dice, monkeypatch):
    from services import dnd_dice

    rolls = []

    def set_queue(**values):
        combat_server_dice(**values)
        roll_die = dnd_dice.random.randint

        def remember(low, high):
            value = roll_die(low, high)
            rolls.append((high, value))
            return value

        monkeypatch.setattr(dnd_dice.random, 'randint', remember)

    return set_queue, rolls


def capture(label, body, *, status=None, request=None):
    if directory := os.environ.get('C186_EVIDENCE_DIR'):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / f'{label}.json').write_text(json.dumps({'status': status, 'request': request, 'body': body},
            ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')


def assert_public(body):
    if isinstance(body, dict):
        private = {ACTIVE_FRAME, READY_FRAME, 'pending_snapshot', 'pending_defense_cast',
            'instant_counter_windows', 'cast_state', 'parent_context'}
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


async def state(db, session, combat, *characters):
    for row in (session, combat, *characters):
        await db.refresh(row)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all())
    return deepcopy({'session': session.game_state, 'combat_revision': session.combat_revision,
        'positions': combat.entity_positions, 'turn_states': combat.turn_states, 'logs': sorted(logs),
        'characters': {actor.id: (actor.hp_current, actor.spell_slots, actor.class_resources,
            actor.conditions, actor.condition_durations) for actor in characters}})


async def only_enemy_counter(db, session, combat, *, point):
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(char_class='Wizard', level=7, known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={'3rd': 1}, equipment={}, class_resources={})
    session.game_state = {**session.game_state, 'enemies': [enemy, *session.game_state['enemies'][1:]]}
    combat.entity_positions = {**combat.entity_positions, enemy['id']: point}
    await db.commit()
    return enemy['id']


async def ordered_counters(db, session, combat, ward):
    peer = await arm_counters(db, session, combat, ward)
    set_character_control(session, peer, user_id=session.user_id)
    combat.turn_order = [*combat.turn_order[:-2], *reversed(combat.turn_order[-2:])]
    await db.commit()
    return peer


def resource_choice(ward, combat, prompt, mode, *, ready=False):
    selected = (ready_choice if ready else choice)(ward, combat, prompt, 'shield')
    if mode == 'feat':
        selected['shield_source'] = 'magic_initiate'
    else:
        selected['spell_slot_level'] = 1
    return selected


async def live_counter(client, label, url, headers, peer, combat, *, reply='counterspell'):
    board = await request(client, label, url, headers)
    prompt = board['turn_states'][peer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['spell_level'] == 3
    return counter_choice(peer, combat, prompt, reply, **({'spell_slot_level': 4} if reply == 'counterspell' else {}))


def counter_stack(session):
    (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    return [(frame.side, frame.spell_level) for frame in window.stack]


def shared_ready_movement(response, source):
    result = deepcopy(response)
    ready = result['combat']['turn_states'][source.id]['ready_action_resolved']
    for field in ('trigger', 'trigger_match', 'condition_text'):
        ready.pop(field, None)
    return result


@pytest.mark.parametrize('mode', ['slot-countered', 'feat-saved', 'wall', 'miss'])
async def test_active_weapon_waits_for_real_counterspell_and_resumes_original_roll(
        client, db_session, hit_battle, recorded_dice, mode):
    session, _, combat, headers, ward, source, origin = hit_battle
    set_dice, rolls = recorded_dice
    if mode in {'feat-saved', 'wall'}:
        give_feat(ward)
    peer = None
    if mode == 'feat-saved':
        await db_session.commit()
        peer = await ordered_counters(db_session, session, combat, ward)
        enemy_id = 'move-counter'
    else:
        point = {'x': 6, 'y': 2 if mode == 'wall' else 4}
        if mode == 'wall':
            combat.grid_data = {**(combat.grid_data or {}), '6_3': 'wall'}
        enemy_id = await only_enemy_counter(db_session, session, combat, point=point)
    set_dice(d20=[1 if mode == 'miss' else 10], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await request(client, f'{mode}-origin', url + '/attack-roll', headers, origin)
    if mode == 'miss':
        assert not first['hit'] and not first['pending_defense'] and not first['reaction_prompt']
        assert rolls == [(20, 1)]
        await db_session.refresh(session)
        assert not read_gameplay_state(session).adjudication.instant_counter_windows
        assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 1
        return

    prompt = first['reaction_prompt']
    assert first['hit'] and first['pending_defense'] and prompt['resolution_stage'] == 'before_hit_confirmation'
    assert rolls == [(20, 10)]
    origin_state = await state(db_session, session, combat, ward, source)
    assert origin_state['characters'][ward.id][0] == 30
    assert 'eldritch_strike_targets' not in origin_state['characters'][source.id][4]
    assert origin_state['turn_states'][source.id]['attacks_made'] == 1
    assert not origin_state['turn_states'][ward.id]['reaction_used']
    await request(client, f'{mode}-forged-trigger', url + '/reaction', headers,
                  {**choice(ward, combat, prompt), 'pending_reaction_id': str(uuid4())}, status=409)
    assert await state(db_session, session, combat, ward, source) == origin_state
    damage = {'pending_attack_id': first['pending_attack_id']}
    await request(client, f'{mode}-premature-damage', url + '/damage-roll', headers, damage, status=409)
    assert await request(client, f'{mode}-waiting-origin-replay', url + '/attack-roll', headers, origin) == first
    shield = resource_choice(ward, combat, prompt, 'feat' if mode in {'feat-saved', 'wall'} else 'slot')
    selected = await request(client, f'{mode}-shield', url + '/reaction', headers, shield)

    if peer is not None:
        assert selected['pending_counterspell'] and selected['pending_save'], selected
        paid = await state(db_session, session, combat, ward, source, peer)
        await db_session.refresh(session)
        assert counter_stack(session) == [('party', 1), ('enemy', 3)]
        assert paid['characters'][ward.id][:2] == (30, {'1st': 3})
        assert paid['characters'][ward.id][2][USES] == 0 and 'shield_spell' not in paid['characters'][ward.id][3]
        assert 'eldritch_strike_targets' not in paid['characters'][source.id][4]
        assert paid['turn_states'][ward.id]['reaction_used'] and paid['turn_states'][source.id]['attacks_made'] == 1
        parent_wait = await request(client, f'{mode}-waiting-parent-after-payment', url + '/attack-roll', headers, origin)
        assert parent_wait['pending_defense'] and parent_wait['d20'] == first['d20']
        assert await request(client, f'{mode}-waiting-shield-replay', url + '/reaction', headers, shield) == selected
        assert rolls == [(20, 10)]
        counter = await live_counter(client, f'{mode}-counter-prompt', url, headers, peer, combat)
        await request(client, f'{mode}-wrong-counter-target', url + '/reaction', headers,
                      {**counter, 'target_id': str(uuid4())}, status=409)
        assert await state(db_session, session, combat, ward, source, peer) == paid
        selected = await request(client, f'{mode}-counter-reply', url + '/reaction', headers, counter)
        assert not selected.get('pending_counterspell') and selected['reaction_effect']['hit_blocked']
        await db_session.refresh(peer)
        assert peer.spell_slots == {'4th': 0}
    else:
        counter = None

    effect = selected['reaction_effect']
    blocked = mode != 'slot-countered'
    assert effect.get('counterspelled', False) == (not blocked), effect
    assert effect['hit_blocked'] == blocked
    assert selected['dice_result']['attack']['d20'] == 10
    root = await request(client, f'{mode}-terminal-origin', url + '/attack-roll', headers, origin)
    assert root['d20'] == 10 and root['hit'] is (not blocked) and not root['pending_defense']
    assert root['attack_total'] == first['attack_total'] and rolls == [(20, 10)]
    await db_session.refresh(ward)
    await db_session.refresh(source)
    await db_session.refresh(session)
    assert ward.hp_current == 30 and ('shield_spell' in ward.conditions) is blocked
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert next(item for item in session.game_state['enemies'] if item['id'] == enemy_id)['spell_slots']['3rd'] == (
        1 if mode in {'feat-saved', 'wall'} else 0)
    assert ward.spell_slots == {'1st': 2 if mode == 'slot-countered' else 3}
    if mode in {'feat-saved', 'wall'}:
        assert ward.class_resources[USES] == 0
    assert ('eldritch_strike_targets' in source.condition_durations) is (not blocked)
    terminal = await state(db_session, session, combat, ward, source)
    assert terminal['turn_states'][source.id]['attacks_made'] == 1
    assert terminal['turn_states'][ward.id]['reaction_used']
    for label, suffix, command in [('original', '/attack-roll', origin), ('shield', '/reaction', shield),
            *([('counter', '/reaction', counter)] if counter else [])]:
        replay = await request(client, f'{mode}-replay-{label}', url + suffix, headers, command)
        assert await request(client, f'{mode}-repeat-{label}', url + suffix, headers, command) == replay
    assert await state(db_session, session, combat, ward, source) == terminal
    if blocked:
        await request(client, f'{mode}-blocked-damage', url + '/damage-roll', headers, damage, status=404)
        assert rolls == [(20, 10)]
    else:
        landed = await request(client, f'{mode}-actual-damage', url + '/damage-roll', headers, damage)
        await db_session.refresh(ward)
        assert ward.hp_current == 30 - landed['total_damage'] and landed['total_damage'] > 0
        assert rolls == [(20, 10), (8, 3)]
        assert await request(client, f'{mode}-same-damage', url + '/damage-roll', headers, damage) == landed
    capture(f'{mode}-summary', {'hp': ward.hp_current, 'rolls': rolls, 'slots': ward.spell_slots,
        'feat_use': ward.class_resources.get(USES), 'counterspelled': effect.get('counterspelled', False)})


@pytest.mark.parametrize('accept_counter', [False, True], ids=['feat-countered', 'slot-saved'])
async def test_ready_weapon_restores_exact_move_and_maneuver_after_shield_counterspell(
        client, db_session, incoming_battle, recorded_dice, accept_counter):
    session, hero, combat, headers, _ = incoming_battle
    set_dice, rolls = recorded_dice
    label = 'ready-slot-saved' if accept_counter else 'ready-feat-countered'
    if not accept_counter:
        give_feat(hero)
        await db_session.commit()
    resources = {} if accept_counter else {USES: 1}
    battle = await stage(client, db_session, incoming_battle, set_dice, 'trip', roll=14,
                         shield=accept_counter, resources=resources)
    _, hero, source, combat, headers, url, move, release, prompt = battle
    assert prompt['resolution_stage'] == 'before_hit_confirmation'
    assert prompt.get('trigger') != 'spell_cast'
    original_rolls = list(rolls)
    assert [value for sides, value in original_rolls if sides == 20] == [14]
    waiting_move = await request(client, f'{label}-original-waiting-move', url + '/move', headers, move)
    assert waiting_move['pending_movement'] and waiting_move['movement_used'] == 1
    peer = await ordered_counters(db_session, session, combat, hero)
    before = await state(db_session, session, combat, hero, source, peer)
    assert before['characters'][hero.id][0] == 50 and before['characters'][source.id][2]['superiority_dice_remaining'] == 3
    assert before['turn_states'][source.id]['reaction_used']
    assert before['positions'][hero.id] == {'x': 6, 'y': 5}
    assert before['turn_states'][hero.id]['movement_used'] == 1
    shield = resource_choice(hero, combat, prompt, 'slot' if accept_counter else 'feat', ready=True)
    paid = await request(client, f'{label}-shield', url + '/reaction', headers, shield)
    assert paid['pending_counterspell'] and paid['pending_movement'], paid
    assert rolls == original_rolls
    after_payment = await state(db_session, session, combat, hero, source, peer)
    assert counter_stack(session) == [('party', 1), ('enemy', 3)]
    assert after_payment['characters'][hero.id][0] == 50 and after_payment['characters'][source.id][2]['superiority_dice_remaining'] == 3
    assert after_payment['turn_states'][hero.id]['reaction_used'] and after_payment['turn_states'][source.id]['reaction_used']
    assert after_payment['positions'][hero.id] == {'x': 6, 'y': 5}
    if accept_counter:
        assert hero.spell_slots == {'1st': 0}
    else:
        assert hero.spell_slots == {} and hero.class_resources[USES] == 0
    stale_attack = {**release, 'target_id': str(uuid4())}
    await request(client, f'{label}-stale-release', url + '/reaction', headers, stale_attack, status=409)
    assert await state(db_session, session, combat, hero, source, peer) == after_payment
    counter = await live_counter(client, f'{label}-counter-prompt', url, headers, peer, combat,
                                 reply='counterspell' if accept_counter else 'decline')
    finished = await request(client, f'{label}-counter-reply', url + '/reaction', headers, counter)
    assert finished['reaction_effect']['counterspelled'] is (not accept_counter)
    assert rolls == original_rolls
    if accept_counter:
        assert not finished['pending_movement']
        assert finished['reaction_effect']['hit_blocked']
        maneuver = None
    else:
        assert finished['pending_movement'] and not finished['reaction_effect']['hit_blocked']
        trip = finished['reaction_prompt']
        assert trip['maneuver_stage'] == 'hit' and trip['reactor_character_id'] == source.id
        assert trip['attack_result']['d20'] == 14 and trip['attack_result']['hit']
        assert not finished.get('pending_counterspell')
        await db_session.refresh(hero)
        await db_session.refresh(source)
        assert hero.hp_current == 50 and source.class_resources['superiority_dice_remaining'] == 3
        maneuver = maneuver_choice(source, combat, trip)
        set_dice(d20=[1], damage=[5])
        finished = await request(client, f'{label}-original-trip', url + '/reaction', headers, maneuver)
        assert not finished['pending_movement']
    movement = finished['movement_result']
    (ready,) = movement['ready_action_results']
    assert ready['attack_result']['d20'] == 14 and ready['attack_result']['hit'] is (not accept_counter)
    expected = 0 if accept_counter else 11
    assert ready['damage'] == expected
    terminal = await state(db_session, session, combat, hero, source, peer)
    assert hero.hp_current == 50 - expected
    assert ('prone' in hero.conditions) is (not accept_counter)
    assert ('shield_spell' in hero.conditions) is accept_counter
    assert source.class_resources['superiority_dice_remaining'] == (3 if accept_counter else 2)
    assert peer.spell_slots == {'4th': int(not accept_counter)}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert terminal['turn_states'][hero.id]['movement_used'] == 1
    assert terminal['positions'][hero.id] == {'x': 6, 'y': 5}
    assert sum(sides == 20 and value == 14 for sides, value in rolls) == 1
    terminal_rolls = list(rolls)
    for name, path, command in [('move', '/move', move), ('release', '/reaction', release),
            ('shield', '/reaction', shield), ('counter', '/reaction', counter),
            *([('maneuver', '/reaction', maneuver)] if maneuver else [])]:
        restored = await request(client, f'{label}-replayed-{name}', url + path, headers, command)
        assert not restored.get('pending_movement')
        embedded = restored if path == '/move' else restored['movement_result']
        assert shared_ready_movement(embedded, source) == shared_ready_movement(movement, source)
        assert await request(client, f'{label}-repeated-{name}', url + path, headers, command) == restored
    assert await state(db_session, session, combat, hero, source, peer) == terminal and rolls == terminal_rolls
    capture(f'{label}-summary', {'hp': hero.hp_current, 'rolls': rolls, 'slots': hero.spell_slots,
        'feat_use': hero.class_resources.get(USES), 'prone': 'prone' in hero.conditions,
        'superiority': source.class_resources['superiority_dice_remaining'], 'position': terminal['positions'][hero.id]})
