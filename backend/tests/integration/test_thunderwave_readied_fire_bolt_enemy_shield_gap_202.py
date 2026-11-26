"""Native Thunderwave pushes an enemy into a held Fire Bolt and its Shield window."""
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
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import saved, wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slot', [1, 0], ids=['prepared-shield', 'exhausted-shield-control'])
async def test_paid_thunderwave_stops_readied_fire_bolt_for_eligible_enemy_shield(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, slot):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    label = f'wave-readied-fire-slot-{slot}'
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
    if slot:
        assert facts['pending_counterspell'] and facts['pending_movement'], facts
        assert facts['hp'] == 88 and facts['enemy_slots'] == {'1st':0} and facts['position'] == {'x':4,'y':5}
        assert rolls == [(20,20),(20,1),(8,5),(8,7),(20,10)]
    else:
        assert not facts['pending_counterspell'] and not facts['pending_movement']
        assert facts['hp'] == 81 and facts['position'] == {'x':5,'y':5} and facts['enemy_slots'] == {'1st':0}
        assert facts['fire_damage'] == 7 and route['path'] == [{'x':4,'y':5},{'x':5,'y':5}]
        assert rolls == [(20,20),(20,1),(8,5),(8,7),(20,10),(10,3),(10,4)]
        old = await request(client,f'{label}-exact-original-confirm',url+'/spell-confirm',headers,confirm)
        assert old == resumed
