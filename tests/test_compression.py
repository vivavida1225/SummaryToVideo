import asyncio

import pytest

from backend.compression import Compressor, CompressionError, ProviderError, ResponseValidationError, _repair_feedback
from backend.validation import ValidationError
from backend.transcribe_numbers import number_to_korean


def test_chisotda_ban_is_in_generation_prompt_and_repair_feedback(tmp_path):
    prompt = tmp_path / 'prompt.txt'
    prompt.write_text('Instructions', encoding='utf-8')
    compressor = Compressor(prompt, [])

    assert '치솟다' in compressor.prompt()
    feedback = _repair_feedback(ValidationError('대본 전체에서 금지 표현 “치솟다”와 그 활용형을 사용하지 마세요.'),
                                '치솟았다')
    assert '치솟다' in feedback
    assert '활용형' in feedback


@pytest.mark.parametrize('wrong_close', ['7000.00', number_to_korean('7000.00')])
def test_transcription_mode_adds_prompt_contract_and_corrects_close_without_retry(
        tmp_path, serialized, compressed, wrong_close):
    wrong = compressed.replace('7051.61', wrong_close)
    try:
        result, transport, _, _, _ = execute(
            tmp_path, serialized, [wrong], transcribe_numbers=True)
    except TypeError as exc:
        pytest.fail(f'compressor transcription mode is missing: {exc}')

    assert len(transport.calls) == 1
    assert number_to_korean('7051.61') in result.text
    assert '한국어' in transport.calls[0]['prompt']


def test_ambiguous_number_boundary_stops_with_review_instead_of_retry(tmp_path, serialized, compressed):
    ambiguous = compressed.replace('100달러', '1,23달러')
    prompt = tmp_path / 'prompt.txt'
    prompt.write_text('Instructions\n{{SCENE_MARKET_DATA}}', encoding='utf-8')
    transport = Transport([ambiguous, compressed])
    compressor = Compressor(prompt, [(1, 'fake')], transport=transport, transcribe_numbers=True)

    with pytest.raises(ResponseValidationError) as caught:
        asyncio.run(compressor.run(serialized, lambda *args, **kwargs: None, lambda *args: None))

    assert caught.value.requires_review is True
    assert len(transport.calls) == 1
    assert caught.value.response == ambiguous


class Transport:
    def __init__(self, answers):
        self.answers = iter(answers)
        self.calls = []

    async def generate(self, **kwargs):
        self.calls.append(kwargs)
        answer = next(self.answers)
        if isinstance(answer, Exception):
            raise answer
        return answer


def execute(tmp_path, serialized, answers, keys=None, **options):
    prompt = tmp_path / 'prompt.txt'
    prompt.write_text('Instructions\n{{SCENE_MARKET_DATA}}', encoding='utf-8')
    transport = Transport(answers)
    events, sleeps, invalid = [], [], []

    async def sleep(seconds):
        sleeps.append(seconds)

    runner = Compressor(prompt, keys or [(1, 'secret-a'), (2, 'secret-b'), (3, 'secret-c')],
                        transport=transport, sleep=sleep, model=options.pop('model', 'gemini-3.8-flash'), **options)
    result = asyncio.run(runner.run(serialized, lambda state, **fields: events.append((state, fields)),
                                    lambda attempt, raw: invalid.append(raw)))
    return result, transport, events, sleeps, invalid


@pytest.mark.parametrize('transcribe_numbers', [False, True])
def test_source_expression_guidance_reaches_generation_and_automatic_repair(
        tmp_path, serialized, compressed, transcribe_numbers):
    prompt = tmp_path / 'prompt.txt'
    prompt.write_text('Instructions\n{{SCENE_MARKET_DATA}}', encoding='utf-8')
    source = serialized + '\n상대적 강세'
    first_scene = compressed.splitlines()[0]
    draft = first_scene + '\n선방했습니다.'
    transport = Transport([draft, first_scene + '\n상대적인 강세를 보였습니다.'])
    runner = Compressor(prompt, [(1, 'fake')], transport=transport,
                        transcribe_numbers=transcribe_numbers)

    with pytest.raises(ResponseValidationError):
        asyncio.run(runner.run(source, lambda *args, **kwargs: None, lambda *args: None))

    assert len(transport.calls) == 2
    initial, repair = transport.calls
    assert initial['feedback'] == ''
    assert initial['previous_response'] == ''
    assert initial['source'] == repair['source'] == source
    assert repair['previous_response'] == draft
    for instructions in (initial['prompt'], repair['prompt'], repair['feedback']):
        assert '여덟 거래일' in instructions and '원문에 없는 정정·대조' in instructions
        assert '[원문 표현 보존]' in instructions
        assert '핵심 용어·동사·수식어' in instructions
        assert '조사·존댓말 어미·문장 연결' in instructions
        assert '최초 입력 원문의 표현' in instructions
        assert '우려가 심화했습니다.' in instructions
        assert '상대적인 강세를 보였습니다.' in instructions
    assert '치솟다' in initial['prompt'] and '치솟다' in repair['feedback']
    number_heading = '[수치 한국어 전사]' if transcribe_numbers else '[수치 표기 유지 - 한국어 전사 꺼짐]'
    assert number_heading in initial['prompt'] and number_heading in repair['feedback']


@pytest.mark.parametrize('transcribe', [True, False])
def test_number_correction_preserves_response_and_stops_even_when_short(tmp_path, serialized, transcribe):
    prompt = tmp_path / 'prompt.txt'
    prompt.write_text('Instructions', encoding='utf-8')
    line = '안랩이 여드레째가 아닌 여덟 거래일 연속 상승했고, 엔키화이트햇 등 특징주는 단기 급등했습니다.'
    raw = '<SCENE_BREAK>'.join(['시장입니다.', line, '업종입니다.', '수급입니다.', '보완합니다.'])
    transport = Transport([raw])
    runner = Compressor(prompt, [(1, 'fake')], transport=transport, transcribe_numbers=transcribe)
    invalid, responses = [], []
    with pytest.raises(ResponseValidationError) as caught:
        asyncio.run(runner.run(serialized + '\n안랩 8거래일 연속 상승', lambda *a, **kw: None,
                               lambda _, s: invalid.append(s), lambda _, s: responses.append(s)))
    error = caught.value
    assert error.requires_review and line in error.response
    assert any('장면 2' in issue and '여드레째가 아닌 여덟 거래일' in issue for issue in error.validation_issues)
    assert any('부족' in issue for issue in error.validation_issues)
    assert len(transport.calls) == 1 and responses == invalid == [raw]


def test_switches_models_without_waiting_on_429_and_server_error(tmp_path, serialized, compressed):
    result, transport, events, sleeps, _ = execute(tmp_path, serialized,
        [ProviderError('호출 한도', retryable=True, retry_after=9), ProviderError('서버 오류', retryable=True), compressed])
    assert result.text == compressed
    assert [c['key'] for c in transport.calls] == ['secret-a'] * 3
    assert [c['model'] for c in transport.calls] == ['gemini-3.8-flash', 'gemini-3.6-flash', 'gemini-3.5-flash-lite']
    assert sleeps == []
    assert [f['attempt'] for s, f in events if s == 'requesting'] == [1, 2, 3]
    assert all(c['source'] == serialized for c in transport.calls)


def test_one_format_repair_within_same_call_budget(tmp_path, serialized, compressed):
    result, transport, _, _, invalid = execute(tmp_path, serialized, [compressed.replace('835.97', '835.98'), compressed])
    assert result.text.count('835.97') == 1
    assert len(invalid) == 1
    assert '지수' in transport.calls[1]['feedback']
    assert transport.calls[1]['key'] == 'secret-a'


def test_scene_separator_decodes_without_another_call(tmp_path, serialized, compressed):
    raw = compressed.replace('\n', '<SCENE_BREAK>')
    result, transport, _, _, invalid = execute(tmp_path, serialized, [raw])
    assert result.text == compressed
    assert len(transport.calls) == 1 and not invalid
    assert result.body_char_count == len(compressed.replace('\n', ''))


@pytest.mark.parametrize('separator', ['<SCENE_BREAK>', '\n<SCENE_BREAK>\n'])
def test_separator_repair_keeps_raw_draft_but_counts_decoded_text(tmp_path, serialized, compressed, separator):
    raw = separator.join(compressed.splitlines()[:4])
    result, transport, _, _, _ = execute(tmp_path, serialized, [raw, compressed])
    assert result.text == compressed
    assert transport.calls[1]['previous_response'] == raw
    assert '구분자' in transport.calls[1]['feedback']


def test_empty_scene_cannot_be_hidden_by_normalization(tmp_path, serialized, compressed):
    raw = '<SCENE_BREAK>'.join([compressed.splitlines()[0], '', *compressed.splitlines()[2:]])
    with pytest.raises(CompressionError, match='빈 장면'):
        execute(tmp_path, serialized, [raw, raw])


def test_failed_delimited_draft_is_decoded_for_display(tmp_path, serialized):
    raw = '<SCENE_BREAK>'.join(['짧은 장면입니다.'] * 5)
    with pytest.raises(CompressionError) as caught:
        execute(tmp_path, serialized, [raw, raw])
    assert caught.value.response == raw.replace('<SCENE_BREAK>', '\n')


@pytest.mark.parametrize('raw', [
    '<SCENE_BREAK>'.join(['본문입니다.'] * 6),
    '<SCENE_BREAK>'.join(['본문입니다.\n다른 문장입니다.'] * 5),
])
def test_invalid_boundaries_are_never_guessed(tmp_path, serialized, raw):
    with pytest.raises(CompressionError):
        execute(tmp_path, serialized, [raw, raw])


def test_short_response_triggers_repair_with_original_draft_and_counts(tmp_path, serialized, compressed):
    lines = compressed.splitlines()
    lines[1:4] = ['유가가 부담입니다.', '반도체가 강했습니다.', '외국인이 매도했습니다.']
    short = '\n'.join(lines)
    result, transport, _, _, invalid = execute(tmp_path, serialized, [short, compressed])
    assert result.text == compressed
    assert invalid == [short]
    assert len(transport.calls) == 2
    assert transport.calls[1]['previous_response'] == short
    assert str(sum(map(len, lines))) in transport.calls[1]['feedback']
    assert '최소 450자' in transport.calls[1]['feedback']
    assert '최소 450자' in transport.calls[0]['prompt']
    assert transport.calls[1]['source'] == serialized


def test_one_line_repair_keeps_source_and_entire_previous_answer(tmp_path, serialized, compressed):
    flat = compressed.replace('\n', ' ')
    result, transport, _, _, invalid = execute(tmp_path, serialized, [flat, compressed])
    assert result.text == compressed
    assert invalid == [flat]
    assert transport.calls[1]['previous_response'] == flat
    assert '5줄' in transport.calls[1]['feedback']


def test_second_invalid_response_stops_even_with_attempt_remaining(tmp_path, serialized):
    with pytest.raises(CompressionError, match='검증'):
        execute(tmp_path, serialized, ['bad', 'bad', 'must not reach'])


def test_repair_reports_independent_violations_together(tmp_path, serialized, compressed):
    bad = compressed.replace('835.97', '835.98').splitlines()[0] + '\n누락입니다.'
    _, transport, _, _, _ = execute(tmp_path, serialized, [bad, compressed])
    feedback = transport.calls[1]['feedback']
    for expected in ('5줄', '코스닥 최종 지수', '부족합니다'):
        assert expected in feedback


def test_final_validation_failure_carries_exact_last_response(tmp_path, serialized):
    last = '  final invalid draft\n\n'
    with pytest.raises(CompressionError) as caught:
        execute(tmp_path, serialized, ['bad', last])
    assert caught.value.response == last


def test_three_transient_failures_stop(tmp_path, serialized):
    with pytest.raises(CompressionError, match='3회'):
        execute(tmp_path, serialized, [ProviderError('timeout', retryable=True)] * 3)


def test_non_retryable_request_error_stops_first_attempt(tmp_path, serialized):
    with pytest.raises(CompressionError, match='요청'):
        execute(tmp_path, serialized, [ProviderError('요청 설정 오류', action='stop')])


def test_no_configured_key_is_actionable(tmp_path, serialized):
    runner = Compressor(tmp_path / 'prompt.txt', [], model='gemini-3.8-flash')
    with pytest.raises(CompressionError, match='GEMINI_API_KEY'):
        asyncio.run(runner.run(serialized, lambda *a, **k: None, lambda *a: None))


def test_retry_hint_does_not_delay_different_model(tmp_path, serialized, compressed):
    _, transport, _, sleeps, _ = execute(tmp_path, serialized,
        [ProviderError('429', retryable=True, retry_after=301), compressed])
    assert len(transport.calls) == 2 and not sleeps


def test_unresponsive_transport_times_out_and_switches_model(tmp_path, serialized, compressed):
    class SlowTransport(Transport):
        async def generate(self, **kwargs):
            if len(self.calls) == 0:
                self.calls.append(kwargs)
                await asyncio.sleep(1)
            return await super().generate(**kwargs)
    prompt = tmp_path / 'prompt.txt'
    prompt.write_text('{{SCENE_MARKET_DATA}}', encoding='utf-8')
    transport = SlowTransport([compressed])
    async def no_wait(_):
        pass
    runner = Compressor(prompt, [(1, 'a'), (2, 'b')], transport=transport, sleep=no_wait, request_timeout=0.02, model='gemini-3.8-flash')
    result = asyncio.run(runner.run(serialized, lambda *a, **k: None, lambda *a: None))
    assert result.text == compressed
    assert [c['key'] for c in transport.calls] == ['a', 'a']
    assert [c['model'] for c in transport.calls] == ['gemini-3.8-flash', 'gemini-3.6-flash']
