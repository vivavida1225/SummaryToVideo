"""Local API + Edge: audit warnings, automatic saving and manual review with fake InfoX."""

import asyncio
import copy
import shutil
import socket
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from backend.app import create_app
from backend.config import Settings
from backend.infox.service import RunService
from backend.infox.store import RunStore
from backend.jobs import JobManager
from tests.infox_publishing_fakes import PublishClient
from tests.test_api import Clipboard
from tests.test_infox_assets import image, layer
from tests.test_infox_favorites import FavoritesClient, favorite
from tests.test_infox_generation import FakeClient


class BrowserClient(FakeClient):
    """Keep the simulated remote state and writes separate for each local run."""

    def __init__(self, store, record, *, incomplete):
        super().__init__(store, record)
        self.incomplete = incomplete
        self.favorites = FavoritesClient([favorite(), favorite(1)])
        self.favorite_segment_available = self.favorites.favorite_segment_available
        self.saved_state = None
        self.save_count = 0
        self.recheck_seen = None
        self.saving_seen = threading.Event()
        self.verifying_seen = threading.Event()

    async def search_favorites(self, **request):
        if self.recheck_seen is not None:
            await self.wait_for_ui(self.recheck_seen)
        return await self.favorites.search_favorites(**request)

    @staticmethod
    async def wait_for_ui(event):
        # Keep transient states visible until the browser has polled and checked them.
        if not await asyncio.to_thread(event.wait, 15):
            raise TimeoutError('Browser did not observe the expected stage')

    async def video_state(self, video_id):
        if self.saved_state is not None:
            await self.wait_for_ui(self.verifying_seen)
            return copy.deepcopy(self.saved_state)
        value = await super().video_state(video_id)
        value['context'] = {'type': 'text', 'data': {'inputText': self.record.snapshot.text}}
        scene = value['video']['scenes'][0]
        # Generated text may differ from the immutable input.
        scene['voiceover']['content'] = 'InfoX가 반환한 장면 대본'
        scene['voiceover']['segment_captions'][0]['text'] = 'InfoX가 반환한 표시 자막'
        if self.incomplete:
            scene['rootShape']['layers']['ROOT']['child'].append('missing-layer')
        else:
            scene['rootShape'] = {'layers': {'ROOT': {'child': ['assigned']}, 'assigned': layer({
                'title': '오래된 삼성 템플릿 제목',
                'image_files': [image('hit.jpg'), image('neutral.jpg'), image('missing.jpg')]})}}
            scene['rerank_result'] = [image('hit.jpg', tags=['삼성전자']), image('neutral.jpg', title='중립 설비')]
        return value

    async def save_video_context(self, video_id, body):
        assert self.store.get(self.record.id).asset_save.receipt_state == 'intent_recorded'
        self.save_count += 1
        await self.wait_for_ui(self.saving_seen)
        self.saved_state = await self.video_state(video_id)
        self.saved_state.update(video=copy.deepcopy(body['video']), context=copy.deepcopy(body['contextData']),
                                updated_at='2026-11-02T02:00:00Z')
        return self.saved_state['updated_at']


def main():
    root = Path(__file__).resolve().parents[1]
    job_id = '20261102_120000_000000_abcdef12'
    with tempfile.TemporaryDirectory(prefix='infox-phase2-') as temporary:
        project = Path(temporary)
        shutil.copytree(root / 'frontend/dist', project / 'frontend/dist')
        app = create_app(Settings(project), clipboard=Clipboard())
        publication = PublishClient()
        app.state.infox_publications.client_factory = lambda: publication
        manager = app.state.manager
        job = dict(id=job_id, parent_id=None, state='needs_review', source='clipboard',
            created_at='2026-11-02T00:00:00Z', elapsed_seconds=1, attempt=1, max_attempts=1,
            key_number=None, retry_at=None, serialized='정돈된 원문', compressed='처음 생성한 대본',
            scene_count=1, body_char_count=10, warnings=[], error=None,
            validation_issues=['생성 당시 검토 사유'], output_dir=f'outputs/{job_id}', events=[], revision=0, edited_at=None)
        manager.store.write_text(job_id, 'serialized.txt', job['serialized'])
        manager.store.write_text(job_id, 'compressed.txt', job['compressed'])
        manager.store.metadata(job)
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(.02)
            assert server.started
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel='msedge', headless=True)
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                errors, external_requests = [], []
                page.on('pageerror', lambda error: errors.append(str(error)))
                def local_only(route):
                    if route.request.url.startswith(url + '/'):
                        route.continue_()
                    else:
                        external_requests.append(route.request.url)
                        route.abort()
                page.context.route('**/*', local_only)
                # A blocked popup keeps manual navigation under test without visiting InfoX.
                page.add_init_script('window.open = () => null')
                page.add_init_script(f"sessionStorage.setItem('market-compressor.job-id', '{job_id}')")
                page.goto(url, wait_until='networkidle')
                editor = page.get_by_role('textbox', name='압축 결과', exact=True)
                expect(editor).to_be_editable()
                day = datetime.now(timezone(timedelta(hours=9))).strftime('%m%d')
                title = page.get_by_role('textbox', name='InfoX 영상 제목', exact=True)
                expect(title).to_have_value(f'{day}_시황영상')
                page.get_by_text('기본 제목 설정', exact=True).click()
                template = page.get_by_role('textbox', name='기본 제목 형식', exact=True)
                expect(template).to_have_value('MMDD_시황영상')
                template.fill('MMDD_검증시황')
                page.get_by_role('button', name='기본값 저장 및 현재 제목에 적용', exact=True).click()
                expect(title).to_have_value(f'{day}_검증시황')
                page.reload(wait_until='networkidle')
                expect(title).to_have_value(f'{day}_검증시황')
                title.fill('이 영상만 사용하는 제목')
                edited = '  최종 편집 😀 대본  \n\n둘째 장면'
                editor.fill(edited)
                confirm = page.get_by_role('checkbox', name='검토 사유를 확인하고 이 대본을 사용합니다')
                button = page.get_by_role('button', name='InfoX 영상 제작 시작', exact=True)
                expect(button).to_be_disabled()
                expect(page.get_by_text('검토 사유를 확인하고 사용 여부에 체크하세요.', exact=True)).to_be_visible()
                confirm.check()
                expect(button).to_be_enabled()
                # The backend manager owns admission and tracking independently of UI.
                # The controlled client is created lazily for the run the click confirms.
                run_manager = app.state.infox_manager
                clients = {}
                panel = page.get_by_role('complementary', name='InfoX 현재 상태와 다음 행동')
                produce = page.get_by_role('region', name='자동 제작·검사', exact=True)
                review = page.get_by_role('region', name='InfoX 수기 검토·수정·게시', exact=True)
                enter_review = panel.get_by_role('button', name='InfoX에서 검토·수정', exact=True)
                link = panel.get_by_role('link', name='InfoX 편집 화면 수동 열기')

                def expect_warning():
                    expect(produce).to_have_attribute('data-status', 'attention', timeout=10000)
                    expect(review).to_have_attribute('data-current', 'true')
                    expect(enter_review).to_be_enabled()
                    expect(link).to_have_count(0)

                def client_factory():
                    run = run_manager.store.latest(job_id)
                    if run.id not in clients:
                        clients[run.id] = BrowserClient(run_manager.store, run, incomplete=not clients)
                    return clients[run.id]

                run_manager.client_factory = client_factory
                start_requests = []
                page.on('request', lambda req: start_requests.append(req.url) if req.url.endswith('/start') else None)
                # One click: latest script save, snapshot confirmation, then production.
                with page.expect_response(lambda response: response.url.endswith('/infox-runs')
                        and response.request.method == 'POST') as prepared:
                    button.click()
                assert prepared.value.status == 201
                record = prepared.value.json()
                assert record['snapshot']['text'] == edited
                assert record['snapshot']['settings']['title'] == '이 영상만 사용하는 제목'
                assert record['snapshot']['revision'] == manager.get(job_id)['revision']
                assert len(record['snapshot']['scenes']) == 2
                assert record['project']['state'] == 'not_sent'
                expect_warning()
                fake = clients[record['id']]
                assert fake.calls == ['project', 'generation'] and len(start_requests) == 1
                expect(page.get_by_role('button', name='InfoX 영상 제작 시작', exact=True)).to_have_count(0)
                # Disk restoration through fresh service/store instances.
                app.state.infox_runs = RunService(JobManager(Settings(project)), RunStore(project))
                manager.jobs.clear()
                page.reload(wait_until='networkidle')
                expect_warning()
                assert app.state.infox_runs.get(record['id']).snapshot.text == edited
                page.get_by_role('button', name='펼치기 제작 준비', exact=True).click()
                page.get_by_text('기본 제목 설정', exact=True).click()
                template.fill('MMDD_다음영상')
                page.get_by_role('button', name='기본값 저장 및 현재 제목에 적용', exact=True).click()
                expect(title).to_have_value(f'{day}_다음영상')
                assert app.state.infox_runs.get(record['id']).snapshot.settings.title == '이 영상만 사용하는 제목'
                page.reload(wait_until='networkidle')
                page.get_by_role('button', name='펼치기 제작 준비', exact=True).click()
                expect(title).to_have_value('이 영상만 사용하는 제목')
                page.get_by_text('기본 제목 설정', exact=True).click()
                expect(template).to_have_value('MMDD_다음영상')
                page.get_by_text('기본 제목 설정', exact=True).click()
                editor.fill('새로운 수정본')
                expect(page.get_by_text('현재 편집본 또는 설정이 확정본과 다릅니다.', exact=True)).to_be_visible()
                assert app.state.infox_runs.get(record['id']).snapshot.text == edited
                def evidence():
                    summary = page.get_by_text('장면별 검사·교체 근거', exact=True)
                    if summary.locator('xpath=..').get_attribute('open') is None: summary.click()
                evidence()
                expect(page.get_by_role('region', name='기업 에셋 검사 결과')).to_be_visible()
                expect(produce.get_by_text('배정 구조나 필수 정보를 확인하지 못했습니다.', exact=True)).to_be_visible()
                assert fake.calls == ['project', 'generation']
                assert run_manager.store.get(record['id']).tracking.draft.ready
                assert run_manager.store.get(record['id']).snapshot.text == edited
                page.reload(wait_until='networkidle')
                expect_warning()
                assert len(start_requests) == 1 and fake.calls == ['project', 'generation']
                evidence()
                # Reinspection changes only asset metadata, never the transmission snapshot.
                fake.incomplete = False
                page.get_by_role('button', name='배정 에셋 다시 검사', exact=True).click()
                expect(page.get_by_text('기업명 검출 1 · 메타데이터 미검출 2 · 확인 불가 1 · 즐겨찾기 예외 0', exact=True)).to_be_visible(timeout=10000)
                expect(page.get_by_text('삼성전자 · tags[0]', exact=True)).to_be_visible()
                expect(page.get_by_text('해당 파일의 검사할 메타데이터가 없습니다.', exact=True)).to_be_visible()
                expect(page.get_by_text('확인 불가 항목은 미검출처럼 교체 대상에서 제외하며, 다음 단계 진행을 막지 않습니다.', exact=True)).to_be_visible()
                page.reload(wait_until='networkidle')
                evidence()
                expect(page.get_by_text('기업명 검출 1 · 메타데이터 미검출 2 · 확인 불가 1 · 즐겨찾기 예외 0', exact=True)).to_be_visible()
                expect(page.get_by_text('교체 계획 검증 완료 · 서버에는 저장하지 않았습니다.', exact=True)).to_be_visible(timeout=10000)
                assert run_manager.store.get(record['id']).stage == 'replacement_planned'
                assert run_manager.store.get(record['id']).snapshot.text == edited
                assert fake.calls == ['project', 'generation'] and len(start_requests) == 1
                # Keep the unknown metadata and plan only the detected asset.
                # Favorite titles containing a restricted company remain eligible.
                expect(page.get_by_text('대체 대상 1개 · 배치 클립 1개 · 서로 다른 에셋 1개', exact=True)).to_be_visible()
                chosen = run_manager.store.get(record['id']).replacement_plan.selections
                assert len(chosen) == 1 and len(chosen[0].clips) == 1
                assert chosen[0].clips[0].candidate.id in {'item-0', 'item-1'}
                page.reload(wait_until='networkidle')
                evidence()
                expect(page.get_by_text('교체 계획 검증 완료 · 서버에는 저장하지 않았습니다.', exact=True)).to_be_visible()
                fake.recheck_seen = threading.Event()
                page.get_by_role('button', name='고정한 교체 계획 다시 확인', exact=True).click()
                expect(produce.get_by_text('후보 선택과 로컬 변환을 확인하는 중…', exact=True)).to_be_visible()
                fake.recheck_seen.set()
                expect(page.get_by_text('교체 계획 검증 완료 · 서버에는 저장하지 않았습니다.', exact=True)).to_be_visible(timeout=10000)
                assert run_manager.store.get(record['id']).replacement_plan.selections == chosen
                assert run_manager.store.get(record['id']).favorite_replacements == ()
                assert fake.calls == ['project','generation'] and len(start_requests) == 1
                # The primary action now enters manual review. Verify its gate and
                # keep the frozen, unsaved plan separate from automatic saving.
                enter_review.click()
                expect(link).to_have_attribute('href', 'https://infox2.infomaxai.com/studio/library/videos/video-1?chatboxView=script')
                expect(page.get_by_role('button', name='배정 에셋 다시 검사', exact=True)).to_have_count(0)
                reviewed = run_manager.store.get(record['id'])
                assert reviewed.review_mode == 'manual_review' and reviewed.asset_save.state == 'not_started'

                # A fresh snapshot exercises automatic replacement and server readback.
                edited = '수정본 첫 장면\n수정본 둘째 장면'
                editor.fill(edited)
                confirm.check()
                with page.expect_response(lambda response: response.url.endswith('/infox-runs')
                        and response.request.method == 'POST') as new_run:
                    page.get_by_role('button', name='수정본으로 새 제작 시작', exact=True).click()
                assert new_run.value.status == 201
                automatic_id = new_run.value.json()['id']
                assert automatic_id != reviewed.id
                expect(produce.get_by_text('편집 데이터를 저장하는 중…', exact=True)).to_be_visible(timeout=10000)
                automatic = clients[automatic_id]
                automatic.saving_seen.set()
                expect(produce.get_by_text('서버를 다시 읽어 적용·보존 결과를 확인하는 중…', exact=True)).to_be_visible()
                automatic.verifying_seen.set()
                expect(produce).to_have_attribute('data-status', 'done', timeout=10000)
                final = run_manager.store.get(automatic_id)
                assert final.snapshot.text == edited
                assert final.asset_save.state == 'saved_verified' and len(final.favorite_replacements) == 1
                assert run_manager.store.get(reviewed.id) == reviewed
                def produce_open():
                    # A finished step is folded to a one-line summary; expand to read its record.
                    toggle = produce.get_by_role('button', name='펼치기 자동 제작·검사', exact=True)
                    if toggle.count(): toggle.click()
                produce_open()
                expect(page.get_by_text('서버 저장·재조회 검증 완료', exact=True)).to_be_visible()
                saved_state = automatic.saved_state
                assert automatic.save_count == 1 and saved_state['context']['data']['inputText'] == edited
                final_media = saved_state['video']['scenes'][0]['rootShape']['layers']['assigned']['props']['media']
                assert final_media['image_files'][0]['segment'] == final.replacement_plan.selections[0].candidate.segment
                assert final_media['image_files'][1]['filename'] == 'neutral.jpg'
                assert final_media['image_files'][2]['filename'] == 'missing.jpg'
                page.reload(wait_until='networkidle')
                expect(page.get_by_text('서버 저장·재조회 검증 완료', exact=True)).not_to_be_visible()
                produce_open()
                expect(page.get_by_text('서버 저장·재조회 검증 완료', exact=True)).to_be_visible()
                assert fake.save_count == 0 and automatic.save_count == 1
                assert fake.calls == automatic.calls == ['project', 'generation']
                assert start_requests == [f'{url}/api/infox-runs/{r.id}/start' for r in (reviewed, final)]
                expect(page.get_by_text('교체 계획 검증 완료 · 서버에는 저장하지 않았습니다.', exact=True)).not_to_be_visible()
                # Verify layout and capture only synthetic test data.
                # The changed script keeps the preparation step open for a new run.
                editor.fill('다음 검토용 대본')
                expect(page.get_by_role('button', name='수정본으로 새 제작 시작', exact=True)).to_be_visible()
                for width in (320, 390, 1440):
                    page.set_viewport_size({'width': width, 'height': 1000})
                    page.get_by_text('기본 제목 설정', exact=True).click()
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.get_by_role('heading', name='InfoX 영상 제작').scroll_into_view_if_needed()
                    page.screenshot(path=str(root / f'.runtime/infox-title-{width}.png'), full_page=True)
                    page.get_by_text('기본 제목 설정', exact=True).click()
                assert not errors, errors
                assert not publication.calls
                assert not external_requests, 'Unexpected external browser requests'
                browser.close()
            print('PASS: dated/editable/persisted title defaults, independent title and frozen snapshot restore; review, unified save+confirm+start, one-shot generation, audit, mixed plan/save/readback, history restore; 320/390/1440px; no external requests or navigation')
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            sock.close()


if __name__ == '__main__':
    main()
