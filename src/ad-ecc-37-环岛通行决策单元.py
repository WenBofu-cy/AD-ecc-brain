#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-37
模块名称: 环岛通行决策单元
所属分区: 四、决策专项（复杂场景驾驶策略）
核心职责: 实时识别环岛结构，依据交通法规中"环岛内车辆优先"的铁律，生成进入环岛前
          的让行决策、进入时机的判断、环岛内车道选择与绕行策略，以及驶出环岛的时机与
          轨迹。确保在环岛场景下，车辆能够安全、平顺且合规地通行，避免与环岛内车辆发生
          路权冲突。

依赖模块:
    ECC-01(情境解析模块，提供环岛几何结构、交通标志、环岛内目标列表),
    ad-44(独立世界模型库，确认环岛道路类型),
    ad-45(交通法律法规库，提供环岛让行规则),
    ECC-30(多目标路权排序单元，提供环岛内车辆的优先级排序),
    ECC-28(无标线路段虚拟车道划分单元，若环岛内无标线则提供虚拟车道参考)
被依赖模块:
    ECC-03(因果推理模块，消费环岛决策约束生成候选方案),
    ECC-04(心智模拟模块，消费环岛决策作为推演边界),
    ECC-14(标准化意图格式封装单元，将环岛决策封装为路口通行指令),
    ECC-12(资源调度模块，接收环岛决策状态上报)

安全约束:
  S-01: 环岛内车辆拥有绝对优先权，本车进入环岛前必须确保不干扰环岛内正常行驶的车辆
  S-02: 错过出口时绝对禁止倒车或逆行，必须继续绕行至下一出口
  S-03: 环岛内行驶速度严格限制在环岛限速以内（无标志时默认≤30km/h）
  S-04: 驶出环岛必须提前开启右转向灯，并确保不妨碍右侧非机动车或行人
  S-05: 行人/非机动车在环岛出入口横穿时，必须停车让行
  S-06: 所有环岛决策指令全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class RoundaboutState(Enum):
    NORMAL_MONITOR = "normal_monitor"
    ROUNDABOUT_DETECTING = "roundabout_detecting"
    APPROACHING_YIELD = "approaching_yield"
    YIELDING_AT_ENTRY = "yielding_at_entry"
    ENTERING_ROUNDABOUT = "entering_roundabout"
    CIRCULATING = "circulating"
    EXITING_ROUNDABOUT = "exiting_roundabout"
    SYSTEM_PAUSED = "system_paused"


class DecisionType(Enum):
    YIELD_WAIT = "等待让行"
    ENTER = "进入环岛"
    CONTINUE_CIRCULATE = "继续绕行"
    EXIT = "驶出环岛"


class LaneChoice(Enum):
    OUTER = "外侧车道"
    INNER = "内侧车道"


class ExitSide(Enum):
    FIRST = "第一出口（右转）"
    SECOND = "第二出口（直行）"
    THIRD_PLUS = "第三及以上出口（左转/掉头）"


# ==================== 数据结构 ====================

@dataclass
class RoundaboutGeometry:
    sign_detected: bool = False
    central_island_diameter_m: float = 0.0
    entry_count: int = 4
    exit_count: int = 4
    lane_count: int = 1
    has_traffic_light: bool = False
    distance_to_entry_m: float = 100.0


@dataclass
class RoundaboutTarget:
    target_id: str = ""
    target_type: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    direction: str = ""
    estimated_trajectory: List[Tuple[float, float]] = field(default_factory=list)
    is_in_roundabout: bool = True


@dataclass
class WorldModelRoundabout:
    roundabout_type: str = "标准环岛"
    road_grade: str = "城市道路"
    surface_condition: str = "干燥"
    default_speed_limit_kmh: float = 30.0


@dataclass
class RoundaboutRules:
    yield_to_circulating: bool = True
    enter_left_signal: bool = False
    exit_right_signal: bool = True
    outer_lane_exit_only: bool = True


@dataclass
class VirtualLaneReference:
    recommended_centerline: List[Tuple[float, float]] = field(default_factory=list)
    lane_width_m: float = 3.0


@dataclass
class RoundaboutDecision:
    decision_type: DecisionType = DecisionType.YIELD_WAIT
    target_lane: Optional[LaneChoice] = None
    target_speed_kmh: float = 0.0
    yield_target_id: Optional[str] = None
    expected_execution_window_s: float = 3.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class RoundaboutStatusReport:
    current_state: RoundaboutState = RoundaboutState.NORMAL_MONITOR
    distance_to_exit_m: float = 0.0
    estimated_exit_time_s: float = 0.0
    missed_exits: int = 0
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class RoundaboutDecisionUnit:

    DETECTION_DISTANCE_M = 80.0
    YIELD_LINE_DISTANCE_M = 30.0
    SAFE_ENTRY_GAP_S = 3.0
    MAX_MISSED_EXITS = 2
    DEFAULT_SPEED_LIMIT_KMH = 30.0
    REPORT_INTERVAL_SEC = 1.0

    def __init__(self):
        self.module_id = "ad-ecc-37"
        self.module_name = "环岛通行决策单元"
        self.version = "V1.0"

        self.state = RoundaboutState.NORMAL_MONITOR
        self._geometry: Optional[RoundaboutGeometry] = None
        self._target_exit_index: int = 0
        self._current_exit_index: int = 0
        self._lap_counter: int = 0
        self._yield_target: Optional[RoundaboutTarget] = None
        self._last_report_time: float = 0.0
        self._passed_exits: int = 0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_roundabout_features = None
        self._query_roundabout_targets = None
        self._query_wm_roundabout = None
        self._query_roundabout_rules = None
        self._query_right_of_way = None
        self._query_virtual_lane = None
        self._query_global_path_exit_index = None
        self._query_ego_distance_to_entry = None
        self._query_ego_distance_to_exit = None
        self._query_special_vehicle_detected = None
        self._query_pedestrians_crossing = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_roundabout_features_query(self, callback): self._query_roundabout_features = callback
    def set_roundabout_targets_query(self, callback): self._query_roundabout_targets = callback
    def set_wm_roundabout_query(self, callback): self._query_wm_roundabout = callback
    def set_roundabout_rules_query(self, callback): self._query_roundabout_rules = callback
    def set_right_of_way_query(self, callback): self._query_right_of_way = callback
    def set_virtual_lane_query(self, callback): self._query_virtual_lane = callback
    def set_global_path_exit_index_query(self, callback): self._query_global_path_exit_index = callback
    def set_ego_distance_to_entry_query(self, callback): self._query_ego_distance_to_entry = callback
    def set_ego_distance_to_exit_query(self, callback): self._query_ego_distance_to_exit = callback
    def set_special_vehicle_detected_query(self, callback): self._query_special_vehicle_detected = callback
    def set_pedestrians_crossing_query(self, callback): self._query_pedestrians_crossing = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    # ========== 主决策循环 ==========
    def run_decision_cycle(self) -> Optional[RoundaboutDecision]:
        if self.state == RoundaboutState.SYSTEM_PAUSED:
            return None

        now = time.time()

        if self.state == RoundaboutState.NORMAL_MONITOR:
            features = self._query_roundabout_features() if self._query_roundabout_features else None
            if features and (features.sign_detected or features.central_island_diameter_m > 0):
                self.state = RoundaboutState.ROUNDABOUT_DETECTING
                self._geometry = features
                self._target_exit_index = self._query_global_path_exit_index() if self._query_global_path_exit_index else 1
                self._lap_counter = 0
                self._passed_exits = 0
                self._log_event("ROUNDABOUT_DETECTED", {"diameter": features.central_island_diameter_m})

        if self.state == RoundaboutState.ROUNDABOUT_DETECTING:
            distance = self._query_ego_distance_to_entry() if self._query_ego_distance_to_entry else 999.0
            if distance < self.YIELD_LINE_DISTANCE_M:
                self.state = RoundaboutState.APPROACHING_YIELD

        if self.state == RoundaboutState.APPROACHING_YIELD:
            targets = self._query_roundabout_targets() if self._query_roundabout_targets else []
            right_of_way = self._query_right_of_way() if self._query_right_of_way else []

            yield_target = None
            for target in targets:
                if target.is_in_roundabout:
                    # 结合路权排序确认优先级
                    priority_high = any(
                        r.get("target_id") == target.target_id and r.get("priority") == "high"
                        for r in right_of_way
                    )
                    ttc = self._estimate_ttc(target)
                    if ttc < self.SAFE_ENTRY_GAP_S and priority_high:
                        yield_target = target
                        break

            if self._query_pedestrians_crossing and self._query_pedestrians_crossing():
                yield_target = RoundaboutTarget(target_id="pedestrian", target_type="行人", is_in_roundabout=True)
                self._log_event("PEDESTRIAN_DETECTED", {})

            if yield_target:
                self.state = RoundaboutState.YIELDING_AT_ENTRY
                self._yield_target = yield_target
                decision = RoundaboutDecision(
                    decision_type=DecisionType.YIELD_WAIT,
                    target_speed_kmh=0.0,
                    yield_target_id=yield_target.target_id
                )
                self._publish_decision(decision)
                self._log_event("YIELDING", {"target": yield_target.target_id})
                return decision
            else:
                self.state = RoundaboutState.ENTERING_ROUNDABOUT

        if self.state == RoundaboutState.YIELDING_AT_ENTRY:
            if self._yield_target:
                ttc = self._estimate_ttc(self._yield_target)
                if ttc >= self.SAFE_ENTRY_GAP_S or not self._is_target_still_present(self._yield_target):
                    self.state = RoundaboutState.ENTERING_ROUNDABOUT
                    self._yield_target = None
            else:
                self.state = RoundaboutState.ENTERING_ROUNDABOUT

        if self.state == RoundaboutState.ENTERING_ROUNDABOUT:
            lane = self._select_entry_lane()
            speed_limit = self._get_speed_limit()
            decision = RoundaboutDecision(
                decision_type=DecisionType.ENTER,
                target_lane=lane,
                target_speed_kmh=speed_limit,
                expected_execution_window_s=2.0
            )
            self._publish_decision(decision)
            self.state = RoundaboutState.CIRCULATING
            self._log_event("ENTERING_ROUNDABOUT", {"lane": lane.value if lane else "unknown"})
            return decision

        if self.state == RoundaboutState.CIRCULATING:
            if self._query_special_vehicle_detected and self._query_special_vehicle_detected():
                self._log_event("EMERGENCY_VEHICLE_IN_ROUNDABOUT", {})
                decision = RoundaboutDecision(
                    decision_type=DecisionType.YIELD_WAIT,
                    target_speed_kmh=0.0,
                    yield_target_id="emergency"
                )
                self._publish_decision(decision)
                return decision

            current_exit = self._get_current_exit_number()
            if current_exit == self._target_exit_index:
                self.state = RoundaboutState.EXITING_ROUNDABOUT
            elif current_exit == self._target_exit_index - 1:
                lane = self._get_current_lane()
                if lane == LaneChoice.INNER:
                    decision = RoundaboutDecision(
                        decision_type=DecisionType.CONTINUE_CIRCULATE,
                        target_lane=LaneChoice.OUTER,
                        target_speed_kmh=self._get_speed_limit(),
                        expected_execution_window_s=2.0
                    )
                    self._publish_decision(decision)
                    return decision
            elif current_exit > self._target_exit_index:
                self._lap_counter += 1
                self._log_event("MISSED_EXIT", {"lap": self._lap_counter})
                if self._lap_counter > self.MAX_MISSED_EXITS:
                    self._log_event("MAX_MISSED_EXITS", {})
                    if self._publish_to_bus:
                        self._publish_to_bus("roundabout_anomaly", {
                            "type": "max_missed_exits",
                            "laps": self._lap_counter,
                            "suggestion": "请求人工干预或寻找安全停车点"
                        })
                    decision = RoundaboutDecision(
                        decision_type=DecisionType.CONTINUE_CIRCULATE,
                        target_speed_kmh=min(self._get_speed_limit(), 15.0),
                        expected_execution_window_s=2.0
                    )
                    self._publish_decision(decision)
                    return decision
                # 重置出口计数，继续绕行
                self._passed_exits = 0

            decision = RoundaboutDecision(
                decision_type=DecisionType.CONTINUE_CIRCULATE,
                target_lane=self._get_current_lane(),
                target_speed_kmh=self._get_speed_limit(),
                expected_execution_window_s=2.0
            )
            self._publish_decision(decision)
            return decision

        if self.state == RoundaboutState.EXITING_ROUNDABOUT:
            decision = RoundaboutDecision(
                decision_type=DecisionType.EXIT,
                target_lane=LaneChoice.OUTER,
                target_speed_kmh=self._get_speed_limit(),
                expected_execution_window_s=2.0
            )
            self._publish_decision(decision)
            self.state = RoundaboutState.NORMAL_MONITOR
            self._geometry = None
            self._lap_counter = 0
            self._passed_exits = 0
            self._log_event("EXITING_ROUNDABOUT", {})
            return decision

        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_status()

        return None

    # ========== 内部辅助方法 ==========
    def _estimate_ttc(self, target: RoundaboutTarget) -> float:
        if target.speed_kmh <= 0:
            return float('inf')
        distance = 20.0
        return distance / (target.speed_kmh / 3.6)

    def _is_target_still_present(self, target: RoundaboutTarget) -> bool:
        targets = self._query_roundabout_targets() if self._query_roundabout_targets else []
        return any(t.target_id == target.target_id for t in targets)

    def _select_entry_lane(self) -> LaneChoice:
        if self._target_exit_index <= 2:
            return LaneChoice.OUTER
        return LaneChoice.INNER

    def _get_speed_limit(self) -> float:
        wm = self._query_wm_roundabout() if self._query_wm_roundabout else None
        if wm:
            return wm.default_speed_limit_kmh
        return self.DEFAULT_SPEED_LIMIT_KMH

    def _get_current_exit_number(self) -> int:
        """获取当前经过的出口序号"""
        self._passed_exits += 1
        return self._passed_exits

    def _get_current_lane(self) -> LaneChoice:
        if self._target_exit_index <= 2:
            return LaneChoice.OUTER
        return LaneChoice.INNER

    def _publish_decision(self, decision: RoundaboutDecision):
        if self._publish_to_bus:
            self._publish_to_bus("roundabout_decision", decision)

    def _report_status(self):
        if self._publish_to_bus:
            status = RoundaboutStatusReport(
                current_state=self.state,
                distance_to_exit_m=self._query_ego_distance_to_exit() if self._query_ego_distance_to_exit else 0.0,
                missed_exits=self._lap_counter
            )
            self._publish_to_bus("roundabout_status_report", status)

    # ========== 查询接口 ==========
    def get_state(self) -> RoundaboutState:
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
        self.state = RoundaboutState.SYSTEM_PAUSED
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
    print("  AD-ecc-brain 环岛通行决策单元 (ad-ecc-37) 演示")
    print("=" * 70)

    unit = RoundaboutDecisionUnit()

    detection_count = [0]
    def mock_features():
        detection_count[0] += 1
        if detection_count[0] == 1:
            return RoundaboutGeometry(sign_detected=True, central_island_diameter_m=15.0, lane_count=2)
        return None

    unit.set_roundabout_features_query(mock_features)
    unit.set_ego_distance_to_entry_query(lambda: 25.0 if unit.state == RoundaboutState.ROUNDABOUT_DETECTING else 40.0)
    unit.set_ego_distance_to_exit_query(lambda: 30.0)
    unit.set_roundabout_targets_query(lambda: [
        RoundaboutTarget(target_id="car1", target_type="机动车", speed_kmh=25.0, is_in_roundabout=True)
    ])
    unit.set_right_of_way_query(lambda: [{"target_id": "car1", "priority": "high"}])
    unit.set_wm_roundabout_query(lambda: WorldModelRoundabout(default_speed_limit_kmh=30.0))
    unit.set_roundabout_rules_query(lambda: RoundaboutRules())
    unit.set_global_path_exit_index_query(lambda: 2)
    unit.set_pedestrians_crossing_query(lambda: False)
    unit.set_special_vehicle_detected_query(lambda: False)

    print_separator("STEP 1: 检测环岛并接近让行线")
    for _ in range(2):
        decision = unit.run_decision_cycle()
        if decision:
            print(f"  状态: {unit.state.value}")
            print(f"  决策: {decision.decision_type.value}")

    print_separator("STEP 2: 确认安全进入环岛")
    unit.set_roundabout_targets_query(lambda: [])
    decision = unit.run_decision_cycle()
    if decision:
        print(f"  决策: {decision.decision_type.value}")
        print(f"  车道: {decision.target_lane.value if decision.target_lane else 'auto'}")

    print("\n✅ 环岛通行决策单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-37 环岛通行决策单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(features=None, targets=None, exit_index=2, pedestrians=False):
            u = RoundaboutDecisionUnit()
            u.set_roundabout_features_query(lambda: features)
            u.set_ego_distance_to_entry_query(lambda: 25.0 if u.state == RoundaboutState.ROUNDABOUT_DETECTING else 40.0)
            u.set_ego_distance_to_exit_query(lambda: 30.0)
            u.set_roundabout_targets_query(lambda: targets or [])
            u.set_right_of_way_query(lambda: [])
            u.set_wm_roundabout_query(lambda: WorldModelRoundabout(default_speed_limit_kmh=30.0))
            u.set_roundabout_rules_query(lambda: RoundaboutRules())
            u.set_global_path_exit_index_query(lambda: exit_index)
            u.set_pedestrians_crossing_query(lambda: pedestrians)
            u.set_special_vehicle_detected_query(lambda: False)
            return u

        print("\n[TC-37-01] 检测到环岛标志 → ROUNDABOUT_DETECTING")
        try:
            u = setup_unit(features=RoundaboutGeometry(sign_detected=True, central_island_diameter_m=15.0))
            u.run_decision_cycle()
            assert u.state == RoundaboutState.ROUNDABOUT_DETECTING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-37-02] 环岛内有来车 → YIELDING_AT_ENTRY")
        try:
            u = setup_unit(features=RoundaboutGeometry(sign_detected=True, central_island_diameter_m=15.0),
                           targets=[RoundaboutTarget(target_id="car1", target_type="机动车", speed_kmh=25.0, is_in_roundabout=True)])
            u.run_decision_cycle()
            assert u.state == RoundaboutState.ROUNDABOUT_DETECTING
            u.run_decision_cycle()
            assert u.state == RoundaboutState.YIELDING_AT_ENTRY
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-37-03] 行人横穿 → 让行")
        try:
            u = setup_unit(features=RoundaboutGeometry(sign_detected=True, central_island_diameter_m=15.0),
                           targets=[], pedestrians=True)
            u.run_decision_cycle()
            u.run_decision_cycle()
            assert u.state == RoundaboutState.YIELDING_AT_ENTRY
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-37-04] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == RoundaboutState.SYSTEM_PAUSED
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