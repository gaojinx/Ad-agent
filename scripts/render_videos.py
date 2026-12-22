"""批量渲染投流视频（CLI）：分镜 JSON → 渲染 → 校验 → manifest。

用法（在项目根目录执行）：
    .venv\\Scripts\\python.exe scripts\\render_videos.py
    .venv\\Scripts\\python.exe scripts\\render_videos.py config\\video_render\\storyboards\\demo_夏日新品投流.json
    .venv\\Scripts\\python.exe scripts\\render_videos.py --dir config\\video_render\\storyboards --workers 2
    .venv\\Scripts\\python.exe scripts\\render_videos.py --no-validate

退出码：0 全部渲染成功且校验通过；1 存在失败或校验未通过；2 参数 / 输入错误。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core import video_render  # noqa: E402


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="投流视频批量渲染：分镜 JSON → 渲染 → 校验")
    parser.add_argument("storyboards", nargs="*", help="分镜 JSON 文件（需位于 config/video_render 内）")
    parser.add_argument(
        "--dir",
        default="",
        help="分镜目录（默认 config/video_render/storyboards/）",
    )
    parser.add_argument("--output", default="", help="输出目录（默认 config/video_render/output/）")
    parser.add_argument("--workers", type=int, default=2, help="并发生成的分镜数量（1-4，默认 2）")
    parser.add_argument("--no-validate", action="store_true", help="只渲染，不做成片校验")
    return parser.parse_args(argv)


def _file_entries(paths: list[str]) -> list[dict]:
    entries: list[dict] = []
    root = video_render.RENDER_ROOT.resolve()
    for raw in paths:
        path = Path(raw).resolve()
        if root not in path.parents:
            raise video_render.VideoRenderError(
                f"分镜文件必须位于 config/video_render 内：{raw}"
            )
        if not path.is_file():
            raise video_render.VideoRenderError(f"分镜文件不存在：{raw}")
        entries.extend(video_render.load_storyboards_file(path))
    return entries


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        if args.storyboards:
            entries = _file_entries(args.storyboards)
        else:
            folder = video_render.resolve_storyboard_dir(args.dir)
            entries = video_render.load_storyboards_dir(folder)
        if not entries:
            print("没有找到可渲染的分镜 JSON，请检查 config/video_render/storyboards/")
            return 2
        output_dir = Path(args.output).resolve() if args.output else None
        manifest = video_render.render_batch(
            entries,
            output_dir=output_dir,
            max_workers=max(1, min(int(args.workers or 2), 4)),
            validate=not args.no_validate,
        )
    except video_render.VideoRenderError as exc:
        print(f"视频渲染失败：{exc}")
        return 2
    job_dir = (
        (output_dir if output_dir is not None else video_render.OUTPUT_DIR) / manifest["job_id"]
    )
    print(video_render.build_report(manifest))
    print(f"\nmanifest：{job_dir / 'manifest.json'}")
    summary = manifest.get("summary") or {}
    return 0 if int(summary.get("failed") or 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
