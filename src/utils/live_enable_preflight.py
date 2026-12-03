"""Live-enable preflight that gates real-money trading paths."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

from src.config.settings import settings
from src.jobs.weather_scan_readiness import evaluate_weather_scan_live_readiness
from src.utils.rollout_readiness import (
    DEFAULT_CALIBRATION_LIMIT,
    DEFAULT_RECENT_DAYS,
    build_rollout_readiness_report,
)


BLOCK = "block"
WARN = "warn"
INFO = "info"


class LiveEnablePreflightError(RuntimeError):
    """Raised when a live order path is closed by the preflight."""

    def __init__(self, report: "LiveEnablePreflightReport") -> None:
        self.report = report
        super().__init__(
            "Live-enable preflight failed closed: " + "; ".join(report.blocking_reasons[:5])
        )


@dataclass(frozen=True)
class LiveEnablePreflightFinding:
    name: str
    passed: bool
    severity: str
    detail: str


@dataclass(frozen=True)
class LiveEnablePreflightReport:
    generated_at: str
    live_trading_enabled: bool
    weather_scan_live: bool
    live_order_requested: bool
    weather_ready: bool
    rollout_ready: bool
    ready: bool
    action: str
    findings: List[LiveEnablePreflightFinding]
    blocking_reasons: List[str]
    warning_reasons: List[str]
    weather_report: Dict[str, Any]
    rollout_report: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _env_bool(name: str) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None:
        return False
    return raw_value.strip().lower() in {"1", "true", "yes", "on"}


def _settings_section(settings_obj: Any | None, name: str) -> Any:
    root = settings_obj if settings_obj is not None else settings
    return getattr(root, name, None)


def _live_flag_state(settings_obj: Any | None = None) -> bool:
    trading = _settings_section(settings_obj, "trading")
    return bool(getattr(trading, "live_trading_enabled", False)) or _env_bool(
        "LIVE_TRADING_ENABLED"
    )


def _weather_live_flag_state(settings_obj: Any | None = None) -> bool:
    weather = _settings_section(settings_obj, "weather")
    return bool(getattr(weather, "scan_live", False)) or _env_bool("WEATHER_SCAN_LIVE")


def live_enable_preflight_flags_set(settings_obj: Any | None = None) -> bool:
    """Return True when any live-enable flag is currently active."""

    return _live_flag_state(settings_obj) or _weather_live_flag_state(settings_obj)


def _weather_findings(weather_report: Any) -> List[LiveEnablePreflightFinding]:
    findings: List[LiveEnablePreflightFinding] = []
    checks = list(getattr(weather_report, "checks", []) or [])
    if bool(getattr(weather_report, "ready", False)):
        findings.append(
            LiveEnablePreflightFinding(
                name="weather_scan_readiness",
                passed=True,
                severity=INFO,
                detail="weather-scan-readiness report is passing",
            )
        )
        return findings

    if not checks:
        return [
            LiveEnablePreflightFinding(
                name="weather_scan_readiness",
                passed=False,
                severity=BLOCK,
                detail="weather-scan-readiness report did not expose passing checks",
            )
        ]

    for check in checks:
        if bool(getattr(check, "passed", False)):
            continue
        observed = getattr(check, "observed", "n/a")
        threshold = getattr(check, "threshold", "n/a")
        detail = getattr(check, "detail", "")
        findings.append(
            LiveEnablePreflightFinding(
                name=f"weather_scan.{getattr(check, 'name', 'unknown')}",
                passed=False,
                severity=BLOCK,
                detail=f"{detail}; observed={observed}; threshold={threshold}",
            )
        )
    return findings


def _flag_lookup(flags: Sequence[Mapping[str, Any]]) -> Dict[str, Mapping[str, Any]]:
    return {str(flag.get("name") or ""): flag for flag in flags}


def _rollout_findings(report: Mapping[str, Any]) -> List[LiveEnablePreflightFinding]:
    findings: List[LiveEnablePreflightFinding] = []
    market_prior = report.get("market_prior", {}) or {}
    calibration = report.get("calibration", {}) or {}
    shadow = report.get("shadow_drift", {}) or {}
    flags = _flag_lookup(report.get("flags", []) or [])

    market_prior_status = str(market_prior.get("status") or "unknown")
    if bool(market_prior.get("fail_closed")) or market_prior_status == "fail_closed":
        findings.append(
            LiveEnablePreflightFinding(
                name="rollout.market_prior",
                passed=False,
                severity=BLOCK,
                detail=str(market_prior.get("reason") or "market-prior calibration is fail-closed"),
            )
        )
    elif not bool(market_prior.get("enabled", True)):
        findings.append(
            LiveEnablePreflightFinding(
                name="rollout.market_prior",
                passed=True,
                severity=WARN,
                detail=str(market_prior.get("reason") or "market-prior calibration is disabled"),
            )
        )

    shadow_status = str(shadow.get("status") or "unknown")
    if shadow.get("current_halt"):
        findings.append(
            LiveEnablePreflightFinding(
                name="rollout.shadow_drift_halt",
                passed=False,
                severity=BLOCK,
                detail="current shadow-drift halt is active",
            )
        )
    elif shadow_status == "breach":
        findings.append(
            LiveEnablePreflightFinding(
                name="rollout.shadow_drift",
                passed=False,
                severity=BLOCK,
                detail=str(shadow.get("reason") or "shadow drift breached thresholds"),
            )
        )
    elif bool(shadow.get("enabled")) and shadow_status in {
        "no_recent_shadow_orders",
        "insufficient_matched_entries",
    }:
        findings.append(
            LiveEnablePreflightFinding(
                name="rollout.shadow_drift",
                passed=True,
                severity=WARN,
                detail=str(shadow.get("reason") or shadow_status),
            )
        )

    calibration_status = str(calibration.get("status") or "unknown")
    if calibration_status in {"disabled", "neutral_not_enough_samples"}:
        findings.append(
            LiveEnablePreflightFinding(
                name="rollout.calibration",
                passed=True,
                severity=WARN,
                detail=str(calibration.get("reason") or calibration_status),
            )
        )

    for flag_name in ("DECIDE_USE_CANONICAL_GATE", "CROSS_MARKET_POOL_ENABLED"):
        flag = flags.get(flag_name)
        if flag is not None and not bool(flag.get("value")):
            findings.append(
                LiveEnablePreflightFinding(
                    name=f"rollout.flag.{flag_name}",
                    passed=True,
                    severity=WARN,
                    detail=str(flag.get("detail") or f"{flag_name} is off"),
                )
            )

    if not findings:
        findings.append(
            LiveEnablePreflightFinding(
                name="rollout_readiness",
                passed=True,
                severity=INFO,
                detail="rollout-readiness report has no blocking findings",
            )
        )
    return findings


async def evaluate_live_enable_preflight(
    *,
    db_manager: Any | None = None,
    settings_obj: Any | None = None,
    live_order_requested: bool = False,
    refresh_calibration: bool = True,
    rollout_recent_days: int = DEFAULT_RECENT_DAYS,
    rollout_calibration_limit: int = DEFAULT_CALIBRATION_LIMIT,
) -> LiveEnablePreflightReport:
    """Evaluate both readiness reports and return one live-enable decision."""

    from src.utils.database import DatabaseManager

    owns_db = db_manager is None
    db_manager = db_manager or DatabaseManager()
    initialize = getattr(db_manager, "initialize", None)
    if callable(initialize):
        await initialize()

    weather_report = await evaluate_weather_scan_live_readiness(
        db_manager=db_manager,
        refresh_calibration=refresh_calibration,
    )
    rollout_report = await build_rollout_readiness_report(
        db_manager,
        settings_obj=settings_obj,
        strategy="live_trade",
        recent_days=max(1, int(rollout_recent_days or DEFAULT_RECENT_DAYS)),
        calibration_limit=max(1, int(rollout_calibration_limit or DEFAULT_CALIBRATION_LIMIT)),
        refresh_calibration=False,
    )

    if owns_db:
        close = getattr(db_manager, "close", None)
        if callable(close):
            await close()

    findings = _weather_findings(weather_report) + _rollout_findings(rollout_report)
    blocking_reasons = [
        f"{finding.name}: {finding.detail}"
        for finding in findings
        if finding.severity == BLOCK and not finding.passed
    ]
    warning_reasons = [
        f"{finding.name}: {finding.detail}" for finding in findings if finding.severity == WARN
    ]
    weather_ready = bool(getattr(weather_report, "ready", False))
    rollout_ready = not any(
        finding.severity == BLOCK and not finding.passed
        for finding in _rollout_findings(rollout_report)
    )
    ready = weather_ready and rollout_ready
    live_trading_enabled = _live_flag_state(settings_obj)
    weather_scan_live = _weather_live_flag_state(settings_obj)

    if not ready and (live_order_requested or live_trading_enabled):
        action = "block"
    elif not ready or (weather_scan_live and warning_reasons):
        action = "warn"
    else:
        action = "pass"

    weather_dict = (
        weather_report.to_dict()
        if callable(getattr(weather_report, "to_dict", None))
        else dict(getattr(weather_report, "__dict__", {}))
    )
    return LiveEnablePreflightReport(
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        live_trading_enabled=live_trading_enabled,
        weather_scan_live=weather_scan_live,
        live_order_requested=bool(live_order_requested),
        weather_ready=weather_ready,
        rollout_ready=rollout_ready,
        ready=ready,
        action=action,
        findings=findings,
        blocking_reasons=blocking_reasons,
        warning_reasons=warning_reasons,
        weather_report=weather_dict,
        rollout_report=dict(rollout_report),
    )


async def ensure_live_enable_preflight_passes(
    *,
    db_manager: Any | None = None,
    settings_obj: Any | None = None,
    live_order_requested: bool = True,
    refresh_calibration: bool = False,
) -> LiveEnablePreflightReport:
    """Fail closed when a live order path is active and readiness is not passing."""

    report = await evaluate_live_enable_preflight(
        db_manager=db_manager,
        settings_obj=settings_obj,
        live_order_requested=live_order_requested,
        refresh_calibration=refresh_calibration,
    )
    if report.action == "block":
        raise LiveEnablePreflightError(report)
    return report


def render_live_enable_preflight_report(report: LiveEnablePreflightReport) -> str:
    """Render a prominent terminal report for operators."""

    if report.action == "block":
        title = "LIVE ENABLE PREFLIGHT FAILED CLOSED"
        lead = "NO LIVE ORDERS MAY BE PLACED UNTIL ALL BLOCKING FINDINGS PASS."
    elif report.action == "warn":
        title = "LIVE ENABLE PREFLIGHT WARNING"
        lead = "LIVE-RELATED FLAGS ARE SET OR READINESS IS NOT PASSING."
    else:
        title = "LIVE ENABLE PREFLIGHT PASSED"
        lead = "Both readiness reports are passing for live enablement."

    lines = [
        "!" * 96 if report.action in {"block", "warn"} else "=" * 96,
        f"  {title}",
        "!" * 96 if report.action in {"block", "warn"} else "=" * 96,
        f"  {lead}",
        (
            "  Flags: "
            f"LIVE_TRADING_ENABLED={report.live_trading_enabled} | "
            f"WEATHER_SCAN_LIVE={report.weather_scan_live} | "
            f"live_order_requested={report.live_order_requested}"
        ),
        (
            "  Reports: "
            f"weather-scan-readiness={'PASS' if report.weather_ready else 'FAIL'} | "
            f"rollout-readiness={'PASS' if report.rollout_ready else 'FAIL'}"
        ),
        "-" * 96,
        "  Findings:",
    ]
    for finding in report.findings:
        if finding.severity == INFO and report.action != "pass":
            continue
        status = "PASS" if finding.passed else "FAIL"
        lines.append(
            f"    [{finding.severity.upper():<5}] [{status}] "
            f"{finding.name:<38} {finding.detail}"
        )
    lines.append("!" * 96 if report.action in {"block", "warn"} else "=" * 96)
    return "\n".join(lines)
