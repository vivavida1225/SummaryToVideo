<script setup lang="ts">
import { computed } from 'vue'
import type { InfoXReplacementPlan } from '../types'

const props = defineProps<{ plan: InfoXReplacementPlan; saveStarted?: boolean; saved?: boolean }>()
const favorites = computed(() => props.plan.policy?.reuse_policy === 'scene_favorites_v1'
  ? props.plan.selections.filter(choice => choice.target.scene_index > 0) : props.plan.selections)
const allClips = computed(() => favorites.value.flatMap(x => x.clips?.length ? x.clips.map(c => c.candidate) : [x.candidate]))
const uniqueSegments = computed(() => new Set(allClips.value.map(c => `${c.bucket}:${c.segment}`)).size)
const search = computed(() => props.plan.policy?.search ?? props.plan.search_evidence?.search ?? '반도체')
const verified = computed(() => ['scope_preserved', 'normal_assets_preserved', 'layout_preserved',
  'timing_preserved', 'references_consistent', 'old_active_references_removed'].every(key => props.plan.checks?.[key] === true))
const errors: Record<string, string> = {
  audit_required: '에셋 검사를 완료한 뒤 계획을 만들 수 있습니다.',
  scene_layout: '자동 배치 레이어와 화면 배치를 확인하세요.',
  scene_candidates: '장면 길이를 채울 서로 다른 주제별·범용 영상이 부족합니다.',
  source_changed: '서버 버전 또는 배정 에셋이 달라졌습니다. 다시 검사한 뒤 기존 선택을 확인하세요.',
  draft_changed: '서버 영상의 장면·음성·자막 준비 조건을 확인하지 못해 계획을 보류했습니다.',
  candidates_empty: '사용할 즐겨찾기가 없습니다.',
  no_usable_candidate: '기술적으로 사용할 수 있는 즐겨찾기 구간을 찾지 못했습니다.',
  pagination_invalid: '검색 페이지가 일관되지 않아 전체 결과를 확인하지 못했습니다.',
  pagination_limit: '설정한 최대 페이지 수를 넘어 후보 선택을 보류했습니다.',
  availability_limit: '설정한 파일 확인 횟수 안에서 사용 가능한 구간을 찾지 못했습니다.',
  selection_unavailable: '고정한 구간을 다시 확인하지 못했습니다. 현재 선택을 유지합니다.',
  unsupported_uservideo: '사용자 영상 구간의 교체 구조는 아직 검증되지 않았습니다.',
  unsupported_timing: '현재 장면의 프레임·시간 구조로 변환을 검증하지 못했습니다.',
  unsupported_media: '현재 미디어 구조로 변환을 검증하지 못했습니다.',
  transform_invalid: '로컬 변환의 참조·보존 검증이 통과하지 못했습니다.',
  authentication_required: 'InfoX 백엔드 인증 설정을 확인한 뒤 같은 계획을 다시 확인하세요.',
  read_failed: '영상 또는 즐겨찾기를 읽지 못했습니다. 같은 계획을 다시 확인할 수 있습니다.',
}
</script>

<template>
  <section v-if="plan.policy?.reuse_policy === 'scene_favorites_v1'" aria-label="장면별 즐겨찾기 배치" class="scene-plan">
    <p v-if="plan.state === 'selecting' || plan.state === 'selected'">후보 선택과 로컬 변환을 확인하는 중…</p>
    <p v-if="plan.state === 'ready' && verified && !saveStarted && !saved">배치안 검증 완료 · 저장 전</p>
    <p v-if="plan.error_code && !plan.error_code.startsWith('market_close_')" class="inline-error">
      {{ plan.error_scene ? plan.error_scene + '장면 · ' : '' }}{{ errors[plan.error_code] ?? '배치안을 확인하세요.' }}
    </p>
    <p v-if="plan.state === 'not_needed' && !plan.market_close?.length">1장면 기존 화면 유지</p>
    <template v-if="favorites.length">
      <h5>{{ saved ? '저장된 자동 배치안' : '즐겨찾기 배치안' }}</h5>
      <p v-if="saved && plan.market_close_warning">
        {{ favorites.length === 1 ? '2' : '2~' + (favorites.length + 1) }}장면 즐겨찾기 영상 {{ allClips.length }}개 자동 배치 및 저장 완료
      </p>
      <p v-else>즐겨찾기 {{ plan.search_evidence?.total }}개 · {{ favorites.length }}개 장면 · 영상 {{ allClips.length }}개 배치</p>
      <div v-if="!plan.market_close?.length" class="scene-row"><strong>1장면</strong><span>기존 화면 유지</span></div>
      <div v-for="choice in favorites" :key="choice.target.scene_index" class="scene-row">
        <strong>{{ choice.target.scene_index + 1 }}장면</strong>
        <div>
          <strong>{{ choice.topics?.join(' · ') }}</strong>
          <div v-for="clip in choice.clips" :key="clip.candidate.id" class="scene-clip">
            <span :title="clip.candidate.title">{{ clip.visual || clip.candidate.title }} <small>{{ clip.reason }}</small></span>
            <span>{{ Number((clip.slot_frames / 30).toFixed(2)) }}초</span>
          </div>
        </div>
      </div>
    </template>
  </section>
  <section v-else-if="plan.state !== 'not_started'" class="infox-asset-audit" aria-label="즐겨찾기 교체 계획">
    <h4>즐겨찾기 교체 계획</h4>
    <p v-if="['selecting', 'selected'].includes(plan.state)">후보 선택과 로컬 변환을 확인하는 중…</p>
    <p v-if="plan.state === 'ready' && verified && !saveStarted">교체 계획 검증 완료 · 서버에는 저장하지 않았습니다.</p>
    <p v-if="plan.state === 'not_needed'">기업명 검출 대상이 없어 교체가 필요하지 않습니다. 서버에는 저장하지 않았습니다.</p>
    <p v-if="plan.state === 'disabled'">이 전송본은 자동 대체가 꺼져 있어 후보 선택을 생략했습니다.</p>
    <p v-if="plan.error_code">{{ errors[plan.error_code] ?? '교체 계획을 확인하세요.' }}</p>
    <template v-if="plan.selections.length">
      <p>대체 대상 {{ plan.selections.length }}개 · 배치 클립 {{ allClips.length }}개 · 서로 다른 에셋 {{ uniqueSegments }}개</p>
      <p>{{ search }} 즐겨찾기에서 선택한 구간과 순서를 유지합니다. 저장·적용 결과와 실제 재생 확인을 구분합니다.</p>
      <ul class="infox-asset-items">
        <li v-for="(choice, index) in plan.selections" :key="index">
          <strong>장면 {{ choice.target.scene_index + 1 }}<template v-if="choice.target.item_index != null"> · 사진 {{ choice.target.item_index + 1 }}</template> → {{ choice.clips?.length ? `${choice.clips.length}개 클립 연결` : (choice.candidate.title || '선택한 즐겨찾기 구간') }}</strong>
          <template v-if="choice.clips?.length">
            <p>대체 구간 {{ Number((choice.slot_frames / 30).toFixed(3)) }}초 · 소재 원음 끔</p>
            <p v-if="choice.available_candidates != null && choice.available_candidates < choice.clips.length">후보 부족 · 사용 가능 {{ choice.available_candidates }}개를 순환 배치합니다.</p>
            <ol>
              <li v-for="(clip, clipIndex) in choice.clips" :key="clipIndex">
                <p>{{ clipIndex + 1 }}번 · {{ clip.candidate.title || '선택한 즐겨찾기 구간' }} · {{ Number((clip.slot_frames / 30).toFixed(3)) }}초</p>
                <details><summary>고정한 구간 확인</summary>
                  <p>구간 ID {{ clip.candidate.id }} · 원영상 {{ clip.candidate.video_id }}</p>
                  <p>{{ clip.candidate.bucket }} / {{ clip.candidate.segment }}</p>
                  <p>원영상 위치 {{ clip.candidate.timestamp }}초 · 구간 번호 {{ clip.candidate.frame_index }}</p>
                </details>
              </li>
            </ol>
          </template>
          <template v-else>
          <p>구간 {{ choice.candidate.duration }}초 · 원래 슬롯 {{ Number((choice.slot_frames / 30).toFixed(3)) }}초 · 소재 원음 끔</p>
          <p v-if="choice.slot_frames > Math.floor(choice.candidate.duration * 30)">슬롯 길이에 맞춘 반복 계획입니다. 실제 재생은 저장 단계에서 확인합니다.</p>
          <details><summary>고정한 구간 확인</summary>
            <p>구간 ID {{ choice.candidate.id }} · 원영상 {{ choice.candidate.video_id }}</p>
            <p>{{ choice.candidate.bucket }} / {{ choice.candidate.segment }}</p>
            <p>원영상 위치 {{ choice.candidate.timestamp }}초 · 구간 번호 {{ choice.candidate.frame_index }}</p>
          </details>
          </template>
        </li>
      </ul>
    </template>
  </section>
</template>

<style scoped>
.scene-plan:empty { display: none; }
.scene-row { display: grid; grid-template-columns: 4rem minmax(0, 1fr); padding: .75rem 0; border-top: 1px solid #dbe3ec; }
.scene-clip { display: flex; justify-content: space-between; gap: .65rem; margin-top: .4rem; overflow-wrap: anywhere; }
.scene-clip small { display: inline-block; color: #526581; margin-left: .25rem; }
@media (max-width: 640px) {
  .scene-clip small { display: block; margin-left: 0; }
  .scene-row { grid-template-columns: 3.5rem minmax(0, 1fr); }
}
.scene-clip span:last-child { white-space: nowrap; font-variant-numeric: tabular-nums; }
</style>
