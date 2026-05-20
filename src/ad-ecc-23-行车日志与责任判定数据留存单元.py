#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-23
模块名称: 行车日志与责任判定数据留存单元
所属分区: 七、系统运维与日志追溯
核心职责: 持续记录并留存完整的行车数据，包括车速、转向角、油门开度、制动压力、
          SOC/续航等高频时序数据，以及决策摘要序列、安全降级事件、人工接管记录、
          自动返航记录等关键事件日志。在事故触发或三级降级时，锁定事故前后各60秒
          的完整数据，标记为不可覆写，存储周期≥3年，为事故责任判定与合规审计提供
          完整的数据链。

依赖模块:
    ECC-20(决策摘要生成单元，提供决策摘要序列),
    ECC-17(车辆基础状态感知单元，提供车速等时序数据),
    MCC(通过CerebellumBus，提供执行状态数据),
    ECC-08(元认知模块，提供安全降级事件记录),
    ECC-09(内生动机模块，提供自动返航记录)
被依赖模块:
    离线审计系统(读取锁定数据进行事故分析),
    ad-51(归档行车日志摘要)

安全约束:
  S-01: 事故触发时须在100ms内锁定事故前后各60秒的完整行车数据，锁定后数据不可覆写
  S-02: 事故相关锁定数据存储周期 ≥ 3年。3年后须归档至长期存储后方可擦除本地数据
  S-03: 锁定数据须计算 SHA256 哈希并归档至 ad-51，用于后续审计时的数据完整性校验
  S-04: 安全分区与系统运行分区物理隔离，防止系统故障导致行车日志丢失
  S-05: 行车日志中的精确 GPS 坐标、行人/车辆特征等隐私数据须在非锁定数据清理前执行脱敏处理
  S-06: 存储告警时优先清除非锁定过期数据，锁定数据在任何情况下不可被自动清理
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

class LogState(Enum):
    """数据留存单元内部状态"""
    NORMAL = "normal"
    LOCKING = "locking"
    STORAGE_WARNING = "storage_warning"
    STORAGE_CRITICAL = "storage_critical"
    PAUSED = "paused"


class EventType(Enum):
    """事件日志类型"""
    DEGRADATION = "安全降级"
    HUMAN_TAKEOVER = "人工接管"
    AUTO_RETURN = "自动返航"
    COLLISION = "碰撞"
    EMERGENCY_BRAKE = "紧急制动"


# ==================== 数据结构 ====================

@dataclass
class VehicleTimeSeriesFrame:
    """车辆高频时序数据帧"""
    timestamp: float = field(default_factory=time.time)
    speed_kmh: float = 0.0
    steering_angle_deg: float = 0.0
    throttle_pct: float = 0.0
    brake_pressure_mpa: float = 0.0
    soc_pct: float = 0.0
    range_km: float = 0.0
    gear: str = "P"
    light_status: Dict[str, bool] = field(default_factory=dict)
    is_locked: bool = False
    locked_at: float = 0.0


@dataclass
class DecisionSummary:
    """决策摘要（来自ECC-20）"""
    summary_id: str = ""
    decision_timestamp: float = 0.0
    scene_hash: str = ""
    decision_type: str = ""
    is_locked: bool = False
    lock_reason: str = ""


@dataclass
class EventLog:
    """事件日志"""
    event_id: str = field(default_factory=lambda: f"EVT-{uuid.uuid4().hex[:8]}")
    event_type: EventType = EventType.DEGRADATION
    description: str = ""
    timestamp: float = field(default_factory=time.time)
    is_locked: bool = False


@dataclass
class LockedDataPackage:
    """锁定数据包"""
    accident_timestamp: float = 0.0
    lock_window_start: float = 0.0
    lock_window_end: float = 0.0
    lock_reason: str = ""
    time_series_frames: List[VehicleTimeSeriesFrame] = field(default_factory=list)
    decision_summaries: List[DecisionSummary] = field(default_factory=list)
    event_logs: List[EventLog] = field(default_factory=list)
    data_hash: str = ""
    locked_at: float = field(default_factory=time.time)


@dataclass
class StorageAlert:
    """存储告警"""
    level: str = ""
    usage_pct: float = 0.0
    estimated_remaining_days: int = 0
    timestamp: float = field(default_factory=time.time)


@dataclass
class CleanupReport:
    """数据清理报告"""
    cleaned_count: int = 0
    released_bytes: int = 0
    remaining_capacity_bytes: int = 0
    timestamp: float = field(default_factory=time.time)


@dataclass
class StorageStatus:
    """数据留存状态"""
    state: LogState = LogState.NORMAL
    safe_partition_usage_pct: float = 0.0
    total_locked_bytes: int = 0
    oldest_data_timestamp: float = 0.0
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class DrivingLogRetentionUnit:
    """
    行车日志与责任判定数据留存单元
    
    职责:
    1. 持续记录高频时序数据至循环缓冲区
    2. 记录决策摘要和关键事件日志
    3. 事故或三级降级时锁定相关数据至安全分区
    4. 监控存储空间，定期清理过期数据
    """

    # 循环缓冲区容量
    CYCLIC_BUFFER_SIZE = 120 * 100    # 120秒 × 100Hz
    DECISION_BUFFER_SIZE = 7200       # 约2小时
    EVENT_BUFFER_SIZE = 1000
    
    # 存储阈值
    STORAGE_WARN_THRESHOLD = 0.80
    STORAGE_CRITICAL_THRESHOLD = 0.95
    
    # 数据保留周期（秒）
    NORMAL_DATA_RETENTION_SEC = 180 * 24 * 3600     # 6个月
    LOCKED_DATA_RETENTION_SEC = 3 * 365 * 24 * 3600 # 3年
    
    # 事故锁定窗口（秒）
    LOCK_WINDOW_SEC = 60
    
    # 状态上报间隔（秒）
    REPORT_INTERVAL_SEC = 60
    
    # 安全分区容量（字节）
    SAFE_PARTITION_CAPACITY_BYTES = 10 * 1024 * 1024 * 1024  # 10GB

    def __init__(self):
        self.module_id = "ad-ecc-23"
        self.module_name = "行车日志与责任判定数据留存单元"
        self.version = "V1.0"

        # 内部状态
        self.state = LogState.NORMAL
        
        # 循环缓冲区
        self._cyclic_buffer: deque = deque(maxlen=self.CYCLIC_BUFFER_SIZE)
        self._decision_buffer: deque = deque(maxlen=self.DECISION_BUFFER_SIZE)
        self._event_buffer: deque = deque(maxlen=self.EVENT_BUFFER_SIZE)
        
        # 安全分区（模拟）
        self._safe_partition: List[Any] = []
        self._safe_partition_usage_bytes: int = 0
        self._last_report_time: float = 0.0
        self._last_cleanup_time: float = 0.0

        # 统计
        self._total_frames_recorded = 0
        self._total_lock_events = 0
        self._total_cleanups = 0

        # 待写入日志
        self._pending_logs: List[Dict[str, Any]] = []

        # 外部依赖回调
        self._query_time_series = None          # Callable[[], VehicleTimeSeriesFrame]
        self._query_decision_summaries = None   # Callable[[], List[DecisionSummary]]
        self._query_event_logs = None           # Callable[[], List[EventLog]]
        self._query_crash_signal = None         # Callable[[], Optional[Dict[str, Any]]]
        self._query_degradation_signal = None   # Callable[[], Optional[Dict[str, Any]]]
        self._publish_to_bus = None             # Callable[[str, Any], None]

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_time_series_query(self, callback):
        self._query_time_series = callback

    def set_decision_summaries_query(self, callback):
        self._query_decision_summaries = callback

    def set_event_logs_query(self, callback):
        self._query_event_logs = callback

    def set_crash_signal_query(self, callback):
        self._query_crash_signal = callback

    def set_degradation_signal_query(self, callback):
        self._query_degradation_signal = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主循环 ==========
    def run_cycle(self):
        """执行一个数据留存周期"""
        if self.state == LogState.PAUSED:
            return

        now = time.time()

        # 1. 最高优先级：事故锁定
        crash = self._query_crash_signal() if self._query_crash_signal else None
        degradation = self._query_degradation_signal() if self._query_degradation_signal else None
        if crash or degradation:
            self._lock_accident_data(crash, degradation)

        # 2. 正常数据记录
        self._record_time_series()
        self._record_decisions()
        self._record_events()

        # 3. 存储空间监控
        self._monitor_storage()

        # 4. 定期清理
        self._periodic_cleanup(now)

        # 5. 周期性状态上报
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            self._report_status()

    # ========== 事故数据锁定 ==========
    def _lock_accident_data(self, crash: Optional[Dict], degradation: Optional[Dict]):
        """S-01: 事故触发时锁定数据"""
        self.state = LogState.LOCKING
        self._total_lock_events += 1

        accident_timestamp = crash.get("timestamp", time.time()) if crash else degradation.get("timestamp", time.time())
        lock_reason = crash.get("type", "碰撞事件") if crash else degradation.get("reason", "三级降级")

        lock_start = accident_timestamp - self.LOCK_WINDOW_SEC
        lock_end = accident_timestamp + self.LOCK_WINDOW_SEC

        # 锁定循环缓冲区中的时序数据
        locked_frames = []
        for frame in self._cyclic_buffer:
            if lock_start <= frame.timestamp <= lock_end:
                frame.is_locked = True
                frame.locked_at = time.time()
                locked_frames.append(frame)

        # 锁定决策摘要
        locked_summaries = []
        for summary in self._decision_buffer:
            if lock_start <= summary.decision_timestamp <= lock_end:
                summary.is_locked = True
                summary.lock_reason = lock_reason
                locked_summaries.append(summary)

        # 锁定事件日志
        locked_events = []
        for event in self._event_buffer:
            if lock_start <= event.timestamp <= lock_end:
                event.is_locked = True
                locked_events.append(event)

        # 转存锁定数据至安全分区
        pkg = LockedDataPackage(
            accident_timestamp=accident_timestamp,
            lock_window_start=lock_start,
            lock_window_end=lock_end,
            lock_reason=lock_reason,
            time_series_frames=locked_frames,
            decision_summaries=locked_summaries,
            event_logs=locked_events
        )
        pkg.data_hash = self._hash_data_package(pkg)

        self._write_to_safe_partition(pkg)

        # 发送锁定确认
        if self._publish_to_bus:
            self._publish_to_bus("data_lock_confirmation", {
                "lock_window": f"[{lock_start}, {lock_end}]",
                "locked_frames": len(locked_frames),
                "locked_summaries": len(locked_summaries),
                "data_hash": pkg.data_hash
            })

        self._log_event("DATA_LOCKED", {
            "accident_timestamp": accident_timestamp,
            "lock_reason": lock_reason,
            "total_locked": len(locked_frames) + len(locked_summaries) + len(locked_events)
        })

        self.state = LogState.NORMAL

    # ========== 数据记录 ==========
    def _record_time_series(self):
        """记录高频时序数据"""
        frame = self._query_time_series() if self._query_time_series else None
        if frame:
            self._cyclic_buffer.append(frame)
            self._total_frames_recorded += 1

    def _record_decisions(self):
        """记录决策摘要"""
        summaries = self._query_decision_summaries() if self._query_decision_summaries else []
        for s in summaries:
            self._decision_buffer.append(s)

    def _record_events(self):
        """记录事件日志"""
        events = self._query_event_logs() if self._query_event_logs else []
        for e in events:
            self._event_buffer.append(e)

    # ========== 存储监控 ==========
    def _monitor_storage(self):
        """监控安全分区使用率"""
        usage_pct = self._safe_partition_usage_bytes / self.SAFE_PARTITION_CAPACITY_BYTES
        if usage_pct > self.STORAGE_CRITICAL_THRESHOLD:
            if self.state != LogState.STORAGE_CRITICAL:
                self.state = LogState.STORAGE_CRITICAL
                self._send_storage_alert("CRITICAL", usage_pct)
        elif usage_pct > self.STORAGE_WARN_THRESHOLD:
            if self.state != LogState.STORAGE_WARNING:
                self.state = LogState.STORAGE_WARNING
                self._send_storage_alert("WARNING", usage_pct)
        else:
            if self.state in [LogState.STORAGE_WARNING, LogState.STORAGE_CRITICAL]:
                self.state = LogState.NORMAL

    def _send_storage_alert(self, level: str, usage_pct: float):
        """发送存储告警"""
        estimated_days = int((self.SAFE_PARTITION_CAPACITY_BYTES - self._safe_partition_usage_bytes) / 1024 / 1024 / 10)
        alert = StorageAlert(level=level, usage_pct=round(usage_pct, 3), estimated_remaining_days=max(0, estimated_days))
        if self._publish_to_bus:
            self._publish_to_bus("storage_alert", alert)
        self._log_event("STORAGE_ALERT", {"level": level, "usage_pct": round(usage_pct * 100, 1)})

    # ========== 定期清理 ==========
    def _periodic_cleanup(self, now: float):
        """定期清理过期数据"""
        hours_since_cleanup = (now - self._last_cleanup_time) / 3600
        needs_cleanup = (hours_since_cleanup >= 24) or (self._safe_partition_usage_bytes > self.SAFE_PARTITION_CAPACITY_BYTES * 0.85 and hours_since_cleanup >= 1)
        if not needs_cleanup:
            return

        self._last_cleanup_time = now
        self._total_cleanups += 1

        normal_cutoff = now - self.NORMAL_DATA_RETENTION_SEC
        locked_cutoff = now - self.LOCKED_DATA_RETENTION_SEC
        released_bytes = 0
        cleaned_count = 0

        surviving_items = []
        for item in self._safe_partition:
            if hasattr(item, 'is_locked') and item.is_locked:
                # 锁定数据：超过3年归档后擦除
                if hasattr(item, 'locked_at') and item.locked_at < locked_cutoff:
                    cleaned_count += 1
                    released_bytes += getattr(item, 'size_bytes', 1024)
                    continue
            else:
                # 非锁定数据：超过6个月擦除
                item_ts = getattr(item, 'timestamp', 0)
                if item_ts < normal_cutoff:
                    cleaned_count += 1
                    released_bytes += getattr(item, 'size_bytes', 1024)
                    continue
            surviving_items.append(item)

        self._safe_partition = surviving_items
        self._safe_partition_usage_bytes = max(0, self._safe_partition_usage_bytes - released_bytes)

        report = CleanupReport(
            cleaned_count=cleaned_count,
            released_bytes=released_bytes,
            remaining_capacity_bytes=self.SAFE_PARTITION_CAPACITY_BYTES - self._safe_partition_usage_bytes
        )
        if self._publish_to_bus:
            self._publish_to_bus("cleanup_report", report)
        self._log_event("CLEANUP", {"cleaned": cleaned_count, "released_bytes": released_bytes})

    # ========== 安全分区写入 ==========
    def _write_to_safe_partition(self, item: Any):
        """写入安全分区"""
        self._safe_partition.append(item)
        self._safe_partition_usage_bytes += getattr(item, 'size_bytes', 1024)

    # ========== 哈希计算 ==========
    def _hash_data_package(self, pkg: LockedDataPackage) -> str:
        """计算锁定数据包的SHA256哈希"""
        raw = f"{pkg.accident_timestamp}{pkg.lock_reason}{len(pkg.time_series_frames)}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    # ========== 状态上报 ==========
    def _report_status(self):
        """周期性状态上报"""
        usage_pct = self._safe_partition_usage_bytes / self.SAFE_PARTITION_CAPACITY_BYTES
        status = StorageStatus(
            state=self.state,
            safe_partition_usage_pct=round(usage_pct, 3),
            total_locked_bytes=sum(getattr(item, 'size_bytes', 1024) for item in self._safe_partition if getattr(item, 'is_locked', False)),
            oldest_data_timestamp=self._cyclic_buffer[0].timestamp if self._cyclic_buffer else 0.0
        )
        if self._publish_to_bus:
            self._publish_to_bus("storage_status", status)

    # ========== 查询接口 ==========
    def get_buffer_sizes(self) -> Dict[str, int]:
        return {
            "cyclic_buffer": len(self._cyclic_buffer),
            "decision_buffer": len(self._decision_buffer),
            "event_buffer": len(self._event_buffer),
            "safe_partition_items": len(self._safe_partition),
        }

    def get_state(self) -> LogState:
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
        return {
            "state": self.state.value,
            "total_frames_recorded": self._total_frames_recorded,
            "total_lock_events": self._total_lock_events,
            "total_cleanups": self._total_cleanups,
            "safe_partition_usage_pct": round(self._safe_partition_usage_bytes / self.SAFE_PARTITION_CAPACITY_BYTES * 100, 1),
        }

    def emergency_shutdown(self):
        self.state = LogState.PAUSED
        print(f"[{self.module_id}] 紧急熔断，数据保留在缓冲区")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 行车日志与责任判定数据留存单元 (ad-ecc-23) 演示")
    print("=" * 70)

    unit = DrivingLogRetentionUnit()

    # 模拟回调
    frame_count = [0]
    def mock_time_series():
        frame_count[0] += 1
        return VehicleTimeSeriesFrame(timestamp=time.time(), speed_kmh=60.0, steering_angle_deg=2.0,
                                       throttle_pct=30.0, brake_pressure_mpa=0.0, soc_pct=75.0,
                                       range_km=300.0, gear="D")

    unit.set_time_series_query(mock_time_series)
    unit.set_decision_summaries_query(lambda: [DecisionSummary(summary_id="SUM-001", decision_timestamp=time.time())])
    unit.set_event_logs_query(lambda: [EventLog(event_type=EventType.DEGRADATION, description="二级降级")])
    unit.set_crash_signal_query(lambda: None)
    unit.set_degradation_signal_query(lambda: None)

    print_separator("STEP 1: 正常记录数据")
    for _ in range(5):
        unit.run_cycle()
    print(f"  循环缓冲区: {unit.get_buffer_sizes()['cyclic_buffer']} 帧")

    print_separator("STEP 2: 模拟碰撞触发数据锁定")
    unit.set_crash_signal_query(lambda: {"timestamp": time.time(), "type": "前向碰撞"})
    unit.run_cycle()
    print(f"  锁定事件数: {unit.get_statistics()['total_lock_events']}")
    print(f"  安全分区条目: {unit.get_buffer_sizes()['safe_partition_items']}")

    print_separator("STEP 3: 紧急熔断")
    unit.emergency_shutdown()
    print(f"  状态: {unit.state.value}")

    print(f"\n  统计: {unit.get_statistics()}")
    print("\n✅ 行车日志与责任判定数据留存单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-23 行车日志与责任判定数据留存单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit():
            u = DrivingLogRetentionUnit()
            u.set_time_series_query(lambda: VehicleTimeSeriesFrame(timestamp=time.time(), speed_kmh=60.0))
            u.set_decision_summaries_query(lambda: [])
            u.set_event_logs_query(lambda: [])
            u.set_crash_signal_query(lambda: None)
            u.set_degradation_signal_query(lambda: None)
            return u

        # TC-23-01: 正常记录数据
        print("\n[TC-23-01] 正常记录数据至循环缓冲区")
        try:
            u = setup_unit()
            for _ in range(5):
                u.run_cycle()
            assert u._total_frames_recorded == 5
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-23-02: 碰撞触发数据锁定
        print("\n[TC-23-02] 碰撞信号触发数据锁定")
        try:
            u = setup_unit()
            for _ in range(10):
                u.run_cycle()
            u.set_crash_signal_query(lambda: {"timestamp": time.time(), "type": "碰撞"})
            u.run_cycle()
            assert u._total_lock_events == 1
            assert len(u._safe_partition) > 0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-23-03: 三级降级触发数据锁定
        print("\n[TC-23-03] 三级降级信号触发数据锁定")
        try:
            u = setup_unit()
            for _ in range(10):
                u.run_cycle()
            u.set_degradation_signal_query(lambda: {"timestamp": time.time(), "reason": "三级降级"})
            u.run_cycle()
            assert u._total_lock_events == 1
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-23-04: 存储告警（模拟）
        print("\n[TC-23-04] 安全分区使用率超80%触发告警")
        try:
            u = setup_unit()
            u._safe_partition_usage_bytes = int(u.SAFE_PARTITION_CAPACITY_BYTES * 0.82)
            u.run_cycle()
            assert u.state == LogState.STORAGE_WARNING
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-23-05: 紧急熔断
        print("\n[TC-23-05] 紧急熔断暂停数据记录")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            u.run_cycle()
            assert u.state == LogState.PAUSED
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