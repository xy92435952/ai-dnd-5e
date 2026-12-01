"""Pure recursive removal of private combat frames from public payloads."""

from services.artificer_initiate_service import READY_PAYMENT
from services.metamagic_service import ROLL_ORIGINS
from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED


def public_combat_payload(prompt, *, viewer_character_id=None):
    # The server keeps the original save/Ready/movement context. The client
    # submits only its decision and trigger id, never this continuation. Clean
    # nested receipts as well, including the single-player HTTP/WS fast paths.
    if isinstance(prompt, list):
        from services.character_visibility import viewer_matches_character
        return [public_combat_payload(value, viewer_character_id=viewer_character_id) for value in prompt
            if not (isinstance(value, dict) and value.get('type') == 'ready_action'
                and (owner := value.get('_subtle_disguise_ready_owner'))
                and not viewer_matches_character(viewer_character_id, owner))]
    if not isinstance(prompt, dict):
        return prompt
    if owner := prompt.get('_subtle_disguise_ready_owner'):
        from services.character_visibility import viewer_matches_character
        if not viewer_matches_character(viewer_character_id, owner):
            return {'type': prompt.get('type') or 'ready_action', 'redacted': True,
                **({'applied': prompt['applied']} if 'applied' in prompt else {})}
    if prompt.get('trigger') == 'return_checkpoint':
        return None  # Internal route suspension, never a player decision.
    continuation = prompt.get('continuation')
    private = isinstance(continuation, dict) and (
        continuation.get('kind') == 'spell_save'
        or continuation.get('source') in {'ai_recharge_damage', 'ai_recharge_fall', 'boss_save_damage', 'boss_fall_damage',
            'feather_fall_expiration'}
        or continuation.get('arcane_charge_fall_id'))
    fall_parent_fields = {'reaction_move_fall', 'reaction_move_feather_fall_counterspell',
        '_reaction_move_fall_concentration', 'area_push_fall', 'area_push_feather_fall_counterspell',
        '_area_push_fall_concentration', 'linked_pushing_fall', 'linked_pushing_feather_fall_counterspell',
        '_linked_pushing_fall_concentration', 'return_fall_event_id', 'return_feather_fall_counterspell',
        '_arcane_charge_fall', 'arcane_charge_fall_owner_id', 'arcane_charge_feather_fall_counterspell',
        'recharge_fall', 'recharge_displacement', 'recharge_feather_fall_counterspell',
        'boss_fall', 'boss_fall_group', 'boss_displacement', 'boss_feather_fall_counterspell',
        'ready_weapon_shield_counterspell',
        'ready_enemy_weapon_shield_counterspell', 'ready_enemy_spell_shield_counterspell',
        'enemy_movement_weapon_absorb_counterspell', 'enemy_movement_sweep_shield_counterspell'}
    fall_parent = any(prompt.get(key) for key in fall_parent_fields)
    private_fields = fall_parent_fields | {PREPARED_SPELLS_CONFIRMED, 'ai_ray_enemy_shield_counterspell', 'ai_enemy_spell_shield_counterspell',
        'ai_enemy_spell_absorb_counterspell', 'fall_event', 'fall_wait', '_paid_pushing_reaction_id', 'blight_spell_policy', 'blight_cast_snapshot', 'blight_target_facts',
        'ray_of_frost_damage_snapshot', 'ai_hit_cantrip_damage_snapshot', 'ai_counter_complete',
        '_ai_weapon_reaction_turn', '_shield_paid_slot_levels',
        'pending_recharge_damage', 'recharge_absorb', 'recharge_frame_id',
        'pending_boss_save_damage', 'boss_save_absorb', '_world_absorb_origin',
        '_feather_fall_group', '_feather_fall_groups', '_feather_fall_motion', '_spell_slot_choice',
        '_feather_fall_expiration', '_feather_fall_expirations', '_combat_feather_fall_expiration',
        '_combat_fall_event', '_authored_fall_cells', 'area_roll_origin', 'ready_declaration_origin',
        '_movement_sweep_choice', '_movement_sweep_source',
        '_ready_release_origin', '_ready_automatic_release', '_pushing_maneuver_origin', '_sweeping_maneuver_origin',
        READY_PAYMENT, 'ready_twinned_cast', *ROLL_ORIGINS.values(),
        '_ai_pushing_hit', '_ai_pushing_fall',
        'ray_roll_origin', 'ray_defense_origins', 'pending_enemy_spell_absorb',
        'enemy_absorb_effect', 'enemy_spell_absorb_effects', 'deferred_hit_effects', '_absorb_elements_damage_types',
        'area_absorb_roll_origin', 'area_absorb_origins', 'acid_absorb_roll_origin', 'acid_absorb_origins',
        'enemy_absorb_target_absent', 'pending_rebuke_absorb', 'ordinary_attack_origin',
        'pending_shove_fall',
        'blight_plant_snapshot', 'blight_plant_save', '_plant_bindings', '_plant_visibility', 'blight_plant_applications',
        '_ice_storm_terrain_sources', 'toll_spell_policy', 'toll_cast_snapshot', 'toll_target_facts', 'illusion_placement',
        'disguise_cast', 'disguise_save_dc', 'ready_illusion_cast', 'ready_enemy_control_cast', 'ai_illusion_effect_id',
        '_illusion_placement', '_disguise_cast', '_disguise_metamagic', '_illusion_sources', '_dismiss_disguise_id', '_monster_spell_grant',
        '_monster_spell_grant_id', '_monster_spell_grant_spent', 'npc_spell_grant_spent', 'spellcasting_grants',
        'wild_magic_parent', 'wild_magic_cast_state', 'wild_magic_check_turn',
        'wild_magic_declared', 'wild_magic_ready_parent', 'wild_magic_deferred_resolution',
        'ai_ready_wild_receipt', 'ai_ready_turn_token',
        'wild_magic_declaration_snapshot', '_slow_delayed_spell', '_slow_spell_proposal',
        '_slow_spell_resume', '_slow_spell_roll', '_slow_ai_roll', '_slow_area_aim',
        '_slow_ai_completion', '_slow_ai_player_completion', '_slow_manual_ai_completion', '_slow_scene_application_id'}
    if READY_PAYMENT in prompt:
        from services.cantrip_source_service import CAST_KEY
        private_fields.add(CAST_KEY)
    if prompt.get('ready_illusion_cast'):
        private_fields |= {'metamagic', 'sorcery_points_paid'}
    private_fields.add('_subtle_disguise_ready_owner')
    if prompt.get('type') == 'concentration' and 'spell_name' in prompt:
        from services.combat_disguise_service import public_disguise_concentration
        prompt = {**prompt, 'spell_name': public_disguise_concentration(prompt['spell_name'])}
    return {key: public_combat_payload(value, viewer_character_id=viewer_character_id)
            for key, value in prompt.items() if key not in private_fields
            if not (fall_parent and key in {'movement_owner_id', 'movement_depth'})
            if not (private and key == 'continuation') and key not in {'_concentration_instance', '_concentration_instance_id', 'condition_sources', '_condition_time_bookmarks', 'condition_clock', '_condition_save_source', '_sustained_damage_context', 'pending_temporary_hp_resolution', 'temporary_hp_resolution', 'temporary_hp_decision', 'ai_weapon_origin', 'ai_return_key', '_ai_incoming_return', '_movement_return_after', 'magic_missile_plan', 'magic_missile_policy', 'missile_sequence', 'missile_damage', 'missile_cast_state', 'chromatic_orb_plan', 'single_spell_policy', 'single_attack', 'single_damage', 'single_cast_state', 'single_cast_snapshot', 'fire_bolt_damage_snapshot', 'fire_bolt_object_plan', 'fire_bolt_object_damage', '_object_bindings', 'area_plan', 'area_cast_snapshot', 'area_spell_policy', 'area_sequence', 'area_damage', 'area_cast_state', 'area_save_choices', 'save_cover', 'inorganic_body', 'shatter_inorganic_ids', 'area_shared_origin', 'area_shared_cutting_words_complete'}}
