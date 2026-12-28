"""Resolve the two opening market-close videos from general video search."""

import asyncio
from datetime import date
import math

from .assets import _reference
from .errors import InfoXError
from .favorites import video_candidate_fields
from .plan_models import (
    MARKETS, MarketCloseCandidate, MarketClosePlacement, PlanError, ReplacementChoice,
    ReplacementClip, market_close_targets,
)
from .replacement import _ephemeral, _scene_frames, _target_node


MARKET_NAMES = {'KOSPI': '코스피', 'KOSDAQ': '코스닥'}


def _title(market, market_date):
    return f'{MARKET_NAMES[market]} 종가 지수({market}) {date.fromisoformat(market_date):%y-%m-%d}'


async def _find(client, market, market_date, target, scene_frames, frozen):
    skip = 0
    title = _title(market, market_date)
    for _ in range(20):
        page = await client.search_market_close(market, market_date, skip=skip)
        items = page['items']
        # General search can report fewer total results than the items it actually returns.
        if page['skip'] != skip or page['limit'] != 50 or len(items) > 50:
            return None
        options = []
        for raw in items:
            if raw.get('title') != title:
                continue
            try:
                candidate = MarketCloseCandidate(**video_candidate_fields(raw), market=market)
                placement = MarketClosePlacement(target=target, candidate=candidate)
                if ((frozen is not None and placement != frozen)
                        or (placement.needs_replacement and math.floor(candidate.duration * 30) < scene_frames)):
                    continue
                if len(_ephemeral(candidate, raw)) == 2:
                    options.append((placement, raw))
            except (KeyError, TypeError, ValueError, PlanError):
                continue
        options.sort(key=lambda item: (item[0].needs_replacement, item[0].candidate.frame_index))
        for placement, raw in options:
            if await client.favorite_segment_available(raw):
                return placement, raw
        skip += len(items)
        if not items or (len(items) < 50 and skip >= page['total']):
            return None
    return None


async def resolve_market_close(client, run, state):
    market_date = run.snapshot.market_close_date
    if market_date is None:
        return (), {}
    targets = market_close_targets(run.asset_audit)
    try:
        frames = _scene_frames(state, state['video']['scenes'][0])
    except PlanError as exc:
        raise PlanError('market_close_layout', scene=1) from exc
    frozen = {p.candidate.market: p for p in run.replacement_plan.market_close}
    async def find(market, target):
        try:
            return await _find(client, market, market_date, target, frames, frozen.get(market))
        except InfoXError:
            return None

    results = await asyncio.gather(*(find(market, target) for market, target in zip(MARKETS, targets, strict=True)))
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
