"""URL-free favorite selections and local replacement evidence, never save receipts."""

import hashlib
import json
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .asset_models import AuditModel, AssetItem, AssetReference


class PlanError(Exception):
    def __init__(self, code, *, scene=None, markets=()):
        self.code = code
        self.scene = scene
        self.markets = markets
        super().__init__(code)


class SelectionPolicy(AuditModel):
    independent_market_close: bool = False  # Keep the original policy for restored runs.
    search: Literal['반도체', '중국 대만 반도체', ''] = '반도체'
    favorites_only: Literal[True] = True
    source: Literal['video'] = 'video'
    date_from: None = None
    reuse_policy: Literal['first_usable_reuse', 'random_six_second_sequence', 'scene_favorites_v1'] = 'first_usable_reuse'
    page_size: Literal[50] = 50
    max_pages: int = Field(default=20, ge=1, le=20)
    max_probes: int = Field(default=20, ge=1, le=100)

    @property
    def by_scene(self):
        return self.reuse_policy == 'scene_favorites_v1'


class VideoCandidate(AuditModel):
    source: Literal['video'] = 'video'
    id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,128}$')
    video_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,128}$')
    bucket: str
    segment: str
    thumbnail: str
    frame_index: int = Field(ge=0)
    timestamp: float = Field(ge=0, allow_inf_nan=False)
    duration: float = Field(gt=0, allow_inf_nan=False)
    mime_type: Literal['video/mp4']
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    title: str = Field(default='', max_length=500)

    @field_validator('bucket', 'segment', 'thumbnail')
    @classmethod
    def stable_file(cls, value):
        return AssetReference.stable_reference(value)

    def key(self):
        data = [self.source, self.id, self.video_id, self.bucket, self.segment]
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


class FavoriteCandidate(VideoCandidate):
    is_favorite: Literal[True] = True


Market = Literal['KOSPI', 'KOSDAQ']
MARKETS = ('KOSPI', 'KOSDAQ')
MarketWarning = Literal['market_close_layout', 'market_close_unavailable']
CandidateReason = Literal['matched', 'invalid_metadata', 'too_short', 'invalid_url',
                          'file_unavailable', 'selection_changed', 'not_probed']


class MarketCandidateCheck(AuditModel):
    created_at: str | None = None
    frames: int | None = None
    reason: CandidateReason


class MarketAttempt(AuditModel):
    market: Market
    phase: Literal['plan', 'save']
    searched_at: str
    required_frames: int
    result_count: int
    matched_count: int
    candidates: tuple[MarketCandidateCheck, ...]
    reason: CandidateReason | Literal['empty', 'title_mismatch', 'api_error', 'authentication_required', 'invalid_page']


def independent_opening(run):
    policy = run.replacement_plan.policy
    return (policy.independent_market_close and policy.by_scene and run.snapshot.market_close_date is not None
            and run.snapshot.settings.auto_replace and len(run.snapshot.scenes) > 1)


class MarketCloseCandidate(VideoCandidate):
    market: Market


class MarketClosePlacement(AuditModel):
    target: AssetItem
    candidate: MarketCloseCandidate

    def matches(self, reference):
        c = self.candidate
        source_path, marker, _ = c.segment.rpartition('/segments/')
        filenames = {c.segment}
        if marker:
            filenames.add(f'{source_path}/video.mp4')
        return (reference.kind == 'video' and reference.filename in filenames and reference.bucket == c.bucket
                and reference.segment == c.segment and reference.video_id == c.video_id)

    @property
    def needs_replacement(self):
        return not self.matches(self.target.reference)


class SearchEvidence(AuditModel):
    source: Literal['video'] = 'video'
    search: Literal['반도체', '중국 대만 반도체', ''] = '반도체'
    favorites_only: Literal[True] = True
    date_from: None = None
    fetched_at: str
    total: int = Field(ge=0)
    pages: int = Field(ge=1)
    usable_schema_count: int = Field(ge=0)
    rejected_schema_count: int = Field(ge=0)


class ReplacementClip(AuditModel):
    candidate: FavoriteCandidate | MarketCloseCandidate
    visual: str = ''
    reason: str = ''
    generic: bool = False
    slot_frames: int = Field(gt=0)
    result_item_index: int | None = Field(default=None, ge=0)


class ReplacementChoice(AuditModel):
    target: AssetItem
    topics: tuple[str, ...] = ()
    candidate: FavoriteCandidate | MarketCloseCandidate
    slot_frames: int = Field(gt=0)
    result_item_index: int | None = Field(default=None, ge=0)
    # Empty for persisted legacy plans. candidate remains the first clip for compatibility.
    clips: tuple[ReplacementClip, ...] = ()
    available_candidates: int | None = Field(default=None, ge=1)


def plan_targets(policy, audit, scene_count):
    if not policy.by_scene:
        return tuple(item for item in audit.items if item.verdict == 'detected')
    # The first assignment anchors a whole layer. The audit and fingerprint
    # cover every original file, including all members of a mixed bundle.
    targets = []
    for index in range(1, scene_count):
        items = [item for item in audit.items if item.scene_index == index]
        if len({item.layer_id for item in items}) != 1 or any(
                item.reason == 'reference_incomplete' for item in items):
            raise PlanError('scene_layout', scene=index + 1)
        targets.append(items[0])
    return tuple(targets)


def validate_selection_targets(run, choices, market_close):
    policy = run.replacement_plan.policy
    favorites = () if policy.by_scene and not run.snapshot.settings.auto_replace else plan_targets(
        policy, run.asset_audit, len(run.snapshot.scenes))
    market_choices = tuple(x for x in choices if isinstance(x.candidate, MarketCloseCandidate))
    favorite_choices = tuple(x for x in choices if isinstance(x.candidate, FavoriteCandidate))
    required = tuple(p for p in market_close if p.needs_replacement)
    return (market_targets_match(run, market_close)
            and tuple(x.target for x in favorite_choices) == favorites
            and all(bool(x.topics) == policy.by_scene for x in favorite_choices)
            and tuple((x.target, x.candidate) for x in market_choices) ==
            tuple((p.target, p.candidate) for p in required))


def market_close_targets(audit):
    targets = tuple(item for item in audit.items if item.scene_index == 0)
    if (any(issue.scene_index == 0 and issue.code != 'metadata_unreadable' for issue in audit.issues)
            or len(targets) != len(MARKETS) or len({item.layer_id for item in targets}) != len(MARKETS)
            or any(item.item_index not in (None, 0) for item in targets)):
        raise PlanError('market_close_layout', scene=1)
    return targets


def market_targets_match(run, placements):
    if run.replacement_plan.market_close_warning:
        return independent_opening(run) and not placements
    if run.snapshot.market_close_date is None:
        return not placements
    return (tuple(p.candidate.market for p in placements) == MARKETS
            and tuple(p.target for p in placements) == market_close_targets(run.asset_audit))


class PreservationChecks(AuditModel):
    scope_preserved: bool = False
    normal_assets_preserved: bool = False
    layout_preserved: bool = False
    timing_preserved: bool = False
    references_consistent: bool = False
    old_active_references_removed: bool = False

    @property
    def ready(self):
        return all(self.model_dump().values())


class ReplacementPlan(AuditModel):
    state: Literal['not_started', 'selecting', 'selected', 'ready', 'not_needed', 'disabled', 'needs_attention'] = 'not_started'
    policy: SelectionPolicy = Field(default_factory=SelectionPolicy)
    source_version: str | None = None
    source_fingerprint: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    result_fingerprint: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    selections: tuple[ReplacementChoice, ...] = ()
    search_evidence: SearchEvidence | None = None
    market_close: tuple[MarketClosePlacement, ...] = ()
    market_close_issues: tuple[Market, ...] = ()
    market_close_warning: MarketWarning | None = None
    market_close_attempts: tuple[MarketAttempt, ...] = ()
    favorites_fingerprint: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    checks: PreservationChecks = Field(default_factory=PreservationChecks)
    checked_at: str | None = None
    error_code: Literal['audit_required', 'source_changed', 'draft_changed', 'candidates_empty',
        'no_usable_candidate', 'pagination_invalid', 'pagination_limit', 'availability_limit',
        'selection_unavailable', 'unsupported_uservideo', 'unsupported_timing', 'unsupported_media',
        'transform_invalid', 'authentication_required', 'read_failed', 'scene_layout', 'scene_candidates',
        'market_close_layout', 'market_close_unavailable'] | None = None
    error_scene: int | None = None

    @model_validator(mode='after')
    def ready_has_evidence(self):
        if self.market_close_warning and (self.market_close or any(c.target.scene_index == 0 for c in self.selections)):
            raise ValueError('opening must be untouched')
        if self.state == 'ready' and (not self.selections or not self.source_version or not self.source_fingerprint
                or not self.result_fingerprint or not self.checked_at
                or (any(isinstance(c.candidate, FavoriteCandidate) for c in self.selections) and not self.search_evidence)
                or self.error_code or not self.checks.ready):
            raise ValueError('unverified replacement plan')
        if self.state == 'selected' and (not self.selections or not self.source_fingerprint or not self.source_version):
            raise ValueError('missing fixed selection')
        return self
