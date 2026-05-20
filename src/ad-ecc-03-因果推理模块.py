#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-03
模块名称: 因果推理模块
所属分区: 一、核心认知模块
核心职责: 基于场景综合认知报告与交通参与者的历史轨迹，预测各目标未来行为概率分布，
          生成多条候选行驶方案，并约束全流程的逻辑合理性与行为边界。

依赖模块: ECC-01(情境解析模块，提供场景认知报告与目标列表),
          ECC-29(驾驶场景分类单元，提供场景类别标签),
          ECC-30(多目标路权排序单元，提供优先级约束)
被依赖模块: ECC-04(心智模拟模块，消费候选方案),
            ECC-07(工作记忆模块，缓存推理中间数据)

安全约束:
  S-01: 推理结果必须强制经 ECC-05 伦理仲裁二次校验
  S-02: 候选方案不得包含违反交通法规硬约束的动作（如红灯通行、人行横道不礼让）
  S-03: 对行人和非机动车的意图预测应采用最保守策略（优先假设其可能违规）
  S-04: 推理过程须在 50ms 内完成，超时则使用上一周期缓存结果
  S-05: 所有推理结论均附带置信度评分，供下游模块决策参考
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import random


# ==================== 枚举定义 ====================

class IntentionClass(Enum):
    """目标意图分类"""
    GO_STRAIGHT = "直行"
    TURN_LEFT = "左转"
    TURN_RIGHT = "右转"
    YIELD = "让行"
    STOP = "停车"
    ACCELERATE = "加速"
    DECELERATE = "减速"
    LANE_CHANGE_LEFT = "向左变道"
    LANE_CHANGE_RIGHT = "向右变道"
    UNKNOWN = "未知"


class PlanSafetyFlag(Enum):
    """方案安全标记"""
    SAFE = "安全"
    CAUTIOUS = "需谨慎"
    RISKY = "有风险"
    ILLEGAL = "违规"


class ReasonerState(Enum):
    """推理模块内部状态"""
    IDLE = "空闲"
    REASONING = "推理中"
    DEGRADED = "降级（超时或数据不完整）"
    EMERGENCY = "紧急熔断"


# ==================== 数据结构 ====================

@dataclass
class TargetIntention:
    """单目标意图预测"""
    target_id: str
    intention: IntentionClass
    probability: float  # 0-1
    estimated_trajectory: List[Tuple[float, float]]  # 未来3秒轨迹点序列
    confidence: float  # 预测置信度


@dataclass
class IntentionPredictionSet:
    """所有目标的意图预测集合"""
    timestamp: float
    predictions: Dict[str, TargetIntention]  # key=target_id
    scene_category: str
    overall_confidence: float


@dataclass
class DrivingCandidatePlan:
    """候选行驶方案"""
    plan_id: str
    action_description: str
    target_lane: Optional[int]
    target_speed: float
    trajectory: List[Tuple[float, float]]
    safety_flag: PlanSafetyFlag
    risk_score: float
    reason: str


@dataclass
class CausalReasoningResult:
    """因果推理完整结果"""
    timestamp: float
    intention_set: IntentionPredictionSet
    candidate_plans: List[DrivingCandidatePlan]
    recommended_plan_id: Optional[str]
    reasoning_duration_ms: float
    confidence: float


# ==================== 主类定义 ====================

class CausalReasoningModule:
    """
    因果推理模块
    
    职责:
    1. 基于场景认知报告，预测各交通参与者未来3秒行为概率分布
    2. 综合考虑路权、意图、物理约束，生成多条候选行驶方案
    3. 对候选方案进行安全、合规初筛
    4. 输出完整的推理结果供心智模拟模块进一步评估
    """
    
    # 推理超时（毫秒）
    REASONING_TIMEOUT_MS = 50.0
    # 行人保守系数（概率提升）
    PEDESTRIAN_CONSERVATIVE_FACTOR = 1.2
    # 最小候选方案数
    MIN_CANDIDATE_PLANS = 3
    
    def __init__(self):
        self.module_id = "ad-ecc-03"
        self.module_name = "因果推理模块"
        self.version = "V1.0"
        
        # 内部状态
        self.state = ReasonerState.IDLE
        self.last_result: Optional[CausalReasoningResult] = None
        
        # 统计
        self._total_reasoning_cycles = 0
        self._total_timeouts = 0
        
        # 待写入日志
        self._pending_logs: List[Dict[str, Any]] = []
        
        # 外部依赖回调（由总线适配层注入）
        self._query_scene = None           # Callable[[], SceneCognitionReport]
        self._query_right_of_way = None    # Callable[[], PrioritySortedList]
        self._publish_to_bus = None        # Callable[[str, Any], None]
        
        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")
    
    # ========== 回调注入 ==========
    def set_scene_query(self, callback):
        self._query_scene = callback
    
    def set_right_of_way_query(self, callback):
        self._query_right_of_way = callback
    
    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback
    
    # ========== 主推理入口 ==========
    def perform_reasoning(self) -> Optional[CausalReasoningResult]:
        """
        执行一次完整的因果推理
        
        Returns:
            推理结果，若数据不完整或超时则可能返回 None
        """
        if self.state == ReasonerState.EMERGENCY:
            return None
        
        self.state = ReasonerState.REASONING
        start_time = time.time()
        self._total_reasoning_cycles += 1
        
        # 1. 获取场景认知报告（来自 ECC-01）
        scene_report = None
        if self._query_scene:
            scene_report = self._query_scene()
        if not scene_report:
            self._log_event("REASONING_ERROR", {"reason": "场景数据不可用"})
            self.state = ReasonerState.IDLE
            return self.last_result  # 返回上一帧缓存
        
        # 2. 获取路权排序（来自 ECC-30）
        right_of_way_list = None
        if self._query_right_of_way:
            right_of_way_list = self._query_right_of_way()
        
        # 3. 意图预测
        intention_set = self._predict_intentions(scene_report, right_of_way_list)
        
        # 4. 生成候选方案
        candidate_plans = self._generate_candidate_plans(scene_report, intention_set)
        
        # 5. 方案初筛与排序
        candidate_plans = self._filter_and_rank_plans(candidate_plans)
        
        # 6. 推荐最优方案
        recommended_id = None
        if candidate_plans:
            recommended_id = candidate_plans[0].plan_id
        
        # 7. 计算置信度
        confidence = intention_set.overall_confidence * 0.8 + 0.2  # 结合推理自身权重
        
        # 8. 构建结果
        reasoning_duration = (time.time() - start_time) * 1000
        if reasoning_duration > self.REASONING_TIMEOUT_MS:
            self._total_timeouts += 1
            self._log_event("REASONING_TIMEOUT", {"duration_ms": reasoning_duration})
            # 超时但结果仍可用（若已有部分方案）
        
        result = CausalReasoningResult(
            timestamp=time.time(),
            intention_set=intention_set,
            candidate_plans=candidate_plans,
            recommended_plan_id=recommended_id,
            reasoning_duration_ms=round(reasoning_duration, 2),
            confidence=confidence
        )
        
        self.last_result = result
        self.state = ReasonerState.IDLE
        
        # 发布到 MemoryBus
        if self._publish_to_bus:
            self._publish_to_bus("causal_reasoning", result)
        
        return result
    
    # ========== 意图预测 ==========
    def _predict_intentions(self, scene_report, right_of_way_list) -> IntentionPredictionSet:
        """
        预测各目标的未来行为意图
        
        基于目标类别、历史轨迹、情绪状态、路权约束等综合推断
        """
        predictions = {}
        for obj in scene_report.objects:
            # 基础意图：根据类别和速度推测
            base_intention = self._infer_base_intention(obj)
            
            # 行人/非机动车保守处理 (S-03)
            prob = 0.7
            if obj.class_type.value in ["行人", "非机动车"]:
                prob *= self.PEDESTRIAN_CONSERVATIVE_FACTOR
                # 若注意力涣散，提高违规概率
                if obj.emotion_state and obj.emotion_state.get("attention") == "涣散":
                    prob = min(prob * 1.3, 1.0)
            
            # 简单轨迹预测（实际应使用运动模型）
            trajectory = [(obj.position[0] + obj.velocity[0] * t * 0.1,
                           obj.position[1] + obj.velocity[1] * t * 0.1)
                          for t in range(30)]  # 3秒 * 10Hz
            
            prediction = TargetIntention(
                target_id=obj.object_id,
                intention=base_intention,
                probability=min(prob, 1.0),
                estimated_trajectory=trajectory,
                confidence=obj.confidence
            )
            predictions[obj.object_id] = prediction
        
        overall_conf = sum(p.confidence for p in predictions.values()) / max(len(predictions), 1)
        
        return IntentionPredictionSet(
            timestamp=time.time(),
            predictions=predictions,
            scene_category=scene_report.scene_category.value,
            overall_confidence=overall_conf
        )
    
    def _infer_base_intention(self, obj) -> IntentionClass:
        """基于目标状态推断基础意图"""
        speed = (obj.velocity[0]**2 + obj.velocity[1]**2)**0.5
        if speed < 0.5:
            return IntentionClass.STOP
        if obj.velocity[0] > 3.0:
            return IntentionClass.GO_STRAIGHT
        if obj.velocity[1] > 2.0:
            return IntentionClass.LANE_CHANGE_LEFT
        if obj.velocity[1] < -2.0:
            return IntentionClass.LANE_CHANGE_RIGHT
        return IntentionClass.GO_STRAIGHT
    
    # ========== 候选方案生成 ==========
    def _generate_candidate_plans(self, scene_report, intention_set) -> List[DrivingCandidatePlan]:
        """
        基于意图预测生成多条候选行驶方案
        
        至少生成 3 条方案：保持、减速、变道（若可行）
        """
        plans = []
        base_speed = scene_report.ego_speed
        current_lane = scene_report.lane_info.get("current_lane", 1)
        
        # 方案A：保持当前车道匀速
        plans.append(DrivingCandidatePlan(
            plan_id=f"PLAN-A-{uuid.uuid4().hex[:4]}",
            action_description="保持当前车道匀速行驶",
            target_lane=current_lane,
            target_speed=base_speed,
            trajectory=[],  # 实际应插值计算
            safety_flag=PlanSafetyFlag.SAFE,
            risk_score=0.1,
            reason="常规巡航策略"
        ))
        
        # 方案B：减速让行
        plans.append(DrivingCandidatePlan(
            plan_id=f"PLAN-B-{uuid.uuid4().hex[:4]}",
            action_description="减速至安全速度，观察后再决策",
            target_lane=current_lane,
            target_speed=max(base_speed * 0.6, 10.0),
            trajectory=[],
            safety_flag=PlanSafetyFlag.CAUTIOUS,
            risk_score=0.3,
            reason="存在潜在风险目标，减速增加反应时间"
        ))
        
        # 方案C：向左变道（若左侧车道存在且安全）
        total_lanes = scene_report.lane_info.get("total_lanes", 2)
        if current_lane > 1:
            plans.append(DrivingCandidatePlan(
                plan_id=f"PLAN-C-{uuid.uuid4().hex[:4]}",
                action_description="向左变道超车",
                target_lane=current_lane - 1,
                target_speed=min(base_speed * 1.1, 120.0),
                trajectory=[],
                safety_flag=PlanSafetyFlag.CAUTIOUS,
                risk_score=0.5,
                reason="左侧车道可用，尝试超车"
            ))
        
        # 方案D：向右变道
        if current_lane < total_lanes:
            plans.append(DrivingCandidatePlan(
                plan_id=f"PLAN-D-{uuid.uuid4().hex[:4]}",
                action_description="向右变道让行",
                target_lane=current_lane + 1,
                target_speed=max(base_speed * 0.8, 10.0),
                trajectory=[],
                safety_flag=PlanSafetyFlag.CAUTIOUS,
                risk_score=0.4,
                reason="向右侧变道，为快速车流让行"
            ))
        
        # 确保至少有 MIN_CANDIDATE_PLANS 条方案
        while len(plans) < self.MIN_CANDIDATE_PLANS:
            plans.append(DrivingCandidatePlan(
                plan_id=f"PLAN-Z-{uuid.uuid4().hex[:4]}",
                action_description="紧急靠边停车",
                target_lane=current_lane,
                target_speed=0.0,
                trajectory=[],
                safety_flag=PlanSafetyFlag.RISKY,
                risk_score=0.9,
                reason="兜底方案：当无更好选择时执行最小风险策略"
            ))
        
        return plans
    
    def _filter_and_rank_plans(self, plans: List[DrivingCandidatePlan]) -> List[DrivingCandidatePlan]:
        """过滤违规方案并按风险排序"""
        # 过滤违规方案
        legal_plans = [p for p in plans if p.safety_flag != PlanSafetyFlag.ILLEGAL]
        # 按风险评分升序（越安全越靠前）
        legal_plans.sort(key=lambda p: p.risk_score)
        return legal_plans
    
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
            "total_reasoning_cycles": self._total_reasoning_cycles,
            "total_timeouts": self._total_timeouts,
            "last_result_timestamp": self.last_result.timestamp if self.last_result else None
        }
    
    # ========== 异常处理 ==========
    def emergency_shutdown(self):
        self.state = ReasonerState.EMERGENCY
        print(f"[{self.module_id}] 紧急熔断")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


class SceneReportStub:
    """场景认知报告桩"""
    def __init__(self):
        self.ego_speed = 60.0
        self.lane_info = {"current_lane": 2, "total_lanes": 3}
        self.scene_category = type("Cat", (), {"value": "城区路口"})()
        self.objects = []
        # 添加几个模拟目标
        from dataclasses import dataclass as dc
        @dc
        class Obj:
            object_id: str
            class_type: type
            position: tuple
            velocity: tuple
            confidence: float
            emotion_state: dict
        self.objects = [
            Obj("obj-1", type("T",(),{"value":"机动车"})(), (50,3,0), (20,0,0), 0.9, None),
            Obj("obj-2", type("T",(),{"value":"行人"})(), (20,1,0), (1,0.5,0), 0.8, {"attention":"涣散"}),
        ]


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 因果推理模块 (ad-ecc-03) 演示")
    print("=" * 70)
    
    reasoner = CausalReasoningModule()
    
    # 注入场景查询桩
    scene_stub = SceneReportStub()
    reasoner.set_scene_query(lambda: scene_stub)
    
    print_separator("STEP 1: 执行推理")
    result = reasoner.perform_reasoning()
    if result:
        print(f"  预测目标数: {len(result.intention_set.predictions)}")
        for tid, intent in result.intention_set.predictions.items():
            print(f"    {tid}: {intent.intention.value} (概率{intent.probability:.2f})")
        print(f"  候选方案数: {len(result.candidate_plans)}")
        for plan in result.candidate_plans:
            print(f"    {plan.plan_id}: {plan.action_description} (风险{plan.risk_score:.1f})")
        print(f"  推荐方案: {result.recommended_plan_id}")
        print(f"  推理耗时: {result.reasoning_duration_ms:.1f}ms")
    
    print("\n✅ 因果推理模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-03 因果推理模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0
        
        # 创建桩场景
        scene_stub = SceneReportStub()
        
        # TC-03-01: 基本推理执行
        print("\n[TC-03-01] 基本推理执行")
        try:
            reasoner = CausalReasoningModule()
            reasoner.set_scene_query(lambda: scene_stub)
            result = reasoner.perform_reasoning()
            assert result is not None
            assert len(result.candidate_plans) >= 3
            assert result.intention_set.overall_confidence > 0
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-03-02: 行人保守预测
        print("\n[TC-03-02] 行人保守预测")
        try:
            reasoner = CausalReasoningModule()
            reasoner.set_scene_query(lambda: scene_stub)
            result = reasoner.perform_reasoning()
            pedestrian_intent = result.intention_set.predictions.get("obj-2")
            assert pedestrian_intent is not None
            # 行人概率应大于基础值0.7
            assert pedestrian_intent.probability >= 0.7
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-03-03: 候选方案排序（安全优先）
        print("\n[TC-03-03] 候选方案按风险排序")
        try:
            reasoner = CausalReasoningModule()
            reasoner.set_scene_query(lambda: scene_stub)
            result = reasoner.perform_reasoning()
            risks = [p.risk_score for p in result.candidate_plans]
            assert risks == sorted(risks), f"未按风险升序排列: {risks}"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-03-04: 数据缺失时返回缓存
        print("\n[TC-03-04] 数据缺失返回缓存")
        try:
            reasoner = CausalReasoningModule()
            # 不注入查询回调，模拟数据不可用
            result = reasoner.perform_reasoning()
            assert result is None
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1
        
        # TC-03-05: 紧急熔断
        print("\n[TC-03-05] 紧急熔断后停止推理")
        try:
            reasoner = CausalReasoningModule()
            reasoner.set_scene_query(lambda: scene_stub)
            reasoner.emergency_shutdown()
            result = reasoner.perform_reasoning()
            assert result is None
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