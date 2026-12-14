"""APAP 一键离线回归门禁（无需启动游戏）。

检查项：
1. Python 语法编译检查（app_desktop.py, skibo, src, viewer）
2. 核心无游戏单元测试集（发现去重、平滑控高/缺帧恢复、共享配置契约、世界范围、偷蛋贼规划与服务、飞行控制、刷闪/扫描脉冲、站点绑定）
3. 轨迹连续性合成不变量检查（verified 与 estimated 交错不产生伪断线，切路线正常断段）
4. [仅本机] 真实巡航 checkpoint 数据回放不变量检查（存在本地 data 目录时自动运行，--ci 模式下跳过）

用法：
  python tools/offline_regression_gate.py          # 本机完整离线门禁
  python tools/offline_regression_gate.py --ci     # CI 门禁模式（跳过本地大体积回放数据）
"""

from __future__ import annotations

import argparse
import compileall
import io
import json
import sys
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SYNTAX_TARGETS = ("app_desktop.py", "skibo", "src", "viewer")

CORE_UNITTEST_MODULES = (
    "tests.test_region_merge_discovery",
    "tests.test_v81_smooth_frame_miss",
    "tests.test_v79_phase1_smooth_batch",
    "tests.test_shared_config_contracts",
    "tests.test_world_range",
    "tests.test_egg_thief_plan",
    "tests.test_egg_thief_service",
    "tests.test_v81_audit_p2_fixes",
    "tests.test_v82_flight_control_fixes",
    "tests.test_v81_combat_farm",
    "tests.test_v77_scan_pulse",
    "tests.test_site_binding",
)


def _check_python_syntax() -> tuple[bool, str]:
    failed: list[str] = []
    for rel in SYNTAX_TARGETS:
        target = REPO_ROOT / rel
        if not target.exists():
            failed.append(f"{rel} (missing)")
            continue
        if target.is_file():
            ok = compileall.compile_file(str(target), quiet=1)
        else:
            ok = compileall.compile_dir(str(target), quiet=1)
        if not ok:
            failed.append(rel)
    if failed:
        return False, f"语法编译失败: {', '.join(failed)}"
    return True, f"4 个核心入口/包编译通过 ({', '.join(SYNTAX_TARGETS)})"


def _check_core_unittests(verbose: bool = False) -> tuple[bool, str]:
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(list(CORE_UNITTEST_MODULES))
    stream = sys.stdout if verbose else io.StringIO()
    runner = unittest.TextTestRunner(stream=stream, verbosity=2 if verbose else 1)
    result = runner.run(suite)
    if not result.wasSuccessful():
        details = ""
        if not verbose and isinstance(stream, io.StringIO):
            tail = stream.getvalue().strip().splitlines()[-20:]
            details = "\n" + "\n".join(tail)
        return (
            False,
            f"运行 {result.testsRun} 项，失败 {len(result.failures)}，错误 {len(result.errors)}{details}",
        )
    return True, f"{len(CORE_UNITTEST_MODULES)} 个核心模块 / {result.testsRun} 项测试全部通过"


def _check_synthetic_trajectory_invariant() -> tuple[bool, str]:
    from viewer.data import display_trajectory

    records = [
        {"kind": "estimated", "map_id": "qs", "route_id": "r1", "segment_id": 0, "x": 100.0, "y": 100.0, "capture_timestamp": 1.0},
        {"kind": "verified", "map_id": "qs", "route_id": "r1", "segment_id": 0, "x": 102.0, "y": 100.0, "capture_timestamp": 1.2},
        {"kind": "estimated", "map_id": "qs", "route_id": "r1", "segment_id": 0, "x": 105.0, "y": 100.0, "capture_timestamp": 1.5},
        {"kind": "verified", "map_id": "qs", "route_id": "r1", "segment_id": 0, "x": 107.0, "y": 100.0, "capture_timestamp": 1.7},
        {"kind": "estimated", "map_id": "qs", "route_id": "r1", "segment_id": 0, "x": 110.0, "y": 100.0, "capture_timestamp": 2.0},
        {"kind": "estimated", "map_id": "qs", "route_id": "r2", "segment_id": 1, "x": 500.0, "y": 500.0, "capture_timestamp": 5.0},
        {"kind": "estimated", "map_id": "qs", "route_id": "r2", "segment_id": 1, "x": 505.0, "y": 500.0, "capture_timestamp": 5.5},
    ]
    pts = display_trajectory(records, "qs")
    est = [p for p in pts if p.get("kind") == "estimated"]
    breaks = [i for i, p in enumerate(est) if p.get("break_before")]
    # 第 0 点(r1 起点)和第 3 点(r2 起点)允许断段，r1 内部交错 verified 不得导致额外断线
    if len(est) != 5:
        return False, f"合成轨迹估算点数异常: expected 5, got {len(est)}"
    if any(idx in (1, 2, 4) for idx in breaks):
        return False, f"同路线交错 verified 引发了伪断线: break indices={breaks}"
    if 3 not in breaks:
        return False, f"跨路线切换未触发断段: break indices={breaks}"
    return True, "交错定位点连续性与跨路线断段不变量通过"


def _check_local_checkpoints(data_root: Path) -> tuple[bool | None, str]:
    cp_dir = data_root / "checkpoints" / "short_full_patrol"
    if not cp_dir.exists():
        return None, f"未检测到本地回放目录 ({cp_dir})，已跳过"

    summaries = sorted(
        cp_dir.glob("*/summary.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not summaries:
        return None, "本地 short_full_patrol 目录中无 summary.json，已跳过"

    from viewer.data import display_trajectory

    checked = 0
    for summary_path in summaries[:3]:
        raw = json.loads(summary_path.read_text(encoding="utf-8"))
        traj = raw.get("trajectory") or []
        if len(traj) < 20:
            continue
        map_id = str(raw.get("map_id") or (traj[0].get("map_id") if isinstance(traj[0], dict) else "") or "qs")
        pts = display_trajectory(traj, map_id)
        est = [p for p in pts if p.get("kind") == "estimated"]
        if not est:
            return False, f"{summary_path.parent.name}: display_trajectory 返回空 estimated 序列"
        routes = {p.get("route_id") for p in est if p.get("route_id")}
        est_breaks = sum(1 for p in est if p.get("break_before"))
        max_allowed_breaks = max(12, len(routes) * 4)
        if est_breaks > max_allowed_breaks:
            return (
                False,
                f"{summary_path.parent.name}: 红色覆盖轨迹疑似异常碎裂 "
                f"(routes={len(routes)}, breaks={est_breaks} > {max_allowed_breaks})",
            )
        checked += 1

    if checked == 0:
        return None, "本地最近 checkpoint 均无足够轨迹样本，已跳过"
    return True, f"已校验最近 {checked} 份真实巡航回放（轨迹连续性均正常）"


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="APAP 离线回归门禁")
    parser.add_argument("--ci", action="store_true", help="CI 模式：仅运行跨环境确定性检查")
    parser.add_argument(
        "--data-root",
        type=Path,
        default=REPO_ROOT.parent / "data",
        help="本地运行数据目录（默认 ../data）",
    )
    parser.add_argument("--verbose", action="store_true", help="输出详细单测日志")
    args = parser.parse_args(argv)

    checks: list[tuple[str, callable]] = [
        ("1. Python 语法编译检查", _check_python_syntax),
        ("2. 核心无游戏单元测试", lambda: _check_core_unittests(verbose=args.verbose)),
        ("3. 轨迹连续性合成不变量", _check_synthetic_trajectory_invariant),
    ]
    if not args.ci:
        checks.append(("4. 本地真实回放不变量", lambda: _check_local_checkpoints(args.data_root)))

    t_all = time.perf_counter()
    all_ok = True
    print("=== APAP Offline Regression Gate ===")
    for name, fn in checks:
        t0 = time.perf_counter()
        ok, msg = fn()
        dt = time.perf_counter() - t0
        if ok is None:
            status = "SKIP"
        elif ok:
            status = "PASS"
        else:
            status = "FAIL"
            all_ok = False
        print(f"[{status}] {name} ({dt:.2f}s) - {msg}")

    total_dt = time.perf_counter() - t_all
    print(f"=== Result: {'PASS' if all_ok else 'FAIL'} ({total_dt:.2f}s) ===")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
