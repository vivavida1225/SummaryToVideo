"""Resolve the two opening market-close videos from general video search."""

import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import math

from .assets import _reference
from .client import RETRYABLE
from .errors import InfoXError
from .favorites import video_candidate_fields
from .plan_models import (
    MARKETS, MarketAttempt, MarketCandidateCheck, MarketCloseCandidate, MarketClosePlacement, PlanError, ReplacementChoice,
    ReplacementClip, independent_opening, market_close_targets,
)
from .replacement import _ephemeral, _scene_frames, _target_node, apply_replacements


MARKET_NAMES = {'KOSPI': '코스피', 'KOSDAQ': '코스닥'}
RETRY_DELAYS = (2, 5)


def _title(market, market_date):
    return f'{MARKET_NAMES[market]} 종가 지수({market}) {date.fromisoformat(market_date):%y-%m-%d}'


def _created_at(raw):
    # Persist a parsed timestamp only, never arbitrary API text or signed URLs.
    try:
        value = datetime.fromisoformat(raw.get('created_at'))
        return value.isoformat()
    except (TypeError, ValueError):
        return None


async def _find(client, market, market_date, target, scene_frames, frozen, phase):
    skip = 0
    title = _title(market, market_date)
    started = datetime.now(timezone.utc).isoformat()
    checks = []

    def result(reason, found=None, *, retry=False):
        attempt = MarketAttempt(market=market, phase=phase, searched_at=started, required_frames=scene_frames,
                                result_count=skip, matched_count=len(checks), candidates=tuple(checks), reason=reason)
        return found, attempt, retry

    for _ in range(20):
        try:
            page = await client.search_market_close(market, market_date, skip=skip)
        except InfoXError as error:
            if error.code in ('auth_expired', 'permission_denied', 'configuration_error'):
                return result('authentication_required')
            return result('api_error', retry=error.code in RETRYABLE)
        items = page['items']
        # General search can report fewer total results than the items it actually returns.
        if page['skip'] != skip or page['limit'] != 50 or len(items) > 50:
            return result('invalid_page')
        skip += len(items)
        options = []
        for raw in items:
            if raw.get('title') != title:
                continue
            created = _created_at(raw)
            try:
                candidate = MarketCloseCandidate(**video_candidate_fields(raw), market=market)
                placement = MarketClosePlacement(target=target, candidate=candidate)
                frames = math.floor(candidate.duration * 30)
            except (KeyError, TypeError, ValueError, OverflowError):
                checks.append(MarketCandidateCheck(created_at=created, reason='invalid_metadata'))
                continue
            if frozen is not None and placement != frozen:
                reason = 'selection_changed'
            elif placement.needs_replacement and frames < scene_frames:
                reason = 'too_short'
            elif not all(isinstance(raw.get(key), str) for key in ('segment_url_presigned', 'preview_presigned')):
                reason = 'invalid_url'
            else:
                try:
                    reason = 'not_probed' if len(_ephemeral(candidate, raw)) == 2 else 'invalid_url'
                except PlanError:
                    reason = 'invalid_url'
            if reason == 'not_probed':
                options.append((placement, raw, len(checks)))
            checks.append(MarketCandidateCheck(created_at=created, frames=frames, reason=reason))
        options.sort(key=lambda item: (item[0].needs_replacement, item[0].candidate.frame_index))
        for placement, raw, index in options:
            try:
                available = await client.favorite_segment_available(raw)
            except InfoXError as error:
                if error.code not in RETRYABLE:
                    raise
                available = False
            checks[index] = checks[index].model_copy(update={'reason': 'matched' if available else 'file_unavailable'})
            if available:
                return result('matched', (placement, raw))
        if not items or (len(items) < 50 and skip >= page['total']):
            if not checks:
                return result('title_mismatch' if skip else 'empty', retry=True)
            if any(item.reason == 'file_unavailable' for item in checks):
                return result('file_unavailable', retry=True)
            return result(checks[0].reason)
    return result('invalid_page')


async def resolve_market_close(client, run, state, *, attempts=None, phase='plan'):
    if attempts is None:
        attempts = []
    market_date = run.snapshot.market_close_date
    if market_date is None or run.replacement_plan.market_close_warning:
        return (), {}
    targets = market_close_targets(run.asset_audit)
    try:
        frames = _scene_frames(state, state['video']['scenes'][0])
    except PlanError as exc:
        raise PlanError('market_close_layout', scene=1) from exc
    frozen = {p.candidate.market: p for p in run.replacement_plan.market_close}
    async def find(market, target):
        for delay in (0, *RETRY_DELAYS):
            if delay:
                await asyncio.sleep(delay)
            found, check, retry = await _find(client, market, market_date, target, frames, frozen.get(market), phase)
            attempts.append(check)
            if not retry:
                return found
        return None

    results = await asyncio.gather(*(find(market, target) for market, target in zip(MARKETS, targets, strict=True)))
    if any(check.reason == 'authentication_required' for check in attempts):
        raise PlanError('authentication_required')
    placements, media, missing = [], {}, []
    for market, found in zip(MARKETS, results, strict=True):
        if found is None:
            missing.append(market)
        else:
            placement, raw = found
            placements.append(placement)
            media[placement.candidate.key()] = raw
    if missing:
        raise PlanError('market_close_unavailable', scene=1, markets=tuple(missing))
    return tuple(placements), media


def market_close_choices(state, placements):
    choices = []
    for placement in placements:
        if not placement.needs_replacement:
            continue
        target, candidate = placement.target, placement.candidate
        try:
            scene, _, _, _ = _target_node(state, target, whole_scene=True, market_close=True)
            frames = _scene_frames(state, scene)
        except PlanError as exc:
            raise PlanError('market_close_layout', scene=1) from exc
        clip = ReplacementClip(candidate=candidate, slot_frames=frames)
        choices.append(ReplacementChoice(target=target, candidate=candidate, slot_frames=frames, clips=(clip,)))
    return tuple(choices)


def verify_market_close(state, placements):
    for placement in placements:
        try:
            scene = state['video']['scenes'][0]
            node = scene['rootShape']['layers'][placement.target.layer_id]
            props = node['props']
            media = props['media']
            files = media.get('image_files', [])
            if not isinstance(files, list) or len(files) > 1:
                return False
            item = files[0] if len(files) == 1 else media
            is_video = node['type']['resolvedName'] == 'VideoLayer' or item.get('media_type') == 'video'
            if (scene['id'] != placement.target.scene_id or props['aigeneratable']['auto_select'] is not True
                    or not is_video or not placement.matches(_reference(item, 'video'))):
                return False
        except (KeyError, TypeError, IndexError, AttributeError):
            return False
    return True


@dataclass
class OpeningResult:
    placements: tuple[MarketClosePlacement, ...] = ()
    choices: tuple[ReplacementChoice, ...] = ()
    media: dict = field(default_factory=dict)
    error: PlanError | None = None


async def check_opening(store, client, run, state, *, phase):
    """Only opening-specific failures before any write can shrink the save scope."""
    if not run.snapshot.market_close_date or run.replacement_plan.market_close_warning:
        return run, OpeningResult()
    attempts = []
    warning = None
    try:
        placements, media = await resolve_market_close(client, run, state, attempts=attempts, phase=phase)
        choices = market_close_choices(state, placements)
        # Isolate unsupported opening media before freezing the combined plan.
        try:
            opening = apply_replacements(state, choices, ephemeral=media) if choices else state
        except PlanError as exc:
            if exc.code == 'source_changed':
                raise
            raise PlanError('market_close_layout', scene=1) from exc
        if not verify_market_close(opening, placements):
            raise PlanError('market_close_layout', scene=1)
        result = OpeningResult(placements, choices, media)
    except PlanError as error:
        if independent_opening(run) and error.code in ('market_close_unavailable', 'market_close_layout'):
            warning = error
            result = OpeningResult()
        else:
            result = OpeningResult(error=error)
    if attempts or warning:
        run = store.record_market_check(run.id, attempts=attempts, warning=warning, expected_version=run.version)
    return run, result
