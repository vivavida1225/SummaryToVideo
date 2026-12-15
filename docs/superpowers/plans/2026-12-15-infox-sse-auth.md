# InfoX 프로젝트 생성 후 제작이 시작되지 않는 문제

2026-12-15 조사 및 수정 계획. 사용자 요청에 따라 신규 제작·게시의 연결과 오류 안내에 적용한다. 기존 실패 작업의 복구·재전송은 제외한다.

## 확인한 원인

프로젝트 생성과 실제 영상 제작은 별도 요청이다. 프로젝트 생성 시점에 대본은 이미 서버에 저장됐다. 현재 백엔드의 쿠키 방식으로는 제작 직전 이벤트 스트림(SSE) 인증이 거절된다. 그래서 제작 시작 요청을 보내기 전에 멈춘다.

| 작업 생성 시각(한국 시간) | 확정 revision | 서버 입력과 확정본 | 프로젝트 / 제작 접수 기록 | 서버 영상 장면 / 내레이션이 있는 장면 |
|---|---:|---|---|---|
| 12월 10일 15시 37분 09초 | 0 | 일치 | accepted / accepted | 5 / 5 |
| 12월 11일 15시 35분 18초 | 3 | 일치 | accepted / not_sent | 3 / 0 |
| 12월 11일 15시 39분 04초 | 1 | 일치 | accepted / not_sent | 3 / 0 |
| 12월 14일 15시 35분 25초 | 0 | 일치 | accepted / not_sent | 3 / 0 |

작업별 원본 또는 저장한 편집본, 로컬 실행 스냅샷, 같은 video_id로 재조회한 `context.data.inputText`, `stage1_model.scenes[].voiceover` 및 `context`를 대조했다. 실패 3건 모두 5줄이 순서대로 일치했고 제작 요청 시각과 task ID가 없었다. `video.scenes`는 제작 결과를 담는 별도 영역이다. 실패 당시의 원격 HTTP 응답은 로컬에 남아 있지 않아 서버의 정책 변경 일시까지 특정할 수는 없다.

### 오류가 잘못 표시되는 경로

1. `backend/infox/service.py`의 `creation_body`로 프로젝트를 생성하고 `backend/infox/manager.py`의 `_execute`가 영상 상태를 읽는다.
2. `backend/app.py`의 제작·게시 클라이언트는 `backend/infox/client.py`의 기본값인 `stream_auth='cookie'`를 사용한다. 일반 조회와 달리 이 모드의 `events()`는 Authorization 헤더를 추가하지 않는다. 실제 검증 세션에는 쿠키가 없었다.
3. 실패 3건의 기존 video_id 각각에 대해 `GET /api/stream?channel=infox:{video_id}`를 재검사했다. cookie는 모두 HTTP 401, bearer는 모두 해당 채널의 `connection / connected`를 반환했다. 기존 영상에 제작 요청은 보내지 않았다.
4. `_pump`는 인증 오류를 큐에 넣고 종료한다. `_execute`는 연결 신호만 최대 15초 기다리며, 큐를 읽는 `_track`은 그 뒤에 실행된다. 따라서 인증 오류가 가려지고 `completion_unconfirmed`로 기록된다. 실제로는 `GET /infomaxai/worker/infox_generate_type_text/{video_id}`를 아직 호출하지 않았다.

### 실제 재현

별도 로컬 실행 저장소에서 기존 RunService·RunManager를 이용했다. 초안 검증 이후의 에셋 처리만 중단했다. 프로젝트 생성 전에 실행 식별자를 기록했고 요청별 접수 기록을 보존했다.

- 첫 시험에서는 기본 설정으로 401과 `needs_attention / completion_unconfirmed`를 재현했다. 프로젝트 한 건이 생성되고 제작은 미전송이었다. 같은 실행과 video_id에서 스트림 인증만 bearer로 바꿔 계속하자 제작 접수와 해당 task의 완료 이벤트, 서버 초안 준비를 확인했다. PowerShell에서 시험 문구의 한글이 물음표로 바뀌어 이 건은 전송 흐름만 검증했다.
- 두 번째 시험에서는 전송 전에 한글 5줄을 확인했고 처음부터 bearer로 연결했다. 해당 task의 완료 이벤트를 수신하고 약 59초 후 `draft_ready`에 도달했다. 재조회한 5개 장면 모두 `voiceover.content`와 시간 정보가 있는 자막이 각 입력 줄과 일치했다. 음성 파일 참조·길이·설정도 검증을 통과했다. 서버에서 확인한 최종 제목은 ‘아침의 작은 일상’이다.
- 두 시험의 로컬 기록은 각각 `.runtime/infox-sse-check-20261215`, `.runtime/infox-sse-ko-20261215`에 격리했다. 두 시험 프로젝트 모두 InfoX에 남아 있다.

Windows computer-use 연결은 native pipe 오류로 사용할 수 없어 프로젝트의 Python 클라이언트로 실서버를 확인했다. 브라우저의 현재 요청 형식, 편집기 화면과 실제 재생은 확인하지 않았다. 렌더·업로드는 실행하지 않았다.

## 수정 순서와 수용 기준

1. **실행 환경에서 Bearer 사용.** `backend/app.py`의 제작 및 게시 팩터리 두 곳에 `stream_auth='bearer'`를 지정한다. 게시도 같은 스트림에 의존하므로 모의 검증에 포함한다. 기존 게시 타임아웃을 유지한다. 진단 CLI는 운영과 같은 방식을 기본으로 하고 cookie는 비교 옵션으로 둔다. 기존 인증 갱신 한도와 고정 origin을 유지한다. 대본 필드, 제목·요약의 빈 문자열, 템플릿과 음성 설정은 그대로 둔다.
2. **연결과 제작 완료를 구분.** `RunManager._execute`가 올바른 채널의 연결, 인증 거절, 스트림 종료, 기한 만료를 구분하게 한다. 최초 연결 전에 401 갱신 실패나 403이 오면 즉시 `authentication_required`, 연결 기한 만료는 `connection_interrupted`를 사용한다. 연결이 끊기면 연결 표시를 해제하고 전송 직전에 재확인한다. 조기 이벤트를 유실하지 않고 대기 태스크를 정리한다. `completion_unconfirmed`는 제작이 접수된 뒤 완료를 확인하지 못한 경우에만 쓴다.
3. **안내.** `frontend/src/App.vue`에서 프로젝트 생성과 제작 미전송을 접수 기록으로 구분한다. 실제 제작을 시작하는 기존 버튼의 문구를 명확하게 표시한다. 기존 실행의 복구 기능을 추가하지 않으며 과거 기록은 그대로 둔다.
4. **회귀 검증.** `tests/test_infox_sse.py`, `tests/test_infox_generation.py`, `tests/test_infox_publishing_manager.py`와 앱 팩터리 테스트에서 헤더, 갱신 1회, 403, 무응답, 다른 채널, 연결 직후 끊김, 조기 완료, 중복 클릭, 접수 불명확, 재시작을 검증한다. 제작 전 연결 실패 시 worker 호출 0회, 정상 신규 제작 시 프로젝트와 worker 호출 각 1회가 기준이다. 올바른 task 완료와 `verify_draft`의 장면·음성·자막 검증을 모두 요구한다. 생성 결과의 문구 일치를 새로운 필수 조건으로 넣지 않는다.
5. **적용 확인.** `docs/infox/phase1-connection.md`와 README에 현재 인증 방식과 미전송 안내를 반영한다. 프로젝트 가상환경에서 관련 테스트와 전체 pytest, 프런트엔드 테스트·빌드, 모의 브라우저 검증을 수행한다. 실행 중인 작업이 없을 때 기존 런처로 서버 상태를 확인한다. 수정 후 실서버 연결은 기존 테스트 영상의 읽기 전용 SSE로 점검한다. 실제 게시 동작은 별도 범위다.
