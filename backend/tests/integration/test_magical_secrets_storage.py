"""Storage/rest acceptance only; learning plans are intentionally fixture-applied.

There is no Magical Secrets create, level-up, legacy-learning, or casting HTTP
endpoint in this batch. These tests must not be reported as player-flow tests.
"""
from copy import deepcopy

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from models import Character
from services.dnd_rules import calc_derived
from services.magical_secrets_learning_service import KEY, record, select_grants, replace_secret, sources
from tests.integration.test_world_rests import auth

pytestmark = pytest.mark.integration


def apply_plan(character, plan):
    # Fixture-only installation until the permission-checked API is connected.
    for key in ('class_resources', 'known_spells', 'cantrips'):
        setattr(character, key, deepcopy(plan[key]))


async def prepare(db, character):
    character.char_class, character.subclass, character.level = 'Bard', 'Lore', 10
    character.known_spells, character.cantrips = ['Sleep'], ['Mending']
    character.class_resources = {'bardic_inspiration_remaining':1}
    character.derived = calc_derived('Bard', 10, character.ability_scores, 'Lore', race=character.race)
    character.hp_current = character.derived['hp_max']
    character.spell_slots = dict(character.derived['spell_slots_max'])
    character.hit_dice_remaining = 10
    await db.commit()


@pytest.mark.parametrize('kind',['short','long'])
async def test_plan_survives_cold_read_actual_rest_and_original_rest_receipt(client, db_session,
        sample_session, sample_character, sample_user, kind):
    c = sample_character
    await prepare(db_session, c)
    apply_plan(c, select_grants(c, {'lore_6':['Fireball','Magic Missile'], 'bard_10':['Fire Bolt','Sacred Flame']}))
    await db_session.commit()
    before = deepcopy(c.class_resources[KEY])
    names = (deepcopy(c.known_spells), deepcopy(c.cantrips))
    async with AsyncSession(bind=db_session.bind) as cold:
        saved = await cold.get(Character, c.id)
        assert record(saved).model_dump() == before
        assert len(sources(saved)) == 4
    url = f'/game/sessions/{sample_session.id}/rest?rest_type={kind}'
    payload = {'request_id':f'secrets-{kind}'}
    first = await client.post(url, headers=auth(sample_user), json=payload)
    retry = await client.post(url, headers=auth(sample_user), json=payload)
    assert first.status_code == retry.status_code == 200, (first.text, retry.text)
    assert first.json() == retry.json()
    await db_session.refresh(c)
    assert c.class_resources[KEY] == before
    assert (c.known_spells,c.cantrips) == names
    async with AsyncSession(bind=db_session.bind) as cold:
        assert record(await cold.get(Character, c.id)).model_dump() == before


async def test_uncommitted_plan_rolls_back_whole_grant_and_can_be_planned_again(db_session, sample_character):
    c = sample_character
    await prepare(db_session, c)
    before = (deepcopy(c.class_resources), deepcopy(c.known_spells), deepcopy(c.cantrips))
    plan = select_grants(c, {'lore_6':['Fireball','Magic Missile']})
    apply_plan(c, plan)
    await db_session.flush()
    await db_session.rollback()
    await db_session.refresh(c)
    assert (c.class_resources,c.known_spells,c.cantrips) == before
    assert record(c) is None
    apply_plan(c, select_grants(c, {'lore_6':['Fireball','Magic Missile']}))
    await db_session.commit()
    assert len(sources(c)) == 2


async def test_replacement_history_survives_cold_read_without_changing_initial_quota(db_session, sample_character):
    c = sample_character
    await prepare(db_session, c)
    apply_plan(c, select_grants(c, {'lore_6':['Fireball','Magic Missile']}))
    await db_session.commit()
    source_id = sources(c)[0]['id']
    apply_plan(c, replace_secret(c, 'Fireball', 'Feather Fall', next_level=11))
    c.level = 11
    await db_session.commit()
    async with AsyncSession(bind=db_session.bind) as cold:
        saved = await cold.get(Character, c.id)
        slot = record(saved).grants['lore_6'].slots[0]
        assert slot.initial_spell_id == '5e_2014:spell:fireball'
        assert slot.spell_id == '5e_2014:spell:feather-fall'
        source = sources(saved)[0]
        assert source['id'] == source_id and source['counts_against_known'] is False
