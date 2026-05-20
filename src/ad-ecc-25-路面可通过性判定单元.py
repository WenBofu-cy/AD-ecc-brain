#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-25
模块名称: 路面可通过性判定单元
所属分区: 八、乡村非铺装道路专项
核心职责: 基于 ECC-24 输出的非铺装道路场景识别报告中的路面物理特征（坑洼深度、涉水
          深度、泥泞深度、路面宽度、陡坡坡度等），结合车辆自身的几何尺寸与动力/制动
          性能参数，精确判定当前道路是否具备安全通行条件。对于不可通行的极端路况，输出
          明确的不可通行结论及绕行建议；对于可通行但需限制车速的路况，输出安全车速上限
          与制动预留距离系数。

依赖模块:
    ECC-24(非铺装道路场景识别单元，提供场景特征标签与路面物理参数),
    车辆出厂参数(编译期常量：轴距、轮距、离地间隙、车宽、最大爬坡度、最大涉水深度),
    ad-44(独立世界模型库，提供路面摩擦系数与可通过性标记)
被依赖模块:
    ECC-26(窄路会车策略单元，参考可通过性结论),
    ECC-27(坑洼障碍局部避让单元，参考坑洼深度与绕行建议),
    ECC-03(因果推理，参考车速上限与制动距离系数),
    ECC-04(心智模拟，参考可通过性约束)

安全约束:
  S-01: 任一不可通行条件被满足，须立即输出不可通行结论，不得给出可通行建议
  S-02: 临界值判定采用保守原则：路面宽度 = 车宽 + 0.5m 时保守判定为不可通过
  S-03: 不可通行结论须立即触发 ECC-02 的绕行规划或安全停车流程，不得延迟
  S-04: 安全车速上限与制动距离系数须基于路面摩擦系数的实测值或保守估算
  S-05: 车辆参数缺失时须使用最保守的默认值，确保安全优先
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class PassabilityState(Enum):
    NORMAL = "normal"
    CALCULATING = "calculating"
    IMPASSABLE = "impassable"
    PASSABLE = "passable"
    PAUSED = "paused"


class PassabilityConclusion(Enum):
    PASSABLE = "可通行"
    IMPASSABLE = "不可通行"
    PASSABLE_WITH_RESTRICTION = "仅限低速通行"


class ImpassableReason(Enum):
    MUD_DEPTH = "泥泞深度超标"
    WATER_DEPTH = "涉水深度超标"
    ROAD_WIDTH = "路面宽度不足"
    POTHOLE_DEPTH = "坑洼深度超标且无法避让"
    STRUCTURAL_DAMAGE = "结构性损坏"
    STEEP_SLOPE = "陡坡坡度超标"


class RoadSurface(Enum):
    FLAT_DIRT = "平整泥土路"
    GRAVEL = "碎石路面"
    WET_MUD = "湿滑泥土路"
    SAND = "沙土路面"
    RUTTED = "有明显车辙/坑洼"
    SHALLOW_WATER = "浅涉水"
    SNOW_COVERED = "积雪覆盖"


# ==================== 数据结构 ====================

@dataclass
class VehicleGeometry:
    wheelbase_m: float = 2.7
    track_width_m: float = 1.6
    vehicle_width_m: float = 1.85
    vehicle_length_m: float = 4.5
    ground_clearance_cm: float = 15.0
    max_fording_depth_cm: float = 30.0
    max_climb_grade_pct: float = 25.0


@dataclass
class DimensionJudgment:
    dimension_name: str = ""
    current_value: float = 0.0
    threshold: float = 0.0
    unit: str = ""
    passed: bool = True
    detail: str = ""


@dataclass
class PassabilityReport:
    timestamp: float = field(default_factory=time.time)
    conclusion: PassabilityConclusion = PassabilityConclusion.PASSABLE
    impassable_reasons: List[ImpassableReason] = field(default_factory=list)
    safe_speed_limit_kmh: Optional[float] = None
    braking_distance_factor: Optional[float] = None
    dimension_judgments: Dict[str, DimensionJudgment] = field(default_factory=dict)
    reroute_suggestion: str = ""


# ==================== 速度与制动系数映射 ====================

ROAD_SPEED_BRAKING_MAP = {
    RoadSurface.FLAT_DIRT: (40.0, 1.5),
    RoadSurface.GRAVEL: (25.0, 2.0),
    RoadSurface.WET_MUD: (15.0, 2.5),
    RoadSurface.SAND: (20.0, 2.0),
    RoadSurface.RUTTED: (10.0, 2.5),
    RoadSurface.SHALLOW_WATER: (10.0, 2.0),
    RoadSurface.SNOW_COVERED: (20.0, 2.5),
}


# ==================== 主类定义 ====================

class PassabilityJudgmentUnit:

    MUD_DEPTH_THRESHOLD_CM = 15.0
    POTHOLE_DEPTH_THRESHOLD_CM = 20.0
    MIN_WIDTH_MARGIN_M = 0.5
    MAX_CLIMB_GRADE_PCT = 25.0

    DEFAULT_GROUND_CLEARANCE_CM = 10.0
    DEFAULT_FORDING_DEPTH_CM = 20.0
    DEFAULT_CLIMB_GRADE_PCT = 20.0

    REPORT_INTERVAL_SEC = 5.0

    def __init__(self):
        self.module_id = "ad-ecc-25"
        self.module_name = "路面可通过性判定单元"
        self.version = "V1.0"

        self.state = PassabilityState.NORMAL
        self._vehicle_geo = VehicleGeometry()
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_unpaved_report = None
        self._query_friction_coefficient = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_unpaved_report_query(self, callback):
        self._query_unpaved_report = callback

    def set_friction_query(self, callback):
        self._query_friction_coefficient = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    def set_vehicle_geometry(self, geo: VehicleGeometry):
        self._vehicle_geo = geo

    # ========== 主判定入口 ==========
    def judge_passability(self) -> PassabilityReport:
        if self.state == PassabilityState.PAUSED:
            return self._build_conservative_report()

        self.state = PassabilityState.CALCULATING

        report_data = self._query_unpaved_report() if self._query_unpaved_report else {}
        if not report_data:
            self.state = PassabilityState.NORMAL
            return self._build_conservative_report()

        feature_details = report_data.get("feature_details", {})
        friction = self._query_friction_coefficient() if self._query_friction_coefficient else 0.5

        judgments: Dict[str, DimensionJudgment] = {}
        impassable_reasons: List[ImpassableReason] = []

        mud_result = self._judge_mud_depth(feature_details)
        judgments[ImpassableReason.MUD_DEPTH.value] = mud_result
        if not mud_result.passed:
            impassable_reasons.append(ImpassableReason.MUD_DEPTH)

        water_result = self._judge_water_depth(feature_details)
        judgments[ImpassableReason.WATER_DEPTH.value] = water_result
        if not water_result.passed:
            impassable_reasons.append(ImpassableReason.WATER_DEPTH)

        width_result = self._judge_road_width(feature_details)
        judgments[ImpassableReason.ROAD_WIDTH.value] = width_result
        if not width_result.passed:
            impassable_reasons.append(ImpassableReason.ROAD_WIDTH)

        pothole_result = self._judge_pothole_depth(feature_details)
        judgments[ImpassableReason.POTHOLE_DEPTH.value] = pothole_result
        if not pothole_result.passed:
            impassable_reasons.append(ImpassableReason.POTHOLE_DEPTH)

        structure_result = self._judge_structural_integrity(feature_details)
        judgments[ImpassableReason.STRUCTURAL_DAMAGE.value] = structure_result
        if not structure_result.passed:
            impassable_reasons.append(ImpassableReason.STRUCTURAL_DAMAGE)

        slope_result = self._judge_slope(feature_details)
        judgments[ImpassableReason.STEEP_SLOPE.value] = slope_result
        if not slope_result.passed:
            impassable_reasons.append(ImpassableReason.STEEP_SLOPE)

        if impassable_reasons:
            self.state = PassabilityState.IMPASSABLE
            conclusion = PassabilityConclusion.IMPASSABLE
            speed_limit = None
            braking_factor = None
            reroute = "建议更换路线，避免非铺装道路。若前后均无替代路线，触发安全停车等待。"
        else:
            self.state = PassabilityState.PASSABLE
            conclusion = PassabilityConclusion.PASSABLE
            surface = self._classify_surface(report_data, friction)
            speed_limit, braking_factor = ROAD_SPEED_BRAKING_MAP.get(surface, (30.0, 2.0))
            reroute = ""

        report = PassabilityReport(
            timestamp=time.time(),
            conclusion=conclusion,
            impassable_reasons=impassable_reasons,
            safe_speed_limit_kmh=speed_limit,
            braking_distance_factor=braking_factor,
            dimension_judgments=judgments,
            reroute_suggestion=reroute
        )

        if self._publish_to_bus:
            self._publish_to_bus("passability_report", report)
            if conclusion == PassabilityConclusion.IMPASSABLE:
                self._publish_to_bus("impassable_alert", {
                    "reasons": [r.value for r in impassable_reasons],
                    "reroute": reroute,
                    "judgments": {k: {"current": v.current_value, "threshold": v.threshold, "passed": v.passed} for k, v in judgments.items()}
                })

        if time.time() - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = time.time()
            if self._publish_to_bus:
                self._publish_to_bus("passability_status", {
                    "state": self.state.value,
                    "conclusion": conclusion.value
                })

        self.state = PassabilityState.NORMAL
        return report

    # ========== 逐项判定逻辑 ==========
    def _judge_mud_depth(self, features: Dict) -> DimensionJudgment:
        depth = features.get("F03", {}).get("pothole_depth_cm", 0.0)
        passed = depth <= self.MUD_DEPTH_THRESHOLD_CM
        return DimensionJudgment(
            dimension_name="泥泞深度",
            current_value=depth, threshold=self.MUD_DEPTH_THRESHOLD_CM,
            unit="cm", passed=passed,
            detail="通过" if passed else f"泥泞深度{depth}cm > {self.MUD_DEPTH_THRESHOLD_CM}cm，存在托底风险"
        )

    def _judge_water_depth(self, features: Dict) -> DimensionJudgment:
        depth = features.get("water_depth_cm", 0.0)
        threshold = self._vehicle_geo.max_fording_depth_cm or self.DEFAULT_FORDING_DEPTH_CM
        passed = depth <= threshold
        return DimensionJudgment(
            dimension_name="涉水深度",
            current_value=depth, threshold=threshold,
            unit="cm", passed=passed,
            detail="通过" if passed else f"涉水深度{depth}cm > {threshold}cm，可能损坏动力系统"
        )

    def _judge_road_width(self, features: Dict) -> DimensionJudgment:
        width = features.get("F04", {}).get("estimated_width_m", 5.0)
        min_required = self._vehicle_geo.vehicle_width_m + self.MIN_WIDTH_MARGIN_M
        passed = width > min_required
        return DimensionJudgment(
            dimension_name="路面宽度",
            current_value=width, threshold=min_required,
            unit="m", passed=passed,
            detail="通过" if passed else f"路面宽度{width}m ≤ {min_required}m（车宽+0.5m），不具备通过条件"
        )

    def _judge_pothole_depth(self, features: Dict) -> DimensionJudgment:
        depth = features.get("F03", {}).get("pothole_depth_cm", 0.0)
        width = features.get("F04", {}).get("estimated_width_m", 5.0)
        can_avoid = width > self._vehicle_geo.vehicle_width_m + 0.3
        if depth <= self.POTHOLE_DEPTH_THRESHOLD_CM or can_avoid:
            passed = True
            detail = "通过" if depth <= self.POTHOLE_DEPTH_THRESHOLD_CM else "坑洼深度超标但可局部避让"
        else:
            passed = False
            detail = f"坑洼深度{depth}cm > {self.POTHOLE_DEPTH_THRESHOLD_CM}cm且路面窄无法避让"
        return DimensionJudgment(
            dimension_name="坑洼深度",
            current_value=depth, threshold=self.POTHOLE_DEPTH_THRESHOLD_CM,
            unit="cm", passed=passed, detail=detail
        )

    def _judge_structural_integrity(self, features: Dict) -> DimensionJudgment:
        damaged = features.get("structural_damage", False)
        return DimensionJudgment(
            dimension_name="结构完整性",
            current_value=1.0 if damaged else 0.0, threshold=0.0,
            unit="", passed=not damaged,
            detail="通过" if not damaged else "桥梁/涵洞存在结构性损坏，存在坍塌风险"
        )

    def _judge_slope(self, features: Dict) -> DimensionJudgment:
        slope = features.get("slope_pct", 0.0)
        threshold = self._vehicle_geo.max_climb_grade_pct or self.DEFAULT_CLIMB_GRADE_PCT
        passed = slope <= threshold
        return DimensionJudgment(
            dimension_name="陡坡坡度",
            current_value=slope, threshold=threshold,
            unit="%", passed=passed,
            detail="通过" if passed else f"坡度{slope}% > {threshold}%，超出车辆最大爬坡能力"
        )

    def _classify_surface(self, report_data: Dict, friction: float) -> RoadSurface:
        surface_str = report_data.get("surface_type", "")
        if "泥土" in surface_str and friction < 0.4:
            return RoadSurface.WET_MUD
        elif "泥土" in surface_str:
            return RoadSurface.FLAT_DIRT
        elif "碎石" in surface_str:
            return RoadSurface.GRAVEL
        elif "沙土" in surface_str:
            return RoadSurface.SAND
        elif "车辙" in surface_str or "坑洼" in surface_str:
            return RoadSurface.RUTTED
        elif "涉水" in surface_str:
            return RoadSurface.SHALLOW_WATER
        elif "积雪" in surface_str:
            return RoadSurface.SNOW_COVERED
        return RoadSurface.FLAT_DIRT

    def _build_conservative_report(self) -> PassabilityReport:
        return PassabilityReport(
            conclusion=PassabilityConclusion.IMPASSABLE,
            impassable_reasons=[ImpassableReason.ROAD_WIDTH],
            safe_speed_limit_kmh=None,
            braking_distance_factor=None,
            reroute_suggestion="数据缺失，保守判定为不可通行"
        )

    # ========== 查询接口 ==========
    def get_state(self) -> PassabilityState:
        return self.state

    # ========== 日志与统计 ==========
    def _log_event(self, event_type: str, details: Dict[str, Any]) -> None:
        self._pending_logs.append({
            "log_id": f"log-{uuid.uuid4().hex[:8]}",
            "event_type": event_type,
            "source_module": self.module_id,
            "details": details,
            "timestamp": time.time()
        })

    def collect_pending_logs(self) -> List[Dict[str, Any]]:
        logs = self._pending_logs.copy()
        self._pending_logs.clear()
        return logs

    def get_statistics(self) -> Dict[str, Any]:
        return {"state": self.state.value}

    def emergency_shutdown(self):
        self.state = PassabilityState.PAUSED
        print(f"[{self.module_id}] 紧急熔断")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 路面可通过性判定单元 (ad-ecc-25) 演示")
    print("=" * 70)

    unit = PassabilityJudgmentUnit()
    unit.set_vehicle_geometry(VehicleGeometry())

    unit.set_unpaved_report_query(lambda: {
        "feature_details": {
            "F03": {"pothole_depth_cm": 3.0},
            "F04": {"estimated_width_m": 3.0},
        },
        "surface_type": "泥土",
    })
    unit.set_friction_query(lambda: 0.55)

    print_separator("STEP 1: 平整泥土路判定")
    report = unit.judge_passability()
    print(f"  结论: {report.conclusion.value}")
    print(f"  安全车速: {report.safe_speed_limit_kmh} km/h")
    print(f"  制动系数: {report.braking_distance_factor}")
    print(f"  各维度判定: {[(k, v.passed) for k, v in report.dimension_judgments.items()]}")

    print_separator("STEP 2: 涉水深度超标判定")
    unit.set_unpaved_report_query(lambda: {
        "feature_details": {
            "F03": {"pothole_depth_cm": 3.0},
            "F04": {"estimated_width_m": 3.0},
            "water_depth_cm": 35.0,
        },
        "surface_type": "泥土",
    })
    report2 = unit.judge_passability()
    print(f"  结论: {report2.conclusion.value}")
    print(f"  不可通行原因: {[r.value for r in report2.impassable_reasons]}")

    print_separator("STEP 3: 路面宽度不足判定")
    unit.set_unpaved_report_query(lambda: {
        "feature_details": {
            "F03": {"pothole_depth_cm": 3.0},
            "F04": {"estimated_width_m": 2.0},
        },
        "surface_type": "碎石",
    })
    report3 = unit.judge_passability()
    print(f"  结论: {report3.conclusion.value}")

    print("\n✅ 路面可通过性判定单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-25 路面可通过性判定单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(report_data=None, friction=0.55):
            u = PassabilityJudgmentUnit()
            u.set_vehicle_geometry(VehicleGeometry())
            u.set_unpaved_report_query(lambda: report_data or {})
            u.set_friction_query(lambda: friction)
            return u

        print("\n[TC-25-01] 平整泥土路 → 可通行")
        try:
            u = setup_unit({
                "feature_details": {"F03": {"pothole_depth_cm": 3.0}, "F04": {"estimated_width_m": 3.0}},
                "surface_type": "泥土"
            })
            r = u.judge_passability()
            assert r.conclusion == PassabilityConclusion.PASSABLE
            assert r.safe_speed_limit_kmh == 40.0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-25-02] 涉水深度35cm → 不可通行")
        try:
            u = setup_unit({
                "feature_details": {"F03": {"pothole_depth_cm": 3.0}, "F04": {"estimated_width_m": 3.0}, "water_depth_cm": 35.0},
                "surface_type": "湿泥"
            })
            r = u.judge_passability()
            assert r.conclusion == PassabilityConclusion.IMPASSABLE
            assert ImpassableReason.WATER_DEPTH in r.impassable_reasons
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-25-03] 路面宽度2.0m < 车宽+0.5m → 不可通行")
        try:
            u = setup_unit({
                "feature_details": {"F03": {"pothole_depth_cm": 3.0}, "F04": {"estimated_width_m": 2.0}},
                "surface_type": "碎石"
            })
            r = u.judge_passability()
            assert r.conclusion == PassabilityConclusion.IMPASSABLE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-25-04] 坡度30% > 25% → 不可通行")
        try:
            u = setup_unit({
                "feature_details": {"F03": {"pothole_depth_cm": 3.0}, "F04": {"estimated_width_m": 3.0}, "slope_pct": 30.0},
                "surface_type": "泥土"
            })
            r = u.judge_passability()
            assert r.conclusion == PassabilityConclusion.IMPASSABLE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-25-05] 坑洼25cm但路面宽可避让 → 可通行")
        try:
            u = setup_unit({
                "feature_details": {"F03": {"pothole_depth_cm": 25.0}, "F04": {"estimated_width_m": 3.5}},
                "surface_type": "泥土"
            })
            r = u.judge_passability()
            assert r.conclusion == PassabilityConclusion.PASSABLE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-25-06] 坑洼25cm且路面窄 → 不可通行")
        try:
            u = setup_unit({
                "feature_details": {"F03": {"pothole_depth_cm": 25.0}, "F04": {"estimated_width_m": 2.5}},
                "surface_type": "泥土"
            })
            r = u.judge_passability()
            assert r.conclusion == PassabilityConclusion.IMPASSABLE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()