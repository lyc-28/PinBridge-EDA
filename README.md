# PinBridge-EDA

> **参赛赛事**：嘉立创EDA AI驱动硬件开发 工具生态热身赛（AI Agent 赛道）  
> **参赛话题**：`#嘉立创EDA AI生态热身赛`  
> **项目定位**：面向嘉立创EDA专业版（`.eprj3` + `lceda-pro` CLI）的**嵌入式软硬协同审查、PCB 信号合规检查、原理图自愈与跨平台 CMake 固件生成 Agent**。

---

## 💡 核心价值与链路闭环

传统硬件设计与嵌入式固件开发之间长期存在“软硬件信息断层”：
1. **原理图隐藏连接违例**：串口 TX/RX 接反、I2C 缺少上拉电阻、引脚复用冲突、ESP32 启动 Strapping / STM32 SWD 调试引脚被用户外设占用；
2. **PCB 信号/高速线物理缺陷**：高速走线出现分支桩线（Stub）、USB 差分等长偏差（Skew）、信号换层缺少伴随回流地过孔（Stitching Via）、参考层跨分割（Cross-Split）、退耦电容距芯片过远、3W 间距违例；
3. **物理缺陷未反馈至软件**：硬件走线过长或跨分割带来高频振铃与丢包隐患，但固件层依旧以全速驱动外设总线，导致样板调测偶发死锁。

**PinBridge-EDA** 建立从“**原理图逻辑设计 → PCB 物理合规深度分析 → 嘉立创EDA CLI 原位自愈/高亮 → 嵌入式 CMake 固件生成与物理降频闭环**”的全自动化工具链。

```text
       ┌────────────────────────────────────────────────────────┐
       │             JLCEDA Pro (.eprj3 工程文件夹)             │
       └──────────────────────────┬─────────────────────────────┘
                                  │
                                  ▼
       ┌────────────────────────────────────────────────────────┐
       │     统一前端解析层 (src/pinbridge/eprj3_parser.py)     │
       │  • DOCHEAD 流式解包  • 树状几何变换  • 芯片无关 IR     │
       └──────────────────────────┬─────────────────────────────┘
                                  │ board_spec.json
                 ┌────────────────┴────────────────┐
                 ▼                                 ▼
   ┌───────────────────────────┐     ┌───────────────────────────┐
   │ 原理图软硬审查与 CLI 自愈 │     │  PCB 物理/SI/PI 深度审核  │
   │   (sch_checker.py)        │     │     (pcb_checker.py)      │
   │ • 引脚复用 / 外设冲突     │     │ • 差分对 Skew / 等长计算  │
   │ • TX/RX 交叉 / I2C 上拉   │     │ • 换层回流地过孔 (2mm)   │
   │ • 晶振/按键/LED 拓扑提取  │     │ • 跨分割 / 铺铜连续性检测 │
   │ • lceda-pro 原位标号修复  │     │ • 3W 间距 / 桩线 / 退耦距 │
   └─────────────┬─────────────┘     └─────────────┬─────────────┘
                 │                                 │
                 │              ┌──────────────────┘
                 ▼              ▼
   ┌────────────────────────────────────────────────────────────┐
   │ 软硬物理约束联动 & 跨平台 CMake 固件自愈 (Stage 4)         │
   │ • PCB 物理风险驱动外设时钟降频与 GPIO 压摆率保护           │
   │ • 原生 CMake + Ninja + GCC 固件框架自动生成                │
   │ • 编译报错 / Cppcheck 静态分析错误捕获与 LLM 自愈闭环      │
   └────────────────────────────────────────────────────────────┘
```

---

## 🛠️ 环境要求与工具链依赖

PinBridge-EDA 经实机完整验证，支持 **Windows 10/11** 与 **Linux / WSL2** 双环境：

| 工具组件 | 最低版本要求 | 作用说明 |
| :--- | :--- | :--- |
| **嘉立创EDA专业版** | `v4.1.97+`（实测打通 `v4.1.126`） | 桌面版内置 `lceda-pro` CLI 工具，提供 Source API 与画布控制 |
| **Python** | `3.12+`（支持 Python 3.12 / 3.14） | 核心审查引擎与数据解析 |
| **Git** | `2.40+` | 连续提交与版本追踪 |
| **CMake & Ninja** | `CMake 3.28+`, `Ninja 1.11+` | 跨平台嵌入式固件构建 |
| **GCC 交叉编译器** | `arm-none-eabi-gcc 13.3+` | STM32 / GD32 固件编译验证 |
| **Cppcheck** | `2.21+` | 固件代码静态分析与规则扫描 |

---

## 🚀 快速上手与一键运行

### 1. 克隆工程与安装环境

```bash
git clone https://github.com/lyc-28/PinBridge-EDA.git
cd PinBridge-EDA

# 安装 Python 开发依赖
python -m pip install -e .
python -m pip install pytest
```

### 2. 检查 JLCEDA Pro 客户端连接

确保嘉立创EDA专业版客户端处于开启状态（或通过 CLI 无头模式管理）：

```bash
python -c "from pinbridge.lceda_cli import LcedaCli; print(LcedaCli().doctor())"
```

### 3. 一键全链路闭环命令（推荐：`pinbridge` CLI）

```bash
# 完整闭环：解析 -> 原理图审查/CLI 自愈 -> PCB SI/PI 审查/高亮 -> 生成 CMake 固件 & 编译自愈
pinbridge run examples/case2_fault_self_heal -o build/demo_run --heal-sch --highlight-pcb --heal-build --llm-provider mock

# 查看支持的 10+ 家大模型厂商与环境变量状态
pinbridge providers

# 对比两个硬件改版/挪脚差异（如 STM32F103 -> GD32F103）
pinbridge diff examples/case1_clean_stm32 examples/case3_pin_migration

# 生成跨平台固件（支持 STM32F103C8T6 / GD32F103C8T6 / STM32F411CEU6 / ESP32-S3-WROOM-1）
pinbridge gen-fw examples/case3_pin_migration -o build/fw_gd32 --target-mcu GD32F103C8T6 --heal-build
```

### 4. 一键运行 3 个标准测试案例与预期输出

```bash
# 运行全部 3 个标准可复现案例（含 JLCEDA Pro CLI 无头自愈与高亮）
python3 scripts/run_cases.py --live-cli
```

| 测试案例 | 工程目录 | 预期结果 |
| :--- | :--- | :--- |
| **Case 1（正常全流程）** | `examples/case1_clean_stm32` | 原理图 0 Error、PCB 0 Error、CMake + Ninja + Cppcheck 编译 0 Error 输出 `.elf/.bin/.hex` |
| **Case 2（异常审查与自愈）** | `examples/case2_fault_self_heal` | 检出串口 TX/RX 反接（2 Errors）并调用 CLI 原位修复为 0；检出 20 项 PCB SI/PI 缺陷并高亮图元；向固件注入 `BOARD_USB_FS_ENABLE_SOF_RETRY` 并编译 0 Error |
| **Case 3（改版挪脚与跨平台自愈）** | `examples/case3_pin_migration` | `diff` 检出主控切换 `STM32F103C8T6 -> GD32F103C8T6` 及 `PC13->PB12`、`PA9/PA10->PB6/PB7` 重映射；生成 108MHz GD32 工程，捕获并自愈编译报错至 0 Error |

### 5. MCP Server 与 Agent Skill 接入

- **Skill 包**：[`skill/SKILL.md`](skill/SKILL.md)（可直接导入 OpenCode / Claude Code / Codex / 嘉立创 AI Agent）
- **MCP Server（stdio JSON-RPC 2.0）**：在宿主配置中添加：

```json
{
  "mcp": {
    "pinbridge-eda": {
      "type": "local",
      "command": ["python3", "-m", "pinbridge.mcp_server"]
    }
  }
}
```

### 6. 分模块 CLI 与全套自动化测试

```bash
# 分步调用
python -m pinbridge.eprj3_parser "examples/立创·地阔星STM32F103C8T6开发板" --json-out output/board_spec.json
python -m pinbridge.sch_checker "examples/case2_fault_self_heal" --heal
python -m pinbridge.pcb_checker "examples/立创·地阔星STM32F103C8T6开发板" --highlight

# 全套 22 项单元与实机集成测试
python3 -m pytest -v
```
*(当前全套 22/22 单元与实机集成测试均 100% 通过)*

相关交付文档：[`ACCEPTANCE.md`](ACCEPTANCE.md)（逐条验收清单） · [`BENCHMARKS.md`](BENCHMARKS.md)（多模型厂商横评日志）

---

## 🔬 功能特性与技术实现清单

### 1. 统一中间层（`models.py` & `eprj3_parser.py`）
- 零依赖自研解析器，流式解析 `.esch2` 原理图与 `.epcb2` PCB 文档；
- 完整恢复原理图图元全局绝对坐标、镜像与逆时针旋转矩阵；
- 准确还原 PCB 底层器件镜像翻折（$Y \rightarrow -Y$）、$1\leftrightarrow 2$ 图层翻转及角度变换；
- 准确解码实心铺铜（`POURED.pourFill`）10-mil 坐标、外边框与内洞环结构；
- 保留 `SchematicNetLabel` 的 `primitiveId`、图页归属与挂接引脚，为后续 CLI 原位自愈打下基础。

### 2. 原理图审查与自愈（`mcu_db/` & `sch_checker.py`）
- **芯片数据库**：收录 `STM32F103C8T6`、`GD32F103C8T6`、`STM32F411CEU6`、`ESP32-S3-WROOM-1` 完整引脚及复用映射；
- **智能规则检查**：
  - 引脚复用重映射检查（`MCU_PIN_MUX_CONFLICT` / `MCU_PIN_REMAP_REQUIRED`）；
  - 串口收发反接检查（`UART_TX_RX_CROSSOVER`）；
  - I2C 总线上拉电阻缺失检测（`I2C_MISSING_PULLUP`）；
  - 调试口被占用与启动脚悬空（`SWD_DEBUG_PIN_CONFLICT` / `BOOT_PIN_FLOATING`）；
  - 外部高速晶振频率超标检查（`HSE_FREQ_OUT_OF_RANGE`）。
- **拓扑信息提取**：自动推导晶振频率（如 8.0MHz HSE、32.768kHz LSE）、LED 驱动极性、按键触发有效电平及 I2C 从机地址脚配置。
- **CLI 原位闭环修复**：通过 `LcedaCli.update_net_labels` 调用客户端内置 `SCH_SourcePrimitiveAttribute.updateNetLabel` + `waitForPersistReady` 实现无损原地落盘。

### 3. PCB 几何与高速线 SI/PI 深度审查（`pcb_checker.py`）
- **连通性与孤岛检查（`PCB_UNROUTED_NET`）**：跨器件焊盘、走线节点、过孔与实心铺铜连通拓扑图构建，精准定位断路孤岛（实测准确抓出开发板 R11.2 未接通 3.3V 异常）；
- **差分对与总线等长 Skew（`PCB_DIFF_PAIR_SKEW` / `PCB_BUS_LENGTH_SKEW`）**：
  - 精确累计走线物理长度（包含圆弧与微线段）；
  - 区分“全网络物理总长”与“芯片到芯片点对点主径长度”，排除 Type-C 正反插及分支引入的干扰指标；
- **回流地过孔检查（`PCB_MISSING_RETURN_VIA`）**：针对 USB/MIPI/晶振等高频信号换层过孔，校验 2.0 mm 半径内是否存在伴随回流地过孔（Stitching Via）；
- **跨参考平面分割（`PCB_CROSS_SPLIT`）**：沿走线精细步进采样，基于奇偶多边形算法校验相邻参考层地铺铜覆盖连续性；
- **分支桩线与断头线（`PCB_HIGH_SPEED_STUB` / `PCB_DANGLING_TRACK`）**：
  - 智能识别 Type-C 正反插插座内部跳线（不误报）；
  - 准确识别高频信号引出至外接排针（如地阔星 USB D- 连至 H5.13、32kHz 晶振连至排针）带来的桩线反射与天线辐射风险；
- **3W 安全间距与地屏蔽识别（`PCB_3W_VIOLATION` / `PCB_PARALLEL_CROSSTALK`）**：
  - 检测高频线并行紧贴走线，自动排除共面地保护线（Ground Guard Trace）；
- **软硬物理联动（`FirmwareConstraintHint`）**：
  - 自动向固件层注入配置提示（例如 USB 换层缺地过孔时提示启用全速 12M 并开启 SOF 重传机制，SPI 跨分割或超长时提示降低预分频）。

### 4. 固件生成、物理约束联动与编译自愈（`firmware_generator.py` & `build_runner.py`）
- **CMake + Ninja + GCC 嵌入式工程生成**：
  - 自动生成标准 CLion 原生目录结构（`CMakeLists.txt`、`arm-none-eabi.cmake`、`Core/`、`Drivers/CMSIS`、`ld/`、`startup/`）；
  - 纯轻量化标准 CMSIS 寄存器定义与中断向量表，脱离庞大厂商 SDK 依赖，瞬间秒级构建；
- **硬件拓扑与 SI/PI 约束物理注入（`board_config.h` & `board_config.c`）**：
  - 晶振频率自动计算 PLL 倍频系数（如 8MHz HSE 自动计算 9 倍频达到 72MHz 系统主频）；
  - 用户 LED / 按键有效电平自动生成安全操控宏（如 `LED2_On()`, `LED2_Off()`, `LED2_Toggle()`）；
  - 将 PCB SI/PI 审查结论落地为代码级保护策略（如 `BOARD_USB_FS_ENABLE_SOF_RETRY`, `BOARD_SPI1_PRESCALER`）；
- **用户业务代码防冲保护（User Code Preservation）**：
  - 严格识别并保留 `/* USER CODE BEGIN <tag> */ ... /* USER CODE END <tag> */` 区块，重新生成固件时用户编写的业务逻辑 100% 完好无损；
- **全自动编译与 Cppcheck 静态合规**：
  - 一键驱动本地 `cmake -G Ninja`、`ninja` 构建输出 `.elf`、`.bin`、`.hex` 与 `.map` 固件产物；
  - 联动 `cppcheck` 进行内存与越界静态分析，实现 0 Error 交付；
- **编译器报错自愈引擎（`CompilerSelfHealer`）**：
  - 捕获 `file:line:col: error` 编译日志，智能识别宏名拼写错误（如 `did you mean ...`）、缺失标准头文件（`<stdint.h>`, `<stdbool.h>`, `<stddef.h>`）、未声明函数原型及链接未定义符号；
  - 实施规则/LLM 驱动的原位源码补丁重编迭代，直至实现 0 Error 成功收敛。

---

## 📅 项目路线图与阶段进展

- [x] **Stage 1**：基础设施与统一数据层
  - 规格书与规范目录初始化
  - `.eprj3` 内部结构逆向解剖与数据模型设计（`models.py`）
  - 纯 Python 原理图 + PCB 几何流式解析器（`eprj3_parser.py`）
  - 单元测试与真实工程验证（`test_eprj3_parser.py`）
- [x] **Stage 2**：原理图软硬协同审查与 CLI 原位自愈
  - `lceda-pro` CLI 高层封装与会话管理（`lceda_cli.py`）
  - 常见 MCU 引脚复用与外设定义数据库（`mcu_db/`）
  - 原理图拓扑提取与违规项检测规则引擎（`sch_checker.py`）
  - 自动化原位网络标号修复与实机落盘测试（`test_sch_checker.py`）
- [x] **Stage 3**：PCB 信号物理与 SI/PI 合规审查
  - 2D 几何与实心铺铜内洞奇偶算法引擎（`pcb_checker.py`）
  - 8 项 SI/PI 与几何拓扑检查规则
  - 硬件风险向固件约束联动输出（`FirmwareConstraintHint`）
  - 嘉立创EDA专业版 PCB 视图图元自动高亮测试（`test_pcb_checker.py`）
- [x] **Stage 4**：固件生成、物理约束联动与编译自愈（`firmware_generator.py` + `build_runner.py`）
  - 标准 CMake + Ninja + arm-none-eabi-gcc 嵌入式工程生成引擎
  - 自动注入 CMSIS 寄存器定义、启动汇编、链接脚本与轻量 HAL 驱动
  - PCB 物理风险（高速走线回流地孔缺失、走线超长、跨分割）自动注入固件参数（USB 校验重传、SPI 降频、GPIO medium slew rate）
  - 用户业务代码防冲保护（保留 `/* USER CODE BEGIN ... */` 块）
  - 自动编译执行（生成 `.elf` / `.bin` / `.hex` / `.map`）、Cppcheck 静态分析与编译器错误自愈闭环（`test_firmware.py`）
- [x] **Stage 5**：AI Agent 多模型兼容横评与交付
  - 统一 OpenAI-Compatible + Anthropic 适配层（`llm_adapter.py`，支持 10+ 厂商）
  - 命令行 Runner（`cli.py`）、MCP 服务器（`mcp_server.py`）与 Agent Skill（`skill/SKILL.md`）
  - 硬件改版/挪脚追踪（`board_diff.py`）与跨平台迁移（`GD32F103C8T6`、`STM32F411CEU6`、`ESP32-S3-WROOM-1`）
  - 3 个标准测试案例（Case 1 正常、Case 2 异常自愈、Case 3 改版迁移）与一键验证脚本（`scripts/run_cases.py`）
  - 多模型厂商评测日志（`BENCHMARKS.md`）与交付验收文档（`ACCEPTANCE.md`）

---

## 📄 开源许可

本项目遵循 [MIT License](LICENSE) 开源协议。
