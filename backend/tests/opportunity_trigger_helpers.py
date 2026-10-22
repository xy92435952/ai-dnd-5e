"""Legacy math scenarios explicitly accept the current operator's real trigger."""


async def accept_opportunity(client, url, headers, response):
    for _ in range(8):
        if response.status_code != 200:
            return response
        prompt = response.json().get('reaction_prompt') or {}
        if prompt.get('trigger') != 'opportunity_attack_offer':
            return response
        response = await client.post(url + '/reaction', headers=headers, json={
            'character_id': prompt['reactor_character_id'], 'combat_id': prompt['combat_id'],
            'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['target_id'],
            'reaction_type': 'opportunity_attack'})
    raise AssertionError('Unexpected endless opportunity choices')


async def post_ai_with_opportunity_release(client, url, *, headers, json):
    response = await client.post(url + '/ai-turn', headers=headers, json=json)
    accepted = await accept_opportunity(client, url, headers, response)
    if (accepted is not response and accepted.status_code == 200
            and not accepted.json().get('pending_movement') and not accepted.json().get('combat_over')):
        return await client.post(url + '/ai-turn', headers=headers, json=json)
    return accepted
