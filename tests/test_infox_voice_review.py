"""Publishing uses the manually reviewed save, including regenerated voice/timing."""
import asyncio
import copy

import pytest

from backend.infox.publishing.preflight import history_block_reason
from tests.infox_publishing_fakes import settle
from tests.test_infox_publishing_manager import manager_for


VOICE_STATES = ('generate_voice_fast_start', 'generate_voice_split_scene_end')


@pytest.mark.parametrize('state', VOICE_STATES)
def test_completed_voice_edit_is_not_an_unknown_publication(state):
    assert history_block_reason([{'task_id':'voice-edit','state':state}], 'draft') is None


@pytest.mark.parametrize('state,reason', [
    ('start','publication_active'),('workerstart','publication_active'),
    ('generate_metainfo_youtube_start','publication_active'),('upload_youtube_start','publication_active'),
    ('generate_voice_unknown','existing_publication'),('new_unknown_state','existing_publication'),
])
def test_voice_history_does_not_mask_real_blockers(state,reason):
    logs = [{'task_id':'voice','state':VOICE_STATES[0]}, {'task_id':'other','state':state}]
    assert history_block_reason(logs,'draft') == reason


def test_reviewed_voice_and_changed_timing_publish_once_and_rerender(tmp_path):
    from backend.infox.publishing.models import RerenderInput
    from tests.infox_publishing_fakes import PublishClient
    from uuid import uuid4
    manager,run,fake,_,data = manager_for(tmp_path)
    fake.logs = [{'task_id':f'voice-{i}','state':state} for i,state in enumerate(VOICE_STATES)]
    original_state = fake.video_state
    async def changed_timing(video_id):
        value = await original_state(video_id)
        # Reviewed content has changed from original generation, not after confirmation.
        value['video'] = {'duration':74.5,'frameRate':30,'durationInFrames':2235,
            'scenes':[{'durationInFrames':2235,'voiceover':{'content':'수정 대본','audio_duration':74.5,
                'segment_captions':[{'text':'수정 자막','startMs':0,'endMs':74500}]}}]}
        return value
    fake.video_state = changed_timing
    async def scenario():
        preview = await manager.preview(run.id)
        assert preview['can_start'] and preview['blocked_reason'] is None
        assert preview['has_remote_render'] is False
        assert fake.calls == []
        first = await manager.start(run.id,data)
        assert (await manager.start(run.id,data)).id == first.id
        first = await settle(manager,first.id)
        assert first.uploaded_verified
        assert set(first.snapshot.baseline_edit_task_ids) == {'voice-0','voice-1'}
        assert set(first.snapshot.baseline_remote_task_ids) == {'voice-0','voice-1'}
        assert fake.calls == ['render','metadata_generate','metadata_update','upload']
        second_fake = PublishClient(suffix='-2'); second_fake.logs = copy.deepcopy(fake.logs)
        manager.client_factory = lambda:second_fake
        assert (await manager.preview(run.id))['has_remote_render'] is True
        second = await manager.start(run.id,RerenderInput(intent_id=str(uuid4()),market_date=data.market_date,
            previous_publication_id=first.id,review_confirmed=True,
            reviewed_remote_updated_at=data.reviewed_remote_updated_at))
        assert (await settle(manager,second.id)).uploaded_verified
        assert second_fake.calls == ['render','metadata_generate','metadata_update','upload']
        await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('edit_change', ['add','remove'])
def test_voice_only_history_change_before_render_is_allowed_and_ids_are_reserved(tmp_path,edit_change):
    manager,run,fake,_,data = manager_for(tmp_path)
    edit = {'task_id':'voice-late','state':VOICE_STATES[0]}
    fake.logs = [copy.deepcopy(edit)] if edit_change == 'remove' else []
    original_state = fake.video_state
    async def edit_history(video_id):
        value = await original_state(video_id)
        if fake.reads == 2:
            fake.logs = [copy.deepcopy(edit)] if edit_change == 'add' else []
        return value
    fake.video_state = edit_history
    async def scenario():
        result = await settle(manager,(await manager.start(run.id,data)).id)
        assert result.uploaded_verified
        assert result.snapshot.baseline_edit_task_ids == ('voice-late',)
        assert 'voice-late' in result.snapshot.baseline_remote_task_ids
        assert fake.calls.count('render') == 1
        await manager.close()
    asyncio.run(scenario())


def test_new_completed_render_before_send_is_still_blocked(tmp_path):
    manager,run,fake,_,data = manager_for(tmp_path)
    original_state = fake.video_state
    async def another_render(video_id):
        value = await original_state(video_id)
        if fake.reads == 2:
            fake.logs.append({'task_id':'render-other','state':'end','bucket':'b','file_name':'other.mp4'})
        return value
    fake.video_state = another_render
    async def scenario():
        final = await settle(manager,(await manager.start(run.id,data)).id)
        assert final.error_code == 'existing_publication' and fake.calls == []
        await manager.close()
    asyncio.run(scenario())


def test_voice_edit_cannot_be_reused_as_a_render_ack_id(tmp_path):
    manager,run,fake,_,data = manager_for(tmp_path)
    original_state = fake.video_state
    async def new_voice(video_id):
        value = await original_state(video_id)
        if fake.reads == 2: fake.logs.append({'task_id':'render-task','state':VOICE_STATES[0]})
        return value
    fake.video_state = new_voice
    async def scenario():
        result = await settle(manager,(await manager.start(run.id,data)).id)
        assert result.uploaded_verified is False
        assert fake.calls == ['render']
        assert 'render-task' in result.snapshot.baseline_remote_task_ids
        await manager.close()
    asyncio.run(scenario())


def test_old_snapshot_defaults_to_no_edit_ids():
    from backend.infox.publishing.models import PublishSnapshot
    snapshot = PublishSnapshot(market_date='2026-11-19',title='title',description='description')
    assert snapshot.baseline_edit_task_ids == ()
