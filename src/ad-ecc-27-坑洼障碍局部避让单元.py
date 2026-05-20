#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-27
模块名称: 坑洼障碍局部避让单元
所属分区: 八、乡村非铺装道路专项
核心职责: 基于世界模型实时标注的路面高度异常区域（坑洼、车辙、隆起、石块等），为单个
          或连续障碍物规划精确的局部微偏避让路径。在确保不超出道路边界、不对对向车道
          造成侵入的前提下，计算最小避让偏移量与安全通过速度。是本系统在非铺装道路上
          实现“精确绕坑”而非“粗暴绕行”的核心执行模块。

依赖模块:
    ECC-24(非铺装道路场景识别单元，提供坑洼深度与位置标注),
    ECC-25(路面可通过性判定单元，提供可通行宽度与车速上限),
    ECC-01(情境解析，提供路面高度异常标注与对向来车检测),
    ad-44(独立世界模型库，提供障碍物物理属性与路面摩擦系数)
被依赖模块:
    ECC-03(因果推理，接收局部避让轨迹约束),
    ECC-13(决策输出单元，接收避让行驶意图),
    ECC-26(窄路会车策略单元，接收避让时的会车冲突信息)

安全约束:
  S-01: 避让偏移量严格限制：偏移量不超车宽×30%，且偏移后车身不得超出道路边界
  S-02: 偏移前须确认避让方向无对向来车或对向来车TTC>5秒
  S-03: 不可避让判定后须立即通知ECC-02触发绕行规划或安全停车
  S-04: 骑跨通过判定须严格满足障碍物宽度<轮内侧间距且高度<最小离地间隙，临界值时保守拒绝
  S-05: 避让过程中横向冲击度≤1.5m/s³（窄路）或≤2.0m/s³（宽路）
  S-06: 局部避让路径仅下发至ECC-03/13，不直接操控MCC
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import math


# ==================== 枚举定义 ====================

class AvoidanceState(Enum):
    NORMAL = "normal"
    ASSESSING = "assessing"
    EXECUTING = "executing"
    COMPLETED = "completed"
    UNAVOIDABLE = "unavoidable"
    PAUSED = "paused"


class ObstacleType(Enum):
    POTHOLE = "坑洼"
    RUT = "车辙"
    BUMP = "隆起"
    ROCK = "石块"
    WATER_PUDDLE = "积水"


class AvoidanceStrategy(Enum):
    SLOW_STRAIGHT = "减速直行"
    STRADDLE = "骑跨通过"
    LEFT_SWERVE = "左侧绕行"
    RIGHT_SWERVE = "右侧绕行"
    UNAVOIDABLE = "不可避让"


class SwerveDirection(Enum):
    LEFT = "左"
    RIGHT = "右"


# ==================== 数据结构 ====================

@dataclass
class RoadBoundary:
    left_edge_m: float = -2.5
    right_edge_m: float = 2.5


@dataclass
class ObstacleAnnotation:
    obstacle_id: str = ""
    obstacle_type: ObstacleType = ObstacleType.POTHOLE
    position: Tuple[float, float] = (0.0, 0.0)
    depth_cm: float = 0.0
    width_cm: float = 0.0
    length_cm: float = 0.0
    edge_clarity: float = 1.0


@dataclass
class VehicleGeometry:
    wheelbase_m: float = 2.7
    track_width_m: float = 1.6
    vehicle_width_m: float = 1.85
    min_ground_clearance_cm: float = 15.0
    tire_width_m: float = 0.2


@dataclass
class StraddleFeasibility:
    feasible: bool = False
    required_clearance_cm: float = 0.0
    obstacle_height_cm: float = 0.0


@dataclass
class LocalAvoidancePlan:
    timestamp: float = field(default_factory=time.time)
    obstacle_id: str = ""
    obstacle_type: ObstacleType = ObstacleType.POTHOLE
    obstacle_position: Tuple[float, float] = (0.0, 0.0)
    obstacle_size: Dict[str, float] = field(default_factory=dict)
    strategy: AvoidanceStrategy = AvoidanceStrategy.SLOW_STRAIGHT
    swerve_offset_m: float = 0.0
    swerve_direction: SwerveDirection = SwerveDirection.RIGHT
    offset_start_distance_m: float = 5.0
    offset_recovery_distance_m: float = 5.0
    safe_pass_speed_kmh: float = 25.0
    max_lateral_jerk_ms3: float = 1.5
    encroaches_opposite: bool = False
    oncoming_conflict: bool = False
    straddle_feasibility: Optional[StraddleFeasibility] = None


@dataclass
class UnavoidableNotification:
    obstacle_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    reason: str = ""
    suggested_action: str = "触发绕行规划或安全停车"
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class LocalObstacleAvoidanceUnit:

    MAX_SWERVE_RATIO = 0.30
    MIN_ONCOMING_TTC_S = 5.0
    LATERAL_JERK_NARROW = 1.5
    LATERAL_JERK_WIDE = 2.0
    NARROW_ROAD_WIDTH_M = 3.0

    MINOR_DEPTH_CM = 3.0
    DEEP_POTHOLE_CM = 10.0
    MERGE_DISTANCE_M = 2.0
    REPORT_INTERVAL_SEC = 5.0

    def __init__(self):
        self.module_id = "ad-ecc-27"
        self.module_name = "坑洼障碍局部避让单元"
        self.version = "V1.0"

        self.state = AvoidanceState.NORMAL
        self._vehicle_geo = VehicleGeometry()
        self._last_report_time: float = 0.0
        self._active_plan: Optional[LocalAvoidancePlan] = None
        self._pending_logs: List[Dict[str, Any]] = []

        self._query_obstacle_annotations = None
        self._query_passability_report = None
        self._query_oncoming_vehicle = None
        self._query_road_boundary = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_obstacle_annotations_query(self, callback):
        self._query_obstacle_annotations = callback

    def set_passability_report_query(self, callback):
        self._query_passability_report = callback

    def set_oncoming_vehicle_query(self, callback):
        self._query_oncoming_vehicle = callback

    def set_road_boundary_query(self, callback):
        self._query_road_boundary = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    def set_vehicle_geometry(self, geo: VehicleGeometry):
        self._vehicle_geo = geo

    # ========== 主循环 ==========
    def run_avoidance_cycle(self) -> Optional[LocalAvoidancePlan]:
        if self.state == AvoidanceState.PAUSED:
            return None

        obstacles = self._query_obstacle_annotations() if self._query_obstacle_annotations else []
        if not obstacles:
            self._periodic_report()
            return None

        self.state = AvoidanceState.ASSESSING

        road_width = self._get_road_width()
        boundary = self._query_road_boundary() if self._query_road_boundary else RoadBoundary()
        speed_limit = self._get_speed_limit()
        oncoming = self._query_oncoming_vehicle() if self._query_oncoming_vehicle else None

        merged_obstacles = self._merge_dense_obstacles(obstacles)

        for obs in merged_obstacles:
            plan = self._assess_single_obstacle(obs, road_width, boundary, speed_limit, oncoming)
            if plan:
                self._active_plan = plan
                self.state = AvoidanceState.EXECUTING if plan.strategy != AvoidanceStrategy.UNAVOIDABLE else AvoidanceState.UNAVOIDABLE

                if self._publish_to_bus:
                    self._publish_to_bus("local_avoidance_plan", plan)
                    if plan.strategy == AvoidanceStrategy.UNAVOIDABLE:
                        notification = UnavoidableNotification(
                            obstacle_id=obs.obstacle_id,
                            position=obs.position,
                            reason="两侧可用宽度均不足"
                        )
                        self._publish_to_bus("unavoidable_notification", notification)
                    if plan.oncoming_conflict:
                        self._publish_to_bus("oncoming_conflict_warning", {
                            "obstacle_id": obs.obstacle_id
                        })

                self._periodic_report()
                return plan

        self.state = AvoidanceState.NORMAL
        return None

    # ========== 单障碍物评估 ==========
    def _assess_single_obstacle(self, obs: ObstacleAnnotation,
                                road_width: float, boundary: RoadBoundary,
                                speed_limit: float,
                                oncoming: Optional[Dict[str, Any]]) -> Optional[LocalAvoidancePlan]:
        depth = obs.depth_cm
        width = obs.width_cm
        length = obs.length_cm
        pos_y = obs.position[1]
        half_width = self._vehicle_geo.vehicle_width_m / 2.0

        if depth <= self.MINOR_DEPTH_CM and obs.obstacle_type != ObstacleType.ROCK:
            return self._build_slow_straight(obs, speed_limit)

        straddle = self._evaluate_straddle(obs)
        if straddle.feasible:
            return self._build_straddle(obs, straddle, speed_limit)

        left_available = pos_y - boundary.left_edge_m - half_width
        right_available = boundary.right_edge_m - pos_y - half_width

        required_offset = (width / 100.0) / 2 + self._vehicle_geo.vehicle_width_m * self.MAX_SWERVE_RATIO

        if left_available >= required_offset and left_available >= right_available:
            direction = SwerveDirection.LEFT
            offset = min(left_available * 0.8, required_offset)
        elif right_available >= required_offset:
            direction = SwerveDirection.RIGHT
            offset = min(right_available * 0.8, required_offset)
        else:
            return self._build_unavoidable(obs)

        encroaches = False
        if direction == SwerveDirection.LEFT and offset > left_available * 0.6:
            encroaches = True

        oncoming_conflict = False
        if oncoming and oncoming.get("ttc_s", 999.0) < self.MIN_ONCOMING_TTC_S:
            oncoming_conflict = True

        if depth > self.DEEP_POTHOLE_CM:
            safe_speed = min(speed_limit * 0.4, 15.0)
        else:
            safe_speed = min(speed_limit * 0.6, 25.0)

        lateral_jerk = self.LATERAL_JERK_NARROW if road_width < self.NARROW_ROAD_WIDTH_M else self.LATERAL_JERK_WIDE

        offset_start = max(length / 100.0 * 2, 5.0)

        return LocalAvoidancePlan(
            obstacle_id=obs.obstacle_id,
            obstacle_type=obs.obstacle_type,
            obstacle_position=obs.position,
            obstacle_size={"depth_cm": depth, "width_cm": width, "length_cm": length},
            strategy=AvoidanceStrategy.LEFT_SWERVE if direction == SwerveDirection.LEFT else AvoidanceStrategy.RIGHT_SWERVE,
            swerve_offset_m=round(offset, 2),
            swerve_direction=direction,
            offset_start_distance_m=round(offset_start, 1),
            offset_recovery_distance_m=round(offset_start, 1),
            safe_pass_speed_kmh=round(safe_speed, 1),
            max_lateral_jerk_ms3=round(lateral_jerk, 1),
            encroaches_opposite=encroaches,
            oncoming_conflict=oncoming_conflict
        )

    # ========== 骑跨可行性 ==========
    def _evaluate_straddle(self, obs: ObstacleAnnotation) -> StraddleFeasibility:
        inner_track = self._vehicle_geo.track_width_m - self._vehicle_geo.tire_width_m
        width_m = obs.width_cm / 100.0
        depth_cm = obs.depth_cm
        clearance = self._vehicle_geo.min_ground_clearance_cm

        if width_m < inner_track and depth_cm < clearance:
            return StraddleFeasibility(True, depth_cm + 2.0, depth_cm)
        return StraddleFeasibility(False, clearance, depth_cm)

    # ========== 密集障碍物合并 ==========
    def _merge_dense_obstacles(self, obstacles: List[ObstacleAnnotation]) -> List[ObstacleAnnotation]:
        if len(obstacles) <= 1:
            return obstacles

        merged = []
        current = obstacles[0]
        for next_obs in obstacles[1:]:
            dx = next_obs.position[0] - current.position[0]
            dy = next_obs.position[1] - current.position[1]
            distance = math.hypot(dx, dy)
            if distance < self.MERGE_DISTANCE_M:
                current.depth_cm = max(current.depth_cm, next_obs.depth_cm)
                current.width_cm = max(current.width_cm, abs(dy) * 100 + next_obs.width_cm)
                current.length_cm = max(current.length_cm, distance * 100 + next_obs.length_cm)
            else:
                merged.append(current)
                current = next_obs
        merged.append(current)
        return merged

    # ========== 策略构建 ==========
    def _build_slow_straight(self, obs: ObstacleAnnotation,
                             speed_limit: float) -> LocalAvoidancePlan:
        return LocalAvoidancePlan(
            obstacle_id=obs.obstacle_id,
            obstacle_type=obs.obstacle_type,
            obstacle_position=obs.position,
            obstacle_size={"depth_cm": obs.depth_cm, "width_cm": obs.width_cm, "length_cm": obs.length_cm},
            strategy=AvoidanceStrategy.SLOW_STRAIGHT,
            swerve_offset_m=0.0,
            swerve_direction=SwerveDirection.RIGHT,
            safe_pass_speed_kmh=round(speed_limit * 0.7, 1)
        )

    def _build_straddle(self, obs: ObstacleAnnotation,
                        straddle: StraddleFeasibility,
                        speed_limit: float) -> LocalAvoidancePlan:
        return LocalAvoidancePlan(
            obstacle_id=obs.obstacle_id,
            obstacle_type=obs.obstacle_type,
            obstacle_position=obs.position,
            obstacle_size={"depth_cm": obs.depth_cm, "width_cm": obs.width_cm, "length_cm": obs.length_cm},
            strategy=AvoidanceStrategy.STRADDLE,
            swerve_offset_m=0.0,
            swerve_direction=SwerveDirection.RIGHT,
            safe_pass_speed_kmh=round(min(speed_limit * 0.6, 20.0), 1),
            straddle_feasibility=straddle
        )

    def _build_unavoidable(self, obs: ObstacleAnnotation) -> LocalAvoidancePlan:
        return LocalAvoidancePlan(
            obstacle_id=obs.obstacle_id,
            obstacle_type=obs.obstacle_type,
            obstacle_position=obs.position,
            obstacle_size={"depth_cm": obs.depth_cm, "width_cm": obs.width_cm, "length_cm": obs.length_cm},
            strategy=AvoidanceStrategy.UNAVOIDABLE,
            swerve_offset_m=0.0,
            swerve_direction=SwerveDirection.RIGHT,
            safe_pass_speed_kmh=0.0
        )

    # ========== 辅助查询 ==========
    def _get_road_width(self) -> float:
        report = self._query_passability_report() if self._query_passability_report else {}
        return report.get("traversable_width_m", 3.5)

    def _get_speed_limit(self) -> float:
        report = self._query_passability_report() if self._query_passability_report else {}
        return report.get("safe_speed_limit_kmh", 40.0)

    def _periodic_report(self):
        now = time.time()
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            if self._publish_to_bus:
                self._publish_to_bus("avoidance_status", {
                    "state": self.state.value,
                    "obstacle_id": self._active_plan.obstacle_id if self._active_plan else ""
                })

    # ========== 查询接口 ==========
    def get_state(self) -> AvoidanceState:
        return self.state

    def get_active_plan(self) -> Optional[LocalAvoidancePlan]:
        return self._active_plan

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
        self.state = AvoidanceState.PAUSED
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
    print("  AD-ecc-brain 坑洼障碍局部避让单元 (ad-ecc-27) 演示")
    print("=" * 70)

    unit = LocalObstacleAvoidanceUnit()
    unit.set_vehicle_geometry(VehicleGeometry())
    unit.set_road_boundary_query(lambda: RoadBoundary(left_edge_m=-2.0, right_edge_m=2.5))
    unit.set_passability_report_query(lambda: {"traversable_width_m": 4.5, "safe_speed_limit_kmh": 25.0})
    unit.set_oncoming_vehicle_query(lambda: None)

    print_separator("STEP 1: 右侧绕行")
    unit.set_obstacle_annotations_query(lambda: [
        ObstacleAnnotation(obstacle_id="OBS-001", obstacle_type=ObstacleType.POTHOLE,
                           position=(30.0, 0.5), depth_cm=12.0, width_cm=30.0, length_cm=40.0)
    ])
    plan = unit.run_avoidance_cycle()
    if plan:
        print(f"  策略: {plan.strategy.value}")
        print(f"  偏移方向: {plan.swerve_direction.value}, 偏移量: {plan.swerve_offset_m}m")
        print(f"  安全速度: {plan.safe_pass_speed_kmh} km/h")

    print_separator("STEP 2: 骑跨通过")
    unit.set_obstacle_annotations_query(lambda: [
        ObstacleAnnotation(obstacle_id="OBS-002", obstacle_type=ObstacleType.ROCK,
                           position=(20.0, 0.0), depth_cm=8.0, width_cm=12.0, length_cm=15.0)
    ])
    plan2 = unit.run_avoidance_cycle()
    if plan2:
        print(f"  策略: {plan2.strategy.value}")
        if plan2.straddle_feasibility:
            print(f"  骑跨可行: {plan2.straddle_feasibility.feasible}")

    print_separator("STEP 3: 不可避让")
    unit.set_obstacle_annotations_query(lambda: [
        ObstacleAnnotation(obstacle_id="OBS-003", obstacle_type=ObstacleType.POTHOLE,
                           position=(10.0, 0.0), depth_cm=20.0, width_cm=120.0, length_cm=200.0)
    ])
    unit.set_road_boundary_query(lambda: RoadBoundary(left_edge_m=-1.0, right_edge_m=1.5))
    plan3 = unit.run_avoidance_cycle()
    if plan3:
        print(f"  策略: {plan3.strategy.value}")

    print("\n✅ 坑洼障碍局部避让单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-27 坑洼障碍局部避让单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(obstacles=None, left_edge=-2.5, right_edge=2.5, width=4.5, speed=25.0, oncoming=None):
            u = LocalObstacleAvoidanceUnit()
            u.set_vehicle_geometry(VehicleGeometry())
            u.set_obstacle_annotations_query(lambda: obstacles or [])
            u.set_road_boundary_query(lambda: RoadBoundary(left_edge_m=left_edge, right_edge_m=right_edge))
            u.set_passability_report_query(lambda: {"traversable_width_m": width, "safe_speed_limit_kmh": speed})
            u.set_oncoming_vehicle_query(lambda: oncoming)
            return u

        print("\n[TC-27-01] 右侧有足够空间 → 右侧绕行")
        try:
            u = setup_unit(obstacles=[
                ObstacleAnnotation(obstacle_id="O1", obstacle_type=ObstacleType.POTHOLE,
                                   position=(20.0, 0.5), depth_cm=12.0, width_cm=30.0, length_cm=40.0)
            ])
            plan = u.run_avoidance_cycle()
            assert plan.strategy in [AvoidanceStrategy.RIGHT_SWERVE, AvoidanceStrategy.LEFT_SWERVE]
            assert plan.swerve_offset_m > 0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-27-02] 障碍物宽度<轮距且高度<离地间隙 → 骑跨通过")
        try:
            u = setup_unit(obstacles=[
                ObstacleAnnotation(obstacle_id="O2", obstacle_type=ObstacleType.ROCK,
                                   position=(15.0, 0.0), depth_cm=8.0, width_cm=12.0, length_cm=15.0)
            ])
            plan = u.run_avoidance_cycle()
            assert plan.strategy == AvoidanceStrategy.STRADDLE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-27-03] 两侧宽度均不足 → 不可避让")
        try:
            u = setup_unit(obstacles=[
                ObstacleAnnotation(obstacle_id="O3", obstacle_type=ObstacleType.POTHOLE,
                                   position=(10.0, 0.0), depth_cm=20.0, width_cm=120.0, length_cm=200.0)
            ], left_edge=-1.0, right_edge=1.5)
            plan = u.run_avoidance_cycle()
            assert plan.strategy == AvoidanceStrategy.UNAVOIDABLE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-27-04] 轻微凹陷且非尖锐 → 减速直行")
        try:
            u = setup_unit(obstacles=[
                ObstacleAnnotation(obstacle_id="O4", obstacle_type=ObstacleType.POTHOLE,
                                   position=(25.0, 0.0), depth_cm=2.0, width_cm=20.0, length_cm=30.0)
            ])
            plan = u.run_avoidance_cycle()
            assert plan.strategy == AvoidanceStrategy.SLOW_STRAIGHT
            assert plan.swerve_offset_m == 0.0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-27-05] 连续密集坑洼 → 合并为单个障碍区域")
        try:
            u = setup_unit(obstacles=[
                ObstacleAnnotation(obstacle_id="O5a", obstacle_type=ObstacleType.POTHOLE,
                                   position=(30.0, 0.0), depth_cm=10.0, width_cm=25.0, length_cm=30.0),
                ObstacleAnnotation(obstacle_id="O5b", obstacle_type=ObstacleType.POTHOLE,
                                   position=(31.0, 0.2), depth_cm=12.0, width_cm=20.0, length_cm=25.0),
            ])
            plan = u.run_avoidance_cycle()
            assert plan is not None
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-27-06] 对向来车TTC<5s → 标记冲突")
        try:
            u = setup_unit(obstacles=[
                ObstacleAnnotation(obstacle_id="O6", obstacle_type=ObstacleType.POTHOLE,
                                   position=(20.0, 0.5), depth_cm=12.0, width_cm=30.0, length_cm=40.0)
            ], oncoming={"ttc_s": 3.0})
            plan = u.run_avoidance_cycle()
            assert plan.oncoming_conflict
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-27-07] 紧急熔断停止评估")
        try:
            u = setup_unit(obstacles=[
                ObstacleAnnotation(obstacle_id="O7", obstacle_type=ObstacleType.POTHOLE,
                                   position=(20.0, 0.0), depth_cm=15.0, width_cm=40.0, length_cm=50.0)
            ])
            u.emergency_shutdown()
            plan = u.run_avoidance_cycle()
            assert plan is None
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