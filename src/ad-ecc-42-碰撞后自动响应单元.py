#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-42
模块名称: 碰撞后自动响应单元
所属分区: 五、安全专项（主动安全防护）
核心职责: 在车辆发生碰撞或安全气囊触发后，立即执行标准化的碰撞后响应流程。包括：紧急
          停车并开启双闪、自动解锁车门、切断高压电源、上报事故位置与严重等级至云端
          救援平台、锁定事故前后完整行车数据不可覆写、通过V2V广播事故预警。在确保乘员
          安全的前提下，最大限度降低二次事故风险，并为事后责任判定提供完整的数据支撑。

依赖模块:
    ECC-17(车辆基础状态感知单元，提供碰撞传感器、安全气囊状态、高压系统状态),
    ECC-01(情境解析模块，提供事故位置与周边环境),
    ECC-23(行车日志与责任判定数据留存单元，执行事故数据锁定),
    ECC-12(资源调度模块，上报救援与广播预警),
    ECC-33(远程车主通信单元，通知车主事故信息),
    ad-45(交通法律法规库，提供事故后处置义务)
被依赖模块:
    ECC-09(内生动机模块，事故后触发返航评估或等待救援决策),
    ECC-05(伦理仲裁模块，接收事故严重度评估进行后续伦理决策)

安全约束:
  S-01: 碰撞响应流程具有最高优先级，不可被紧急熔断或任何其他指令打断
  S-02: 碰撞后若安全气囊触发，高压系统必须在车辆完全停止后500ms内切断
  S-03: 车门解锁必须在车辆完全停止后执行，且解锁后不可自动重新上锁
  S-04: 事故数据锁定为不可逆操作
  S-05: 碰撞涉及行人或非机动车时，必须立即上报急救请求
  S-06: V2V事故预警广播仅描述事故位置与占用车道，不得泄露人员信息
  S-07: 所有碰撞响应动作全量写入 ECC-23 不可变日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import math


# ==================== 枚举定义 ====================

class CrashResponseState(Enum):
    NORMAL_MONITOR = "normal_monitor"
    COLLISION_DETECTING = "collision_detecting"
    EMERGENCY_STOPPING = "emergency_stopping"
    POST_CRASH_SAFETY = "post_crash_safety"
    DATA_LOCKING = "data_locking"
    RESCUE_REPORTING = "rescue_reporting"
    POST_CRASH_WAITING = "post_crash_waiting"
    SYSTEM_PAUSED = "system_paused"


class CrashSeverity(Enum):
    MINOR = "轻微"
    MODERATE = "中度"
    SEVERE = "重度"
    CRITICAL = "极重度"


class CrashPhase(Enum):
    DETECTION = "碰撞检测"
    STOPPING = "紧急停车"
    SAFETY = "安全处置"
    LOCKING = "数据锁定"
    REPORTING = "救援上报"
    WAITING = "等待救援"


class VehicleMoveState(Enum):
    DRIVING = "行驶中"
    STATIONARY = "静止"


# ==================== 数据结构 ====================

@dataclass
class CrashDetectionSignal:
    crash_sensor_triggered: bool = False
    acceleration_peak_g: float = 0.0
    crash_direction: str = ""
    crash_location: str = ""
    airbag_deployed: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class VehicleHealth:
    high_voltage_status: str = "正常"
    high_voltage_cut_success: bool = False
    door_lock_status: str = "锁定"
    brake_system_status: str = "正常"
    steering_system_status: str = "正常"
    communication_system_status: str = "正常"
    battery_thermal_runaway_risk: bool = False
    vehicle_can_move: bool = False
    vehicle_stationary_before_crash: bool = False


@dataclass
class CrashEnvironment:
    gps_coordinates: Tuple[float, float] = (0.0, 0.0)
    road_type: str = ""
    weather: str = ""
    surrounding_vehicles_pedestrians: bool = False
    at_intersection: bool = False
    involves_other_vehicles: bool = False
    involves_pedestrians: bool = False
    current_lane: str = ""
    is_dangerous_position: bool = False
    approaching_vehicles: bool = False


@dataclass
class OccupantStatus:
    driver_present: bool = True
    passenger_count: int = 0
    seatbelts_fastened: bool = True
    seat_occupancy: Dict[int, bool] = field(default_factory=dict)


@dataclass
class EmergencyStopCommand:
    target_speed_kmh: float = 0.0
    max_deceleration_ms2: float = 5.0
    hazard_lights_on: bool = True
    preferred_pull_over_direction: str = "right"
    timestamp: float = field(default_factory=time.time)


@dataclass
class DataLockCommand:
    lock_window_start_s: float = 0.0
    lock_window_end_s: float = 0.0
    lock_reason: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class RescueReportRequest:
    crash_location: Tuple[float, float] = (0.0, 0.0)
    severity: CrashSeverity = CrashSeverity.MINOR
    crash_direction: str = ""
    airbag_deployed: bool = False
    occupant_condition: str = ""
    needs_ambulance: bool = False
    involves_other_vehicles: bool = False
    involves_pedestrians: bool = False
    high_voltage_disconnected: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class V2VBroadcastMessage:
    crash_location: Tuple[float, float] = (0.0, 0.0)
    blocked_lanes: str = ""
    suggest_detour: bool = True
    timestamp: float = field(default_factory=time.time)


@dataclass
class OwnerNotification:
    crash_summary: str = ""
    location: Tuple[float, float] = (0.0, 0.0)
    severity: CrashSeverity = CrashSeverity.MINOR
    rescue_reported: bool = False
    suggested_action: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class CrashResponseStatus:
    current_phase: CrashPhase = CrashPhase.DETECTION
    completed_actions: List[str] = field(default_factory=list)
    pending_actions: List[str] = field(default_factory=list)
    vehicle_health_summary: str = ""
    remaining_environmental_risk: str = ""
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class PostCrashResponseUnit:

    CRASH_ACCEL_THRESHOLD_G = 3.0
    STATIONARY_CRASH_ACCEL_THRESHOLD_G = 1.5
    CRASH_CONFIRMATION_TIME_S = 0.05
    HIGH_VOLTAGE_CUTOFF_DEADLINE_S = 0.5
    DANGEROUS_POSITION_SPEED_KMH = 5.0
    MAX_PULL_OVER_DISTANCE_M = 50.0

    def __init__(self):
        self.module_id = "ad-ecc-42"
        self.module_name = "碰撞后自动响应单元"
        self.version = "V1.0"

        self.state = CrashResponseState.NORMAL_MONITOR
        self._crash_info: Dict[str, Any] = {}
        self._crash_time: float = 0.0
        self._response_phase = CrashPhase.DETECTION
        self._vehicle_stopped = False
        self._vehicle_stabilized = False
        self._high_voltage_cut = False
        self._high_voltage_cutoff_start_time: float = 0.0
        self._high_voltage_cutoff_timeout: bool = False
        self._doors_unlocked = False
        self._data_locked = False
        self._rescue_reported = False
        self._rescue_report_pending = False
        self._pull_over_completed = False
        self._pre_crash_stationary = False
        self._secondary_crash_risk = False

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_crash_signal = None
        self._query_vehicle_health = None
        self._query_crash_environment = None
        self._query_occupant_status = None
        self._publish_to_bus = None
        self._get_vehicle_speed = None
        self._get_vehicle_pitch_deg = None
        self._get_vehicle_roll_deg = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_crash_signal_query(self, callback):
        self._query_crash_signal = callback

    def set_vehicle_health_query(self, callback):
        self._query_vehicle_health = callback

    def set_crash_environment_query(self, callback):
        self._query_crash_environment = callback

    def set_occupant_status_query(self, callback):
        self._query_occupant_status = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    def set_vehicle_speed_query(self, callback):
        self._get_vehicle_speed = callback

    def set_vehicle_pitch_query(self, callback):
        self._get_vehicle_pitch_deg = callback

    def set_vehicle_roll_query(self, callback):
        self._get_vehicle_roll_deg = callback

    # ========== 主循环 ==========
    def run_response_cycle(self) -> Optional[CrashResponseStatus]:
        if self.state in [CrashResponseState.EMERGENCY_STOPPING,
                          CrashResponseState.POST_CRASH_SAFETY,
                          CrashResponseState.DATA_LOCKING,
                          CrashResponseState.RESCUE_REPORTING,
                          CrashResponseState.POST_CRASH_WAITING]:
            self._continue_response_flow()
            return self._build_status_report()

        signal = self._query_crash_signal() if self._query_crash_signal else None
        health = self._query_vehicle_health() if self._query_vehicle_health else VehicleHealth()
        is_stationary = health.vehicle_stationary_before_crash
        threshold = self.STATIONARY_CRASH_ACCEL_THRESHOLD_G if is_stationary else self.CRASH_ACCEL_THRESHOLD_G

        if signal and (signal.acceleration_peak_g >= threshold or signal.airbag_deployed):
            self.state = CrashResponseState.COLLISION_DETECTING
            time.sleep(self.CRASH_CONFIRMATION_TIME_S)
            signal2 = self._query_crash_signal() if self._query_crash_signal else None
            if signal2 and (signal2.acceleration_peak_g >= threshold or signal2.airbag_deployed):
                self._pre_crash_stationary = is_stationary
                self._initiate_crash_response(signal2)
            else:
                self.state = CrashResponseState.NORMAL_MONITOR
                self._log_event("FALSE_TRIGGER", {"accel_g": signal.acceleration_peak_g})

        return self._build_status_report()

    def _initiate_crash_response(self, signal: CrashDetectionSignal):
        self._log_event("CRASH_CONFIRMED", {
            "accel_g": signal.acceleration_peak_g,
            "airbag": signal.airbag_deployed,
            "direction": signal.crash_direction,
            "was_stationary": self._pre_crash_stationary
        })

        self._crash_time = time.time()
        health = self._query_vehicle_health() if self._query_vehicle_health else VehicleHealth()
        severity = self._determine_severity(signal.acceleration_peak_g, signal.airbag_deployed, health)

        env = self._query_crash_environment() if self._query_crash_environment else CrashEnvironment()
        if env.involves_pedestrians and severity == CrashSeverity.MODERATE:
            severity = CrashSeverity.SEVERE
        if self._pre_crash_stationary and severity == CrashSeverity.SEVERE:
            severity = CrashSeverity.MODERATE

        self._crash_info = {
            "timestamp": self._crash_time,
            "acceleration_peak_g": signal.acceleration_peak_g,
            "crash_direction": signal.crash_direction,
            "airbag_deployed": signal.airbag_deployed,
            "severity": severity
        }

        self.state = CrashResponseState.EMERGENCY_STOPPING
        self._response_phase = CrashPhase.STOPPING
        self._vehicle_stopped = False
        self._vehicle_stabilized = False
        self._high_voltage_cut = False
        self._high_voltage_cutoff_start_time = 0.0
        self._high_voltage_cutoff_timeout = False
        self._doors_unlocked = False
        self._data_locked = False
        self._rescue_reported = False
        self._rescue_report_pending = False
        self._pull_over_completed = False
        self._secondary_crash_risk = False

        decel = 8.0 if severity in [CrashSeverity.SEVERE, CrashSeverity.CRITICAL] else 5.0
        if health.brake_system_status != "正常":
            decel = 2.0  # 制动失效时降低期望，依赖EPB和惯性

        stop_cmd = EmergencyStopCommand(
            target_speed_kmh=0.0,
            max_deceleration_ms2=decel,
            hazard_lights_on=True
        )
        self._publish("emergency_stop_command", stop_cmd)

    def _continue_response_flow(self):
        now = time.time()

        # 紧急停车阶段
        if self.state == CrashResponseState.EMERGENCY_STOPPING:
            speed = self._get_vehicle_speed() if self._get_vehicle_speed else 0.0
            pitch = abs(self._get_vehicle_pitch_deg() if self._get_vehicle_pitch_deg else 0.0)
            roll = abs(self._get_vehicle_roll_deg() if self._get_vehicle_roll_deg else 0.0)
            is_stable = pitch < 3.0 and roll < 3.0  # 车身姿态稳定

            if speed == 0.0 and is_stable and not self._vehicle_stopped:
                self._vehicle_stopped = True
                self._vehicle_stabilized = True
                self._log_event("VEHICLE_STOPPED", {"pitch": pitch, "roll": roll})
                self._response_phase = CrashPhase.SAFETY
                self.state = CrashResponseState.POST_CRASH_SAFETY
            elif speed == 0.0 and not self._vehicle_stopped:
                self._vehicle_stopped = True  # 车速为0但姿态未稳，继续等待稳定

        # 安全处置阶段
        elif self.state == CrashResponseState.POST_CRASH_SAFETY:
            severity = self._crash_info.get("severity", CrashSeverity.MINOR)
            health = self._query_vehicle_health() if self._query_vehicle_health else VehicleHealth()
            env = self._query_crash_environment() if self._query_crash_environment else CrashEnvironment()

            # 高压断电（含超时校验）
            if self._crash_info.get("airbag_deployed", False) and not self._high_voltage_cut:
                if self._vehicle_stopped:
                    if self._high_voltage_cutoff_start_time == 0.0:
                        self._high_voltage_cutoff_start_time = now
                        self._publish("high_voltage_cutoff", {"action": "cutoff"})
                    if now - self._high_voltage_cutoff_start_time > self.HIGH_VOLTAGE_CUTOFF_DEADLINE_S:
                        self._high_voltage_cutoff_timeout = True
                        self._log_event("HIGH_VOLTAGE_CUTOFF_TIMEOUT", {"elapsed": now - self._high_voltage_cutoff_start_time})
                    if health.high_voltage_cut_success or self._high_voltage_cutoff_timeout:
                        self._high_voltage_cut = True
                        self._log_event("HIGH_VOLTAGE_CUT_COMPLETE", {"success": health.high_voltage_cut_success})

            if severity in [CrashSeverity.MODERATE, CrashSeverity.SEVERE, CrashSeverity.CRITICAL]:
                if not self._high_voltage_cut:
                    if self._high_voltage_cutoff_start_time == 0.0:
                        self._high_voltage_cutoff_start_time = now
                        self._publish("high_voltage_cutoff", {"action": "cutoff"})
                    if health.high_voltage_cut_success:
                        self._high_voltage_cut = True
                if not self._doors_unlocked:
                    self._publish("doors_unlock", {"action": "unlock"})
                    self._doors_unlocked = True

            # 危险位置自主挪车
            if env.is_dangerous_position and health.vehicle_can_move and not self._pull_over_completed and severity != CrashSeverity.CRITICAL:
                pull_cmd = EmergencyStopCommand(
                    target_speed_kmh=self.DANGEROUS_POSITION_SPEED_KMH,
                    max_deceleration_ms2=2.0,
                    hazard_lights_on=True,
                    preferred_pull_over_direction="right"
                )
                self._publish("pull_over_to_safe_position", pull_cmd)
                self._pull_over_completed = True
                self._log_event("PULL_OVER_INITIATED", {})

            # 二次碰撞风险监测
            if env.approaching_vehicles and not self._secondary_crash_risk:
                self._secondary_crash_risk = True
                self._publish("secondary_crash_warning", {"alert": "后方来车，保持双闪警示"})
                self._log_event("SECONDARY_CRASH_RISK", {})

            self._response_phase = CrashPhase.LOCKING
            self.state = CrashResponseState.DATA_LOCKING

        # 数据锁定
        elif self.state == CrashResponseState.DATA_LOCKING:
            if not self._data_locked:
                severity = self._crash_info.get("severity", CrashSeverity.MINOR)
                window_s = self._get_lock_window(severity)
                lock_cmd = DataLockCommand(
                    lock_window_start_s=self._crash_time - window_s,
                    lock_window_end_s=self._crash_time + window_s,
                    lock_reason="碰撞事件"
                )
                self._publish("crash_data_lock", lock_cmd)
                self._data_locked = True
                self._response_phase = CrashPhase.REPORTING
                self.state = CrashResponseState.RESCUE_REPORTING

        # 救援上报
        elif self.state == CrashResponseState.RESCUE_REPORTING:
            if not self._rescue_reported and not self._rescue_report_pending:
                severity = self._crash_info.get("severity", CrashSeverity.MINOR)
                env = self._query_crash_environment() if self._query_crash_environment else CrashEnvironment()
                occupant = self._query_occupant_status() if self._query_occupant_status else OccupantStatus()
                health = self._query_vehicle_health() if self._query_vehicle_health else VehicleHealth()

                if health.communication_system_status != "正常":
                    self._rescue_report_pending = True
                    self._log_event("RESCUE_REPORT_PENDING", {"reason": "通信中断"})
                else:
                    rescue_req = RescueReportRequest(
                        crash_location=env.gps_coordinates,
                        severity=severity,
                        crash_direction=self._crash_info.get("crash_direction", ""),
                        airbag_deployed=self._crash_info.get("airbag_deployed", False),
                        occupant_condition=f"驾驶员在位:{occupant.driver_present}, 乘客数:{occupant.passenger_count}",
                        needs_ambulance=(severity in [CrashSeverity.SEVERE, CrashSeverity.CRITICAL]) or env.involves_pedestrians,
                        involves_other_vehicles=env.involves_other_vehicles,
                        involves_pedestrians=env.involves_pedestrians,
                        high_voltage_disconnected=self._high_voltage_cut
                    )
                    self._publish("rescue_report", rescue_req)

                    if severity in [CrashSeverity.SEVERE, CrashSeverity.CRITICAL]:
                        v2v_msg = V2VBroadcastMessage(
                            crash_location=env.gps_coordinates,
                            blocked_lanes=env.current_lane,
                            suggest_detour=True
                        )
                        self._publish("v2v_crash_broadcast", v2v_msg)

                    owner_msg = OwnerNotification(
                        crash_summary=f"碰撞严重度:{severity.value}",
                        location=env.gps_coordinates,
                        severity=severity,
                        rescue_reported=True,
                        suggested_action="请立即前往现场或联系救援" if severity in [CrashSeverity.SEVERE, CrashSeverity.CRITICAL] else "车辆已安全停车，请查看"
                    )
                    self._publish("owner_notification", owner_msg)

                    self._rescue_reported = True
                    self._log_event("RESCUE_REPORTED", {})

                self._response_phase = CrashPhase.WAITING
                self.state = CrashResponseState.POST_CRASH_WAITING

        # 等待救援
        elif self.state == CrashResponseState.POST_CRASH_WAITING:
            # 通信恢复后补报
            if self._rescue_report_pending and not self._rescue_reported:
                health = self._query_vehicle_health() if self._query_vehicle_health else VehicleHealth()
                if health.communication_system_status == "正常":
                    severity = self._crash_info.get("severity", CrashSeverity.MINOR)
                    env = self._query_crash_environment() if self._query_crash_environment else CrashEnvironment()
                    occupant = self._query_occupant_status() if self._query_occupant_status else OccupantStatus()
                    rescue_req = RescueReportRequest(
                        crash_location=env.gps_coordinates,
                        severity=severity,
                        crash_direction=self._crash_info.get("crash_direction", ""),
                        airbag_deployed=self._crash_info.get("airbag_deployed", False),
                        occupant_condition=f"驾驶员在位:{occupant.driver_present}, 乘客数:{occupant.passenger_count}",
                        needs_ambulance=(severity in [CrashSeverity.SEVERE, CrashSeverity.CRITICAL]) or env.involves_pedestrians,
                        involves_other_vehicles=env.involves_other_vehicles,
                        involves_pedestrians=env.involves_pedestrians,
                        high_voltage_disconnected=self._high_voltage_cut
                    )
                    self._publish("rescue_report", rescue_req)
                    self._rescue_reported = True
                    self._rescue_report_pending = False

            # 电池热失控监控
            health = self._query_vehicle_health() if self._query_vehicle_health else VehicleHealth()
            if health.battery_thermal_runaway_risk:
                self._publish("battery_thermal_alert", {"alert": "热失控风险，建议乘员撤离"})
                self._log_event("THERMAL_RUNAWAY_RISK", {})

    def _determine_severity(self, accel_g: float, airbag: bool, health: VehicleHealth) -> CrashSeverity:
        if accel_g >= 8.0 or airbag:
            if health.brake_system_status == "失效" or health.steering_system_status == "失效":
                return CrashSeverity.CRITICAL
            return CrashSeverity.SEVERE
        elif accel_g >= self.CRASH_ACCEL_THRESHOLD_G:
            return CrashSeverity.MODERATE
        else:
            return CrashSeverity.MINOR

    def _get_lock_window(self, severity: CrashSeverity) -> float:
        mapping = {
            CrashSeverity.MINOR: 30,
            CrashSeverity.MODERATE: 60,
            CrashSeverity.SEVERE: 120,
            CrashSeverity.CRITICAL: 300
        }
        return mapping.get(severity, 60)

    # ========== 应急退出接口 ==========
    def confirm_rescue_completed(self):
        """人工确认救援完成，退出等待状态，执行车辆自检并恢复"""
        if self.state == CrashResponseState.POST_CRASH_WAITING:
            self._log_event("RESCUE_CONFIRMED", {})
            self._reset_to_normal()
            return True
        return False

    def reset_module(self):
        """强制重置模块状态（用于维护或异常恢复）"""
        self._reset_to_normal()
        self._log_event("MODULE_RESET", {})

    def _reset_to_normal(self):
        self.state = CrashResponseState.NORMAL_MONITOR
        self._crash_info = {}
        self._crash_time = 0.0
        self._response_phase = CrashPhase.DETECTION
        self._vehicle_stopped = False
        self._vehicle_stabilized = False
        self._high_voltage_cut = False
        self._high_voltage_cutoff_start_time = 0.0
        self._high_voltage_cutoff_timeout = False
        self._doors_unlocked = False
        self._data_locked = False
        self._rescue_reported = False
        self._rescue_report_pending = False
        self._pull_over_completed = False
        self._pre_crash_stationary = False
        self._secondary_crash_risk = False

    def _publish(self, topic: str, data: Any):
        if self._publish_to_bus:
            self._publish_to_bus(topic, data)

    def _build_status_report(self) -> CrashResponseStatus:
        completed = []
        pending = []
        if self._vehicle_stopped and self._vehicle_stabilized:
            completed.append("紧急停车")
        else:
            pending.append("紧急停车")
        if self._high_voltage_cut:
            completed.append("高压断电")
        elif self._crash_info.get("airbag_deployed"):
            pending.append("高压断电")
        if self._doors_unlocked:
            completed.append("车门解锁")
        elif self._crash_info.get("severity", CrashSeverity.MINOR) in [CrashSeverity.MODERATE, CrashSeverity.SEVERE, CrashSeverity.CRITICAL]:
            pending.append("车门解锁")
        if self._data_locked:
            completed.append("数据锁定")
        else:
            pending.append("数据锁定")
        if self._rescue_reported:
            completed.append("救援上报")
        elif self._rescue_report_pending:
            pending.append("救援上报(通信中断待补报)")
        else:
            pending.append("救援上报")
        if self._pull_over_completed:
            completed.append("安全挪车")

        health = self._query_vehicle_health() if self._query_vehicle_health else VehicleHealth()
        health_summary = f"制动:{health.brake_system_status}, 转向:{health.steering_system_status}, 高压:{'已断' if self._high_voltage_cut else '正常'}"
        env = self._query_crash_environment() if self._query_crash_environment else CrashEnvironment()
        env_risk = ""
        if env.is_dangerous_position:
            env_risk += "危险位置; "
        if env.approaching_vehicles:
            env_risk += "后方来车; "
        if health.battery_thermal_runaway_risk:
            env_risk += "电池热失控风险; "
        if not env_risk:
            env_risk = "无"

        return CrashResponseStatus(
            current_phase=self._response_phase,
            completed_actions=completed,
            pending_actions=pending,
            vehicle_health_summary=health_summary,
            remaining_environmental_risk=env_risk
        )

    # ========== 查询接口 ==========
    def get_state(self) -> CrashResponseState:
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
        if self.state not in [CrashResponseState.EMERGENCY_STOPPING,
                              CrashResponseState.POST_CRASH_SAFETY,
                              CrashResponseState.DATA_LOCKING,
                              CrashResponseState.RESCUE_REPORTING,
                              CrashResponseState.POST_CRASH_WAITING]:
            self.state = CrashResponseState.SYSTEM_PAUSED
            print(f"[{self.module_id}] 紧急熔断，暂停监控")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 碰撞后自动响应单元 (ad-ecc-42) 演示")
    print("=" * 70)

    unit = PostCrashResponseUnit()

    crash_occurred = [False]
    speed_value = [80.0]

    def mock_crash_signal():
        if crash_occurred[0]:
            return CrashDetectionSignal(
                crash_sensor_triggered=True,
                acceleration_peak_g=10.0,
                crash_direction="前方",
                airbag_deployed=True
            )
        return None

    def mock_vehicle_health():
        return VehicleHealth(
            high_voltage_cut_success=True,
            vehicle_can_move=True
        )

    def mock_environment():
        return CrashEnvironment(
            gps_coordinates=(31.2304, 121.4737),
            road_type="高速公路",
            current_lane="左侧车道",
            involves_pedestrians=False,
            is_dangerous_position=True,
            approaching_vehicles=True
        )

    def mock_occupant():
        return OccupantStatus(driver_present=True, passenger_count=2)

    def mock_speed():
        return speed_value[0]

    unit.set_crash_signal_query(mock_crash_signal)
    unit.set_vehicle_health_query(mock_vehicle_health)
    unit.set_crash_environment_query(mock_environment)
    unit.set_occupant_status_query(mock_occupant)
    unit.set_vehicle_speed_query(mock_speed)
    unit.set_vehicle_pitch_query(lambda: 0.5)
    unit.set_vehicle_roll_query(lambda: 0.3)

    print_separator("STEP 1: 未发生碰撞，常规监控")
    unit.run_response_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 2: 发生碰撞，触发完整响应流程")
    crash_occurred[0] = True
    unit.run_response_cycle()
    print(f"  状态: {unit.state.value}")

    speed_value[0] = 0.0
    for _ in range(5):
        unit.run_response_cycle()
        print(f"  状态: {unit.state.value}")

    print_separator("STEP 3: 人工确认救援完成，复位模块")
    unit.confirm_rescue_completed()
    print(f"  状态: {unit.state.value}")

    print("\n✅ 碰撞后自动响应单元演示完成")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-42 碰撞后自动响应单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(accel_g=0.0, airbag=False, involves_pedestrians=False, speed=80.0, stationary=False):
            u = PostCrashResponseUnit()
            u.set_crash_signal_query(lambda: CrashDetectionSignal(
                crash_sensor_triggered=True if accel_g >= 3.0 else False,
                acceleration_peak_g=accel_g,
                airbag_deployed=airbag
            ) if accel_g >= 3.0 or airbag else None)
            u.set_vehicle_health_query(lambda: VehicleHealth(
                high_voltage_cut_success=True,
                vehicle_stationary_before_crash=stationary
            ))
            u.set_crash_environment_query(lambda: CrashEnvironment(
                gps_coordinates=(31.0, 121.0),
                involves_pedestrians=involves_pedestrians,
                is_dangerous_position=False
            ))
            u.set_occupant_status_query(lambda: OccupantStatus())
            u.set_vehicle_speed_query(lambda: speed)
            u.set_vehicle_pitch_query(lambda: 0.0)
            u.set_vehicle_roll_query(lambda: 0.0)
            return u

        print("\n[TC-42-01] 5g碰撞 → 确认中度碰撞，启动响应")
        try:
            u = setup_unit(accel_g=5.0)
            u.run_response_cycle()
            u.run_response_cycle()
            assert u.state == CrashResponseState.EMERGENCY_STOPPING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-42-02] 2g，50ms后无持续信号 → 误触发")
        try:
            u = PostCrashResponseUnit()
            call_count = [0]
            def fake_signal():
                call_count[0] += 1
                if call_count[0] == 1:
                    return CrashDetectionSignal(acceleration_peak_g=2.5)
                return None
            u.set_crash_signal_query(fake_signal)
            u.set_vehicle_health_query(lambda: VehicleHealth())
            u.set_crash_environment_query(lambda: CrashEnvironment())
            u.set_occupant_status_query(lambda: OccupantStatus())
            u.run_response_cycle()
            assert u.state == CrashResponseState.NORMAL_MONITOR
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-42-03] 中度碰撞+涉及行人 → 升级为重度")
        try:
            u = setup_unit(accel_g=5.0, involves_pedestrians=True)
            u.run_response_cycle()
            u.run_response_cycle()
            u.run_response_cycle()
            assert u._crash_info.get("severity") == CrashSeverity.SEVERE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-42-04] 碰撞响应不可被熔断打断")
        try:
            u = setup_unit(accel_g=10.0, airbag=True)
            u.run_response_cycle()
            u.run_response_cycle()
            assert u.state == CrashResponseState.EMERGENCY_STOPPING
            u.emergency_shutdown()
            assert u.state != CrashResponseState.SYSTEM_PAUSED
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-42-05] 人工确认救援后复位")
        try:
            u = setup_unit(accel_g=5.0)
            u.run_response_cycle()
            u.run_response_cycle()
            u.state = CrashResponseState.POST_CRASH_WAITING
            result = u.confirm_rescue_completed()
            assert result
            assert u.state == CrashResponseState.NORMAL_MONITOR
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-42-06] 静止碰撞使用更低阈值")
        try:
            u = setup_unit(accel_g=2.0, stationary=True)
            u.run_response_cycle()
            u.run_response_cycle()
            assert u.state == CrashResponseState.EMERGENCY_STOPPING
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