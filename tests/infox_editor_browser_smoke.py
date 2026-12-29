"""Phase 7: real local API + Edge, synthetic InfoX responses and routed editor.

No production project, generation, video save, credentials or remote requests.
The editor route is controlled, and cannot establish real login/playback.
"""

import argparse
import asyncio
import json
import shutil
import socket
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from backend.app import create_app
from backend.config import Settings
from tests.test_api import Clipboard
from tests.test_infox_generation import FakeClient, prepared


class MissingKospiClient(FakeClient):
    async def video_state(self, video_id):
        from tests.test_infox_market_close import market_asset, recorded_slot
        state = await super().video_state(video_id)
        if not self.saved:
            layers = state['video']['scenes'][0]['rootShape']['layers']
            layers['second'] = layers['media']
            layers['media'] = recorded_slot(market_asset('KOSDAQ'))
            layers['ROOT']['child'].append('second')
        return state

    async def search_market_close(self, market, market_date, *, skip=0):
        from tests.test_infox_market_close import market_asset
        items = [market_asset(market)] if market == 'KOSDAQ' else []
        return {'items': items, 'total': len(items), 'skip': skip, 'limit': 50}


def app_socket(extension):
    if not extension:
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('127.0.0.1', 0))
        return sock
    for port in range(8765, 8776):
        sock = socket.socket()
        try:
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(('127.0.0.1', port))
            return sock
        except OSError:
            sock.close()
    raise RuntimeError('No free SummaryToVideo launcher port')


def scenario(playwright, root, mode, *, extension=None):
    print(f'Running controlled scenario: {mode}', flush=True)
    with tempfile.TemporaryDirectory(prefix='infox-phase7-') as temporary:
        project = Path(temporary)
        shutil.copytree(root / 'frontend/dist', project / 'frontend/dist')
        warning = mode == 'opening_warning'
        store, r = prepared(project, auto_replace=warning, market_close=warning)
        app = create_app(Settings(project), clipboard=Clipboard())
        app.state.manager.store.metadata(dict(id=r.snapshot.job_id, parent_id=None, state='completed', source='clipboard',
            created_at='2026-11-02T00:00:00Z', elapsed_seconds=1, attempt=1, max_attempts=1,
            key_number=None, retry_at=None, serialized='통제 원문', compressed=r.snapshot.text,
            scene_count=2, body_char_count=20, warnings=[], error=None, validation_issues=[],
            output_dir=f'outputs/{r.snapshot.job_id}', events=[], revision=2, edited_at='2026-11-02T01:00:00Z'))
        client_type = MissingKospiClient if warning else FakeClient
        fake = client_type(store, r, disconnect=True)
        gate = threading.Event()
        original = fake.video_state
        async def gated(video_id):
            if fake.reads >= 1 and store.get(r.id).tracking.completion_seen:
                while not gate.is_set(): await asyncio.sleep(.02)
            return await original(video_id)
        fake.video_state = gated
        app.state.infox_manager.client_factory = lambda: fake
        sock = app_socket(extension)
        address = sock.getsockname()
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True); thread.start()
        browser = None
        context = None
        worker = None
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline: time.sleep(.02)
            assert server.started
            if extension:
                profile = project / 'browser'
                context = playwright.chromium.launch_persistent_context(
                    str(profile), channel='msedge', headless=False,
                    args=['--enable-unsafe-extension-debugging', '--remote-debugging-port=0'],
                    ignore_default_args=['--disable-extensions'],
                    viewport={'width': 1440, 'height': 1000},
                )
                # Only this temporary profile accepts the extension through its loopback DevTools connection.
                port, endpoint = (profile / 'DevToolsActivePort').read_text().splitlines()
                isolated = playwright.chromium.connect_over_cdp(f'ws://127.0.0.1:{port}{endpoint}')
                try:
                    session = isolated.new_browser_cdp_session()
                    session.send('Extensions.loadUnpacked', {'path': str(extension)})
                finally:
                    isolated.close()
            else:
                browser = playwright.chromium.launch(channel='msedge', headless=True)
                context = browser.new_context(viewport={'width': 1440, 'height': 1000})
            studio_requests, editor_requests, unexpected, errors = [], [], [], []
            lost_ack = False
            def route(request_route):
                nonlocal lost_ack
                request = request_route.request
                if request.url.startswith(url):
                    if (mode == 'lost_ack' and not lost_ack and request.method == 'POST'
                            and '/editor-attempts/' in request.url and request.post_data_json.get('state') == 'navigate_intent'):
                        # Local server committed the intent, but its response is lost.
                        request_route.fetch(); lost_ack = True; request_route.abort()
                    else: request_route.continue_()
                elif request.url == 'https://infox2.infomaxai.com/studio/home':
                    studio_requests.append(request.url)
                    request_route.fulfill(status=200, content_type='text/html', body='<h1>Controlled studio</h1>',
                                          headers={'Set-Cookie': 'studio_session=mock; Path=/; Secure; HttpOnly'})
                elif request.url == 'https://infox2.infomaxai.com/studio/library/videos/video-1?chatboxView=script':
                    editor_requests.append(request.url)
                    signed_in = 'studio_session=mock' in request.all_headers().get('cookie', '')
                    heading = 'Controlled editor: signed in' if signed_in else 'Controlled editor: login required'
                    request_route.fulfill(status=200, content_type='text/html', body=f'<h1>{heading}</h1>')
                else:
                    unexpected.append(request.url); request_route.abort()
            context.route('**/*', route)
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            context.add_init_script(f"sessionStorage.setItem('market-compressor.job-id', '{r.snapshot.job_id}')")
            page.add_init_script("""(() => {
              window.appFocusRequests = 0;
              window.editorFocusRequests = 0;
              const focusApp = window.focus.bind(window);
              window.focus = () => { window.appFocusRequests++; focusApp(); };
              const nativeOpen = window.open.bind(window);
              window.open = (...args) => {
                const tab = nativeOpen(...args);
                if (!tab) return null;
                return {
                  get closed() { return tab.closed; },
                  set opener(value) { tab.opener = value; },
                  get document() { return tab.document; },
                  close() { tab.close(); },
                  focus() { window.editorFocusRequests++; tab.focus(); },
                  location: {
                    set href(url) { tab.location.href = url; },
                    replace(url) { tab.location.replace(url); },
                  },
                };
              };
            })()""")
            page.goto(url, wait_until='networkidle')
            def active_tab():
                return worker.evaluate('async () => (await chrome.tabs.query({active:true, lastFocusedWindow:true}))[0].id')

            if extension:
                page.bring_to_front()
            # A restored confirmation never starts by itself; the user continues explicitly.
            start = page.get_by_role('button', name='확정본으로 제작 계속', exact=True)
            expect(start).to_be_enabled(timeout=15000)
            assert not context.cookies('https://infox2.infomaxai.com')
            if mode == 'blocked':
                page.evaluate('window.open = () => null')
                start.click()
                expect(page.get_by_text('팝업이 차단되었거나', exact=False)).to_be_visible()
                assert len(context.pages) == 1
            else:
                if mode == 'assignment_failed':
                    page.evaluate("""() => {
                      const nativeOpen = window.open.bind(window);
                      window.open = (...args) => {
                        const tab = nativeOpen(...args);
                        return tab && {get closed(){return tab.closed}, set opener(v){tab.opener=v},
                          get document(){return tab.document}, close(){tab.close()},
                          location:{set href(url){tab.location.href=url},
                            replace(){throw new Error('controlled navigation failure')}}};
                      };
                    }""")
                page_opened = context.expect_page if extension else page.expect_popup
                with page_opened() as pending: start.click()
                waiting = pending.value
                expect(waiting.get_by_role('heading', name='Controlled studio')).to_be_visible()
                expect(page.get_by_text('대기 탭 확보', exact=False)).to_be_visible()
                if extension:
                    assert page.evaluate('window.appFocusRequests') == 0
                    worker = context.service_workers[0] if context.service_workers else context.wait_for_event('serviceworker')
                    owned = worker.evaluate('async () => chrome.storage.session.get(null)')
                    assert len(owned) == 1
                    key, app_tab_id = next(iter(owned.items()))
                    editor_tab_id = int(key.removeprefix('waiting-tab:'))
                    assert active_tab() == app_tab_id
                else:
                    assert page.evaluate('window.appFocusRequests') == 1
                assert page.evaluate('window.editorFocusRequests') == 0
                assert not editor_requests
                if mode == 'closed':
                    waiting.close()
                    expect(page.get_by_text('대기 탭이 닫혔습니다.', exact=False)).to_be_visible()
                if mode == 'reload': page.reload(wait_until='networkidle')
                if mode == 'backend_restart':
                    expect(page.get_by_text('완료 신호 수신 · 대본·음성·자막 확인 중', exact=True)).to_be_visible(timeout=10000)
                    server.should_exit = True; thread.join(timeout=10)
                    assert not thread.is_alive()
                    app = create_app(Settings(project), clipboard=Clipboard())
                    app.state.infox_manager.client_factory = lambda: fake
                    sock = socket.socket(); sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); sock.bind(address)
                    server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
                    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True); thread.start()
                    deadline = time.monotonic() + 10
                    while not server.started and time.monotonic() < deadline: time.sleep(.02)
                    assert server.started
                if mode == 'duplicate':
                    # Another real browser tab cannot acquire the automatic claim.
                    other = context.new_page(); other.goto(url, wait_until='networkidle')
                    second = other.evaluate("""async id => {
                      const {token} = await (await fetch('/api/session')).json();
                      return (await fetch(`/api/infox-runs/${id}/editor-attempts`, {method:'POST',
                        headers:{'Content-Type':'application/json','X-App-Token':token},
                        body:JSON.stringify({attempt_id:'b'.repeat(32),mode:'automatic',tab_state:'created'})})).json()
                    }""", r.id)
                    assert not second['claimed']; other.close()
            gate.set()
            def verified_result(timeout=5000):
                if warning:
                    step = page.get_by_role('region', name='자동 제작·검사', exact=True)
                    expect(step.get_by_role('alert')).to_contain_text('코스피 (검색 결과 없음)', timeout=timeout)
                    expect(step.get_by_text('2장면 즐겨찾기 영상 2개 자동 배치 및 저장 완료')).to_be_visible(timeout=timeout)
                    return
                expect(page.get_by_role('region', name='자동 제작·검사', exact=True)).to_have_attribute('data-status', 'done', timeout=timeout)
                # The finished production step is folded; expand it to read the save record.
                toggle = page.get_by_role('button', name='펼치기 자동 제작·검사', exact=True)
                if toggle.count(): toggle.click()
                expect(page.get_by_text('무변경 재조회 검증 완료 · 서버 저장 없음', exact=True)).to_be_visible()
            automatic = mode in ('duplicate', 'normal', 'backend_restart', 'opening_warning')
            if worker and automatic:
                expect(waiting.get_by_role('heading', name='Controlled editor: signed in')).to_be_visible(timeout=20000)
                assert active_tab() == editor_tab_id
                page.bring_to_front()
            verified_result(20000)
            confirmation = page.get_by_role('checkbox', name='InfoX에서 검토·수정 후 저장했으며, 현재 영상으로 게시합니다')
            if automatic:
                expect(waiting.get_by_role('heading', name='Controlled editor: signed in')).to_be_visible()
                expect(page.get_by_text('브라우저에 편집 URL 이동을 요청했습니다.', exact=False)).to_be_visible()
                expect(confirmation).to_be_enabled()
                expect(confirmation).not_to_be_checked()
                expect(page.get_by_role('button', name='편집 완료 · 렌더 및 유튜브 업로드', exact=True)).to_be_disabled()
                assert store.get(r.id).review_mode == 'manual_review'
                if worker:
                    assert page.evaluate('window.editorFocusRequests') == 0
                else:
                    assert page.evaluate('window.editorFocusRequests') == 1
                assert len(editor_requests) == 1
                page.get_by_role('button', name='로그인 필요 상태 기록', exact=True).click()
                expect(page.get_by_text('사용자가 로그인 필요 상태를 기록했습니다.', exact=False)).to_be_visible()
            else:
                page.wait_for_timeout(1200)
                assert not editor_requests
                expect(confirmation).to_be_disabled()
                assert store.get(r.id).review_mode == 'automatic'
                assert page.evaluate('window.editorFocusRequests') == 0
                if mode == 'assignment_failed':
                    expect(page.get_by_text('브라우저 이동 요청이 실패했습니다.', exact=False)).to_be_visible()
                if mode == 'lost_ack':
                    expect(page.get_by_text('브라우저 이동 결과가 불명확합니다.', exact=False)).to_be_visible()
            page.reload(wait_until='networkidle')
            verified_result()
            page.wait_for_timeout(1200)
            assert len(editor_requests) == (1 if automatic else 0)
            if automatic:
                expect(confirmation).to_be_enabled()
                expect(confirmation).not_to_be_checked()
            with page.expect_popup() as reopened:
                button_name = '편집기 다시 열기' if automatic else 'InfoX에서 검토·수정'
                page.get_by_role('button', name=button_name, exact=True).click()
            expect(reopened.value.get_by_role('heading', name='Controlled editor:', exact=False)).to_be_visible()
            page.bring_to_front()
            try:
                expect(page.get_by_text('브라우저에 편집 URL 이동을 요청했습니다.', exact=False)).to_be_visible(timeout=10000)
            except AssertionError:
                print(json.dumps({'scenario':mode,'latest_browser_attempt':store.latest_editor(r.id),
                                  'page_errors':errors}, ensure_ascii=True), flush=True)
                raise
            page.get_by_role('button', name='이동 실패 상태 기록', exact=True).click()
            expect(page.get_by_text('브라우저 이동 요청이 실패했습니다.', exact=False)).to_be_visible()
            count = len(editor_requests)
            page.reload(wait_until='networkidle'); page.wait_for_timeout(1200)
            assert len(editor_requests) == count
            for width in (390,1440):
                page.set_viewport_size({'width':width,'height':1000})
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                if mode == 'normal' and not extension:
                    page.screenshot(path=str(root / f'.runtime/infox-phase7-{width}.png'), full_page=True)
            final = store.get(r.id)
            assert final.asset_save.state == ('saved_verified' if warning else 'unchanged_verified')
            assert final.snapshot == r.snapshot
            assert len(studio_requests) == (0 if mode == 'blocked' else 1)
            assert fake.calls == ['project','generation'] and not unexpected and not errors
            return {'scenario':mode,'passed':True,'editor_requests':count,'remote_writes':0}
        finally:
            gate.set()
            if context: context.close()
            if browser and browser.is_connected(): browser.close()
            server.should_exit = True; thread.join(timeout=10); sock.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--opening-warning', action='store_true', help='Exercise verified favorites with a missing KOSPI video')
    parser.add_argument('--extension', action='store_true', help='Run the installed-extension flow in an isolated Edge profile')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    with sync_playwright() as playwright:
        if args.opening_warning:
            print(scenario(playwright, root, 'opening_warning', extension=root / 'edge-extension' if args.extension else None))
            return
        if args.extension:
            for mode in ('normal', 'closed', 'lost_ack'):
                print(scenario(playwright, root, mode, extension=root / 'edge-extension'))
            print('PASS: extension leaves the app tab selected and activates the same InfoX project tab after verification')
            return
        results = [scenario(playwright, root, mode) for mode in
                   ('normal','duplicate','blocked','closed','reload','assignment_failed','lost_ack','backend_restart')]
    report = {'controlled_local_api_edge': results, 'actual_infox_editor':False,
              'actual_login_or_playback_verified':False, 'uncontrolled_external_network_requests':0,
              'editor_url_requests_intercepted':True}
    (root / 'docs/infox/phase7-browser-verification.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print('PASS: 8 local API/Edge scenarios; waiting/verified navigation, duplicate owner, blocked/closed/reload, assignment failure, lost acknowledgement, backend restart, explicit reopen and failure/login reporting; no external network requests')


if __name__ == '__main__': main()
