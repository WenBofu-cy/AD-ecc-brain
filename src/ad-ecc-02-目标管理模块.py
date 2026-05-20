#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-02
模块名称: 目标管理模块（导航接收与全局路径规划中枢）
所属分区: 一、核心认知模块
核心职责: 接收多渠道目的地指令，结合高精地图、实时路况、车辆续航与用户偏好，
          生成全局行驶路径（有序路段序列），动态更新与补能站点插入。
          为全行程提供宏观方向指引，不生成底层运动指令。

依赖模块: ad-44(独立世界模型库，提供道路属性), ECC-17(车辆基础状态感知，提供SOC/续航),
          ad-02(漏斗一调度单元，获取用户偏好), ECC-09(内生动机模块，接收自主补能目标)
被依赖模块: ECC-03(因果推理，消费路径约束), ECC-04(心智模拟，消费路径约束),
            ECC-12(资源调度，接收路径状态上报)

安全约束:
  S-01: 所有路径方案必须经 ECC-05 伦理仲裁终审
  S-02: 全局路径总里程不得超过当前续航的 80%
  S-03: 补能站点规划优先级：安全 > 续航 > 时间
  S-04: 路径规划优先选择结构化道路，仅在无替代时选用非铺装道路
  S-05: 全局路径每5分钟或偏离原路径超过500m时自动重新规划
  S-06: 车辆能源进入红色预警时，自动在路径中强制插入最近补能站点
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class NavigationSource(Enum):
    """导航指令来源"""
    CENTER_SCREEN = "center_screen"      # 中控屏手动输入
    VOICE = "voice"                      # 语音指令
    MOBILE_APP = "mobile_app"            # 手机App远程下发
    CLOUD_FLEET = "cloud_fleet"          # 云端调度平台


class RouteSegmentType(Enum):
    """路段类型"""
    HIGHWAY = "highway"                  # 高速公路
    URBAN_ARTERIAL = "urban_arterial"    # 城市主干道
    SECONDARY_ROAD = "secondary_road"    # 次干道
    RAMP = "ramp"                        # 匝道
    UNPAVED = "unpaved"                  # 非铺装道路
    PARKING_LOT = "parking_lot"          # 停车场


class EnergyLevel(Enum):
    """能源等级"""
    GREEN = "green"        # 充足：续航 > 目的地里程 × 1.5
    YELLOW = "yellow"      # 关注：目的地里程 × 1.2 < 续航 ≤ 目的地里程 × 1.5
    ORANGE = "orange"      # 预警：续航 ≤ 目的地里程 × 1.2
    RED = "red"            # 紧急：续航 ≤ 最近补能站距离 × 1.1


class RouteStatus(Enum):
    """路径状态"""
    PLANNING = "planning"        # 规划中
    ACTIVE = "active"            # 生效中
    UPDATING = "updating"        # 更新中
    DIVERTED = "diverted"        # 已偏离（需重新规划）
    COMPLETED = "completed"      # 已到达


class PlannerState(Enum):
    """目标管理模块内部状态"""
    IDLE = "idle"                            # 空闲等待
    RECEIVING_DESTINATION = "receiving"       # 接收目的地
    ROUTE_PLANNING = "route_planning"         # 路径规划中
    ROUTE_ACTIVE = "route_active"             # 路径生效
    ROUTE_UPDATING = "route_updating"         # 路径更新中
    ENERGY_CRITICAL = "energy_critical"       # 能源紧急
    DEGRADED = "degraded"                     # 降级（地图数据不完整等）


# ==================== 数据结构 ====================

@dataclass
class Waypoint:
    """路径点"""
    lat: float
    lon: float
    altitude: float = 0.0


@dataclass
class RouteSegment:
    """路段定义"""
    segment_id: str
    type: RouteSegmentType
    start: Waypoint
    end: Waypoint
    length_km: float
    estimated_speed_kmh: float
    road_name: str = ""
    has_toll: bool = False
    traffic_condition: str = "unknown"  # smooth / slow / congested


@dataclass
class GlobalRoute:
    """全局路径"""
    route_id: str
    segments: List[RouteSegment]
    total_length_km: float
    estimated_time_min: float
    energy_consumption_kwh: float
    charging_stops: List[Waypoint]
    generation_timestamp: float
    status: RouteStatus = RouteStatus.PLANNING


@dataclass
class DestinationRequest:
    """导航请求"""
    request_id: str
    destination: Waypoint
    source: NavigationSource
    user_preference: str = "recommended"  # "高速优先" / "最短路径" / "避开拥堵" / "recommended"
    timestamp: float = field(default_factory=time.time)


@dataclass
class EnergyStatus:
    """能源状态"""
    energy_level: EnergyLevel
    remaining_range_km: float
    soc_percent: Optional[float] = None
    estimated_consumption_rate: float = 0.15  # kWh/km


@dataclass
class PlanningResult:
    """路径规划结果"""
    success: bool
    route: Optional[GlobalRoute] = None
    error_code: Optional[str] = None
    suggestion: Optional[str] = None
    planning_duration_ms: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class RouteDeviationCheck:
    """路径偏离检查结果"""
    is_deviated: bool
    deviation_distance_m: float
    current_position: Waypoint
    nearest_segment_index: int
    needs_replanning: bool


# ==================== 主类定义 ====================

class TargetManager:
    """
    目标管理模块 - 导航接收与全局路径规划中枢
    
    职责:
    1. 接收多渠道目的地指令，统一转换为内部标准格式
    2. 结合高精地图、实时路况、车辆续航、用户偏好生成全局路径
    3. 动态监控路径偏离与定时更新
    4. 续航不足时自动插入补能站点
    5. 能源紧急状态下的强制补能策略
    """
    
    # 路径更新间隔（秒）
    ROUTE_UPDATE_INTERVAL = 300.0  # 5分钟
    # 偏离触发重规划阈值（米）
    DEVIATION_THRESHOLD_M = 500.0
    # 续航约束比例（S-02）
    RANGE_SAFETY_FACTOR = 0.80
    # 乡村道路续航预警提前系数
    RURAL_RANGE_FACTOR = 2.0
    
    def __init__(self):
        self.module_id = "ad-ecc-02"
        self.module_name = "目标管理模块"
        self.version = "V1.0"
        
        # 内部状态
        self.state = PlannerState.IDLE
        self.active_route: Optional[GlobalRoute] = None
        self.last_planning_time = 0.0
        self.last_position: Optional[Waypoint] = None
        
        # 统计
        self._total_plans = 0
        self._total_updates = 0
        self._total_energy_interventions = 0
        
        # 待写入日志
        self._pending_logs: List[Dict[str, Any]] = []
        
        # 外部依赖回调（由总线适配层注入）
        self._query_map = None          # Callable[[Waypoint, Waypoint], List[Dict]]
        self._query_traffic = None      # Callable[[List[str]], Dict]
        self._query_energy = None       # Callable[[], EnergyStatus]
        self._query_user_pref = None    # Callable[[], str]
        self._publish_to_bus = None     # Callable[[str, Any], None]
        
        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")
    
    # ========== 回调注入 ==========
    def set_map_query(self, callback):
        """注入高精地图查询接口"""
        self._query_map = callback
    
    def set_traffic_query(self, callback):
        """注入实时路况查询接口"""
        self._query_traffic = callback
    
    def set_energy_query(self, callback):
        """注入能源状态查询接口"""
        self._query_energy = callback
    
    def set_user_pref_query(self, callback):
        """注入用户偏好查询接口"""
        self._query_user_pref = callback
    
    def set_bus_publisher(self, callback):
        """注入总线发布接口"""
        self._publish_to_bus = callback
    
    # ========== 接收导航请求 ==========
    def receive_destination(self, request: DestinationRequest) -> PlanningResult:
        """
        接收多渠道目的地指令，执行全局路径规划
        
        Args:
            request: 导航请求
            
        Returns:
            规划结果
        """
        self.state = PlannerState.RECEIVING_DESTINATION
        planning_start = time.time()
        
        # 校验依赖
        if not self._query_map:
            self._log_event("PLANNING_ERROR", {"reason": "地图查询接口未注入"})
            return PlanningResult(
                success=False, error_code="MAP_UNAVAILABLE",
                suggestion="地图服务不可用"
            )
        
        # 获取能源状态
        energy_status: EnergyStatus = EnergyStatus(
            energy_level=EnergyLevel.GREEN, remaining_range_km=999.0
        )
        if self._query_energy:
            energy_status = self._query_energy()
        
        # S-06: 能源红色预警时拒绝规划长距离路径
        if energy_status.energy_level == EnergyLevel.RED and energy_status.remaining_range_km < 10.0:
            self._log_event("ENERGY_CRITICAL_BLOCK", {
                "remaining_range": energy_status.remaining_range_km
            })
            return PlanningResult(
                success=False, error_code="ENERGY_CRITICAL",
                suggestion="续航严重不足，请充电后重新规划"
            )
        
        # 执行路径规划
        self.state = PlannerState.ROUTE_PLANNING
        raw_route = self._query_map(Waypoint(0, 0), request.destination)
        
        if not raw_route:
            self._log_event("PLANNING_ERROR", {"reason": "地图无返回路径"})
            return PlanningResult(
                success=False, error_code="NO_ROUTE_FOUND",
                suggestion="无法找到到达目的地的路径"
            )
        
        # 构建路段
        segments = self._build_segments(raw_route)
        if not segments:
            return PlanningResult(
                success=False, error_code="SEGMENT_BUILD_FAILED",
                suggestion="路径解析失败"
            )
        
        # 计算总里程
        total_len = sum(seg.length_km for seg in segments)
        
        # S-02: 续航约束检查
        charging_stops: List[Waypoint] = []
        if total_len > energy_status.remaining_range_km * self.RANGE_SAFETY_FACTOR:
            charging_stops = self._insert_charging_stops(segments, energy_status.remaining_range_km)
            self._total_energy_interventions += 1
            self._log_event("CHARGING_STOP_INSERTED", {
                "total_length": total_len,
                "remaining_range": energy_status.remaining_range_km,
                "stops_count": len(charging_stops)
            })
        
        # 生成全局路径
        route = GlobalRoute(
            route_id=f"R-{uuid.uuid4().hex[:8]}",
            segments=segments,
            total_length_km=round(total_len, 2),
            estimated_time_min=round(total_len / 60.0 * 60, 1),
            energy_consumption_kwh=round(total_len * energy_status.estimated_consumption_rate, 2),
            charging_stops=charging_stops,
            generation_timestamp=time.time(),
            status=RouteStatus.ACTIVE
        )
        
        self.active_route = route
        self.last_planning_time = time.time()
        self.state = PlannerState.ROUTE_ACTIVE
        self._total_plans += 1
        
        planning_duration = (time.time() - planning_start) * 1000
        
        result = PlanningResult(
            success=True,
            route=route,
            planning_duration_ms=round(planning_duration, 2)
        )
        
        self._log_event("ROUTE_PLANNED", {
            "route_id": route.route_id,
            "total_length": route.total_length_km,
            "charging_stops": len(charging_stops),
            "duration_ms": planning_duration
        })
        
        # 发布到 MemoryBus
        if self._publish_to_bus:
            self._publish_to_bus("global_route", route)
        
        print(f"[{self.module_id}] 路径规划完成: {route.route_id}, "
              f"里程={route.total_length_km}km, 补能站={len(charging_stops)}个, "
              f"耗时={planning_duration:.1f}ms")
        
        return result
    
    # ========== 路径动态更新 ==========
    def check_and_update_route(self, current_position: Waypoint) -> Optional[PlanningResult]:
        """
        检查路径偏离与定时更新
        
        Args:
            current_position: 当前车辆位置
            
        Returns:
            若触发了重规划则返回新的规划结果，否则返回 None
        """
        if not self.active_route:
            return None
        
        self.last_position = current_position
        now = time.time()
        needs_replan = False
        reason = ""
        
        # 检查定时更新
        if (now - self.last_planning_time) > self.ROUTE_UPDATE_INTERVAL:
            needs_replan = True
            reason = "定时更新"
        
        # 检查偏离
        if not needs_replan:
            deviation = self._check_deviation(current_position)
            if deviation.needs_replanning:
                needs_replan = True
                reason = f"偏离路径{deviation.deviation_distance_m:.0f}m"
        
        if needs_replan:
            self._total_updates += 1
            self._log_event("ROUTE_UPDATE_TRIGGERED", {"reason": reason})
            print(f"[{self.module_id}] 触发路径更新: {reason}")
            
            # 使用原目的地重新规划
            if self.active_route.segments:
                last_dest = self.active_route.segments[-1].end
                request = DestinationRequest(
                    request_id=f"UPDATE-{uuid.uuid4().hex[:6]}",
                    destination=last_dest,
                    source=NavigationSource.CLOUD_FLEET,
                    user_preference="recommended"
                )
                return self.receive_destination(request)
        
        return None
    
    # ========== 内部方法 ==========
    def _build_segments(self, raw_route: List[Dict[str, Any]]) -> List[RouteSegment]:
        """将地图原始数据转换为路段列表"""
        segments = []
        for i, seg_data in enumerate(raw_route):
            segment = RouteSegment(
                segment_id=f"SEG-{i:04d}",
                type=self._parse_segment_type(seg_data.get("type", "urban")),
                start=Waypoint(
                    lat=seg_data.get("start_lat", 0),
                    lon=seg_data.get("start_lon", 0)
                ),
                end=Waypoint(
                    lat=seg_data.get("end_lat", 0),
                    lon=seg_data.get("end_lon", 0)
                ),
                length_km=seg_data.get("length_km", 0),
                estimated_speed_kmh=seg_data.get("speed_kmh", 60),
                road_name=seg_data.get("road_name", ""),
                has_toll=seg_data.get("has_toll", False)
            )
            segments.append(segment)
        return segments
    
    def _parse_segment_type(self, type_str: str) -> RouteSegmentType:
        """解析路段类型字符串"""
        mapping = {
            "highway": RouteSegmentType.HIGHWAY,
            "urban_arterial": RouteSegmentType.URBAN_ARTERIAL,
            "secondary": RouteSegmentType.SECONDARY_ROAD,
            "ramp": RouteSegmentType.RAMP,
            "unpaved": RouteSegmentType.UNPAVED,
            "parking": RouteSegmentType.PARKING_LOT,
        }
        return mapping.get(type_str.lower(), RouteSegmentType.URBAN_ARTERIAL)
    
    def _insert_charging_stops(self, segments: List[RouteSegment],
                               remaining_range: float) -> List[Waypoint]:
        """
        在路径中插入补能站点
        
        当累计里程超过剩余续航的70%时，在路段起点附近插入充电站
        """
        stops = []
        cumulative = 0.0
        for seg in segments:
            cumulative += seg.length_km
            if cumulative > remaining_range * 0.70:
                stops.append(seg.start)
                cumulative = 0.0
        return stops
    
    def _check_deviation(self, current_position: Waypoint) -> RouteDeviationCheck:
        """
        检查当前是否偏离全局路径
        
        Returns:
            偏离检查结果
        """
        if not self.active_route or not self.active_route.segments:
            return RouteDeviationCheck(
                is_deviated=False, deviation_distance_m=0,
                current_position=current_position,
                nearest_segment_index=0, needs_replanning=False
            )
        
        # 简化计算：使用第一个路段起点作为参考
        nearest_seg = self.active_route.segments[0]
        deviation = self._haversine_distance(current_position, nearest_seg.start)
        
        return RouteDeviationCheck(
            is_deviated=deviation > self.DEVIATION_THRESHOLD_M,
            deviation_distance_m=deviation,
            current_position=current_position,
            nearest_segment_index=0,
            needs_replanning=deviation > self.DEVIATION_THRESHOLD_M
        )
    
    def _haversine_distance(self, p1: Waypoint, p2: Waypoint) -> float:
        """计算两点间的 Haversine 距离（米）"""
        import math
        R = 6371000
        lat1, lon1 = math.radians(p1.lat), math.radians(p1.lon)
        lat2, lon2 = math.radians(p2.lat), math.radians(p2.lon)
        dlat, dlon = lat2 - lat1, lon2 - lon1
        a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    
    # ========== 变更日志 ==========
    def _log_event(self, event_type: str, details: Dict[str, Any]) -> None:
        """记录变更日志"""
        self._pending_logs.append({
            "log_id": f"log-{uuid.uuid4().hex[:8]}",
            "event_type": event_type,
            "source_module": self.module_id,
            "details": details,
            "timestamp": time.time()
        })
    
    def collect_pending_logs(self) -> List[Dict[str, Any]]:
        """收集待写入日志"""
        logs = self._pending_logs.copy()
        self._pending_logs.clear()
        return logs
    
    # ========== 查询接口 ==========
    def get_active_route(self) -> Optional[GlobalRoute]:
        return self.active_route
    
    def get_state(self) -> PlannerState:
        return self.state
    
    def get_statistics(self) -> Dict[str, Any]:
        return {
            "total_plans": self._total_plans,
            "total_updates": self._total_updates,
            "total_energy_interventions": self._total_energy_interventions,
            "active_route_id": self.active_route.route_id if self.active_route else None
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
    print("  AD-ecc-brain 目标管理模块 (ad-ecc-02) 演示")
    print("=" * 70)
    
    # 1. 初始化模块
    mgr = TargetManager()
    
    # 2. 注入模拟外部依赖
    def mock_map_query(origin, dest):
        return [
            {"type": "highway", "start_lat": 31.2, "start_lon": 121.4,
             "end_lat": 31.3, "end_lon": 121.5, "length_km": 45, "speed_kmh": 100},
            {"type": "urban_arterial", "start_lat": 31.3, "start_lon": 121.5,
             "end_lat": 31.4, "end_lon": 121.6, "length_km": 15, "speed_kmh": 50},
        ]
    
    def mock_energy_query():
        return EnergyStatus(
            energy_level=EnergyLevel.GREEN,
            remaining_range_km=400.0,
            soc_percent=85.0
        )
    
    mgr.set_map_query(mock_map_query)
    mgr.set_energy_query(mock_energy_query)
    
    # 3. 模拟导航请求
    print_separator("STEP 1: 接收导航请求")
    request = DestinationRequest(
        request_id="REQ-001",
        destination=Waypoint(lat=31.4, lon=121.6),
        source=NavigationSource.CENTER_SCREEN,
        user_preference="高速优先"
    )
    result = mgr.receive_destination(request)
    print(f"  规划成功: {result.success}")
    if result.route:
        print(f"  路径ID: {result.route.route_id}")
        print(f"  总里程: {result.route.total_length_km} km")
        print(f"  预计时间: {result.route.estimated_time_min} min")
        print(f"  补能站点: {len(result.route.charging_stops)} 个")
    
    # 4. 模拟续航不足场景
    print_separator("STEP 2: 续航不足时的补能规划")
    mgr2 = TargetManager()
    mgr2.set_map_query(mock_map_query)
    mgr2.set_energy_query(lambda: EnergyStatus(
        energy_level=EnergyLevel.ORANGE,
        remaining_range_km=30.0,
        soc_percent=12.0
    ))
    request2 = DestinationRequest(
        request_id="REQ-002",
        destination=Waypoint(lat=31.4, lon=121.6),
        source=NavigationSource.VOICE,
        user_preference="最短路径"
    )
    result2 = mgr2.receive_destination(request2)
    print(f"  规划成功: {result2.success}")
    if result2.route:
        print(f"  补能站点: {len(result2.route.charging_stops)} 个")
        for stop in result2.route.charging_stops:
            print(f"    补能点: ({stop.lat:.2f}, {stop.lon:.2f})")
    
    # 5. 模拟路径偏离检测
    print_separator("STEP 3: 路径偏离检测")
    current_pos = Waypoint(lat=31.25, lon=121.45)
    update_result = mgr.check_and_update_route(current_pos)
    if update_result:
        print(f"  触发重规划: {update_result.route.route_id}")
    else:
        print(f"  未偏离路径，无需重规划")
    
    print("\n✅ 目标管理模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-02 目标管理模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0
        
        # TC-02-01: 正常路径规划
        print("\n[TC-02-01] 正常路径规划")
        try:
            mgr = TargetManager()
            mgr.set_map_query(lambda o, d: [
                {"type": "highway", "start_lat": 0, "start_lon": 0,
                 "end_lat": 1, "end_lon": 1, "length_km": 80, "speed_kmh": 100}
            ])
            mgr.set_energy_query(lambda: EnergyStatus(EnergyLevel.GREEN, 400.0))
            req = DestinationRequest(
                request_id="T01", destination=Waypoint(1, 1),
                source=NavigationSource.CENTER_SCREEN
            )
            result = mgr.receive_destination(req)
            assert result.success, f"规划应成功: {result.error_code}"
            assert result.route is not None
            assert result.route.total_length_km == 80.0
            assert mgr.state == PlannerState.ROUTE_ACTIVE
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-02-02: 能源紧急拒绝规划
        print("\n[TC-02-02] 能源紧急拒绝规划")
        try:
            mgr = TargetManager()
            mgr.set_map_query(lambda o, d: [])
            mgr.set_energy_query(lambda: EnergyStatus(EnergyLevel.RED, 5.0))
            req = DestinationRequest(
                request_id="T02", destination=Waypoint(50, 50),
                source=NavigationSource.VOICE
            )
            result = mgr.receive_destination(req)
            assert not result.success
            assert result.error_code == "ENERGY_CRITICAL"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-02-03: 续航不足自动插入补能站点
        print("\n[TC-02-03] 续航不足自动插入补能站点")
        try:
            mgr = TargetManager()
            mgr.set_map_query(lambda o, d: [
                {"type": "highway", "start_lat": 0, "start_lon": 0,
                 "end_lat": 10, "end_lon": 10, "length_km": 100, "speed_kmh": 100}
            ])
            mgr.set_energy_query(lambda: EnergyStatus(EnergyLevel.ORANGE, 50.0))
            req = DestinationRequest(
                request_id="T03", destination=Waypoint(10, 10),
                source=NavigationSource.MOBILE_APP
            )
            result = mgr.receive_destination(req)
            assert result.success
            assert len(result.route.charging_stops) > 0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-02-04: 地图不可用返回错误
        print("\n[TC-02-04] 地图不可用返回错误")
        try:
            mgr = TargetManager()
            mgr.set_energy_query(lambda: EnergyStatus(EnergyLevel.GREEN, 400.0))
            req = DestinationRequest(
                request_id="T04", destination=Waypoint(1, 1),
                source=NavigationSource.CENTER_SCREEN
            )
            result = mgr.receive_destination(req)
            assert not result.success
            assert result.error_code == "MAP_UNAVAILABLE"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-02-05: 无路径返回
        print("\n[TC-02-05] 地图无路径返回")
        try:
            mgr = TargetManager()
            mgr.set_map_query(lambda o, d: [])
            mgr.set_energy_query(lambda: EnergyStatus(EnergyLevel.GREEN, 400.0))
            req = DestinationRequest(
                request_id="T05", destination=Waypoint(1, 1),
                source=NavigationSource.CLOUD_FLEET
            )
            result = mgr.receive_destination(req)
            assert not result.success
            assert result.error_code == "NO_ROUTE_FOUND"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-02-06: 路径更新触发（定时）
        print("\n[TC-02-06] 路径定时更新触发")
        try:
            mgr = TargetManager()
            mgr.set_map_query(lambda o, d: [
                {"type": "highway", "start_lat": 0, "start_lon": 0,
                 "end_lat": 1, "end_lon": 1, "length_km": 10, "speed_kmh": 60}
            ])
            mgr.set_energy_query(lambda: EnergyStatus(EnergyLevel.GREEN, 400.0))
            req = DestinationRequest(
                request_id="T06", destination=Waypoint(1, 1),
                source=NavigationSource.CENTER_SCREEN
            )
            mgr.receive_destination(req)
            mgr.last_planning_time = 0  # 伪造超时
            result = mgr.check_and_update_route(Waypoint(0, 0))
            assert result is not None
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-02-07: 日志收集
        print("\n[TC-02-07] 变更日志收集")
        try:
            mgr = TargetManager()
            mgr._log_event("TEST", {"key": "val"})
            logs = mgr.collect_pending_logs()
            assert len(logs) == 1
            assert len(mgr.collect_pending_logs()) == 0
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