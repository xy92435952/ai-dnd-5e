"""Genuine Thunderwave and split readied darts retain each paid Shield receipt."""
from copy import deepcopy
from datetime import datetime, timezone
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from api.combat.schemas import ReactionRequest, ReadyActionRequest, SpellConfirmRequest, SpellRollRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import saved, wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


async def snapshot(db,battle,hold,observer,visitor):
    state = await saved(db,battle)
    for actor in (hold,observer,*([visitor] if visitor else [])):
        await db.refresh(actor)
    return {**state,'ready_slots':deepcopy(hold.spell_slots),'ready_hold':hold.concentration,
        'observer_slots':deepcopy(observer.spell_slots),'visitor_slots':deepcopy(visitor.spell_slots) if visitor else None}


@pytest.mark.integration
@pytest.mark.parametrize('decision', ['decline', 'counterspell', 'exhausted', 'double'])
async def test_paid_thunderwave_split_darts_keep_original_cast_and_each_shield(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, monkeypatch, decision):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    label = f'wave-darts-{decision}'
    if directory := os.environ.get('C203_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    has_slot = decision != 'exhausted'
    slot = int(has_slot)
    blocked, countered, double = decision == 'decline', decision == 'counterspell', decision == 'double'
    url = f'/game/combat/{session.id}'
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    visitor, guest_headers = None, None
    if double:
        visitor = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
        guest = User(id=str(uuid4()), username=f'darts-203-{uuid4().hex[:8]}', password_hash='unused')
        db_session.add(guest)
        await db_session.flush()
        session.host_user_id,session.is_multiplayer = caster.user_id,True
        visitor.user_id,visitor.is_player = guest.id,True
        set_character_control(session,visitor,user_id=guest.id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db_session.add_all([
            SessionMember(session_id=session.id,user_id=caster.user_id,character_id=caster.id,role='host',last_seen_at=now),
            SessionMember(session_id=session.id,user_id=guest.id,character_id=visitor.id,role='player',last_seen_at=now),
        ])
        guest_headers = {'Authorization':f'Bearer {create_token(guest.id,guest.username)}'}
    for character in (hold,observer,*([visitor] if visitor else [])):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    hold.name = 'Readied Missile Wizard'
    hold.known_spells = hold.prepared_spells = ['Magic Missile']
    hold.cantrips, hold.spell_slots = [], {'1st':2}
    observer.name = 'Counterspell Observer'
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd':1}
    if visitor:
        visitor.name = 'Guest Counterspell Observer'
        visitor.known_spells = visitor.prepared_spells = ['Counterspell']
        visitor.spell_slots = {'3rd':1}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st':3}
    sentinel.class_resources = {'indomitable_remaining':0}
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(name='Displaced Shield Wizard', char_class='Wizard', level=5, size='Medium',
        equipment={}, class_resources={}, conditions=[], condition_durations={},
        ability_scores={'str':10,'dex':10,'con':10,'int':16,'wis':10,'cha':10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st':slot})
    wizard['derived']['ac'] = 15
    backup = enemy_row('backup','Unmoved Dart Target',shield=double)
    backup_position = {'x':8,'y':0} if double else {'x':9,'y':8}
    enemies.append(backup)
    session.game_state = {**session.game_state,'enemies':enemies}
    combat.grid_data = {}
    combat.entity_positions = {caster.id:{'x':2,'y':5},sentinel.id:{'x':3,'y':6},'target':{'x':3,'y':5},
        hold.id:{'x':6,'y':4},observer.id:{'x':15,'y':17},'backup':backup_position}
    order = [*combat.turn_order,{'character_id':'backup','name':backup['name'],'is_enemy':True},
        {'character_id':observer.id,'name':observer.name}]
    if visitor:
        combat.entity_positions = {**combat.entity_positions,visitor.id:{'x':19,'y':0}}
        order.append({'character_id':visitor.id,'name':visitor.name,'is_player':True})
    combat.turn_order = [*order,{'character_id':hold.id,'name':hold.name,'is_player':True}]
    combat.current_turn_index = len(combat.turn_order)-1
    await db_session.commit()
    for acting in (caster,hold):
        distance = resolve_counterspell_eligibility(reactor=observer,caster_id=acting.id,combat=combat)
        assert distance['distance_ft'] == 65 and not distance['can_counterspell']

    if visitor:
        for acting in (caster,hold):
            distance = resolve_counterspell_eligibility(reactor=visitor,caster_id=acting.id,combat=combat)
            assert distance['distance_ft'] > 60 and not distance['can_counterspell']
    rng,rolls = recorded_dice
    rng(d20=[20,1],damage=[5,7,3])
    declaration = await combat_turn_intent(session.id,{'entity_id':hold.id,'action_type':'spell',
        'target_id':'target','trigger':'target_moves','trigger_match':'any_movement',
        'spell_name':'Magic Missile','spell_level':1})
    declared = await request(client,f'{label}-native-ready',url+'/ready-action',headers,declaration)
    await db_session.refresh(hold)
    await db_session.refresh(combat)
    hold_state = combat.turn_states[hold.id]['ready_action']
    assert ready_spell_concentration_matches(hold_state,hold.concentration)
    assert hold_state['magic_missile_policy'] == {'version':2,'damage':'shared_1d4_plus_1','events':'each_dart'}
    assert hold.spell_slots == {'1st':1}
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used'] and not rolls
    ended = await request(client,f'{label}-native-end',url+'/end-turn',headers,await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    await db_session.refresh(combat)

    raw = {**spell_body,'expected_turn_token':turn_token(combat),'request_id':str(uuid4()),'area_face_offset_ft':5}
    proposed = await request(client,f'{label}-native-wave-roll',url+'/spell-roll',headers,raw)
    assert not rolls
    confirm = {'pending_spell_id':proposed['pending_spell_id']}
    paid = await request(client,f'{label}-native-wave-confirm',url+'/spell-confirm',headers,confirm)
    target_before = wave_facts(paid,sentinel)
    assert paid['pending_movement'] and target_before['forced_movement']['distance_ft'] == 5
    before = await saved(db_session,push_battle)
    assert before['positions']['target'] == {'x':4,'y':5} and before['positions']['backup'] == backup_position
    assert [row['hp_current'] for row in before['game']['enemies']] == [88,100]
    assert before['sentinel_hp'] == 94 and before['caster_slots'] == {'1st':2}
    frame = movement_frame(combat,'target',0)
    assert frame['kind'] == 'area_push' and frame['source']['caster_id'] == caster.id
    near = resolve_counterspell_eligibility(reactor=observer,caster_id='target',combat=combat)
    assert near['distance_ft'] == 60 and near['can_counterspell']
    assert enemy_shield_payment_choice(session,combat,before['game']['enemies'][0],None,
                                       magic_missile=True) == (('1st',1) if slot else None)
    if visitor:
        to_other = resolve_counterspell_eligibility(reactor=visitor,caster_id='backup',combat=combat)
        assert to_other['distance_ft'] == 55 and to_other['can_counterspell']
        assert not resolve_counterspell_eligibility(reactor=visitor,caster_id='target',combat=combat)['can_counterspell']
        assert not resolve_counterspell_eligibility(reactor=observer,caster_id='backup',combat=combat)['can_counterspell']
    wave_dice = [(20,20),(20,1),(8,5),(8,7)]
    assert rolls == wave_dice

    board = await request(client,f'{label}-owned-dart-choice',url,headers)
    owned = board['turn_states'][hold.id]['pending_ready_trigger']
    assert owned['trigger'] == 'readied_spell' and owned['reactor_character_id'] == hold.id
    options = owned['release_targets']
    assert options['dart_count'] == 3 and options['required_target_id'] == 'target'
    assert 'backup' in {row['id'] for row in options['candidates']}
    real = ready_choice(hold,combat,owned,'ready_spell')
    await request(client,f'{label}-illegal-first-dart',url+'/reaction',headers,
                  {**real,'ready_spell_target_ids':['backup','target','target']},status=409)
    assert await saved(db_session,push_battle) == before and rolls == wave_dice
    assert await request(client,f'{label}-exact-wave-before-darts',url+'/spell-confirm',headers,confirm) == paid
    allocation = ['target','backup','target']
    release = {**real,'ready_spell_target_ids':allocation}
    stage = await request(client,f'{label}-native-ready-release',url+'/reaction',headers,release)
    after = await saved(db_session,push_battle)
    await db_session.refresh(hold)
    await db_session.refresh(observer)
    resumed = await request(client,f'{label}-same-wave-after-darts',url+'/spell-confirm',headers,confirm)
    pushed = wave_facts(resumed,sentinel)['forced_movement']
    ready, = pushed['ready_action_results']
    assert ready['actor_id'] == hold.id and ready['target_id'] == 'target' and not ready.get('attack_result')
    assert after['caster_slots'] == {'1st':2} and hold.spell_slots == {'1st':1} and hold.concentration is None
    assert observer.spell_slots == {'3rd':1} and after['sentinel_hp'] == 94
    signatures = {}
    for key,actor,payload in [
        (f"ready:{declaration['request_id']}",hold.id,ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        (f"spell-roll:{raw['request_id']}",caster.id,SpellRollRequest(**raw).model_dump(
            exclude={'d20_value','second_d20_value','ray_targeting','spell_damage_type'})),
        (f"spell-confirm:{confirm['pending_spell_id']}",caster.id,SpellConfirmRequest(**confirm).model_dump(
            exclude={'damage_values','bardic_inspiration_roll'})),
        (f"reaction:{release['pending_reaction_id']}",hold.id,reaction_command_payload(ReactionRequest(**release))),
    ]:
        receipt = combat_receipt(session,key)
        assert receipt.actor_character_id == actor and receipt.fingerprint == combat_command_fingerprint(payload)
        signatures[key] = receipt.fingerprint
    enemies = after['game']['enemies']
    details = ready.get('dice_detail') or {}
    facts = {'hp':{row['id']:row['hp_current'] for row in enemies},
        'slots':{row['id']:row['spell_slots'] for row in enemies},'position':after['positions']['target'],
        'unmoved_position':after['positions']['backup'],'path':pushed['path'],'wave_caster':frame['source']['caster_id'],
        'movement_parent':frame['source']['kind'],'actual_allocation':allocation,'darts':details.get('missiles',[]),
        'shared_roll':details.get('base_roll'),'dice':rolls,'sentinel_hp':after['sentinel_hp'],
        'caster_slots':after['caster_slots'],'ready_slots':hold.spell_slots,'observer_slots':observer.spell_slots,
        'paid_facts':signatures,'observer_to_shield_ft':near['distance_ft'],
        'pending_counterspell':stage.get('pending_counterspell',False),'pending_movement':stage.get('pending_movement',False)}
    capture(f'{label}-observed',facts)
    child_commands = []
    if has_slot:
        assert facts['pending_counterspell'] and facts['pending_movement'], facts
        assert stage['pending_defense'] and not stage.get('pending_damage')
        assert facts['hp'] == {'target':88,'backup':100} and facts['slots']['target'] == {'1st':0}
        assert facts['position'] == {'x':4,'y':5} and facts['path'] == [{'x':4,'y':5}]
        assert facts['shared_roll'] is None and not facts['darts'] and rolls == wave_dice
        paused = await snapshot(db_session,push_battle,hold,observer,visitor)
        assert paused['turns'][hold.id]['reaction_used'] and paused['turns']['target']['reaction_used']
        original_ready = paused['turns'][hold.id][FRAME]
        seq = original_ready['context']['pending']['missile_sequence']
        assert original_ready['target_id'] == 'target' and original_ready['ready_action']['actor_id'] == hold.id
        assert seq['phase'] == 'shields' and seq['index'] == 0 and seq['darts'] == allocation
        assert seq['targets'] == ['target','backup'] and not seq.get('shared_damage') and not seq['dart_checkpoints']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'target' and window.cast_state['movement_owner_id'] == 'target'
        assert window.cast_state['parent_frame'] == original_ready
        assert [(item.caster_id,item.side,item.spell_level) for item in window.stack] == [('target','enemy',1)]
        origins = {item['key']:combat_command_fingerprint(item['payload']) for item in window.cast_state['movement_receipts']}
        assert all(key in signatures and signatures[key] == value for key,value in origins.items())
        assert {key.partition(':')[0] for key in origins} >= {'spell-roll','spell-confirm','reaction'}
        capture(f'{label}-checkpoint', {**facts,'original_bindings':origins,'active_shield':window.caster_id})
        assert resumed['pending_counterspell'] and resumed['pending_movement']
        assert await request(client,f'{label}-wave-paused',url+'/spell-confirm',headers,confirm) == resumed
        assert await request(client,f'{label}-release-paused',url+'/reaction',headers,release) == stage
        host_view = await request(client,f'{label}-first-shield-owned',url,headers)
        first = host_view['turn_states'][observer.id]['pending_spell_reaction']
        assert first['trigger'] == 'spell_cast' and first['caster_id'] == 'target' and first['spell_level'] == 1
        assert first['reactor_character_id'] == observer.id
        for label_private in (FRAME,'missile_sequence','movement_receipts'):
            assert label_private not in str(host_view)
        action = 'counterspell' if countered else 'decline'
        child = counter_choice(observer,combat,first,action,**({'spell_slot_level':3} if countered else {}))
        await request(client,f'{label}-wrong-shield-caster',url+'/reaction',headers,
                      {**child,'target_id':'backup'},status=409)
        if double:
            guest_view = await request(client,f'{label}-guest-cannot-see-first',url,guest_headers)
            assert first['pending_reaction_id'] not in str(guest_view)
            await request(client,f'{label}-wrong-member-first',url+'/reaction',guest_headers,child,status=403)
        assert await snapshot(db_session,push_battle,hold,observer,visitor) == paused and rolls == wave_dice

        if countered:
            for index,(key,fingerprint) in enumerate(signatures.items()):
                stale_root = read_gameplay_state(session)
                stale_root.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session,stale_root)
                await db_session.commit()
                corrupt = await snapshot(db_session,push_battle,hold,observer,visitor)
                await request(client,f'{label}-stale-origin-{index}',url+'/reaction',headers,child,status=409)
                assert await snapshot(db_session,push_battle,hold,observer,visitor) == corrupt and rolls == wave_dice
                stale_root = read_gameplay_state(session)
                stale_root.adjudication.combat_commands[key].fingerprint = fingerprint
                write_gameplay_state(session,stale_root)
                await db_session.commit()

        result = await request(client,f'{label}-first-counter-choice',url+'/reaction',headers,child)
        child_commands.append(('first',child,headers,observer.id))
        assert result['reaction_effect']['caster_id'] == 'target'
        assert result['reaction_effect']['counterspelled'] is countered
        if double:
            assert result['pending_counterspell'] and result['pending_movement']
            assert result['reaction_prompt'] is None
            second_snapshot = await snapshot(db_session,push_battle,hold,observer,visitor)
            assert [item['hp_current'] for item in second_snapshot['game']['enemies']] == [88,100]
            assert [item['spell_slots'] for item in second_snapshot['game']['enemies']] == [{'1st':0},{'1st':0}]
            assert second_snapshot['positions']['target'] == {'x':4,'y':5}
            assert second_snapshot['positions']['backup'] == {'x':8,'y':0}
            assert second_snapshot['observer_slots'] == second_snapshot['visitor_slots'] == {'3rd':1}
            held = second_snapshot['turns'][hold.id][FRAME]
            seq = held['context']['pending']['missile_sequence']
            assert held['target_id'] == 'target' and seq['phase'] == 'shields' and seq['index'] == 1
            assert not seq.get('shared_damage') and not seq['dart_checkpoints'] and rolls == wave_dice
            assert 'shield_spell' in second_snapshot['game']['enemies'][0]['conditions']
            defender, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
            assert defender.caster_id == 'backup' and defender.cast_state['movement_owner_id'] == 'target'
            capture(f'{label}-second-checkpoint', {'hp':[88,100],'enemy_slots':[{'1st':0},{'1st':0}],
                'owner':'target','shield_caster':'backup','position':second_snapshot['positions']['target'],'dice':rolls})
            assert await request(client,f'{label}-same-first-decline',url+'/reaction',headers,child) == result
            root_again = await request(client,f'{label}-wave-at-second-window',url+'/spell-confirm',headers,confirm)
            release_again = await request(client,f'{label}-release-at-second-window',url+'/reaction',headers,release)
            assert root_again['pending_counterspell'] and root_again['reaction_prompt'] is None
            assert release_again['pending_counterspell'] and release_again['reaction_prompt'] is None
            guest_view = await request(client,f'{label}-guest-owns-second',url,guest_headers)
            second = guest_view['turn_states'][visitor.id]['pending_spell_reaction']
            assert second['trigger'] == 'spell_cast' and second['caster_id'] == 'backup'
            assert second['reactor_character_id'] == visitor.id and second['spell_level'] == 1
            host_now = await request(client,f'{label}-host-cannot-see-second',url,headers)
            assert second['pending_reaction_id'] not in str(host_now)
            second_child = counter_choice(visitor,combat,second,'counterspell',spell_slot_level=3)
            await request(client,f'{label}-wrong-member-second',url+'/reaction',headers,second_child,status=403)
            assert await snapshot(db_session,push_battle,hold,observer,visitor) == second_snapshot and rolls == wave_dice

            first_key = f"reaction:{child['pending_reaction_id']}"
            data = read_gameplay_state(session)
            fingerprint = data.adjudication.combat_commands[first_key].fingerprint
            data.adjudication.combat_commands[first_key].fingerprint = '0' * 64
            write_gameplay_state(session,data)
            await db_session.commit()
            invalid = await snapshot(db_session,push_battle,hold,observer,visitor)
            await request(client,f'{label}-stale-prior-child',url+'/reaction',guest_headers,second_child,status=409)
            assert await snapshot(db_session,push_battle,hold,observer,visitor) == invalid and rolls == wave_dice
            data = read_gameplay_state(session)
            data.adjudication.combat_commands[first_key].fingerprint = fingerprint
            write_gameplay_state(session,data)
            await db_session.commit()

            result = await request(client,f'{label}-second-counter-choice',url+'/reaction',guest_headers,second_child)
            child_commands.append(('second',second_child,guest_headers,visitor.id))
            assert result['reaction_effect']['caster_id'] == 'backup' and result['reaction_effect']['counterspelled']
        assert not result.get('pending_counterspell') and not result.get('pending_movement')
        terminal = await request(client,f'{label}-terminal-wave',url+'/spell-confirm',headers,confirm)
    else:
        assert not facts['pending_counterspell'] and not facts['pending_movement']
        terminal = resumed

    assert not terminal.get('pending_counterspell') and not terminal.get('pending_movement')
    wave_target = wave_facts(terminal,sentinel)
    wave_roll = terminal['dice_detail']['base_roll']
    assert wave_roll == paid['dice_detail']['base_roll'] and wave_roll['rolls'] == [5,7]
    route = wave_target['forced_movement']
    assert route['path'] == [{'x':4,'y':5},{'x':5,'y':5}] and route['distance_ft'] == 10
    terminal_ready, = route['ready_action_results']
    assert terminal_ready['actor_id'] == hold.id and terminal_ready['target_id'] == 'target'
    assert terminal_ready['turn_state']['reaction_used'] and not terminal_ready.get('attack_result')
    detail = terminal_ready['dice_detail']
    assert [row['index'] for row in detail['missiles']] == [1,2,3]
    assert [row['target_id'] for row in detail['missiles']] == allocation
    damages = [0,4,0] if blocked or double else [4,4,4]
    assert [row['damage'] for row in detail['missiles']] == damages
    assert [bool(row.get('spell_blocked')) for row in detail['missiles']] == [not value for value in damages]
    assert terminal_ready['damage'] == sum(damages)
    assert detail['base_roll']['notation'] == '1d4+1' and detail['base_roll']['rolls'] == [3]
    assert detail['base_roll']['total'] == 4 and rolls == wave_dice+[(4,3)]
    effects = detail.get('enemy_shields') or []
    expected_effects = [('target',countered)] if has_slot else []
    if double:
        expected_effects.append(('backup',True))
    assert [(row['caster_id'],row['counterspelled']) for row in effects] == expected_effects
    assert all(row['slot_used']=='1st' and row['slot_level']==1 for row in effects)

    final = await snapshot(db_session,push_battle,hold,observer,visitor)
    observed_hp = {row['id']:row['hp_current'] for row in final['game']['enemies']}
    assert observed_hp == {'target':88 - damages[0] - damages[2],'backup':96}
    assert wave_target['hp_current'] == observed_hp['target'] and final['sentinel_hp'] == 94
    assert final['positions']['target'] == {'x':5,'y':5} and final['positions']['backup'] == backup_position
    assert final['caster_slots'] == {'1st':2} and final['ready_slots'] == {'1st':1} and not final['ready_hold']
    assert final['observer_slots'] == {'3rd':int(not countered)}
    assert final['visitor_slots'] == ({'3rd':0} if double else None)
    assert final['game']['enemies'][0]['spell_slots'] == {'1st':0}
    assert final['game']['enemies'][1]['spell_slots'] == ({'1st':0} if double else {})
    assert not movement_frame(combat,'target',0) and not read_gameplay_state(session).adjudication.instant_counter_windows
    capture(f'{label}-terminal',{'hp':observed_hp,'path':route['path'],'sentinel_hp':final['sentinel_hp'],
        'unmoved_position':backup_position,'dice':rolls,'darts':detail['missiles'],'shared_roll':detail['base_roll'],
        'shield_effects':effects,'observer_slots':final['observer_slots'],'visitor_slots':final['visitor_slots']})

    repeated = [('ready-declaration','/ready-action',declaration,headers,declared),
                ('wave-roll','/spell-roll',raw,headers,proposed),('wave-confirm','/spell-confirm',confirm,headers,terminal),
                ('release','/reaction',release,headers,None)]
    for name,command,user_headers,owner in child_commands:
        receipt = combat_receipt(session, f"reaction:{command['pending_reaction_id']}")
        assert receipt.actor_character_id == owner and receipt.fingerprint == combat_command_fingerprint(
            reaction_command_payload(ReactionRequest(**command)))
        repeated.append((name,'/reaction',command,user_headers,None))
    for name,endpoint,body,user_headers,expected in repeated:
        old = await request(client,f'{label}-terminal-{name}-first',url+endpoint,user_headers,body)
        assert not old.get('pending_counterspell') and not old.get('pending_movement')
        if expected is not None:
            assert old == expected
        else:
            assert wave_facts(old,sentinel)['forced_movement'] == route
        assert await request(client,f'{label}-terminal-{name}-again',url+endpoint,user_headers,body) == old
    assert await snapshot(db_session,push_battle,hold,observer,visitor) == final and rolls == wave_dice+[(4,3)]
