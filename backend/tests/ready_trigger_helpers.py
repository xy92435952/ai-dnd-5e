"""Drive the real Ready confirmation before tests exercise downstream defenses."""


async def release_saved_ready(client, url, headers):
    last = None
    for _ in range(8):
        snapshot = await client.get(url, headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        prompt = next((state['pending_ready_trigger'] for state in snapshot.json().get('turn_states', {}).values()
            if state.get('pending_ready_trigger')), None)
        if not prompt:
            return last
        last = await client.post(url + '/reaction', headers=headers, json={
            'character_id': prompt['reactor_character_id'], 'combat_id': prompt['combat_id'],
            'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['target_id'],
            'reaction_type': prompt['options'][0]['type']})
        assert last.status_code == 200, last.text
        if last.json().get('combat_over'):
            return last
    raise AssertionError('Ready chain did not advance within eight confirmations')


async def saved_defense(client, url, headers, actor):
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    return snapshot.json()['turn_states'][actor.id]['pending_attack_reaction']


async def post_ai_with_ready_release(client, url, *, headers, json):
    response = await client.post(url + '/ai-turn', headers=headers, json=json)
    if response.status_code == 200 and response.json().get('pending_movement'):
        released = await release_saved_ready(client, url, headers)
        if released and released.json().get('combat_over'):
            return released
        if released and not released.json().get('pending_movement'):
            response = await client.post(url + '/ai-turn', headers=headers, json=json)
    return response


async def post_with_ready_release(client, url, endpoint, *, headers, json, ready_headers=None):
    response = await client.post(url + endpoint, headers=headers, json=json)
    ready_headers = ready_headers or headers
    for _ in range(8):
        if response.status_code != 200 or not response.json().get('pending_movement'):
            return response
        prompt = response.json().get('reaction_prompt')
        if not prompt:
            snapshot = await client.get(url, headers=ready_headers)
            assert snapshot.status_code == 200, snapshot.text
            prompt = next((state['pending_ready_trigger'] for state in snapshot.json()['turn_states'].values()
                if state.get('pending_ready_trigger')), None)
        if not prompt or prompt.get('trigger') not in {'readied_attack', 'readied_spell', 'readied_move'}:
            return response
        released = await client.post(url + '/reaction', headers=ready_headers, json={
            'character_id': prompt['reactor_character_id'], 'combat_id': prompt['combat_id'],
            'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['target_id'],
            'reaction_type': prompt['options'][0]['type']})
        assert released.status_code == 200, released.text
        response = await client.post(url + endpoint, headers=headers, json=json)
    raise AssertionError('Ready chain did not advance within eight confirmations')
