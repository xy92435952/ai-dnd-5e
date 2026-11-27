"""Resume a frozen AI spell after a nested, already-paid defensive cast."""
from contextlib import nullcontext
from copy import deepcopy

from models import Character
from services.ai_counterspell_service import identity
from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_move_continuation_service import public_move_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.instant_counterspell_service import matches, project, prompt, record_resolution, save
from services.long_casting_counterspell_service import _actors
from services.spell_defense_counterspell_service import parent_matches
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def remember_parent(session, combat, window, result):
    context = window.cast_state
    remember_combat_response(session, key=identity(window.combat_id, window.turn_token),
        combat_id=window.combat_id, actor_id=context['parent_id'],
        payload={'combat_id': window.combat_id, 'expected_turn_token': window.turn_token},
        response={**deepcopy(result), 'ai_counter_complete': bool(context.get('closing_combat')
            or not session.combat_active or turn_token(combat) != window.turn_token)})


async def continue_cast(db, session, combat, window):
    context = window.cast_state
    defender = await db.get(Character, window.caster_id)
    owned = defender is not None and str(defender.session_id) == str(session.id)
    actors = await _actors(db, session)
    same_parent = parent_matches(combat, window)
    valid = (owned and context['parent_id'] in actors and matches(session, combat, window)
        and not context.get('closing_combat'))
    payment, origin = context['payment'], context['origin']
    effect = {'hit_blocked': False, **{key: value for key, value in payment.items() if key != 'absorption'}}
    follow_parent = True
    if window.reactor_id:
        actor = await db.get(Character, window.reactor_id)
        reaction = await project(db, session, combat, actor, prompt(window, actor))
        hit = context['parent_pending']['hit_resolution']
        seq = hit.get('ray_sequence')
        targets = []
        if seq:
            from services.combat_ray_spell_service import ray_target_results
            from services.combat_ray_concentration_service import visible_ray_results
            targets = ray_target_results(visible_ray_results(seq, hit.get('ray_damage'), hit.get('attack_roll')))
        result = {'action': 'reaction_prompt', 'actor_id': context['parent_id'],
            'actor_name': context['parent_name'], 'pending_save': True, 'pending_counterspell': True,
            'pending_defense': False, 'reaction_prompt': reaction, 'player_can_react': True,
            'narration': f"{context['actor_name']}已施放{'护盾术' if context['kind'] == 'shield' else '吸收元素'}，等待反制；AI原施法保留已付资源与原骰。",
            'damage': 0, 'target_id': window.caster_id, 'target_results': targets,
            'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
            'combat_over': False, 'outcome': None, 'entity_positions': deepcopy(combat.entity_positions or {})}
        response = {**result, 'reaction_resolved': False}
    else:
        save(session, window, remove=True)
        if not valid:
            window.outcome = 'cancelled'
        record_resolution(db, session, window)
        state = get_turn_state(combat, window.caster_id)
        if (state.get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id:
            state.pop('pending_defense_cast', None)
            save_turn_state(combat, window.caster_id, state)
        effect.update(counterspelled=window.outcome == 'countered', cancelled=window.outcome == 'cancelled',
            counterspell_events=deepcopy(window.events))
        if valid:
            from api.combat.schemas import ReactionRequest
            from services.combat_ai_spell_hit_service import resolve_ai_spell_hit
            state = get_turn_state(combat, window.caster_id)
            state['pending_attack_reaction'] = deepcopy(window.pending_snapshot)
            save_turn_state(combat, window.caster_id, state)
            with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
                response, result = await resolve_ai_spell_hit(db, session=session, combat=combat,
                    character=defender, req=ReactionRequest(**context['request']), user_id=None,
                    paid_defense={'effect': effect, 'payment': payment, 'resolved': window.outcome == 'resolved'})
            effect = response['reaction_effect']
        else:
            state = get_turn_state(combat, context['parent_id'])
            if same_parent:
                state.pop('ai_spell_continuation', None)
                save_turn_state(combat, context['parent_id'], state)
            # The per-turn AI receipt can belong to a replacement continuation.
            # Cancel the old defense locally without replacing that newer result.
            follow_parent = same_parent or not state.get('ai_spell_continuation')
            result = {'actor_id': context['parent_id'], 'actor_name': context['parent_name'],
                'cancelled': True, 'damage': 0, 'pending_save': False, 'pending_defense': False,
                'reaction_prompt': None, 'next_turn_index': combat.current_turn_index,
                'round_number': combat.round_number, 'combat_over': bool(context.get('closing_combat') or not session.combat_active),
                'outcome': None, 'narration': '原AI法术或防御等待已失效，不再造成伤害；保留已付资源。'}
            response = {**result, 'reaction_resolved': True}
        result['pending_counterspell'] = response['pending_counterspell'] = False
    if follow_parent:
        remember_parent(session, combat, window, result)
    response.update(reaction_type=context['kind'], pending_reaction_id=window.pending_snapshot['pending_reaction_id'],
        reaction_effect=effect, remaining_slots=dict(defender.spell_slots or {}) if owned else {},
        class_resources=dict(defender.class_resources or {}) if owned else {},
        caster_turn_state=result.get('turn_state'), _caster_turn_state_owner_id=context['parent_id'],
        turn_state=public_move_state(get_turn_state(combat, window.caster_id)), _turn_state_owner_id=window.caster_id)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response,
        follow_spell_receipt=identity(window.combat_id, window.turn_token) if follow_parent else None)
    return response, result
