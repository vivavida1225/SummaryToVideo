"""Real local FastAPI + Edge; synthetic InfoX and clipboard, zero external calls."""
import asyncio
import argparse
import copy
import json
import shutil
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from backend.app import create_app
from backend.config import Settings
from tests.infox_publishing_fakes import reviewed as verified
from tests.infox_publishing_fakes import PublishClient, PublishClipboard


def scenario(playwright, root, mode):
    print(f'Controlled publication scenario: {mode}', flush=True)
    with tempfile.TemporaryDirectory(prefix='infox-publish-') as temporary:
        project=Path(temporary)
        shutil.copytree(root/'frontend/dist',project/'frontend/dist')
        with ThreadPoolExecutor(max_workers=1) as pool:
            if mode == 'warning':
                from tests.test_infox_manual_review import warning_run
                runs,run=pool.submit(warning_run,project).result()
            else:
                runs,run=pool.submit(verified,project).result()
        fake=PublishClient(fail=mode.removeprefix('failure_') if mode.startswith('failure_') else None,
                           lost='render' if mode=='lost_ack' else None, early=True)
        edited={'version':'2026-11-04T00:00:00Z'}
        if mode in ('voice_review','review_changed'):
            fake.logs=[{'task_id':'voice-1','state':'generate_voice_fast_start'},
                       {'task_id':'voice-2','state':'generate_voice_split_scene_end'}]
            read_state=fake.video_state
            async def edited_state(video_id):
                state=await read_state(video_id)
                state.update(updated_at=edited['version'],video={'duration':74.5,'frameRate':30,
                    'durationInFrames':2235,'scenes':[{'durationInFrames':2235,
                        'voiceover':{'content':'수정 대본','audio_duration':74.5,'segment_captions':[]}}]})
                return state
            fake.video_state=edited_state
        if mode=='initialization':
            observed=json.loads((root/'tests/fixtures/infox_publishing/initialization-2026-11-05.json').read_text(encoding='utf-8'))
            operation=fake.operation
            async def initialized(name,task,log):
                body=copy.deepcopy(observed['initial']); body['additional_kwargs']['taskid']=task
                await fake.queue.put(body); await asyncio.sleep(.01)
                return await operation(name,task,log)
            fake.operation=initialized
            read_history=fake.render_logs
            positions={'render':0,'metadata_generate':0}
            async def pending_history(video_id):
                result=await read_history(video_id)
                name=fake.calls[-1] if fake.calls else None
                if name in positions:
                    states=observed['render_pending_states'] if name=='render' else observed['metadata_pending_states']
                    index=positions[name]
                    if index<len(states):
                        positions[name]+=1
                        result['logs'][0 if name=='render' else 1].update(
                            state=states[index],file_name=None,sns_upload_info=None)
                return result
            fake.render_logs=pending_history
        clipboard=PublishClipboard(fail=mode=='clipboard_failure')
        gate=threading.Event()
        original=fake.render_logs
        async def gated(video_id):
            if fake.calls and mode in ('duplicate','reload','restart'):
                while not gate.is_set(): await asyncio.sleep(.02)
            return await original(video_id)
        fake.render_logs=gated
        def make_app():
            app=create_app(Settings(project),clipboard=clipboard)
            app.state.infox_publications.client_factory=lambda:fake
            app.state.infox_publications.poll_interval=.01
            # Never touch the user's real Downloads folder from this controlled scenario.
            app.state.infox_downloads.folder_provider=lambda:(project/'downloads').mkdir(exist_ok=True) or project/'downloads'
            app.state.manager.store.metadata(dict(id=run.snapshot.job_id,parent_id=None,state='completed',source='clipboard',
                created_at='2026-11-04T00:00:00Z',elapsed_seconds=1,attempt=1,max_attempts=1,key_number=None,retry_at=None,
                serialized='통제 원문',compressed=run.snapshot.text,scene_count=len(run.snapshot.scenes),body_char_count=20,
                warnings=[],error=None,validation_issues=[],output_dir=f'outputs/{run.snapshot.job_id}',events=[],
                revision=2,edited_at='2026-11-04T01:00:00Z'))
            return app
        app=make_app()
        sock=socket.socket(); sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); sock.bind(('127.0.0.1',0))
        address=sock.getsockname(); url=f'http://127.0.0.1:{address[1]}'
        def serve(app,sock):
            server=uvicorn.Server(uvicorn.Config(app,log_level='error'))
            thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True); thread.start()
            deadline=time.monotonic()+15
            while not server.started and time.monotonic()<deadline: time.sleep(.02)
            assert server.started
            return server,thread
        server,thread=serve(app,sock)
        browser=None
        try:
            browser=playwright.chromium.launch(channel='msedge',headless=True)
            context=browser.new_context(viewport={'width':1440,'height':1100})
            unexpected,errors,posts=[],[],[]
            def route(reqroute):
                req=reqroute.request
                if mode == 'warning' and req.url.startswith('https://infox2.infomaxai.com/studio/library/videos/'):
                    reqroute.fulfill(status=200,content_type='text/html',body='<h1>Controlled manual editor</h1>'); return
                if not req.url.startswith(url):
                    unexpected.append(req.url); reqroute.abort(); return
                if req.method=='POST' and req.url.endswith(('/publications','/publications/rerender')):
                    posts.append(req.url)
                    if mode=='rerender_lost_response' and req.url.endswith('/rerender'):
                        reqroute.fetch(); reqroute.abort(); return
                reqroute.continue_()
            context.route('**/*',route)
            context.add_init_script(f"sessionStorage.setItem('market-compressor.job-id','{run.snapshot.job_id}')")
            page=context.new_page(); page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(url,wait_until='networkidle')
            expect(page.get_by_role('region',name='렌더 및 유튜브 업로드',exact=True)).to_be_visible()
            # A finished step is folded, so read the publishing record without role/visibility filters.
            panel=page.locator('section.infox-publishing')
            status=panel.locator('.infox-publish-status [role="status"]')
            # Current state and the single primary action live in the side panel.
            side=page.get_by_role('complementary',name='InfoX 현재 상태와 다음 행동',exact=True)
            headline=side.locator('.infox-panel-headline')
            if mode == 'warning':
                expect(page.locator('.infox-step[data-status="attention"]')).to_have_count(1)
                side.get_by_role('button',name='InfoX에서 검토·수정',exact=True).click()
                assert runs.get(run.id).review_mode == 'manual_review'
                assert runs.get(run.id).stage == 'needs_attention'
            button=side.get_by_role('button',name='편집 완료 · 렌더 및 유튜브 업로드',exact=True)
            confirmation=page.get_by_role('checkbox',name='InfoX에서 검토·수정 후 저장했으며, 현재 영상으로 게시합니다')
            expect(button).to_be_disabled()
            expect(confirmation).to_be_enabled()
            if mode == 'warning':
                images=root/'.runtime/manual-review-qa'; images.mkdir(parents=True,exist_ok=True)
                for width in (1440,390,320):
                    page.set_viewport_size({'width':width,'height':1100})
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    page.locator('.infox-preparation').screenshot(path=str(images/f'manual-review-{width}.png'))
                page.set_viewport_size({'width':1440,'height':1100})
            confirmation.check()
            expect(button).to_be_enabled()
            panel.get_by_label('게시 기준일').fill('2026-11-04')
            if mode=='review_changed':
                edited['version']='2026-11-04T00:00:01Z'
                button.click()
                expect(confirmation).not_to_be_checked()
                expect(button).to_be_disabled()
                expect(page.get_by_text('확인 이후 InfoX 저장본이 변경되었습니다. 최신본을 검토한 뒤 다시 체크하세요.',exact=True)).to_be_visible()
                assert not posts and not fake.calls
                confirmation.check()
                expect(button).to_be_enabled()
            other=None
            if mode=='duplicate':
                other=context.new_page(); other.goto(url,wait_until='networkidle')
                other.get_by_role('checkbox',name='InfoX에서 검토·수정 후 저장했으며, 현재 영상으로 게시합니다').check()
                expect(other.get_by_role('button',name='편집 완료 · 렌더 및 유튜브 업로드',exact=True)).to_be_enabled()
            button.click()
            if mode in ('duplicate','reload','restart'):
                expect(side.get_by_role('progressbar')).to_have_attribute('value','42',timeout=10000)
                if other:
                    other.get_by_role('button',name='편집 완료 · 렌더 및 유튜브 업로드',exact=True).click()
                    expect(other.get_by_label('게시 기준일')).to_have_value('2026-11-04')
                if mode=='reload': page.reload(wait_until='networkidle')
                if mode=='restart':
                    server.should_exit=True; thread.join(timeout=15); assert not thread.is_alive()
                    gate.set()
                    fake.queue=asyncio.Queue()
                    sock=socket.socket(); sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); sock.bind(address)
                    app=make_app(); server,thread=serve(app,sock)
                    page.reload(wait_until='networkidle')
                gate.set()
            if mode=='clipboard_failure':
                expect(headline).to_have_text('업로드 완료 · 링크 복사 필요',timeout=15000)
                expect(status).to_have_text('업로드 완료 · 링크 복사 실패')
                expect(page.get_by_role('link',name='https://youtu.be/abcdefghijk')).to_be_visible()
                before=list(fake.calls); clipboard.fail=False
                side.get_by_role('button',name='링크 다시 복사',exact=True).click()
                expect(headline).to_have_text('게시 완료 · 링크 확인 가능')
                expect(status).to_have_text('업로드 완료 · 링크 복사 완료')
                assert before==fake.calls
            elif mode.startswith('failure_') or mode in ('lost_ack','restart'):
                expect(status).to_contain_text('게시',timeout=15000)
                expect(status).to_have_text(
                    '게시 실패' if mode.startswith('failure_') and mode!='failure_metadata_update' else '게시 확인 필요',timeout=15000)
                assert not clipboard.values
            else:
                expect(status).to_have_text('업로드 완료 · 링크 복사 완료',timeout=15000)
                expect(headline).to_have_text('게시 완료 · 링크 확인 가능')
                expect(page.get_by_role('link',name='https://youtu.be/abcdefghijk')).to_be_visible()
                assert clipboard.values==['https://youtu.be/abcdefghijk']
            if mode.startswith('rerender'):
                first_calls=list(fake.calls)
                next_fake=PublishClient(suffix='-2',early=True)
                next_fake.logs=copy.deepcopy(fake.logs)
                fake=next_fake
                if mode=='rerender_duplicate':
                    gate.clear()
                    read=fake.render_logs
                    async def second_gated(video_id):
                        if fake.calls:
                            while not gate.is_set(): await asyncio.sleep(.02)
                        return await read(video_id)
                    fake.render_logs=second_gated
                expect(page.get_by_text('③ 단계로 돌아갑니다. InfoX에서 수정·저장한 뒤 다시 게시할 수 있습니다.',exact=True)).to_be_visible()
                page.get_by_role('button',name='영상 수정 후 다시 게시',exact=True).click()
                expect(confirmation).not_to_be_checked()
                expect(confirmation).to_be_enabled()
                confirmation.check()
                expect(button).to_be_enabled()
                expect(panel.get_by_label('게시 기준일')).to_have_value('2026-11-04')
                panel.get_by_label('게시 기준일').fill('2026-11-03')
                if mode=='rerender_duplicate':
                    other=context.new_page();other.goto(url,wait_until='networkidle')
                    other.get_by_role('button',name='영상 수정 후 다시 게시',exact=True).click()
                    other.get_by_role('checkbox',name='InfoX에서 검토·수정 후 저장했으며, 현재 영상으로 게시합니다').check()
                    other_button=other.get_by_role('button',name='편집 완료 · 렌더 및 유튜브 업로드',exact=True)
                    expect(other_button).to_be_enabled()
                button.click()
                if mode=='rerender_duplicate':
                    expect(side.get_by_role('progressbar')).to_have_attribute('value','42')
                    other_button.click();gate.set()
                expect(status).to_have_text('업로드 완료 · 링크 복사 완료',timeout=15000)
                if mode=='rerender_duplicate': expect(other_button).to_have_count(0,timeout=15000)
                expect(page.get_by_role('link',name='https://youtu.be/ZYXWVUTSRQP')).to_be_visible()
                expect(panel.get_by_label('게시 기준일')).to_have_value('2026-11-03')
                page.get_by_role('button',name='펼치기 InfoX 수기 검토·수정·게시',exact=True).click()
                panel.get_by_text('이전 게시 회차 (1)',exact=True).click()
                expect(panel.get_by_role('link',name='https://youtu.be/abcdefghijk')).to_be_visible()
                assert first_calls==fake.calls==['render','metadata_generate','metadata_update','upload']
                assert clipboard.values==['https://youtu.be/abcdefghijk','https://youtu.be/ZYXWVUTSRQP']
                before=list(fake.calls);copies=list(clipboard.values);postcount=len(posts)
                page.reload(wait_until='networkidle')
                expect(panel.get_by_label('게시 기준일')).to_have_value('2026-11-03')
                assert fake.calls==before and clipboard.values==copies and len(posts)==postcount
                assert not unexpected and not errors,(unexpected,errors)
                images=root/'work/rerender';images.mkdir(parents=True,exist_ok=True)
                page.locator('.infox-preparation').screenshot(path=str(images/f'{mode}.png'))
                return
            expect(panel.get_by_label('게시 기준일')).to_have_value('2026-11-04')
            expect(panel.get_by_label('게시 기준일')).to_be_disabled()
            expect(button).to_have_count(0)
            before=list(fake.calls); copies=list(clipboard.values); postcount=len(posts)
            page.reload(wait_until='networkidle')
            expect(panel.get_by_label('게시 기준일')).to_have_value('2026-11-04')
            assert fake.calls==before and clipboard.values==copies and len(posts)==postcount
            steps=['render','metadata_generate','metadata_update','upload']
            if mode.startswith('failure_'): steps=steps[:steps.index(mode.removeprefix('failure_'))+1]
            if mode in ('lost_ack','restart'): steps=['render']
            assert fake.calls==steps, fake.calls
            assert not unexpected and not errors,(unexpected,errors)
            if mode=='success':
                images=root/'work/first-publish'; images.mkdir(parents=True,exist_ok=True)
                page.locator('.infox-preparation').screenshot(path=str(images/'publish-panel.png'))
            if mode in ('voice_review','review_changed'):
                images=root/'.runtime/voice-review-qa'; images.mkdir(parents=True,exist_ok=True)
                page.locator('.infox-preparation').screenshot(path=str(images/f'{mode}.png'))
        finally:
            gate.set()
            if browser: browser.close()
            server.should_exit=True; thread.join(timeout=15)


def main():
    root=Path(__file__).resolve().parents[1]
    modes=('warning','success','initialization','failure_render','failure_metadata_generate','failure_metadata_update','failure_upload',
           'lost_ack','duplicate','reload','restart','clipboard_failure',
           'rerender','rerender_duplicate','rerender_lost_response','voice_review','review_changed')
    parser=argparse.ArgumentParser()
    parser.add_argument('--mode',action='append',choices=modes)
    selected=parser.parse_args().mode or modes
    with sync_playwright() as playwright:
        for mode in selected:
            scenario(playwright,root,mode)
    print(f'PASS: {len(selected)} publication browser scenarios; external requests 0.',flush=True)


if __name__=='__main__': main()
