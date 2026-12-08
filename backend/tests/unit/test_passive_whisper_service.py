from types import SimpleNamespace

import pytest

from api.deps import can_user_see_log
from services import passive_whisper_service as whispers
from services.exploration_reaction_service import project_saved_exploration_response
from services.exploration_rules_service import passive_score
from services.graphs.dm_agent_output_normalizer import normalize_dm_output
from services.graphs.dm_agent_output_validator import validate_dm_output_adjudication


@pytest.mark.parametrize(('skill', 'localized', 'ability'), [
    ('insight', '洞悉', 'wis'), ('perception', '察觉', 'wis'),
    ('investigation', '调查', 'int'), ('arcana', '奥秘', 'int'),
    ('religion', '宗教', 'int'), ('history', '历史', 'int'),
    ('nature', '自然', 'int'), ('survival', '求生', 'wis'), ('medicine', '医药', 'wis'),
])
def test_passive_score_uses_correct_ability_and_bonuses(skill, localized, ability):
    actor = SimpleNamespace(ability_scores={'wis': 18, 'int': 12}, level=5, feats=[],
        proficient_skills=[localized], derived={'expertise_skills': [skill], 'passive_bonuses': {localized: 2}})
    modifier = 4 if ability == 'wis' else 1
    assert passive_score(actor, skill) == 10 + modifier + 3 + 3 + 2
    assert passive_score(actor, localized) == passive_score(actor, skill)


def test_passive_score_prefers_derived_stats_and_counts_observant_once():
    actor = {'ability_scores': {'wis': 18}, 'proficient_skills': ['Perception'], 'feats': ['Observant'],
             'derived': {'ability_modifiers': {'wis': 1}, 'proficiency_bonus': 2}}
    assert passive_score(actor, 'perception') == 18
    actor['derived']['passive_perception_bonus'] = 5
    assert passive_score(actor, 'perception') == 18
    assert passive_score(actor, 'investigation') == 15


def test_strict_private_visibility_and_receipt_projection_without_reaction():
    empty = {'scope': 'private', 'visible_to_user_ids': []}
    private = {'scope': 'private', 'visible_to_user_ids': ['a']}
    assert not can_user_see_log(SimpleNamespace(visibility=empty), 'a')
    assert not can_user_see_log(SimpleNamespace(visibility={'scope': 'private'}), None)
    rows = [{'content': 'a only', 'visibility': private}, {'content': 'never', 'visibility': empty},
            {'content': 'party', 'visibility': {'scope': 'party'}}]
    receipt = {'logs': rows, 'skill_whispers': rows}
    for uid, expected in [('a', ['a only', 'party']), ('b', ['party']), (None, ['party'])]:
        result = project_saved_exploration_response(None, receipt, viewer_user_id=uid)
        assert [row['content'] for row in result['logs']] == expected
        assert [row['content'] for row in result['skill_whispers']] == expected
    assert len(receipt['skill_whispers']) == 3


def test_model_candidates_are_cleaned_and_bounded_at_both_boundaries():
    import json

    raw = {'action_type': 'exploration', 'narrative': 'A corridor.', 'skill_whispers': [
        {'skill': 'history', 'dc': True, 'content': 'wrong'},
        {'skill': 'stealth', 'dc': 10, 'content': 'wrong'},
        {'skill': 'nature', 'dc': '12', 'content': 'wrong'},
        {'skill': 'nature', 'dc': 26, 'content': 'wrong'},
        {'skill': 'medicine', 'dc': 12, 'content': '   '},
        {'skill': 'insight', 'dc': 8, 'content': '  valid  ', 'visible_to_user_ids': ['host']},
        {'skill': 'arcana', 'dc': 25, 'content': 'second'},
        {'skill': 'history', 'dc': 16, 'content': 'over the cap'},
    ]}
    expected = [{'skill': 'insight', 'dc': 8, 'content': 'valid'},
                {'skill': 'arcana', 'dc': 25, 'content': 'second'}]
    normalized, error, _ = normalize_dm_output(json.dumps(raw), 'look')
    assert not error and normalized['skill_whispers'] == expected
    validated, _ = validate_dm_output_adjudication(dict(raw))
    assert validated['skill_whispers'] == expected
    deferred, _ = validate_dm_output_adjudication({**raw, 'needs_check': {'required': True}})
    assert deferred['skill_whispers'] == []


def actor(id, *, score=18, player=True, conditions=()):
    return SimpleNamespace(id=id, name=id, level=1, is_player=player, hp_current=12, death_saves=None,
        conditions=list(conditions), ability_scores={'wis': score}, proficient_skills=['察觉'], derived={})


@pytest.mark.asyncio
async def test_inadequate_absent_incapacitated_and_ai_only_results_create_no_log(monkeypatch):
    session = SimpleNamespace(id='room', is_multiplayer=True, game_state={})
    monkeypatch.setattr(whispers, 'present_in_scene', lambda character, _: character.id != 'away')
    monkeypatch.setattr(whispers, 'is_ai_controlled', lambda _, character: not character.is_player)

    async def operator(_, __, character):
        return character.id

    monkeypatch.setattr(whispers, 'character_operator', operator)
    candidates = [{'skill': 'perception', 'dc': 15, 'content': 'hidden text'}]
    result = await whispers.settle_passive_whispers(None, session, [
        actor('away'), actor('petrified', conditions=['petrified']), actor('unconscious', conditions=['unconscious']),
        actor('incapacitated', conditions=['incapacitated']), actor('ai', player=False), actor('low', score=8),
    ], {}, candidates)
    assert result == [] and session.game_state == {}


@pytest.mark.asyncio
async def test_single_player_credits_the_best_eligible_party_member(monkeypatch):
    session = SimpleNamespace(id='solo', is_multiplayer=False, game_state={})
    monkeypatch.setattr(whispers, 'present_in_scene', lambda character, _: True)
    candidates = [{'skill': 'perception', 'dc': 13, 'content': 'quiet detail'}]
    row, = await whispers.settle_passive_whispers(None, session, [actor('hero', score=12), actor('ally', player=False)],
                                                 {}, candidates)
    assert row.visibility == {'scope': 'party', 'character_ids': ['ally']}
    assert row.dice_result['passive_score'] == 16
    assert row.dice_result['shared'] is True
    assert 'dc' not in row.dice_result


@pytest.mark.asyncio
async def test_mixed_party_never_grants_a_driver_an_ai_character_whisper(monkeypatch):
    session = SimpleNamespace(id='room', is_multiplayer=True, game_state={})
    monkeypatch.setattr(whispers, 'present_in_scene', lambda character, _: True)
    monkeypatch.setattr(whispers, 'is_ai_controlled', lambda _, character: not character.is_player)

    async def operator(_, __, character):
        return 'driver' if character.id == 'ai' else 'human'

    monkeypatch.setattr(whispers, 'character_operator', operator)
    row, = await whispers.settle_passive_whispers(None, session, [actor('ally', score=14), actor('ai', player=False)],
        {}, [{'skill': 'perception', 'dc': 14, 'content': 'detail'}])
    assert row.visibility == {'scope': 'private', 'visible_to_user_ids': ['human'], 'character_ids': ['ally']}
    assert row.dice_result['character_id'] == 'ally'
