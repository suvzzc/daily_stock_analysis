# -*- coding: utf-8 -*-
"""
===================================
历史命令
===================================

在飞书中查看最近的分析记录，减少对 Web 的依赖。
"""

from typing import List, Optional

from bot.commands.base import BotCommand
from bot.models import BotMessage, BotResponse


class HistoryCommand(BotCommand):
    @property
    def name(self) -> str:
        return "history"

    @property
    def aliases(self) -> List[str]:
        return ["his", "历史", "记录"]

    @property
    def description(self) -> str:
        return "查看最近分析记录"

    @property
    def usage(self) -> str:
        return "/history [数量] [代码]"

    def validate_args(self, args: List[str]) -> Optional[str]:
        if not args:
            return None
        # args[0] maybe count
        if len(args) >= 1 and args[0].isdigit():
            n = int(args[0])
            if n <= 0 or n > 50:
                return "数量范围 1-50"
        return None

    def execute(self, message: BotMessage, args: List[str]) -> BotResponse:
        from src.services.task_service import get_task_service

        limit = 10
        code = None
        if args:
            if args[0].isdigit():
                limit = int(args[0])
                if len(args) > 1:
                    code = args[1].strip()
            else:
                code = args[0].strip()

        service = get_task_service()
        records = service.get_analysis_history(code=code, days=30, limit=limit)

        if not records:
            return BotResponse.markdown_response("暂无历史记录。")

        lines = [
            "🗂️ **最近分析记录**",
            "",
        ]
        for r in records:
            created = (r.get("created_at") or r.get("createdAt") or "")[:19].replace("T", " ")
            _code = r.get("code", "")
            name = r.get("name", "")
            advice = r.get("operation_advice", "")
            score = r.get("sentiment_score", "")
            qid = r.get("query_id", "")
            lines.append(f"- {created} | `{_code}` {name} | {advice} | {score} | id=`{str(qid)[:12]}`")

        lines.append("")
        lines.append("💡 重新分析：发送 `/analyze <代码或名称>`")
        return BotResponse.markdown_response("\n".join(lines))

