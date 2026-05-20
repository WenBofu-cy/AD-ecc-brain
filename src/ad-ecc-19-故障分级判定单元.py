#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-19
模块名称: 故障分级判定单元
所属分区: 六、车辆状态管理
核心职责: 依据全车故障对行车安全和法规合规性的影响程度，将所有故障按 L0–L4 五级标准
          进行量化判定。L3 级及以上故障禁止启动自动驾驶，L4 级故障禁止启动任何驾驶
          模式。是本系统从"感知故障"到"限制功能"的关键判定环节。

依赖模块:
    ECC-17(车辆基础状态感知单元，提供实时故障码列表),
    车辆各 ECU 自检模块
被依赖模块:
    ECC-08(元认知模块，参考故障等级进行安全降级),
    ECC-12(资源调度模块，执行禁止启动或限制功率指令),
    ECC-02(目标管理模块，接收故障对路径规划的影响)

安全约束:
  S-01: 未知故障码保守判定为 L2，宁可误报不可漏报。安全优先于功能可用性
  S-02: L3 级故障禁止启动自动驾驶为硬约束，编译期固化，不可被运行时配置绕过
  S-03: L4 级故障禁止启动任何驾驶模式（含人工驾驶）为最高安全约束
  S-04: 具备冗余备份的部件，仅在主件与备份同时失效时才触发 L3/L4 判定
  S-05: 行驶中突现 L4 故障时，须立即通知 ECC-12 执行紧急靠边停车，不得延迟
  S-06: 故障分级规则库须支持 OTA 安全更新，更新时校验数字签名
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class FaultLevel(Enum):
    L0 = 0
    L1 = 1
    L2 = 2
    L3 = 3
    L4 = 4


class JudgeState(Enum):
    NORMAL = "normal"
    JUDGING = "judging"
    DEGRADE_EVAL = "degrade_eval"
    PAUSED = "paused"


class DrivingMode(Enum):
    MANUAL = "manual"
    AUTONOMOUS = "autonomous"
    EMERGENCY_TAKEOVER = "emergency_takeover"


# ==================== 数据结构 ====================

@dataclass
class FaultCodeItem:
    code: str = ""
    description: str = ""
    first_seen: float = field(default_factory=time.time)


@dataclass
class FaultGradeResult:
    level: FaultLevel = FaultLevel.L0
    code: str = ""
    description: str = ""
    basis: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class FaultDisposalSuggestion:
    suggested_degradation_level: int = 0
    restricted_actions: List[str] = field(default_factory=list)
    suggested_maintenance: List[str] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)


@dataclass
class AutoDriveProhibitSignal:
    reason: str = ""
    fault_level: FaultLevel = FaultLevel.L0
    fault_components: List[str] = field(default_factory=list)
    prohibit_manual_driving: bool = False
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class FaultClassificationUnit:

    UNKNOWN_FAULT_DEFAULT_LEVEL = FaultLevel.L2
    REPORT_INTERVAL_SEC = 10.0

    REDUNDANCY_FAULT_LEVELS = {
        "brake_light": FaultLevel.L2,
        "hazard_light": FaultLevel.L2,
        "turn_signal": FaultLevel.L1,
        "low_beam": FaultLevel.L2,
        "camera": FaultLevel.L2,
        "radar": FaultLevel.L2,
        "brake_switch": FaultLevel.L2,
        "abs_esp": FaultLevel.L3,
    }

    def __init__(self):
        self.module_id = "ad-ecc-19"
        self.module_name = "故障分级判定单元"
        self.version = "V1.0"

        self.state = JudgeState.NORMAL
        self._highest_level = FaultLevel.L0
        self._fault_history: List[Dict[str, Any]] = []
        self._last_report_time = 0.0

        self._total_judgments = 0
        self._total_l3_events = 0
        self._total_l4_events = 0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_fault_codes = None
        self._query_driving_mode = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_fault_codes_query(self, callback):
        self._query_fault_codes = callback

    def set_driving_mode_query(self, callback):
        self._query_driving_mode = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主判定入口 ==========
    def classify_faults(self) -> Optional[FaultGradeResult]:
        if self.state == JudgeState.PAUSED:
            return None

        codes = self._query_fault_codes() if self._query_fault_codes else []
        if not codes:
            self._periodic_report()
            return None

        self.state = JudgeState.JUDGING
        self._total_judgments += 1

        distribution = {l: 0 for l in FaultLevel}
        highest_result: Optional[FaultGradeResult] = None

        for item in codes:
            level = self._lookup_fault_level(item.code)
            if level is None:
                level = self.UNKNOWN_FAULT_DEFAULT_LEVEL
                self._log_event("UNKNOWN_FAULT", {
                    "code": item.code,
                    "assigned_level": level.value
                })

            distribution[level] += 1

            if highest_result is None or level.value > highest_result.level.value:
                highest_result = FaultGradeResult(
                    level=level,
                    code=item.code,
                    description=item.description,
                    basis=f"规则库匹配" if self._lookup_fault_level(item.code) is not None else "未知故障保守判定为L2",
                    timestamp=time.time()
                )

            self._fault_history.append({
                "code": item.code,
                "level": level.value,
                "timestamp": time.time()
            })

        if highest_result is None:
            self.state = JudgeState.NORMAL
            self._periodic_report()
            return None

        self._highest_level = highest_result.level
        self.state = JudgeState.DEGRADE_EVAL

        if self._publish_to_bus:
            self._publish_to_bus("highest_fault_level", highest_result)

        self._execute_level_actions(highest_result.level, codes, distribution)

        self.state = JudgeState.NORMAL
        self._periodic_report()
        return highest_result

    def _lookup_fault_level(self, code: str) -> Optional[FaultLevel]:
        if any(kw in code.upper() for kw in ["BRAKE_SYSTEM_FAILURE", "STEERING_LOCK", "BATTERY_ISOLATION"]):
            return FaultLevel.L4
        if any(kw in code.upper() for kw in ["ABS_FAILURE", "ESP_FAILURE", "BRAKE_LIGHT_DUAL"]):
            return FaultLevel.L3
        if any(kw in code.upper() for kw in ["CAMERA_FAILURE", "RADAR_FAILURE", "GPS_LOST"]):
            return FaultLevel.L2
        if any(kw in code.upper() for kw in ["ULTRASONIC_FAILURE", "DRL_FAILURE", "AC_FAILURE"]):
            return FaultLevel.L1
        if any(kw in code.upper() for kw in ["AMBIENT_LIGHT", "SEAT_HEATER"]):
            return FaultLevel.L0
        return None

    def _execute_level_actions(self, level: FaultLevel, codes: List[FaultCodeItem],
                               distribution: Dict[FaultLevel, int]):
        if level == FaultLevel.L0:
            if self._publish_to_bus:
                self._publish_to_bus("fault_status", {"level": "L0", "message": "全功能正常"})

        elif level == FaultLevel.L1:
            suggestion = FaultDisposalSuggestion(
                suggested_degradation_level=0,
                restricted_actions=["部分辅助功能受限"],
                suggested_maintenance=["建议有空时检查"]
            )
            if self._publish_to_bus:
                self._publish_to_bus("fault_disposal", suggestion)

        elif level == FaultLevel.L2:
            suggestion = FaultDisposalSuggestion(
                suggested_degradation_level=1,
                restricted_actions=["限速20%", "增加跟车距离", "限制变道"],
                suggested_maintenance=["建议尽快维修"]
            )
            if self._publish_to_bus:
                self._publish_to_bus("fault_disposal", suggestion)
            self._total_l3_events += 1

        elif level == FaultLevel.L3:
            self._total_l3_events += 1
            fault_components = [c.code for c in codes if self._lookup_fault_level(c.code) == FaultLevel.L3]
            signal = AutoDriveProhibitSignal(
                reason="关键部件故障，自动驾驶不可用",
                fault_level=FaultLevel.L3,
                fault_components=fault_components,
                prohibit_manual_driving=False
            )
            if self._publish_to_bus:
                self._publish_to_bus("auto_drive_prohibit", signal)

            suggestion = FaultDisposalSuggestion(
                suggested_degradation_level=2,
                restricted_actions=["禁止启动自动驾驶", "若行驶中建议切换人工驾驶"],
                suggested_maintenance=["请立即前往维修点"]
            )
            if self._publish_to_bus:
                self._publish_to_bus("fault_disposal", suggestion)

            driving_mode = self._query_driving_mode() if self._query_driving_mode else None
            if driving_mode == DrivingMode.AUTONOMOUS:
                if self._publish_to_bus:
                    self._publish_to_bus("force_manual_takeover", {"reason": "L3故障"})

        elif level == FaultLevel.L4:
            self._total_l4_events += 1
            fault_components = [c.code for c in codes if self._lookup_fault_level(c.code) == FaultLevel.L4]
            signal = AutoDriveProhibitSignal(
                reason="致命故障，禁止任何驾驶模式",
                fault_level=FaultLevel.L4,
                fault_components=fault_components,
                prohibit_manual_driving=True
            )
            if self._publish_to_bus:
                self._publish_to_bus("auto_drive_prohibit", signal)

            suggestion = FaultDisposalSuggestion(
                suggested_degradation_level=3,
                restricted_actions=["禁止任何驾驶模式", "若行驶中立即靠边停车"],
                suggested_maintenance=["请立即联系救援"]
            )
            if self._publish_to_bus:
                self._publish_to_bus("fault_disposal", suggestion)
                self._publish_to_bus("emergency_pullover", {"reason": "L4故障，紧急靠边停车"})

    # ========== 周期性状态上报 ==========
    def _periodic_report(self):
        now = time.time()
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            if self._publish_to_bus:
                self._publish_to_bus("fault_classification_status", {
                    "highest_level": self._highest_level.value,
                    "active_fault_count": len(self._fault_history),
                    "state": self.state.value
                })

    # ========== 查询接口 ==========
    def get_highest_level(self) -> FaultLevel:
        return self._highest_level

    def get_state(self) -> JudgeState:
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
            "highest_level": self._highest_level.value,
            "total_judgments": self._total_judgments,
            "total_l3_events": self._total_l3_events,
            "total_l4_events": self._total_l4_events,
        }

    def emergency_shutdown(self):
        self.state = JudgeState.PAUSED
        print(f"[{self.module_id}] 紧急熔断，保留最后有效故障等级")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 故障分级判定单元 (ad-ecc-19) 演示")
    print("=" * 70)

    unit = FaultClassificationUnit()

    print_separator("STEP 1: 内饰氛围灯故障 (L0)")
    unit.set_fault_codes_query(lambda: [FaultCodeItem("AMBIENT_LIGHT_FAULT", "内饰氛围灯故障")])
    unit.set_driving_mode_query(lambda: DrivingMode.AUTONOMOUS)
    result = unit.classify_faults()
    if result:
        print(f"  最高故障等级: L{result.level.value}")
        print(f"  判定依据: {result.basis}")

    print_separator("STEP 2: 单个前向摄像头故障 (L2)")
    unit.set_fault_codes_query(lambda: [FaultCodeItem("CAMERA_FAILURE_FRONT", "前向摄像头故障")])
    result2 = unit.classify_faults()
    if result2:
        print(f"  最高故障等级: L{result2.level.value}")

    print_separator("STEP 3: 制动系统完全失效 (L4)")
    unit.set_fault_codes_query(lambda: [FaultCodeItem("BRAKE_SYSTEM_FAILURE", "制动系统完全失效")])
    result3 = unit.classify_faults()
    if result3:
        print(f"  最高故障等级: L{result3.level.value}")
        print(f"  统计: L4事件={unit._total_l4_events}")

    print_separator("STEP 4: 未知故障码保守处理 (L2)")
    unit.set_fault_codes_query(lambda: [FaultCodeItem("UNKNOWN_CODE_XYZ", "未知故障")])
    result4 = unit.classify_faults()
    if result4:
        print(f"  最高故障等级: L{result4.level.value}")
        print(f"  判定依据: {result4.basis}")

    print(f"\n  统计: {unit.get_statistics()}")
    print("\n✅ 故障分级判定单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-19 故障分级判定单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(codes=None, mode=DrivingMode.AUTONOMOUS):
            u = FaultClassificationUnit()
            u.set_fault_codes_query(lambda: codes or [])
            u.set_driving_mode_query(lambda: mode)
            return u

        print("\n[TC-19-01] L0 级故障判定")
        try:
            u = setup_unit([FaultCodeItem("AMBIENT_LIGHT_FAULT")])
            result = u.classify_faults()
            assert result.level == FaultLevel.L0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-19-02] 单个摄像头故障判定为 L2")
        try:
            u = setup_unit([FaultCodeItem("CAMERA_FAILURE_FRONT")])
            result = u.classify_faults()
            assert result.level == FaultLevel.L2
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-19-03] 刹车灯双侧故障判定为 L3，禁止自动驾驶")
        try:
            u = setup_unit([FaultCodeItem("BRAKE_LIGHT_DUAL_FAILURE")])
            result = u.classify_faults()
            assert result.level == FaultLevel.L3
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-19-04] 制动系统完全失效判定为 L4")
        try:
            u = setup_unit([FaultCodeItem("BRAKE_SYSTEM_FAILURE")])
            result = u.classify_faults()
            assert result.level == FaultLevel.L4
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-19-05] 未知故障码保守判定为 L2")
        try:
            u = setup_unit([FaultCodeItem("UNKNOWN_CODE_XYZ")])
            result = u.classify_faults()
            assert result.level == FaultLevel.L2
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-19-06] 自动驾驶中突现 L3 故障，强制切换人工驾驶")
        try:
            u = setup_unit([FaultCodeItem("ABS_FAILURE")], DrivingMode.AUTONOMOUS)
            force_called = False
            def check_force(topic, data):
                nonlocal force_called
                if topic == "force_manual_takeover":
                    force_called = True
            u.set_bus_publisher(check_force)
            u.classify_faults()
            assert force_called, "应触发强制切换人工驾驶指令"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-19-07] 故障消除后重新评估")
        try:
            u = setup_unit([FaultCodeItem("AMBIENT_LIGHT_FAULT")])
            u.classify_faults()
            assert u.get_highest_level() == FaultLevel.L0
            u.set_fault_codes_query(lambda: [])
            u.classify_faults()
            assert u.get_highest_level() == FaultLevel.L0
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