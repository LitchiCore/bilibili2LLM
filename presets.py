"""Viewing presets, compact feed formatting, error recovery and next-action hints (stdlib only)."""
from typing import Literal

Preset = Literal["glance", "casual", "immersive", "study", "forensic"]
PRESETS = ("glance", "casual", "immersive", "study", "forensic")

PRESET_SPECS = {
    "analyze_bilibili": {
        "glance": dict(
            mode="adaptive", frames=4, layout="2x2", width=480,
            subtitles="platform", community="auto", danmaku_limit=12, danmaku_order="spread",
        ),
        "casual": dict(
            mode="adaptive", frames=8, layout="2x2", width=480,
            subtitles="auto", community="auto", danmaku_limit=20, danmaku_order="spread",
            include_audio=True,
        ),
        "immersive": dict(
            mode="adaptive", frames=12, layout="2x2", width=720,
            subtitles="auto", community="danmaku", danmaku_limit=40, danmaku_order="spread",
            include_audio=True,
        ),
        "study": dict(
            mode="adaptive", frames=16, layout="2x2", width=720,
            subtitles="auto", community="none", danmaku_order="spread",
        ),
        "forensic": dict(
            mode="sample", frames=32, layout="mixed", detail_frames=8, detail_fps=12,
            width=960, subtitles="ocr", community="none",
        ),
    },
    "read_bilibili_media": {
        "glance": dict(media="frames", seconds=15, sampling="adaptive", max_frames=4, width=320),
        "casual": dict(media="av", seconds=20, sampling="adaptive", max_frames=8, width=480),
        "immersive": dict(media="av", seconds=30, sampling="adaptive", max_frames=16, width=480),
        "study": dict(media="av", seconds=30, sampling="adaptive", max_frames=12, width=720),
        "forensic": dict(media="av", seconds=8, sampling="uniform", fps=2, max_frames=16, width=960),
    },
    "watch_next": {
        "glance": dict(seconds=30, frames=4, layout="2x2", width=480, subtitles="platform", danmaku=True, danmaku_limit=12),
        "casual": dict(seconds=25, frames=8, layout="2x2", width=480, subtitles="auto", danmaku=True, danmaku_limit=20, include_audio=True),
        "immersive": dict(seconds=30, frames=12, layout="single", width=720, subtitles="auto", danmaku=True, danmaku_limit=30, include_audio=True),
        "study": dict(seconds=60, frames=16, layout="2x2", width=720, subtitles="auto", danmaku=False),
        "forensic": dict(seconds=15, frames=16, layout="single", width=960, subtitles="ocr", danmaku=False),
    },
}

def apply_preset(tool: str, params: dict, explicit=None) -> dict:
    """Apply preset defaults for parameters not explicitly supplied by the caller."""
    result = dict(params)
    preset = result.get("preset")
    if preset is None:
        return result
    if preset not in PRESETS:
        raise ValueError(f"不支持的预设: {preset}")
    spec = PRESET_SPECS[tool][preset]
    given = set(explicit or ())
    explicit_fps = "fps" in given and (result.get("fps") or 0) > 0
    for key, val in spec.items():
        if key in given:
            continue
        if explicit_fps and key in ("mode", "sampling") and val == "adaptive":
            continue
        result[key] = val
    if tool == "analyze_bilibili" and preset in ("casual", "immersive"):
        if "end" not in given and not result.get("end"):
            result["end"] = float(result.get("start") or 0) + (25.0 if preset == "casual" else 30.0)
    return result

def format_duration(seconds) -> str:
    """Format seconds as M:SS or H:MM:SS. Pass through already-formatted strings."""
    if isinstance(seconds, str):
        return seconds
    if seconds is None or isinstance(seconds, bool):
        return ""
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return ""
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"

def format_views(count) -> str | None:
    """Format view counts compactly (e.g. 12.3万 / 1.2亿 / 850)."""
    if count is None or isinstance(count, bool):
        return None
    try:
        n = int(count)
    except (TypeError, ValueError):
        return None
    if n < 0:
        return None
    if n >= 100_000_000:
        val = n / 100_000_000
        return f"{val:.1f}亿" if val < 10 else f"{int(round(val))}亿"
    if n >= 10_000:
        val = n / 10_000
        return f"{val:.1f}万" if val < 100 else f"{int(round(val))}万"
    return str(n)

def compact_home_items(items, seen_map=None, include_cover_url: bool = False) -> list[dict]:
    """Return compact numbered home items without redundant URLs or empty fields."""
    seen_map = seen_map or {}
    out = []
    for idx, item in enumerate(items, 1):
        bv = item.get("bvid") or item.get("bv") or ""
        entry = {
            "n": idx,
            "bv": bv,
            "title": item.get("title") or "",
            "up": item.get("uploader") or item.get("up") or "",
            "dur": format_duration(item.get("duration") if "duration" in item else item.get("dur")),
        }
        views = item.get("views")
        if isinstance(views, str):
            entry["views"] = views
        else:
            fv = format_views(views)
            if fv is not None:
                entry["views"] = fv
        reason = item.get("reason")
        if reason:
            entry["reason"] = reason
        mark = seen_map.get(bv)
        if mark:
            if isinstance(mark, dict):
                if mark.get("seen"):
                    entry["seen"] = mark["seen"]
                if mark.get("pos") is not None:
                    entry["pos"] = round(float(mark["pos"]), 1)
                if mark.get("tags"):
                    entry["tags"] = list(mark["tags"])
                elif mark.get("origin"):
                    entry["origin"] = mark["origin"]
                if mark.get("note"):
                    entry["note"] = str(mark["note"])[:40]
            else:
                entry["seen"] = mark
        elif item.get("seen"):
            entry["seen"] = item["seen"]
            if item.get("pos") is not None:
                entry["pos"] = item["pos"]
            if item.get("tags"):
                entry["tags"] = list(item["tags"])
            elif item.get("origin"):
                entry["origin"] = item["origin"]
            if item.get("note"):
                entry["note"] = str(item["note"])[:40]
        if include_cover_url and item.get("cover_url"):
            entry["cover_url"] = item["cover_url"]
        out.append(entry)
    return out

RECOVERY_HINTS = {
    "login_required": "当前账号登录已失效，请重新扫码登录该账号后再试（不要索要密码或 Cookie）。",
    "account_mismatch": "登录身份与预期账号不一致，已中止读取。请核对账号并重新扫码。",
    "upstream_limited": "B 站触发限流或风控，请等待至少 15 秒后再试，避免连续并发请求。",
    "busy": "服务正忙，请按 retry_after_ms 等待后再试，避免并发重发相同请求。",
    "worker_unavailable": "媒体工作进程暂不可用，请稍等几秒后重试；持续失败请检查服务器 bilibili2LLM-media 服务。",
    "timeout": "读取超时，请缩短时间区间、降低帧数或分辨率，或关闭字幕/弹幕后重试。",
    "network": "连接 B 站失败，属临时网络波动，请稍后重试。",
    "permission_denied": "当前账号无权访问此内容（可能是私密/充电/大会员限定），可换公开内容或核对账号权限。",
    "not_found": "内容不存在或已删除，请核对 BV 号或动态链接。",
    "size_limit": "超出单次下载预算，请缩短时间范围或减少采样帧数。",
    "range_unavailable": "上游未提供可读取的 DASH 分段，可稍后重试，或先用 mode='info' 读取平台字幕。",
    "invalid_interval": "时间范围为空或超出片尾，请调整 start/end（end=0 表示到片尾）。",
    "invalid_link": "链接格式不支持。视频请传 BV 号或视频链接；动态请用 read_dynamic；首页编号请用 '#N'。",
    "invalid_part": "视频没有该分 P，请先查 video_metadata 确认分 P 数。",
    "invalid_home_index": "首页编号无效或暂无快照。请先调用 bilibili_home 刷新推荐，或确认编号在当前批次范围内。",
    "clip_limit": "单次音画读取最多 30 秒，请缩短 seconds 后按 next_start 续读。",
    "decode_failed": "媒体解码失败，请缩短时间区间或稍后重试。",
    "extract_failed": "视频信息提取失败，请核对链接、账号状态与平台可用性。",
    "insufficient_scope": "当前连接缺少 memory:write 权限，请在本人域名重新授权写入范围；只读工具可继续使用。",
    "video_stream": "视频流获取失败或超限，可稍后重试，或先读取音频/平台字幕。",
    "audio_stream": "音频获取或解码失败，可稍后重试或先看画面与字幕。不能据此推断原视频无声。",
    "csrf_failed": "助手账号 CSRF 校验失败，请重新扫码登录助手账号后再试。",
    "write_refused": "B 站拒绝了此次写入（可能触发内容审核、冷却、重复发送或等级限制），请检查内容和平台提示后再决定是否修改。",
    "write_ambiguous": "写入请求超时或连接中断，结果未知。请先到 B 站核实是否已发出，切勿盲目重发。",
    "invalid_proposal": "参数或目标内容无效，请检查 BV/分 P/时间点/评论 ID/收藏夹 ID 或草稿状态。",
    "owner_uid_missing": "未绑定账号持有人 UID，请在服务器设置 B2L_OWNER_UID 或重新扫码绑定助手账号。",
    "dm_partial": "视频卡片已发出，但附言发送失败。请仅补发文字附言（不要传 bv），避免重复发送卡片。",
    "coin_budget_exceeded": "已达到今日助手账号投币预算上限，如需调整请修改服务器 B2L_DAILY_COIN_LIMIT。",
    "draft_only_policy": "当前策略禁止直接执行该操作，请改传 draft=true 保存草稿供确认。",
}

DEFAULT_RETRY_MS = {
    "upstream_limited": 15000,
    "busy": 3000,
    "worker_unavailable": 3000,
    "timeout": 3000,
    "network": 3000,
}

def enrich_error(data: dict) -> dict:
    """Attach concise recovery guidance and retry_after_ms without altering existing error codes."""
    out = dict(data)
    code = out.get("error")
    if isinstance(code, str):
        if "recovery" not in out and code in RECOVERY_HINTS:
            out["recovery"] = RECOVERY_HINTS[code]
        if "retry_after_ms" not in out and code in DEFAULT_RETRY_MS:
            out["retry_after_ms"] = DEFAULT_RETRY_MS[code]
    return out

def build_next_actions(tool: str, data: dict, job=None) -> list[str]:
    """Return 1-3 short, non-prescriptive next actions based on actual output."""
    job = job or {}
    actions = []
    if tool == "bilibili_home":
        n = data.get("returned") or len(data.get("items") or [])
        if n:
            actions.append(f"点开观看：analyze_bilibili(video='#1'..'#{n}', preset='casual' 带原声 / 'glance' 速览)")
        if data.get("has_prev"):
            actions.append(f"返回上一批：bilibili_home(action='prev', batch_id={data['batch_id']})")
        if data.get("has_next"):
            actions.append(f"查看下一批快照：bilibili_home(action='next', batch_id={data['batch_id']})")
        actions.append("稍后再看/划走：video_shelf(action='save'|'skip', video='#N') · 换一批：bilibili_home(action='refresh')")
    elif tool in ("analyze_bilibili", "watch_next"):
        cont = data.get("continuation") or {}
        if cont.get("cursor") and not cont.get("finished"):
            actions.append(f"继续看：watch_next(cursor='{cont['cursor']}')")
        elif cont.get("finished") is False and cont.get("start") is not None:
            actions.append("继续看：watch_next()")
        if data.get("danmaku_hotspots"):
            top = data["danmaku_hotspots"][0]
            actions.append(f"跳去弹幕热点 {format_duration(top['t'])}：start={top['t']}")
        elif data.get("chapters") and len(data["chapters"]) > 1:
            actions.append("按 chapters 的 start 跳转到想看的章节")
        if job.get("preset") == "glance":
            actions.append("感兴趣可改用 preset='casual'/'immersive'，不感兴趣直接划走")
        elif data.get("subtitle_next_start") is not None:
            actions.append(f"续读字幕：mode='info', start={data['subtitle_next_start']}")
    elif tool == "read_bilibili_media":
        if data.get("audio_status")=="no_audio":
            return []
        if data.get("next_start") is not None:
            actions.append(f"续读音画：read_bilibili_media(bv='{data.get('bvid','')}', start={data['next_start']})")
        if data.get("audio_error"):
            actions.append("音轨失败时可改用 media='frames' 或 audio_features")
        elif data.get("range") and data.get("duration") and data["range"][1] < data["duration"]:
            actions.append(f"继续往后听看：start={data['range'][1]}")
    return actions[:3]
