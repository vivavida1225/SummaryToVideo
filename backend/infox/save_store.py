"""Typed CAS transitions for the single whole-plan edit save operation."""

import math
from datetime import datetime

from .asset_models import AssetReference, FavoriteReplacement
from .plan_models import FavoriteCandidate, validate_selection_targets
from .sequences import choice_clips
from .run_models import RunError, now
from .save_models import AssetSave, remote_version


SAVE_STAGES = ('replacing_assets', 'saving_assets', 'verifying_assets')


class SaveStoreMixin:
    def begin_save(self, run_id: str, *, expected_version: int):
        with self._edit(run_id, expected_version) as (r, data):
            plan, save = r.replacement_plan, r.asset_save
            if (r.stage not in ('replacement_planned', 'assets_audited', 'needs_attention', *SAVE_STAGES)
                    or plan.state not in ('ready', 'not_needed') or not plan.checks.ready
                    or not plan.source_version or not plan.source_fingerprint or not plan.result_fingerprint
                    or r.asset_audit.state != 'completed' or not r.tracking.draft.ready
                    or not r.tracking.completion_seen or r.tracking.task_status != 'completed'
                    or r.project.state != 'accepted' or r.generation.state != 'accepted'
                    or not r.video_id or not r.task_id):
                raise RunError('save_not_ready')
            if save.state in ('saved_verified', 'unchanged_verified'):
                raise RunError('save_already_verified')
            if ((plan.state == 'ready') != bool(plan.selections)
                    or (not r.snapshot.settings.auto_replace and any(
                        isinstance(choice.candidate, FavoriteCandidate) for choice in plan.selections))
                    or not validate_selection_targets(r, plan.selections, plan.market_close)):
                raise RunError('save_not_ready')
            # Claim a local check; this is NOT permission to replay a pending POST.
            data.update(stage='verifying_assets' if save.receipt_state != 'not_sent' else 'replacing_assets',
                        asset_save={**save.model_dump(), 'state': 'verifying' if save.receipt_state != 'not_sent'
                                    else 'checking_source', 'error_code': save.error_code if save.receipt_state != 'not_sent' else None,
                                    'write_error_code': save.write_error_code or (save.error_code
                                        if save.receipt_state != 'not_sent' and save.error_code in
                                        ('version_conflict', 'authentication_required', 'save_rejected', 'save_unconfirmed') else None)})
        return self.get(run_id)

    def begin_save_request(self, run_id: str, *, request_version: str, result_url_fingerprint: str, expected_version: int):
        remote_version(request_version)
        with self._edit(run_id, expected_version) as (r, data):
            if (r.stage != 'replacing_assets' or r.asset_save.state != 'checking_source'
                    or r.asset_save.receipt_state != 'not_sent' or r.replacement_plan.state != 'ready'
                    or not r.replacement_plan.checks.ready
                    or datetime.fromisoformat(request_version) != datetime.fromisoformat(r.replacement_plan.source_version)):
                raise RunError('invalid_stage')
            data.update(stage='saving_assets', asset_save=AssetSave(
                state='saving', receipt_state='intent_recorded', intent_at=now(), request_version=request_version,
                result_url_fingerprint=result_url_fingerprint).model_dump())
        return self.get(run_id)

    def record_save_outcome(self, run_id: str, outcome: str, *, response_version: str | None = None,
                            expected_version: int, write_error_code: str | None = None, write_status: int | None = None):
        if outcome not in ('accepted', 'unknown', 'rejected'):
            raise RunError('invalid_outcome')
        with self._edit(run_id, expected_version) as (r, data):
            if (r.asset_save.receipt_state not in ('intent_recorded', 'unknown')
                    or r.stage not in (*SAVE_STAGES, 'needs_attention', 'ready_for_editor')):
                raise RunError('invalid_stage')
            if outcome == 'accepted' and not response_version:
                raise RunError('invalid_outcome')
            verified = r.asset_save.state == 'saved_verified'
            conflicting_ack = (verified and outcome == 'accepted'
                               and datetime.fromisoformat(response_version) != datetime.fromisoformat(r.asset_save.verified_version))
            data.update(stage='needs_attention' if conflicting_ack else 'ready_for_editor' if verified else 'verifying_assets',
                        asset_save={**r.asset_save.model_dump(), 'state': 'needs_attention' if conflicting_ack else 'saved_verified' if verified else 'verifying',
                        'receipt_state': outcome, 'response_version': response_version,
                        'write_error_code': write_error_code, 'write_status': write_status,
                        'error_code': 'verification_failed' if conflicting_ack else r.asset_save.error_code})
        return self.get(run_id)

    def fail_save(self, run_id: str, code: str, *, expected_version: int, read_error_code: str | None = None,
                  market_close_unverified: bool | None = None):
        with self._edit(run_id, expected_version) as (r, data):
            if r.stage not in SAVE_STAGES:
                raise RunError('invalid_stage')
            data.update(stage='needs_attention', asset_save={**r.asset_save.model_dump(),
                        'state': 'needs_attention', 'checked_at': now(),
                        'error_code': r.asset_save.write_error_code or code, 'read_error_code': read_error_code,
                        'market_close_unverified': (r.asset_save.market_close_unverified
                            if market_close_unverified is None else market_close_unverified)})
        return self.get(run_id)

    def finish_save(self, run_id: str, *, verified_version: str, fingerprint: str, expected_version: int,
                    url_fingerprint: str | None = None):
        """Only the coordinator's independent server read may supply this evidence."""
        remote_version(verified_version)
        with self._edit(run_id, expected_version) as (r, data):
            p, s = r.replacement_plan, r.asset_save
            unchanged = p.state == 'not_needed'
            if (r.stage not in SAVE_STAGES or s.state not in ('checking_source', 'verifying')
                    or fingerprint != p.result_fingerprint or not p.checks.ready
                    or (unchanged and s.receipt_state != 'not_sent')
                    or (not unchanged and (p.state != 'ready' or s.receipt_state == 'not_sent'
                                           or datetime.fromisoformat(verified_version) == datetime.fromisoformat(p.source_version)
                                           or not url_fingerprint or url_fingerprint != s.result_url_fingerprint))
                    or (s.response_version is not None
                        and datetime.fromisoformat(s.response_version) != datetime.fromisoformat(verified_version))):
                raise RunError('verification_required')
            checked = now()
            history = list(r.favorite_replacements)
            for choice in p.selections:
                for clip in choice_clips(choice):
                    c, target = clip.candidate, choice.target
                    if not isinstance(c, FavoriteCandidate):
                        continue
                    entry = FavoriteReplacement(run_id=r.id, video_id=r.video_id,
                        scene_index=target.scene_index, scene_id=target.scene_id, layer_id=target.layer_id,
                        item_index=clip.result_item_index,
                        reference=AssetReference(kind='video', bucket=c.bucket, filename=c.segment, segment=c.segment,
                            video_id=c.video_id, frame_index=c.frame_index, timestamp=c.timestamp, start_frame=0,
                            end_frame=min(math.floor(c.duration * 30), clip.slot_frames)),
                        source=c.source, search=p.policy.search, favorites_only=True, saved_verified=True, verified_at=checked)
                    if not any(item.model_dump(exclude={'verified_at'}) == entry.model_dump(exclude={'verified_at'})
                               for item in history):
                        history.append(entry)
            data.update(stage='ready_for_editor', favorite_replacements=tuple(x.model_dump() for x in history),
                        asset_save={**s.model_dump(), 'state': 'unchanged_verified' if unchanged else 'saved_verified',
                            'verified_version': verified_version, 'verified_fingerprint': fingerprint,
                            'checked_at': checked, 'error_code': None, 'read_error_code': None,
                            'market_close_unverified': False})
        return self.get(run_id)
