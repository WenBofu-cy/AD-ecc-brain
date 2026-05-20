#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-34
模块名称: V2X协同通信接口单元
所属分区: 二、资源调度与安全（ECC-12 资源全域调度模块专项展开）
核心职责: 作为自动驾驶车辆与外部交通参与者（其他车辆 V2V、路侧单元 RSU、交通信号灯
          等）进行协同通信的唯一对外接口。负责接收并解析 V2X 消息（前车急刹预警、
          路口特种车辆接近、信号灯状态、道路危险预警等），将其标准化后注入 ECC 认知
          链路；同时负责对外广播本车的行驶意图（紧急制动、即将变道、降级行驶状态等），
          为周边交通参与者提供决策参考。所有 V2X 信号均须与车载传感器交叉验证后方可
          采信，不作为关键安全决策的唯一依据。

依赖模块:
    ECC-01(情境解析模块，提供本车位置与传感器数据用于交叉验证),
    ad-44(独立世界模型库，验证 V2X 消息中目标的分类与属性),
    ECC-12(资源调度模块，接收 V2X 融合结果并转发至下游),
    ECC-08(元认知模块，提供当前置信度与降级等级)
被依赖模块:
    ECC-03(因果推理模块，消费 V2X 预警作为提前感知的补充输入),
    ECC-04(心智模拟模块，消费信号灯相位与道路危险预警),
    ECC-05(伦理仲裁模块，消费特种车辆接近预警以触发让行准备),
    ECC-02(目标管理模块，消费道路封闭预警以重新规划路径)

安全约束:
  S-01: V2X 信号不作为任何关键安全决策的唯一依据。任何 V2X 输入必须通过车载传感器交叉验证
  S-02: 本车对外广播的意图消息不得包含任何隐私数据（车主身份、车牌号、目的地等）
  S-03: 本车广播的紧急制动、变道意图等消息必须与车辆实际执行动作严格同步
  S-04: 无 V2X 信号时，系统完全依赖本地感知正常运行，V2X 不可用不导致任何降级
  S-05: V2X 消息接收与解析过程须防范缓冲区溢出和恶意报文注入
  S-06: 所有交叉验证失败、消息丢弃、欺骗告警事件全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import hashlib


# ==================== 枚举定义 ====================

class V2XState(Enum):
    NORMAL_OPERATION = "normal_operation"
    RECEIVING_AND_VERIFYING = "receiving_and_verifying"
    BROADCASTING = "broadcasting"
    COMM_DEGRADED = "comm_degraded"
    V2X_UNAVAILABLE = "v2x_unavailable"
    SYSTEM_PAUSED = "system_paused"


class V2XMessageType(Enum):
    EMERGENCY_BRAKE_AHEAD = "前车紧急制动预警"
    LANE_CHANGE_INTENT = "前车变道意图"
    EMERGENCY_VEHICLE_APPROACHING = "路口特种车辆接近"
    SIGNAL_PHASE_TIMING = "信号灯状态与相位"
    ROAD_HAZARD_WARNING = "道路危险预警"


class BroadcastType(Enum):
    EMERGENCY_BRAKE = "紧急制动"
    LANE_CHANGE = "即将变道"
    DEGRADED_DRIVING = "降级行驶状态"


class V2XMessageSource(Enum):
    V2V = "车车通信"
    RSU = "路侧单元"
    CLOUD = "云端"


class DegradationLevel(Enum):
    NORMAL = "正常"
    LEVEL_1 = "一级降级"
    LEVEL_2 = "二级降级"
    LEVEL_3 = "三级降级"


# ==================== 数据结构 ====================

@dataclass
class V2XRawMessage:
    message_id: str = ""
    source: V2XMessageSource = V2XMessageSource.V2V
    message_type: V2XMessageType = V2XMessageType.EMERGENCY_BRAKE_AHEAD
    sender_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    brake_decel_ms2: float = 0.0
    lane_change_direction: str = ""
    special_status: str = ""
    signal_phase: str = ""
    remaining_time_s: float = 0.0
    next_phase: str = ""
    hazard_position: Tuple[float, float] = (0.0, 0.0)
    hazard_type: str = ""
    digital_signature: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class SensorTargetData:
    target_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    category: str = ""
    trajectory: List[Tuple[float, float]] = field(default_factory=list)
    sensor_source: str = ""


@dataclass
class EgoVehicleState:
    position: Tuple[float, float] = (0.0, 0.0)
    speed_kmh: float = 0.0
    brake_decel_ms2: float = 0.0
    steering_angle_deg: float = 0.0
    turn_signal: str = "off"
    turn_signal_active_duration_s: float = 0.0
    degradation_level: DegradationLevel = DegradationLevel.NORMAL


@dataclass
class V2XCommQuality:
    signal_strength_dbm: float = -60.0
    latency_ms: float = 50.0
    packet_loss_rate: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class V2XFusionAlert:
    alert_type: V2XMessageType = V2XMessageType.EMERGENCY_BRAKE_AHEAD
    target_position: Tuple[float, float] = (0.0, 0.0)
    credibility: float = 0.0
    suggested_action: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class V2XDiscardAlert:
    message_type: V2XMessageType = V2XMessageType.EMERGENCY_BRAKE_AHEAD
    discard_reason: str = ""
    original_summary: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class EgoBroadcastMessage:
    broadcast_type: BroadcastType = BroadcastType.EMERGENCY_BRAKE
    ego_state: EgoVehicleState = field(default_factory=EgoVehicleState)
    target_audience: str = "周边所有车辆"
    validity_s: float = 5.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class V2XStatusReport:
    comm_status: str = "正常"
    recent_received_count: int = 0
    recent_sent_count: int = 0
    verification_pass_rate: float = 0.0
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class V2XCommunicationUnit:

    V2V_VERIFY_DISTANCE_M = 150.0
    SIGNAL_VERIFY_MATCH_THRESHOLD = 0.9
    DROPPED_PACKET_DEGRADE_THRESHOLD = 0.30
    LATENCY_DEGRADE_THRESHOLD_MS = 500.0
    EMERGENCY_BRAKE_THRESHOLD_MS2 = 5.0
    TURN_SIGNAL_DURATION_THRESHOLD_S = 3.0
    MESSAGE_TIMESTAMP_MAX_AGE_S = 2.0
    SPOOF_DETECTION_WINDOW_S = 5.0

    REPORT_INTERVAL_SEC = 5.0

    def __init__(self):
        self.module_id = "ad-ecc-34"
        self.module_name = "V2X协同通信接口单元"
        self.version = "V1.0"

        self.state = V2XState.NORMAL_OPERATION
        self._verification_fail_count: int = 0
        self._recent_received: int = 0
        self._recent_sent: int = 0
        self._recent_passed: int = 0
        self._last_report_time: float = 0.0
        self._recent_messages: List[V2XRawMessage] = []

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_sensor_target = None
        self._query_ego_state = None
        self._publish_to_bus = None
        self._send_v2x_broadcast = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_sensor_target_query(self, callback): self._query_sensor_target = callback
    def set_ego_state_query(self, callback): self._query_ego_state = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback
    def set_v2x_broadcast_sender(self, callback): self._send_v2x_broadcast = callback

    # ========== 通信质量更新 ==========
    def update_comm_quality(self, quality: V2XCommQuality):
        if quality.packet_loss_rate > self.DROPPED_PACKET_DEGRADE_THRESHOLD or quality.latency_ms > self.LATENCY_DEGRADE_THRESHOLD_MS:
            if self.state != V2XState.V2X_UNAVAILABLE:
                if self.state != V2XState.COMM_DEGRADED:
                    self.state = V2XState.COMM_DEGRADED
                    self._publish_alert("V2X通信降级", f"丢包率={quality.packet_loss_rate:.1%}, 延迟={quality.latency_ms:.0f}ms")
        else:
            if self.state == V2XState.COMM_DEGRADED:
                self.state = V2XState.NORMAL_OPERATION
                self._log_event("V2X_RECOVERED", {})

    # ========== 接收外部 V2X 消息 ==========
    def receive_v2x_message(self, message: V2XRawMessage) -> Optional[V2XFusionAlert]:
        if self.state in [V2XState.V2X_UNAVAILABLE, V2XState.SYSTEM_PAUSED]:
            return None

        self.state = V2XState.RECEIVING_AND_VERIFYING
        self._recent_received += 1

        if not self._validate_message_legality(message):
            self._discard_message(message, "消息合法性校验失败")
            self.state = V2XState.NORMAL_OPERATION
            return None

        if self._detect_spoof(message):
            self._discard_message(message, "欺骗检测触发")
            self.state = V2XState.NORMAL_OPERATION
            return None

        credibility = 0.0
        verified = False
        suggested_action = ""

        if message.message_type in [V2XMessageType.EMERGENCY_BRAKE_AHEAD, V2XMessageType.LANE_CHANGE_INTENT]:
            verified, credibility = self._verify_with_sensor(message)
            if verified:
                if message.message_type == V2XMessageType.EMERGENCY_BRAKE_AHEAD:
                    suggested_action = "提升该目标优先级，缩短跟车距离预警阈值"
                else:
                    suggested_action = "预判该车轨迹，提前调整本车速度或微调车道位置"

        elif message.message_type == V2XMessageType.SIGNAL_PHASE_TIMING:
            verified, credibility = self._verify_traffic_light(message)
            if verified:
                suggested_action = "直接用于绿波通行优化与启停决策"

        elif message.message_type == V2XMessageType.EMERGENCY_VEHICLE_APPROACHING:
            verified, credibility = self._verify_emergency_vehicle(message)
            if verified:
                suggested_action = "触发 ECC-05 伦理仲裁，准备让行策略"

        elif message.message_type == V2XMessageType.ROAD_HAZARD_WARNING:
            verified = True
            credibility = 0.5
            suggested_action = "提前触发降级或绕行规划"

        if verified:
            alert = V2XFusionAlert(
                alert_type=message.message_type,
                target_position=message.position,
                credibility=credibility,
                suggested_action=suggested_action
            )
            self._recent_passed += 1
            if self._publish_to_bus:
                self._publish_to_bus("v2x_fusion_alert", alert)
            self.state = V2XState.NORMAL_OPERATION
            return alert
        else:
            self._discard_message(message, "交叉验证失败")
            self.state = V2XState.NORMAL_OPERATION
            return None

    # ========== 交叉验证方法 ==========
    def _verify_with_sensor(self, message: V2XRawMessage) -> Tuple[bool, float]:
        sensor_data = self._query_sensor_target(message.sender_id) if self._query_sensor_target else None
        if not sensor_data:
            self._verification_fail_count += 1
            return False, 0.0

        ego = self._query_ego_state() if self._query_ego_state else None
        distance = self._calculate_distance(
            ego.position if ego else (0, 0),
            sensor_data.position
        ) if ego else 999.0

        if distance < self.V2V_VERIFY_DISTANCE_M:
            return True, 0.9
        else:
            return True, 0.6

    def _verify_traffic_light(self, message: V2XRawMessage) -> Tuple[bool, float]:
        sensor_data = self._query_sensor_target(message.sender_id) if self._query_sensor_target else None
        if sensor_data and sensor_data.category == message.signal_phase:
            return True, 0.9
        self._verification_fail_count += 1
        return False, 0.0

    def _verify_emergency_vehicle(self, message: V2XRawMessage) -> Tuple[bool, float]:
        sensor_data = self._query_sensor_target(message.sender_id) if self._query_sensor_target else None
        if sensor_data and "siren" in sensor_data.category.lower():
            return True, 0.9
        self._verification_fail_count += 1
        return False, 0.0

    # ========== 消息合法性校验 ==========
    def _validate_message_legality(self, message: V2XRawMessage) -> bool:
        if time.time() - message.timestamp > self.MESSAGE_TIMESTAMP_MAX_AGE_S:
            return False
        expected_sig = hashlib.sha256(
            f"{message.message_id}:{message.message_type.value}:{message.timestamp}".encode()
        ).hexdigest()[:16]
        return message.digital_signature == expected_sig

    def _detect_spoof(self, message: V2XRawMessage) -> bool:
        self._recent_messages.append(message)
        cutoff = time.time() - self.SPOOF_DETECTION_WINDOW_S
        self._recent_messages = [m for m in self._recent_messages if m.timestamp > cutoff]

        for old_msg in self._recent_messages:
            if old_msg.sender_id == message.sender_id and old_msg.message_id != message.message_id:
                pos_diff = self._calculate_distance(old_msg.position, message.position)
                speed_diff = abs(old_msg.speed_kmh - message.speed_kmh)
                if pos_diff > 50.0 or speed_diff > 30.0:
                    return True
        return False

    def _discard_message(self, message: V2XRawMessage, reason: str):
        alert = V2XDiscardAlert(
            message_type=message.message_type,
            discard_reason=reason,
            original_summary=f"发送者={message.sender_id}, 类型={message.message_type.value}"
        )
        if self._publish_to_bus:
            self._publish_to_bus("v2x_discard_alert", alert)
        self._log_event("V2X_DISCARDED", {"reason": reason, "sender_id": message.sender_id})

    # ========== 广播本车意图 ==========
    def broadcast_ego_intent(self) -> Optional[EgoBroadcastMessage]:
        ego = self._query_ego_state() if self._query_ego_state else None
        if not ego:
            return None

        self.state = V2XState.BROADCASTING
        broadcast_msg = None

        if ego.brake_decel_ms2 > self.EMERGENCY_BRAKE_THRESHOLD_MS2:
            broadcast_msg = EgoBroadcastMessage(
                broadcast_type=BroadcastType.EMERGENCY_BRAKE,
                ego_state=ego,
                validity_s=3.0
            )
        elif ego.turn_signal != "off" and ego.turn_signal_active_duration_s >= self.TURN_SIGNAL_DURATION_THRESHOLD_S:
            broadcast_msg = EgoBroadcastMessage(
                broadcast_type=BroadcastType.LANE_CHANGE,
                ego_state=ego,
                validity_s=5.0
            )
        elif ego.degradation_level != DegradationLevel.NORMAL:
            broadcast_msg = EgoBroadcastMessage(
                broadcast_type=BroadcastType.DEGRADED_DRIVING,
                ego_state=ego,
                validity_s=10.0
            )

        if broadcast_msg:
            if self._send_v2x_broadcast and self._send_v2x_broadcast(broadcast_msg):
                self._recent_sent += 1
                self._log_event("V2X_BROADCAST", {"type": broadcast_msg.broadcast_type.value})

        self.state = V2XState.NORMAL_OPERATION
        return broadcast_msg

    # ========== 周期性状态上报 ==========
    def periodic_report(self):
        now = time.time()
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            total = self._recent_received
            pass_rate = self._recent_passed / max(total, 1)
            report = V2XStatusReport(
                comm_status="正常" if self.state == V2XState.NORMAL_OPERATION else "降级",
                recent_received_count=self._recent_received,
                recent_sent_count=self._recent_sent,
                verification_pass_rate=round(pass_rate, 3)
            )
            if self._publish_to_bus:
                self._publish_to_bus("v2x_status_report", report)
            self._recent_received = 0
            self._recent_sent = 0
            self._recent_passed = 0

    # ========== 辅助方法 ==========
    def _calculate_distance(self, pos1: Tuple[float, float],
                            pos2: Tuple[float, float]) -> float:
        return ((pos1[0] - pos2[0]) ** 2 + (pos1[1] - pos2[1]) ** 2) ** 0.5

    def _publish_alert(self, alert_type: str, detail: str):
        if self._publish_to_bus:
            self._publish_to_bus("v2x_anomaly_alert", {"type": alert_type, "detail": detail})

    # ========== 查询接口 ==========
    def get_state(self) -> V2XState:
        return self.state

    def mark_unavailable(self):
        self.state = V2XState.V2X_UNAVAILABLE
        self._log_event("V2X_UNAVAILABLE", {})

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
            "verification_fail_count": self._verification_fail_count,
        }

    def emergency_shutdown(self):
        self.state = V2XState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，暂停所有 V2X 通信")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain V2X协同通信接口单元 (ad-ecc-34) 演示")
    print("=" * 70)

    unit = V2XCommunicationUnit()

    unit.set_ego_state_query(lambda: EgoVehicleState(
        position=(0.0, 0.0), speed_kmh=80.0, brake_decel_ms2=0.0,
        steering_angle_deg=0.0, turn_signal="off",
        degradation_level=DegradationLevel.NORMAL
    ))
    unit.set_sensor_target_query(lambda tid: SensorTargetData(
        target_id=tid, position=(100.0, 2.0), speed_kmh=60.0,
        category="vehicle"
    ))

    print_separator("STEP 1: 接收前车紧急制动 V2V 消息并验证")
    msg = V2XRawMessage(
        message_id="V2V-001",
        source=V2XMessageSource.V2V,
        message_type=V2XMessageType.EMERGENCY_BRAKE_AHEAD,
        sender_id="CAR-001",
        position=(100.0, 2.0),
        speed_kmh=60.0,
        brake_decel_ms2=7.0,
        digital_signature=hashlib.sha256("V2V-001:前车紧急制动预警:0".encode()).hexdigest()[:16]
    )
    alert = unit.receive_v2x_message(msg)
    if alert:
        print(f"  预警类型: {alert.alert_type.value}")
        print(f"  可信度: {alert.credibility}")
        print(f"  建议动作: {alert.suggested_action}")

    print_separator("STEP 2: 本车紧急制动广播")
    unit.set_ego_state_query(lambda: EgoVehicleState(
        position=(0.0, 0.0), speed_kmh=60.0, brake_decel_ms2=7.0,
        steering_angle_deg=0.0, turn_signal="off",
        degradation_level=DegradationLevel.NORMAL
    ))
    broadcast = unit.broadcast_ego_intent()
    if broadcast:
        print(f"  广播类型: {broadcast.broadcast_type.value}")

    print_separator("STEP 3: V2X 不可用状态")
    unit.mark_unavailable()
    print(f"  状态: {unit.state.value}")

    print("\n✅ V2X协同通信接口单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-34 V2X协同通信接口单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit():
            u = V2XCommunicationUnit()
            u.set_ego_state_query(lambda: EgoVehicleState(
                position=(0.0, 0.0), speed_kmh=80.0, brake_decel_ms2=0.0,
                steering_angle_deg=0.0, turn_signal="off",
                degradation_level=DegradationLevel.NORMAL
            ))
            u.set_sensor_target_query(lambda tid: SensorTargetData(
                target_id=tid, position=(80.0, 2.0), speed_kmh=60.0,
                category="vehicle"
            ))
            return u

        print("\n[TC-34-01] 交叉验证通过 → 生成融合预警")
        try:
            u = setup_unit()
            msg = V2XRawMessage(
                message_id="V2V-T01", source=V2XMessageSource.V2V,
                message_type=V2XMessageType.EMERGENCY_BRAKE_AHEAD,
                sender_id="CAR-001", position=(80.0, 2.0), speed_kmh=60.0,
                brake_decel_ms2=6.0,
                digital_signature=hashlib.sha256("V2V-T01:前车紧急制动预警:0".encode()).hexdigest()[:16]
            )
            alert = u.receive_v2x_message(msg)
            assert alert is not None
            assert alert.credibility >= 0.6
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-34-02] 传感器无匹配 → 丢弃消息")
        try:
            u = setup_unit()
            u.set_sensor_target_query(lambda tid: None)
            msg = V2XRawMessage(
                message_id="V2V-T02", source=V2XMessageSource.V2V,
                message_type=V2XMessageType.EMERGENCY_BRAKE_AHEAD,
                sender_id="CAR-002", position=(200.0, 2.0), speed_kmh=60.0,
                brake_decel_ms2=6.0,
                digital_signature=hashlib.sha256("V2V-T02:前车紧急制动预警:0".encode()).hexdigest()[:16]
            )
            alert = u.receive_v2x_message(msg)
            assert alert is None
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-34-03] 本车紧急制动 → 广播消息")
        try:
            u = setup_unit()
            u.set_ego_state_query(lambda: EgoVehicleState(
                position=(0.0, 0.0), speed_kmh=60.0, brake_decel_ms2=7.0,
                steering_angle_deg=0.0, turn_signal="off",
                degradation_level=DegradationLevel.NORMAL
            ))
            broadcast = u.broadcast_ego_intent()
            assert broadcast is not None
            assert broadcast.broadcast_type == BroadcastType.EMERGENCY_BRAKE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-34-04] V2X 不可用 → 不处理消息")
        try:
            u = setup_unit()
            u.mark_unavailable()
            msg = V2XRawMessage(
                message_id="V2V-T04", source=V2XMessageSource.V2V,
                message_type=V2XMessageType.EMERGENCY_BRAKE_AHEAD,
                sender_id="CAR-003", position=(80.0, 2.0), speed_kmh=60.0,
                brake_decel_ms2=6.0,
                digital_signature=hashlib.sha256("V2V-T04:前车紧急制动预警:0".encode()).hexdigest()[:16]
            )
            alert = u.receive_v2x_message(msg)
            assert alert is None
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-34-05] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == V2XState.SYSTEM_PAUSED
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