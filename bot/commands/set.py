# -*- coding: utf-8 -*-
"""
===================================
设置命令（管理员）
===================================

在飞书中进行常用配置调整，减少对 Web 的依赖。

注意：当前实现为轻量级 MVP，仅支持写入 .env 中的少量字段。
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from bot.commands.base import BotCommand
from bot.models import BotMessage, BotResponse


class SetCommand(BotCommand):
    @property
    def name(self) -> str:
        return "set"

    @property
    def aliases(self) -> List[str]:
        return ["设置", "config"]

    @property
    def description(self) -> str:
        return "设置常用参数（管理员）"

    @property
    def usage(self) -> str:
        return "/set <key> <value>"

    @property
    def admin_only(self) -> bool:
        return True

    def validate_args(self, args: List[str]) -> Optional[str]:
        if len(args) < 2:
            return "请提供 key 和 value"
        return None

    @staticmethod
    def _normalize_key(key: str) -> str:
        k = (key or "").strip().upper()
        aliases = {
            "STOCKS": "STOCK_LIST",
            "STOCK_LIST": "STOCK_LIST",
            "WEBUI_AUTO_BUILD": "WEBUI_AUTO_BUILD",
            "ENABLE_CHIP_DISTRIBUTION": "ENABLE_CHIP_DISTRIBUTION",
            "ENABLE_FUNDAMENTAL_PIPELINE": "ENABLE_FUNDAMENTAL_PIPELINE",
            "TAVILY_API_KEYS": "TAVILY_API_KEYS",
            "BOCHA_API_KEYS": "BOCHA_API_KEYS",
        }
        return aliases.get(k, k)

    @staticmethod
    def _parse_bool(value: str) -> Optional[str]:
        v = (value or "").strip().lower()
        if v in {"1", "true", "yes", "on"}:
            return "true"
        if v in {"0", "false", "no", "off"}:
            return "false"
        return None

    @staticmethod
    def _update_env_line(lines: List[str], key: str, value: str) -> Tuple[List[str], bool]:
        prefix = f"{key}="
        replaced = False
        out = []
        for line in lines:
            if line.startswith(prefix):
                out.append(f"{prefix}{value}\n")
                replaced = True
            else:
                out.append(line)
        if not replaced:
            # Append to end with newline
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            out.append(f"{prefix}{value}\n")
        return out, True

    def execute(self, message: BotMessage, args: List[str]) -> BotResponse:
        key = self._normalize_key(args[0])
        raw_value = " ".join(args[1:]).strip()

        allow_keys = {
            "STOCK_LIST",
            "WEBUI_AUTO_BUILD",
            "ENABLE_CHIP_DISTRIBUTION",
            "ENABLE_FUNDAMENTAL_PIPELINE",
            "TAVILY_API_KEYS",
            "BOCHA_API_KEYS",
        }
        if key not in allow_keys:
            return BotResponse.error_response(
                f"不支持设置该 key: {key}\n支持: {', '.join(sorted(allow_keys))}"
            )

        if key in {"WEBUI_AUTO_BUILD", "ENABLE_CHIP_DISTRIBUTION", "ENABLE_FUNDAMENTAL_PIPELINE"}:
            b = self._parse_bool(raw_value)
            if b is None:
                return BotResponse.error_response("布尔值仅支持 true/false/1/0/yes/no/on/off")
            value = b
        else:
            value = raw_value

        # Write to .env (MVP). Note: take effect requires restart/reload.
        try:
            env_path = ".env"
            with open(env_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            new_lines, _ = self._update_env_line(lines, key, value)
            with open(env_path, "w", encoding="utf-8") as f:
                f.writelines(new_lines)
        except Exception as e:
            return BotResponse.error_response(f"写入 .env 失败: {e}")

        return BotResponse.markdown_response(
            f"✅ 已更新 `{key}` = `{value}`\n\n"
            f"⚠️ 需要重启服务后生效。"
        )

