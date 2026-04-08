# -*- coding: utf-8 -*-
"""
===================================
History Query Service Layer
===================================

Responsibilities:
1. Encapsulate history record query logic
2. Provide pagination and filtering functionality
3. Generate detailed reports in Markdown format
"""
from __future__ import annotations
import json
import logging
from datetime import date, datetime, timedelta
from typing import Optional, Dict, Any, List, Tuple, TYPE_CHECKING

from src.config import get_config, resolve_news_window_days
from src.report_language import (
    get_bias_status_emoji,
    get_localized_stock_name,
    get_report_labels,
    get_signal_level,
    localize_bias_status,
    localize_chip_health,
    localize_operation_advice,
    localize_trend_prediction,
    normalize_report_language,
)
from src.storage import DatabaseManager
from src.utils.data_processing import normalize_model_used, parse_json_field

if TYPE_CHECKING:
    from src.analyzer import AnalysisResult

logger = logging.getLogger(__name__)


class MarkdownReportGenerationError(Exception):
    """Exception raised when Markdown report generation fails due to internal errors."""

    def __init__(self, message: str, record_id: str = None):
        self.message = message
        self.record_id = record_id
        super().__init__(self.message)


class HistoryService:
    """
    History Query Service
    
    Encapsulates query logic for historical analysis records.
    """
    
    def __init__(self, db_manager: Optional[DatabaseManager] = None):
        """
        Initialize the history query service.
        
        Args:
            db_manager: Database manager (optional, defaults to singleton instance)
        """
        self.db = db_manager or DatabaseManager.get_instance()
    
    def get_history_list(
        self,
        stock_code: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        page: int = 1,
        limit: int = 20
    ) -> Dict[str, Any]:
        """
        Get history analysis list.
        
        Args:
            stock_code: Stock code filter
            start_date: Start date (YYYY-MM-DD)
            end_date: End date (YYYY-MM-DD)
            page: Page number
            limit: Items per page
            
        Returns:
            Dictionary containing total count and items
        """
        try:
            # Parse date parameters
            start_dt = None
            end_dt = None
            
            if start_date:
                try:
                    start_dt = datetime.strptime(start_date, "%Y-%m-%d").date()
                except ValueError:
                    logger.warning(f"无效的 start_date 格式: {start_date}")
            
            if end_date:
                try:
                    end_dt = datetime.strptime(end_date, "%Y-%m-%d").date()
                except ValueError:
                    logger.warning(f"无效的 end_date 格式: {end_date}")
            
            # Calculate offset
            offset = (page - 1) * limit
            
            # Use new paginated query method
            records, total = self.db.get_analysis_history_paginated(
                code=stock_code,
                start_date=start_dt,
                end_date=end_dt,
                offset=offset,
                limit=limit
            )
            
            # Convert to response format
            items = []
            for record in records:
                items.append({
                    "id": record.id,
                    "query_id": record.query_id,
                    "stock_code": record.code,
                    "stock_name": record.name,
                    "report_type": record.report_type,
                    "sentiment_score": record.sentiment_score,
                    "operation_advice": record.operation_advice,
                    "created_at": record.created_at.isoformat() if record.created_at else None,
                })
            
            return {
                "total": total,
                "items": items,
            }
            
        except Exception as e:
            logger.error(f"查询历史列表失败: {e}", exc_info=True)
            return {"total": 0, "items": []}

    def _resolve_record(self, record_id: str):
        """
        Resolve a record_id parameter to an AnalysisHistory object.

        Tries integer primary key first; falls back to query_id string lookup
        when the value is not a valid integer.

        Args:
            record_id: integer PK (as string) or query_id string

        Returns:
            AnalysisHistory object or None
        """
        try:
            int_id = int(record_id)
            record = self.db.get_analysis_history_by_id(int_id)
            if record:
                return record
        except (ValueError, TypeError):
            pass
        # Fall back to query_id lookup
        return self.db.get_latest_analysis_by_query_id(record_id)

    def resolve_and_get_detail(self, record_id: str) -> Optional[Dict[str, Any]]:
        """
        Resolve record_id (int PK or query_id string) and return history detail.

        Args:
            record_id: integer PK (as string) or query_id string

        Returns:
            Complete analysis report dict, or None
        """
        try:
            record = self._resolve_record(record_id)
            if not record:
                return None
            return self._record_to_detail_dict(record)
        except Exception as e:
            logger.error(f"resolve_and_get_detail failed for {record_id}: {e}", exc_info=True)
            return None

    def resolve_and_get_news(self, record_id: str, limit: int = 20) -> List[Dict[str, str]]:
        """
        Resolve record_id (int PK or query_id string) and return associated news.

        Args:
            record_id: integer PK (as string) or query_id string
            limit: max items to return

        Returns:
            List of news intel dicts
        """
        try:
            record = self._resolve_record(record_id)
            if not record:
                logger.warning(f"resolve_and_get_news: record not found for {record_id}")
                return []
            return self.get_news_intel(query_id=record.query_id, limit=limit)
        except Exception as e:
            logger.error(f"resolve_and_get_news failed for {record_id}: {e}", exc_info=True)
            return []

    def get_history_detail_by_id(self, record_id: int) -> Optional[Dict[str, Any]]:
        """
        Get history report detail.

        Uses database primary key for precise query, avoiding returning incorrect records 
        due to duplicate query_id in batch analysis.

        Args:
            record_id: Analysis history record primary key ID

        Returns:
            Complete analysis report dictionary, or None if not exists
        """
        try:
            record = self.db.get_analysis_history_by_id(record_id)
            if not record:
                return None
            return self._record_to_detail_dict(record)
        except Exception as e:
            logger.error(f"根据 ID 查询历史详情失败: {e}", exc_info=True)
            return None

    @staticmethod
    def _normalize_display_sniper_value(value: Any) -> Optional[str]:
        """Normalize sniper point values for history display."""
        if value is None:
            return None
        text = str(value).strip()
        if not text or text in {"-", "—", "N/A"}:
            return None
        return text

    def _get_display_sniper_points(self, record, raw_result: Any) -> Dict[str, Optional[str]]:
        """Prefer raw dashboard sniper strings for history display, then fall back to numeric DB columns."""
        raw_points: Dict[str, Any] = {}
        if isinstance(raw_result, dict):
            for candidate in (raw_result.get("dashboard"), raw_result):
                if not isinstance(candidate, dict):
                    continue
                raw_points = DatabaseManager._find_sniper_in_dashboard(candidate) or raw_points
                if any(raw_points.get(k) is not None for k in ("ideal_buy", "secondary_buy", "stop_loss", "take_profit")):
                    break

        display_points: Dict[str, Optional[str]] = {}
        for field in ("ideal_buy", "secondary_buy", "stop_loss", "take_profit"):
            raw_value = self._normalize_display_sniper_value(raw_points.get(field))
            if raw_value is not None:
                display_points[field] = raw_value
                continue
            db_value = getattr(record, field, None)
            display_points[field] = str(db_value) if db_value is not None else None
        return display_points

    def _record_to_detail_dict(self, record) -> Dict[str, Any]:
        """
        Convert an AnalysisHistory ORM record to a detail response dict.
        """
        raw_result = parse_json_field(record.raw_result)

        model_used = (raw_result or {}).get("model_used") if isinstance(raw_result, dict) else None
        model_used = normalize_model_used(model_used)
        sniper_points = self._get_display_sniper_points(record, raw_result)

        context_snapshot = None
        if record.context_snapshot:
            try:
                context_snapshot = json.loads(record.context_snapshot)
            except json.JSONDecodeError:
                context_snapshot = record.context_snapshot

        return {
            "id": record.id,
            "query_id": record.query_id,
            "stock_code": record.code,
            "stock_name": record.name,
            "report_type": record.report_type,
            "created_at": record.created_at.isoformat() if record.created_at else None,
            "model_used": model_used,
            "analysis_summary": record.analysis_summary,
            "operation_advice": record.operation_advice,
            "trend_prediction": record.trend_prediction,
            "sentiment_score": record.sentiment_score,
            "sentiment_label": self._get_sentiment_label(record.sentiment_score or 50),
            "ideal_buy": sniper_points.get("ideal_buy"),
            "secondary_buy": sniper_points.get("secondary_buy"),
            "stop_loss": sniper_points.get("stop_loss"),
            "take_profit": sniper_points.get("take_profit"),
            "news_content": record.news_content,
            "raw_result": raw_result,
            "context_snapshot": context_snapshot,
        }

    def delete_history_records(self, record_ids: List[int]) -> int:
        """
        Delete specified analysis history records.

        Args:
            record_ids: List of history record primary key IDs

        Returns:
            Number of records actually deleted

        Raises:
            Exception: Re-raises any storage-layer exception so the API caller
                       receives a proper 500 error instead of a silent success.
        """
        return self.db.delete_analysis_history_records(record_ids)

    def get_news_intel(self, query_id: str, limit: int = 20) -> List[Dict[str, str]]:
        """
        Get news intelligence associated with a specified query_id.

        Args:
            query_id: Unique analysis identifier
            limit: Result limit

        Returns:
            List of news intelligence (containing title, snippet, and url)
        """
        try:
            records = self.db.get_news_intel_by_query_id(query_id=query_id, limit=limit)

            if not records:
                records = self._fallback_news_by_analysis_context(query_id=query_id, limit=limit)

            items: List[Dict[str, str]] = []
            for record in records:
                snippet = (record.snippet or "").strip()
                if len(snippet) > 200:
                    snippet = f"{snippet[:197]}..."
                items.append({
                    "title": record.title,
                    "snippet": snippet,
                    "url": record.url,
                })

            return items

        except Exception as e:
            logger.error(f"查询新闻情报失败: {e}", exc_info=True)
            return []

    def get_news_intel_by_record_id(self, record_id: int, limit: int = 20) -> List[Dict[str, str]]:
        """
        Get associated news intelligence based on analysis history record ID.

        Parses record_id to query_id, then calls get_news_intel.

        Args:
            record_id: Analysis history primary key ID
            limit: Result limit

        Returns:
            List of news intelligence (containing title, snippet, and url)
        """
        try:
            # Look up the corresponding AnalysisHistory record by record_id
            record = self.db.get_analysis_history_by_id(record_id)
            if not record:
                logger.warning(f"No analysis record found for record_id={record_id}")
                return []

            # Get query_id from record, then call original method
            return self.get_news_intel(query_id=record.query_id, limit=limit)

        except Exception as e:
            logger.error(f"根据 record_id 查询新闻情报失败: {e}", exc_info=True)
            return []

    def _fallback_news_by_analysis_context(self, query_id: str, limit: int) -> List[Any]:
        """
        Fallback by analysis context when direct query_id lookup returns no news.

        Typical scenarios:
        - URL-level dedup keeps one canonical news row across repeated analyses.
        - Legacy records may have different historical query_id strategies.
        """
        records = self.db.get_analysis_history(query_id=query_id, limit=1)
        if not records:
            return []

        analysis = records[0]
        if not analysis.code or not analysis.created_at:
            return []

        # Narrow down to same-stock recent news, then filter by analysis time window.
        days = max(1, (datetime.now() - analysis.created_at).days + 1)
        candidates = self.db.get_recent_news(code=analysis.code, days=days, limit=max(limit * 5, 50))

        start_time = analysis.created_at - timedelta(hours=6)
        end_time = analysis.created_at + timedelta(hours=6)
        matched = [
            item for item in candidates
            if item.fetched_at and start_time <= item.fetched_at <= end_time
        ]

        # 历史兜底链路也做发布时间硬过滤，避免旧库脏数据重新冒出。
        cfg = get_config()
        window_days = resolve_news_window_days(
            news_max_age_days=getattr(cfg, "news_max_age_days", 3),
            news_strategy_profile=getattr(cfg, "news_strategy_profile", "short"),
        )
        # Anchor to analysis date instead of "today" to preserve historical context.
        anchor_date = analysis.created_at.date()
        latest_allowed = anchor_date + timedelta(days=1)
        earliest_allowed = anchor_date - timedelta(days=max(0, window_days - 1))

        filtered = []
        for item in matched:
            if not item.published_date:
                continue
            if isinstance(item.published_date, datetime):
                published = item.published_date.date()
            elif isinstance(item.published_date, date):
                published = item.published_date
            else:
                continue
            if earliest_allowed <= published <= latest_allowed:
                filtered.append(item)

        return filtered[:limit]
    
    def _get_sentiment_label(self, score: int) -> str:
        """
        Get sentiment label based on score.

        Args:
            score: Sentiment score (0-100)

        Returns:
            Sentiment label
        """
        if score >= 80:
            return "极度乐观"
        elif score >= 60:
            return "乐观"
        elif score >= 40:
            return "中性"
        elif score >= 20:
            return "悲观"
        else:
            return "极度悲观"

    def get_markdown_report(self, record_id: str) -> Optional[str]:
        """
        Generate a Markdown report for a single analysis history record.

        This method reconstructs an AnalysisResult from the stored raw_result
        and generates a detailed Markdown report similar to the push notifications.

        Args:
            record_id: integer PK (as string) or query_id string

        Returns:
            Markdown formatted report string, or None if record not found

        Raises:
            MarkdownReportGenerationError: If report generation fails due to internal errors
        """
        record = self._resolve_record(record_id)
        if not record:
            logger.warning(f"get_markdown_report: record not found for {record_id}")
            return None

        # Rebuild AnalysisResult from raw_result
        raw_result = parse_json_field(record.raw_result)
        if not raw_result:
            logger.error(f"get_markdown_report: raw_result is empty for {record_id}")
            raise MarkdownReportGenerationError(
                f"raw_result is empty or invalid for record {record_id}",
                record_id=record_id
            )

        try:
            result = self._rebuild_analysis_result(raw_result, record)
        except Exception as e:
            logger.error(f"get_markdown_report: failed to rebuild AnalysisResult for {record_id}: {e}", exc_info=True)
            raise MarkdownReportGenerationError(
                f"Failed to rebuild AnalysisResult: {str(e)}",
                record_id=record_id
            ) from e

        if not result:
            logger.error(f"get_markdown_report: _rebuild_analysis_result returned None for {record_id}")
            raise MarkdownReportGenerationError(
                f"Failed to rebuild AnalysisResult from raw_result",
                record_id=record_id
            )

        # Generate Markdown report
        try:
            return self._generate_single_stock_markdown(result, record)
        except Exception as e:
            logger.error(f"get_markdown_report: failed to generate markdown for {record_id}: {e}", exc_info=True)
            raise MarkdownReportGenerationError(
                f"Failed to generate markdown report: {str(e)}",
                record_id=record_id
            ) from e

    def _rebuild_analysis_result(
        self,
        raw_result: Dict[str, Any],
        record
    ) -> Optional[AnalysisResult]:
        """
        Rebuild an AnalysisResult object from stored raw_result dict.

        Args:
            raw_result: The parsed raw_result JSON dict
            record: The AnalysisHistory ORM record

        Returns:
            AnalysisResult object or None
        """
        try:
            from src.analyzer import AnalysisResult
            # Extract dashboard data if available
            dashboard = raw_result.get("dashboard", {})

            # Build AnalysisResult with available data
            return AnalysisResult(
                code=raw_result.get("code", record.code),
                name=raw_result.get("name", record.name),
                sentiment_score=raw_result.get("sentiment_score", record.sentiment_score or 50),
                trend_prediction=raw_result.get("trend_prediction", record.trend_prediction or ""),
                operation_advice=raw_result.get("operation_advice", record.operation_advice or ""),
                decision_type=raw_result.get("decision_type", "hold"),
                confidence_level=raw_result.get("confidence_level", "中"),
                report_language=normalize_report_language(raw_result.get("report_language")),
                dashboard=dashboard,
                trend_analysis=raw_result.get("trend_analysis", ""),
                short_term_outlook=raw_result.get("short_term_outlook", ""),
                medium_term_outlook=raw_result.get("medium_term_outlook", ""),
                technical_analysis=raw_result.get("technical_analysis", ""),
                ma_analysis=raw_result.get("ma_analysis", ""),
                volume_analysis=raw_result.get("volume_analysis", ""),
                pattern_analysis=raw_result.get("pattern_analysis", ""),
                fundamental_analysis=raw_result.get("fundamental_analysis", ""),
                sector_position=raw_result.get("sector_position", ""),
                company_highlights=raw_result.get("company_highlights", ""),
                news_summary=raw_result.get("news_summary", record.news_content or ""),
                market_sentiment=raw_result.get("market_sentiment", ""),
                hot_topics=raw_result.get("hot_topics", ""),
                analysis_summary=raw_result.get("analysis_summary", record.analysis_summary or ""),
                key_points=raw_result.get("key_points", ""),
                risk_warning=raw_result.get("risk_warning", ""),
                buy_reason=raw_result.get("buy_reason", ""),
                market_snapshot=raw_result.get("market_snapshot"),
                search_performed=raw_result.get("search_performed", False),
                data_sources=raw_result.get("data_sources", ""),
                success=raw_result.get("success", True),
                error_message=raw_result.get("error_message"),
                current_price=raw_result.get("current_price"),
                change_pct=raw_result.get("change_pct"),
                model_used=raw_result.get("model_used"),
            )
        except Exception as e:
            logger.error(f"Failed to rebuild AnalysisResult: {e}", exc_info=True)
            return None

    def _generate_single_stock_markdown(
        self,
        result: AnalysisResult,
        record
    ) -> str:
        """
        Generate a Markdown report for a single stock analysis.

        This follows the same format as NotificationService.generate_dashboard_report()
        using dashboard structured data for detailed report.

        Args:
            result: The AnalysisResult object
            record: The AnalysisHistory ORM record

        Returns:
            Markdown formatted report string
        """
        report_date = record.created_at.strftime("%Y-%m-%d") if record.created_at else datetime.now().strftime("%Y-%m-%d")
        report_time = record.created_at.strftime("%H:%M:%S") if record.created_at else datetime.now().strftime("%H:%M:%S")
        report_language = normalize_report_language(getattr(result, "report_language", "zh"))
        labels = get_report_labels(report_language)
        analysis_date_label = "Analysis Date" if report_language == "en" else "分析日期"
        report_time_label = "Report Time" if report_language == "en" else "报告生成时间"
        reason_label = "Rationale" if report_language == "en" else "操作理由"
        risk_warning_label = "Risk Warning" if report_language == "en" else "风险提示"
        technical_heading = "Technicals" if report_language == "en" else "技术面"
        ma_label = "Moving Averages" if report_language == "en" else "均线"
        volume_analysis_label = "Volume" if report_language == "en" else "量能"
        news_heading = "News Flow" if report_language == "en" else "消息面"

        # Escape markdown special characters in stock name
        name_escaped = self._escape_md(
            get_localized_stock_name(result.name, result.code, report_language)
        ) or result.code

        # Get signal level
        signal_text, signal_emoji, signal_tag = self._get_signal_level(result)
        dashboard = result.dashboard if hasattr(result, 'dashboard') and result.dashboard else {}
        fund_report_meta = dashboard.get("fund_report_meta") or {}
        fund_route = fund_report_meta.get("fund_analysis_route")
        fd_early = dashboard.get("fund_decision") or {}
        pt_early = fd_early.get("product_template") or {}

        # === 场外基金 Markdown：严格按“固定结构顺序”输出（一次性全量展示，无折叠）===
        if fund_route:
            ctx_snap = None
            try:
                ctx_snap = parse_json_field(getattr(record, "context_snapshot", None))
            except Exception:
                ctx_snap = None
            if not isinstance(ctx_snap, dict):
                ctx_snap = {}

            fund_meta = ctx_snap.get("fund_metadata") if isinstance(ctx_snap, dict) else None
            fund_ctx = ctx_snap.get("fund_context") if isinstance(ctx_snap, dict) else None
            disclosures = (ctx_snap.get("fund_disclosures") or {}) if isinstance(ctx_snap, dict) else {}

            # Basic profile (best-effort)
            prof = {}
            try:
                prof = (fund_meta or {}).get("profile") or {}
            except Exception:
                prof = {}
            type_desc = str(prof.get("type_desc") or "").strip()
            bench_text = str(prof.get("benchmark_text") or "").strip()
            full_name = str(prof.get("fund_full_name") or "").strip()

            is_index_like = fund_route in ("index_linked",)

            report_lines = [
                f"# 📊 {name_escaped} ({result.code}) {labels['report_title']}",
                "",
                f"> {analysis_date_label}: **{report_date}** | {report_time_label}: {report_time}",
                f"> 评分: **{result.sentiment_score}/100** | 观点: **{localize_trend_prediction(result.trend_prediction, report_language)}** | {signal_emoji} {signal_text}",
                "",
                "---",
                "",
            ]

            # 2) 当日实时概况（置顶）
            if pt_early:
                from src.otc_fund_report_sections import append_daily_quote_markdown

                append_daily_quote_markdown(report_lines, pt_early)
            else:
                report_lines.extend(["### 📈 当日行情", "", "- 净值/盘中预估数据暂缺（best-effort）", ""])

            # 3) 核心结论
            core = dashboard.get('core_conclusion', {}) if dashboard else {}
            one_sentence = core.get('one_sentence', result.analysis_summary)
            report_lines.extend(
                [
                    f"### 📌 {labels['core_conclusion_heading']}",
                    "",
                    f"**{signal_emoji} {signal_text}** | {localize_trend_prediction(result.trend_prediction, report_language)}",
                    "",
                    f"> **{labels['one_sentence_label']}**: {one_sentence}",
                    "",
                ]
            )

            # 4) 操作点位（数据不足则输出“—”并保留 best-effort note）
            battle = dashboard.get("battle_plan", {}) if dashboard else {}
            sniper = battle.get("sniper_points", {}) if isinstance(battle, dict) else {}
            report_lines.extend(["### 🎯 操作点位", ""])
            if isinstance(sniper, dict) and any(sniper.get(k) for k in ("ideal_buy", "secondary_buy", "stop_loss", "take_profit", "note")):
                report_lines.extend(
                    [
                        f"| 点位 | 参考值 |",
                        "|------|------|",
                        f"| 🎯 理想买入 | {self._clean_sniper_value(sniper.get('ideal_buy', '—'))} |",
                        f"| 🔵 次级买入 | {self._clean_sniper_value(sniper.get('secondary_buy', '—'))} |",
                        f"| 🛑 止损参考 | {self._clean_sniper_value(sniper.get('stop_loss', '—'))} |",
                        f"| 🎊 止盈参考 | {self._clean_sniper_value(sniper.get('take_profit', '—'))} |",
                        "",
                    ]
                )
                if sniper.get("note"):
                    report_lines.append(f"- *{sniper.get('note')}*")
                    report_lines.append("")
            else:
                report_lines.extend(["- —", "- *数据不足：无法生成操作点位（best-effort）*", ""])

            # 5) 持仓建议（空仓/持仓分开说明）
            holding_ctx = ctx_snap.get("holding_context") or {}
            pos_advice = (core.get("position_advice") or {}) if isinstance(core, dict) else {}
            report_lines.extend(["### 💼 持仓建议", ""])
            no_pos_txt = pos_advice.get("no_position") or localize_operation_advice(result.operation_advice, report_language)
            has_pos_txt = pos_advice.get("has_position") or "结合成本与盈亏，按信号分批加减仓"
            report_lines.append(f"- **空仓**: {no_pos_txt}")
            report_lines.append(f"- **持仓**: {has_pos_txt}")
            try:
                if isinstance(holding_ctx, dict) and holding_ctx.get("has_position"):
                    pnl = holding_ctx.get("pnl")
                    pnl_pct = holding_ctx.get("pnl_pct")
                    mv = holding_ctx.get("market_value")
                    w = holding_ctx.get("weight_pct")
                    extra = []
                    if mv is not None:
                        extra.append(f"市值≈{mv}")
                    if pnl is not None:
                        extra.append(f"浮盈亏≈{pnl}")
                    if pnl_pct is not None:
                        extra.append(f"盈亏率≈{pnl_pct}%")
                    if w is not None:
                        extra.append(f"仓位≈{w}%")
                    if extra:
                        report_lines.append(f"- **你的持仓概况**: {'；'.join(str(x) for x in extra)}")
            except Exception:
                pass
            report_lines.append("")

            # 6) 基金基本信息（指数/ETF联接明确免算 Top10/HHI）
            report_lines.extend(["### 🧾 基金基本信息", ""])
            if full_name and full_name != result.name:
                report_lines.append(f"- **基金全称**: {self._escape_md(full_name)[:120]}")
            if type_desc:
                report_lines.append(f"- **基金类型**: {self._escape_md(type_desc)[:120]}")
            if bench_text:
                report_lines.append(f"- **业绩比较基准/跟踪标的**: {self._escape_md(bench_text)[:220]}")
            if is_index_like:
                report_lines.append("- **说明**: 指数型 / ETF联接基金 → **无需计算 Top10 持仓 / HHI**，以跟踪指数技术信号为主要参考。")
            report_lines.append("")

            # 7) 板块技术面判定（保持既有 best-effort 文案）
            if dashboard.get("fund_decision") or (dashboard.get("fund_report_meta") or {}).get("analysis_basis_banner"):
                # 复用既有章节渲染：分析依据 + 板块技术面 + 推导逻辑 + 估值位置 + 风险等（随后我们会继续补齐固定模块）
                self._append_otc_fund_decision_markdown(report_lines, dashboard)

            # 8) 相关资讯与官方公告（强制模块）
            report_lines.extend(["### 🧩 相关资讯与官方公告（强制模块）", ""])
            items = []
            try:
                items = disclosures.get("items") or []
            except Exception:
                items = []
            if not isinstance(items, list):
                items = []

            ann = [x for x in items if isinstance(x, dict) and x.get("kind") == "announcement"]
            ind = [x for x in items if isinstance(x, dict) and x.get("kind") != "announcement"]

            def _render_item(x: Dict[str, Any]) -> str:
                title = str(x.get("title") or "").strip()[:160]
                url = str(x.get("url") or "").strip()
                published_at = str(x.get("published_at") or "").strip()
                source = str(x.get("source") or "").strip()
                sentiment = str(x.get("sentiment") or "neutral").strip()
                # 每条必须可溯源链接
                link = f"[{self._escape_md(title)}]({url})" if url else self._escape_md(title)
                meta_bits = " | ".join([b for b in (published_at, source, f"情绪:{sentiment}") if b])
                return f"- {link}{(' | ' + meta_bits) if meta_bits else ''}"

            report_lines.append("**官方公告**")
            if ann:
                for x in ann[:10]:
                    report_lines.append(_render_item(x))
            else:
                degrade_note = disclosures.get("error") if isinstance(disclosures, dict) else None
                report_lines.append(f"- 暂无（best-effort）{f'：{degrade_note}' if degrade_note else ''}")
            report_lines.append("")

            report_lines.append("**行业资讯**")
            if ind:
                for x in ind[:10]:
                    report_lines.append(_render_item(x))
            else:
                degrade_note = disclosures.get("error") if isinstance(disclosures, dict) else None
                report_lines.append(f"- 暂无（best-effort）{f'：{degrade_note}' if degrade_note else ''}")
            report_lines.append("")

            # 9) 风险提示（保留原风险等级/回撤/波动/跟踪误差等）
            risk_warning = getattr(result, "risk_warning", None) or ""
            if risk_warning and str(risk_warning).strip():
                report_lines.extend([f"### ⚠️ {risk_warning_label}", "", f"- {risk_warning}", ""])

            # 10) 利好催化（若无则降级）
            intel = dashboard.get("intelligence", {}) if dashboard else {}
            catalysts = intel.get("positive_catalysts", []) if isinstance(intel, dict) else []
            report_lines.extend(["### ✨ 利好催化", ""])
            if isinstance(catalysts, list) and catalysts:
                for cat in catalysts[:8]:
                    report_lines.append(f"- {cat}")
            else:
                report_lines.append("- —（best-effort：未检索到明确催化项）")
            report_lines.append("")

            # 11) 底部权威来源说明（强制）
            report_lines.extend(
                [
                    "---",
                    "",
                    "**公告权威搜索源**：cninfo（法定披露）优先；其次基金公司官网、交易所/上金所公告入口、东方财富资讯（行业资讯）。",
                    "",
                    f"*{labels['generated_at_label']}: {report_time}*",
                ]
            )

            return "\n".join(report_lines)

        report_lines = [
            f"# 📊 {name_escaped} ({result.code}) {labels['report_title']}",
            "",
            f"> {analysis_date_label}: **{report_date}** | {report_time_label}: {report_time}",
            "",
            "---",
            "",
        ]

        # 场外基金（指数/主动权益）：产品经理模板 — 当日行情置顶
        if fund_route in ("index_linked", "active_equity") and pt_early:
            from src.otc_fund_report_sections import append_daily_quote_markdown

            append_daily_quote_markdown(report_lines, pt_early)

        # ========== 舆情与基本面概览（放在最前面）==========
        intel = dashboard.get('intelligence', {}) if dashboard else {}
        if intel:
            report_lines.extend([
                f"### 📰 {labels['info_heading']}",
                "",
            ])
            # 舆情情绪总结
            if intel.get('sentiment_summary'):
                report_lines.append(f"**💭 {labels['sentiment_summary_label']}**: {intel['sentiment_summary']}")
            # 业绩预期
            if intel.get('earnings_outlook'):
                report_lines.append(f"**📊 {labels['earnings_outlook_label']}**: {intel['earnings_outlook']}")
            # 风险警报（醒目显示）
            risk_alerts = intel.get('risk_alerts', [])
            if risk_alerts:
                report_lines.append("")
                report_lines.append(f"**🚨 {labels['risk_alerts_label']}**:")
                for alert in risk_alerts:
                    report_lines.append(f"- {alert}")
            # 利好催化
            catalysts = intel.get('positive_catalysts', [])
            if catalysts:
                report_lines.append("")
                report_lines.append(f"**✨ {labels['positive_catalysts_label']}**:")
                for cat in catalysts:
                    report_lines.append(f"- {cat}")
            # 最新消息
            if intel.get('latest_news'):
                report_lines.append("")
                report_lines.append(f"**📢 {labels['latest_news_label']}**: {intel['latest_news']}")
            report_lines.append("")

        # ========== 核心结论 ==========
        core = dashboard.get('core_conclusion', {}) if dashboard else {}
        one_sentence = core.get('one_sentence', result.analysis_summary)
        time_sense = core.get('time_sensitivity', labels['default_time_sensitivity'])
        pos_advice = core.get('position_advice', {})

        report_lines.extend([
            f"### 📌 {labels['core_conclusion_heading']}",
            "",
            f"**{signal_emoji} {signal_text}** | {localize_trend_prediction(result.trend_prediction, report_language)}",
            "",
            f"> **{labels['one_sentence_label']}**: {one_sentence}",
            "",
            f"⏰ **{labels['time_sensitivity_label']}**: {time_sense}",
            "",
        ])
        # 持仓分类建议
        if pos_advice:
            report_lines.extend([
                f"| {labels['position_status_label']} | {labels['action_advice_label']} |",
                "|---------|---------|",
                f"| 🆕 **{labels['no_position_label']}** | {pos_advice.get('no_position', localize_operation_advice(result.operation_advice, report_language))} |",
                f"| 💼 **{labels['has_position_label']}** | {pos_advice.get('has_position', labels['continue_holding'])} |",
                "",
            ])

        # ========== 场外基金：分析依据 / 估值 / 风险 / 强度验证 ==========
        if dashboard.get("fund_decision") or (dashboard.get("fund_report_meta") or {}).get(
            "analysis_basis_banner"
        ):
            self._append_otc_fund_decision_markdown(report_lines, dashboard)

        # ========== 行情快照（仅股票：场外基金已在「当日行情」用净值表述，避免重复且股票表全 N/A）==========
        if not fund_route:
            self._append_market_snapshot_to_report(report_lines, result, labels)

        # ========== 数据透视 ==========
        data_persp = dashboard.get('data_perspective', {}) if dashboard else {}
        if data_persp:
            trend_data = data_persp.get('trend_status', {})
            price_data = data_persp.get('price_position', {})
            vol_data = data_persp.get('volume_analysis', {})
            chip_data = data_persp.get('chip_structure', {})

            report_lines.extend([
                f"### 📊 {labels['data_perspective_heading']}",
                "",
            ])
            # 趋势状态
            if trend_data:
                is_bullish = (
                    f"✅ {labels['yes_label']}"
                    if trend_data.get('is_bullish', False)
                    else f"❌ {labels['no_label']}"
                )
                report_lines.extend([
                    f"**{labels['ma_alignment_label']}**: {trend_data.get('ma_alignment', 'N/A')} | "
                    f"{labels['bullish_alignment_label']}: {is_bullish} | "
                    f"{labels['trend_strength_label']}: {trend_data.get('trend_score', 'N/A')}/100",
                    "",
                ])
            # 价格位置
            if price_data:
                raw_bias_status = price_data.get('bias_status', 'N/A')
                bias_status = localize_bias_status(raw_bias_status, report_language)
                bias_emoji = get_bias_status_emoji(raw_bias_status)
                report_lines.extend([
                    f"| {labels['price_metrics_label']} | {labels['current_price_label']} |",
                    "|---------|------|",
                    f"| {labels['current_price_label']} | {price_data.get('current_price', 'N/A')} |",
                    f"| {labels['ma5_label']} | {price_data.get('ma5', 'N/A')} |",
                    f"| {labels['ma10_label']} | {price_data.get('ma10', 'N/A')} |",
                    f"| {labels['ma20_label']} | {price_data.get('ma20', 'N/A')} |",
                    f"| {labels['bias_ma5_label']} | {price_data.get('bias_ma5', 'N/A')}% {bias_emoji}{bias_status} |",
                    f"| {labels['support_level_label']} | {price_data.get('support_level', 'N/A')} |",
                    f"| {labels['resistance_level_label']} | {price_data.get('resistance_level', 'N/A')} |",
                    "",
                ])
            # 量能分析
            if vol_data:
                report_lines.extend([
                    f"**{labels['volume_label']}**: {labels['volume_ratio_label']} {vol_data.get('volume_ratio', 'N/A')} "
                    f"({vol_data.get('volume_status', '')}) | {labels['turnover_rate_label']} {vol_data.get('turnover_rate', 'N/A')}%",
                    f"💡 *{vol_data.get('volume_meaning', '')}*",
                    "",
                ])
            # 筹码结构（债/货基不适用）
            if chip_data and fund_route != "bond_money":
                raw_chip_health = chip_data.get('chip_health', 'N/A')
                chip_health = localize_chip_health(raw_chip_health, report_language)
                normalized_chip_health = str(raw_chip_health or "").strip().lower()
                if normalized_chip_health in {"健康", "healthy"}:
                    chip_emoji = "✅"
                elif normalized_chip_health in {"一般", "average"}:
                    chip_emoji = "⚠️"
                else:
                    chip_emoji = "🚨"
                report_lines.extend([
                    f"**{labels['chip_label']}**: {chip_data.get('profit_ratio', 'N/A')} | {chip_data.get('avg_cost', 'N/A')} | "
                    f"{chip_data.get('concentration', 'N/A')} {chip_emoji}{chip_health}",
                    "",
                ])

        # ========== 作战计划 ==========
        battle = dashboard.get('battle_plan', {}) if dashboard else {}
        if battle:
            if fund_route in ("index_linked", "active_equity"):
                battle_title = "### 🎯 操作点位（由板块指数反推）"
            else:
                battle_title = f"### 🎯 {labels['battle_plan_heading']}"
            report_lines.extend([
                battle_title,
                "",
            ])
            # 狙击点位
            sniper = battle.get('sniper_points', {})
            if sniper:
                report_lines.extend([
                    f"**📍 {labels['action_points_heading']}**",
                    "",
                    f"| {labels['action_points_heading']} | {labels['current_price_label']} |",
                    "|---------|------|",
                    f"| 🎯 {labels['ideal_buy_label']} | {self._clean_sniper_value(sniper.get('ideal_buy', 'N/A'))} |",
                    f"| 🔵 {labels['secondary_buy_label']} | {self._clean_sniper_value(sniper.get('secondary_buy', 'N/A'))} |",
                    f"| 🛑 {labels['stop_loss_label']} | {self._clean_sniper_value(sniper.get('stop_loss', 'N/A'))} |",
                    f"| 🎊 {labels['take_profit_label']} | {self._clean_sniper_value(sniper.get('take_profit', 'N/A'))} |",
                    "",
                ])
            # 仓位策略
            position = battle.get('position_strategy', {})
            if position:
                report_lines.extend([
                    f"**💰 {labels['suggested_position_label']}**: {position.get('suggested_position', 'N/A')}",
                    f"- {labels['entry_plan_label']}: {position.get('entry_plan', 'N/A')}",
                    f"- {labels['risk_control_label']}: {position.get('risk_control', 'N/A')}",
                    "",
                ])
            # 检查清单
            checklist = battle.get('action_checklist', []) if battle else []
            if checklist:
                report_lines.extend([
                    f"**✅ {labels['checklist_heading']}**",
                    "",
                ])
                for item in checklist:
                    report_lines.append(f"- {item}")
                report_lines.append("")

        # ========== 如果没有 dashboard，显示传统格式 ==========
        if not dashboard:
            # 操作理由
            if result.buy_reason:
                report_lines.extend([
                    f"**💡 {reason_label}**: {result.buy_reason}",
                    "",
                ])
            # 风险提示
            if result.risk_warning:
                report_lines.extend([
                    f"**⚠️ {risk_warning_label}**: {result.risk_warning}",
                    "",
                ])
            # 技术面分析
            if result.ma_analysis or result.volume_analysis:
                report_lines.extend([
                    f"### 📊 {technical_heading}",
                    "",
                ])
                if result.ma_analysis:
                    report_lines.append(f"**{ma_label}**: {result.ma_analysis}")
                if result.volume_analysis:
                    report_lines.append(f"**{volume_analysis_label}**: {result.volume_analysis}")
                report_lines.append("")
            # 消息面
            if result.news_summary:
                report_lines.extend([
                    f"### 📰 {news_heading}",
                    f"{result.news_summary}",
                    "",
                ])

        # ========== 底部 ==========
        report_lines.extend([
            "---",
            "",
            f"*{labels['generated_at_label']}: {report_time}*",
        ])

        return "\n".join(report_lines)

    def _append_otc_fund_decision_markdown(
        self, lines: List[str], dashboard: Dict[str, Any]
    ) -> None:
        """
        Append OTC fund decision sections into markdown.

        Best-effort: if fields are missing, degrade gracefully without raising.
        """
        try:
            fd = dashboard.get("fund_decision") or {}
            meta = dashboard.get("fund_report_meta") or {}
            fund_route = meta.get("fund_analysis_route")

            banner = meta.get("analysis_basis_banner") or fd.get("basis")
            if banner:
                lines.extend(["### 📎 分析依据", "", f"> {banner}", ""])

            pt = fd.get("product_template") or {}
            if pt:
                from src.otc_fund_report_sections import append_sector_pm_sections_after_basis

                append_sector_pm_sections_after_basis(lines, pt)

            val = fd.get("valuation_position") or {}
            if val:
                lines.extend(["### 📍 估值与位置", ""])
                val_pct = val.get("valuation_percentile")
                price_pos = val.get("price_percentile")

                if isinstance(val_pct, dict) and val_pct.get("band") and val_pct.get("band") != "未知":
                    band = val_pct.get("band")
                    note = val_pct.get("note")
                    percentile = val_pct.get("percentile")
                    lines.append(
                        f"- **指数估值历史分位**: {band}{('（约' + str(percentile) + '%）') if percentile is not None else ''}"
                    )
                    if note:
                        lines.append(f"- {note}")
                if isinstance(price_pos, dict) and price_pos.get("band") and (not isinstance(val_pct, dict) or val_pct.get("band") in (None, "未知")):
                    band = price_pos.get("band")
                    note = price_pos.get("note")
                    percentile = price_pos.get("percentile")
                    lines.append(
                        f"- **价格历史分位**: {band}{('（约' + str(percentile) + '%）') if percentile is not None else ''}"
                    )
                    if note:
                        lines.append(f"- {note}")

                if isinstance(val_pct, dict) and isinstance(price_pos, dict) and val_pct.get("band") and price_pos.get("band"):
                    band2 = price_pos.get("band")
                    percentile2 = price_pos.get("percentile")
                    lines.append(
                        f"- **价格历史分位（对照）**: {band2}{('（约' + str(percentile2) + '%）') if percentile2 is not None else ''}"
                    )

                if val.get("note"):
                    lines.append(f"- {val.get('note')}")
                lines.append("")

            risk = fd.get("risk") or {}
            if risk:
                lines.extend(["### ⚖️ 风险评级", ""])
                lines.append(f"- **等级**: {risk.get('risk_level', '—')}")
                for r in (risk.get("reasons") or [])[:6]:
                    lines.append(f"- {r}")
                dyt = risk.get("dynamic_sl_tp") or {}
                if dyt.get("stop_loss_hint"):
                    lines.append(f"- **止损参考**: {dyt.get('stop_loss_hint')}")
                if dyt.get("take_profit_hint"):
                    lines.append(f"- **止盈参考**: {dyt.get('take_profit_hint')}")
                lines.append("")

            ts = fd.get("trend_strength") or {}
            if fund_route in ("index_linked", "active_equity") and (
                ts.get("ob_os") or ts.get("macd_divergence") or ts.get("breakout")
            ):
                lines.extend(["### 📈 趋势强度与信号可靠性（启发式）", ""])
                ob = ts.get("ob_os") or {}
                if ob.get("rsi_summary"):
                    lines.append(f"- {ob.get('rsi_summary')}")
                div = ts.get("macd_divergence") or {}
                if div.get("signal") and div.get("signal") != "无显著背离":
                    lines.append(f"- **MACD**: {div.get('signal')} — {div.get('detail', '')}")
                brk = ts.get("breakout") or {}
                if brk.get("verdict") and brk.get("verdict") != "待观察":
                    lines.append(f"- **突破判定**: {brk.get('verdict')} — {brk.get('detail', '')}")
                if ts.get("reliability_note"):
                    lines.append(f"- {ts.get('reliability_note')}")

                sec = ts.get("secondary") or {}
                sec_ob = sec.get("ob_os") or {}
                sec_div = sec.get("macd_divergence") or {}
                sec_brk = sec.get("breakout") or {}
                if sec_ob.get("rsi_summary"):
                    lines.append(f"- 次要板块对照: {sec_ob.get('rsi_summary')}")
                if sec_div.get("signal") and sec_div.get("signal") != "无显著背离":
                    lines.append(f"- 次要板块 MACD: {sec_div.get('signal')} — {sec_div.get('detail', '')}")
                if sec_brk.get("verdict") and sec_brk.get("verdict") != "待观察":
                    lines.append(f"- 次要板块突破: {sec_brk.get('verdict')} — {sec_brk.get('detail', '')}")

                lines.append("")

            tv = fd.get("triple_validation") or {}
            if tv:
                vstate = str(tv.get("validation_state") or "")
                if vstate and vstate not in ("数据不足", "不适用"):
                    lines.extend(["### 🔗 强度验证（净值·板块·大盘）", ""])
                    lines.append(f"- **状态**: {vstate}")
                    details = tv.get("details") or {}
                    for k, v in list(details.items())[:8]:
                        lines.append(f"- {k}: {v}")
                    alerts = tv.get("alerts") or []
                    for a in alerts[:6]:
                        lines.append(f"- ⚠️ 异常提示: {a}")
                    lines.append("")

            hq = fd.get("holding_quality") or {}
            if hq:
                lines.extend(["### 🧩 持仓集中度", ""])
                if hq.get("top10_weight_pct") is not None:
                    lines.append(f"- Top10 权重合计约 **{hq.get('top10_weight_pct')}%**")
                if hq.get("industry_hhi_pct") is not None:
                    lines.append(f"- 行业集中度(HHI示意) **{hq.get('industry_hhi_pct') or '—'}**")
                note = hq.get("note")
                if note:
                    lines.append(f"- {note}")
                lines.append("")

            if pt:
                from src.otc_fund_report_sections import append_pm_disclaimer

                append_pm_disclaimer(lines, pt)
        except Exception as e:
            logger.debug(f"[otc_fund_decision_markdown] failed: {e}")


    @staticmethod
    def _escape_md(text: Optional[str]) -> str:
        """Escape markdown special characters."""
        if not text:
            return ""
        return text.replace('*', r'\*')

    @staticmethod
    def _clean_sniper_value(value: Any) -> str:
        """Clean sniper point value for display."""
        if value is None:
            return "N/A"
        text = str(value).strip()
        if not text or text in ("-", "—", "N/A", "None"):
            return "N/A"
        return text

    def _get_signal_level(self, result: AnalysisResult) -> Tuple[str, str, str]:
        """Get signal level based on sentiment score and decision type."""
        return get_signal_level(
            result.operation_advice,
            result.sentiment_score,
            getattr(result, "report_language", "zh"),
        )

    @staticmethod
    def _safe_format_number(value: Any, fmt: str = ".2f") -> str:
        """
        Safely format a numeric value that may be a string.

        Args:
            value: The value to format (may be int, float, or string like "12.34" or "N/A")
            fmt: Format string (default: ".2f")

        Returns:
            Formatted string or original string if not a valid number
        """
        if value is None:
            return "N/A"
        if isinstance(value, (int, float)):
            return f"{value:{fmt}}"
        if isinstance(value, str):
            value = value.strip()
            if not value or value in ("N/A", "-", "—", "None"):
                return "N/A"
            try:
                return f"{float(value):{fmt}}"
            except (ValueError, TypeError):
                return value
        return str(value)

    @staticmethod
    def _append_market_snapshot_to_report(
        lines: List[str],
        result: AnalysisResult,
        labels: Dict[str, str],
    ) -> None:
        """Append market snapshot data to report lines."""
        snapshot = getattr(result, 'market_snapshot', None)
        if not snapshot:
            return

        lines.extend([
            f"### 📈 {labels['market_snapshot_heading']}",
            "",
            f"| {labels['price_metrics_label']} | {labels['current_price_label']} |",
            "|------|------|",
        ])

        # Price info
        current_price = snapshot.get('price') or snapshot.get('current_price') or result.current_price
        change_pct = snapshot.get('change_pct') or snapshot.get('pct_chg') or result.change_pct
        if current_price is not None:
            current_str = HistoryService._safe_format_number(current_price, ".2f")
            if change_pct is not None:
                if isinstance(change_pct, str) and change_pct.strip().endswith("%"):
                    change_str = change_pct.strip()
                else:
                    change_str = f"{HistoryService._safe_format_number(change_pct, '+.2f')}%"
            else:
                change_str = "--"
            lines.append(f"| {labels['current_price_label']} | **{current_str}** ({change_str}) |")

        # Other metrics
        metrics = [
            (labels['open_label'], "open", ".2f"),
            (labels['high_label'], "high", ".2f"),
            (labels['low_label'], "low", ".2f"),
            (labels['volume_label'], "volume", ",.0f"),
            (labels['amount_label'], "amount", ",.0f"),
        ]
        for label, key, fmt in metrics:
            value = snapshot.get(key)
            if value is not None:
                formatted = HistoryService._safe_format_number(value, fmt)
                lines.append(f"| {label} | {formatted} |")

        lines.extend(["", "---", ""])
