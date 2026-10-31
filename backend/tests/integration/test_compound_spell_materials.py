"""Component-service persistence only: no fake admission of unimplemented spells."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from models import Character
from services.spell_material_service import material_receipt, plan_spell_material, pay_spell_material
from services.spell_compound_material_definitions import COMPOUND_MATERIALS
from tests.unit.test_compound_spell_materials import recipe

pytestmark = pytest.mark.integration


async def prepare(db, hero, name):
    hero.char_class = 'Wizard'
    hero.equipment = {'gold': 432, 'gear': recipe(name)}
    hero.spell_slots = {'4th': 1}
    hero.class_resources = {'unrelated_resource': 2}
    await db.commit()


@pytest.mark.parametrize('name', list(COMPOUND_MATERIALS))
async def test_component_cost_and_receipt_round_trip_through_new_database_session(engine, db_session, sample_character, name):
    hero = sample_character
    await prepare(db_session, hero, name)
    plan = plan_spell_material(hero, {'name_en': name})
    receipt = material_receipt(plan)
    pay_spell_material(hero, plan)
    # This test-only key proves JSON durability, not an implemented spell command.
    hero.class_resources = {**hero.class_resources, 'material_fixture_receipt': receipt}
    expected = deepcopy(hero.equipment)
    identity = hero.id
    await db_session.commit()
    async with AsyncSession(engine) as reloaded:
        stored = await reloaded.get(Character, identity)
        assert stored.equipment == expected
        assert stored.class_resources == {'unrelated_resource': 2, 'material_fixture_receipt': receipt}
        assert stored.spell_slots == {'4th': 1}, 'Material adapter cannot pay the slot without a spell executor'


@pytest.mark.parametrize('name', list(COMPOUND_MATERIALS))
async def test_rollback_after_material_flush_preserves_items_and_other_resources(db_session, sample_character, name):
    hero = sample_character
    await prepare(db_session, hero, name)
    before = deepcopy(hero.equipment)
    plan = plan_spell_material(hero, {'name_en': name})
    with pytest.raises(RuntimeError):
        async with db_session.begin_nested():
            pay_spell_material(hero, plan)
            hero.class_resources = {**hero.class_resources, 'material_fixture_receipt': material_receipt(plan)}
            await db_session.flush()
            raise RuntimeError('simulate interrupted transaction before commit')
    await db_session.refresh(hero)
    assert hero.equipment == before
    assert hero.class_resources == {'unrelated_resource': 2} and hero.spell_slots == {'4th': 1}


@pytest.mark.parametrize('name', list(COMPOUND_MATERIALS))
async def test_material_plan_does_not_apply_after_authoritative_inventory_change(db_session, sample_character, name):
    hero = sample_character
    await prepare(db_session, hero, name)
    plan = plan_spell_material(hero, {'name_en': name})
    hero.equipment = {'gold': 432, 'gear': []}
    await db_session.commit()
    with pytest.raises(HTTPException) as exc:
        pay_spell_material(hero, plan)
    assert exc.value.status_code == 409
    await db_session.refresh(hero)
    assert hero.equipment == {'gold': 432, 'gear': []}


async def test_transferred_replica_keeps_identity_but_no_longer_supplies_the_original_owner(client,
        db_session, sample_character, sample_user, sample_session):
    from uuid import uuid4
    from tests.integration.test_inventory_endpoints import _auth_headers
    from services.character_control_service import set_character_control
    hero = sample_character
    await prepare(db_session, hero, 'Secret Chest')
    hero.session_id = sample_session.id
    sample_session.combat_active = False
    ally = Character(id=str(uuid4()), user_id=hero.user_id, session_id=sample_session.id,
        name='Replica keeper', race='Human', char_class='Fighter', level=1, is_player=False,
        ability_scores=deepcopy(hero.ability_scores), derived=deepcopy(hero.derived),
        hp_current=12, equipment={'gold':0,'gear':[]})
    db_session.add(ally)
    sample_session.game_state = {**(sample_session.game_state or {}), 'companion_ids':[ally.id]}
    set_character_control(sample_session, hero, user_id=hero.user_id)
    set_character_control(sample_session, ally, user_id=hero.user_id)
    await db_session.commit()
    headers = await _auth_headers(client, sample_user)
    url = f'/characters/{hero.id}'
    context = (await client.get(url, headers=headers)).json()['command_context']
    body = {**context, 'request_id':str(uuid4()), 'target_character_id':ally.id,
            'item_name':'已鉴定材料','item_category':'gear','item_index':1}
    result = await client.post(url+'/transfer-item',headers=headers,json=body)
    assert result.status_code == 200, result.text
    assert (await client.post(url+'/transfer-item',headers=headers,json=body)).json() == result.json()
    await db_session.refresh(hero); await db_session.refresh(ally)
    assert hero.equipment['gear'] == recipe('Secret Chest')[:1]
    transferred = ally.equipment['gear'][0]
    assert transferred['replica_of'] == 'large-chest' and transferred['instance_id'] == 'small-chest'
    with pytest.raises(HTTPException):
        plan_spell_material(hero, {'name_en':'Secret Chest'})
