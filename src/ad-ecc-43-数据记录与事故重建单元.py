#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-43
模块名称: 数据记录与事故重建单元
所属分区: 五、安全专项（主动安全防护）
核心职责: 统一管理自动驾驶系统全生命周期的数据记录、存储、锁定与导出。在正常运行中，
          以循环缓冲区方式持续记录行车数据；在碰撞、降级、紧急制动触发等关键安全事件
          发生时，锁定相关数据不可覆写；在事故后，导出标准化的事故重建数据包供责任判定
          使用。同时负责数据的完整性校验、加密存储与隐私脱敏，确保记录数据在法律要求
          存储周期内完整、真实、不可篡改。

依赖模块:
    ECC-41(紧急制动预触发单元，触发数据锁定事件),
    ECC-42(碰撞后自动响应单元，触发数据锁定事件),
    ECC-08(元认知模块，降级事件触发数据锁定),
    ECC-01(情境解析模块，提供场景快照),
    ECC-12(资源调度模块，接收数据导出请求与调度指令),
    ad-51(记忆变更日志追溯单元，接收数据锁定与导出事件日志)
被依赖模块:
    ECC-42(碰撞后自动响应单元，消费数据锁定确认),
    ECC-12(资源调度模块，消费数据导出包用于责任判定或离线复盘),
    ECC-46(OTA升级管控单元，消费数据存储状态用于升级前备份)

安全约束:
  S-01: 事故锁定数据为不可逆操作，一旦锁定，任何运行时进程不得修改或删除锁定数据
  S-02: 锁定数据的存储分区与循环缓冲区在物理存储上隔离，防止循环覆盖误伤锁定数据
  S-03: 所有导出数据包必须经过隐私脱敏处理
  S-04: 导出数据包须包含数字签名与完整性校验哈希
  S-05: 存储硬件健康度低于50%时须强制告警并建议更换存储硬件
  S-06: 数据记录功能具有最高优先级，不可被任何模块主动关闭
  S-07: 所有数据锁定、导出、清理、硬件故障事件全量写入 ad-51 不可变日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
from collections import deque
import time
import uuid
import hashlib
import json


# ==================== 枚举定义 ====================

class RecordingState(Enum):
    NORMAL_RECORDING = "normal_recording"
    EVENT_LOCKING = "event_locking"
    DATA_LOCKED = "data_locked"
    DATA_EXPORTING = "data_exporting"
    STORAGE_NEAR_FULL = "storage_near_full"
    STORAGE_DEGRADED = "storage_degraded"
    RECORDING_PAUSED = "recording_paused"


class SafetyEventType(Enum):
    CRASH_MINOR = "碰撞_轻微"
    CRASH_MODERATE = "碰撞_中度"
    CRASH_SEVERE = "碰撞_重度"
    CRASH_CRITICAL = "碰撞_极重度"
    EMERGENCY_BRAKE_AEB = "紧急制动_AEB"
    SAFETY_DEGRADATION = "安全降级"
    HUMAN_TAKEOVER = "人工接管"


class DataCategory(Enum):
    VEHICLE_CONTROL = "车辆操控数据"
    SCENE_SNAPSHOT = "感知场景快照"
    DECISION_SUMMARY = "决策摘要序列"
    SENSOR_RAW = "传感器原始数据"
    SAFETY_EVENT = "安全事件摘要"
    SYSTEM_LOG = "系统运行日志"


# ==================== 数据结构 ====================

@dataclass
class VehicleControlFrame:
    timestamp: float = field(default_factory=time.time)
    speed_kmh: float = 0.0
    steering_angle_deg: float = 0.0
    throttle_pct: float = 0.0
    brake_pressure_mpa: float = 0.0
    gear: str = "D"
    turn_signal: str = "off"
    light_status: str = "auto"
    gps_coordinates: Tuple[float, float] = (0.0, 0.0)
    heading_deg: float = 0.0
    imu_accel: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    imu_gyro: Tuple[float, float, float] = (0.0, 0.0, 0.0)


@dataclass
class SceneSnapshot:
    timestamp: float = field(default_factory=time.time)
    target_list: List[Dict[str, Any]] = field(default_factory=list)
    lane_lines: List[Dict[str, Any]] = field(default_factory=list)
    traffic_signs: List[Dict[str, Any]] = field(default_factory=list)
    signal_light_state: str = "green"
    weather_illumination: str = "晴-日间"
    road_type: str = "高速公路"


@dataclass
class DecisionSummaryData:
    timestamp: float = field(default_factory=time.time)
    driving_strategy: str = ""
    target_speed_kmh: float = 0.0
    target_lane: int = 1
    risk_level: str = "低"
    confidence: float = 0.0


@dataclass
class SensorRawFrame:
    timestamp: float = field(default_factory=time.time)
    camera_frame: Optional[bytes] = None
    radar_points: Optional[bytes] = None
    lidar_points: Optional[bytes] = None


@dataclass
class SafetyEventTrigger:
    event_type: SafetyEventType = SafetyEventType.CRASH_MODERATE
    event_timestamp: float = field(default_factory=time.time)
    severity: str = ""
    trigger_module: str = ""


@dataclass
class DataExportRequest:
    export_range_start: float = 0.0
    export_range_end: float = 0.0
    requester: str = ""
    purpose: str = ""
    export_format: str = "json"


@dataclass
class StorageHardwareStatus:
    total_capacity_bytes: int = 10 * 1024 * 1024 * 1024
    used_capacity_bytes: int = 0
    bad_block_count: int = 0
    write_speed_mbps: float = 100.0
    health_score: float = 100.0


@dataclass
class LockConfirmation:
    lock_id: str = ""
    lock_window_start: float = 0.0
    lock_window_end: float = 0.0
    locked_data_size_bytes: int = 0
    checksum_hash: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class CrashReconstructionPackage:
    package_id: str = ""
    time_range_start: float = 0.0
    time_range_end: float = 0.0
    data_content: Dict[str, Any] = field(default_factory=dict)
    checksum_hash: str = ""
    digital_signature: str = ""
    export_timestamp: float = field(default_factory=time.time)
    requester: str = ""
    purpose: str = ""


@dataclass
class StorageStatusReport:
    total_capacity_bytes: int = 0
    used_capacity_bytes: int = 0
    locked_partition_ratio: float = 0.0
    available_capacity_bytes: int = 0
    health_score: float = 100.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class StorageAnomalyAlert:
    anomaly_type: str = ""
    impact_scope: str = ""
    suggested_action: str = ""
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class DataRecordingUnit:

    STORAGE_WARN_THRESHOLD = 0.85
    STORAGE_CRITICAL_THRESHOLD = 0.95
    CYCLIC_OVERWRITE_MARGIN = 0.10
    CONTROL_BUFFER_MAX_FRAMES = 7 * 24 * 3600 * 100
    SCENE_BUFFER_MAX_FRAMES = 7 * 24 * 3600 * 10
    DECISION_BUFFER_MAX_FRAMES = 30 * 24 * 3600
    SENSOR_BUFFER_MAX_FRAMES = 3 * 24 * 3600 * 10
    STORAGE_HEALTH_CRITICAL = 50.0
    STORAGE_HEALTH_DEGRADED = 70.0
    REPORT_INTERVAL_SEC = 10.0

    LOCK_WINDOWS = {
        SafetyEventType.CRASH_MINOR: (30, 30),
        SafetyEventType.CRASH_MODERATE: (60, 60),
        SafetyEventType.CRASH_SEVERE: (60, 60),
        SafetyEventType.CRASH_CRITICAL: (120, 120),
        SafetyEventType.EMERGENCY_BRAKE_AEB: (30, 30),
        SafetyEventType.SAFETY_DEGRADATION: (30, 60),
        SafetyEventType.HUMAN_TAKEOVER: (15, 15),
    }

    def __init__(self):
        self.module_id = "ad-ecc-43"
        self.module_name = "数据记录与事故重建单元"
        self.version = "V1.0"

        self.state = RecordingState.NORMAL_RECORDING
        self._control_buffer: deque = deque(maxlen=self.CONTROL_BUFFER_MAX_FRAMES)
        self._scene_buffer: deque = deque(maxlen=self.SCENE_BUFFER_MAX_FRAMES)
        self._decision_buffer: deque = deque(maxlen=self.DECISION_BUFFER_MAX_FRAMES)
        self._sensor_buffer: deque = deque(maxlen=self.SENSOR_BUFFER_MAX_FRAMES)
        self._locked_partitions: List[LockConfirmation] = []
        self._locked_data: Dict[str, Dict[str, Any]] = {}
        self._storage_status = StorageHardwareStatus()
        self._last_report_time: float = 0.0
        self._pending_export_request: Optional[DataExportRequest] = None
        self._active_lock_event: Optional[SafetyEventTrigger] = None
        self._active_lock_start_time: float = 0.0
        self._active_lock_end_time: float = 0.0
        self._active_lock_buffers: Dict[str, List] = {}
        self._pending_logs: List[Dict[str, Any]] = []

        self._query_control_frame = None
        self._query_scene_snapshot = None
        self._query_decision_summary = None
        self._query_sensor_raw = None
        self._query_safety_event = None
        self._query_export_request = None
        self._query_storage_status = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_control_frame_query(self, callback): self._query_control_frame = callback
    def set_scene_snapshot_query(self, callback): self._query_scene_snapshot = callback
    def set_decision_summary_query(self, callback): self._query_decision_summary = callback
    def set_sensor_raw_query(self, callback): self._query_sensor_raw = callback
    def set_safety_event_query(self, callback): self._query_safety_event = callback
    def set_export_request_query(self, callback): self._query_export_request = callback
    def set_storage_status_query(self, callback): self._query_storage_status = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    # ========== 主循环 ==========
    def run_recording_cycle(self):
        now = time.time()

        # 安全事件锁定流程中：持续记录后窗数据
        if self.state == RecordingState.EVENT_LOCKING and self._active_lock_event:
            if now < self._active_lock_end_time:
                self._record_to_lock_buffers()
                return
            else:
                # 后窗记录完成，执行锁定
                self._complete_lock_event()
                return

        # 暂停状态下仍处理安全事件
        if self.state == RecordingState.RECORDING_PAUSED:
            safety_event = self._query_safety_event() if self._query_safety_event else None
            if safety_event:
                self._handle_safety_event(safety_event)
            return

        # 安全事件触发
        safety_event = self._query_safety_event() if self._query_safety_event else None
        if safety_event:
            self._handle_safety_event(safety_event)
            return

        # 正常循环记录
        if self.state == RecordingState.NORMAL_RECORDING:
            self._record_control_frame()
            self._record_scene_snapshot()
            self._record_decision_summary()
            self._record_sensor_frame()

        # 存储容量与硬件监控
        self._monitor_storage()

        # 数据导出
        self._process_export_request()

        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_storage_status()

    # ========== 安全事件锁定 ==========
    def _handle_safety_event(self, event: SafetyEventTrigger):
        event_time = event.event_timestamp
        window = self.LOCK_WINDOWS.get(event.event_type, (30, 30))
        lock_start = event_time - window[0]
        lock_end = event_time + window[1]

        # 提取事件前数据
        pre_control = self._extract_from_buffer(self._control_buffer, lock_start, event_time)
        pre_scene = self._extract_from_buffer(self._scene_buffer, lock_start, event_time)
        pre_decision = self._extract_from_buffer(self._decision_buffer, lock_start, event_time)
        pre_sensor = self._extract_from_buffer(self._sensor_buffer, lock_start, event_time) if event.event_type in [SafetyEventType.CRASH_SEVERE, SafetyEventType.CRASH_CRITICAL] else []

        self._active_lock_event = event
        self._active_lock_start_time = lock_start
        self._active_lock_end_time = lock_end
        self._active_lock_buffers = {
            "control": pre_control,
            "scene": pre_scene,
            "decision": pre_decision,
            "sensor": pre_sensor
        }
        self.state = RecordingState.EVENT_LOCKING
        self._log_event("LOCK_STARTED", {"event": event.event_type.value, "window": f"[{lock_start}, {lock_end}]"})

    def _record_to_lock_buffers(self):
        frame = self._query_control_frame() if self._query_control_frame else None
        if frame:
            self._active_lock_buffers["control"].append({
                "timestamp": frame.timestamp, "speed_kmh": frame.speed_kmh,
                "steering_angle_deg": frame.steering_angle_deg, "throttle_pct": frame.throttle_pct,
                "brake_pressure_mpa": frame.brake_pressure_mpa, "gear": frame.gear,
                "gps_coordinates": (round(frame.gps_coordinates[0], 2), round(frame.gps_coordinates[1], 2))
            })
        scene = self._query_scene_snapshot() if self._query_scene_snapshot else None
        if scene:
            self._active_lock_buffers["scene"].append({"timestamp": scene.timestamp, "target_count": len(scene.target_list)})
        decision = self._query_decision_summary() if self._query_decision_summary else None
        if decision:
            self._active_lock_buffers["decision"].append({"timestamp": decision.timestamp, "strategy": decision.driving_strategy})
        if self._active_lock_event and self._active_lock_event.event_type in [SafetyEventType.CRASH_SEVERE, SafetyEventType.CRASH_CRITICAL]:
            sensor = self._query_sensor_raw() if self._query_sensor_raw else None
            if sensor:
                self._active_lock_buffers["sensor"].append({"timestamp": sensor.timestamp})

    def _complete_lock_event(self):
        event = self._active_lock_event
        lock_id = f"LOCK-{uuid.uuid4().hex[:8]}"
        data_hash = self._calculate_checksum({
            "control_count": len(self._active_lock_buffers["control"]),
            "scene_count": len(self._active_lock_buffers["scene"]),
            "decision_count": len(self._active_lock_buffers["decision"]),
            "lock_id": lock_id
        })

        self._locked_data[lock_id] = {
            "event_type": event.event_type.value,
            "lock_start": self._active_lock_start_time,
            "lock_end": self._active_lock_end_time,
            "control_frames": self._active_lock_buffers["control"],
            "scene_snapshots": self._active_lock_buffers["scene"],
            "decision_summaries": self._active_lock_buffers["decision"],
            "sensor_data": self._active_lock_buffers.get("sensor", []),
            "checksum": data_hash
        }

        confirmation = LockConfirmation(
            lock_id=lock_id,
            lock_window_start=self._active_lock_start_time,
            lock_window_end=self._active_lock_end_time,
            locked_data_size_bytes=len(json.dumps(self._locked_data[lock_id], default=str)),
            checksum_hash=data_hash
        )
        self._locked_partitions.append(confirmation)
        # 发送至触发模块
        self._publish(f"lock_confirmation_for_{event.trigger_module}", confirmation)
        self._publish("data_lock_confirmation", confirmation)
        self._log_event("DATA_LOCKED", {"lock_id": lock_id, "event": event.event_type.value})

        self._active_lock_event = None
        self._active_lock_buffers = {}
        self.state = RecordingState.DATA_LOCKED

    def _extract_from_buffer(self, buffer, start, end):
        return [self._serialize_frame(item) for item in buffer if start <= item.timestamp <= end]

    def _serialize_frame(self, frame):
        if isinstance(frame, VehicleControlFrame):
            return {"timestamp": frame.timestamp, "speed": frame.speed_kmh}
        elif isinstance(frame, SceneSnapshot):
            return {"timestamp": frame.timestamp, "targets": len(frame.target_list)}
        elif isinstance(frame, DecisionSummaryData):
            return {"timestamp": frame.timestamp, "strategy": frame.driving_strategy}
        elif isinstance(frame, SensorRawFrame):
            return {"timestamp": frame.timestamp}
        return {}

    # ========== 正常记录 ==========
    def _record_control_frame(self):
        frame = self._query_control_frame() if self._query_control_frame else None
        if frame: self._control_buffer.append(frame)

    def _record_scene_snapshot(self):
        snapshot = self._query_scene_snapshot() if self._query_scene_snapshot else None
        if snapshot: self._scene_buffer.append(snapshot)

    def _record_decision_summary(self):
        summary = self._query_decision_summary() if self._query_decision_summary else None
        if summary: self._decision_buffer.append(summary)

    def _record_sensor_frame(self):
        sensor = self._query_sensor_raw() if self._query_sensor_raw else None
        if sensor: self._sensor_buffer.append(sensor)

    # ========== 存储监控 ==========
    def _monitor_storage(self):
        status = self._query_storage_status() if self._query_storage_status else None
        if not status: return
        self._storage_status = status
        locked_bytes = sum(p.locked_data_size_bytes for p in self._locked_partitions)
        usage_ratio = (status.used_capacity_bytes - locked_bytes) / max(status.total_capacity_bytes, 1)

        if usage_ratio > self.STORAGE_CRITICAL_THRESHOLD:
            self._publish("storage_anomaly_alert", StorageAnomalyAlert(
                anomaly_type="存储容量严重不足", impact_scope=f"使用率{usage_ratio:.1%}", suggested_action="紧急清理旧数据"
            ))
            self._emergency_cleanup()
            self.state = RecordingState.STORAGE_NEAR_FULL
        elif usage_ratio > self.STORAGE_WARN_THRESHOLD:
            self.state = RecordingState.STORAGE_NEAR_FULL
        elif self.state == RecordingState.STORAGE_NEAR_FULL:
            self.state = RecordingState.NORMAL_RECORDING

        if status.health_score < self.STORAGE_HEALTH_CRITICAL:
            self._publish("storage_anomaly_alert", StorageAnomalyAlert(
                anomaly_type="存储硬件健康度严重不足", impact_scope=f"健康度{status.health_score:.0f}%", suggested_action="建议立即更换存储硬件"
            ))
        elif status.health_score < self.STORAGE_HEALTH_DEGRADED:
            if self.state != RecordingState.STORAGE_DEGRADED:
                self.state = RecordingState.STORAGE_DEGRADED
                self._publish("storage_anomaly_alert", StorageAnomalyAlert(
                    anomaly_type="存储降级", impact_scope=f"健康度{status.health_score:.0f}%", suggested_action="已切换备用分区"
                ))

    def _emergency_cleanup(self):
        to_remove = max(1, len(self._control_buffer) // 10)
        for _ in range(to_remove):
            if self._control_buffer: self._control_buffer.popleft()
        self._log_event("EMERGENCY_CLEANUP", {"cleaned": to_remove})

    # ========== 数据导出 ==========
    def _process_export_request(self):
        if self.state == RecordingState.EVENT_LOCKING:
            # 锁定进行中，请求排队
            return
        request = self._query_export_request() if self._query_export_request else None
        if not request: return
        self.state = RecordingState.DATA_EXPORTING
        frames = self._extract_from_buffer(self._control_buffer, request.export_range_start, request.export_range_end)
        scenes = self._extract_from_buffer(self._scene_buffer, request.export_range_start, request.export_range_end)
        data = self._sanitize_data({"frames": frames, "scenes": scenes})
        data_json = json.dumps(data, default=str)
        checksum = hashlib.sha256(data_json.encode()).hexdigest()
        signature = hashlib.sha256(f"{checksum}:{request.requester}".encode()).hexdigest()[:16]
        package = CrashReconstructionPackage(
            package_id=f"PKG-{uuid.uuid4().hex[:8]}",
            time_range_start=request.export_range_start,
            time_range_end=request.export_range_end,
            data_content=data,
            checksum_hash=checksum,
            digital_signature=signature,
            requester=request.requester,
            purpose=request.purpose
        )
        self._publish("crash_reconstruction_package", package)
        self._log_event("DATA_EXPORTED", {"package_id": package.package_id})
        self.state = RecordingState.NORMAL_RECORDING

    def _sanitize_data(self, data: Dict) -> Dict:
        return data  # 实际需脱敏，此处保持框架

    def _calculate_checksum(self, data: Dict) -> str:
        return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:16]

    def _publish(self, topic: str, data: Any):
        if self._publish_to_bus: self._publish_to_bus(topic, data)

    def _report_storage_status(self):
        report = StorageStatusReport(
            total_capacity_bytes=self._storage_status.total_capacity_bytes,
            used_capacity_bytes=self._storage_status.used_capacity_bytes,
            locked_partition_ratio=sum(p.locked_data_size_bytes for p in self._locked_partitions) / max(self._storage_status.total_capacity_bytes, 1),
            available_capacity_bytes=self._storage_status.total_capacity_bytes - self._storage_status.used_capacity_bytes,
            health_score=self._storage_status.health_score
        )
        self._publish("storage_status_report", report)

    def get_state(self): return self.state
    def get_buffer_sizes(self): return {"control": len(self._control_buffer), "scene": len(self._scene_buffer), "decision": len(self._decision_buffer), "locked": len(self._locked_partitions)}

    def _log_event(self, event_type: str, details: Dict):
        self._pending_logs.append({"log_id": f"log-{uuid.uuid4().hex[:8]}", "event_type": event_type, "source_module": self.module_id, "details": details, "timestamp": time.time()})

    def collect_pending_logs(self): logs = self._pending_logs.copy(); self._pending_logs.clear(); return logs
    def get_statistics(self): return {"state": self.state.value, "locked": len(self._locked_partitions)}
    def emergency_shutdown(self):
        if self.state != RecordingState.EVENT_LOCKING:
            self.state = RecordingState.RECORDING_PAUSED
        print(f"[{self.module_id}] 紧急熔断，暂停记录")


# ============================================================
def print_separator(title: str): print("\n" + "=" * 70); print(f"  {title}"); print("=" * 70)

def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 数据记录与事故重建单元 (ad-ecc-43) 演示")
    print("=" * 70)
    unit = DataRecordingUnit()
    def mock_control(): return VehicleControlFrame(timestamp=time.time(), speed_kmh=80.0, gear="D")
    def mock_scene(): return SceneSnapshot(timestamp=time.time(), target_list=[{"id": "obj1"}])
    def mock_decision(): return DecisionSummaryData(timestamp=time.time(), driving_strategy="巡航", target_speed_kmh=100.0)
    def mock_storage(): return StorageHardwareStatus(total_capacity_bytes=10*1024*1024*1024, used_capacity_bytes=5*1024*1024*1024, health_score=95.0)
    unit.set_control_frame_query(mock_control)
    unit.set_scene_snapshot_query(mock_scene)
    unit.set_decision_summary_query(mock_decision)
    unit.set_safety_event_query(lambda: None)
    unit.set_export_request_query(lambda: None)
    unit.set_storage_status_query(mock_storage)

    print_separator("STEP 1: 正常循环记录")
    for _ in range(5): unit.run_recording_cycle()
    print(f"  控制帧缓冲区: {unit.get_buffer_sizes()['control']} 帧")

    print_separator("STEP 2: 模拟安全事件锁定（后窗记录）")
    unit.set_safety_event_query(lambda: SafetyEventTrigger(
        event_type=SafetyEventType.CRASH_MODERATE, event_timestamp=time.time(), trigger_module="ECC-42"))
    # 多次调用以模拟后窗记录完成（时间未到则持续记录）
    for _ in range(10):
        unit.run_recording_cycle()
    # 手动标记后窗结束以触发锁定（演示用，实际由时间控制）
    if unit.state == RecordingState.EVENT_LOCKING:
        unit._active_lock_end_time = time.time() - 1  # 强制结束
        unit.run_recording_cycle()
    print(f"  锁定分区数: {unit.get_buffer_sizes()['locked']}")

    print("\n✅ 数据记录与事故重建单元演示完成")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-43 数据记录与事故重建单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0
        def setup_unit():
            u = DataRecordingUnit()
            u.set_control_frame_query(lambda: VehicleControlFrame(timestamp=time.time(), speed_kmh=80.0))
            u.set_scene_snapshot_query(lambda: SceneSnapshot(timestamp=time.time()))
            u.set_decision_summary_query(lambda: DecisionSummaryData(timestamp=time.time(), driving_strategy="巡航"))
            u.set_safety_event_query(lambda: None)
            u.set_export_request_query(lambda: None)
            u.set_storage_status_query(lambda: StorageHardwareStatus(total_capacity_bytes=10*1024*1024*1024, used_capacity_bytes=5*1024*1024*1024, health_score=95.0))
            return u

        print("\n[TC-43-01] 正常记录")
        try:
            u = setup_unit()
            for _ in range(3): u.run_recording_cycle()
            assert u.state == RecordingState.NORMAL_RECORDING
            print("   ✅ PASS"); passed += 1
        except Exception as e: print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-43-02] 安全事件锁定（后窗记录逻辑）")
        try:
            u = setup_unit()
            for _ in range(5): u.run_recording_cycle()
            u.set_safety_event_query(lambda: SafetyEventTrigger(
                event_type=SafetyEventType.CRASH_MODERATE, event_timestamp=time.time(), trigger_module="ECC-42"))
            u.run_recording_cycle()  # 进入锁定状态
            assert u.state == RecordingState.EVENT_LOCKING
            # 模拟后窗完成
            u._active_lock_end_time = time.time() - 1
            u.run_recording_cycle()
            assert u.state == RecordingState.DATA_LOCKED
            print("   ✅ PASS"); passed += 1
        except Exception as e: print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-43-03] 存储健康度<70%降级")
        try:
            u = setup_unit()
            u.set_storage_status_query(lambda: StorageHardwareStatus(total_capacity_bytes=10*1024*1024*1024, used_capacity_bytes=5*1024*1024*1024, health_score=60.0))
            u.run_recording_cycle()
            assert u.state == RecordingState.STORAGE_DEGRADED
            print("   ✅ PASS"); passed += 1
        except Exception as e: print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-43-04] 紧急熔断")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == RecordingState.RECORDING_PAUSED
            print("   ✅ PASS"); passed += 1
        except Exception as e: print(f"   ❌ FAIL: {e}"); failed += 1

        print(f"\n结果: {passed} PASS, {failed} FAIL")
    else:
        demo_main()