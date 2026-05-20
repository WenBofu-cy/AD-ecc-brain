#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-33
模块名称: 远程车主通信单元
所属分区: 二、资源调度与安全（ECC-12 资源全域调度模块专项展开）
核心职责: 作为自动驾驶车辆与远程车主之间的唯一双向通信通道。负责在车辆遭遇无法自主
          解决的困境（如障碍物阻塞、三级降级停车、终局返航评估）时，向车主App推送
          场景快照、风险等级与决策选项；同时接收车主的远程指令（更换路线、原地等待、
          自动返航、取消返航等），并将指令安全、完整地传递给ECC内部决策模块。在通信
          中断或车主无响应时，执行预设的超时降级策略，确保车辆不会因通信等待而陷入
          永久不安全状态。

依赖模块:
    ECC-12(资源调度模块，下发通信请求与车主指令转发),
    ad-45(交通法律法规库，校验车主远程指令的合规性),
    ECC-01(情境解析模块，提供场景快照所需的感知数据),
    ECC-08(元认知模块，提供当前置信度与降级等级)
被依赖模块:
    ECC-31(障碍物清障分级求助单元，消费车主远程决策),
    ECC-09(内生动机模块，消费车主返航/取消返航指令),
    ECC-02(目标管理模块，消费车主更换路线指令)

安全约束:
  S-01: 所有车主远程指令必须经过数字签名验证，签名无效的指令一律拒绝执行，并记录安全日志
  S-02: 车主远程指令的选项范围严格限制在系统预设的合法选项内
  S-03: “自动返航”指令须同时满足：车主预设允许返航、当前降级等级为三级、返航条件评估通过
  S-04: 与车主的通信链路采用端到端加密，推送的场景快照须脱敏处理
  S-05: 车主通信超时后，系统自动执行预设降级策略，不得无限期等待车主响应
  S-06: 通信中断或车主免打扰期间，车辆须能独立完成安全停靠与求助流程
  S-07: 所有推送、回复、超时、签名失败事件全量写入 ad-51 变更日志，不可篡改
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import hashlib
import hmac


# ==================== 枚举定义 ====================

class CommState(Enum):
    """通信单元内部状态"""
    COMM_READY = "comm_ready"
    PUSHING = "pushing"
    AWAITING_RESPONSE = "awaiting_response"
    COMMAND_VALIDATING = "command_validating"
    COMM_DEGRADED = "comm_degraded"
    COMM_LOST = "comm_lost"
    COMM_SILENCED = "comm_silenced"
    SYSTEM_PAUSED = "system_paused"


class HelpRequestType(Enum):
    """求助类型"""
    OBSTACLE_CLEARANCE = "障碍物清障"
    DEGRADATION_PARKING = "降级停车"
    RETURN_HOME_ASSESS = "返航评估"
    GENERAL_DECISION = "通用决策"


class OwnerOption(Enum):
    """车主决策选项"""
    REROUTE = "A-更换路线绕行"
    WAIT_RESCUE = "B-原地等待救援"
    AUTO_RETURN = "C-自动返航"
    CANCEL_RETURN = "D-取消返航"


class DegradationLevel(Enum):
    """降级等级"""
    NORMAL = "正常"
    LEVEL_1 = "一级降级"
    LEVEL_2 = "二级降级"
    LEVEL_3 = "三级降级"


class SignalQuality(Enum):
    """信号质量"""
    EXCELLENT = "优秀"
    GOOD = "良好"
    POOR = "差"
    NONE = "无信号"


# ==================== 数据结构 ====================

@dataclass
class RemoteHelpRequest:
    """远程求助请求"""
    request_id: str = field(default_factory=lambda: f"REQ-{uuid.uuid4().hex[:8]}")
    help_type: HelpRequestType = HelpRequestType.GENERAL_DECISION
    scene_snapshot: Dict[str, Any] = field(default_factory=dict)
    decision_options: List[OwnerOption] = field(default_factory=list)
    priority: str = "高"
    timeout_s: float = 300.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class OwnerReply:
    """车主App回复指令"""
    request_id: str = ""
    selected_option: OwnerOption = OwnerOption.WAIT_RESCUE
    digital_signature: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class OwnerOnlineStatus:
    """车主App在线状态"""
    is_online: bool = True
    is_silent_mode: bool = False
    last_heartbeat: float = field(default_factory=time.time)
    signal_strength_dbm: float = -60.0
    network_type: str = "4G"


@dataclass
class CommQualityMetrics:
    """通信质量指标"""
    signal_strength_dbm: float = -60.0
    latency_ms: float = 50.0
    packet_loss_rate: float = 0.0
    jitter_ms: float = 5.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class OwnerPreferences:
    """车主预设偏好"""
    allow_auto_return: bool = True
    preferred_safe_point: Tuple[float, float] = (0.0, 0.0)
    silent_hours_start: int = 22
    silent_hours_end: int = 7
    comm_timeout_s: float = 300.0


@dataclass
class OwnerCommandRelay:
    """车主指令转发"""
    request_id: str = ""
    owner_decision: OwnerOption = OwnerOption.WAIT_RESCUE
    signature_valid: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class PushConfirmation:
    """消息推送确认"""
    request_id: str = ""
    push_status: str = "已送达"
    delivery_time: float = field(default_factory=time.time)


@dataclass
class CommTimeoutNotification:
    """通信超时通知"""
    request_id: str = ""
    timeout_duration_s: float = 0.0
    suggested_action: str = "执行预设降级策略"
    timestamp: float = field(default_factory=time.time)


@dataclass
class CommStatusReport:
    """通信状态报告"""
    online_status: str = "在线"
    signal_quality: SignalQuality = SignalQuality.GOOD
    last_comm_time: float = field(default_factory=time.time)
    unread_messages: int = 0
    timestamp: float = field(default_factory=time.time)


@dataclass
class CommAnomalyAlert:
    """通信异常告警"""
    anomaly_type: str = ""
    duration_s: float = 0.0
    impact_assessment: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class PendingRequest:
    """待处理请求"""
    help_type: HelpRequestType = HelpRequestType.GENERAL_DECISION
    source_module: str = ""
    timeout_s: float = 300.0
    start_time: float = field(default_factory=time.time)
    options: List[OwnerOption] = field(default_factory=list)


# ==================== 主类定义 ====================

class RemoteOwnerCommUnit:
    """
    远程车主通信单元
    
    职责:
    1. 向车主App推送场景快照与决策选项
    2. 接收并安全校验车主远程指令
    3. 管理通信状态与心跳监控
    4. 处理超时降级与免打扰模式
    5. 确保通信中断时车辆仍能独立安全停靠
    """

    # 通信超时阈值（秒）
    DEFAULT_RESPONSE_TIMEOUT = 300
    DEGRADED_RESPONSE_TIMEOUT = 600

    # 心跳参数
    HEARTBEAT_INTERVAL = 10.0
    HEARTBEAT_LOST_THRESHOLD = 3

    # 信号质量阈值
    SIGNAL_LOST_DBM = -110.0
    SIGNAL_DEGRADED_LATENCY_MS = 2000.0
    SIGNAL_DEGRADED_LOSS_RATE = 0.10
    SIGNAL_LOST_LOSS_RATE = 0.50

    # 推送重试
    MAX_PUSH_RETRIES = 3
    PUSH_RETRY_INTERVAL = 3.0

    # 状态上报间隔（秒）
    REPORT_INTERVAL_SEC = 10.0

    # 预置车主公钥（编译期固化）
    OWNER_PUBLIC_KEY = "owner-public-key-placeholder"

    def __init__(self):
        self.module_id = "ad-ecc-33"
        self.module_name = "远程车主通信单元"
        self.version = "V1.0"

        self.state = CommState.COMM_READY
        self._pending_requests: Dict[str, PendingRequest] = {}
        self._heartbeat_lost_count: int = 0
        self._last_heartbeat_time: float = time.time()
        self._last_report_time: float = 0.0
        self._owner_preferences = OwnerPreferences()

        self._pending_logs: List[Dict[str, Any]] = []

        # 外部依赖回调
        self._query_degradation_level = None       # Callable[[], DegradationLevel]
        self._publish_to_bus = None                # Callable[[str, Any], None]
        self._send_push_to_owner = None            # Callable[[Dict], bool]
        self._receive_owner_reply = None           # Callable[[], Optional[OwnerReply]]

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_degradation_level_query(self, callback):
        self._query_degradation_level = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    def set_push_sender(self, callback):
        self._send_push_to_owner = callback

    def set_owner_reply_receiver(self, callback):
        self._receive_owner_reply = callback

    def set_owner_preferences(self, prefs: OwnerPreferences):
        self._owner_preferences = prefs

    # ========== 通信质量更新 ==========
    def update_comm_quality(self, metrics: CommQualityMetrics):
        """接收通信质量指标并更新状态"""
        if metrics.signal_strength_dbm < self.SIGNAL_LOST_DBM or metrics.packet_loss_rate > self.SIGNAL_LOST_LOSS_RATE:
            if self.state != CommState.COMM_LOST:
                self._transition_to_lost("信号质量过低")
        elif metrics.latency_ms > self.SIGNAL_DEGRADED_LATENCY_MS or metrics.packet_loss_rate > self.SIGNAL_DEGRADED_LOSS_RATE:
            if self.state == CommState.COMM_READY:
                self.state = CommState.COMM_DEGRADED
                self._log_event("COMM_DEGRADED", {"latency_ms": metrics.latency_ms, "loss_rate": metrics.packet_loss_rate})
        else:
            if self.state in [CommState.COMM_DEGRADED, CommState.COMM_LOST]:
                self.state = CommState.COMM_READY
                self._log_event("COMM_RECOVERED", {})

    def update_owner_online_status(self, status: OwnerOnlineStatus):
        """接收车主App在线状态"""
        if status.is_online and not status.is_silent_mode:
            self._heartbeat_lost_count = 0
            self._last_heartbeat_time = time.time()
            if self.state == CommState.COMM_LOST:
                self.state = CommState.COMM_READY
        elif status.is_silent_mode:
            self.state = CommState.COMM_SILENCED
        else:
            self._heartbeat_lost_count += 1
            if self._heartbeat_lost_count >= self.HEARTBEAT_LOST_THRESHOLD:
                self._transition_to_lost("车主离线")

    def check_heartbeat_timeout(self):
        """检查心跳超时"""
        elapsed = time.time() - self._last_heartbeat_time
        if elapsed > self.HEARTBEAT_INTERVAL * self.HEARTBEAT_LOST_THRESHOLD:
            self._transition_to_lost("心跳超时")

    def _transition_to_lost(self, reason: str):
        """转换至通信中断状态"""
        if self.state != CommState.COMM_LOST:
            self.state = CommState.COMM_LOST
            for req_id in list(self._pending_requests.keys()):
                self._send_timeout_notification(req_id, "通信中断")
                del self._pending_requests[req_id]
            self._publish_anomaly_alert("通信中断", reason)

    # ========== 接收求助请求 ==========
    def receive_help_request(self, request: RemoteHelpRequest) -> Optional[PushConfirmation]:
        """接收远程求助请求并推送"""
        if self.state == CommState.COMM_LOST:
            self._send_timeout_notification(request.request_id, "通信中断")
            return None

        if self.state == CommState.COMM_SILENCED and request.priority != "紧急":
            return PushConfirmation(request_id=request.request_id, push_status="推送失败-免打扰")

        self.state = CommState.PUSHING

        push_success = False
        retries = 0
        while retries < self.MAX_PUSH_RETRIES:
            if self._send_push_to_owner:
                push_success = self._send_push_to_owner({
                    "title": "自动驾驶车辆请求决策",
                    "scene_snapshot": self._sanitize_snapshot(request.scene_snapshot),
                    "options": [opt.value for opt in request.decision_options],
                    "timeout_reminder": f"请在{request.timeout_s}秒内回复"
                })
            if push_success:
                break
            retries += 1
            time.sleep(self.PUSH_RETRY_INTERVAL)

        if push_success:
            timeout = self.DEGRADED_RESPONSE_TIMEOUT if self.state == CommState.COMM_DEGRADED else self.DEFAULT_RESPONSE_TIMEOUT
            self._pending_requests[request.request_id] = PendingRequest(
                help_type=request.help_type,
                source_module="ECC-12",
                timeout_s=timeout,
                start_time=time.time(),
                options=request.decision_options
            )
            self.state = CommState.AWAITING_RESPONSE
            confirmation = PushConfirmation(request_id=request.request_id, push_status="已送达")
        else:
            confirmation = PushConfirmation(request_id=request.request_id, push_status="推送失败-网络不可达")
            self.state = CommState.COMM_READY

        if self._publish_to_bus:
            self._publish_to_bus("push_confirmation", confirmation)

        return confirmation

    # ========== 接收车主回复 ==========
    def receive_owner_reply(self) -> Optional[OwnerCommandRelay]:
        """接收并校验车主App回复指令"""
        reply = self._receive_owner_reply() if self._receive_owner_reply else None
        if not reply:
            return None

        self.state = CommState.COMMAND_VALIDATING

        # 校验请求ID
        if reply.request_id not in self._pending_requests:
            self._log_event("INVALID_REQUEST_ID", {"request_id": reply.request_id})
            self.state = CommState.COMM_READY
            return None

        # 验证数字签名
        if not self._verify_signature(reply):
            self._log_event("SIGNATURE_INVALID", {"request_id": reply.request_id})
            self.state = CommState.COMM_READY
            return OwnerCommandRelay(request_id=reply.request_id, owner_decision=reply.selected_option, signature_valid=False)

        # 校验选项合法性
        pending = self._pending_requests[reply.request_id]
        if reply.selected_option not in pending.options:
            self._log_event("INVALID_OPTION", {"request_id": reply.request_id, "option": reply.selected_option.value})
            self.state = CommState.COMM_READY
            return None

        # 自动返航专项校验
        if reply.selected_option == OwnerOption.AUTO_RETURN:
            if not self._validate_auto_return():
                self.state = CommState.COMM_READY
                return None

        # 转发指令
        relay = OwnerCommandRelay(
            request_id=reply.request_id,
            owner_decision=reply.selected_option,
            signature_valid=True
        )

        del self._pending_requests[reply.request_id]
        if not self._pending_requests:
            self.state = CommState.COMM_READY

        if self._publish_to_bus:
            self._publish_to_bus("owner_command_relay", relay)

        self._log_event("OWNER_REPLY_PROCESSED", {
            "request_id": reply.request_id,
            "decision": reply.selected_option.value
        })

        return relay

    def _verify_signature(self, reply: OwnerReply) -> bool:
        """验证数字签名"""
        message = f"{reply.request_id}:{reply.selected_option.value}:{reply.timestamp}"
        expected_signature = hmac.new(
            self.OWNER_PUBLIC_KEY.encode(),
            message.encode(),
            hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(reply.digital_signature, expected_signature)

    def _validate_auto_return(self) -> bool:
        """验证自动返航条件"""
        if not self._owner_preferences.allow_auto_return:
            self._log_event("AUTO_RETURN_DENIED", {"reason": "预设禁止"})
            return False
        degradation = self._query_degradation_level() if self._query_degradation_level else DegradationLevel.NORMAL
        if degradation != DegradationLevel.LEVEL_3:
            self._log_event("AUTO_RETURN_DENIED", {"reason": f"当前降级等级{degradation.value}不满足"})
            return False
        return True

    # ========== 超时检查 ==========
    def check_response_timeouts(self):
        """检查所有待处理请求的超时"""
        if self.state != CommState.AWAITING_RESPONSE:
            return

        now = time.time()
        expired_ids = []
        for req_id, pending in self._pending_requests.items():
            if now - pending.start_time > pending.timeout_s:
                self._send_timeout_notification(req_id, "车主无响应")
                expired_ids.append(req_id)

        for req_id in expired_ids:
            del self._pending_requests[req_id]

        if not self._pending_requests:
            self.state = CommState.COMM_READY

    def _send_timeout_notification(self, request_id: str, reason: str):
        """发送通信超时通知"""
        notification = CommTimeoutNotification(
            request_id=request_id,
            timeout_duration_s=self.DEFAULT_RESPONSE_TIMEOUT,
            suggested_action="执行预设降级策略"
        )
        if self._publish_to_bus:
            self._publish_to_bus("comm_timeout_notification", notification)
        self._log_event("TIMEOUT", {"request_id": request_id, "reason": reason})

    # ========== 场景快照脱敏 ==========
    def _sanitize_snapshot(self, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        """脱敏处理：移除行人面部、车牌号、精确GPS坐标"""
        sanitized = snapshot.copy()
        sanitized.pop("pedestrian_faces", None)
        sanitized.pop("license_plates", None)
        if "gps_coordinates" in sanitized:
            coords = sanitized["gps_coordinates"]
            if isinstance(coords, tuple) and len(coords) == 2:
                sanitized["gps_coordinates"] = (round(coords[0], 2), round(coords[1], 2))
        return sanitized

    # ========== 告警发布 ==========
    def _publish_anomaly_alert(self, anomaly_type: str, detail: str):
        """发布通信异常告警"""
        alert = CommAnomalyAlert(
            anomaly_type=anomaly_type,
            duration_s=0.0,
            impact_assessment=detail
        )
        if self._publish_to_bus:
            self._publish_to_bus("comm_anomaly_alert", alert)

    # ========== 周期性状态上报 ==========
    def periodic_report(self):
        """周期性通信状态上报"""
        now = time.time()
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            report = CommStatusReport(
                online_status="在线" if self.state == CommState.COMM_READY else "离线",
                signal_quality=SignalQuality.GOOD if self.state == CommState.COMM_READY else SignalQuality.POOR,
                last_comm_time=now,
                unread_messages=len(self._pending_requests)
            )
            if self._publish_to_bus:
                self._publish_to_bus("comm_status_report", report)

    # ========== 查询接口 ==========
    def get_state(self) -> CommState:
        return self.state

    def get_pending_count(self) -> int:
        return len(self._pending_requests)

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
            "pending_requests": len(self._pending_requests),
            "heartbeat_lost_count": self._heartbeat_lost_count,
        }

    def emergency_shutdown(self):
        self.state = CommState.SYSTEM_PAUSED
        for req_id in list(self._pending_requests.keys()):
            self._send_timeout_notification(req_id, "系统熔断")
            del self._pending_requests[req_id]
        print(f"[{self.module_id}] 紧急熔断，所有通信暂停")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 远程车主通信单元 (ad-ecc-33) 演示")
    print("=" * 70)

    unit = RemoteOwnerCommUnit()
    unit.set_degradation_level_query(lambda: DegradationLevel.LEVEL_3)

    print_separator("STEP 1: 接收求助请求并推送")
    request = RemoteHelpRequest(
        help_type=HelpRequestType.OBSTACLE_CLEARANCE,
        scene_snapshot={"gps_coordinates": (31.2304, 121.4737), "obstacle_type": "树枝"},
        decision_options=[OwnerOption.REROUTE, OwnerOption.WAIT_RESCUE, OwnerOption.AUTO_RETURN],
        timeout_s=300.0
    )
    confirmation = unit.receive_help_request(request)
    if confirmation:
        print(f"  推送状态: {confirmation.push_status}")

    print_separator("STEP 2: 检查待处理请求")
    print(f"  待处理请求数: {unit.get_pending_count()}")
    unit.check_response_timeouts()

    print_separator("STEP 3: 通信质量下降")
    unit.update_comm_quality(CommQualityMetrics(latency_ms=2500.0, packet_loss_rate=0.15))
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 4: 紧急熔断")
    unit.emergency_shutdown()
    print(f"  状态: {unit.state.value}")
    print(f"  待处理请求数: {unit.get_pending_count()}")

    print("\n✅ 远程车主通信单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-33 远程车主通信单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit():
            u = RemoteOwnerCommUnit()
            u.set_degradation_level_query(lambda: DegradationLevel.LEVEL_3)
            return u

        # TC-33-01: 正常推送
        print("\n[TC-33-01] 正常推送成功 → AWAITING_RESPONSE")
        try:
            u = setup_unit()
            req = RemoteHelpRequest(
                help_type=HelpRequestType.OBSTACLE_CLEARANCE,
                decision_options=[OwnerOption.REROUTE, OwnerOption.AUTO_RETURN]
            )
            confirmation = u.receive_help_request(req)
            assert confirmation is not None
            assert u.state == CommState.AWAITING_RESPONSE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-33-02: 通信中断立即返回超时
        print("\n[TC-33-02] 通信中断立即返回超时通知")
        try:
            u = setup_unit()
            u.state = CommState.COMM_LOST
            req = RemoteHelpRequest(decision_options=[OwnerOption.WAIT_RESCUE])
            confirmation = u.receive_help_request(req)
            assert confirmation is None
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-33-03: 免打扰模式拒绝非紧急请求
        print("\n[TC-33-03] 免打扰模式拒绝非紧急请求")
        try:
            u = setup_unit()
            u.state = CommState.COMM_SILENCED
            req = RemoteHelpRequest(priority="普通", decision_options=[OwnerOption.WAIT_RESCUE])
            confirmation = u.receive_help_request(req)
            assert confirmation.push_status == "推送失败-免打扰"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-33-04: 超时检查
        print("\n[TC-33-04] 超时检查清空待处理请求")
        try:
            u = setup_unit()
            req = RemoteHelpRequest(decision_options=[OwnerOption.WAIT_RESCUE])
            u.receive_help_request(req)
            u._pending_requests[req.request_id].start_time = time.time() - 400
            u.check_response_timeouts()
            assert u.get_pending_count() == 0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-33-05: 紧急熔断
        print("\n[TC-33-05] 紧急熔断清空所有待处理请求")
        try:
            u = setup_unit()
            req = RemoteHelpRequest(decision_options=[OwnerOption.WAIT_RESCUE])
            u.receive_help_request(req)
            u.emergency_shutdown()
            assert u.state == CommState.SYSTEM_PAUSED
            assert u.get_pending_count() == 0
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