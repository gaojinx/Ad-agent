"""独立调度进程：与 Web 服务分开运行，Web 重启/升级不影响定时任务。

用法（仓库根目录执行）：
    python scripts/run_scheduler.py

配合环境变量 ``SCHEDULER_IN_WEB=false`` 使用（此时 Web 进程不再启动调度与文件夹监听）。
两个进程间通过 MySQL GET_LOCK("ad_agent_scheduler") 互斥：即使忘记关 Web 侧调度，
也只会有一个实例真正执行任务，不会重复推送。配置 REDIS_URL 时，Agent 并发槽位与
通知去重和 Web 进程共享同一份状态。
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


async def _main() -> None:
    from app.config import get_settings
    from app.core import context as context_store
    from app.core import folder_watch, scheduler, usage

    # 独立调度进程不经过 Web 的 lifespan：启动时补做轮次表结构检查，
    # 确保定时任务产生的回答也能写入追踪码与完整响应
    for ensure in (
        context_store.ensure_turn_request_id_column,
        context_store.ensure_turn_response_column,
    ):
        try:
            ensure()
        except Exception:  # 数据库异常不阻断调度进程启动
            pass

    settings = get_settings()
    if not settings.scheduler_in_web:
        logging.getLogger("ad_agent.scheduler_worker").info(
            "独立调度进程启动（Web 侧 SCHEDULER_IN_WEB=false）"
        )
    if scheduler.start():
        folder_watch.start()
    try:
        usage.prune_old_traces(settings.log_retention_days)
    except Exception:  # 清理失败不阻断启动
        pass

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):  # Windows 不支持
            pass
    try:
        await stop_event.wait()
    finally:
        folder_watch.stop()
        await scheduler.stop()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:  # pragma: no cover - Ctrl+C 正常退出
        pass


if __name__ == "__main__":
    main()
