"""History projection removes structural private fields, never matching prose."""
from copy import deepcopy

from services.campaign_visibility_service import public_log_entry


def test_history_recurses_saved_receipts_but_preserves_public_values():
    original = {'id': 'saved-log', 'content': 'A note naming single_cast_snapshot remains prose.',
        'dice_result': {'type': 'spell_result', 'damage': 0, 'target_results': [{
            'target_id': 'condition_sources', 'target_name': 'single_spell_policy', 'damage': 0,
            'condition_sources': {'poisoned': [{'private': 'old-source'}]},
            'receipt': {'single_cast_snapshot': {'private': 'old-cast'},
                'prompt': {'trigger': 'saving_throw', 'pending_reaction_id': 'visible-choice',
                    'continuation': {'kind': 'spell_save', 'private': 'saved-parent'}},
                'public': {'continuation': {'kind': 'narrative', 'text': 'public story'}}}}]}}
    before = deepcopy(original)
    result = public_log_entry(original, None)
    target = result['dice_result']['target_results'][0]
    assert result['content'] == original['content']
    assert target['target_id'] == 'condition_sources' and target['target_name'] == 'single_spell_policy'
    assert result['dice_result']['damage'] == target['damage'] == 0
    assert 'condition_sources' not in target and 'single_cast_snapshot' not in target['receipt']
    assert target['receipt']['prompt'] == {'trigger': 'saving_throw', 'pending_reaction_id': 'visible-choice'}
    assert target['receipt']['public'] == {'continuation': {'kind': 'narrative', 'text': 'public story'}}
    assert original == before
