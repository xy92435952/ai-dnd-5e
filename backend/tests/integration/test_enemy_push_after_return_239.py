"""A paid NPC push can reach its ward after the original Banishment handoff."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from services.dnd_rules import calc_derived
from tests.integration.test_battle_master_trip import battle, trip_battle  # noqa: F401
from tests.integration.test_enemy_forced_hazard_absorb_239 import HAZARD, prepare_enemy, terminal_forced_move
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import refresh
from tests.integration.test_indomitable_hazards import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_paid_push_after_actual_banishment_return_binds_enemy_ward(
        client, db_session, trip_battle, recorded_dice, monkeypatch):
    session, combat, hero, headers, body, _ = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing']}
    observer, guest = await prepare_enemy(db_session, session, combat, hero, mode='counter', observer_x=10)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['concentration'] = 'Banishment'
    scores = dict(str=10, dex=10, con=10, int=10, wis=10, cha=10)
    traveler = Character(id=str(uuid4()), name='Returning traveler', session_id=session.id, user_id=hero.user_id,
        race='Human', char_class='Fighter', level=13, ability_scores=scores,
        derived={**calc_derived('Fighter', 13, scores), 'hp_max':100}, hp_current=100,
        class_resources={'native_plane':'astral','indomitable_remaining':1}, is_player=False)
    db_session.add(traveler)
    session.game_state = {**session.game_state, 'enemies': enemies,
        'companion_ids': [*(session.game_state.get('companion_ids') or []), traveler.id]}
    set_character_control(session, traveler, user_id=hero.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id':traveler.id,'is_enemy':False}]
    combat.entity_positions = {**combat.entity_positions, traveler.id: {'x':11,'y':8}}
    combat.grid_data = {**combat.grid_data, '11_8':deepcopy(HAZARD), '7_5':deepcopy(HAZARD)}
    await begin_banishment(db_session, session=session, combat=combat, caster_id='target',
        target_ids=[traveler.id], spell_level=4, cast_id='npc-push-return')
    await db_session.commit()

    queue, rolls = recorded_dice
    queue(d20=[19,1,1,1,1],damage=[3,3,3,5,5])
    url = f'/game/combat/{session.id}'
    hit = await request(client,'returning enemy push hit',url+'/attack-roll',headers,body)
    select = {**choice(hero,combat,hit['reaction_prompt'],'pushing_attack'), 'target_id':'target',
        'maneuver_distance_ft':15}
    await request(client,'returning enemy push accepted',url+'/reaction',headers,select)
    root = {'pending_attack_id':hit['pending_attack_id']}
    first = await request(client,'paid push and original return',url+'/damage-roll',headers,root)
    assert first['reaction_prompt']['reactor_character_id']==traveler.id
    await refresh(db_session,combat)
    assert combat.entity_positions['target']=={'x':6,'y':5}
    return_choice = choice(traveler,combat,first['reaction_prompt'],'decline')
    await request(client,'finish original return danger',url+'/reaction',headers,return_choice)
    opening = await request(client,'original root now waits at forced contact',url+'/damage-roll',headers,root)
    final = await terminal_forced_move(client,db_session,session=session,combat=combat,hero=hero,
        host=headers,url=url,endpoint='/damage-roll',root=root,root_key=f"damage:{root['pending_attack_id']}",
        opening=opening,rolls=rolls,original_rolls=[
            (20,19),(20,1),(6,3),(6,3),(10,3),(20,1),(6,5),(20,1),(6,5),(20,1)],
        mode='counter',observer=observer,guest=guest,body_damage=12,contact={'x':7,'y':5},monkeypatch=monkeypatch)
    await refresh(db_session,traveler,combat)
    assert traveler.hp_current==95 and combat.entity_positions[traveler.id]=={'x':11,'y':8}
    assert combat.entity_positions['target']=={'x':9,'y':5}
    assert final['target_new_hp']==83 and final['maneuver_effect']['hazards'][0]['final_damage']==5
    replay = await request(client,'return choice final replay',url+'/reaction',headers,return_choice)
    assert not replay['pending_counterspell'] and not replay['pending_movement']
    assert replay['maneuver_effect']['path']==final['maneuver_effect']['path']
