#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-17
模块名称: 车辆基础状态感知单元
所属分区: 六、车辆状态管理
核心职责: 持续接收车辆自身非驾驶环境的基础状态信息，包括动力电池/燃油、胎压、
          故障码、车外温度、灯光状态等。将这些信息打包为统一的车辆基础状态快照，
          供 ECC 大脑各模块查询使用。本模块是 ECC 与车辆底层 CAN 总线的数据桥梁。

依赖模块:
    车辆 BMS(电池管理系统), TPMS(胎压监测系统), OBD(故障诊断接口),
    车身控制器(灯光/温度传感器), ABS/ESP模块(车速), CAN网关(通信状态)
被依赖模块:
    ECC-02(目标管理，提供续航约束), ECC-18(续航里程估算单元，提供原始能源数据),
    ECC-19(故障分级判定单元，提供故障码), ECC-04(心智模拟，提供能源约束校验),
    ECC-08(元认知，参考车辆状态进行安全降级)

安全约束:
  S-01: 本模块仅被动读取 CAN 总线数据，禁止向 CAN 总线写入任何数据
  S-02: 传感器数据超时时必须使用最后有效值并标记数据质量降级，不可凭空猜测
  S-03: OBD 故障码更新时须立即通知 ECC-19 进行故障分级判定，不得延迟
  S-04: 胎压偏差 > 30% 时须立即告警，偏差 > 50% 时须通知 ECC-08 触发安全降级评估
  S-05: 紧急熔断时保留最后有效快照供其他模块继续查询，不得清空数据
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class PerceptionState(Enum):
    NORMAL = "normal"
    DEGRADED = "degraded"
    SEVERE_DEGRADED = "severe_degraded"
    PAUSED = "paused"


class DataQuality(Enum):
    COMPLETE = "完整"
    PARTIAL_MISSING = "部分缺失"
    SEVERE_MISSING = "严重缺失"


class GearPosition(Enum):
    P = "P"
    R = "R"
    N = "N"
    D = "D"


class TurnSignal(Enum):
    OFF = "off"
    LEFT = "left"
    RIGHT = "right"


# ==================== 数据结构 ====================

@dataclass
class EnergyData:
    soc_pct: float = 0.0
    soh_pct: float = 100.0
    fuel_level_pct: float = 0.0
    remaining_range_km: float = 0.0
    energy_consumption_rate: float = 0.0
    battery_temp_c: float = 25.0
    last_update: float = field(default_factory=time.time)


@dataclass
class ChassisData:
    tire_pressure_kpa: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    tire_pressure_ok: bool = True
    current_gear: GearPosition = GearPosition.P
    current_speed_kmh: float = 0.0
    last_update: float = field(default_factory=time.time)


@dataclass
class FaultData:
    active_fault_codes: List[str] = field(default_factory=list)
    fault_level: str = "L0"
    last_update: float = field(default_factory=time.time)


@dataclass
class EnvironmentData:
    outside_temp_c: float = 20.0
    lighting_status: Dict[str, Any] = field(default_factory=lambda: {
        "low_beam": False, "high_beam": False,
        "turn_signal": "off", "hazard": False, "brake_light": False
    })
    last_update: float = field(default_factory=time.time)


@dataclass
class CommunicationData:
    can_status: Dict[str, str] = field(default_factory=dict)
    data_quality: DataQuality = DataQuality.COMPLETE
    last_update: float = field(default_factory=time.time)


@dataclass
class VehicleStatusSnapshot:
    energy: EnergyData = field(default_factory=EnergyData)
    chassis: ChassisData = field(default_factory=ChassisData)
    fault: FaultData = field(default_factory=FaultData)
    environment: EnvironmentData = field(default_factory=EnvironmentData)
    communication: CommunicationData = field(default_factory=CommunicationData)
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class VehicleStatusPerceptionUnit:

    SENSOR_TIMEOUT_MS = 500.0
    SNAPSHOT_INTERVAL_MS = 100.0
    REPORT_INTERVAL_S = 1.0
    TIRE_PRESSURE_WARN_RATIO = 0.30
    TIRE_PRESSURE_CRITICAL_RATIO = 0.50
    ENERGY_CHANGE_NOTIFY_PCT = 1.0
    CRITICAL_SENSORS = ["BMS", "OBD", "SPEED_SENSOR"]

    def __init__(self, standard_tire_pressure_kpa: float = 230.0):
        self.module_id = "ad-ecc-17"
        self.module_name = "车辆基础状态感知单元"
        self.version = "V1.0"

        self.state = PerceptionState.NORMAL

        self._snapshot = VehicleStatusSnapshot()
        self._last_snapshot_time = 0.0
        self._last_report_time = 0.0

        self._sensor_timers: Dict[str, float] = {
            "BMS": time.perf_counter(),
            "TPMS": time.perf_counter(),
            "OBD": time.perf_counter(),
            "BODY_CONTROLLER": time.perf_counter(),
            "SPEED_SENSOR": time.perf_counter(),
        }
        self._sensor_online: Dict[str, bool] = {k: True for k in self._sensor_timers}

        self._last_soc: float = 0.0
        self._last_fuel: float = 0.0
        self._last_fault_codes: List[str] = []

        self._standard_tire_pressure_kpa = standard_tire_pressure_kpa

        self._total_snapshots = 0
        self._total_sensor_timeouts = 0

        self._pending_logs: List[Dict[str, Any]] = []

        self._read_bms = None
        self._read_tpms = None
        self._read_obd = None
        self._read_body_controller = None
        self._read_speed = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_bms_reader(self, callback):
        self._read_bms = callback

    def set_tpms_reader(self, callback):
        self._read_tpms = callback

    def set_obd_reader(self, callback):
        self._read_obd = callback

    def set_body_controller_reader(self, callback):
        self._read_body_controller = callback

    def set_speed_reader(self, callback):
        self._read_speed = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 数据采集入口 ==========
    def update_sensors(self):
        if self.state == PerceptionState.PAUSED:
            return

        now = time.perf_counter()

        if self._read_bms:
            data = self._read_bms()
            if data:
                self._snapshot.energy = data
                self._sensor_timers["BMS"] = now
                self._sensor_online["BMS"] = True
            else:
                self._sensor_online["BMS"] = False

        if self._read_tpms:
            pressures = self._read_tpms()
            if pressures:
                self._snapshot.chassis.tire_pressure_kpa = pressures
                self._sensor_timers["TPMS"] = now
                self._sensor_online["TPMS"] = True
                self._check_tire_pressure(pressures)
            else:
                self._sensor_online["TPMS"] = False

        if self._read_obd:
            codes = self._read_obd()
            if codes is not None:
                self._snapshot.fault.active_fault_codes = codes
                self._sensor_timers["OBD"] = now
                self._sensor_online["OBD"] = True
                self._check_new_fault_codes(codes)
            else:
                self._sensor_online["OBD"] = False

        if self._read_body_controller:
            data = self._read_body_controller()
            if data:
                temp, lights, gear = data
                self._snapshot.environment.outside_temp_c = temp
                self._snapshot.environment.lighting_status = lights
                self._snapshot.chassis.current_gear = gear
                self._sensor_timers["BODY_CONTROLLER"] = now
                self._sensor_online["BODY_CONTROLLER"] = True
            else:
                self._sensor_online["BODY_CONTROLLER"] = False

        if self._read_speed:
            speed = self._read_speed()
            if speed is not None:
                self._snapshot.chassis.current_speed_kmh = speed
                self._sensor_timers["SPEED_SENSOR"] = now
                self._sensor_online["SPEED_SENSOR"] = True
            else:
                self._sensor_online["SPEED_SENSOR"] = False

        elapsed_ms = (now - self._last_snapshot_time) * 1000
        if elapsed_ms >= self.SNAPSHOT_INTERVAL_MS:
            self._last_snapshot_time = now
            self._build_snapshot(now)

    def _build_snapshot(self, now: float):
        self._total_snapshots += 1

        critical_timeouts = 0
        any_timeout = False
        for sensor_name, last_time in self._sensor_timers.items():
            elapsed = (now - last_time) * 1000
            if elapsed > self.SENSOR_TIMEOUT_MS:
                self._sensor_online[sensor_name] = False
                any_timeout = True
                self._total_sensor_timeouts += 1
                if sensor_name in self.CRITICAL_SENSORS:
                    critical_timeouts += 1
                self._log_event("SENSOR_TIMEOUT", {"sensor": sensor_name, "elapsed_ms": elapsed})
                if self._publish_to_bus:
                    self._publish_to_bus("can_alert", {"sensor": sensor_name, "elapsed_ms": elapsed})

        if critical_timeouts >= 2:
            if self.state != PerceptionState.SEVERE_DEGRADED:
                self.state = PerceptionState.SEVERE_DEGRADED
                self._log_event("SEVERE_DEGRADED", {"critical_timeouts": critical_timeouts})
        elif any_timeout:
            if self.state != PerceptionState.DEGRADED:
                self.state = PerceptionState.DEGRADED
        else:
            if self.state != PerceptionState.NORMAL:
                self.state = PerceptionState.NORMAL

        online_count = sum(1 for v in self._sensor_online.values() if v)
        total_count = len(self._sensor_online)
        if online_count == total_count:
            self._snapshot.communication.data_quality = DataQuality.COMPLETE
        elif online_count >= total_count - 2:
            self._snapshot.communication.data_quality = DataQuality.PARTIAL_MISSING
        else:
            self._snapshot.communication.data_quality = DataQuality.SEVERE_MISSING

        self._snapshot.communication.can_status = {
            k: "online" if v else "timeout" for k, v in self._sensor_online.items()
        }
        self._snapshot.timestamp = time.time()

        if self._publish_to_bus:
            self._publish_to_bus("vehicle_status_snapshot", self._snapshot)

        soc_delta = abs(self._snapshot.energy.soc_pct - self._last_soc)
        fuel_delta = abs(self._snapshot.energy.fuel_level_pct - self._last_fuel)
        if soc_delta > self.ENERGY_CHANGE_NOTIFY_PCT or fuel_delta > self.ENERGY_CHANGE_NOTIFY_PCT:
            if self._publish_to_bus:
                self._publish_to_bus("energy_update", {
                    "soc": self._snapshot.energy.soc_pct,
                    "fuel": self._snapshot.energy.fuel_level_pct,
                    "consumption_rate": self._snapshot.energy.energy_consumption_rate
                })
            self._last_soc = self._snapshot.energy.soc_pct
            self._last_fuel = self._snapshot.energy.fuel_level_pct

        if time.time() - self._last_report_time >= self.REPORT_INTERVAL_S:
            self._last_report_time = time.time()
            if self._publish_to_bus:
                self._publish_to_bus("perception_status", {
                    "state": self.state.value,
                    "data_quality": self._snapshot.communication.data_quality.value,
                    "online_sensors": online_count
                })

    # ========== 胎压检查 ==========
    def _check_tire_pressure(self, pressures: List[float]):
        for i, pressure in enumerate(pressures):
            deviation = abs(pressure - self._standard_tire_pressure_kpa) / self._standard_tire_pressure_kpa
            if deviation > self.TIRE_PRESSURE_CRITICAL_RATIO:
                self._log_event("TIRE_CRITICAL", {"wheel": i, "pressure": pressure, "deviation": deviation})
                if self._publish_to_bus:
                    self._publish_to_bus("tire_alert", {"wheel": i, "pressure": pressure, "level": "critical"})
                    self._publish_to_bus("safety_degradation_request", {
                        "reason": "tire_pressure_critical",
                        "wheel": i,
                        "pressure": pressure,
                        "deviation_pct": round(deviation * 100, 1)
                    })
            elif deviation > self.TIRE_PRESSURE_WARN_RATIO:
                self._log_event("TIRE_WARNING", {"wheel": i, "pressure": pressure, "deviation": deviation})
                if self._publish_to_bus:
                    self._publish_to_bus("tire_alert", {"wheel": i, "pressure": pressure, "level": "warning"})

        self._snapshot.chassis.tire_pressure_ok = all(
            abs(p - self._standard_tire_pressure_kpa) / self._standard_tire_pressure_kpa <= self.TIRE_PRESSURE_WARN_RATIO
            for p in pressures
        )

    # ========== 故障码检查 ==========
    def _check_new_fault_codes(self, codes: List[str]):
        new_codes = [c for c in codes if c not in self._last_fault_codes]
        if new_codes:
            if self._publish_to_bus:
                self._publish_to_bus("fault_update", {"new_codes": new_codes, "all_codes": codes})
            self._log_event("NEW_FAULT_CODES", {"new_codes": new_codes})
        self._last_fault_codes = codes

    # ========== 查询接口 ==========
    def get_snapshot(self) -> VehicleStatusSnapshot:
        return self._snapshot

    def get_state(self) -> PerceptionState:
        return self.state

    # ========== 回填接口 ==========
    def set_remaining_range(self, range_km: float):
        self._snapshot.energy.remaining_range_km = range_km

    def set_fault_level(self, level: str):
        self._snapshot.fault.fault_level = level

    # ========== 熔断与恢复 ==========
    def emergency_shutdown(self):
        self.state = PerceptionState.PAUSED
        self._log_event("EMERGENCY_PAUSED", {})
        print(f"[{self.module_id}] 紧急熔断，保留最后有效快照")

    def resume(self):
        if self.state == PerceptionState.PAUSED:
            self.state = PerceptionState.NORMAL
            self._log_event("RESUMED", {})
            print(f"[{self.module_id}] 紧急熔断解除，恢复正常")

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
            "data_quality": self._snapshot.communication.data_quality.value,
            "total_snapshots": self._total_snapshots,
            "total_sensor_timeouts": self._total_sensor_timeouts,
            "online_sensors": sum(1 for v in self._sensor_online.values() if v),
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
    print("  AD-ecc-brain 车辆基础状态感知单元 (ad-ecc-17) 演示")
    print("=" * 70)

    unit = VehicleStatusPerceptionUnit()

    def mock_bms():
        return EnergyData(soc_pct=82.0, soh_pct=95.0, battery_temp_c=28.0, energy_consumption_rate=15.5)

    def mock_tpms():
        return [230.0, 225.0, 180.0, 235.0]

    def mock_obd():
        return ["P0010"]

    def mock_body():
        return (22.5, {"low_beam": True, "high_beam": False, "turn_signal": "off", "hazard": False, "brake_light": False}, GearPosition.D)

    def mock_speed():
        return 65.0

    unit.set_bms_reader(mock_bms)
    unit.set_tpms_reader(mock_tpms)
    unit.set_obd_reader(mock_obd)
    unit.set_body_controller_reader(mock_body)
    unit.set_speed_reader(mock_speed)

    print_separator("STEP 1: 采集数据并生成快照")
    unit.update_sensors()
    snapshot = unit.get_snapshot()
    print(f"  SOC: {snapshot.energy.soc_pct}%")
    print(f"  车速: {snapshot.chassis.current_speed_kmh} km/h")
    print(f"  档位: {snapshot.chassis.current_gear.value}")
    print(f"  胎压: {snapshot.chassis.tire_pressure_kpa}")
    print(f"  胎压正常: {snapshot.chassis.tire_pressure_ok}")
    print(f"  故障码: {snapshot.fault.active_fault_codes}")
    print(f"  数据质量: {snapshot.communication.data_quality.value}")

    print_separator("STEP 2: 回填续航与故障等级")
    unit.set_remaining_range(320.0)
    unit.set_fault_level("L2")
    print(f"  续航: {unit.get_snapshot().energy.remaining_range_km} km")
    print(f"  故障等级: {unit.get_snapshot().fault.fault_level}")

    print_separator("STEP 3: 紧急熔断与恢复")
    unit.emergency_shutdown()
    print(f"  状态: {unit.state.value}")
    unit.resume()
    print(f"  状态: {unit.state.value}")

    print(f"\n  统计: {unit.get_statistics()}")
    print("\n✅ 车辆基础状态感知单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-17 车辆基础状态感知单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit():
            u = VehicleStatusPerceptionUnit()
            u.set_bms_reader(lambda: EnergyData(soc_pct=80.0, battery_temp_c=25.0, energy_consumption_rate=14.0))
            u.set_tpms_reader(lambda: [230.0, 230.0, 230.0, 230.0])
            u.set_obd_reader(lambda: [])
            u.set_body_controller_reader(lambda: (20.0, {"low_beam": False}, GearPosition.D))
            u.set_speed_reader(lambda: 50.0)
            return u

        print("\n[TC-17-01] 全传感器在线生成完整快照")
        try:
            u = setup_unit()
            u.update_sensors()
            snap = u.get_snapshot()
            assert snap.energy.soc_pct == 80.0
            assert snap.communication.data_quality == DataQuality.COMPLETE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-17-02] 回填续航与故障等级")
        try:
            u = setup_unit()
            u.set_remaining_range(300.0)
            u.set_fault_level("L1")
            snap = u.get_snapshot()
            assert snap.energy.remaining_range_km == 300.0
            assert snap.fault.fault_level == "L1"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-17-03] 紧急熔断后恢复")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == PerceptionState.PAUSED
            u.resume()
            assert u.state == PerceptionState.NORMAL
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-17-04] BMS 超时使用最后有效值")
        try:
            u = setup_unit()
            u.update_sensors()
            u._sensor_timers["BMS"] = time.perf_counter() - 1.0
            u.set_bms_reader(lambda: None)
            u.update_sensors()
            snap = u.get_snapshot()
            assert snap.energy.soc_pct == 80.0
            assert u._sensor_online["BMS"] == False
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-17-05] 两个关键传感器超时触发严重降级")
        try:
            u = setup_unit()
            u.update_sensors()
            u._sensor_timers["BMS"] = time.perf_counter() - 1.0
            u._sensor_timers["OBD"] = time.perf_counter() - 1.0
            u.set_bms_reader(lambda: None)
            u.set_obd_reader(lambda: None)
            u.update_sensors()
            assert u.state == PerceptionState.SEVERE_DEGRADED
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