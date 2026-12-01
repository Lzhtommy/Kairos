"""研报原始数据采集：akshare 各源 → records（list[dict]）→ research_raw_cache。

- 每个源独立 try，失败只记录、不中断流水线（缺失由评分层按「数据不足」处理）。
- 每次调用套线程超时：akshare 部分接口内部重试会挂好几分钟（财联社前车之鉴）。
- 抓取失败但有旧缓存时回退旧缓存，并在 sources 里标 stale。
- 东财系接口（zygc / news / research_report）按「可能不可用」设计，缺了不影响评分主干。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.models.research import ResearchRawCache
from app.services.research_annual import MAX_PAGES, extract_mdna, extract_quarterly, pick_report, read_until_mdna_end

logger = logging.getLogger("kairos.research")

CALL_TIMEOUT = 40  # 秒
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="research-fetch")


def sina_symbol(code: str) -> str:
    if code.startswith("6"):
        return f"sh{code}"
    if code.startswith(("4", "8", "9")):
        return f"bj{code}"
    return f"sz{code}"


def _ak():
    import akshare as ak  # noqa: PLC0415 — 可选依赖（requirements-data.txt）

    return ak


def _inst_reports(code: str) -> Any:
    # 没有任何研报的股票（小市值常见）东财返回空列表，akshare 在空表上取 infoCode 列抛 KeyError。
    # 这是「零覆盖」而不是源失败：按空结果处理，否则会被当成失败，还会累计熔断把整个源停掉。
    try:
        return _ak().stock_research_report_em(symbol=code)
    except KeyError as exc:
        if exc.args == ("infoCode",):
            return []
        raise


def _records(df: Any) -> list[dict]:
    if isinstance(df, list):
        return df
    # 经 pandas 自带 JSON 序列化：NaN → null、时间戳 → ISO 字符串，结果可直接进 JSON 列
    return json.loads(df.to_json(orient="records", force_ascii=False, date_format="iso"))


def _since(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8) - timedelta(days=days)).strftime("%Y%m%d")


def _today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y%m%d")


# source key → (label, 抓取函数, 缓存 TTL 小时)
SOURCES: dict[str, tuple[str, Callable[[str], Any], int]] = {
    "profile": ("巨潮资讯·公司概况", lambda c: _ak().stock_profile_cninfo(symbol=c), 24 * 30),
    "income": (
        "新浪财经·利润表",
        lambda c: _ak().stock_financial_report_sina(stock=sina_symbol(c), symbol="利润表"),
        24 * 7,
    ),
    "balance": (
        "新浪财经·资产负债表",
        lambda c: _ak().stock_financial_report_sina(stock=sina_symbol(c), symbol="资产负债表"),
        24 * 7,
    ),
    "cashflow": (
        "新浪财经·现金流量表",
        lambda c: _ak().stock_financial_report_sina(stock=sina_symbol(c), symbol="现金流量表"),
        24 * 7,
    ),
    "abstract_annual": (
        "同花顺·财务摘要（年度）",
        lambda c: _ak().stock_financial_abstract_ths(symbol=c, indicator="按年度"),
        24 * 7,
    ),
    "abstract_report": (
        "同花顺·财务摘要（报告期）",
        lambda c: _ak().stock_financial_abstract_ths(symbol=c, indicator="按报告期"),
        24 * 7,
    ),
    "dividend": ("巨潮资讯·分红", lambda c: _ak().stock_dividend_cninfo(symbol=c), 24 * 7),
    "zygc": ("东方财富·主营构成", lambda c: _ak().stock_zygc_em(symbol=sina_symbol(c).upper()), 24 * 7),
    "notices": (
        "巨潮资讯·公告",
        lambda c: _ak().stock_zh_a_disclosure_report_cninfo(
            symbol=c, market="沪深京", start_date=_since(180), end_date=_today()
        ),
        24,
    ),
    "news": ("东方财富·个股新闻", lambda c: _ak().stock_news_em(symbol=c), 6),
    "reports": ("东方财富·机构研报", _inst_reports, 24),
}


# 熔断：某个源连续失败 FAIL_STREAK 次（如东财整体封锁）就暂停调用 COOLDOWN，
# 免得全市场批量时每只股票都在它身上耗满 CALL_TIMEOUT
FAIL_STREAK = 5
COOLDOWN = timedelta(minutes=30)
_fail_streak: dict[str, int] = {}
_paused_until: dict[str, datetime] = {}


def _call_source(key: str, fn: Callable[[str], Any], code: str, now: datetime) -> tuple[list[dict] | None, str | None]:
    until = _paused_until.get(key)
    if until and now < until:
        return None, f"近期连续失败，暂停调用至 {(until + timedelta(hours=8)).strftime('%H:%M')}"
    try:
        records, err = _records(_pool.submit(fn, code).result(timeout=CALL_TIMEOUT)), None
    except FutureTimeout:
        records, err = None, f"超时（>{CALL_TIMEOUT}s）"
    except Exception as exc:  # noqa: BLE001 — 单源失败不中断
        records, err = None, f"{type(exc).__name__}: {str(exc)[:120]}"
    if records is not None:
        _fail_streak[key] = 0
        _paused_until.pop(key, None)
    else:
        _fail_streak[key] = _fail_streak.get(key, 0) + 1
        if _fail_streak[key] >= FAIL_STREAK:
            _paused_until[key], _fail_streak[key] = now + COOLDOWN, 0
            logger.warning("Research source %s failed %d times in a row, paused for %s", key, FAIL_STREAK, COOLDOWN)
    return records, err


def fetch_all(
    db: Session, code: str, progress: Callable[[str], None] | None = None, write_cache: bool = True
) -> tuple[dict, list]:
    """抓全部源。返回 (raw: {source: records|None}, sources: [{key,label,fetched_at,status,error?}])。

    write_cache=False：只读已有缓存，新抓的数据不落库（纯数据版全市场批量用）。"""
    raw: dict[str, list[dict] | None] = {}
    sources: list[dict] = []
    now = datetime.now(timezone.utc)
    for key, (label, fn, ttl_h) in SOURCES.items():
        if progress:
            progress(f"采集：{label}")
        cached = db.get(ResearchRawCache, (key, code))
        cached_at = _aware(cached.fetched_at) if cached else None
        if cached and cached_at and now - cached_at < timedelta(hours=ttl_h):
            raw[key] = cached.payload
            sources.append({"key": key, "label": label, "fetched_at": cached_at.isoformat(), "status": "cache"})
            continue
        records, err = _call_source(key, fn, code, now)
        if records is not None:
            if write_cache:
                if cached:
                    cached.payload, cached.fetched_at = records, now
                else:
                    db.add(ResearchRawCache(source=key, code=code, payload=records, fetched_at=now))
                db.commit()
            raw[key] = records
            sources.append({"key": key, "label": label, "fetched_at": now.isoformat(), "status": "ok"})
        elif cached:
            logger.info("Research source %s/%s failed (%s), using stale cache", key, code, err)
            raw[key] = cached.payload
            sources.append(
                {"key": key, "label": label, "fetched_at": cached_at.isoformat() if cached_at else None,
                 "status": "stale", "error": err}
            )
        else:
            logger.info("Research source %s/%s failed: %s", key, code, err)
            raw[key] = None
            sources.append({"key": key, "label": label, "fetched_at": None, "status": "failed", "error": err})
    return raw, sources


# ---------------------------------------------------------------- 定期报告（docs/RESEARCH-DESIGN.md §10）

PDF_TIMEOUT = 60  # 秒
PDF_MAX_BYTES = 60 * 1024 * 1024
REPORT_CATEGORY = {"annual": "年报", "semi": "半年报", "q1": "一季报", "q3": "三季报"}
REPORT_LABEL = {"annual": "年报", "semi": "半年报", "q1": "一季报", "q3": "三季报"}


def latest_report_meta(code: str, kind: str) -> dict | None:
    """该类定期报告最近一期的元信息（一次巨潮请求，不下载 PDF）；网络错误向上抛。"""
    df = _pool.submit(
        lambda: _ak().stock_zh_a_disclosure_report_cninfo(
            symbol=code, market="沪深京", category=REPORT_CATEGORY[kind],
            start_date=_since(730 if kind == "annual" else 400), end_date=_today(),
        )
    ).result(timeout=CALL_TIMEOUT)
    return pick_report(_records(df), kind)


def _download_pdf(url: str) -> bytes:
    import httpx  # noqa: PLC0415

    with httpx.stream("GET", url, timeout=PDF_TIMEOUT, follow_redirects=True) as r:
        r.raise_for_status()
        buf = bytearray()
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > PDF_MAX_BYTES:
                raise ValueError(f"PDF 超过 {PDF_MAX_BYTES // 1024 // 1024}MB")
    return bytes(buf)


def _pdf_section(data: bytes, kind: str) -> list[list] | None:
    """年报 / 半年报切 MD&A（读到第四节即停）；季报切「变动的情况、原因」（季报只有十几页，整本读）。"""
    import io  # noqa: PLC0415
    from itertools import islice  # noqa: PLC0415

    from pypdf import PdfReader  # noqa: PLC0415 — 可选依赖（requirements-data.txt）

    reader = PdfReader(io.BytesIO(data))
    texts = (p.extract_text() or "" for p in reader.pages)
    if kind in ("q1", "q3"):
        section = extract_quarterly(list(islice(texts, MAX_PAGES)))
    else:
        section = extract_mdna(read_until_mdna_end(texts))
    return [[no, text] for no, text in section] if section else None


def report_source(kind: str, meta: dict | None, status: str, fetched_at: datetime | None,
                  err: str | None = None) -> dict:
    out = {"key": kind, "label": f"巨潮资讯·{meta['title']}" if meta else f"巨潮资讯·{REPORT_LABEL[kind]}",
           "fetched_at": fetched_at.isoformat() if fetched_at else None, "status": status}
    if meta:
        out["url"] = meta["detail_url"]
    if err:
        out["error"] = err
    return out


def fetch_report_text(db: Session, code: str, kind: str, meta: dict | None,
                      progress: Callable[[str], None] | None = None) -> tuple[dict | None, dict]:
    """下载并切出一份定期报告的待读文本。返回 (payload: {report, pages: [[页码, 文本]]} | None, source)。

    缓存按 kind 每只股票一行（source=f"{kind}_mdna"）；公告 ID 与缓存一致就不再下载。
    meta 为 None 表示列表查询失败：有旧缓存回退旧缓存（stale），否则 failed。
    """
    cached = db.get(ResearchRawCache, (f"{kind}_mdna", code))
    now = datetime.now(timezone.utc)
    err = "公告列表查询失败"
    if meta is not None:
        if cached and (cached.payload or {}).get("report", {}).get("announcement_id") == meta["announcement_id"]:
            # 用新查到的 meta：早期缓存（仅年报）没有 kind / doc / period_end
            return {**cached.payload, "report": meta}, report_source(kind, meta, "cache", _aware(cached.fetched_at))
        try:
            if progress:
                progress(f"下载{REPORT_LABEL[kind]} PDF")
            data = _pool.submit(_download_pdf, meta["pdf_url"]).result(timeout=PDF_TIMEOUT + 10)
            if progress:
                progress(f"解析{REPORT_LABEL[kind]} PDF")
            pages = _pdf_section(data, kind)
            if pages is None:
                raise LookupError("未找到可读章节（可能是扫描版或格式不同）")
            payload = {"report": meta, "pages": pages}
            if cached:
                cached.payload, cached.fetched_at = payload, now
            else:
                db.add(ResearchRawCache(source=f"{kind}_mdna", code=code, payload=payload, fetched_at=now))
            db.commit()
            return payload, report_source(kind, meta, "ok", now)
        except FutureTimeout:
            err = "超时"
        except Exception as exc:  # noqa: BLE001 — 定期报告深读失败不影响报告主体
            err = f"{type(exc).__name__}: {str(exc)[:120]}"
    logger.info("Research %s report %s failed: %s", kind, code, err)
    if cached and cached.payload:
        return cached.payload, report_source(kind, cached.payload.get("report"), "stale",
                                             _aware(cached.fetched_at), err)
    return None, report_source(kind, meta, "failed", None, err)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
