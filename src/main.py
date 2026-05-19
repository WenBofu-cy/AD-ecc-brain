#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AD-ecc-brain 主入口（最小闭环演示）
"""

import sys
import os
sys.path.append(os.path.dirname(__file__))

from bus import memory_bus, cerebellum_bus
from module_registry import ecc_registry

# 后续将在此按顺序导入并初始化所有 47 个模块
def main():
    print("AD-ecc-brain V1.0 启动中...")
    # 依次初始化模块（占位）
    print("所有模块就绪")

if __name__ == "__main__":
    main()