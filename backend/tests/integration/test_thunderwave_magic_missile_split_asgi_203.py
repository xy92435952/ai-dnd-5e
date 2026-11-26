"""Two real clients see separate Shield windows in the original split Magic Missile."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_sequential_ray_shield_real_asgi_197 import owned_prompt
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_split_ready_missile_hands_second_npc_shield_to_guest(
        client, app, engine, db_session, push_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    hold, observer, visitor = [await human_ready_source(db_session, session, combat, identity=str(uuid4()))
        for _ in range(3)]
    for wizard in (hold, observer, visitor):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
        wizard.derived = calc_derived('Wizard', 5, wizard.ability_scores)
        wizard.equipment, wizard.class_resources = {}, {}
    hold.name = 'Readied Missile Wizard'
    hold.known_spells = hold.prepared_spells = ['Magic Missile']
    hold.cantrips, hold.spell_slots = [], {'1st': 2}
    observer.name, visitor.name = 'Host Counterspell Wizard', 'Guest Counterspell Wizard'
    for wizard in (observer, visitor):
        wizard.known_spells = wizard.prepared_spells = ['Counterspell']
        wizard.spell_slots = {'3rd': 1}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}
    guest = User(id=str(uuid4()), username=f'thunder-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = caster.user_id, True
    visitor.user_id, visitor.is_player = guest.id, True
    set_character_control(session, visitor, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=now), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=visitor.id, role='player', last_seen_at=now)])
    enemies = deepcopy(session.game_state['enemies'])
    shield_wizard = enemies[0]
    shield_wizard.update(name='Displaced Shield Wizard', char_class='Wizard', level=5, size='Medium',
        equipment={}, class_resources={}, conditions=[], condition_durations={},
        ability_scores={'str':10, 'dex':10, 'con':10, 'int':16, 'wis':10, 'cha':10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    shield_wizard['derived']['ac'] = 15
    rival = enemy_row('rival', 'Second Shield Wizard', shield=True)
    session.game_state = {**session.game_state, 'enemies': [*enemies, rival]}
    combat.grid_data = {}
    combat.entity_positions = {caster.id:{'x':2, 'y':5}, sentinel.id:{'x':3, 'y':6}, 'target':{'x':3, 'y':5},
        hold.id:{'x':6, 'y':4}, observer.id:{'x':15, 'y':17}, visitor.id:{'x':20, 'y':4}, 'rival':{'x':8, 'y':2}}
    combat.turn_order = [*combat.turn_order, {'character_id':'rival', 'name':rival['name'], 'is_enemy':True},
        {'character_id':visitor.id, 'name':visitor.name, 'is_player':True},
        {'character_id':observer.id, 'name':observer.name}, {'character_id':hold.id, 'name':hold.name, 'is_player':True}]
    combat.current_turn_index = len(combat.turn_order)-1
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[20, 1], damage=[5, 7, 3])
    declaration = await combat_turn_intent(session.id, {'entity_id':hold.id, 'action_type':'spell', 'target_id':'target',
        'trigger':'target_moves', 'trigger_match':'any_movement', 'spell_name':'Magic Missile', 'spell_level':1})
    await request(client, 'thunder-missile-split-ready', url+'/ready-action', headers, declaration)
    await request(client, 'thunder-missile-split-end-ready', url+'/end-turn', headers, await combat_turn_intent(session.id))
    await db_session.refresh(combat)
    original = {**spell_body, 'expected_turn_token':turn_token(combat), 'request_id':str(uuid4()), 'area_face_offset_ft':5}
    prep = await request(client, 'thunder-missile-split-spell-roll', url+'/spell-roll', headers, original)
    confirm = {'pending_spell_id':prep['pending_spell_id']}
    host_token = headers['Authorization'].removeprefix('Bearer ')
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization':f'Bearer {guest_token}'}
    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        paid = await request(client, 'thunder-missile-split-confirm', url+'/spell-confirm', headers, confirm)
        assert paid['pending_movement']
        board = await request(client, 'thunder-missile-split-board-ready', url, headers)
        launch = ready_choice(hold, combat, board['turn_states'][hold.id]['pending_ready_trigger'], 'ready_spell')
        allocation = ['target', 'rival', 'target']
        launch['ready_spell_target_ids'] = allocation
        offsets = [len(host.messages), len(viewer.messages)]
        opened = await request(client, 'thunder-missile-split-release', url+'/reaction', headers, launch)
        assert opened.get('pending_counterspell') and opened.get('pending_movement')
        first = owned_prompt(host, viewer, offsets, 'host', 'thunder-missile-split-first-asgi')
        assert first['caster_id'] == 'target'
        assert first['reactor_character_id'] == observer.id
        await db_session.refresh(session)
        assert windows(session)[first['instant_spell_id']].cast_state['movement_owner_id'] == 'target'
        wave_dice = [(20, 20), (20, 1), (8, 5), (8, 7)]
        assert rolls == wave_dice

        choose = counter_choice(observer, combat, first, 'counterspell', spell_slot_level=3)
        offsets = [len(host.messages), len(viewer.messages)]
        next_wait = await request(client, 'thunder-missile-split-host-counters', url+'/reaction', headers, choose)
        assert next_wait['pending_counterspell'] and next_wait['pending_movement'] and next_wait['reaction_prompt'] is None
        second = owned_prompt(host, viewer, offsets, 'guest', 'thunder-missile-split-second-asgi')
        assert second['caster_id'] == 'rival'
        assert second['reactor_character_id'] == visitor.id and first['instant_spell_id'] != second['instant_spell_id']
        board = await request(client, 'thunder-missile-split-guest-reload', url, guest_headers)
        assert board['turn_states'][visitor.id]['pending_spell_reaction']['pending_reaction_id'] == second['pending_reaction_id']
        assert 'pending_ready_spell_hit' not in str(board) and 'missile_sequence' not in str(board)
        for entity in (session, combat, caster, hold, observer, visitor, sentinel):
            await db_session.refresh(entity)
        current = windows(session)[second['instant_spell_id']].cast_state
        assert current['movement_owner_id'] == 'target'
        assert current['target_position'] == {'x':8, 'y':2}
        assert f"reaction:{choose['pending_reaction_id']}" in {row['key'] for row in current['movement_receipts']}
        assert combat.entity_positions['target'] == {'x':4, 'y':5}
        assert combat.entity_positions['rival'] == {'x':8, 'y':2}
        assert movement_frame(combat, 'target', 0)['phase'] == 'ready'
        assert [row['hp_current'] for row in session.game_state['enemies']] == [88, 100]
        assert [row['spell_slots'] for row in session.game_state['enemies']] == [{'1st':0}, {'1st':0}]
        assert observer.spell_slots == {'3rd':0} and visitor.spell_slots == {'3rd':1}
        assert rolls == wave_dice
        parent = await request(client, 'thunder-missile-split-root-replay', url+'/spell-confirm', headers, confirm)
        assert parent['pending_counterspell'] and parent['reaction_prompt'] is None
        earlier = await request(client, 'thunder-missile-split-first-replay', url+'/reaction', headers, choose)
        assert earlier['pending_counterspell'] and earlier['reaction_prompt'] is None
        assert earlier['reaction_effect']['caster_id'] == 'target' and earlier['reaction_effect']['counterspelled']

        finish = counter_choice(visitor, combat, second, 'decline')
        await request(client, 'thunder-missile-split-host-forbidden', url+'/reaction', headers, finish, status=403)
        complete = await request(client, 'thunder-missile-split-guest-declines', url+'/reaction', guest_headers, finish)
        assert not complete.get('pending_counterspell') and not complete.get('pending_movement')
        assert complete['reaction_effect']['caster_id'] == 'rival' and complete['reaction_effect']['hit_blocked']
        assert await request(client, 'thunder-missile-split-exact-guest-replay', url+'/reaction', guest_headers, finish) == complete
        capture('thunder-missile-split-full-asgi', {'host':host.messages, 'guest':viewer.messages})

    terminal = await request(client, 'thunder-missile-split-final-confirm', url+'/spell-confirm', headers, confirm)
    assert await request(client, 'thunder-missile-split-exact-final-confirm', url+'/spell-confirm', headers, confirm) == terminal
    target = wave_facts(terminal, sentinel)
    assert target['damage'] == 12
    route = target['forced_movement']
    assert route['path'] == [{'x':4, 'y':5}, {'x':5, 'y':5}]
    child, = route['ready_action_results']
    detail = child['dice_detail']
    assert [dart['target_id'] for dart in detail['missiles']] == allocation
    assert [dart['damage'] for dart in detail['missiles']] == [4, 0, 4]
    assert [effect['caster_id'] for effect in detail['enemy_shields']] == ['target', 'rival']
    assert rolls == wave_dice + [(4, 3)] and child['target_new_hp'] == 80
    earlier = await request(client, 'thunder-missile-split-final-first-replay', url+'/reaction', headers, choose)
    assert not earlier.get('pending_counterspell') and not earlier.get('pending_movement')
    assert earlier['reaction_effect']['caster_id'] == 'target' and earlier['reaction_effect']['counterspelled']
    await db_session.refresh(visitor)
    assert visitor.spell_slots == {'3rd':1}
