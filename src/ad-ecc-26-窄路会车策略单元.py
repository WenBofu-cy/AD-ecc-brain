#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-26
模块名称: 窄路会车策略单元
所属分区: 八、乡村非铺装道路专项
核心职责: 在非铺装窄路场景下，当检测到对向来车时，根据道路宽度、双方位置、周边环境
          与通行规则，制定安全高效的会车让行策略。持续扫描道路两侧可用作会车避让点的
          区域，并依据坡度规则（下坡让上坡）、先后规则（狭窄桥段先到先过）以及夜间
          会车灯光管理，生成具体的会车动作序列下发至决策输出单元。

依赖模块:
    ECC-24(非铺装道路场景识别单元，提供道路宽度与特征标签),
    ECC-25(路面可通过性判定单元，提供可通过性结论与宽度数据),
    ECC-01(情境解析，提供对向来车检测与位置信息),
    ECC-03(因果推理，提供会车时机预判),
    ECC-13(决策输出单元，下发会车动作序列)
被依赖模块:
    ECC-13(消费会车动作序列生成行驶意图),
    ECC-14(封装会车灯光与操控指令)

安全约束:
  S-01: 窄路会车安全优先：无法确定对方意图时，本车默认让行，靠右停车等待
  S-02: 夜间会车必须切换近光灯，严禁远光对射。若对方不切换，本车减速+短闪一次提醒
  S-03: 会车过程中若出现行人、动物或新的道路风险，立即中止会车并优先避让
  S-04: 对向为特种车辆时，本车须无条件立即让行
  S-05: 坡度规则为交通法规软约束：下坡车让上坡车
  S-06: 会车策略仅下发至决策输出单元，不直接操控MCC
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import math


# ==================== 枚举定义 ====================

class PassingState(Enum):
    NORMAL = "normal"
    PREPARING = "preparing"
    EXECUTING = "executing"
    COMPLETED = "completed"
    ABNORMAL = "abnormal"
    PAUSED = "paused"


class PassingStrategy(Enum):
    EGO_YIELD = "本车让行"
    EGO_PRIORITY = "本车优先"
    REVERSE_SEEK = "倒车寻找避让点"
    WAIT_AND_OBSERVE = "等待观察"


class LightPhase(Enum):
    APPROACHING = "接近中"
    CLOSE_RANGE = "近距离"
    PASSING = "会车中"
    COMPLETED = "已完成"


class TimeOfDay(Enum):
    DAY = "日间"
    NIGHT = "夜间"
    TUNNEL = "隧道"
    TWILIGHT = "微光"


class VehicleCategory(Enum):
    NORMAL = "普通车辆"
    EMERGENCY = "特种车辆"


# ==================== 数据结构 ====================

@dataclass
class PullOverSpot:
    coordinates: Tuple[float, float] = (0.0, 0.0)
    distance_to_ego_m: float = 0.0
    spot_type: str = "路肩"
    width_m: float = 0.0
    length_m: float = 0.0
    is_solid_ground: bool = True


@dataclass
class OncomingVehicle:
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    vehicle_type: VehicleCategory = VehicleCategory.NORMAL
    estimated_width_m: float = 1.8
    ttc_s: float = 0.0
    has_yielded: bool = False
    is_stopped: bool = False
    high_beam_on: bool = False


@dataclass
class PassingDecision:
    strategy: PassingStrategy = PassingStrategy.EGO_YIELD
    target_spot: Optional[PullOverSpot] = None
    target_speed_kmh: float = 10.0
    wait_duration_s: float = 0.0
    reason: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class PassingActionSequence:
    decision: PassingDecision
    actions: List[Dict[str, Any]] = field(default_factory=list)
    light_commands: Optional[Dict[str, Any]] = None


# ==================== 主类定义 ====================

class NarrowRoadPassingUnit:

    NARROW_ROAD_WIDTH_M = 3.5
    MIN_SPOT_WIDTH_M = 2.0
    SLOPE_RULE_THRESHOLD_PCT = 5.0
    DEFAULT_PASSING_SPEED_KMH = 10.0
    REVERSE_SPEED_KMH = 5.0
    PRIORITY_PASS_SPEED_FACTOR = 0.6
    PRIORITY_PASS_MAX_SPEED_KMH = 20.0
    REPORT_INTERVAL_SEC = 2.0

    def __init__(self):
        self.module_id = "ad-ecc-26"
        self.module_name = "窄路会车策略单元"
        self.version = "V1.0"

        self.state = PassingState.NORMAL
        self._pull_over_spots: List[PullOverSpot] = []
        self._last_report_time: float = 0.0
        self._current_decision: Optional[PassingDecision] = None
        self._pedestrian_detected: bool = False
        self._spot_distance_cache: Dict[str, float] = {}

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_unpaved_report = None
        self._query_passability_report = None
        self._query_oncoming_vehicle = None
        self._query_road_environment = None
        self._query_time_of_day = None
        self._query_pedestrian_present = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_unpaved_report_query(self, callback):
        self._query_unpaved_report = callback

    def set_passability_report_query(self, callback):
        self._query_passability_report = callback

    def set_oncoming_vehicle_query(self, callback):
        self._query_oncoming_vehicle = callback

    def set_road_environment_query(self, callback):
        self._query_road_environment = callback

    def set_time_of_day_query(self, callback):
        self._query_time_of_day = callback

    def set_pedestrian_present_query(self, callback):
        self._query_pedestrian_present = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主循环 ==========
    def run_passing_cycle(self) -> Optional[PassingActionSequence]:
        if self.state == PassingState.PAUSED:
            return None

        env_data = self._query_road_environment() if self._query_road_environment else {}
        road_width = self._get_effective_road_width(env_data)
        is_narrow = road_width < self.NARROW_ROAD_WIDTH_M

        self._scan_pull_over_spots(env_data)

        oncoming = self._query_oncoming_vehicle() if self._query_oncoming_vehicle else None

        if oncoming and is_narrow:
            return self._handle_oncoming_vehicle(oncoming, env_data)

        if self.state == PassingState.EXECUTING:
            if oncoming is None:
                self.state = PassingState.COMPLETED
                self._notify_completion()

        if time.time() - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = time.time()
            if self._publish_to_bus and self.state in [PassingState.PREPARING, PassingState.EXECUTING]:
                self._publish_to_bus("passing_status", {
                    "state": self.state.value,
                    "oncoming_ttc": oncoming.ttc_s if oncoming else None
                })

        return None

    def _get_effective_road_width(self, env_data: Dict[str, Any]) -> float:
        road_width = env_data.get("road_width_m", 5.0)
        if self._query_passability_report:
            pass_report = self._query_passability_report()
            if pass_report:
                passable_width = pass_report.get("traversable_width_m")
                if passable_width is not None and passable_width > 0:
                    road_width = min(road_width, passable_width)
        return road_width

    # ========== 对向来车处理 ==========
    def _handle_oncoming_vehicle(self, oncoming: OncomingVehicle,
                                 env_data: Dict[str, Any]) -> Optional[PassingActionSequence]:
        self.state = PassingState.PREPARING
        time_of_day = self._query_time_of_day() if self._query_time_of_day else TimeOfDay.DAY

        if time_of_day in [TimeOfDay.NIGHT, TimeOfDay.TWILIGHT]:
            self._send_light_command_by_distance(oncoming)

        decision = self._make_passing_decision(oncoming, env_data)

        action_sequence = self._build_action_sequence(decision, time_of_day)

        self._current_decision = decision
        self.state = PassingState.EXECUTING

        if self._publish_to_bus:
            self._publish_to_bus("passing_decision", decision)
            self._publish_to_bus("passing_action_sequence", action_sequence)

        self._log_event("PASSING_STARTED", {
            "strategy": decision.strategy.value,
            "oncoming_ttc": oncoming.ttc_s
        })

        return action_sequence

    # ========== 会车决策 ==========
    def _make_passing_decision(self, oncoming: OncomingVehicle,
                               env_data: Dict[str, Any]) -> PassingDecision:
        slope = env_data.get("slope_pct", 0.0)
        is_narrow_bridge = env_data.get("is_narrow_bridge", False)
        ego_direction = env_data.get("ego_direction", 0.0)

        ego_yield = False
        ego_priority = False
        reason_parts = []

        if abs(slope) > self.SLOPE_RULE_THRESHOLD_PCT:
            ego_going_downhill = (slope > 0 and ego_direction >= 0) or (slope < 0 and ego_direction < 0)
            if ego_going_downhill:
                ego_yield = True
                reason_parts.append("本车下坡，让行上坡车")
            else:
                ego_priority = True
                reason_parts.append("本车上坡，优先通行")

        if is_narrow_bridge:
            ego_to_bridge = env_data.get("ego_distance_to_bridge_m", 999.0)
            oncoming_to_bridge = env_data.get("oncoming_distance_to_bridge_m", 999.0)
            if ego_to_bridge < oncoming_to_bridge:
                ego_priority = True
                ego_yield = False
                reason_parts.append("本车先到桥口，优先通过")
            elif ego_to_bridge > oncoming_to_bridge:
                ego_yield = True
                ego_priority = False
                reason_parts.append("对向来车先到桥口，本车让行")

        if not ego_yield and not ego_priority and self._pull_over_spots:
            nearest_spot = self._pull_over_spots[0]
            ego_dist = nearest_spot.distance_to_ego_m
            oncoming_dist = self._estimate_oncoming_distance(oncoming, nearest_spot)
            if ego_dist <= oncoming_dist:
                ego_yield = True
                reason_parts.append(f"本车距避让点{ego_dist:.0f}m较近，主动让行")
            else:
                ego_priority = True
                reason_parts.append(f"对向来车距避让点{oncoming_dist:.0f}m较近，本车优先")

        if oncoming.has_yielded or oncoming.is_stopped:
            ego_priority = True
            ego_yield = False
            reason_parts.append("对向来车已主动让行")

        if oncoming.vehicle_type == VehicleCategory.EMERGENCY:
            ego_yield = True
            ego_priority = False
            reason_parts = ["特种车辆，本车无条件让行"]

        if not ego_yield and not ego_priority:
            ego_yield = True
            reason_parts.append("无法判定，默认本车让行")

        if ego_yield:
            strategy, target_spot, speed, wait = self._decide_yield(env_data)
        else:
            strategy, target_spot, speed, wait = self._decide_priority(env_data)

        return PassingDecision(
            strategy=strategy,
            target_spot=target_spot,
            target_speed_kmh=speed,
            wait_duration_s=wait,
            reason="；".join(reason_parts)
        )

    def _decide_yield(self, env_data: Dict[str, Any]) -> Tuple[PassingStrategy, Optional[PullOverSpot], float, float]:
        if self._pull_over_spots:
            spot = self._pull_over_spots[0]
            return PassingStrategy.EGO_YIELD, spot, self.DEFAULT_PASSING_SPEED_KMH, 5.0
        else:
            rear_spot_exists = self._has_rear_pull_over_spot(env_data)
            if rear_spot_exists:
                return PassingStrategy.REVERSE_SEEK, None, self.REVERSE_SPEED_KMH, 0.0
            return PassingStrategy.WAIT_AND_OBSERVE, None, 0.0, 0.0

    def _decide_priority(self, env_data: Dict[str, Any]) -> Tuple[PassingStrategy, Optional[PullOverSpot], float, float]:
        max_speed = env_data.get("safe_speed_limit_kmh", 40.0)
        speed = min(max_speed * self.PRIORITY_PASS_SPEED_FACTOR, self.PRIORITY_PASS_MAX_SPEED_KMH)
        return PassingStrategy.EGO_PRIORITY, None, speed, 0.0

    def _has_rear_pull_over_spot(self, env_data: Dict[str, Any]) -> bool:
        spots = env_data.get("pull_over_areas", [])
        for area in spots:
            if area.get("distance_m", 0) < 0 and area.get("width_m", 0) >= self.MIN_SPOT_WIDTH_M:
                return True
        return False

    # ========== 避让点扫描 ==========
    def _scan_pull_over_spots(self, env_data: Dict[str, Any]):
        spots_data = env_data.get("pull_over_areas", [])
        spots = []
        for area in spots_data:
            width = area.get("width_m", 0.0)
            if width >= self.MIN_SPOT_WIDTH_M and area.get("is_solid", True):
                spots.append(PullOverSpot(
                    coordinates=(area.get("lat", 0.0), area.get("lon", 0.0)),
                    distance_to_ego_m=abs(area.get("distance_m", 999.0)),
                    spot_type=area.get("type", "路肩"),
                    width_m=width,
                    length_m=area.get("length_m", 5.0),
                    is_solid_ground=area.get("is_solid", True)
                ))
        spots.sort(key=lambda s: s.distance_to_ego_m)
        self._pull_over_spots = spots

    # ========== 动作序列构建 ==========
    def _build_action_sequence(self, decision: PassingDecision,
                               time_of_day: TimeOfDay) -> PassingActionSequence:
        actions = []
        if decision.strategy == PassingStrategy.EGO_YIELD:
            actions = [
                {"action": "减速靠右", "target_speed_kmh": decision.target_speed_kmh},
                {"action": "驶入避让点", "target_coordinates": decision.target_spot.coordinates if decision.target_spot else None},
                {"action": "停车等待", "wait_duration_s": decision.wait_duration_s},
                {"action": "观察对向来车通过"},
                {"action": "起步驶出避让点"},
                {"action": "恢复正常行驶"},
            ]
        elif decision.strategy == PassingStrategy.EGO_PRIORITY:
            actions = [
                {"action": "减速谨慎通过", "target_speed_kmh": decision.target_speed_kmh},
                {"action": "保持当前车道"},
                {"action": "对向来车通过后恢复正常行驶"},
            ]
        elif decision.strategy == PassingStrategy.REVERSE_SEEK:
            actions = [
                {"action": "减速停车"},
                {"action": "挂倒挡，低速倒车寻找避让点", "target_speed_kmh": self.REVERSE_SPEED_KMH},
                {"action": "找到避让点后停车等待"},
            ]
        else:
            actions = [
                {"action": "减速靠右停车等待"},
                {"action": "观察对方意图后再决策"},
            ]

        light_cmd = None
        if time_of_day in [TimeOfDay.NIGHT, TimeOfDay.TWILIGHT]:
            light_cmd = {
                "headlights": "low_beam",
                "duration": "会车全程",
                "on_completion": "恢复自动灯光"
            }

        return PassingActionSequence(decision=decision, actions=actions, light_commands=light_cmd)

    # ========== 灯光指令 ==========
    def _send_light_command_by_distance(self, oncoming: OncomingVehicle):
        distance = oncoming.ttc_s * oncoming.speed_kmh / 3.6 if oncoming.speed_kmh > 0 else 100.0
        if distance > 150.0:
            cmd = {"headlights": "low_beam", "message": "远距离检测到来车，切换近光灯"}
        elif distance > 50.0:
            cmd = {"headlights": "low_beam", "message": "来车接近中，保持近光灯"}
        else:
            cmd = {"headlights": "low_beam", "position_lights": True, "message": "窄路会车，切换示宽灯"}
        if cmd and self._publish_to_bus:
            self._publish_to_bus("night_passing_light_command", cmd)

        if oncoming.high_beam_on:
            if self._publish_to_bus:
                self._publish_to_bus("night_passing_light_command", {
                    "headlights": "low_beam",
                    "flash_high_beam": "short_once",
                    "decelerate": True,
                    "message": "对方远光，短闪一次提醒并减速"
                })

    def _send_light_command(self, phase: LightPhase):
        cmd = None
        if phase == LightPhase.APPROACHING:
            cmd = {"headlights": "low_beam", "message": "检测到对向来车，切换近光灯"}
        elif phase == LightPhase.COMPLETED:
            cmd = {"headlights": "auto", "message": "会车完成，恢复自动灯光"}
        if cmd and self._publish_to_bus:
            self._publish_to_bus("night_passing_light_command", cmd)

    # ========== 行人检测与中断 ==========
    def check_pedestrian_interrupt(self) -> bool:
        if self.state != PassingState.EXECUTING:
            return False
        if self._query_pedestrian_present and self._query_pedestrian_present():
            self.state = PassingState.ABNORMAL
            self._log_event("PASSING_ABORTED", {"reason": "行人/动物闯入"})
            if self._publish_to_bus:
                self._publish_to_bus("passing_aborted", {"reason": "行人优先避让"})
            return True
        return False

    # ========== 通知 ==========
    def _notify_completion(self):
        time_of_day = self._query_time_of_day() if self._query_time_of_day else TimeOfDay.DAY
        if time_of_day in [TimeOfDay.NIGHT, TimeOfDay.TWILIGHT]:
            self._send_light_command(LightPhase.COMPLETED)
        if self._publish_to_bus:
            self._publish_to_bus("passing_completed", {"message": "会车完成，恢复正常行驶"})
        self._log_event("PASSING_COMPLETED", {})

    def _estimate_oncoming_distance(self, oncoming: OncomingVehicle, spot: PullOverSpot) -> float:
        dx = oncoming.position[0] - spot.coordinates[0]
        dy = oncoming.position[1] - spot.coordinates[1]
        return math.sqrt(dx*dx + dy*dy)

    # ========== 查询接口 ==========
    def get_state(self) -> PassingState:
        return self.state

    def get_current_decision(self) -> Optional[PassingDecision]:
        return self._current_decision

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
        self.state = PassingState.PAUSED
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
    print("  AD-ecc-brain 窄路会车策略单元 (ad-ecc-26) 演示")
    print("=" * 70)

    unit = NarrowRoadPassingUnit()
    unit.set_road_environment_query(lambda: {
        "road_width_m": 2.8,
        "slope_pct": 8.0,
        "is_narrow_bridge": False,
        "ego_direction": 1.0,
        "pull_over_areas": [
            {"lat": 0.0, "lon": 0.0, "distance_m": 25.0, "type": "路肩", "width_m": 2.5, "length_m": 5.0, "is_solid": True}
        ],
        "safe_speed_limit_kmh": 30.0
    })
    unit.set_time_of_day_query(lambda: TimeOfDay.DAY)

    print_separator("STEP 1: 下坡路段，本车让行")
    unit.set_oncoming_vehicle_query(lambda: OncomingVehicle(
        position=(50.0, 0.0), speed_kmh=25.0,
        vehicle_type=VehicleCategory.NORMAL,
        ttc_s=4.0, has_yielded=False
    ))
    result = unit.run_passing_cycle()
    if result:
        print(f"  策略: {result.decision.strategy.value}")
        print(f"  原因: {result.decision.reason}")
        print(f"  动作数: {len(result.actions)}")

    print_separator("STEP 2: 对方已主动让行")
    unit.set_oncoming_vehicle_query(lambda: OncomingVehicle(
        position=(30.0, 0.0), speed_kmh=5.0,
        vehicle_type=VehicleCategory.NORMAL,
        ttc_s=6.0, has_yielded=True, is_stopped=True
    ))
    result2 = unit.run_passing_cycle()
    if result2:
        print(f"  策略: {result2.decision.strategy.value}")
        print(f"  原因: {result2.decision.reason}")

    print("\n✅ 窄路会车策略单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-26 窄路会车策略单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(oncoming=None, env=None, time_of_day=TimeOfDay.DAY):
            u = NarrowRoadPassingUnit()
            u.set_road_environment_query(lambda: env or {
                "road_width_m": 2.8, "slope_pct": 0.0, "is_narrow_bridge": False,
                "pull_over_areas": [
                    {"lat": 0.0, "lon": 0.0, "distance_m": 20.0, "type": "路肩", "width_m": 2.5, "length_m": 5.0, "is_solid": True}
                ],
                "safe_speed_limit_kmh": 30.0
            })
            u.set_oncoming_vehicle_query(lambda: oncoming)
            u.set_time_of_day_query(lambda: time_of_day)
            u.set_pedestrian_present_query(lambda: False)
            return u

        print("\n[TC-26-01] 本车距避让点更近 → 本车让行")
        try:
            u = setup_unit(oncoming=OncomingVehicle(position=(80.0, 0.0), speed_kmh=25.0, ttc_s=8.0))
            result = u.run_passing_cycle()
            assert result.decision.strategy == PassingStrategy.EGO_YIELD
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-26-02] 下坡路段 → 本车让行")
        try:
            u = setup_unit(
                oncoming=OncomingVehicle(position=(60.0, 0.0), speed_kmh=20.0, ttc_s=6.0),
                env={"road_width_m": 2.8, "slope_pct": 8.0, "is_narrow_bridge": False,
                     "ego_direction": 1.0,
                     "pull_over_areas": [{"lat": 0.0, "lon": 0.0, "distance_m": 30.0, "type": "路肩", "width_m": 2.5, "length_m": 5.0, "is_solid": True}],
                     "safe_speed_limit_kmh": 30.0}
            )
            result = u.run_passing_cycle()
            assert "本车下坡" in result.decision.reason
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-26-03] 窄桥本车先到 → 本车优先")
        try:
            u = setup_unit(
                oncoming=OncomingVehicle(position=(80.0, 0.0), speed_kmh=20.0, ttc_s=6.0),
                env={"road_width_m": 2.5, "slope_pct": 0.0, "is_narrow_bridge": True,
                     "pull_over_areas": [],
                     "ego_distance_to_bridge_m": 10.0,
                     "oncoming_distance_to_bridge_m": 50.0,
                     "safe_speed_limit_kmh": 20.0}
            )
            result = u.run_passing_cycle()
            assert result.decision.strategy == PassingStrategy.EGO_PRIORITY
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-26-04] 对方主动让行 → 本车优先")
        try:
            u = setup_unit(oncoming=OncomingVehicle(position=(40.0, 0.0), speed_kmh=3.0, ttc_s=5.0, has_yielded=True, is_stopped=True))
            result = u.run_passing_cycle()
            assert result.decision.strategy == PassingStrategy.EGO_PRIORITY
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-26-05] 无可避让点 → 倒车寻找或等待观察")
        try:
            u = setup_unit(
                oncoming=OncomingVehicle(position=(40.0, 0.0), speed_kmh=20.0, ttc_s=4.0),
                env={"road_width_m": 2.2, "slope_pct": 0.0, "is_narrow_bridge": False,
                     "pull_over_areas": [],
                     "safe_speed_limit_kmh": 20.0}
            )
            result = u.run_passing_cycle()
            assert result.decision.strategy in [PassingStrategy.REVERSE_SEEK, PassingStrategy.WAIT_AND_OBSERVE]
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-26-06] 特种车辆 → 无条件让行")
        try:
            u = setup_unit(oncoming=OncomingVehicle(position=(50.0, 0.0), speed_kmh=30.0, ttc_s=4.0, vehicle_type=VehicleCategory.EMERGENCY))
            result = u.run_passing_cycle()
            assert result.decision.strategy == PassingStrategy.EGO_YIELD
            assert "特种车辆" in result.decision.reason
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
```