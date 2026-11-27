
"""Ready pays for learned Subtle at the real declaration and releases once."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(client, db, battle, turn_intent, monkeypatch, *, shield=False, points=5, learned=True):
    session, caster, combat, headers, _, ward = battle
    url, _, planner = await setup_enemy_move(client, db, battle, turn_intent, monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Sorcerer', 'Draconic Bloodline', 5
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores, caster.subclass)
    caster.class_resources = {'sorcery_points': points, 'metamagic_known': ['subtle', 'quickened'] if learned else
        ['extended', 'quickened']}
    caster.known_spells, caster.prepared_spells = ['Magic Missile'], []
    caster.spell_slots = {'1st':3}
    caster.equipment = {}
    caster.conditions = ['silenced']
    caster.condition_durations = {'silenced':3}
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    spells = ['Counterspell', 'Shield'] if shield else ['Counterspell']
    wizard.update(char_class='Wizard', level=5, equipment={}, known_spells=spells,
        prepared_spells=spells, spell_slots={'1st':1,'3rd':1} if shield else {'3rd':1})
    ward.known_spells, ward.prepared_spells, ward.spell_slots = [], [], {}
    set_character_control(session, ward, user_id=session.user_id)
    session.game_state = {**session.game_state, 'enemies':enemies}
    await db.commit()
    request = await turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Magic Missile',
        'spell_level':1, 'metamagic':'subtle'})
    request.setdefault('request_id',str(uuid4()))
    return url, request, planner


async def post(client, url, headers, path, body, expected=200):
    result = await client.post(url + path, headers=headers, json=body)
    assert result.status_code == expected, (path, result.text)
    return result.json()


@pytest.mark.parametrize('mode', ['release', 'shield', 'decline'])
async def test_ready_subtle_magic_missile_releases_without_second_cast(client, db_session,
        shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, caster, combat, headers, _, _ = shield_battle
    url, request, planner = await setup(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
        shield=mode == 'shield')
    set_dice, rolls = recorded_dice
    set_dice(damage=[3])
    first = await post(client, url, headers, '/ready-action', request)
    assert not first['pending_save'] and first['ready_action']
    assert first['turn_state']['action_used'] and not first['turn_state']['reaction_used']
    assert first == await post(client, url, headers, '/ready-action', request)
    await post(client, url, headers, '/ready-action', {k:v for k,v in request.items() if k!='metamagic'}, 409)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    ts = get_turn_state(combat, caster.id)
    assert ready_spell_concentration_matches(ts['ready_action'], caster.concentration)
    assert caster.spell_slots == {'1st':2} and caster.class_resources['sorcery_points'] == 4
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 1 and rolls == []
    # Once the spell has been cast, subsequent release is a reaction, without a new component or point check.
    caster.class_resources = {**caster.class_resources, 'sorcery_points':0}
    await db_session.commit()
    for i in (1,2):
        advanced = await post(client, url, headers, '/end-turn', await combat_turn_intent(session.id))
        assert advanced['next_turn_index'] == i
    ai = await combat_turn_intent(session.id)
    ai = {key:ai[key] for key in ('combat_id','expected_turn_token')}
    moving = await post(client, url, headers, '/ai-turn', ai)
    trigger = moving['reaction_prompt']
    assert moving['pending_movement'] and trigger['trigger']=='readied_spell' and rolls==[]
    payload = ready_choice(caster, combat, trigger, 'decline' if mode=='decline' else 'ready_spell')
    if mode!='decline':
        payload['ready_spell_target_ids']=['target']*3
    resolved = await post(client, url, headers, '/reaction', payload)
    assert resolved == await post(client, url, headers, '/reaction', payload)
    for row in (session, caster, combat):
        await db_session.refresh(row)
    enemy=session.game_state['enemies'][0]
    assert enemy['hp_current'] == (88 if mode=='release' else 100)
    assert enemy['spell_slots']['3rd']==1 and planner.await_count==1
    assert rolls == ([(4,3)] if mode=='release' else [])
    if mode=='shield':
        assert enemy['spell_slots']['1st']==0 and 'shield_spell' in enemy['conditions']
    assert caster.class_resources['sorcery_points']==0 and caster.spell_slots=={'1st':2}
    if mode!='decline':
        assert caster.concentration is None
        assert get_turn_state(combat,caster.id).get('ready_action') is None


@pytest.mark.parametrize('mode', ['not-learned', 'no-points', 'quickened', 'nonspell'])
async def test_ready_subtle_rejects_unavailable_options_without_spending(client, db_session,
        shield_battle, combat_turn_intent, monkeypatch, mode):
    session, caster, combat, headers, _, _ = shield_battle
    url, body, _ = await setup(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
        points=0 if mode=='no-points' else 5, learned=mode!='not-learned')
    if mode=='quickened':
        body['metamagic']='quickened'
    elif mode=='nonspell':
        body.update(action_type='attack', spell_name=None, spell_level=0)
    response = await client.post(url + '/ready-action', headers=headers, json=body)
    assert response.status_code in (400,422), response.text
    for row in (session, caster, combat):
        await db_session.refresh(row)
    assert caster.class_resources['sorcery_points']==(0 if mode=='no-points' else 5)
    assert caster.spell_slots=={'1st':3} and caster.concentration is None
    assert not get_turn_state(combat, caster.id).get('action_used')
    assert session.game_state['enemies'][0]['spell_slots']=={'3rd':1}
