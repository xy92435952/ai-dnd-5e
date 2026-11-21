"""Focused native Blight damage-choice and concentration continuations."""
from copy import deepcopy

import pytest
from services.dnd_rules import calc_derived
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy, refresh  # noqa: F401
from tests.integration.test_blight_151_acceptance import blight_battle, assert_public, NAME  # noqa: F401

pytestmark = pytest.mark.integration


async def bard_target(db, battle, *, plant=False):
    session, caster, combat, headers, body, ward = battle
    ward.char_class, ward.subclass, ward.level = 'Bard', 'Lore', 5
    ward.race = 'Plant' if plant else 'Human'
    ward.ability_scores = {**ward.ability_scores, 'con':10, 'cha':18}
    ward.derived = {**calc_derived('Bard', 5, ward.ability_scores, subclass='Lore'), 'hp_max':100}
    ward.proficient_saves = ['dex','cha']
    ward.class_resources = {'bardic_inspiration_remaining':2}
    ward.known_spells = ward.prepared_spells = []
    ward.concentration = None
    body['target_ids'] = [ward.id]
    await db.commit()
    return session, caster, combat, headers, body, ward


async def prepare_confirm(client, battle):
    session, _, _, headers, body, _ = battle
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    assert_public(prepared.json())
    command = {'pending_spell_id':prepared.json()['pending_spell_id']}
    first = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert first.status_code == 200, first.text
    assert_public(first.json())
    return url, command, first


async def test_real_blight_damage_roll_opens_words_and_resumes_original_facts(
        client, db_session, blight_battle, combat_server_dice, monkeypatch):
    battle = await bard_target(db_session, blight_battle)
    session, caster, combat, headers, _, ward = battle
    ward.concentration = 'Bless'
    await db_session.commit()
    combat_server_dice(d20=[1,20], damage=[4,4,4,4,4,4,4,4,3])
    rolls = dice_spy(monkeypatch)
    url, command, waiting = await prepare_confirm(client, battle)
    assert waiting.json()['pending_defense'], waiting.text
    public = (await client.get(url, headers=headers)).json()
    prompt = public['turn_states'][ward.id]['pending_attack_reaction']
    assert [row['type'] for row in prompt['options']] == ['cutting_words_damage']
    await refresh(db_session, caster, ward, combat)
    assert ward.hp_current == 100 and caster.spell_slots['4th'] == 1
    original = deepcopy(combat.turn_states[caster.id]['pending_spell'])
    assert original['blight_target_facts']['branch'] == 'normal'
    assert original['single_damage']['raw_damage'] == 32
    ward.race = 'Plant'
    caster.ability_scores = {**caster.ability_scores,'int':30}
    caster.derived = {**caster.derived,'spell_save_dc':99}
    await db_session.commit()
    monkeypatch.setitem(SPELL_REGISTRY, NAME, {**SPELL_REGISTRY[NAME], 'damage_dice':'99d8','damage_type':'fire'})
    answer = {'character_id':ward.id,'combat_id':combat.id,'reaction_type':'cutting_words_damage',
        'pending_reaction_id':prompt['pending_reaction_id']}
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert_public(final.json())
    await refresh(db_session, caster, ward, session, combat)
    assert ward.hp_current == 71 and ward.concentration == 'Bless'
    assert ward.class_resources['bardic_inspiration_remaining'] == 1
    assert caster.spell_slots['4th'] == 1
    calls = [row.args for row in rolls.call_args_list]
    assert calls.count((1,8)) == 9 and calls.count((1,20)) == 2
    parent = await client.post(url+'/spell-confirm',headers=headers,json=command)
    assert parent.status_code == 200 and parent.json()['damage'] == 29, parent.text
    assert_public(parent.json())
    snapshot = deepcopy((session.game_state,session.combat_revision,combat.turn_states,ward.hp_current,ward.class_resources))
    replay = await client.post(url+'/reaction',headers=headers,json=answer)
    assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
    await refresh(db_session, session,combat,ward)
    assert snapshot == (session.game_state,session.combat_revision,combat.turn_states,ward.hp_current,ward.class_resources)
    assert calls == [row.args for row in rolls.call_args_list]
    assert not (await client.get(url,headers=headers)).json()['reaction_pending']


async def test_plant_fixed_positive_damage_does_not_offer_eligible_bards_words(
        client, db_session, blight_battle, combat_server_dice, monkeypatch):
    battle = await bard_target(db_session, blight_battle, plant=True)
    session, caster, combat, headers, _, ward = battle
    combat_server_dice(d20=[20,20],damage=[1])
    rolls = dice_spy(monkeypatch)
    url, command, final = await prepare_confirm(client,battle)
    assert not final.json().get('pending_defense') and final.json()['damage'] == 32, final.text
    await refresh(db_session,caster,ward,combat)
    assert ward.hp_current == 68 and ward.class_resources['bardic_inspiration_remaining'] == 2
    assert not combat.turn_states.get(ward.id,{}).get('reaction_used')
    assert caster.spell_slots['4th'] == 1
    assert [row.args for row in rolls.call_args_list] == [(1,20),(1,20)]
    detail = final.json()['dice_result']['dice']
    assert detail['fixed_damage'] is True and detail['damage_roll_available'] is False
    assert detail['maximum_damage'] == 64 and 'base_roll' not in detail
    assert (await client.post(url+'/spell-confirm',headers=headers,json=command)).json() == final.json()
    assert not (await client.get(url,headers=headers)).json()['reaction_pending']


async def test_plant_injury_concentration_choice_keeps_original_maximum_and_never_damages_twice(
        client,db_session,blight_battle,combat_server_dice,monkeypatch):
    session,caster,combat,headers,body,ward = blight_battle
    ward.char_class,ward.subclass,ward.level,ward.race = 'Fighter',None,13,'Plant'
    ward.ability_scores = {**ward.ability_scores,'con':10}
    ward.derived = {**calc_derived('Fighter',13,ward.ability_scores),'hp_max':100}
    ward.proficient_saves = ['str','con']
    ward.class_resources = {'indomitable_remaining':2}
    ward.known_spells = ward.prepared_spells = []
    ward.concentration = 'Bless'
    body['target_ids'] = [ward.id]
    await db_session.commit()
    combat_server_dice(d20=[20,20,1],damage=[1])
    rolls = dice_spy(monkeypatch)
    url,command,waiting = await prepare_confirm(client,blight_battle)
    assert waiting.json().get('pending_concentration'),waiting.text
    await refresh(db_session,ward,combat,caster)
    assert ward.hp_current == 68 and caster.spell_slots['4th'] == 1
    pending = deepcopy(combat.turn_states[caster.id]['pending_spell'])
    assert pending['blight_target_facts']['branch'] == 'plant'
    assert pending['single_damage']['raw_damage'] == 64
    prompt = (await client.get(url,headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    ward.race = 'Construct'
    await db_session.commit()
    monkeypatch.setitem(SPELL_REGISTRY,NAME,{**SPELL_REGISTRY[NAME],'damage_dice':'99d8','damage_type':'fire'})
    answer = {'character_id':ward.id,'combat_id':combat.id,'reaction_type':'decline',
        'pending_reaction_id':prompt['pending_reaction_id']}
    final = await client.post(url+'/reaction',headers=headers,json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'),final.text
    assert_public(final.json())
    await refresh(db_session,ward,caster,session,combat)
    assert ward.hp_current == 68 and ward.concentration is None
    assert ward.class_resources['indomitable_remaining'] == 2 and caster.spell_slots['4th'] == 1
    calls = [row.args for row in rolls.call_args_list]
    assert calls == [(1,20),(1,20),(1,20)]
    snapshot = deepcopy((session.game_state,session.combat_revision,combat.turn_states,ward.hp_current))
    parent = await client.post(url+'/spell-confirm',headers=headers,json=command)
    assert parent.status_code == 200 and parent.json()['damage'] == 32,parent.text
    assert (await client.post(url+'/reaction',headers=headers,json=answer)).status_code == 200
    await refresh(db_session,ward,session,combat)
    assert snapshot == (session.game_state,session.combat_revision,combat.turn_states,ward.hp_current)
    assert calls == [row.args for row in rolls.call_args_list]
    assert not (await client.get(url,headers=headers)).json()['reaction_pending']


async def test_initial_blight_save_receipt_finishes_after_later_concentration_choice(
        client, db_session, blight_battle, combat_server_dice, monkeypatch):
    session,caster,combat,headers,body,ward = blight_battle
    ward.char_class,ward.subclass,ward.level,ward.race = 'Fighter',None,13,'Plant'
    ward.ability_scores = {**ward.ability_scores,'con':10}
    ward.derived = {**calc_derived('Fighter',13,ward.ability_scores),'hp_max':100}
    ward.proficient_saves = ['str','con']
    ward.class_resources = {'indomitable_remaining':2}
    ward.known_spells = ward.prepared_spells = []
    ward.concentration = 'Bless'
    body['target_ids'] = [ward.id]
    await db_session.commit()
    combat_server_dice(d20=[1,20,1],damage=[1])
    rolls = dice_spy(monkeypatch)
    url,command,waiting = await prepare_confirm(client,blight_battle)
    assert waiting.json()['pending_save'] and not waiting.json()['pending_concentration'],waiting.text
    await refresh(db_session,ward,caster)
    original_dc = caster.derived['spell_save_dc']
    assert ward.hp_current == 100
    choices=[]
    for index in range(2):
        prompt=(await client.get(url,headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
        answer={'character_id':ward.id,'combat_id':combat.id,'reaction_type':'decline',
            'pending_reaction_id':prompt['pending_reaction_id']}
        result=await client.post(url+'/reaction',headers=headers,json=answer)
        assert result.status_code == 200,result.text
        choices.append(answer)
        if index == 0:
            assert result.json()['pending_concentration'],result.text
            await db_session.refresh(ward)
            assert ward.hp_current == 36
    assert not result.json()['pending_save']
    await refresh(db_session,ward,caster,session,combat)
    assert ward.hp_current == 36 and ward.concentration is None
    assert ward.class_resources['indomitable_remaining'] == 2 and caster.spell_slots['4th'] == 1
    calls=[call.args for call in rolls.call_args_list]
    assert calls == [(1,20),(1,20),(1,20)]
    frozen=deepcopy((session.game_state,session.combat_revision,combat.turn_states,ward.hp_current))
    first=await client.post(url+'/reaction',headers=headers,json=choices[0])
    assert first.status_code == 200 and not first.json()['pending_save'] and not first.json()['pending_concentration'],first.text
    original_save=first.json()['reaction_effect']['save']
    assert original_save['d20'] == 1 and original_save['dc'] == original_dc and original_save['disadvantage']
    assert_public(first.json())
    last=await client.post(url+'/reaction',headers=headers,json=choices[1])
    assert last.status_code == 200 and not last.json()['pending_save'],last.text
    parent=await client.post(url+'/spell-confirm',headers=headers,json=command)
    assert parent.status_code == 200 and parent.json()['damage'] == 64,parent.text
    await refresh(db_session,ward,session,combat)
    assert frozen == (session.game_state,session.combat_revision,combat.turn_states,ward.hp_current)
    assert calls == [call.args for call in rolls.call_args_list]
