"""Native Shield reactions paid by Magic Initiate's once-per-long-rest use."""
from copy import deepcopy
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from models import GameLog
from services.gameplay_domain import read_gameplay_state
from services.magic_initiate_spell_service import MAGIC_INITIATE_RESOURCE_KEY as USES
from tests.integration.test_ai_spell_defense_counterspell import ai_defense_battle  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_spell_shield import prepare as prepare_ready
from tests.integration.test_spell_hit_shield import choice, shield_battle, spell_battle  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release


pytestmark = pytest.mark.integration


def equip_feat(ward, *, uses=1):
    ward.char_class, ward.subclass = 'Fighter', 'Champion'
    ward.known_spells, ward.prepared_spells, ward.spell_slots = [], [], {}
    ward.feats = [{'name': 'Magic Initiate', 'spellcasting_class': 'Wizard',
        'cantrips': ['Fire Bolt', 'Prestidigitation'], 'spell': 'Shield'}]
    ward.class_resources = {USES: uses}
    ward.concentration = 'Bless'


def capture(label, body, *, status=None, request=None):
    if directory := os.environ.get('C185_EVIDENCE_DIR'):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / f'{label}.json').write_text(json.dumps({
            'status': status, 'request': request, 'body': body,
        }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')


async def request(client, label, url, headers, payload=None, *, status=200):
    response = (await client.get(url, headers=headers) if payload is None else
                await client.post(url, headers=headers, json=payload))
    body = response.json()
    capture(label, body, status=response.status_code, request=payload)
    assert response.status_code == status, (label, response.status_code, body)
    if status == 200:
        for private in ('pending_defense_cast', 'pending_snapshot', 'ai_spell_continuation', 'instant_counter_windows'):
            assert private not in response.text, (label, private)
    return body


async def saved(db, session, combat, ward, *actors):
    for row in (session, combat, ward, *actors):
        await db.refresh(row)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all())
    return deepcopy({
        'resources': ward.class_resources, 'slots': ward.spell_slots, 'hp': ward.hp_current,
        'conditions': ward.conditions, 'durations': ward.condition_durations, 'concentration': ward.concentration,
        'actors': [(c.class_resources, c.spell_slots, c.hp_current, c.concentration) for c in actors],
        'states': combat.turn_states, 'positions': combat.entity_positions, 'turn': combat.current_turn_index,
        'session': session.game_state, 'logs': sorted(logs),
    })


def capture_actor(label, state, ward):
    capture(label, {key: state[key] for key in (
        'resources', 'slots', 'hp', 'conditions', 'durations', 'concentration', 'turn',
    )} | {'reaction_used': bool(state['states'].get(ward.id, {}).get('reaction_used'))})


async def defender_prompt(client, label, url, headers, ward):
    public = await request(client, label, url, headers)
    return public['turn_states'][ward.id]['pending_attack_reaction']


def feat_option(prompt):
    (option,) = prompt['options']
    assert (option['type'], option['shield_source'], option['resource_source']) == (
        'shield', 'magic_initiate', 'magic_initiate')
    assert option.get('spell_slot_level') is None
    return option


def feat_choice(ward, combat, prompt):
    return {**choice(ward, combat, prompt), 'shield_source': 'magic_initiate'}


@pytest.mark.parametrize('mode', ['block', 'hit', 'depleted', 'lost-use'])
async def test_player_spell_uses_explicit_feat_once(
        client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, mode):
    session, caster, combat, headers, body, ward = shield_battle
    equip_feat(ward, uses=int(mode != 'depleted'))
    body['spell_name'] = '火焰射线'
    await db_session.commit()
    from services import dnd_rules

    rolls = Mock(wraps=dnd_rules.roll_dice)
    monkeypatch.setattr(dnd_rules, 'roll_dice', rolls)
    attack = 19 if mode == 'hit' else 10
    combat_server_dice(d20=[attack, 1], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await request(client, f'{mode}-spell-roll', url + '/spell-roll', headers, body)
    confirm = {'pending_spell_id': prepared['pending_spell_id']}
    waiting = await request(client, f'{mode}-first-confirm', url + '/spell-confirm', headers, confirm)
    if mode == 'depleted':
        await db_session.refresh(ward)
        assert not waiting['pending_defense'] and waiting['damage'] == 6
        assert ward.hp_current == 94 and ward.spell_slots == {} and ward.class_resources[USES] == 0
        return

    assert waiting['pending_defense'], waiting
    assert not any(call.args == ('2d10',) for call in rolls.call_args_list)
    phase = await saved(db_session, session, combat, ward, caster)
    assert phase['hp'] == 100 and phase['slots'] == {} and phase['resources'][USES] == 1
    assert phase['concentration'] == 'Bless' and not phase['states'][ward.id].get('reaction_used')
    assert await request(client, f'{mode}-waiting-parent-replay', url + '/spell-confirm', headers, confirm) == waiting
    prompt = await defender_prompt(client, f'{mode}-fresh-window', url, headers, ward)
    feat_option(prompt)
    assert await saved(db_session, session, combat, ward, caster) == phase
    selected = feat_choice(ward, combat, prompt)
    if mode == 'block':
        await request(client, 'block-slot-and-feat', url + '/reaction', headers,
                      {**selected, 'spell_slot_level': 1}, status=422)
        await request(client, 'block-feat-on-decline', url + '/reaction', headers,
                      {**selected, 'reaction_type': 'decline'}, status=422)
        await request(client, 'block-legacy-cannot-spend-feat', url + '/reaction', headers,
                      choice(ward, combat, prompt), status=409)
        assert await saved(db_session, session, combat, ward, caster) == phase
    if mode == 'lost-use':
        ward.class_resources = {USES: 0}
        await db_session.commit()
        phase = await saved(db_session, session, combat, ward, caster)
        await request(client, 'lost-use-stale-choice', url + '/reaction', headers, selected, status=409)
        changed = await defender_prompt(client, 'lost-use-refreshed-window', url, headers, ward)
        assert changed['can_react'] and not changed['options']
        assert await saved(db_session, session, combat, ward, caster) == phase
        selected = choice(ward, combat, prompt, 'decline')

    done = await request(client, f'{mode}-defense', url + '/reaction', headers, selected)
    expected_damage = 0 if mode == 'block' else 6
    assert not done['pending_defense'] and not done['pending_save'] and done['damage'] == expected_damage
    assert done['dice_result']['attack']['d20'] == attack
    terminal = await saved(db_session, session, combat, ward, caster)
    capture_actor(f'{mode}-terminal-state', terminal, ward)
    assert terminal['hp'] == (100 - expected_damage) and terminal['slots'] == {} and terminal['resources'][USES] == 0
    assert terminal['concentration'] == ('Bless' if mode == 'block' else None)
    assert bool(terminal['states'][ward.id].get('reaction_used')) == (mode != 'lost-use')
    assert ('shield_spell' in terminal['conditions']) == (mode != 'lost-use')
    if mode != 'lost-use':
        assert terminal['durations']['shield_spell']['spell_level'] == 1
        assert terminal['durations']['shield_spell']['expires_on'] == 'turn_start'
    assert sum(call.args == ('2d10',) for call in rolls.call_args_list) == int(bool(expected_damage))
    assert await request(client, f'{mode}-replayed-defense', url + '/reaction', headers, selected) == done
    assert await request(client, f'{mode}-second-replayed-defense', url + '/reaction', headers, selected) == done
    parent = await request(client, f'{mode}-terminal-parent', url + '/spell-confirm', headers, confirm)
    assert parent['damage'] == expected_damage and not parent['pending_defense']
    assert await request(client, f'{mode}-second-terminal-parent', url + '/spell-confirm', headers, confirm) == parent
    assert await saved(db_session, session, combat, ward, caster) == terminal

    if mode == 'block':
        await request(client, 'block-ward-starts-turn', url + '/end-turn', headers, await combat_turn_intent(session.id))
        expired = await saved(db_session, session, combat, ward, caster)
        capture_actor('block-ward-turn-state', expired, ward)
        assert expired['turn'] == 1 and expired['resources'][USES] == 0
        assert 'shield_spell' not in expired['conditions'] and 'shield_spell' not in expired['durations']


async def test_ready_missile_parent_resumes_without_damage_roll(
        client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch):
    session, caster, combat, headers, _, ward = shield_battle
    equip_feat(ward)
    url, move, _ = await prepare_ready(client, db_session, shield_battle, combat_turn_intent, missile=True)
    from services import dnd_rules

    die = Mock(wraps=dnd_rules.roll_dice)
    monkeypatch.setattr(dnd_rules, 'roll_dice', die)
    combat_server_dice(d20=[1], damage=[3])
    result = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    waiting = result.json()
    capture('ready-started-move', waiting, status=result.status_code, request=move)
    assert result.status_code == 200 and waiting['pending_movement']
    prompt = await defender_prompt(client, 'ready-missile-prompt', url, headers, ward)
    assert prompt['trigger'] == 'magic_missile' and not prompt['is_attack'] and 'attack_roll' not in prompt
    feat_option(prompt)
    selected = feat_choice(ward, combat, prompt)
    done = await request(client, 'ready-missile-shield', url + '/reaction', headers, selected)
    assert not done['pending_movement'] and not done['pending_defense']
    moved = done['movement_result']
    assert moved['movement_used'] == 1 and moved['entity_positions'][ward.id] == {'x': 7, 'y': 5}
    (missile,) = moved['ready_action_results']
    assert missile['damage'] == 0 and missile['dice_detail']['spell_blocked']
    assert await request(client, 'ready-missile-replayed-move', url + '/move', headers, move) == moved
    assert await request(client, 'ready-missile-replayed-shield', url + '/reaction', headers, selected) == done
    terminal = await saved(db_session, session, combat, ward, caster)
    capture_actor('ready-missile-terminal-state', terminal, ward)
    assert terminal['hp'] == 100 and terminal['concentration'] == 'Bless' and terminal['slots'] == {}
    assert terminal['resources'][USES] == 0 and terminal['states'][ward.id]['reaction_used']
    assert terminal['durations']['shield_spell']['spell_level'] == 1
    assert caster.spell_slots == {'1st': 2} and caster.concentration is None
    die.assert_not_called()


@pytest.mark.parametrize('save_shield', [False, True], ids=['counterspell', 'counter-counterspell'])
async def test_ai_hit_resumes_through_counterspells_with_feat_already_paid(
        client, db_session, ai_defense_battle, combat_server_dice, save_shield):
    session, combat, headers, ward, decision, peer = ai_defense_battle
    equip_feat(ward)
    await db_session.commit()
    combat_server_dice(d20=[10, 1], damage=[3])
    label = 'counter-counterspell' if save_shield else 'counterspell'
    url = f'/game/combat/{session.id}'
    root = {'combat_id': combat.id, 'expected_turn_token': '1:0:target'}
    incoming = await request(client, f'{label}-trigger', url + '/ai-turn', headers, root)
    assert incoming['pending_defense'] and incoming['pending_save'], incoming
    prompt = await defender_prompt(client, f'{label}-before-shield', url, headers, ward)
    feat_option(prompt)
    await db_session.refresh(peer)
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    await db_session.commit()

    selected = feat_choice(ward, combat, prompt)
    waiting = await request(client, f'{label}-paid-shield', url + '/reaction', headers, selected)
    assert waiting['pending_counterspell'] and waiting['pending_save']
    paid = await saved(db_session, session, combat, ward, peer)
    capture_actor(f'{label}-paid-state', paid, ward)
    assert paid['hp'] == 100 and paid['concentration'] == 'Bless' and 'shield_spell' not in paid['conditions']
    assert paid['resources'][USES] == 0 and paid['slots'] == {} and paid['states'][ward.id]['reaction_used']
    (window,) = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert [(item.side, item.spell_level) for item in window.stack] == [('party', 1), ('enemy', 3)]
    assert window.cast_state['payment']['slot_level'] == 1
    original_roll = paid['states']['target']['ai_spell_continuation']['hit_resolution']['attack_roll']['d20']
    assert original_roll == 10 and decision.await_count == 1
    assert await request(client, f'{label}-paid-shield-replay', url + '/reaction', headers, selected) == waiting
    ai_wait = await request(client, f'{label}-ai-waiting-replay', url + '/ai-turn', headers, root)
    assert ai_wait['pending_counterspell'] and await saved(db_session, session, combat, ward, peer) == paid

    projected = await request(client, f'{label}-counter-prompt', url, headers)
    prompt = projected['turn_states'][peer.id]['pending_spell_reaction']
    counter = counter_choice(peer, combat, prompt, 'counterspell' if save_shield else 'decline',
        **({'spell_slot_level': 3} if save_shield else {}))
    finished = await request(client, f'{label}-counter-reply', url + '/reaction', headers, counter)
    expected_damage = 0 if save_shield else 6
    assert not finished.get('pending_save') and finished['damage'] == expected_damage
    assert finished['attack_result']['d20'] == original_roll
    assert finished['reaction_effect']['counterspelled'] is not save_shield
    terminal = await saved(db_session, session, combat, ward, peer)
    capture_actor(f'{label}-terminal-state', terminal, ward)
    assert terminal['hp'] == 100 - expected_damage and terminal['resources'][USES] == 0 and terminal['slots'] == {}
    assert terminal['concentration'] == ('Bless' if save_shield else None)
    assert ('shield_spell' in terminal['conditions']) is save_shield
    assert peer.spell_slots == {'3rd': int(not save_shield), '4th': 1}
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 2, '2nd': 2, '3rd': 1}
    assert terminal['turn'] == 1 and not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not terminal['states']['target'].get('ai_spell_continuation')
    for name, path, command in (('ai', '/ai-turn', root), ('shield', '/reaction', selected), ('counter', '/reaction', counter)):
        one = await request(client, f'{label}-terminal-{name}', url + path, headers, command)
        assert one['damage'] == expected_damage and not one.get('pending_save')
        assert await request(client, f'{label}-terminal-{name}-repeat', url + path, headers, command) == one
    assert await saved(db_session, session, combat, ward, peer) == terminal
    decision.assert_awaited_once()
