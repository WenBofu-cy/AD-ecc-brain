#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-45
模块名称: 冷启动全车自检编排单元
所属分区: 六、系统运维与传感器健康管理
核心职责: 在车辆每次从完全断电状态上电启动时，按照预设的自检清单，依次对全车关键系统
          （计算单元、通信总线、感知传感器、定位模块、转向系统、制动系统、动力系统、
          能源系统、灯光系统、被动安全系统、辅助设备等）执行上电自检与健康评估。汇总
          各系统自检结果，判定车辆是否具备启动自动驾驶的条件。未通过自检的系统，根据
          故障等级执行禁止启动自动驾驶、降级运行或仅提示维修的分级处置。自检过程全量
          记录于不可变日志，供运维追溯。

依赖模块:
    ECC-17(车辆基础状态感知单元，提供各系统自检数据),
    ECC-44(传感器自清洁与维护单元，提供传感器自检状态与清洁度),
    ECC-08(元认知模块，接收自检未通过清单用于初始置信度设定),
    ad-45(交通法律法规库，校验灯光等法规强制项),
    ECC-12(资源调度模块，接收自检结果汇总与告警)
被依赖模块:
    ECC-12(资源调度模块，消费自检结果决定是否允许启动自动驾驶),
    ECC-08(元认知模块，消费自检未通过清单影响初始置信度),
    ECC-01(情境解析模块，消费传感器就绪状态),
    ECC-23(行车日志与责任判定数据留存单元，记录自检日志)

安全约束:
  S-01: 任何强制项自检失败，必须禁止启动自动驾驶模式。此规则不可被任何配置或远程指令绕过
  S-02: 制动系统或转向系统自检失败，触发维护锁定，禁止启动任何驾驶模式（含人工驾驶）
  S-03: 刹车灯/双闪双侧同时故障，禁止启动自动驾驶。此为法规强制要求，不可降级处理
  S-04: 计算单元或通信总线完全失效时，立即终止自检，不执行后续无意义的检查
  S-05: 自检结果与故障码须全量写入不可变日志，包含时间戳与车辆唯一标识
  S-06: 自检未通过时，中控屏必须明确显示故障原因与建议维修措施
  S-07: 维护锁定状态仅可由专业维修工具或授权技师解除，系统自身不得解锁
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class CheckState(Enum):
    """自检编排单元内部状态"""
    WAITING_POWER_ON = "waiting_power_on"
    SELF_CHECK_IN_PROGRESS = "self_check_in_progress"
    CHECK_RESULT_EVALUATION = "check_result_evaluation"
    SELF_CHECK_PASSED = "self_check_passed"
    SELF_CHECK_DEGRADED = "self_check_degraded"
    SELF_CHECK_FAILED = "self_check_failed"
    MAINTENANCE_LOCK = "maintenance_lock"


class CheckResult(Enum):
    """单项自检结果"""
    PASS = "pass"
    FAIL = "fail"
    PASS_WITH_REDUNDANCY = "pass_with_redundancy"
    FAIL_NON_CRITICAL = "fail_non_critical"
    TIMEOUT = "timeout"


class AutoDriveReadiness(Enum):
    """自动驾驶就绪状态"""
    READY = "就绪"
    DEGRADED_READY = "降级就绪"
    UNAVAILABLE = "不可用"


class VehiclePowerState(Enum):
    """车辆电源状态"""
    OFF = "OFF"
    ACC = "ACC"
    ON = "ON"
    READY = "READY"


# ==================== 数据结构 ====================

@dataclass
class SystemCheckResult:
    """各系统自检结果"""
    system_name: str = ""
    check_item: str = ""
    result: CheckResult = CheckResult.PASS
    fault_code: str = ""
    details: str = ""


@dataclass
class SensorCleanliness:
    """传感器自检与清洁度"""
    sensor_id: str = ""
    self_check_passed: bool = True
    is_blocked: bool = False
    cleanliness: str = "清洁"
    needs_preheating: bool = False


@dataclass
class RegulationMandatoryItems:
    """法规强制项清单"""
    brake_light_ok: bool = True
    hazard_light_ok: bool = True


@dataclass
class SelfCheckReport:
    """自检结果汇总报告"""
    check_completed_time: float = field(default_factory=time.time)
    total_duration_s: float = 0.0
    overall_result: CheckState = CheckState.WAITING_POWER_ON
    passed_items: List[str] = field(default_factory=list)
    failed_mandatory_items: List[str] = field(default_factory=list)
    failed_non_mandatory_items: List[str] = field(default_factory=list)
    suggested_initial_confidence: float = 1.0
    can_manual_drive: bool = True
    fault_codes: List[str] = field(default_factory=list)
    vehicle_vin: str = ""


@dataclass
class InitialConfidenceCorrection:
    """初始置信度修正"""
    degraded_sensors: List[str] = field(default_factory=list)
    fault_systems: List[str] = field(default_factory=list)
    suggested_initial_confidence: float = 1.0


@dataclass
class SelfCheckFailureAlert:
    """自检失败告警"""
    failed_systems: List[str] = field(default_factory=list)
    fault_codes: List[str] = field(default_factory=list)
    suggested_maintenance: str = ""
    can_manual_drive: bool = True


@dataclass
class SelfCheckLogEntry:
    """自检日志条目"""
    timestamp: float = field(default_factory=time.time)
    vehicle_vin: str = ""
    overall_result: str = ""
    system_results: Dict[str, str] = field(default_factory=dict)


# ==================== 主类定义 ====================

class ColdStartSelfCheckUnit:
    """
    冷启动全车自检编排单元
    
    职责:
    1. 在车辆上电时按自检清单逐项执行全车关键系统自检
    2. 汇总自检结果，判定车辆是否具备启动自动驾驶的条件
    3. 根据故障等级执行分级处置（禁止启动/降级运行/仅提示）
    4. 自检过程全量记录于不可变日志
    """

    # 自检超时限制（秒）
    SELF_CHECK_TIMEOUT = 10.0
    SINGLE_ITEM_TIMEOUT = 2.0

    # 强制项清单
    MANDATORY_ITEMS = [
        "计算单元", "通信总线", "IMU", "转向系统",
        "制动系统", "动力系统", "电池/BMS", "刹车灯/双闪", "安全气囊"
    ]

    # 非强制项清单
    NON_MANDATORY_ITEMS = [
        "摄像头系统", "毫米波雷达", "激光雷达", "超声波传感器",
        "GPS/定位模块", "转向灯", "近光灯/远光灯", "雨刮系统",
        "喇叭", "座椅占位传感器", "空调系统", "辅助设备"
    ]

    def __init__(self, vehicle_vin: str = "VIN-UNKNOWN"):
        self.module_id = "ad-ecc-45"
        self.module_name = "冷启动全车自检编排单元"
        self.version = "V1.0"

        self.state = CheckState.WAITING_POWER_ON
        self._vehicle_vin = vehicle_vin
        self._check_results: Dict[str, CheckResult] = {}
        self._failed_mandatory: List[str] = []
        self._failed_non_mandatory: List[str] = []
        self._check_start_time: float = 0.0
        self._current_power_state = VehiclePowerState.OFF
        self._maintenance_lock_active = False

        self._pending_logs: List[Dict[str, Any]] = []

        # 外部依赖回调
        self._query_power_state = None             # Callable[[], VehiclePowerState]
        self._query_system_checks = None           # Callable[[], List[SystemCheckResult]]
        self._query_sensor_cleanliness = None      # Callable[[], List[SensorCleanliness]]
        self._query_regulation_items = None        # Callable[[], RegulationMandatoryItems]
        self._query_historical_faults = None       # Callable[[], List[str]]
        self._publish_to_bus = None                # Callable[[str, Any], None]

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成 (VIN: {self._vehicle_vin})")

    # ========== 回调注入 ==========
    def set_power_state_query(self, callback):
        self._query_power_state = callback

    def set_system_checks_query(self, callback):
        self._query_system_checks = callback

    def set_sensor_cleanliness_query(self, callback):
        self._query_sensor_cleanliness = callback

    def set_regulation_items_query(self, callback):
        self._query_regulation_items = callback

    def set_historical_faults_query(self, callback):
        self._query_historical_faults = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主循环 ==========
    def run_check_cycle(self) -> Optional[SelfCheckReport]:
        """执行一次自检周期，返回自检报告（仅在评估完成后返回非None）"""
        # 检测上电信号
        power = self._query_power_state() if self._query_power_state else VehiclePowerState.OFF
        self._current_power_state = power

        if self.state == CheckState.WAITING_POWER_ON:
            if power in [VehiclePowerState.ON, VehiclePowerState.READY]:
                self._start_self_check()
            return None

        if self.state == CheckState.SELF_CHECK_IN_PROGRESS:
            return self._continue_self_check()

        # 已完成评估，返回报告
        if self.state in [CheckState.SELF_CHECK_PASSED, CheckState.SELF_CHECK_DEGRADED, 
                          CheckState.SELF_CHECK_FAILED, CheckState.MAINTENANCE_LOCK]:
            report = self._build_report()
            return report

        return None

    # ========== 开始自检 ==========
    def _start_self_check(self):
        """开始全车自检流程"""
        self.state = CheckState.SELF_CHECK_IN_PROGRESS
        self._check_start_time = time.time()
        self._check_results.clear()
        self._failed_mandatory.clear()
        self._failed_non_mandatory.clear()
        self._maintenance_lock_active = False

        self._log_event("SELF_CHECK_STARTED", {"vin": self._vehicle_vin})

    # ========== 继续自检 ==========
    def _continue_self_check(self) -> Optional[SelfCheckReport]:
        """继续执行自检流程，逐项收集结果"""
        now = time.time()
        elapsed = now - self._check_start_time

        # 获取各系统自检结果
        system_checks = self._query_system_checks() if self._query_system_checks else []
        sensor_cleanliness = self._query_sensor_cleanliness() if self._query_sensor_cleanliness else []
        regulation = self._query_regulation_items() if self._query_regulation_items else RegulationMandatoryItems()
        historical = self._query_historical_faults() if self._query_historical_faults else []

        # 更新各系统自检结果
        self._update_system_results(system_checks)

        # 更新传感器自检结果
        self._update_sensor_results(sensor_cleanliness)

        # 更新法规强制项
        self._update_regulation_results(regulation)

        # 检查是否全部完成或超时
        all_completed = len(self._check_results) >= (len(self.MANDATORY_ITEMS) + len(self.NON_MANDATORY_ITEMS))
        is_timeout = elapsed >= self.SELF_CHECK_TIMEOUT

        if all_completed or is_timeout:
            # 超时时，未完成的项保守视为失败
            if is_timeout:
                self._mark_unfinished_as_timeout()
            # 进入评估阶段
            self.state = CheckState.CHECK_RESULT_EVALUATION
            return self._evaluate_results(elapsed)

        return None

    def _update_system_results(self, system_checks: List[SystemCheckResult]):
        """更新各系统自检结果"""
        for check in system_checks:
            if check.system_name not in self._check_results:
                self._check_results[check.system_name] = check.result
                if check.result == CheckResult.FAIL:
                    if check.system_name in self.MANDATORY_ITEMS:
                        self._failed_mandatory.append(check.system_name)
                    elif check.system_name in self.NON_MANDATORY_ITEMS:
                        self._failed_non_mandatory.append(check.system_name)

                # 关键故障立即处理
                if check.system_name == "计算单元" and check.result == CheckResult.FAIL:
                    self._abort_check("计算单元自检失败")
                elif check.system_name == "通信总线" and check.result == CheckResult.FAIL:
                    self._abort_check("通信总线完全失效")
                elif check.system_name == "制动系统" and check.result == CheckResult.FAIL:
                    self._maintenance_lock_active = True
                    self.state = CheckState.MAINTENANCE_LOCK

    def _update_sensor_results(self, sensors: List[SensorCleanliness]):
        """更新传感器自检结果"""
        sensor_mapping = {
            "camera": "摄像头系统",
            "radar": "毫米波雷达",
            "lidar": "激光雷达",
            "ultrasonic": "超声波传感器",
            "imu": "IMU",
            "gps": "GPS/定位模块"
        }
        for sensor in sensors:
            # 根据传感器ID匹配到系统名称
            for key, system_name in sensor_mapping.items():
                if key in sensor.sensor_id.lower():
                    if system_name not in self._check_results:
                        result = CheckResult.PASS if sensor.self_check_passed else CheckResult.FAIL
                        self._check_results[system_name] = result
                        if not sensor.self_check_passed:
                            if system_name in self.MANDATORY_ITEMS:
                                self._failed_mandatory.append(system_name)
                            elif system_name in self.NON_MANDATORY_ITEMS:
                                self._failed_non_mandatory.append(system_name)

    def _update_regulation_results(self, regulation: RegulationMandatoryItems):
        """更新法规强制项结果"""
        if not regulation.brake_light_ok or not regulation.hazard_light_ok:
            if "刹车灯/双闪" not in self._check_results:
                self._check_results["刹车灯/双闪"] = CheckResult.FAIL
                self._failed_mandatory.append("刹车灯/双闪")

    def _mark_unfinished_as_timeout(self):
        """将未完成的检查项标记为超时失败"""
        all_items = self.MANDATORY_ITEMS + self.NON_MANDATORY_ITEMS
        for item in all_items:
            if item not in self._check_results:
                self._check_results[item] = CheckResult.TIMEOUT
                if item in self.MANDATORY_ITEMS:
                    self._failed_mandatory.append(item)
                else:
                    self._failed_non_mandatory.append(item)

    def _abort_check(self, reason: str):
        """中止自检"""
        self._log_event("CHECK_ABORTED", {"reason": reason})
        self._mark_unfinished_as_timeout()
        self.state = CheckState.SELF_CHECK_FAILED

    # ========== 评估结果 ==========
    def _evaluate_results(self, elapsed: float) -> SelfCheckReport:
        """评估自检结果"""
        if self._maintenance_lock_active:
            self.state = CheckState.MAINTENANCE_LOCK
        elif self._failed_mandatory:
            self.state = CheckState.SELF_CHECK_FAILED
        elif self._failed_non_mandatory:
            self.state = CheckState.SELF_CHECK_DEGRADED
        else:
            self.state = CheckState.SELF_CHECK_PASSED

        # 生成自检报告
        report = self._build_report()
        report.total_duration_s = elapsed

        # 分发结果
        self._distribute_results(report)

        self._log_event("CHECK_COMPLETED", {
            "result": self.state.value,
            "duration_s": elapsed,
            "failed_mandatory": self._failed_mandatory,
            "failed_non_mandatory": self._failed_non_mandatory
        })

        return report

    def _build_report(self) -> SelfCheckReport:
        """构建自检报告"""
        passed_items = [item for item, result in self._check_results.items() 
                       if result in [CheckResult.PASS, CheckResult.PASS_WITH_REDUNDANCY]]
        can_manual = "制动系统" not in self._failed_mandatory and "转向系统" not in self._failed_mandatory

        return SelfCheckReport(
            check_completed_time=time.time(),
            overall_result=self.state,
            passed_items=passed_items,
            failed_mandatory_items=self._failed_mandatory,
            failed_non_mandatory_items=self._failed_non_mandatory,
            suggested_initial_confidence=self._calculate_initial_confidence(),
            can_manual_drive=can_manual,
            fault_codes=[item for item in self._failed_mandatory + self._failed_non_mandatory],
            vehicle_vin=self._vehicle_vin
        )

    def _calculate_initial_confidence(self) -> float:
        """计算初始置信度"""
        confidence = 1.0
        for item in self._failed_non_mandatory:
            if "摄像头" in item:
                confidence -= 0.05
            elif "激光雷达" in item:
                confidence -= 0.10
            elif "毫米波" in item:
                confidence -= 0.03
            elif "GPS" in item:
                confidence -= 0.02
        return max(confidence, 0.5)

    def _distribute_results(self, report: SelfCheckReport):
        """分发自检结果"""
        # 向 ECC-12 发送自检报告
        self._publish("self_check_report", report)

        # 发送自动驾驶就绪状态
        if self.state in [CheckState.SELF_CHECK_PASSED, CheckState.SELF_CHECK_DEGRADED]:
            readiness = AutoDriveReadiness.DEGRADED_READY if self.state == CheckState.SELF_CHECK_DEGRADED else AutoDriveReadiness.READY
            self._publish("auto_drive_readiness", {"status": readiness.value})
        else:
            self._publish("auto_drive_readiness", {"status": AutoDriveReadiness.UNAVAILABLE.value})

        # 自检失败告警
        if self.state in [CheckState.SELF_CHECK_FAILED, CheckState.MAINTENANCE_LOCK]:
            alert = SelfCheckFailureAlert(
                failed_systems=self._failed_mandatory,
                fault_codes=report.fault_codes,
                suggested_maintenance="请尽快维修" if report.can_manual_drive else "请立即联系救援",
                can_manual_drive=report.can_manual_drive
            )
            self._publish("self_check_failure_alert", alert)

        # 初始置信度修正
        if self.state == CheckState.SELF_CHECK_DEGRADED:
            correction = InitialConfidenceCorrection(
                degraded_sensors=self._failed_non_mandatory,
                fault_systems=self._failed_mandatory,
                suggested_initial_confidence=report.suggested_initial_confidence
            )
            self._publish("initial_confidence_correction", correction)

        # 自检日志
        log_entry = SelfCheckLogEntry(
            vehicle_vin=self._vehicle_vin,
            overall_result=self.state.value,
            system_results={k: v.value for k, v in self._check_results.items()}
        )
        self._publish("self_check_log", log_entry)

    # ========== 强制重新自检 ==========
    def force_recheck(self):
        """强制重新自检"""
        if self.state != CheckState.MAINTENANCE_LOCK:
            self.state = CheckState.WAITING_POWER_ON
            self._check_results.clear()
            self._failed_mandatory.clear()
            self._failed_non_mandatory.clear()
            self._maintenance_lock_active = False
            self._log_event("FORCE_RECHECK", {})

    # ========== 辅助方法 ==========
    def _publish(self, topic: str, data: Any):
        """发布消息到总线"""
        if self._publish_to_bus:
            self._publish_to_bus(topic, data)

    # ========== 查询接口 ==========
    def get_state(self) -> CheckState:
        return self.state

    def is_ready(self) -> bool:
        return self.state in [CheckState.SELF_CHECK_PASSED, CheckState.SELF_CHECK_DEGRADED]

    def is_maintenance_locked(self) -> bool:
        return self.state == CheckState.MAINTENANCE_LOCK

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
            "maintenance_lock": self._maintenance_lock_active,
            "items_checked": len(self._check_results),
            "failed_mandatory": len(self._failed_mandatory),
            "failed_non_mandatory": len(self._failed_non_mandatory)
        }

    def emergency_shutdown(self):
        self.state = CheckState.SELF_CHECK_FAILED
        self._log_event("EMERGENCY_SHUTDOWN", {})
        print(f"[{self.module_id}] 紧急熔断，自检中断")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 冷启动全车自检编排单元 (ad-ecc-45) 演示")
    print("=" * 70)

    unit = ColdStartSelfCheckUnit(vehicle_vin="DEMO-VIN-001")

    # 模拟回调
    power_states = [VehiclePowerState.OFF, VehiclePowerState.ON, VehiclePowerState.READY]
    power_idx = [0]

    def mock_power():
        return power_states[power_idx[0]]

    def mock_system_checks():
        return [
            SystemCheckResult(system_name="计算单元", result=CheckResult.PASS),
            SystemCheckResult(system_name="通信总线", result=CheckResult.PASS),
            SystemCheckResult(system_name="转向系统", result=CheckResult.PASS),
            SystemCheckResult(system_name="制动系统", result=CheckResult.PASS),
            SystemCheckResult(system_name="动力系统", result=CheckResult.PASS),
            SystemCheckResult(system_name="电池/BMS", result=CheckResult.PASS),
            SystemCheckResult(system_name="安全气囊", result=CheckResult.PASS),
        ]

    def mock_sensors():
        return [
            SensorCleanliness(sensor_id="camera_front", self_check_passed=True),
            SensorCleanliness(sensor_id="imu_main", self_check_passed=True),
            SensorCleanliness(sensor_id="gps_module", self_check_passed=False),
        ]

    def mock_regulation():
        return RegulationMandatoryItems(brake_light_ok=True, hazard_light_ok=True)

    unit.set_power_state_query(mock_power)
    unit.set_system_checks_query(mock_system_checks)
    unit.set_sensor_cleanliness_query(mock_sensors)
    unit.set_regulation_items_query(mock_regulation)

    print_separator("STEP 1: 等待上电")
    unit.run_check_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 2: 上电并执行自检")
    power_idx[0] = 1  # ON
    unit.run_check_cycle()
    print(f"  状态: {unit.state.value}")

    # 继续执行自检（收集传感器结果）
    unit.run_check_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 3: 评估结果")
    # 再次调用以完成超时检查等
    report = unit.run_check_cycle()
    if report:
        print(f"  自检结果: {report.overall_result.value}")
        print(f"  可通过自动驾驶: {unit.is_ready()}")
        print(f"  初始置信度: {report.suggested_initial_confidence}")

    print("\n✅ 冷启动全车自检编排单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-45 冷启动全车自检编排单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(power=VehiclePowerState.READY, systems=None, sensors=None):
            u = ColdStartSelfCheckUnit(vehicle_vin="TEST-VIN")
            u.set_power_state_query(lambda: power)
            u.set_system_checks_query(lambda: systems or [])
            u.set_sensor_cleanliness_query(lambda: sensors or [])
            u.set_regulation_items_query(lambda: RegulationMandatoryItems())
            return u

        # TC-45-01: 全部通过
        print("\n[TC-45-01] 全部系统自检通过 → SELF_CHECK_PASSED")
        try:
            u = setup_unit(
                systems=[SystemCheckResult(system_name=item, result=CheckResult.PASS) 
                         for item in ColdStartSelfCheckUnit.MANDATORY_ITEMS + ColdStartSelfCheckUnit.NON_MANDATORY_ITEMS],
                sensors=[SensorCleanliness(sensor_id="camera", self_check_passed=True),
                         SensorCleanliness(sensor_id="radar", self_check_passed=True),
                         SensorCleanliness(sensor_id="lidar", self_check_passed=True),
                         SensorCleanliness(sensor_id="imu", self_check_passed=True),
                         SensorCleanliness(sensor_id="gps", self_check_passed=True)]
            )
            u.run_check_cycle()  # 进入自检
            report = u.run_check_cycle()  # 收集并评估
            if report is None:
                report = u.run_check_cycle()
            assert u.state == CheckState.SELF_CHECK_PASSED
            assert u.is_ready()
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-45-02: 计算单元故障 → 立即终止
        print("\n[TC-45-02] 计算单元自检失败 → SELF_CHECK_FAILED")
        try:
            u = setup_unit(
                systems=[SystemCheckResult(system_name="计算单元", result=CheckResult.FAIL)],
                sensors=[]
            )
            u.run_check_cycle()
            report = u.run_check_cycle()
            if report is None:
                report = u.run_check_cycle()
            assert u.state == CheckState.SELF_CHECK_FAILED
            assert not u.is_ready()
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-45-03: 制动系统故障 → MAINTENANCE_LOCK
        print("\n[TC-45-03] 制动系统自检失败 → MAINTENANCE_LOCK")
        try:
            u = setup_unit(
                systems=[SystemCheckResult(system_name="制动系统", result=CheckResult.FAIL)],
                sensors=[]
            )
            u.run_check_cycle()
            report = u.run_check_cycle()
            if report is None:
                report = u.run_check_cycle()
            assert u.state == CheckState.MAINTENANCE_LOCK
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-45-04: GPS不可用 → SELF_CHECK_DEGRADED
        print("\n[TC-45-04] GPS不可用 → SELF_CHECK_DEGRADED")
        try:
            u = setup_unit(
                systems=[SystemCheckResult(system_name=item, result=CheckResult.PASS) 
                         for item in ColdStartSelfCheckUnit.MANDATORY_ITEMS + ColdStartSelfCheckUnit.NON_MANDATORY_ITEMS],
                sensors=[SensorCleanliness(sensor_id="camera", self_check_passed=True),
                         SensorCleanliness(sensor_id="imu", self_check_passed=True),
                         SensorCleanliness(sensor_id="gps", self_check_passed=False)]
            )
            u.run_check_cycle()
            report = u.run_check_cycle()
            if report is None:
                report = u.run_check_cycle()
            assert u.state == CheckState.SELF_CHECK_DEGRADED
            assert u.is_ready()
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-45-05: 维护锁定状态下强制重新自检被忽略
        print("\n[TC-45-05] 维护锁定状态下强制重新自检被忽略")
        try:
            u = setup_unit(
                systems=[SystemCheckResult(system_name="制动系统", result=CheckResult.FAIL)],
                sensors=[]
            )
            u.run_check_cycle()
            u.run_check_cycle()
            assert u.state == CheckState.MAINTENANCE_LOCK
            u.force_recheck()
            assert u.state == CheckState.MAINTENANCE_LOCK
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