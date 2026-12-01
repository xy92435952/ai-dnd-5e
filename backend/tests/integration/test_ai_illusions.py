"""Native delegated spell turns use approved presentations and durable paid effects."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_combat_disguise import enable, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt


pytestmark = pytest.mark.integration


async def setup(client, db, observers, *, feat=False, counters=False):
    session,caster,visitor,owner,guest = observers
    await enable(db,caster)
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


def pick(monkeypatch, presentation, *, tag=None):
    seen = []

    async def reply(messages):
        raw = messages[-1].content.split('本轮候选行动（已经按策略优先级排列）：',1)[1].split('\n',1)[0]
        choices = json.loads(raw)
        seen.append(choices)
        options = [option for option in choices if option.get('presentation') == presentation
            and (tag is None or option.get('payment') == tag)]
        assert len(options) == 1, choices
        # Only the candidate id has authority. Every additional field is ignored.
        return SimpleNamespace(content=json.dumps({'option_id':options[0]['option_id'],
            'spell_level':9,'target_id':'invented','_illusion_placement':{'point':{'x':400,'y':-1}},
            '_disguise_cast':{'resource':'slot'}}))

    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=reply))
    monkeypatch.setattr('services.ai_combat_agent.get_llm',lambda **_:model)
    return model, seen


def command(combat):
    return {'combat_id':combat.id,'expected_turn_token':turn_token(combat)}


@pytest.mark.parametrize('mode, presentation, feat',[
    ('image','木椅图像',False),('sound','脚步声',False),
    ('disguise','一身旅行斗篷',False),('disguise','一套朴素的便装',True),
])
async def test_model_chooses_only_authorized_appearance_and_payment(
        client,db_session,two_observers,monkeypatch,mode,presentation,feat):
    session,caster,visitor,owner,guest = two_observers
    combat = await setup(client,db_session,two_observers,feat=feat)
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
    assert any(option.get('presentation')==presentation for option in seen[0])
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
        assert effect.illusion_mode == mode and effect.spell_save_dc == 15 and effect.expires_at_tick == 10
        assert effect.point.model_dump() == {'x':10,'y':5,'z':0}
        assert view['observed_images' if mode=='image' else 'observed_sounds']


@pytest.mark.parametrize('answer',['counterspell','decline'])
async def test_counterspell_recovery_keeps_paid_disguise_and_original_dc(
        client,db_session,two_observers,monkeypatch,answer):
    session,caster,visitor,owner,guest = two_observers
    combat = await setup(client,db_session,two_observers,counters=True)
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model,_ = pick(monkeypatch,'一身旅行斗篷')
    waiting = await send(client,route+'/ai-turn',owner,request)
    assert waiting.json()['pending_counterspell'] and not waiting.json().get('reaction_prompt')
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert not read_gameplay_state(session).adjudication.disguises
    assert caster.spell_slots == {'1st':1,'2nd':1}
    found = await prompt(client,session,visitor,guest)
    caster.ability_scores = {**caster.ability_scores,'int':6}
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
    if answer=='counterspell':
        assert state.disguises[caster.id].spell_save_dc == 15
        assert visitor.spell_slots == {'3rd':0}
    else:
        assert not state.disguises
        assert visitor.spell_slots == {'3rd':1}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd':0}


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
