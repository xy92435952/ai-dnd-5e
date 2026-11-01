"""Ending a paid cast survives commit faults, cold reads and old request replay."""
from copy import deepcopy

import pytest

from services.concentration_identity_service import INSTANCE_KEY, saved_concentration_replaced
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from tests.integration.test_banishment_damage_concentration import (  # noqa: F401
    injury_battle, stage, concentration_battle, damage_battle, hit_battle, active_battle,
    protection_battle, incoming_battle, cross_ready,
)
from tests.integration.test_banishment_hit_protection_recovery import forbid_roll

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('fault', ['none', 'before', 'after'])
async def test_failed_save_end_is_atomic_and_old_receipts_preserve_new_cast(
        client, db_session, injury_battle, combat_server_dice, monkeypatch, family, fault):
    from services import combat_active_aftermath_service as active, combat_concentration_decision_service as incoming
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    victim, combat, session = case['victim'], case['combat'], case['session']
    check = deepcopy(case['pending']['continuation']['check'])
    before = deepcopy(victim.class_resources[INSTANCE_KEY])
    answer = {**case['answer'], 'reaction_type': 'decline'}
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    if fault != 'none':
        module = active if family == 'active' else incoming
        commit = module.commit_revisioned

        async def fail(db, session, **kwargs):
            if fault == 'after':
                await commit(db, session, **kwargs)
            raise RuntimeError('concentration exit commit fault')

        monkeypatch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='concentration exit commit fault'):
            await client.post(case['url']+'/reaction', headers=case['headers'], json=answer)
        monkeypatch.setattr(module, 'commit_revisioned', commit)
        await db_session.refresh(victim)
        await db_session.refresh(combat)
        assert victim.hp_current == case['hp']
        assert bool(combat.turn_states[victim.id].get('pending_indomitable')) == (fault == 'before')
        assert (victim.class_resources[INSTANCE_KEY] == before) == (fault == 'before')
        assert victim.concentration == (case['spell'] if fault == 'before' else None)

    response = await client.post(case['url']+'/reaction', headers=case['headers'], json=answer)
    assert response.status_code == 200, response.text
    assert response.json()['concentration_check']['broke'] and not response.json()['pending_save']
    assert INSTANCE_KEY not in response.text
    await db_session.refresh(victim)
    await db_session.refresh(session)
    assert victim.concentration is None and saved_concentration_replaced(victim, check)
    assert victim.class_resources[INSTANCE_KEY]['spell_name'] is None
    assert victim.hp_current == case['hp'] and victim.class_resources['indomitable_remaining'] == 1
    if family == 'active':
        assert 'restrained' not in session.game_state['enemies'][0]['conditions']
    snapshot = await client.get(case['url'], headers=case['headers'])
    assert snapshot.status_code == 200 and INSTANCE_KEY not in snapshot.text

    # A subsequent cast is independent, even when the display name is identical.
    await set_concentration_with_cleanup(db_session, session, victim, case['spell'])
    await db_session.commit()
    current = deepcopy(victim.class_resources)
    assert (await client.post(case['url']+'/reaction', headers=case['headers'], json=answer)).json() == response.json()
    root = await client.post(case['url']+case['route'], headers=case['headers'], json=case['original'])
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    await db_session.refresh(victim)
    assert victim.class_resources == current and victim.concentration == case['spell']
    assert victim.hp_current == case['hp']
