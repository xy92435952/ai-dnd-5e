"""Shield respects an explicit daily list without reinterpreting legacy saves."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_reaction_service import available_shield_slots, pay_shield_spell
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('char_class,prepared,allowed', [
    ('Wizard', ['Magic Missile'], False),
    ('法师', ['魔法飞弹'], False),
    ('Wizard', ['护盾'], True),
    ('Wizard', [], True),  # A database default is not an explicit empty daily list.
    ('Sorcerer', ['Magic Missile'], True),
    ('Fighter', ['Magic Missile'], True),
])
def test_shield_payment_uses_prepared_wizard_list_only_when_saved(char_class, prepared, allowed):
    actor = SimpleNamespace(char_class=char_class, subclass='Eldritch Knight' if char_class == 'Fighter' else None,
        level=5, known_spells=['Shield', 'Magic Missile'], prepared_spells=prepared,
        spell_slots={'1st': 3, '2nd': 1}, equipment={}, conditions=[], class_resources={})
    before = deepcopy(actor.__dict__)
    assert available_shield_slots(actor) == ([('1st', 1), ('2nd', 2)] if allowed else [])
    if allowed:
        assert pay_shield_spell(actor, slot_level=2) == {'slot_used': '2nd', 'slot_level': 2}
        assert actor.spell_slots == {'1st': 3, '2nd': 0}
    else:
        with pytest.raises(HTTPException) as error:
            pay_shield_spell(actor, slot_level=2)
        assert error.value.status_code == 409
        assert actor.__dict__ == before


async def configure_human(db, battle, prepared):
    _, _, _, _, _, ward = battle
    ward.is_player = True
    ward.known_spells = ['Shield', 'Magic Missile']
    ward.prepared_spells = prepared
    await db.commit()
    return ward


async def test_human_unprepared_shield_is_not_offered_or_paid(client, db_session, shield_battle,
        combat_server_dice):
    ward = await configure_human(db_session, shield_battle, ['Magic Missile'])
    combat_server_dice(d20=[10], damage=[3])
    _, _, result = await start(client, shield_battle)
    assert not result.get('pending_defense'), result
    assert result['damage'] == 6
    await db_session.refresh(ward)
    assert ward.hp_current == 94 and ward.spell_slots == {'1st': 3}
    assert 'shield_spell' not in ward.conditions


async def test_pending_human_shield_rechecks_prepared_list_before_payment(client, db_session,
        shield_battle, combat_server_dice):
    _, _, combat, headers, _, _ = shield_battle
    ward = await configure_human(db_session, shield_battle, ['Shield'])
    combat_server_dice(d20=[10], damage=[3])
    url, _, waiting = await start(client, shield_battle)
    assert waiting['pending_defense']
    public = (await client.get(url, headers=headers)).json()
    prompt = public['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt)
    ward.prepared_spells = ['Magic Missile']
    await db_session.commit()
    rejected = await client.post(url + '/reaction', headers=headers, json=answer)
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 and ward.spell_slots == {'1st': 3}
    assert not combat.turn_states[ward.id].get('reaction_used')
    public = (await client.get(url, headers=headers)).json()
    remaining = public['turn_states'][ward.id]['pending_attack_reaction']
    assert remaining['can_react'] and not remaining['options']
    declined = await client.post(url + '/reaction', headers=headers,
        json={**answer, 'reaction_type': 'decline'})
    assert declined.status_code == 200 and declined.json()['damage'] == 6, declined.text


async def test_paid_human_shield_receipt_survives_later_preparation_change(client, db_session,
        shield_battle, combat_server_dice):
    _, _, combat, headers, _, _ = shield_battle
    ward = await configure_human(db_session, shield_battle, ['Shield'])
    combat_server_dice(d20=[10], damage=[3])
    url, confirm, waiting = await start(client, shield_battle)
    assert waiting['pending_defense']
    public = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, public['turn_states'][ward.id]['pending_attack_reaction'])
    completed = await client.post(url + '/reaction', headers=headers, json=answer)
    assert completed.status_code == 200, completed.text
    assert completed.json()['damage'] == 0 and completed.json()['reaction_effect']['hit_blocked']
    await db_session.refresh(ward)
    ward.prepared_spells = ['Magic Missile']
    await db_session.commit()
    repeated = await client.post(url + '/reaction', headers=headers, json=answer)
    assert repeated.status_code == 200 and repeated.json() == completed.json(), repeated.text
    root = await client.post(url + '/spell-confirm', headers=headers, json=confirm)
    assert root.status_code == 200 and root.json()['damage'] == 0, root.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots == {'1st': 2} and ward.hp_current == 100
    assert ward.conditions.count('shield_spell') == 1
    assert combat.turn_states[ward.id]['reaction_used']
