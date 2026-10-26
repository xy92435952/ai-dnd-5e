from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


def entity(identity, status=None):
    return {'id': identity, 'name': identity, 'hp_current': 100, 'conditions': [],
        'class_resources': {'banishment': {'combat_id': 'combat', 'cast_id': 'cast', 'status': status}} if status else {}}


@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
def test_absent_boss_and_targets_never_offer_or_spend(status):
    from services.combat_legendary_action_service import build_legendary_action_prompt, build_lair_action_prompt, spend_legendary_action
    boss = {**entity('boss', status), 'legendary_action_uses': 3, 'legendary_action_uses_remaining': 3,
        'legendary_actions': [{'id': 'tail', 'name': 'Tail', 'attack_bonus': 5, 'damage_dice': '1d6'}],
        'lair_actions': [{'id': 'earth', 'name': 'Earth', 'damage_dice': '1d6', 'save': 'dex', 'save_dc': 13}]}
    positions = {'boss': {'x': 5, 'y': 5}, 'hero': {'x': 6, 'y': 5}}
    kwargs = {'trigger_entity_id': 'hero', 'positions': positions, 'target_candidates': [entity('hero')]}
    assert build_legendary_action_prompt([boss], **kwargs) is None
    assert build_lair_action_prompt({}, [boss], round_number=1, **kwargs) is None
    before = deepcopy(boss)
    assert not spend_legendary_action(boss, 'tail')['spent'] and boss == before
    boss['class_resources'] = {}
    kwargs['target_candidates'] = [entity('hero', status)]
    assert build_legendary_action_prompt([boss], **kwargs) is None
    assert build_lair_action_prompt({}, [boss], round_number=1, **kwargs) is None
    kwargs['target_candidates'] = [entity('hero')]
    assert build_legendary_action_prompt([boss], **kwargs)
    assert build_lair_action_prompt({}, [boss], round_number=1, **kwargs)


@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
@pytest.mark.parametrize('enemy', [False, True])
async def test_board_hazard_never_rolls_for_absent_entity(monkeypatch, status, enemy):
    from services import combat_hazard_service as hazards
    from services.combat_hazard_decision_service import hazard_with_choice
    values = entity('absent', status)
    actor = SimpleNamespace(**values)
    session = SimpleNamespace(game_state={'enemies': [values] if enemy else []})
    combat = SimpleNamespace(grid_data={'2_2': 'hazard'}, turn_states={}, entity_positions={'absent': {'x': 2, 'y': 2}})
    dice = Mock(side_effect=AssertionError('absent creature must not roll board damage'))
    monkeypatch.setattr(hazards, 'roll_dice', dice)
    assert hazards.apply_movement_hazard_to_known_entity(session=session, combat_state=combat,
        entity_id='absent', position={'x': 2, 'y': 2}, character=None if enemy else actor) is None
    db = SimpleNamespace(get=AsyncMock(return_value=None if enemy else actor))
    resolver = AsyncMock(side_effect=AssertionError('absent hazard must not resume damage'))
    assert await hazard_with_choice(db, session=session, combat=combat, entity_id='absent',
        position={'x': 2, 'y': 2}, continuation={'source': 'turn_start'}, damage_resolver=resolver) == (None, None)
    assert not dice.called and not resolver.called


@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
async def test_target_defaults_and_ai_area_exclude_absent_bodies(status):
    from services.combat_attack_targeting_service import resolve_attack_target
    from services.combat_spell_target_service import collect_spell_target_ids
    from api.combat.ai_turn_special import _choose_special_targets
    from services.combat_ai_area_targets import planned_area_targets
    away, present = entity('away', status), entity('present')
    db = SimpleNamespace(get=AsyncMock(return_value=None))
    assert await resolve_attack_target(db, 'away', [away, present], allow_auto_enemy=True) is None
    assert (await resolve_attack_target(db, None, [away, present], allow_auto_enemy=True)).id == 'present'
    assert collect_spell_target_ids(None, None, [away, present], is_aoe=True) == ['present']
    assert _choose_special_targets('away', [away, present], {}, actor_id='caster', positions={}) == [present]
    positions = {'away': {'x': 3, 'y': 2}, 'present': {'x': 3, 'y': 3}, 'caster': {'x': 12, 'y': 2}}
    result = planned_area_targets({'aoe': True, 'aoe_shape': 'sphere', 'aoe_radius_tiles': 4},
        'caster', 'present', [away, present], [entity('caster')], positions, {})
    assert result == ['present']


@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
def test_later_rays_stop_but_already_applied_damage_finishes_reactions(status):
    from services.combat_ray_spell_service import ray_interrupted
    actor = entity('caster', status)
    sequence = {'results': [{'damage': 4}], 'targets': ['a', 'b', 'c'], 'index': 1}
    assert not ray_interrupted(actor, sequence, {'application': {'damage': 4}})
    assert ray_interrupted(actor, sequence, {})
    assert sequence['interrupted']['remaining_rays'] == 2


@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
@pytest.mark.parametrize('who', ['source', 'recipient'])
def test_stale_coordinates_do_not_allow_sight_or_rally_hearing(status, who):
    from services.combat_fear_service import can_see_fear_source
    from services.combat_rally_service import can_perceive_rally
    source, recipient = entity('source'), entity('recipient')
    # Even blindsight and an unobstructed hearing path cannot bridge absence.
    recipient['senses'] = {'blindsight': 60, 'truesight': 60}
    origin, destination = {'x': 2, 'y': 2}, {'x': 3, 'y': 2}
    combat = SimpleNamespace(entity_positions={'source': origin, 'recipient': destination}, grid_data={})
    assert can_see_fear_source(recipient, source, destination, origin, {})
    assert can_perceive_rally(SimpleNamespace(**source), SimpleNamespace(**recipient), combat)
    (source if who == 'source' else recipient)['class_resources'] = entity('away', status)['class_resources']
    assert not can_see_fear_source(recipient, source, destination, origin, {})
    assert not can_perceive_rally(SimpleNamespace(**source), SimpleNamespace(**recipient), combat)
