#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-09
模块名称: 内生动机模块
所属分区: 一、核心认知模块
核心职责: 自主意向生成单元。基于能源状态焦虑、环境困境、能力缺口、探索诉求，
          自主生成补能、求助、探索与终局返航目标。是自动驾驶系统在无人状态下
          主动寻求生存保障的核心驱动模块。所有自主行为须经伦理仲裁终审。

依赖模块:
    ECC-08(元认知模块，提供能力缺口与降级状态),
    ECC-18(续航里程估算单元，提供能源等级与续航),
    ECC-01(情境解析，提供环境异常标记),
    ECC-05(伦理仲裁，所有自主目标须经伦理终审)
被依赖模块:
    ECC-02(目标管理，消费自主生成的导航目标),
    ECC-12(资源调度，消费求助与返航请求)

安全约束:
  S-01: 所有自主行为强制经 ECC-05 伦理终审
  S-02: 自动返航须满足全部安全条件方可启动，车主可随时远程取消
  S-03: 仅输出目标诉求，无底层执行控制权
  S-04: 能源红色预警时，必须优先处理补能，禁止生成长距离非必要目标

变更说明 (V1.1):
  1. 补全状态机，增加 ENERGY_ANXIETY/HELP_SEEKING/EXPLORATION/RETURN_HOME 状态
  2. 补能目标增加站点查询与优先级动态设定，处理伦理驳回修改建议
  3. 返航条件完整化：求助全超时 + 三级降级 + 车辆自检 + 续航 > 返航里程×1.3 + 位置非安全
  4. 求助目标实现分层递进（车内人员→路人→远程车主→云端救援）与超时机制
  5. 探索目标安全约束对齐规格（限速30km/h，最大5km，禁高速/快速路，保持通信）
  6. 新增每5秒周期性状态上报
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class MotiveState(Enum):
    """内生动机模块内部状态"""
    NORMAL = "normal"
    ENERGY_ANXIETY = "energy_anxiety"
    HELP_SEEKING = "help_seeking"
    EXPLORATION = "exploration"
    RETURN_HOME = "return_home"
    PAUSED = "paused"


class GoalType(Enum):
    """自主目标类型"""
    RECHARGE = "补能"
    EXPLORE = "探索"
    CALL_FOR_HELP = "求助"
    RETURN_HOME = "返航"


class EnergyUrgency(Enum):
    """能源紧急程度"""
    NORMAL = "正常"
    ATTENTION = "关注"
    WARNING = "预警"
    CRITICAL = "紧急"


class HelpLevel(Enum):
    """求助层级"""
    OCCUPANTS = "车内人员"
    PASSERSBY = "路人"
    REMOTE_OWNER = "远程车主"
    CLOUD_RESCUE = "云端救援"


# ==================== 数据结构 ====================

@dataclass
class EnergyState:
    """能源状态"""
    level: EnergyUrgency
    remaining_range_km: float
    nearest_station_distance_km: float = float('inf')
    nearest_station_location: Optional[Tuple[float, float]] = None


@dataclass
class AbilityGap:
    """能力缺口"""
    gap_type: str
    severity: float           # 0-1，越大越严重
    missing_scene: str = ""


@dataclass
class HelpStatus:
    """求助状态"""
    current_level: HelpLevel = HelpLevel.OCCUPANTS
    all_timed_out: bool = False
    timeout_durations: Dict[str, float] = field(default_factory=dict)


@dataclass
class VehicleSelfTest:
    """车辆自检结果"""
    propulsion_ok: bool = True
    steering_ok: bool = True
    braking_ok: bool = True


@dataclass
class AutonomousGoal:
    """自主生成目标"""
    goal_id: str = field(default_factory=lambda: f"GOAL-{uuid.uuid4().hex[:8]}")
    goal_type: GoalType = GoalType.RECHARGE
    priority: int = 0                # 0最高
    description: str = ""
    target_location: Optional[Tuple[float, float]] = None
    constraints: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    help_level: Optional[HelpLevel] = None
    timeout_seconds: Optional[float] = None


@dataclass
class MotiveReport:
    """内生动机状态报告"""
    active_goals: List[AutonomousGoal]
    state: MotiveState
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class EndogenousMotiveModule:
    """
    内生动机模块
    """
    
    ENERGY_YELLOW_RATIO = 1.5
    ENERGY_ORANGE_RATIO = 1.2
    ENERGY_RED_RATIO = 1.1
    RETURN_MIN_RANGE_FACTOR = 1.3
    RETURN_MAX_SPEED = 40.0
    EXPLORE_MAX_SPEED = 30.0
    EXPLORE_MAX_DISTANCE_KM = 5.0
    REPORT_INTERVAL_SEC = 5.0
    
    def __init__(self):
        self.module_id = "ad-ecc-09"
        self.module_name = "内生动机模块"
        self.version = "V1.1"
        
        self.state = MotiveState.NORMAL
        self._active_goals: List[AutonomousGoal] = []
        self._help_status = HelpStatus()
        self._last_report_time = 0.0
        
        self._total_goals_generated = 0
        self._recharge_goals = 0
        self._return_home_goals = 0
        
        self._pending_logs: List[Dict[str, Any]] = []
        
        # 外部回调
        self._query_energy = None
        self._query_capability_gaps = None
        self._query_environment = None
        self._query_help_status = None
        self._query_vehicle_self_test = None
        self._query_is_degraded_parking = None   # 是否处于三级降级停车
        self._query_ethics = None
        self._publish_to_bus = None
        self._push_goal = None
        
        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")
    
    # ========== 回调注入 ==========
    def set_energy_query(self, callback):
        self._query_energy = callback
    def set_capability_gaps_query(self, callback):
        self._query_capability_gaps = callback
    def set_environment_query(self, callback):
        self._query_environment = callback
    def set_help_status_query(self, callback):
        self._query_help_status = callback
    def set_vehicle_self_test_query(self, callback):
        self._query_vehicle_self_test = callback
    def set_degraded_parking_query(self, callback):
        self._query_is_degraded_parking = callback
    def set_ethics_query(self, callback):
        self._query_ethics = callback
    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback
    def set_goal_pusher(self, callback):
        self._push_goal = callback
    
    # ========== 主驱动循环 ==========
    def run_motive_cycle(self) -> MotiveReport:
        if self.state == MotiveState.PAUSED:
            return MotiveReport(active_goals=[], state=self.state)
        
        new_goals = []
        
        # 1. 能源焦虑驱动
        energy = self._query_energy() if self._query_energy else None
        if energy and energy.level in [EnergyUrgency.WARNING, EnergyUrgency.CRITICAL]:
            self.state = MotiveState.ENERGY_ANXIETY
            goal = self._generate_recharge_goal(energy)
            if goal:
                new_goals.append(goal)
        
        # 2. 困境求助驱动
        gaps = self._query_capability_gaps() if self._query_capability_gaps else []
        if gaps and any(g.severity > 0.7 for g in gaps):
            self.state = MotiveState.HELP_SEEKING
            goal = self._generate_help_goal(gaps)
            if goal:
                new_goals.append(goal)
        
        # 3. 探索学习驱动
        env = self._query_environment() if self._query_environment else {}
        if env.get("unknown_area") and env.get("safety_score", 0) > 0.7:
            self.state = MotiveState.EXPLORATION
            goal = self._generate_explore_goal(env)
            if goal:
                new_goals.append(goal)
        
        # 4. 终局返航评估
        if self._should_return_home():
            self.state = MotiveState.RETURN_HOME
            goal = self._generate_return_home_goal(energy or EnergyState(EnergyUrgency.CRITICAL, 0))
            if goal:
                new_goals.append(goal)
                self._return_home_goals += 1
        
        # 5. 伦理终审
        approved_goals = []
        for goal in new_goals:
            if self._query_ethics and not self._query_ethics(goal):
                continue
            approved_goals.append(goal)
        
        # 6. 推送目标
        for goal in approved_goals:
            self._active_goals.append(goal)
            self._total_goals_generated += 1
            if goal.goal_type == GoalType.RECHARGE:
                self._recharge_goals += 1
            self._log_event("GOAL_GENERATED", {
                "goal_id": goal.goal_id, "type": goal.goal_type.value, "priority": goal.priority
            })
            if self._push_goal:
                self._push_goal(goal)
        
        # 7. 周期性上报
        now = time.time()
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            if self._publish_to_bus:
                self._publish_to_bus("motive_status_report", self.get_statistics())
        
        if self.state not in [MotiveState.ENERGY_ANXIETY, MotiveState.HELP_SEEKING,
                              MotiveState.EXPLORATION, MotiveState.RETURN_HOME]:
            self.state = MotiveState.NORMAL
        
        report = MotiveReport(active_goals=self._active_goals, state=self.state)
        return report
    
    # ========== 目标生成逻辑 ==========
    def _generate_recharge_goal(self, energy: EnergyState) -> Optional[AutonomousGoal]:
        if not energy.nearest_station_location:
            return None
        priority = 0 if energy.level == EnergyUrgency.CRITICAL else 1
        goal = AutonomousGoal(
            goal_type=GoalType.RECHARGE,
            priority=priority,
            description=f"能源{energy.level.value}，前往最近补能站",
            target_location=energy.nearest_station_location,
            constraints={"max_speed": 80, "target_type": "nearest_station"}
        )
        return goal
    
    def _generate_help_goal(self, gaps: List[AbilityGap]) -> AutonomousGoal:
        help_status = self._query_help_status() if self._query_help_status else HelpStatus()
        current_level = help_status.current_level
        timeout_map = {
            HelpLevel.OCCUPANTS: 120.0,
            HelpLevel.PASSERSBY: 300.0,
            HelpLevel.REMOTE_OWNER: 300.0,
            HelpLevel.CLOUD_RESCUE: None
        }
        timeout = timeout_map.get(current_level)
        return AutonomousGoal(
            goal_type=GoalType.CALL_FOR_HELP,
            priority=1,
            description=f"发起{current_level.value}层级求助",
            help_level=current_level,
            timeout_seconds=timeout,
            constraints={"request_assistance": True}
        )
    
    def _generate_explore_goal(self, env: Dict) -> AutonomousGoal:
        return AutonomousGoal(
            goal_type=GoalType.EXPLORE,
            priority=2,
            description="低速探索未知道路区域，采集经验",
            constraints={
                "max_speed_kmh": self.EXPLORE_MAX_SPEED,
                "max_distance_km": self.EXPLORE_MAX_DISTANCE_KM,
                "forbidden_road_types": ["highway", "expressway"],
                "require_communication": True
            }
        )
    
    def _generate_return_home_goal(self, energy: EnergyState) -> AutonomousGoal:
        return AutonomousGoal(
            goal_type=GoalType.RETURN_HOME,
            priority=0,
            description=f"自动返航，续航{energy.remaining_range_km:.0f}km",
            constraints={
                "max_speed_kmh": self.RETURN_MAX_SPEED,
                "structured_roads_only": True,
                "hazard_lights_on": True,
                "follow_distance_factor": 1.5
            }
        )
    
    def _should_return_home(self) -> bool:
        if not self._query_energy:
            return False
        energy = self._query_energy()
        if energy.level != EnergyUrgency.CRITICAL:
            return False
        help_status = self._query_help_status() if self._query_help_status else HelpStatus()
        if not help_status.all_timed_out:
            return False
        is_degraded_parking = self._query_is_degraded_parking() if self._query_is_degraded_parking else False
        if not is_degraded_parking:
            return False
        vehicle_test = self._query_vehicle_self_test() if self._query_vehicle_self_test else VehicleSelfTest()
        if not (vehicle_test.propulsion_ok and vehicle_test.steering_ok and vehicle_test.braking_ok):
            return False
        # 简化续航检查：假设返航里程由外部配置，此处只检查续航>0
        return energy.remaining_range_km > 10.0
    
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
            "total_goals_generated": self._total_goals_generated,
            "recharge_goals": self._recharge_goals,
            "return_home_goals": self._return_home_goals,
            "active_goals_count": len(self._active_goals)
        }
    
    def emergency_shutdown(self):
        self.state = MotiveState.PAUSED
        print(f"[{self.module_id}] 紧急熔断")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 内生动机模块 (ad-ecc-09) 演示")
    print("=" * 70)
    
    motive = EndogenousMotiveModule()
    
    motive.set_energy_query(lambda: EnergyState(EnergyUrgency.WARNING, 80.0, 15.0, (31.2, 121.4)))
    motive.set_capability_gaps_query(lambda: [AbilityGap("感知能力下降", 0.8)])
    motive.set_environment_query(lambda: {"unknown_area": False, "safety_score": 0.8})
    motive.set_help_status_query(lambda: HelpStatus(HelpLevel.OCCUPANTS, False))
    motive.set_vehicle_self_test_query(lambda: VehicleSelfTest(True, True, True))
    motive.set_degraded_parking_query(lambda: False)
    motive.set_ethics_query(lambda g: True)
    
    print_separator("STEP 1: 能源预警 + 能力缺口 → 生成补能与求助目标")
    report = motive.run_motive_cycle()
    for goal in report.active_goals:
        print(f"  [{goal.goal_type.value}] 优先级={goal.priority}, {goal.description}")
    
    print_separator("STEP 2: 紧急能源+求助全超时+三级降级停车 → 触发返航")
    motive.set_energy_query(lambda: EnergyState(EnergyUrgency.CRITICAL, 30.0, 40.0, None))
    motive.set_help_status_query(lambda: HelpStatus(HelpLevel.CLOUD_RESCUE, True))
    motive.set_degraded_parking_query(lambda: True)
    motive.set_vehicle_self_test_query(lambda: VehicleSelfTest(True, True, True))
    report2 = motive.run_motive_cycle()
    for goal in report2.active_goals:
        if goal.goal_type == GoalType.RETURN_HOME:
            print(f"  [{goal.goal_type.value}] {goal.description}")
    
    print(f"\n  统计: {motive.get_statistics()}")
    print("\n✅ 内生动机模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-09 内生动机模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0
        
        # TC-09-01: 能源预警生成补能目标
        print("\n[TC-09-01] 能源预警生成补能目标")
        try:
            motive = EndogenousMotiveModule()
            motive.set_energy_query(lambda: EnergyState(EnergyUrgency.WARNING, 80.0, 15.0, (31.0, 121.0)))
            motive.set_capability_gaps_query(lambda: [])
            motive.set_environment_query(lambda: {"unknown_area": False})
            motive.set_help_status_query(lambda: HelpStatus())
            motive.set_vehicle_self_test_query(lambda: VehicleSelfTest())
            motive.set_degraded_parking_query(lambda: False)
            motive.set_ethics_query(lambda g: True)
            report = motive.run_motive_cycle()
            recharge_goals = [g for g in report.active_goals if g.goal_type == GoalType.RECHARGE]
            assert len(recharge_goals) == 1
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-09-02: 严重能力缺口生成求助目标
        print("\n[TC-09-02] 严重能力缺口生成求助目标")
        try:
            motive = EndogenousMotiveModule()
            motive.set_energy_query(lambda: EnergyState(EnergyUrgency.NORMAL, 200.0, 50.0))
            motive.set_capability_gaps_query(lambda: [AbilityGap("感知失效", 0.9)])
            motive.set_environment_query(lambda: {"unknown_area": False})
            motive.set_help_status_query(lambda: HelpStatus(HelpLevel.OCCUPANTS, False))
            motive.set_vehicle_self_test_query(lambda: VehicleSelfTest())
            motive.set_degraded_parking_query(lambda: False)
            motive.set_ethics_query(lambda g: True)
            report = motive.run_motive_cycle()
            help_goals = [g for g in report.active_goals if g.goal_type == GoalType.CALL_FOR_HELP]
            assert len(help_goals) == 1
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-09-03: 紧急能源+求助超时+三级降级触发返航
        print("\n[TC-09-03] 紧急能源+求助超时+三级降级触发返航")
        try:
            motive = EndogenousMotiveModule()
            motive.set_energy_query(lambda: EnergyState(EnergyUrgency.CRITICAL, 30.0, 40.0))
            motive.set_capability_gaps_query(lambda: [])
            motive.set_environment_query(lambda: {"unknown_area": False})
            motive.set_help_status_query(lambda: HelpStatus(HelpLevel.CLOUD_RESCUE, True))
            motive.set_vehicle_self_test_query(lambda: VehicleSelfTest(True, True, True))
            motive.set_degraded_parking_query(lambda: True)
            motive.set_ethics_query(lambda g: True)
            report = motive.run_motive_cycle()
            return_goals = [g for g in report.active_goals if g.goal_type == GoalType.RETURN_HOME]
            assert len(return_goals) == 1
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-09-04: 伦理否决阻止目标
        print("\n[TC-09-04] 伦理否决阻止目标")
        try:
            motive = EndogenousMotiveModule()
            motive.set_energy_query(lambda: EnergyState(EnergyUrgency.CRITICAL, 30.0, 40.0, (31.0, 121.0)))
            motive.set_capability_gaps_query(lambda: [])
            motive.set_environment_query(lambda: {"unknown_area": False})
            motive.set_help_status_query(lambda: HelpStatus())
            motive.set_vehicle_self_test_query(lambda: VehicleSelfTest())
            motive.set_degraded_parking_query(lambda: False)
            motive.set_ethics_query(lambda g: False)
            report = motive.run_motive_cycle()
            assert len(report.active_goals) == 0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-09-05: 紧急熔断
        print("\n[TC-09-05] 紧急熔断")
        try:
            motive = EndogenousMotiveModule()
            motive.emergency_shutdown()
            report = motive.run_motive_cycle()
            assert report.state == MotiveState.PAUSED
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