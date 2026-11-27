"""Project already-applied enemy spell injuries without resuming their aftermath."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_acid_splash_service import acid_results
from services.combat_area_cutting_words_service import public_area_cutting_words
from services.combat_area_spell_service import area_results, public_area_objects
from services.combat_banishment_return_ai_spell_service import merge_spell_prefix
from services.combat_magic_missile_service import missile_results


_PAID_FIELDS = ('damage', 'target_id', 'target_new_hp', 'target_state', 'target_results',
    'object_results', 'attack_result', 'dice_detail', 'dice_result')
_SHARED_SEQUENCES = {
    'acid_ai': ('acid_sequence', acid_results),
    'missile_ai': ('missile_sequence', missile_results),
    'area_ai': ('area_sequence', area_results),
}


def paid_spell_identity(response):
    return {key: deepcopy(response[key]) for key in _PAID_FIELDS if key in response}


def _single_fields(pending):
    application = pending['single_damage']['application']
    target = deepcopy(application['target_state'])
    detail = deepcopy(application['dice_detail'])
    damage = target['damage']
    dice = {'type': 'ai_spell', 'dice': detail, 'damage': damage}
    result = {'damage': damage, 'target_id': target['target_id'],
        'target_new_hp': application['target_new_hp'], 'target_state': target,
        'dice_detail': detail, 'dice_result': dice}
    if attack := pending.get('attack_roll'):
        result['attack_result'] = dice['attack'] = deepcopy(attack)
    return result


def _dart_results(sequence):
    blocked = sequence.get('blocked') or {}
    cancelled = sequence.get('cancelled_targets') or {}
    result = []
    for checkpoint in sequence['dart_checkpoints']:
        target_id = checkpoint['target_id']
        row = {'index': checkpoint['index'] + 1, 'target_id': target_id,
            'damage': checkpoint['application']['target_state']['damage']}
        if target_id in blocked:
            row.update(spell_blocked=True, blocked_by='shield')
        if target_id in cancelled:
            row.update(cancelled=True, cancellation_reason='participant_absent', damage_applied=False)
        result.append(row)
    return result


def _shared_fields(family, pending):
    sequence_key, get_results = _SHARED_SEQUENCES[family]
    sequence = pending[sequence_key]
    if sequence['phase'] != 'aftermath':
        raise HTTPException(409, '原AI法术尚未完成原伤害结算，请刷新。')
    targets = get_results(pending)
    shared = sequence['shared_damage']
    detail = {**deepcopy(shared['dice']), 'target_results': targets}
    result = {'target_results': targets}
    total = sum(row['damage'] for row in targets)
    if family == 'missile_ai':
        detail.update(missiles=_dart_results(sequence), total=total,
            shared_damage_reduction=shared['reduction'])
    elif shared.get('reduction'):
        detail['shared_damage_reduction'] = shared['reduction']
    if family == 'area_ai':
        objects = public_area_objects(pending)
        result['object_results'] = detail['object_results'] = objects
        total += sum(row.get('damage', 0) for row in objects)
        plan = pending['area_plan']
        if plan['kind'] == 'lightning_bolt':
            detail.update(area_origin=deepcopy(plan['center']), area_direction=deepcopy(plan['direction']))
        elif plan['kind'] == 'fireball':
            detail['area_center'] = deepcopy(plan['center'])
        elif plan['kind'] == 'ice_storm':
            detail.update(area_origin=deepcopy(plan['center']), terrain_effect=deepcopy(sequence['terrain_effect']))
        if sequence.get('sound_effect'):
            detail['sound_effect'] = deepcopy(sequence['sound_effect'])
        if words := public_area_cutting_words(sequence):
            detail.update(cutting_words_choices=words, cutting_words_aggregation='max',
                shared_damage_reduction=shared.get('reduction', 0))
    first = targets[0]
    result.update(damage=total, target_id=first['target_id'], target_state=first,
        target_new_hp=first['new_hp'], dice_detail=detail,
        dice_result={'type': 'ai_spell', 'dice': detail, 'damage': total})
    return result


def _unchanged_dice(previous, current):
    if isinstance(current, dict):
        return isinstance(previous, dict) and all(_unchanged_dice(previous[key], current[key])
            for key in previous.keys() & current.keys())
    if isinstance(current, list):
        return isinstance(previous, list) and len(previous) == len(current) and all(
            _unchanged_dice(prior, now) for prior, now in zip(previous, current))
    return previous == current


def _validate_previous(previous, fields):
    # An original Counterspell wait can predate the damage entirely. Older
    # injury receipts can include only part of the public dice projection.
    if not previous.get('pending_after_damage'):
        return
    for key in _PAID_FIELDS:
        prior, current = previous.get(key), fields.get(key)
        if prior is None or current is None:
            continue
        if key in {'dice_detail', 'dice_result'}:
            matches = _unchanged_dice(prior, current)
        else:
            matches = prior == current
        if not matches:
            raise HTTPException(409, '原AI法术已结算的伤害回执已变化，请刷新。')


def paid_spell_fields(context, previous):
    """Read the paid attack, shared dice, and ordered injuries of this cast."""
    previous = previous or {}
    family = context['ray_origin']['family']
    saved = context['ray_parent']
    pending = saved['pending']
    try:
        result = _single_fields(pending) if family == 'single_ai' else _shared_fields(family, pending)
    except (IndexError, KeyError, TypeError) as exc:
        raise HTTPException(409, '原AI法术缺少已结算的伤害记录，请刷新。') from exc
    # Recompute the combined result from the frozen prefix and paid action.
    # Replacing these fields keeps a prefix already present in the root unique.
    combined = merge_spell_prefix(saved['frame'], result)
    _validate_previous(previous, combined)
    return {key: value for key, value in combined.items()
        if key in _PAID_FIELDS or key != 'narration' and key not in previous}
