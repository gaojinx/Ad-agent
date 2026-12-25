"""语义层加载器：从 config/semantic/*.yaml 读取声明式定义并校验。

- manifest.yaml：版本号 + 指标 + 维度 + 角色行级权限
- reports.yaml：报表目录（每张报表的骨架 / 维度 / 指标 / 默认输出 / 角色可见性）

加载即校验交叉引用（报表引用的指标/维度必须存在），坏定义在启动/首次调用时
立刻报错，而不是等查询打到数仓才失败。文件带 mtime 缓存，改 YAML 即时生效。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

from app.config import BASE_DIR, get_settings
from app.semantic.models import DimensionDef, MetricDef, ReportDef, RowFilter, SemanticManifest

logger = logging.getLogger(__name__)

_MANIFEST_CACHE: tuple[tuple[float, ...], SemanticManifest] | None = None


class SemanticConfigError(Exception):
    """语义层声明文件本身不合法（缺版本 / 交叉引用断裂 / YAML 解析失败）。"""


def _manifest_dir() -> Path:
    configured = str(get_settings().semantic_manifest_dir or "config/semantic")
    path = Path(configured)
    return path if path.is_absolute() else BASE_DIR / path


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise SemanticConfigError(f"语义层声明文件不存在：{path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SemanticConfigError(f"语义层 YAML 解析失败（{path.name}）：{exc}") from exc
    return data if isinstance(data, dict) else {}


def _load_metrics(raw: dict[str, Any]) -> dict[str, MetricDef]:
    metrics: dict[str, MetricDef] = {}
    for name, item in (raw.get("metrics") or {}).items():
        if not isinstance(item, dict):
            continue
        item = {"name": str(name), **item}
        metrics[str(name)] = MetricDef.model_validate(item)
    return metrics


def _load_dimensions(raw: dict[str, Any]) -> dict[str, DimensionDef]:
    dimensions: dict[str, DimensionDef] = {}
    for name, item in (raw.get("dimensions") or {}).items():
        if not isinstance(item, dict):
            continue
        item = {"name": str(name), **item}
        dimensions[str(name)] = DimensionDef.model_validate(item)
    return dimensions


def _load_reports(raw: dict[str, Any]) -> dict[str, ReportDef]:
    reports: dict[str, ReportDef] = {}
    for name, item in (raw.get("reports") or {}).items():
        if not isinstance(item, dict):
            continue
        item = {"name": str(name), **item}
        reports[str(name)] = ReportDef.model_validate(item)
    return reports


def _load_role_filters(raw: dict[str, Any]) -> dict[str, list[RowFilter]]:
    filters: dict[str, list[RowFilter]] = {}
    for role, items in (raw.get("role_filters") or {}).items():
        if not isinstance(items, list):
            continue
        parsed = [RowFilter.model_validate(item) for item in items if isinstance(item, dict)]
        if parsed:
            filters[str(role)] = parsed
    return filters


def _validate_cross_refs(manifest: SemanticManifest) -> None:
    problems: list[str] = []
    for report in manifest.reports.values():
        missing_metrics = [m for m in report.metrics if m not in manifest.metrics]
        if missing_metrics:
            problems.append(f"报表 {report.name} 引用了未定义指标：{missing_metrics}")
        missing_dims = [d for d in report.dimensions if d not in manifest.dimensions]
        if missing_dims:
            problems.append(f"报表 {report.name} 引用了未定义维度：{missing_dims}")
        defaults = report.default_metrics or report.metrics
        missing_default = [m for m in defaults if m not in report.metrics]
        if missing_default:
            problems.append(f"报表 {report.name} 默认指标不在可用列表：{missing_default}")
    for role, row_filters in manifest.role_filters.items():
        for item in row_filters:
            if item.dimension not in manifest.dimensions:
                problems.append(f"角色 {role} 行级过滤引用了未定义维度：{item.dimension}")
    if problems:
        raise SemanticConfigError("；".join(problems))


def _load_uncached(manifest_dir: Path) -> SemanticManifest:
    base = _read_yaml(manifest_dir / "manifest.yaml")
    reports_raw = _read_yaml(manifest_dir / "reports.yaml")

    version = base.get("version")
    if not isinstance(version, int) or version < 1:
        raise SemanticConfigError("manifest.yaml 缺少合法的 version（≥1 的整数）")

    manifest = SemanticManifest(
        version=version,
        updated=str(base.get("updated") or ""),
        metrics=_load_metrics(base),
        dimensions=_load_dimensions(base),
        reports=_load_reports(reports_raw),
        role_filters=_load_role_filters(base),
        roles=[str(item) for item in (base.get("roles") or []) if str(item).strip()]
        or ["analyst", "viewer", "agent"],
    )
    if not manifest.reports:
        raise SemanticConfigError("reports.yaml 未定义任何报表")
    _validate_cross_refs(manifest)
    return manifest


def load_manifest(*, refresh: bool = False) -> SemanticManifest:
    """加载语义层清单（按文件 mtime 缓存；refresh 强制重载）。"""
    global _MANIFEST_CACHE
    manifest_dir = _manifest_dir()
    files = [manifest_dir / "manifest.yaml", manifest_dir / "reports.yaml"]
    stamp = tuple(path.stat().st_mtime if path.exists() else -1.0 for path in files)
    if not refresh and _MANIFEST_CACHE and _MANIFEST_CACHE[0] == stamp:
        return _MANIFEST_CACHE[1]
    manifest = _load_uncached(manifest_dir)
    _MANIFEST_CACHE = (stamp, manifest)
    logger.info("语义层清单已加载：版本 %s，%d 张报表", manifest.version, len(manifest.reports))
    return manifest


def semantic_version() -> int:
    """当前语义层版本号（网关版本管理与审计用）。"""
    return load_manifest().version
