# PinBridge-EDA

> 参赛赛事：嘉立创EDA AI驱动硬件开发 工具生态热身赛（AI Agent 赛道）  
> 参赛话题：`#嘉立创EDA AI生态热身赛`

**PinBridge-EDA** 是一个面向嘉立创EDA专业版（`.eprj3` + `lceda-pro` CLI）的**嵌入式软硬协同审查、PCB 信号合规检查、原理图自愈与跨平台 CMake 固件生成 Agent**。

## 核心能力规划

1. **统一前端解析（`eprj3_parser.py`）**：解析 `.eprj3` 原理图（核心板/裸芯片双模式）与 PCB 几何/叠层拓扑（`Track`、`Arc`、`Via`、`Pad`、`Copper Pour`），输出标准化 `board_spec.json` IR。
2. **原理图审查与 CLI 自愈（`sch_checker.py` + `lceda_cli.py`）**：检查引脚复用冲突、UART TX/RX 交叉、I2C 上拉、Strapping/SWD 占用，通过 `lceda-pro invoke` 原位修复。
3. **PCB 信号与高速总线审查（`pcb_checker.py`）**：连通性/飞线、Stub 桩线、退耦距离、差分/总线等长 Skew、回流地过孔（Stitching Via）、跨分割（Cross-Split）及 3W 间距检查，并联动 EDA 视图高亮定位。
4. **固件生成与编译自愈（`backends/` + `build_runner.py`）**：生成原生 CMake + Ninja + `arm-none-eabi-gcc` 固件工程，支持基于 PCB 风险的速率降频联动与 `Cppcheck` / 编译报错自愈闭环。
5. **多模型 Agent 与双栖交付（`cli.py` / `mcp_server.py` / `skill/`）**：统一 OpenAI-Compatible 接口，支持多家大模型同案例横评与 MCP 集成。

## 环境要求

- 嘉立创EDA专业版（Desktop Client `lceda-pro` >= V4.1.97）
- Python >= 3.12
- Git
- CMake + Ninja + `arm-none-eabi-gcc` + `Cppcheck`（Stage 4 固件编译链路）

## 当前进度

- [x] 技术方案规格书敲定（[docs/DESIGN_SPEC.md](docs/DESIGN_SPEC.md)）
- [x] Stage 1.1：仓库初始化与工程骨架搭建
- [ ] Stage 1.2：最小 `.eprj3` 测试工程与内部格式解剖
- [ ] Stage 1.3：`eprj3_parser.py` v0.1 原型与单元测试
