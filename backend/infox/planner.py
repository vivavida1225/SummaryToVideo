"""Read-only phase 5 execution. Durable stable choices, ephemeral proposed JSON."""

from datetime import datetime, timezone

from .assets import audit_assets
from .errors import InfoXError
from .favorites import collect_favorites, choose_favorite, usable_favorites
from .sequences import make_sequence_choices, choice_clips
from .plan_models import FavoriteCandidate, PlanError, PreservationChecks, ReplacementPlan, independent_opening, plan_targets
from .market_close import check_opening, verify_market_close
from .scene_favorites import make_scene_choices
from .replacement import apply_replacements, make_choices, state_fingerprint, validate_replacements
from .tracking import verify_draft
from .run_models import RunError


def _now():
    return datetime.now(timezone.utc).isoformat()


async def prepare_plan(store,client,r):
    if r.stage!='selecting_favorites':
        r=store.begin_plan(r.id,expected_version=r.version)
    try:
        state=await client.video_state(r.video_id)
        if not verify_draft(r,state).ready:
            raise PlanError('draft_changed')
        fresh=audit_assets(state,template_id=r.snapshot.settings.template_id,run_id=r.id,video_id=r.video_id,
                           verified_replacements=r.favorite_replacements,policy=r.asset_audit.policy)
        if (fresh.state!='completed' or fresh.source_version!=r.asset_audit.source_version
                or fresh.items!=r.asset_audit.items or fresh.issues!=r.asset_audit.issues or fresh.blocking_issues):
            raise PlanError('source_changed')
        fingerprint=state_fingerprint(state)
        previous=r.replacement_plan
        if previous.selections and (previous.source_version!=fresh.source_version or previous.source_fingerprint!=fingerprint):
            raise PlanError('source_changed')
        enabled = r.snapshot.settings.auto_replace
        r, opening = await check_opening(store, client, r, state, phase='plan')
        if opening.error:
            raise opening.error
        market_close, raw = opening.placements, opening.media
        targets = () if previous.policy.by_scene and not enabled else plan_targets(
            previous.policy, fresh, len(r.snapshot.scenes))
        if targets and not enabled:
            result=ReplacementPlan(state='disabled',policy=previous.policy,source_version=fresh.source_version,
                                   source_fingerprint=fingerprint,checked_at=_now())
        else:
            evidence = None
            choices = opening.choices
            favorites_fingerprint = None
            if targets:
                favorites = await collect_favorites(client, policy=previous.policy)
                later = await _favorite_choices(state, targets, r, fresh, client, favorites)
                choices += later
                raw.update(favorites.raw)
                evidence = favorites.evidence
                if independent_opening(r) and market_close:
                    # apply_sequences independently validates the untouched opening and all selected clips.
                    favorites_fingerprint = state_fingerprint(apply_replacements(state, later, ephemeral=favorites.raw))
            if choices:
                r = store.freeze_choices(r.id, choices, source_fingerprint=fingerprint,
                    source_version=fresh.source_version, evidence=evidence, market_close=market_close,
                    expected_version=r.version)
            proposed=apply_replacements(state,choices,ephemeral=raw) if choices else state
            checks=validate_replacements(state,proposed,choices)
            if not checks.ready:
                raise PlanError('transform_invalid')
            if not verify_market_close(proposed, market_close):
                raise PlanError('market_close_layout', scene=1)
            result=ReplacementPlan(**{**r.replacement_plan.model_dump(),
                'state':'ready' if choices else 'not_needed','checks':checks,'market_close':market_close,
                'favorites_fingerprint':favorites_fingerprint,
                'source_version':fresh.source_version, 'source_fingerprint':fingerprint,
                'result_fingerprint':state_fingerprint(proposed),'checked_at':_now(),'error_code':None})
    except InfoXError as error:
        code='authentication_required' if error.code in ('auth_expired','permission_denied','configuration_error') else 'read_failed'
        result=ReplacementPlan(**{**r.replacement_plan.model_dump(),'state':'needs_attention','error_code':code,
                                  'checks':PreservationChecks(),'result_fingerprint':None,'checked_at':_now()})
    except PlanError as error:
        result=ReplacementPlan(**{**r.replacement_plan.model_dump(),'state':'needs_attention','error_code':error.code,
                                  'error_scene':error.scene,
                                  'market_close_issues':error.markets or r.replacement_plan.market_close_issues,
                                  'checks':PreservationChecks(),'result_fingerprint':None,'checked_at':_now()})
    except RunError:
        raise
    except Exception:
        result=ReplacementPlan(**{**r.replacement_plan.model_dump(),'state':'needs_attention','error_code':'read_failed',
                                  'checks':PreservationChecks(),'result_fingerprint':None,'checked_at':_now()})
    return store.record_plan(r.id,result,expected_version=r.version)


async def _favorite_choices(state, targets, run, audit, client, favorites):
    previous = run.replacement_plan
    if previous.selections:
        choices = tuple(c for c in previous.selections if isinstance(c.candidate, FavoriteCandidate))
        candidates = {clip.candidate.key(): clip.candidate for choice in choices for clip in choice_clips(choice)}
        for candidate in candidates.values():
            await choose_favorite(client, favorites, frozen=candidate, policy=previous.policy)
        return choices
    if previous.policy.by_scene:
        return await make_scene_choices(state, targets, run.snapshot.scenes, favorites, client, previous.policy)
    if previous.policy.reuse_policy == 'random_six_second_sequence':
        pool = await usable_favorites(client, favorites, policy=previous.policy)
        return make_sequence_choices(state, audit, pool)
    selected = await choose_favorite(client, favorites, policy=previous.policy)
    return make_choices(state, audit, selected)
