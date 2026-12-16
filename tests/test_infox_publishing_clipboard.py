import asyncio

import pytest

from backend.infox.run_models import RunError
from tests.test_infox_publishing_manager import manager_for
from tests.infox_publishing_fakes import settle


def test_auto_copy_only_after_verified_upload(tmp_path):
    manager, run, fake, clipboard, input=manager_for(tmp_path,lost='upload')
    sent = []
    manager.work_pc_link_sender = sent.append
    async def scenario():
        r=await manager.start(run.id,input); r=await settle(manager,r.id)
        with pytest.raises(RunError): await manager.copy_link(r.id,manual=True)
        assert not r.uploaded_verified and not clipboard.values and not sent
        await manager.close()
    asyncio.run(scenario())


def test_clipboard_failure_preserves_upload_success_and_manual_copy_never_uploads(tmp_path):
    manager,run,fake,clipboard,input=manager_for(tmp_path)
    clipboard.fail=True
    async def scenario():
        r=await manager.start(run.id,input); r=await settle(manager,r.id)
        assert r.stage=='clipboard_failed' and r.uploaded_verified
        before=list(fake.calls)
        clipboard.fail=False
        r=await manager.copy_link(r.id,manual=True)
        assert r.stage=='completed' and r.clipboard_state=='copied' and r.uploaded_verified
        assert fake.calls==before
        await manager.close()
    asyncio.run(scenario())


def test_restart_does_not_recopy_automatically(tmp_path):
    manager,run,fake,clipboard,input=manager_for(tmp_path)
    async def scenario():
        r=await manager.start(run.id,input); r=await settle(manager,r.id)
        r=manager.store.transition(r.id,r.version,{'stage':'copying_link','clipboard_state':'intent_recorded'})
        clipboard.values.clear()
        await manager.recover()
        assert clipboard.values==[]
        assert manager.store.get(r.id).stage=='clipboard_failed'
        assert manager.store.get(r.id).uploaded_verified
        await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('copy_fails', [False, True])
def test_work_pc_request_follows_first_successful_copy(tmp_path, copy_fails):
    manager, run, fake, clipboard, input = manager_for(tmp_path)
    clipboard.fail = copy_fails
    sent = []

    def send(sequence):
        assert fake.calls[-1] == 'upload'
        assert sequence == len(clipboard.values)
        record = manager.store.all()[0]
        assert record.uploaded_verified and record.clipboard_state == 'copied'
        assert record.work_pc_link_transfer == 'requesting'
        sent.append(clipboard.values[-1])
        return 'requested'

    manager.work_pc_link_sender = send

    async def scenario():
        record = await manager.start(run.id, input)
        record = await settle(manager, record.id)
        if copy_fails:
            assert record.stage == 'clipboard_failed' and sent == []
            clipboard.fail = False
            record = await manager.copy_link(record.id, manual=True)
        assert record.stage == 'completed' and record.work_pc_link_transfer == 'requested'
        await manager.copy_link(record.id, manual=True)
        await manager.recover()
        await manager.close()

    asyncio.run(scenario())
    assert sent == ['https://youtu.be/abcdefghijk']


def test_work_pc_failure_and_restart_preserve_confirmed_upload_and_copy(tmp_path):
    manager, run, _, clipboard, input = manager_for(tmp_path)

    def send(_sequence):
        raise OSError('transfer result unknown')

    manager.work_pc_link_sender = send

    async def scenario():
        record = await manager.start(run.id, input)
        record = await settle(manager, record.id)
        assert record.stage == 'completed' and record.work_pc_link_transfer == 'needs_attention'
        # Recreate the durable intent left behind by a server interruption.
        manager.store.transition(record.id, record.version, {
            'stage': 'copying_link', 'clipboard_state': 'intent_recorded',
        })
        record = manager.store.get(record.id)
        manager.store.transition(record.id, record.version, {
            'clipboard_state': 'copied', 'work_pc_link_transfer': 'requesting',
        })
        await manager.recover()
        record = manager.store.get(record.id)
        assert record.stage == 'completed' and record.work_pc_link_transfer == 'needs_attention'
        assert record.uploaded_verified and record.clipboard_state == 'copied'
        assert clipboard.values == [record.share_url]
        await manager.close()

    asyncio.run(scenario())
