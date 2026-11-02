"""Verify a completed browser cold-recovery without restarting its scenario.

Uses the existing isolated run and exact captured commands only. The original
driver result (including a UI handoff timeout) is retained, never overwritten.
Run with the same BANISHMENT_C_RUN and BANISHMENT_JOINT_PORT as the browser run.
"""
import asyncio
import json

from banishment_world_joint import OUT, BASE, Peer, mechanics, save


def read(name):
    return json.loads((OUT / name).read_text(encoding='utf-8-sig'))


async def verify():
    import httpx
    from database import engine
    case, manifest = read('joint-case.json'), read('manifest.json')
    assert case['scenario'] == 'active-private-ready'
    before = read('reaction-before-cold.json')
    assert before == read('reaction-cold-disk.json') == read('reaction-after-browser-recovery.json')
    assert read('cold-before.json') == read('cold-disk.json')
    receipt = read('browser/retry125b2.receipt.json')
    assert receipt['status'] == 'succeeded'
    ui = receipt['result']['value']
    assert ui['failed']['status'] == 503 and ui['success']['status'] == 200
    assert ui['failed']['body'] == ui['success']['body'] and ui['noAutomaticPost']
    child = json.loads(ui['success']['body'])
    calls = read('http-evidence.json')
    parent = next(c['body'] for c in calls if c['path'].endswith('/concentration/end') and c['status'] == 503)
    review = next(c['body'] for c in calls if c['path'].endswith('/banishment-return-site') and c['status'] == 503)
    declaration = read('ui-declare-command.json')
    combat = f"/game/combat/{case['session_id']}"
    session = f"/game/sessions/{case['session_id']}"
    peers, headers, replay = {}, {}, []
    try:
        async with httpx.AsyncClient(base_url=BASE, timeout=40, trust_env=False) as client:
            for role in ('host', 'guest'):
                login = await client.post('/auth/login', json={'username': manifest['login'][role],
                    'password': manifest['login']['password']})
                login.raise_for_status()
                token = login.json()['token']
                headers[role] = {'Authorization': 'Bearer ' + token}
                peers[role] = Peer(role, case['session_id'], token)
                await peers[role].connect()
            assert await mechanics() == before
            commands = [(combat+'/ready-action', declaration, 'host'),
                        (combat+'/concentration/end', parent, 'host'),
                        (combat+'/reaction', child, 'host'),
                        (session+'/banishment-return-site', review, 'guest')]
            denied = await client.post(combat+'/reaction', json=child, headers=headers['guest'])
            assert denied.status_code == 403
            replay.append({'path': combat+'/reaction', 'role': 'guest', 'status': denied.status_code})
            for _ in range(2):
                for path, body, role in commands:
                    response = await client.post(path, json=body, headers=headers[role])
                    assert response.status_code == 200, (path, response.status_code, response.text)
                    result = response.json()
                    if path.endswith('/concentration/end'):
                        assert not result.get('reaction_prompt')
                        assert len(result['banishment_return']['ready_action_results']) == 1
                    replay.append({'path': path, 'role': role, 'body': body, 'status': response.status_code,
                                   'response': result})
                    assert await mechanics() == before
            for peer in peers.values():
                start = len(peer.events)
                await peer.ws.send(json.dumps({'type': 'ping'}))
                await peer.wait('pong', start=start)
            final = await mechanics()
            row, = final['casts']['casts'].values()
            assert all(t['status'] == 'returned' for t in row['cast']['targets'].values())
            assert next(e['hp_current'] for e in final['enemies'] if e['id'] == 'guard') == 42
            assert final['characters'][case['hero_id']]['slots']['5th'] == 0 and final['tick'] == 1
            assert final['combat']['turn_states'][case['watcher_id']]['reaction_used']
            assert len(final['return_journal']['private_site_ruling_history']['multiplayer/visitor']) == 1
            save('resumed-final-mechanics.json', final)
            save('resumed-verification.json', {'passed': True, 'original_driver_finished': False,
                'original_driver_limit': 'five-minute UI handoff elapsed; existing DB and captured commands resumed',
                'browser_cold_recovery': True, 'mechanics_unchanged': True, 'replays': replay,
                'ws_event_counts': {role: len(peer.events) for role, peer in peers.items()},
                'limits': 'Only Ready declaration/recovery and reaction/recovery use the browser; setup/travel use HTTP.'})
            print('Existing browser recovery verified: exact commands replayed, both WS reconnected, mechanics unchanged.')
    finally:
        for peer in peers.values():
            await peer.close()
        for role, peer in peers.items():
            save('resumed-'+role+'-ws.json', peer.events)
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(verify())
