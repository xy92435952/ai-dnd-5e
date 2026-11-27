"""Bind a paid boss injury and its original command while Rebuke is countered."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_legendary_continuation_service import FRAME
from services.combat_turn_state_service import get_turn_state
from services.legendary_defense_counterspell_service import capture_parent as capture_boss


def supports(incoming, combat):
    if (incoming.get('trigger') != 'incoming_attack' or incoming.get('resolution_stage') != 'after_damage'
            or incoming.get('damage_source') not in {None, 'weapon'}):
        return False
    if any(key.endswith('_owner_id') or key.startswith(('active_', 'movement_', 'ready_', 'ray_', 'ai_'))
            or key in {'deferred_hit_effects', 'continuation', 'riposte_origin'} for key in incoming):
        return False
    frame = get_turn_state(combat, incoming.get('attacker_id')).get(FRAME) or {}
    return bool(frame.get('phase') == 'effects' and frame.get('combat_id') == str(combat.id)
        and frame.get('turn_token') == turn_token(combat)
        and str(frame.get('target_id')) == str(incoming.get('target_id'))
        and incoming.get('pending_reaction_id') in frame.get('children', []))


def receipt_identity(record):
    if record is None or not record.response:
        return None
    root = record.response
    dice = deepcopy(root.get('dice_result') or {})
    dice.pop('awaiting_reaction', None)
    return {'combat_id': record.combat_id, 'actor_id': record.actor_character_id,
        'fingerprint': record.fingerprint, 'dice_result': dice,
        'effect': {key: deepcopy(root[key]) for key in ('resolution', 'damage', 'total_damage', 'hit',
            'is_crit', 'target_id', 'actor_id', 'combat_id', 'attack') if key in root}}


def capture_parent(session, combat, incoming, payload):
    from api.combat.legendary_actions import LegendaryActionRequest
    from api.combat.lair_actions import LairActionRequest
    from services.combat_boss_command_service import boss_command_key
    parent = capture_boss(combat, incoming, payload)
    frame = parent['parent_frame']
    kind = frame.get('kind', 'legendary')
    req = (LairActionRequest if kind == 'lair' else LegendaryActionRequest)(**frame['request'])
    key = boss_command_key(req, kind)
    identity = receipt_identity(combat_receipt(session, key))
    if not identity or identity['combat_id'] != str(combat.id) or identity['actor_id'] != incoming['attacker_id']:
        raise HTTPException(409, '原传奇／巢穴攻击回执已经改变，请刷新。')
    return {**parent, 'parent_kind': 'legendary_rebuke', 'boss_receipt': {'key': key, 'identity': identity}}


def receipt_matches(session, window):
    return receipt_context_matches(session, window.cast_state)


def receipt_context_matches(session, context):
    original = context['boss_receipt']
    return receipt_identity(combat_receipt(session, original['key'])) == original['identity']
