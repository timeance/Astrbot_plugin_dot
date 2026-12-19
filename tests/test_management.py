import json
from pathlib import Path

import pytest

from conftest import request
from test_relay import DAY, OWNER, PLATFORM, reply, wait_for
from web.api import ROUTES
from web.auth import PREFIXES

pytest_plugins = ['test_relay']
pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize('prefix', PREFIXES)
async def test_management_security(app, prefix):
    for path in ('defaults', 'channels/test', 'logout', 'inbox/batch', 'proxy', 'sync'):
        for user in (None, '', 'api_key:plugin', 'other'):
            status, result = await app.p.management.dispatch(request(path, {}, user, prefix), path)
            assert (status, result) == (403, {'error': 'denied'})
        for expected in (403, 405, 415):
            req = request(path, {}, prefix=prefix)
            if expected == 403:
                req.headers['Origin'] = 'https://another.invalid'
            elif expected == 405:
                req.method = 'GET'
            else:
                req.content_type = 'text/plain'
            assert (await app.p.management.dispatch(req, path))[0] == expected
    assert app.p.store.load() and not app.context.sent


async def test_defaults_existing_future_and_restart(app):
    first = await app.pair()
    await app.api('channels/update', id=first['binding_id'], settings={'catchup_count': 8})
    await app.api('defaults', settings={'label_self': False}, confirm=True)
    assert (await app.api('channels'))['channels'][0]['catchup_count'] == 8
    values = dict(catchup_count=3, catchup_hours=12, retention_days=2)
    for bad in ({}, {'label_self': 0}, {'mode': 'prefix'}, {'retention_days': 366}, {'catchup_count': True}):
        await app.api('defaults', 409, settings=bad, confirm=True)
    await app.api('defaults', 409, settings=values, confirm=False)
    await app.api('defaults', settings=values, confirm=True)
    await app.pair(platform='wx2')
    await app.p.terminate()
    await app.init()
    status = await app.api('status')
    assert status['last_sync'] == app.now and status['account'] == '***'
    assert status['defaults'] == dict(values, label_self=False)
    channels = (await app.api('channels'))['channels']
    assert len(channels) == 2 and OWNER not in str(channels)
    for c in channels:
        assert status['defaults'].items() <= c.items()
    assert set(app.config) == {'relay_enabled'}


@pytest.mark.parametrize('action', ['delete', 'resend'])
async def test_batch_never_includes_uncertain(app, action):
    await app.pair()
    app.context.results.append(TimeoutError())
    await app.enable([reply('one', age=2*DAY), reply('two', age=2*DAY), reply('new')])
    await wait_for(lambda: app.states() == ['manual', 'manual', 'uncertain'])
    items = (await app.api('inbox'))['items']
    a, b, unknown = [item['id'] for item in items]
    assert all(i['attachment_count'] == 0 and i['sender'] == '***456' for i in items)
    for ids in ([unknown], [a, unknown], [a, a], [True], [], [b, -1], list(range(51))):
        await app.api('inbox/batch', 409, ids=ids, action=action, confirm=True)
    assert len(app.context.sent) == 1 and app.states() == ['manual', 'manual', 'uncertain']
    result = await app.api('inbox/batch', ids=[a, b], action=action, confirm=True)
    assert result['results'] == [{'id': i, 'state': 'deleted' if action == 'delete' else 'sent_called'} for i in (a, b)]
    assert (await app.api('inbox'))['items'] == [items[-1]]
    assert len(app.context.sent) == (1 if action == 'delete' else 3)
    assert not any(method == 'POST' for method, *_ in app.net.calls)


async def test_test_send_requires_confirmation_and_bound_target(app):
    bid = (await app.pair())['binding_id']
    await app.api('channels/test', 409, id=bid, confirm=True)
    await app.enable()
    await app.api('channels/test', 409, id=bid, confirm=False)
    await app.api('channels/test', 409, id=True, confirm=True)
    assert not app.context.sent
    assert await app.api('channels/test', id=bid, confirm=True) == {'state': 'sent_called'}
    assert app.context.sent == [(f'{PLATFORM}:FriendMessage:{OWNER}', 'Dot · 渠道测试')]
    app.context.instances[PLATFORM].account_id = 'another'
    assert await app.api('channels/test', id=bid, confirm=True) == {'state': 'unavailable'}
    assert len(app.context.sent) == 1 and not app.states()


async def test_logout_stale_and_conflict_then_confirm(app):
    await app.pair()
    session = (await app.api('status'))['session']
    await app.api('logout', 409, session='old', confirm=True)
    await app.api('logout', 409, session=session, confirm=False)
    app.config.saved = False
    app.config.config_path.write_text(json.dumps({'relay_enabled': False}))
    assert (await app.api('logout', 409, session=session, confirm=True))['error'] == 'save_conflict'
    assert app.p.store.load() and app.p.db.binding()
    app.config.saved = True
    await app.api('logout', session=session, confirm=True)
    await app.p.terminate()
    await app.init()
    status = await app.api('status')
    assert not any(status[key] for key in ('session', 'account', 'room_id', 'room_name', 'relay_enabled'))
    assert not app.p.store.load() and not (await app.api('channels'))['channels']


async def test_view_contract():
    source = Path('views/dot/app.js').read_text(encoding='utf8')
    for route in ROUTES:
        assert f"'{route}'" in source
    assert Path('USER_TEST.md').is_file()
