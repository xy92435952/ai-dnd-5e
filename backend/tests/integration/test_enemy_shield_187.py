"""Native automatic enemy Shield and its original active weapon receipt."""
from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, User
from services.character_control_service import set_character_control
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, incoming_battle, protection_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def capture(label, body, *, status=None, request=None):
    if directory := os.environ.get('C187_EVIDENCE_DIR'):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / f'{label}.json').write_text(json.dumps({'status': status, 'request': request, 'body': body},
            ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')


def assert_public(body):
    if isinstance(body, dict):
        private = {'pending_enemy_shield', 'pending_enemy_weapon_hit', 'pending_active_hit',
                   'pending_defense_cast', 'pending_snapshot', 'cast_state', 'instant_counter_windows'}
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


async def configure_enemy(db, battle, mode):
    session, _, combat, _, _, _, origin = battle
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': 0 if mode == 'no-slot' else 1}, equipment={}, class_resources={})
    wizard['derived'] = {**wizard['derived'], 'ac': 15}
    identity = wizard['id']
    if mode == 'used':
        combat.turn_states = {**combat.turn_states, identity: {'reaction_used': True}}
    if mode == 'no-preparation':
        wizard['prepared_spells'] = []
    if mode == 'no-verbal':
        wizard['conditions'] = ['silenced']
    if mode == 'no-somatic':
        wizard['equipment'] = {'weapons': [{'name': 'Dagger', 'equipped': True}],
                               'shield': {'name': 'Shield', 'equipped': True}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, identity: {'x': 8, 'y': 5}}
    origin['target_id'] = identity
    await db.commit()
    return identity


async def snapshot(db, session, combat, *characters):
    for row in (session, combat, *characters):
        await db.refresh(row)
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all()
    return deepcopy({'state': session.game_state, 'turn': combat.current_turn_index,
        'turn_states': combat.turn_states, 'positions': combat.entity_positions,
        'actors': {c.id: (c.spell_slots, c.class_resources, c.condition_durations) for c in characters},
        'logs': sorted(logs), 'combat_revision': session.combat_revision})


def enemy(state, identity):
    return next(item for item in state['state']['enemies'] if item['id'] == identity)


def no_pending_attack(state, attacker):
    return not state['turn_states'][attacker.id].get('pending_attack')


@pytest.mark.parametrize('mode,roll', [
    ('block', 10), ('no-slot', 10), ('used', 10), ('no-preparation', 10),
    ('no-verbal', 10), ('no-somatic', 10), ('critical', 20), ('still-hit', 19), ('miss', 1),
], ids=['block', 'no-slot', 'used', 'no-preparation', 'no-verbal', 'no-somatic', 'critical', 'still-hit', 'miss'])
async def test_enemy_shield_only_spends_to_change_a_real_hit(
        client, db_session, hit_battle, recorded_dice, combat_turn_intent, mode, roll):
    session, _, combat, headers, _, attacker, origin = hit_battle
    identity = await configure_enemy(db_session, hit_battle, mode)
    set_dice, rolls = recorded_dice
    set_dice(d20=[roll], damage=[3])
    url = f'/game/combat/{session.id}'
    result = await request(client, f'{mode}-original-attack', url + '/attack-roll', headers, origin)
    assert result['d20'] == roll and rolls == [(20, roll)]
    assert not result['pending_defense'] and not result.get('pending_counterspell')
    assert not result.get('reaction_prompt')
    if mode == 'block':
        assert 15 <= result['attack_total'] < 20 and not result['hit']
        assert result['target_ac'] == 20
    else:
        assert result['hit'] == (mode != 'miss') and result['is_crit'] == (mode == 'critical')
        assert result['target_ac'] == 15

    after = await snapshot(db_session, session, combat, attacker)
    wizard = enemy(after, identity)
    capture(f'{mode}-summary', {'enemy_hp': wizard['hp_current'], 'slots': wizard['spell_slots'],
        'conditions': wizard['conditions'], 'rolls': rolls, 'attack_hit': result['hit'],
        'reaction_used': bool(after['turn_states'].get(identity, {}).get('reaction_used'))})
    assert wizard['hp_current'] == 100
    assert wizard['spell_slots'] == {'1st': int(mode not in {'block', 'no-slot'})}
    assert ('shield_spell' in wizard['conditions']) == (mode == 'block')
    assert bool(after['turn_states'].get(identity, {}).get('reaction_used')) == (mode in {'block', 'used'})
    assert after['turn_states'][attacker.id]['attacks_made'] == 1
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert (identity in (attacker.condition_durations or {}).get('eldritch_strike_targets', {}).get('targets', {})) == result['hit']
    assert await request(client, f'{mode}-exact-attack-replay', url + '/attack-roll', headers, origin) == result
    assert await request(client, f'{mode}-exact-attack-repeat', url + '/attack-roll', headers, origin) == result
    assert await snapshot(db_session, session, combat, attacker) == after
    assert rolls == [(20, roll)]

    if mode == 'block':
        assert no_pending_attack(after, attacker)
        assert wizard['condition_durations']['shield_spell']['spell_level'] == 1
        assert wizard['condition_durations']['shield_spell']['expires_on'] == 'turn_start'
        await request(client, 'block-no-damage', url + '/damage-roll', headers,
                      {'pending_attack_id': result['pending_attack_id']}, status=404)
        # The existing initiative wraps directly from the active attacker to this enemy.
        ended = await request(client, 'block-enemy-turn-start', url + '/end-turn', headers,
                             await combat_turn_intent(session.id))
        expired = await snapshot(db_session, session, combat, attacker)
        wizard = enemy(expired, identity)
        assert ended['next_turn_index'] == combat.current_turn_index == 0
        assert combat.turn_order[combat.current_turn_index]['character_id'] == identity
        assert 'shield_spell' not in wizard['conditions'] and 'shield_spell' not in wizard['condition_durations']
        assert wizard['spell_slots'] == {'1st': 0}
        assert not expired['turn_states'][identity].get('reaction_used') and rolls == [(20, 10)]
        capture('block-expired-summary', {'enemy_hp': wizard['hp_current'], 'slots': wizard['spell_slots'],
            'conditions': wizard['conditions'], 'rolls': rolls, 'current_actor': identity})


async def add_countercasters(db, battle, *, nest):
    session, _, combat, _, peer, _, _ = battle
    peer.char_class, peer.level = 'Wizard', 7
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd': 1}
    set_character_control(session, peer, user_id=session.user_id)
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 8, 'y': 6}}
    if nest:
        enemy_ally = {'id': 'enemy-counter', 'name': 'Enemy Counter Specialist', 'char_class': 'Wizard',
            'level': 7, 'hp_current': 100, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
            'spell_slots': {'3rd': 1}, 'conditions': [], 'class_resources': {}, 'equipment': {},
            'derived': {'hp_max': 100, 'ac': 15, 'speed': 30, 'spell_save_dc': 14}}
        session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy_ally]}
        combat.entity_positions = {**combat.entity_positions, enemy_ally['id']: {'x': 9, 'y': 6}}
        combat.turn_order = [*combat.turn_order, {'character_id': enemy_ally['id'], 'is_enemy': True,
                                                 'name': enemy_ally['name']}]
    await db.commit()


@pytest.mark.parametrize('mode', ['counter', 'enemy-counter-counter', 'decline'])
async def test_human_counterspell_resumes_exact_automatic_enemy_shield_attack(
        client, db_session, hit_battle, recorded_dice, mode):
    session, _, combat, headers, peer, attacker, origin = hit_battle
    identity = await configure_enemy(db_session, hit_battle, 'block')
    await add_countercasters(db_session, hit_battle, nest=mode == 'enemy-counter-counter')
    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3])
    url = f'/game/combat/{session.id}'
    waiting = await request(client, f'{mode}-original-attack', url + '/attack-roll', headers, origin)
    assert waiting['d20'] == 10 and waiting['pending_defense'] and waiting['pending_counterspell'], waiting
    assert rolls == [(20, 10)]
    paid = await snapshot(db_session, session, combat, attacker, peer)
    wizard = enemy(paid, identity)
    assert wizard['hp_current'] == 100 and wizard['spell_slots'] == {'1st': 0}
    assert 'shield_spell' not in wizard['conditions']
    assert paid['turn_states'][identity]['reaction_used'] and paid['turn_states'][attacker.id]['attacks_made'] == 1
    assert not paid['turn_states'][peer.id].get('reaction_used') and peer.spell_slots == {'3rd': 1}
    (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert [(frame.caster_id, frame.side, frame.spell_level) for frame in window.stack] == [(identity, 'enemy', 1)]
    assert await request(client, f'{mode}-waiting-root-replay', url + '/attack-roll', headers, origin) == waiting
    board = await request(client, f'{mode}-initial-prompt', url, headers)
    prompt = board['turn_states'][peer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == identity
    assert prompt['spell_level'] == 1
    child = counter_choice(peer, combat, prompt, 'decline' if mode == 'decline' else 'counterspell',
                           **({} if mode == 'decline' else {'spell_slot_level': 3}))
    await request(client, f'{mode}-wrong-counter-caster', url + '/reaction', headers,
                  {**child, 'target_id': str(uuid4())}, status=409)
    await request(client, f'{mode}-changed-origin', url + '/attack-roll', headers,
                  {**origin, 'target_id': str(uuid4())}, status=409)
    await request(client, f'{mode}-early-damage', url + '/damage-roll', headers,
                  {'pending_attack_id': waiting['pending_attack_id']}, status=409)
    if mode == 'counter':
        visitor = User(id=str(uuid4()), username=f'c187-{uuid4().hex[:10]}', password_hash='unused')
        db_session.add(visitor)
        await db_session.commit()
        outsider = {'Authorization': f'Bearer {create_token(visitor.id, visitor.username)}'}
        await request(client, 'counter-outside-controller-denied', url + '/reaction', outsider, child, status=403)
    assert await snapshot(db_session, session, combat, attacker, peer) == paid
    assert rolls == [(20, 10)]

    finished = await request(client, f'{mode}-counter-answer', url + '/reaction', headers, child)
    assert not finished.get('pending_counterspell') and rolls == [(20, 10)]
    root = await request(client, f'{mode}-terminal-root', url + '/attack-roll', headers, origin)
    blocked = mode != 'counter'
    assert root['d20'] == waiting['d20'] and root['attack_total'] == waiting['attack_total']
    assert root['hit'] is (not blocked) and not root.get('pending_counterspell') and not root['pending_defense']
    assert root['target_ac'] == (20 if blocked else 15)
    terminal = await snapshot(db_session, session, combat, attacker, peer)
    wizard = enemy(terminal, identity)
    assert wizard['hp_current'] == 100 and wizard['spell_slots'] == {'1st': 0}
    assert ('shield_spell' in wizard['conditions']) is blocked
    assert terminal['turn_states'][identity]['reaction_used'] and terminal['turn_states'][attacker.id]['attacks_made'] == 1
    assert peer.spell_slots == {'3rd': int(mode == 'decline')}
    if mode == 'enemy-counter-counter':
        assert enemy(terminal, 'enemy-counter')['spell_slots'] == {'3rd': 0}
        assert terminal['turn_states']['enemy-counter']['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await request(client, f'{mode}-exact-parent-repeat', url + '/attack-roll', headers, origin) == root
    assert await request(client, f'{mode}-exact-child-replay', url + '/reaction', headers, child) == finished
    assert await request(client, f'{mode}-exact-child-repeat', url + '/reaction', headers, child) == finished
    assert await snapshot(db_session, session, combat, attacker, peer) == terminal
    if not blocked:
        damage = {'pending_attack_id': waiting['pending_attack_id']}
        dealt = await request(client, f'{mode}-original-damage', url + '/damage-roll', headers, damage)
        assert dealt['total_damage'] == 6 and rolls == [(20, 10), (8, 3)]
        assert await request(client, f'{mode}-exact-damage-replay', url + '/damage-roll', headers, damage) == dealt
        assert rolls == [(20, 10), (8, 3)]
    settled = await snapshot(db_session, session, combat, attacker, peer)
    wizard = enemy(settled, identity)
    assert wizard['hp_current'] == (100 if blocked else 94)
    capture(f'{mode}-summary', {'enemy_hp': wizard['hp_current'], 'slots': wizard['spell_slots'],
        'conditions': wizard['conditions'], 'rolls': rolls, 'attack_hit': root['hit']})
