"""Match confirmed narration to reviewed favorite segments, then allocate exact frames."""

import json
import math
import random
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .plan_models import FavoriteCandidate, PlanError, ReplacementChoice, ReplacementClip
from .replacement import _scene_frames

VISUALS = json.loads(Path(__file__).with_name('favorite_visuals.json').read_text(encoding='utf-8'))

# Specific phrases precede broad market terms. Keep US, Korean and Japanese
# interest rates separate, and distinguish Treasury yields from policy rates.
RULES = {
    '미국금리': r'연준|연방준비|fomc|(?<![a-z])fed(?![a-z])|케빈워시|파월|미(?:국)?(?:의|은|이|에서)?(?:기준|정책)?금리',
    '미국채권': r'미(?:국)?(?:의|은|이)?(?:장기|단기|[0-9]+년물?)?국채|미국채|미국재무부|미(?:국)?채권',
    '국내금리': r'한국은행|한은|금통위|금융통화위원회|신현송|(?:한국|국내)(?:기준|정책)?금리',
    '일본금리': r'일본은행|일본기준금리|일본금리|boj',
    '거래제한': r'사이드카|서킷브레이커|변동성완화장치|(?<![a-z])vi(?![a-z])',
    '외국인': r'외국인|외국계|외인(?:이|은|의|자금|수급|매|순)',
    '수출입': r'수출|수입(?:액|품|물가|규모|증가|감소|이|은|과|을|선|관세|$)|무역|통상협상|관세|항구|항만|컨테이너|무역선',
    '환율': r'환율|외환|원[·/]?달러|원화|달러(?:화|강세|약세|인덱스)',
    '유가': r'국제유가|고유가|저유가|(?<![가-힣])유가(?!증권)|원유|석유|정유|wti|브렌트|휘발유|주유소',
    '항공': r'항공(?!우주|모함)|공항|여객기|여행|관광|중국인방한',
    '건설': r'건설|공사현장|시공|산단조성|산업단지조성',
    '제조업': r'제조업|제조공장',
    'HBM': r'hbm|고대역폭메모리',
    '반도체': r'반도체|메모리|hbm|d램|디램|낸드|파운드리|소부장|하이닉스|삼성전자|마이크론|엔비디아|tsmc',
    '생성AI': r'생성형ai|챗gpt|chatgpt|클로드|그록',
    '보안': r'보안|해킹|개인정보유출|랜섬웨어|사이버공격',
    '데이터센터': r'데이터센터|서버',
    '로봇': r'로봇|휴머노이드|자동화설비',
    'AI': r'인공지능|(?<![a-z])ai(?![a-z])|에이아이',
    '소프트웨어': r'소프트웨어|프로그래밍|코딩',
    '해운': r'해운|운임|물류|유조선|화물선',
    '조선': r'조선(?:소|업|주|사|부문|섹터|$)|선박',
    '전기차': r'전기차|배터리|이차전지|2차전지|테슬라',
    '바이오': r'제약|바이오|의약품|신약|헬스케어',
    '부동산': r'아파트|부동산|주택|집값',
    '태양광': r'태양광|태양전지',
    '희토류': r'희토류|희소금속',
    '방산': r'방산|방위산업|국방예산|전투기|kf-?21|k-?2흑표|adex',
    '예산': r'예산안|예산배정|재정집행|예결위|예산결산특별위원회|(?:정부|국방|내년도?|과기정통부(?:ai)?)예산',
    '금시세': r'금값|금시세|귀금속|금선물|금가격|금괴',
    '은행': r'대출|은행주|금융주|예금|은행창구',
    '연기금': r'국민연금|연기금',
    '엔화': r'엔화|엔저|엔고',
    '일본경제': r'일본경제|일본증시|닛케이',
    '미국선거': r'미국대선|미국선거|미국중간선거|뉴욕투표소',
    '금융정책': r'금융위(?!기)|금융당국|금감원',
    '정부': r'정부청사|정부정책|기획재정부',
    '미국증시': r'뉴욕증|미국증|미증시|나스닥|다우지수|다우존스|s&?p500|에스앤피|월가|월스트리트|nyse|빅테크',
    '국내증시': r'코스피|코스닥|국내증시|여의도|증권가|유가증권시장|한국거래소|(?<![a-z])krx(?![a-z])',
    '수급': r'기관|개인투자자|순매도|순매수|수급|딜링룸',
}
RELATED = {
    '미국금리': ('미국증시',), '미국채권': ('미국증시',), '외국인': ('수급',),
    '국내금리': ('은행',), '환율': ('수급',), '수출입': ('해운',),
    '국내증시': ('수급',), '수급': ('국내증시',), '생성AI': ('AI',),
    '거래제한': ('국내증시',), 'HBM': ('반도체',),
    '데이터센터': ('AI',), '로봇': ('AI',), '조선': ('해운',),
    '엔화': ('일본경제',), '일본금리': ('일본경제',),
}


def classify(text):
    normalized = unicodedata.normalize('NFKC', text).lower()
    compact = re.sub(r'\s+', '', normalized)
    topics = [name for name, pattern in RULES.items() if re.search(pattern, compact)]
    if '유가' not in topics and re.search(r'\b유가(?!증권)', normalized):
        topics.append('유가')
    if '수출입' not in topics and re.search(r'\b수입\b', normalized):
        topics.append('수출입')
    if '외국인' in topics and '수급' in topics:
        topics.remove('수급')
    return tuple(topics)


@dataclass(frozen=True)
class Footage:
    candidate: FavoriteCandidate
    visual: str
    topics: tuple[str, ...]
    reviewed: bool


def describe(candidate, raw):
    entry = VISUALS.get(candidate.key())
    if entry:
        return Footage(candidate, entry['visual'], tuple(entry['topics']), True)
    tags = raw.get('tags') or []
    if isinstance(tags, list):
        tags = ' '.join(tag for tag in tags if isinstance(tag, str))
    label = candidate.title + ' ' + (tags if isinstance(tags, str) else '')
    topics = classify(label)
    if re.search(r'뉴욕\s*증권\s*거래소|\bNYSE\b', label, re.IGNORECASE):
        topics += ('외국인',)
    if re.search(r'컨테이너선|컨테이너\s*항|무역선', label):
        topics += ('항구',)
    if re.search(r'여의도|증권가|뉴욕\s*(?:도시|도심|전경|스카이라인)|서울\s*도심|딜링룸', label):
        topics += ('범용',)
    return Footage(candidate, candidate.title or '신규 즐겨찾기', topics, False)


def match(footage, topics):
    for priority, topic in enumerate(topics):
        if topic in footage.topics:
            return (0, priority, topic)
    for topic in topics:
        for related in RELATED.get(topic, ()):
            if related in footage.topics:
                return (1, 0, related)
    if '범용' in footage.topics:
        return (2, 0, '범용')
    return None


async def make_scene_choices(state, targets, scenes, favorites, client, policy, *, rng=None):
    if not favorites.evidence.total:
        raise PlanError('candidates_empty')
    rng = rng or random.SystemRandom()
    pool = [describe(c, favorites.raw[c.key()]) for c in favorites.candidates]
    available = {}
    used = set()
    choices = []

    async def select(frames, count, ranked):
        base, extra = divmod(frames, count)
        if base == 0:
            return ()
        clips, files, originals, covered = [], set(), set(), set()
        for index in range(count):
            width = base + int(index < extra)

            def rank(pair):
                footage, (tier, priority, topic) = pair
                candidate = footage.candidate
                preferred = (topic == '수출입' and '항구' in footage.topics
                             or topic == '범용' and '국내금리' not in footage.topics)
                return (tier, topic in covered, priority, not footage.reviewed,
                        candidate.video_id in originals, (candidate.bucket, candidate.segment) in used,
                        not preferred)

            for footage, (_, _, topic) in sorted(ranked, key=rank):
                candidate = footage.candidate
                identity = candidate.bucket, candidate.segment
                if identity in files or math.floor(candidate.duration * 30) < width:
                    continue
                if identity not in available:
                    if len(available) >= policy.max_probes:
                        continue
                    available[identity] = await client.favorite_segment_available(favorites.raw[candidate.key()])
                if not available[identity]:
                    continue
                reason = topic + (' · 화면 확인' if footage.reviewed else ' · 제목·태그')
                clips.append(ReplacementClip(candidate=candidate, slot_frames=width, result_item_index=index,
                    visual=footage.visual, reason=reason, generic=topic == '범용'))
                files.add(identity)
                originals.add(candidate.video_id)
                covered.add(topic)
                break
            else:
                return ()
        used.update(files)
        return tuple(clips)

    for target in targets:
        index = target.scene_index
        frames = _scene_frames(state, state['video']['scenes'][index])
        topics = classify(scenes[index].text)[:3]
        ranked = [(item, result) for item in pool if (result := match(item, topics))]
        rng.shuffle(ranked)
        for count in ((2, 3) if frames <= 360 else (3, 2)):
            clips = await select(frames, count, ranked)
            if clips:
                break
        if not clips:
            code = 'availability_limit' if len(available) >= policy.max_probes else 'scene_candidates'
            raise PlanError(code, scene=index + 1)
        choices.append(ReplacementChoice(target=target, topics=topics or ('범용',),
            candidate=clips[0].candidate, slot_frames=frames, result_item_index=0, clips=clips))
    return tuple(choices)
