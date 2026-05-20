#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-16
模块名称: 意图下发接口单元
所属分区: 五、决策输出与驾驶风格
核心职责: ECC 认知大脑向 MCC 运动小脑下发标准化行驶意图指令的唯一通信接口。负责通过
          CerebellumBus 将封装好的标准化指令可靠投递至 MCC，接收并校验 MCC 回传的
          执行确认，管理发送队列的优先级排序与重试机制。本模块是 ECC 侧唯一直接操作
          CerebellumBus 的模块。

依赖模块:
    ECC-14(标准化意图格式封装单元，提供标准化行驶意图指令),
    MCC-01(小脑总控调度核心，接收指令并返回确认)
被依赖模块:
    ECC-12(接收下发状态上报与异常告警)

安全约束:
  S-01: ECC-16 是 ECC 侧唯一直接操作 CerebellumBus 的模块，其他模块不得绕过
  S-02: CRITICAL 优先级指令享有最高发送优先级，可立即抢占总线并清空待发送队列
  S-03: 发送失败重试最多3次，3次均失败后必须上报告警，不得无限重试
  S-04: 通信降级时自动压缩发送队列（仅保留最新2帧），防止过期指令堆积
  S-05: 紧急熔断时仅保留紧急指令发送通道，所有非紧急指令丢弃

修复记录 (V1.1):
  1. 增加 _send_timeout_timer 独立超时兜底计时
  2. _consume_queue 前增加队列长度二次压缩检查
  3. 增加连续丢帧计数器 _consecutive_lost_frames，>=3 主动触发 DEGRADED
  4. 增加序列号连续性校验 _expected_next_sequence
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
from collections import deque
import time
import uuid


# ==================== 枚举定义 ====================

class DispatcherState(Enum):
    """意图下发接口单元内部状态"""
    NORMAL = "normal"
    SENDING = "sending"
    RETRYING = "retrying"
    EMERGENCY_SEND = "emergency_send"
    DEGRADED = "degraded"
    PAUSED = "paused"


class MessagePriority(Enum):
    """CerebellumBus 消息优先级"""
    CRITICAL = "critical"
    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"


class SendResult(Enum):
    """发送结果"""
    SUCCESS = "success"
    FAILED_SEND = "failed_send"
    FAILED_TIMEOUT = "failed_timeout"
    FAILED_RETRY_EXHAUSTED = "failed_retry_exhausted"


# ==================== 数据结构 ====================

@dataclass
class CerebellumEnvelope:
    """标准化 CerebellumBus 消息信封（来自 ECC-14）"""
    msg_id: str = ""
    source_module: str = "ECC-14"
    target_module: str = "MCC-01"
    msg_type: str = "DRIVING_INTENT"
    priority: MessagePriority = MessagePriority.HIGH
    timestamp: float = field(default_factory=time.time)
    sequence_num: int = 0
    payload: Dict[str, Any] = field(default_factory=dict)
    checksum: str = ""


@dataclass
class McrAck:
    """MCC 执行确认回执"""
    msg_id: str = ""
    sequence_num: int = 0
    received: bool = False
    checksum_valid: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class CommStatus:
    """CerebellumBus 通信状态"""
    packet_loss_rate: float = 0.0
    avg_latency_ms: float = 0.0
    error_rate: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class SendFeedback:
    """发送状态回执"""
    msg_id: str = ""
    result: SendResult = SendResult.SUCCESS
    retry_count: int = 0
    send_timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class IntentDispatchInterface:
    """
    意图下发接口单元
    
    职责:
    1. 接收 ECC-14 封装好的标准化指令
    2. 通过 CerebellumBus 可靠投递至 MCC-01
    3. 管理发送队列的优先级排序
    4. 处理发送失败的重试与超时
    5. 通信降级时压缩队列、上报告警
    """

    # 重试与超时配置
    MAX_RETRY_COUNT = 3
    RETRY_INTERVAL_MS = 5.0
    SEND_TIMEOUT_MS = 10.0
    # 通信降级阈值
    DEGRADED_PACKET_LOSS = 0.05
    DEGRADED_LATENCY_MS = 20.0
    RECOVERY_PACKET_LOSS = 0.02
    # 队列积压阈值
    MAX_QUEUE_SIZE = 10
    # 连续丢帧降级阈值
    CONSECUTIVE_LOST_THRESHOLD = 3

    def __init__(self):
        self.module_id = "ad-ecc-16"
        self.module_name = "意图下发接口单元"
        self.version = "V1.1"

        # 内部状态
        self.state = DispatcherState.NORMAL
        self._send_queue: deque = deque()
        self._current_retry_count = 0
        self._last_ack_sequence = 0
        self._expected_next_sequence = 0
        self._comm_status = CommStatus()

        # 超时兜底计时
        self._send_start_time: float = 0.0
        self._send_timeout_triggered: bool = False

        # 连续丢帧计数
        self._consecutive_lost_frames: int = 0

        # 统计
        self._total_sent = 0
        self._total_retries = 0
        self._total_failures = 0
        self._total_emergency_sends = 0

        # 待写入日志
        self._pending_logs: List[Dict[str, Any]] = []

        # 外部依赖回调
        self._send_to_cerebellum = None
        self._wait_for_ack = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_cerebellum_sender(self, callback):
        self._send_to_cerebellum = callback

    def set_ack_waiter(self, callback):
        self._wait_for_ack = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 通信状态更新 ==========
    def update_comm_status(self, status: CommStatus):
        """接收 CerebellumBus 通信状态更新"""
        self._comm_status = status
        if status.packet_loss_rate > self.DEGRADED_PACKET_LOSS or status.avg_latency_ms > self.DEGRADED_LATENCY_MS:
            if self.state not in [DispatcherState.DEGRADED, DispatcherState.PAUSED, DispatcherState.EMERGENCY_SEND]:
                self._degrade_comm("外部通信状态降级")
        elif self.state == DispatcherState.DEGRADED and status.packet_loss_rate < self.RECOVERY_PACKET_LOSS:
            self._recover_comm()

    # ========== 接收 MCC 确认 ==========
    def receive_ack(self, ack: McrAck):
        """接收 MCC 执行确认回执"""
        if ack.received and ack.checksum_valid:
            # 序列号连续性校验
            if self._expected_next_sequence > 0 and ack.sequence_num != self._expected_next_sequence:
                self._log_event("SEQUENCE_MISMATCH", {
                    "expected": self._expected_next_sequence,
                    "received": ack.sequence_num
                })
            self._last_ack_sequence = ack.sequence_num
            self._expected_next_sequence = ack.sequence_num + 1
            self._current_retry_count = 0
            self._consecutive_lost_frames = 0
            self._send_start_time = 0.0
            self._send_timeout_triggered = False
            if self.state == DispatcherState.RETRYING:
                self.state = DispatcherState.NORMAL
            feedback = SendFeedback(msg_id=ack.msg_id, result=SendResult.SUCCESS)
            if self._publish_to_bus:
                self._publish_to_bus("send_feedback", feedback)
            self._log_event("ACK_RECEIVED", {"msg_id": ack.msg_id, "sequence": ack.sequence_num})

    # ========== 接收指令并入队 ==========
    def enqueue_intent(self, envelope: CerebellumEnvelope):
        """接收标准化行驶意图指令并入队"""
        if self.state == DispatcherState.PAUSED:
            if envelope.priority != MessagePriority.CRITICAL:
                self._log_event("DROPPED_PAUSED", {"msg_id": envelope.msg_id})
                return

        if envelope.priority == MessagePriority.CRITICAL:
            self._total_emergency_sends += 1
            self._send_queue.clear()
            self.state = DispatcherState.EMERGENCY_SEND
            self._log_event("EMERGENCY_SEND", {"msg_id": envelope.msg_id})
            self._send_immediate(envelope)
            return

        self._enqueue_by_priority(envelope)
        self._consume_queue()

    # ========== 队列管理 ==========
    def _enqueue_by_priority(self, envelope: CerebellumEnvelope):
        """按优先级插入发送队列，降级时压缩队列"""
        if self.state == DispatcherState.DEGRADED and len(self._send_queue) >= self.MAX_QUEUE_SIZE:
            self._compress_queue()

        priority_order = {
            MessagePriority.CRITICAL: 0, MessagePriority.HIGH: 1,
            MessagePriority.NORMAL: 2, MessagePriority.LOW: 3
        }
        insert_idx = 0
        for i, queued in enumerate(self._send_queue):
            if priority_order.get(envelope.priority, 2) >= priority_order.get(queued.priority, 2):
                insert_idx = i + 1
            else:
                break
        self._send_queue.insert(insert_idx, envelope)

    def _compress_queue(self):
        """压缩发送队列至最新2帧"""
        while len(self._send_queue) > 2:
            dropped = self._send_queue.popleft()
            self._log_event("QUEUE_COMPRESSED", {"dropped_msg": dropped.msg_id})
        if self._publish_to_bus:
            self._publish_to_bus("comm_alert", {"type": "queue_compressed"})

    def _consume_queue(self):
        """消费发送队列"""
        if not self._send_queue:
            return
        if self.state not in [DispatcherState.NORMAL, DispatcherState.DEGRADED, DispatcherState.RETRYING]:
            return

        # 消费前二次压缩检查
        if self.state == DispatcherState.DEGRADED and len(self._send_queue) > self.MAX_QUEUE_SIZE:
            self._compress_queue()

        envelope = self._send_queue.popleft()
        self._do_send(envelope)

    # ========== 发送逻辑 ==========
    def _send_immediate(self, envelope: CerebellumEnvelope):
        """立即发送紧急指令"""
        self._do_send(envelope, is_emergency=True)

    def _do_send(self, envelope: CerebellumEnvelope, is_emergency: bool = False):
        """执行单次发送"""
        self.state = DispatcherState.EMERGENCY_SEND if is_emergency else DispatcherState.SENDING
        self._total_sent += 1
        self._send_start_time = time.perf_counter()
        self._send_timeout_triggered = False

        send_ok = False
        if self._send_to_cerebellum:
            send_ok = self._send_to_cerebellum(envelope)

        if not send_ok:
            self._handle_send_failure(envelope, "硬件层发送失败")
            return

        ack = None
        if self._wait_for_ack:
            ack = self._wait_for_ack(envelope.sequence_num, self.SEND_TIMEOUT_MS)

        # 独立超时兜底检查
        elapsed_ms = (time.perf_counter() - self._send_start_time) * 1000
        if elapsed_ms > self.SEND_TIMEOUT_MS and not (ack and ack.received):
            self._send_timeout_triggered = True

        if ack and ack.received and ack.checksum_valid and not self._send_timeout_triggered:
            self._last_ack_sequence = envelope.sequence_num
            self._expected_next_sequence = envelope.sequence_num + 1
            self._current_retry_count = 0
            self._consecutive_lost_frames = 0
            self._send_start_time = 0.0
            feedback = SendFeedback(msg_id=envelope.msg_id, result=SendResult.SUCCESS)
            if self._publish_to_bus:
                self._publish_to_bus("send_feedback", feedback)
            self.state = DispatcherState.NORMAL
            self._log_event("SEND_SUCCESS", {"msg_id": envelope.msg_id, "sequence": envelope.sequence_num})
        else:
            self._consecutive_lost_frames += 1
            if self._consecutive_lost_frames >= self.CONSECUTIVE_LOST_THRESHOLD:
                self._degrade_comm(f"连续{self.CONSECUTIVE_LOST_THRESHOLD}帧丢失")
            self._handle_send_failure(envelope, "MCC确认超时或校验失败")

    def _handle_send_failure(self, envelope: CerebellumEnvelope, reason: str):
        """处理发送失败，执行重试逻辑"""
        self._current_retry_count += 1
        self._total_retries += 1

        if self._current_retry_count < self.MAX_RETRY_COUNT:
            self._send_queue.appendleft(envelope)
            self.state = DispatcherState.RETRYING
            self._log_event("RETRYING", {
                "msg_id": envelope.msg_id,
                "retry": self._current_retry_count,
                "reason": reason
            })
        else:
            self._total_failures += 1
            feedback = SendFeedback(
                msg_id=envelope.msg_id,
                result=SendResult.FAILED_RETRY_EXHAUSTED,
                retry_count=self._current_retry_count
            )
            if self._publish_to_bus:
                self._publish_to_bus("send_feedback", feedback)
                self._publish_to_bus("comm_alert", {
                    "type": "send_failed",
                    "msg_id": envelope.msg_id,
                    "retries": self._current_retry_count,
                    "reason": reason
                })
            self._current_retry_count = 0
            self._send_start_time = 0.0
            self.state = DispatcherState.NORMAL
            self._log_event("RETRY_EXHAUSTED", {"msg_id": envelope.msg_id, "retries": self.MAX_RETRY_COUNT})

    # ========== 通信状态变更 ==========
    def _degrade_comm(self, reason: str):
        """主动降级通信状态"""
        if self.state not in [DispatcherState.DEGRADED, DispatcherState.PAUSED, DispatcherState.EMERGENCY_SEND]:
            self.state = DispatcherState.DEGRADED
            self._log_event("COMM_DEGRADED", {"reason": reason})
            if self._publish_to_bus:
                self._publish_to_bus("comm_alert", {"type": "degraded", "reason": reason})

    def _recover_comm(self):
        """恢复通信状态"""
        self.state = DispatcherState.NORMAL
        self._consecutive_lost_frames = 0
        self._log_event("COMM_RECOVERED", {})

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
            "queue_size": len(self._send_queue),
            "total_sent": self._total_sent,
            "total_retries": self._total_retries,
            "total_failures": self._total_failures,
            "total_emergency_sends": self._total_emergency_sends,
            "last_ack_sequence": self._last_ack_sequence,
            "consecutive_lost_frames": self._consecutive_lost_frames,
        }

    def emergency_shutdown(self):
        """紧急熔断：清空非紧急指令，保留紧急通道"""
        self.state = DispatcherState.PAUSED
        non_critical = [e for e in self._send_queue if e.priority != MessagePriority.CRITICAL]
        for e in non_critical:
            self._send_queue.remove(e)
        self._log_event("EMERGENCY_SHUTDOWN", {"dropped_non_critical": len(non_critical)})
        print(f"[{self.module_id}] 紧急熔断，清空非紧急指令")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 意图下发接口单元 (ad-ecc-16) 演示")
    print("=" * 70)

    dispatcher = IntentDispatchInterface()
    dispatcher.set_cerebellum_sender(lambda e: True)
    dispatcher.set_ack_waiter(lambda seq, timeout: McrAck(sequence_num=seq, received=True, checksum_valid=True))

    print_separator("STEP 1: 正常发送 HIGH 优先级")
    envelope = CerebellumEnvelope(msg_id="MSG-001", priority=MessagePriority.HIGH, sequence_num=1,
                                  payload={"intent_type": "巡航", "target_speed_kmh": 100.0})
    dispatcher.enqueue_intent(envelope)
    print(f"  队列: {len(dispatcher._send_queue)} 条, 统计: {dispatcher.get_statistics()}")

    print_separator("STEP 2: CRITICAL 抢占")
    dispatcher.enqueue_intent(CerebellumEnvelope(msg_id="MSG-NORM", priority=MessagePriority.NORMAL, sequence_num=2))
    dispatcher.enqueue_intent(CerebellumEnvelope(msg_id="MSG-EMG", priority=MessagePriority.CRITICAL, sequence_num=99,
                                                  payload={"intent_type": "制动", "is_emergency": True}))
    print(f"  紧急发送后队列: {len(dispatcher._send_queue)} 条, 紧急发送次数: {dispatcher._total_emergency_sends}")

    print_separator("STEP 3: 连续丢帧触发降级")
    dispatcher.set_ack_waiter(lambda seq, timeout: None)
    for i in range(5):
        dispatcher.enqueue_intent(CerebellumEnvelope(msg_id=f"LOST-{i}", priority=MessagePriority.NORMAL, sequence_num=i+10))
    print(f"  状态: {dispatcher.state.value}, 连续丢帧: {dispatcher._consecutive_lost_frames}")

    print_separator("STEP 4: 紧急熔断")
    dispatcher.emergency_shutdown()
    print(f"  状态: {dispatcher.state.value}, 队列: {len(dispatcher._send_queue)}")

    print(f"\n  统计: {dispatcher.get_statistics()}")
    print("\n✅ 意图下发接口单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-16 意图下发接口单元 单元测试 (V1.1)")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_dispatcher(send_ok=True, ack_ok=True):
            d = IntentDispatchInterface()
            d.set_cerebellum_sender(lambda e: send_ok)
            d.set_ack_waiter(lambda seq, timeout: McrAck(sequence_num=seq, received=ack_ok, checksum_valid=ack_ok) if ack_ok else None)
            return d

        # TC-16-01: 正常发送
        print("\n[TC-16-01] 正常发送 HIGH 优先级")
        try:
            d = setup_dispatcher(True, True)
            d.enqueue_intent(CerebellumEnvelope(msg_id="T01", priority=MessagePriority.HIGH, sequence_num=1))
            assert d._total_sent == 1 and d._total_failures == 0
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-16-02: CRITICAL 抢占
        print("\n[TC-16-02] CRITICAL 抢占清空队列")
        try:
            d = setup_dispatcher(True, True)
            d._send_queue.append(CerebellumEnvelope(msg_id="N", priority=MessagePriority.NORMAL, sequence_num=1))
            d.enqueue_intent(CerebellumEnvelope(msg_id="C", priority=MessagePriority.CRITICAL, sequence_num=99))
            assert len(d._send_queue) == 0 and d._total_emergency_sends == 1
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-16-03: 确认超时触发重试
        print("\n[TC-16-03] 确认超时触发重试")
        try:
            d = setup_dispatcher(True, False)
            d.enqueue_intent(CerebellumEnvelope(msg_id="T03", priority=MessagePriority.HIGH, sequence_num=3))
            assert d._total_retries >= 1
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-16-04: 重试耗尽
        print("\n[TC-16-04] 重试3次耗尽上报告警")
        try:
            d = setup_dispatcher(True, False)
            d.enqueue_intent(CerebellumEnvelope(msg_id="T04", priority=MessagePriority.HIGH, sequence_num=4))
            for _ in range(3):
                if d._send_queue:
                    d._do_send(d._send_queue.popleft())
            assert d._total_failures >= 1
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-16-05: 降级压缩队列
        print("\n[TC-16-05] 通信降级压缩队列")
        try:
            d = setup_dispatcher(True, True)
            d.update_comm_status(CommStatus(packet_loss_rate=0.08))
            for i in range(15):
                d._send_queue.append(CerebellumEnvelope(msg_id=f"Q{i:03d}", priority=MessagePriority.NORMAL, sequence_num=i))
            d.enqueue_intent(CerebellumEnvelope(msg_id="NEW", priority=MessagePriority.NORMAL, sequence_num=99))
            assert len(d._send_queue) <= 2
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-16-06: 紧急熔断清空非紧急
        print("\n[TC-16-06] 紧急熔断清空非紧急指令")
        try:
            d = setup_dispatcher(True, True)
            d._send_queue.append(CerebellumEnvelope(msg_id="N", priority=MessagePriority.NORMAL, sequence_num=1))
            d._send_queue.append(CerebellumEnvelope(msg_id="C", priority=MessagePriority.CRITICAL, sequence_num=99))
            d.emergency_shutdown()
            assert d.state == DispatcherState.PAUSED
            assert all(e.priority == MessagePriority.CRITICAL for e in d._send_queue)
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        # TC-16-07: 连续3帧丢帧触发主动降级
        print("\n[TC-16-07] 连续3帧丢帧触发主动降级")
        try:
            d = setup_dispatcher(True, False)
            for i in range(3):
                d.enqueue_intent(CerebellumEnvelope(msg_id=f"L{i}", priority=MessagePriority.HIGH, sequence_num=i+10))
                if d._send_queue:
                    d._do_send(d._send_queue.popleft())
            assert d.state == DispatcherState.DEGRADED
            assert d._consecutive_lost_frames >= 3
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()