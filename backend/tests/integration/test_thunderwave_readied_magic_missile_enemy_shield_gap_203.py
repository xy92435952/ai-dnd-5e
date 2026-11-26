"""Detect the missing NPC Shield on a genuinely readied Thunderwave-pushed dart target."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import ReactionRequest, ReadyActionRequest, SpellConfirmRequest, SpellRollRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import saved, wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slot', [1, 0], ids=['first-defender-shield', 'first-defender-exhausted-control'])
async def test_paid_thunderwave_pauses_for_first_npc_shield_before_any_prepared_dart(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, slot):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    label = f'wave-held-missile-slot-{slot}'
    url = f'/game/combat/{session.id}'
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for character in (hold, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    hold.name = 'Readied Missile Wizard'
    hold.known_spells = hold.prepared_spells = ['Magic Missile']
    hold.cantrips, hold.spell_slots = [], {'1st':2}
    observer.name = 'Counterspell Observer'
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd':1}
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
    backup = enemy_row('backup','Unmoved Dart Target',shield=False)
    enemies.append(backup)
    session.game_state = {**session.game_state,'enemies':enemies}
    combat.grid_data = {}
    combat.entity_positions = {caster.id:{'x':2,'y':5},sentinel.id:{'x':3,'y':6},'target':{'x':3,'y':5},
        hold.id:{'x':6,'y':4},observer.id:{'x':15,'y':17},'backup':{'x':9,'y':8}}
    combat.turn_order = [*combat.turn_order,{'character_id':'backup','name':backup['name'],'is_enemy':True},
        {'character_id':observer.id,'name':observer.name},{'character_id':hold.id,'name':hold.name,'is_player':True}]
    combat.current_turn_index = len(combat.turn_order)-1
    await db_session.commit()
    for acting in (caster,hold):
        distance = resolve_counterspell_eligibility(reactor=observer,caster_id=acting.id,combat=combat)
        assert distance['distance_ft'] == 65 and not distance['can_counterspell']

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
    assert before['positions']['target'] == {'x':4,'y':5} and before['positions']['backup'] == {'x':9,'y':8}
    assert [row['hp_current'] for row in before['game']['enemies']] == [88,100]
    assert before['sentinel_hp'] == 94 and before['caster_slots'] == {'1st':2}
    frame = movement_frame(combat,'target',0)
    assert frame['kind'] == 'area_push' and frame['source']['caster_id'] == caster.id
    near = resolve_counterspell_eligibility(reactor=observer,caster_id='target',combat=combat)
    assert near['distance_ft'] == 60 and near['can_counterspell']
    assert enemy_shield_payment_choice(session,combat,before['game']['enemies'][0],None,
                                       magic_missile=True) == (('1st',1) if slot else None)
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
    if slot:
        assert facts['pending_counterspell'] and facts['pending_movement'], facts
        assert facts['hp'] == {'target':88,'backup':100} and facts['slots']['target'] == {'1st':0}
        assert facts['position'] == {'x':4,'y':5} and rolls == wave_dice
    else:
        assert not facts['pending_counterspell'] and not facts['pending_movement']
        assert facts['hp'] == {'target':80,'backup':96} and facts['slots']['target'] == {'1st':0}
        assert facts['position'] == {'x':5,'y':5} and facts['path'] == [{'x':4,'y':5},{'x':5,'y':5}]
        assert facts['unmoved_position'] == {'x':9,'y':8}
        assert [(row['index'],row['target_id'],row['damage']) for row in facts['darts']] == [
            (1,'target',4),(2,'backup',4),(3,'target',4)]
        assert facts['shared_roll']['notation'] == '1d4+1' and facts['shared_roll']['total'] == 4
        assert rolls == wave_dice + [(4,3)]
        assert await request(client,f'{label}-exact-wave-terminal',url+'/spell-confirm',headers,confirm) == resumed
