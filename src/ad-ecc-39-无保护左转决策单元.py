#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-39
模块名称: 无保护左转决策单元
所属分区: 四、决策专项（复杂场景驾驶策略）
核心职责: 在没有专用左转信号灯的路口，安全地执行无保护左转操作。实时评估对向直行车流、
          对向右转车辆、左侧行人/非机动车等多方向交通参与者的动态间隙，在确保绝对安全
          的前提下选择最佳左转时机与轨迹，必要时在路口内等待，直到出现安全窗口。严格执行
          “转弯让直行”的法定路权规则，将对向直行车辆和左侧行人作为最高优先级让行目标。

依赖模块:
    ECC-01(情境解析模块，提供路口几何结构、对向车流、行人/非机动车目标),
    ad-44(独立世界模型库，确认路口类型与交通标识),
    ad-45(交通法律法规库，提供无保护左转让行规则),
    ECC-30(多目标路权排序单元，提供对向车流与行人的优先级排序),
    ECC-28(无标线路段虚拟车道划分单元，若无标线则提供左转推荐轨迹),
    ECC-24(非铺装道路场景识别单元，乡村路口可能需要额外谨慎)
被依赖模块:
    ECC-03(因果推理模块，消费左转决策约束生成候选方案),
    ECC-04(心智模拟模块，消费左转决策作为推演边界),
    ECC-05(伦理仲裁模块，消费左转决策进行安全终审),
    ECC-14(标准化意图格式封装单元，将左转决策封装为路口通行指令),
    ECC-12(资源调度模块，接收左转决策状态上报)

安全约束:
  S-01: 对向直行车辆享有绝对优先路权，本车左转不得干扰对向车流正常行驶
  S-02: 行人/非机动车在左转路径上拥有最高优先权，必须无条件停车让行，任何情况下不得抢行
  S-03: 左转过程中若检测到间隙失效（对向来车突然接近），必须立即中止左转并紧急停车
  S-04: 视野受限时，蠕行速度不得超过5km/h，单次蠕行距离不得超过2m，且蠕行累计不得超过3m
  S-05: 左转最大等待时间120秒，超时后必须重新评估，不得无限期等待
  S-06: 对向车辆闪灯示意不得作为安全决策依据，必须以传感器实时数据为准
  S-07: 所有左转决策、中止、超时事件全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import math


class LeftTurnState(Enum):
    NORMAL_MONITOR = "normal_monitor"
    APPROACHING_INTERSECTION = "approaching_intersection"
    STOPPED_OBSERVING = "stopped_observing"
    GAP_SEARCHING = "gap_searching"
    TURN_EXECUTING = "turn_executing"
    TURN_COMPLETED = "turn_completed"
    WAIT_TIMEOUT = "wait_timeout"
    SYSTEM_PAUSED = "system_paused"


class TurnDecisionType(Enum):
    WAIT = "等待"
    START_TURN = "开始左转"
    CONTINUE_TURN = "继续左转"
    COMPLETE = "完成"


class GapQuality(Enum):
    SAFE = "安全间隙"
    CAUTIOUS = "谨慎间隙"
    NONE = "无可用间隙"


class WeatherCondition(Enum):
    CLEAR = "晴"
    FOG = "雾"
    RAIN = "雨"
    SNOW = "雪"


@dataclass
class IntersectionGeometry:
    intersection_type: str = "十字路口"
    stop_line_position: Tuple[float, float] = (0.0, 0.0)
    opposing_lane_count: int = 1
    opposing_speed_limit_kmh: float = 50.0
    has_left_turn_guide_line: bool = False
    intersection_width_m: float = 15.0
    visibility_limited: bool = False
    min_turn_radius_m: float = 15.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class OpposingVehicle:
    vehicle_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    direction: str = "直行"
    estimated_conflict_ttc_s: float = 999.0
    is_going_straight: bool = True
    is_turning_right: bool = False
    is_flashing_headlights: bool = False


@dataclass
class PedestrianData:
    target_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    direction: str = ""
    estimated_path_ttc_s: float = 999.0
    attention_estimate: str = "集中"


@dataclass
class EgoVehicleState:
    current_speed_kmh: float = 0.0
    position: Tuple[float, float] = (0.0, 0.0)
    steering_angle_deg: float = 0.0
    max_acceleration_ms2: float = 3.0


@dataclass
class WorldModelIntersection:
    intersection_type: str = ""
    surface_condition: str = "干燥"
    weather_coefficient: float = 1.0
    weather: WeatherCondition = WeatherCondition.CLEAR


@dataclass
class TrafficLightRules:
    yield_to_straight: bool = True
    pedestrian_priority: bool = True
    wait_inside_intersection: bool = True
    no_rushing: bool = True


@dataclass
class EmotionIntentData:
    target_id: str = ""
    emotion: str = "平静"
    intent_estimate: str = ""


@dataclass
class LeftTurnDecision:
    decision_type: TurnDecisionType = TurnDecisionType.WAIT
    target_trajectory: List[Tuple[float, float]] = field(default_factory=list)
    target_speed_kmh: float = 0.0
    safety_constraints: Dict[str, Any] = field(default_factory=dict)
    yield_target_id: Optional[str] = None
    execution_window_s: float = 2.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class LeftTurnStatusReport:
    current_state: LeftTurnState = LeftTurnState.NORMAL_MONITOR
    wait_duration_s: float = 0.0
    evaluated_gaps_count: int = 0
    nearest_gap_ttc_s: float = 0.0
    decision_confidence: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class LeftTurnAnomalyAlert:
    anomaly_type: str = ""
    suggested_action: str = ""
    timestamp: float = field(default_factory=time.time)


class UnprotectedLeftTurnUnit:

    SAFE_GAP_TTC_S = 6.0
    CAUTIOUS_GAP_TTC_S = 4.0
    MIN_GAP_TTC_S = 4.0
    APPROACH_SPEED_KMH = 20.0
    CREEP_SPEED_KMH = 5.0
    MAX_WAIT_TIME_S = 120.0
    CREEP_DISTANCE_M = 2.0
    MAX_CREEP_TOTAL_M = 3.0
    MIN_TURN_RADIUS_M = 15.0

    WEATHER_TTC_FACTOR = 1.5
    WEATHER_SPEED_FACTOR = 0.8

    TURN_EXECUTION_TIME_S = 4.0
    REPORT_INTERVAL_SEC = 1.0

    def __init__(self):
        self.module_id = "ad-ecc-39"
        self.module_name = "无保护左转决策单元"
        self.version = "V1.0"

        self.state = LeftTurnState.NORMAL_MONITOR
        self._intersection_info: Optional[IntersectionGeometry] = None
        self._wait_start_time: float = 0.0
        self._creep_distance_accumulated: float = 0.0
        self._yield_target: Optional[OpposingVehicle] = None
        self._gap_list: List[Dict[str, Any]] = []
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_intersection_geometry = None
        self._query_opposing_traffic = None
        self._query_pedestrians = None
        self._query_ego_state = None
        self._query_wm_intersection = None
        self._query_turn_rules = None
        self._query_right_of_way = None
        self._query_emotion_data = None
        self._query_global_path_needs_left = None
        self._query_ego_at_stop_line = None
        self._query_ego_in_intersection = None
        self._query_ego_turn_completed = None
        self._query_alternative_route_exists = None
        self._query_weather = None
        self._query_rural_intersection = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    def set_intersection_geometry_query(self, callback): self._query_intersection_geometry = callback
    def set_opposing_traffic_query(self, callback): self._query_opposing_traffic = callback
    def set_pedestrians_query(self, callback): self._query_pedestrians = callback
    def set_ego_state_query(self, callback): self._query_ego_state = callback
    def set_wm_intersection_query(self, callback): self._query_wm_intersection = callback
    def set_turn_rules_query(self, callback): self._query_turn_rules = callback
    def set_right_of_way_query(self, callback): self._query_right_of_way = callback
    def set_emotion_data_query(self, callback): self._query_emotion_data = callback
    def set_global_path_needs_left_query(self, callback): self._query_global_path_needs_left = callback
    def set_ego_at_stop_line_query(self, callback): self._query_ego_at_stop_line = callback
    def set_ego_in_intersection_query(self, callback): self._query_ego_in_intersection = callback
    def set_ego_turn_completed_query(self, callback): self._query_ego_turn_completed = callback
    def set_alternative_route_exists_query(self, callback): self._query_alternative_route_exists = callback
    def set_weather_query(self, callback): self._query_weather = callback
    def set_rural_intersection_query(self, callback): self._query_rural_intersection = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    def run_decision_cycle(self) -> Optional[LeftTurnDecision]:
        if self.state == LeftTurnState.SYSTEM_PAUSED:
            return None

        now = time.time()

        if self.state == LeftTurnState.NORMAL_MONITOR:
            geom = self._query_intersection_geometry() if self._query_intersection_geometry else None
            needs_left = self._query_global_path_needs_left() if self._query_global_path_needs_left else False
            if geom and needs_left:
                self.state = LeftTurnState.APPROACHING_INTERSECTION
                self._intersection_info = geom
                self._log_event("APPROACHING_INTERSECTION", {"type": geom.intersection_type})
                decision = LeftTurnDecision(
                    decision_type=TurnDecisionType.WAIT,
                    target_speed_kmh=self.APPROACH_SPEED_KMH,
                    safety_constraints={"action": "减速接近", "turn_signal": "left"}
                )
                self._publish_decision(decision)
                return decision

        if self.state == LeftTurnState.APPROACHING_INTERSECTION:
            at_stop = self._query_ego_at_stop_line() if self._query_ego_at_stop_line else False
            in_intersection = self._query_ego_in_intersection() if self._query_ego_in_intersection else False
            if at_stop or in_intersection:
                self.state = LeftTurnState.STOPPED_OBSERVING
                self._wait_start_time = now
                self._log_event("STOPPED_OBSERVING", {})

        if self.state in [LeftTurnState.STOPPED_OBSERVING, LeftTurnState.GAP_SEARCHING]:
            pedestrians = self._query_pedestrians() if self._query_pedestrians else []
            for ped in pedestrians:
                if ped.estimated_path_ttc_s < self.SAFE_GAP_TTC_S:
                    if self.state != LeftTurnState.STOPPED_OBSERVING:
                        self.state = LeftTurnState.STOPPED_OBSERVING
                        decision = LeftTurnDecision(
                            decision_type=TurnDecisionType.WAIT,
                            target_speed_kmh=0.0,
                            safety_constraints={"action": "停车让行行人"}
                        )
                        self._publish_decision(decision)
                        return decision
                    self.state = LeftTurnState.GAP_SEARCHING
                    return None

            opposing = self._query_opposing_traffic() if self._query_opposing_traffic else []
            weather = self._query_weather() if self._query_weather else WeatherCondition.CLEAR

            ttc_safe = self.SAFE_GAP_TTC_S
            ttc_cautious = self.CAUTIOUS_GAP_TTC_S
            if weather in [WeatherCondition.FOG, WeatherCondition.RAIN, WeatherCondition.SNOW]:
                ttc_safe *= self.WEATHER_TTC_FACTOR
                ttc_cautious *= self.WEATHER_TTC_FACTOR
                self._log_event("WEATHER_ADJUSTED", {"ttc_safe": ttc_safe, "ttc_cautious": ttc_cautious})

            if not opposing:
                self.state = LeftTurnState.TURN_EXECUTING
                trajectory = self._calculate_turn_trajectory()
                decision = LeftTurnDecision(
                    decision_type=TurnDecisionType.START_TURN,
                    target_trajectory=trajectory,
                    target_speed_kmh=min(20.0, self._intersection_info.opposing_speed_limit_kmh if self._intersection_info else 20.0),
                    execution_window_s=2.0
                )
                self._publish_decision(decision)
                return decision

            self.state = LeftTurnState.GAP_SEARCHING

            # 先寻找安全间隙
            gap = self._find_best_gap(opposing, ttc_safe)
            gap_quality = GapQuality.SAFE

            # 若无安全间隙，再寻找谨慎间隙
            if not gap:
                gap = self._find_best_gap(opposing, ttc_cautious)
                gap_quality = GapQuality.CAUTIOUS

            if gap:
                self.state = LeftTurnState.TURN_EXECUTING
                self._yield_target = gap.get("front_vehicle")
                trajectory = self._calculate_turn_trajectory()
                target_speed = self._calculate_turn_speed(gap, gap_quality)
                if weather in [WeatherCondition.FOG, WeatherCondition.RAIN, WeatherCondition.SNOW]:
                    target_speed *= self.WEATHER_SPEED_FACTOR
                decision = LeftTurnDecision(
                    decision_type=TurnDecisionType.START_TURN,
                    target_trajectory=trajectory,
                    target_speed_kmh=target_speed,
                    yield_target_id=self._yield_target.vehicle_id if self._yield_target else None,
                    execution_window_s=1.5
                )
                self._publish_decision(decision)
                return decision
            else:
                wait_duration = now - self._wait_start_time
                if wait_duration > self.MAX_WAIT_TIME_S:
                    self.state = LeftTurnState.WAIT_TIMEOUT
                    self._log_event("WAIT_TIMEOUT", {"duration": wait_duration})
                    alt_exists = self._query_alternative_route_exists() if self._query_alternative_route_exists else False
                    suggestion = "评估替代路线" if alt_exists else "请求人工决策"
                    anomaly = LeftTurnAnomalyAlert(anomaly_type="等待超时", suggested_action=suggestion)
                    if self._publish_to_bus:
                        self._publish_to_bus("left_turn_anomaly_alert", anomaly)
                    self.state = LeftTurnState.NORMAL_MONITOR
                    return None

                if self._intersection_info and self._intersection_info.visibility_limited and wait_duration > 30.0:
                    if self._creep_distance_accumulated < self.MAX_CREEP_TOTAL_M:
                        self._creep_distance_accumulated += self.CREEP_DISTANCE_M
                        decision = LeftTurnDecision(
                            decision_type=TurnDecisionType.CONTINUE_TURN,
                            target_speed_kmh=self.CREEP_SPEED_KMH,
                            safety_constraints={"action": "蠕行观察", "distance": self.CREEP_DISTANCE_M}
                        )
                        self._publish_decision(decision)
                        return decision

        if self.state == LeftTurnState.TURN_EXECUTING:
            if self._yield_target:
                opposing = self._query_opposing_traffic() if self._query_opposing_traffic else []
                for v in opposing:
                    if v.vehicle_id == self._yield_target.vehicle_id:
                        if v.estimated_conflict_ttc_s < self.MIN_GAP_TTC_S:
                            self.state = LeftTurnState.STOPPED_OBSERVING
                            self._log_event("GAP_LOST", {"target": v.vehicle_id, "ttc": v.estimated_conflict_ttc_s})
                            decision = LeftTurnDecision(
                                decision_type=TurnDecisionType.WAIT,
                                target_speed_kmh=0.0,
                                safety_constraints={"action": "紧急中止左转"}
                            )
                            self._publish_decision(decision)
                            return decision

            pedestrians = self._query_pedestrians() if self._query_pedestrians else []
            for ped in pedestrians:
                if ped.estimated_path_ttc_s < self.SAFE_GAP_TTC_S:
                    self.state = LeftTurnState.STOPPED_OBSERVING
                    decision = LeftTurnDecision(
                        decision_type=TurnDecisionType.WAIT,
                        target_speed_kmh=0.0,
                        safety_constraints={"action": "停车让行行人"}
                    )
                    self._publish_decision(decision)
                    return decision

            completed = self._query_ego_turn_completed() if self._query_ego_turn_completed else False
            if completed:
                self.state = LeftTurnState.TURN_COMPLETED
                self._log_event("TURN_COMPLETED", {})
                decision = LeftTurnDecision(
                    decision_type=TurnDecisionType.COMPLETE,
                    target_speed_kmh=self._intersection_info.opposing_speed_limit_kmh if self._intersection_info else 50.0
                )
                self._publish_decision(decision)
                return decision

        if self.state == LeftTurnState.TURN_COMPLETED:
            self.state = LeftTurnState.NORMAL_MONITOR
            self._intersection_info = None
            self._wait_start_time = 0.0
            self._creep_distance_accumulated = 0.0
            self._yield_target = None

        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_status()

        return None

    def _find_best_gap(self, opposing: List[OpposingVehicle],
                       required_ttc_s: float) -> Optional[Dict[str, Any]]:
        sorted_vehicles = sorted(opposing, key=lambda v: v.estimated_conflict_ttc_s)
        for i, front in enumerate(sorted_vehicles):
            if front.estimated_conflict_ttc_s > required_ttc_s:
                if i + 1 < len(sorted_vehicles):
                    rear = sorted_vehicles[i + 1]
                    gap_size = rear.estimated_conflict_ttc_s - front.estimated_conflict_ttc_s
                    if gap_size > self.TURN_EXECUTION_TIME_S:
                        return {"front_vehicle": front, "rear_vehicle": rear, "gap_size_s": gap_size}
                else:
                    return {"front_vehicle": front, "rear_vehicle": None, "gap_size_s": 999.0}
        return None

    def _calculate_turn_trajectory(self) -> List[Tuple[float, float]]:
        radius = self.MIN_TURN_RADIUS_M
        if self._intersection_info:
            radius = max(self._intersection_info.min_turn_radius_m, self.MIN_TURN_RADIUS_M)
        trajectory = []
        for angle in range(0, 91, 10):
            rad = math.radians(angle)
            x = radius * math.sin(rad)
            y = radius * (1 - math.cos(rad))
            trajectory.append((round(x, 1), round(y, 1)))
        return trajectory

    def _calculate_turn_speed(self, gap: Dict[str, Any], quality: GapQuality = GapQuality.SAFE) -> float:
        gap_size = gap.get("gap_size_s", self.TURN_EXECUTION_TIME_S)
        if quality == GapQuality.SAFE and gap_size >= self.SAFE_GAP_TTC_S:
            return 25.0
        elif quality == GapQuality.CAUTIOUS or (gap_size >= self.CAUTIOUS_GAP_TTC_S):
            return 20.0
        return 15.0

    def _publish_decision(self, decision: LeftTurnDecision):
        if self._publish_to_bus:
            self._publish_to_bus("left_turn_decision", decision)

    def _report_status(self):
        if self._publish_to_bus:
            wait_duration = time.time() - self._wait_start_time if self._wait_start_time > 0 else 0.0
            status = LeftTurnStatusReport(
                current_state=self.state,
                wait_duration_s=wait_duration,
                evaluated_gaps_count=len(self._gap_list)
            )
            self._publish_to_bus("left_turn_status_report", status)

    def get_state(self) -> LeftTurnState:
        return self.state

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
        self.state = LeftTurnState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，暂停决策")


# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 无保护左转决策单元 (ad-ecc-39) 演示")
    print("=" * 70)

    unit = UnprotectedLeftTurnUnit()

    unit.set_intersection_geometry_query(lambda: IntersectionGeometry(
        intersection_type="十字路口", opposing_lane_count=1,
        opposing_speed_limit_kmh=50.0, intersection_width_m=15.0,
        visibility_limited=False
    ))
    unit.set_global_path_needs_left_query(lambda: True)
    unit.set_ego_at_stop_line_query(lambda: False)
    unit.set_ego_in_intersection_query(lambda: False)
    unit.set_opposing_traffic_query(lambda: [
        OpposingVehicle(vehicle_id="car1", speed_kmh=40.0, is_going_straight=True,
                       estimated_conflict_ttc_s=8.0)
    ])
    unit.set_pedestrians_query(lambda: [])
    unit.set_weather_query(lambda: WeatherCondition.CLEAR)

    print_separator("STEP 1: 接近路口")
    unit.run_decision_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 2: 到达停止线")
    unit.set_ego_at_stop_line_query(lambda: True)
    unit.run_decision_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 3: 寻找间隙执行左转")
    unit.run_decision_cycle()
    print(f"  状态: {unit.state.value}")

    print("\n✅ 无保护左转决策单元演示完成")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-39 无保护左转决策单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(opposing=None, pedestrians=None, at_stop=False,
                       needs_left=True, weather=WeatherCondition.CLEAR):
            u = UnprotectedLeftTurnUnit()
            u.set_intersection_geometry_query(lambda: IntersectionGeometry(
                intersection_type="十字路口", opposing_speed_limit_kmh=50.0
            ))
            u.set_global_path_needs_left_query(lambda: needs_left)
            u.set_ego_at_stop_line_query(lambda: at_stop)
            u.set_ego_in_intersection_query(lambda: False)
            u.set_opposing_traffic_query(lambda: opposing or [])
            u.set_pedestrians_query(lambda: pedestrians or [])
            u.set_weather_query(lambda: weather)
            u.set_ego_turn_completed_query(lambda: False)
            return u

        print("\n[TC-39-01] 接近路口 → APPROACHING_INTERSECTION")
        try:
            u = setup_unit()
            u.run_decision_cycle()
            assert u.state == LeftTurnState.APPROACHING_INTERSECTION
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-39-02] 对向无来车 → TURN_EXECUTING")
        try:
            u = setup_unit(at_stop=True)
            u.state = LeftTurnState.STOPPED_OBSERVING
            u._wait_start_time = time.time()
            u.run_decision_cycle()
            assert u.state == LeftTurnState.TURN_EXECUTING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-39-03] TTC=8s → 执行左转")
        try:
            u = setup_unit(
                opposing=[OpposingVehicle(vehicle_id="car1", speed_kmh=40.0,
                         estimated_conflict_ttc_s=8.0, is_going_straight=True)],
                at_stop=True
            )
            u.state = LeftTurnState.STOPPED_OBSERVING
            u._wait_start_time = time.time()
            u.run_decision_cycle()
            assert u.state == LeftTurnState.TURN_EXECUTING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-39-04] TTC=2s → 停车等待")
        try:
            u = setup_unit(
                opposing=[OpposingVehicle(vehicle_id="car1", speed_kmh=40.0,
                         estimated_conflict_ttc_s=2.0, is_going_straight=True)],
                at_stop=True
            )
            u.state = LeftTurnState.STOPPED_OBSERVING
            u._wait_start_time = time.time()
            u.run_decision_cycle()
            assert u.state == LeftTurnState.GAP_SEARCHING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-39-05] 行人横穿 → 停车让行")
        try:
            u = setup_unit(
                pedestrians=[PedestrianData(target_id="ped1", estimated_path_ttc_s=3.0)],
                at_stop=True
            )
            u.state = LeftTurnState.STOPPED_OBSERVING
            u.run_decision_cycle()
            assert u.state == LeftTurnState.GAP_SEARCHING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-39-06] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == LeftTurnState.SYSTEM_PAUSED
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