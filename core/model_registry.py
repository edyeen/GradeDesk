"""Multi-vendor AI provider catalog, multi-protocol transport, 4-stage routing, and live probing."""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from core.api_pool import concurrency, parse_keys, parse_parallel_limit
from core.image_store import image_base64, image_mime
from core.version import APP_VERSION


LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})


def safe_urlsplit(url: str | None):
    """Parse URL safely without ever raising ValueError (e.g. incomplete IPv6 literal)."""
    raw = (url or '').strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        _ = parts.port
        return parts
    except ValueError:
        return None


def is_loopback_host(hostname: str | None) -> bool:
    return (hostname or '').strip().lower() in LOOPBACK_HOSTS


def is_loopback_url(url: str | None) -> bool:
    parts = safe_urlsplit(url)
    return bool(parts and is_loopback_host(parts.hostname))


def validate_vendor_url_syntax(url: str | None, label: str = '模型接口') -> None:
    """Reject malformed non-empty URLs before persisting so startup/summary can never brick."""
    raw = (url or '').strip()
    if not raw or raw == 'https://':
        return
    parts = safe_urlsplit(raw)
    if parts is None or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError(f'{label}的接口地址格式无效，请填写完整的 HTTPS 地址（不含密钥或查询参数）。')
    loopback = is_loopback_host(parts.hostname)
    allowed = ('http', 'https') if loopback else ('https',)
    if parts.scheme not in allowed:
        raise ValueError(f'{label}的接口地址必须使用 https://（本机回环服务可使用 http://127.0.0.1 或 localhost）。')


# Known retired / deprecated model IDs as of late 2026, surfaced as non-blocking migration hints.
DEPRECATED_MODEL_NOTICES: dict[str, dict] = {
    'deepseek-chat': {
        'status': 'retired',
        'replacement': 'deepseek-v4-pro',
        'note': 'DeepSeek 官方已于 2026-07-24 停用 deepseek-chat，建议改用 deepseek-v4-pro 或 deepseek-flash。',
    },
    'deepseek-reasoner': {
        'status': 'retired',
        'replacement': 'deepseek-v4-pro',
        'note': 'DeepSeek 官方已于 2026-07-24 停用 deepseek-reasoner，建议改用 deepseek-v4-pro。',
    },
    'claude-sonnet-4-20250514': {
        'status': 'retired',
        'replacement': 'claude-sonnet-5-5',
        'note': 'claude-sonnet-4-20250514 已于 2026-06-15 退役，建议升级至 claude-sonnet-5-5。',
    },
    'claude-sonnet-4': {
        'status': 'retired',
        'replacement': 'claude-sonnet-5-5',
        'note': 'Claude Sonnet 4 系列已退役，建议升级至 claude-sonnet-5-5。',
    },
    'claude-3-5-haiku-latest': {
        'status': 'retired',
        'replacement': 'claude-haiku-5-5',
        'note': 'Claude 3.5 Haiku 系列已于 2026-02-19 退役，建议升级至 claude-haiku-5-5。',
    },
    'claude-3-5-haiku-20241022': {
        'status': 'retired',
        'replacement': 'claude-haiku-5-5',
        'note': 'Claude 3.5 Haiku 系列已于 2026-02-19 退役，建议升级至 claude-haiku-5-5。',
    },
    'gemini-2.5-pro': {
        'status': 'deprecated',
        'replacement': 'gemini-3.8-flash',
        'note': 'gemini-2.5-pro 已被官方弃用并自动重定向计费，建议显式改用 gemini-3.8-flash。',
    },
    'gemini-2.5-flash': {
        'status': 'deprecated',
        'replacement': 'gemini-3.5-flash',
        'note': 'gemini-2.5-flash 已被官方弃用并自动重定向，建议显式改用 gemini-3.5-flash。',
    },
    'gemini-2.5-flash-lite': {
        'status': 'deprecated',
        'replacement': 'gemini-3.5-flash-lite',
        'note': 'gemini-2.5-flash-lite 已被官方弃用，建议显式改用 gemini-3.5-flash-lite。',
    },
    'o4-mini': {
        'status': 'retired',
        'replacement': 'gpt-5-mini',
        'note': 'OpenAI 已于 2026-10-23 停用 o4-mini，建议改用 gpt-5-mini 或 gpt-6.1-terra。',
    },
}


# Curated vendor catalog covering Domestic Direct, Global & Aggregators, Local Offline, and Custom Gateways.
PROVIDER_CATALOG: tuple[dict, ...] = (
    {
        'id': 'dashscope',
        'name': '阿里百炼（通义千问 Qwen）',
        'short_name': '百炼 Qwen',
        'family': 'qwen',
        'category': 'domestic',
        'protocol': 'openai',
        'default_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'requires_key': True,
        'description': '国内直连高并发主力，支持视觉初判、版面定位与多档模型自动分流。',
        'models': [
            {'id': 'qwen3.8-flash', 'label': 'Qwen 3.8 Flash（高速视觉初读推荐）', 'vision': True, 'reasoning': False, 'stages': ['primary', 'review'], 'status': 'active'},
            {'id': 'qwen3.7-flash', 'label': 'Qwen 3.7 Flash（稳定视觉初读）', 'vision': True, 'reasoning': False, 'stages': ['primary', 'review'], 'status': 'active'},
            {'id': 'qwen3.7-plus', 'label': 'Qwen 3.7 Plus（均衡拆题与交叉复核）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'review', 'judge'], 'status': 'active'},
            {'id': 'qwen3.8-max', 'label': 'Qwen 3.8 Max（高精度拆题与疑难终审）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'review', 'judge'], 'status': 'active'},
            {'id': 'qwen4-max', 'label': 'Qwen 4 Max（旗舰版面定位与复杂仲裁）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'judge'], 'status': 'active'},
            {'id': 'qwen-vl-max', 'label': 'Qwen-VL-Max（百炼通用视觉旗舰）', 'vision': True, 'reasoning': False, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
            {'id': 'deepseek-v3', 'label': '百炼 DeepSeek-V3（仅纯文本语义判分）', 'vision': False, 'reasoning': False, 'stages': ['judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'volcengine',
        'name': '火山方舟（豆包 Doubao）',
        'short_name': '火山豆包',
        'family': 'doubao',
        'category': 'domestic',
        'protocol': 'openai',
        'default_url': 'https://ark.cn-beijing.volces.com/api/v3',
        'requires_key': True,
        'description': '字节火山引擎直连，手写体识别快，适合与百炼组成国内异构双盲复核。',
        'models': [
            {'id': 'doubao-seed-2-0-mini-260428', 'label': 'Doubao Seed 2.0 Mini（高速低成本初读）', 'vision': True, 'reasoning': True, 'stages': ['primary', 'review'], 'status': 'active'},
            {'id': 'doubao-seed-2-0-lite-260428', 'label': 'Doubao Seed 2.0 Lite（均衡拆题与复核）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
            {'id': 'doubao-1-5-vision-pro-32k-250115', 'label': 'Doubao 1.5 Vision Pro 32K', 'vision': True, 'reasoning': False, 'stages': ['analyze', 'review', 'judge'], 'status': 'active'},
            {'id': 'deepseek-v3-250324', 'label': '方舟 DeepSeek-V3（仅纯文本语义判分）', 'vision': False, 'reasoning': False, 'stages': ['judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'siliconflow',
        'name': '硅基流动（SiliconFlow 聚合）',
        'short_name': '硅基流动',
        'family': 'aggregator_sf',
        'category': 'domestic',
        'protocol': 'openai',
        'default_url': 'https://api.siliconflow.cn/v1',
        'requires_key': True,
        'description': '单 Key 聚合开源视觉与推理主力（Qwen2.5-VL + DeepSeek-V3/R1）。',
        'models': [
            {'id': 'Pro/Qwen/Qwen2.5-VL-7B-Instruct', 'label': 'Qwen2.5-VL-7B Pro（轻量高速识图）', 'vision': True, 'reasoning': False, 'stages': ['primary'], 'status': 'active'},
            {'id': 'Qwen/Qwen2.5-VL-72B-Instruct', 'label': 'Qwen2.5-VL-72B（高精度拆题与复核）', 'vision': True, 'reasoning': False, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
            {'id': 'deepseek-ai/DeepSeek-V3', 'label': 'DeepSeek-V3（纯文本主观题语义判分）', 'vision': False, 'reasoning': False, 'stages': ['judge'], 'status': 'active'},
            {'id': 'deepseek-ai/DeepSeek-R1', 'label': 'DeepSeek-R1（纯文本深度推理终审）', 'vision': False, 'reasoning': True, 'stages': ['judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'zhipu',
        'name': '智谱开放平台（GLM-4V）',
        'short_name': '智谱 GLM',
        'family': 'glm',
        'category': 'domestic',
        'protocol': 'openai',
        'default_url': 'https://open.bigmodel.cn/api/paas/v4',
        'requires_key': True,
        'description': 'GLM 视觉系列，Flash 档经济快速，适合日常练习初读或交叉复核。',
        'models': [
            {'id': 'glm-4.6v-flash', 'label': 'GLM-4.6V-Flash（经济高速识图）', 'vision': True, 'reasoning': True, 'stages': ['primary', 'review'], 'status': 'active'},
            {'id': 'glm-4v-plus-0111', 'label': 'GLM-4V-Plus（拆题与高精度复核）', 'vision': True, 'reasoning': False, 'stages': ['analyze', 'review', 'judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'moonshot',
        'name': '月之暗面（Kimi 视觉）',
        'short_name': 'Kimi',
        'family': 'kimi',
        'category': 'domestic',
        'protocol': 'openai',
        'default_url': 'https://api.moonshot.cn/v1',
        'requires_key': True,
        'description': 'Kimi 多模态模型，长文本阅读理解与英语题干语义把握细致。',
        'models': [
            {'id': 'kimi-k2.5', 'label': 'Kimi K2.5（多模态拆题与复核）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
            {'id': 'moonshot-v1-32k-vision-preview', 'label': 'Moonshot V1 32K Vision', 'vision': True, 'reasoning': False, 'stages': ['primary', 'review'], 'status': 'active'},
        ],
    },
    {
        'id': 'deepseek',
        'name': 'DeepSeek 官方（V4 推理与多模态）',
        'short_name': 'DeepSeek',
        'family': 'deepseek',
        'category': 'domestic',
        'protocol': 'openai',
        'default_url': 'https://api.deepseek.com/v1',
        'requires_key': True,
        'description': 'DeepSeek V4 系列官方接口，V4 Pro 极适合第 ④ 槽位纯文本主观题推理判分，Flash 支持多模态。',
        'models': [
            {'id': 'deepseek-v4-pro', 'label': 'DeepSeek V4 Pro（纯文本主观题深度推理判分推荐）', 'vision': False, 'reasoning': True, 'stages': ['judge'], 'status': 'active'},
            {'id': 'deepseek-flash', 'label': 'DeepSeek V4.1 Flash（高速多模态与语义判分）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'baidu',
        'name': '百度千帆（文心视觉）',
        'short_name': '百度千帆',
        'family': 'ernie',
        'category': 'domestic',
        'protocol': 'openai',
        'default_url': 'https://qianfan.baidubce.com/v2',
        'requires_key': True,
        'description': '百度千帆 V2 兼容接口，中文手写与试卷印刷混排识别稳健。',
        'models': [
            {'id': 'ernie-4.5-vl-28b-a3b', 'label': 'ERNIE 4.5 VL 28B', 'vision': True, 'reasoning': False, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'openrouter',
        'name': 'OpenRouter（全球多模型聚合）',
        'short_name': 'OpenRouter',
        'family': 'aggregator_or',
        'category': 'global',
        'protocol': 'openai',
        'default_url': 'https://openrouter.ai/api/v1',
        'requires_key': True,
        'description': '单 Key 一站调用 Gemini 3.x、Claude 5.5、GPT-6 与 DeepSeek，最易组建跨家族异构复核。',
        'models': [
            {'id': 'google/gemini-3.5-flash', 'label': 'Gemini 3.5 Flash（高速异构识图/复核首选）', 'vision': True, 'reasoning': True, 'stages': ['primary', 'review'], 'status': 'active'},
            {'id': 'google/gemini-3.8-flash', 'label': 'Gemini 3.8 Flash（整卷复杂版面拆题与终审）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'review', 'judge'], 'status': 'active'},
            {'id': 'anthropic/claude-sonnet-5.5', 'label': 'Claude Sonnet 5.5（英文手写与作文判分极强）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'review', 'judge'], 'status': 'active'},
            {'id': 'openai/gpt-6-luna', 'label': 'GPT-6 Luna（均衡高并发多模态）', 'vision': True, 'reasoning': False, 'stages': ['primary', 'review'], 'status': 'active'},
            {'id': 'deepseek/deepseek-v4-pro', 'label': 'DeepSeek V4 Pro（纯文本主观题推理判分）', 'vision': False, 'reasoning': True, 'stages': ['judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'gemini',
        'name': 'Google Gemini 官方（原生接口）',
        'short_name': 'Gemini',
        'family': 'gemini',
        'category': 'global',
        'protocol': 'gemini',
        'default_url': 'https://generativelanguage.googleapis.com/v1beta',
        'requires_key': True,
        'description': 'Google AI Studio 原生多模态协议，整页题框坐标感与英文连笔识别表现突出。',
        'models': [
            {'id': 'gemini-3.5-flash', 'label': 'Gemini 3.5 Flash（高速识图与异构复核首选）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
            {'id': 'gemini-3.8-flash', 'label': 'Gemini 3.8 Flash（高阶拆题与疑难终审）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'review', 'judge'], 'status': 'active'},
            {'id': 'gemini-3.5-flash-lite', 'label': 'Gemini 3.5 Flash-Lite（超低成本批量初读）', 'vision': True, 'reasoning': False, 'stages': ['primary'], 'status': 'active'},
        ],
    },
    {
        'id': 'anthropic',
        'name': 'Anthropic Claude 官方（原生接口）',
        'short_name': 'Claude',
        'family': 'claude',
        'category': 'global',
        'protocol': 'anthropic',
        'default_url': 'https://api.anthropic.com/v1',
        'requires_key': True,
        'description': 'Anthropic Messages 原生协议，擅长复杂评分细则（Rubric）、开放问答与英语作文批改。',
        'models': [
            {'id': 'claude-sonnet-5-5', 'label': 'Claude Sonnet 5.5（拆题、复核与主观题终审）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
            {'id': 'claude-haiku-5-5', 'label': 'Claude Haiku 5.5（高速轻量识图与复核）', 'vision': True, 'reasoning': False, 'stages': ['primary', 'review'], 'status': 'active'},
            {'id': 'claude-opus-5-5', 'label': 'Claude Opus 5.5（旗舰复杂版面拆题与仲裁）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'openai',
        'name': 'OpenAI 官方',
        'short_name': 'OpenAI',
        'family': 'openai',
        'category': 'global',
        'protocol': 'openai',
        'default_url': 'https://api.openai.com/v1',
        'requires_key': True,
        'description': 'OpenAI 官方多模态接口，支持 GPT-6 Luna / Terra 系列与 GPT-5 Mini 视觉推理。',
        'models': [
            {'id': 'gpt-6-luna', 'label': 'GPT-6 Luna（高速多模态初读/复核）', 'vision': True, 'reasoning': False, 'stages': ['primary', 'review'], 'status': 'active'},
            {'id': 'gpt-6.1-terra', 'label': 'GPT-6.1 Terra（高精度试卷解析与终审）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'review', 'judge'], 'status': 'active'},
            {'id': 'gpt-5-mini', 'label': 'GPT-5 Mini（轻量视觉推理，o4-mini 替代）', 'vision': True, 'reasoning': True, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'ollama',
        'name': 'Ollama 本机离线大模型',
        'short_name': '本地 Ollama',
        'family': 'local_ollama',
        'category': 'local',
        'protocol': 'openai',
        'default_url': 'http://127.0.0.1:11434/v1',
        'requires_key': False,
        'description': '零费用、数据不出本机，需在本机启动 Ollama 后显式启用；配合内置 RapidOCR 可纯离线运行。',
        'models': [
            {'id': 'qwen2.5vl:7b', 'label': 'Qwen2.5-VL 7B（16GB+ 内存视觉推荐）', 'vision': True, 'reasoning': False, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
            {'id': 'qwen2.5vl:3b', 'label': 'Qwen2.5-VL 3B（8GB 内存轻量视觉）', 'vision': True, 'reasoning': False, 'stages': ['primary', 'review'], 'status': 'active'},
            {'id': 'gemma3:12b', 'label': 'Gemma 3 12B（本地异构多模态）', 'vision': True, 'reasoning': False, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
            {'id': 'deepseek-r1:14b', 'label': 'DeepSeek-R1 14B（仅纯文本主观题推理判分）', 'vision': False, 'reasoning': True, 'stages': ['judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'lmstudio',
        'name': 'LM Studio / vLLM / MLX 本机服务',
        'short_name': '本机服务',
        'family': 'local_lmstudio',
        'category': 'local',
        'protocol': 'openai',
        'default_url': 'http://127.0.0.1:1234/v1',
        'requires_key': False,
        'description': '连接本机已启动的 LM Studio、Apple Silicon MLX Server 或内网自建 vLLM 视觉服务。',
        'models': [
            {'id': 'qwen2.5-vl-7b-instruct', 'label': 'Qwen2.5-VL-7B-Instruct（本机加载）', 'vision': True, 'reasoning': False, 'stages': ['analyze', 'primary', 'review', 'judge'], 'status': 'active'},
        ],
    },
    {
        'id': 'custom',
        'name': '自定义兼容网关 / 企业中转站',
        'short_name': '自定义网关',
        'family': 'custom',
        'category': 'custom',
        'protocol': 'openai',
        'default_url': 'https://',
        'requires_key': True,
        'description': '支持任意 OpenAI / Gemini / Claude 协议兼容的学校私有网关或第三方 API 中转。',
        'models': [],
    },
    {
        'id': 'custom_secondary',
        'name': '自定义兼容网关 2（副网关 / 异构复核）',
        'short_name': '自定义网关 2',
        'family': 'custom_secondary',
        'category': 'custom',
        'protocol': 'openai',
        'default_url': 'https://',
        'requires_key': True,
        'description': '第二路独立自定义网关，用于双私有网关或双第三方中转站的异构交叉复核。',
        'models': [],
    },
)

CATALOG_BY_ID: dict[str, dict] = {item['id']: item for item in PROVIDER_CATALOG}

ROUTING_PRESETS: tuple[dict, ...] = (
    {
        'id': 'smart_tier',
        'name': '智能分级路由（推荐）',
        'description': '自动选用所选厂商的高速视觉模型初读、高阶模型拆题与复核，兼顾速度与准确率。',
    },
    {
        'id': 'cross_family',
        'name': '跨厂商异构双盲（高准确度）',
        'description': '初读与复核采用两个不同模型家族独立交叉验证，消除同源视觉幻觉（需配置两家不同家族模型）。',
    },
    {
        'id': 'single_direct',
        'name': '单模型极简直通（省费用 / 本地适用）',
        'description': '只用主模型，不自动交叉复判或仲裁。数学精批可另选核读末行，每面最多增加一次调用。',
    },
    {
        'id': 'custom_stages',
        'name': '自定义四槽位编排（高级）',
        'description': '为「拆题、初读、交叉复核、主观题语义终审」四个工序自由混搭不同厂商与模型。',
    },
)

STAGE_SPECS: tuple[dict, ...] = (
    {'id': 'analyze', 'name': '① 试卷拆题与参考答案', 'step': '第 1–2 步', 'requires_vision': True,
     'description': '识别空白卷题框、题干并生成评分细则（每套卷仅调用一次，建议用高规格视觉模型）。'},
    {'id': 'primary', 'name': '② 学生卷高速识图初判', 'step': '第 3 步初读', 'requires_vision': True,
     'description': '忠实转录整班学生手写作答并完成初判（调用最密集，建议用高速低延迟视觉模型并关闭思考）。'},
    {'id': 'review', 'name': '③ 异构交叉复核', 'step': '第 3 步复判', 'requires_vision': True,
     'description': '对疑点题（快速模式）或高风险/全部题（精确模式）独立二审，不同模型家族搭配效果最佳。'},
    {'id': 'judge', 'name': '④ 语义判分与疑难终审', 'step': '主观题 / 精确仲裁', 'requires_vision': False,
     'description': '负责纯文本主观题语义评分（可挂载 DeepSeek 等纯文本强推理模型）或精确模式三审仲裁。'},
)


_MODEL_SNAPSHOT_SUFFIX_RE = re.compile(
    r'(?:'
    r'[-_]20\d{2}[-_](?:0[1-9]|1[0-2])[-_](?:0[1-9]|[12]\d|3[01])'
    r'|[-_]20\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])'
    r'|[-_]2\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])'
    r'|[-_]preview[-_](?:0[1-9]|1[0-2])[-_](?:0[1-9]|[12]\d|3[01])'
    r'|[-_](?:latest|preview)'
    r')$'
)


def canonical_model_key(model_id: str | None) -> str:
    """Canonicalize underlying model name across gateways/OpenRouter namespaces so the same model cannot vote twice."""
    mid = (model_id or '').strip().lower()
    if not mid:
        return ''
    bare = mid.rsplit('/', 1)[-1]
    if ':' in bare:
        stem, tag = bare.split(':', 1)
        # Keep parameter-size tags (e.g. :7b, :14b) as distinct weights; strip router tags (:free, :latest, :online)
        if re.fullmatch(r'\d+(?:\.\d+)?b', tag):
            bare = f'{stem}:{tag}'
        else:
            bare = stem
    while True:
        trimmed = _MODEL_SNAPSHOT_SUFFIX_RE.sub('', bare)
        if trimmed == bare or not trimmed:
            break
        bare = trimmed
    bare = re.sub(r'(?<=\d)\.(?=\d)', '-', bare)
    return bare


def infer_model_family(vendor_id: str, model_id: str) -> str:
    """Infer underlying model architecture family regardless of whether accessed directly or via aggregator/local host."""
    mid = (model_id or '').strip().lower()
    bare = mid.rsplit('/', 1)[-1].split(':', 1)[0]
    if 'gemini' in mid or 'gemma' in bare:
        return 'gemini'
    if 'claude' in mid or mid.startswith('anthropic/'):
        return 'claude'
    if 'gpt-' in bare or 'chatgpt' in bare or mid.startswith('openai/') or re.match(r'^o[13456](?:[-_]|$)', bare):
        return 'openai'
    if any(k in bare for k in ('qwen', 'qwq', 'qvq')):
        return 'qwen'
    if 'deepseek' in mid:
        return 'deepseek'
    if 'doubao' in bare:
        return 'doubao'
    if 'glm' in bare or 'chatglm' in bare:
        return 'glm'
    if 'kimi' in bare or 'moonshot' in bare:
        return 'kimi'
    if 'ernie' in bare:
        return 'ernie'
    if 'llama' in bare:
        return 'llama'
    if 'mistral' in bare or 'pixtral' in bare:
        return 'mistral'
    return CATALOG_BY_ID.get(vendor_id, {}).get('family', vendor_id)


def model_lifecycle_notice(model_id: str) -> dict | None:
    mid = (model_id or '').strip().lower()
    if not mid:
        return None
    bare = mid.rsplit('/', 1)[-1]
    return DEPRECATED_MODEL_NOTICES.get(mid) or DEPRECATED_MODEL_NOTICES.get(bare)


def _normalize_vision_pref(val) -> str:
    if val is True or val in ('yes', 'vision', 'true'):
        return 'yes'
    if val is False or val in ('no', 'text', 'false'):
        return 'no'
    return 'auto'


def model_supports_vision(vendor_id: str, model_id: str, *, vision_override=None) -> bool:
    """Determine whether model_id accepts images across vendor namespaces, OpenRouter paths, Ollama tags, and manual overrides."""
    pref = _normalize_vision_pref(vision_override)
    if pref == 'yes':
        return True
    if pref == 'no':
        return False

    mid = (model_id or '').strip().lower()
    if not mid:
        return False

    spec = CATALOG_BY_ID.get(vendor_id, {})
    for m in spec.get('models') or ():
        if m['id'].lower() == mid:
            return bool(m.get('vision', True))

    bare = mid.rsplit('/', 1)[-1]
    stem = bare.split(':', 1)[0]

    for cat in PROVIDER_CATALOG:
        for m in cat.get('models') or ():
            cm = m['id'].lower()
            if cm == mid or cm.rsplit('/', 1)[-1] == bare:
                return bool(m.get('vision', True))

    # Explicit multimodal markers
    if any(tok in stem for tok in (
        '-vl', 'vl-', 'vision', 'llava', 'pixtral', 'internvl', 'minicpm-v',
        'qvq', 'qwen2.5vl', 'qwen2vl', 'qwen3vl', 'gemma3', 'deepseek-flash', 'deepseek-v4-flash', 'deepseek-vl',
    )):
        return True

    # Known pure-text model families & tags (including deepseek-r1:14b, deepseek/deepseek-r1, deepseek-v4-pro, qwq, etc.)
    if 'deepseek' in mid or stem.startswith('deepseek'):
        return False
    if stem in ('qwen-plus', 'qwen-max', 'qwen-turbo', 'qwen-long', 'qwq', 'qwen2.5', 'qwen2', 'qwen3'):
        return False
    if any(stem.startswith(p) for p in ('qwen-plus-', 'qwen-max-', 'qwen-turbo-', 'qwq-', 'qwen2.5-', 'qwen2-', 'qwen3-')):
        # Note: native multimodal Qwen 3.7 / 3.8 / 4 use 'qwen3.7-*', 'qwen3.8-*', 'qwen4-*' (dot, not hyphen).
        return False
    if any(stem.startswith(p) for p in ('glm-4-plus', 'glm-4-air', 'glm-4-flash', 'glm-z1')):
        return False
    if any(stem.startswith(p) for p in ('moonshot-v1-8k', 'moonshot-v1-32k', 'moonshot-v1-128k')):
        return False
    if any(stem.startswith(p) for p in ('llama3', 'llama-3')) and 'vision' not in stem:
        return False
    return True


def default_hub_config() -> dict:
    vendors = {}
    for spec in PROVIDER_CATALOG:
        vid = spec['id']
        models = spec.get('models') or []
        default_m = models[0]['id'] if vid == 'deepseek' and models else next(
            (m['id'] for m in models if m.get('vision')),
            models[0]['id'] if models else '',
        )
        vendors[vid] = {
            'url': spec['default_url'],
            'key': '',
            'model': default_m,
            'protocol': spec['protocol'],
            # Keyless local services start disabled until user explicitly enables/selects them (P1-3).
            'enabled': bool(spec.get('requires_key', True)),
            'vision': 'auto',
        }
    return {
        'version': 1,
        'enabled': False,
        'preset': 'smart_tier',
        'active_vendor': 'dashscope',
        'secondary_vendor': '',
        'vendors': vendors,
        'stages': {
            'analyze': {'vendor': 'inherit', 'model': '', 'thinking': 'low', 'vision': 'auto'},
            'primary': {'vendor': 'inherit', 'model': '', 'thinking': 'off', 'vision': 'auto'},
            'review': {'vendor': 'inherit', 'model': '', 'thinking': 'off', 'vision': 'auto'},
            'judge': {'vendor': 'inherit', 'model': '', 'thinking': 'low', 'vision': 'auto'},
        },
    }


def _match_catalog_vendor_by_url(url: str) -> str | None:
    clean = (url or '').strip().rstrip('/').removesuffix('/chat/completions')
    if not clean:
        return None
    for spec in PROVIDER_CATALOG:
        if spec['id'] in ('custom', 'custom_secondary'):
            continue
        if clean == spec['default_url'].rstrip('/'):
            return spec['id']
    return None


def _migrate_legacy_fields_into_hub(hub: dict, fields: dict) -> None:
    """Losslessly populate hub from legacy fields (official DashScope, DashScope + Relay, or legacy_grade custom)."""
    from core.grading_modes import OFFICIAL, RELAY_URL

    flash_key = str(fields.get('mode_flash_key') or '').strip()
    relay_key = str(fields.get('mode_relay_key') or '').strip()
    relay_url = str(fields.get('mode_relay_url') or RELAY_URL).strip()
    if flash_key:
        hub['vendors']['dashscope']['key'] = flash_key

    if fields.get('legacy_grade'):
        p_url = str(fields.get('url') or '').strip()
        p_model = str(fields.get('model') or '').strip()
        p_key = str(fields.get('key') or '').strip()
        p_vid = _match_catalog_vendor_by_url(p_url) or 'custom'
        if p_url:
            hub['vendors'][p_vid]['url'] = p_url
        if p_model:
            hub['vendors'][p_vid]['model'] = p_model
        if p_key:
            hub['vendors'][p_vid]['key'] = p_key
        hub['vendors'][p_vid]['enabled'] = True
        hub['active_vendor'] = p_vid

        if fields.get('dual_enabled') and str(fields.get('rev_url') or '').strip() and str(fields.get('rev_model') or '').strip():
            r_url = str(fields.get('rev_url') or '').strip()
            r_model = str(fields.get('rev_model') or '').strip()
            r_key = str(fields.get('rev_key') or '').strip()
            cand_vid = _match_catalog_vendor_by_url(r_url)
            if cand_vid and (cand_vid != p_vid or (r_url == p_url and r_key == p_key)):
                r_vid = cand_vid
            elif p_vid != 'custom':
                r_vid = 'custom'
            elif r_url != p_url or r_key != p_key:
                r_vid = 'custom_secondary'
            else:
                r_vid = p_vid
            if r_vid != p_vid or not p_url:
                hub['vendors'][r_vid]['url'] = r_url
                hub['vendors'][r_vid]['model'] = r_model
                hub['vendors'][r_vid]['key'] = r_key
                hub['vendors'][r_vid]['enabled'] = True
            hub['preset'] = 'custom_stages'
            hub['stages']['analyze'] = {'vendor': p_vid, 'model': p_model, 'thinking': 'low', 'vision': 'auto'}
            hub['stages']['primary'] = {'vendor': p_vid, 'model': p_model, 'thinking': 'off', 'vision': 'auto'}
            hub['stages']['review'] = {'vendor': r_vid, 'model': r_model, 'thinking': 'off', 'vision': 'auto'}
            hub['stages']['judge'] = {'vendor': r_vid, 'model': r_model, 'thinking': 'low', 'vision': 'auto'}
        else:
            hub['preset'] = 'single_direct'
        return

    if fields.get('mode_connection') and fields.get('mode_connection') != OFFICIAL:
        if relay_url:
            hub['vendors']['custom']['url'] = relay_url
        if relay_key:
            hub['vendors']['custom']['key'] = relay_key
        if not hub['vendors']['custom']['model']:
            hub['vendors']['custom']['model'] = 'gpt-6-luna'
        hub['active_vendor'] = 'dashscope'
        hub['secondary_vendor'] = 'custom'
        hub['preset'] = 'custom_stages'
        hub['stages']['analyze'] = {'vendor': 'dashscope', 'model': 'qwen3.7-plus', 'thinking': 'low', 'vision': 'auto'}
        hub['stages']['primary'] = {'vendor': 'dashscope', 'model': 'qwen3.8-flash', 'thinking': 'off', 'vision': 'auto'}
        hub['stages']['review'] = {'vendor': 'custom', 'model': 'gpt-6-luna', 'thinking': 'off', 'vision': 'auto'}
        hub['stages']['judge'] = {'vendor': 'custom', 'model': 'gpt-6.1-terra', 'thinking': 'low', 'vision': 'auto'}
        return

    if relay_key and not hub['vendors']['custom']['key'].strip():
        hub['vendors']['custom']['key'] = relay_key
        if relay_url:
            hub['vendors']['custom']['url'] = relay_url
        if not hub['vendors']['custom']['model']:
            hub['vendors']['custom']['model'] = 'gpt-6-luna'


def normalize_hub_config(raw_hub: dict | None, fields: dict | None = None) -> dict:
    """Normalize persisted hub config and seamlessly import legacy settings before hub is explicitly saved."""
    hub = default_hub_config()
    explicit_disabled: set[str] = set()
    if isinstance(raw_hub, dict):
        hub['enabled'] = bool(raw_hub.get('enabled', True))
        if raw_hub.get('preset') in {p['id'] for p in ROUTING_PRESETS}:
            hub['preset'] = raw_hub['preset']
        if raw_hub.get('active_vendor') in CATALOG_BY_ID:
            hub['active_vendor'] = raw_hub['active_vendor']
        if isinstance(raw_hub.get('secondary_vendor'), str):
            sec = raw_hub['secondary_vendor']
            hub['secondary_vendor'] = sec if sec in CATALOG_BY_ID else ''
        override = raw_hub.get('analyze_override')
        if hub['enabled'] and isinstance(override, dict):
            vid, mid = override.get('vendor'), override.get('model')
            if isinstance(vid, str) and vid in CATALOG_BY_ID and isinstance(mid, str) and mid.strip():
                hub['analyze_override'] = {'vendor': vid, 'model': mid.strip()}
        raw_vendors = raw_hub.get('vendors')
        if isinstance(raw_vendors, dict):
            for vid, vcfg in raw_vendors.items():
                if vid in hub['vendors'] and isinstance(vcfg, dict):
                    target = hub['vendors'][vid]
                    if isinstance(vcfg.get('url'), str) and vcfg['url'].strip():
                        target['url'] = vcfg['url'].strip()
                    if isinstance(vcfg.get('key'), str):
                        target['key'] = vcfg['key']
                    if isinstance(vcfg.get('model'), str):
                        target['model'] = vcfg['model'].strip()
                    if vcfg.get('protocol') in ('openai', 'gemini', 'anthropic'):
                        target['protocol'] = vcfg['protocol']
                    if isinstance(vcfg.get('enabled'), bool):
                        target['enabled'] = vcfg['enabled']
                        if vcfg['enabled'] is False:
                            explicit_disabled.add(vid)
                    if 'vision' in vcfg:
                        target['vision'] = _normalize_vision_pref(vcfg.get('vision'))
        raw_stages = raw_hub.get('stages')
        if isinstance(raw_stages, dict):
            for sid, scfg in raw_stages.items():
                if sid in hub['stages'] and isinstance(scfg, dict):
                    st = hub['stages'][sid]
                    vendor_val = str(scfg.get('vendor') or 'inherit')
                    if vendor_val in ('inherit', 'disabled') or vendor_val in CATALOG_BY_ID:
                        if sid != 'review' and vendor_val == 'disabled':
                            vendor_val = 'inherit'
                        st['vendor'] = vendor_val
                    if isinstance(scfg.get('model'), str):
                        st['model'] = scfg['model'].strip()
                    if scfg.get('thinking') in ('off', 'low', 'auto'):
                        st['thinking'] = scfg['thinking']
                    if 'vision' in scfg:
                        st['vision'] = _normalize_vision_pref(scfg.get('vision'))

    has_explicit_vendors = isinstance(raw_hub, dict) and bool(raw_hub.get('enabled')) and isinstance(raw_hub.get('vendors'), dict)
    if isinstance(fields, dict) and not has_explicit_vendors:
        _migrate_legacy_fields_into_hub(hub, fields)

    # Implicitly mark a keyless local vendor as enabled when user explicitly assigns it to an active role.
    explicitly_referenced = {hub['active_vendor']}
    if hub['preset'] == 'cross_family' and hub['secondary_vendor']:
        explicitly_referenced.add(hub['secondary_vendor'])
    if hub['preset'] == 'custom_stages':
        for st in hub['stages'].values():
            if st.get('vendor') in CATALOG_BY_ID:
                explicitly_referenced.add(st['vendor'])
    for vid in explicitly_referenced:
        if vid in hub['vendors'] and vid not in explicit_disabled:
            hub['vendors'][vid]['enabled'] = True
    for vid, vcfg in hub['vendors'].items():
        if parse_keys(vcfg.get('key', '')) and vid not in explicit_disabled:
            vcfg['enabled'] = True
    return hub


def vendor_credentials_ready(hub: dict, vendor_id: str) -> bool:
    """Check whether vendor URL + key/local-enablement are valid (independent of whether model is set on vendor or stage)."""
    spec = CATALOG_BY_ID.get(vendor_id)
    vcfg = (hub.get('vendors') or {}).get(vendor_id)
    if not spec or not isinstance(vcfg, dict):
        return False
    if vcfg.get('enabled') is False:
        return False
    url = str(vcfg.get('url') or '').strip()
    if not url or url == 'https://':
        return False
    parsed = safe_urlsplit(url)
    if parsed is None or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return False
    loopback = is_loopback_host(parsed.hostname)
    if loopback:
        if parsed.scheme not in ('http', 'https'):
            return False
    elif parsed.scheme != 'https':
        return False
    has_key = bool(parse_keys(vcfg.get('key', '')))
    if has_key:
        return True
    if not spec.get('requires_key', True) and loopback and bool(vcfg.get('enabled', False)):
        return True
    return False


def analyze_choices(hub: dict) -> list[dict]:
    """仅列出已启用连接上的视觉模型，不探测网络、不返回连接信息。"""
    if not hub.get('enabled'):
        return []
    choices = []
    for spec in PROVIDER_CATALOG:
        vid = spec['id']
        if not vendor_credentials_ready(hub, vid):
            continue
        cfg = hub['vendors'][vid]
        if cfg.get('vision') == 'no':
            continue
        # 包括教师已保存的自定义模型和各阶段的模型 ID。相同 ID 跨厂商不可合并。
        models = [cfg.get('model')]
        for stage in hub['stages'].values():
            vendor = stage['vendor'] if stage['vendor'] != 'inherit' else hub['active_vendor']
            if vendor == vid and stage.get('vision') != 'no':
                models.append(stage.get('model'))
        catalog = {m['id']: m for m in spec.get('models', [])}
        models.extend(catalog)
        for mid in dict.fromkeys(models):
            if not mid or not model_supports_vision(vid, mid) or model_lifecycle_notice(mid):
                continue
            if mid in catalog and catalog[mid].get('status', 'active') != 'active':
                continue
            choices.append({'vendor': vid, 'model': mid, 'label': f"{spec['short_name']} · {mid}"})
    return choices


def vendor_is_ready(hub: dict, vendor_id: str) -> bool:
    vcfg = (hub.get('vendors') or {}).get(vendor_id)
    if not isinstance(vcfg, dict) or not str(vcfg.get('model') or '').strip():
        return False
    return vendor_credentials_ready(hub, vendor_id)


def endpoint_is_ready(hub: dict, cfg: dict | None) -> bool:
    if not isinstance(cfg, dict):
        return False
    vid = str(cfg.get('vendor_id') or '')
    model = str(cfg.get('model') or '').strip()
    return bool(model) and vendor_credentials_ready(hub, vid)


def endpoint_supports_vision(cfg: dict | None) -> bool:
    if not isinstance(cfg, dict):
        return False
    return model_supports_vision(
        str(cfg.get('vendor_id') or ''),
        str(cfg.get('model') or ''),
        vision_override=cfg.get('_vision_override'),
    )


def _tier_models_for_vendor(vendor_id: str, chosen_model: str) -> tuple[str, str, str]:
    """Return (fast_primary, balanced_review, strong_analyze_or_judge) for smart_tier on one vendor."""
    primary = chosen_model
    if vendor_id == 'dashscope' and primary in ('qwen3.8-flash', 'qwen3.7-flash'):
        return primary, 'qwen3.7-plus', 'qwen3.8-max'
    if vendor_id == 'volcengine' and primary == 'doubao-seed-2-0-mini-260428':
        return primary, 'doubao-seed-2-0-lite-260428', 'doubao-seed-2-0-lite-260428'
    if vendor_id == 'gemini' and 'flash' in primary:
        return primary, 'gemini-3.5-flash', 'gemini-3.8-flash'
    if vendor_id == 'openrouter' and 'gemini' in primary and 'flash' in primary:
        return primary, 'anthropic/claude-sonnet-5.5', 'google/gemini-3.8-flash'
    if vendor_id == 'siliconflow' and '7B' in primary:
        return primary, 'Qwen/Qwen2.5-VL-72B-Instruct', 'Qwen/Qwen2.5-VL-72B-Instruct'
    if vendor_id == 'zhipu' and 'flash' in primary:
        return primary, 'glm-4v-plus-0111', 'glm-4v-plus-0111'
    if vendor_id == 'openai' and primary in ('gpt-6-luna', 'gpt-5-mini'):
        return primary, 'gpt-6.1-terra', 'gpt-6.1-terra'
    if vendor_id == 'anthropic' and 'haiku' in primary:
        return primary, 'claude-sonnet-5-5', 'claude-sonnet-5-5'
    return primary, primary, primary


def _make_endpoint_profile(
    base: dict,
    hub: dict,
    vendor_id: str,
    model_id: str,
    *,
    thinking: str = 'off',
    timeout_cap: int | None = None,
    stage_vision: str = 'auto',
) -> dict:
    spec = CATALOG_BY_ID[vendor_id]
    vcfg = hub['vendors'][vendor_id]
    url = str(vcfg.get('url') or spec['default_url']).strip()
    protocol = str(vcfg.get('protocol') or spec['protocol'])
    vendor_enabled = vcfg.get('enabled') is not False
    allow_empty_key = (not spec.get('requires_key', True)) and is_loopback_url(url) and bool(vcfg.get('enabled', False))
    timeout = int(base.get('timeout_seconds') or 600)
    if timeout_cap is not None:
        timeout = min(timeout_cap, timeout)
    eff_vision = stage_vision if stage_vision in ('yes', 'no') else _normalize_vision_pref(vcfg.get('vision'))
    return {
        **base,
        'vendor_id': vendor_id,
        'vendor_enabled': vendor_enabled,
        'provider': spec['name'],
        'protocol': protocol,
        'url': url,
        'model': model_id,
        'key': str(vcfg.get('key') or '').strip(),
        'allow_empty_key': allow_empty_key,
        'thinking_mode': thinking,
        '_vision_override': eff_vision,
        'stream': False,
        'timeout_seconds': timeout,
    }


def resolve_hub_stages(hub: dict, base: dict) -> dict:
    """Resolve the 4 concrete stage configs (analyze, primary, review, judge) + metadata from hub preset/stages."""
    active_vid = hub.get('active_vendor') or 'dashscope'
    if active_vid not in CATALOG_BY_ID:
        active_vid = 'dashscope'
    active_vcfg = hub['vendors'][active_vid]
    active_model = str(active_vcfg.get('model') or '').strip()
    # 视觉型号是否可用取决于本机安装和账号权限。保留用户选择，缺项或纯文本由各阶段校验提示。
    fast_m, rev_m, strong_m = _tier_models_for_vendor(active_vid, active_model)
    preset = hub.get('preset') or 'smart_tier'
    # 方舟的模型和 ep 接入点可能分别授权。默认拆题沿用供应商所选 ID，
    # 不能因名称含 mini 就换成 Lite。保留复核、终审分层及显式拆题选择。
    analyze_m = active_model if active_vid == 'volcengine' else strong_m
    disable_review = False
    effective_secondary = ''
    cross_family_missing = False

    if preset == 'single_direct':
        disable_review = True
        analyze_p = _make_endpoint_profile(base, hub, active_vid, active_model, thinking='low', timeout_cap=120)
        primary_p = _make_endpoint_profile(base, hub, active_vid, active_model, thinking='off', timeout_cap=75)
        review_p = None
        judge_p = _make_endpoint_profile(base, hub, active_vid, active_model, thinking='low', timeout_cap=120)
    elif preset == 'cross_family':
        fam_primary = infer_model_family(active_vid, fast_m)
        sec_vid = hub.get('secondary_vendor') or ''
        if sec_vid and sec_vid != active_vid and sec_vid in CATALOG_BY_ID and vendor_is_ready(hub, sec_vid):
            # Explicit user-selected secondary vendor (must still be enabled & ready)
            effective_secondary = sec_vid
        elif not sec_vid:
            # 只有老师选择自动时，才从已启用且不同模型家族的视觉厂商中选择。
            effective_secondary = next(
                (
                    v['id']
                    for v in PROVIDER_CATALOG
                    if v['id'] != active_vid
                    and vendor_is_ready(hub, v['id'])
                    and model_supports_vision(
                        v['id'],
                        hub['vendors'][v['id']].get('model', ''),
                        vision_override=hub['vendors'][v['id']].get('vision'),
                    )
                    and infer_model_family(v['id'], hub['vendors'][v['id']].get('model', '')) != fam_primary
                ),
                '',
            )
        analyze_p = _make_endpoint_profile(base, hub, active_vid, analyze_m, thinking='low', timeout_cap=120)
        primary_p = _make_endpoint_profile(base, hub, active_vid, fast_m, thinking='off', timeout_cap=60)
        if effective_secondary:
            sec_m = str(hub['vendors'][effective_secondary].get('model') or '').strip()
            review_p = _make_endpoint_profile(base, hub, effective_secondary, sec_m, thinking='off', timeout_cap=90)
            judge_p = _make_endpoint_profile(base, hub, effective_secondary, sec_m, thinking='low', timeout_cap=120)
        else:
            cross_family_missing = True
            review_p = None
            judge_p = _make_endpoint_profile(base, hub, active_vid, strong_m, thinking='low', timeout_cap=120)
    elif preset == 'custom_stages':
        stages_cfg = hub.get('stages') or {}

        def pick_stage(sid: str, fallback_vid: str, fallback_model: str, default_thinking: str, cap: int):
            nonlocal disable_review
            scfg = stages_cfg.get(sid) or {}
            svid = scfg.get('vendor') or 'inherit'
            if sid == 'review' and svid == 'disabled':
                disable_review = True
                return None
            vid = fallback_vid if svid in ('inherit', '') or svid not in CATALOG_BY_ID else svid
            m = str(scfg.get('model') or '').strip()
            if not m:
                m = fallback_model if vid == fallback_vid else str(hub['vendors'][vid].get('model') or '').strip()
            th = scfg.get('thinking') if scfg.get('thinking') in ('off', 'low', 'auto') else default_thinking
            svis = _normalize_vision_pref(scfg.get('vision'))
            return _make_endpoint_profile(base, hub, vid, m, thinking=th, timeout_cap=cap, stage_vision=svis)

        analyze_p = pick_stage('analyze', active_vid, analyze_m, 'low', 120)
        primary_p = pick_stage('primary', active_vid, fast_m, 'off', 65)
        review_p = pick_stage('review', active_vid, rev_m, 'off', 90)
        judge_p = pick_stage('judge', active_vid, strong_m, 'low', 120)
    else:  # smart_tier
        analyze_p = _make_endpoint_profile(base, hub, active_vid, analyze_m, thinking='low', timeout_cap=120)
        primary_p = _make_endpoint_profile(base, hub, active_vid, fast_m, thinking='off', timeout_cap=60)
        review_p = _make_endpoint_profile(base, hub, active_vid, rev_m, thinking='off', timeout_cap=90)
        judge_p = _make_endpoint_profile(base, hub, active_vid, strong_m, thinking='low', timeout_cap=120)

    # 第 1 步的单独选择不改变预设、各阶段设置或供应商默认模型。
    default_analyze = analyze_p
    override = hub.get('analyze_override')
    if override:
        analyze_p = _make_endpoint_profile(
            base, hub, override['vendor'], override['model'],
            thinking=default_analyze['thinking_mode'], timeout_cap=120,
        )
    return {
        'default_analyze': default_analyze,
        'analyze': analyze_p,
        'primary': primary_p,
        'review': review_p,
        'judge': judge_p,
        'disable_review': disable_review,
        'effective_secondary': effective_secondary,
        'cross_family_missing': cross_family_missing,
        'inherited_defaults': {
            'analyze': analyze_m,
            'primary': fast_m,
            'review': rev_m,
            'judge': strong_m,
        },
    }


def _is_dashscope_official_default_smart_tier(hub: dict) -> bool:
    from core.grading_modes import FLASH_URL

    active_vid = hub.get('active_vendor') or 'dashscope'
    active_vcfg = (hub.get('vendors') or {}).get('dashscope', {})
    return (
        hub.get('preset') == 'smart_tier'
        and active_vid == 'dashscope'
        and str(active_vcfg.get('url') or '').strip().rstrip('/') == FLASH_URL.rstrip('/')
        and str(active_vcfg.get('model') or '').strip() == 'qwen3.8-flash'
        and active_vcfg.get('vision') != 'no' and active_vcfg.get('enabled') is not False
    )


def build_hub_grade_connections(hub: dict, base: dict, mode: str):
    """Build (grader, reviewer, scope) for workflow_ops.start_grade_task from resolved 4-stage hub config."""
    from core.dual_review import validate_connection
    from core.grading_modes import connections as qwen_official_connections
    from core.spending import init_request_runtime

    # Keep exact Qwen adaptive pipeline ONLY when using official DashScope URL + default qwen3.8-flash smart_tier.
    if _is_dashscope_official_default_smart_tier(hub):
        ds_key = str((hub.get('vendors') or {}).get('dashscope', {}).get('key') or '')
        return qwen_official_connections(base, ds_key, '', '', mode, official=True)

    resolved = resolve_hub_stages(hub, base)
    if resolved.get('cross_family_missing'):
        raise ValueError('跨厂商异构双盲模式需要配置并启用第 2 家不同模型家族的视觉厂商。请在模型中心补充第二家厂商密钥或切换路由策略。')

    primary = copy.deepcopy(resolved['primary'])
    reviewer = copy.deepcopy(resolved['review']) if resolved['review'] else None
    judge = copy.deepcopy(resolved['judge']) if resolved['judge'] else None
    disable_review = bool(resolved.get('disable_review'))

    if not endpoint_supports_vision(primary):
        raise ValueError(f'初读槽位所选模型（{primary["model"]}）不支持图片识别，请选择带「视觉」标签的模型。')
    validate_connection(primary, '高速识图初读模型')

    if reviewer is not None:
        if not endpoint_supports_vision(reviewer):
            raise ValueError(f'交叉复核槽位所选模型（{reviewer["model"]}）不支持图片识别，请选择视觉模型（纯文本模型请放在第 ④ 槽位）。')
        validate_connection(reviewer, '交叉复核模型')

    if judge is not None:
        validate_connection(judge, '语义判分与终审模型')

    primary['_grading_mode'] = mode
    primary['_parallel_grade_groups'] = True
    primary['_meter'] = {'calls': 0, 'tokens': 0}
    if disable_review:
        primary['_disable_auto_review'] = True
        primary['rewrite_second_look'] = False

    # Stage 4 (judge): pure-text GRADE_PROMPT uses judge whenever judge endpoint/model differs from primary.
    if judge is not None:
        same_endpoint_model = (
            judge['url'].rstrip('/') == primary['url'].rstrip('/')
            and judge['model'] == primary['model']
        )
        if not same_endpoint_model or judge.get('thinking_mode') != primary.get('thinking_mode'):
            primary['_text_grader'] = copy.deepcopy(judge)

    if disable_review:
        reviewer = None
        scope = 'issues'
    elif mode == 'precise':
        from core.dual_review import endpoint_identity

        if reviewer is None:
            reviewer = copy.deepcopy(primary)
        prim_canon = canonical_model_key(primary.get('model'))
        rev_canon = canonical_model_key(reviewer.get('model'))
        judge_canon = canonical_model_key(judge.get('model')) if judge else ''
        if (
            judge is not None
            and endpoint_supports_vision(judge)
            and endpoint_identity(judge) != endpoint_identity(primary)
            and endpoint_identity(judge) != endpoint_identity(reviewer)
            and judge_canon
            and judge_canon not in {prim_canon, rev_canon}
        ):
            primary['_tie_breaker'] = copy.deepcopy(judge)
        scope = 'all' if (reviewer['url'] != primary['url'] or reviewer['model'] != primary['model']) else 'risk'
    else:
        scope = 'issues'

    profiles = [p for p in (primary, reviewer, primary.get('_tie_breaker'), primary.get('_text_grader')) if p]
    key_pairs = {(p.get('url', '').rstrip('/'), k) for p in profiles for k in parse_keys(p.get('key', ''))}
    key_count = max(1, len(key_pairs))
    primary['_pool_key_count'] = key_count
    primary['grading_max_workers'] = concurrency(key_count, parse_parallel_limit(base.get('parallel_limit', 0)))
    return init_request_runtime(primary), reviewer, scope


def build_hub_answer_config(hub: dict, base: dict) -> dict:
    """Build Step 1/2 blank-exam analysis config from Stage 1 (analyze)."""
    from core.dual_review import validate_connection

    resolved = resolve_hub_stages(hub, base)
    analyze = copy.deepcopy(resolved['analyze'])
    if hub.get('preset') == 'single_direct':
        analyze['_disable_aux_locator'] = True
    if hub.get('analyze_override'):
        analyze['_analyze_source'] = 'override'
    elif hub.get('preset') == 'custom_stages':
        analyze['_analyze_source'] = 'stage'
    from core.vision_layout import uses_dashscope_official
    if uses_dashscope_official(analyze.get('url')) and analyze.get('protocol') == 'openai':
        # Full-page answers may take longer than a grading call. Keep user limits.
        analyze.update(stream=True, timeout_seconds=int(base.get('timeout_seconds') or 600))
        if hub.get('preset') != 'custom_stages':
            analyze['thinking_mode'] = 'off'
    if not endpoint_supports_vision(analyze):
        raise ValueError(f'试卷拆题槽位所选模型（{analyze["model"]}）不支持图片识别，请选择视觉模型。')
    validate_connection(analyze, '试卷拆题与参考答案模型')
    return analyze


def summarize_hub_routes(hub: dict, base: dict | None = None) -> dict:
    """Single source of truth for route badges, modal preview, readiness, offline guarantee, and warnings."""
    from core.vision_layout import uses_dashscope_official

    dummy_base = base or {'timeout_seconds': 120, 'parallel_limit': 0}
    ready_vendors = [v['id'] for v in PROVIDER_CATALOG if vendor_is_ready(hub, v['id'])]
    resolved = resolve_hub_stages(hub, dummy_base)
    a = resolved['analyze']
    p = resolved['primary']
    r = resolved['review']
    j = resolved['judge']
    disable_review = bool(resolved.get('disable_review'))
    cross_family_missing = bool(resolved.get('cross_family_missing'))

    def tag(cfg):
        if not cfg:
            return ''
        short = CATALOG_BY_ID.get(cfg['vendor_id'], {}).get('short_name', cfg.get('provider', ''))
        return f"{short} · {cfg['model']}" if cfg.get('model') else short

    def same_target(left, right) -> bool:
        if not left or not right:
            return False
        return left['url'].rstrip('/') == right['url'].rstrip('/') and left['model'] == right['model']

    if _is_dashscope_official_default_smart_tier(hub):
        fast_label = '百炼 Qwen · qwen3.8-flash → qwen3.7-plus'
        precise_label = '百炼 Qwen · qwen3.8-flash → qwen3.7-plus → qwen3.8-max'
    else:
        # Fast chain reflects EVERY distinct model that actually receives data in fast mode (including vision or text judge!)
        fast_chain = [tag(p)]
        if not disable_review and r and not same_target(r, p):
            fast_chain.append(tag(r))
        if j and not same_target(j, p) and not (not disable_review and r and same_target(j, r)):
            fast_chain.append(f'判分 {tag(j)}')

        # Precise chain reflects EVERY distinct model that actually receives data in precise mode
        precise_chain = [tag(p)]
        if not disable_review:
            eff_r = r or p
            if not same_target(eff_r, p):
                precise_chain.append(tag(eff_r))
            p_canon = canonical_model_key(p.get('model'))
            r_canon = canonical_model_key(eff_r.get('model'))
            j_canon = canonical_model_key(j.get('model')) if j else ''
            has_distinct_breaker = bool(
                j
                and endpoint_supports_vision(j)
                and not same_target(j, p)
                and not same_target(j, eff_r)
                and j_canon
                and j_canon not in {p_canon, r_canon}
            )
            breaker = j if has_distinct_breaker else None
            if breaker:
                precise_chain.append(tag(breaker))
            if j and not same_target(j, p) and not same_target(j, eff_r) and not (breaker and same_target(j, breaker)):
                precise_chain.append(f'判分 {tag(j)}')
        else:
            if j and not same_target(j, p):
                precise_chain.append(f'判分 {tag(j)}')

        fast_label = ' → '.join(filter(None, fast_chain))
        precise_label = ' → '.join(filter(None, precise_chain))

    fam_p = infer_model_family(p['vendor_id'], p['model'])
    fam_r = infer_model_family(r['vendor_id'], r['model']) if (r and not disable_review) else fam_p
    heterogeneous = bool(r and not disable_review and fam_p != fam_r)

    active_endpoints = [cfg for cfg in (a, p, None if disable_review else r, j) if cfg]
    # Include auxiliary DashScope qwen4-max locator check so local_only is strictly true for ALL HTTP calls (P0-1).
    uses_public_locator = bool(a and uses_dashscope_official(a.get('url')))
    local_only = (
        bool(active_endpoints)
        and not uses_public_locator
        and all(is_loopback_url(cfg['url']) for cfg in active_endpoints)
    )

    configured = (
        not cross_family_missing
        and endpoint_is_ready(hub, a)
        and endpoint_supports_vision(a)
        and endpoint_is_ready(hub, p)
        and endpoint_supports_vision(p)
        and (disable_review or r is None or (endpoint_is_ready(hub, r) and endpoint_supports_vision(r)))
        and (j is None or endpoint_is_ready(hub, j))
    )

    warnings: list[str] = []
    if cross_family_missing:
        warnings.append('跨厂商异构双盲需至少配置并启用第 2 家不同模型家族的视觉厂商。')
    elif hub.get('preset') == 'cross_family' and r and fam_p == fam_r:
        warnings.append(f'当前初读与复核同属 {fam_p} 模型家族，建议搭配不同家族模型以获得异构校验效果。')
    for stage_title, ep, needs_vision in (
        ('拆题', a, True), ('初读', p, True), ('交叉复核', None if disable_review else r, True), ('语义判分', j, False),
    ):
        if not ep:
            continue
        if hub.get('preset') == 'custom_stages' and not endpoint_is_ready(hub, ep):
            vendor = CATALOG_BY_ID[ep['vendor_id']]['short_name']
            warnings.append(f'{stage_title}正在使用「{vendor}」，请补全该厂商的连接配置，或在四槽位中改选已就绪的厂商。')
        if needs_vision and ep.get('model') and not endpoint_supports_vision(ep):
            warnings.append(f'{stage_title}槽位所选模型（{ep["model"]}）为纯文本模型，不支持识图，请换用视觉模型。')

    seen_deprecated = set()
    for ep in active_endpoints:
        mid = str(ep.get('model') or '').strip()
        if mid and mid.lower() not in seen_deprecated:
            notice = model_lifecycle_notice(mid)
            if notice:
                seen_deprecated.add(mid.lower())
                warnings.append(notice['note'])

    def stage_snapshot(ep):
        if not ep:
            return None
        return {
            'vendor_id': ep['vendor_id'],
            'short_name': CATALOG_BY_ID.get(ep['vendor_id'], {}).get('short_name', ep['vendor_id']),
            'model': ep['model'],
            'vision': endpoint_supports_vision(ep),
            'ready': endpoint_is_ready(hub, ep),
            'family': infer_model_family(ep['vendor_id'], ep['model']),
        }

    return {
        'configured': configured,
        'ready_vendors': ready_vendors,
        'effective_secondary': resolved.get('effective_secondary') or '',
        'active_vendor': hub.get('active_vendor', 'dashscope'),
        'active_vendor_name': CATALOG_BY_ID.get(hub.get('active_vendor', 'dashscope'), {}).get('short_name', ''),
        'preset': hub.get('preset', 'smart_tier'),
        'analyze_label': tag(a),
        'analyze_default_label': tag(resolved['default_analyze']),
        'fast_label': fast_label,
        'precise_label': precise_label,
        'heterogeneous': heterogeneous,
        'local_only': local_only,
        'disable_review': disable_review,
        'inherited_defaults': resolved['inherited_defaults'],
        'resolved_stages': {
            'analyze': stage_snapshot(a),
            'primary': stage_snapshot(p),
            'review': None if disable_review else stage_snapshot(r),
            'judge': stage_snapshot(j),
        },
        'vendor_vision': {
            v['id']: model_supports_vision(
                v['id'],
                str((hub.get('vendors') or {}).get(v['id'], {}).get('model') or ''),
                vision_override=(hub.get('vendors') or {}).get(v['id'], {}).get('vision'),
            )
            for v in PROVIDER_CATALOG
        },
        'warnings': warnings,
    }


# ───────────────────────── Native Gemini & Anthropic Transports ─────────────────────────


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def model_api_base(url: str, protocol: str) -> str:
    """Default bare origins to the protocol API, preserving explicit paths and tenant prefixes."""
    base = url.strip().rstrip('/')
    parts = safe_urlsplit(base)
    if not parts or not parts.hostname:
        raise ValueError('请填写完整的模型接口地址。')
    if not parts.path:
        return base + ('/v1beta' if protocol == 'gemini' else '/v1')
    suffix = '/messages' if protocol == 'anthropic' else '/chat/completions'
    path = parts.path.removesuffix('/models').removesuffix(suffix)
    if protocol == 'gemini':
        path = path.removesuffix('/openai')
    return parts._replace(path=path).geturl()


def _not_found_hint(config, body):
    """只展示内置公开标识，不回显私有路径、接入点、密钥或响应原文。"""
    protocol = config.get('protocol', 'openai')
    api = {'openai': 'OpenAI 兼容', 'anthropic': 'Anthropic', 'gemini': 'Gemini'}.get(protocol, '自定义')
    model = config.get('model') or ''
    public = next((m['id'] for v in PROVIDER_CATALOG for m in v.get('models', ()) if m['id'] == model), None)
    label = public or ('ep-… 接入点' if model.startswith('ep-') else '自定义模型（ID 已隐藏）')
    url = safe_urlsplit(config.get('url'))
    ark = CATALOG_BY_ID['volcengine']['default_url']
    if url and url.hostname == urlsplit(ark).hostname and url.port in (None, 443):
        route = f'火山方舟 · {api} · {label}'
        if protocol != 'openai' or urlsplit(model_api_base(config['url'], protocol)).path != urlsplit(ark).path:
            return f'{route}。请核对地址和协议。方舟内置配置使用 OpenAI 兼容协议，Base URL 为 {ark}。'
        try:
            obj = json.loads(body)
        except (ValueError, RecursionError):
            obj = None
        error = obj.get('error') if isinstance(obj, dict) else None
        if isinstance(error, dict) and error.get('code') == 'InvalidEndpointOrModel.NotFound':
            return f'{route}。方舟提示找不到模型或接入点，或当前账号无权访问。请核对模型 ID、接入点所在地域及访问权限。'
        return f'{route}。请在方舟控制台核对模型 ID 或接入点、地域与权限，并检查接口地址。'
    return f'{api} · {label}。请核对接口地址、协议、模型 ID 和访问权限。'


def model_http_error(status: int, body: str = '', *, config=None) -> str:
    """Explain common gateway failures without echoing potentially sensitive server responses."""
    if status == 403 and 'error code: 1010' in body.lower():
        return 'HTTP 403（Cloudflare 1010），站点拒绝了当前客户端。请核对中转站的 API 地址或联系站点管理员。'
    if status == 404 and config:
        return 'HTTP 404 · ' + _not_found_hint(config, body)
    hint = {
        401: '接口未通过身份验证，请核对 API Key。',
        403: '网关拒绝访问，请检查接口地址、密钥权限或站点访问限制。',
        404: '未找到请求的资源，请核对接口地址、协议、模型 ID 和访问权限。',
        405: '请求方式不受支持，请核对 Base URL 和接口协议。',
        429: '已触发限流或配额不足，请稍后重试。',
    }.get(status, '请检查模型参数、权限、地址或余额。')
    return f'HTTP {status}，{hint}'


def opencode_session_id(config: dict) -> str:
    """Return the stable session identity shared by requests in one task config."""
    if not _is_opencode_go_inference_endpoint(config.get('url', '')):
        return ''
    session_id = str(config.get('_opencode_session') or '').strip()
    if not session_id:
        session_id = 'ses_' + uuid.uuid4().hex
        config['_opencode_session'] = session_id
    return session_id


def _is_opencode_go_inference_endpoint(endpoint: str) -> bool:
    parts = safe_urlsplit(endpoint)
    if not parts or (parts.hostname or '').lower() != 'opencode.ai':
        return False
    path = parts.path.rstrip('/')
    return bool(
        re.match(r'^/inference/go/openai/', path)
        and not path.endswith('/models')
    )


def model_api_request(
    endpoint: str,
    headers: dict,
    *,
    data: bytes | None = None,
    stream: bool = False,
    session_id: str = '',
):
    """Identify the same application for discovery, probes and grading, including packaged builds."""
    request_headers = {
        'User-Agent': f'GradeDesk/{APP_VERSION}',
        'Accept': 'application/json, text/event-stream' if stream else 'application/json',
        **headers,
    }
    if _is_opencode_go_inference_endpoint(endpoint) and session_id:
        request_headers['x-opencode-session'] = session_id
    return urllib.request.Request(endpoint, data=data, headers=request_headers)


def call_gemini_network(config: dict, prompt: str, pages: list[dict], system_prompt: str):
    base = model_api_base(config['url'], 'gemini')
    model_id = config['model'].strip().removeprefix('models/')
    endpoint = f'{base}/models/{model_id}:generateContent'
    key = (parse_keys(config.get('key')) or ('',))[0]
    if not key and not config.get('allow_empty_key'):
        raise ValueError('请先填写 Gemini API Key')

    if config.get('_plain_ocr'):
        if len(pages) != 1:
            raise ValueError('手写 OCR 每次只读一张小图。')
        p = pages[0]
        parts = [
            {'inlineData': {'mimeType': image_mime(p), 'data': image_base64(p)}},
            {'text': prompt},
        ]
    else:
        parts = [{'text': prompt}]
        for i, p in enumerate(pages):
            parts.append({'text': p.get('tag', f'图像{i + 1}：{p["name"]}')})
            parts.append({'inlineData': {'mimeType': image_mime(p), 'data': image_base64(p)}})

    gen_cfg: dict = {}
    if not config.get('_plain_ocr'):
        gen_cfg['responseMimeType'] = 'application/json'
    max_out = config.get('max_output_tokens', '自动')
    if max_out not in (None, '', '自动', 'auto'):
        gen_cfg['maxOutputTokens'] = int(max_out)
    if any(tag in model_id for tag in ('2.5', '3.', '3-', '4.', '4-')):
        thinking = config.get('thinking_mode', 'off')
        gen_cfg['thinkingConfig'] = {'thinkingBudget': 0 if thinking == 'off' else 1024}

    body: dict = {'contents': [{'role': 'user', 'parts': parts}]}
    if gen_cfg:
        body['generationConfig'] = gen_cfg
    if not config.get('_plain_ocr') and system_prompt:
        body['systemInstruction'] = {'parts': [{'text': system_prompt}]}

    raw = json.dumps(body).encode('utf-8')
    if len(raw) > 40 * 1024 * 1024:
        raise ValueError('请求图片过大，请减少页数')
    headers = {'Content-Type': 'application/json'}
    if key:
        headers['x-goog-api-key'] = key
    req = model_api_request(endpoint, headers, data=raw)
    return _execute_json_request(req, config, raw, parser=_parse_gemini_payload)


def _extract_gemini_usage(payload: dict) -> dict:
    meta = payload.get('usageMetadata') if isinstance(payload, dict) else None
    if not isinstance(meta, dict):
        return {}
    keys = ('promptTokenCount', 'candidatesTokenCount', 'thoughtsTokenCount', 'totalTokenCount')
    if not any(meta.get(k) is not None for k in keys):
        return {}
    in_tok = int(meta.get('promptTokenCount') or 0)
    out_tok = int(meta.get('candidatesTokenCount') or 0) + int(meta.get('thoughtsTokenCount') or 0)
    tot_raw = meta.get('totalTokenCount')
    tot_tok = int(tot_raw) if tot_raw not in (None, 0) else (in_tok + out_tok)
    return {
        'prompt_tokens': in_tok,
        'completion_tokens': out_tok,
        'total_tokens': tot_tok,
    }


def _parse_gemini_payload(payload: dict, record: dict):
    # Extract billed token usage BEFORE checking error/safety/empty-text so budgets always deduct (P1-5).
    if isinstance(payload, dict):
        usage = _extract_gemini_usage(payload)
        if usage:
            record['usage'] = usage
        if payload.get('responseId'):
            record['response_id'] = payload.get('responseId')
    if not isinstance(payload, dict) or payload.get('error'):
        err = (payload.get('error') or {}) if isinstance(payload, dict) else {}
        raise ValueError(err.get('message') or 'Gemini 接口返回错误对象')
    candidates = payload.get('candidates') or []
    if not candidates or not isinstance(candidates[0], dict):
        raise ValueError('Gemini 接口未返回 candidates（可能触发了安全过滤）')
    cand = candidates[0]
    raw_reason = str(cand.get('finishReason') or 'STOP').upper()
    record['finish_reason'] = (
        'stop' if raw_reason in ('STOP', '') else ('length' if raw_reason == 'MAX_TOKENS' else raw_reason.lower())
    )
    parts = ((cand.get('content') or {}).get('parts')) or []
    texts = [pt.get('text', '') for pt in parts if isinstance(pt, dict) and not pt.get('thought') and isinstance(pt.get('text'), str)]
    output = ''.join(texts)
    if not output and not texts:
        raise ValueError('Gemini 接口未返回文本内容')
    record['output'] = output


def _is_adaptive_thinking_claude(model_id: str) -> bool:
    """Claude 4.7 and Claude 5.x+ replaced manual budget_tokens with adaptive thinking + output_config.effort."""
    bare = (model_id or '').strip().lower().rsplit('/', 1)[-1]
    return bool(
        any(k in bare for k in ('4-7', '4.7', 'sonnet-5', 'opus-5', 'haiku-5', 'fable-5', 'mythos'))
        or re.search(r'claude-(?:[a-z]+-)?[56789](?:[-.]|$)', bare)
    )


def call_anthropic_network(config: dict, prompt: str, pages: list[dict], system_prompt: str):
    endpoint = model_api_base(config['url'], 'anthropic') + '/messages'
    key = (parse_keys(config.get('key')) or ('',))[0]
    if not key and not config.get('allow_empty_key'):
        raise ValueError('请先填写 Anthropic API Key')

    if config.get('_plain_ocr'):
        if len(pages) != 1:
            raise ValueError('手写 OCR 每次只读一张小图。')
        p = pages[0]
        content = [
            {'type': 'image', 'source': {'type': 'base64', 'media_type': image_mime(p), 'data': image_base64(p)}},
            {'type': 'text', 'text': prompt},
        ]
    else:
        content = [{'type': 'text', 'text': prompt}]
        for i, p in enumerate(pages):
            content.append({'type': 'text', 'text': p.get('tag', f'图像{i + 1}：{p["name"]}')})
            content.append({'type': 'image', 'source': {'type': 'base64', 'media_type': image_mime(p), 'data': image_base64(p)}})

    max_out = config.get('max_output_tokens', '自动')
    max_tokens = 8192 if max_out in (None, '', '自动', 'auto') else int(max_out)
    model_str = config['model'].strip()
    body: dict = {
        'model': model_str,
        'max_tokens': max_tokens,
        'messages': [{'role': 'user', 'content': content}],
    }
    if not config.get('_plain_ocr') and system_prompt:
        body['system'] = system_prompt
    thinking_mode = config.get('thinking_mode', 'off')
    if _is_adaptive_thinking_claude(model_str):
        if thinking_mode == 'low':
            body['thinking'] = {'type': 'adaptive'}
            body['output_config'] = {'effort': 'low'}
        elif thinking_mode == 'auto':
            body['thinking'] = {'type': 'adaptive'}
            body['output_config'] = {'effort': 'medium'}
        else:
            # Avoid sending legacy 'enabled'/'disabled' on Claude 4.7/5.x (rejected with HTTP 400); steer low effort instead.
            body['output_config'] = {'effort': 'low'}
    elif (
        thinking_mode in ('low', 'auto')
        and max_tokens >= 2048
        and any(k in model_str.lower() for k in ('3-7', '4-', 'sonnet-4', 'opus-4'))
    ):
        body['thinking'] = {'type': 'enabled', 'budget_tokens': 1024}

    raw = json.dumps(body).encode('utf-8')
    if len(raw) > 40 * 1024 * 1024:
        raise ValueError('请求图片过大，请减少页数')
    headers = {
        'Content-Type': 'application/json',
        'anthropic-version': '2023-06-01',
    }
    if key:
        headers['x-api-key'] = key
    req = model_api_request(endpoint, headers, data=raw)
    return _execute_json_request(req, config, raw, parser=_parse_anthropic_payload)


def _extract_anthropic_usage(payload: dict) -> dict:
    u = payload.get('usage') if isinstance(payload, dict) else None
    if not isinstance(u, dict):
        return {}
    keys = ('input_tokens', 'output_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
    if not any(u.get(k) is not None for k in keys):
        return {}
    in_tok = (
        int(u.get('input_tokens') or 0)
        + int(u.get('cache_creation_input_tokens') or 0)
        + int(u.get('cache_read_input_tokens') or 0)
    )
    out_tok = int(u.get('output_tokens') or 0)
    return {
        'prompt_tokens': in_tok,
        'completion_tokens': out_tok,
        'total_tokens': in_tok + out_tok,
    }


def _parse_anthropic_payload(payload: dict, record: dict):
    # Extract billed token usage BEFORE checking error/stop_reason/empty-text so budgets always deduct (P1-5).
    if isinstance(payload, dict):
        usage = _extract_anthropic_usage(payload)
        if usage:
            record['usage'] = usage
        if payload.get('id'):
            record['response_id'] = payload.get('id')
        if 'stop_reason' in payload:
            raw_stop = payload.get('stop_reason')
            record['finish_reason'] = (
                'stop' if raw_stop in (None, 'end_turn', 'stop_sequence')
                else ('length' if raw_stop == 'max_tokens' else str(raw_stop))
            )
    if not isinstance(payload, dict) or payload.get('type') == 'error' or payload.get('error'):
        err = (payload.get('error') or {}) if isinstance(payload, dict) else {}
        raise ValueError(err.get('message') or 'Claude 接口返回错误对象')
    blocks = payload.get('content') or []
    texts = [b.get('text', '') for b in blocks if isinstance(b, dict) and b.get('type') == 'text' and isinstance(b.get('text'), str)]
    if not texts:
        raise ValueError('Claude 接口未返回文本内容')
    record['output'] = ''.join(texts)


def _execute_json_request(req: urllib.request.Request, config: dict, raw: bytes, *, parser):
    import socket
    import ssl

    start = time.monotonic()
    parts = safe_urlsplit(req.full_url)
    record = {
        'model': config['model'],
        'provider': config.get('provider'),
        'usage': {},
        'output': '',
        'time': time.strftime('%Y-%m-%d %H:%M:%S'),
        'finish_reason': None,
        'stream': False,
        'image_count': config.get('_image_count', 0),
        'request_mb': round(len(raw) / 1024 / 1024, 3),
        'host': parts.hostname if parts else None,
    }
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=float(config.get('timeout_seconds', 600))) as response:
            record['http_status'] = response.status
            record['content_type'] = response.headers.get('Content-Type', '').split(';', 1)[0]
            record['request_id'] = (
                response.headers.get('x-request-id')
                or response.headers.get('request-id')
                or response.headers.get('x-goog-request-id')
            )
            parser(json.loads(response.read()), record)
    except urllib.error.HTTPError as e:
        record['http_status'] = e.code
        record['request_id'] = e.headers.get('x-request-id') or e.headers.get('request-id')
        err_text = ''
        try:
            with e:
                err_text = e.read().decode('utf-8', errors='replace')
            err_body = json.loads(err_text)
            if isinstance(err_body, dict):
                usage = _extract_gemini_usage(err_body) or _extract_anthropic_usage(err_body)
                if usage:
                    record['usage'] = usage
        except Exception:
            pass
        record['error'] = model_http_error(e.code, err_text, config=config)
    except (ValueError, UnicodeDecodeError) as e:
        detail = '响应不是有效JSON' if isinstance(e, (json.JSONDecodeError, UnicodeDecodeError)) else str(e)
        record['error'] = '服务已响应，但' + detail + '。这不是网络超时。已保留收到的内容，未自动重试。'
    except Exception as e:
        reason = getattr(e, 'reason', e)
        kind = (
            '等待超时' if isinstance(reason, (TimeoutError, socket.timeout))
            else ('证书/TLS连接失败' if isinstance(reason, ssl.SSLError)
                  else ('域名解析失败' if isinstance(reason, socket.gaierror) else '连接中断或接收失败'))
        )
        record['transport_failure'] = kind
        record['error'] = f'{kind}；服务：{record["host"]}；已等待{time.monotonic() - start:.0f}秒。'
    record['seconds'] = round(time.monotonic() - start, 2)
    record['usage_known'] = bool(record['usage'])
    return record['output'], record


# ───────────────────────── Model Discovery & Connection Self-Test ─────────────────────────


def discover_vendor_models(
    *,
    vendor_id: str,
    url: str,
    key: str,
    protocol: str = 'openai',
    current_model: str = '',
) -> dict:
    """Fetch available model IDs from the vendor's /models endpoint and check current_model availability."""
    from core.dual_review import validate_connection

    spec = CATALOG_BY_ID.get(vendor_id, {})
    clean_url = (url or spec.get('default_url') or '').strip().rstrip('/')
    first_key = (parse_keys(key) or ('',))[0]
    allow_empty = (not spec.get('requires_key', True)) and is_loopback_url(clean_url)
    validate_connection(
        {'url': clean_url, 'model': 'probe-placeholder', 'key': first_key, 'allow_empty_key': allow_empty},
        spec.get('short_name') or '模型接口',
    )

    endpoint = model_api_base(clean_url, protocol) + '/models'
    if protocol == 'gemini':
        headers = {'x-goog-api-key': first_key} if first_key else {}
    elif protocol == 'anthropic':
        headers = {'anthropic-version': '2023-06-01', **({'x-api-key': first_key} if first_key else {})}
    else:
        headers = {'Authorization': f'Bearer {first_key}'} if first_key else {}

    req = model_api_request(endpoint, headers)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=12.0) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        error_text = ''
        with exc:
            if exc.code == 403:
                try:
                    error_text = exc.read(4096).decode('utf-8', errors='replace')
                except OSError:
                    pass
        raise ValueError('拉取模型列表失败，' + model_http_error(exc.code, error_text)) from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError('模型列表接口未返回 JSON，请核对中转站的 API 地址和协议。') from None
    except Exception as exc:
        raise ValueError(f'无法连接模型列表接口（{type(exc).__name__}），请检查服务是否已启动或手动输入模型 ID。') from None

    ids: list[str] = []
    items = payload
    if isinstance(payload, dict):
        items = payload.get('data')
        if not items and 'models' in payload:
            items = payload['models']
    if not isinstance(items, list):
        raise ValueError('接口未返回可识别的模型列表，请核对协议和地址，或手动填写模型 ID。')
    for it in items:
        mid = (it.get('id') or it.get('name')) if isinstance(it, dict) else it
        if not isinstance(mid, str) or not mid.strip():
            continue
        mid = mid.strip()
        if protocol == 'gemini':
            methods = it.get('supportedGenerationMethods') if isinstance(it, dict) else None
            if methods and 'generateContent' not in methods:
                continue
            mid = mid.removeprefix('models/')
        ids.append(mid)
    deduped = list(dict.fromkeys(ids))
    cur = (current_model or '').strip()
    cur_available: bool | None = None
    warning: str | None = None
    if cur:
        notice = model_lifecycle_notice(cur)
        if deduped:
            lower_set = {m.lower() for m in deduped}
            cur_available = cur.lower() in lower_set
            if not cur_available:
                warning = notice['note'] if notice else f'当前填写的模型「{cur}」不在该接口返回的可用列表中，请核对是否已退役或名称有误。'
            elif notice:
                warning = notice['note']
        elif notice:
            warning = notice['note']
    return {
        'ok': True,
        'models': deduped,
        'count': len(deduped),
        'current_model_available': cur_available,
        'warning': warning,
    }


def probe_vendor_connection(
    *,
    vendor_id: str,
    url: str,
    key: str,
    model: str,
    protocol: str = 'openai',
    vision: bool | str | None = None,
) -> dict:
    """Verify connectivity, JSON generation, and (for vision models) 5-digit image OCR."""
    from core.dual_review import validate_connection
    from core.engine import call_model, parse_json, probe_key

    spec = CATALOG_BY_ID.get(vendor_id, {})
    clean_url = (url or spec.get('default_url') or '').strip()
    clean_model = (model or '').strip()
    first_key = (parse_keys(key) or ('',))[0]
    allow_empty = (not spec.get('requires_key', True)) and is_loopback_url(clean_url)
    cfg = {
        'vendor_id': vendor_id,
        'provider': spec.get('name') or vendor_id,
        'protocol': protocol,
        'url': clean_url,
        'model': clean_model,
        'key': first_key,
        'allow_empty_key': allow_empty,
        'stream': False,
        'thinking_mode': 'off',
        'timeout_seconds': 25,
        'max_calls': 5,
        'token_stop': 50_000,
    }
    cfg['_opencode_session'] = opencode_session_id(cfg)
    validate_connection(cfg, spec.get('short_name') or '所选模型')
    is_vision = model_supports_vision(vendor_id, clean_model, vision_override=vision)
    t0 = time.monotonic()
    if is_vision:
        status_msg = probe_key(cfg)
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        ok = status_msg == '连接和读图正常'
        if ok and vendor_id == 'volcengine':
            status_msg += '。仅验证当前模型，识题前请核对第 1 步的拆题模型'
        return {
            'ok': ok,
            'vision_tested': True,
            'latency_ms': elapsed_ms,
            'message': f'{status_msg}（耗时 {elapsed_ms} ms）',
        }

    # Pure-text JSON probe (e.g. DeepSeek V4 Pro / R1)
    try:
        raw, rec = call_model(cfg, '请计算 19 + 23，仅返回 JSON 对象：{"sum": 42}', [])
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        status = rec.get('http_status')
        if status is not None and not 200 <= status < 300:
            return {'ok': False, 'vision_tested': False, 'latency_ms': elapsed_ms, 'message': rec.get('error') or model_http_error(status)}
        if rec.get('transport_failure'):
            return {'ok': False, 'vision_tested': False, 'latency_ms': elapsed_ms, 'message': f"连接失败：{rec['transport_failure']}"}
        parsed = parse_json(raw, rec)
        ok = int(parsed.get('sum', 0)) == 42
        return {
            'ok': ok,
            'vision_tested': False,
            'latency_ms': elapsed_ms,
            'message': f'纯文本 JSON 判分连接正常（耗时 {elapsed_ms} ms）' if ok else '已连接，但返回 JSON 结果不符',
        }
    except Exception as exc:
        elapsed_ms = round((time.monotonic() - t0) * 1000)
        return {'ok': False, 'vision_tested': False, 'latency_ms': elapsed_ms, 'message': f'测试未通过：{exc}'}
