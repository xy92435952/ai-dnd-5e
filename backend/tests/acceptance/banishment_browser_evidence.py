"""Check persisted evidence after C's core, return and multiplayer browser paths.

This is a checkpoint verifier, not a substitute for the still-pending C cases.
It only reads the dedicated acceptance database and recorded real HTTP results.
"""
import json
import sqlite3

from banishment_sandbox import OUT

manifest = json.loads((OUT/'manifest.json').read_text(encoding='utf-8'))
events = [json.loads(line) for line in (OUT/'server-events.jsonl').read_text(encoding='utf-8').splitlines()]
posts = [event for event in events if event.get('method') == 'POST']
result = {'complete_goal': False, 'cases': {}, 'limitations': [
    'C1 distance/visibility rejection still pending', 'C2 normal expiry still pending',
    'C4 full-board return waiting still pending', 'C5 mature departure/exploration still pending',
    'C6 AI intent/parent command scenarios still pending', 'C10 final catalog/gates still pending',
]}

with sqlite3.connect(f"file:{(OUT/'acceptance.db').as_posix()}?mode=ro", uri=True) as db:
    for case in manifest['scenarios']:
        kind = case['kind']
        prefix = '/game/combat/'+case['session_id']
        calls = [event for event in posts if event['path'].startswith(prefix)]
        rolls = [event for event in calls if event['path'].endswith('/spell-roll')]
        confirms = [event for event in calls if event['path'].endswith('/spell-confirm')]
        ends = [event for event in calls if event['path'].endswith('/concentration/end')]
        assert len(rolls) == 1 and confirms and ends, kind
        assert len({json.loads(event['request'])['pending_spell_id'] for event in confirms}) == 1
        assert len({json.loads(event['request'])['request_id'] for event in ends}) == 1
        slot_json, concentration = db.execute('select spell_slots, concentration from characters where id=?', (case['hero_id'],)).fetchone()
        slots = json.loads(slot_json)
        assert slots['4th' if kind == 'multiplayer' else '5th'] == (2 if kind == 'multiplayer' else 0)
        assert not concentration
        position_json, turn_json = db.execute('select entity_positions,turn_states from combat_states where id=?', (case['combat_id'],)).fetchone()
        positions, states = json.loads(position_json), json.loads(turn_json)
        assert case['ally_id'] in positions and 'guard' in positions and 'visitor' in positions
        assert not any(state.get('pending_indomitable') for state in states.values())
        hp, resource_json = db.execute('select hp_current,class_resources from characters where id=?', (case['ally_id'],)).fetchone()
        resources = json.loads(resource_json)
        result['cases'][kind] = {'spell_roll_requests': len(rolls), 'spell_confirm_requests': len(confirms),
            'end_requests': len(ends), 'original_request_identity_preserved': True,
            'remaining_slots': slots, 'ally_hp': hp, 'ally_indomitable': resources['indomitable_remaining'],
            'concentration': concentration, 'all_initial_entities_returned': True}
        if kind == 'return':
            final_ready = next(json.loads(event['response']) for event in reversed(calls)
                if event['path'].endswith('/reaction') and json.loads(event['request']).get('reaction_type') == 'ready_attack')
            chain = final_ready['banishment_return']
            assert len(chain['hazards']) == 1 and len(chain['ready_action_results']) == 1
            hazard, ready = chain['hazards'][0], chain['ready_action_results'][0]
            assert hazard['hp_before'] == 108 and hazard['hp_after'] == 107 and hazard['damage'] == 1
            assert hazard['saving_throw']['indomitable']['rolled_result'] == 20
            assert ready['damage'] == 7 and ready['target_new_hp'] == hp == 100
            assert resources['indomitable_remaining'] == 1
            assert not chain['pending_reaction_id'] and not chain['pending_placement']
            result['cases'][kind]['hazard_then_ready_damage'] = [1, 7]
        if kind == 'multiplayer':
            assert hp == 105 and resources['indomitable_remaining'] == 2
            assert len(ends) >= 2

faults = [event for event in events if event['kind'] == 'fault_after_handler']
assert len(faults) == 1 and faults[0]['committed_status'] == 200
handoff = json.loads((OUT/'c7-controller-handoff.json').read_text(encoding='utf-8'))
assert handoff['former_controller_status'] == 403 and handoff['prompt_identity_preserved']
result['fault'] = faults[0]
result['handoff'] = handoff
result['websocket_connections_after_restart'] = len([event for event in events if event['kind'] == 'ws_open'])
assert result['websocket_connections_after_restart'] >= 2
(OUT/'browser-checkpoint-verification.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({'verified_scenarios': list(result['cases']), 'complete_goal': False}))
