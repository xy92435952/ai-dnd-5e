"""The first proposal and its original replay expose the same public contract."""
from copy import deepcopy
from unittest.mock import Mock

import pytest
from sqlalchemy import func, select

from models import GameLog
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_p3_chromatic_orb import orb_battle, assert_public  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('spell_name,element', [('繁彩球', 'cold'), ('致病射线', None)])
async def test_first_prepare_and_exact_replay_project_private_single_plan_without_cost_or_dice(
        client, db_session, orb_battle, monkeypatch, spell_name, element):
    session, caster, combat, headers, body, ward = orb_battle
    caster.known_spells = caster.prepared_spells = [spell_name]
    body.update(spell_name=spell_name)
    if element:
        body['spell_damage_type'] = element
    else:
        body.pop('spell_damage_type', None)
    await db_session.commit()
    before = deepcopy((caster.spell_slots, caster.equipment, caster.hp_current, ward.hp_current,
        caster.class_resources, ward.class_resources))
    count_logs = select(func.count()).select_from(GameLog).where(GameLog.session_id == session.id)
    logs_before = await db_session.scalar(count_logs)
    from services import dnd_rules, dnd_dice
    roll = Mock(side_effect=AssertionError('Unpaid preparation must not roll'))
    random = Mock(side_effect=AssertionError('Unpaid preparation must not draw dice'))
    monkeypatch.setattr(dnd_rules, 'roll_dice', roll)
    monkeypatch.setattr(dnd_dice.random, 'randint', random)
    url = f'/game/combat/{session.id}/spell-roll'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    prepared = first.json()
    assert_public(prepared)
    assert prepared['attack_roll'] is None and prepared['pending_spell_id']
    await db_session.refresh(combat)
    await db_session.refresh(session)
    saved = deepcopy(combat.turn_states[caster.id]['pending_spell'])
    assert saved['single_attack']['version'] == 1
    if element:
        assert saved['chromatic_orb_plan']['damage_type'] == element
    assert saved['pending_spell_id'] == prepared['pending_spell_id']
    assert not combat.turn_states[caster.id]['action_used']
    revision = session.combat_revision
    repeated = await client.post(url, headers=headers, json=body)
    assert repeated.status_code == 200, repeated.text
    assert_public(repeated.json())
    assert repeated.json() == prepared
    for obj in (caster, ward, combat, session):
        await db_session.refresh(obj)
    assert combat.turn_states[caster.id]['pending_spell'] == saved
    assert session.combat_revision == revision
    assert (caster.spell_slots, caster.equipment, caster.hp_current, ward.hp_current,
        caster.class_resources, ward.class_resources) == before
    assert await db_session.scalar(count_logs) == logs_before + 1
    roll.assert_not_called()
    random.assert_not_called()
