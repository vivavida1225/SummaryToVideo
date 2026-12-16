import asyncio
import copy

import pytest

from backend.infox.manager import RunManager
from backend.infox.replacement import validate_replacements
from backend.infox.scene_favorites import classify, VISUALS
from backend.infox.store import RunStore
from tests.test_infox_assets import image, layer, video
from tests.test_infox_assets_api import ready_run, asset_state
from tests.test_infox_favorites import favorite
from tests.test_infox_save import SavingClient


@pytest.mark.parametrize('text,topics', [
    ('미국 기준금리 인하 기대', ('미국금리',)),
    ('한국은행 기준금리 동결', ('국내금리',)),
    ('미국 국채금리 상승', ('미국채권',)),
    ('외국인이 반도체주를 집중 매도', ('외국인', '반도체')),
    ('반도체 수출 증가', ('수출입', '반도체')),
    ('원달러 환율 상승과 외국인 순매도', ('외국인', '환율')),
    ('유가증권시장', ('국내증시',)),
    ('코스피 매도 사이드카와 VI 발동', ('거래제한', '국내증시')),
    ('한국거래소 전광판', ('국내증시',)),
    ('광주 반도체 산단 조성', ('건설', '반도체')),
    ('고대역폭 메모리 수요', ('HBM', '반도체')),
    ('방한 수요로 항공주와 여행주 강세', ('항공',)),
    ('항공우주·방산주 강세', ('방산',)),
    ('과기정통부 AI 예산과 데이터센터 투자', ('데이터센터', 'AI', '예산')),
    ('보안 우려와 해킹에 따른 서버 점검', ('보안', '데이터센터')),
    ('투자 심리가 위축됐습니다.', ()),
])
def test_topic_priority(text, topics):
    assert classify(text) == topics


def test_reviewed_catalog():
    assert len(VISUALS) == 86
    assert all(len(key) == 64 and item['visual'] and item['topics'] for key, item in VISUALS.items())


@pytest.mark.parametrize('text,expected', [
    ('외국인 매도', '뉴욕증권거래소'),
    ('수출입 지표', '컨테이너선'),
    ('금리 결정에 나선 연준', '미국 연준'),
])
def test_new_favorites_use_the_preferred_visual_then_generic_footage(tmp_path, text, expected):
    async def scenario():
        store, run, fake = scene_run(tmp_path, frames=390)
        with store._edit(run.id, run.version) as (_, data):
            data['snapshot']['scenes'][1]['text'] = text
        # Only two usable files. Use the other count instead of repeating a clip.
        fake.items = [favorite(i, title=title, duration=8) for i, title in enumerate(
            [expected, '여의도 증권가', '뉴욕 도시 전경'])]
        fake.unavailable = ('item-2',)
        manager = RunManager(store, lambda: fake)
        await manager.start(run.id)
        await manager.wait(run.id)
        result = store.get(run.id)
        assert result.asset_save.state == 'saved_verified'
        choice, = result.replacement_plan.selections
        assert [clip.visual for clip in choice.clips] == [expected, '여의도 증권가']
        assert [clip.generic for clip in choice.clips] == [False, True]
        await manager.close()
    asyncio.run(scenario())


def scene_run(root, frames=360):
    store, run = ready_run(root, legacy=False)
    value = asset_state(run)
    value['context'] = None
    first, second = value['video']['scenes']
    first['rootShape']['layers']['media']['props']['media']['title'] = '삼성전자'
    second['durationInFrames'] = frames
    layers = second['rootShape']['layers']
    layers['ROOT']['child'].append('manual')
    layers['manual'] = layer(image(), auto=False)
    layers['media'] = layer({'position': {'x': 1}, 'sketch_segment_id': 'old', '_requires_jina': True,
        'sketch_term_hits': [], 'image_files': [image(), video(media_type='video'), image(), image()]},
        kind='MediaLayer')
    fake = SavingClient(store, run, value)
    fake.items = [favorite(i, title=title, duration=12) for i, title in enumerate(
        ['여의도 증권가', '뉴욕 도시 전경', '딜링룸 자료', '삼성전자 반도체'])]
    return store, run, fake


@pytest.mark.parametrize('frames,count', [(359, 2), (360, 2), (361, 3), (541, 3), (615, 3)])
def test_whole_scene_replaces_mixed_bundle_and_preserves_other_layers(tmp_path, frames, count):
    async def scenario():
        store, run, fake = scene_run(tmp_path, frames)
        before = copy.deepcopy(fake.value)
        manager = RunManager(store, lambda: fake)
        await manager.start(run.id)
        await manager.wait(run.id)
        final = store.get(run.id)
        assert final.asset_save.state == 'saved_verified'
        assert len(fake.writes) == 1 and all(req['search'] == '' for req in fake.requests)
        assert len(final.favorite_replacements) == count
        choice, = final.replacement_plan.selections
        assert choice.topics == ('범용',) and all(c.generic for c in choice.clips)
        assert choice.target.scene_index == 1 and choice.target.verdict == 'assigned'
        original, updated = before['video']['scenes'], fake.value['video']['scenes']
        assert original[0] == updated[0]
        layers = updated[1]['rootShape']['layers']
        assert layers['manual'] == original[1]['rootShape']['layers']['manual']
        media = layers['media']['props']['media']
        assert set(media) == {'position', 'image_files'} and media['position'] == {'x': 1}
        clips = media['image_files']
        assert len({clip['segment'] for clip in clips}) == len(clips) == count
        assert sum(clip['durationInFrames'] for clip in clips) == frames
        assert all(clip['muted'] and clip['playbackRate'] == 1 for clip in clips)
        after = {**before, 'video': fake.value['video']}
        assert validate_replacements(before, after, (choice,)).ready
        updated[0]['durationInFrames'] += 1
        assert not validate_replacements(before, after, (choice,)).ready
        await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('problem', ['missing', 'multiple', 'short', 'duplicate', 'removed'])
def test_no_partial_save_or_unapproved_fallback(tmp_path, problem):
    async def scenario():
        store, run, fake = scene_run(tmp_path)
        layers = fake.value['video']['scenes'][1]['rootShape']['layers']
        if problem == 'missing':
            layers['media']['props']['aigeneratable']['auto_select'] = False
        elif problem == 'multiple':
            layers['manual']['props']['aigeneratable']['auto_select'] = True
        elif problem == 'short':
            for item in fake.items:
                item['duration'] = 1
        elif problem == 'duplicate':
            fake.items = [fake.items[0], dict(fake.items[0], id='second')]
        manager = RunManager(store, lambda: fake)
        if problem == 'removed':
            await manager.audit(run.id)
            await manager.wait(run.id)
            frozen = store.get(run.id).replacement_plan.selections
            fake.items = [x for x in fake.items if x['id'] != frozen[0].candidate.id]
            await manager.save(run.id)
        else:
            await manager.start(run.id)
        await manager.wait(run.id)
        final = store.get(run.id)
        assert final.stage == 'needs_attention' and not fake.writes
        if problem == 'removed':
            assert final.asset_save.error_code == 'selection_unavailable'
            assert final.replacement_plan.selections == frozen
        else:
            assert final.replacement_plan.error_scene == 2
        await manager.close()
    asyncio.run(scenario())


def test_scene_selection_uses_tags_and_rechecks_frozen_candidates(tmp_path):
    async def scenario():
        store, run, fake = scene_run(tmp_path)
        with store._edit(run.id, run.version) as (_, data):
            data['snapshot']['scenes'][1]['text'] = '미국 금리'
        fake.items += [favorite(4, title='미국 연준'), favorite(5, title='기자회견', tags=['케빈 워시'])]
        manager = RunManager(store, lambda: fake)
        await manager.audit(run.id)
        await manager.wait(run.id)
        frozen = store.get(run.id).replacement_plan.selections
        assert {c.candidate.id for c in frozen[0].clips} == {'item-4', 'item-5'}
        fake.items.reverse()
        restored = RunManager(RunStore(tmp_path), lambda: fake)
        await restored.plan(run.id)
        await restored.wait(run.id)
        assert store.get(run.id).replacement_plan.selections == frozen
        fake.mode = 'lost'
        await restored.save(run.id)
        await restored.wait(run.id)
        assert store.get(run.id).asset_save.state == 'saved_verified'
        assert len(fake.writes) == 1
        await restored.close()
        await manager.close()
    asyncio.run(scenario())
