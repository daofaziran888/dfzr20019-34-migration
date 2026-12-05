"""采集时刻时间口径核心：v2 带时区 RFC 3339 与旧版无时区本地时间的解析、换算。

设计原则（对应迁移需求）：

* v2 报文的采集时刻必须是带偏移的 RFC 3339，偏移本身就是“可追原时区”的依据；
* v1 旧字段只有本地墙钟时间，一律用“已登记设备所属时区”还原为绝对瞬间，
  绝不回退到服务器时区；
* 无法还原（设备未登记 / 时区无效 / 时间格式不可解析）时返回待核结果，
  由上层落 ``待核`` 状态，补足时区后可继续办理；
* 窗口边界以分析师给定的本地时间口径（或桥段登记设备时区）换算为绝对瞬间，
  跨日夜班窗口因此能正确覆盖午夜前后；旧口径复算则只按原始字面值比较。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc

# 常见旧版本地时间格式（无时区），按精度从高到低尝试。
_NAIVE_FORMATS = (
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
    "%Y/%m/%d %H:%M:%S.%f",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%dT%H:%M:%S",
    "%Y-%m-%d",
    "%Y/%m/%d",
)

# 从自由文本“时间窗口”里抽取日期时间 token（支持日期、空格/T 分隔、可选偏移）。
_DATETIME_TOKEN = re.compile(
    r"\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?)?"
)
_IANA_HINT = re.compile(r"((?:Asia|Europe|America|Africa|Australia|Pacific|Indian|Atlantic|Antarctic)/[A-Za-z_+\-]+)")
_OFFSET_HINT = re.compile(r"(?:UTC|GMT)\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?")


class TimeMigrationError(ValueError):
    """时间迁移领域错误基类，api 层映射为 4xx。"""

    status_code = 422


class InvalidTimezone(TimeMigrationError):
    status_code = 422


class UnparseableTime(TimeMigrationError):
    status_code = 422


class WindowBasisMissing(TimeMigrationError):
    """窗口边界是无时区本地时间，且桥段没有可沿用的登记时区。"""

    status_code = 422


@dataclass(frozen=True)
class ResolvedTime:
    """一条采集时刻还原后的结果。"""

    instant_utc: datetime          # 绝对瞬间（UTC，aware）
    local_wall: datetime            # 报文所表达的原始墙钟（naive）
    timezone_basis: str             # 原时区依据：IANA 名或固定偏移如 +08:00
    offset_minutes: int             # 原表示相对 UTC 的偏移分钟
    tz_source: str                 # payload_offset | device_registry | supplemented
    protocol: str                   # v1 | v2

    @property
    def instant_iso(self) -> str:
        return to_iso_utc(self.instant_utc)

    @property
    def local_iso(self) -> str:
        return self.local_wall.isoformat(sep=" ")


@dataclass(frozen=True)
class WindowBounds:
    """归集窗口的两种表达：绝对边界 + 原始本地墙钟边界。"""

    start_utc: datetime
    end_utc: datetime
    start_wall: datetime           # naive，窗口起点本地字面值
    end_wall: datetime             # naive，窗口终点本地字面值
    timezone_basis: str | None     # 窗口采用的时区依据
    caliber: str                   # v2（绝对瞬间口径）| legacy（原始字面值口径）

    def contains(self, instant_utc: datetime) -> bool:
        return self.start_utc <= instant_utc < self.end_utc


def to_iso_utc(dt: datetime) -> str:
    """统一输出带 Z 的 RFC 3339 UTC 表示。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def format_offset(dt: datetime) -> str:
    """把 aware 时间的偏移格式化为 ``+08:00``。"""
    offset = dt.utcoffset() or timedelta(0)
    total = int(offset.total_seconds()) // 60
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"{sign}{total // 60:02d}:{total % 60:02d}"


def zone_for(name: str) -> ZoneInfo:
    """按 IANA 名取时区；非法名抛 InvalidTimezone（绝不静默回退服务器时区）。"""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidTimezone(f"无法识别的设备时区：{name!r}（应为 IANA 时区，如 Asia/Shanghai）") from exc


def parse_rfc3339_aware(raw: str) -> datetime:
    """解析带时区偏移的 RFC 3339；naive 或不可解析都抛错。"""
    if not isinstance(raw, str) or not raw.strip():
        raise UnparseableTime("采集时刻为空，无法按 RFC 3339 解析")
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    elif " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise UnparseableTime(f"不是合法的 RFC 3339 时间：{raw!r}") from exc
    if dt.tzinfo is None:
        raise UnparseableTime(
            f"v2 协议要求带时区的 RFC 3339 时间，收到无时区值：{raw!r}"
        )
    return dt


def parse_naive_wall(raw: str) -> datetime:
    """解析旧版无时区本地时间，返回 naive datetime；无法解析抛 UnparseableTime。"""
    if not isinstance(raw, str) or not raw.strip():
        raise UnparseableTime("采集时刻为空，无法解析本地时间")
    text = raw.strip()
    for fmt in _NAIVE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    # 兜底：fromisoformat（例如带 T 的其它写法），且必须是 naive。
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise UnparseableTime(f"无法解析的本地时间格式：{raw!r}") from exc
    if dt.tzinfo is not None:
        # 带偏移的值不属于“旧版无时区字段”，交调用方按 v2 处理。
        raise UnparseableTime(f"期望无时区本地时间，实际带偏移：{raw!r}")
    return dt


def has_explicit_offset(raw: str) -> bool:
    """粗判时间字符串是否自带时区偏移（用于 auto 协议分流）。"""
    if not isinstance(raw, str):
        return False
    text = raw.strip()
    return text.endswith(("Z", "z")) or bool(
        re.search(r"[+-]\d{2}:?\d{2}$", text)
    )


def resolve_v2(raw: str) -> ResolvedTime:
    """v2 报文：偏移即原时区依据，直接换算绝对瞬间。"""
    dt = parse_rfc3339_aware(raw)
    offset_minutes = int((dt.utcoffset() or timedelta(0)).total_seconds() // 60)
    return ResolvedTime(
        instant_utc=dt.astimezone(UTC),
        local_wall=dt.replace(tzinfo=None),
        timezone_basis=format_offset(dt),
        offset_minutes=offset_minutes,
        tz_source="payload_offset",
        protocol="v2",
    )


def resolve_naive_with_device(raw: str, timezone_name: str, *, source: str = "device_registry") -> ResolvedTime:
    """旧版本地时间 + 已登记设备时区 → 绝对瞬间。"""
    wall = parse_naive_wall(raw)
    tz = zone_for(timezone_name)
    aware = wall.replace(tzinfo=tz)
    offset = aware.utcoffset() or timedelta(0)
    return ResolvedTime(
        instant_utc=aware.astimezone(UTC),
        local_wall=wall,
        timezone_basis=timezone_name,
        offset_minutes=int(offset.total_seconds() // 60),
        tz_source=source,
        protocol="v1",
    )


def resolve_report_time(
    raw: str,
    protocol: str,
    device_timezone: str | None,
) -> tuple[ResolvedTime | None, str | None]:
    """统一解析入口。

    返回 ``(ResolvedTime | None, pending_reason | None)``：
    能还原时返回结果；缺少设备时区等可补全条件时返回 ``(None, 原因)``，
    由上层置为待核。格式本身非法则抛 UnparseableTime（v2 契约错误）。
    """
    protocol = (protocol or "auto").lower()
    if protocol == "v2" or (protocol == "auto" and has_explicit_offset(raw)):
        return resolve_v2(raw), None
    if protocol == "v1":
        wall = parse_naive_wall(raw)  # 格式非法直接抛错，由迁移批次记为待核
        if not device_timezone:
            return None, "旧报文只有本地时间，但设备未登记所属时区"
        try:
            resolved = resolve_naive_with_device(raw, device_timezone)
        except InvalidTimezone:
            return None, f"设备登记时区无效：{device_timezone}"
        return resolved, None
    # auto 且无时区偏移：按旧版本地时间处理。
    wall = parse_naive_wall(raw)
    if not device_timezone:
        return None, "旧报文只有本地时间，但设备未登记所属时区"
    try:
        resolved = resolve_naive_with_device(raw, device_timezone)
    except InvalidTimezone:
        return None, f"设备登记时区无效：{device_timezone}"
    return resolved, None


def extract_window_text(text: str) -> tuple[str | None, str | None, str | None]:
    """从自由文本窗口描述中抽取 ``(起点token, 终点token, 时区提示)``。

    支持 ``2026-12-04 20:00~2026-12-05 08:00``、
    ``2026-12-04T20:00/2026-12-05T08:00``、JSON 片段等写法。
    """
    if not isinstance(text, str) or not text.strip():
        return None, None, None
    candidate = text.strip()
    # 允许 analysts 直接贴 JSON：{"start": "...", "end": "...", "timezone": "..."}
    if candidate.startswith("{"):
        import json

        try:
            data = json.loads(candidate)
        except ValueError:
            data = None
        if isinstance(data, dict):
            start = data.get("start") or data.get("window_start") or data.get("开始")
            end = data.get("end") or data.get("window_end") or data.get("结束")
            tz = data.get("timezone") or data.get("tz") or data.get("时区")
            if start:
                return str(start), (str(end) if end else None), (str(tz) if tz else None)
    tokens = _DATETIME_TOKEN.findall(candidate)
    hint = None
    iana = _IANA_HINT.search(candidate)
    if iana:
        hint = iana.group(1)
    else:
        off = _OFFSET_HINT.search(candidate)
        if off:
            sign, hours, minutes = off.group(1), int(off.group(2)), int(off.group(3) or 0)
            hint = f"{sign}{hours:02d}:{minutes:02d}"
    if not tokens:
        return None, None, hint
    start = tokens[0].strip()
    end = tokens[1].strip() if len(tokens) > 1 else None
    return start, end, hint


def _bound_to_aware(raw: str, tz_name: str | None) -> tuple[datetime, datetime, str | None]:
    """把单个窗口边界变成 aware UTC 与 naive 墙钟；返回 (utc, wall_naive, basis)。"""
    text = raw.strip()
    if has_explicit_offset(text):
        dt = parse_rfc3339_aware(text)
        return dt.astimezone(UTC), dt.replace(tzinfo=None), format_offset(dt)
    wall = parse_naive_wall(text)
    # 纯日期按当天 00:00 处理。
    if tz_name:
        tz = zone_for(tz_name)
        aware = wall.replace(tzinfo=tz)
        return aware.astimezone(UTC), wall, tz_name
    raise WindowBasisMissing(
        f"窗口边界 {raw!r} 是无时区本地时间，需要指定时区或在桥段登记设备时区"
    )


def build_window(
    start_raw: str,
    end_raw: str | None,
    timezone: str | None = None,
    *,
    caliber: str = "v2",
) -> WindowBounds:
    """构造窗口。终点缺省时：起点为纯日期则取次日 00:00，否则取起点后 8 小时（夜班常见）。"""
    start_utc, start_wall, basis = _bound_to_aware(start_raw, timezone)
    if end_raw:
        end_utc, end_wall, end_basis = _bound_to_aware(end_raw, timezone)
        if basis is None:
            basis = end_basis
    else:
        if start_wall.hour == 0 and start_wall.minute == 0 and start_wall.second == 0:
            end_wall = start_wall + timedelta(days=1)
        else:
            end_wall = start_wall + timedelta(hours=8)
        end_utc = end_wall.replace(tzinfo=ZoneInfo(timezone)) if timezone else start_utc + timedelta(hours=8)
        basis = timezone or basis
    if caliber == "legacy":
        # 旧口径：边界只保留原始 naive 字面值，比较时不做时区换算。
        return WindowBounds(
            start_utc=start_utc,
            end_utc=end_utc,
            start_wall=start_wall,
            end_wall=end_wall,
            timezone_basis=timezone,
            caliber="legacy",
        )
    return WindowBounds(
        start_utc=start_utc,
        end_utc=end_utc,
        start_wall=start_wall,
        end_wall=end_wall,
        timezone_basis=basis,
        caliber="v2",
    )


def build_legacy_naive_window(start_raw: str, end_raw: str | None) -> tuple[datetime, datetime]:
    """旧口径复算用：把窗口边界解析为 naive 墙钟区间（不引入任何时区）。"""
    start_wall = parse_naive_wall(start_raw)
    if end_raw:
        end_wall = parse_naive_wall(end_raw)
    elif start_wall.hour == 0 and start_wall.minute == 0 and start_wall.second == 0:
        end_wall = start_wall + timedelta(days=1)
    else:
        end_wall = start_wall + timedelta(hours=8)
    return start_wall, end_wall


def dedup_key(device_id: str, sensor_id: str | None, instant_utc_iso: str) -> str:
    """同一设备（及测点）+ 同一采样瞬间的身份键；旧新两种表示归并到同一键。"""
    return f"{device_id}\x00{sensor_id or ''}\x00{instant_utc_iso}"
