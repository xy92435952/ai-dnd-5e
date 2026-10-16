from types import SimpleNamespace
from services.module_preflight import module_preflight


def test_old_json_string_is_normalized_and_malformed_collections_do_not_crash():
    module = SimpleNamespace(parse_status='done', parsed_content='{"scenes":[{"name":"港口"}],"monsters":123}')
    assert module_preflight(module, [])['playable']
    module.parsed_content = {'scenes': 'invalid'}
    assert not module_preflight(module, [])['playable']
    for scene in (None, {}, {'description': '  '}):
        module.parsed_content = {'scenes': [scene]}
        assert not module_preflight(module, [])['playable']
