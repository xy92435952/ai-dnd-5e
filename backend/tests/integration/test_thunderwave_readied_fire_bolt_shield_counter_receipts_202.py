"""Native Thunderwave and held Fire Bolt retain the actual paid Shield parent."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.auth import create_token
from models import User
from api.combat.schemas import ReactionRequest, ReadyActionRequest, SpellConfirmRequest, SpellRollRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.combat_turn_state_service import save_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import saved, wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


WAVE_DICE = [(20,20),(20,1),(8,5),(8,7)]


async def mechanics_snapshot(db, battle, hold, observer):
    base = await saved(db, battle)
    await db.refresh(hold)
    await db.refresh(observer)
    return {**base,'hold_slots':deepcopy(hold.spell_slots),
        'observer_slots':deepcopy(observer.spell_slots),'hold_concentration':hold.concentration}


@pytest.mark.integration
@pytest.mark.parametrize('decision', ['decline', 'counterspell', 'exhausted'])
async def test_paid_thunderwave_keeps_original_saves_and_readied_fire_after_shield(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, monkeypatch, decision):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    label = f'wave-fire-{decision}'
    if directory := os.environ.get('C202_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    has_slot = decision != 'exhausted'
    slot = int(has_slot)
    blocked, countered = decision == 'decline', decision == 'counterspell'
    url = f'/game/combat/{session.id}'
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for character in (hold, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    hold.name = 'Readied Fire Wizard'
    hold.known_spells, hold.prepared_spells, hold.cantrips, hold.spell_slots = [], [], ['Fire Bolt'], {}
    observer.name = 'Counterspell Observer'
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(name='Displaced Shield Wizard', char_class='Wizard', level=5, size='Medium',
        equipment={}, class_resources={}, conditions=[], condition_durations={},
        ability_scores={'str':10,'dex':10,'con':10,'int':16,'wis':10,'cha':10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st':slot})
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies':enemies}
    combat.grid_data = {}
    combat.entity_positions = {caster.id:{'x':2,'y':5}, sentinel.id:{'x':3,'y':6}, 'target':{'x':3,'y':5},
        hold.id:{'x':6,'y':4}, observer.id:{'x':15,'y':17}}
    combat.turn_order = [*combat.turn_order,
        {'character_id':observer.id,'name':observer.name}, {'character_id':hold.id,'name':hold.name,'is_player':True}]
    combat.current_turn_index = len(combat.turn_order)-1
    await db_session.commit()

    # This player can see the first pushed cell at 60 ft without being able
    # to counter either initial allied cast at 65 ft.
    for acting in (caster, hold):
        distance = resolve_counterspell_eligibility(reactor=observer, caster_id=acting.id, combat=combat)
        assert distance['distance_ft'] == 65 and not distance['can_counterspell']
    rng, rolls = recorded_dice
    rng(d20=[20,1,10], damage=[5,7,3,4])
    declare = await combat_turn_intent(session.id, {'entity_id':hold.id,'action_type':'spell','target_id':'target',
        'trigger':'target_moves','trigger_match':'any_movement','spell_name':'Fire Bolt','spell_level':0})
    announced = await request(client, f'{label}-real-ready', url+'/ready-action', headers, declare)
    assert announced['turn_state']['action_used'] and not announced['turn_state']['reaction_used'] and not rolls
    await db_session.refresh(combat)
    await db_session.refresh(hold)
    assert ready_spell_concentration_matches(combat.turn_states[hold.id]['ready_action'], hold.concentration)
    end = await request(client, f'{label}-end-ready-turn', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert end['next_turn_index'] == 0
    await db_session.refresh(combat)

    raw = {**spell_body, 'expected_turn_token':turn_token(combat), 'request_id':str(uuid4()), 'area_face_offset_ft':5}
    prep = await request(client, f'{label}-native-spell-roll', url+'/spell-roll', headers, raw)
    assert not rolls
    confirm = {'pending_spell_id':prep['pending_spell_id']}
    paid = await request(client, f'{label}-original-confirm', url+'/spell-confirm', headers, confirm)
    pushed = wave_facts(paid, sentinel)
    assert paid['pending_movement'] and pushed['forced_movement']['distance_ft'] == 5
    frozen = await saved(db_session, push_battle)
    assert frozen['positions']['target'] == {'x':4,'y':5} and frozen['game']['enemies'][0]['hp_current'] == 88
    assert frozen['positions'][sentinel.id] == {'x':3,'y':6} and frozen['sentinel_hp'] == 94
    assert frozen['caster_slots'] == {'1st':2}
    assert rolls == [(20,20),(20,1),(8,5),(8,7)]
    frame = movement_frame(combat, 'target', 0)
    assert frame['kind'] == 'area_push' and frame['source']['caster_id'] == caster.id
    arrival = resolve_counterspell_eligibility(reactor=observer, caster_id='target', combat=combat)
    assert arrival['distance_ft'] == 60 and arrival['can_counterspell']
    assert enemy_shield_payment_choice(session,combat,frozen['game']['enemies'][0],
        {'d20':10,'hit':True,'target_ac':15,'attack_total':16}) == (('1st',1) if slot else None)

    board = await request(client, f'{label}-owned-fire-bolt', url, headers)
    prompt = board['turn_states'][hold.id]['pending_ready_trigger']
    assert prompt['trigger'] == 'readied_spell' and prompt['target_id'] == 'target'
    assert prompt['reactor_character_id'] == hold.id
    assert await request(client, f'{label}-exact-confirm-before-release', url+'/spell-confirm',headers,confirm) == paid
    release = ready_choice(hold,combat,prompt,'ready_spell')
    stage = await request(client, f'{label}-actual-ready-release',url+'/reaction',headers,release)
    current = await saved(db_session, push_battle)
    await db_session.refresh(hold)
    await db_session.refresh(observer)
    resumed = await request(client, f'{label}-original-confirm-after-release',url+'/spell-confirm',headers,confirm)
    resumed_target = wave_facts(resumed,sentinel)
    route = resumed_target['forced_movement']
    ready, = route['ready_action_results']
    attack = ready['attack_result']
    assert ready['actor_id'] == hold.id and ready['target_id'] == 'target'
    assert (attack['d20'],attack['attack_total']) == (10,16) and not attack['disadvantage']
    assert current['caster_slots'] == {'1st':2} and current['sentinel_hp'] == 94
    assert hold.concentration is None and observer.spell_slots == {'3rd':1}
    origins = [
        (f"ready:{declare['request_id']}",hold.id, ReadyActionRequest(**declare).model_dump(exclude_none=True)),
        (f"spell-roll:{raw['request_id']}",caster.id, SpellRollRequest(**raw).model_dump(
            exclude={'d20_value','second_d20_value','ray_targeting','spell_damage_type'})),
        (f"spell-confirm:{confirm['pending_spell_id']}",caster.id,SpellConfirmRequest(**confirm).model_dump(
            exclude={'damage_values','bardic_inspiration_roll'})),
        (f"reaction:{release['pending_reaction_id']}",hold.id,reaction_command_payload(ReactionRequest(**release))),
    ]
    source_fingerprints = {}
    for key,actor,payload in origins:
        receipt = combat_receipt(session,key)
        assert receipt.actor_character_id == actor and receipt.fingerprint == combat_command_fingerprint(payload)
        source_fingerprints[key] = receipt.fingerprint
    actual = current['game']['enemies'][0]
    facts = {'hp':actual['hp_current'],'enemy_slots':actual['spell_slots'],'position':current['positions']['target'],
        'spell_caster':frame['source']['caster_id'],'movement_family':frame['source']['kind'],'movement_path':route['path'],
        'fire_attack':attack,'fire_damage':ready.get('damage',0),'wave_damage':resumed_target['damage'],
        'sentinel_hp':current['sentinel_hp'],'caster_slots':current['caster_slots'],'observer_slots':observer.spell_slots,
        'pending_counterspell':stage.get('pending_counterspell',False),'pending_movement':stage.get('pending_movement',False),
        'dice':rolls,'source_fingerprints':source_fingerprints, 'observer_to_shield_ft':arrival['distance_ft']}
    capture(f'{label}-observed',facts)
    child = None
    if has_slot:
        assert facts['pending_counterspell'] and facts['pending_movement'], facts
        assert stage['pending_defense'] and not stage.get('pending_damage')
        assert facts['hp'] == 88 and facts['enemy_slots'] == {'1st':0} and facts['position'] == {'x':4,'y':5}
        assert facts['fire_damage'] == 0 and route['path'] == [{'x':4,'y':5}]
        assert rolls == WAVE_DICE + [(20,10)]
        paused = await mechanics_snapshot(db_session, push_battle, hold, observer)
        assert paused['turns'][hold.id]['reaction_used'] and paused['turns']['target']['reaction_used']
        assert paused['observer_slots'] == {'3rd':1} and not paused['turns'][observer.id]['reaction_used']
        ready_frame = paused['turns'][hold.id][FRAME]
        pending = ready_frame['context']['pending']
        assert ready_frame['target_id'] == 'target' and ready_frame['ready_action']['actor_id'] == hold.id
        assert (pending['attack_roll']['d20'],pending['attack_roll']['attack_total'],pending['attack_roll']['target_ac']) == (10,16,15)
        assert not pending.get('ray_damage') and not pending.get('ready_damage')
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'target' and window.cast_state['movement_owner_id'] == 'target'
        assert window.cast_state['parent_frame'] == ready_frame
        assert [(row.caster_id,row.side,row.spell_level) for row in window.stack] == [('target','enemy',1)]
        expected_release_key = f"reaction:{release['pending_reaction_id']}"
        assert ready_frame['ready_action']['_ready_release_origin']['key'] == expected_release_key
        assert not ready_frame['ready_action'].get('_ready_automatic_release')
        bound = {item['key']:combat_command_fingerprint(item['payload']) for item in window.cast_state['movement_receipts']}
        assert all(key in source_fingerprints and source_fingerprints[key] == fingerprint for key,fingerprint in bound.items())
        assert {entry.partition(':')[0] for entry in bound} >= {'spell-roll','spell-confirm','reaction'}
        capture(f'{label}-checkpoint', {**facts,'source_binding':bound,'ready_fire_original':pending['attack_roll']})

        assert resumed['pending_counterspell'] and resumed['pending_movement']
        assert await request(client, f'{label}-exact-confirm-at-shield', url+'/spell-confirm', headers,confirm) == resumed
        assert await request(client, f'{label}-exact-release-at-shield',url+'/reaction',headers,release) == stage
        shield_board = await request(client, f'{label}-shield-board', url, headers)
        for private in (FRAME,'movement_receipts','pending_movement_continuation'):
            assert private not in str(shield_board)
        shield_prompt = shield_board['turn_states'][observer.id]['pending_spell_reaction']
        assert shield_prompt['trigger'] == 'spell_cast' and shield_prompt['caster_id'] == 'target'
        assert shield_prompt['spell_level'] == 1 and [item['spell_slot_level'] for item in shield_prompt['options']] == [3]
        assert shield_board['entities']['target']['hp_current'] == 88
        assert shield_board['entities'][sentinel.id]['hp_current'] == 94
        child = counter_choice(observer,combat,shield_prompt,decision,
                               **({'spell_slot_level':3} if countered else {}))
        await request(client, f'{label}-wrong-npc-owner',url+'/reaction',headers,
                      {**child,'target_id':str(uuid4())},status=409)
        await request(client, f'{label}-wrong-window',url+'/reaction',headers,
                      {**child,'pending_reaction_id':str(uuid4())},status=409)
        if countered:
            guest = User(id=str(uuid4()), username=f'c202-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(guest)
            await db_session.commit()
            auth = {'Authorization':f'Bearer {create_token(guest.id, guest.username)}'}
            await request(client, f'{label}-unrelated-cannot-counter',url+'/reaction',auth,child,status=403)
        assert await mechanics_snapshot(db_session,push_battle,hold,observer) == paused
        assert rolls == WAVE_DICE + [(20,10)]

        if countered:
            for index,(key,_,_) in enumerate(origins):
                gameplay = read_gameplay_state(session)
                gameplay.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session,gameplay)
                await db_session.commit()
                stale = await mechanics_snapshot(db_session,push_battle,hold,observer)
                await request(client,f'{label}-stale-original-{index}',url+'/reaction',headers,child,status=409)
                assert await mechanics_snapshot(db_session,push_battle,hold,observer) == stale
                assert rolls == WAVE_DICE + [(20,10)]
                gameplay = read_gameplay_state(session)
                gameplay.adjudication.combat_commands[key].fingerprint = source_fingerprints[key]
                write_gameplay_state(session,gameplay)
                await db_session.commit()
            malformed = deepcopy(paused['turns'][hold.id])
            malformed[FRAME]['context']['pending']['attack_roll']['d20'] = 1
            save_turn_state(combat,hold.id,malformed)
            await db_session.commit()
            stale = await mechanics_snapshot(db_session,push_battle,hold,observer)
            await request(client,f'{label}-stale-original-d20',url+'/reaction',headers,child,status=409)
            assert await mechanics_snapshot(db_session,push_battle,hold,observer) == stale
            assert rolls == WAVE_DICE + [(20,10)]
            save_turn_state(combat,hold.id,paused['turns'][hold.id])
            await db_session.commit()
        chosen = await request(client,f'{label}-original-counterspell-choice',url+'/reaction',headers,child)
        assert not chosen.get('pending_counterspell') and not chosen.get('pending_movement')
        assert chosen['reaction_effect']['counterspelled'] is countered
        terminal = await request(client,f'{label}-terminal-confirm',url+'/spell-confirm',headers,confirm)
    else:
        assert not facts['pending_counterspell'] and not facts['pending_movement']
        terminal = resumed

    assert not terminal.get('pending_counterspell') and not terminal.get('pending_movement')
    npc_result = wave_facts(terminal,sentinel)
    wave_roll = terminal['dice_detail']['base_roll']
    assert wave_roll == paid['dice_detail']['base_roll']
    assert (wave_roll['notation'],wave_roll['rolls'],wave_roll['total']) == ('2d8',[5,7],12)
    assert npc_result['hp_current'] == (88 if blocked else 81) and npc_result['position'] == {'x':5,'y':5}
    push = npc_result['forced_movement']
    assert push['path'] == [{'x':4,'y':5},{'x':5,'y':5}] and push['distance_ft'] == 10
    terminal_ready, = push['ready_action_results']
    assert terminal_ready['actor_id'] == hold.id and terminal_ready['target_id'] == 'target'
    assert terminal_ready['turn_state']['reaction_used']
    original_attack = terminal_ready['attack_result']
    assert (original_attack['d20'],original_attack['attack_total'],original_attack['target_ac']) == (10,16,20 if blocked else 15)
    assert original_attack['hit'] is (not blocked)
    assert terminal_ready['damage'] == (0 if blocked else 7)
    if has_slot:
        effect = terminal_ready['reaction_effect']
        assert effect['caster_id'] == 'target' and effect['slot_used'] == '1st' and effect['slot_level'] == 1
        assert effect['source'] == 'enemy_ready_spell' and effect['counterspelled'] is countered
        assert effect['hit_blocked'] is blocked
        assert wave_facts(chosen,sentinel)['forced_movement'] == push
    final = await mechanics_snapshot(db_session,push_battle,hold,observer)
    assert final['game']['enemies'][0]['hp_current'] == (88 if blocked else 81)
    assert final['positions']['target'] == {'x':5,'y':5} and final['positions'][sentinel.id] == {'x':3,'y':6}
    assert final['sentinel_hp'] == 94 and final['caster_slots'] == {'1st':2}
    assert final['hold_slots'] == {} and final['observer_slots'] == {'3rd':int(not countered)}
    assert final['turns'][hold.id]['reaction_used'] and not final['hold_concentration']
    assert ('shield_spell' in final['game']['enemies'][0]['conditions']) is blocked
    assert final['game']['enemies'][0]['spell_slots'] == {'1st':0}
    assert final['turns'].get('target',{}).get('reaction_used',False) is has_slot
    assert not movement_frame(combat,'target',0) and not read_gameplay_state(session).adjudication.instant_counter_windows
    expected_dice = WAVE_DICE + [(20,10)] + ([] if blocked else [(10,3),(10,4)])
    assert rolls == expected_dice
    capture(f'{label}-terminal',{'hp':npc_result['hp_current'],'target_path':push['path'],'wave':wave_roll,
        'observer_slots':final['observer_slots'],'ready':terminal_ready,'dice':rolls})

    repeated = [('declared','/ready-action',declare,announced),('roll','/spell-roll',raw,prep),
                ('confirm','/spell-confirm',confirm,terminal),('release','/reaction',release,None)]
    if child:
        repeated.append(('counter-child','/reaction',child,chosen))
    for name,endpoint,body,expected in repeated:
        again = await request(client,f'{label}-exact-terminal-{name}-first',url+endpoint,headers,body)
        assert not again.get('pending_counterspell') and not again.get('pending_movement')
        if expected is not None:
            assert again == expected
        else:
            assert wave_facts(again,sentinel)['forced_movement'] == push
        assert await request(client,f'{label}-exact-terminal-{name}-again',url+endpoint,headers,body) == again
    assert await mechanics_snapshot(db_session,push_battle,hold,observer) == final and rolls == expected_dice
