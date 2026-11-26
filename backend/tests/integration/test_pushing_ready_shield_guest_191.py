"""A second player reacts to a separate enemy's Counterspell on an active push."""
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from services.ws_manager import ws_manager
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_pushing_indomitable_hazards import battle, pushing_battle, trip_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


async def test_pushing_enemy_shield_second_counter_prompt_reaches_guest(client, db_session, pushing_battle,
        combat_turn_intent, recorded_dice, monkeypatch):
    session, combat, hero, host_caster, host_headers, url, attack_body = pushing_battle
    source = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    guest_caster = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    guest = User(id=str(uuid4()), username=f'guest-191-{uuid4().hex[:10]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    guest_caster.user_id, guest_caster.is_player = guest.id, True
    set_character_control(session, guest_caster, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id,
            character_id=hero.id, role='host', last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id,
            character_id=guest_caster.id, role='player', last_seen_at=now)])
    for caster in (host_caster, guest_caster):
        caster.char_class, caster.level = 'Wizard', 5
        caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
        caster.known_spells = caster.prepared_spells = ['Counterspell']
        caster.spell_slots, caster.equipment = {'3rd': 1}, {}
    enemies = deepcopy(session.game_state['enemies'])
    shield_caster = enemies[0]
    shield_caster.update(name='Pushed wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1}, size='Medium',
        conditions=[], condition_durations={})
    shield_caster['derived']['ac'] = 15
    backup = {'id': 'backup', 'name': 'Enemy backup counter', 'char_class': 'Wizard', 'level': 5,
        'hp_current': 30, 'derived': {'ac': 12, 'hp_max': 30}, 'conditions': [],
        'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
        'equipment': {}, 'class_resources': {}}
    session.game_state = {**session.game_state, 'enemies': [*enemies, backup]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 5, 'y': 6},
        host_caster.id: {'x': 8, 'y': 7}, 'backup': {'x': 8, 'y': 8},
        guest_caster.id: {'x': 9, 'y': 7}, source.id: {'x': 6, 'y': 7}}
    combat.grid_data = {}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': backup['name'], 'is_enemy': True},
        {'character_id': guest_caster.id, 'name': guest_caster.name, 'is_player': True},
        {'character_id': source.id, 'name': source.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    emitted = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', emitted)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))

    declare = {'entity_id': source.id, 'action_type': 'attack', 'target_id': 'target', 'trigger': 'target_moves',
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    await request(client, 'guest-ready-declaration', url + '/ready-action', host_headers, declare)
    await request(client, 'guest-end-source', url + '/end-turn', host_headers, await combat_turn_intent(session.id))
    await db_session.refresh(combat)
    set_dice, rolls = recorded_dice
    set_dice(d20=[19, 1, 10], damage=[3] * 4)
    armed = await request(client, 'guest-original-attack', url + '/attack-roll', host_headers,
        {**attack_body, 'target_id': 'target', 'expected_turn_token': turn_token(combat)})
    maneuver = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': 'target', 'maneuver_distance_ft': 15,
        'pending_reaction_id': armed['reaction_prompt']['pending_reaction_id']}
    await request(client, 'guest-original-push', url + '/reaction', host_headers, maneuver)
    root_cmd = {'pending_attack_id': armed['pending_attack_id']}
    first = await request(client, 'guest-original-damage', url + '/damage-roll', host_headers, root_cmd)
    release = ready_choice(source, combat, first['reaction_prompt'])
    shield = await request(client, 'guest-original-ready-release', url + '/reaction', host_headers, release)
    host_prompt = shield['reaction_prompt']
    assert host_prompt['caster_id'] == 'target' and host_prompt['reactor_character_id'] == host_caster.id
    assert host_prompt['options'] and shield['pending_counterspell']
    assert not shield['maneuver_effect']['ready_action_results'][0].get('reaction_prompt')
    host_choice = counter_choice(host_caster, combat, host_prompt, 'counterspell', spell_slot_level=3)
    emitted.reset_mock()
    advanced = await request(client, 'host-counters-shield', url + '/reaction', host_headers, host_choice)
    assert advanced['pending_counterspell'] and advanced['pending_pushing'] and advanced['pending_movement']
    assert advanced['reaction_prompt'] is None
    actual = [{'viewer': call.args[1], 'packet': call.args[2]} for call in emitted.await_args_list]
    capture('after-host-counter-asgi-ws', actual)
    assert actual, emitted.await_args_list

    board = await request(client, 'guest-board-after-backup-counter', url, guest_headers)
    next_prompt = board['turn_states'][guest_caster.id]['pending_spell_reaction']
    assert next_prompt['reactor_character_id'] == guest_caster.id
    assert next_prompt['caster_id'] == 'backup' and next_prompt['spell_level'] == 3
    assert any(opt['type'] == 'counterspell' for opt in next_prompt['options'])
    await db_session.refresh(session)
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert [(frame.caster_id, frame.spell_level) for frame in window.stack] == [
        ('target', 1), (host_caster.id, 3), ('backup', 3)]
    assert next_prompt['pending_reaction_id'] == window.reaction_id
    guest_choice = counter_choice(guest_caster, combat, next_prompt, 'counterspell', spell_slot_level=3)
    await request(client, 'host-cannot-cast-guest-counter', url + '/reaction', host_headers, guest_choice, status=403)
    done = await request(client, 'guest-counters-backup', url + '/reaction', guest_headers, guest_choice)
    assert not done['pending_counterspell'] and not done['pending_movement']
    final = await request(client, 'guest-chain-terminal-root', url + '/damage-roll', host_headers, root_cmd)
    assert final['target_state']['hp_current'] == 83 and final['maneuver_effect']['distance_ft'] == 15
    for row in (session, combat, host_caster, guest_caster):
        await db_session.refresh(row)
    assert host_caster.spell_slots == guest_caster.spell_slots == {'3rd': 0}
    assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0}
    assert rolls == [(20, 19), (20, 1), (6, 3), (6, 3), (10, 3), (20, 10), (8, 3)]
    assert all(not row['packet'].get('reaction_prompt') for row in actual if row['viewer'] == hero.user_id)
    guest_packets = [row['packet'] for row in actual if row['viewer'] == guest.id]
    assert any(
        (row.get('reaction_prompt') or {}).get('pending_reaction_id') == next_prompt['pending_reaction_id']
        and (row.get('reaction_prompt') or {}).get('options') for row in guest_packets
    ), [(row.get('type'), row.get('reaction_prompt'), bool(row.get('combat'))) for row in guest_packets]
