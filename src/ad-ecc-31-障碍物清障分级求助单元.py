#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-31
模块名称: 障碍物清障分级求助单元
所属分区: 二、资源调度与安全（ECC-12 资源全域调度模块专项展开）
核心职责: 当自动驾驶车辆遭遇无法自主绕行的物理障碍物时，执行五层分级求助流程。依次
          尝试自主绕行、评估可移动性、求助车内人员、求助路人、向远程车主推送决策选项，
          直至最终上报云端救援平台并进入安全停靠状态。该模块是系统在无人状态下主动
          寻求物理世界协助的核心机制，确保车辆不会因单一障碍物而陷入永久停滞。

依赖模块:
    ECC-01(情境解析模块，提供障碍物检测与属性),
    ad-44(独立世界模型库，提供障碍物材质/重量/尺寸估计),
    ECC-28(无标线路段虚拟车道划分单元，提供可通行区域),
    ECC-12(资源调度模块，汇总求助状态与资源调度),
    ECC-17(车辆基础状态感知单元，提供车上人员检测),
    ad-46(情绪意图感知库，提供路人情绪与配合度估计)
被依赖模块:
    ECC-02(目标管理模块，重新规划绕行路径),
    ECC-09(内生动机模块，求助耗尽后触发返航评估),
    ECC-12(资源调度模块，执行对外求助的具体动作)

安全约束:
  S-01: 任何求助行为不得以牺牲人员安全为代价。障碍物评估为危险品时，绝对禁止人员靠近或搬移
  S-02: 车内求助与路人求助为软性请求，系统不得通过锁死车门、强制制动等方式胁迫人员协助
  S-03: 路人求助时播放语音音量不得超过环境噪音15dB以上，单次求助时长不超过30秒，间隔不低于2分钟
  S-04: 远程车主求助必须在车主App中明确提示"自动驾驶车辆遇阻"，并提供实时场景快照
  S-05: 辅助设备清障范围须严格限制在障碍物本身，不得对道路设施、其他车辆或人员造成二次伤害
  S-06: 所有求助层级、人员响应、超时、拒绝事件全量写入 ad-51 变更日志，不可篡改，供事后审计
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class ClearanceState(Enum):
    IDLE_MONITOR = "idle_monitor"
    AUTO_DETOUR = "auto_detour"
    MOVABILITY_CHECK = "movability_check"
    ASK_OCCUPANT = "ask_occupant"
    ASK_BYSTANDER = "ask_bystander"
    ASK_OWNER = "ask_owner"
    CLOUD_RESCUE = "cloud_rescue"
    CLEARING = "clearing"
    SYSTEM_PAUSED = "system_paused"


class HelpLevel(Enum):
    LEVEL_1_DETOUR = "自主绕行"
    LEVEL_2_MOVABILITY = "可移动性评估"
    LEVEL_3A_OCCUPANT = "车内人员求助"
    LEVEL_3B_DEVICE = "辅助设备清障"
    LEVEL_3C_BYSTANDER = "路人求助"
    LEVEL_4_OWNER = "远程车主求助"
    LEVEL_5_CLOUD = "上报云端救援"


class ObstacleType(Enum):
    NATURAL = "自然散落物"
    VEHICLE_DEBRIS = "车辆遗落物"
    MANMADE = "人为放置物"
    TEMP_BARRIER = "临时隔离设施"
    HAZARDOUS = "危险品"


class OwnerDecision(Enum):
    REROUTE = "A-更换路线绕行"
    WAIT = "B-原地等待救援"
    AUTO_RETURN = "C-自动返航"


# ==================== 数据结构 ====================

@dataclass
class ObstacleReport:
    obstacle_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    dimensions: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    obstacle_type: ObstacleType = ObstacleType.NATURAL
    blocks_all_traversable: bool = True
    timestamp: float = field(default_factory=time.time)


@dataclass
class ObstaclePhysics:
    material: str = ""
    estimated_weight_kg: float = 999.0
    estimated_size_m: float = 999.0
    is_movable: bool = False
    is_hazardous: bool = False
    is_sharp: bool = False


@dataclass
class OccupantDetection:
    has_occupants: bool = False
    occupant_count: int = 0
    occupant_type: str = "unknown"


@dataclass
class BystanderInfo:
    person_id: str = ""
    position: Tuple[float, float] = (0.0, 0.0)
    distance_m: float = 0.0
    facing_vehicle: bool = False
    is_moving: bool = False
    emotion: str = "平静"
    cooperation_willingness: float = 0.5


@dataclass
class AuxDeviceStatus:
    device_id: str = ""
    is_available: bool = False
    battery_pct: float = 0.0
    max_payload_kg: float = 5.0


@dataclass
class OwnerCommStatus:
    is_online: bool = False
    last_communication_time: float = 0.0
    signal_strength: str = "normal"


@dataclass
class ClearanceAction:
    obstacle_id: str = ""
    executor: str = ""
    action_description: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class HelpStatusUpdate:
    current_level: HelpLevel = HelpLevel.LEVEL_1_DETOUR
    attempted_levels: List[HelpLevel] = field(default_factory=list)
    elapsed_time_s: float = 0.0
    result: str = "进行中"
    timestamp: float = field(default_factory=time.time)


@dataclass
class ExhaustionNotification:
    final_status: str = "所有手段耗尽"
    suggested_action: str = "触发返航评估"
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class ObstacleClearanceUnit:

    DETOUR_TIMEOUT = 30.0
    MOVABILITY_TIMEOUT = 5.0
    OCCUPANT_TIMEOUT = 120.0
    DEVICE_TIMEOUT = 180.0
    BYSTANDER_TIMEOUT = 300.0
    OWNER_TIMEOUT = 300.0

    MAX_MANUAL_WEIGHT_KG = 15.0
    MAX_MANUAL_SIZE_M = 1.5
    MIN_AUX_BATTERY_PCT = 30.0
    SHOULDER_WIDTH_THRESHOLD_M = 1.5
    OWNER_RETRY_INTERVAL = 1800.0

    BYSTANDER_CALL_MAX_DURATION = 30.0
    BYSTANDER_CALL_MIN_INTERVAL = 120.0

    def __init__(self):
        self.module_id = "ad-ecc-31"
        self.module_name = "障碍物清障分级求助单元"
        self.version = "V1.0"

        self.state = ClearanceState.IDLE_MONITOR
        self._attempted_levels: List[HelpLevel] = []
        self._help_start_time: float = 0.0
        self._current_obstacle: Optional[ObstacleReport] = None
        self._owner_retry_timer: float = 0.0
        self._last_bystander_call_time: float = 0.0
        self._bystander_call_active: bool = False

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_obstacle_report = None
        self._query_obstacle_physics = None
        self._query_traversable_map = None
        self._query_occupant_detection = None
        self._query_bystanders = None
        self._query_aux_device_status = None
        self._query_owner_comm_status = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_obstacle_report_query(self, callback): self._query_obstacle_report = callback
    def set_obstacle_physics_query(self, callback): self._query_obstacle_physics = callback
    def set_traversable_map_query(self, callback): self._query_traversable_map = callback
    def set_occupant_detection_query(self, callback): self._query_occupant_detection = callback
    def set_bystanders_query(self, callback): self._query_bystanders = callback
    def set_aux_device_status_query(self, callback): self._query_aux_device_status = callback
    def set_owner_comm_status_query(self, callback): self._query_owner_comm_status = callback
    def set_bus_publisher(self, callback): self._publish_to_bus = callback

    # ========== 主循环 ==========
    def run_clearance_cycle(self) -> Optional[HelpStatusUpdate]:
        if self.state == ClearanceState.SYSTEM_PAUSED:
            return None

        if self.state == ClearanceState.CLOUD_RESCUE:
            if time.time() - self._owner_retry_timer >= self.OWNER_RETRY_INTERVAL:
                self._owner_retry_timer = time.time()
                self._attempt_owner_contact()
            return self._build_status_update()

        if self.state == ClearanceState.IDLE_MONITOR:
            report = self._query_obstacle_report() if self._query_obstacle_report else None
            if report and report.blocks_all_traversable:
                self._current_obstacle = report
                self._attempted_levels = [HelpLevel.LEVEL_1_DETOUR]
                self._help_start_time = time.time()
                self.state = ClearanceState.AUTO_DETOUR
                self._publish_action("ECC-02", f"请求绕行障碍物{report.obstacle_id}")

        elif self.state == ClearanceState.AUTO_DETOUR:
            traversable = self._query_traversable_map() if self._query_traversable_map else {}
            elapsed = time.time() - self._help_start_time
            if traversable.get("detour_available", False):
                self._log_event("DETOUR_SUCCESS", {"obstacle_id": self._current_obstacle.obstacle_id if self._current_obstacle else ""})
                self._reset_to_idle()
            elif elapsed > self.DETOUR_TIMEOUT:
                self.state = ClearanceState.MOVABILITY_CHECK
                self._attempted_levels.append(HelpLevel.LEVEL_2_MOVABILITY)

        elif self.state == ClearanceState.MOVABILITY_CHECK:
            if self._current_obstacle:
                physics = self._query_obstacle_physics(self._current_obstacle.obstacle_id) if self._query_obstacle_physics else ObstaclePhysics()
                if physics.is_hazardous or physics.is_sharp:
                    self._log_event("HAZARDOUS_OBSTACLE", {"obstacle_id": self._current_obstacle.obstacle_id})
                    self.state = ClearanceState.ASK_OWNER
                    self._attempted_levels.append(HelpLevel.LEVEL_4_OWNER)
                    self._help_start_time = time.time()
                elif physics.is_movable and physics.estimated_weight_kg < self.MAX_MANUAL_WEIGHT_KG and physics.estimated_size_m < self.MAX_MANUAL_SIZE_M:
                    aux = self._query_aux_device_status() if self._query_aux_device_status else AuxDeviceStatus()
                    if aux.is_available and aux.battery_pct > self.MIN_AUX_BATTERY_PCT:
                        self._attempted_levels.append(HelpLevel.LEVEL_3B_DEVICE)
                        self.state = ClearanceState.CLEARING
                        self._publish_action("AUX_DEVICE", f"启动辅助设备清障")
                        self._help_start_time = time.time()
                    else:
                        occ = self._query_occupant_detection() if self._query_occupant_detection else OccupantDetection()
                        if occ.has_occupants:
                            self.state = ClearanceState.ASK_OCCUPANT
                            self._attempted_levels.append(HelpLevel.LEVEL_3A_OCCUPANT)
                        else:
                            self.state = ClearanceState.ASK_BYSTANDER
                            self._attempted_levels.append(HelpLevel.LEVEL_3C_BYSTANDER)
                        self._help_start_time = time.time()
                else:
                    self.state = ClearanceState.ASK_OWNER
                    self._attempted_levels.append(HelpLevel.LEVEL_4_OWNER)
                    self._help_start_time = time.time()

        elif self.state == ClearanceState.ASK_OCCUPANT:
            elapsed = time.time() - self._help_start_time
            if self._check_clearance_done():
                self._reset_to_idle()
            elif elapsed > self.OCCUPANT_TIMEOUT:
                self._log_event("OCCUPANT_TIMEOUT", {})
                self._transition_after_occupant()

        elif self.state == ClearanceState.CLEARING:
            elapsed = time.time() - self._help_start_time
            if self._check_clearance_done():
                self._publish_clearance_done()
                self._reset_to_idle()
            elif elapsed > self.DEVICE_TIMEOUT:
                self._log_event("DEVICE_TIMEOUT", {})
                self._transition_after_occupant()

        elif self.state == ClearanceState.ASK_BYSTANDER:
            elapsed = time.time() - self._help_start_time
            bystanders = self._query_bystanders() if self._query_bystanders else []
            if not bystanders:
                self.state = ClearanceState.ASK_OWNER
                self._attempted_levels.append(HelpLevel.LEVEL_4_OWNER)
                self._help_start_time = time.time()
            elif self._check_clearance_done():
                self._reset_to_idle()
            elif elapsed > self.BYSTANDER_TIMEOUT:
                self._log_event("BYSTANDER_TIMEOUT", {})
                self.state = ClearanceState.ASK_OWNER
                self._attempted_levels.append(HelpLevel.LEVEL_4_OWNER)
                self._help_start_time = time.time()
            else:
                self._manage_bystander_call(bystanders)

        elif self.state == ClearanceState.ASK_OWNER:
            elapsed = time.time() - self._help_start_time
            comm = self._query_owner_comm_status() if self._query_owner_comm_status else OwnerCommStatus()
            if self._check_clearance_done():
                self._reset_to_idle()
            elif not comm.is_online:
                self.state = ClearanceState.CLOUD_RESCUE
                self._attempted_levels.append(HelpLevel.LEVEL_5_CLOUD)
                self._owner_retry_timer = time.time()
                self._publish_to_bus("exhaustion_notification", ExhaustionNotification())
            elif elapsed > self.OWNER_TIMEOUT:
                self._log_event("OWNER_TIMEOUT", {})
                self.state = ClearanceState.CLOUD_RESCUE
                self._attempted_levels.append(HelpLevel.LEVEL_5_CLOUD)
                self._owner_retry_timer = time.time()
                self._publish_to_bus("exhaustion_notification", ExhaustionNotification())

        return self._build_status_update()

    # ========== 辅助方法 ==========
    def _transition_after_occupant(self):
        bystanders = self._query_bystanders() if self._query_bystanders else []
        if bystanders:
            self.state = ClearanceState.ASK_BYSTANDER
            self._attempted_levels.append(HelpLevel.LEVEL_3C_BYSTANDER)
        else:
            self.state = ClearanceState.ASK_OWNER
            self._attempted_levels.append(HelpLevel.LEVEL_4_OWNER)
        self._help_start_time = time.time()

    def _manage_bystander_call(self, bystanders: List[BystanderInfo]):
        now = time.time()
        if self._bystander_call_active:
            if now - self._help_start_time > self.BYSTANDER_CALL_MAX_DURATION:
                self._bystander_call_active = False
                self._last_bystander_call_time = now
        else:
            if now - self._last_bystander_call_time >= self.BYSTANDER_CALL_MIN_INTERVAL:
                best = max(bystanders, key=lambda b: b.cooperation_willingness)
                self._publish_action("EXTERNAL_SPEAKER", f"请求附近人员协助清理障碍物，目标距离{best.distance_m:.0f}m")
                self._bystander_call_active = True
                self._help_start_time = now

    def _check_clearance_done(self) -> bool:
        report = self._query_obstacle_report() if self._query_obstacle_report else None
        return report is None or not report.blocks_all_traversable

    def _publish_clearance_done(self):
        if self._publish_to_bus and self._current_obstacle:
            self._publish_to_bus("clearance_confirmation", {
                "obstacle_id": self._current_obstacle.obstacle_id,
                "status": "CLEARED"
            })

    def _reset_to_idle(self):
        self.state = ClearanceState.IDLE_MONITOR
        self._current_obstacle = None
        self._attempted_levels = []

    def _attempt_owner_contact(self):
        comm = self._query_owner_comm_status() if self._query_owner_comm_status else OwnerCommStatus()
        if comm.is_online and self._publish_to_bus:
            self._publish_to_bus("owner_retry_contact", {"message": "重新尝试联系车主"})

    def _publish_action(self, executor: str, description: str):
        if self._publish_to_bus and self._current_obstacle:
            action = ClearanceAction(
                obstacle_id=self._current_obstacle.obstacle_id,
                executor=executor,
                action_description=description
            )
            self._publish_to_bus("clearance_action", action)

    def _build_status_update(self) -> HelpStatusUpdate:
        elapsed = time.time() - self._help_start_time if self._help_start_time > 0 else 0.0
        return HelpStatusUpdate(
            current_level=self._attempted_levels[-1] if self._attempted_levels else HelpLevel.LEVEL_1_DETOUR,
            attempted_levels=self._attempted_levels,
            elapsed_time_s=round(elapsed, 1),
            result="已完成" if self.state == ClearanceState.IDLE_MONITOR else "进行中"
        )

    # ========== 查询接口 ==========
    def get_state(self) -> ClearanceState:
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
        return {"state": self.state.value}

    def emergency_shutdown(self):
        self.state = ClearanceState.SYSTEM_PAUSED
        print(f"[{self.module_id}] 紧急熔断，暂停所有求助动作")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 障碍物清障分级求助单元 (ad-ecc-31) 演示")
    print("=" * 70)

    unit = ObstacleClearanceUnit()

    obstacle_present = [True]
    detour_available = [False]
    clearance_done = [False]

    unit.set_obstacle_report_query(lambda: ObstacleReport(
        obstacle_id="OBS-001",
        blocks_all_traversable=obstacle_present[0] and not clearance_done[0]
    ) if obstacle_present[0] else None)
    unit.set_obstacle_physics_query(lambda oid: ObstaclePhysics(
        material="树枝", estimated_weight_kg=5.0, estimated_size_m=1.0, is_movable=True
    ))
    unit.set_traversable_map_query(lambda: {"detour_available": detour_available[0]})
    unit.set_occupant_detection_query(lambda: OccupantDetection(has_occupants=False))
    unit.set_bystanders_query(lambda: [])
    unit.set_aux_device_status_query(lambda: AuxDeviceStatus(is_available=False))
    unit.set_owner_comm_status_query(lambda: OwnerCommStatus(is_online=False))

    print_separator("STEP 1: 自主绕行失败 → 可移动性评估 → 无车内人员 → 无路人 → 车主离线 → 云端救援")
    for _ in range(6):
        unit.run_clearance_cycle()
        print(f"  状态: {unit.state.value}")
        if unit.state == ClearanceState.CLOUD_RESCUE:
            break

    print_separator("STEP 2: 清障完成，恢复正常监控")
    clearance_done[0] = True
    unit.run_clearance_cycle()
    print(f"  状态: {unit.state.value}")

    print("\n✅ 障碍物清障分级求助单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-31 障碍物清障分级求助单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(block=True, detour=False, movable=True, hazardous=False,
                       has_occupants=False, has_bystanders=False, device_available=False,
                       owner_online=False):
            u = ObstacleClearanceUnit()
            u.set_obstacle_report_query(lambda: ObstacleReport(
                obstacle_id="OBS-TEST", blocks_all_traversable=block
            ) if block else None)
            u.set_obstacle_physics_query(lambda oid: ObstaclePhysics(
                estimated_weight_kg=5.0 if movable else 100.0,
                estimated_size_m=1.0 if movable else 3.0,
                is_movable=movable, is_hazardous=hazardous
            ))
            u.set_traversable_map_query(lambda: {"detour_available": detour})
            u.set_occupant_detection_query(lambda: OccupantDetection(has_occupants=has_occupants))
            u.set_bystanders_query(lambda: [BystanderInfo(person_id="P1", distance_m=5.0)] if has_bystanders else [])
            u.set_aux_device_status_query(lambda: AuxDeviceStatus(is_available=device_available, battery_pct=80.0))
            u.set_owner_comm_status_query(lambda: OwnerCommStatus(is_online=owner_online))
            return u

        print("\n[TC-31-01] 自主绕行成功 → 返回IDLE")
        try:
            u = setup_unit(detour=True)
            u.run_clearance_cycle()
            u.run_clearance_cycle()
            assert u.state == ClearanceState.IDLE_MONITOR
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-31-02] 障碍物可移动+车内有人 → ASK_OCCUPANT")
        try:
            u = setup_unit(has_occupants=True)
            for _ in range(3):
                u.run_clearance_cycle()
            assert u.state == ClearanceState.ASK_OCCUPANT
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-31-03] 车内求助超时+有路人 → ASK_BYSTANDER")
        try:
            u = setup_unit(has_occupants=True, has_bystanders=True)
            for _ in range(3):
                u.run_clearance_cycle()
            u._help_start_time = time.time() - u.OCCUPANT_TIMEOUT - 1
            u.run_clearance_cycle()
            assert u.state == ClearanceState.ASK_BYSTANDER
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-31-04] 危险品 → 跳过人员求助，直接进入ASK_OWNER")
        try:
            u = setup_unit(hazardous=True)
            for _ in range(3):
                u.run_clearance_cycle()
            assert u.state == ClearanceState.ASK_OWNER
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-31-05] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == ClearanceState.SYSTEM_PAUSED
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-31-06] 辅助设备可用 → 进入CLEARING")
        try:
            u = setup_unit(device_available=True)
            for _ in range(3):
                u.run_clearance_cycle()
            assert u.state == ClearanceState.CLEARING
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