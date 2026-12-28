import asyncio
import copy
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from .clipboard import WindowsClipboard
from .compression import CompressionError, Compressor, ResponseValidationError
from .config import MAX_INPUT_BYTES, Settings
from .models import model_candidates, model_provider
from .narration import decode_response
from .serializer import serialize_html
from .storage import ResultStore, read_source
from .validation import count_characters


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def job_source_date(job: dict) -> date:
    if job.get('source_date'):
        return date.fromisoformat(job['source_date'])
    if job.get('created_at'):
        return datetime.fromisoformat(job['created_at']).astimezone(timezone(timedelta(hours=9))).date()
    return date.fromisoformat(job['id'][:8])


class JobConflict(Exception):
    def __init__(self, job_id):
        self.job_id = job_id
        super().__init__('이미 진행 중인 작업이 있습니다.')


class EditConflict(ValueError):
    pass


class JobManager:
    def __init__(self, settings: Settings, *, clipboard=None, compressor_factory=None):
        self.settings = settings
        self.clipboard = clipboard if clipboard is not None else WindowsClipboard()
        self.compressor_factory = compressor_factory or (lambda **options: Compressor(settings.prompt_path, **options))
        self.store = ResultStore(settings.root)
        self.jobs, self.tasks, self.started = {}, {}, {}
        self.active_id = None

    def start(self, *, html=None, file_path=None, snapshot=None, parent_id=None, model=None,
              transcribe_numbers=False, repair_context=None, source_date: date | None = None) -> dict:
        if self.active_id:
            raise JobConflict(self.active_id)
        model = model if model is not None else self.settings.model
        candidates = model_candidates(model)
        model = candidates[0]
        keys = list(self.settings.keys(model_provider(model)))
        job_id = datetime.now().strftime('%Y%m%d_%H%M%S_%f_') + uuid.uuid4().hex[:8]
        job = dict(id=job_id, parent_id=parent_id, state='queued', source=file_path or ('이전 직렬화 결과' if parent_id else '클립보드 / 직접 입력'),
                   created_at=now(), elapsed_seconds=0, attempt=0,
                   max_attempts=len(candidates) + len(keys) - int(repair_context is not None), key_number=None,
                   retry_at=None, serialized=None, compressed=None, scene_count=None, body_char_count=None,
                   warnings=[], error=None, output_dir=f'outputs/{job_id}', events=[], model=model,
                   requested_model=model, attempted_models=[], validation_issues=[], excess_char_count=0,
                   revision=0, edited_at=None, transcribe_numbers=transcribe_numbers)
        if source_date is not None:
            job['source_date'] = source_date.isoformat()
        self.jobs[job_id] = job
        self.started[job_id] = time.monotonic()
        self.active_id = job_id
        self.tasks[job_id] = asyncio.create_task(self._execute(job_id, html, file_path, snapshot, keys, repair_context))
        return self.get(job_id)

    def get(self, job_id: str) -> dict:
        if job_id not in self.jobs:
            self.jobs[job_id] = self.store.load(job_id)
        job = copy.deepcopy(self.jobs[job_id])
        if job['state'] not in ('completed', 'failed', 'needs_review') and job_id in self.started:
            job['elapsed_seconds'] = round(time.monotonic() - self.started[job_id], 1)
        return job

    async def wait(self, job_id: str):
        if job_id in self.tasks:
            await self.tasks[job_id]

    async def close(self):
        for task in self.tasks.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)

    def retry(self, job_id: str, *, model=None) -> dict:
        original = self.get(job_id)
        if original['state'] not in ('failed', 'needs_review') or not original['serialized']:
            raise ValueError('직렬화 결과가 보관된 실패 또는 검토 필요 작업만 다시 시도할 수 있습니다.')
        requested = model if model is not None else original.get('requested_model', original.get('model', self.settings.model))
        context = None
        if original['state'] == 'needs_review':
            if not original['compressed']:
                raise ValueError('보정할 대본이 없습니다. 원문으로 새 작업을 시작하세요.')
            context = dict(previous_response=original['compressed'], validation_issues=list(original.get('validation_issues', [])))
        return self.start(snapshot=original['serialized'], parent_id=job_id, model=requested,
                          transcribe_numbers=original.get('transcribe_numbers', False), repair_context=context,
                          source_date=job_source_date(original))

    def artifact(self, job_id: str, name: str) -> str:
        if name not in {'serialized.txt', 'compressed.txt'}:
            raise ValueError('허용되지 않은 결과 파일입니다.')
        text = self.get(job_id)[name.removesuffix('.txt')]
        if text is None:
            raise FileNotFoundError('아직 결과가 생성되지 않았습니다.')
        return text

    def update_compressed(self, job_id: str, text: str, *, revision: int) -> dict:
        original = self.get(job_id)
        if original['state'] not in ('completed', 'failed', 'needs_review'):
            raise EditConflict('대본 생성이 끝난 뒤 수정할 수 있습니다.')
        if original['compressed'] is None:
            raise ValueError('수정할 대본이 없습니다.')
        if revision != original.get('revision', 0):
            raise EditConflict('다른 화면에서 대본이 변경되었습니다. 현재 수정 내용을 별도로 보관한 뒤 새로고침하세요.')
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        if len(text.encode('utf-8')) > MAX_INPUT_BYTES:
            raise ValueError('대본은 5 MiB 이하만 저장할 수 있습니다.')
        updated = copy.deepcopy(original)
        chars = count_characters(text)
        updated.update(compressed=text, revision=revision + 1, edited_at=now(),
                       body_char_count=chars, excess_char_count=0)
        # No await between revision check and persistence: competing requests cannot interleave.
        # Keep generation diagnostics as history; manual edits never invoke the model.
        self.store.save_edit(job_id, text, revision=updated['revision'], edited_at=updated['edited_at'])
        self.jobs[job_id] = updated
        return self.get(job_id)

    async def copy_result(self, job_id: str, stage: str):
        text = self.artifact(job_id, stage + '.txt')
        await asyncio.to_thread(self.clipboard.write, text)

    def _event(self, job_id: str, state: str, *, persist=True, **fields):
        job = self.jobs[job_id]
        message = fields.pop('message', None)
        job.update(state=state, **fields)
        if message:
            job['events'].append({'at': now(), 'message': message})
        job['elapsed_seconds'] = round(time.monotonic() - self.started[job_id], 1)
        if persist:
            self.store.metadata(job)

    async def _execute(self, job_id, html, file_path, snapshot, keys, repair_context):
        job = self.jobs[job_id]
        try:
            self._event(job_id, 'serializing', persist=False,
                        message='HTML을 장면별 평문으로 변환합니다.' if snapshot is None else '보관된 직렬화 결과를 불러옵니다.')
            if snapshot is None:
                source = read_source(self.settings.root, file_path) if file_path else html
                serialized = serialize_html(source or '')
            else:
                serialized = snapshot
            job['serialized'] = serialized
            job['scene_count'] = serialized.count('\n===\n') + 1
            self.store.write_text(job_id, 'serialized.txt', serialized)
            compressor = self.compressor_factory(model=job['requested_model'], keys=keys,
                                                 transcribe_numbers=job['transcribe_numbers'])
            result = await compressor.run(serialized,
                lambda state, **fields: self._event(job_id, state, **fields),
                lambda attempt, raw: self.store.write_text(job_id, f'invalid_response_{attempt}.txt', raw),
                save_raw=lambda attempt, raw: self.store.write_text(job_id, f'raw_response_{attempt}.txt', raw),
                **(repair_context or {}))
            job.update(compressed=result.text, body_char_count=result.body_char_count)
            job['warnings'].extend(result.warnings)
            self.store.write_text(job_id, 'compressed.txt', result.text)
            self._event(job_id, 'completed', retry_at=None, message='1분 압축이 완료되었습니다.')
        except asyncio.CancelledError:
            job.update(state='failed', error='서버 종료로 작업이 중단되었습니다.', retry_at=None)
        except CompressionError as exc:
            job.update(state='failed', error=self.settings.redact(str(exc)), retry_at=None)
            if isinstance(exc, ResponseValidationError):
                job.update(validation_issues=exc.validation_issues)
                if exc.requires_review:
                    job.update(state='needs_review', error=None)
                    job['events'].append({'at': now(), 'message': '검토 필요: 안전하게 자동 수정할 수 없는 부분이 있어 대본과 표시된 사유를 확인하세요.'})
            if exc.response:
                draft = decode_response(exc.response)[0]
                job.update(compressed=draft, body_char_count=count_characters(draft))
                try:
                    self.store.write_text(job_id, 'compressed.txt', draft)
                except OSError:
                    job['warnings'].append('대본 파일 저장에 실패했습니다. 화면에서 복사하거나 다운로드하세요.')
        except OSError:
            job.update(state='failed', error='파일을 읽거나 저장하지 못했습니다. 경로, 쓰기 권한, 디스크 공간을 확인하세요.', retry_at=None)
        except ValueError as exc:
            job.update(state='failed', error=self.settings.redact(str(exc)), retry_at=None)
        except Exception:
            job.update(state='failed', error='작업 중 예상하지 못한 오류가 발생했습니다. 입력과 설정을 확인하고 다시 시도하세요.', retry_at=None)
        finally:
            job['elapsed_seconds'] = round(time.monotonic() - self.started[job_id], 1)
            if job['error']:
                job['events'].append({'at': now(), 'message': job['error']})
            try:
                self.store.metadata(job)
            except (OSError, ValueError):
                job['warnings'].append('실행 기록을 파일로 저장하지 못했습니다. 화면의 결과를 다운로드하세요.')
            self.active_id = None
