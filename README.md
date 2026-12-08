# PinBridge-EDA

> **参赛赛事**：嘉立创EDA AI驱动硬件开发 工具生态热身赛（AI Agent 赛道）  
> **参赛话题**：`#嘉立创EDA AI生态热身赛`

**PinBridge-EDA** 是一个把**嘉立创EDA专业版（`.eprj3`）**和**嵌入式软件开发（C / CMake）**连起来的 AI 工具插件（支持 MCP + Skill + 命令行）。

以往做一块嵌入式板子，硬件画完图后，软件工程师还要人工对照原理图抄引脚、猜晶振频率、排查高速线隐患、手动建工程；硬件一旦改版换芯，软件又要全部重核一遍。**装上 PinBridge-EDA 后，你只需要对 AI 说一句话：**

> **查原理图 → 自动在 EDA 里改错 → 查 PCB 高速线隐患 → 在 EDA 窗口里高亮问题走线 → 自动生成并编译好 STM32/GD32/ESP32 固件。**

```text
  [1] 嘉立创EDA工程 (.eprj3)
           │
           ▼
  [2] 原理图体检 ──► 发现接反/冲突? ──► 调用 lceda-pro CLI 原地自动修好 (2错→0错)
           │
           ▼
  [3] PCB 高速信号体检 ──► 发现孤岛/少回流地孔/线长差? ──► 在打开的 EDA 窗口里高亮并放大给你看
           │                                                  │
           │             (把物理风险翻译成软件保护参数) ◄──────┘
           ▼
  [4] 自动生成固件 & 编译 ──► 生成 CMake 工程 + 注入保护宏 ──► Ninja 编译 + Cppcheck 静态检查 ──► 输出 .elf / .bin
```

---

## ✨ 它能帮你做什么？（五大核心功能）

### 1. 原理图自动查错 + 一键原位修复
不用肉眼一行行翻原理图，自动帮你抓出常见低级失误：
- **串口 TX/RX 接反**、**I2C 忘接上拉电阻**；
- **SWD 调试口被占用**、**BOOT 启动脚悬空**、**外部晶振超频**；
- **引脚复用/重映射提醒**（例如把 USART1 挪到 `PB6/PB7` 时，自动提醒必须开启 AFIO 重映射）。
- **真正能自己改图**：遇到可以自动修的问题（如 `PA9/PA10` 网络标签贴反），直接通过嘉立创EDA专业版内置的 `lceda-pro` CLI 在原工程里**原地改对并落盘**。

### 2. PCB 高速信号体检 + 编辑器实机高亮
嘉立创EDA 自带 DRC 只管“连没连、碰没碰”，PinBridge-EDA 额外帮你做 **信号完整性（SI/PI）深度审计**：
- 抓出 **没连上的虚焊孤岛**（如某个上拉电阻焊盘其实没接上 `3V3` 电源）；
- 算出 **USB / MIPI 差分对的实际线长差（Skew）**，自动区分 Type-C 正反插跳线与真正的外部排针桩线（Stub）；
- 检查高速换层过孔 **2mm 内有没有打 GND 回流地孔**、是否 **跨参考地平面分割**、是否满足 **3W 间距**、退耦电容是不是离芯片引脚太远；
- **所见即所得**：只要你电脑上开着嘉立创EDA专业版，AI 会直接在你的 PCB 界面里**把违规走线和过孔批量选中高亮，并自动缩放到画面中央**。

### 3. 硬件缺陷自动“保护”固件（软硬联动）
硬件的小瑕疵往往是软件玄学死机的元凶。PinBridge-EDA 会把 PCB 审查结果直接带进固件代码里：
- 发现 **USB 过孔附近漏打 GND 回流地孔** → 自动在生成的 `board_config.h` 中开启 `BOARD_USB_FS_ENABLE_SOF_RETRY`（SOF 重试与全速保护）；
- 发现 **SPI 走线过长或跨分割** → 自动注入降频预分频与中等 GPIO 压摆率配置（`BOARD_SPI1_PRESCALER`）。

### 4. 一键生成 CMake 固件 + 编译自愈 + 防覆盖保护
- 自动从原理图提取晶振频率（如 8MHz 自动算好 PLL 倍频）、LED 有效电平、按键极性与外设引脚，生成可直接编译的轻量级 CMake + Ninja 工程（无需手动配置庞大 SDK）；
- 支持多平台目标芯片：**`STM32F103C8T6`**、**`GD32F103C8T6`**（108MHz）、**`STM32F411CEU6`**、**`ESP32-S3-WROOM-1`**；
- 自动驱动 `arm-none-eabi-gcc` 编译出 `.elf / .bin / .hex / .map`，并用 `Cppcheck` 做静态检查；
- 如果编译报错（如拼写错误、缺头文件、符号未定义），内置**编译自愈引擎**自动打补丁重试直到 0 Error；
- 严格保留 `/* USER CODE BEGIN ... */ ... /* USER CODE END ... */` 区间内的手写业务代码，重新生成绝不覆盖。

### 5. 硬件改版/换芯片，软件跟着自动迁移
当主控从 `STM32F103C8T6` 换成 `GD32F103C8T6`，同时还把 LED 从 `PC13` 挪到 `PB12`、把串口改到 `PB6/PB7`：
- 一键比对新旧两版 `.eprj3` 工程差异，列出**器件增减、引脚挪动、PCB 走线变化**；
- 自动切换新芯片编译配置，并在初始化代码中**自动补上 `AFIO->MAPR |= AFIO_MAPR_USART1_REMAP` 与同步 `SysTick` 主频**。

---

## 🛠️ 怎么用？（两种方式，几分钟上手）

### 准备工作
确保电脑已安装（支持 **Windows 10/11** 与 **Linux / WSL2**）：
- **嘉立创EDA专业版桌面端**（`v4.1.97+`，实测 `v4.1.126`）
- **Python 3.12+**、**Git**
- **嵌入式构建工具**（若要现场编译固件）：`CMake 3.28+`、`Ninja 1.11+`、`arm-none-eabi-gcc 13.3+`、`Cppcheck 2.21+`

安装 PinBridge-EDA：
```bash
git clone https://github.com/lyc-28/PinBridge-EDA.git
cd PinBridge-EDA
python -m pip install -e .
```

检查嘉立创EDA 客户端连接是否正常：
```bash
python -c "from pinbridge.lceda_cli import LcedaCli; print(LcedaCli().doctor())"
```

---

### 方式一：给你的 AI Agent（Codex / OpenCode / Claude Code）装上插件（推荐）

1. **安装 Skill**：将 [`skill/SKILL.md`](skill/SKILL.md) 复制到你的 Agent Skill 目录（例如 Codex 的 `~/.codex/skills/pinbridge-eda/SKILL.md`）。
2. **挂载 MCP Server**：在你的 Agent 配置文件里加入：
   - TOML 格式（如 Codex `~/.codex/config.toml`）：
     ```toml
     [mcp_servers.pinbridge]
     command = "python"
     args = ["-m", "pinbridge.mcp_server"]
     ```
   - JSON 格式（如 OpenCode / Claude Code）：
     ```json
     {
       "mcp": {
         "pinbridge-eda": {
           "type": "local",
           "command": ["python", "-m", "pinbridge.mcp_server"]
         }
       }
     }
     ```
3. **直接对 AI 说人话**（打开任意新目录即可，AI 会自动调用内置的 7 个 MCP 工具）：
   - **查图改错 + 高亮 + 生固件**：
     > 帮我检查 `D:\Project\PinBridge-EDA\examples\case2_fault_self_heal` 这个工程的原理图和 PCB 问题。能自动修的原理图错误请原地帮我修好，并在嘉立创EDA PCB 里高亮违规走线，最后生成带物理保护的固件编译到 `D:\Project\PinBridge-EDA\build\my_fw`。
   - **硬件改版对比 + 换芯片迁移**：
     > 对比 `examples/case1_clean_stm32` 和 `examples/case3_pin_migration` 的硬件差异，把新版 GD32F103C8T6 固件生成并编译到 `build/gd32_fw`，告诉我哪些驱动需要同步修改。

<details>
<summary>点击查看：已暴露的 7 个 MCP 工具清单</summary>

| MCP 工具名 | 作用 |
| :--- | :--- |
| `pinbridge_parse_eprj3` | 解析 `.eprj3` 工程为结构化硬件描述 |
| `pinbridge_check_schematic` | 检查原理图接线/复用/电源/调试口冲突 |
| `pinbridge_heal_schematic` | 通过 `lceda-pro` CLI 原位修复可自愈原理图错误 |
| `pinbridge_check_pcb` | 执行 8 项 PCB SI/PI 深度审计并生成固件约束提示 |
| `pinbridge_highlight_pcb` | 在当前打开（或无头开启）的嘉立创EDA PCB 视图中高亮并缩放至违规图元 |
| `pinbridge_diff_revisions` | 对比两版 `.eprj3` 工程的芯片、引脚映射与 PCB 走线变化 |
| `pinbridge_generate_and_build_firmware` | 生成 CMake 固件并运行 Ninja + Cppcheck + 自动编译自愈 |

</details>

---

### 方式二：直接用命令行（`pinbridge` CLI）

```bash
# 1. 一键全流程（查原理图+原位修错 -> 查PCB+高亮 -> 生固件 -> 编译+自动修错）
pinbridge run examples/case2_fault_self_heal -o build/demo_run --heal-sch --highlight-pcb --heal-build --llm-provider mock

# 2. 只对比两个版本的硬件改动
pinbridge diff examples/case1_clean_stm32 examples/case3_pin_migration

# 3. 单独生成并编译跨平台固件（支持 STM32F103C8T6 / GD32F103C8T6 / STM32F411CEU6 / ESP32-S3-WROOM-1）
pinbridge gen-fw examples/case3_pin_migration -o build/fw_gd32 --target-mcu GD32F103C8T6 --heal-build

# 4. 查看支持的 10+ 家大模型（DeepSeek / 通义千问 / 智谱 / Kimi / Claude / OpenAI / Gemini / Ollama 等）
pinbridge providers
```

---

## 📦 自带 3 个开箱即用的体验工程

你可以直接运行一键验证脚本，体验完整效果：
```bash
python3 scripts/run_cases.py --live-cli
```

| 案例名称 | 工程路径 | 模拟场景与实际效果 |
| :--- | :--- | :--- |
| **Case 1：正常开发板** | `examples/case1_clean_stm32` | 正常 STM32F103 板子：原理图 0 错、PCB 0 错，自动生成并一次编出 `.elf / .bin / .hex` |
| **Case 2：故障自愈 + 高亮** | `examples/case2_fault_self_heal` | 埋入了 TX/RX 接反与 PCB 虚焊/缺地孔隐患：CLI 自动把原理图 **2 错修成 0 错**，在 EDA 界面**高亮选中违规走线**，并在固件中注入 `BOARD_USB_FS_ENABLE_SOF_RETRY` 编出固件 |
| **Case 3：换芯片改版迁移** | `examples/case3_pin_migration` | 从 `STM32F103` 换芯为 `GD32F103` 且 LED/USART1 挪脚：自动输出差异报告、补全 `AFIO` 重映射并编出 108MHz GD32 固件 |

---

## 📂 项目目录与更多文档

```text
PinBridge-EDA/
├── src/pinbridge/
│   ├── eprj3_parser.py        # 嘉立创EDA .eprj3 原理图与 PCB 解析器
│   ├── lceda_cli.py           # lceda-pro CLI 封装（支持自动复用桌面端已打开会话）
│   ├── sch_checker.py         # 原理图软硬协同审查与原位自愈引擎
│   ├── pcb_checker.py         # PCB 几何与高速信号 SI/PI 审计 + 编辑器高亮
│   ├── firmware_generator.py  # 跨平台 CMake 固件生成器（含 USER CODE 保护与 SI/PI 注入）
│   ├── build_runner.py        # CMake/Ninja/GCC/Cppcheck 执行器与编译自愈闭环
│   ├── board_diff.py          # 双版本硬件差异对比与引脚迁移追踪
│   ├── llm_adapter.py         # 多模型适配层（支持 10+ 国内外主流模型）
│   ├── cli.py / mcp_server.py # 统一命令行与标准 stdio MCP Server
│   └── templates/             # 内置轻量化 CMSIS / 启动文件 / 链接脚本模板
├── mcu_db/                    # STM32 / GD32 / ESP32 引脚与复用映射数据库
├── skill/SKILL.md             # AI Agent Skill 说明书
├── examples/                  # 3 个可直接复现的 .eprj3 测试工程
├── tests/                     # 22 项单元与实机联调自动化测试
└── docs/                      # 设计规格书与真机测试/录屏指南
```

- **自动化测试**：`python3 -m pytest -v`（当前 **22/22 全部通过**）
- **更多参考文档**：
  - [`docs/TESTING_GUIDE.md`](docs/TESTING_GUIDE.md)（完整真机测试指南与演示录屏脚本）
  - [`ACCEPTANCE.md`](ACCEPTANCE.md)（逐条功能验收清单）
  - [`BENCHMARKS.md`](BENCHMARKS.md)（多大模型厂商评测记录）
  - [`docs/DESIGN_SPEC.md`](docs/DESIGN_SPEC.md)（完整技术方案规格书）

---

## 📄 开源许可

本项目遵循 [MIT License](LICENSE) 开源协议。
