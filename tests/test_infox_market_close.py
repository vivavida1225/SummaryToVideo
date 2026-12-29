import asyncio
import copy
import json

import httpx
import pytest

from backend.infox.client import InfoXClient
from backend.infox.config import InfoXCredentials
from backend.infox.errors import InfoXError
from backend.infox.manager import RunManager
from backend.infox.store import RunStore
from tests.test_infox_assets import image, layer
from tests.test_infox_assets_api import asset_state, ready_run
from tests.test_infox_favorites import favorite
from tests.test_infox_save import SavingClient


def market_asset(market):
    kr, index = ('코스피', 10) if market == 'KOSPI' else ('코스닥', 11)
    return favorite(index, title=f'{kr} 종가 지수({market}) 26-11-02', frameIndex=0,
                    timestamp=0.0, videoId=f'asset-{market}', duration=17.0, is_favorite=False)


class MarketClient(SavingClient):
    def __init__(self, store, run, state):
        super().__init__(store, run, state)
        self.market_items = {market: [market_asset(market)] for market in ('KOSPI', 'KOSDAQ')}
        self.market_requests = []
        self.reported_total = {}

    async def search_market_close(self, market, market_date, *, skip=0):
        self.market_requests.append((market, market_date, skip))
        items = self.market_items[market]
        return {'items': items[skip:skip + 50], 'total': self.reported_total.get(market, len(items)),
                'skip': skip, 'limit': 50}


def recorded_slot(raw):
    return layer({**raw, 'filename': raw['segment'], 'image_files': [], 'media_type': 'video'}, kind='VideoLayer')


@pytest.fixture(autouse=True)
def quick_market_retry(monkeypatch):
    monkeypatch.setattr('backend.infox.market_close.RETRY_DELAYS', (0, 0))


@pytest.mark.parametrize('problem', ['missing', 'both', 'short', 'layout', 'invalid_media', 'before_save',
                                     'bad_url', 'malformed_url', 'file', 'tamper', 'lost', 'no_favorites',
                                     'ambiguous', 'metadata'])
def test_opening_warning_preserves_original_and_saves_only_favorites(tmp_path, problem):
    from backend.infox.review import review_capabilities, warning_codes
    async def scenario():
        store, run, client, layers = opening_run(tmp_path, auto_replace=True, five_scenes=True)
        layers['media'] = recorded_slot(market_asset('KOSDAQ'))
        client.items = [favorite(i, title=title) for i, title in enumerate(('여의도 증권가', '뉴욕 도시 전경', '딜링룸 자료'))]
        if problem == 'layout':
            layers['ROOT']['child'].remove('second')
        elif problem == 'invalid_media':
            layers['second']['props']['media'] = None
        elif problem == 'ambiguous':
            for key in ('media', 'second'):
                layers[key]['props']['position'] = {'x': 150}
        elif problem == 'metadata':
            client.market_items['KOSPI'][0].update(duration='?', created_at='https://example.com/SECRET')
        elif problem == 'short':
            client.market_items['KOSPI'][0]['duration'] = 1
        elif problem == 'bad_url':
            client.market_items['KOSPI'][0]['preview_presigned'] = 'https://example.com/SECRET'
        elif problem == 'malformed_url':
            client.market_items['KOSPI'][0]['segment_url_presigned'] = {'value': 'SECRET'}
        elif problem == 'file':
            client.unavailable = ('item-10',)
        elif problem == 'before_save':
            original_search = client.search_favorites
            async def disappear(**kwargs):
                client.market_items['KOSPI'] = []
                return await original_search(**kwargs)
            client.search_favorites = disappear
        else:
            client.market_items['KOSPI'] = []
            if problem == 'both':
                client.market_items['KOSDAQ'] = []
            if problem in ('tamper', 'lost'):
                client.mode = problem
            if problem == 'no_favorites':
                client.items = []
        before = copy.deepcopy(client.value['video']['scenes'][0])
        manager = RunManager(store, lambda: client)
        try:
            await manager.start(run.id)
            await manager.wait(run.id)
            final = RunStore(tmp_path).get(run.id)
            plan = final.replacement_plan
            assert plan.market_close_warning in ('market_close_layout', 'market_close_unavailable')
            assert plan.market_close_warning in warning_codes(final)
            assert not plan.market_close
            assert 'PRIVATE' not in plan.model_dump_json() and 'SECRET' not in plan.model_dump_json()
            if problem == 'no_favorites':
                assert final.stage == 'needs_attention' and plan.error_code == 'candidates_empty'
                assert not client.writes
                return
            assert len(client.writes) == 1 and client.writes[0]['video']['scenes'][0] == before
            assert [c.target.scene_index for c in plan.selections] == list(range(1, len(run.snapshot.scenes)))
            if problem == 'tamper':
                assert final.stage == 'needs_attention' and not review_capabilities(final)['can_auto_open_editor']
                return
            assert final.stage == 'ready_for_editor' and final.asset_save.state == 'saved_verified'
            assert review_capabilities(final)['can_auto_open_editor']
            assert len(final.favorite_replacements) == sum(len(c.clips) for c in plan.selections) == 8
            if problem not in ('layout', 'invalid_media', 'ambiguous'):
                checks = [x for x in plan.market_close_attempts if x.market == 'KOSPI']
                permanent = {'short': 'too_short', 'bad_url': 'invalid_url', 'malformed_url': 'invalid_url',
                             'metadata': 'invalid_metadata'}
                assert len(checks) == (1 if problem in permanent else 4 if problem == 'before_save' else 3)
                assert checks[-1].reason == permanent.get(problem, 'file_unavailable' if problem == 'file' else 'empty')
                assert checks[-1].phase == ('save' if problem == 'before_save' else 'plan')
                assert plan.market_close_issues == (('KOSPI','KOSDAQ') if problem == 'both' else ('KOSPI',))
            await manager.recover()
            await manager.wait(run.id)
            assert len(client.writes) == 1
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_market_search_retries_only_failed_market_and_records_safe_evidence(tmp_path):
    async def scenario():
        store, run, client, layers = opening_run(tmp_path, auto_replace=True)
        layers['media'] = recorded_slot(market_asset('KOSDAQ'))
        layers['ROOT']['child'].reverse()
        layers['media']['props']['position'] = {'x': 178.0}
        layers['second']['props']['position'] = {'x': 978.0}
        client.items = [favorite(i, title=t) for i,t in enumerate(('증권가', '딜링룸 자료', '뉴욕 도시 전경'))]
        client.market_items['KOSPI'][0]['created_at'] = '2026-11-02T06:36:38Z'
        original = client.search_market_close
        async def search(market, date, *, skip):
            page = await original(market, date, skip=skip)
            if market == 'KOSPI':
                n = sum(m == market for m, _, _ in client.market_requests)
                if n == 1:
                    raise InfoXError('timeout')
                if n == 2:
                    page['items'] = [{'title':'wrong date'}]
            return page
        client.search_market_close = search
        manager = RunManager(store, lambda: client)
        try:
            await manager.start(run.id)
            await manager.wait(run.id)
            final = store.get(run.id)
            plan = final.replacement_plan
            assert final.asset_save.state == 'saved_verified' and not plan.market_close_warning
            checks = [x for x in plan.market_close_attempts if x.market == 'KOSPI']
            assert [x.reason for x in checks] == ['api_error', 'title_mismatch', 'matched', 'matched']
            assert len(plan.market_close_attempts) == 6
            assert checks[-1].required_frames == 330 and checks[-1].matched_count == checks[-1].result_count == 1
            assert checks[-1].candidates[0].frames == 510 and checks[-1].candidates[0].created_at
            assert len(client.writes) == 1
            new = client.value['video']['scenes'][0]['rootShape']['layers']
            assert [new[k]['props']['media']['videoId'] for k in ('media', 'second')] == ['asset-KOSPI','asset-KOSDAQ']
        finally:
            await manager.close()
    asyncio.run(scenario())


def opening_run(tmp_path, *, auto_replace=False, five_scenes=False):
    store, run = ready_run(tmp_path, legacy=False, market_close=True, auto_replace=auto_replace)
    if five_scenes:
        from backend.infox.run_models import Scene, text_hash
        scenes = tuple(Scene(line_number=i+1, scene_index=i, text=text) for i, text in enumerate(
            ('코스피와 코스닥', '안랩과 보안주', '반도체', '외국인 매수', '건설과 전력')))
        text = '\n'.join(s.text for s in scenes)
        with store._edit(run.id, run.version) as (_, data):
            data['snapshot'].update(scenes=scenes, text=text, text_sha256=text_hash(text))
        run = store.get(run.id)
    state = asset_state(run)
    state['context'] = None
    state['video']['scenes'][0]['durationInFrames'] = 330
    if five_scenes:
        for scene, frames in zip(state['video']['scenes'], (501, 337, 299, 347, 256), strict=True):
            scene['durationInFrames'] = frames
    layers = state['video']['scenes'][0]['rootShape']['layers']
    layers['ROOT']['child'] += ['manual', 'second']
    layers['media'] = recorded_slot(market_asset('KOSPI'))
    layers['manual'] = layer(image(), auto=False)
    layers['second'] = layer({'position': {'x': 8}, 'image_files': [image()]})
    return store, run, MarketClient(store, run, state), layers


@pytest.mark.parametrize('problem', ['legacy', 'auth', 'later_media', 'broken_graph'])
def test_opening_fallback_does_not_override_global_failures_or_old_policy(tmp_path, problem):
    async def scenario():
        store, run, client, layers = opening_run(tmp_path, auto_replace=True)
        if problem == 'legacy':
            with store._edit(run.id, run.version) as (_, data):
                data['replacement_plan']['policy'].pop('independent_market_close')
            client.market_items['KOSPI'] = []
        elif problem == 'auth':
            async def denied(market, date, *, skip):
                client.market_requests.append(market)
                raise InfoXError('permission_denied')
            client.search_market_close = denied
        elif problem == 'later_media':
            client.value['video']['scenes'][1]['rootShape']['layers']['media']['props']['media'] = None
        else:
            layers['ROOT']['child'].append('ROOT')
        manager = RunManager(store, lambda: client)
        try:
            await manager.start(run.id)
            await manager.wait(run.id)
            final = store.get(run.id)
            assert final.stage == 'needs_attention' and not client.writes and not client.requests
            assert not final.replacement_plan.market_close_warning
            if problem == 'auth':
                assert len(client.market_requests) == 2
                assert final.replacement_plan.error_code == 'authentication_required'
            if problem == 'legacy':
                assert final.replacement_plan.error_code == 'market_close_unavailable'
        finally:
            await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('auto_replace', [False, True])
def test_opening_replaces_placeholder_in_single_verified_save(tmp_path, auto_replace):
    async def scenario():
        store, run, client, layers = opening_run(tmp_path, auto_replace=auto_replace)
        client.items = [favorite(i, title=title) for i, title in enumerate(('여의도 증권가', '뉴욕 도시 전경', '딜링룸 자료'))]
        client.market_items['KOSDAQ'].insert(0, {**market_asset('KOSDAQ'), 'title': '코스닥 지수 26-11-03'})
        client.reported_total['KOSDAQ'] = 1
        old = copy.deepcopy(layers)
        manager = RunManager(store, lambda: client)
        try:
            await manager.start(run.id)
            await manager.wait(run.id)
            final = RunStore(tmp_path).get(run.id)
            assert final.asset_save.state == 'saved_verified'
            assert len(client.writes) == 1
            assert set(client.market_requests) == {('KOSPI', '2026-11-02', 0), ('KOSDAQ', '2026-11-02', 0)}
            assert len(client.market_requests) == 4
            new = client.value['video']['scenes'][0]['rootShape']['layers']
            assert new['ROOT'] == old['ROOT'] and new['media'] == old['media'] and new['manual'] == old['manual']
            assert new['second']['type']['resolvedName'] == 'VideoLayer'
            second = new['second']['props']['media']
            assert second['videoId'] == 'asset-KOSDAQ' and second['position'] == {'x': 8}
            assert second['durationInFrames'] == second['endFrameVideo'] == 330 and second['muted']
            assert [p.candidate.market for p in final.replacement_plan.market_close] == ['KOSPI', 'KOSDAQ']
            assert all(p.scene_index > 0 for p in final.favorite_replacements)
            assert bool(client.requests) == bool(final.favorite_replacements) == auto_replace
        finally:
            await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('problem', ['missing', 'wrong_date', 'short', 'empty_slot', 'missing_layer', 'already_correct', 'both_empty'])
def test_opening_check_handles_missing_and_existing_placements(tmp_path, problem):
    async def scenario():
        store, run, client, layers = opening_run(tmp_path)
        if problem == 'missing':
            client.market_items['KOSDAQ'] = []
        elif problem == 'wrong_date':
            client.market_items['KOSDAQ'][0]['title'] = '코스닥 종가 지수(KOSDAQ) 26-11-03'
        elif problem == 'short':
            client.market_items['KOSDAQ'][0]['duration'] = 1.0
        elif problem == 'missing_layer':
            layers['ROOT']['child'].remove('second')
        elif problem == 'already_correct':
            layers['second'] = recorded_slot(market_asset('KOSDAQ'))
        elif problem == 'empty_slot':
            layers['second'] = layer({}, kind='VideoLayer')
        else:
            layers['media'] = layer({}, kind='VideoLayer')
            layers['second'] = layer({}, kind='VideoLayer')
        manager = RunManager(store, lambda: client)
        try:
            await manager.start(run.id)
            await manager.wait(run.id)
            final = store.get(run.id)
            if problem in ('empty_slot', 'both_empty'):
                assert final.asset_save.state == 'saved_verified'
                assert len(client.writes) == 1
            elif problem == 'already_correct':
                assert final.asset_save.state == 'unchanged_verified'
                assert not client.writes
            else:
                assert final.stage == 'needs_attention'
                assert not client.writes
                if problem == 'missing_layer':
                    assert final.replacement_plan.error_code == 'market_close_layout'
                else:
                    assert final.replacement_plan.error_code == 'market_close_unavailable'
                    assert final.replacement_plan.market_close_issues == ('KOSDAQ',)
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_close_search_uses_general_video_and_market_date():
    async def scenario():
        def handle(req):
            assert req.url.path == '/infomaxai/recommand/video'
            body = json.loads(req.content)
            assert body['search'] == 'KOSDAQ' and body['date_from'] == '2026-11-02'
            assert body['favorites_only'] is False and body['skip'] == 50
            return httpx.Response(200, json={'items': [market_asset('KOSDAQ')], 'total': 51, 'skip': 50, 'limit': 50})
        async with InfoXClient(InfoXCredentials(access_token='test'), transport=httpx.MockTransport(handle)) as client:
            page = await client.search_market_close('KOSDAQ', '2026-11-02', skip=50)
            assert page['items'][0]['is_favorite'] is False
    asyncio.run(scenario())


@pytest.mark.parametrize('lost_response', [False, True])
def test_opening_upon_readback_warns_if_server_returns_fallback(tmp_path, lost_response):
    async def scenario():
        store, run, client, layers = opening_run(tmp_path)
        fallback = copy.deepcopy(layers['second'])
        save = client.save_video_context

        async def save_with_fallback(video_id, body):
            version = await save(video_id, body)
            client.value['video']['scenes'][0]['rootShape']['layers']['second'] = fallback
            if lost_response:
                raise InfoXError('timeout')
            return version

        client.save_video_context = save_with_fallback
        manager = RunManager(store, lambda: client)
        try:
            await manager.start(run.id)
            await manager.wait(run.id)
            final = store.get(run.id)
            assert final.stage == 'needs_attention'
            assert final.asset_save.market_close_unverified is True
            assert final.asset_save.error_code == ('save_unconfirmed' if lost_response else 'market_close_unverified')
            assert len(client.writes) == 1
            client.read_failure = True
            await manager.save(run.id)
            await manager.wait(run.id)
            assert store.get(run.id).asset_save.market_close_unverified is True
            assert len(client.writes) == 1
        finally:
            await manager.close()
    asyncio.run(scenario())
