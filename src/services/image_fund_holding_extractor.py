# -*- coding: utf-8 -*-
"""
图片场外基金持仓提取 (Vision LLM)

从支付宝/天天基金等持仓截图中提取基金代码、金额、收益等字段（best-effort）。
仅用于“用户手动上传截图 -> 一键导入”的交互，不做轮询/自动刷新。
"""

from __future__ import annotations

import base64
import json
import logging
import random
import re
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from src.config import Config, get_config

logger = logging.getLogger(__name__)


class _LiteLLMPlaceholder:
    completion = None


litellm = sys.modules.get("litellm") or _LiteLLMPlaceholder()

ALLOWED_MIME = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})
MAX_SIZE_BYTES = 5 * 1024 * 1024  # 5MB
VISION_API_TIMEOUT = 60

_VALID_CONFIDENCE = frozenset({"high", "medium", "low"})

EXTRACT_PROMPT = """请分析这张基金持仓截图（例如支付宝/天天基金的持仓列表或资产详情页），提取所有可见的“场外基金持仓”条目。

输出要求：
1) 仅返回有效的 JSON 数组，不要 markdown、不要解释。
2) 每个元素为对象，字段如下（尽量填写，缺失则为 null 或省略）：
{
  "fund_code": "6位基金代码（必填）",
  "fund_name": "基金名称（若图中可见）",
  "current_amount": 数字,          // 当前市值/持有金额（元）
  "holding_profit_loss": 数字,     // 持有收益/浮盈浮亏（元，盈利为正，亏损为负）
  "holding_return_rate": 数字,     // 持有收益率（百分比，例如 12.74 表示 12.74%）
  "holding_shares": 数字,          // 持有份额（份）
  "latest_nav": 数字,              // 基金净值（若图中可见）
  "cost_nav": 数字,                // 持仓成本价/成本净值（若图中可见）
  "confidence": "high|medium|low"  // 识别置信度
}

注意：
- 数字字段请输出纯数字（不要带逗号、不要带单位“元/份/%”）。
- 若截图是“持仓列表页”，可能只有 current_amount 与 holding_profit_loss/holding_return_rate；若是“资产详情页”，通常还能看到 holding_shares、latest_nav、cost_nav。
- 只提取场外基金（6位代码），不要提取股票/ETF/指数代码。

如果未识别到任何基金条目，返回：[]"""


@dataclass
class FundHoldingExtractItem:
    fund_code: str
    fund_name: Optional[str]
    current_amount: Optional[float]
    holding_profit_loss: Optional[float]
    holding_return_rate: Optional[float]
    holding_shares: Optional[float]
    latest_nav: Optional[float]
    cost_nav: Optional[float]
    confidence: str


def _resolve_vision_model() -> str:
    cfg = get_config()
    model = (cfg.vision_model or cfg.openai_vision_model or cfg.litellm_model or "").strip()
    if not model:
        if cfg.gemini_api_keys:
            model = "gemini/gemini-2.0-flash"
        elif cfg.anthropic_api_keys:
            model = f"anthropic/{cfg.anthropic_model or 'claude-3-5-sonnet-20241022'}"
        elif cfg.openai_api_keys:
            model = f"openai/{cfg.openai_model or 'gpt-4o-mini'}"
        else:
            return ""
    if "gemini-3" in model:
        model = "gemini/gemini-2.0-flash"
    return model


def _get_api_keys_for_model(model: str, cfg: Config) -> List[str]:
    if model.startswith("gemini/") or model.startswith("vertex_ai/"):
        return [k for k in cfg.gemini_api_keys if k and len(k) >= 8]
    if model.startswith("anthropic/"):
        return [k for k in cfg.anthropic_api_keys if k and len(k) >= 8]
    return [k for k in cfg.openai_api_keys if k and len(k) >= 8]


def _call_litellm_vision(image_b64: str, mime_type: str, api_key: Optional[str] = None) -> str:
    global litellm
    cfg = get_config()
    model = _resolve_vision_model()
    if not model:
        raise ValueError("未配置 Vision API。请设置 LITELLM_MODEL 或相关 API Key。")
    keys = _get_api_keys_for_model(model, cfg)
    if not keys:
        raise ValueError(f"No API key found for vision model {model}")
    key = api_key if api_key and api_key in keys else random.choice(keys)

    data_url = f"data:{mime_type};base64,{image_b64}"
    call_kwargs: Dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": EXTRACT_PROMPT},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        "timeout": VISION_API_TIMEOUT,
        "temperature": 0.0,
    }

    # Provider auth compatibility
    if model.startswith("gemini/") or model.startswith("vertex_ai/"):
        call_kwargs["api_key"] = key
    elif model.startswith("anthropic/"):
        call_kwargs["api_key"] = key
    else:
        call_kwargs["api_key"] = key

    if getattr(litellm, "completion", None) is None:
        import litellm as litellm_module

        litellm = litellm_module

    resp = litellm.completion(**call_kwargs)
    try:
        content = resp["choices"][0]["message"]["content"]
        if isinstance(content, str) and content.strip():
            return content
    except Exception:
        pass
    raise ValueError("LiteLLM vision returned empty response")


def _clean_json_text(text: str) -> str:
    cleaned = (text or "").strip()
    for start in ("```json", "```"):
        if cleaned.startswith(start):
            cleaned = cleaned[len(start) :].strip()
            break
    end_idx = cleaned.rfind("```")
    if end_idx >= 0:
        cleaned = cleaned[:end_idx].strip()
    return cleaned


def _num(v: Any) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        s = s.replace(",", "")
        s = s.replace("元", "").replace("份", "").replace("%", "")
        s = s.replace("＋", "+").replace("－", "-")
        # keep only the first number token
        m = re.search(r"[-+]?\d+(\.\d+)?", s)
        if not m:
            return None
        try:
            return float(m.group(0))
        except Exception:
            return None
    return None


def _normalize_fund_code(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if len(s) == 6 and s.isdigit():
        return s
    # some apps show code with spaces
    m = re.search(r"\b(\d{6})\b", s)
    return m.group(1) if m else None


def _parse_items(text: str) -> List[FundHoldingExtractItem]:
    cleaned = _clean_json_text(text)
    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except Exception:
        try:
            from json_repair import repair_json

            parsed = repair_json(cleaned, return_objects=True)
        except Exception:
            parsed = None

    if not isinstance(parsed, list):
        return []

    out: List[FundHoldingExtractItem] = []
    seen: set[str] = set()
    for item in parsed:
        if not isinstance(item, dict):
            continue
        code = _normalize_fund_code(item.get("fund_code"))
        if not code or code in seen:
            continue
        seen.add(code)
        conf = item.get("confidence")
        conf_s = conf.lower().strip() if isinstance(conf, str) else "medium"
        if conf_s not in _VALID_CONFIDENCE:
            conf_s = "medium"
        out.append(
            FundHoldingExtractItem(
                fund_code=code,
                fund_name=item.get("fund_name").strip() if isinstance(item.get("fund_name"), str) and item.get("fund_name").strip() else None,
                current_amount=_num(item.get("current_amount")),
                holding_profit_loss=_num(item.get("holding_profit_loss")),
                holding_return_rate=_num(item.get("holding_return_rate")),
                holding_shares=_num(item.get("holding_shares")),
                latest_nav=_num(item.get("latest_nav")),
                cost_nav=_num(item.get("cost_nav")),
                confidence=conf_s,
            )
        )
    return out


def extract_otc_fund_holdings_from_image(
    image_bytes: bytes, mime_type: str
) -> Tuple[List[FundHoldingExtractItem], str]:
    if mime_type not in ALLOWED_MIME:
        raise ValueError(f"不支持的图片类型: {mime_type}。允许: {list(ALLOWED_MIME)}")
    if len(image_bytes) > MAX_SIZE_BYTES:
        raise ValueError(f"图片超过 {MAX_SIZE_BYTES // (1024 * 1024)}MB 限制")

    image_b64 = base64.b64encode(image_bytes).decode("utf-8")
    cfg = get_config()
    model = _resolve_vision_model()
    keys = _get_api_keys_for_model(model, cfg) if model else []
    if not model or not keys:
        raise ValueError("未配置 Vision 能力，无法从图片提取基金持仓。")

    last_err: Optional[str] = None
    for _ in range(min(2, len(keys))):
        k = random.choice(keys)
        try:
            raw = _call_litellm_vision(image_b64, mime_type, api_key=k)
            items = _parse_items(raw)
            return items, raw
        except Exception as e:
            last_err = str(e)
            continue
    raise ValueError(last_err or "图片提取失败")

