#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-41
模块名称: 紧急制动预触发单元
所属分区: 五、安全专项（主动安全防护）
核心职责: 在潜在的紧急制动需求尚未达到最终不可逆状态之前，提前执行制动系统预填充、
          预警信号触发、安全带预收紧等主动安全准备动作。通过多层级风险评估（前方碰撞、
          行人横穿、路口闯红灯等），在确认高风险场景时提前建立制动压力、缩短响应延迟，
          同时向驾驶员（若有）发出视听预警。当风险解除时自动恢复常规状态；当风险升级
          为不可逆碰撞时，无缝移交至 AEB 全力制动。确保在任何紧急制动动作发生前，车辆
          与乘员已处于最佳防护状态。

依赖模块:
    ECC-01(情境解析模块，提供前方目标TTC、行人检测、信号灯状态),
    ECC-03(因果推理模块，提供碰撞风险概率预判),
    ECC-30(多目标路权排序单元，确认最高风险目标),
    ad-44(独立世界模型库，提供路面摩擦系数与制动能力参考),
    ECC-17(车辆基础状态感知单元，提供当前制动系统状态与乘员检测)
被依赖模块:
    ECC-14(标准化意图格式封装单元，接收预触发指令并封装为避险控速指令),
    ECC-05(伦理仲裁模块，接收预触发状态进行安全监督),
    ECC-23(行车日志与责任判定数据留存单元，记录预触发事件供事故追溯)

安全约束:
  S-01: 预触发动作不得干扰驾驶员的主动操控。一旦检测到驾驶员明确的超控意图，立即解除预触发
  S-02: 预触发阶段不得输出大于0.5MPa的制动压力，全力制动仅由AEB或驾驶员直接触发
  S-03: 行人横穿场景下，预触发响应时间须<50ms，制动预增压须在100ms内建立
  S-04: 路面湿滑（摩擦系数<0.4）时，预增压压力自动下调30%，防止制动抱死
  S-05: 预触发状态报告频率为50ms一次，确保事故追溯时能还原完整时间线
  S-06: 制动盘温度超过安全阈值（>600°C）时，禁止预增压，仅执行预警与安全带保护
  S-07: 所有预触发事件全量写入 ECC-23 不可变日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class PreTriggerState(Enum):
    NORMAL_MONITOR = "normal_monitor"
    RISK_WARNING = "risk_warning"
    PRETRIGGER_ACTIVE = "pretrigger_active"
    FULL_BRAKE_HANDOFF = "full_brake_handoff"
    RISK_CLEARED = "risk_cleared"
    SYSTEM_PAUSED = "system_paused"


class RiskLevel(Enum):
    LOW = "低"
    MEDIUM = "中"
    HIGH = "高"
    CRITICAL = "极高"


class PreTriggerCommandType(Enum):
    WARNING = "预警"
    PREFILL = "预填充"
    PRELOAD = "预制动"
    FULL_BRAKE = "全力制动"
    RELEASE = "解除"


# ==================== 数据结构 ====================

@dataclass
class TargetRiskData:
    target_id: str = ""
    ttc_s: float = 999.0
    collision_probability: float = 0.0
    target_category: str = ""
    relative_speed_kmh: float = 0.0
    estimated_collision_point: Tuple[float, float] = (0.0, 0.0)


@dataclass
class PedestrianDetection:
    pedestrian_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    direction: str = ""
    ttc_s: float = 999.0
    attention_estimate: str = ""


@dataclass
class TrafficLightStatus:
    current_phase: str = "green"
    remaining_time_s: float = 30.0
    ego_about_to_red_light_violate: bool = False
    cross_direction_has_vehicle: bool = False


@dataclass
class CollisionRiskPrediction:
    collision_probability: float = 0.0
    risk_level: RiskLevel = RiskLevel.LOW
    suggested_action: str = ""
    estimated_collision_severity: str = ""


@dataclass
class HighestRiskTarget:
    target_id: str = ""
    category: str = ""
    priority: int = 99
    suggested_avoidance: str = ""


@dataclass
class RoadCondition:
    friction_coefficient: float = 0.8
    slope_deg: float = 0.0
    weather_braking_factor: float = 1.0


@dataclass
class BrakeSystemStatus:
    brake_fluid_pressure_mpa: float = 0.0
    abs_active: bool = False
    current_deceleration_ms2: float = 0.0
    brake_disc_temp_c: float = 200.0


@dataclass
class OccupantStatus:
    driver_in_seat: bool = True
    passenger_count: int = 0
    seatbelt_fastened: bool = True


@dataclass
class PreTriggerCommand:
    command_type: PreTriggerCommandType = PreTriggerCommandType.WARNING
    target_deceleration_ms2: float = 0.0
    estimated_brake_pressure_mpa: float = 0.0
    execution_deadline_ms: float = 50.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class AudioVisualWarning:
    warning_type: str = ""
    warning_level: str = ""
    dash_display_content: str = ""
    buzzer_frequency_hz: float = 0.0


@dataclass
class SeatbeltPretensionCommand:
    action: str = "pretension"


@dataclass
class PreTriggerStatusReport:
    current_state: PreTriggerState = PreTriggerState.NORMAL_MONITOR
    highest_risk_ttc_s: float = 999.0
    brake_pre_pressure_mpa: float = 0.0
    estimated_collision_time_s: float = 999.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class RiskClearedNotification:
    clear_reason: str = ""
    risk_duration_s: float = 0.0
    brake_triggered: bool = False
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class EmergencyBrakePreTriggerUnit:

    # 时间阈值（秒）
    TTC_LOW = 4.0
    TTC_MEDIUM = 3.0
    TTC_HIGH = 1.5
    TTC_PEDESTRIAN = 2.0

    # 制动预填充压力（MPa）
    PREFILL_PRESSURE_MPA = 0.15
    PRELOAD_PRESSURE_MPA = 0.4
    MAX_PRELOAD_PRESSURE_MPA = 0.5
    WET_ROAD_PRESSURE_FACTOR = 0.7
    HIGH_BRAKE_TEMP_THRESHOLD_C = 600.0

    # 驾驶员超控阈值
    DRIVER_OVERRIDE_THROTTLE_PCT = 30.0
    DRIVER_OVERRIDE_STEERING_DEG = 90.0

    # 前车紧急制动阈值
    FRONT_VEHICLE_EMERGENCY_DECEL_MS2 = 6.0

    # 恢复条件
    RECOVERY_TTC_THRESHOLD = 5.0
    RECOVERY_PROB_THRESHOLD = 0.2
    RECOVERY_DURATION_S = 1.0

    # 状态报告间隔
    REPORT_INTERVAL_MS = 50.0

    def __init__(self):
        self.module_id = "ad-ecc-41"
        self.module_name = "紧急制动预触发单元"
        self.version = "V1.0"

        self.state = PreTriggerState.NORMAL_MONITOR
        self._risk_duration_timer: float = 0.0
        self._recovery_timer: float = 0.0
        self._last_report_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_target_risk_data = None
        self._query_pedestrian_detection = None
        self._query_traffic_light_status = None
        self._query_collision_risk_prediction = None
        self._query_highest_risk_target = None
        self._query_road_condition = None
        self._query_brake_system_status = None
        self._query_occupant_status = None
        self._query_driver_throttle_pct = None
        self._query_driver_steering_deg = None
        self._query_front_vehicle_decel_ms2 = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_target_risk_data_query(self, callback):
        self._query_target_risk_data = callback

    def set_pedestrian_detection_query(self, callback):
        self._query_pedestrian_detection = callback

    def set_traffic_light_status_query(self, callback):
        self._query_traffic_light_status = callback

    def set_collision_risk_prediction_query(self, callback):
        self._query_collision_risk_prediction = callback

    def set_highest_risk_target_query(self, callback):
        self._query_highest_risk_target = callback

    def set_road_condition_query(self, callback):
        self._query_road_condition = callback

    def set_brake_system_status_query(self, callback):
        self._query_brake_system_status = callback

    def set_occupant_status_query(self, callback):
        self._query_occupant_status = callback

    def set_driver_throttle_pct_query(self, callback):
        self._query_driver_throttle_pct = callback

    def set_driver_steering_deg_query(self, callback):
        self._query_driver_steering_deg = callback

    def set_front_vehicle_decel_query(self, callback):
        self._query_front_vehicle_decel_ms2 = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 驾驶员超控检测 ==========
    def _is_driver_overriding(self) -> bool:
        throttle = self._query_driver_throttle_pct() if self._query_driver_throttle_pct else 0.0
        steering = self._query_driver_steering_deg() if self._query_driver_steering_deg else 0.0
        return throttle > self.DRIVER_OVERRIDE_THROTTLE_PCT or abs(steering) > self.DRIVER_OVERRIDE_STEERING_DEG

    # ========== 主循环 ==========
    def run_pretrigger_cycle(self) -> Optional[PreTriggerStatusReport]:
        if self.state == PreTriggerState.SYSTEM_PAUSED:
            return None

        now = time.time()

        # 驾驶员超控优先
        if self._is_driver_overriding() and self.state in [PreTriggerState.RISK_WARNING,
                                                           PreTriggerState.PRETRIGGER_ACTIVE]:
            self.state = PreTriggerState.RISK_CLEARED
            self._publish_command(PreTriggerCommand(command_type=PreTriggerCommandType.RELEASE))
            self._publish_seatbelt_command(SeatbeltPretensionCommand(action="release"))
            self._log_event("DRIVER_OVERRIDE", {})
            self.state = PreTriggerState.NORMAL_MONITOR
            return None

        target_risk = self._query_target_risk_data() if self._query_target_risk_data else None
        collision_pred = self._query_collision_risk_prediction() if self._query_collision_risk_prediction else None
        if not target_risk or not collision_pred:
            return None

        pedestrian = self._query_pedestrian_detection() if self._query_pedestrian_detection else None
        traffic_light = self._query_traffic_light_status() if self._query_traffic_light_status else None
        road = self._query_road_condition() if self._query_road_condition else None
        brake_status = self._query_brake_system_status() if self._query_brake_system_status else None
        front_decel = self._query_front_vehicle_decel_ms2() if self._query_front_vehicle_decel_ms2 else 0.0

        ttc = target_risk.ttc_s
        prob = collision_pred.collision_probability
        risk_level = collision_pred.risk_level

        # 特殊场景覆盖：行人横穿
        if pedestrian and pedestrian.ttc_s < self.TTC_PEDESTRIAN:
            risk_level = RiskLevel.CRITICAL
            ttc = min(ttc, pedestrian.ttc_s)
            self._log_event("PEDESTRIAN_TRIGGER", {"ttc": pedestrian.ttc_s})

        # 特殊场景覆盖：闯红灯
        if traffic_light and traffic_light.ego_about_to_red_light_violate and traffic_light.cross_direction_has_vehicle:
            risk_level = RiskLevel.CRITICAL
            self._log_event("RED_LIGHT_VIOLATION", {})

        # 特殊场景覆盖：前车紧急制动
        if front_decel > self.FRONT_VEHICLE_EMERGENCY_DECEL_MS2 and ttc < self.TTC_HIGH:
            risk_level = RiskLevel.CRITICAL
            self._log_event("FRONT_EMERGENCY_BRAKE", {"decel": front_decel, "ttc": ttc})

        # 状态转换与动作执行
        if risk_level == RiskLevel.LOW:
            if self.state != PreTriggerState.NORMAL_MONITOR:
                self._recovery_timer += 0.01
                if ttc > self.RECOVERY_TTC_THRESHOLD and prob < self.RECOVERY_PROB_THRESHOLD and self._recovery_timer >= self.RECOVERY_DURATION_S:
                    self.state = PreTriggerState.RISK_CLEARED
                    self._publish_command(PreTriggerCommand(command_type=PreTriggerCommandType.RELEASE))
                    self._publish_seatbelt_command(SeatbeltPretensionCommand(action="release"))
                    self._publish_risk_cleared()
                    self.state = PreTriggerState.NORMAL_MONITOR
                    self._recovery_timer = 0.0
            else:
                self._recovery_timer = 0.0

        elif risk_level == RiskLevel.MEDIUM:
            self._recovery_timer = 0.0
            if self.state == PreTriggerState.NORMAL_MONITOR:
                self.state = PreTriggerState.RISK_WARNING
                self._publish_command(PreTriggerCommand(
                    command_type=PreTriggerCommandType.PREFILL,
                    estimated_brake_pressure_mpa=self.PREFILL_PRESSURE_MPA
                ))
                self._publish_audio_visual_warning("预警", "中")

        elif risk_level == RiskLevel.HIGH:
            self._recovery_timer = 0.0
            if self.state in [PreTriggerState.NORMAL_MONITOR, PreTriggerState.RISK_WARNING]:
                self.state = PreTriggerState.PRETRIGGER_ACTIVE
                preload_pressure = self.PRELOAD_PRESSURE_MPA
                if road and road.friction_coefficient < 0.4:
                    preload_pressure *= self.WET_ROAD_PRESSURE_FACTOR
                if brake_status and brake_status.brake_disc_temp_c > self.HIGH_BRAKE_TEMP_THRESHOLD_C:
                    preload_pressure = 0.0
                    self._log_event("BRAKE_OVERHEAT", {"temp": brake_status.brake_disc_temp_c})
                self._publish_command(PreTriggerCommand(
                    command_type=PreTriggerCommandType.PRELOAD,
                    estimated_brake_pressure_mpa=preload_pressure,
                    target_deceleration_ms2=5.0
                ))
                self._publish_seatbelt_command(SeatbeltPretensionCommand(action="pretension"))
                self._publish_audio_visual_warning("报警", "高")

        elif risk_level == RiskLevel.CRITICAL:
            self._recovery_timer = 0.0
            self.state = PreTriggerState.FULL_BRAKE_HANDOFF
            self._publish_command(PreTriggerCommand(
                command_type=PreTriggerCommandType.FULL_BRAKE,
                target_deceleration_ms2=8.0,
                estimated_brake_pressure_mpa=self.MAX_PRELOAD_PRESSURE_MPA
            ))
            self._publish_seatbelt_command(SeatbeltPretensionCommand(action="full_lock"))
            self._log_event("FULL_BRAKE_HANDOFF", {"ttc": ttc})

        elapsed_ms = (now - self._last_report_time) * 1000 if self._last_report_time > 0 else self.REPORT_INTERVAL_MS
        if elapsed_ms >= self.REPORT_INTERVAL_MS:
            self._last_report_time = now
            report = PreTriggerStatusReport(
                current_state=self.state,
                highest_risk_ttc_s=ttc,
                brake_pre_pressure_mpa=self.PRELOAD_PRESSURE_MPA if self.state == PreTriggerState.PRETRIGGER_ACTIVE else 0.0,
                estimated_collision_time_s=ttc
            )
            if self._publish_to_bus:
                self._publish_to_bus("pretrigger_status_report", report)
            return report
        return None

    # ========== 发布指令 ==========
    def _publish_command(self, command: PreTriggerCommand):
        if self._publish_to_bus:
            self._publish_to_bus("pretrigger_command", command)

    def _publish_audio_visual_warning(self, warning_type: str, level: str):
        warning = AudioVisualWarning(
            warning_type=warning_type,
            warning_level=level,
            dash_display_content=f"碰撞风险{level}",
            buzzer_frequency_hz=2.0
        )
        if self._publish_to_bus:
            self._publish_to_bus("audio_visual_warning", warning)

    def _publish_seatbelt_command(self, command: SeatbeltPretensionCommand):
        if self._publish_to_bus:
            self._publish_to_bus("seatbelt_pretension_command", command)

    def _publish_risk_cleared(self):
        notification = RiskClearedNotification(
            clear_reason="TTC回升",
            risk_duration_s=self._risk_duration_timer,
            brake_triggered=False
        )
        if self._publish_to_bus:
            self._publish_to_bus("risk_cleared_notification", notification)

    def get_state(self) -> PreTriggerState:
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
        self.state = PreTriggerState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，保持当前制动状态")


# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 紧急制动预触发单元 (ad-ecc-41) 演示")
    print("=" * 70)

    unit = EmergencyBrakePreTriggerUnit()

    unit.set_target_risk_data_query(lambda: TargetRiskData(ttc_s=3.5, collision_probability=0.4))
    unit.set_collision_risk_prediction_query(lambda: CollisionRiskPrediction(risk_level=RiskLevel.MEDIUM))
    unit.set_pedestrian_detection_query(lambda: None)
    unit.set_traffic_light_status_query(lambda: TrafficLightStatus())
    unit.set_highest_risk_target_query(lambda: HighestRiskTarget())
    unit.set_road_condition_query(lambda: RoadCondition())
    unit.set_brake_system_status_query(lambda: BrakeSystemStatus())
    unit.set_driver_throttle_pct_query(lambda: 0.0)
    unit.set_driver_steering_deg_query(lambda: 0.0)
    unit.set_front_vehicle_decel_query(lambda: 0.0)

    print_separator("STEP 1: 中等风险 -> 预警")
    for _ in range(2):
        unit.run_pretrigger_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 2: 风险升级为高 -> 预触发激活")
    unit.set_target_risk_data_query(lambda: TargetRiskData(ttc_s=2.0, collision_probability=0.75))
    unit.set_collision_risk_prediction_query(lambda: CollisionRiskPrediction(risk_level=RiskLevel.HIGH))
    for _ in range(2):
        unit.run_pretrigger_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 3: 风险升级为极高 -> 移交AEB全力制动")
    unit.set_target_risk_data_query(lambda: TargetRiskData(ttc_s=1.2, collision_probability=0.95))
    unit.set_collision_risk_prediction_query(lambda: CollisionRiskPrediction(risk_level=RiskLevel.CRITICAL))
    for _ in range(2):
        unit.run_pretrigger_cycle()
    print(f"  状态: {unit.state.value}")

    print("\n✅ 紧急制动预触发单元演示完成")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-41 紧急制动预触发单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(ttc=5.0, prob=0.1, risk=RiskLevel.LOW, pedestrian=None,
                       red_light=False, cross_has_vehicle=False, front_decel=0.0,
                       driver_throttle=0.0, driver_steering=0.0):
            u = EmergencyBrakePreTriggerUnit()
            u.set_target_risk_data_query(lambda: TargetRiskData(ttc_s=ttc, collision_probability=prob))
            u.set_collision_risk_prediction_query(lambda: CollisionRiskPrediction(risk_level=risk))
            u.set_pedestrian_detection_query(lambda: pedestrian)
            u.set_traffic_light_status_query(lambda: TrafficLightStatus(
                ego_about_to_red_light_violate=red_light,
                cross_direction_has_vehicle=cross_has_vehicle
            ))
            u.set_highest_risk_target_query(lambda: HighestRiskTarget())
            u.set_road_condition_query(lambda: RoadCondition())
            u.set_brake_system_status_query(lambda: BrakeSystemStatus())
            u.set_driver_throttle_pct_query(lambda: driver_throttle)
            u.set_driver_steering_deg_query(lambda: driver_steering)
            u.set_front_vehicle_decel_query(lambda: front_decel)
            return u

        print("\n[TC-41-01] TTC=3.5s, 概率=40% → RISK_WARNING")
        try:
            u = setup_unit(ttc=3.5, prob=0.4, risk=RiskLevel.MEDIUM)
            u.run_pretrigger_cycle()
            u.run_pretrigger_cycle()
            assert u.state == PreTriggerState.RISK_WARNING
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-41-02] TTC=2.0s, 概率=75% → PRETRIGGER_ACTIVE")
        try:
            u = setup_unit(ttc=2.0, prob=0.75, risk=RiskLevel.HIGH)
            u.run_pretrigger_cycle()
            u.run_pretrigger_cycle()
            assert u.state == PreTriggerState.PRETRIGGER_ACTIVE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-41-03] TTC=1.2s, 概率=95% → FULL_BRAKE_HANDOFF")
        try:
            u = setup_unit(ttc=1.2, prob=0.95, risk=RiskLevel.CRITICAL)
            u.run_pretrigger_cycle()
            assert u.state == PreTriggerState.FULL_BRAKE_HANDOFF
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-41-04] 行人TTC=1.8s → 立即升级极高")
        try:
            ped = PedestrianDetection(ttc_s=1.8)
            u = setup_unit(ttc=3.0, prob=0.3, risk=RiskLevel.MEDIUM, pedestrian=ped)
            u.run_pretrigger_cycle()
            assert u.state == PreTriggerState.FULL_BRAKE_HANDOFF
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-41-05] 驾驶员超控 → 解除预触发")
        try:
            u = setup_unit(ttc=2.0, prob=0.75, risk=RiskLevel.HIGH, driver_throttle=50.0)
            u.state = PreTriggerState.PRETRIGGER_ACTIVE
            u.run_pretrigger_cycle()
            assert u.state == PreTriggerState.NORMAL_MONITOR
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-41-06] 闯红灯+交叉来车 → 极高")
        try:
            u = setup_unit(ttc=3.0, prob=0.3, risk=RiskLevel.MEDIUM,
                           red_light=True, cross_has_vehicle=True)
            u.run_pretrigger_cycle()
            assert u.state == PreTriggerState.FULL_BRAKE_HANDOFF
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-41-07] 前车急刹+低TTC → 极高")
        try:
            u = setup_unit(ttc=1.0, prob=0.8, risk=RiskLevel.HIGH, front_decel=7.0)
            u.run_pretrigger_cycle()
            assert u.state == PreTriggerState.FULL_BRAKE_HANDOFF
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-41-08] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == PreTriggerState.SYSTEM_PAUSED
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()