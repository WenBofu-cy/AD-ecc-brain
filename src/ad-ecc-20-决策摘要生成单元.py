#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-20
模块名称: 决策摘要生成单元
所属分区: 七、系统运维与日志追溯
核心职责: 为每个关键驾驶决策生成标准化的结构化追溯记录。决策摘要是事故回溯、责任判定、
          离线复盘与系统审计的核心数据来源。每条摘要包含决策时间戳、场景快照哈希、决策
          类型、触发主因、引用的法规条目与经验条目、候选方案排名与综合置信度评分。存储于
          本地安全分区，事故前后数据锁定不可覆写。

依赖模块:
    ECC-04(心智模拟，提供最优方案与候选方案排名),
    ECC-05(伦理仲裁，提供最终裁决结果),
    ECC-01(情境解析，提供场景快照),
    ECC-03(因果推理，提供触发主因)
被依赖模块:
    ECC-23(行车日志与责任判定数据留存单元，消费决策摘要序列),
    ECC-08(元认知，消费决策摘要进行偏差分析),
    ad-51(记忆变更日志追溯单元，归档决策摘要)

安全约束:
  S-01: 决策摘要存储于本地安全分区，存储周期 ≥ 6个月。事故相关的摘要锁定后 ≥ 3年不可覆写
  S-02: 决策摘要一旦生成即不可修改。本模块不提供摘要修改或删除接口
  S-03: 事故触发时（碰撞信号或三级降级），须立即锁定事故前后各60秒内的所有决策摘要
  S-04: 摘要中的场景快照哈希用于后续审计时的数据完整性校验
  S-05: 摘要不得包含驾驶员身份、精确 GPS 坐标等隐私数据
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import hashlib
import json


# ==================== 枚举定义 ====================

class SummaryState(Enum):
    NORMAL = "normal"
    GENERATING = "generating"
    LOCKED = "locked"
    PAUSED = "paused"


class DecisionType(Enum):
    CRUISE = "巡航"
    LANE_CHANGE = "变道"
    BRAKE = "制动"
    TURN = "转弯"
    PARK = "停车"
    CHARGING = "补能"
    EMERGENCY_AVOIDANCE = "紧急避险"


class ArbitrationResult(Enum):
    APPROVED = "放行"
    REJECTED = "否决"
    MODIFIED = "修正"


class RegulationRigidity(Enum):
    HARD = "硬约束"
    SOFT = "软约束"


# ==================== 数据结构 ====================

@dataclass
class TriggerCause:
    event_type: str = "UNKNOWN"
    target_id: Optional[str] = None
    target_class: Optional[str] = None
    critical_ttc: Optional[float] = None


@dataclass
class RegulationReference:
    regulation_id: str = ""
    rule_summary: str = ""
    rigidity: RegulationRigidity = RegulationRigidity.SOFT


@dataclass
class ExperienceReference:
    experience_id: str = ""
    experience_summary: str = ""
    reference_weight: float = 0.0


@dataclass
class CandidatePlanRanking:
    plan_id: str = ""
    rank: int = 0
    composite_score: float = 0.0
    safety_score: float = 0.0
    compliance_score: float = 0.0
    efficiency_score: float = 0.0
    comfort_score: float = 0.0
    is_selected: bool = False


@dataclass
class OptimalPlanDetail:
    plan_id: str = ""
    action_summary: str = ""
    trajectory_summary: str = ""


@dataclass
class ArbitrationDetail:
    conclusion: ArbitrationResult = ArbitrationResult.APPROVED
    reason: str = ""
    modification: Optional[str] = None


@dataclass
class ConfidenceDetail:
    c_total: float = 0.0
    c_scene: float = 0.0
    c_perception: float = 0.0
    c_experience: float = 0.0
    c_compliance: float = 0.0


@dataclass
class DecisionSummary:
    summary_id: str = ""
    decision_timestamp: float = 0.0
    scene_hash: str = ""
    decision_type: DecisionType = DecisionType.CRUISE
    trigger_cause: Optional[TriggerCause] = None
    regulation_references: List[RegulationReference] = field(default_factory=list)
    experience_references: List[ExperienceReference] = field(default_factory=list)
    candidate_rankings: List[CandidatePlanRanking] = field(default_factory=list)
    optimal_plan: Optional[OptimalPlanDetail] = None
    arbitration: Optional[ArbitrationDetail] = None
    confidence: Optional[ConfidenceDetail] = None
    decision_duration_ms: float = 0.0
    summary_generated_at: float = 0.0
    is_locked: bool = False
    lock_reason: str = ""


# ==================== 主类定义 ====================

class DecisionSummaryGenerator:

    LOCK_WINDOW_SECONDS = 60
    MAX_CACHE_SIZE = 7200
    REPORT_INTERVAL_SEC = 30
    MAX_WRITE_RETRIES = 3
    WRITE_BUFFER_TIMEOUT_SEC = 30

    def __init__(self):
        self.module_id = "ad-ecc-20"
        self.module_name = "决策摘要生成单元"
        self.version = "V1.0"

        self.state = SummaryState.NORMAL
        self._summary_counter = 0
        self._cache: List[DecisionSummary] = []
        self._write_buffer: List[DecisionSummary] = []
        self._buffer_start_time: float = 0.0
        self._last_report_time: float = 0.0

        self._total_generated = 0
        self._total_locked = 0

        self._pending_logs: List[Dict[str, Any]] = []

        self._query_optimal_plan = None
        self._query_candidate_rankings = None
        self._query_arbitration = None
        self._query_scene_snapshot = None
        self._query_trigger_cause = None
        self._query_confidence = None
        self._publish_to_bus = None

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成")

    # ========== 回调注入 ==========
    def set_optimal_plan_query(self, callback):
        self._query_optimal_plan = callback

    def set_candidate_rankings_query(self, callback):
        self._query_candidate_rankings = callback

    def set_arbitration_query(self, callback):
        self._query_arbitration = callback

    def set_scene_snapshot_query(self, callback):
        self._query_scene_snapshot = callback

    def set_trigger_cause_query(self, callback):
        self._query_trigger_cause = callback

    def set_confidence_query(self, callback):
        self._query_confidence = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 事故锁定 ==========
    def trigger_crash_lock(self, event_timestamp: float, lock_reason: str = "碰撞事件"):
        self.state = SummaryState.LOCKED
        lock_start = event_timestamp - self.LOCK_WINDOW_SECONDS
        lock_end = event_timestamp + self.LOCK_WINDOW_SECONDS

        locked_count = 0
        for summary in self._cache:
            if lock_start <= summary.decision_timestamp <= lock_end:
                summary.is_locked = True
                summary.lock_reason = lock_reason
                locked_count += 1

        self._total_locked += locked_count
        self._log_event("CRASH_LOCKED", {
            "event_timestamp": event_timestamp,
            "window": f"[{lock_start}, {lock_end}]",
            "locked_count": locked_count,
            "reason": lock_reason
        })

        if self._publish_to_bus:
            self._publish_to_bus("crash_lock_notification", {
                "lock_window_start": lock_start,
                "lock_window_end": lock_end,
                "locked_summaries": locked_count,
                "reason": lock_reason
            })

        self.state = SummaryState.NORMAL

    # ========== 主摘要生成入口 ==========
    def generate_summary(self) -> Optional[DecisionSummary]:
        if self.state == SummaryState.PAUSED:
            return None

        self.state = SummaryState.GENERATING
        self._summary_counter += 1
        self._total_generated += 1

        now = time.time()

        optimal_plan = self._query_optimal_plan() if self._query_optimal_plan else {}
        candidate_data = self._query_candidate_rankings() if self._query_candidate_rankings else []
        arbitration_data = self._query_arbitration() if self._query_arbitration else {}
        scene_data = self._query_scene_snapshot() if self._query_scene_snapshot else {}
        trigger_data = self._query_trigger_cause() if self._query_trigger_cause else {}
        confidence_data = self._query_confidence() if self._query_confidence else {}

        scene_hash = self._hash_scene(scene_data)

        trigger_cause = TriggerCause(
            event_type=trigger_data.get("event_type", "UNKNOWN"),
            target_id=trigger_data.get("target_id"),
            target_class=trigger_data.get("target_class"),
            critical_ttc=trigger_data.get("critical_ttc")
        )

        regulation_refs = self._parse_regulation_refs(arbitration_data, scene_data)
        experience_refs = self._parse_experience_refs(optimal_plan)
        candidate_rankings = self._parse_candidate_rankings(candidate_data, optimal_plan.get("plan_id", ""))

        optimal_plan_detail = OptimalPlanDetail(
            plan_id=optimal_plan.get("plan_id", ""),
            action_summary=optimal_plan.get("action_summary", ""),
            trajectory_summary=optimal_plan.get("trajectory_summary", "")
        )

        arbitration_detail = ArbitrationDetail(
            conclusion=self._parse_arbitration_result(arbitration_data.get("conclusion", "放行")),
            reason=arbitration_data.get("reason", ""),
            modification=arbitration_data.get("modification")
        )

        confidence_detail = ConfidenceDetail(
            c_total=confidence_data.get("c_total", 0.0),
            c_scene=confidence_data.get("c_scene", 0.0),
            c_perception=confidence_data.get("c_perception", 0.0),
            c_experience=confidence_data.get("c_experience", 0.0),
            c_compliance=confidence_data.get("c_compliance", 0.0)
        )

        decision_type = self._parse_decision_type(optimal_plan.get("decision_type", "巡航"))

        scene_timestamp = scene_data.get("timestamp", now)
        decision_duration_ms = max(0.0, (now - scene_timestamp) * 1000)

        summary = DecisionSummary(
            summary_id=f"SUM-{uuid.uuid4().hex[:8]}",
            decision_timestamp=now,
            scene_hash=scene_hash,
            decision_type=decision_type,
            trigger_cause=trigger_cause,
            regulation_references=regulation_refs,
            experience_references=experience_refs,
            candidate_rankings=candidate_rankings,
            optimal_plan=optimal_plan_detail,
            arbitration=arbitration_detail,
            confidence=confidence_detail,
            decision_duration_ms=round(decision_duration_ms, 2),
            summary_generated_at=now,
            is_locked=False,
            lock_reason=""
        )

        if self._publish_to_bus:
            self._publish_to_bus("decision_summary", summary)

        self._cache.append(summary)
        if len(self._cache) > self.MAX_CACHE_SIZE:
            self._cache = self._cache[-self.MAX_CACHE_SIZE // 2:]
            self._log_event("CACHE_TRIMMED", {"new_size": len(self._cache)})

        self._periodic_report()

        self.state = SummaryState.NORMAL
        return summary

    # ========== 内部解析逻辑 ==========
    def _hash_scene(self, scene_data: Dict[str, Any]) -> str:
        safe_data = {k: v for k, v in scene_data.items() if k not in ["gps_coordinates", "driver_identity"]}
        raw = json.dumps(safe_data, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def _parse_regulation_refs(self, arbitration_data: Dict[str, Any],
                               scene_data: Dict[str, Any]) -> List[RegulationReference]:
        refs = []
        constraints = scene_data.get("constraints", {})
        for law_id, law_desc in constraints.get("applicable_laws", {}).items():
            refs.append(RegulationReference(
                regulation_id=law_id,
                rule_summary=law_desc,
                rigidity=RegulationRigidity.HARD if "hard" in law_id.lower() else RegulationRigidity.SOFT
            ))
        return refs

    def _parse_experience_refs(self, optimal_plan: Dict[str, Any]) -> List[ExperienceReference]:
        refs = []
        exp_list = optimal_plan.get("referenced_experiences", [])
        for exp in exp_list:
            refs.append(ExperienceReference(
                experience_id=exp.get("id", ""),
                experience_summary=exp.get("summary", ""),
                reference_weight=exp.get("weight", 0.0)
            ))
        return refs

    def _parse_candidate_rankings(self, candidate_data: List[Dict[str, Any]],
                                  selected_id: str) -> List[CandidatePlanRanking]:
        rankings = []
        for i, plan in enumerate(candidate_data):
            rankings.append(CandidatePlanRanking(
                plan_id=plan.get("plan_id", ""),
                rank=i + 1,
                composite_score=plan.get("composite_score", 0.0),
                safety_score=plan.get("safety_score", 0.0),
                compliance_score=plan.get("compliance_score", 0.0),
                efficiency_score=plan.get("efficiency_score", 0.0),
                comfort_score=plan.get("comfort_score", 0.0),
                is_selected=plan.get("plan_id") == selected_id
            ))
        return rankings

    def _parse_decision_type(self, type_str: str) -> DecisionType:
        mapping = {
            "巡航": DecisionType.CRUISE,
            "变道": DecisionType.LANE_CHANGE,
            "制动": DecisionType.BRAKE,
            "转弯": DecisionType.TURN,
            "停车": DecisionType.PARK,
            "补能": DecisionType.CHARGING,
            "紧急避险": DecisionType.EMERGENCY_AVOIDANCE,
        }
        return mapping.get(type_str, DecisionType.CRUISE)

    def _parse_arbitration_result(self, result_str: str) -> ArbitrationResult:
        mapping = {
            "放行": ArbitrationResult.APPROVED,
            "否决": ArbitrationResult.REJECTED,
            "修正": ArbitrationResult.MODIFIED,
        }
        return mapping.get(result_str, ArbitrationResult.APPROVED)

    # ========== 周期性状态上报 ==========
    def _periodic_report(self):
        now = time.time()
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            if self._publish_to_bus:
                self._publish_to_bus("summary_generator_status", {
                    "state": self.state.value,
                    "total_generated": self._total_generated,
                    "total_locked": self._total_locked,
                    "cache_size": len(self._cache),
                    "last_summary_time": self._cache[-1].summary_generated_at if self._cache else None
                })

    # ========== 写入重试 ==========
    def retry_pending_writes(self) -> int:
        if not self._write_buffer:
            return 0

        now = time.time()
        if self._buffer_start_time > 0 and now - self._buffer_start_time > self.WRITE_BUFFER_TIMEOUT_SEC:
            dropped = len(self._write_buffer)
            self._write_buffer.clear()
            self._buffer_start_time = 0
            self._log_event("WRITE_BUFFER_TIMEOUT", {"dropped": dropped})
            return 0

        success_count = 0
        still_failed = []
        for summary in self._write_buffer:
            if self._publish_to_bus:
                self._publish_to_bus("decision_summary", summary)
                success_count += 1
            else:
                still_failed.append(summary)

        self._write_buffer = still_failed
        if not self._write_buffer:
            self._buffer_start_time = 0

        return success_count

    # ========== 查询接口 ==========
    def get_cache_size(self) -> int:
        return len(self._cache)

    def get_locked_count(self) -> int:
        return sum(1 for s in self._cache if s.is_locked)

    def get_state(self) -> SummaryState:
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
            "total_generated": self._total_generated,
            "total_locked": self._total_locked,
            "cache_size": len(self._cache),
            "buffer_size": len(self._write_buffer),
        }

    def emergency_shutdown(self):
        self.state = SummaryState.PAUSED
        print(f"[{self.module_id}] 紧急熔断，已生成摘要正常保留")


# ============================================================
# 最小闭环演示
# ============================================================
def print_separator(title: str):
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def demo_main():
    print("=" * 70)
    print("  AD-ecc-brain 决策摘要生成单元 (ad-ecc-20) 演示")
    print("=" * 70)

    gen = DecisionSummaryGenerator()

    gen.set_optimal_plan_query(lambda: {
        "plan_id": "PLAN-A",
        "decision_type": "巡航",
        "action_summary": "保持当前车道匀速行驶",
        "trajectory_summary": "直行200m",
        "referenced_experiences": [{"id": "EXP-001", "summary": "高速跟车经验", "weight": 0.8}]
    })
    gen.set_candidate_rankings_query(lambda: [
        {"plan_id": "PLAN-A", "composite_score": 0.92, "safety_score": 0.95, "compliance_score": 1.0, "efficiency_score": 0.85, "comfort_score": 0.88},
        {"plan_id": "PLAN-B", "composite_score": 0.78, "safety_score": 0.80, "compliance_score": 1.0, "efficiency_score": 0.70, "comfort_score": 0.75},
    ])
    gen.set_arbitration_query(lambda: {"conclusion": "放行", "reason": "方案合规"})
    gen.set_scene_snapshot_query(lambda: {"type": "高速巡航", "timestamp": time.time() - 0.15, "constraints": {"applicable_laws": {"LAW-001": "高速限速120"}}})
    gen.set_trigger_cause_query(lambda: {"event_type": "前车减速", "target_id": "obj-001", "critical_ttc": 3.5})
    gen.set_confidence_query(lambda: {"c_total": 0.89, "c_scene": 0.90, "c_perception": 0.92, "c_experience": 0.85, "c_compliance": 1.0})

    print_separator("STEP 1: 生成正常巡航决策摘要")
    summary = gen.generate_summary()
    if summary:
        print(f"  摘要ID: {summary.summary_id}")
        print(f"  决策类型: {summary.decision_type.value}")
        print(f"  场景哈希: {summary.scene_hash}")
        print(f"  触发主因: {summary.trigger_cause.event_type}")
        print(f"  引用经验数: {len(summary.experience_references)}")
        print(f"  候选方案数: {len(summary.candidate_rankings)}")
        print(f"  伦理结果: {summary.arbitration.conclusion.value}")
        print(f"  置信度: C_total={summary.confidence.c_total}")
        print(f"  决策耗时: {summary.decision_duration_ms}ms")
        print(f"  锁定状态: {summary.is_locked}")

    print_separator("STEP 2: 再次生成摘要，模拟缓存积累")
    for _ in range(3):
        gen.generate_summary()

    print_separator("STEP 3: 模拟碰撞触发，锁定窗口内摘要")
    gen.trigger_crash_lock(time.time(), "模拟碰撞事件")
    print(f"  缓存总数: {gen.get_cache_size()}")
    print(f"  已锁定数: {gen.get_locked_count()}")

    print(f"\n  统计: {gen.get_statistics()}")
    print("\n✅ 决策摘要生成单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-20 决策摘要生成单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_gen():
            g = DecisionSummaryGenerator()
            g.set_optimal_plan_query(lambda: {
                "plan_id": "PLAN-A", "decision_type": "巡航",
                "action_summary": "保持巡航", "trajectory_summary": "直行",
                "referenced_experiences": []
            })
            g.set_candidate_rankings_query(lambda: [
                {"plan_id": "PLAN-A", "composite_score": 0.9, "safety_score": 0.95, "compliance_score": 1.0, "efficiency_score": 0.85, "comfort_score": 0.8}
            ])
            g.set_arbitration_query(lambda: {"conclusion": "放行", "reason": "合规"})
            g.set_scene_snapshot_query(lambda: {"type": "高速", "timestamp": time.time() - 0.1})
            g.set_trigger_cause_query(lambda: {"event_type": "正常"})
            g.set_confidence_query(lambda: {"c_total": 0.9, "c_scene": 0.9, "c_perception": 0.9, "c_experience": 0.9, "c_compliance": 0.9})
            return g

        print("\n[TC-20-01] 正常生成决策摘要")
        try:
            g = setup_gen()
            summary = g.generate_summary()
            assert summary is not None
            assert summary.decision_type == DecisionType.CRUISE
            assert summary.summary_id != ""
            assert summary.scene_hash != ""
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-20-02] 紧急制动决策摘要包含完整触发主因")
        try:
            g = setup_gen()
            g.set_optimal_plan_query(lambda: {"plan_id": "PLAN-E", "decision_type": "紧急避险",
                                              "action_summary": "全力制动", "trajectory_summary": "减速至0",
                                              "referenced_experiences": []})
            g.set_trigger_cause_query(lambda: {"event_type": "行人横穿", "target_id": "PED-001",
                                               "target_class": "行人", "critical_ttc": 1.5})
            summary = g.generate_summary()
            assert summary.decision_type == DecisionType.EMERGENCY_AVOIDANCE
            assert summary.trigger_cause.event_type == "行人横穿"
            assert summary.trigger_cause.critical_ttc == 1.5
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-20-03] 伦理修正决策摘要包含修正内容")
        try:
            g = setup_gen()
            g.set_arbitration_query(lambda: {"conclusion": "修正", "reason": "速度超限",
                                             "modification": "目标速度从100降至80"})
            summary = g.generate_summary()
            assert summary.arbitration.conclusion == ArbitrationResult.MODIFIED
            assert summary.arbitration.modification is not None
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-20-04] 事故锁定窗口内摘要")
        try:
            g = setup_gen()
            for _ in range(5):
                g.generate_summary()
            g.trigger_crash_lock(time.time(), "碰撞事件")
            assert g.get_locked_count() == 5
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-20-05] 触发主因缺失时标记 UNKNOWN")
        try:
            g = setup_gen()
            g.set_trigger_cause_query(lambda: {})
            summary = g.generate_summary()
            assert summary.trigger_cause.event_type == "UNKNOWN"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-20-06] 紧急熔断后停止生成摘要")
        try:
            g = setup_gen()
            g.emergency_shutdown()
            summary = g.generate_summary()
            assert summary is None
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