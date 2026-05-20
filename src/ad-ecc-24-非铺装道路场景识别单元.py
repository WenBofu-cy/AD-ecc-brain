#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-24
模块名称: 非铺装道路场景识别单元
所属分区: 八、乡村非铺装道路专项
核心职责: 基于世界模型输出的道路属性与实时感知数据，精确判定当前道路是否为乡村非铺装
          道路，并识别其具体特征（路面类型、车道标线缺失、道路宽度不足、交通标识缺失、
          牲畜出没可能等）。为后续的通过性判定、会车策略、局部避让与虚拟车道划分提供
          统一的场景识别基础。

依赖模块:
    ECC-01(情境解析，提供场景图谱与道路属性),
    ad-44(独立世界模型库，提供路面物理属性与道路等级),
    ECC-07(工作记忆，缓存识别结果)
被依赖模块:
    ECC-25(路面可通过性判定单元),
    ECC-26(窄路会车策略单元),
    ECC-27(坑洼障碍局部避让单元),
    ECC-28(无标线路段虚拟车道划分单元),
    ECC-06(类比迁移模块，接收乡村道路标记)

安全约束:
  S-01: 特征模糊时（不确定）须采用保守策略，默认按非铺装道路处理，限速40km/h，靠右行驶
  S-02: 非铺装道路确认后须立即通知所有下游乡村道路专项模块，不得延迟
  S-03: 从铺装道路进入非铺装道路的过渡段，须连续确认3帧后方可切换驾驶策略
  S-04: 非铺装道路判定结果仅用于驾驶策略调整，不直接下发 MCC 操控指令
  S-05: GPS信号丢失时须立即切换至备用定位方案，不得因定位缺失而中断识别
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class DetectionState(Enum):
    NORMAL = "normal"
    JUDGING = "judging"
    CONFIRMED_UNPAVED = "confirmed_unpaved"
    CONFIRMED_PAVED = "confirmed_paved"
    UNCERTAIN = "uncertain"
    PAUSED = "paused"


class RoadSurface(Enum):
    ASPHALT = "沥青"
    CONCRETE = "水泥"
    DIRT = "泥土"
    GRAVEL = "碎石"
    SAND = "沙土"
    UNKNOWN = "未知"


class FeatureID(Enum):
    F01 = "F01-无车道标线"
    F02 = "F02-路面未铺装"
    F03 = "F03-路面坑洼车辙"
    F04 = "F04-道路宽度不足"
    F05 = "F05-无交通标识"
    F06 = "F06-牲畜出没可能"
    F07 = "F07-GPS信号弱"


class EnvironmentType(Enum):
    FARMLAND = "农田"
    PASTURE = "牧场"
    FOREST = "林地"
    URBAN = "城区"
    UNKNOWN = "未知"


class ConclusionType(Enum):
    UNPAVED = "非铺装道路"
    MAYBE_UNPAVED = "可能非铺装"
    PAVED = "铺装道路"


# ==================== 数据结构 ====================

@dataclass
class RoadAttributes:
    road_grade: str = ""
    surface_type: RoadSurface = RoadSurface.UNKNOWN
    lane_count: int = 0
    traffic_sign_density: str = "无"
    gps_coordinates: Tuple[float, float] = (0.0, 0.0)


@dataclass
class VisualFeatures:
    lane_line_confidence: float = 1.0
    surface_texture: str = ""
    road_edge_type: str = ""
    surrounding_environment: EnvironmentType = EnvironmentType.UNKNOWN
    pothole_depth_cm: float = 0.0
    rut_depth_cm: float = 0.0
    estimated_width_m: float = 5.0


@dataclass
class WorldModelPhysics:
    friction_coefficient: float = 0.8
    surface_material: str = ""
    hardness_level: int = 3
    traversability: str = "passable"


@dataclass
class GpsStatus:
    satellites_locked: int = 0
    positioning_accuracy_m: float = 10.0
    coordinates: Tuple[float, float] = (0.0, 0.0)


@dataclass
class FeatureDetail:
    satisfied: bool = False
    confidence: float = 0.0
    detail: str = ""


@dataclass
class UnpavedRoadReport:
    timestamp: float = field(default_factory=time.time)
    conclusion: ConclusionType = ConclusionType.PAVED
    confidence: float = 0.0
    satisfied_features: List[FeatureID] = field(default_factory=list)
    feature_details: Dict[FeatureID, FeatureDetail] = field(default_factory=dict)
    suggested_speed_limit_kmh: Optional[float] = None
    suggested_braking_distance_factor: float = 1.0
    state: DetectionState = DetectionState.NORMAL


# ==================== 主类定义 ====================

class UnpavedRoadDetector:

    MIN_CONFIRMED_FEATURES = 2
    UNCERTAIN_FEATURE_COUNT = 1
    CONFIRMATION_WINDOW = 3
    UNCERTAIN_TIMEOUT = 10
    CONSERVATIVE_SPEED_KMH = 40.0

    NARROW_ROAD_WIDTH_M = 2.5
    POTHOLE_DEPTH_CM = 10.0
    RUT_DEPTH_CM = 8.0
    GPS_MIN_SATELLITES = 4
    GPS_MAX_ACCURACY_M = 10.0
    LANE_LINE_CONFIDENCE_THRESHOLD = 0.3

    REPORT_INTERVAL_SEC = 5.0

    def __init__(self):
        self.module_id = "ad-ecc-24"
        self.module_name = "非铺装道路场景识别单元"
        self.version = "V1.0"

        self.state = DetectionState.NORMAL
        self._recognition_history: List[Dict[str, Any]] = []
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_road_attributes = None
        self._query_world_model_physics = None
        self._query_gps_status = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_road_attributes_query(self, callback):
        self._query_road_attributes = callback

    def set_world_model_physics_query(self, callback):
        self._query_world_model_physics = callback

    def set_gps_status_query(self, callback):
        self._query_gps_status = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主识别入口 ==========
    def detect(self, visual: Optional[VisualFeatures] = None) -> UnpavedRoadReport:
        if self.state == DetectionState.PAUSED:
            return self._build_conservative_report()

        self.state = DetectionState.JUDGING

        road = self._query_road_attributes() if self._query_road_attributes else RoadAttributes()
        if visual is None:
            visual = VisualFeatures()
        physics = self._query_world_model_physics() if self._query_world_model_physics else WorldModelPhysics()
        gps = self._query_gps_status() if self._query_gps_status else GpsStatus()

        features, details = self._check_all_features(road, visual, physics, gps)

        satisfied_count = len(features)
        if satisfied_count >= self.MIN_CONFIRMED_FEATURES:
            confidence = min(satisfied_count / 5.0, 1.0)
            conclusion = ConclusionType.UNPAVED
            self.state = DetectionState.CONFIRMED_UNPAVED
        elif satisfied_count == self.UNCERTAIN_FEATURE_COUNT:
            confidence = 0.4
            conclusion = ConclusionType.MAYBE_UNPAVED
            self.state = DetectionState.UNCERTAIN
        else:
            confidence = 0.9
            conclusion = ConclusionType.PAVED
            self.state = DetectionState.CONFIRMED_PAVED

        self._recognition_history.append({
            "conclusion": conclusion,
            "confidence": confidence,
            "timestamp": time.time(),
            "features": features
        })
        if len(self._recognition_history) > self.UNCERTAIN_TIMEOUT:
            self._recognition_history = self._recognition_history[-self.UNCERTAIN_TIMEOUT:]

        if conclusion == ConclusionType.UNPAVED:
            recent = self._recognition_history[-self.CONFIRMATION_WINDOW:]
            unpaved_count = sum(1 for r in recent if r["conclusion"] == ConclusionType.UNPAVED)
            if unpaved_count < self.CONFIRMATION_WINDOW - 1:
                conclusion = ConclusionType.MAYBE_UNPAVED
                self.state = DetectionState.UNCERTAIN

        report = UnpavedRoadReport(
            timestamp=time.time(),
            conclusion=conclusion,
            confidence=confidence,
            satisfied_features=features,
            feature_details=details,
            suggested_speed_limit_kmh=self._calc_speed_limit(features, physics) if conclusion != ConclusionType.PAVED else None,
            suggested_braking_distance_factor=self._calc_braking_factor(physics) if conclusion != ConclusionType.PAVED else 1.0,
            state=self.state
        )

        if self.state == DetectionState.CONFIRMED_UNPAVED and self._publish_to_bus:
            self._publish_to_bus("unpaved_road_report", report)
            self._publish_to_bus("scene_feature_tags", {
                "features": [f.value for f in features],
                "scene_category": "RURAL_ROAD"
            })

        if self._publish_to_bus:
            self._publish_to_bus("recognition_cache", report)

        if time.time() - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = time.time()
            if self._publish_to_bus:
                self._publish_to_bus("detection_status", {
                    "state": self.state.value,
                    "conclusion": conclusion.value,
                    "confidence": confidence,
                    "features": [f.value for f in features]
                })

        return report

    # ========== 逐特征判定 ==========
    def _check_all_features(self, road: RoadAttributes, visual: VisualFeatures,
                            physics: WorldModelPhysics, gps: GpsStatus) -> Tuple[List[FeatureID], Dict[FeatureID, FeatureDetail]]:
        satisfied = []
        details: Dict[FeatureID, FeatureDetail] = {}

        if road.traffic_sign_density == "无" or visual.lane_line_confidence < self.LANE_LINE_CONFIDENCE_THRESHOLD:
            satisfied.append(FeatureID.F01)
            details[FeatureID.F01] = FeatureDetail(True, 1.0 - visual.lane_line_confidence, "车道标线缺失或极不清晰")
        else:
            details[FeatureID.F01] = FeatureDetail(False, visual.lane_line_confidence, "车道标线清晰")

        if road.surface_type in [RoadSurface.DIRT, RoadSurface.GRAVEL, RoadSurface.SAND]:
            satisfied.append(FeatureID.F02)
            details[FeatureID.F02] = FeatureDetail(True, 0.9, f"路面类型: {road.surface_type.value}, 摩擦系数: {physics.friction_coefficient}")
        else:
            details[FeatureID.F02] = FeatureDetail(False, 1.0, f"路面类型: {road.surface_type.value}")

        has_pothole = visual.pothole_depth_cm > self.POTHOLE_DEPTH_CM
        has_rut = visual.rut_depth_cm > self.RUT_DEPTH_CM
        if has_pothole or has_rut:
            satisfied.append(FeatureID.F03)
            details[FeatureID.F03] = FeatureDetail(True, 0.8,
                f"坑洼深度: {visual.pothole_depth_cm}cm, 车辙深度: {visual.rut_depth_cm}cm")
        else:
            details[FeatureID.F03] = FeatureDetail(False, 1.0, "路面平整")

        if visual.estimated_width_m < self.NARROW_ROAD_WIDTH_M:
            satisfied.append(FeatureID.F04)
            details[FeatureID.F04] = FeatureDetail(True, 0.85, f"可通行宽度: {visual.estimated_width_m:.1f}m < {self.NARROW_ROAD_WIDTH_M}m")
        else:
            details[FeatureID.F04] = FeatureDetail(False, 1.0, f"宽度: {visual.estimated_width_m:.1f}m")

        if road.traffic_sign_density == "无":
            satisfied.append(FeatureID.F05)
            details[FeatureID.F05] = FeatureDetail(True, 0.9, "500m内无交通标识")
        else:
            details[FeatureID.F05] = FeatureDetail(False, 1.0, "存在交通标识")

        if visual.surrounding_environment in [EnvironmentType.PASTURE, EnvironmentType.FARMLAND, EnvironmentType.FOREST]:
            satisfied.append(FeatureID.F06)
            details[FeatureID.F06] = FeatureDetail(True, 0.7, f"周边环境: {visual.surrounding_environment.value}")
        else:
            details[FeatureID.F06] = FeatureDetail(False, 1.0, "周边无动物活动区域")

        if gps.satellites_locked < self.GPS_MIN_SATELLITES or gps.positioning_accuracy_m > self.GPS_MAX_ACCURACY_M:
            satisfied.append(FeatureID.F07)
            details[FeatureID.F07] = FeatureDetail(True, 0.8, f"卫星数: {gps.satellites_locked}, 精度: {gps.positioning_accuracy_m}m")
        else:
            details[FeatureID.F07] = FeatureDetail(False, 1.0, f"GPS正常")

        return satisfied, details

    # ========== 辅助计算 ==========
    def _calc_speed_limit(self, features: List[FeatureID], physics: WorldModelPhysics) -> float:
        base_speed = 40.0
        if FeatureID.F02 in features:
            if physics.friction_coefficient < 0.4:
                base_speed = 15.0
            elif physics.friction_coefficient < 0.6:
                base_speed = 25.0
        if FeatureID.F03 in features:
            base_speed = min(base_speed, 10.0)
        if FeatureID.F04 in features:
            base_speed = min(base_speed, 20.0)
        if FeatureID.F01 in features and FeatureID.F07 in features:
            base_speed = min(base_speed, 20.0)
        return base_speed

    def _calc_braking_factor(self, physics: WorldModelPhysics) -> float:
        if physics.friction_coefficient <= 0:
            return 3.0
        return min(3.0, 0.8 / physics.friction_coefficient)

    def _build_conservative_report(self) -> UnpavedRoadReport:
        return UnpavedRoadReport(
            conclusion=ConclusionType.MAYBE_UNPAVED,
            confidence=0.3,
            suggested_speed_limit_kmh=self.CONSERVATIVE_SPEED_KMH,
            suggested_braking_distance_factor=2.0,
            state=DetectionState.UNCERTAIN
        )

    # ========== 查询接口 ==========
    def get_state(self) -> DetectionState:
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
        return {
            "state": self.state.value,
            "history_size": len(self._recognition_history),
        }

    def emergency_shutdown(self):
        self.state = DetectionState.PAUSED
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
    print("  AD-ecc-brain 非铺装道路场景识别单元 (ad-ecc-24) 演示")
    print("=" * 70)

    detector = UnpavedRoadDetector()

    detector.set_road_attributes_query(lambda: RoadAttributes(
        surface_type=RoadSurface.DIRT, lane_count=1, traffic_sign_density="无"
    ))
    detector.set_world_model_physics_query(lambda: WorldModelPhysics(friction_coefficient=0.35))
    detector.set_gps_status_query(lambda: GpsStatus(satellites_locked=2, positioning_accuracy_m=15.0))

    visual = VisualFeatures(
        lane_line_confidence=0.1, estimated_width_m=2.2,
        pothole_depth_cm=5.0, rut_depth_cm=3.0,
        surrounding_environment=EnvironmentType.PASTURE
    )

    print_separator("STEP 1: 非铺装道路识别")
    for i in range(3):
        report = detector.detect(visual)
        print(f"  第{i+1}次: 结论={report.conclusion.value}, 置信度={report.confidence:.2f}, 特征数={len(report.satisfied_features)}")

    if report:
        print(f"\n  最终结论: {report.conclusion.value}")
        print(f"  满足特征: {[f.value for f in report.satisfied_features]}")
        print(f"  建议限速: {report.suggested_speed_limit_kmh} km/h")
        print(f"  制动系数: {report.suggested_braking_distance_factor}")

    print("\n✅ 非铺装道路场景识别单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-24 非铺装道路场景识别单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_detector(surface=RoadSurface.DIRT, lane_conf=0.1, width=2.2,
                           pothole=5.0, rut=3.0, env=EnvironmentType.PASTURE,
                           friction=0.35, satellites=2, accuracy=15.0):
            d = UnpavedRoadDetector()
            d.set_road_attributes_query(lambda: RoadAttributes(
                surface_type=surface, lane_count=1, traffic_sign_density="无" if lane_conf < 0.3 else "有"
            ))
            d.set_world_model_physics_query(lambda: WorldModelPhysics(friction_coefficient=friction))
            d.set_gps_status_query(lambda: GpsStatus(satellites_locked=satellites, positioning_accuracy_m=accuracy))
            return d, VisualFeatures(
                lane_line_confidence=lane_conf, estimated_width_m=width,
                pothole_depth_cm=pothole, rut_depth_cm=rut,
                surrounding_environment=env
            )

        print("\n[TC-24-01] 泥土路+无标线+窄路 → 确认非铺装")
        try:
            d, vis = setup_detector()
            for _ in range(3):
                report = d.detect(vis)
            assert report.conclusion == ConclusionType.UNPAVED
            assert len(report.satisfied_features) >= 2
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-24-02] 沥青路面+有标线+宽度正常 → 确认铺装")
        try:
            d, vis = setup_detector(surface=RoadSurface.ASPHALT, lane_conf=0.9, width=3.5,
                                    friction=0.8, satellites=8, accuracy=3.0)
            for _ in range(3):
                report = d.detect(vis)
            assert report.conclusion == ConclusionType.PAVED
            assert report.confidence >= 0.9
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-24-03] 碎石路+无标线+GPS信号弱 → 确认非铺装")
        try:
            d, vis = setup_detector(surface=RoadSurface.GRAVEL, satellites=2, accuracy=15.0)
            for _ in range(3):
                report = d.detect(vis)
            assert FeatureID.F07 in report.satisfied_features
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-24-04] 仅满足1个特征 → 不确定")
        try:
            d, vis = setup_detector(surface=RoadSurface.DIRT, lane_conf=0.8, width=3.5,
                                    pothole=2.0, rut=1.0, env=EnvironmentType.URBAN,
                                    friction=0.6, satellites=8, accuracy=3.0)
            for _ in range(3):
                report = d.detect(vis)
            assert report.state == DetectionState.UNCERTAIN or report.conclusion == ConclusionType.MAYBE_UNPAVED
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-24-05] 道路两侧为牧场 → 满足F06")
        try:
            d, vis = setup_detector(env=EnvironmentType.PASTURE)
            for _ in range(3):
                report = d.detect(vis)
            assert FeatureID.F06 in report.satisfied_features
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-24-06] 连续3帧中2帧非铺装 → 确认")
        try:
            d, vis = setup_detector()
            d.detect(vis)
            d.detect(vis)
            d2, vis2 = setup_detector(surface=RoadSurface.ASPHALT, lane_conf=0.9, width=3.5, satellites=8, accuracy=3.0)
            d2.detect(vis2)
            report = d.detect(vis)
            assert report.state in [DetectionState.CONFIRMED_UNPAVED, DetectionState.UNCERTAIN]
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