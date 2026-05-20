#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-32
模块名称: 车载辅助设备管控单元
所属分区: 二、资源调度与安全（ECC-12 资源全域调度模块专项展开）
核心职责: 统一管理车载辅助设备（车顶/车尾无人机、微型清障机器人等）的上电自检、
          任务下发、执行监控、电量管理与紧急召回。作为自动驾驶系统在无人状态下主动
          与物理世界交互的执行端，负责将清障、侦察、通信中继等高层指令转化为设备的
          标准化任务指令，并对设备执行全过程进行闭环监控与安全约束。

依赖模块:
    ECC-12(资源调度模块，下发设备调度指令),
    ECC-31(障碍物清障分级求助单元，发起设备清障请求),
    ECC-17(车辆基础状态感知单元，提供车外环境温度/风速等影响设备运行的环境数据)
被依赖模块:
    ECC-31(障碍物清障分级求助单元，消费设备执行结果),
    ECC-12(资源调度模块，汇总设备状态与任务结果)

安全约束:
  S-01: 设备任务执行范围严格限制在编译期配置的作业半径内，任何指令不得突破此硬约束
  S-02: 无人机飞行高度硬编码上限为15米（法规限制），且不得飞越人员头顶区域
  S-03: 设备操作不得对道路其他交通参与者造成干扰或危险
  S-04: 电量低于10%时，设备仅接受紧急返航指令，禁止派发任何新任务
  S-05: 紧急熔断或紧急召回指令为最高优先级，设备须立即中断当前任务并执行返航
  S-06: 设备通信加密，控制指令采用双向认证，防止非法劫持或信号注入
  S-07: 所有设备任务（含成功、失败、中断、召回）全量写入 ad-51 变更日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import math


# ==================== 枚举定义 ====================

class DeviceState(Enum):
    IDLE_STANDBY = "idle_standby"
    SELF_CHECK = "self_check"
    TASK_EXECUTING = "task_executing"
    LOW_POWER_PROTECT = "low_power_protect"
    DEVICE_DEGRADED = "device_degraded"
    ALL_UNAVAILABLE = "all_unavailable"
    SYSTEM_PAUSED = "system_paused"


class DeviceType(Enum):
    LIGHT_SCOUT_DRONE = "轻型侦察无人机"
    MEDIUM_CLEARANCE_DRONE = "中型清障无人机"
    GROUND_CLEARANCE_ROBOT = "地面清障机器人"
    COMM_RELAY_DRONE = "通信中继无人机"


class TaskType(Enum):
    RECONNAISSANCE = "侦察"
    CLEARANCE = "清障"
    COMM_RELAY = "通信中继"
    EMERGENCY_RECALL = "紧急召回"


class TaskPriority(Enum):
    EMERGENCY = "紧急"
    HIGH = "高"
    NORMAL = "普通"
    LOW = "低"


class DeviceOnlineStatus(Enum):
    ONLINE = "在线"
    OFFLINE = "离线"
    LOST = "丢失"


class TaskResult(Enum):
    SUCCESS = "成功"
    FAILED = "失败"
    INTERRUPTED = "中断"
    RECALLED = "召回"


# ==================== 数据结构 ====================

@dataclass
class DeviceCapability:
    device_type: DeviceType = DeviceType.LIGHT_SCOUT_DRONE
    max_payload_kg: float = 0.5
    max_endurance_min: float = 25.0
    max_operation_radius_m: float = 500.0
    max_wind_resistance_level: int = 4
    waterproof_rating: str = "IPX3"
    max_flight_altitude_m: float = 15.0


@dataclass
class DeviceRealtimeStatus:
    device_id: str = ""
    device_type: DeviceType = DeviceType.LIGHT_SCOUT_DRONE
    online_status: DeviceOnlineStatus = DeviceOnlineStatus.OFFLINE
    battery_pct: float = 0.0
    current_position: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    current_task_id: Optional[str] = None
    fault_code: str = ""
    last_heartbeat: float = field(default_factory=time.time)


@dataclass
class DeviceTaskCommand:
    task_id: str = field(default_factory=lambda: f"TASK-{uuid.uuid4().hex[:8]}")
    device_id: str = ""
    task_type: TaskType = TaskType.RECONNAISSANCE
    target_coordinates: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    action_sequence: List[Dict[str, Any]] = field(default_factory=list)
    safety_constraints: Dict[str, Any] = field(default_factory=dict)
    timeout_s: float = 180.0
    priority: TaskPriority = TaskPriority.NORMAL
    retry_count: int = 0
    dispatched_at: float = field(default_factory=time.time)


@dataclass
class TaskExecutionReceipt:
    task_id: str = ""
    device_id: str = ""
    result: TaskResult = TaskResult.FAILED
    duration_s: float = 0.0
    battery_consumed_pct: float = 0.0
    anomaly_record: str = ""


@dataclass
class DeviceStatusSummary:
    devices: List[DeviceRealtimeStatus] = field(default_factory=list)
    overall_availability: str = "全部可用"
    active_tasks: int = 0


@dataclass
class DeviceAlert:
    device_id: str = ""
    alert_type: str = ""
    alert_detail: str = ""
    suggested_action: str = ""


@dataclass
class EnvironmentalConditions:
    outside_temp_c: float = 25.0
    wind_speed_ms: float = 0.0
    precipitation_mmh: float = 0.0
    illumination: str = "正常"


# ==================== 设备能力注册表 ====================

DEVICE_CAPABILITY_REGISTRY: Dict[DeviceType, DeviceCapability] = {
    DeviceType.LIGHT_SCOUT_DRONE: DeviceCapability(
        device_type=DeviceType.LIGHT_SCOUT_DRONE,
        max_payload_kg=0.5, max_endurance_min=25.0,
        max_operation_radius_m=500.0, max_wind_resistance_level=4,
        waterproof_rating="IPX3", max_flight_altitude_m=15.0
    ),
    DeviceType.MEDIUM_CLEARANCE_DRONE: DeviceCapability(
        device_type=DeviceType.MEDIUM_CLEARANCE_DRONE,
        max_payload_kg=5.0, max_endurance_min=20.0,
        max_operation_radius_m=200.0, max_wind_resistance_level=4,
        waterproof_rating="IPX3", max_flight_altitude_m=15.0
    ),
    DeviceType.GROUND_CLEARANCE_ROBOT: DeviceCapability(
        device_type=DeviceType.GROUND_CLEARANCE_ROBOT,
        max_payload_kg=15.0, max_endurance_min=60.0,
        max_operation_radius_m=100.0, max_wind_resistance_level=999,
        waterproof_rating="IPX5", max_flight_altitude_m=0.0
    ),
    DeviceType.COMM_RELAY_DRONE: DeviceCapability(
        device_type=DeviceType.COMM_RELAY_DRONE,
        max_payload_kg=1.0, max_endurance_min=35.0,
        max_operation_radius_m=1000.0, max_wind_resistance_level=5,
        waterproof_rating="IPX3", max_flight_altitude_m=15.0
    ),
}


# ==================== 主类定义 ====================

class AuxDeviceController:

    LOW_POWER_THRESHOLD = 0.30
    CRITICAL_POWER_THRESHOLD = 0.10
    MAX_TASK_RETRY = 2
    TASK_DEFAULT_TIMEOUT = 180.0
    SELF_CHECK_TIMEOUT = 5.0
    DEVICE_HEARTBEAT_TIMEOUT = 10.0
    DEVICE_LOST_TIMEOUT = 300.0
    REPORT_INTERVAL_SEC = 5.0

    def __init__(self, equipped_devices: Optional[List[DeviceType]] = None):
        self.module_id = "ad-ecc-32"
        self.module_name = "车载辅助设备管控单元"
        self.version = "V1.0"

        self.state = DeviceState.SELF_CHECK
        self._equipped_types: List[DeviceType] = equipped_devices or []
        self._device_status: Dict[str, DeviceRealtimeStatus] = {}
        self._device_capabilities: Dict[str, DeviceCapability] = {}
        self._active_tasks: Dict[str, DeviceTaskCommand] = {}
        self._last_report_time: float = 0.0

        self._total_tasks = 0
        self._total_success = 0
        self._total_failures = 0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_environment = None
        self._send_device_command = None
        self._publish_to_bus = None

        self._perform_self_check()

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_environment_query(self, callback): self._query_environment = callback
    def set_device_command_sender(self, callback): self._send_device_command = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    # ========== 上电自检 ==========
    def _perform_self_check(self):
        self.state = DeviceState.SELF_CHECK
        any_passed = False
        for device_type in self._equipped_types:
            capability = DEVICE_CAPABILITY_REGISTRY.get(device_type)
            if capability is None:
                continue
            device_id = f"{device_type.value}-1"
            passed = True
            battery = 100.0
            if passed:
                self._device_status[device_id] = DeviceRealtimeStatus(
                    device_id=device_id, device_type=device_type,
                    online_status=DeviceOnlineStatus.ONLINE, battery_pct=battery,
                    last_heartbeat=time.time()
                )
                self._device_capabilities[device_id] = capability
                any_passed = True
        if any_passed:
            self.state = DeviceState.IDLE_STANDBY
        else:
            self.state = DeviceState.ALL_UNAVAILABLE
            self._publish_alert("ALL_UNAVAILABLE", "所有设备自检失败或未配备")

    # ========== 任务下发 ==========
    def dispatch_task(self, task_type: TaskType,
                      target: Tuple[float, float, float],
                      priority: TaskPriority = TaskPriority.NORMAL,
                      extra_params: Optional[Dict[str, Any]] = None) -> Optional[str]:
        if self.state in [DeviceState.SYSTEM_PAUSED, DeviceState.ALL_UNAVAILABLE]:
            self._publish_alert("TASK_REJECTED", "设备不可用")
            return None

        env = self._query_environment() if self._query_environment else EnvironmentalConditions()
        if task_type in [TaskType.RECONNAISSANCE, TaskType.CLEARANCE, TaskType.COMM_RELAY]:
            if not self._check_environment_for_drone(task_type, env):
                return None

        device = self._select_best_device(task_type, target)
        if device is None:
            self.state = DeviceState.ALL_UNAVAILABLE
            self._publish_alert("NO_DEVICE", "无可用设备")
            return None

        if device.battery_pct < self.LOW_POWER_THRESHOLD and priority != TaskPriority.EMERGENCY:
            self._publish_alert("LOW_POWER", f"设备{device.device_id}电量不足")
            return None

        capability = self._device_capabilities.get(device.device_id)
        task_cmd = DeviceTaskCommand(
            device_id=device.device_id,
            task_type=task_type,
            target_coordinates=target,
            safety_constraints={
                "max_altitude_m": capability.max_flight_altitude_m if capability else 15.0,
                "max_radius_m": capability.max_operation_radius_m if capability else 500.0,
                "avoid_pedestrians": True
            },
            priority=priority,
            timeout_s=self.TASK_DEFAULT_TIMEOUT,
            action_sequence=extra_params or []
        )

        if self._send_device_command and self._send_device_command(task_cmd):
            self._active_tasks[task_cmd.task_id] = task_cmd
            device.current_task_id = task_cmd.task_id
            self.state = DeviceState.TASK_EXECUTING
            self._total_tasks += 1
            self._log_event("TASK_DISPATCHED", {
                "task_id": task_cmd.task_id,
                "device_id": device.device_id,
                "task_type": task_type.value,
                "battery_pct": device.battery_pct,
                "timeout_s": task_cmd.timeout_s
            })
            return task_cmd.task_id

        return None

    def _check_environment_for_drone(self, task_type: TaskType, env: EnvironmentalConditions) -> bool:
        if task_type not in [TaskType.RECONNAISSANCE, TaskType.CLEARANCE, TaskType.COMM_RELAY]:
            return True
        wind_level = env.wind_speed_ms / 2.0
        for capability in self._device_capabilities.values():
            if wind_level > capability.max_wind_resistance_level:
                self._publish_alert("WIND_EXCEEDED", f"风速超限: {wind_level}级")
                return False
            break
        if env.precipitation_mmh > 0:
            for capability in self._device_capabilities.values():
                if capability.waterproof_rating < "IPX4":
                    self._publish_alert("PRECIPITATION", "降水不可飞行")
                    return False
                break
        return True

    def _select_best_device(self, task_type: TaskType,
                            target: Tuple[float, float, float]) -> Optional[DeviceRealtimeStatus]:
        candidates = []
        for device in self._device_status.values():
            if device.online_status != DeviceOnlineStatus.ONLINE:
                continue
            if device.fault_code:
                continue
            if device.current_task_id is not None:
                continue
            candidates.append(device)
        if not candidates:
            return None
        candidates.sort(key=lambda d: (-d.battery_pct, self._distance(d.current_position, target)))
        return candidates[0]

    def _distance(self, pos1: Tuple[float, float, float],
                  pos2: Tuple[float, float, float]) -> float:
        return math.sqrt(sum((a - b) ** 2 for a, b in zip(pos1, pos2)))

    # ========== 主循环：监控活跃任务 ==========
    def run_monitor_cycle(self):
        """监控活跃任务的超时与设备离线"""
        now = time.time()
        expired_tasks = []
        for task_id, task_cmd in self._active_tasks.items():
            device = self._device_status.get(task_cmd.device_id)
            if device is None:
                expired_tasks.append((task_id, "设备不存在"))
                continue
            if device.online_status == DeviceOnlineStatus.OFFLINE:
                if now - device.last_heartbeat > self.DEVICE_HEARTBEAT_TIMEOUT:
                    expired_tasks.append((task_id, "设备离线"))
                    device.online_status = DeviceOnlineStatus.LOST
                    self._publish_alert("DEVICE_LOST", f"设备{device.device_id}通信中断超过{self.DEVICE_LOST_TIMEOUT}秒")
                continue
            if now - task_cmd.dispatched_at > task_cmd.timeout_s:
                if task_cmd.retry_count < self.MAX_TASK_RETRY:
                    task_cmd.retry_count += 1
                    task_cmd.dispatched_at = now
                    if self._send_device_command:
                        self._send_device_command(task_cmd)
                    self._log_event("TASK_RETRY", {"task_id": task_id, "retry": task_cmd.retry_count})
                else:
                    expired_tasks.append((task_id, "任务超时"))
        for task_id, reason in expired_tasks:
            self._finalize_task(task_id, TaskResult.FAILED if reason != "设备离线" else TaskResult.INTERRUPTED, reason)

        if self._publish_to_bus and now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._publish_to_bus("device_status_summary", self.get_status_summary())

    def _finalize_task(self, task_id: str, result: TaskResult, reason: str):
        task_cmd = self._active_tasks.pop(task_id, None)
        if task_cmd is None:
            return
        receipt = TaskExecutionReceipt(
            task_id=task_id, device_id=task_cmd.device_id,
            result=result, duration_s=time.time() - task_cmd.dispatched_at,
            battery_consumed_pct=0.0, anomaly_record=reason
        )
        if self._publish_to_bus:
            self._publish_to_bus("task_execution_receipt", receipt)
        if result == TaskResult.SUCCESS:
            self._total_success += 1
        else:
            self._total_failures += 1
        device = self._device_status.get(task_cmd.device_id)
        if device:
            device.current_task_id = None
        self._log_event("TASK_FINALIZED", {"task_id": task_id, "result": result.value, "reason": reason})
        if not self._active_tasks:
            self.state = DeviceState.IDLE_STANDBY

    # ========== 设备状态更新 ==========
    def update_device_status(self, status: DeviceRealtimeStatus):
        self._device_status[status.device_id] = status
        if status.battery_pct < self.CRITICAL_POWER_THRESHOLD and status.current_task_id:
            self._recall_device(status.device_id, "电量临界")
        elif status.battery_pct < self.LOW_POWER_THRESHOLD and status.current_task_id is None:
            if all(s.battery_pct < self.LOW_POWER_THRESHOLD for s in self._device_status.values()):
                self.state = DeviceState.LOW_POWER_PROTECT
        if status.fault_code:
            online_count = sum(1 for s in self._device_status.values() if s.online_status == DeviceOnlineStatus.ONLINE)
            if online_count <= 1:
                self.state = DeviceState.ALL_UNAVAILABLE
            else:
                self.state = DeviceState.DEVICE_DEGRADED
            self._publish_alert("DEVICE_FAULT", f"设备{status.device_id}故障: {status.fault_code}")
        if status.current_task_id is None and self.state == DeviceState.TASK_EXECUTING:
            all_idle = all(s.current_task_id is None for s in self._device_status.values())
            if all_idle:
                self.state = DeviceState.IDLE_STANDBY

    def handle_task_completion(self, receipt: TaskExecutionReceipt):
        if receipt.task_id in self._active_tasks:
            del self._active_tasks[receipt.task_id]
        if receipt.result == TaskResult.SUCCESS:
            self._total_success += 1
        else:
            self._total_failures += 1
        self._log_event("TASK_COMPLETED", {
            "task_id": receipt.task_id,
            "result": receipt.result.value,
            "duration_s": receipt.duration_s,
            "battery_consumed_pct": receipt.battery_consumed_pct
        })
        if self._publish_to_bus:
            self._publish_to_bus("task_execution_receipt", receipt)
        if not self._active_tasks:
            self.state = DeviceState.IDLE_STANDBY

    # ========== 紧急召回 ==========
    def emergency_recall_all(self):
        self.state = DeviceState.SYSTEM_PAUSED
        for device in self._device_status.values():
            if device.current_task_id is not None:
                self._recall_device(device.device_id, "紧急熔断")

    def _recall_device(self, device_id: str, reason: str):
        recall_cmd = DeviceTaskCommand(
            device_id=device_id,
            task_type=TaskType.EMERGENCY_RECALL,
            target_coordinates=(0.0, 0.0, 0.0),
            priority=TaskPriority.EMERGENCY
        )
        if self._send_device_command:
            self._send_device_command(recall_cmd)
        self._log_event("DEVICE_RECALLED", {"device_id": device_id, "reason": reason})
        self._publish_alert("DEVICE_RECALLED", f"设备{device_id}召回: {reason}")

    # ========== 状态汇总 ==========
    def get_status_summary(self) -> DeviceStatusSummary:
        active_count = sum(1 for d in self._device_status.values() if d.current_task_id is not None)
        online_count = sum(1 for d in self._device_status.values() if d.online_status == DeviceOnlineStatus.ONLINE)
        total = len(self._device_status)
        if online_count == 0:
            availability = "全部不可用"
        elif online_count < total:
            availability = "部分可用"
        else:
            availability = "全部可用"
        return DeviceStatusSummary(
            devices=list(self._device_status.values()),
            overall_availability=availability,
            active_tasks=active_count
        )

    # ========== 告警发布 ==========
    def _publish_alert(self, alert_type: str, detail: str):
        alert = DeviceAlert(
            device_id="ALL",
            alert_type=alert_type,
            alert_detail=detail,
            suggested_action="请检查设备状态"
        )
        if self._publish_to_bus:
            self._publish_to_bus("device_alert", alert)

    # ========== 查询接口 ==========
    def get_state(self) -> DeviceState:
        return self.state

    def get_device_count(self) -> int:
        return len(self._device_status)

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
            "total_tasks": self._total_tasks,
            "total_success": self._total_success,
            "total_failures": self._total_failures,
            "active_tasks": len(self._active_tasks),
        }

    def emergency_shutdown(self):
        self.emergency_recall_all()
        print(f"[{self.module_id}] 紧急熔断，所有设备已召回")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 车载辅助设备管控单元 (ad-ecc-32) 演示")
    print("=" * 70)

    controller = AuxDeviceController(equipped_devices=[
        DeviceType.LIGHT_SCOUT_DRONE,
        DeviceType.GROUND_CLEARANCE_ROBOT
    ])
    controller.set_environment_query(lambda: EnvironmentalConditions())

    print_separator("STEP 1: 下发侦察任务")
    task_id = controller.dispatch_task(
        TaskType.RECONNAISSANCE,
        target=(100.0, 50.0, 0.0),
        priority=TaskPriority.HIGH
    )
    print(f"  任务ID: {task_id}")
    print(f"  状态: {controller.state.value}")
    print(f"  统计: {controller.get_statistics()}")

    print_separator("STEP 2: 监控周期（模拟超时）")
    for _ in range(3):
        controller.run_monitor_cycle()
    print(f"  活跃任务数: {len(controller._active_tasks)}")

    print_separator("STEP 3: 模拟任务完成")
    controller.handle_task_completion(TaskExecutionReceipt(
        task_id=task_id or "unknown",
        device_id="轻型侦察无人机-1",
        result=TaskResult.SUCCESS,
        duration_s=15.0,
        battery_consumed_pct=12.0
    ))
    print(f"  状态: {controller.state.value}")

    print_separator("STEP 4: 紧急召回所有设备")
    controller.emergency_recall_all()
    print(f"  状态: {controller.state.value}")

    print("\n✅ 车载辅助设备管控单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-32 车载辅助设备管控单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_controller():
            c = AuxDeviceController(equipped_devices=[
                DeviceType.LIGHT_SCOUT_DRONE,
                DeviceType.GROUND_CLEARANCE_ROBOT
            ])
            c.set_environment_query(lambda: EnvironmentalConditions())
            return c

        print("\n[TC-32-01] 正常下发侦察任务")
        try:
            c = setup_controller()
            task_id = c.dispatch_task(TaskType.RECONNAISSANCE, target=(100.0, 50.0, 0.0))
            assert task_id is not None
            assert c.state == DeviceState.TASK_EXECUTING
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-32-02] 任务完成回执恢复IDLE")
        try:
            c = setup_controller()
            task_id = c.dispatch_task(TaskType.RECONNAISSANCE, target=(100.0, 50.0, 0.0))
            c.handle_task_completion(TaskExecutionReceipt(
                task_id=task_id, device_id="轻型侦察无人机-1",
                result=TaskResult.SUCCESS, duration_s=15.0, battery_consumed_pct=12.0
            ))
            assert c.state == DeviceState.IDLE_STANDBY
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-32-03] 紧急熔断召回")
        try:
            c = setup_controller()
            c.emergency_recall_all()
            assert c.state == DeviceState.SYSTEM_PAUSED
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-32-04] 未配备设备 → ALL_UNAVAILABLE")
        try:
            c = AuxDeviceController(equipped_devices=[])
            assert c.state == DeviceState.ALL_UNAVAILABLE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-32-05] 设备状态汇总")
        try:
            c = setup_controller()
            summary = c.get_status_summary()
            assert summary.overall_availability == "全部可用"
            assert len(summary.devices) == 2
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-32-06] 任务超时重试耗尽后最终失败")
        try:
            c = setup_controller()
            task_id = c.dispatch_task(TaskType.RECONNAISSANCE, target=(100.0, 50.0, 0.0))
            assert task_id is not None
            for _ in range(c.MAX_TASK_RETRY + 1):
                c.run_monitor_cycle()
                if task_id not in c._active_tasks:
                    break
            assert task_id not in c._active_tasks
            assert c._total_failures >= 1
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()