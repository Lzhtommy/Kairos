"""研报任务队列：APScheduler 定时取 queued 串行执行（ECS 内存小，不并发）。

- 大模型版优先于纯数据版：全市场批量排着几千条时，单只的 AI 研报不用等它们跑完。
- 一次调度在 TICK_BUDGET 内连续处理多条，纯数据版每只只要几秒，不必每只等一个调度间隔。
- 容器重启时残留的 running 重置回 queued，任务不丢。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models.research import ResearchReport
from app.services.research import run_report

logger = logging.getLogger("kairos.research")

TICK_BUDGET = 15  # 秒；调度间隔 20s，留余量避免与下一次调度重叠


def requeue_interrupted() -> None:
    db = SessionLocal()
    try:
        n = db.execute(
            update(ResearchReport).where(ResearchReport.status == "running").values(status="queued", progress="")
        ).rowcount
        db.commit()
        if n:
            logger.info("Requeued %d interrupted research reports", n)
    finally:
        db.close()


def process_research_queue() -> None:
    start = time.monotonic()
    while _process_one() and time.monotonic() - start < TICK_BUDGET:
        pass


def _process_one() -> bool:
    """取一条 queued 执行；队列空返回 False。"""
    db = SessionLocal()
    try:
        report = db.execute(
            select(ResearchReport)
            .where(ResearchReport.status == "queued")
            .order_by(ResearchReport.mode == "data", ResearchReport.id)
            .limit(1)
        ).scalar_one_or_none()
        if report is None:
            return False
        report.status, report.progress = "running", "开始"
        db.commit()
        logger.info("Research report #%d (%s, %s) started", report.id, report.code, report.mode)
        try:
            run_report(db, report)
            logger.info("Research report #%d done: %s %s", report.id, report.total_score, report.grade)
        except Exception as exc:  # noqa: BLE001 — 标失败，队列继续
            db.rollback()
            report = db.get(ResearchReport, report.id)
            if report is not None:
                report.status = "failed"
                report.error = str(exc)[:500]
                report.finished_at = datetime.now(timezone.utc)
                db.commit()
            logger.warning("Research report failed: %s", exc)
        return True
    finally:
        db.close()
