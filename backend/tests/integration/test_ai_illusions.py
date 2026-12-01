"""Native delegated spell turns use approved presentations and durable paid effects."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from schemas.gameplay import CreatureStatistics, FactVisibility, WorldEntity, WorldEvent, WorldPatch
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import calc_derived
from services.exploration_disguise_service import disguise_owner_key
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.improved_minor_illusion_learning_service import KEY, grant_for
from services.spell_source_policy_service import effective_spell_sources
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_combat_disguise import battle_action, enable, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_disguise import apparent, interaction, submit
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_ready_illusions import movement


pytestmark = pytest.mark.integration


async def setup(client, db, observers, *, feat=False, counters=False, illusion_grant=False):
    session,caster,visitor,owner,guest = observers
    await enable(db,caster)
    if illusion_grant:
        caster.level, caster.subclass = 2, 'Illusion'
        caster.cantrips = [name for name in caster.cantrips if name != 'Minor Illusion']
        grant = grant_for(caster, None, policy=effective_spell_sources(session, caster))
        caster.class_resources = {**(caster.class_resources or {}), KEY: grant}
        await db.commit()
    if feat:
        caster.known_spells = caster.prepared_spells = []
        caster.spell_slots = {}
        caster.ability_scores = {**caster.ability_scores,'cha':16}
        caster.feats = [{'name':'Magic Initiate','spellcasting_class':'Bard','spell':'Disguise Self',
            'cantrips':['Minor Illusion','Mage Hand']}]
        caster.class_resources = {**(caster.class_resources or {}),'magic_initiate_spell_uses_remaining':1}
    combat = await open_battle(client,db,observers)
    enemy = {**session.game_state['enemies'][0]}
    if counters:
        enemy.update(known_spells=['Counterspell'],prepared_spells=['Counterspell'],spell_slots={'3rd':1},
            conditions=[])
        visitor.char_class,visitor.level = 'Wizard',5
        visitor.derived = calc_derived(visitor.char_class,visitor.level,visitor.ability_scores)
        visitor.known_spells = visitor.prepared_spells = ['Counterspell']
        visitor.spell_slots = {'3rd':1}
    session.game_state = {**session.game_state,'enemies':[enemy]}
    combat.entity_positions = {**combat.entity_positions,enemy['id']:{'x':9,'y':5,'z':0}}
    set_character_control(session,caster,user_id=None,policy='automatic')
    await db.commit()
    return combat


async def prepare_ai_metamagic(db, caster, metamagic, *, points=1, silenced=False):
    caster.char_class, caster.level = 'Sorcerer', 3
    caster.ability_scores = {**caster.ability_scores, 'cha': 20}
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores)
    caster.class_resources = {**(caster.class_resources or {}),
        'metamagic_known': [metamagic, 'careful'], 'sorcery_points': points}
    if silenced:
        caster.conditions = ['silenced']
        caster.condition_durations = {'silenced': 5}
    await db.commit()


def pick(monkeypatch, presentation, *, tag=None, action='spell', trigger=None):
    seen = []

    async def reply(messages):
        raw = messages[-1].content.split('本轮候选行动（已经按策略优先级排列）：',1)[1].split('\n',1)[0]
        choices = json.loads(raw)
        seen.append(choices)
        options = [option for option in choices if option.get('presentation') == presentation
            and option.get('action_type') == action
            and (tag is None or option.get('payment') == tag)]
        assert len(options) == 1, choices
        # Only the candidate id has authority. Every additional field is ignored.
        return SimpleNamespace(content=json.dumps({'option_id':options[0]['option_id'],
            **({'trigger_id': trigger} if trigger is not None else {}),
            'trigger_square': {'x': 19, 'y': 11, 'z': 5},
            '_illusion_trigger': {'id': 'enters_square', 'target_id': 'invented'},
            'spell_level':9,'target_id':'invented','_illusion_placement':{'point':{'x':400,'y':-1}},
            '_disguise_cast':{'resource':'slot'},'_disguise_metamagic':'forged','sorcery_points_paid':0}))

    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=reply))
    monkeypatch.setattr('services.ai_combat_agent.get_llm',lambda **_:model)
    return model, seen


def command(combat):
    return {'combat_id':combat.id,'expected_turn_token':turn_token(combat)}


@pytest.mark.parametrize('mode, presentation, feat',[
    ('image','木椅图像',False),('sound','脚步声',False), ('combined','木椅图像与脚步声',False),
    ('disguise','一身旅行斗篷',False),('disguise','一套朴素的便装',True),
])
async def test_model_chooses_only_authorized_appearance_and_payment(
        client,db_session,two_observers,monkeypatch,mode,presentation,feat):
    session,caster,visitor,owner,guest = two_observers
    combat = await setup(client,db_session,two_observers,feat=feat,illusion_grant=mode == 'combined')
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model,seen = pick(monkeypatch,presentation,tag='魔法学徒次数' if feat else None)
    dice = dice_spy(monkeypatch)
    foreign = await client.post(route+'/ai-turn',headers=guest,json=request)
    assert foreign.status_code == 403 and not model.ainvoke.await_count
    outcome = await send(client,route+'/ai-turn',owner,request)
    result = outcome.json()
    assert result['damage'] == 0 and result['dice_result']['dice']['illusion_applied']
    assert (await send(client,route+'/ai-turn',owner,request)).json() == result
    assert model.ainvoke.await_count == 1 and not dice.call_count
    assert any(option.get('presentation') == presentation for option in seen[0])
    combined_offered = any(option.get('presentation') == '木椅图像与脚步声' for option in seen[0])
    assert combined_offered is (mode == 'combined')
    assert not any('_illusion_placement' in row or '_disguise_cast' in row for row in seen[0])
    assert not any(key in outcome.text for key in ('"ai_illusion_effect_id":','"illusion_placement":','"disguise_cast":'))
    for obj in (caster,session,combat):
        await db_session.refresh(obj)
    state = read_gameplay_state(session).adjudication
    assert get_turn_state(combat,caster.id)['action_used'] and combat.current_turn_index == 1
    view = await observe(client,session,visitor,guest)
    if mode == 'disguise':
        assert result['target_id'] == caster.id
        assert caster.appearance_description == '深蓝头巾，着灰袍'
        effect = state.disguises[caster.id]
        assert effect.appearance.outfit == ('plain' if feat else 'traveler') and effect.expires_at_tick == 600
        assert effect.spell_save_dc == (13 if feat else 15)
        assert presentation in view['visible_appearances'][0]['description']
        if feat:
            assert caster.spell_slots == {} and caster.class_resources['magic_initiate_spell_uses_remaining'] == 0
        else:
            assert caster.spell_slots == {'1st':1,'2nd':1}
    else:
        assert result['target_id'] is None and caster.spell_slots == {'1st':2,'2nd':1}
        effect, = state.narrative_cantrips.values()
        assert effect.illusion_mode == ('image' if mode == 'combined' else mode)
        assert effect.spell_save_dc == 15 and effect.expires_at_tick == 10
        assert effect.point.model_dump() == {'x':10,'y':5,'z':0}
        if mode == 'combined':
            assert view['observed_images'][0]['id'] == view['observed_sounds'][0]['id']
        else:
            assert view['observed_images' if mode == 'image' else 'observed_sounds']


@pytest.mark.parametrize('answer',['counterspell','decline'])
@pytest.mark.parametrize('extended', [False, True])
async def test_counterspell_recovery_keeps_paid_disguise_and_original_dc(
        client,db_session,two_observers,monkeypatch,answer,extended):
    session,caster,visitor,owner,guest = two_observers
    combat = await setup(client,db_session,two_observers,counters=True)
    route = f'/game/combat/{session.id}'
    request = command(combat)
    if extended:
        await prepare_ai_metamagic(db_session, caster, 'extended')
    tag = '1环法术位 · 延时法术 1 点' if extended else None
    model,_ = pick(monkeypatch,'一身旅行斗篷',tag=tag)
    waiting = await send(client,route+'/ai-turn',owner,request)
    assert waiting.json()['pending_counterspell'] and not waiting.json().get('reaction_prompt')
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert not read_gameplay_state(session).adjudication.disguises
    assert caster.spell_slots == {'1st':1,'2nd':1}
    if extended:
        assert caster.class_resources['sorcery_points'] == 0
    found = await prompt(client,session,visitor,guest)
    caster.ability_scores = {**caster.ability_scores,'int':6,'cha':6}
    caster.derived = calc_derived(caster.char_class,caster.level,caster.ability_scores)
    await db_session.commit()
    reaction = choice(visitor,combat,found,answer,spell_slot_level=3 if answer=='counterspell' else None)
    resolved = await send(client,route+'/reaction',guest,reaction)
    assert (await send(client,route+'/reaction',guest,reaction)).json() == resolved.json()
    if answer == 'decline':
        # The enemy counters after the observer passes. The observer can still answer that new spell.
        next_prompt = resolved.json()['reaction_prompt']
        assert next_prompt['caster_id'] == 'enemy-sentry'
        pass_counter = choice(visitor,combat,next_prompt,'decline')
        stopped = await send(client,route+'/reaction',guest,pass_counter)
        assert (await send(client,route+'/reaction',guest,pass_counter)).json() == stopped.json()
    final = await send(client,route+'/ai-turn',owner,request)
    assert not final.json().get('pending_counterspell') and model.ainvoke.await_count == 1
    assert (await send(client,route+'/ai-turn',owner,request)).json() == final.json()
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(visitor)
    state = read_gameplay_state(session).adjudication
    assert caster.spell_slots == {'1st':1,'2nd':1} and not state.instant_counter_windows
    if extended:
        assert caster.class_resources['sorcery_points'] == 0
    if answer=='counterspell':
        effect = state.disguises[caster.id]
        assert effect.spell_save_dc == 15
        assert effect.expires_at_tick == (1200 if extended else 600)
        assert visitor.spell_slots == {'3rd':0}
    else:
        assert not state.disguises
        assert visitor.spell_slots == {'3rd':1}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd':0}


@pytest.mark.parametrize('mode,presentation,feat', [
    ('image','木椅图像',False), ('sound','脚步声',False), ('combined','木椅图像与脚步声',False),
    ('disguise','一身旅行斗篷',False), ('disguise','一套朴素的便装',True),
])
async def test_delegated_ready_releases_on_movement_with_original_effect_and_cost(
        client,db_session,two_observers,monkeypatch,mode,presentation,feat):
    session,caster,visitor,owner,guest = two_observers
    combat = await setup(client,db_session,two_observers,feat=feat,illusion_grant=mode == 'combined')
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model,_ = pick(monkeypatch,presentation,tag='魔法学徒次数' if feat else None,action='ready_spell')
    dice = dice_spy(monkeypatch)
    first = await send(client,route+'/ai-turn',owner,request)
    result = first.json()
    assert result['action'] == 'ready_action' and result['concentration_started']
    assert result['ready_action']['target_id'] == visitor.id
    assert all(key not in first.text for key in ('ready_illusion_cast','illusion_placement','disguise_cast'))
    assert (await send(client,route+'/ai-turn',owner,request)).content == first.content
    assert (await client.post(route+'/ai-turn',headers=guest,json=request)).status_code == 403
    for item in (combat,session,caster):
        await db_session.refresh(item)
    hold = get_turn_state(combat,caster.id)['ready_action']
    dc = 13 if feat else 15
    assert hold['ready_illusion_cast']['dc'] == dc
    assert combat.turn_order[combat.current_turn_index]['character_id'] == visitor.id
    assert caster.concentration.startswith('准备法术:')
    assert not read_gameplay_state(session).adjudication.disguises
    assert not read_gameplay_state(session).adjudication.narrative_cantrips
    expected_slots = {} if feat else {'1st':1 if mode == 'disguise' else 2, '2nd':1}
    assert caster.spell_slots == expected_slots
    caster.ability_scores = {**caster.ability_scores, 'int':6,'cha':6}
    caster.derived = calc_derived(caster.char_class,caster.level,caster.ability_scores)
    await db_session.commit()
    move = movement(combat,visitor,3)
    applied = await send(client,route+'/move',guest,move)
    success, = applied.json()['ready_action_results']
    assert success['applied'] and not applied.json().get('reaction_prompt')
    assert (await send(client,route+'/move',guest,move)).json() == applied.json()
    for item in (combat,session,caster):
        await db_session.refresh(item)
    state = read_gameplay_state(session).adjudication
    if mode == 'disguise':
        effect = state.disguises[caster.id]
        assert success['target_id'] == caster.id
        assert effect.expires_at_tick == 600
    else:
        effect, = state.narrative_cantrips.values()
        assert effect.cast_id == hold['ready_illusion_cast']['id']
        assert effect.illusion_mode == ('image' if mode == 'combined' else mode) and effect.expires_at_tick == 10
        if mode == 'combined':
            assert effect.accompanying_sound_description == '一串脚步声'
    assert effect.spell_save_dc == dc
    assert caster.concentration is None and caster.spell_slots == expected_slots
    if feat:
        assert caster.class_resources['magic_initiate_spell_uses_remaining'] == 0
    assert get_turn_state(combat,caster.id)['reaction_used']
    assert model.ainvoke.await_count == 1 and not dice.call_count


@pytest.mark.parametrize('selected, start_x, bypass_x, end_x, handoff', [
    ('enters_reach', 3, 2, 4, False),
    ('leaves_reach', 4, None, 3, False),
    ('enters_square', 4, None, 1, False),
    ('enters_square', 4, None, 1, True),
    ('invented', 4, None, 3, False),
])
async def test_delegated_chooses_only_legal_ready_conditions(client, db_session, two_observers, monkeypatch,
        selected, start_x, bypass_x, end_x, handoff):
    from tests.integration.test_ready_illusions import waiting_choice
    from tests.integration.test_ready_trigger_choice import choice as ready_choice

    session, caster, visitor, owner, guest = two_observers
    combat = await setup(client, db_session, two_observers, illusion_grant=True)
    combat.entity_positions = {**combat.entity_positions, visitor.id: {'x': start_x, 'y': 5, 'z': 0}}
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    model, seen = pick(monkeypatch, '木椅图像与脚步声', action='ready_spell', trigger=selected)
    original_request = command(combat)
    prepared = await send(client, route+'/ai-turn', owner, original_request)
    assert prepared.json()['action'] == 'ready_action' and prepared.json()['concentration_started']
    assert (await send(client, route+'/ai-turn', owner, original_request)).content == prepared.content
    assert (await client.post(route+'/ai-turn', headers=guest, json=original_request)).status_code == 403
    menu = next(row['ready_triggers'] for row in seen[0]
        if row.get('presentation') == '木椅图像与脚步声' and row['action_type'] == 'ready_spell')
    expected_reach = 'enters_reach' if start_x == 3 else 'leaves_reach'
    assert {row['id'] for row in menu} == {'any_movement', expected_reach, 'enters_square', 'target_dodges'}
    assert all(set(row) == {'id', 'label'} for row in menu)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    hold = get_turn_state(combat, caster.id)['ready_action']
    expected = 'any_movement' if selected == 'invented' else selected
    assert hold['trigger_match'] == expected and hold['target_id'] == visitor.id
    if selected == 'enters_square':
        point = {'x': 3, 'y': 5, 'z': 0}
        assert hold['trigger_square'] == point
        assert hold['ready_declaration_origin']['payload']['trigger_square'] == point
    else:
        assert 'trigger_square' not in hold
    public = await client.get(route, headers=guest)
    assert 'trigger_square' not in public.text and '进入 (3, 5)' not in public.text
    assert not read_gameplay_state(session).adjudication.narrative_cantrips
    if handoff:
        set_character_control(session, caster, user_id=caster.user_id)
        await db_session.commit()
    if bypass_x is not None:
        bypassed = await send(client, route+'/move', guest, movement(combat, visitor, bypass_x))
        assert not bypassed.json()['ready_action_results'] and not bypassed.json()['pending_movement']
        await db_session.refresh(combat)
    entered = movement(combat, visitor, end_x)
    moved = await send(client, route+'/move', guest, entered)
    if handoff:
        assert moved.json()['pending_movement']
        await db_session.refresh(combat)
        assert combat.entity_positions[visitor.id]['x'] == 3
        found = await waiting_choice(client, route, owner, caster)
        req = ready_choice(caster, combat, found, 'ready_spell')
        assert (await client.post(route+'/reaction', headers=guest, json=req)).status_code == 403
        released = await send(client, route+'/reaction', owner, req)
        assert (await send(client, route+'/reaction', owner, req)).json() == released.json()
    resolved = await send(client, route+'/move', guest, entered)
    assert resolved.json()['ready_action_results'][0]['applied']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert effect.point.model_dump() == hold['illusion_placement']['point']
    assert effect.accompanying_sound_description and effect.spell_save_dc == 15
    assert combat.entity_positions[visitor.id]['x'] == end_x
    assert get_turn_state(combat, caster.id)['reaction_used']
    assert caster.spell_slots == {'1st': 2, '2nd': 1} and model.ainvoke.await_count == 1


async def test_stale_planned_square_never_pays_ready_cost(client, db_session, two_observers):
    from services.combat_ai_illusion_service import planned_illusion_triggers
    from services.combat_ai_ready_illusion_service import declare_ai_ready_illusion

    session, caster, visitor, _, _ = two_observers
    combat = await setup(client, db_session, two_observers)
    enemies = session.game_state['enemies']
    planned = planned_illusion_triggers(session, combat, caster, [caster, visitor, *enemies])
    square = next(row for row in planned if row['id'] == 'enters_square')
    point = square['trigger_square']
    combat.grid_data = {**combat.grid_data, f"{point['x']}_{point['y']}": 'wall'}
    decision = {'_planned': True, 'action_type': 'ready_spell', 'action_name': '易容术',
        'spell_level': 1, 'target_id': visitor.id,
        '_illusion_trigger': {key: value for key, value in square.items() if key != 'label'},
        '_disguise_cast': {'resource': 'slot', 'appearance': {'outfit': 'traveler', 'height_inches': 0, 'build': 'same'}}}
    result = await declare_ai_ready_illusion(db_session, session=session, combat=combat,
        caster=caster, enemies=enemies, decision=decision)
    assert result is None and caster.spell_slots == {'1st': 2, '2nd': 1}
    assert caster.concentration is None and not get_turn_state(combat, caster.id)['action_used']
    assert not get_turn_state(combat, caster.id).get('ready_action')


@pytest.mark.parametrize('protect',['counterspell','decline'])
@pytest.mark.parametrize('extended', [False, True])
async def test_delegated_ready_counterspell_settles_before_turn_advances(
        client,db_session,two_observers,monkeypatch,protect,extended):
    session,caster,visitor,owner,guest = two_observers
    combat = await setup(client,db_session,two_observers,counters=True)
    route = f'/game/combat/{session.id}'
    request = command(combat)
    if extended:
        await prepare_ai_metamagic(db_session, caster, 'extended')
    tag = '1环法术位 · 延时法术 1 点' if extended else None
    model,_ = pick(monkeypatch,'一身旅行斗篷',action='ready_spell',trigger='enters_square',tag=tag)
    pending = await send(client,route+'/ai-turn',owner,request)
    assert pending.json()['pending_counterspell'] and not pending.json().get('reaction_prompt')
    assert (await send(client,route+'/ai-turn',owner,request)).content == pending.content
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert combat.current_turn_index == 0 and caster.spell_slots == {'1st':1, '2nd':1}
    if extended:
        assert caster.class_resources['sorcery_points'] == 0
    first = await prompt(client,session,visitor,guest)
    passed = await send(client,route+'/reaction',guest,choice(visitor,combat,first,'decline'))
    next_prompt = passed.json()['reaction_prompt']
    assert next_prompt['caster_id'] == 'enemy-sentry'
    response = choice(visitor,combat,next_prompt,protect,spell_slot_level=3 if protect == 'counterspell' else None)
    final = await send(client,route+'/reaction',guest,response)
    assert (await send(client,route+'/reaction',guest,response)).json() == final.json()
    resumed = await send(client,route+'/ai-turn',owner,request)
    held = protect == 'counterspell'
    assert resumed.json()['dice_result']['counterspelled'] == (not held)
    assert resumed.json()['next_turn_index'] == 1 and not resumed.json()['pending_counterspell']
    assert bool(resumed.json().get('ready_action')) == held
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert not read_gameplay_state(session).adjudication.disguises
    assert bool(caster.concentration) == held and caster.spell_slots == {'1st':1, '2nd':1}
    assert model.ainvoke.await_count == 1
    if held:
        await db_session.refresh(combat)
        ready = get_turn_state(combat, caster.id)['ready_action']
        assert ready['trigger_match'] == 'enters_square'
        assert ready['trigger_square'] == {'x': 3, 'y': 5, 'z': 0}
        released = await send(client,route+'/move',guest,movement(combat,visitor,3))
        assert released.json()['ready_action_results'][0]['applied']
        await db_session.refresh(caster)
        assert caster.concentration is None and caster.spell_slots == {'1st':1, '2nd':1}
        await db_session.refresh(session)
        effect = read_gameplay_state(session).adjudication.disguises[caster.id]
        assert effect.expires_at_tick == (1200 if extended else 600)
        if extended:
            assert caster.class_resources['sorcery_points'] == 0


@pytest.mark.parametrize('enemy, ready', [(False, False), (False, True), (True, False), (True, True)])
async def test_subtle_ai_disguise_casts_in_silence_and_uses_no_counterspell(
        client, db_session, two_observers, monkeypatch, enemy, ready):
    session,caster,visitor,owner,guest = two_observers
    if enemy:
        combat,actor_id = await enemy_turn(client, db_session, two_observers, 'Disguise Self',
            counter=True, char_class='Sorcerer', level=5, conditions=['silenced'],
            condition_durations={'silenced': 5}, class_resources={'sorcery_points': 1, 'metamagic_known': ['subtle']})
    else:
        combat = await setup(client, db_session, two_observers, counters=True)
        actor_id = caster.id
        await prepare_ai_metamagic(db_session, caster, 'subtle', silenced=True)
    route = f'/game/combat/{session.id}'
    tag = f'{2 if enemy else 1}环法术位 · 精妙法术 1 点'
    model, choices = pick(monkeypatch, '一身旅行斗篷', tag=tag, action='ready_spell' if ready else 'spell')
    dice = dice_spy(monkeypatch)
    request = command(combat)
    initial = await send(client, route+'/ai-turn', owner, request)
    assert not initial.json().get('pending_counterspell')
    assert (await send(client, route+'/ai-turn', owner, request)).json() == initial.json()
    assert all(tag in row['payment'] for row in choices[0] if row.get('action_name') == '易容术')
    assert '_disguise_metamagic' not in initial.text and 'sorcery_points_paid' not in initial.text
    if not ready:
        assert '易容术' not in initial.text and initial.json().get('spell_result') is None
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    actor = session.game_state['enemies'][0] if enemy else caster
    resources = actor['class_resources'] if enemy else actor.class_resources
    assert resources['sorcery_points'] == 0
    if ready:
        assert not read_gameplay_state(session).adjudication.disguises
        held = get_turn_state(combat, actor_id)['ready_action']
        assert held['metamagic'] == 'subtle' and held['sorcery_points_paid'] == 1
        moved = await send(client, route+'/move', guest, movement(combat, visitor, 3))
        assert moved.json()['ready_action_results'] == []
        await db_session.refresh(session)
        await db_session.refresh(caster)
    public = await client.get(f'/game/sessions/{session.id}', headers=guest)
    assert public.status_code == 200 and '易容术' not in str(public.json()['logs'])
    effect = read_gameplay_state(session).adjudication.disguises[disguise_owner_key(actor, combat)]
    assert effect.expires_at_tick == 600 and effect.spell_save_dc == (17 if enemy else 15)
    assert model.ainvoke.await_count == 1 and dice.call_count == 0
    await db_session.refresh(visitor)
    assert visitor.spell_slots == {'3rd': 1}
    if enemy:
        saved = session.game_state['enemies'][0]
        assert saved['spell_slots'] == {'2nd': 0} and saved['class_resources']['sorcery_points'] == 0
        assert 'metamagic_known' not in public.json()['game_state']['enemies'][0].get('class_resources', {})
    else:
        assert caster.spell_slots == {'1st': 1, '2nd': 1} and caster.class_resources['sorcery_points'] == 0
        assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 1}


@pytest.mark.parametrize('available_points', [1, 2])
async def test_ai_quickened_disguise_keeps_action_for_dodge(
        client, db_session, two_observers, monkeypatch, available_points):
    session,caster,_,owner,_ = two_observers
    combat = await setup(client, db_session, two_observers)
    await prepare_ai_metamagic(db_session, caster, 'quickened', points=available_points)
    route = f'/game/combat/{session.id}'
    shown = []

    async def reply(messages):
        raw = messages[-1].content.split('本轮候选行动（已经按策略优先级排列）：', 1)[1].split('\n', 1)[0]
        choices = json.loads(raw)
        shown.append(choices)
        quickened = [row for row in choices if '瞬发法术' in row.get('payment', '')]
        assert all(row['action_type'] == 'spell' for row in quickened)
        if len(shown) == 1 and available_points == 2:
            selected = next(row for row in quickened if row['presentation'] == '一身旅行斗篷')
        else:
            assert not quickened
            selected = next(row for row in choices if row['action_type'] == 'dodge')
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id'], '_disguise_metamagic': 'extended'}))

    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=reply))
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: model)
    request = command(combat)
    result = await send(client, route+'/ai-turn', owner, request)
    replay = await client.post(route+'/ai-turn', headers=owner, json=request)
    if available_points == 2:
        assert replay.status_code == 200 and replay.json() == result.json()
    else:
        assert replay.status_code == 409
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    state = get_turn_state(combat, caster.id)
    assert state['action_used'] and state['dodging']
    assert state['bonus_action_used'] is (available_points == 2)
    assert caster.class_resources['sorcery_points'] == (0 if available_points == 2 else 1)
    assert caster.spell_slots == {'1st': 1 if available_points == 2 else 2, '2nd': 1}
    effects = read_gameplay_state(session).adjudication.disguises
    assert bool(effects) is (available_points == 2)
    if effects:
        assert effects[caster.id].expires_at_tick == 600
    assert model.ainvoke.await_count == (2 if available_points == 2 else 1)


async def test_countered_quickened_disguise_keeps_original_paid_bonus_and_main_action(
        client, db_session, two_observers, monkeypatch):
    session, _, reactor, owner, guest = two_observers
    combat, enemy_id = await enemy_turn(client, db_session, two_observers, 'Disguise Self',
        counter=True, char_class='Sorcerer', level=5,
        class_resources={'sorcery_points': 2, 'metamagic_known': ['quickened']})
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model, _ = pick(monkeypatch, '一身旅行斗篷', tag='2环法术位 · 瞬发法术 2 点')
    waiting = await send(client, route+'/ai-turn', owner, request)
    assert waiting.json()['pending_counterspell']
    await db_session.refresh(combat)
    await db_session.refresh(session)
    paid = get_turn_state(combat, enemy_id)
    assert paid['bonus_action_used'] and not paid['action_used']
    assert session.game_state['enemies'][0]['class_resources']['sorcery_points'] == 0
    found = await prompt(client, session, reactor, guest)
    answer = choice(reactor, combat, found, 'counterspell', spell_slot_level=3)
    countered = await send(client, route+'/reaction', guest, answer)
    assert countered.json()['dice_result']['dice']['counterspelled']
    assert (await send(client, route+'/reaction', guest, answer)).json() == countered.json()
    assert model.ainvoke.await_count == 1

    model, _ = pick(monkeypatch, None, action='dodge')
    completed = await send(client, route+'/ai-turn', owner, request)
    assert (await send(client, route+'/ai-turn', owner, request)).json() == completed.json()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(reactor)
    saved = get_turn_state(combat, enemy_id)
    enemy = session.game_state['enemies'][0]
    assert saved['bonus_action_used'] and saved['action_used'] and saved['dodging']
    assert enemy['spell_slots'] == {'2nd': 0} and enemy['class_resources']['sorcery_points'] == 0
    assert reactor.spell_slots == {'3rd': 0} and not read_gameplay_state(session).adjudication.disguises
    assert model.ainvoke.await_count == 1


async def test_delegated_image_ignores_unseen_trigger_and_keeps_original_point(
        client,db_session,two_observers,monkeypatch):
    session,caster,visitor,owner,guest = two_observers
    combat = await setup(client,db_session,two_observers)
    route = f'/game/combat/{session.id}'
    pick(monkeypatch,'木椅图像',action='ready_spell')
    await send(client,route+'/ai-turn',owner,command(combat))
    await db_session.refresh(combat)
    held = get_turn_state(combat,caster.id)['ready_action']
    visitor.conditions = ['invisible']
    await db_session.commit()
    unseen = await send(client,route+'/move',guest,movement(combat,visitor,3))
    assert not unseen.json().get('ready_action_results')
    await db_session.refresh(combat)
    assert get_turn_state(combat,caster.id)['ready_action'] == held
    assert not get_turn_state(combat,caster.id)['reaction_used']
    await db_session.refresh(session)
    assert not read_gameplay_state(session).adjudication.narrative_cantrips
    visitor.conditions = []
    await db_session.commit()
    shown = await send(client,route+'/move',guest,movement(combat,visitor,2))
    assert shown.json()['ready_action_results'][0]['applied']
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert effect.point.model_dump() == held['illusion_placement']['point']


async def test_closing_battle_closes_paid_delegated_ready_without_advancing(
        client,db_session,two_observers,monkeypatch):
    session,caster,visitor,owner,guest = two_observers
    combat = await setup(client,db_session,two_observers,counters=True)
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model,_ = pick(monkeypatch,'一身旅行斗篷',action='ready_spell')
    paid = await send(client,route+'/ai-turn',owner,request)
    assert paid.json()['pending_counterspell']
    found = await prompt(client,session,visitor,guest)
    first = choice(visitor,combat,found,'decline')
    await send(client,route+'/reaction',guest,first)
    manual_exit = await client.post(route+'/end',headers=owner,
        json={'request_id':str(uuid4()),'combat_id':str(combat.id)})
    assert manual_exit.status_code == 409
    assert (await send(client,route+'/ai-turn',owner,request)).json()['pending_counterspell']
    from services.long_casting_clock_service import finish_combat_clock
    for row in (caster, visitor, session, combat):
        await db_session.refresh(row)
    await finish_combat_clock(db_session,session,combat)
    await db_session.commit()
    for row in (caster,session,combat):
        await db_session.refresh(row)
    assert not session.combat_active and combat.current_turn_index == 0
    assert caster.concentration is None and caster.spell_slots == {'1st':1, '2nd':1}
    state = read_gameplay_state(session).adjudication
    assert not state.instant_counter_windows and not state.disguises
    closed = await send(client,route+'/ai-turn',owner,request)
    assert closed.json()['combat_over'] and not closed.json()['pending_counterspell']
    assert closed.json()['dice_result']['cancelled']
    assert (await send(client,route+'/ai-turn',owner,request)).content == closed.content
    assert model.ainvoke.await_count == 1



async def test_counterspell_resume_does_not_retarget_a_blocked_illusion(
        client,db_session,two_observers,monkeypatch):
    session,caster,visitor,owner,guest = two_observers
    combat = await setup(client,db_session,two_observers,counters=True)
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model,_ = pick(monkeypatch,'木椅图像')
    assert (await send(client,route+'/ai-turn',owner,request)).json()['pending_counterspell']
    original = await prompt(client,session,visitor,guest)
    passed = await send(client,route+'/reaction',guest,choice(visitor,combat,original,'decline'))
    counter = passed.json()['reaction_prompt']
    assert counter['caster_id'] == 'enemy-sentry'
    await db_session.refresh(combat)
    # Shadow the saved image square while leaving both Counterspell participants in sight.
    combat.grid_data = {**combat.grid_data,'10_5':'wall'}
    await db_session.commit()
    await send(client,route+'/reaction',guest,choice(visitor,combat,counter,spell_slot_level=3))
    result = (await send(client,route+'/ai-turn',owner,request)).json()
    assert result['dice_result']['dice']['cancelled'] and model.ainvoke.await_count == 1
    assert (await send(client,route+'/ai-turn',owner,request)).json() == result
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert not read_gameplay_state(session).adjudication.narrative_cantrips
    assert caster.spell_slots == {'1st':2,'2nd':1}


async def enemy_turn(client, db, observers, spell, *, counter=False, **stat_block):
    session, caster, visitor, _, _ = observers
    combat = await open_battle(client, db, observers)
    enemy = session.game_state['enemies'][0]
    enemy = {**enemy, 'char_class':'Wizard', 'appearance_description':'戴着铜面具',
        'known_spells':[spell], 'prepared_spells':[spell] if spell == 'Disguise Self' else [],
        'cantrips':[spell] if spell == 'Minor Illusion' else [],
        'spell_slots':{'2nd':1},
        'derived':{**(enemy.get('derived') or {}), 'spell_save_dc':17, 'spell_ability':'int'},
        'equipment':{'gear':['Component Pouch']}, 'conditions':[], **stat_block}
    if counter:
        visitor.char_class, visitor.level = 'Wizard', 5
        visitor.derived = calc_derived(visitor.char_class, visitor.level, visitor.ability_scores)
        visitor.known_spells = visitor.prepared_spells = ['Counterspell']
        visitor.spell_slots = {'3rd':1}
    session.game_state = {**session.game_state,'enemies':[enemy]}
    order = {row['character_id']:row for row in combat.turn_order}
    combat.turn_order = [order[enemy['id']], order[visitor.id], order[caster.id]]
    combat.entity_positions = {**combat.entity_positions,enemy['id']:{'x':8,'y':5,'z':0}}
    await db.commit()
    return combat, enemy['id']


@pytest.mark.parametrize('ready', [False, True])
async def test_at_will_enemy_disguise_uses_stat_block_without_a_slot(
        client,db_session,two_observers,monkeypatch,ready):
    session,_,visitor,owner,guest = two_observers
    combat,enemy_id = await enemy_turn(client,db_session,two_observers,'Disguise Self',
        spell_slots={},known_spells=[],prepared_spells=[],spellcasting_grants=[
            {'id':'archmage-disguise','source':'spellcasting','spell':'Disguise Self'}])
    route = f'/game/combat/{session.id}'
    model,_ = pick(monkeypatch,'一身旅行斗篷',tag='随意施放',action='ready_spell' if ready else 'spell')
    request = command(combat)
    original = await send(client,route+'/ai-turn',owner,request)
    assert (await send(client,route+'/ai-turn',owner,request)).content == original.content
    assert '_monster_spell_grant' not in original.text and 'archmage-disguise' not in original.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    if ready:
        assert not read_gameplay_state(session).adjudication.disguises
        released = await send(client,route+'/move',guest,movement(combat,visitor,3))
        assert released.json()['ready_action_results'][0]['applied']
        await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    effect = read_gameplay_state(session).adjudication.disguises[disguise_owner_key(enemy,combat)]
    assert effect.spell_level == 1 and effect.spell_save_dc == 17
    assert enemy['id'] == enemy_id and enemy['spell_slots'] == {}
    assert '_monster_spell_grant_spent' not in enemy
    assert model.ainvoke.await_count == 1


@pytest.mark.parametrize('ready', [False, True])
async def test_component_free_innate_cast_bypasses_silence_and_counterspell(
        client,db_session,two_observers,monkeypatch,ready):
    session,_,visitor,owner,guest = two_observers
    grant = {'id':'silent-disguise','source':'innate','spell':'易容术','save_dc':21,
        'uses_per_day':1,'level':2,'waived_components':['V','S']}
    combat,enemy_id = await enemy_turn(client,db_session,two_observers,'Disguise Self',counter=True,
        conditions=['silenced'],spell_slots={},known_spells=[],prepared_spells=[],spellcasting_grants=[grant])
    route = f'/game/combat/{session.id}'
    pick(monkeypatch,'一身旅行斗篷',tag='天生施法次数',action='ready_spell' if ready else 'spell')
    command_body = command(combat)
    cast = await send(client,route+'/ai-turn',owner,command_body)
    assert not cast.json().get('pending_counterspell') and cast.json()['next_turn_index'] == 1
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(visitor)
    assert visitor.spell_slots == {'3rd':1}
    if ready:
        move = movement(combat,visitor,3)
        result = await send(client,route+'/move',guest,move)
        released, = result.json()['ready_action_results']
        assert released['spell_level'] == 2 and released['applied']
        await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    effect = read_gameplay_state(session).adjudication.disguises[disguise_owner_key(enemy,combat)]
    assert enemy['id'] == enemy_id and enemy['spell_slots'] == {}
    assert enemy['_monster_spell_grant_spent'] == {'Disguise Self:silent-disguise':1}
    assert effect.spell_level == 2 and effect.spell_save_dc == 21
    assert not read_gameplay_state(session).adjudication.instant_counter_windows


@pytest.mark.parametrize('ready', [False, True])
async def test_perceptible_innate_cast_consumes_named_npc_use_when_countered(
        client,db_session,two_observers,monkeypatch,ready):
    from services.game_combat_setup_service import build_enemy_from_module
    from services.monster_spellcasting_service import available_monster_spell_grants
    from services.spell_service import spell_service

    session,_,visitor,owner,guest = two_observers
    grant = {'id':'chair-once','source':'innate','spell':'Minor Illusion',
        'uses_per_day':1,'waived_components':['M']}
    source_id = 'dreaming-guard'
    authored = {'id':source_id,'spell_save_dc':17,'spellcasting_grants':[grant]}
    assert 'spellcasting_grants' not in build_enemy_from_module(authored)
    replacement = build_enemy_from_module(authored,authored_physical=True)
    assert replacement['spellcasting_grants'][0]['level'] == 0
    combat,enemy_id = await enemy_turn(client,db_session,two_observers,'Minor Illusion',counter=True,
        source_monster_id=source_id,cantrips=[],known_spells=[],equipment={},spellcasting_grants=[grant])
    world = read_gameplay_state(session)
    world.world.entities[source_id] = WorldEntity(id=source_id,kind='npc',name='做梦的守卫')
    write_gameplay_state(session,world)
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model,_ = pick(monkeypatch,'木椅图像',tag='天生施法次数',action='ready_spell' if ready else 'spell')
    paid = await send(client,route+'/ai-turn',owner,request)
    assert paid.json()['pending_counterspell']
    found = await prompt(client,session,visitor,guest)
    assert found['caster_id'] == enemy_id and found['spell_level'] == 0
    answer = choice(visitor,combat,found,'counterspell',spell_slot_level=3)
    terminal = await send(client,route+'/reaction',guest,answer)
    assert (await send(client,route+'/reaction',guest,answer)).json() == terminal.json()
    result = await send(client,route+'/ai-turn',owner,request)
    assert (await send(client,route+'/ai-turn',owner,request)).content == result.content
    await db_session.refresh(session)
    await db_session.refresh(combat)
    state = read_gameplay_state(session).adjudication
    assert state.npc_spell_grant_spent[source_id] == {'Minor Illusion:chair-once':1}
    assert not state.narrative_cantrips
    enemy = session.game_state['enemies'][0]
    assert enemy['spell_slots'] == {'2nd':1}
    assert not get_turn_state(combat,enemy_id).get('ready_action')
    assert replacement['id'] != enemy_id
    session.game_state = {**session.game_state,'enemies':[replacement]}
    assert not available_monster_spell_grants(session,replacement,spell_service.get('次级幻象'))
    assert model.ainvoke.await_count == 1


async def test_authored_npc_long_rest_restores_paid_cast_via_the_world_clock(
        client, db_session, two_observers, sample_module, monkeypatch):
    from models import CombatState
    from sqlalchemy import select
    from services.game_combat_setup_service import init_combat
    from services.monster_spellcasting_service import SPENT_FIELD
    from services.world_state_service import advance_world_time

    session, caster, visitor, owner, guest = two_observers
    npc_id = 'dreaming-guard'
    grant = {'id':'one-disguise','source':'innate','spell':'Disguise Self','save_dc':19,
        'uses_per_day':1,'waived_components':['V','S']}
    stat_block = dict(source_monster_id=npc_id, known_spells=[], prepared_spells=[], spellcasting_grants=[grant])
    site = 'npc-inn'
    combat, _ = await enemy_turn(client, db_session, two_observers, 'Disguise Self', **stat_block)
    core = read_gameplay_state(session)
    core.world.entities[site] = WorldEntity(id=site, kind='location', name='长屋')
    core.world.entities[npc_id] = WorldEntity(id=npc_id, kind='npc', name='梦行者',
        location_id=site, statistics=CreatureStatistics(hp_current=13))
    core.world.events['npc-rest-start'] = WorldEvent(id='npc-rest-start', due_minute=1, description='DM_REST_START',
        visibility=FactVisibility(scope='dm'), npc_long_rest={'phase':'start','npc_id':npc_id})
    core.world.events['npc-rest-finish'] = WorldEvent(id='npc-rest-finish', due_minute=481, description='DM_REST_FINISH',
        visibility=FactVisibility(scope='dm'), npc_long_rest={'phase':'finish','npc_id':npc_id,'start_event_id':'npc-rest-start'})
    write_gameplay_state(session, core)
    await db_session.commit()

    route = f'/game/combat/{session.id}'
    model, _ = pick(monkeypatch, '一身旅行斗篷', tag='天生施法次数')
    first = await send(client, route+'/ai-turn', owner, command(combat))
    assert first.json()['dice_result']['dice']['illusion_applied']
    await send(client, route+'/end', owner, {'request_id':str(uuid4()),'combat_id':str(combat.id)})
    await db_session.refresh(session)
    assert not session.combat_active
    stale = session.game_state['enemies'][0]
    spent = {'Disguise Self:one-disguise':1}
    assert stale[SPENT_FIELD] == spent
    advance_world_time(session, 1, source_action_id='crossing-to-the-inn')
    await db_session.commit()

    rest_route = f'/game/sessions/{session.id}/rest'
    proposal = await send(client, rest_route, owner, {'request_id':'at-the-inn'})
    assert proposal.json()['status'] == 'awaiting_consent'
    await db_session.refresh(session)
    assert read_gameplay_state(session).adjudication.npc_spell_grant_spent[npc_id] == spent
    confirmation = {'proposal_id':'at-the-inn','request_id':'accept-the-rest'}
    complete = await send(client, rest_route, guest, confirmation)
    assert complete.json()['world_time_minutes'] == 481 and complete.json()['status'] == 'completed'
    await db_session.refresh(session)
    core = read_gameplay_state(session)
    assert core.adjudication.npc_last_long_rest_finished == {npc_id:481}
    assert not core.adjudication.npc_spell_grant_spent and not core.adjudication.npc_long_rests
    assert SPENT_FIELD not in session.game_state['enemies'][0]
    assert session.game_state['enemies'][0]['spell_slots'] == {'2nd':1}
    snapshot = await client.get(f'/game/sessions/{session.id}', headers=guest)
    assert snapshot.status_code == 200
    assert all(key not in snapshot.text for key in ('DM_REST_', 'npc_long_rest', 'npc-rest-', SPENT_FIELD))

    # A retained pre-rest roster must not shadow the verified ledger.
    sample_module.file_type = 'json'
    sample_module.parsed_content = {'authored_schema_version':1,'ruleset_id':'dnd5e-2014',
        'monsters':[{'id':npc_id,'name':'梦行者','hp':13,'spellcasting_grants':[grant]}]}
    await init_combat(session=session, initial_enemies=[{'monster_id':npc_id, 'name':'梦行者'}],
        characters=[caster, visitor], module=sample_module, db=db_session)
    combat = (await db_session.scalars(select(CombatState).where(CombatState.session_id == session.id))).one()
    enemy, = session.game_state['enemies']
    assert enemy['source_monster_id'] == npc_id and enemy['id'] != stale['id']
    session.game_state = {**session.game_state,'enemies':[{**enemy,SPENT_FIELD:spent}]}
    combat.turn_order = sorted(combat.turn_order, key=lambda row: row['character_id'] != enemy['id'])
    await db_session.commit()
    again = await send(client, route+'/ai-turn', owner, command(combat))
    assert again.json()['dice_result']['dice']['illusion_applied'] and model.ainvoke.await_count == 2
    await db_session.refresh(session)
    before = read_gameplay_state(session).adjudication
    assert before.npc_spell_grant_spent[npc_id] == spent
    assert (await send(client, rest_route, guest, confirmation)).json() == complete.json()
    await db_session.refresh(session)
    assert read_gameplay_state(session).adjudication.npc_spell_grant_spent[npc_id] == spent


@pytest.mark.parametrize('legacy', [False, True])
async def test_named_enemy_disguise_survives_exit_and_reentry(
        client, db_session, two_observers, sample_module, monkeypatch, combat_server_dice, legacy):
    from sqlalchemy import select
    from models import CombatState
    from services.game_combat_setup_service import init_combat
    from services.long_casting_clock_service import advance_clock_interval, world_tick
    from services.world_state_service import advance_world_time

    session, caster, visitor, owner, guest = two_observers
    location, identity = 'inn-yard', 'sentry'
    session.game_state = {**session.game_state, 'location_graph':{'current_location_id':location}}
    state = read_gameplay_state(session)
    state.world.physical_scene.location_id = location
    state.world.entities[location] = WorldEntity(id=location, kind='location', name='院落')
    write_gameplay_state(session, state)
    await db_session.commit()
    combat, enemy_id = await enemy_turn(client, db_session, two_observers, 'Disguise Self')
    state = read_gameplay_state(session)
    npc = state.world.entities[identity]
    npc.statistics = CreatureStatistics(hp_current=13)
    write_gameplay_state(session, state)
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    cast_request = command(combat)
    model, _ = pick(monkeypatch,'一身旅行斗篷')
    cast = await send(client, route+'/ai-turn', owner, cast_request)
    assert cast.json()['dice_result']['dice']['illusion_applied']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    state = read_gameplay_state(session)
    assert state.adjudication.combat_clock.contact_anchor.location_id == location
    world_key = disguise_owner_key(npc)
    saved = state.adjudication.disguises[world_key]
    assert saved.spell_save_dc == 17 and saved.expires_at_tick == 600
    if legacy:
        state.adjudication.disguises[disguise_owner_key(session.game_state['enemies'][0], combat)] = (
            state.adjudication.disguises.pop(world_key))
        write_gameplay_state(session, state)
        await db_session.commit()

    battlefield = SimpleNamespace(id=enemy_id)
    combat_server_dice(d20=[17])
    dice = dice_spy(monkeypatch)
    if not legacy:
        current = await observe(client, session, visitor, guest)
        inspect = battle_action(current, visitor, battlefield, 'examine')
        identified = await submit(client, session, guest, inspect)
        assert identified.json()['elapsed_seconds'] == 0
    untouched = await observe(client, session, caster, owner)
    assert apparent(untouched, battlefield)['description'] == '一身旅行斗篷'
    exit_request = {'request_id':str(uuid4()),'combat_id':str(combat.id)}
    ended = await send(client, route+'/end', owner, exit_request)
    assert (await send(client, route+'/end', owner, exit_request)).content == ended.content
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    assert not session.combat_active and set(state.adjudication.disguises) == {world_key}
    assert state.adjudication.disguises[world_key].cast_id == saved.cast_id
    assert state.world.physical_scene.positions[identity].model_dump() == {'x':8,'y':5,'z':0}

    untouched = await observe(client, session, caster, owner)
    assert apparent(untouched, npc)['description'] == '一身旅行斗篷'
    assert '铜面具' not in (await client.get(f'/game/sessions/{session.id}', headers=owner)).text
    current = await observe(client, session, visitor, guest)
    if legacy:
        assert apparent(current, npc)['description'] == '一身旅行斗篷'
        inspect = interaction(current, visitor, npc, 'examine')
        identified = await submit(client, session, guest, inspect)
        assert identified.json()['elapsed_seconds'] == 6
    assert identified.json()['investigation'] == {'dc':17,'d20':17,'total':17,'success':True}
    assert (await submit(client, session, guest, inspect)).content == identified.content
    assert sum(call.args == (1,20) for call in dice.call_args_list) == 1
    blocked = await client.post(f'/game/sessions/{session.id}/narrative-cantrip', headers=owner, json=inspect)
    assert blocked.status_code == 403
    known = apparent(await observe(client, session, visitor, guest), npc)
    assert known['discerned'] and known['description'] == '戴着铜面具'

    await db_session.refresh(session)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {'authored_schema_version':1,'ruleset_id':'dnd5e-2014',
        'monsters':[{'id':identity,'name':npc.name,'hp':13,'appearance_description':'戴着铜面具'}]}
    combat_server_dice(d20=[14,12,10])
    await init_combat(session=session, initial_enemies=[{'monster_id':identity,'name':npc.name}],
        characters=[caster, visitor], module=sample_module, db=db_session)
    next_battle = (await db_session.scalars(select(CombatState).where(CombatState.session_id == session.id))).one()
    current_enemy = session.game_state['enemies'][0]
    assert str(next_battle.id) != str(combat.id) and current_enemy['id'] != enemy_id
    await db_session.commit()
    rebound = SimpleNamespace(id=current_enemy['id'])
    first_view = await observe(client, session, caster, owner)
    second_view = await observe(client, session, visitor, guest)
    assert apparent(first_view, rebound)['description'] == '一身旅行斗篷'
    assert '铜面具' not in str(first_view)
    assert apparent(second_view, rebound)['description'] == '戴着铜面具'
    assert apparent(second_view, rebound)['discerned'] and model.ainvoke.await_count == 1
    await db_session.refresh(session)
    active = read_gameplay_state(session).adjudication.disguises[world_key]
    assert (active.cast_id, active.expires_at_tick, active.discerned_by) == (saved.cast_id, 600, [str(visitor.id)])
    advance_world_time(session, 59, source_action_id='before-disguise-expiry')
    while world_tick(session) < 599:
        await advance_clock_interval(db_session, session, 'disguise-last-minute')
    assert world_key in read_gameplay_state(session).adjudication.disguises
    await advance_clock_interval(db_session, session, 'disguise-deadline')
    assert world_tick(session) == 600 and not read_gameplay_state(session).adjudication.disguises
    await db_session.commit()
    expired = apparent(await observe(client, session, caster, owner), rebound)
    assert expired['description'] == '戴着铜面具' and not expired.get('discerned')


@pytest.mark.parametrize('block', ['dm', 'foreign_plane', 'wall', 'ambiguous', 'departure_at_action'])
async def test_exploration_npc_appearance_revalidates_world_presence_and_private_sight(
        client, db_session, two_observers, monkeypatch, block):
    from schemas.narrative_cantrip import DisguiseAppearance
    from schemas.physical_damage import TouchPosition
    from services.exploration_disguise_service import record_disguise

    session, _, observer, _, guest = two_observers
    target_id = 'quest-mage'
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    npc = WorldEntity(id=target_id, kind='npc', name='行商法师', location_id=scene.location_id,
        state={'current_plane':'ethereal'} if block == 'foreign_plane' else {},
        visibility=FactVisibility(scope='dm' if block == 'dm' else 'party'))
    scene.positions[target_id] = TouchPosition(x=8, y=5)
    if block == 'wall':
        scene.grid_data['7_5'] = 'wall'
    if block == 'ambiguous':
        session.game_state = {**session.game_state,'enemies':[
            {'id':actor_id,'source_monster_id':target_id,'hp_current':8} for actor_id in ('first','second')]}
    if block == 'departure_at_action':
        state.world.events['depart'] = WorldEvent(id='depart', due_minute=0, description='法师离开',
            effects=WorldPatch(entities=[npc.model_copy(update={'location_id':'away'})]))
    state.world.entities[target_id] = npc
    write_gameplay_state(session, state)
    record_disguise(session, disguise_owner_key(npc), 1, 19,
        DisguiseAppearance(height_inches=0, build='same', outfit='traveler'))
    await db_session.commit()

    view = await observe(client, session, observer, guest)
    command_body = interaction(view, observer, npc, 'examine')
    dice = dice_spy(monkeypatch)
    response = await client.post(f'/game/sessions/{session.id}/narrative-cantrip', headers=guest, json=command_body)
    if block == 'departure_at_action':
        assert apparent(view, npc)['description'] == '一身旅行斗篷'
        assert response.status_code == 200 and response.json()['status'] == 'interrupted'
        assert response.json()['elapsed_seconds'] == 0 and response.json()['world_tick'] == view['world_tick']
        projection = await observe(client, session, observer, guest)
        assert target_id not in {row['subject_id'] for row in projection.get('visible_appearances', [])}
    else:
        assert target_id not in {row['subject_id'] for row in view.get('visible_appearances', [])}
        assert response.status_code == 409
    assert not dice.call_count and 'investigation' not in response.json()
    await db_session.refresh(session)
    assert not read_gameplay_state(session).adjudication.disguises[disguise_owner_key(npc)].discerned_by


async def test_observable_innate_ready_uses_the_authored_fixed_level(
        client,db_session,two_observers,monkeypatch,combat_server_dice):
    session,_,visitor,owner,guest = two_observers
    grant = {'id':'greater-disguise','source':'innate','spell':'Disguise Self','level':4,
        'uses_per_day':1,'waived_components':['V']}
    combat,enemy_id = await enemy_turn(client,db_session,two_observers,'Disguise Self',counter=True,
        conditions=['silenced'],spell_slots={},known_spells=[],prepared_spells=[],spellcasting_grants=[grant])
    route = f'/game/combat/{session.id}'
    pick(monkeypatch,'一身旅行斗篷',tag='天生施法次数',action='ready_spell')
    request = command(combat)
    pending = await send(client,route+'/ai-turn',owner,request)
    assert pending.json()['pending_counterspell']
    found = await prompt(client,session,visitor,guest)
    assert found['spell_level'] == 4 and found['caster_id'] == enemy_id
    combat_server_dice(d20=[20])
    await send(client,route+'/reaction',guest,choice(visitor,combat,found,'counterspell',spell_slot_level=3))
    settled = await send(client,route+'/ai-turn',owner,request)
    assert settled.json()['next_turn_index'] == 1 and not settled.json()['pending_counterspell']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert not get_turn_state(combat,enemy_id).get('ready_action')
    assert session.game_state['enemies'][0]['spell_slots'] == {}
    assert session.game_state['enemies'][0]['_monster_spell_grant_spent'] == {'Disguise Self:greater-disguise':1}


@pytest.mark.parametrize('presentation, mode', [('木椅图像','image'), ('脚步声','sound')])
async def test_enemy_minor_illusion_uses_authored_dc_and_no_slot(
        client,db_session,two_observers,monkeypatch,presentation,mode):
    session,_,visitor,owner,guest = two_observers
    combat, enemy_id = await enemy_turn(client,db_session,two_observers,'Minor Illusion')
    route = f'/game/combat/{session.id}/ai-turn'
    model,_ = pick(monkeypatch,presentation)
    dice = dice_spy(monkeypatch)
    request = command(combat)
    assert (await client.post(route,headers=guest,json=request)).status_code == 403
    result = await send(client,route,owner,request)
    assert result.json()['actor_id'] == enemy_id and result.json()['target_id'] is None
    assert result.json()['dice_result']['dice']['illusion_applied']
    assert (await send(client,route,owner,request)).content == result.content
    assert model.ainvoke.await_count == 1 and not dice.call_count
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert (effect.caster_id, effect.spell_save_dc, effect.illusion_mode) == (enemy_id, 17, mode)
    assert session.game_state['enemies'][0]['spell_slots'] == {'2nd':1}
    view = await observe(client,session,visitor,guest)
    assert view['observed_images' if mode == 'image' else 'observed_sounds']
    assert 'dismissible_illusion_id' not in view


@pytest.mark.parametrize('variant,presentation,trigger_match',[
    ('image','木椅图像', None), ('sound','脚步声', None), ('disguise','一身旅行斗篷', None),
    ('image','木椅图像','enters_square'), ('disguise','一身旅行斗篷','enters_reach'),
])
async def test_enemy_ready_releases_with_frozen_dc_and_private_payment(
        client,db_session,two_observers,monkeypatch,variant,presentation,trigger_match):
    session,_,visitor,owner,guest = two_observers
    spell = 'Disguise Self' if variant == 'disguise' else 'Minor Illusion'
    source = 'ready-illusionist'
    combat, enemy_id = await enemy_turn(client,db_session,two_observers,spell,source_monster_id=source)
    if trigger_match == 'enters_reach':
        combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 2, 'y': 5, 'z': 0}}
    world = read_gameplay_state(session)
    world.world.entities[source] = WorldEntity(id=source,kind='npc',name='准备法师')
    write_gameplay_state(session,world)
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model,_ = pick(monkeypatch,presentation,action='ready_spell',trigger=trigger_match)
    dice = dice_spy(monkeypatch)
    declaration = await send(client,route+'/ai-turn',owner,request)
    assert declaration.json()['ready_action']['redacted']
    assert declaration.json()['next_turn_index'] == 1
    assert all(key not in declaration.text for key in ('ready_illusion_cast','ready_declaration_origin',
        'illusion_placement','disguise_cast','slots_remaining','2nd','trigger_square'))
    assert (await send(client,route+'/ai-turn',owner,request)).content == declaration.content
    assert (await client.post(route+'/ai-turn',headers=guest,json=request)).status_code == 403
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == visitor.id
    assert not read_gameplay_state(session).adjudication.narrative_cantrips
    assert not read_gameplay_state(session).adjudication.disguises
    enemy = session.game_state['enemies'][0]
    assert enemy['concentration'].startswith('准备法术:')
    slots = {'2nd':0 if variant == 'disguise' else 1}
    assert enemy['spell_slots'] == slots
    held = get_turn_state(combat,enemy_id)['ready_action']
    assert held['target_id'] == visitor.id
    assert held['ready_illusion_cast']['dc'] == 17
    assert held['trigger_match'] == (trigger_match or 'any_movement')
    if trigger_match == 'enters_square':
        assert held['trigger_square'] == {'x': 3, 'y': 5, 'z': 0}
    original_point = held.get('illusion_placement',{}).get('point')
    # The declared stats can change while the effect is still held.
    enemy = {**enemy,'derived':{**enemy['derived'],'spell_save_dc':24}}
    session.game_state = {**session.game_state,'enemies':[enemy]}
    await db_session.commit()
    move = movement(combat,visitor,3)
    finished = await send(client,route+'/move',guest,move)
    effect_result, = finished.json()['ready_action_results']
    assert effect_result['applied'] and effect_result['dice_detail']['illusion_applied']
    assert effect_result['target_id'] == (enemy_id if variant == 'disguise' else None)
    assert not finished.json().get('reaction_prompt')
    assert (await send(client,route+'/move',guest,move)).json() == finished.json()
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert get_turn_state(combat,enemy_id)['reaction_used']
    enemy = session.game_state['enemies'][0]
    assert enemy['spell_slots'] == slots and enemy['concentration'] is None
    effects = read_gameplay_state(session).adjudication
    assert effects.npc_spell_slots.get(source,{}) == (slots if variant == 'disguise' else {})
    view = await observe(client,session,visitor,guest)
    if variant == 'disguise':
        effect = effects.disguises[disguise_owner_key(enemy,combat)]
        assert effect.expires_at_tick == 600
        assert '旅行斗篷' in apparent(view,SimpleNamespace(id=enemy_id))['description']
    else:
        effect, = effects.narrative_cantrips.values()
        assert effect.point.model_dump() == original_point
        assert effect.illusion_mode == variant and effect.expires_at_tick == 10
        assert view['observed_images' if variant == 'image' else 'observed_sounds']
    assert effect.spell_save_dc == 17 and model.ainvoke.await_count == 1 and not dice.call_count


async def test_enemy_ready_ignores_unseen_movement_until_visible(
        client,db_session,two_observers,monkeypatch):
    session,_,visitor,owner,guest = two_observers
    combat,enemy_id = await enemy_turn(client,db_session,two_observers,'Minor Illusion')
    route = f'/game/combat/{session.id}'
    pick(monkeypatch,'脚步声',action='ready_spell')
    await send(client,route+'/ai-turn',owner,command(combat))
    await db_session.refresh(combat)
    visitor.conditions = ['invisible']
    await db_session.commit()
    ignored = await send(client,route+'/move',guest,movement(combat,visitor,3))
    assert not ignored.json().get('ready_action_results')
    await db_session.refresh(combat)
    assert get_turn_state(combat,enemy_id)['ready_action']
    assert not get_turn_state(combat,enemy_id)['reaction_used']
    visitor.conditions = []
    await db_session.commit()
    fired = await send(client,route+'/move',guest,movement(combat,visitor,2))
    assert fired.json()['ready_action_results'][0]['applied']
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert effect.illusion_mode == 'sound' and effect.caster_id == enemy_id


@pytest.mark.parametrize('answer',['decline','counterspell'])
async def test_enemy_ready_counterspell_settles_paid_hold_and_replays(
        client,db_session,two_observers,monkeypatch,answer):
    session,_,visitor,owner,guest = two_observers
    combat,enemy_id = await enemy_turn(client,db_session,two_observers,'Disguise Self',counter=True)
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model,_ = pick(monkeypatch,'一身旅行斗篷',action='ready_spell')
    pending = await send(client,route+'/ai-turn',owner,request)
    assert pending.json()['pending_counterspell'] and not pending.json().get('reaction_prompt')
    assert (await send(client,route+'/ai-turn',owner,request)).content == pending.content
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.current_turn_index == 0 and session.game_state['enemies'][0]['spell_slots'] == {'2nd':0}
    prompt_view = await prompt(client,session,visitor,guest)
    assert prompt_view['caster_id'] == enemy_id and prompt_view['spell_level'] == 2
    reaction = choice(visitor,combat,prompt_view,answer,spell_slot_level=3 if answer == 'counterspell' else None)
    result = await send(client,route+'/reaction',guest,reaction)
    assert (await send(client,route+'/reaction',guest,reaction)).json() == result.json()
    recovered = await send(client,route+'/ai-turn',owner,request)
    assert (await send(client,route+'/ai-turn',owner,request)).content == recovered.content
    succeeds = answer == 'decline'
    assert recovered.json()['next_turn_index'] == 1 and not recovered.json()['pending_counterspell']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    from services.ai_counterspell_service import identity
    from services.combat_command_service import combat_receipt
    saved = combat_receipt(session,identity(combat.id,request['expected_turn_token'])).response
    assert saved['dice_result']['counterspelled'] == (not succeeds)
    assert bool(get_turn_state(combat,enemy_id).get('ready_action')) == succeeds
    enemy = session.game_state['enemies'][0]
    assert bool(enemy['concentration']) == succeeds and enemy['spell_slots'] == {'2nd':0}
    assert not read_gameplay_state(session).adjudication.disguises
    assert model.ainvoke.await_count == 1


async def test_enemy_ready_hold_dissipates_if_its_reaction_countered_the_player(
        client,db_session,two_observers,monkeypatch):
    session,_,visitor,owner,guest = two_observers
    known = ['Disguise Self','Counterspell']
    combat,enemy_id = await enemy_turn(client,db_session,two_observers,'Disguise Self',counter=True,
        known_spells=known,prepared_spells=known,spell_slots={'2nd':1,'3rd':1})
    route = f'/game/combat/{session.id}'
    request = command(combat)
    pick(monkeypatch,'一身旅行斗篷',action='ready_spell')
    await send(client,route+'/ai-turn',owner,request)
    found = await prompt(client,session,visitor,guest)
    counter = choice(visitor,combat,found,'counterspell',spell_slot_level=3)
    await send(client,route+'/reaction',guest,counter)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    state = get_turn_state(combat,enemy_id)
    assert state['reaction_used'] and state['ready_action']
    assert session.game_state['enemies'][0]['spell_slots'] == {'2nd':0,'3rd':0}
    await db_session.refresh(visitor)
    visitor.conditions = ['invisible']
    await db_session.commit()
    hidden = await send(client,route+'/move',guest,movement(combat,visitor,3))
    assert not hidden.json().get('ready_action_results')
    await db_session.refresh(combat)
    assert get_turn_state(combat,enemy_id)['ready_action']
    visitor.conditions = []
    await db_session.commit()
    moved = await send(client,route+'/move',guest,movement(combat,visitor,2))
    failed, = moved.json()['ready_action_results']
    assert not failed['applied'] and failed['reaction_already_used']
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert not get_turn_state(combat,enemy_id).get('ready_action')
    assert session.game_state['enemies'][0]['concentration'] is None
    assert not read_gameplay_state(session).adjudication.disguises


@pytest.mark.parametrize('failure', ['private_snapshot','new_concentration'])
async def test_enemy_ready_rejects_changed_effect_or_replaced_hold(
        client,db_session,two_observers,monkeypatch,failure):
    session,_,visitor,owner,guest = two_observers
    combat,enemy_id = await enemy_turn(client,db_session,two_observers,'Disguise Self')
    route = f'/game/combat/{session.id}'
    pick(monkeypatch,'一身旅行斗篷',action='ready_spell')
    await send(client,route+'/ai-turn',owner,command(combat))
    await db_session.refresh(combat)
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    if failure == 'private_snapshot':
        state = get_turn_state(combat,enemy_id)
        ready = state['ready_action']
        state['ready_action'] = {**ready,'ready_illusion_cast':{**ready['ready_illusion_cast'],'dc':99}}
        save_turn_state(combat,enemy_id,state)
    else:
        from services.concentration_identity_service import record_concentration_transition
        enemy = {**enemy}
        record_concentration_transition(enemy,enemy['concentration'])
        session.game_state = {**session.game_state,'enemies':[enemy]}
    await db_session.commit()
    response = await send(client,route+'/move',guest,movement(combat,visitor,3))
    failed, = response.json()['ready_action_results']
    assert failed['applied'] is False
    await db_session.refresh(combat)
    await db_session.refresh(session)
    remaining = session.game_state['enemies'][0]
    assert remaining['spell_slots'] == {'2nd':0}
    assert bool(remaining['concentration']) == (failure == 'new_concentration')
    assert not get_turn_state(combat,enemy_id)['reaction_used']
    assert not read_gameplay_state(session).adjudication.disguises


@pytest.mark.parametrize('answer', ['decline','counterspell'])
async def test_enemy_disguise_paid_counterspell_and_private_investigation(
        client,db_session,two_observers,monkeypatch,combat_server_dice,answer):
    session,caster,visitor,owner,guest = two_observers
    combat, enemy_id = await enemy_turn(client,db_session,two_observers,'Disguise Self',counter=True)
    route = f'/game/combat/{session.id}'
    request = command(combat)
    subject = SimpleNamespace(id=enemy_id)
    assert apparent(await observe(client,session,visitor,guest),subject)['description'] == '戴着铜面具'
    model,_ = pick(monkeypatch,'一身旅行斗篷')
    pending = await send(client,route+'/ai-turn',owner,request)
    assert pending.json()['pending_counterspell']
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    assert enemy['spell_slots'] == {'2nd':0}
    assert not read_gameplay_state(session).adjudication.disguises
    found = await prompt(client,session,visitor,guest)
    assert found['caster_id'] == enemy_id and found['spell_level'] == 2
    enemy = {**enemy, 'derived':{**enemy['derived'],'spell_save_dc':24}}
    session.game_state = {**session.game_state,'enemies':[enemy]}
    await db_session.commit()
    reaction = choice(visitor,combat,found,answer,**({'spell_slot_level':3} if answer == 'counterspell' else {}))
    settled = await send(client,route+'/reaction',guest,reaction)
    assert (await send(client,route+'/reaction',guest,reaction)).json() == settled.json()
    result = await send(client,route+'/ai-turn',owner,request)
    assert (await send(client,route+'/ai-turn',owner,request)).content == result.content
    assert model.ainvoke.await_count == 1
    await db_session.refresh(session)
    effects = read_gameplay_state(session).adjudication.disguises
    assert session.game_state['enemies'][0]['spell_slots'] == {'2nd':0}
    if answer == 'counterspell':
        assert result.json()['dice_result']['dice']['counterspelled'] and not effects
        assert apparent(await observe(client,session,visitor,guest),subject)['description'] == '戴着铜面具'
        return
    effect = effects[disguise_owner_key(enemy, combat)]
    assert (effect.spell_level,effect.spell_save_dc,effect.expires_at_tick) == (2,17,600)
    assert result.json()['dice_result']['dice']['illusion_applied']
    view = await observe(client,session,visitor,guest)
    assert '旅行斗篷' in apparent(view,subject)['description']
    assert 'dismissible_disguise_id' not in view
    combat_server_dice(d20=[17])
    investigate = battle_action(view,visitor,subject,'examine')
    inspected = await submit(client,session,guest,investigate)
    assert inspected.json()['investigation'] == {'dc':17,'d20':17,'total':17,'success':True}
    assert (await submit(client,session,guest,investigate)).content == inspected.content
    assert apparent(await observe(client,session,visitor,guest),subject)['discerned']
    assert '旅行斗篷' in apparent(await observe(client,session,caster,owner),subject)['description']


async def test_enemy_disguise_respects_authored_visibility_and_optical_path(
        client,db_session,two_observers,monkeypatch):
    session,caster,visitor,owner,guest = two_observers
    combat, enemy_id = await enemy_turn(client,db_session,two_observers,'Disguise Self',source_monster_id='private-sentry')
    state = read_gameplay_state(session)
    location = state.world.physical_scene.location_id if state.world.physical_scene else None
    state.world.entities['private-sentry'] = WorldEntity(id='private-sentry',kind='npc',name='私人卫兵',
        location_id=location,visibility={'scope':'characters','character_ids':[visitor.id]})
    write_gameplay_state(session,state)
    await db_session.commit()
    pick(monkeypatch,'一套朴素的便装')
    await send(client,f'/game/combat/{session.id}/ai-turn',owner,command(combat))
    subject = SimpleNamespace(id=enemy_id)
    guest_view = await observe(client,session,visitor,guest)
    assert '便装' in apparent(guest_view,subject)['description']
    assert all(row['subject_id'] != enemy_id
        for row in (await observe(client,session,caster,owner)).get('visible_appearances',[]))
    await db_session.refresh(combat)
    combat.grid_data = {**combat.grid_data,'7_5':'wall'}
    await db_session.commit()
    blocked = await observe(client,session,visitor,guest)
    assert all(row['subject_id'] != enemy_id for row in blocked.get('visible_appearances',[]))
    examine = battle_action(guest_view,visitor,subject,'examine')
    response = await client.post(f'/game/sessions/{session.id}/narrative-cantrip',headers=guest,json=examine)
    assert response.status_code == 409
    await db_session.refresh(combat)
    assert not get_turn_state(combat,visitor.id).get('action_used')


@pytest.mark.parametrize('changes', [
    {'known_spells':[], 'prepared_spells':[]},
    {'prepared_spells':[], 'class_resources':{'_prepared_spells_confirmed':True}},
    {'spell_slots':{'2nd':0}},
    {'conditions':['silenced']},
    {'conditions':['gagged'], 'known_spells':[], 'prepared_spells':[], 'spellcasting_grants':[
        {'id':'no-gestures','source':'innate','spell':'Disguise Self','waived_components':['S']}]},
])
async def test_enemy_disguise_omits_candidates_that_cannot_be_cast(
        client,db_session,two_observers,monkeypatch,changes):
    session,_,_,owner,_ = two_observers
    combat,_ = await enemy_turn(client,db_session,two_observers,'Disguise Self',**changes)

    async def pick_dodge(messages):
        menu = json.loads(messages[-1].content.split('本轮候选行动（已经按策略优先级排列）：',1)[1].split('\n',1)[0])
        assert not any('presentation' in option for option in menu)
        selected = next(option for option in menu if option['action_type'] == 'dodge')
        return SimpleNamespace(content=json.dumps({'option_id':selected['option_id']}))

    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=pick_dodge))
    monkeypatch.setattr('services.ai_combat_agent.get_llm',lambda **_:model)
    await send(client,f'/game/combat/{session.id}/ai-turn',owner,command(combat))
    assert model.ainvoke.await_count == 1
    await db_session.refresh(session)
    assert not read_gameplay_state(session).adjudication.disguises
