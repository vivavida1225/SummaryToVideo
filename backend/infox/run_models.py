"""Validated, credential-free durable execution records for InfoX."""

import hashlib
from datetime import date, datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from .asset_models import AssetAudit, FavoriteReplacement
from .plan_models import ReplacementPlan
from .save_models import AssetSave


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RunError(Exception):
    def __init__(self, code: str, status_code: int = 409, run_id: str | None = None):
        self.code, self.status_code, self.run_id = code, status_code, run_id
        super().__init__(code)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True, validate_default=True)


class ProductionSettings(StrictModel):
    title: str = Field(default='시황 영상', min_length=1, max_length=200)
    description: str = Field(default='', max_length=2000)
    template_id: int = Field(default=1786, gt=0)
    voice_id: str = Field(default='e9d18b28-937c-42ae-8fe0-de92517c233f', pattern=r'^[A-Za-z0-9_-]{1,128}$')
    voice_provider: Literal['elevenlabs'] = 'elevenlabs'
    voice_speed: Literal['1.0'] = '1.0'
    target_duration: Literal[60] = 60
    asset_mode: Literal['ai_recommend'] = 'ai_recommend'
    video_matching: bool = True
    ai_image_style: Literal['photo'] = 'photo'
    ai_image_aspect_ratio: Literal['4:3'] = '4:3'
    lang: Literal['ko'] = 'ko'
    script_version: Literal['v1'] = 'v1'
    auto_replace: bool = True
    # The request default preserves idempotency digests for pre-upgrade retries.
    replacement_search: Literal['반도체', '중국 대만 반도체', ''] = '중국 대만 반도체'

    @field_validator('title')
    @classmethod
    def nonblank_title(cls, value):
        if not value.strip():
            raise ValueError('empty title')
        return value


class PrepareRunInput(StrictModel):
    intent_id: str
    revision: int = Field(ge=0)
    settings: ProductionSettings = Field(default_factory=ProductionSettings)
    review_confirmed: bool = False
    new_run: bool = False

    @field_validator('intent_id')
    @classmethod
    def valid_intent(cls, value):
        return UUID(value).hex


class Scene(StrictModel):
    line_number: int = Field(ge=1)
    scene_index: int = Field(ge=0)
    text: str


class Snapshot(StrictModel):
    job_id: str = Field(pattern=r'^\d{8}_\d{6}_\d{6}_[0-9a-f]{8}$')
    revision: int = Field(ge=0)
    text: str
    text_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    scenes: tuple[Scene, ...]
    settings: ProductionSettings
    confirmed_at: str
    review_confirmed: bool
    generation_state: Literal['completed', 'needs_review', 'failed']
    validation_issues: tuple[str, ...]
    warnings: tuple[str, ...]
    market_close_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')

    @field_validator('market_close_date')
    @classmethod
    def valid_market_close_date(cls, value):
        return date.fromisoformat(value).isoformat() if value is not None else None


class Receipt(StrictModel):
    state: Literal['not_sent', 'intent_recorded', 'accepted', 'unknown', 'rejected'] = 'not_sent'
    intent_at: str | None = None
    acknowledged_at: str | None = None


RunStage = Literal['prepared', 'creating_project', 'project_created', 'starting_generation', 'generating',
    'checking_draft', 'draft_ready', 'auditing_assets', 'assets_audited', 'selecting_favorites', 'replacement_planned', 'replacing_assets', 'saving_assets',
    'verifying_assets', 'ready_for_editor', 'needs_attention', 'failed']


class DraftCheck(StrictModel):
    identity_matches: bool = False
    # Legacy API name: scene count/required structure, not text equivalence.
    scenes_match: bool = False
    voices_ready: bool = False
    captions_ready: bool = False

    @property
    def ready(self) -> bool:
        return all((self.identity_matches, self.scenes_match, self.voices_ready, self.captions_ready))


class Tracking(StrictModel):
    completion_seen: bool = False
    task_status: Literal['waiting', 'running', 'completed', 'failed', 'unrecognized'] = 'waiting'
    progress: int | None = Field(default=None, ge=0, le=100)
    last_event_at: str | None = None
    last_checked_at: str | None = None
    event_count: int = Field(default=0, ge=0)
    reconnects: int = Field(default=0, ge=0)
    error_code: Literal['authentication_required', 'project_acceptance_unverifiable',
        'generation_acceptance_unverifiable', 'completion_unconfirmed', 'draft_not_ready',
        'remote_task_failed', 'connection_interrupted', 'internal_error'] | None = None
    draft: DraftCheck = Field(default_factory=DraftCheck)


class RunRecord(StrictModel):
    schema_version: Literal[1] = 1
    id: str = Field(pattern=r'^[0-9a-f]{32}$')
    stage: RunStage = 'prepared'
    version: int = Field(default=0, ge=0)
    created_at: str
    updated_at: str
    snapshot: Snapshot
    project: Receipt = Field(default_factory=Receipt)
    generation: Receipt = Field(default_factory=Receipt)
    video_id: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{1,128}$')
    task_id: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{1,128}$')
    tracking: Tracking = Field(default_factory=Tracking)
    asset_audit: AssetAudit = Field(default_factory=AssetAudit)
    favorite_replacements: tuple[FavoriteReplacement, ...] = ()
    replacement_plan: ReplacementPlan = Field(default_factory=ReplacementPlan)
    asset_save: AssetSave = Field(default_factory=AssetSave)
    # Legacy records and explicit audit/plan operations are read-only by default.
    continuation: Literal['manual', 'automatic'] = 'manual'
    review_mode: Literal['automatic', 'manual_review'] = 'automatic'
    manual_review_started_at: str | None = None

    @property
    def requires_reconciliation(self) -> bool:
        return (any(r.state in ('intent_recorded', 'unknown') for r in (self.project, self.generation))
                or (self.asset_save.receipt_state in ('intent_recorded', 'unknown')
                    and self.asset_save.state != 'saved_verified'))


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def public_record(record: RunRecord) -> dict:
    from .review import review_capabilities
    editor = f'https://infox2.infomaxai.com/studio/library/videos/{record.video_id}?chatboxView=script' if record.video_id else None
    return {**record.model_dump(mode='json'), **review_capabilities(record), 'requires_reconciliation': record.requires_reconciliation,
            'editor_url': editor, 'asset_counts': record.asset_audit.counts()}
