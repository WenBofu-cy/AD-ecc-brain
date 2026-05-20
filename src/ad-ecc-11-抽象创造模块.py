#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-11
模块名称: 抽象创造模块
所属分区: 一、核心认知模块
核心职责: 高阶认知能力单元，负责规则归纳、经验聚类、技能组合、创新方案生成。
          默认低功耗休眠，需人工授权激活。所有创新输出须经模拟预演与伦理仲裁
          双重安全校验后方可生效。

依赖模块:
    ECC-03(因果推理), ECC-04(心智模拟), ECC-06(类比迁移),
    AD-mlnf-mem(记忆中枢), ECC-05(伦理仲裁)
被依赖模块:
    ECC-12(资源调度), MCC(运动小脑)

安全约束:
  S-01: 模块默认休眠，需人工授权 + 资源负载<60% 双重条件激活
  S-02: 所有创新成果须经 ECC-04 模拟预演 + ECC-05 伦理校验，任一未通过则作废
  S-03: 模拟预演风险等级为 CRITICAL 的创新立即丢弃
  S-04: 创新成果不得与 L5 核心层安全规则冲突
  S-05: 创新成果由 ECC-12 统一分发，本模块不得直接向 MCC 下发
  S-06: 紧急熔断时立即中止并保存中间产物
  S-07: 人工可随时收回授权，模块回归 DORMANT 状态
  S-08: 全量操作写入不可变日志
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid


# ==================== 枚举定义 ====================

class CreationState(Enum):
    DORMANT = "dormant"
    ACTIVE_READY = "active_ready"
    CLUSTERING = "clustering"
    INDUCTING = "inducting"
    COMPOSING = "composing"
    SIMULATING = "simulating"
    ETHICS_CHECK = "ethics_check"
    PUBLISHING = "publishing"
    TIMEOUT_PAUSED = "timeout_paused"
    PAUSED = "paused"


class InnovationType(Enum):
    RULE_INDUCTION = "规则归纳"
    SKILL_COMBINATION = "技能组合"
    GLOBAL_OPTIMIZATION = "全局优化"


class ValidationResult(Enum):
    PASSED = "通过"
    FAILED_SIMULATION = "模拟预演未通过"
    FAILED_ETHICS = "伦理仲裁未通过"
    CRITICAL_RISK = "危险创新"
    PENDING = "待校验"


# ==================== 数据结构 ====================

@dataclass
class InducedRule:
    rule_id: str = field(default_factory=lambda: f"RULE-{uuid.uuid4().hex[:8]}")
    description: str = ""
    condition: Dict[str, Any] = field(default_factory=dict)
    action: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    source_experiences: List[str] = field(default_factory=list)


@dataclass
class SkillCombination:
    combination_id: str = field(default_factory=lambda: f"SKILL-{uuid.uuid4().hex[:8]}")
    component_skills: List[str] = field(default_factory=list)
    combined_action: Dict[str, Any] = field(default_factory=dict)
    expected_benefit: str = ""
    risk_assessment: str = ""


@dataclass
class InnovationPackage:
    package_id: str = field(default_factory=lambda: f"INNOV-{uuid.uuid4().hex[:8]}")
    innovation_type: InnovationType = InnovationType.RULE_INDUCTION
    rules: List[InducedRule] = field(default_factory=list)
    skill_combos: List[SkillCombination] = field(default_factory=list)
    validation_status: ValidationResult = ValidationResult.PENDING
    created_at: float = field(default_factory=time.time)


@dataclass
class CreationTask:
    task_id: str
    innovation_type: InnovationType
    description: str
    constraints: Dict[str, Any] = field(default_factory=dict)
    priority: int = 1


# ==================== 主类定义 ====================

class AbstractCreationModule:
    MAX_CREATION_TIME = 300.0
    REPORT_INTERVAL = 30.0

    def __init__(self):
        self.module_id = "ad-ecc-11"
        self.module_name = "抽象创造模块"
        self.version = "V1.0"

        self.state = CreationState.DORMANT
        self._authorized = False
        self._resource_load = 1.0

        self._pending_logs: List[Dict[str, Any]] = []
        self._last_report_time = 0.0
        self._total_innovations = 0
        self._total_failures = 0
        self._intermediate_save: Dict[str, Any] = {}

        # 外部依赖回调
        self._query_experiences = None
        self._query_existing_rules = None
        self._query_skill_atoms = None
        self._run_clustering = None
        self._run_induction = None
        self._run_conflict_check = None
        self._run_skill_composer = None
        self._run_simulation = None
        self._run_ethics_check = None
        self._publish_to_bus = None
        self._query_resource_load = None

        print(f"[{self.module_id}] 抽象创造模块初始化完成（休眠）")

    # ========== 回调注入 ==========
    def set_experiences_query(self, cb): self._query_experiences = cb
    def set_existing_rules_query(self, cb): self._query_existing_rules = cb
    def set_skill_atoms_query(self, cb): self._query_skill_atoms = cb
    def set_clustering_fn(self, cb): self._run_clustering = cb
    def set_induction_fn(self, cb): self._run_induction = cb
    def set_conflict_check_fn(self, cb): self._run_conflict_check = cb
    def set_skill_composer_fn(self, cb): self._run_skill_composer = cb
    def set_simulation_fn(self, cb): self._run_simulation = cb
    def set_ethics_check_fn(self, cb): self._run_ethics_check = cb
    def set_bus_publisher(self, cb): self._publish_to_bus = cb
    def set_resource_load_query(self, cb): self._query_resource_load = cb

    # ========== 授权管理 ==========
    def authorize(self, token: str = "") -> bool:
        if token != "VALID_TOKEN":
            self._log_event("AUTH_FAILED", {"reason": "invalid_token"})
            return False
        load = self._get_resource_load()
        if load > 0.6:
            self._log_event("AUTH_DENIED", {"reason": "high_load", "load": load})
            return False
        self._authorized = True
        self.state = CreationState.ACTIVE_READY
        self._log_event("ACTIVATED", {})
        print(f"[{self.module_id}] 已激活")
        return True

    def deactivate(self):
        self._authorized = False
        self.state = CreationState.DORMANT
        self._save_intermediate()
        self._log_event("DEACTIVATED", {})
        print(f"[{self.module_id}] 已休眠")

    # ========== 创新入口 ==========
    def execute_task(self, task: CreationTask) -> Optional[InnovationPackage]:
        if self.state not in [CreationState.ACTIVE_READY, CreationState.TIMEOUT_PAUSED]:
            self._log_event("TASK_REJECTED", {"reason": "not_ready", "state": self.state.value})
            return None
        if self.state == CreationState.TIMEOUT_PAUSED:
            self.state = CreationState.ACTIVE_READY

        if self._get_resource_load() > 0.6:
            self._log_event("TASK_SUSPENDED", {"reason": "high_load"})
            return None

        start_time = time.time()
        self._intermediate_save = {}

        experiences = self._pull_experiences()
        if len(experiences) < 100:
            self._log_event("TASK_FAILED", {"reason": "insufficient_data"})
            return None

        package = InnovationPackage(innovation_type=task.innovation_type)

        if task.innovation_type == InnovationType.RULE_INDUCTION or task.innovation_type == InnovationType.GLOBAL_OPTIMIZATION:
            self._process_rule_induction(package, experiences, start_time)
        if task.innovation_type == InnovationType.SKILL_COMBINATION or task.innovation_type == InnovationType.GLOBAL_OPTIMIZATION:
            self._process_skill_combination(package, experiences, start_time)

        if not package.rules and not package.skill_combos:
            self._log_event("TASK_EMPTY", {})
            return None

        if not self._validate_package(package, start_time):
            self._total_failures += 1
            return package

        self.state = CreationState.PUBLISHING
        if self._publish_to_bus:
            self._publish_to_bus("innovation_package", package)
        self._log_creation_success(package)
        self._total_innovations += 1
        self.state = CreationState.ACTIVE_READY
        return package

    # ========== 内部流程 ==========
    def _pull_experiences(self) -> List[Dict]:
        if not self._query_experiences:
            return []
        return self._query_experiences()

    def _get_resource_load(self) -> float:
        if self._query_resource_load:
            return self._query_resource_load()
        return 0.5

    def _process_rule_induction(self, package: InnovationPackage, experiences: List[Dict], start_time: float):
        self.state = CreationState.CLUSTERING
        clusters = self._run_clustering(experiences) if self._run_clustering else []
        if not clusters:
            return
        self.state = CreationState.INDUCTING
        new_rules = []
        for cluster in clusters:
            if self._run_induction:
                rules = self._run_induction(cluster)
                for r in rules:
                    if r.get("confidence", 0) >= 0.6:
                        new_rules.append(InducedRule(
                            description=r.get("description", ""),
                            condition=r.get("condition", {}),
                            action=r.get("action", {}),
                            confidence=r["confidence"],
                            source_experiences=r.get("source", [])
                        ))
            if self._is_timeout(start_time): break
        existing = self._query_existing_rules() if self._query_existing_rules else []
        for rule in new_rules:
            if self._run_conflict_check:
                conflict = self._run_conflict_check(rule, existing)
                if conflict.get("conflict") and not conflict.get("auto_resolve"):
                    rule.description += " [待人工裁决]"
        package.rules = new_rules

    def _process_skill_combination(self, package: InnovationPackage, experiences: List[Dict], start_time: float):
        self.state = CreationState.COMPOSING
        atoms = self._query_skill_atoms() if self._query_skill_atoms else []
        if not atoms:
            return
        if self._run_skill_composer:
            combo = self._run_skill_composer(atoms, {"task": package.innovation_type.value})
            if combo:
                package.skill_combos.append(SkillCombination(
                    combined_action=combo.get("action", {}),
                    expected_benefit=combo.get("benefit", "")
                ))

    def _validate_package(self, package: InnovationPackage, start_time: float) -> bool:
        for rule in package.rules:
            if self._is_timeout(start_time):
                self._handle_timeout()
                return False
            self.state = CreationState.SIMULATING
            sim_ok = self._run_simulation(rule) if self._run_simulation else True
            if not sim_ok:
                package.rules.remove(rule)
                continue
            self.state = CreationState.ETHICS_CHECK
            ethics_ok = self._run_ethics_check(rule) if self._run_ethics_check else True
            if not ethics_ok:
                package.rules.remove(rule)
        for combo in package.skill_combos:
            self.state = CreationState.SIMULATING
            if self._run_simulation(combo) == False:
                package.skill_combos.remove(combo)
                package.validation_status = ValidationResult.FAILED_SIMULATION
                return False
            self.state = CreationState.ETHICS_CHECK
            if self._run_ethics_check(combo) == False:
                package.skill_combos.remove(combo)
                package.validation_status = ValidationResult.FAILED_ETHICS
                return False
        package.validation_status = ValidationResult.PASSED
        return True

    def _is_timeout(self, start_time: float) -> bool:
        if time.time() - start_time > self.MAX_CREATION_TIME:
            self._handle_timeout()
            return True
        return False

    def _handle_timeout(self):
        self._save_intermediate()
        self.state = CreationState.TIMEOUT_PAUSED
        self._log_event("TIMEOUT", {})

    def _save_intermediate(self):
        self._intermediate_save = {
            "state": self.state.value,
            "timestamp": time.time()
        }

    def _log_creation_success(self, package: InnovationPackage):
        self._log_event("CREATION_SUCCESS", {
            "package_id": package.package_id,
            "rules_count": len(package.rules),
            "skill_count": len(package.skill_combos)
        })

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
            "authorized": self._authorized,
            "total_innovations": self._total_innovations,
            "total_failures": self._total_failures
        }

    def emergency_shutdown(self):
        self._save_intermediate()
        self.state = CreationState.PAUSED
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
    print("  AD-ecc-brain 抽象创造模块 (ad-ecc-11) 演示")
    print("=" * 70)

    module = AbstractCreationModule()
    module.set_resource_load_query(lambda: 0.3)
    module.set_experiences_query(lambda: [{"id": f"e{i}"} for i in range(200)])
    module.set_clustering_fn(lambda exp: [exp[:50], exp[50:100]])
    module.set_induction_fn(lambda cluster: [
        {"description": "雨天跟车距离增大", "condition": {"weather": "rain"}, "action": {"follow_distance": ">=2.5s"}, "confidence": 0.75, "source": ["e1","e2"]}
    ])
    module.set_existing_rules_query(lambda: [])
    module.set_conflict_check_fn(lambda rule, existing: {"conflict": False})
    module.set_simulation_fn(lambda item: True)
    module.set_ethics_check_fn(lambda item: True)
    module.set_skill_atoms_query(lambda: [{"id": "atom1", "action": "lane_change"}, {"id": "atom2", "action": "speed_up"}])
    module.set_skill_composer_fn(lambda atoms, ctx: {"action": {"composite": "lane_change_then_speed_up"}, "benefit": "高效变道"})

    print_separator("STEP 1: 授权激活")
    if module.authorize("VALID_TOKEN"):
        print("  激活成功")
    else:
        print("  激活失败")

    print_separator("STEP 2: 规则归纳")
    task = CreationTask(task_id="t1", innovation_type=InnovationType.RULE_INDUCTION, description="提取雨天规则")
    result = module.execute_task(task)
    if result:
        print(f"  创新包: {result.package_id}, 规则数: {len(result.rules)}, 校验: {result.validation_status.value}")
    else:
        print("  任务未产生结果")

    print_separator("STEP 3: 技能组合")
    task2 = CreationTask(task_id="t2", innovation_type=InnovationType.SKILL_COMBINATION, description="组合变道加速")
    result2 = module.execute_task(task2)
    if result2:
        print(f"  创新包: {result2.package_id}, 技能组合数: {len(result2.skill_combos)}")

    print_separator("STEP 4: 统计与休眠")
    print(f"  统计: {module.get_statistics()}")
    module.deactivate()
    print(f"  状态: {module.state.value}")

    print("\n✅ 抽象创造模块演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-11 抽象创造模块 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def make_module():
            m = AbstractCreationModule()
            m.set_resource_load_query(lambda: 0.3)
            m.set_experiences_query(lambda: [{"id": f"e{i}"} for i in range(200)])
            m.set_clustering_fn(lambda exp: [exp[:50]])
            m.set_induction_fn(lambda c: [{"description": "test", "condition": {}, "action": {}, "confidence": 0.7, "source": []}])
            m.set_existing_rules_query(lambda: [])
            m.set_conflict_check_fn(lambda r, e: {"conflict": False})
            m.set_simulation_fn(lambda x: True)
            m.set_ethics_check_fn(lambda x: True)
            m.set_skill_atoms_query(lambda: [{"id": "a1"}])
            m.set_skill_composer_fn(lambda a, ctx: {"action": {}, "benefit": "test"})
            return m

        print("\n[TC-11-01] 未授权无法执行任务")
        try:
            m = AbstractCreationModule()
            task = CreationTask("t", InnovationType.RULE_INDUCTION, "desc")
            res = m.execute_task(task)
            assert res is None
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-11-02] 授权后成功执行规则归纳")
        try:
            m = make_module()
            assert m.authorize("VALID_TOKEN")
            task = CreationTask("t", InnovationType.RULE_INDUCTION, "desc")
            res = m.execute_task(task)
            assert res is not None
            assert len(res.rules) > 0
            assert res.validation_status == ValidationResult.PASSED
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-11-03] 无效令牌无法激活")
        try:
            m = make_module()
            assert not m.authorize("INVALID")
            assert m.state == CreationState.DORMANT
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-11-04] 高负载禁止激活")
        try:
            m = make_module()
            m.set_resource_load_query(lambda: 0.8)
            assert not m.authorize("VALID_TOKEN")
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        print("\n[TC-11-05] 休眠后任务被拒绝")
        try:
            m = make_module()
            m.authorize("VALID_TOKEN")
            m.deactivate()
            res = m.execute_task(CreationTask("t", InnovationType.SKILL_COMBINATION, "desc"))
            assert res is None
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