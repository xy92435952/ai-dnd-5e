"""A Ready weapon inside a spell push keeps its defensive counter parent."""
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state
from api.combat.schemas import ReactionRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_reaction_command_service import reaction_command_payload
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


async def start(client, db, battle, dice):
    session, caster, combat, headers, body, ward = battle
    ward.class_resources = {'indomitable_remaining': 0}
    ward.known_spells = ward.prepared_spells = ['Shield']
    ward.spell_slots = {'1st': 3, '4th': 1}
    archer = {'id': 'wave-archer', 'name': 'Readied archer', 'hp_current': 100,
        'derived': {'ac': 12, 'hp_max': 100, 'attack_bonus': 5, 'damage_dice': '1d6', 'damage_modifier': 0},
        'actions': [{'name': 'Bow', 'damage': '1d6', 'attack_bonus': 5, 'range': 60}]}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], archer]}
    combat.grid_data = {}
    combat.entity_positions = {**combat.entity_positions, archer['id']: {'x': 7, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': archer['id'], 'is_enemy': True}]
    combat.turn_states = {**combat.turn_states, archer['id']: {'action_used': True, 'ready_action': {
        'action_type': 'attack', 'trigger': 'target_moves', 'target_id': ward.id, 'is_ranged': True}}}
    await db.commit()
    dice(d20=[1, 20, 7], damage=[4, 4, 3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    for obj in (session, combat, ward, caster):
        await db.refresh(obj)
    assert ward.hp_current == 92
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 5}
    assert combat.turn_states[ward.id]['pending_attack_reaction']['resolution_stage'] == 'before_damage'
    peer = await arm_counters(db, session, combat, ward)
    return url, peer


@pytest.mark.parametrize('kind', ['shield', 'hellish_rebuke'])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_ready_weapon_counter_chain_returns_to_original_thunderwave(
        client, db_session, push_battle, combat_server_dice, kind, reply):
    session, caster, combat, headers, body, ward = push_battle
    url, peer = await start(client, db_session, push_battle, combat_server_dice)
    incoming = combat.turn_states[ward.id]['pending_attack_reaction']
    requests = []
    if kind == 'hellish_rebuke':
        ward.known_spells = ['Hellish Rebuke']
        ward.prepared_spells = []
        await db_session.commit()
        decline = {'character_id': ward.id, 'combat_id': combat.id,
            'pending_reaction_id': incoming['pending_reaction_id'], 'reaction_type': 'decline'}
        done = await client.post(url+'/reaction', headers=headers, json=decline)
        assert done.status_code == 200, done.text
        requests.append(decline)
        await db_session.refresh(combat)
        await db_session.refresh(ward)
        incoming = combat.turn_states[ward.id]['pending_attack_reaction']
        assert incoming['resolution_stage'] == 'after_damage' and ward.hp_current == 89
        from services.movement_rebuke_counterspell_service import supports
        assert supports(incoming, combat)
    cast = {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': incoming['pending_reaction_id'], 'reaction_type': kind,
        'spell_slot_level': 4 if kind == 'hellish_rebuke' else 1}
    started = await react(client, session, headers, cast)
    requests.append(cast)
    assert started.get('pending_counterspell') and started.get('pending_movement'), {
        key: started.get(key) for key in ('action', 'narration', 'pending_counterspell',
            'pending_movement', 'reaction_type', 'reaction_effect', 'reaction_prompt')
    }
    # Decline the initial allied counter so that the next choice addresses the
    # opposing mage's counter rather than our original defensive spell.
    first_prompt = await prompt(client, session, peer, headers)
    if first_prompt['caster_id'] == ward.id:
        initial_decline = choice(peer, combat, first_prompt, 'decline')
        still_waiting = await react(client, session, headers, initial_decline)
        assert still_waiting.get('pending_counterspell') and still_waiting.get('pending_movement')
        requests.append(initial_decline)
    combat_server_dice(d20=[1] if reply == 'counterspell' else [20], damage=[4])
    counter = choice(peer, combat, await prompt(client, session, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    done = await react(client, session, headers, counter)
    requests.append(counter)
    assert not done.get('pending_counterspell') and not done.get('pending_movement'), done
    for obj in (session, combat, ward, caster, peer):
        await db_session.refresh(obj)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 5}
    assert combat.turn_states[ward.id]['movement_used'] == 3
    assert caster.spell_slots['1st'] == 2
    assert ward.hp_current == (92 if kind == 'shield' and reply == 'counterspell' else 89)
    archer = next(row for row in session.game_state['enemies'] if row['id'] == 'wave-archer')
    assert archer['hp_current'] == (80 if kind == 'hellish_rebuke' and reply == 'counterspell' else 100)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert all(not state.get('pending_movement_continuation') for state in combat.turn_states.values())
    before = deepcopy((session.game_state, combat.entity_positions, combat.turn_states, ward.hp_current, caster.spell_slots))
    for payload in requests:
        receipt = combat_receipt(session, f"reaction:{payload['pending_reaction_id']}")
        expected = combat_command_fingerprint(reaction_command_payload(ReactionRequest(**payload)))
        assert receipt and receipt.fingerprint == expected, payload['reaction_type']
        replay = await client.post(url+'/reaction', headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert before == (session.game_state, combat.entity_positions, combat.turn_states, ward.hp_current, caster.spell_slots)
