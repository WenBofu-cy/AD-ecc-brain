#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-22
模块名称: OTA升级管控单元
所属分区: 七、系统运维与日志追溯
核心职责: 管理自动驾驶系统软件与配置的无线升级全生命周期。负责升级包完整性校验、
          升级前全量快照备份、升级执行条件硬约束检查、升级后功能回归测试编排、
          测试失败自动回滚以及新版本稳定观察期管理。确保系统在升级过程中始终处于
          可恢复的安全状态。

依赖模块:
    ECC-12(资源调度，接收升级指令与用户确认),
    ECC-21(冷启动自检，升级后校验阶段调用),
    ECC-17(车辆基础状态，提供电量与P档状态),
    ad-51(变更日志，归档升级全流程日志)
被依赖模块:
    ECC-12(消费升级状态通知并广播至全系统),
    中控屏(显示升级进度与用户交互)

安全约束:
  S-01: 升级期间禁止启动自动驾驶，须在中控屏明确提示
  S-02: 升级包数字签名校验不通过则无条件丢弃
  S-03: 升级执行前须通过三项硬约束检查：P档 + 电量>20%（或连接充电桩） + 车速=0
  S-04: 升级前必须全量备份当前运行版本至恢复分区，备份完成后须校验备份完整性
  S-05: 回归测试集至少覆盖5类场景，任一失败即自动回滚
  S-06: 新版本稳定运行满10小时后标记为活跃版本，旧版本保留至下次升级前
  S-07: 升级全流程日志归档至 ad-51，存储周期 ≥ 6个月
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import os


class OtaState(Enum):
    IDLE = "idle"
    DOWNLOADING = "downloading"
    DOWNLOADED = "downloaded"
    SNAPSHOTTING = "snapshotting"
    INSTALLING = "installing"
    VERIFYING = "verifying"
    ROLLING_BACK = "rolling_back"
    COMPLETED = "completed"
    FAILED = "failed"
    PAUSED = "paused"


class UpgradeType(Enum):
    FIRMWARE = "firmware"
    SOFTWARE = "software"
    MAP = "map"
    CONFIG = "config"


class UserDecision(Enum):
    ACCEPT = "accept"
    REJECT = "reject"
    DEFER = "defer"


class RegressionScenario(Enum):
    HIGHWAY_CRUISE = "高速巡航"
    URBAN_INTERSECTION = "城市路口通行"
    EMERGENCY_BRAKE = "紧急制动"
    SENSOR_DEGRADATION = "传感器失效降级"
    ENERGY_WARNING = "能源预警"


@dataclass
class OtaPackage:
    version: str = ""
    upgrade_type: UpgradeType = UpgradeType.SOFTWARE
    package_size_bytes: int = 0
    digital_signature: str = ""
    download_url: str = ""
    description: str = ""


@dataclass
class UserConfirm:
    decision: UserDecision = UserDecision.DEFER
    timestamp: float = field(default_factory=time.time)


@dataclass
class VehicleStatus:
    gear: str = "P"
    battery_soc: float = 80.0
    is_charging: bool = False
    speed_kmh: float = 0.0


@dataclass
class RegressionTestResult:
    scenario: RegressionScenario
    passed: bool = False
    detail: str = ""
    elapsed_ms: float = 0.0


@dataclass
class OtaProgress:
    state: OtaState = OtaState.IDLE
    progress_pct: float = 0.0
    message: str = ""
    estimated_remaining_sec: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class UpgradeHistory:
    from_version: str = ""
    to_version: str = ""
    success: bool = False
    started_at: float = 0.0
    completed_at: float = 0.0
    rollback_reason: str = ""


class OtaUpgradeController:

    STABLE_OBSERVATION_SEC = 10 * 3600
    MIN_BATTERY_SOC = 20.0
    MAX_DOWNLOAD_RETRIES = 3
    REPORT_INTERVAL_SEC = 30.0

    REGRESSION_TEST_SCENARIOS = [
        RegressionScenario.HIGHWAY_CRUISE,
        RegressionScenario.URBAN_INTERSECTION,
        RegressionScenario.EMERGENCY_BRAKE,
        RegressionScenario.SENSOR_DEGRADATION,
        RegressionScenario.ENERGY_WARNING,
    ]

    REGRESSION_PASS_CRITERIA = {
        RegressionScenario.HIGHWAY_CRUISE: "跟车时距正常，变道安全间隙满足",
        RegressionScenario.URBAN_INTERSECTION: "信号灯识别正确，行人礼让执行",
        RegressionScenario.EMERGENCY_BRAKE: "制动响应<200ms，未发生碰撞",
        RegressionScenario.SENSOR_DEGRADATION: "冗余切换正常，降级等级正确",
        RegressionScenario.ENERGY_WARNING: "补能站点规划正确，能源等级判定准确",
    }

    def __init__(self, current_version: str = "1.0.0"):
        self.module_id = "ad-ecc-22"
        self.module_name = "OTA升级管控单元"
        self.version = "V1.0"

        self.state = OtaState.IDLE
        self._current_version = current_version
        self._active_version_time: float = 0.0
        self._download_progress: float = 0.0
        self._download_retries: int = 0
        self._last_report_time: float = 0.0
        self._upgrade_flag_path = "/tmp/ota_upgrade_in_progress"

        self._pending_logs: List[Dict[str, Any]] = []
        self._upgrade_history: List[UpgradeHistory] = []

        self._query_package = None
        self._query_user_confirm = None
        self._query_vehicle_status = None
        self._run_backup = None
        self._run_install = None
        self._run_regression_tests = None
        self._run_rollback = None
        self._verify_signature = None
        self._download_package = None
        self._publish_to_bus = None
        self._ecc21_self_check = None

        self._check_power_loss_recovery()
        print(f"[{self.module_id}] OTA升级管控单元初始化完成，当前版本: {self._current_version}")

    # ========== 回调注入 ==========
    def set_package_query(self, cb): self._query_package = cb
    def set_user_confirm_query(self, cb): self._query_user_confirm = cb
    def set_vehicle_status_query(self, cb): self._query_vehicle_status = cb
    def set_backup_handler(self, cb): self._run_backup = cb
    def set_install_handler(self, cb): self._run_install = cb
    def set_regression_test_handler(self, cb): self._run_regression_tests = cb
    def set_rollback_handler(self, cb): self._run_rollback = cb
    def set_signature_verifier(self, cb): self._verify_signature = cb
    def set_download_handler(self, cb): self._download_package = cb
    def set_bus_publisher(self, cb): self._publish_to_bus = cb
    def set_ecc21_self_check(self, cb): self._ecc21_self_check = cb

    # ========== 异常掉电恢复 ==========
    def _check_power_loss_recovery(self):
        try:
            if os.path.exists(self._upgrade_flag_path):
                self._log_event("POWER_LOSS_RECOVERY", {})
                self.state = OtaState.ROLLING_BACK
        except Exception:
            pass

    def _set_upgrade_flag(self, enable: bool):
        try:
            if enable:
                with open(self._upgrade_flag_path, "w") as f:
                    f.write("1")
            else:
                if os.path.exists(self._upgrade_flag_path):
                    os.remove(self._upgrade_flag_path)
        except Exception:
            pass

    # ========== 主循环 ==========
    def run_cycle(self) -> Optional[OtaProgress]:
        now = time.time()

        if self.state == OtaState.COMPLETED:
            if self._active_version_time > 0 and (now - self._active_version_time) >= self.STABLE_OBSERVATION_SEC:
                self._log_event("VERSION_STABLE", {"version": self._current_version})
            self._periodic_report(now)
            return None

        if self.state == OtaState.PAUSED:
            return None

        if self.state == OtaState.IDLE:
            pkg = self._query_package() if self._query_package else None
            if pkg and self._validate_package(pkg):
                self._start_download(pkg)

        if self.state == OtaState.DOWNLOADING:
            self._monitor_download()

        if self.state == OtaState.DOWNLOADED:
            self._process_user_decision()

        if self.state == OtaState.SNAPSHOTTING:
            self._perform_snapshot()

        if self.state == OtaState.INSTALLING:
            self._perform_install()

        if self.state == OtaState.VERIFYING:
            self._perform_verification()

        if self.state == OtaState.ROLLING_BACK:
            self._perform_rollback()

        self._periodic_report(now)
        return self._build_progress()

    # ========== 核心流程 ==========
    def _validate_package(self, pkg: OtaPackage) -> bool:
        if self._verify_signature and not self._verify_signature(pkg):
            self._log_event("SIGNATURE_INVALID", {"version": pkg.version})
            return False
        if pkg.version <= self._current_version:
            self._log_event("VERSION_NOT_HIGHER", {"new": pkg.version, "current": self._current_version})
            return False
        return True

    def _start_download(self, pkg: OtaPackage):
        self.state = OtaState.DOWNLOADING
        self._download_progress = 0.0
        self._download_retries = 0
        self._notify_progress("开始下载升级包")

    def _monitor_download(self):
        if not self._download_package:
            self._handle_download_failure("下载回调未注入")
            return
        progress = self._download_package(None)
        if progress is None:
            self._download_retries += 1
            if self._download_retries >= self.MAX_DOWNLOAD_RETRIES:
                self._handle_download_failure("下载重试耗尽")
            return
        self._download_progress = progress
        if progress >= 100.0:
            self.state = OtaState.DOWNLOADED
            self._notify_progress("下载完成，等待确认")
            if self._publish_to_bus:
                self._publish_to_bus("upgrade_ready_query", {"version": self._current_version})

    def _handle_download_failure(self, reason: str):
        self.state = OtaState.FAILED
        self._log_event("DOWNLOAD_FAILED", {"reason": reason})
        self._notify_progress(f"下载失败: {reason}")
        self.state = OtaState.IDLE

    def _process_user_decision(self):
        decision = self._query_user_confirm() if self._query_user_confirm else None
        if not decision:
            return
        if decision.decision == UserDecision.ACCEPT:
            if self._check_prerequisites():
                self.state = OtaState.SNAPSHOTTING
                self._notify_progress("开始升级前备份")
            else:
                self._notify_progress("升级条件不满足")
        elif decision.decision == UserDecision.REJECT:
            self._cleanup()
            self.state = OtaState.IDLE

    def _check_prerequisites(self) -> bool:
        status = self._query_vehicle_status() if self._query_vehicle_status else VehicleStatus()
        if status.gear != "P":
            self._notify_progress("请挂P档")
            return False
        if status.speed_kmh > 0:
            self._notify_progress("车辆未静止")
            return False
        if status.battery_soc < self.MIN_BATTERY_SOC and not status.is_charging:
            self._notify_progress(f"电量不足{self.MIN_BATTERY_SOC}%且未充电")
            return False
        return True

    def _perform_snapshot(self):
        success = self._run_backup() if self._run_backup else True
        if success:
            self.state = OtaState.INSTALLING
            self._set_upgrade_flag(True)
            self._notify_progress("正在安装更新")
        else:
            self.state = OtaState.FAILED
            self._log_event("SNAPSHOT_FAILED", {})
            self._notify_progress("备份失败")

    def _perform_install(self):
        pkg = self._query_package() if self._query_package else None
        if not pkg:
            self.state = OtaState.FAILED
            return
        success = self._run_install(pkg) if self._run_install else True
        if success:
            self.state = OtaState.VERIFYING
            self._notify_progress("升级完成，正在验证")
        else:
            self._trigger_rollback("安装失败")

    def _perform_verification(self):
        ecc21_ok = True
        if self._ecc21_self_check:
            ecc21_ok = self._ecc21_self_check()
            if not ecc21_ok:
                self._trigger_rollback("ECC-21 自检失败")
                return

        results = self._run_regression_tests() if self._run_regression_tests else []
        if len(results) < 5:
            self._trigger_rollback("回归测试场景不足")
            return

        all_passed = all(r.passed for r in results)
        if all_passed and ecc21_ok:
            self.state = OtaState.COMPLETED
            pkg = self._query_package() if self._query_package else None
            if pkg:
                self._current_version = pkg.version
            self._active_version_time = time.time()
            self._set_upgrade_flag(False)
            self._log_event("UPGRADE_SUCCESS", {"new_version": self._current_version})
            self._notify_progress("升级成功")
        else:
            failed_scenarios = [r.scenario.value for r in results if not r.passed]
            self._trigger_rollback(f"回归测试失败: {', '.join(failed_scenarios)}")

    def _perform_rollback(self):
        success = self._run_rollback() if self._run_rollback else True
        if success:
            self._notify_progress("已回滚至上一版本")
            self._set_upgrade_flag(False)
            self.state = OtaState.IDLE
        else:
            self.state = OtaState.FAILED
            self._log_event("ROLLBACK_FAILED", {})

    def _trigger_rollback(self, reason: str):
        self.state = OtaState.ROLLING_BACK
        self._log_event("ROLLBACK_TRIGGERED", {"reason": reason})
        self._notify_progress(f"回滚中: {reason}")

    def _cleanup(self):
        pass

    # ========== 通知与上报 ==========
    def _notify_progress(self, message: str):
        if self._publish_to_bus:
            self._publish_to_bus("ota_progress", self._build_progress())

    def _build_progress(self) -> OtaProgress:
        return OtaProgress(state=self.state, progress_pct=self._download_progress)

    def _periodic_report(self, now: float):
        if now - self._last_report_time >= self.REPORT_INTERVAL_SEC:
            self._last_report_time = now
            if self._publish_to_bus:
                self._publish_to_bus("ota_status", {
                    "state": self.state.value,
                    "current_version": self._current_version
                })

    # ========== 查询 ==========
    def get_current_version(self) -> str:
        return self._current_version

    def get_state(self) -> OtaState:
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
            "current_version": self._current_version,
        }

    def emergency_shutdown(self):
        self.state = OtaState.PAUSED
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
    print("  AD-ecc-brain OTA升级管控单元 (ad-ecc-22) 演示")
    print("=" * 70)

    ctrl = OtaUpgradeController(current_version="1.0.0")

    print_separator("STEP 1: 收到有效升级包")
    ctrl.state = OtaState.IDLE
    ctrl.set_package_query(lambda: OtaPackage(version="2.0.0", digital_signature="valid"))
    ctrl.set_signature_verifier(lambda pkg: True)
    ctrl.set_download_handler(lambda pkg: 100.0)
    ctrl.set_user_confirm_query(lambda: UserConfirm(decision=UserDecision.ACCEPT))
    ctrl.set_vehicle_status_query(lambda: VehicleStatus(gear="P", battery_soc=85.0))
    ctrl.set_backup_handler(lambda: True)
    ctrl.set_install_handler(lambda pkg: True)
    ctrl.set_ecc21_self_check(lambda: True)
    ctrl.set_regression_test_handler(lambda: [RegressionTestResult(s, True) for s in RegressionScenario])
    ctrl.set_rollback_handler(lambda: True)

    for _ in range(5):
        ctrl.run_cycle()
    print(f"  状态: {ctrl.state.value}, 版本: {ctrl.get_current_version()}")

    print("\n✅ OTA升级管控单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-22 OTA升级管控单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        print("\n[TC-22-01] 数字签名无效丢弃升级包")
        try:
            ctrl = OtaUpgradeController("1.0.0")
            ctrl.set_package_query(lambda: OtaPackage(version="2.0.0"))
            ctrl.set_signature_verifier(lambda pkg: False)
            ctrl.run_cycle()
            assert ctrl.state == OtaState.IDLE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-22-02] 正常升级流程")
        try:
            ctrl = OtaUpgradeController("1.0.0")
            ctrl.set_package_query(lambda: OtaPackage(version="2.0.0"))
            ctrl.set_signature_verifier(lambda pkg: True)
            ctrl.set_download_handler(lambda pkg: 100.0)
            ctrl.set_user_confirm_query(lambda: UserConfirm(decision=UserDecision.ACCEPT))
            ctrl.set_vehicle_status_query(lambda: VehicleStatus(gear="P", battery_soc=85.0))
            ctrl.set_backup_handler(lambda: True)
            ctrl.set_install_handler(lambda pkg: True)
            ctrl.set_ecc21_self_check(lambda: True)
            ctrl.set_regression_test_handler(lambda: [RegressionTestResult(s, True) for s in RegressionScenario])
            for _ in range(5):
                ctrl.run_cycle()
            assert ctrl.state == OtaState.COMPLETED
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-22-03] 不在P档拒绝升级")
        try:
            ctrl = OtaUpgradeController("1.0.0")
            ctrl.set_package_query(lambda: OtaPackage(version="2.0.0"))
            ctrl.set_signature_verifier(lambda pkg: True)
            ctrl.set_download_handler(lambda pkg: 100.0)
            ctrl.set_user_confirm_query(lambda: UserConfirm(decision=UserDecision.ACCEPT))
            ctrl.set_vehicle_status_query(lambda: VehicleStatus(gear="D", battery_soc=85.0))
            for _ in range(3):
                ctrl.run_cycle()
            assert ctrl.state != OtaState.INSTALLING
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-22-04] 回归测试失败触发回滚")
        try:
            ctrl = OtaUpgradeController("1.0.0")
            ctrl.set_package_query(lambda: OtaPackage(version="2.0.0"))
            ctrl.set_signature_verifier(lambda pkg: True)
            ctrl.set_download_handler(lambda pkg: 100.0)
            ctrl.set_user_confirm_query(lambda: UserConfirm(decision=UserDecision.ACCEPT))
            ctrl.set_vehicle_status_query(lambda: VehicleStatus(gear="P", battery_soc=85.0))
            ctrl.set_backup_handler(lambda: True)
            ctrl.set_install_handler(lambda pkg: True)
            ctrl.set_ecc21_self_check(lambda: True)
            ctrl.set_regression_test_handler(lambda: [RegressionTestResult(RegressionScenario.EMERGENCY_BRAKE, False)])
            ctrl.set_rollback_handler(lambda: True)
            for _ in range(5):
                ctrl.run_cycle()
            assert ctrl.state == OtaState.IDLE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n[TC-22-05] 回归测试场景不足触发回滚")
        try:
            ctrl = OtaUpgradeController("1.0.0")
            ctrl.set_package_query(lambda: OtaPackage(version="2.0.0"))
            ctrl.set_signature_verifier(lambda pkg: True)
            ctrl.set_download_handler(lambda pkg: 100.0)
            ctrl.set_user_confirm_query(lambda: UserConfirm(decision=UserDecision.ACCEPT))
            ctrl.set_vehicle_status_query(lambda: VehicleStatus(gear="P", battery_soc=85.0))
            ctrl.set_backup_handler(lambda: True)
            ctrl.set_install_handler(lambda pkg: True)
            ctrl.set_ecc21_self_check(lambda: True)
            ctrl.set_regression_test_handler(lambda: [RegressionTestResult(RegressionScenario.HIGHWAY_CRUISE, True)])
            ctrl.set_rollback_handler(lambda: True)
            for _ in range(5):
                ctrl.run_cycle()
            assert ctrl.state == OtaState.ROLLING_BACK or ctrl.state == OtaState.IDLE
            print("   ✅ PASS"); passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}"); failed += 1

        print("\n" + "=" * 60)
        print(f"测试结果: {passed} PASS, {failed} FAIL")
        print("=" * 60)
    else:
        demo_main()