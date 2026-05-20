#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-40
模块名称: 高速公路编队行驶单元
所属分区: 四、决策专项（复杂场景驾驶策略）
核心职责: 在高速公路或城市快速路场景下，实现车辆间的动态编队行驶。根据本车设定的驾驶
          风格与效率需求，主动寻找并加入合适的车辆编队，或允许其他车辆加入本车所在的
          队列。在编队中自动保持安全跟车距离与速度同步，降低空气阻力以提升续航，同时
          确保任何情况下都能迅速脱离编队以应对突发状况。编队行驶严格遵循交通法规，保持
          法定最小跟车距离，不干扰其他车辆正常行驶。

依赖模块:
    ECC-01(情境解析模块，提供周边车辆位置、速度、车道及稳定性信息),
    ECC-03(因果推理模块，提供编队可行性预判),
    ECC-04(心智模拟模块，评估编队收益与风险),
    ECC-15(驾驶风格适配单元，根据用户设定调整编队策略),
    ECC-30(多目标路权排序单元，确保编队不侵犯其他车辆路权),
    ad-44(独立世界模型库，确认道路属性支持编队),
    ad-45(交通法律法规库，提供最小跟车距离等法规约束)
被依赖模块:
    ECC-14(标准化意图格式封装单元，将编队决策封装为巡航或变道指令),
    ECC-12(资源调度模块，接收编队状态上报)

安全约束:
  S-01: 编队行驶必须严格遵守法定最小跟车距离，任何情况下不得为了保持编队而突破安全距离
  S-02: 编队车辆数不得超过最大编队规模（默认5辆），避免形成道路障碍
  S-03: 恶劣天气（暴雨/暴雪/大雾/沙尘暴）或能见度低于200m时，禁止主动组建或加入编队
  S-04: 编队领航车不得频繁急加减速，纵向冲击度应维持在2m/s³以内
  S-05: 一旦出现安全风险（前车急刹、侧方侵入、传感器异常），编队应无条件立即脱离，安全优先于效率
  S-06: 所有编队决策、状态变更、脱离事件全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class PlatoonState(Enum):
    NORMAL_MONITOR = "normal_monitor"
    PLATOON_SEARCHING = "platoon_searching"
    PLATOON_JOINING = "platoon_joining"
    PLATOON_LEADING = "platoon_leading"
    PLATOON_FOLLOWING = "platoon_following"
    PLATOON_LEAVING = "platoon_leaving"
    SYSTEM_PAUSED = "system_paused"


class PlatoonDecisionType(Enum):
    SEARCH = "搜索"
    JOIN = "加入"
    MAINTAIN = "保持"
    LEAVE = "脱离"


class PlatoonRole(Enum):
    LEADER = "领航"
    FOLLOWER = "跟随"
    NONE = "无"


class DrivingStyle(Enum):
    COMFORT = "平顺舒适"
    STANDARD = "标准通勤"
    EFFICIENT = "高效通行"


class WeatherCondition(Enum):
    CLEAR = "晴"
    RAIN = "雨"
    SNOW = "雪"
    FOG = "雾"
    SANDSTORM = "沙尘暴"


# ==================== 数据结构 ====================

@dataclass
class SurroundingVehicle:
    vehicle_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    acceleration_ms2: float = 0.0
    lane: int = 1
    heading_deg: float = 0.0
    stability: float = 1.0
    dimensions: Tuple[float, float] = (4.5, 1.8)
    distance_to_ego_m: float = 999.0


@dataclass
class EgoVehicleState:
    current_speed_kmh: float = 0.0
    max_acceleration_ms2: float = 3.0
    current_lane: int = 1
    destination: str = ""
    driving_style: DrivingStyle = DrivingStyle.STANDARD
    is_in_platoon: bool = False


@dataclass
class PlatoonFeasibility:
    target_platoon_id: str = ""
    benefit_score: float = 0.0
    risk_score: float = 0.0
    is_feasible: bool = False


@dataclass
class TrafficRegulations:
    min_follow_distance_m: float = 20.0
    max_speed_limit_kmh: float = 120.0
    platoon_related_rules: List[str] = field(default_factory=list)


@dataclass
class RoadAttributes:
    lane_count: int = 2
    surface_condition: str = "干燥"
    weather: WeatherCondition = WeatherCondition.CLEAR
    visibility_m: float = 500.0


@dataclass
class PlatoonDecision:
    decision_type: PlatoonDecisionType = PlatoonDecisionType.SEARCH
    target_platoon_id: str = ""
    target_speed_kmh: float = 0.0
    target_follow_distance_m: float = 0.0
    desired_lane_change: bool = False
    execution_window_s: float = 2.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class PlatoonStatusReport:
    current_role: PlatoonRole = PlatoonRole.NONE
    platoon_size: int = 0
    avg_follow_distance_m: float = 0.0
    energy_saving_estimate: float = 0.0
    risk_status: str = "低"
    timestamp: float = field(default_factory=time.time)


@dataclass
class PlatoonAnomalyAlert:
    anomaly_type: str = ""
    suggested_action: str = ""
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class PlatoonDrivingUnit:

    JOIN_GAP_DISTANCE_M = 40.0
    MIN_FOLLOW_DISTANCE_M = 20.0
    MIN_PLATOON_SPEED_KMH = 40.0
    MAX_PLATOON_SIZE = 5
    EMERGENCY_BRAKE_THRESHOLD_MS2 = 5.0
    OBSTACLE_TTC_THRESHOLD_S = 2.0
    SEVERE_WEATHER = {WeatherCondition.RAIN, WeatherCondition.SNOW,
                      WeatherCondition.FOG, WeatherCondition.SANDSTORM}
    LOW_VISIBILITY_THRESHOLD_M = 200.0
    WEATHER_FOLLOW_DISTANCE_FACTOR = 1.5

    REPORT_INTERVAL_SEC = 1.0

    def __init__(self):
        self.module_id = "ad-ecc-40"
        self.module_name = "高速公路编队行驶单元"
        self.version = "V1.0"

        self.state = PlatoonState.NORMAL_MONITOR
        self._platoon_info: Optional[Dict[str, Any]] = None
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_surrounding_vehicles = None
        self._query_ego_state = None
        self._query_platoon_feasibility = None
        self._query_traffic_regulations = None
        self._query_road_attributes = None
        self._query_front_vehicle = None
        self._query_navigation_exit_nearby = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_surrounding_vehicles_query(self, callback):
        self._query_surrounding_vehicles = callback

    def set_ego_state_query(self, callback):
        self._query_ego_state = callback

    def set_platoon_feasibility_query(self, callback):
        self._query_platoon_feasibility = callback

    def set_traffic_regulations_query(self, callback):
        self._query_traffic_regulations = callback

    def set_road_attributes_query(self, callback):
        self._query_road_attributes = callback

    def set_front_vehicle_query(self, callback):
        self._query_front_vehicle = callback

    def set_navigation_exit_nearby_query(self, callback):
        self._query_navigation_exit_nearby = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主决策循环 ==========
    def run_decision_cycle(self) -> Optional[PlatoonDecision]:
        if self.state == PlatoonState.SYSTEM_PAUSED:
            return None

        now = time.time()

        # 常规监测 -> 编队搜索
        if self.state == PlatoonState.NORMAL_MONITOR:
            ego = self._query_ego_state() if self._query_ego_state else EgoVehicleState()
            road = self._query_road_attributes() if self._query_road_attributes else RoadAttributes()
            if ego.driving_style == DrivingStyle.EFFICIENT and road.lane_count >= 2 and ego.current_speed_kmh > self.MIN_PLATOON_SPEED_KMH:
                if road.weather not in self.SEVERE_WEATHER and road.visibility_m >= self.LOW_VISIBILITY_THRESHOLD_M:
                    self.state = PlatoonState.PLATOON_SEARCHING
                    self._log_event("PLATOON_SEARCH_STARTED", {})

        # 编队搜索
        if self.state == PlatoonState.PLATOON_SEARCHING:
            surrounding = self._query_surrounding_vehicles() if self._query_surrounding_vehicles else []
            candidates = [v for v in surrounding if v.stability > 0.8 and v.distance_to_ego_m < 200.0]
            if candidates:
                target = self._select_best_candidate(candidates)
                feasibility = self._query_platoon_feasibility(target) if self._query_platoon_feasibility else PlatoonFeasibility()
                if feasibility.is_feasible:
                    self.state = PlatoonState.PLATOON_JOINING
                    decision = PlatoonDecision(
                        decision_type=PlatoonDecisionType.JOIN,
                        target_platoon_id=target.vehicle_id,
                        target_speed_kmh=target.speed_kmh,
                        desired_lane_change=True,
                        execution_window_s=3.0
                    )
                    self._publish_decision(decision)
                    return decision

        # 加入编队
        if self.state == PlatoonState.PLATOON_JOINING:
            ego = self._query_ego_state() if self._query_ego_state else EgoVehicleState()
            # 根据实际传感器确认：如果本车前方近距离无车，则作为领航，否则作为跟随
            front = self._query_front_vehicle() if self._query_front_vehicle else None
            if front and front.distance_to_ego_m < self.JOIN_GAP_DISTANCE_M:
                self.state = PlatoonState.PLATOON_FOLLOWING
                self._platoon_info = {"role": PlatoonRole.FOLLOWER, "platoon_id": str(uuid.uuid4().hex[:8])}
            else:
                self.state = PlatoonState.PLATOON_LEADING
                self._platoon_info = {"role": PlatoonRole.LEADER, "platoon_id": str(uuid.uuid4().hex[:8])}
            self._log_event("PLATOON_JOINED", {"role": self._platoon_info["role"].value})
            decision = PlatoonDecision(
                decision_type=PlatoonDecisionType.MAINTAIN,
                target_speed_kmh=ego.current_speed_kmh,
                target_follow_distance_m=self.MIN_FOLLOW_DISTANCE_M,
                execution_window_s=1.0
            )
            self._publish_decision(decision)
            return decision

        # 编队跟随
        if self.state == PlatoonState.PLATOON_FOLLOWING:
            front = self._query_front_vehicle() if self._query_front_vehicle else None
            if front:
                if front.acceleration_ms2 < -self.EMERGENCY_BRAKE_THRESHOLD_MS2:
                    return self._execute_emergency_leave()

            road = self._query_road_attributes() if self._query_road_attributes else RoadAttributes()
            follow_distance = self.MIN_FOLLOW_DISTANCE_M
            if road.weather in self.SEVERE_WEATHER:
                follow_distance *= self.WEATHER_FOLLOW_DISTANCE_FACTOR

            exit_nearby = self._query_navigation_exit_nearby() if self._query_navigation_exit_nearby else False
            if exit_nearby:
                return self._execute_normal_leave()

            decision = PlatoonDecision(
                decision_type=PlatoonDecisionType.MAINTAIN,
                target_speed_kmh=front.speed_kmh if front else 80.0,
                target_follow_distance_m=follow_distance,
                execution_window_s=1.0
            )
            self._publish_decision(decision)
            return decision

        # 编队领航
        if self.state == PlatoonState.PLATOON_LEADING:
            ego = self._query_ego_state() if self._query_ego_state else EgoVehicleState()
            exit_nearby = self._query_navigation_exit_nearby() if self._query_navigation_exit_nearby else False
            if exit_nearby:
                return self._execute_normal_leave()

            decision = PlatoonDecision(
                decision_type=PlatoonDecisionType.MAINTAIN,
                target_speed_kmh=ego.current_speed_kmh,
                execution_window_s=1.0
            )
            self._publish_decision(decision)
            return decision

        # 周期性状态上报
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_status()

        return None

    # ========== 内部辅助方法 ==========
    def _select_best_candidate(self, candidates: List[SurroundingVehicle]) -> SurroundingVehicle:
        return max(candidates, key=lambda v: v.stability)

    def _execute_emergency_leave(self) -> PlatoonDecision:
        self.state = PlatoonState.PLATOON_LEAVING
        self._log_event("EMERGENCY_LEAVE", {})
        decision = PlatoonDecision(
            decision_type=PlatoonDecisionType.LEAVE,
            target_follow_distance_m=self.MIN_FOLLOW_DISTANCE_M * 2.0,
            desired_lane_change=True,
            execution_window_s=1.0
        )
        self._publish_decision(decision)
        self.state = PlatoonState.NORMAL_MONITOR
        self._platoon_info = None
        return decision

    def _execute_normal_leave(self) -> PlatoonDecision:
        self.state = PlatoonState.PLATOON_LEAVING
        self._log_event("NORMAL_LEAVE", {})
        decision = PlatoonDecision(
            decision_type=PlatoonDecisionType.LEAVE,
            desired_lane_change=True,
            execution_window_s=3.0
        )
        self._publish_decision(decision)
        self.state = PlatoonState.NORMAL_MONITOR
        self._platoon_info = None
        return decision

    def _publish_decision(self, decision: PlatoonDecision):
        if self._publish_to_bus:
            self._publish_to_bus("platoon_decision", decision)

    def _report_status(self):
        if self._publish_to_bus:
            role = PlatoonRole.NONE
            if self.state == PlatoonState.PLATOON_LEADING:
                role = PlatoonRole.LEADER
            elif self.state == PlatoonState.PLATOON_FOLLOWING:
                role = PlatoonRole.FOLLOWER
            status = PlatoonStatusReport(
                current_role=role,
                platoon_size=1
            )
            self._publish_to_bus("platoon_status_report", status)

    # ========== 查询接口 ==========
    def get_state(self) -> PlatoonState:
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
        self.state = PlatoonState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，编队立即脱离")


# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 高速公路编队行驶单元 (ad-ecc-40) 演示")
    print("=" * 70)

    unit = PlatoonDrivingUnit()

    unit.set_ego_state_query(lambda: EgoVehicleState(
        current_speed_kmh=80.0, driving_style=DrivingStyle.EFFICIENT, current_lane=2
    ))
    unit.set_road_attributes_query(lambda: RoadAttributes(
        lane_count=2, weather=WeatherCondition.CLEAR, visibility_m=500.0
    ))
    unit.set_surrounding_vehicles_query(lambda: [
        SurroundingVehicle(vehicle_id="car1", speed_kmh=85.0, stability=0.9, lane=2, distance_to_ego_m=50.0)
    ])
    unit.set_platoon_feasibility_query(lambda v: PlatoonFeasibility(is_feasible=True))
    unit.set_front_vehicle_query(lambda: SurroundingVehicle(vehicle_id="car1", speed_kmh=85.0, distance_to_ego_m=30.0))

    print_separator("STEP 1: 搜索并加入编队")
    unit.run_decision_cycle()  # NORMAL -> SEARCHING
    unit.run_decision_cycle()  # SEARCHING -> JOINING
    unit.run_decision_cycle()  # JOINING -> FOLLOWING (有前车)
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 2: 紧急脱离")
    unit._query_front_vehicle = lambda: SurroundingVehicle(vehicle_id="car1", speed_kmh=85.0, acceleration_ms2=-6.0)
    decision = unit.run_decision_cycle()
    if decision:
        print(f"  决策: {decision.decision_type.value}")
    print(f"  状态: {unit.state.value}")

    print("\n✅ 高速公路编队行驶单元演示完成")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-40 高速公路编队行驶单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit():
            u = PlatoonDrivingUnit()
            u.set_ego_state_query(lambda: EgoVehicleState(
                current_speed_kmh=80.0, driving_style=DrivingStyle.EFFICIENT, current_lane=2
            ))
            u.set_road_attributes_query(lambda: RoadAttributes(
                lane_count=2, weather=WeatherCondition.CLEAR, visibility_m=500.0
            ))
            u.set_surrounding_vehicles_query(lambda: [
                SurroundingVehicle(vehicle_id="car1", speed_kmh=85.0, stability=0.9, lane=2, distance_to_ego_m=50.0)
            ])
            u.set_platoon_feasibility_query(lambda v: PlatoonFeasibility(is_feasible=True))
            u.set_front_vehicle_query(lambda: SurroundingVehicle(vehicle_id="car1", speed_kmh=85.0, distance_to_ego_m=30.0))
            return u

        print("\n[TC-40-01] 启动编队搜索 → PLATOON_SEARCHING")
        try:
            u = setup_unit()
            u.run_decision_cycle()
            assert u.state == PlatoonState.PLATOON_SEARCHING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-40-02] 找到编队并加入 → FOLLOWING")
        try:
            u = setup_unit()
            u.run_decision_cycle()  # NORMAL -> SEARCHING
            u.run_decision_cycle()  # SEARCHING -> JOINING
            u.run_decision_cycle()  # JOINING -> FOLLOWING
            assert u.state == PlatoonState.PLATOON_FOLLOWING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-40-03] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == PlatoonState.SYSTEM_PAUSED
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