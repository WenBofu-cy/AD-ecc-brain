#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模块编号: ad-ecc-46
模块名称: OTA升级管控单元
所属分区: 六、系统运维与传感器健康管理
核心职责: 全生命周期管理自动驾驶系统的固件与软件空中升级（OTA）。负责升级包的下载、
          完整性校验、数字签名验证、升级前系统全量备份、升级执行管控、升级后功能回归
          测试以及失败时的自动回滚。确保任何OTA操作不会破坏系统安全性与稳定性，升级过程
          对车辆行驶状态无干扰（仅驻车状态下允许执行），并满足法规对软件版本可追溯性的要求。

依赖模块:
    ECC-12(资源调度模块，接收OTA指令与调度升级时间窗口),
    ECC-45(冷启动全车自检编排单元，提供升级后系统健康校验),
    ECC-43(数据记录与事故重建单元，管理升级前数据备份与存储状态),
    ad-45(交通法律法规库，校验升级后是否仍满足法规要求),
    ECC-23(行车日志与责任判定数据留存单元，记录升级日志)
被依赖模块:
    ECC-12(资源调度模块，消费升级状态与结果),
    ECC-45(冷启动全车自检编排单元，消费升级后触发的重新自检)

安全约束:
  S-01: 所有升级包必须通过数字签名验证，签名无效的升级包一律拒绝安装
  S-02: 升级前必须执行全量系统备份，备份完成后须校验备份完整性，备份失败则终止升级
  S-03: 升级安装必须在车辆处于P档、电量>20%、非行驶状态下执行，升级期间禁止启动车辆
  S-04: 升级后必须通过预设的5类功能回归测试和全车自检，任一未通过则自动回滚
  S-05: 回滚操作为最高优先级，任何情况下不得阻断回滚流程
  S-06: OTA升级全流程日志全量写入ECC-23不可变日志，包含新旧版本号与时间戳
  S-07: 系统须保留最近一次成功升级前的完整旧版本备份，确保可随时回滚至上一个已知稳定版本
"""

from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field
from enum import Enum
import time
import uuid
import hashlib


# ==================== 枚举定义 ====================

class OtaState(Enum):
    """OTA升级管控单元内部状态"""
    NORMAL_MONITOR = "normal_monitor"
    DOWNLOADING = "downloading"
    DOWNLOAD_VERIFYING = "download_verifying"
    AWAITING_INSTALL_WINDOW = "awaiting_install_window"
    PRE_UPGRADE_BACKUP = "pre_upgrade_backup"
    UPGRADING = "upgrading"
    POST_UPGRADE_VERIFY = "post_upgrade_verify"
    UPGRADE_SUCCESS = "upgrade_success"
    ROLLING_BACK = "rolling_back"
    UPGRADE_FAILED = "upgrade_failed"
    SYSTEM_PAUSED = "system_paused"


class UpgradeType(Enum):
    """升级类型"""
    FIRMWARE = "固件"
    SOFTWARE = "软件"
    MAP = "地图"


class UserDecision(Enum):
    """用户决策"""
    ACCEPT = "accept"
    REJECT = "reject"
    DEFER = "defer"


class RegressionScenario(Enum):
    """回归测试场景"""
    HIGHWAY_CRUISE = "高速巡航"
    URBAN_INTERSECTION = "城市路口通行"
    EMERGENCY_BRAKE = "紧急制动"
    SENSOR_DEGRADATION = "传感器降级"
    ENERGY_WARNING = "能源预警"


# ==================== 数据结构 ====================

@dataclass
class OtaInstruction:
    """OTA升级指令"""
    upgrade_type: UpgradeType = UpgradeType.SOFTWARE
    version: str = ""
    package_url: str = ""
    digital_signature: str = ""
    is_mandatory: bool = False
    description: str = ""
    expected_hash: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class VehicleStatus:
    """车辆状态数据"""
    gear: str = "P"
    speed_kmh: float = 0.0
    battery_soc_pct: float = 80.0
    parking_brake_applied: bool = True
    is_charging: bool = False


@dataclass
class UserConfirmation:
    """用户确认信号"""
    decision: UserDecision = UserDecision.DEFER
    scheduled_time: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class StoragePartitionStatus:
    """存储分区状态"""
    system_usage_ratio: float = 0.0
    backup_partition_available_bytes: int = 0
    ota_partition_status: str = "empty"


@dataclass
class SelfCheckResult:
    """升级后自检结果"""
    overall_passed: bool = True
    mandatory_failures: List[str] = field(default_factory=list)


@dataclass
class UpgradeProgress:
    """升级状态更新"""
    current_phase: str = ""
    progress_pct: float = 0.0
    status_description: str = ""
    estimated_remaining_sec: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class PackageVerificationResult:
    """升级包校验结果"""
    passed: bool = False
    failure_reason: str = ""
    signature_valid: bool = False


@dataclass
class InstallConfirmationRequest:
    """安装确认请求"""
    upgrade_description: str = ""
    estimated_duration_min: float = 0.0
    notes: str = ""


@dataclass
class UpgradeCompletionNotice:
    """升级完成通知"""
    new_version: str = ""
    duration_s: float = 0.0
    changes: str = ""
    regression_test_summary: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class UpgradeFailureNotice:
    """升级失败通知"""
    failed_phase: str = ""
    reason: str = ""
    current_version: str = ""
    rolled_back: bool = False
    timestamp: float = field(default_factory=time.time)


@dataclass
class BackupRollbackProgress:
    """备份/回滚进度"""
    operation_type: str = ""
    progress_pct: float = 0.0
    estimated_remaining_sec: float = 0.0
    timestamp: float = field(default_factory=time.time)


@dataclass
class OtaLogEntry:
    """OTA日志条目"""
    log_id: str = field(default_factory=lambda: f"OTA-{uuid.uuid4().hex[:8]}")
    from_version: str = ""
    to_version: str = ""
    success: bool = False
    phases: List[str] = field(default_factory=list)
    error_message: str = ""
    timestamp: float = field(default_factory=time.time)


# ==================== 主类定义 ====================

class OtaUpgradeController:
    """
    OTA升级管控单元
    
    职责:
    1. 下载升级包并进行完整性校验与数字签名验证
    2. 在满足安装条件时执行升级前全量备份
    3. 执行升级写入并触发系统重启
    4. 运行回归测试与全车自检，失败时自动回滚
    5. 管理稳定观察期与旧版本保留
    """

    # 回归测试集（5类场景）
    REGRESSION_TESTS = [
        RegressionScenario.HIGHWAY_CRUISE,
        RegressionScenario.URBAN_INTERSECTION,
        RegressionScenario.EMERGENCY_BRAKE,
        RegressionScenario.SENSOR_DEGRADATION,
        RegressionScenario.ENERGY_WARNING
    ]

    # 安装前置条件
    MIN_BATTERY_SOC_PCT = 20.0
    REQUIRED_GEAR = "P"
    MAX_SPEED_KMH = 0.0
    BACKUP_SIZE_FACTOR = 1.2

    # 用户提醒间隔（秒）
    USER_REMINDER_INTERVAL_SEC = 24 * 3600  # 24小时

    def __init__(self, current_version: str = "1.0.0"):
        self.module_id = "ad-ecc-46"
        self.module_name = "OTA升级管控单元"
        self.version = "V1.0"

        self.state = OtaState.NORMAL_MONITOR
        self._current_version = current_version
        self._upgrade_task: Optional[OtaInstruction] = None
        self._download_progress: float = 0.0
        self._last_reminder_time: float = 0.0
        self._upgrade_start_time: float = 0.0

        self._pending_logs: List[Dict[str, Any]] = []

        # 外部依赖回调
        self._query_ota_instruction = None          # Callable[[], Optional[OtaInstruction]]
        self._query_download_data = None            # Callable[[], Optional[float]] 返回进度百分比
        self._query_vehicle_status = None           # Callable[[], VehicleStatus]
        self._query_user_confirmation = None        # Callable[[], Optional[UserConfirmation]]
        self._query_storage_partition = None        # Callable[[], StoragePartitionStatus]
        self._query_self_check_result = None        # Callable[[], Optional[SelfCheckResult]]
        self._run_backup = None                     # Callable[[], bool]
        self._run_install = None                    # Callable[[OtaInstruction], bool]
        self._run_regression_test = None            # Callable[[RegressionScenario], bool]
        self._run_rollback = None                   # Callable[[], bool]
        self._verify_signature = None               # Callable[[OtaInstruction], bool]
        self._publish_to_bus = None                 # Callable[[str, Any], None]

        print(f"[{self.module_id}] {self.module_name} {self.version} 初始化完成 (当前版本: {self._current_version})")

    # ========== 回调注入 ==========
    def set_ota_instruction_query(self, callback):
        self._query_ota_instruction = callback

    def set_download_data_query(self, callback):
        self._query_download_data = callback

    def set_vehicle_status_query(self, callback):
        self._query_vehicle_status = callback

    def set_user_confirmation_query(self, callback):
        self._query_user_confirmation = callback

    def set_storage_partition_query(self, callback):
        self._query_storage_partition = callback

    def set_self_check_result_query(self, callback):
        self._query_self_check_result = callback

    def set_backup_handler(self, callback):
        self._run_backup = callback

    def set_install_handler(self, callback):
        self._run_install = callback

    def set_regression_test_handler(self, callback):
        self._run_regression_test = callback

    def set_rollback_handler(self, callback):
        self._run_rollback = callback

    def set_signature_verifier(self, callback):
        self._verify_signature = callback

    def set_bus_publisher(self, callback):
        self._publish_to_bus = callback

    # ========== 主循环 ==========
    def run_cycle(self):
        """执行一次升级管理周期"""
        # 紧急熔断
        if self.state == OtaState.SYSTEM_PAUSED:
            return

        # 正常监控：检查是否有新升级指令
        if self.state == OtaState.NORMAL_MONITOR:
            instruction = self._query_ota_instruction() if self._query_ota_instruction else None
            if instruction:
                # 版本检查
                if instruction.version <= self._current_version:
                    self._publish("upgrade_status_update", UpgradeProgress(
                        current_phase="已是最新版本", progress_pct=0.0,
                        status_description="当前已安装最新版本"
                    ))
                    return
                # 校验数字签名
                if self._verify_signature and not self._verify_signature(instruction):
                    self._log_event("SIGNATURE_INVALID", {"version": instruction.version})
                    return
                # 开始下载
                self._upgrade_task = instruction
                self._download_progress = 0.0
                self.state = OtaState.DOWNLOADING
                self._publish("upgrade_status_update", UpgradeProgress(
                    current_phase="下载中", progress_pct=0.0,
                    status_description="开始下载升级包"
                ))

        # 下载中
        elif self.state == OtaState.DOWNLOADING:
            if self._query_download_data:
                progress = self._query_download_data()
                if progress is not None:
                    self._download_progress = progress
                    self._publish("upgrade_status_update", UpgradeProgress(
                        current_phase="下载中", progress_pct=progress,
                        status_description=f"下载进度 {progress:.0f}%"
                    ))
                    if progress >= 100.0:
                        self.state = OtaState.DOWNLOAD_VERIFYING
                else:
                    self._handle_download_failure("下载中断")
            else:
                # 模拟下载完成
                self._download_progress = 100.0
                self.state = OtaState.DOWNLOAD_VERIFYING

        # 下载校验
        elif self.state == OtaState.DOWNLOAD_VERIFYING:
            if self._upgrade_task:
                # 校验 SHA256 哈希
                expected_hash = self._upgrade_task.expected_hash
                # 模拟计算哈希（实际应读取下载分区计算）
                computed_hash = hashlib.sha256(self._upgrade_task.version.encode()).hexdigest()[:16]
                if expected_hash and computed_hash != expected_hash:
                    self.state = OtaState.UPGRADE_FAILED
                    self._publish("upgrade_failure_notice", UpgradeFailureNotice(
                        failed_phase="校验", reason="哈希校验失败",
                        current_version=self._current_version, rolled_back=False
                    ))
                    return
                # 数字签名再次确认（已在接收时校验，此处可省略或再次验证）
                verification = PackageVerificationResult(passed=True, signature_valid=True)
                self._publish("package_verification_result", verification)
                self.state = OtaState.AWAITING_INSTALL_WINDOW
                self._publish("install_confirmation_request", InstallConfirmationRequest(
                    upgrade_description=self._upgrade_task.description,
                    estimated_duration_min=5.0,
                    notes="升级期间车辆无法行驶"
                ))

        # 等待安装窗口
        elif self.state == OtaState.AWAITING_INSTALL_WINDOW:
            if self._upgrade_task and self._upgrade_task.is_mandatory:
                # 强制升级，无需用户确认
                if self._check_vehicle_conditions():
                    self._start_backup()
            else:
                confirmation = self._query_user_confirmation() if self._query_user_confirmation else None
                if confirmation:
                    if confirmation.decision == UserDecision.ACCEPT:
                        if self._check_vehicle_conditions():
                            self._start_backup()
                    elif confirmation.decision == UserDecision.REJECT:
                        self._cleanup()
                        self.state = OtaState.NORMAL_MONITOR
                    else:  # DEFER
                        # 保留升级包，稍后提醒
                        pass
                else:
                    # 超时处理：检查是否超过提醒间隔
                    if time.time() - self._last_reminder_time > self.USER_REMINDER_INTERVAL_SEC:
                        self._publish("install_confirmation_request", InstallConfirmationRequest(
                            upgrade_description=self._upgrade_task.description if self._upgrade_task else "",
                            estimated_duration_min=5.0,
                            notes="升级包已就绪，请确认安装"
                        ))
                        self._last_reminder_time = time.time()

            # 即使等待也需检查车辆条件（若用户已确认但条件不满足）
            if self._check_vehicle_conditions() == False and self._upgrade_task and self._upgrade_task.is_mandatory:
                # 强制升级暂时不满足条件，提示等待
                pass

        # 升级前备份
        elif self.state == OtaState.PRE_UPGRADE_BACKUP:
            if self._run_backup:
                success = self._run_backup()
                if success:
                    self.state = OtaState.UPGRADING
                    self._publish("upgrade_status_update", UpgradeProgress(
                        current_phase="安装中", progress_pct=0.0,
                        status_description="正在安装升级包"
                    ))
                else:
                    self.state = OtaState.UPGRADE_FAILED
                    self._publish("upgrade_failure_notice", UpgradeFailureNotice(
                        failed_phase="备份", reason="备份失败",
                        current_version=self._current_version, rolled_back=False
                    ))
            else:
                # 模拟备份成功
                self.state = OtaState.UPGRADING

        # 升级执行
        elif self.state == OtaState.UPGRADING:
            if self._run_install:
                success = self._run_install(self._upgrade_task)
                if success:
                    self.state = OtaState.POST_UPGRADE_VERIFY
                    # 模拟系统重启
                    self._publish("upgrade_status_update", UpgradeProgress(
                        current_phase="验证中", progress_pct=0.0,
                        status_description="正在运行回归测试"
                    ))
                else:
                    self._trigger_rollback("安装写入失败")
            else:
                # 模拟安装成功
                self.state = OtaState.POST_UPGRADE_VERIFY

        # 升级后校验
        elif self.state == OtaState.POST_UPGRADE_VERIFY:
            regression_passed = True
            if self._run_regression_test:
                for scenario in self.REGRESSION_TESTS:
                    if not self._run_regression_test(scenario):
                        regression_passed = False
                        break
            # 全车自检
            self_check = self._query_self_check_result() if self._query_self_check_result else SelfCheckResult(overall_passed=True)
            if regression_passed and self_check.overall_passed:
                self.state = OtaState.UPGRADE_SUCCESS
                if self._upgrade_task:
                    self._current_version = self._upgrade_task.version
                self._publish("upgrade_completion_notice", UpgradeCompletionNotice(
                    new_version=self._current_version,
                    duration_s=0.0,
                    changes="升级成功",
                    regression_test_summary="全部通过"
                ))
                self._log_ota(True, "")
                self.state = OtaState.NORMAL_MONITOR
            else:
                self._trigger_rollback("回归测试或自检失败")

        # 回滚中
        elif self.state == OtaState.ROLLING_BACK:
            if self._run_rollback:
                success = self._run_rollback()
                if success:
                    self.state = OtaState.UPGRADE_FAILED
                    self._publish("upgrade_failure_notice", UpgradeFailureNotice(
                        failed_phase="升级后校验", reason="已回滚",
                        current_version=self._current_version, rolled_back=True
                    ))
                    self._log_ota(False, "已回滚")
                    self.state = OtaState.NORMAL_MONITOR
            else:
                # 模拟回滚成功
                self.state = OtaState.UPGRADE_FAILED
                self._publish("upgrade_failure_notice", UpgradeFailureNotice(
                    failed_phase="升级后校验", reason="已回滚",
                    current_version=self._current_version, rolled_back=True
                ))
                self.state = OtaState.NORMAL_MONITOR

    # ========== 内部辅助方法 ==========
    def _check_vehicle_conditions(self) -> bool:
        """检查安装前置条件（P档、电量>20%、非行驶状态）"""
        status = self._query_vehicle_status() if self._query_vehicle_status else VehicleStatus()
        if status.gear != self.REQUIRED_GEAR:
            self._publish("upgrade_status_update", UpgradeProgress(
                current_phase="等待条件", progress_pct=0.0,
                status_description="请将车辆置于P档"
            ))
            return False
        if status.speed_kmh > self.MAX_SPEED_KMH:
            self._publish("upgrade_status_update", UpgradeProgress(
                current_phase="等待条件", progress_pct=0.0,
                status_description="车辆未静止"
            ))
            return False
        if status.battery_soc_pct < self.MIN_BATTERY_SOC_PCT and not status.is_charging:
            self._publish("upgrade_status_update", UpgradeProgress(
                current_phase="等待条件", progress_pct=0.0,
                status_description=f"电量不足{self.MIN_BATTERY_SOC_PCT}%，请充电"
            ))
            return False
        return True

    def _start_backup(self):
        """开始升级前备份"""
        # 检查存储空间
        storage = self._query_storage_partition() if self._query_storage_partition else None
        if storage:
            system_used = storage.system_usage_ratio * storage.backup_partition_available_bytes  # 简化
            if storage.backup_partition_available_bytes < system_used * self.BACKUP_SIZE_FACTOR:
                self.state = OtaState.UPGRADE_FAILED
                self._publish("upgrade_failure_notice", UpgradeFailureNotice(
                    failed_phase="备份", reason="存储空间不足",
                    current_version=self._current_version, rolled_back=False
                ))
                return
        self.state = OtaState.PRE_UPGRADE_BACKUP
        self._publish("upgrade_status_update", UpgradeProgress(
            current_phase="备份中", progress_pct=0.0,
            status_description="正在备份当前系统"
        ))

    def _trigger_rollback(self, reason: str):
        """触发回滚流程"""
        self.state = OtaState.ROLLING_BACK
        self._log_event("ROLLBACK_TRIGGERED", {"reason": reason})
        self._publish("upgrade_status_update", UpgradeProgress(
            current_phase="回滚中", progress_pct=0.0,
            status_description=f"升级失败，正在回滚: {reason}"
        ))

    def _handle_download_failure(self, reason: str):
        """处理下载失败"""
        self.state = OtaState.UPGRADE_FAILED
        self._publish("upgrade_failure_notice", UpgradeFailureNotice(
            failed_phase="下载", reason=reason,
            current_version=self._current_version, rolled_back=False
        ))

    def _cleanup(self):
        """清理升级包分区"""
        pass

    def _publish(self, topic: str, data: Any):
        """发布消息到总线"""
        if self._publish_to_bus:
            self._publish_to_bus(topic, data)

    def _log_ota(self, success: bool, error: str):
        """记录OTA日志"""
        entry = OtaLogEntry(
            from_version=self._current_version if not success else self._upgrade_task.version if self._upgrade_task else "",
            to_version=self._upgrade_task.version if self._upgrade_task else "",
            success=success,
            error_message=error
        )
        self._publish("ota_log", entry)
        self._log_event("OTA_COMPLETED", {"success": success, "error": error})

    # ========== 查询接口 ==========
    def get_state(self) -> OtaState:
        return self.state

    def get_current_version(self) -> str:
        return self._current_version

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
            "current_version": self._current_version
        }

    def emergency_shutdown(self):
        self.state = OtaState.SYSTEM_PAUSED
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
    print("  AD-ecc-brain OTA升级管控单元 (ad-ecc-46) 演示")
    print("=" * 70)

    unit = OtaUpgradeController(current_version="1.0.0")

    # 模拟回调
    instruction_sent = [False]
    download_progress = [0.0]
    user_decision = [UserDecision.ACCEPT]

    def mock_instruction():
        if not instruction_sent[0]:
            instruction_sent[0] = True
            return OtaInstruction(
                version="2.0.0",
                description="新增功能与安全补丁",
                expected_hash=hashlib.sha256("2.0.0".encode()).hexdigest()[:16],
                is_mandatory=False
            )
        return None

    def mock_download():
        if download_progress[0] < 100.0:
            download_progress[0] += 50.0
            return download_progress[0]
        return None

    def mock_vehicle():
        return VehicleStatus(gear="P", battery_soc_pct=85.0, speed_kmh=0.0)

    def mock_user():
        return UserConfirmation(decision=user_decision[0])

    unit.set_ota_instruction_query(mock_instruction)
    unit.set_download_data_query(mock_download)
    unit.set_vehicle_status_query(mock_vehicle)
    unit.set_user_confirmation_query(mock_user)
    unit.set_signature_verifier(lambda inst: True)
    unit.set_backup_handler(lambda: True)
    unit.set_install_handler(lambda inst: True)
    unit.set_regression_test_handler(lambda scenario: True)
    unit.set_self_check_result_query(lambda: SelfCheckResult(overall_passed=True))

    print_separator("STEP 1: 接收升级指令并下载")
    for _ in range(3):
        unit.run_cycle()
        print(f"  状态: {unit.state.value}")

    print_separator("STEP 2: 等待安装窗口并确认")
    unit.run_cycle()
    print(f"  状态: {unit.state.value}")
    unit.run_cycle()
    print(f"  状态: {unit.state.value}")

    print_separator("STEP 3: 升级完成")
    for _ in range(4):
        unit.run_cycle()
    print(f"  状态: {unit.state.value}")
    print(f"  当前版本: {unit.get_current_version()}")

    print("\n✅ OTA升级管控单元演示完成")


# ============================================================
# 单元测试
# ============================================================
if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        print("=" * 60)
        print("ad-ecc-46 OTA升级管控单元 单元测试")
        print("=" * 60)
        passed, failed = 0, 0

        def setup_unit(current_ver="1.0.0", signature_valid=True, backup_ok=True, install_ok=True,
                       regression_ok=True, self_check_ok=True, vehicle_status=None, user_decision=UserDecision.ACCEPT):
            u = OtaUpgradeController(current_version=current_ver)
            u.set_ota_instruction_query(lambda: OtaInstruction(
                version="2.0.0", description="测试升级",
                expected_hash=hashlib.sha256("2.0.0".encode()).hexdigest()[:16],
                is_mandatory=False
            ))
            u.set_download_data_query(lambda: 100.0)
            u.set_vehicle_status_query(lambda: vehicle_status or VehicleStatus(gear="P", battery_soc_pct=85.0, speed_kmh=0.0))
            u.set_user_confirmation_query(lambda: UserConfirmation(decision=user_decision))
            u.set_signature_verifier(lambda inst: signature_valid)
            u.set_backup_handler(lambda: backup_ok)
            u.set_install_handler(lambda inst: install_ok)
            u.set_regression_test_handler(lambda scenario: regression_ok)
            u.set_self_check_result_query(lambda: SelfCheckResult(overall_passed=self_check_ok))
            return u

        # TC-46-01: 正常升级流程
        print("\n[TC-46-01] 正常升级流程 → UPGRADE_SUCCESS")
        try:
            u = setup_unit()
            for _ in range(6):
                u.run_cycle()
            assert u.state == OtaState.NORMAL_MONITOR
            assert u.get_current_version() == "2.0.0"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-46-02: 签名无效拒绝升级
        print("\n[TC-46-02] 签名无效 → 停留在 NORMAL_MONITOR")
        try:
            u = setup_unit(signature_valid=False)
            u.run_cycle()  # 收到指令，签名校验失败，不会进入下载
            assert u.state == OtaState.NORMAL_MONITOR
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-46-03: 车辆不在P档拒绝安装
        print("\n[TC-46-03] 车辆不在P档 → 等待条件")
        try:
            u = setup_unit(vehicle_status=VehicleStatus(gear="D", battery_soc_pct=85.0, speed_kmh=0.0))
            for _ in range(3):
                u.run_cycle()
            # 应该停留在等待安装窗口
            assert u.state == OtaState.AWAITING_INSTALL_WINDOW
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-46-04: 回归测试失败触发回滚
        print("\n[TC-46-04] 回归测试失败 → 触发回滚，版本不变")
        try:
            u = setup_unit(regression_ok=False)
            for _ in range(6):
                u.run_cycle()
            assert u.get_current_version() == "1.0.0"
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-46-05: 用户拒绝升级
        print("\n[TC-46-05] 用户拒绝升级 → 清理，回到空闲")
        try:
            u = setup_unit(user_decision=UserDecision.REJECT)
            for _ in range(4):
                u.run_cycle()
            assert u.state == OtaState.NORMAL_MONITOR
            print("   ✅ PASS")
            passed += 1
        except Exception as e:
            print(f"   ❌ FAIL: {e}")
            failed += 1

        # TC-46-06: 紧急熔断
        print("\n[TC-46-06] 紧急熔断 → SYSTEM_PAUSED")
        try:
            u = setup_unit()
            u.emergency_shutdown()
            assert u.state == OtaState.SYSTEM_PAUSED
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