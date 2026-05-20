#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-21
模块名称: 冷启动全车自检编排单元
所属分区: 七、系统运维与日志追溯
核心职责: 系统上电时按自检清单逐项执行全车关键系统自检，管控启动流程。自检涵盖计算
          单元、通信总线、全部传感器、转向/制动/动力执行系统、能源电池、胎压、灯光
          及车载辅助设备。自检全部通过后系统方可进入就绪状态，任一关键模块自检失败
          则禁止启动自动驾驶。

依赖模块:
    ECC-17(车辆基础状态感知单元，提供各 ECU 自检结果),
    ECC-19(故障分级判定单元，提供故障等级),
    ECC-12(资源调度模块，接收自检报告与就绪确认)
被依赖模块:
    ECC-12(消费自检报告并广播系统就绪状态),
    中控屏(显示自检进度与结果)

安全约束:
  S-01: 全车自检未全部通过前，系统不得进入就绪状态，不得启动任何驾驶模式
  S-02: 致命故障项（计算单元、通信总线双故障、转向、制动、动力）自检失败时，无条件禁止启动自动驾驶
  S-03: L4 级致命故障须同时禁止启动人工驾驶模式
  S-04: 具备冗余备份的部件，主件故障但备份正常时允许降级启动，须明确标记降级状态
  S-05: 自检超时未完成的检查项目，须保守视为失败，不可假设为通过
  S-06: 自检全流程数据须归档至 ad-51，存储周期 ≥ 6个月
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class CheckState(Enum):
    WAIT_POWER = "wait_power"
    CHECKING = "checking"
    EVALUATING = "evaluating"
    READY = "ready"
    FAILED = "failed"
    PAUSED = "paused"


class CheckResult(Enum):
    PASS = "pass"
    FAIL = "fail"
    DEGRADED_PASS = "degraded_pass"
    TIMEOUT = "timeout"


class CheckCategory(Enum):
    CRITICAL = "critical"
    REDUNDANT = "redundant"
    NON_CRITICAL = "non_critical"


# ==================== 数据结构 ====================

@dataclass
class CheckItem:
    name: str = ""
    category: CheckCategory = CheckCategory.NON_CRITICAL
    has_backup: bool = False
    l4_critical: bool = False


@dataclass
class CheckItemResult:
    item: Optional[CheckItem] = None
    result: CheckResult = CheckResult.PASS
    detail: str = ""
    elapsed_ms: float = 0.0


@dataclass
class SelfCheckReport:
    total_items: int = 0
    pass_count: int = 0
    fail_count: int = 0
    degraded_count: int = 0
    timeout_count: int = 0
    items: List[CheckItemResult] = field(default_factory=list)
    failed_critical: List[str] = field(default_factory=list)
    degraded_items: List[str] = field(default_factory=list)
    overall_result: CheckResult = CheckResult.PASS
    can_start_autonomous: bool = False
    can_start_manual: bool = True
    check_duration_ms: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class ReadyConfirmation:
    is_ready: bool = False
    pass_rate: float = 0.0
    degradation_mark: str = "全功能正常"
    degraded_components: List[str] = field(default_factory=list)


@dataclass
class ProhibitNotification:
    reason: str = ""
    failed_components: List[str] = field(default_factory=list)
    suggest_maintenance: List[str] = field(default_factory=list)
    prohibit_manual: bool = False
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class ColdStartSelfCheckUnit:

    MAX_CHECK_WAIT_SEC = 10.0
    REPORT_INTERVAL_SEC = 1.0

    def __init__(self):
        self.module_id = "ad-ecc-21"
        self.module_name = "冷启动全车自检编排单元"
        self.version = "V1.0"

        self.state = CheckState.WAIT_POWER
        self._check_start_time: float = 0.0
        self._last_report_time: float = 0.0
        self._collected_results: Dict[str, CheckItemResult] = {}
        self._report: Optional[SelfCheckReport] = None

        self._checklist = self._build_checklist()

        self._total_checks = 0
        self._total_failures = 0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_ecu_status = None
        self._query_sensor_status = None
        self._query_fault_level = None
        self._query_power_signal = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    def _build_checklist(self) -> List[CheckItem]:
        return [
            CheckItem("计算单元", CheckCategory.CRITICAL, False, False),
            CheckItem("通信总线", CheckCategory.CRITICAL, True, False),
            CheckItem("摄像头", CheckCategory.REDUNDANT, True, False),
            CheckItem("毫米波雷达", CheckCategory.REDUNDANT, True, False),
            CheckItem("激光雷达", CheckCategory.NON_CRITICAL, False, False),
            CheckItem("超声波传感器", CheckCategory.NON_CRITICAL, True, False),
            CheckItem("IMU", CheckCategory.CRITICAL, True, False),
            CheckItem("GPS", CheckCategory.NON_CRITICAL, False, False),
            CheckItem("转向系统", CheckCategory.CRITICAL, False, True),
            CheckItem("制动系统", CheckCategory.CRITICAL, False, True),
            CheckItem("动力系统", CheckCategory.CRITICAL, False, True),
            CheckItem("电池BMS", CheckCategory.CRITICAL, False, False),
            CheckItem("胎压", CheckCategory.NON_CRITICAL, False, False),
            CheckItem("灯光系统", CheckCategory.REDUNDANT, True, False),
            CheckItem("辅助设备", CheckCategory.NON_CRITICAL, False, False),
        ]

    # ========== 回调注入 ==========
    def set_ecu_status_query(self, callback):
        self._query_ecu_status = callback

    def set_sensor_status_query(self, callback):
        self._query_sensor_status = callback

    def set_fault_level_query(self, callback):
        self._query_fault_level = callback

    def set_power_signal_query(self, callback):
        self._query_power_signal = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主自检循环 ==========
    def run_check_cycle(self) -> Optional[SelfCheckReport]:
        if self.state == CheckState.WAIT_POWER:
            if self._query_power_signal and self._query_power_signal():
                self.state = CheckState.CHECKING
                self._check_start_time = time.time()
                self._collected_results = {}
                self._total_checks += 1
                if self._publish_to_bus:
                    self._publish_to_bus("check_progress", {"status": "正在执行全车自检…"})
            else:
                return None

        if self.state != CheckState.CHECKING:
            return self._report

        now = time.time()
        elapsed = now - self._check_start_time

        ecu_data = self._query_ecu_status() if self._query_ecu_status else {}
        sensor_data = self._query_sensor_status() if self._query_sensor_status else {}
        fault_data = self._query_fault_level() if self._query_fault_level else None

        self._collect_ecu_results(ecu_data)
        self._collect_sensor_results(sensor_data)
        self._apply_fault_level_overrides(fault_data)

        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            progress = len(self._collected_results) / len(self._checklist) * 100
            if self._publish_to_bus:
                self._publish_to_bus("check_progress", {
                    "progress_pct": round(progress, 1),
                    "checked": len(self._collected_results),
                    "total": len(self._checklist)
                })

        all_done = len(self._collected_results) >= len(self._checklist)
        is_timeout = elapsed > self.MAX_CHECK_WAIT_SEC

        if all_done or is_timeout:
            self._handle_unchecked_items(is_timeout)
            self.state = CheckState.EVALUATING
            return self._evaluate_results(elapsed)

        return None

    def _collect_ecu_results(self, ecu_data: Dict[str, Any]):
        ecu_mapping = {
            "计算单元": "computing_unit",
            "通信总线": "communication_bus",
            "转向系统": "steering_system",
            "制动系统": "brake_system",
            "动力系统": "power_system",
            "电池BMS": "battery_bms",
            "胎压": "tire_pressure",
            "灯光系统": "lighting_system",
            "辅助设备": "aux_device",
        }
        for name, key in ecu_mapping.items():
            if name not in self._collected_results and key in ecu_data:
                item = self._find_check_item(name)
                if not item:
                    continue
                status = ecu_data[key]
                self._collected_results[name] = self._evaluate_single_item(item, status)

    def _collect_sensor_results(self, sensor_data: Dict[str, Any]):
        sensor_mapping = {
            "摄像头": "camera",
            "毫米波雷达": "radar",
            "激光雷达": "lidar",
            "超声波传感器": "ultrasonic",
            "IMU": "imu",
            "GPS": "gps",
        }
        for name, key in sensor_mapping.items():
            if name not in self._collected_results and key in sensor_data:
                item = self._find_check_item(name)
                if not item:
                    continue
                status = sensor_data[key]
                self._collected_results[name] = self._evaluate_single_item(item, status)

    def _apply_fault_level_overrides(self, fault_data: Optional[Any]):
        if fault_data is None:
            return
        fault_level = getattr(fault_data, 'level', None)
        if fault_level is None:
            fault_level = getattr(fault_data, 'value', None) if hasattr(fault_data, 'value') else None
        if fault_level is not None and fault_level >= 3:
            affected_components = getattr(fault_data, 'fault_components', [])
            if not affected_components:
                affected_components = [getattr(fault_data, 'code', 'unknown')]
            for comp in affected_components:
                for item in self._checklist:
                    if item.name in str(comp) or str(comp) in item.name:
                        if item.name in self._collected_results:
                            self._collected_results[item.name].result = CheckResult.FAIL
                            self._collected_results[item.name].detail = f"ECC-19故障等级{fault_level}: {getattr(fault_data, 'description', '')}"
                        break

    def _find_check_item(self, name: str) -> Optional[CheckItem]:
        for item in self._checklist:
            if item.name == name:
                return item
        return None

    def _evaluate_single_item(self, item: CheckItem, status: Dict[str, Any]) -> CheckItemResult:
        passed = status.get("passed", False)
        has_backup_ok = status.get("backup_passed", False)
        elapsed = status.get("elapsed_ms", 0.0)
        detail = status.get("detail", "")

        if passed:
            return CheckItemResult(item=item, result=CheckResult.PASS, detail=detail, elapsed_ms=elapsed)
        elif item.has_backup and has_backup_ok:
            return CheckItemResult(item=item, result=CheckResult.DEGRADED_PASS,
                                   detail=f"主件故障，备份正常: {detail}", elapsed_ms=elapsed)
        else:
            return CheckItemResult(item=item, result=CheckResult.FAIL, detail=detail, elapsed_ms=elapsed)

    def _handle_unchecked_items(self, is_timeout: bool):
        for item in self._checklist:
            if item.name not in self._collected_results:
                self._collected_results[item.name] = CheckItemResult(
                    item=item,
                    result=CheckResult.TIMEOUT if is_timeout else CheckResult.FAIL,
                    detail="超时未完成" if is_timeout else "未收到自检结果",
                    elapsed_ms=0.0
                )

    def _evaluate_results(self, elapsed: float) -> SelfCheckReport:
        self.state = CheckState.EVALUATING

        items = list(self._collected_results.values())
        pass_count = sum(1 for r in items if r.result == CheckResult.PASS)
        degraded_count = sum(1 for r in items if r.result == CheckResult.DEGRADED_PASS)
        fail_count = sum(1 for r in items if r.result == CheckResult.FAIL)
        timeout_count = sum(1 for r in items if r.result == CheckResult.TIMEOUT)

        failed_critical = [
            r.item.name for r in items
            if r.result in [CheckResult.FAIL, CheckResult.TIMEOUT]
            and r.item is not None and r.item.category == CheckCategory.CRITICAL
        ]
        degraded_items = [
            r.item.name for r in items
            if r.result == CheckResult.DEGRADED_PASS and r.item is not None
        ]

        can_start_auto = len(failed_critical) == 0
        can_start_manual = True
        for r in items:
            if r.item is not None and r.item.l4_critical and r.result in [CheckResult.FAIL, CheckResult.TIMEOUT]:
                can_start_manual = False
                can_start_auto = False
                break

        overall = CheckResult.PASS if can_start_auto else CheckResult.FAIL

        self._report = SelfCheckReport(
            total_items=len(self._checklist),
            pass_count=pass_count,
            fail_count=fail_count,
            degraded_count=degraded_count,
            timeout_count=timeout_count,
            items=items,
            failed_critical=failed_critical,
            degraded_items=degraded_items,
            overall_result=overall,
            can_start_autonomous=can_start_auto,
            can_start_manual=can_start_manual,
            check_duration_ms=round(elapsed * 1000, 1),
            timestamp=time.time()
        )

        if can_start_auto:
            self.state = CheckState.READY
            ready = ReadyConfirmation(
                is_ready=True,
                pass_rate=round((pass_count + degraded_count) / len(self._checklist), 3),
                degradation_mark="部分降级" if degraded_items else "全功能正常",
                degraded_components=degraded_items
            )
            if self._publish_to_bus:
                self._publish_to_bus("self_check_report", self._report)
                self._publish_to_bus("system_ready", ready)
            self._log_event("CHECK_PASSED", {"duration_ms": self._report.check_duration_ms})
        else:
            self.state = CheckState.FAILED
            self._total_failures += 1
            prohibit = ProhibitNotification(
                reason=f"关键部件自检失败: {', '.join(failed_critical)}",
                failed_components=failed_critical,
                suggest_maintenance=["请尽快维修"] if can_start_manual else ["请立即联系救援"],
                prohibit_manual=not can_start_manual
            )
            if self._publish_to_bus:
                self._publish_to_bus("self_check_report", self._report)
                self._publish_to_bus("auto_drive_prohibit", prohibit)
            self._log_event("CHECK_FAILED", {"failed_critical": failed_critical})

        return self._report

    # ========== 查询接口 ==========
    def get_report(self) -> Optional[SelfCheckReport]:
        return self._report

    def get_state(self) -> CheckState:
        return self.state

    def is_ready(self) -> bool:
        return self.state == CheckState.READY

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
            "total_checks": self._total_checks,
            "total_failures": self._total_failures,
            "is_ready": self.is_ready(),
        }

    def emergency_shutdown(self):
        self.state = CheckState.PAUSED
        print(f"[{self.module_id}] 紧急熔断，保留自检报告")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 冷启动全车自检编排单元 (ad-ecc-21) 演示")
    print("=" * 70)

    unit = ColdStartSelfCheckUnit()

    power_on = False
    def mock_power():
        nonlocal power_on
        return power_on
    unit.set_power_signal_query(mock_power)

    def mock_ecu():
        return {
            "computing_unit": {"passed": True, "elapsed_ms": 50},
            "communication_bus": {"passed": True, "elapsed_ms": 30},
            "steering_system": {"passed": True, "elapsed_ms": 80},
            "brake_system": {"passed": True, "elapsed_ms": 100},
            "power_system": {"passed": True, "elapsed_ms": 60},
            "battery_bms": {"passed": True, "elapsed_ms": 40},
            "tire_pressure": {"passed": True, "elapsed_ms": 20},
            "lighting_system": {"passed": True, "elapsed_ms": 15},
            "aux_device": {"passed": True, "elapsed_ms": 10},
        }
    unit.set_ecu_status_query(mock_ecu)

    def mock_sensor():
        return {
            "camera": {"passed": True, "elapsed_ms": 200},
            "radar": {"passed": True, "elapsed_ms": 150},
            "lidar": {"passed": True, "elapsed_ms": 120},
            "ultrasonic": {"passed": True, "elapsed_ms": 100},
            "imu": {"passed": True, "elapsed_ms": 50},
            "gps": {"passed": False, "detail": "卫星锁定数不足", "elapsed_ms": 500},
        }
    unit.set_sensor_status_query(mock_sensor)

    print_separator("STEP 1: 未上电，自检不启动")
    report = unit.run_check_cycle()
    print(f"  状态: {unit.state.value}, 报告: {'已生成' if report else '等待上电'}")

    print_separator("STEP 2: 上电后执行自检")
    power_on = True
    for _ in range(3):
        report = unit.run_check_cycle()
    if report:
        print(f"  自检结果: {report.overall_result.value}")
        print(f"  通过: {report.pass_count}, 降级: {report.degraded_count}, 失败: {report.fail_count}, 超时: {report.timeout_count}")
        print(f"  可启动自动驾驶: {report.can_start_autonomous}")
        print(f"  可启动人工驾驶: {report.can_start_manual}")
        print(f"  状态: {unit.state.value}")

    print_separator("STEP 3: 模拟计算单元故障")
    unit2 = ColdStartSelfCheckUnit()
    unit2.set_power_signal_query(lambda: True)
    unit2.set_ecu_status_query(lambda: {"computing_unit": {"passed": False, "detail": "内存自检失败"}})
    unit2.set_sensor_status_query(lambda: {})
    for _ in range(3):
        report2 = unit2.run_check_cycle()
    if report2:
        print(f"  自检结果: {report2.overall_result.value}")
        print(f"  失败关键项: {report2.failed_critical}")
        print(f"  可启动自动驾驶: {report2.can_start_autonomous}")

    print("\n✅ 冷启动全车自检编排单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-21 冷启动全车自检编排单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(power=True, ecu_ok=True, sensor_ok=True):
            u = ColdStartSelfCheckUnit()
            u.set_power_signal_query(lambda: power)
            if ecu_ok:
                u.set_ecu_status_query(lambda: {
                    "computing_unit": {"passed": True}, "communication_bus": {"passed": True},
                    "steering_system": {"passed": True}, "brake_system": {"passed": True},
                    "power_system": {"passed": True}, "battery_bms": {"passed": True},
                    "tire_pressure": {"passed": True}, "lighting_system": {"passed": True},
                    "aux_device": {"passed": True},
                })
            else:
                u.set_ecu_status_query(lambda: {"computing_unit": {"passed": False, "detail": "故障"}})
            if sensor_ok:
                u.set_sensor_status_query(lambda: {
                    "camera": {"passed": True}, "radar": {"passed": True},
                    "lidar": {"passed": True}, "ultrasonic": {"passed": True},
                    "imu": {"passed": True}, "gps": {"passed": True},
                })
            else:
                u.set_sensor_status_query(lambda: {})
            return u

        print("\n[TC-21-01] 全部自检通过，发送就绪信号")
        try:
            u = setup_unit()
            for _ in range(3):
                u.run_check_cycle()
            assert u.is_ready()
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-21-02] 计算单元故障，禁止启动")
        try:
            u = setup_unit(ecu_ok=False)
            for _ in range(3):
                u.run_check_cycle()
            assert not u.is_ready()
            assert u.get_report().can_start_autonomous == False
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-21-03] 单摄像头故障冗余正常，降级通过")
        try:
            u = setup_unit()
            u.set_sensor_status_query(lambda: {
                "camera": {"passed": False, "backup_passed": True, "detail": "主摄故障，备份正常"},
                "radar": {"passed": True}, "lidar": {"passed": True},
                "ultrasonic": {"passed": True}, "imu": {"passed": True}, "gps": {"passed": True},
            })
            for _ in range(3):
                u.run_check_cycle()
            assert u.is_ready()
            assert u.get_report().degraded_count >= 1
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-21-04] 制动系统故障，禁止任何驾驶模式")
        try:
            u = setup_unit()
            u.set_ecu_status_query(lambda: {
                "computing_unit": {"passed": True}, "communication_bus": {"passed": True},
                "steering_system": {"passed": True}, "brake_system": {"passed": False, "detail": "主缸无压力"},
                "power_system": {"passed": True}, "battery_bms": {"passed": True},
                "tire_pressure": {"passed": True}, "lighting_system": {"passed": True},
            })
            for _ in range(3):
                u.run_check_cycle()
            assert not u.is_ready()
            assert u.get_report().can_start_manual == False
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-21-05] GPS 不可用不禁止启动")
        try:
            u = setup_unit()
            u.set_sensor_status_query(lambda: {
                "camera": {"passed": True}, "radar": {"passed": True},
                "lidar": {"passed": True}, "ultrasonic": {"passed": True},
                "imu": {"passed": True}, "gps": {"passed": False, "detail": "无信号"},
            })
            for _ in range(3):
                u.run_check_cycle()
            assert u.is_ready()
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-21-06] 自检超时保守判定失败")
        try:
            u = setup_unit(sensor_ok=False)
            u.MAX_CHECK_WAIT_SEC = 0.0
            for _ in range(3):
                u.run_check_cycle()
            report = u.get_report()
            assert report is not None
            assert report.timeout_count > 0 or report.fail_count > 0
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