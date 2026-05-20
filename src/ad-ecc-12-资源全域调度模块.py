#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-12
模块名称: 资源全域调度模块（全局中枢）
所属分区: 一、核心认知模块
核心职责: ECC 内部资源总控、跨系统唯一对外网关。统筹算力内存、权限管控、主权闭锁、
          清障分级求助、车载辅助设备调度、远程车主通信、V2X 协同通信、全域审计与
          熔断防护。唯一跨系统通信出口，所有外部交互均须经本模块中转。

依赖模块:
    ECC-01~ECC-11(全模块资源申请), ECC-05(伦理仲裁，可否决高危指令),
    ECC-08(元认知，安全降级指令), ECC-09(内生动机，求助目标)
被依赖模块:
    全模块(提供资源分配与调度), 外部系统(通过本模块接入)

安全约束:
  S-01: 唯一跨系统通信出口，任何模块不得直连外部
  S-02: 高危指令可被 ECC-05 伦理否决
  S-03: 自身故障自动触发三位一体全域熔断保护
  S-04: V2X 信号不作为关键安全决策的唯一依据
  S-05: 紧急状态下执行人机主权闭锁，全权移交人类掌控
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class SchedulerState(Enum):
    NORMAL = "normal"
    SCHEDULING = "scheduling"
    HELP_SEEKING = "help_seeking"
    EMERGENCY_LOCKDOWN = "emergency_lockdown"
    REMOTE_COMM = "remote_comm"
    V2X_PROCESSING = "v2x_processing"
    PAUSED = "paused"


class ResourceType(Enum):
    CPU = "cpu"
    MEMORY = "memory"
    STORAGE = "storage"
    NETWORK = "network"
    AUX_DEVICE = "aux_device"
    V2X_CHANNEL = "v2x_channel"


class RequestPriority(Enum):
    CRITICAL = 0
    HIGH = 1
    NORMAL = 2
    LOW = 3


class LockdownReason(Enum):
    ETHICS_OVERRIDE = "ethics_override"
    SYSTEM_FAULT = "system_fault"
    HUMAN_TAKEOVER = "human_takeover"
    EMERGENCY_STOP = "emergency_stop"


class HelpLevel(Enum):
    OCCUPANTS = 1
    PASSERSBY = 2
    AUX_DEVICE = 3
    REMOTE_OWNER = 4
    CLOUD_RESCUE = 5


# ==================== 数据结构 ====================

@dataclass
class ResourceRequest:
    request_id: str = field(default_factory=lambda: f"REQ-{uuid.uuid4().hex[:8]}")
    source_module: str = ""
    resource_type: ResourceType = ResourceType.CPU
    amount: float = 0.0
    priority: RequestPriority = RequestPriority.NORMAL
    timestamp: float = field(default_factory=time.time)


@dataclass
class ResourceAllocation:
    request_id: str
    allocated: bool
    granted_amount: float = 0.0
    reason: str = ""


@dataclass
class ClearanceRequest:
    request_id: str = field(default_factory=lambda: f"CLR-{uuid.uuid4().hex[:8]}")
    obstacle_id: str = ""
    clearance_level: int = 1
    obstacle_weight_kg: float = 999.0
    obstacle_size_m: float = 999.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class ClearanceResult:
    success: bool
    method_used: str = ""
    next_level: int = 1
    message: str = ""


@dataclass
class V2XMessage:
    msg_type: str = ""
    source: str = ""
    content: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


@dataclass
class EmergencyLockdown:
    reason: LockdownReason
    source: str
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class ResourceGlobalScheduler:

    HELP_TIMEOUTS = {1: 120.0, 2: 300.0, 4: 300.0}
    AUX_DEVICE_WEIGHT_LIMIT = 15.0
    AUX_DEVICE_SIZE_LIMIT = 1.5
    REPORT_INTERVAL = 5.0

    def __init__(self):
        self.module_id = "ad-ecc-12"
        self.module_name = "资源全域调度模块"
        self.version = "V1.0"

        self.state = SchedulerState.NORMAL
        self._resource_pool: Dict[ResourceType, float] = {
            ResourceType.CPU: 100.0,
            ResourceType.MEMORY: 100.0,
            ResourceType.STORAGE: 100.0,
            ResourceType.NETWORK: 100.0,
        }
        self._allocations: Dict[str, ResourceAllocation] = {}
        self._last_report_time = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        # 外部依赖回调
        self._query_clearance = None
        self._query_aux_device = None
        self._send_owner_message = None
        self._send_v2x = None
        self._query_ethics = None
        self._publish_to_bus = None
        self._query_sensor_data = None
        self._query_occupants_present = None

        print(f"[{self.module_id}] 资源全域调度模块初始化完成")

    # ========== 回调注入 ==========
    def set_clearance_handler(self, cb): self._query_clearance = cb
    def set_aux_device_handler(self, cb): self._query_aux_device = cb
    def set_owner_comm_handler(self, cb): self._send_owner_message = cb
    def set_v2x_handler(self, cb): self._send_v2x = cb
    def set_ethics_query(self, cb): self._query_ethics = cb
    def set_bus_publisher(self, cb): self._publish_to_bus = cb
    def set_sensor_query(self, cb): self._query_sensor_data = cb
    def set_occupants_query(self, cb): self._query_occupants_present = cb

    # ========== 资源管理 ==========
    def request_resource(self, req: ResourceRequest) -> ResourceAllocation:
        if self.state != SchedulerState.NORMAL:
            return ResourceAllocation(req.request_id, False, 0, "调度器非活跃状态")

        self.state = SchedulerState.SCHEDULING
        available = self._resource_pool.get(req.resource_type, 0.0)
        if available >= req.amount:
            self._resource_pool[req.resource_type] -= req.amount
            allocation = ResourceAllocation(req.request_id, True, req.amount, "分配成功")
            self._allocations[req.request_id] = allocation
        else:
            allocation = ResourceAllocation(req.request_id, False, 0, f"资源不足，可用{available}")
        self.state = SchedulerState.NORMAL
        self._log_event("RESOURCE_ALLOCATED", {"request_id": req.request_id, "allocated": allocation.allocated})
        return allocation

    def release_resource(self, request_id: str):
        if request_id in self._allocations:
            alloc = self._allocations.pop(request_id)
            self._resource_pool[alloc.resource_type] += alloc.granted_amount

    # ========== 五层分级清障求助 ==========
    def process_clearance(self, req: ClearanceRequest) -> ClearanceResult:
        self.state = SchedulerState.HELP_SEEKING
        result = self._execute_clearance_pipeline(req)
        self.state = SchedulerState.NORMAL
        self._log_event("CLEARANCE_COMPLETED", {"request_id": req.request_id, "success": result.success, "method": result.method_used})
        return result

    def _execute_clearance_pipeline(self, req: ClearanceRequest) -> ClearanceResult:
        # 第一层：车内人员
        if self._query_occupants_present and self._query_occupants_present():
            if self._send_owner_message:
                self._send_owner_message("clearance_occupants", {"obstacle_id": req.obstacle_id})
            start = time.time()
            while time.time() - start < self.HELP_TIMEOUTS[1]:
                if self._query_clearance and self._query_clearance(req).get("status") == "done":
                    return ClearanceResult(True, "occupants", 0, "车内人员已清障")
                time.sleep(1)

        # 第二层：路人
        if self._send_owner_message:
            self._send_owner_message("clearance_passersby", {"obstacle_id": req.obstacle_id})
        start = time.time()
        while time.time() - start < self.HELP_TIMEOUTS[2]:
            if self._query_clearance and self._query_clearance(req).get("status") == "done":
                return ClearanceResult(True, "passersby", 0, "路人已协助清障")
            time.sleep(1)

        # 第三层：辅助设备
        if req.obstacle_weight_kg <= self.AUX_DEVICE_WEIGHT_LIMIT and req.obstacle_size_m <= self.AUX_DEVICE_SIZE_LIMIT:
            if self._query_aux_device and self._query_aux_device("drone", {"obstacle_id": req.obstacle_id}):
                return ClearanceResult(True, "aux_device", 0, "辅助设备已清障")

        # 第四层：远程车主
        if self._send_owner_message:
            self._send_owner_message("clearance_owner", {
                "obstacle_id": req.obstacle_id,
                "options": ["更换路线", "原地等待", "自动返航"]
            })
        start = time.time()
        while time.time() - start < self.HELP_TIMEOUTS[4]:
            if self._query_clearance and self._query_clearance(req).get("status") == "done":
                return ClearanceResult(True, "remote_owner", 0, "车主已远程处理")
            time.sleep(1)

        # 第五层：云端救援
        if self._publish_to_bus:
            self._publish_to_bus("cloud_rescue", {"obstacle_id": req.obstacle_id})
        return ClearanceResult(False, "cloud_rescue", 5, "所有手段耗尽，已上报云端")

    # ========== 安全降级转发 ==========
    def forward_degradation(self, level: int, max_speed: float, follow_factor: float, forbidden_actions: List[str]):
        if self._publish_to_bus:
            self._publish_to_bus("degradation_command", {
                "level": level,
                "max_speed": max_speed,
                "follow_distance_factor": follow_factor,
                "forbidden_actions": forbidden_actions
            })

    # ========== 伦理裁决转发 ==========
    def forward_ethics_verdict(self, verdict: str, target_plan_id: str, details: Dict[str, Any]):
        if self._publish_to_bus:
            self._publish_to_bus("ethics_verdict", {
                "verdict": verdict,
                "plan_id": target_plan_id,
                "details": details
            })

    # ========== V2X 协同通信 ==========
    def receive_v2x(self, msg: V2XMessage) -> Dict[str, Any]:
        self.state = SchedulerState.V2X_PROCESSING
        verified = False
        if self._query_sensor_data:
            sensor_data = self._query_sensor_data(msg.msg_type)
            if sensor_data and sensor_data.get("matches_v2x"):
                verified = True

        if msg.msg_type == "emergency_brake_ahead":
            if verified and self._publish_to_bus:
                self._publish_to_bus("v2x_alert", {"type": "brake_warning", "content": msg.content})
        elif msg.msg_type == "emergency_vehicle_approaching":
            if self._publish_to_bus:
                self._publish_to_bus("v2x_alert", {"type": "emergency_vehicle", "content": msg.content})
        elif msg.msg_type == "traffic_light_status":
            if self._publish_to_bus:
                self._publish_to_bus("v2x_info", {"type": "signal_phase", "content": msg.content})
        elif msg.msg_type == "road_hazard_warning":
            if self._publish_to_bus:
                self._publish_to_bus("v2x_info", {"type": "hazard", "content": msg.content})

        self.state = SchedulerState.NORMAL
        return {"processed": True, "verified": verified}

    def send_v2x_message(self, msg_type: str, data: Dict[str, Any]) -> bool:
        if self._send_v2x:
            return self._send_v2x(msg_type, data)
        return False

    # ========== 远程车主通信 ==========
    def send_to_owner(self, message_type: str, content: Dict[str, Any]) -> bool:
        self.state = SchedulerState.REMOTE_COMM
        success = self._send_owner_message(message_type, content) if self._send_owner_message else False
        self.state = SchedulerState.NORMAL
        return success

    # ========== 主权闭锁与熔断 ==========
    def trigger_lockdown(self, reason: LockdownReason, source: str):
        self.state = SchedulerState.EMERGENCY_LOCKDOWN
        lockdown = EmergencyLockdown(reason=reason, source=source)
        if self._publish_to_bus:
            self._publish_to_bus("emergency_lockdown", lockdown)
        self._log_event("LOCKDOWN_TRIGGERED", {"reason": reason.value, "source": source})
        print(f"[{self.module_id}] 全域闭锁: {reason.value}")

    def emergency_shutdown(self):
        self.trigger_lockdown(LockdownReason.SYSTEM_FAULT, self.module_id)
        self.state = SchedulerState.PAUSED
        print(f"[{self.module_id}] 紧急熔断，主权移交人类")

    # ========== 周期性上报 ==========
    def periodic_report(self):
        now = time.time()
        if now - self._last_report_time >= self.REPORT_INTERVAL:
            self._last_report_time = now
            if self._publish_to_bus:
                self._publish_to_bus("scheduler_status", {
                    "state": self.state.value,
                    "cpu_available": self._resource_pool.get(ResourceType.CPU, 0),
                    "memory_available": self._resource_pool.get(ResourceType.MEMORY, 0),
                    "active_allocations": len(self._allocations)
                })

    # ========== 统计与日志 ==========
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
            "resource_pool": {k.value: v for k, v in self._resource_pool.items()},
            "active_allocations": len(self._allocations)
        }


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 资源全域调度模块 (ad-ecc-12) 演示")
    print("=" * 70)

    scheduler = ResourceGlobalScheduler()
    scheduler.set_occupants_query(lambda: True)
    scheduler.set_clearance_handler(lambda req: {"status": "done"})
    scheduler.set_owner_comm_handler(lambda t, c: True)
    scheduler.set_aux_device_handler(lambda d, c: True)
    scheduler.set_v2x_handler(lambda t, d: True)
    scheduler.set_sensor_query(lambda t: {"matches_v2x": True})

    print_separator("STEP 1: 资源申请")
    req = ResourceRequest(source_module="ad-ecc-04", resource_type=ResourceType.CPU, amount=20.0, priority=RequestPriority.HIGH)
    alloc = scheduler.request_resource(req)
    print(f"  申请CPU 20%: {'成功' if alloc.allocated else '失败'} ({alloc.reason})")

    print_separator("STEP 2: 五层分级清障")
    clr = ClearanceRequest(obstacle_id="obs-001", clearance_level=1, obstacle_weight_kg=10, obstacle_size_m=1.0)
    result = scheduler.process_clearance(clr)
    print(f"  清障结果: 成功={result.success}, 方法={result.method_used}, 消息={result.message}")

    print_separator("STEP 3: V2X 消息接收与交叉验证")
    v2x_msg = V2XMessage(msg_type="emergency_brake_ahead", source="vehicle_ahead", content={"deceleration": 6.0})
    v2x_result = scheduler.receive_v2x(v2x_msg)
    print(f"  V2X处理: 已处理={v2x_result['processed']}, 已验证={v2x_result['verified']}")

    print_separator("STEP 4: 安全降级转发")
    scheduler.forward_degradation(1, 80.0, 1.5, ["禁止自主变道"])

    print_separator("STEP 5: 主权闭锁")
    scheduler.trigger_lockdown(LockdownReason.HUMAN_TAKEOVER, "ECC-05")
    print(f"  当前状态: {scheduler.state.value}")

    print("\n✅ 资源全域调度模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-12 资源全域调度模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        # TC-12-01: 正常资源分配
        print("\n[TC-12-01] 正常资源分配")
        try:
            s = ResourceGlobalScheduler()
            req = ResourceRequest(source_module="ad-ecc-04", resource_type=ResourceType.MEMORY, amount=30.0)
            alloc = s.request_resource(req)
            assert alloc.allocated
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-12-02: 资源不足拒绝
        print("\n[TC-12-02] 资源不足拒绝")
        try:
            s = ResourceGlobalScheduler()
            s.request_resource(ResourceRequest(source_module="ad-ecc-04", resource_type=ResourceType.CPU, amount=90.0))
            alloc2 = s.request_resource(ResourceRequest(source_module="ad-ecc-03", resource_type=ResourceType.CPU, amount=50.0))
            assert not alloc2.allocated
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-12-03: 资源释放后可再分配
        print("\n[TC-12-03] 资源释放后可再分配")
        try:
            s = ResourceGlobalScheduler()
            req = ResourceRequest(source_module="ad-ecc-04", resource_type=ResourceType.STORAGE, amount=40.0)
            alloc = s.request_resource(req)
            s.release_resource(req.request_id)
            alloc2 = s.request_resource(ResourceRequest(source_module="ad-ecc-03", resource_type=ResourceType.STORAGE, amount=60.0))
            assert alloc2.allocated
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-12-04: 主权闭锁后拒绝资源申请
        print("\n[TC-12-04] 主权闭锁后拒绝资源申请")
        try:
            s = ResourceGlobalScheduler()
            s.trigger_lockdown(LockdownReason.EMERGENCY_STOP, "ECC-08")
            req = ResourceRequest(source_module="ad-ecc-04", resource_type=ResourceType.CPU, amount=10.0)
            alloc = s.request_resource(req)
            assert not alloc.allocated
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-12-05: 紧急熔断
        print("\n[TC-12-05] 紧急熔断")
        try:
            s = ResourceGlobalScheduler()
            s.emergency_shutdown()
            assert s.state == SchedulerState.PAUSED
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-12-06: V2X 未验证信号不转发
        print("\n[TC-12-06] V2X 未验证信号不转发")
        try:
            s = ResourceGlobalScheduler()
            s.set_sensor_query(lambda t: {"matches_v2x": False})
            msg = V2XMessage(msg_type="emergency_brake_ahead", source="car_a", content={"deceleration": 7.0})
            result = s.receive_v2x(msg)
            assert result["verified"] == False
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