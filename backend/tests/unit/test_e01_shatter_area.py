"""Area damage uses one roll and completes all injuries before consequences."""
from types import SimpleNamespace

import pytest


async def no_shared_choices():
    pass


@pytest.mark.parametrize('save_success,expected', [(False, 7), (True, 3)])
async def test_area_con_half_save_uses_greatest_shared_cutting_words(monkeypatch, save_success, expected):
    from services.combat_area_spell_service import refresh_area_checkpoint
    from services import combat_core_spell_service

    async def resolve(*_):
        return {'id': 'victim', 'name': 'Victim', 'hp_current': 50}

    monkeypatch.setattr(combat_core_spell_service, 'resolve_target', resolve)
    sequence = {'shared_damage': {'raw': 12, 'dice': {'base_roll': {'total': 12}}},
        'checkpoints': {'first': {'shared_cutting_words': 3}, 'second': {'shared_cutting_words': 5}}}
    saved = {'d20': 10, 'total': 10, 'dc': 12, 'success': save_success}
    checkpoint = {}
    await refresh_area_checkpoint(None, sequence, checkpoint, 'victim', {
        'enemies': [], 'spell_name': '碎裂术',
        'spell': {'name_en': 'Shatter', 'save': 'con', 'half_on_save': True, 'damage_type': 'thunder'},
        'resolved_saves': {'victim': saved}})
    assert sequence['shared_damage']['reduction'] == 5
    assert checkpoint['raw_damage_effective'] == 7
    assert checkpoint['save_ability'] == 'con' and checkpoint['half_on_save'] is True
    assert checkpoint['save_damage']['damage'] == expected
    assert [{key: row[key] for key in ('damage', 'damage_type', 'magical')}
        for row in checkpoint['components']] == [{'damage': expected, 'damage_type': 'thunder', 'magical': True}]
    assert saved == {'d20': 10, 'total': 10, 'dc': 12, 'success': save_success}


async def test_object_only_area_keeps_original_shared_roll_and_replays_once():
    from services.combat_area_spell_service import apply_area_targets

    pending = {'id': 'cast', 'spell_name': '碎裂术', 'area_plan': {
        'version': 1, 'creature_ids': [], 'inorganic_ids': [], 'objects': [{'id': 'crate'}], 'center': {'x': 3, 'y': 4}}}
    session = SimpleNamespace(id='session', game_state={'enemies': []})
    combat = SimpleNamespace(id='combat')
    calls = []
    rolls = []

    def roll(*_):
        rolls.append(1)
        return 12, {'base_roll': {'notation': '3d8', 'rolls': [3, 4, 5], 'total': 12}, 'total': 12}

    async def objects(damage):
        calls.append(damage)
        return [{'id': 'crate', 'target_kind': 'object', 'public_visible': True, 'damage': damage, 'hp_current': 8}]

    args = dict(pending=pending, caster=SimpleNamespace(id='caster'),
        cast_state={'origin': {'source': 'test'}}, session=session, combat=combat,
        session_id='session', caster_id='caster', enemies=[], target_ids=[],
        spell_name='碎裂术', spell_level=2, spell_mod=3,
        spell={'name_en': 'Shatter', 'save': 'con', 'half_on_save': True, 'damage_type': 'thunder'},
        resolved_saves={}, resolve_damage=roll, apply_objects_hook=objects, shared_damage_hook=no_shared_choices)
    first = await apply_area_targets(None, **args)
    second = await apply_area_targets(None, **args)
    assert first.target_state is None and first.aoe_results == []
    assert first.dice_detail['object_results'] == second.dice_detail['object_results']
    assert first.dice_detail['object_results'][0]['damage'] == 12
    assert rolls == [1] and calls == [12]


async def test_every_defense_and_object_injury_precedes_first_creature_aftermath(monkeypatch):
    from services import combat_area_spell_service as area, combat_spell_application_service as application

    pending = {'id': 'cast', 'spell_name': '碎裂术', 'area_plan': {
        'version': 1, 'creature_ids': ['a', 'b'], 'inorganic_ids': [], 'objects': [{'id': 'crate'}], 'center': {'x': 3, 'y': 4}}}
    hp = {'a': 20, 'b': 20, 'crate': 20}
    events = []

    async def refresh(_db, sequence, checkpoint, target_id, arguments):
        checkpoint.update(rolled=True, save_damage={'damage': 6}, components=[], save_result={})

    async def apply(_db, **kwargs):
        key = kwargs['target_ids'][0]
        assert kwargs['defer_concentration'] and kwargs['defer_enemy_concentration']
        hp[key] -= 6
        events.append(('injury', key))
        return application.SpellApplicationResult(result_damage=6, target_state={
            'target_id': key, 'target_name': key, 'damage': 6, 'new_hp': hp[key]})

    async def before(checkpoint):
        assert hp == {'a': 20, 'b': 20, 'crate': 20}
        events.append(('defense', area.area_target(pending)))

    async def objects(damage):
        hp['crate'] -= damage
        events.append(('injury', 'crate'))
        return [{'id': 'crate', 'damage': damage, 'hp_current': hp['crate']}]

    async def after(checkpoint, result):
        assert hp == {'a': 14, 'b': 14, 'crate': 14}
        assert len(area.area_results(pending)) == 2
        events.append(('aftermath', result.target_state['target_id']))

    monkeypatch.setattr(area, 'refresh_area_checkpoint', refresh)
    monkeypatch.setattr(application, 'apply_confirmed_spell_effects', apply)
    await area.apply_area_targets(None, pending=pending, cast_state={'origin': {'source': 'test'}},
        caster=SimpleNamespace(id='caster'), session=SimpleNamespace(game_state={'enemies': []}),
        combat=SimpleNamespace(id='combat'), enemies=[], target_ids=['a', 'b'],
        spell_name='碎裂术', spell_level=2, spell_mod=3, spell={'name_en': 'Shatter'},
        resolved_saves={'a': {}, 'b': {}}, resolve_damage=lambda *_: (6, {'total': 6}),
        before_damage_hook=before, after_damage_hook=after, apply_objects_hook=objects, shared_damage_hook=no_shared_choices)
    assert events == [('defense', 'a'), ('defense', 'b'), ('injury', 'a'), ('injury', 'b'),
        ('injury', 'crate'), ('aftermath', 'a'), ('aftermath', 'b')]


@pytest.mark.parametrize('case,eligible', [
    ('outside_area', True), ('bard_deaf', True), ('caster_deaf', False),
    ('bard_blind', False), ('caster_invisible', False), ('beyond_60ft', False),
    ('caster_charm_immune', False), ('reaction_used', False), ('sound_blocked', False),
])
def test_shared_damage_cw_eligibility_is_about_caster_not_affected_area(case, eligible):
    from services.combat_area_cutting_words_service import cutting_words_eligibility
    bard = SimpleNamespace(id='bard', char_class='Bard', subclass='Lore', level=5,
        derived={}, hp_current=20, conditions=[], condition_durations={},
        class_resources={'bardic_inspiration_remaining': 2})
    caster = {'id': 'caster', 'hp_current': 20, 'conditions': []}
    combat = SimpleNamespace(entity_positions={'bard': {'x': 10, 'y': 5}, 'caster': {'x': 1, 'y': 5}},
        grid_data={}, turn_states={})
    if case == 'bard_deaf':
        bard.conditions = ['deafened']
    elif case == 'caster_deaf':
        caster['conditions'] = ['deafened']
    elif case == 'bard_blind':
        bard.conditions = ['blinded']
    elif case == 'caster_invisible':
        caster['conditions'] = ['invisible']
    elif case == 'beyond_60ft':
        combat.entity_positions['bard']['x'] = 14
    elif case == 'caster_charm_immune':
        caster['condition_immunities'] = ['charmed']
    elif case == 'reaction_used':
        combat.turn_states = {'bard': {'reaction_used': True}}
    elif case == 'sound_blocked':
        combat.grid_data = {'5_5': {'terrain': 'floor', 'blocks_sound': True}}
    assert (cutting_words_eligibility(bard, caster, combat) is None) is eligible


@pytest.mark.parametrize('change', [{'center': None}, {'inorganic_ids': None},
    {'inorganic_ids': ['other']}, {'creature_ids': [{}]}, {'objects': [None]}])
def test_paid_area_requires_original_structured_plan_without_guessing(change):
    from fastapi import HTTPException
    from services.combat_area_spell_service import require_area_plan
    plan = {'version': 1, 'creature_ids': ['a'], 'inorganic_ids': [],
        'center': {'x': 1, 'y': 1}, 'objects': [], **change}
    with pytest.raises(HTTPException) as error:
        require_area_plan({'area_plan': plan})
    assert error.value.status_code == 409


def test_shared_words_public_history_projects_only_original_saved_facts():
    from services.combat_area_cutting_words_service import public_area_cutting_words
    saved = {'cutting_words': {'choices': [
        {'actor_id': 'old-bard', 'kind': 'cutting_words_damage', 'roll': 4,
            'pending_reaction_id': 'private-old'},
        {'actor_id': 'declined-bard', 'actor_name': 'Original name', 'kind': 'decline',
            'roll': 0, 'spent': False, 'reaction_spent': False,
            'damage_roll_before': 5, 'damage_roll_after': 5, 'damage_prevented': 0,
            'pending_reaction_id': 'private', 'hidden_object_id': 'secret'}]}}
    result = public_area_cutting_words(saved)
    assert result == [
        {'reactor_id': 'old-bard', 'reaction_type': 'cutting_words_damage', 'roll': 4},
        {'reactor_id': 'declined-bard', 'reactor_name': 'Original name', 'reaction_type': 'decline',
            'roll': 0, 'spent': False, 'reaction_spent': False,
            'damage_roll_before': 5, 'damage_roll_after': 5, 'damage_prevented': 0}]
    result[1]['reactor_name'] = 'Mutated projection'
    assert saved['cutting_words']['choices'][1]['actor_name'] == 'Original name'
