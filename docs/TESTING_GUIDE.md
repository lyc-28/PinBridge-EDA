# PinBridge-EDA 全面测试、冷启动 Agent 联调与录屏指南 (`TESTING_GUIDE.md`)

> 本文档用于指导在本地电脑（Windows + WSL2 + 嘉立创EDA专业版）完成 **全链路功能验证、换新 Agent 冷启动实测、多模型横评与竞赛演示录屏**。

---

## 一、关于“换一个 Agent 装上项目进行测试”的说明

**强烈建议这样做，而且这是 AI Agent 赛道最具说服力的测试方式。**

原因如下：
1. **验证“真·零上下文冷启动”**：当前开发对话知道项目的全部内部代码细节；换一个**全新的 Agent 会话 / 另一个 Coding Agent**（如新开一个空目录的 OpenCode、Claude Code、Cursor 或 Windsurf），只安装本项目的 **CLI + MCP + Skill**，能真实检验普通用户/评委拿到仓库后能否直接跑通。
2. **验证交互载体**：证明 PinBridge-EDA 既能当命令行工具（`pinbridge`），也能作为 MCP Server（`pinbridge-mcp`）和 Agent Skill（`skill/SKILL.md`）被任意主流 Agent 自主发现和调用。

---

## 二、测试前一次性安装（WSL 与 Windows 通用）

### 1. 安装 `pinbridge` 包与命令行入口

在 **WSL 终端**（如果你在 WSL 里跑 OpenCode / Claude Code）：
```bash
cd /mnt/d/Project/PinBridge-EDA
python3 -m pip install -e . --no-build-isolation
pinbridge --help
```

在 **Windows PowerShell**（如果你在 Windows 原生跑 Cursor / Claude Desktop / Windsurf）：
```powershell
cd D:\Project\PinBridge-EDA
python -m pip install -e . --no-build-isolation
pinbridge --help
```

### 2. 为新 Agent 安装 Skill 与 MCP Server

1. **安装 Skill**：将 `skill/SKILL.md` 复制到对应 Agent 的全局或测试工作区技能目录：
   - **OpenCode**：`~/.config/opencode/skills/pinbridge-eda/SKILL.md`
   - **Claude Code**：`~/.claude/skills/pinbridge-eda/SKILL.md`
   - **通用项目级**：`<测试工作区>/.opencode/skills/pinbridge-eda/SKILL.md`

2. **挂载 MCP Server**（按新 Agent 运行环境二选一）：
   - **WSL 环境宿主**（`opencode.json`）：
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
   - **Windows 原生宿主**（Cursor / Claude Desktop `.mcp.json`）：
     ```json
     {
       "mcpServers": {
         "pinbridge-eda": {
           "command": "D:\\Python3.12.10\\python.exe",
           "args": ["-m", "pinbridge.mcp_server"]
         }
       }
     }
     ```

3. **准备可安全修改的演示副本**（避免污染 Git 里的原始案例）：
   ```bash
   cp -r examples/case2_fault_self_heal examples/demo_case2_gui
   ```
   > 注意：演示副本**必须放在 `examples/` 目录下**（嘉立创EDA CLI 允许的工程根目录 `APP_PROJECT_DIR`），且操作完成后记得删除 `examples/demo_case2_gui` 或不纳入 Git。

---

## 三、完整测试清单（共 6 项测试）

| 编号 | 测试名称 | 测试目标 | 建议录屏 |
| :---: | :--- | :--- | :---: |
| **T1** | 自动化回归 & 格式校验 | 验证 22 项 pytest 与官方 `.esch2`/`.epcb2` 格式零错误 | 简录终端结尾 |
| **T2** | Case 1 正常全流程 | 验证干净工程（0 SCH / 0 PCB）全速编译输出 `.elf` | ✅ 必录 |
| **T3** | **GUI 联动：原理图自愈 + PCB 高亮** | **Windows 打开嘉立创EDA桌面端，肉眼确认标号原地修改 & PCB 违规走线选中高亮** | ⭐ **核心必录** |
| **T4** | Case 3 改版挪脚与跨平台迁移 + 编译自愈 | 验证 `diff` 追踪、`STM32->GD32` 迁移、`USER CODE` 保留及编译报错自动修到 0 Error | ⭐ **核心必录** |
| **T5** | **换新 Agent 冷启动对话实测** | 用只装了 Skill+MCP 的全新 Agent，纯自然语言完成 T3/T4 闭环 | ⭐ **强烈建议录** |
| **T6** | 多大模型厂商横向评测 | 配置真 Key 跑通 `run_benchmarks.py`，填充 `BENCHMARKS.md` | 展示结果表 |

---

## 四、分步实操测试步骤

### T1：自动化回归与官方格式校验
```bash
cd /mnt/d/Project/PinBridge-EDA
python3 -m pytest -v
python3 scripts/run_cases.py --live-cli
```
**验收标准**：`22 passed`，`run_cases.py` 3 个案例全部 `"passed": true`。

---

### T2：Case 1（正常工程全流程）
```bash
pinbridge run examples/case1_clean_stm32 -o build/test_case1 --build
```
**验收标准**：
- 原理图检查：`Errors: 0 | Warnings: 0`
- PCB 检查：`error_count: 0`
- `build/test_case1/firmware/Core/Inc/board_config.h` 中包含 `#define BOARD_PCB_SI_PI_STATUS_PASS 1`
- `build/test_case1/firmware/build/` 下生成 `.elf`、`.bin`、`.hex`、`.map`，Cppcheck 0 Error。

---

### T3：Case 2 GUI 可视化联动（重点肉眼验证）
> **目的**：验证工具在**真实打开的嘉立创EDA专业版窗口**里也能联动操作。

1. 在 Windows 启动**嘉立创EDA专业版**，菜单 `文件 -> 打开`，打开：
   `D:\Project\PinBridge-EDA\examples\demo_case2_gui\case2_fault_self_heal.eprj3`
2. 先切换并停留在 **PCB 视图**，然后在终端执行：
   ```bash
   pinbridge check-pcb examples/demo_case2_gui --highlight
   ```
   **肉眼检查**：嘉立创EDA PCB 画布中应自动选中高亮违规走线与过孔（如 USB 换层过孔、桩线、3W 违规线段），终端输出量化坐标与 `selectedIds`。
3. 切换到 **原理图视图**，先检查：
   ```bash
   pinbridge check-sch examples/demo_case2_gui
   ```
   终端应报告 2 个 Error：`PA9` 上接了 `PA10/USART1_RX`、`PA10` 上接了 `PA9/USART1_TX`。
4. 执行 CLI 原位自愈：
   ```bash
   pinbridge check-sch examples/demo_case2_gui --heal
   ```
   **验收标准**：终端输出 `errors: 2 -> 0`；重新在原理图检查或重载工程后，两个反接的网络标号已恢复为 `PA9/USART1_TX` 与 `PA10/USART1_RX`。
5. 生成带物理风险降频保护的固件并编译：
   ```bash
   pinbridge gen-fw examples/demo_case2_gui -o build/test_case2_fw --build
   ```
   **验收标准**：打开 `build/test_case2_fw/Core/Inc/board_config.h`，确认已自动注入 `BOARD_USB_FS_ENABLE_SOF_RETRY` 宏，且编译 0 Error。

---

### T4：Case 3（改版挪脚 + 跨平台迁移 + 编译报错自愈）
1. **硬件改版追踪**：
   ```bash
   pinbridge diff examples/case1_clean_stm32 examples/case3_pin_migration
   ```
   **验收标准**：输出 `MCU: STM32F103C8T6 -> GD32F103C8T6 (CHANGED)`，并列出 `PC13 -> PB12`、`PA9/PA10 -> PB6/PB7` 迁移详情。
2. **`USER CODE` 保护测试**：
   - 先生成一版固件：`pinbridge gen-fw examples/case1_clean_stm32 -o build/test_case3_fw`
   - 打开 `build/test_case3_fw/Core/Src/main.c`，在 `/* USER CODE BEGIN 2 */` 与 `/* USER CODE END 2 */` 之间写入一行注释或代码（如 `int user_custom_flag = 42;`）。
   - 用 Case 3（已换芯片和引脚）重新覆盖生成到**同一目录**：
     `pinbridge gen-fw examples/case3_pin_migration -o build/test_case3_fw --diff-from examples/case1_clean_stm32 --target-mcu GD32F103C8T6`
   - **验收标准**：`board_config.h` 已变成 `GD32F103C8T6`（108MHz、`PB12` LED），同时 `main.c` 中的 `int user_custom_flag = 42;` **完好保留**。
3. **编译报错自愈测试**：
   - 在 `build/test_case3_fw/Core/Src/board_config.c` 中故意把 `RCC_CR_HSEON` 改成 `RCC_CR_HSEON_TYPO`。
   - 执行：`pinbridge gen-fw examples/case3_pin_migration -o build/test_case3_fw --heal-build`（或直接调用 `CompilerSelfHealer` 对现有目录自愈，注意不要用 `gen-fw` 覆盖刚改坏的文件，直接用 python 测试编译自愈）：
     ```bash
     python3 -c "from pinbridge.build_runner import CompilerSelfHealer; ok, reps, _ = CompilerSelfHealer().heal_and_build('build/test_case3_fw'); print('ok:', ok, 'repairs:', reps)"
     ```
   - **验收标准**：输出 `ok: True` 与自动修复记录，并重新编译出 0 Error `.elf`。

---

### T5：换新 Agent 冷启动实测（验证 MCP + Skill）
1. 新开一个**空白文件夹**作为新 Agent 的工作区（例如 `/tmp/agent_eval` 或 `D:\Project\agent_eval`，不要放在 `PinBridge-EDA` 源码目录里，确保它不是直接看源码，而是通过 Skill/MCP 工作）。
2. 确保新 Agent 已加载 `pinbridge-eda` Skill 与 `pinbridge-eda` MCP Server，且嘉立创EDA专业版客户端已打开。
3. 复制测试工程副本后，向新 Agent 发送以下 **3 段测试提示词**（一次发一段，观察其自主调工具过程）：

- **Prompt 1（原理图+PCB联动审查与自愈）**：
  > 我有一个嘉立创EDA工程在 `D:\Project\PinBridge-EDA\examples\demo_case2_gui`。请你用 PinBridge 工具检查它的原理图和 PCB 高速信号问题：如果原理图有能自动修复的错误，请帮我原地修复；同时在嘉立创EDA PCB 视图中高亮违规走线，并把物理约束风险汇总给我。
  - **预期**：新 Agent 自动调用 `pinbridge_check_schematic` -> `pinbridge_heal_schematic` -> `pinbridge_check_pcb` -> `pinbridge_highlight_pcb`。

- **Prompt 2（硬→软联动固件生成与编译）**：
  > 请根据上面修复后的 `demo_case2_gui` 工程，生成带 SI/PI 约束保护的 CMake 嵌入式固件到 `D:\Project\PinBridge-EDA\build\agent_demo_fw`，并执行 Ninja 编译和 Cppcheck 静态检查，确认 0 Error。
  - **预期**：Agent 调用 `pinbridge_generate_and_build_firmware`，输出 `.elf` 和 `BOARD_USB_FS_ENABLE_SOF_RETRY` 注入结果。

- **Prompt 3（改版追踪与跨平台迁移）**：
  > 我们把板子从 `D:\Project\PinBridge-EDA\examples\case1_clean_stm32` 改版成了 `D:\Project\PinBridge-EDA\examples\case3_pin_migration`。请帮我对比两版工程的引脚与主控变化，并迁移生成目标平台固件验证可编译。
  - **预期**：Agent 调用 `pinbridge_diff_revisions` 与 `pinbridge_generate_and_build_firmware(target_mcu="GD32F103C8T6")`。

---

### T6：多大模型厂商实测（完善 `BENCHMARKS.md`）
配置你拥有的真实 API Key 后运行（以 DeepSeek + Qwen 为例）：
```bash
export DEEPSEEK_API_KEY="你的key"
export DASHSCOPE_API_KEY="你的key"
python3 scripts/run_benchmarks.py --providers mock,deepseek,qwen --live-cli --json-out build/benchmarks_real.json
```
将结果补充写入 `BENCHMARKS.md` 后推送更新即可。

---

## 五、竞赛演示视频录屏规划（建议 4~5 分钟）

> **画面布局建议**：左右分屏（左边：终端 / 新 Agent 对话窗口；右边：Windows 嘉立创EDA专业版桌面端 + 代码编辑器），清晰展示“软硬联动”。

| 片段 | 时长 | 录屏内容 | 关键画面/字幕高亮 |
| :--- | :--- | :--- | :--- |
| **1. 开场与闭环痛点** | 0:00–0:35 | 展示 `README.md` 架构图与环境检查（`lceda-pro doctor`、`pinbridge providers`） | 强调“原理图→PCB SI/PI→CMake 固件→编译自愈”全链路 |
| **2. Case 2 原理图自愈 + PCB 实机高亮** | 0:35–2:00 | **必录**：用真实嘉立创EDA打开 `demo_case2_gui`，运行 `check-sch --heal` 看到 2→0 修复；运行 `check-pcb --highlight` **特写右屏 PCB 违规走线被批量选中高亮** | 标出 `R11.2 断路`、`USB 缺回流地孔`、`H5.13 桩线` |
| **3. Case 1 vs Case 2 固件物理联动** | 2:00–2:50 | **必录**：对比生成后的 `board_config.h`（Case 1 全绿 `PASS` vs Case 2 自动注入 `BOARD_USB_FS_ENABLE_SOF_RETRY`），实时跑 `Ninja + Cppcheck` 0 Error 出 `.elf` | 突出“硬件隐患自动驱动软件保守策略” |
| **4. Case 3 改版跨平台 + 编译自愈** | 2:50–3:50 | **必录**：展示 `pinbridge diff` 追踪 `PC13->PB12`、`STM32->GD32`；演示 `/* USER CODE BEGIN */` 代码保留；故意改坏 `board_config.c` 后触发 `CompilerSelfHealer` 自动修回 0 Error | 突出“跨主控迁移 & 编译器自愈闭环” |
| **5. 新 Agent（MCP+Skill）冷启动演示** | 3:50–4:45 | **强烈加分**：切换到全新 Agent（无源码上下文），发送自然语言指令，AI 自主调度 MCP 工具完成检查+编译；最后展示 `22/22 pytest` 与多模型横评 | 投稿标题/简介带上 **`#嘉立创EDA AI生态热身赛`** |

---

## 六、测试完成后的清理检查
测试和录屏完成后，清理临时演示文件夹再确认 Git 干净：
```bash
rm -rf examples/demo_case2_gui examples/_tmp_* build/
git status
```
