#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-28
模块名称: 无标线路段虚拟车道划分单元
所属分区: 八、乡村非铺装道路专项
核心职责: 在无车道标线的非铺装道路或乡村道路上，基于道路几何中线、道路边缘自然边界
          （草地、护栏、沟渠、树木等）以及当前道路可通行宽度，动态生成虚拟车道中心线
          与左右边界。为车辆提供可遵循的空间约束，确保车辆在无标线环境中也能有序、
          安全地行驶。默认采用“靠右行驶”策略，在弯道处根据弯道曲率与外向视野适当
          向弯道外侧偏移，预留对向来车的会车反应空间。

依赖模块:
    ECC-24(非铺装道路场景识别单元，提供道路宽度与特征标签),
    ECC-01(情境解析，提供道路边缘视觉特征与空间拓扑),
    ECC-07(工作记忆，缓存历史虚拟车道数据),
    ad-44(独立世界模型库，提供道路物理属性)
被依赖模块:
    ECC-03(因果推理，消费虚拟车道作为空间约束),
    ECC-13(决策输出单元，消费虚拟车道生成靠右行驶意图),
    ECC-26(窄路会车策略单元，参考虚拟车道进行会车空间分配)

安全约束:
  S-01: 虚拟车道仅作为空间参考，不可替代物理感知
  S-02: 默认靠右行驶为编译期固化策略，不可被经验或偏好覆盖
  S-03: 结构边缘（护栏、墙体）作为硬边界约束，虚拟车道右边界不可超越结构边缘
  S-04: 虚拟车道宽度不得小于车辆宽度+安全边距×2。当道路宽度不足时，自动切换单道交替通行模式
  S-05: 弯道偏移量须严格限制在虚拟车道宽度15%以内，且偏移后车身不得超出物理道路边界
  S-06: 虚拟车道划分结果仅下发至ECC-03/13/26，不直接操控MCC
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import math


# ==================== 枚举定义 ====================

class LaneMode(Enum):
    BIDIRECTIONAL = "双向虚拟车道"
    SINGLE_ALTERNATE = "单道交替通行"


class EdgeType(Enum):
    STRUCTURAL = "结构边缘"
    NATURAL = "自然边缘"
    VIRTUAL = "虚拟边界"


class DivisionState(Enum):
    NORMAL = "normal"
    BUILDING = "building"
    ADJUSTING = "adjusting"
    SINGLE_LANE = "single_lane"
    PAUSED = "paused"


class TurnDirection(Enum):
    LEFT = "左弯"
    RIGHT = "右弯"


class RoadChangeType(Enum):
    WIDENING = "变宽"
    NARROWING = "变窄"
    OBSTACLE = "出现障碍"
    ENTERING_CURVE = "进入弯道"


class DrivingSide(Enum):
    KEEP_RIGHT = "靠右"
    KEEP_LEFT = "靠左"


# ==================== 数据结构 ====================

@dataclass
class Coordinate:
    x_m: float = 0.0
    y_m: float = 0.0


@dataclass
class VehicleGeometry:
    vehicle_width_m: float = 1.85
    wheelbase_m: float = 2.7
    min_turn_radius_m: float = 5.5


@dataclass
class EdgeFeatures:
    left_edge_type: str = "草地"
    right_edge_type: str = "草地"
    left_edge_distance_m: float = 3.0
    right_edge_distance_m: float = 3.0
    left_edge_continuity: float = 0.9
    right_edge_continuity: float = 0.9
    left_edge_height_m: float = 0.0
    right_edge_height_m: float = 0.0


@dataclass
class RoadTopology:
    road_centerline_estimate: Optional[List[Coordinate]] = None
    curve_radius_m: float = float('inf')
    curve_direction: TurnDirection = TurnDirection.LEFT
    visibility_distance_m: float = 100.0
    upcoming_width_change_ratio: float = 0.0
    upcoming_change_distance_m: float = 0.0
    is_narrowing: bool = False


@dataclass
class EdgeInfo:
    edge_type: EdgeType = EdgeType.NATURAL
    confidence: float = 0.0


@dataclass
class CurveOffsetParams:
    curve_radius_m: float = 0.0
    suggested_offset_direction: str = "右侧"
    suggested_offset_m: float = 0.0
    offset_start_distance_m: float = 20.0


@dataclass
class RoadChangeNotice:
    change_type: RoadChangeType = RoadChangeType.NARROWING
    change_position_m: float = 0.0
    suggested_speed_adjustment_kmh: float = 40.0


@dataclass
class VirtualLaneDefinition:
    generation_timestamp: float = field(default_factory=time.time)
    lane_centerline: List[Coordinate] = field(default_factory=list)
    left_boundary: List[Coordinate] = field(default_factory=list)
    right_boundary: List[Coordinate] = field(default_factory=list)
    left_edge_info: EdgeInfo = field(default_factory=EdgeInfo)
    right_edge_info: EdgeInfo = field(default_factory=EdgeInfo)
    virtual_lane_width_m: float = 3.0
    total_traversable_width_m: float = 6.0
    lane_mode: LaneMode = LaneMode.BIDIRECTIONAL
    default_driving_side: DrivingSide = DrivingSide.KEEP_RIGHT
    curve_offset_params: Optional[CurveOffsetParams] = None
    upcoming_change_notice: Optional[RoadChangeNotice] = None
    confidence: float = 0.9
    recommended_speed_kmh: Optional[float] = None   # 新增：低置信度等场景下的限速建议


@dataclass
class SingleLanePassingSignal:
    passing_direction: str = "本车优先"
    suggested_waiting_point: Optional[Coordinate] = None
    estimated_wait_time_s: float = 0.0


# ==================== 主类定义 ====================

class VirtualLaneDivisionUnit:

    SINGLE_LANE_THRESHOLD_M = 4.5
    MAX_VIRTUAL_LANE_WIDTH_M = 3.5
    SAFETY_MARGIN_M = 0.3
    CURVE_OFFSET_RATIO = 0.15
    CURVE_OFFSET_MAX_M = 0.5
    CURVE_RADIUS_THRESHOLD_M = 100.0
    FRAME_SMOOTHING_FACTOR = 0.3
    EDGE_CONTINUITY_THRESHOLD = 0.3
    SHARP_CURVE_RADIUS_M = 30.0
    SHARP_CURVE_SPEED_KMH = 10.0
    LOW_CONFIDENCE_SPEED_KMH = 15.0
    GPS_LOST_SPEED_KMH = 20.0

    REPORT_INTERVAL_SEC = 5.0

    def __init__(self):
        self.module_id = "ad-ecc-28"
        self.module_name = "无标线路段虚拟车道划分单元"
        self.version = "V1.0"

        self.state = DivisionState.NORMAL
        self._vehicle_geo = VehicleGeometry()
        self._last_lane_definition: Optional[VirtualLaneDefinition] = None
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_unpaved_report = None
        self._query_edge_features = None
        self._query_road_topology = None
        self._query_oncoming_vehicle = None
        self._query_historical_lane = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_unpaved_report_query(self, callback): self._query_unpaved_report = callback
    def set_edge_features_query(self, callback): self._query_edge_features = callback
    def set_road_topology_query(self, callback): self._query_road_topology = callback
    def set_oncoming_vehicle_query(self, callback): self._query_oncoming_vehicle = callback
    def set_historical_lane_query(self, callback): self._query_historical_lane = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback
    def set_vehicle_geometry(self, geo: VehicleGeometry): self._vehicle_geo = geo

    # ========== 主循环 ==========
    def run_division_cycle(self) -> Optional[VirtualLaneDefinition]:
        if self.state == DivisionState.PAUSED:
            return None

        report = self._query_unpaved_report() if self._query_unpaved_report else {}
        satisfied_features = report.get("satisfied_features", [])
        if "F01-无车道标线" not in satisfied_features:
            return None

        self.state = DivisionState.BUILDING

        edge_features = self._query_edge_features() if self._query_edge_features else EdgeFeatures()
        topology = self._query_road_topology() if self._query_road_topology else RoadTopology()
        feature_details = report.get("feature_details", {})
        total_width = feature_details.get("F04", {}).get("estimated_width_m", 5.0)

        lane_mode = self._determine_lane_mode(total_width)

        if lane_mode == LaneMode.SINGLE_ALTERNATE:
            self.state = DivisionState.SINGLE_LANE
            virtual_lane_width = total_width - self.SAFETY_MARGIN_M * 2
        else:
            virtual_lane_width = min((total_width / 2) - self.SAFETY_MARGIN_M, self.MAX_VIRTUAL_LANE_WIDTH_M)

        # 最小宽度保护 (S-04)
        min_required_width = self._vehicle_geo.vehicle_width_m + self.SAFETY_MARGIN_M * 2
        if virtual_lane_width < min_required_width:
            virtual_lane_width = max(0.0, total_width - self.SAFETY_MARGIN_M * 2)
            lane_mode = LaneMode.SINGLE_ALTERNATE

        centerline = self._build_centerline(topology, edge_features, total_width, lane_mode)

        # 边界构建，并应用结构边缘硬约束 (S-03)
        left_boundary, right_boundary = self._build_boundaries(centerline, virtual_lane_width, edge_features, total_width)

        left_edge_info = self._classify_edge(edge_features.left_edge_type, edge_features.left_edge_continuity)
        right_edge_info = self._classify_edge(edge_features.right_edge_type, edge_features.right_edge_continuity)

        # 弯道偏移
        curve_params = None
        if topology.curve_radius_m < self.CURVE_RADIUS_THRESHOLD_M:
            self.state = DivisionState.ADJUSTING
            curve_params = self._calculate_curve_offset(topology, virtual_lane_width, edge_features, total_width)

        change_notice = None
        if abs(topology.upcoming_width_change_ratio) > 0.2:
            change_notice = self._build_change_notice(topology)

        # 帧间平滑
        historical = self._query_historical_lane() if self._query_historical_lane else None
        if historical:
            centerline = self._smooth_line(centerline, historical.lane_centerline)
            left_boundary = self._smooth_line(left_boundary, historical.left_boundary)
            right_boundary = self._smooth_line(right_boundary, historical.right_boundary)

        confidence = min(left_edge_info.confidence, right_edge_info.confidence)
        recommended_speed = None
        if confidence < 0.1:
            recommended_speed = self.LOW_CONFIDENCE_SPEED_KMH
        elif confidence < 0.2:
            recommended_speed = self.GPS_LOST_SPEED_KMH

        lane_def = VirtualLaneDefinition(
            generation_timestamp=time.time(),
            lane_centerline=centerline,
            left_boundary=left_boundary,
            right_boundary=right_boundary,
            left_edge_info=left_edge_info,
            right_edge_info=right_edge_info,
            virtual_lane_width_m=round(virtual_lane_width, 2),
            total_traversable_width_m=total_width,
            lane_mode=lane_mode,
            default_driving_side=DrivingSide.KEEP_RIGHT,
            curve_offset_params=curve_params,
            upcoming_change_notice=change_notice,
            confidence=confidence,
            recommended_speed_kmh=recommended_speed
        )

        self._last_lane_definition = lane_def

        if self._publish_to_bus:
            self._publish_to_bus("virtual_lane_definition", lane_def)
            if recommended_speed is not None:
                self._publish_to_bus("speed_limit_recommendation", {"speed_kmh": recommended_speed, "reason": "low_confidence"})

        if lane_mode == LaneMode.SINGLE_ALTERNATE:
            oncoming = self._query_oncoming_vehicle() if self._query_oncoming_vehicle else None
            if oncoming:
                self._handle_single_lane_passing(oncoming, lane_def)

        if time.time() - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = time.time()
            if self._publish_to_bus:
                self._publish_to_bus("lane_division_status", {
                    "state": self.state.value,
                    "lane_mode": lane_mode.value,
                    "lane_width": virtual_lane_width,
                    "confidence": confidence,
                    "recommended_speed": recommended_speed
                })

        self.state = DivisionState.NORMAL
        return lane_def

    # ========== 内部逻辑 ==========
    def _determine_lane_mode(self, total_width: float) -> LaneMode:
        return LaneMode.SINGLE_ALTERNATE if total_width < self.SINGLE_LANE_THRESHOLD_M else LaneMode.BIDIRECTIONAL

    def _build_centerline(self, topology: RoadTopology, edge_features: EdgeFeatures,
                          total_width: float, lane_mode: LaneMode) -> List[Coordinate]:
        if topology.road_centerline_estimate:
            base = topology.road_centerline_estimate
        else:
            mid_y = (edge_features.left_edge_distance_m + edge_features.right_edge_distance_m) / 2
            base = [Coordinate(0.0, mid_y), Coordinate(10.0, mid_y)]
        if lane_mode == LaneMode.BIDIRECTIONAL:
            return self._offset_line(base, total_width / 4.0)
        return base

    def _build_boundaries(self, centerline: List[Coordinate], lane_width: float,
                          edge_features: EdgeFeatures, total_width: float) -> Tuple[List[Coordinate], List[Coordinate]]:
        half_w = lane_width / 2.0
        left_boundary = self._offset_line(centerline, -half_w)
        right_boundary = self._offset_line(centerline, half_w)
        # 结构边缘硬约束：右边界不应超出结构边缘
        if edge_features.right_edge_type in ["护栏", "墙体", "隔离墩"]:
            max_right = edge_features.right_edge_distance_m - self.SAFETY_MARGIN_M
            for i in range(len(right_boundary)):
                if right_boundary[i].y_m > max_right:
                    right_boundary[i].y_m = max_right
                    left_boundary[i].y_m = right_boundary[i].y_m - lane_width
        return left_boundary, right_boundary

    def _offset_line(self, line: List[Coordinate], offset_m: float) -> List[Coordinate]:
        return [Coordinate(x_m=p.x_m, y_m=p.y_m + offset_m) for p in line]

    def _classify_edge(self, edge_type_str: str, continuity: float) -> EdgeInfo:
        if edge_type_str in ["护栏", "墙体", "隔离墩"]:
            return EdgeInfo(EdgeType.STRUCTURAL, continuity)
        if edge_type_str in ["草地", "泥土", "沟渠", "树木", "灌木"]:
            return EdgeInfo(EdgeType.NATURAL, continuity)
        if continuity < self.EDGE_CONTINUITY_THRESHOLD:
            return EdgeInfo(EdgeType.VIRTUAL, continuity)
        return EdgeInfo(EdgeType.NATURAL, continuity)

    def _calculate_curve_offset(self, topology: RoadTopology, lane_width: float,
                                edge_features: EdgeFeatures, total_width: float) -> CurveOffsetParams:
        direction = "右侧" if topology.curve_direction == TurnDirection.LEFT else "左侧"
        offset = min(lane_width * self.CURVE_OFFSET_RATIO, self.CURVE_OFFSET_MAX_M)
        # 检查偏移后不超出物理边界
        if direction == "右侧":
            max_y = edge_features.right_edge_distance_m - self.SAFETY_MARGIN_M - self._vehicle_geo.vehicle_width_m / 2
            offset = min(offset, max_y)
        else:
            min_y = edge_features.left_edge_distance_m + self.SAFETY_MARGIN_M + self._vehicle_geo.vehicle_width_m / 2
            offset = min(offset, abs(min_y))
        start_dist = max(topology.visibility_distance_m * 0.3, 20.0)
        return CurveOffsetParams(
            curve_radius_m=topology.curve_radius_m,
            suggested_offset_direction=direction,
            suggested_offset_m=round(offset, 2),
            offset_start_distance_m=round(start_dist, 1)
        )

    def _build_change_notice(self, topology: RoadTopology) -> RoadChangeNotice:
        change = RoadChangeType.NARROWING if topology.is_narrowing else RoadChangeType.WIDENING
        speed_adj = 30.0 if topology.is_narrowing else 50.0
        return RoadChangeNotice(
            change_type=change,
            change_position_m=topology.upcoming_change_distance_m,
            suggested_speed_adjustment_kmh=speed_adj
        )

    def _smooth_line(self, current: List[Coordinate], previous: List[Coordinate]) -> List[Coordinate]:
        if not previous:
            return current
        smoothed = []
        f = self.FRAME_SMOOTHING_FACTOR
        for i in range(min(len(current), len(previous))):
            sx = previous[i].x_m * (1 - f) + current[i].x_m * f
            sy = previous[i].y_m * (1 - f) + current[i].y_m * f
            smoothed.append(Coordinate(sx, sy))
        if len(current) > len(smoothed):
            smoothed.extend(current[len(smoothed):])
        return smoothed

    def _handle_single_lane_passing(self, oncoming: Dict[str, Any], lane_def: VirtualLaneDefinition):
        # 简单处理：本车优先
        signal = SingleLanePassingSignal(
            passing_direction="本车优先",
            suggested_waiting_point=lane_def.lane_centerline[-1] if lane_def.lane_centerline else None,
            estimated_wait_time_s=0.0
        )
        if self._publish_to_bus:
            self._publish_to_bus("single_lane_passing_signal", signal)

    # ========== 查询 ==========
    def get_state(self) -> DivisionState:
        return self.state

    def get_last_lane_definition(self) -> Optional[VirtualLaneDefinition]:
        return self._last_lane_definition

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
        self.state = DivisionState.PAUSED
        print(f"[{self.module_id}] 紧急熔断，保留最后有效虚拟车道定义")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 无标线路段虚拟车道划分单元 (ad-ecc-28) 演示")
    print("=" * 70)

    unit = VirtualLaneDivisionUnit()
    unit.set_vehicle_geometry(VehicleGeometry())
    unit.set_unpaved_report_query(lambda: {
        "satisfied_features": ["F01-无车道标线"],
        "feature_details": {"F04": {"estimated_width_m": 7.0}}
    })
    unit.set_edge_features_query(lambda: EdgeFeatures(
        left_edge_type="草地", right_edge_type="草地",
        left_edge_distance_m=3.5, right_edge_distance_m=3.5,
        left_edge_continuity=0.9, right_edge_continuity=0.9
    ))
    unit.set_road_topology_query(lambda: RoadTopology(
        road_centerline_estimate=[Coordinate(0, 0), Coordinate(10, 0)],
        curve_radius_m=float('inf')
    ))
    unit.set_oncoming_vehicle_query(lambda: None)
    unit.set_historical_lane_query(lambda: None)

    print_separator("STEP 1: 宽阔无标线路段（7m）→ 双向虚拟车道")
    lane = unit.run_division_cycle()
    if lane:
        print(f"  车道模式: {lane.lane_mode.value}")
        print(f"  虚拟车道宽度: {lane.virtual_lane_width_m}m")
        print(f"  默认行驶侧: {lane.default_driving_side.value}")
        print(f"  置信度: {lane.confidence:.2f}")

    print_separator("STEP 2: 窄路（4m）→ 单道交替通行")
    unit.set_unpaved_report_query(lambda: {
        "satisfied_features": ["F01-无车道标线"],
        "feature_details": {"F04": {"estimated_width_m": 4.0}}
    })
    lane2 = unit.run_division_cycle()
    if lane2:
        print(f"  车道模式: {lane2.lane_mode.value}")
        print(f"  虚拟车道宽度: {lane2.virtual_lane_width_m}m")

    print_separator("STEP 3: 弯道路段（半径80m，左弯）→ 弯道偏移")
    unit.set_unpaved_report_query(lambda: {
        "satisfied_features": ["F01-无车道标线"],
        "feature_details": {"F04": {"estimated_width_m": 6.0}}
    })
    unit.set_edge_features_query(lambda: EdgeFeatures(
        left_edge_type="草地", right_edge_type="草地",
        left_edge_distance_m=3.0, right_edge_distance_m=3.0,
        left_edge_continuity=0.8, right_edge_continuity=0.8
    ))
    unit.set_road_topology_query(lambda: RoadTopology(
        road_centerline_estimate=[Coordinate(0, 0), Coordinate(10, 0)],
        curve_radius_m=80.0,
        curve_direction=TurnDirection.LEFT,
        visibility_distance_m=100.0
    ))
    lane3 = unit.run_division_cycle()
    if lane3 and lane3.curve_offset_params:
        print(f"  弯道偏移方向: {lane3.curve_offset_params.suggested_offset_direction}")
        print(f"  建议偏移量: {lane3.curve_offset_params.suggested_offset_m}m")
        print(f"  偏移起始距离: {lane3.curve_offset_params.offset_start_distance_m}m")

    print("\n✅ 无标线路段虚拟车道划分单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-28 无标线路段虚拟车道划分单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(width=7.0, features=None, edge_features=None, topology=None):
            u = VirtualLaneDivisionUnit()
            u.set_vehicle_geometry(VehicleGeometry())
            u.set_unpaved_report_query(lambda: {
                "satisfied_features": features or ["F01-无车道标线"],
                "feature_details": {"F04": {"estimated_width_m": width}}
            })
            u.set_edge_features_query(lambda: edge_features or EdgeFeatures(
                left_edge_type="草地", right_edge_type="草地",
                left_edge_distance_m=width/2, right_edge_distance_m=width/2,
                left_edge_continuity=0.9, right_edge_continuity=0.9
            ))
            u.set_road_topology_query(lambda: topology or RoadTopology(
                road_centerline_estimate=[Coordinate(0, 0), Coordinate(10, 0)],
                curve_radius_m=float('inf')
            ))
            u.set_oncoming_vehicle_query(lambda: None)
            u.set_historical_lane_query(lambda: None)
            return u

        print("\n[TC-28-01] 宽阔路段（7m）→ 双向虚拟车道")
        try:
            u = setup_unit(7.0)
            lane = u.run_division_cycle()
            assert lane.lane_mode == LaneMode.BIDIRECTIONAL
            assert lane.virtual_lane_width_m >= 3.0
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-28-02] 窄路（4.0m）→ 单道交替通行")
        try:
            u = setup_unit(4.0)
            lane = u.run_division_cycle()
            assert lane.lane_mode == LaneMode.SINGLE_ALTERNATE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-28-03] 弯道（半径80m，左弯）→ 弯道偏移")
        try:
            u = setup_unit(6.0, topology=RoadTopology(
                road_centerline_estimate=[Coordinate(0, 0), Coordinate(10, 0)],
                curve_radius_m=80.0,
                curve_direction=TurnDirection.LEFT,
                visibility_distance_m=100.0
            ))
            lane = u.run_division_cycle()
            assert lane.curve_offset_params is not None
            assert lane.curve_offset_params.suggested_offset_direction == "右侧"
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-28-04] 极窄路段（2.2m），结构边缘硬边界")
        try:
            u = setup_unit(2.2, edge_features=EdgeFeatures(
                left_edge_type="墙体", right_edge_type="墙体",
                left_edge_distance_m=1.1, right_edge_distance_m=1.1,
                left_edge_continuity=0.9, right_edge_continuity=0.9
            ))
            lane = u.run_division_cycle()
            assert lane.lane_mode == LaneMode.SINGLE_ALTERNATE
            assert lane.left_edge_info.edge_type == EdgeType.STRUCTURAL
            # 检查硬边界约束是否生效
            assert all(b.y_m <= 1.1 - u.SAFETY_MARGIN_M for b in lane.right_boundary)
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-28-05] 单道模式对向来车信号")
        try:
            u = setup_unit(4.0)
            u.set_oncoming_vehicle_query(lambda: {"position": (50.0, 0.0), "speed_kmh": 20.0})
            lane = u.run_division_cycle()
            assert lane.lane_mode == LaneMode.SINGLE_ALTERNATE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-28-06] 夜间边缘连续度低 → 虚拟边界，限速")
        try:
            u = setup_unit(6.0, edge_features=EdgeFeatures(
                left_edge_type="草地", right_edge_type="草地",
                left_edge_distance_m=3.0, right_edge_distance_m=3.0,
                left_edge_continuity=0.2, right_edge_continuity=0.2
            ))
            lane = u.run_division_cycle()
            assert lane.left_edge_info.edge_type == EdgeType.VIRTUAL
            assert lane.confidence <= 0.2
            assert lane.recommended_speed_kmh is not None
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-28-07] 前方道路变窄预告")
        try:
            u = setup_unit(6.0, topology=RoadTopology(
                road_centerline_estimate=[Coordinate(0, 0), Coordinate(10, 0)],
                curve_radius_m=float('inf'),
                upcoming_width_change_ratio=0.3,
                upcoming_change_distance_m=50.0,
                is_narrowing=True
            ))
            lane = u.run_division_cycle()
            assert lane.upcoming_change_notice is not None
            assert lane.upcoming_change_notice.change_type == RoadChangeType.NARROWING
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()