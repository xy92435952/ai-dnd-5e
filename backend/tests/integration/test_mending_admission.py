"""Learn the production spell through HTTP, then use its real minute executor."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.spell_service import spell_service
from services.rule_support_service import spell_admission_error
from tests.integration.test_third_caster_endpoints import created_knight, _prepare_battle  # noqa: F401
from tests.integration.test_mending_executor import equip, broken, world_tick
from tests.integration.test_long_casting_player import view, body, post

pytestmark = pytest.mark.integration
SID = '5e_2014:spell:mending'


def test_catalog_exposes_minute_object_spell_and_blocks_instant_executor():
    spell = next((s for s in spell_service.get_all() if s.get('name_en') == 'Mending'), None)
    assert spell is not None
    assert (spell['level'], spell['school'], spell['casting_time'], spell['range'], spell['concentration']) == (0, '变化', '1 minute', 1, False)
    assert spell['identity']['spell_id'] == SID
    assert spell['support']['combat_mode'] == 'long_casting'
    assert '修复术' in spell_admission_error(spell['name'], spell)
    assert set(spell['classes']) == {'Bard', 'Cleric', 'Druid', 'Sorcerer', 'Wizard'}


@pytest.mark.parametrize('name', ['修复术', 'Mending', SID])
async def test_learn_from_catalog_then_repair_once(client, db_session, created_knight, sample_session, name):
    _, headers, payload = created_knight
    result = await client.post('/characters/create', headers=headers,
        json={**payload, 'cantrips': [name, 'Fire Bolt']})
    assert result.status_code == 200, result.text
    hero = await db_session.get(Character, result.json()['id'])
    learned = deepcopy((hero.cantrips, hero.class_resources, hero.spell_slots, hero.char_class, hero.subclass))
    assert hero.cantrips == ['修复术', '火焰射线']
    assert hero.class_resources['third_caster_unrestricted_spells'] == ['护盾']
    hero.session_id = sample_session.id
    sample_session.player_character_id = hero.id
    # Install only a trusted damaged item and materials; keep HTTP-created learning/resources.
    holder = type('EquipmentFixture', (), {'ability_scores': hero.ability_scores})()
    equip(holder)
    hero.equipment = holder.equipment
    await db_session.commit()
    state = await view(client, sample_session, hero, headers)
    assert state['known'] and not state['start_disabled_reason']
    request = body(hero, state, spell_name=name, target={'item_id': 'key-1', 'break_id': 'split'})
    first = await post(client, sample_session, headers, 'start', request)
    for _ in range(9):
        state = await view(client, sample_session, hero, headers)
        final = await post(client, sample_session, headers, 'continue', body(hero, state, casting_id=first['casting_id']))
    assert final['phase'] == 'completed'
    assert (await post(client, sample_session, headers, 'start', request))['phase'] == 'completed'
    await db_session.refresh(hero); await db_session.refresh(sample_session)
    assert world_tick(sample_session) == 10 and broken(hero)[0]['repaired'] and not broken(hero)[1]['repaired']
    assert (hero.cantrips, {key: hero.class_resources[key] for key in learned[1]},
        hero.spell_slots, hero.char_class, hero.subclass) == learned
    assert set(hero.class_resources) - set(learned[1]) <= {'_concentration_instance'}
    assert hero.concentration is None
    assert hero.equipment['gear'][0]['quantity'] == 2 and hero.equipment['gear'][1]['charges'] == 0


@pytest.mark.parametrize('endpoint', ['spell-roll', 'spell', 'ready-action'])
async def test_learned_mending_cannot_skip_minute_through_combat(client, db_session, created_knight,
        sample_session, sample_user, endpoint):
    hero, headers, _ = created_knight
    hero.cantrips = ['修复术', '火焰射线']
    combat = await _prepare_battle(db_session, hero, sample_session, sample_user, False)
    before = deepcopy((combat.turn_states, hero.spell_slots, hero.equipment, hero.concentration))
    request = {'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': hero.id,
        'expected_turn_token': f'1:0:{hero.id}', 'spell_name': SID, 'spell_level': 0, 'target_id': 'target'}
    if endpoint == 'ready-action':
        request = {**request, 'entity_id': hero.id, 'action_type': 'spell', 'trigger': 'target_moves'}
    response = await client.post(f'/game/combat/{sample_session.id}/{endpoint}', headers=headers, json=request)
    assert response.status_code == 400, response.text
    assert any(word in response.text for word in ['长时间', '修复术', '一个动作']), response.text
    for entity in (hero, combat): await db_session.refresh(entity)
    assert (combat.turn_states, hero.spell_slots, hero.equipment, hero.concentration) == before


@pytest.mark.parametrize('cantrips', [[SID, 'Mending'], [SID, 'Fire Bolt', 'Mage Hand']])
async def test_new_catalog_entry_keeps_duplicate_and_learning_limits(client, created_knight, cantrips):
    _, headers, payload = created_knight
    response = await client.post('/characters/create', headers=headers, json={**payload, 'cantrips': cantrips})
    assert response.status_code == 400, response.text
    assert any(word in response.text for word in ['Duplicate', 'requires 2']), response.text


@pytest.mark.parametrize('source,other,spell', [
    ('Wizard','Fire Bolt','Shield'), ('Sorcerer','Fire Bolt','Shield'),
    ('Bard','Mage Hand','Healing Word'), ('Cleric','Guidance','Cure Wounds'), ('Druid','Druidcraft','Cure Wounds')])
async def test_magic_initiate_learning_reaches_mending_without_spending_daily_spell(client, db_session,
        created_knight, sample_session, source, other, spell):
    _, headers, payload = created_knight
    response = await client.post('/characters/create', headers=headers, json={**payload, 'subclass':'Champion',
        'cantrips':[], 'known_spells':[], 'unrestricted_spells':[], 'feats':[{'name':'Magic Initiate',
            'spellcasting_class':source, 'cantrips':[SID,other], 'spell':spell}]})
    assert response.status_code == 200, response.text
    hero = await db_session.get(Character, response.json()['id'])
    assert not hero.cantrips and hero.feats[0]['cantrips'][0] == '修复术'
    hero.session_id = sample_session.id; sample_session.player_character_id = hero.id
    holder = type('EquipmentFixture', (), {'ability_scores': hero.ability_scores})()
    equip(holder); hero.equipment = holder.equipment
    await db_session.commit()
    state = await view(client, sample_session, hero, headers)
    assert state['known'] and not state['start_disabled_reason']
    request = body(hero, state, spell_name=SID, target={'item_id':'key-1','break_id':'split'})
    first = await post(client, sample_session, headers, 'start', request)
    for _ in range(9):
        state = await view(client, sample_session, hero, headers)
        result = await post(client, sample_session, headers, 'continue', body(hero,state,casting_id=first['casting_id']))
    assert result['phase'] == 'completed'
    await db_session.refresh(hero)
    assert hero.class_resources['magic_initiate_spell_uses_remaining'] == 1
    assert not hero.cantrips and not hero.spell_slots and broken(hero)[0]['repaired']


@pytest.mark.parametrize('source,choices', [('Warlock',[SID,'Eldritch Blast']), ('Wizard',[SID,'Mending'])])
async def test_feat_identity_does_not_bypass_class_or_duplicate_limits(client, created_knight, source, choices):
    _, headers, payload = created_knight
    response = await client.post('/characters/create', headers=headers, json={**payload, 'feats':[
        {'name':'Magic Initiate','spellcasting_class':source,'cantrips':choices,'spell':'Shield'}]})
    assert response.status_code == 400, response.text
    assert any(word in response.text for word in ['not available', 'different']), response.text


def test_unrelated_feat_cannot_grant_mending_from_an_incidental_field():
    from types import SimpleNamespace
    from services.mending_service import knows_mending
    assert not knows_mending(SimpleNamespace(cantrips=[],class_resources={},
        feats=[{'name':'Alert','cantrips':['Mending']}]))
