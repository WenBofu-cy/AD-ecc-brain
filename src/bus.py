#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AD-ecc-brain 内部总线 MemoryBus

为 ECC 认知大脑 47 个模块提供松耦合的标准化通信层。
同时兼容 AD-mlnf-mem 记忆中枢的消息格式，实现跨系统通信。

特性:
- 点对点消息投递（模块间精确通信）
- 广播消息（一对多）
- 消息优先级队列（紧急/高/普通/低 四级）
- 消息日志记录与统计
- 模块注册与回调机制
- 请求-响应关联追踪

与 AD-mlnf-mem 的 MemoryBus 风格完全统一。
"""

from typing import Dict, List, Any, Callable, Optional, Tuple
from dataclasses import dataclass, field
from collections import defaultdict, deque
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class MessagePriority(Enum):
    """消息优先级"""
    CRITICAL = 3   # 紧急：安全急停、碰撞、熔断
    HIGH = 2        # 高：模式切换、经验查询、晋升写入
    NORMAL = 1      # 普通：周期性上报、统计、日志
    LOW = 0         # 低：调试信息


class MessageType(Enum):
    """AD-ecc-brain 消息类型枚举（兼容 AD-mlnf-mem）"""
    # === ECC 内部消息 ===
    # 感知与认知
    SCENE_COGNITION = "scene_cognition"
    GLOBAL_ROUTE = "global_route"
    CAUSAL_REASONING = "causal_reasoning"
    MENTAL_SIMULATION = "mental_simulation"
    ETHICS_ARBITRATION = "ethics_arbitration"
    ANALOGY_MIGRATION = "analogy_migration"
    METACOGNITION = "metacognition"
    ENDOGENOUS_MOTIVE = "endogenous_motive"
    SOCIAL_MIND = "social_mind"
    
    # 决策输出
    DECISION_OUTPUT = "decision_output"
    DRIVING_INTENT = "driving_intent"
    STYLE_ADAPT = "style_adapt"
    
    # 车辆状态
    VEHICLE_STATUS = "vehicle_status"
    ENERGY_RANGE = "energy_range"
    FAULT_GRADE = "fault_grade"
    
    # 系统运维
    DECISION_SUMMARY = "decision_summary"
    COLD_START_CHECK = "cold_start_check"
    OTA_UPGRADE = "ota_upgrade"
    DRIVING_LOG = "driving_log"
    
    # 乡村道路专项
    UNPAVED_SCENE = "unpaved_scene"
    TRAVERSABILITY = "traversability"
    NARROW_MEETING = "narrow_meeting"
    POTHOLE_AVOIDANCE = "pothole_avoidance"
    VIRTUAL_LANE = "virtual_lane"
    
    # 场景分类
    SCENE_CLASSIFY = "scene_classify"
    
    # 路权与调度
    RIGHT_OF_WAY = "right_of_way"
    OBSTACLE_CLEARANCE = "obstacle_clearance"
    AUX_DEVICE_CTRL = "aux_device_ctrl"
    REMOTE_OWNER_COMM = "remote_owner_comm"
    V2X_COMM = "v2x_comm"
    
    # 感知专项
    EMERGENCY_VEHICLE_DETECT = "emergency_vehicle_detect"
    WORKZONE_ACCIDENT = "workzone_accident"
    
    # 决策专项
    ROUNDABOUT_DECISION = "roundabout_decision"
    RAMP_MERGE_EXIT = "ramp_merge_exit"
    UNPROTECTED_LEFT_TURN = "unprotected_left_turn"
    PLATOON_DRIVING = "platoon_driving"
    
    # 安全专项
    PRE_TRIGGER_BRAKE = "pre_trigger_brake"
    POST_CRASH_RESPONSE = "post_crash_response"
    DATA_RECORDING = "data_recording"
    
    # 传感器运维
    SENSOR_CLEANING = "sensor_cleaning"
    COLD_START_SELF_CHECK = "cold_start_self_check"
    OTA_UPGRADE_CTRL = "ota_upgrade_ctrl"
    
    # 人机交互
    PASSENGER_COMFORT = "passenger_comfort"
    REMOTE_MONITORING = "remote_monitoring"
    
    # === 跨系统消息（与 AD-mlnf-mem 对齐） ===
    MEMORY_QUERY = "memory_query"
    MEMORY_WRITE = "memory_write"
    MEMORY_ACK = "memory_ack"
    WM_QUERY = "wm_query"
    LAW_QUERY = "law_query"
    EMOTION_QUERY = "emotion_query"
    
    # === 安全 ===
    SAFETY_EVENT = "safety_event"
    EMERGENCY_SHUTDOWN = "emergency_shutdown"
    
    # === 通用 ===
    STATUS_REPORT = "status_report"
    ACK = "ack"
    ERROR = "error"


# ==================== 数据结构 ====================

@dataclass
class BusMessage:
    """总线消息"""
    msg_id: str
    source_module: str
    target_module: str
    msg_type: MessageType
    payload: Dict[str, Any] = field(default_factory=dict)
    priority: MessagePriority = MessagePriority.NORMAL
    timestamp: float = field(default_factory=time.time)
    correlation_id: Optional[str] = None


@dataclass
class BusStats:
    """总线统计"""
    total_sent: int = 0
    total_delivered: int = 0
    total_errors: int = 0
    by_priority: Dict[MessagePriority, int] = field(default_factory=lambda: defaultdict(int))
    by_type: Dict[MessageType, int] = field(default_factory=lambda: defaultdict(int))
    pending_messages: int = 0
    registered_modules: int = 0
    uptime_seconds: float = 0.0


# ==================== 主类定义 ====================

class MemoryBus:
    """
    MemoryBus 内部总线
    
    为 AD-ecc-brain 47 个模块提供松耦合的通信层。
    支持点对点消息投递、广播、优先级队列和消息日志。
    
    使用示例:
        bus = MemoryBus()
        bus.register_module("ad-ecc-01", my_callback)
        bus.send("ad-ecc-01", "ad-ecc-03", MessageType.SCENE_COGNITION,
                 payload={"scene": "highway"}, priority=MessagePriority.HIGH)
    """
    
    MAX_LOG_SIZE = 2000
    MAX_PENDING_PER_MODULE = 500
    
    def __init__(self):
        self._inboxes: Dict[str, Dict[MessagePriority, deque]] = defaultdict(
            lambda: {p: deque() for p in MessagePriority}
        )
        self._subscribers: Dict[str, Callable] = {}
        self._message_log: List[BusMessage] = []
        self._stats = BusStats()
        self._start_time = time.time()
        self._pending_requests: Dict[str, BusMessage] = {}
        
        print("[MemoryBus] AD-ecc-brain 内部总线初始化完成")
    
    # ========== 模块管理 ==========
    
    def register_module(self, module_id: str, callback: Optional[Callable] = None) -> None:
        self._subscribers[module_id] = callback
        self._stats.registered_modules = len(self._subscribers)
        print(f"[MemoryBus] 注册模块: {module_id} (总计 {self._stats.registered_modules} 个)")
    
    def unregister_module(self, module_id: str) -> None:
        if module_id in self._subscribers:
            del self._subscribers[module_id]
            if module_id in self._inboxes:
                del self._inboxes[module_id]
            self._stats.registered_modules = len(self._subscribers)
            print(f"[MemoryBus] 注销模块: {module_id}")
    
    # ========== 消息发送 ==========
    
    def send(self, source: str, target: str, msg_type: MessageType,
             payload: Dict[str, Any] = None,
             priority: MessagePriority = MessagePriority.NORMAL,
             correlation_id: Optional[str] = None) -> str:
        msg = BusMessage(
            msg_id=self._generate_msg_id(),
            source_module=source,
            target_module=target,
            msg_type=msg_type,
            payload=payload or {},
            priority=priority,
            correlation_id=correlation_id
        )
        self._inboxes[target][priority].append(msg)
        self._stats.total_sent += 1
        self._stats.by_priority[priority] += 1
        self._stats.by_type[msg_type] += 1
        if len(self._message_log) >= self.MAX_LOG_SIZE:
            self._message_log = self._message_log[-self.MAX_LOG_SIZE // 2:]
        self._message_log.append(msg)
        return msg.msg_id
    
    def broadcast(self, source: str, msg_type: MessageType,
                  payload: Dict[str, Any] = None,
                  priority: MessagePriority = MessagePriority.NORMAL,
                  exclude_self: bool = True) -> List[str]:
        msg_ids = []
        for target in list(self._subscribers.keys()):
            if exclude_self and target == source:
                continue
            msg_ids.append(self.send(source, target, msg_type, payload, priority))
        return msg_ids
    
    def request(self, source: str, target: str, msg_type: MessageType,
                payload: Dict[str, Any] = None,
                priority: MessagePriority = MessagePriority.NORMAL) -> Tuple[str, str]:
        correlation_id = self._generate_msg_id()
        msg_id = self.send(source, target, msg_type, payload, priority, correlation_id)
        self._pending_requests[correlation_id] = None
        return msg_id, correlation_id
    
    def respond(self, original_msg: BusMessage, response_type: MessageType,
                payload: Dict[str, Any] = None,
                priority: MessagePriority = MessagePriority.NORMAL) -> str:
        return self.send(
            source=original_msg.target_module,
            target=original_msg.source_module,
            msg_type=response_type,
            payload=payload,
            priority=priority,
            correlation_id=original_msg.correlation_id
        )
    
    # ========== 消息接收 ==========
    
    def poll(self, module_id: str, max_messages: int = 10,
             priority_filter: Optional[MessagePriority] = None) -> List[BusMessage]:
        if module_id not in self._inboxes:
            return []
        messages = []
        inbox = self._inboxes[module_id]
        priorities = [MessagePriority.CRITICAL, MessagePriority.HIGH,
                      MessagePriority.NORMAL, MessagePriority.LOW]
        if priority_filter:
            priorities = [priority_filter]
        for priority in priorities:
            queue = inbox[priority]
            while queue and len(messages) < max_messages:
                messages.append(queue.popleft())
                self._stats.total_delivered += 1
        return messages
    
    def poll_all(self, module_id: str) -> List[BusMessage]:
        return self.poll(module_id, max_messages=self.MAX_PENDING_PER_MODULE)
    
    # ========== 统计与日志 ==========
    
    def get_stats(self) -> BusStats:
        self._stats.pending_messages = sum(
            sum(len(q) for q in inbox.values())
            for inbox in self._inboxes.values()
        )
        self._stats.uptime_seconds = time.time() - self._start_time
        return self._stats
    
    def get_message_log(self, limit: int = 100,
                        msg_type: Optional[MessageType] = None,
                        source: Optional[str] = None,
                        target: Optional[str] = None) -> List[BusMessage]:
        result = self._message_log
        if msg_type: result = [m for m in result if m.msg_type == msg_type]
        if source: result = [m for m in result if m.source_module == source]
        if target: result = [m for m in result if m.target_module == target]
        return result[-limit:]
    
    def reset_stats(self) -> None:
        self._stats = BusStats(registered_modules=len(self._subscribers))
        self._message_log = []
    
    def _generate_msg_id(self) -> str:
        return f"msg-{uuid.uuid4().hex[:12]}"


# ==================== 单元测试 ====================

if __name__ == "__main__":
    print("=" * 60)
    print("MemoryBus 内部总线 单元测试")
    print("=" * 60)
    
    passed, failed = 0, 0
    
    # TC-BUS-01: 点对点消息投递
    print("\n[TC-BUS-01] 发送点对点消息")
    try:
        bus = MemoryBus()
        bus.register_module("ad-ecc-01")
        bus.register_module("ad-ecc-03")
        msg_id = bus.send("ad-ecc-01", "ad-ecc-03", MessageType.SCENE_COGNITION,
                          payload={"scene": "highway"})
        messages = bus.poll("ad-ecc-03")
        assert len(messages) == 1
        assert messages[0].payload["scene"] == "highway"
        print("   ✅ PASS")
        passed += 1
    except Exception as e:
        print(f"   ❌ FAIL: {e}")
        failed += 1
    
    # TC-BUS-02: 广播
    print("\n[TC-BUS-02] 广播消息")
    try:
        bus = MemoryBus()
        bus.register_module("ad-ecc-01")
        bus.register_module("ad-ecc-03")
        bus.register_module("ad-ecc-05")
        msg_ids = bus.broadcast("ad-ecc-01", MessageType.SAFETY_EVENT,
                                payload={"alert": "test"})
        assert len(msg_ids) == 2
        print("   ✅ PASS")
        passed += 1
    except Exception as e:
        print(f"   ❌ FAIL: {e}")
        failed += 1
    
    # TC-BUS-03: 优先级队列
    print("\n[TC-BUS-03] 消息优先级排序")
    try:
        bus = MemoryBus()
        bus.register_module("ad-ecc-01")
        bus.register_module("ad-ecc-02")
        bus.send("ad-ecc-01", "ad-ecc-02", MessageType.STATUS_REPORT, priority=MessagePriority.LOW)
        bus.send("ad-ecc-01", "ad-ecc-02", MessageType.SAFETY_EVENT, priority=MessagePriority.CRITICAL)
        bus.send("ad-ecc-01", "ad-ecc-02", MessageType.SCENE_COGNITION, priority=MessagePriority.HIGH)
        messages = bus.poll_all("ad-ecc-02")
        assert messages[0].priority == MessagePriority.CRITICAL
        assert messages[1].priority == MessagePriority.HIGH
        assert messages[2].priority == MessagePriority.LOW
        print("   ✅ PASS")
        passed += 1
    except Exception as e:
        print(f"   ❌ FAIL: {e}")
        failed += 1
    
    # TC-BUS-04: 请求-响应
    print("\n[TC-BUS-04] 请求-响应关联ID")
    try:
        bus = MemoryBus()
        bus.register_module("ad-ecc-01")
        bus.register_module("ad-ecc-06")
        msg_id, corr_id = bus.request("ad-ecc-01", "ad-ecc-06", MessageType.MEMORY_QUERY,
                                       payload={"scene": "urban"})
        requests = bus.poll("ad-ecc-06")
        assert len(requests) == 1
        assert requests[0].correlation_id == corr_id
        resp_id = bus.respond(requests[0], MessageType.MEMORY_ACK,
                              payload={"result": "found"})
        responses = bus.poll("ad-ecc-01")
        assert len(responses) == 1
        assert responses[0].correlation_id == corr_id
        print("   ✅ PASS")
        passed += 1
    except Exception as e:
        print(f"   ❌ FAIL: {e}")
        failed += 1
    
    # TC-BUS-05: 统计
    print("\n[TC-BUS-05] 总线统计")
    try:
        bus = MemoryBus()
        bus.register_module("ad-ecc-01")
        bus.register_module("ad-ecc-02")
        bus.send("ad-ecc-01", "ad-ecc-02", MessageType.SAFETY_EVENT, priority=MessagePriority.CRITICAL)
        stats = bus.get_stats()
        assert stats.total_sent == 1
        assert stats.registered_modules == 2
        print("   ✅ PASS")
        passed += 1
    except Exception as e:
        print(f"   ❌ FAIL: {e}")
        failed += 1
    
    print("\n" + "=" * 60)
    print(f"测试结果: {passed} PASS, {failed} FAIL")
    print("=" * 60)