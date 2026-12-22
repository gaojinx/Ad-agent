"""视频交付包与修订源分镜：把渲染任务打成可直接交付/归档的 ZIP。

交付包内容：
- 成片/<成片文件>.mp4：校验通过或已产出的成片；
- 分镜/<名称>.json：可再次编辑/渲染的源分镜（优先读取渲染 sidecar 的 source，旧任务降级为公开分镜）；
- 字幕/<名称>.srt：按镜头时长与字幕/标题生成的字幕文件（无文案时跳过）；
- 清单.md：任务摘要、成片参数、校验项、广告法命中与镜头文案；
- manifest.json：移除本地绝对路径后的任务清单；
- 投放数据.csv（有投放数据时）：含自动计算的 CTR/CVR/CPC/CPA/ROI/CPM；
- 审片意见.md（有审片链接时）：审片链接、访问次数与评审意见。

所有打包文件写入任务输出目录下的临时 ZIP，由 HTTP 层响应完成后删除。
"""

from __future__ import annotations

import copy
import csv
import datetime as dt
import io
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from app.core import video_render, video_review, video_studio

_INVALID_NAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


class DeliveryError(Exception):
    """交付包 / 源分镜读取的业务错误（中文原因，HTTP 层转 400/404）。"""


def _safe_component(value: Any, fallback: str = "未命名") -> str:
    text = _INVALID_NAME_RE.sub("_", str(value or "")).strip(" .")
    text = re.sub(r"_+", "_", text)
    if not text:
        text = fallback
    return text[:80]


def _md_cell(value: Any) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ").strip()


def _format_size(size_bytes: Any) -> str:
    try:
        value = float(size_bytes or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value >= 1024 * 1024:
        return f"{value / 1024 / 1024:.2f} MB"
    return f"{value / 1024:.1f} KB"


def _srt_timestamp(seconds: float) -> str:
    total_ms = max(0, int(round(float(seconds or 0) * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def storyboard_to_srt(storyboard: Any) -> str:
    """把分镜的镜头字幕/标题按镜头时长转换为 SRT 字幕文本。"""
    if not isinstance(storyboard, dict):
        return ""
    scenes = storyboard.get("scenes") if isinstance(storyboard.get("scenes"), list) else []
    blocks: list[str] = []
    clock = 0.0
    index = 1
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        try:
            duration = max(0.0, float(scene.get("duration") or 0))
        except (TypeError, ValueError):
            duration = 0.0
        if duration <= 0:
            continue
        subtitle = str(scene.get("subtitle") or "").strip()
        title = str(scene.get("title") or "").strip()
        text = subtitle or title
        text = re.sub(r"\r\n?", "\n", text).strip()
        if text:
            blocks.append(
                f"{index}\n{_srt_timestamp(clock)} --> {_srt_timestamp(clock + duration)}\n{text}\n"
            )
            index += 1
        clock += duration
    return "\n".join(blocks)


def _item_storyboard_fallback(item: dict[str, Any]) -> dict[str, Any]:
    """旧任务没有 sidecar source 时，从公开分镜还原可编辑分镜（素材路径不可恢复时降级纯色）。"""
    public = item.get("storyboard") if isinstance(item.get("storyboard"), dict) else {}
    scenes: list[dict[str, Any]] = []
    for index, raw in enumerate(public.get("scenes") or []):
        if not isinstance(raw, dict):
            continue
        entry: dict[str, Any] = {
            "id": str(raw.get("id") or f"s{index + 1}"),
            "duration": raw.get("duration") or 2.5,
            "color": "#101828",
            "title": str(raw.get("title") or ""),
            "subtitle": str(raw.get("subtitle") or ""),
            "transition": str(raw.get("transition") or "none"),
        }
        if raw.get("voiceover"):
            entry["voiceover"] = str(raw.get("voiceover") or "")
        if raw.get("voice"):
            entry["voice"] = str(raw.get("voice") or "")
        scenes.append(entry)
    result: dict[str, Any] = {
        "version": 1,
        "name": str(public.get("name") or item.get("name") or "未命名分镜"),
        "width": public.get("width") or 1080,
        "height": public.get("height") or 1920,
        "fps": public.get("fps") or 30,
        "scenes": scenes,
    }
    tts = public.get("tts") if isinstance(public.get("tts"), dict) else {}
    if tts:
        result["tts"] = copy.deepcopy(tts)
    return result


def _resolve_item(manifest: dict[str, Any], file_name: str = "") -> dict[str, Any]:
    items = [
        item
        for item in (manifest.get("items") or [])
        if isinstance(item, dict) and item.get("file")
    ]
    if not items:
        raise DeliveryError("该渲染任务没有可读取的成片")
    target_name = str(file_name or "").strip()
    if not target_name:
        return items[0]
    target = next((item for item in items if str(item.get("file") or "") == target_name), None)
    if target is None:
        raise DeliveryError("成片文件不属于该渲染任务")
    return target


def _item_source(job_id: str, item: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """返回 (可编辑源分镜, 是否来自 sidecar source)。"""
    file_name = str(item.get("file") or "")
    folder = video_render.OUTPUT_DIR / str(job_id)
    sidecar = folder / f"{Path(file_name).stem}.render.json"
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    source = data.get("source") if isinstance(data, dict) else None
    if isinstance(source, dict) and source.get("scenes"):
        return copy.deepcopy(source), True
    return _item_storyboard_fallback(item), False


def editable_storyboard(job_id: str, file_name: str = "") -> dict[str, Any]:
    """读取渲染任务的源分镜，用于按审片意见修订后重新渲染。"""
    manifest = video_render.get_job(job_id)
    if manifest is None:
        raise DeliveryError(f"渲染任务不存在：{job_id}")
    item = _resolve_item(manifest, file_name)
    source, from_sidecar = _item_source(job_id, item)
    return {
        "job_id": str(manifest.get("job_id") or job_id),
        "file": str(item.get("file") or ""),
        "name": str(item.get("name") or source.get("name") or ""),
        "aspect": str(item.get("aspect") or ""),
        "from_sidecar": from_sidecar,
        "storyboard": source,
    }


def _sanitized_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    items = []
    for raw in manifest.get("items") or []:
        if not isinstance(raw, dict):
            continue
        item = copy.deepcopy(raw)
        item.pop("download_url", None)
        items.append(item)
    return {
        "job_id": str(manifest.get("job_id") or ""),
        "created_at": str(manifest.get("created_at") or ""),
        "schema_version": manifest.get("schema_version") or 1,
        "summary": manifest.get("summary") or {},
        "items": items,
    }


def _report_markdown(job_id: str, manifest: dict[str, Any], packed: list[dict[str, Any]]) -> str:
    summary = manifest.get("summary") or {}
    first_name = str((manifest.get("items") or [{}])[0].get("name") or job_id)
    lines = [
        f"# 视频交付包 · {first_name}",
        "",
        f"- 渲染任务：`{manifest.get('job_id') or job_id}`",
        f"- 创建时间：{manifest.get('created_at') or '—'}",
        f"- 打包时间：{dt.datetime.now().isoformat(timespec='seconds')}",
        f"- 成片结果：通过 {summary.get('ok', 0)} / 共 {summary.get('total', len(packed))} 条"
        + (f"，失败 {summary.get('failed')} 条" if summary.get("failed") else ""),
        "",
        "## 成片清单",
        "",
        "| # | 名称 | 画幅 | 分辨率 | 时长 | 体积 | 校验 | 口播镜数 | 文件 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for index, entry in enumerate(packed, start=1):
        item = entry["item"]
        render = item.get("render") if isinstance(item.get("render"), dict) else {}
        width = render.get("width") or "—"
        height = render.get("height") or "—"
        duration = render.get("target_duration")
        duration_text = f"{float(duration):.2f}s" if isinstance(duration, (int, float)) else "—"
        lines.append(
            "| {idx} | {name} | {aspect} | {width}×{height} | {duration} | {size} | {status} | {voice} | {file} |".format(
                idx=index,
                name=_md_cell(item.get("name") or entry["zip_name"]),
                aspect=_md_cell(item.get("aspect") or "—"),
                width=width,
                height=height,
                duration=duration_text,
                size=_format_size(render.get("size_bytes")),
                status="通过" if item.get("ok") else "未通过",
                voice=render.get("voiceover_count") or 0,
                file=_md_cell(entry["video_entry"]),
            )
        )
        if item.get("error"):
            lines.append(f"\n> 第 {index} 条提示：{_md_cell(item.get('error'))}")

    lines.extend(["", "## 分镜检查与镜头文案", ""])
    for index, entry in enumerate(packed, start=1):
        item = entry["item"]
        public = item.get("storyboard") if isinstance(item.get("storyboard"), dict) else {}
        lines.append(f"### {index}. {item.get('name') or entry['zip_name']}")
        lines.append("")
        lines.append(f"- 分镜文件：`{entry['storyboard_entry']}`")
        if entry.get("srt_entry"):
            lines.append(f"- 字幕文件：`{entry['srt_entry']}`")
        validation = item.get("validation") if isinstance(item.get("validation"), dict) else {}
        checks = validation.get("checks") or []
        passed_checks = sum(1 for check in checks if isinstance(check, dict) and check.get("ok"))
        lines.append(
            f"- 成片校验：{'通过' if validation.get('ok', item.get('ok')) else '未通过'}"
            + (f"（{passed_checks}/{len(checks)} 项通过）" if checks else "")
        )
        errors = [str(err) for err in (validation.get("errors") or []) if err]
        if errors:
            lines.append(f"- 校验错误：{'；'.join(errors[:3])}")
        hits = video_studio.scan_compliance(public)
        if hits:
            words = "、".join(sorted({str(hit.get("word") or "") for hit in hits if hit.get("word")}))
            lines.append(f"- 广告法高风险词：{words}（共 {len(hits)} 处）")
        else:
            lines.append("- 广告法高风险词：未命中")
        scenes = public.get("scenes") if isinstance(public.get("scenes"), list) else []
        if scenes:
            lines.append("- 镜头文案：")
            for scene_index, scene in enumerate(scenes, start=1):
                if not isinstance(scene, dict):
                    continue
                try:
                    seconds = float(scene.get("duration") or 0)
                except (TypeError, ValueError):
                    seconds = 0.0
                title = str(scene.get("title") or "").replace("\n", " / ")
                subtitle = str(scene.get("subtitle") or "").replace("\n", " / ")
                voiceover = str(scene.get("voiceover") or "").replace("\n", " / ")
                parts = [f"{seconds:.1f}s", title or "（无标题）"]
                if subtitle:
                    parts.append(f"字幕：{subtitle}")
                if voiceover:
                    parts.append(f"口播：{voiceover}")
                lines.append(f"  {scene_index}. " + " · ".join(parts))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _review_markdown(shares: list[dict[str, Any]]) -> str:
    lines = ["# 审片意见汇总", ""]
    for share in shares:
        state = "已撤销" if share.get("revoked") else ("已过期" if share.get("expired") else "有效")
        lines.append(f"## {share.get('title') or share.get('token')}")
        lines.append("")
        lines.append(
            f"- 状态：{state} · 查看 {share.get('views', 0)} 次 · 到期 {share.get('expires_at') or '—'}"
            + (" · 有访问密码" if share.get("protected") else "")
        )
        if share.get("note"):
            lines.append(f"- 审片说明：{str(share.get('note')).replace(chr(10), ' ')}")
        feedback = share.get("feedback") if isinstance(share.get("feedback"), list) else []
        if not feedback:
            lines.append("- 评审意见：暂无")
        else:
            lines.append("- 评审意见：")
            for fb in feedback:
                if not isinstance(fb, dict):
                    continue
                comment = str(fb.get("comment") or "").strip() or "（无补充说明）"
                lines.append(
                    f"  - {fb.get('reviewer') or '匿名'} · {fb.get('decision_label') or fb.get('decision') or '评论'}"
                    f" · {fb.get('created_at') or '—'}：{comment}"
                )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _performance_csv(records: list[dict[str, Any]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "渲染任务",
            "成片文件",
            "名称",
            "平台",
            "开始日期",
            "结束日期",
            "曝光",
            "点击",
            "转化",
            "消耗(元)",
            "成交金额(元)",
            "CTR",
            "CVR",
            "CPC(元)",
            "CPA(元)",
            "ROI",
            "CPM(元)",
            "备注",
        ]
    )
    for rec in records:
        metrics = rec.get("metrics") if isinstance(rec.get("metrics"), dict) else {}
        cpa = ""
        if metrics.get("cpa") is not None:
            cpa = f"{float(metrics.get('cpa') or 0):.4f}"
        writer.writerow(
            [
                rec.get("job_id") or "",
                rec.get("file") or "",
                rec.get("name") or "",
                rec.get("platform") or "",
                rec.get("date_start") or "",
                rec.get("date_end") or "",
                metrics.get("impressions", 0),
                metrics.get("clicks", 0),
                metrics.get("conversions", 0),
                f"{float(metrics.get('spend') or 0):.2f}",
                f"{float(metrics.get('revenue') or 0):.2f}",
                f"{float(metrics.get('ctr') or 0):.6f}",
                f"{float(metrics.get('cvr') or 0):.6f}",
                f"{float(metrics.get('cpc') or 0):.4f}",
                cpa,
                f"{float(metrics.get('roi') or 0):.4f}",
                f"{float(metrics.get('cpm') or 0):.4f}",
                rec.get("note") or "",
            ]
        )
    # 加 BOM 方便 Excel 直接打开中文列
    return buffer.getvalue().encode("utf-8-sig")


def build_delivery_package(job_id: str) -> dict[str, Any]:
    """生成任务交付 ZIP，返回 {path, filename, size_bytes, summary}；调用方负责删除临时文件。"""
    manifest = video_render.get_job(job_id)
    if manifest is None:
        raise DeliveryError(f"渲染任务不存在：{job_id}")
    folder = video_render.OUTPUT_DIR / str(job_id)
    if not folder.is_dir():
        raise DeliveryError(f"渲染任务目录不存在：{job_id}")

    packed: list[dict[str, Any]] = []
    used_arc: set[str] = set()

    def unique_arc(folder_name: str, raw_name: str, suffix: str) -> str:
        base = _safe_component(raw_name)
        candidate = f"{folder_name}/{base}{suffix}"
        counter = 2
        while candidate.lower() in used_arc:
            candidate = f"{folder_name}/{base}_{counter}{suffix}"
            counter += 1
        used_arc.add(candidate.lower())
        return candidate

    for raw_item in manifest.get("items") or []:
        if not isinstance(raw_item, dict) or not raw_item.get("file"):
            continue
        file_name = str(raw_item.get("file") or "")
        video_path = video_render.job_video_path(job_id, file_name)
        if video_path is None or not video_path.is_file():
            continue
        stem = Path(file_name).stem
        source, _from_sidecar = _item_source(job_id, raw_item)
        entry = {
            "item": raw_item,
            "video_path": video_path,
            "zip_name": stem,
            "video_entry": unique_arc("成片", stem, ".mp4"),
            "storyboard_entry": unique_arc("分镜", stem, ".json"),
            "srt_entry": "",
            "source": source,
        }
        srt = storyboard_to_srt(source)
        if srt:
            entry["srt_entry"] = unique_arc("字幕", stem, ".srt")
            entry["srt"] = srt
        packed.append(entry)

    if not packed:
        raise DeliveryError("该渲染任务暂无可打包的成片")

    shares = video_review.list_review_shares(job_id)
    reviewed_shares = [share for share in shares if share.get("feedback")]
    performance = video_review.list_performance(job_id).get("items") or []
    report_text = _report_markdown(job_id, manifest, packed)

    first_name = _safe_component((manifest.get("items") or [{}])[0].get("name") or job_id, fallback=job_id)
    download_name = f"{first_name}_交付包_{job_id}.zip"

    fd, temp_name = tempfile.mkstemp(prefix=".delivery_", suffix=".zip", dir=str(folder))
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("清单.md", report_text.encode("utf-8"))
            zf.writestr(
                "manifest.json",
                json.dumps(_sanitized_manifest(manifest), ensure_ascii=False, indent=2).encode("utf-8"),
            )
            for entry in packed:
                zf.write(entry["video_path"], entry["video_entry"], compress_type=zipfile.ZIP_STORED)
                zf.writestr(
                    entry["storyboard_entry"],
                    json.dumps(entry["source"], ensure_ascii=False, indent=2).encode("utf-8"),
                )
                if entry.get("srt_entry"):
                    zf.writestr(entry["srt_entry"], entry["srt"].encode("utf-8"))
            if performance:
                zf.writestr("投放数据.csv", _performance_csv(performance))
            if shares:
                zf.writestr("审片意见.md", _review_markdown(shares).encode("utf-8"))
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise

    return {
        "path": temp_path,
        "filename": download_name,
        "size_bytes": temp_path.stat().st_size,
        "summary": {
            "job_id": str(manifest.get("job_id") or job_id),
            "videos": len(packed),
            "storyboards": len(packed),
            "subtitles": sum(1 for entry in packed if entry.get("srt_entry")),
            "performance": len(performance),
            "reviews": len(shares),
            "feedback": sum(len(share.get("feedback") or []) for share in reviewed_shares),
        },
    }
