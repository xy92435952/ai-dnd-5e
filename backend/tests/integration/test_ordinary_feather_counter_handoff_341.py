"""Native ordinary-move replay during a paid Feather Fall counter handoff."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from tests.integration.test_authored_module_import import auth, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import authored_combat_drop  # noqa: F401
from tests.integration.test_combat_feather_fall_counter_170 import (
    add_reactors, confirm, restored, snapshot,
)
from tests.integration.test_long_casting_counterspell import choice as counter_choice


pytestmark = pytest.mark.integration
BACKUP = 'c341-counterspell-backup'


async def add_counter_handoff(db, session, mover, combat, host, witness_on_host):
    caster, guard_id = await add_reactors(db, session, mover, combat, offer_party_choice=True)
    mover.level = 5
    mover.derived = {**calc_derived('Wizard', 5, mover.ability_scores), 'hp_max': 30}
    mover.known_spells = mover.prepared_spells = ['Counterspell']
    mover.spell_slots = {'3rd': 1}
    caster.known_spells = caster.prepared_spells = ['Feather Fall']
    caster.spell_slots, caster.equipment = {'1st': 2}, {'gear': ['Small Feather']}

    guest = User(id=str(uuid4()), username='c341_guest', password_hash='unused')
    witness = Character(id=str(uuid4()), session_id=session.id, user_id=guest.id,
        name='Second human counterspell witness', race=mover.race, char_class='Wizard', level=5,
        ability_scores=deepcopy(mover.ability_scores), derived=deepcopy(mover.derived),
        hp_current=30, is_player=True, known_spells=['Counterspell'],
        prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
    db.add_all([guest, witness])
    await db.flush()
    session.is_multiplayer, session.host_user_id = True, host.id
    db.add_all([SessionMember(session_id=session.id, user_id=host.id, character_id=mover.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=witness.id, role='player')])
    set_character_control(session, witness, user_id=host.id if witness_on_host else guest.id)
    guard, = session.game_state['enemies']
    backup = {**deepcopy(guard), 'id': BACKUP, 'name': 'Second NPC Counterspell', 'spell_slots': {'3rd': 1}}
    session.game_state = {**session.game_state, 'enemies': [guard, backup]}
    combat.entity_positions = {**combat.entity_positions, BACKUP: {'x': 6, 'y': 2, 'z': 20},
        witness.id: {'x': 7, 'y': 2, 'z': 20}}
    entries = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [{**entries[guard_id], 'initiative': 20}, entries[mover.id], entries[caster.id],
        {'character_id': BACKUP, 'name': backup['name'], 'initiative': 0, 'is_player': False, 'is_enemy': True},
        {'character_id': witness.id, 'name': witness.name, 'initiative': 0, 'is_player': True, 'is_enemy': False}]
    combat.current_turn_index = 1
    await db.commit()
    return caster, guard_id, witness, auth(guest)


def decision_paths(value, reaction_id, path=()):
    """Find actionable prompt objects without mistaking a receipt identity for a choice."""
    if isinstance(value, dict):
        if (value.get('pending_reaction_id') == reaction_id
                and value.get('trigger') == 'spell_cast'):
            yield '.'.join(path)
        for key, field in value.items():
            yield from decision_paths(field, reaction_id, (*path, key))
    elif isinstance(value, list):
        for index, field in enumerate(value):
            yield from decision_paths(field, reaction_id, (*path, str(index)))


@pytest.mark.parametrize(('answer', 'witness_on_host'), [
    ('decline', False), ('counterspell', False), ('counterspell', True),
], ids=['decline', 'counterspell', 'shared-operator'])
async def test_ordinary_feather_handoff_clears_spent_choice_from_original_receipts(
        client, db_session, sample_user, authored_combat_drop, answer, witness_on_host):
    session, mover, combat, host, queues, rolls = authored_combat_drop
    caster, guard, witness, guest = await add_counter_handoff(
        db_session, session, mover, combat, sample_user, witness_on_host)
    witness_headers, non_witness_headers = (host, guest) if witness_on_host else (guest, host)
    url = f'/game/combat/{session.id}'
    move = {'entity_id': mover.id, 'to_x': 2, 'to_y': 1, 'request_id': str(uuid4()),
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    started = await confirm(client, url, host, '/move', move, 'handoff-move')
    assert started['pending_movement'] and started['reaction_prompt']['reactor_character_id'] == caster.id
    fall = {'character_id': caster.id, 'combat_id': combat.id, 'target_id': mover.id,
        'pending_reaction_id': started['reaction_prompt']['pending_reaction_id'],
        'reaction_type': 'feather_fall', 'spell_slot_level': 1}
    paid = await confirm(client, url, host, '/reaction', fall, 'handoff-feather-paid')
    first = paid['reaction_prompt']
    assert paid['pending_counterspell']
    assert first['reactor_character_id'] == mover.id and first['caster_id'] == guard
    first_choice = counter_choice(mover, combat, first, 'counterspell', spell_slot_level=3)
    handoff = await confirm(client, url, host, '/reaction', first_choice, 'handoff-first-counter')
    await db_session.refresh(session)
    await db_session.refresh(combat)
    window, = windows(session).values()
    assert window.reactor_id == witness.id and window.stack[-1].caster_id == BACKUP
    assert handoff['pending_counterspell'] and handoff['pending_movement']
    board = await restored(client, url, witness_headers, 'handoff-new-controller')
    current = board['turn_states'][witness.id]['pending_spell_reaction']
    if witness_on_host:
        assert handoff['reaction_prompt']['pending_reaction_id'] == current['pending_reaction_id']
    else:
        assert not handoff.get('reaction_prompt')
    assert current['pending_reaction_id'] == window.reaction_id
    assert current['caster_id'] == BACKUP and current['reactor_character_id'] == witness.id
    assert current['instant_spell_id'] == first['instant_spell_id']
    host_board = await restored(client, url, host, 'handoff-old-controller')
    other_board = await restored(client, url, non_witness_headers, 'handoff-other-controller')
    assert not other_board['turn_states'][witness.id].get('pending_spell_reaction')
    assert not host_board['turn_states'][mover.id].get('pending_spell_reaction')

    before = await snapshot(db_session, session, mover, combat, caster)
    await db_session.refresh(witness)
    assert mover.spell_slots == {'3rd': 0} and caster.spell_slots == {'1st': 1}
    assert witness.spell_slots == {'3rd': 1}
    assert get_turn_state(combat, mover.id)['movement_used'] == 1
    assert all(get_turn_state(combat, actor_id)['reaction_used'] for actor_id in (mover.id, caster.id, guard, BACKUP))
    assert combat.entity_positions[mover.id] == {'x': 2, 'y': 1, 'z': 20}
    assert {enemy['id']: enemy['spell_slots'] for enemy in session.game_state['enemies']} == {
        guard: {'3rd': 0}, BACKUP: {'3rd': 0}}
    assert rolls == [(20, 18), (20, 1)]

    stale = {}
    commands = [('move', '/move', move), ('feather-fall', '/reaction', fall), ('counter', '/reaction', first_choice)]
    for label, endpoint, command in commands:
        inaccessible = await client.post(url + endpoint, headers=guest, json=command)
        assert inaccessible.status_code == 403, inaccessible.text
        previous = await confirm(client, url, host, endpoint, command, f'handoff-{label}-replay-1')
        assert await confirm(client, url, host, endpoint, command, f'handoff-{label}-replay-2') == previous
        assert previous['pending_movement'] and previous['pending_counterspell']
        if witness_on_host:
            assert previous['reaction_prompt']['pending_reaction_id'] == current['pending_reaction_id']
        else:
            assert not list(decision_paths(previous, current['pending_reaction_id']))
        paths = list(decision_paths(previous, first['pending_reaction_id']))
        if paths:
            stale[label] = paths
    assert await snapshot(db_session, session, mover, combat, caster) == before
    assert rolls == [(20, 18), (20, 1)]
    assert not stale, stale

    state = read_gameplay_state(session)
    rows = state.adjudication.combat_commands
    saved_move = rows[f"move:{move['request_id']}"].response
    saved_feather = rows[f"reaction:{fall['pending_reaction_id']}"].response
    saved_counter = rows[f"reaction:{first_choice['pending_reaction_id']}"].response
    assert all(not list(decision_paths(row, first['pending_reaction_id']))
        for row in (saved_move, saved_feather, saved_counter))
    if witness_on_host:
        # Reproduce sidecars written by older servers before loading the same save.
        saved_move['turn_state']['pending_spell_reaction'] = deepcopy(first)
        saved_move['combat']['turn_states'][mover.id]['pending_spell_reaction'] = deepcopy(first)
        saved_feather['movement_result']['turn_state']['pending_spell_reaction'] = deepcopy(first)
        write_gameplay_state(session, state)
        await db_session.commit()
        previous = await snapshot(db_session, session, mover, combat, caster)
        for label, endpoint, command in commands:
            legacy = await confirm(client, url, host, endpoint, command, f'handoff-{label}-legacy-read')
            assert legacy['reaction_prompt']['pending_reaction_id'] == current['pending_reaction_id']
            assert not list(decision_paths(legacy, first['pending_reaction_id']))
        assert await snapshot(db_session, session, mover, combat, caster) == previous
        assert rolls == [(20, 18), (20, 1)]

    protected = answer == 'counterspell'
    last = counter_choice(witness, combat, current, answer,
        **({'spell_slot_level': 3} if protected else {}))
    unauthorized = await client.post(url + '/reaction', headers=non_witness_headers, json=last)
    assert unauthorized.status_code == 403, unauthorized.text
    terminal = await confirm(client, url, witness_headers, '/reaction', last, 'handoff-witness-answer')
    if not protected:
        # After declining the backup spell, the witness can still oppose the guard.
        next_prompt = terminal['reaction_prompt']
        assert next_prompt['pending_reaction_id'] != current['pending_reaction_id']
        assert next_prompt['caster_id'] == guard
        last = counter_choice(witness, combat, next_prompt, 'decline')
        terminal = await confirm(client, url, witness_headers, '/reaction', last, 'handoff-witness-decline-guard')
    assert not terminal['pending_movement'] and not terminal['pending_counterspell']
    finished = await snapshot(db_session, session, mover, combat, caster)
    await db_session.refresh(witness)
    assert mover.hp_current == (30 if protected else 23)
    assert combat.entity_positions[mover.id] == {'x': 2, 'y': 1, 'z': 20 if protected else 0}
    assert mover.spell_slots == {'3rd': 0} and caster.spell_slots == {'1st': 1}
    assert witness.spell_slots == {'3rd': int(not protected)}
    assert not windows(session)
    assert await confirm(client, url, witness_headers, '/reaction', last, 'handoff-witness-replay') == terminal
    for label, endpoint, command in commands:
        original = await confirm(client, url, host, endpoint, command, f'handoff-{label}-terminal')
        assert not original.get('pending_movement') and not original.get('pending_counterspell')
        assert not list(decision_paths(original, first['pending_reaction_id']))
        assert not list(decision_paths(original, current['pending_reaction_id']))
    assert await snapshot(db_session, session, mover, combat, caster) == finished
    assert rolls == [(20, 18), (20, 1)] + ([] if protected else [(6, 3), (6, 4)])
    assert list(queues[6]) == ([3, 4] if protected else [])
