from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.spell_material_service import plan_spell_material
from services.combat_reaction_component_service import reaction_component_error


@pytest.mark.parametrize('as_dict', [False, True])
@pytest.mark.parametrize('kind', ['resource', 'condition', 'legacy'])
def test_rage_blocks_fresh_spells_even_with_unknown_or_waived_components(as_dict, kind):
    fields = dict(id='caster', char_class='Wizard', level=7, equipment={},
                  class_resources={'raging': True} if kind == 'resource' else {},
                  conditions=[] if kind == 'resource' else ['rage' if kind == 'legacy' else 'raging'])
    caster = fields if as_dict else SimpleNamespace(**fields)
    with pytest.raises(HTTPException, match='狂暴'):
        plan_spell_material(caster, {'name_en': 'Unknown Spell', 'level': 1}, omit_verbal_somatic=True)
    for reaction in ('shield', 'absorb_elements', 'counterspell', 'hellish_rebuke'):
        assert '狂暴' in reaction_component_error(caster, reaction)
    assert reaction_component_error(caster, 'opportunity_attack') is None


async def test_explicit_exit_records_tombstone_and_repeated_exit_does_not_change_it():
    from copy import deepcopy
    from services.combat_concentration_end_service import end_concentration_for_character
    from services.concentration_identity_service import bind_concentration_check, saved_concentration_replaced
    actor = SimpleNamespace(id='caster', name='Caster', concentration='Web', class_resources={})
    session = SimpleNamespace(game_state={'enemies': []})
    old = {'spell_name': 'Web'}
    bind_concentration_check(actor, old)
    await end_concentration_for_character(None, session, actor)
    assert saved_concentration_replaced(actor, old)
    from services.combat_concentration_service import finish_concentration_check
    result = finish_concentration_check(actor, {**old, 'broke': True, 'dc': 10,
        'roll_result': {'d20': 1, 'modifier': 0, 'total': 1, 'success': False}}, 'session')
    assert result.dice_result['cancelled'] and not result.dice_result['broke']
    before = deepcopy(actor.class_resources)
    result = await end_concentration_for_character(None, session, actor)
    assert not result.ended and actor.class_resources == before


@pytest.mark.parametrize('viewer', ['caster', 'ward', None])
def test_return_summary_cannot_expose_another_reactors_event_id(viewer):
    from copy import deepcopy
    from api.combat._shared import _project_combat_event_for_viewer
    original = dict(actor_id='caster', action='class_feature', pending_save=True,
        reaction_prompt=dict(reactor_character_id='ward', pending_reaction_id='private-choice', trigger='indomitable'),
        banishment_return=dict(command_id='parent', pending_reaction_id='private-choice', hazards=[]))
    before = deepcopy(original)
    result = _project_combat_event_for_viewer(original, viewer_character_id=viewer)
    assert ('private-choice' in str(result)) is (viewer == 'ward')
    assert result['pending_save']
    assert original == before
