#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-38
模块名称: 匝道汇入汇出决策单元
所属分区: 四、决策专项（复杂场景驾驶策略）
核心职责: 在高速公路或城市快速路的匝道入口和出口区域，生成安全、平顺的汇入与汇出决策。
          汇入时，评估主路车流间隙，选择最佳汇入时机与速度，必要时在加速车道等待；汇出时，
          提前变道至最右侧车道，控制减速时机与轨迹，确保不干扰主路车流。严格执行匝道限速
          与让行规则，保障匝道区域的行车安全与通行效率。

依赖模块:
    ECC-01(情境解析模块，提供匝道几何结构、主路车流、加速/减速车道长度),
    ad-44(独立世界模型库，确认匝道类型与限速),
    ad-45(交通法律法规库，提供匝道让行规则与限速),
    ECC-30(多目标路权排序单元，提供主路车辆优先权排序),
    ECC-28(无标线路段虚拟车道划分单元，若无标线则提供车道参考)
被依赖模块:
    ECC-03(因果推理模块，消费匝道决策约束生成候选方案),
    ECC-04(心智模拟模块，消费匝道决策作为推演边界),
    ECC-14(标准化意图格式封装单元，将匝道决策封装为变道或加减速指令),
    ECC-12(资源调度模块，接收匝道决策状态上报)

安全约束:
  S-01: 主路车辆享有绝对优先权，本车汇入时不得干扰主路车流正常行驶
  S-02: 加速车道末端若仍无法汇入，允许停车等待，但不得倒车或逆行
  S-03: 错过出口时绝对禁止倒车、逆行或紧急制动，必须继续行驶至下一出口
  S-04: 匝道限速为法定硬约束，汇入与汇出过程中车速不得超过限速标志值
  S-05: 夜间、雨雪、大雾等低能见度天气，安全汇入间隙（TTC）应提高至1.5倍
  S-06: 所有匝道决策指令、异常事件全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class RampState(Enum):
    NORMAL_MONITOR = "normal_monitor"
    APPROACHING_RAMP = "approaching_ramp"
    MERGING_PREPARE = "merging_prepare"
    MERGING_EXECUTE = "merging_execute"
    EXITING_PREPARE = "exiting_prepare"
    EXITING_EXECUTE = "exiting_execute"
    RAMP_COMPLETED = "ramp_completed"
    YIELDING = "yielding"
    SYSTEM_PAUSED = "system_paused"


class RampType(Enum):
    ENTRANCE = "入口"
    EXIT = "出口"


class DecisionType(Enum):
    WAIT = "等待"
    MERGE = "汇入"
    LANE_CHANGE = "变道"
    DECELERATE = "减速"
    EXIT = "驶出"
    FORCE_MERGE = "强制汇入"
    STOP_AND_WAIT = "减速停车等待"
    CONTINUE_TO_NEXT = "继续行驶至下一出口"
    SIGNAL_WAIT = "信号灯等待"


class WeatherCondition(Enum):
    CLEAR = "晴"
    RAIN = "雨"
    SNOW = "雪"
    FOG = "雾"


class TrafficLightState(Enum):
    GREEN = "绿灯"
    RED = "红灯"
    NONE = "无信号灯"


# ==================== 数据结构 ====================

@dataclass
class RampGeometry:
    ramp_type: RampType = RampType.ENTRANCE
    acceleration_lane_length_m: float = 0.0
    deceleration_lane_length_m: float = 0.0
    ramp_curvature: float = 0.0
    speed_limit_kmh: float = 40.0
    has_traffic_light: bool = False
    traffic_light_state: TrafficLightState = TrafficLightState.NONE
    merge_point_position: Tuple[float, float] = (0.0, 0.0)
    timestamp: float = field(default_factory=time.time)


@dataclass
class MainRoadVehicle:
    vehicle_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    lane: int = 1
    estimated_merge_point_ttc_s: float = 999.0
    intent: str = "直行"


@dataclass
class EgoVehicleState:
    current_speed_kmh: float = 0.0
    position: Tuple[float, float] = (0.0, 0.0)
    current_lane: int = 1
    max_acceleration_ms2: float = 3.0


@dataclass
class WorldModelRamp:
    ramp_type: str = ""
    surface_condition: str = "干燥"
    weather_coefficient: float = 1.0
    weather: WeatherCondition = WeatherCondition.CLEAR


@dataclass
class RampRules:
    main_road_priority: bool = True
    ramp_speed_limit_kmh: float = 40.0
    use_acceleration_lane: bool = True
    no_stop_at_acceleration_lane_end: bool = False


@dataclass
class GlobalPathExitInfo:
    target_exit_number: int = 0
    distance_to_exit_m: float = 1000.0


@dataclass
class RampDecision:
    decision_type: DecisionType = DecisionType.WAIT
    target_speed_kmh: float = 0.0
    target_lane: int = 1
    safety_gap_ttc_s: float = 0.0
    execution_window_s: float = 3.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class RampStatusReport:
    current_state: RampState = RampState.NORMAL_MONITOR
    distance_to_merge_exit_m: float = 0.0
    wait_duration_s: float = 0.0
    decision_confidence: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class RampAnomalyAlert:
    anomaly_type: str = ""
    suggested_action: str = ""
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class RampMergeExitDecisionUnit:

    APPROACH_DISTANCE_M = 500.0
    SAFE_MERGE_TTC_S = 4.0
    MIN_MERGE_TTC_S = 2.0
    ACCEL_LANE_WARNING_M = 50.0
    EXIT_EARLY_DISTANCE_M = 500.0
    REPORT_INTERVAL_SEC = 1.0
    WEATHER_TTC_FACTOR = 1.5

    def __init__(self):
        self.module_id = "ad-ecc-38"
        self.module_name = "匝道汇入汇出决策单元"
        self.version = "V1.0"

        self.state = RampState.NORMAL_MONITOR
        self._ramp_info: Optional[RampGeometry] = None
        self._target_exit_number: int = 0
        self._wait_start_time: float = 0.0
        self._missed_exit: bool = False
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_ramp_geometry = None
        self._query_main_road_traffic = None
        self._query_ego_state = None
        self._query_wm_ramp = None
        self._query_ramp_rules = None
        self._query_right_of_way = None
        self._query_global_path_exit = None
        self._query_ego_in_accel_lane = None
        self._query_ego_in_decel_lane = None
        self._query_accel_lane_remaining_m = None
        self._query_decel_lane_available = None
        self._query_ego_merged = None
        self._query_ego_exited = None
        self._query_ego_passed_exit = None
        self._query_weather = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_ramp_geometry_query(self, callback): self._query_ramp_geometry = callback
    def set_main_road_traffic_query(self, callback): self._query_main_road_traffic = callback
    def set_ego_state_query(self, callback): self._query_ego_state = callback
    def set_wm_ramp_query(self, callback): self._query_wm_ramp = callback
    def set_ramp_rules_query(self, callback): self._query_ramp_rules = callback
    def set_right_of_way_query(self, callback): self._query_right_of_way = callback
    def set_global_path_exit_query(self, callback): self._query_global_path_exit = callback
    def set_ego_in_accel_lane_query(self, callback): self._query_ego_in_accel_lane = callback
    def set_ego_in_decel_lane_query(self, callback): self._query_ego_in_decel_lane = callback
    def set_accel_lane_remaining_query(self, callback): self._query_accel_lane_remaining_m = callback
    def set_decel_lane_available_query(self, callback): self._query_decel_lane_available = callback
    def set_ego_merged_query(self, callback): self._query_ego_merged = callback
    def set_ego_exited_query(self, callback): self._query_ego_exited = callback
    def set_ego_passed_exit_query(self, callback): self._query_ego_passed_exit = callback
    def set_weather_query(self, callback): self._query_weather = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    # ========== 主决策循环 ==========
    def run_decision_cycle(self) -> Optional[RampDecision]:
        if self.state == RampState.SYSTEM_PAUSED:
            return None

        now = time.time()

        # 常规监测 -> 接近匝道
        if self.state == RampState.NORMAL_MONITOR:
            ramp = self._query_ramp_geometry() if self._query_ramp_geometry else None
            if ramp:
                if ramp.ramp_type == RampType.ENTRANCE:
                    self.state = RampState.APPROACHING_RAMP
                    self._ramp_info = ramp
                    self._log_event("APPROACHING_ENTRANCE", {"speed_limit": ramp.speed_limit_kmh})
                elif ramp.ramp_type == RampType.EXIT:
                    path_exit = self._query_global_path_exit() if self._query_global_path_exit else None
                    if path_exit and path_exit.distance_to_exit_m < self.EXIT_EARLY_DISTANCE_M:
                        self.state = RampState.APPROACHING_RAMP
                        self._ramp_info = ramp
                        self._target_exit_number = path_exit.target_exit_number
                        self._log_event("APPROACHING_EXIT", {"exit_number": self._target_exit_number})

        # 接近匝道 -> 区分汇入/汇出准备
        if self.state == RampState.APPROACHING_RAMP:
            if self._ramp_info is None:
                self.state = RampState.NORMAL_MONITOR
                return None
            # 信号灯处理
            if self._ramp_info.has_traffic_light and self._ramp_info.traffic_light_state == TrafficLightState.RED:
                decision = RampDecision(
                    decision_type=DecisionType.SIGNAL_WAIT,
                    target_speed_kmh=0.0,
                    execution_window_s=2.0
                )
                self._publish_decision(decision)
                return decision

            if self._ramp_info.ramp_type == RampType.ENTRANCE:
                in_accel = self._query_ego_in_accel_lane() if self._query_ego_in_accel_lane else False
                if in_accel:
                    self.state = RampState.MERGING_PREPARE
                    decision = RampDecision(
                        decision_type=DecisionType.MERGE,
                        target_speed_kmh=self._ramp_info.speed_limit_kmh,
                        execution_window_s=2.0
                    )
                    self._publish_decision(decision)
                    return decision
            elif self._ramp_info.ramp_type == RampType.EXIT:
                ego = self._query_ego_state() if self._query_ego_state else EgoVehicleState()
                if ego.current_lane != 1:
                    decision = RampDecision(
                        decision_type=DecisionType.LANE_CHANGE,
                        target_lane=1,
                        target_speed_kmh=ego.current_speed_kmh,
                        execution_window_s=3.0
                    )
                    self._publish_decision(decision)
                    return decision
                else:
                    self.state = RampState.EXITING_PREPARE

        # 汇入准备 -> 寻找间隙或等待
        if self.state == RampState.MERGING_PREPARE:
            traffic = self._query_main_road_traffic() if self._query_main_road_traffic else []
            weather = self._query_weather() if self._query_weather else WeatherCondition.CLEAR

            ttc_threshold = self.SAFE_MERGE_TTC_S
            if weather in [WeatherCondition.RAIN, WeatherCondition.SNOW, WeatherCondition.FOG]:
                ttc_threshold *= self.WEATHER_TTC_FACTOR
                self._log_event("WEATHER_ADJUSTED", {"ttc_threshold": ttc_threshold})

            gap = self._find_best_gap(traffic, ttc_threshold)

            if gap:
                self.state = RampState.MERGING_EXECUTE
                decision = RampDecision(
                    decision_type=DecisionType.MERGE,
                    target_lane=1,
                    target_speed_kmh=gap.speed_kmh,
                    safety_gap_ttc_s=gap.estimated_merge_point_ttc_s,
                    execution_window_s=2.0
                )
                self._publish_decision(decision)
                return decision
            else:
                self.state = RampState.YIELDING
                self._wait_start_time = now
                remaining = self._query_accel_lane_remaining_m() if self._query_accel_lane_remaining_m else 999.0
                if remaining < self.ACCEL_LANE_WARNING_M:
                    self._log_event("ACCEL_LANE_WARNING", {"remaining_m": remaining})
                    min_gap = self._find_best_gap(traffic, self.MIN_MERGE_TTC_S)
                    if min_gap:
                        self.state = RampState.MERGING_EXECUTE
                        decision = RampDecision(
                            decision_type=DecisionType.FORCE_MERGE,
                            target_lane=1,
                            target_speed_kmh=min_gap.speed_kmh,
                            safety_gap_ttc_s=min_gap.estimated_merge_point_ttc_s,
                            execution_window_s=1.0
                        )
                        self._publish_decision(decision)
                        return decision
                    else:
                        decision = RampDecision(
                            decision_type=DecisionType.STOP_AND_WAIT,
                            target_speed_kmh=0.0,
                            execution_window_s=2.0
                        )
                        self._publish_decision(decision)
                        return decision

        # 等待让行 -> 检查是否出现间隙
        if self.state == RampState.YIELDING:
            traffic = self._query_main_road_traffic() if self._query_main_road_traffic else []
            weather = self._query_weather() if self._query_weather else WeatherCondition.CLEAR
            ttc_threshold = self.SAFE_MERGE_TTC_S
            if weather in [WeatherCondition.RAIN, WeatherCondition.SNOW, WeatherCondition.FOG]:
                ttc_threshold *= self.WEATHER_TTC_FACTOR
            gap = self._find_best_gap(traffic, ttc_threshold)
            if gap:
                self.state = RampState.MERGING_EXECUTE
                decision = RampDecision(
                    decision_type=DecisionType.MERGE,
                    target_lane=1,
                    target_speed_kmh=gap.speed_kmh,
                    safety_gap_ttc_s=gap.estimated_merge_point_ttc_s,
                    execution_window_s=2.0
                )
                self._publish_decision(decision)
                return decision

        # 汇入执行 -> 检查是否完成
        if self.state == RampState.MERGING_EXECUTE:
            merged = self._query_ego_merged() if self._query_ego_merged else False
            if merged:
                self.state = RampState.RAMP_COMPLETED
                self._log_event("MERGE_COMPLETED", {})

        # 汇出准备 -> 减速并进入减速车道
        if self.state == RampState.EXITING_PREPARE:
            decel_available = self._query_decel_lane_available() if self._query_decel_lane_available else True
            if not decel_available:
                # 减速车道不可用，提前在主路减速，必要时继续行驶至下一出口
                decision = RampDecision(
                    decision_type=DecisionType.DECELERATE,
                    target_speed_kmh=self._ramp_info.speed_limit_kmh if self._ramp_info else 40.0,
                    execution_window_s=3.0
                )
                self._publish_decision(decision)
                self._log_event("DECEL_LANE_BLOCKED", {})
                return decision

            in_decel = self._query_ego_in_decel_lane() if self._query_ego_in_decel_lane else False
            if in_decel:
                self.state = RampState.EXITING_EXECUTE
            else:
                speed_limit = self._ramp_info.speed_limit_kmh if self._ramp_info else 40.0
                decision = RampDecision(
                    decision_type=DecisionType.DECELERATE,
                    target_speed_kmh=speed_limit,
                    execution_window_s=3.0
                )
                self._publish_decision(decision)
                return decision

        # 汇出执行 -> 减速至匝道限速并驶出
        if self.state == RampState.EXITING_EXECUTE:
            exited = self._query_ego_exited() if self._query_ego_exited else False
            if exited:
                self.state = RampState.RAMP_COMPLETED
                self._log_event("EXIT_COMPLETED", {})

        # 匝道通过完成 -> 恢复正常
        if self.state == RampState.RAMP_COMPLETED:
            self.state = RampState.NORMAL_MONITOR
            self._ramp_info = None
            self._missed_exit = False

        # 错过出口检测
        if self.state in [RampState.APPROACHING_RAMP, RampState.EXITING_PREPARE, RampState.EXITING_EXECUTE]:
            passed = self._query_ego_passed_exit() if self._query_ego_passed_exit else False
            if passed and not self._missed_exit:
                self._missed_exit = True
                self._log_event("MISSED_EXIT", {})
                anomaly = RampAnomalyAlert(
                    anomaly_type="错过出口",
                    suggested_action="继续行驶至下一出口，重新规划路径"
                )
                if self._publish_to_bus:
                    self._publish_to_bus("ramp_anomaly_alert", anomaly)
                self.state = RampState.NORMAL_MONITOR

        # 周期性状态上报
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_status()

        return None

    # ========== 内部辅助方法 ==========
    def _find_best_gap(self, traffic: List[MainRoadVehicle],
                       required_ttc_s: float) -> Optional[MainRoadVehicle]:
        for vehicle in traffic:
            if vehicle.estimated_merge_point_ttc_s >= required_ttc_s and vehicle.lane == 1:
                return vehicle
        return None

    def _publish_decision(self, decision: RampDecision):
        if self._publish_to_bus:
            self._publish_to_bus("ramp_decision", decision)

    def _report_status(self):
        if self._publish_to_bus:
            status = RampStatusReport(
                current_state=self.state,
                wait_duration_s=time.time() - self._wait_start_time if self.state == RampState.YIELDING else 0.0
            )
            self._publish_to_bus("ramp_status_report", status)

    # ========== 查询接口 ==========
    def get_state(self) -> RampState:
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
        self.state = RampState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，暂停决策")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 匝道汇入汇出决策单元 (ad-ecc-38) 演示")
    print("=" * 70)

    unit = RampMergeExitDecisionUnit()

    unit.set_ramp_geometry_query(lambda: RampGeometry(
        ramp_type=RampType.ENTRANCE, speed_limit_kmh=60.0,
        acceleration_lane_length_m=200.0, has_traffic_light=False
    ))
    unit.set_ego_in_accel_lane_query(lambda: False)
    unit.set_ego_state_query(lambda: EgoVehicleState(current_speed_kmh=50.0, current_lane=1))
    unit.set_main_road_traffic_query(lambda: [
        MainRoadVehicle(vehicle_id="car1", speed_kmh=80.0, lane=1, estimated_merge_point_ttc_s=5.0)
    ])
    unit.set_weather_query(lambda: WeatherCondition.CLEAR)

    print_separator("STEP 1: 接近入口匝道")
    unit.run_decision_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 2: 进入加速车道准备汇入")
    unit.set_ego_in_accel_lane_query(lambda: True)
    unit.run_decision_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 3: 确认汇入完成")
    unit.set_ego_merged_query(lambda: True)
    unit.run_decision_cycle()
    print(f"  状态: {unit.state.value}")

    print("\n✅ 匝道汇入汇出决策单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-38 匝道汇入汇出决策单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(ramp_type=RampType.ENTRANCE, traffic=None, in_accel=False,
                       merged=False, weather=WeatherCondition.CLEAR):
            u = RampMergeExitDecisionUnit()
            u.set_ramp_geometry_query(lambda: RampGeometry(
                ramp_type=ramp_type, speed_limit_kmh=60.0,
                acceleration_lane_length_m=200.0, has_traffic_light=False
            ))
            u.set_ego_in_accel_lane_query(lambda: in_accel)
            u.set_ego_state_query(lambda: EgoVehicleState(current_speed_kmh=50.0, current_lane=1))
            u.set_main_road_traffic_query(lambda: traffic or [
                MainRoadVehicle(vehicle_id="car1", speed_kmh=80.0, lane=1, estimated_merge_point_ttc_s=5.0)
            ])
            u.set_ego_merged_query(lambda: merged)
            u.set_ego_exited_query(lambda: False)
            u.set_ego_passed_exit_query(lambda: False)
            u.set_weather_query(lambda: weather)
            u.set_accel_lane_remaining_query(lambda: 200.0)
            u.set_decel_lane_available_query(lambda: True)
            return u

        # TC-38-01: 接近入口匝道
        print("\n[TC-38-01] 接近入口匝道 → APPROACHING_RAMP")
        try:
            u = setup_unit()
            u.run_decision_cycle()
            assert u.state == RampState.APPROACHING_RAMP
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-38-02: 进入加速车道准备汇入
        print("\n[TC-38-02] 进入加速车道 → MERGING_PREPARE")
        try:
            u = setup_unit(in_accel=True)
            u.run_decision_cycle()
            assert u.state == RampState.MERGING_PREPARE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-38-03: 有安全间隙 → 执行汇入
        print("\n[TC-38-03] 有安全间隙 → MERGING_EXECUTE")
        try:
            u = setup_unit(in_accel=True)
            u.run_decision_cycle()  # 进入 MERGING_PREPARE
            u.run_decision_cycle()  # 寻找间隙
            assert u.state == RampState.MERGING_EXECUTE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-38-04: 汇入完成
        print("\n[TC-38-04] 汇入完成 → RAMP_COMPLETED")
        try:
            u = setup_unit(in_accel=True, merged=True)
            u.run_decision_cycle()
            u.state = RampState.MERGING_EXECUTE
            u.run_decision_cycle()
            assert u.state == RampState.RAMP_COMPLETED
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-38-05: 主路车流密集无间隙 → YIELDING
        print("\n[TC-38-05] 无安全间隙 → YIELDING")
        try:
            u = setup_unit(in_accel=True, traffic=[
                MainRoadVehicle(vehicle_id="car1", speed_kmh=80.0, lane=1, estimated_merge_point_ttc_s=1.0)
            ])
            u.run_decision_cycle()
            u.run_decision_cycle()
            assert u.state == RampState.YIELDING
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-38-06: 紧急熔断
        print("\n[TC-38-06] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == RampState.SYSTEM_PAUSED
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-38-07: 信号灯红灯等待
        print("\n[TC-38-07] 信号灯红灯 → SIGNAL_WAIT")
        try:
            u = RampMergeExitDecisionUnit()
            u.set_ramp_geometry_query(lambda: RampGeometry(
                ramp_type=RampType.ENTRANCE, speed_limit_kmh=60.0,
                has_traffic_light=True, traffic_light_state=TrafficLightState.RED
            ))
            u.set_ego_in_accel_lane_query(lambda: False)
            u.set_ego_state_query(lambda: EgoVehicleState(current_speed_kmh=50.0, current_lane=1))
            u.set_main_road_traffic_query(lambda: [])
            u.run_decision_cycle()
            assert u.state == RampState.APPROACHING_RAMP
            decision = u.run_decision_cycle()
            assert decision is not None
            assert decision.decision_type == DecisionType.SIGNAL_WAIT
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-38-08: 减速车道不可用
        print("\n[TC-38-08] 减速车道障碍物 → 提前减速")
        try:
            u = RampMergeExitDecisionUnit()
            u.set_ramp_geometry_query(lambda: RampGeometry(
                ramp_type=RampType.EXIT, speed_limit_kmh=40.0,
                has_traffic_light=False
            ))
            u.set_global_path_exit_query(lambda: GlobalPathExitInfo(target_exit_number=1, distance_to_exit_m=300))
            u.set_ego_state_query(lambda: EgoVehicleState(current_speed_kmh=80.0, current_lane=1))
            u.set_ego_in_decel_lane_query(lambda: False)
            u.set_decel_lane_available_query(lambda: False)
            u.run_decision_cycle()  # 进入 APPROACHING_RAMP
            u.run_decision_cycle()  # 出口，变道指令？已在最右侧
            decision = u.run_decision_cycle()  # EXITING_PREPARE
            assert decision is not None
            assert decision.decision_type == DecisionType.DECELERATE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()