"""OpenAI-compatible JSON / SSE decoding. Never treat a partial reply as usable."""
import json
import re
import time


def read_model_json(raw):
    """只接受单个完整 JSON 或单个围栏，避免同名字段、拼接残片和非有限常量。"""
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError('模型回复包含重复字段。')
        return obj

    def invalid(_):
        raise ValueError('模型回复包含无效数字。')

    if not isinstance(raw, str):
        raise ValueError('模型未返回文本。')
    raw = raw.strip()
    fenced = re.fullmatch(r'\x60{3}(?:json)?\s*(.*?)\s*\x60{3}', raw, re.S | re.I)
    return json.loads(fenced[1] if fenced else raw, object_pairs_hook=unique, parse_constant=invalid)


def request_options(config):
    value = config.get('max_output_tokens', '自动')
    stream = bool(config.get('stream', config.get('provider', '').startswith('Qwen')))
    options = {'stream': stream}
    if value in (None, '', '自动', 'auto'):
        # Keep the known Qwen 3.8-27B capacity for backward compatibility.
        # JSON Mode is added separately by engine.py; streaming remains supported.
        if config.get('model', '').strip().lower() == 'qwen3.8-27b':
            options['max_tokens'] = 131072
    else:
        limit = int(value)
        if not 512 <= limit <= 131072:
            raise ValueError('高级输出上限应为512至131072，或填写“自动”；还需符合当前模型限制')
        options['max_tokens'] = limit
    return options


_USAGE_TOKEN_KEYS = ('prompt_tokens', 'completion_tokens', 'total_tokens', 'input_tokens', 'output_tokens')


def _candidate_usage_dicts(payload):
    if not isinstance(payload, dict):
        return
    if isinstance(payload.get('usage'), dict):
        yield payload['usage']
    err = payload.get('error')
    if isinstance(err, dict) and isinstance(err.get('usage'), dict):
        yield err['usage']


def merge_openai_usage(existing, payload) -> dict:
    """Monotonically merge OpenAI-compatible usage across split SSE chunks and error envelopes without double-counting or zero-clobbering."""
    base = dict(existing) if isinstance(existing, dict) else {}
    has_prior = any(k in base and base[k] is not None for k in _USAGE_TOKEN_KEYS)
    prompt_tok = int(base.get('prompt_tokens') if base.get('prompt_tokens') is not None else (base.get('input_tokens') or 0))
    comp_tok = int(base.get('completion_tokens') if base.get('completion_tokens') is not None else (base.get('output_tokens') or 0))
    total_tok = int(base.get('total_tokens') or 0)
    saw_token_key = has_prior
    saw_prompt_key = 'prompt_tokens' in base or 'input_tokens' in base
    saw_comp_key = 'completion_tokens' in base or 'output_tokens' in base

    for raw_u in _candidate_usage_dicts(payload):
        if not any(k in raw_u and raw_u[k] is not None for k in _USAGE_TOKEN_KEYS):
            continue
        saw_token_key = True
        for k, v in raw_u.items():
            if k not in _USAGE_TOKEN_KEYS and v is not None:
                base[k] = v
        if raw_u.get('prompt_tokens') is not None or raw_u.get('input_tokens') is not None:
            saw_prompt_key = True
            cur_p = int(raw_u.get('prompt_tokens') if raw_u.get('prompt_tokens') is not None else (raw_u.get('input_tokens') or 0))
            prompt_tok = max(prompt_tok, cur_p)
        if raw_u.get('completion_tokens') is not None or raw_u.get('output_tokens') is not None:
            saw_comp_key = True
            cur_c = int(raw_u.get('completion_tokens') if raw_u.get('completion_tokens') is not None else (raw_u.get('output_tokens') or 0))
            comp_tok = max(comp_tok, cur_c)
        cur_t = int(raw_u.get('total_tokens') or 0)
        total_tok = max(total_tok, cur_t, prompt_tok + comp_tok)

    if not saw_token_key:
        return base if base else {}
    if saw_prompt_key or prompt_tok > 0:
        base['prompt_tokens'] = prompt_tok
    if saw_comp_key or comp_tok > 0:
        base['completion_tokens'] = comp_tok
    base['total_tokens'] = max(total_tok, prompt_tok + comp_tok)
    return base


def extract_openai_usage(payload) -> dict:
    """Normalize OpenAI-compatible usage from a single JSON/SSE object."""
    return merge_openai_usage(None, payload)


def consume_error_body_usage(raw_text: str, content_type: str, record: dict) -> None:
    """Extract billed usage from HTTP 4xx/5xx bodies supporting both JSON and multi-line SSE event frames."""
    if not raw_text or not raw_text.strip():
        return
    parsed_any_sse = False
    data_lines: list[str] = []

    def flush_sse_frame():
        nonlocal parsed_any_sse
        if not data_lines:
            return
        frame = '\n'.join(data_lines).strip()
        data_lines.clear()
        if not frame or frame == '[DONE]':
            return
        try:
            obj = json.loads(frame)
        except (ValueError, TypeError):
            return
        if isinstance(obj, dict):
            parsed_any_sse = True
            merged = merge_openai_usage(record.get('usage'), obj)
            if merged:
                record['usage'] = merged

    if 'text/event-stream' in (content_type or '').lower() or 'data:' in raw_text:
        for raw_ln in raw_text.splitlines():
            ln = raw_ln.rstrip('\r\n')
            if not ln:
                flush_sse_frame()
            elif ln.startswith('data:'):
                data_lines.append(ln[5:].lstrip())
        flush_sse_frame()

    if not parsed_any_sse:
        try:
            obj = json.loads(raw_text)
        except (ValueError, TypeError):
            return
        if isinstance(obj, dict):
            merged = merge_openai_usage(record.get('usage'), obj)
            if merged:
                record['usage'] = merged


def consume_json(payload, record):
    if isinstance(payload, dict):
        u = merge_openai_usage(record.get('usage'), payload)
        if u:
            record['usage'] = u
    if not isinstance(payload, dict) or payload.get('error'):
        raise ValueError('接口返回错误对象，不是模型答案')
    choices = payload.get('choices') or []
    if not choices or not isinstance(choices[0], dict):
        raise ValueError('接口未返回choices，协议格式不兼容')
    choice = choices[0]
    output = (choice.get('message') or {}).get('content')
    if not isinstance(output, str):
        raise ValueError('接口未返回文本答案')
    record.update(output=output, finish_reason=choice.get('finish_reason'),
                  response_id=payload.get('id'), usage=record.get('usage') or {})


def consume_stream(response, record, progress=lambda text: None):
    """Keep partial content and usage in record, including on read/decode/error failures."""
    data_lines = []
    last_progress = 0
    stream_error = None
    record['stream_complete'] = False

    def event():
        nonlocal last_progress, stream_error
        if not data_lines:
            return False
        data = '\n'.join(data_lines)
        data_lines.clear()
        if data.strip() == '[DONE]':
            record['stream_complete'] = True
            return True
        try:
            chunk = json.loads(data)
        except (ValueError, TypeError):
            raise ValueError('流式响应含无效JSON数据块') from None
        if not isinstance(chunk, dict):
            raise ValueError('接口在生成途中返回错误')
        if chunk.get('id'):
            record['response_id'] = chunk['id']
        u = merge_openai_usage(record.get('usage'), chunk)
        if u:
            record['usage'] = u
        if chunk.get('error'):
            stream_error = '接口在生成途中返回错误'
            return False
        if stream_error is not None:
            return False
        for choice in chunk.get('choices') or []:
            if choice.get('index', 0) != 0:
                continue
            if choice.get('finish_reason'):
                record['finish_reason'] = choice['finish_reason']
            delta = choice.get('delta') or {}
            content = delta.get('content')
            if content is not None and not isinstance(content, str):
                raise ValueError('流式答案不是文本格式')
            record['output'] += content or ''
            # Reasoning is not the JSON answer; count only, do not concatenate.
            record['reasoning_characters'] = record.get('reasoning_characters', 0) + len(delta.get('reasoning_content') or '')
        now = time.monotonic()
        if now - last_progress >= 1:
            progress(f"模型正在返回：已收到{len(record['output'])}字（不是token用量）")
            last_progress = now
        return False

    for raw_line in response:
        line = raw_line.decode('utf-8').rstrip('\r\n')
        if not line:
            if event():
                break
        elif line.startswith('data:'):
            data_lines.append(line[5:].lstrip())
    else:
        event()  # tolerate a final event without its trailing blank line
    if stream_error is not None:
        raise ValueError(stream_error)
    if not record['stream_complete']:
        raise ValueError('流式接收提前结束，未收到结束信号；不能把部分答案用于批改')
    if not record.get('finish_reason'):
        raise ValueError('流式响应缺少finish_reason，无法确认答案完整')


def check_response(record):
    if not record:
        return
    status = record.get('http_status')
    error = str(record.get('error') or '')
    failure = record.get('transport_failure')
    if failure or (isinstance(status, int) and not 200 <= status < 300):
        cause = str(failure) if failure else f'HTTP {status}'
        if cause not in error:
            error = f'{cause} {error}'.strip()
        if (failure in ('等待超时', '连接中断或接收失败') or status == 408
                or isinstance(status, int) and status >= 500) and '计费' not in error:
            error += '。服务商可能已计费，请核对调用记录后手动重试。'
    if error:
        raise ValueError(error)
    reason = record.get('finish_reason')
    if reason == 'length':
        limit = record.get('max_tokens', '服务商默认')
        raise ValueError(f'模型输出被截断（finish_reason=length，单次输出上限{limit} tokens）。'
                         '这不是连接失败。部分输出和用量已保留在调用记录；未自动重试。'
                         '已停止使用不完整结果。请导出诊断记录检查服务端限制或异常重复输出，不要连续重复调用。')
    if reason not in (None, 'stop'):
        raise ValueError(f'模型未正常完成（finish_reason={reason}），结果不用于批改；请查看调用记录。')


def unfinished_grade_reason(text):
    """合法 JSON 也可能只有开场词。保留有内容的短理由，例如“漏项”“未答”。"""
    if not isinstance(text, str):
        return True
    value = re.sub(r'\s+', '', text).strip('。.…：:，,；;“”「」')
    return not value or bool(re.fullmatch(
        r'(?:学生(?:的)?(?:回答|作答|答案|答复|答|填写|写|选择)|原答|该生(?:回答|作答|答案|答))'
        r'(?:是|为|写了|了|的是|内容为)?', value))


def request_failure_reason(stage, exc=None):
    from core.app_log import redact_text
    if isinstance(exc, TimeoutError):
        detail = '等待超时，服务商可能已计费，请核对调用记录后手动重试'
    elif exc is None:
        detail = '返回内容缺题、题号重复或格式异常'
    else:
        detail = redact_text(str(exc) or type(exc).__name__).strip()[:180]
    return f'{stage}请求未完成。{detail}'


def mark_request_failed(row, reason):
    if row.get('teacher_verdict'):
        return
    row.update(model_request_failed=True, verdict='needs_review', is_blank=False,
               reviewed=False, reason=reason, note=reason)
    for key in ('score_ratio', 'auto_approved', 'local_choice_confirmed'):
        row.pop(key, None)
