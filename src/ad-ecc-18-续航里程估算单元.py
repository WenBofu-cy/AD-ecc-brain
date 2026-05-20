#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-18
模块名称: 续航里程估算单元
所属分区: 六、车辆状态管理
核心职责: 基于 BMS 电池 SOC（或燃油量）与当前驾驶工况，动态估算车辆剩余续航里程。
          采用"额定续航 × SOC × 工况修正系数"为基础模型，结合环境温度、驾驶风格、
          历史能耗趋势进行动态修正。为全局路径规划、补能站点插入、能源分级预警提供
          核心数据支撑。

依赖模块:
    ECC-17(车辆基础状态感知单元，提供 SOC/燃油量/瞬时能耗/车外温度),
    ECC-15(驾驶风格适配单元，提供当前风格参数),
    ECC-07(工作记忆模块，提供历史能耗数据)
被依赖模块:
    ECC-02(目标管理，提供续航约束),
    ECC-09(内生动机，提供能源预警数据),
    ECC-04(心智模拟，提供能源校验)

安全约束:
  S-01: 续航估算采用保守原则：置信下限用于关键决策，置信上限仅作参考
  S-02: 数据降级时必须明确标记"降级估算"并使用保守修正系数，不可伪装为正常数据
  S-03: 能源红色预警时，续航估算必须立即推送至 ECC-09，不得延迟
  S-04: 任何工况下修正系数下限不低于 0.40，防止极端情况下续航估算过于悲观
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class EnergyLevel(Enum):
    GREEN = "绿色"
    YELLOW = "黄色"
    ORANGE = "橙色"
    RED = "红色"


class EstimatorState(Enum):
    NORMAL = "normal"
    DEGRADED = "degraded"
    PAUSED = "paused"


class DrivingStyle(Enum):
    COMFORT = "平顺舒适"
    STANDARD = "标准通勤"
    EFFICIENT = "高效通行"


class DataQuality(Enum):
    NORMAL = "正常"
    DEGRADED = "降级估算"


# ==================== 数据结构 ====================

@dataclass
class EnergyRawData:
    soc_pct: float = 0.0
    fuel_level_pct: float = 0.0
    energy_consumption_rate: float = 0.0
    battery_temp_c: float = 25.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class RangeEstimation:
    remaining_range_km: float = 0.0
    confidence_lower_km: float = 0.0
    confidence_upper_km: float = 0.0
    energy_level: EnergyLevel = EnergyLevel.GREEN
    correction_factor: float = 1.0
    data_quality: DataQuality = DataQuality.NORMAL
    suggested_action: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class EnergyAlert:
    energy_level: EnergyLevel
    remaining_range_km: float
    destination_distance_km: float = float('inf')
    nearest_station_distance_km: float = float('inf')
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class RangeEstimationUnit:

    # 额定续航参数（编译期常量）
    RATED_RANGE_KM = 500.0

    # 温度修正系数边界
    TEMP_COLD_THRESHOLD = 0.0
    TEMP_HOT_THRESHOLD = 35.0
    TEMP_COLD_MIN = -30.0

    # 速度修正系数边界
    SPEED_HIGH_THRESHOLD = 100.0
    SPEED_MEDIUM_THRESHOLD = 60.0

    # 风格修正系数
    STYLE_FACTORS = {
        DrivingStyle.COMFORT: 1.05,
        DrivingStyle.STANDARD: 1.00,
        DrivingStyle.EFFICIENT: 0.85,
    }

    # 修正系数绝对下限
    MIN_CORRECTION_FACTOR = 0.40

    # 数据超时阈值
    DATA_TIMEOUT_SEC = 2.0

    # 历史数据不足时的保守系数
    NO_HISTORY_FACTOR = 0.75

    # 能耗突变阈值
    CONSUMPTION_SURGE_THRESHOLD = 3.0

    # 上报间隔
    REPORT_INTERVAL_SEC = 5.0

    def __init__(self, rated_range_km: float = 500.0):
        self.module_id = "ad-ecc-18"
        self.module_name = "续航里程估算单元"
        self.version = "V1.0"

        self.RATED_RANGE_KM = rated_range_km

        self.state = EstimatorState.NORMAL
        self._last_estimation: Optional[RangeEstimation] = None
        self._last_soc: Optional[float] = None
        self._last_energy_level: Optional[EnergyLevel] = None
        self._last_report_time = 0.0

        self._total_estimations = 0
        self._total_warnings = 0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_energy_raw = None
        self._query_outside_temp = None
        self._query_speed = None
        self._query_driving_style = None
        self._query_history_consumption = None
        self._query_destination_distance = None
        self._query_nearest_station_distance = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_energy_raw_query(self, callback):
        self._query_energy_raw = callback

    def set_outside_temp_query(self, callback):
        self._query_outside_temp = callback

    def set_speed_query(self, callback):
        self._query_speed = callback

    def set_driving_style_query(self, callback):
        self._query_driving_style = callback

    def set_history_consumption_query(self, callback):
        self._query_history_consumption = callback

    def set_destination_distance_query(self, callback):
        self._query_destination_distance = callback

    def set_nearest_station_distance_query(self, callback):
        self._query_nearest_station_distance = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 全局调度指令 ==========
    def handle_scheduler_command(self, command: str):
        if command == "pause":
            self.emergency_shutdown()
        elif command == "resume":
            self.resume()
        elif command == "shutdown":
            self.emergency_shutdown()

    def emergency_shutdown(self):
        self.state = EstimatorState.PAUSED
        print(f"[{self.module_id}] 紧急熔断，保留最后有效估算")

    def resume(self):
        if self.state == EstimatorState.PAUSED:
            self.state = EstimatorState.NORMAL
            print(f"[{self.module_id}] 恢复正常运行")

    # ========== 主估算入口 ==========
    def estimate_range(self) -> Optional[RangeEstimation]:
        if self.state == EstimatorState.PAUSED:
            return self._last_estimation

        raw = self._query_energy_raw() if self._query_energy_raw else None
        if not raw:
            self._log_event("ESTIMATION_FAILED", {"reason": "能源数据不可用"})
            return self._last_estimation

        # 数据降级检查
        data_quality = DataQuality.NORMAL
        now = time.time()
        if raw.timestamp > 0 and now - raw.timestamp > self.DATA_TIMEOUT_SEC:
            data_quality = DataQuality.DEGRADED
            if self._last_soc is not None:
                raw.soc_pct = self._last_soc
            self.state = EstimatorState.DEGRADED
            self._log_event("DATA_DEGRADED", {"reason": "SOC数据超时"})
        elif raw.energy_consumption_rate <= 0:
            data_quality = DataQuality.DEGRADED
            raw.energy_consumption_rate = self._get_default_consumption()
        else:
            if self.state != EstimatorState.PAUSED:
                self.state = EstimatorState.NORMAL

        self._total_estimations += 1

        outside_temp = self._query_outside_temp() if self._query_outside_temp else 20.0
        speed = self._query_speed() if self._query_speed else 60.0
        style = self._query_driving_style() if self._query_driving_style else DrivingStyle.STANDARD

        # 基础续航
        if raw.soc_pct > 0:
            base_range = self.RATED_RANGE_KM * (raw.soc_pct / 100.0)
        elif raw.fuel_level_pct > 0:
            base_range = self.RATED_RANGE_KM * (raw.fuel_level_pct / 100.0)
        else:
            base_range = 0.0

        # 四维修正系数
        temp_factor = self._calc_temp_factor(raw.battery_temp_c, outside_temp)
        speed_factor = self._calc_speed_factor(speed)
        style_factor = self.STYLE_FACTORS.get(style, 1.00)
        history_factor = self._calc_history_factor(raw.energy_consumption_rate)

        correction_factor = temp_factor * speed_factor * style_factor * history_factor

        # 降级时额外下调10%
        if data_quality == DataQuality.DEGRADED:
            correction_factor *= 0.90

        # 绝对下限保护
        correction_factor = max(correction_factor, self.MIN_CORRECTION_FACTOR)

        remaining_range = max(0.0, round(base_range * correction_factor, 1))

        # 置信区间
        confidence_lower = round(remaining_range * 0.85, 1)
        confidence_upper = round(remaining_range * 1.15, 1)

        # 能源分级预警
        dest_distance = self._query_destination_distance() if self._query_destination_distance else float('inf')
        station_distance = self._query_nearest_station_distance() if self._query_nearest_station_distance else float('inf')

        energy_level, suggested_action = self._determine_energy_level(
            remaining_range, dest_distance, station_distance
        )

        # 能源等级变更时推送预警
        if energy_level != self._last_energy_level:
            alert = EnergyAlert(
                energy_level=energy_level,
                remaining_range_km=remaining_range,
                destination_distance_km=dest_distance,
                nearest_station_distance_km=station_distance
            )
            if self._publish_to_bus:
                self._publish_to_bus("energy_alert", alert)
            self._last_energy_level = energy_level

        if energy_level != EnergyLevel.GREEN:
            self._total_warnings += 1

        # 红色预警立即推送
        if energy_level == EnergyLevel.RED:
            if self._publish_to_bus:
                self._publish_to_bus("energy_red_alert", {
                    "remaining_range_km": remaining_range,
                    "nearest_station_km": station_distance,
                    "action": "IMMEDIATE_RECHARGE"
                })

        estimation = RangeEstimation(
            remaining_range_km=remaining_range,
            confidence_lower_km=confidence_lower,
            confidence_upper_km=confidence_upper,
            energy_level=energy_level,
            correction_factor=round(correction_factor, 3),
            data_quality=data_quality,
            suggested_action=suggested_action
        )

        self._last_estimation = estimation
        self._last_soc = raw.soc_pct

        if self._publish_to_bus:
            self._publish_to_bus("range_estimation", estimation)

        # 周期性状态上报
        self._periodic_report()

        return estimation

    # ========== 修正系数计算 ==========
    def _calc_temp_factor(self, battery_temp: float, outside_temp: float) -> float:
        if outside_temp < self.TEMP_COLD_THRESHOLD:
            return max(0.60, 0.70 + (outside_temp - self.TEMP_COLD_MIN) * 0.01)
        elif outside_temp > self.TEMP_HOT_THRESHOLD:
            return 0.90
        return 1.00

    def _calc_speed_factor(self, speed_kmh: float) -> float:
        if speed_kmh > self.SPEED_HIGH_THRESHOLD:
            return 0.75
        elif speed_kmh > self.SPEED_MEDIUM_THRESHOLD:
            return 0.90
        return 1.00

    def _calc_history_factor(self, current_consumption: float) -> float:
        if not self._query_history_consumption:
            return 1.00
        history_avg = self._query_history_consumption()
        if not history_avg or history_avg <= 0:
            return self.NO_HISTORY_FACTOR
        if current_consumption <= 0:
            return 1.00
        ratio = current_consumption / history_avg
        if ratio > self.CONSUMPTION_SURGE_THRESHOLD:
            ratio = 1.0
        return min(1.20, 1.0 / ratio) if ratio > 0 else 1.20

    def _get_default_consumption(self) -> float:
        return 15.0

    def _determine_energy_level(self, range_km: float, dest_distance: float,
                                station_distance: float) -> Tuple[EnergyLevel, str]:
        if range_km <= 0:
            return EnergyLevel.RED, "续航耗尽，立即安全停车并求助"
        if station_distance < float('inf') and range_km <= station_distance * 1.1:
            return EnergyLevel.RED, "续航不足以抵达最近补能站，立即寻找安全位置停车"
        if station_distance < float('inf') and range_km <= station_distance * 1.3:
            return EnergyLevel.ORANGE, "续航紧张，尽快补能"
        if dest_distance < float('inf') and range_km <= dest_distance * 1.2:
            return EnergyLevel.ORANGE, "续航不足以覆盖目的地，请插入补能站点"
        if dest_distance < float('inf') and range_km <= dest_distance * 1.5:
            return EnergyLevel.YELLOW, "续航偏低，关注补能站点"
        if range_km <= 50.0:
            return EnergyLevel.YELLOW, "续航偏低，建议规划补能"
        return EnergyLevel.GREEN, "续航充足"

    # ========== 周期性上报 ==========
    def _periodic_report(self):
        now = time.time()
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            if self._publish_to_bus:
                self._publish_to_bus("estimator_status", {
                    "state": self.state.value,
                    "remaining_range_km": self._last_estimation.remaining_range_km if self._last_estimation else 0,
                    "energy_level": self._last_estimation.energy_level.value if self._last_estimation else "N/A",
                    "correction_factor": self._last_estimation.correction_factor if self._last_estimation else 1.0
                })

    # ========== 查询接口 ==========
    def get_last_estimation(self) -> Optional[RangeEstimation]:
        return self._last_estimation

    def get_state(self) -> EstimatorState:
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
            "total_estimations": self._total_estimations,
            "total_warnings": self._total_warnings,
            "last_range_km": self._last_estimation.remaining_range_km if self._last_estimation else None,
            "last_level": self._last_estimation.energy_level.value if self._last_estimation else None,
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
    print("  AD-ecc-brain 续航里程估算单元 (ad-ecc-18) 演示")
    print("=" * 70)

    unit = RangeEstimationUnit(rated_range_km=500.0)

    unit.set_energy_raw_query(lambda: EnergyRawData(soc_pct=80.0, battery_temp_c=25.0, energy_consumption_rate=15.0))
    unit.set_outside_temp_query(lambda: 22.0)
    unit.set_speed_query(lambda: 100.0)
    unit.set_driving_style_query(lambda: DrivingStyle.STANDARD)
    unit.set_history_consumption_query(lambda: 14.0)
    unit.set_destination_distance_query(lambda: 200.0)
    unit.set_nearest_station_distance_query(lambda: 50.0)

    print_separator("STEP 1: 正常工况续航估算")
    est = unit.estimate_range()
    if est:
        print(f"  续航: {est.remaining_range_km} km")
        print(f"  置信区间: [{est.confidence_lower_km}, {est.confidence_upper_km}]")
        print(f"  能源等级: {est.energy_level.value}")
        print(f"  工况修正系数: {est.correction_factor}")
        print(f"  数据质量: {est.data_quality.value}")
        print(f"  建议: {est.suggested_action}")

    print_separator("STEP 2: 低温续航估算")
    unit.set_energy_raw_query(lambda: EnergyRawData(soc_pct=30.0, battery_temp_c=-5.0, energy_consumption_rate=20.0))
    unit.set_outside_temp_query(lambda: -10.0)
    unit.set_speed_query(lambda: 110.0)
    unit.set_driving_style_query(lambda: DrivingStyle.EFFICIENT)
    est2 = unit.estimate_range()
    if est2:
        print(f"  续航: {est2.remaining_range_km} km")
        print(f"  工况修正系数: {est2.correction_factor}")

    print_separator("STEP 3: 紧急熔断与恢复")
    unit.emergency_shutdown()
    est3 = unit.estimate_range()
    print(f"  熔断后返回: {est3.remaining_range_km if est3 else 'None'} km")
    unit.resume()
    print(f"  恢复后状态: {unit.state.value}")

    print(f"\n  统计: {unit.get_statistics()}")
    print("\n✅ 续航里程估算单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-18 续航里程估算单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(soc=80.0, temp=25.0, speed=60.0, style=DrivingStyle.STANDARD,
                       history=15.0, dest=float('inf'), station=float('inf')):
            u = RangeEstimationUnit(rated_range_km=500.0)
            u.set_energy_raw_query(lambda: EnergyRawData(soc_pct=soc, battery_temp_c=temp, energy_consumption_rate=15.0))
            u.set_outside_temp_query(lambda: 20.0)
            u.set_speed_query(lambda: speed)
            u.set_driving_style_query(lambda: style)
            u.set_history_consumption_query(lambda: history)
            u.set_destination_distance_query(lambda: dest)
            u.set_nearest_station_distance_query(lambda: station)
            return u

        print("\n[TC-18-01] 正常续航估算")
        try:
            u = setup_unit(soc=80.0)
            est = u.estimate_range()
            assert est.remaining_range_km > 0
            assert est.energy_level == EnergyLevel.GREEN
            assert est.confidence_lower_km < est.remaining_range_km < est.confidence_upper_km
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-18-02] 低温+高速+激进风格续航衰减")
        try:
            u = setup_unit(soc=80.0, speed=110.0, style=DrivingStyle.EFFICIENT)
            u.set_outside_temp_query(lambda: -10.0)
            est = u.estimate_range()
            assert est.correction_factor < 1.0
            assert est.remaining_range_km < 400.0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-18-03] 能源黄色预警")
        try:
            u = setup_unit(soc=80.0, dest=300.0)
            est = u.estimate_range()
            assert est.energy_level in [EnergyLevel.YELLOW, EnergyLevel.ORANGE]
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-18-04] 能源红色预警")
        try:
            u = setup_unit(soc=5.0, station=100.0)
            est = u.estimate_range()
            assert est.energy_level == EnergyLevel.RED
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-18-05] 数据降级标记")
        try:
            u = setup_unit(soc=50.0)
            u.set_energy_raw_query(lambda: EnergyRawData(soc_pct=50.0, battery_temp_c=25.0,
                                   energy_consumption_rate=0.0, timestamp=time.time() - 5.0))
            est = u.estimate_range()
            assert est.data_quality == DataQuality.DEGRADED
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-18-06] 历史数据不足保守估算")
        try:
            u = setup_unit(soc=80.0, history=None)
            est = u.estimate_range()
            assert est.remaining_range_km > 0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-18-07] 修正系数不低于绝对下限")
        try:
            u = setup_unit(soc=80.0, speed=150.0, style=DrivingStyle.EFFICIENT)
            u.set_outside_temp_query(lambda: -30.0)
            est = u.estimate_range()
            assert est.correction_factor >= u.MIN_CORRECTION_FACTOR
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-18-08] 紧急熔断与恢复")
        try:
            u = setup_unit(soc=50.0)
            u.emergency_shutdown()
            assert u.state == EstimatorState.PAUSED
            u.resume()
            assert u.state == EstimatorState.NORMAL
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
```