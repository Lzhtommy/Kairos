"""个股基本面研报 API：登录用户只读共享研报；生成 / 重试 / 删除仅管理员。"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import get_current_user, require_admin
from app.models.market import StockInfo
from app.models.research import ResearchReport
from app.models.user import User
from app.services.research_facts import is_financial
from app.services.research_score import ITEM_LABELS, SCORING_VERSION

router = APIRouter(prefix="/research", tags=["research"], dependencies=[Depends(get_current_user)])
admin_router = APIRouter(prefix="/admin/research", tags=["admin"], dependencies=[Depends(require_admin)])

MAX_BATCH = 50
ACTIVE = ("queued", "running")


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def _summary(r) -> dict:
    """r 可以是 ORM 对象，也可以是只查了 _SUMMARY_COLS 的行。"""
    return {
        "id": r.id,
        "code": r.code,
        "name": r.name,
        "industry": r.industry,
        "mode": r.mode,
        "grade": r.grade,
        "total_score": r.total_score,
        "coverage": r.coverage,
        "dims": {k: {"label": d["label"], "score": d["score"], "max": d["max"]} for k, d in (r.sub_scores or {}).items()},
        "red_flags": len(r.red_flags or []),
        "data_as_of": r.data_as_of,
        "scoring_version": r.scoring_version,
        "finished_at": _iso(r.finished_at),
    }


def _task(r) -> dict:
    """r 可以是 ORM 对象，也可以是只查了 _TASK_COLS 的行。"""
    return {
        "id": r.id,
        "code": r.code,
        "name": r.name,
        "mode": r.mode,
        "status": r.status,
        "progress": r.progress,
        "error": r.error,
        "grade": r.grade,
        "total_score": r.total_score,
        "created_at": _iso(r.created_at),
        "finished_at": _iso(r.finished_at),
    }


# ---------------------------------------------------------------- 只读


# 列表 / 任务表只取这些列。facts / sections / content_md 每份几十 KB，全市场五千多份合计两百多 MB，
# 整行 ORM 加载会把 API 进程撑到 OOM（2026-12 线上实际发生过），所以列表类接口一律按列查。
_SUMMARY_COLS = (
    ResearchReport.id, ResearchReport.code, ResearchReport.name, ResearchReport.industry, ResearchReport.mode,
    ResearchReport.grade, ResearchReport.total_score, ResearchReport.coverage, ResearchReport.sub_scores,
    ResearchReport.red_flags, ResearchReport.data_as_of, ResearchReport.scoring_version, ResearchReport.finished_at,
)
_TASK_COLS = (
    ResearchReport.id, ResearchReport.code, ResearchReport.name, ResearchReport.mode, ResearchReport.status,
    ResearchReport.progress, ResearchReport.error, ResearchReport.grade, ResearchReport.total_score,
    ResearchReport.created_at, ResearchReport.finished_at,
)


@router.get("")
def list_reports(db: Session = Depends(get_db)):
    """每只股票的当前报告（最新一条 done）。"""
    latest_ids = (
        select(func.max(ResearchReport.id)).where(ResearchReport.status == "done").group_by(ResearchReport.code)
    )
    updating = set(db.execute(select(ResearchReport.code).where(ResearchReport.status.in_(ACTIVE))).scalars())
    # 逐行迭代、不 .all()：sub_scores 解析完立刻压成摘要，不让五千份完整评分明细同时留在内存里
    result = db.execute(select(*_SUMMARY_COLS).where(ResearchReport.id.in_(latest_ids)))
    items = [_summary(r) | {"updating": r.code in updating} for r in result]
    items.sort(key=lambda x: x["total_score"] if x["total_score"] is not None else -1, reverse=True)
    return items


def _get_visible(db: Session, report_id: int, user: User) -> ResearchReport:
    r = db.get(ResearchReport, report_id)
    if r is None or (r.status != "done" and not user.is_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "研报不存在")
    return r


@router.get("/stock/{code}/history")
def stock_history(code: str, db: Session = Depends(get_db)):
    rows = db.execute(
        select(
            ResearchReport.id, ResearchReport.mode, ResearchReport.total_score, ResearchReport.grade,
            ResearchReport.data_as_of, ResearchReport.scoring_version, ResearchReport.finished_at,
        )
        .where(ResearchReport.code == code, ResearchReport.status == "done")
        .order_by(ResearchReport.id)
    ).all()
    return [
        {"id": r.id, "mode": r.mode, "total_score": r.total_score, "grade": r.grade, "data_as_of": r.data_as_of,
         "scoring_version": r.scoring_version, "finished_at": _iso(r.finished_at)}
        for r in rows
    ]


def _labeled(sub_scores: dict | None) -> dict | None:
    """早期报告里缺数据的计分项 label 存的是英文 key，读取时换成中文名。"""
    if not sub_scores:
        return sub_scores
    return {k: {**d, "items": [
        {**it, "label": ITEM_LABELS[it["key"]]}
        if it.get("key") in ITEM_LABELS and it.get("label") == it["key"] else it
        for it in d.get("items") or []
    ]} for k, d in sub_scores.items()}


@router.get("/{report_id}")
def get_report(report_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    r = _get_visible(db, report_id, user)
    updating = db.execute(
        select(func.count()).select_from(ResearchReport).where(
            ResearchReport.code == r.code, ResearchReport.status.in_(ACTIVE)
        )
    ).scalar()
    return _summary(r) | {
        "status": r.status,
        "updating": bool(updating),
        "sub_scores": _labeled(r.sub_scores),
        "red_flags": r.red_flags,
        "sections": r.sections,
        "facts": r.facts,
        "sources": r.sources,
        "llm_model": r.llm_model,
        "created_at": _iso(r.created_at),
    }


@router.get("/{report_id}/markdown", response_class=PlainTextResponse)
def get_markdown(report_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _get_visible(db, report_id, user).content_md


# ---------------------------------------------------------------- 管理


Mode = Literal["ai", "data"]


class GenerateIn(BaseModel):
    codes: list[str] = Field(min_length=1)
    force: bool = False
    mode: Mode = "ai"  # ai = 大模型版；data = 纯数据版（不调 LLM）


class GenerateAllIn(BaseModel):
    force: bool = False


def _cst_day_start() -> datetime:
    now_cst = datetime.now(timezone.utc) + timedelta(hours=8)
    return datetime(now_cst.year, now_cst.month, now_cst.day, tzinfo=timezone.utc) - timedelta(hours=8)


@admin_router.post("")
def generate(body: GenerateIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    codes: list[str] = []
    for raw in body.codes:
        for c in re.findall(r"\d{6}", raw):
            if c not in codes:
                codes.append(c)
    if not codes:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "没有识别到 6 位股票代码")
    if len(codes) > MAX_BATCH:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"单次最多提交 {MAX_BATCH} 只")

    day_start = _cst_day_start()
    results = []
    for code in codes:
        info = db.get(StockInfo, code)
        if info is None:
            results.append({"code": code, "ok": False, "reason": "代码不存在"})
            continue
        if is_financial(info.industry):
            results.append({"code": code, "name": info.name, "ok": False, "reason": "金融类暂不支持"})
            continue
        active = db.execute(
            select(func.count()).select_from(ResearchReport).where(
                ResearchReport.code == code, ResearchReport.status.in_(ACTIVE)
            )
        ).scalar()
        if active:
            results.append({"code": code, "name": info.name, "ok": False, "reason": "已在队列中"})
            continue
        if not body.force:
            today = db.execute(
                select(func.count()).select_from(ResearchReport).where(
                    ResearchReport.code == code,
                    ResearchReport.mode == body.mode,
                    ResearchReport.status == "done",
                    ResearchReport.scoring_version == SCORING_VERSION,
                    ResearchReport.created_at >= day_start,
                )
            ).scalar()
            if today:
                results.append({"code": code, "name": info.name, "ok": False, "reason": "今日已生成，可勾选强制重新生成"})
                continue
        r = ResearchReport(
            code=code, name=info.name, industry=info.industry, status="queued", mode=body.mode,
            created_by=admin.id, scoring_version=SCORING_VERSION,
        )
        db.add(r)
        db.flush()
        results.append({"code": code, "name": info.name, "ok": True, "id": r.id})
    db.commit()
    return results


@admin_router.post("/all")
def generate_all(body: GenerateAllIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """全市场纯数据版：在市、非金融的全部股票各排一条 data 任务。

    跳过：已在队列中的；今日已生成过纯数据版的（force 时不跳）；
    已有大模型版研报的——研报库展示每只股票最新一份，纯数据版不覆盖已有的 AI 研报，需要时单只重新生成。
    """
    stocks = db.execute(select(StockInfo.code, StockInfo.name, StockInfo.industry).where(StockInfo.listed())).all()
    active = set(db.execute(select(ResearchReport.code).where(ResearchReport.status.in_(ACTIVE))).scalars())
    has_ai = set(db.execute(
        select(ResearchReport.code).where(ResearchReport.status == "done", ResearchReport.mode == "ai")
    ).scalars())
    today: set[str] = set()
    if not body.force:
        today = set(db.execute(select(ResearchReport.code).where(
            ResearchReport.mode == "data",
            ResearchReport.status == "done",
            ResearchReport.scoring_version == SCORING_VERSION,
            ResearchReport.created_at >= _cst_day_start(),
        )).scalars())

    skipped: Counter[str] = Counter()
    queued = 0
    for code, name, industry in sorted(stocks):
        if is_financial(industry):
            skipped["金融类暂不支持"] += 1
        elif code in active:
            skipped["已在队列中"] += 1
        elif code in has_ai:
            skipped["已有大模型版研报"] += 1
        elif code in today:
            skipped["今日已生成"] += 1
        else:
            db.add(ResearchReport(
                code=code, name=name, industry=industry, status="queued", mode="data",
                created_by=admin.id, scoring_version=SCORING_VERSION,
            ))
            queued += 1
    db.commit()
    return {"queued": queued, "skipped": dict(skipped)}


@admin_router.get("/queue")
def queue_stats(db: Session = Depends(get_db)):
    """队列计数（任务列表只返回最近若干条，全市场批量时靠这个看总量）。"""
    rows = db.execute(
        select(ResearchReport.status, ResearchReport.mode, func.count())
        .where(ResearchReport.status.in_(ACTIVE))
        .group_by(ResearchReport.status, ResearchReport.mode)
    ).all()
    out = {"queued": {"ai": 0, "data": 0}, "running": 0}
    for st, mode, n in rows:
        if st == "running":
            out["running"] += n
        else:
            out["queued"][mode] = out["queued"].get(mode, 0) + n
    return out


@admin_router.delete("/queue")
def cancel_queued(mode: Mode, db: Session = Depends(get_db)):
    """撤销某一模式下全部排队中（未开始）的任务；运行中的不动。"""
    n = db.execute(
        sql_delete(ResearchReport).where(ResearchReport.status == "queued", ResearchReport.mode == mode)
    ).rowcount
    db.commit()
    return {"cancelled": n}


@admin_router.get("/tasks")
def list_tasks(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.execute(
        select(*_TASK_COLS).order_by(ResearchReport.id.desc()).limit(max(1, min(limit, 500)))
    ).all()
    return [_task(r) for r in rows]


@admin_router.post("/{report_id}/retry")
def retry(report_id: int, db: Session = Depends(get_db)):
    r = db.get(ResearchReport, report_id)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "任务不存在")
    if r.status != "failed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "只有失败的任务可以重试")
    r.status, r.progress, r.error, r.finished_at = "queued", "", None, None
    db.commit()
    return _task(r)


@admin_router.delete("/{report_id}")
def delete(report_id: int, db: Session = Depends(get_db)):
    r = db.get(ResearchReport, report_id)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "研报不存在")
    if r.status == "running":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "运行中的任务不能删除")
    db.delete(r)
    db.commit()
    return {"ok": True}
