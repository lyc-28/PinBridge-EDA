# PinBridge-EDA 多模型兼容性与横评日志 (`BENCHMARKS.md`)

> 同一套代码版本 + 同一组 3 个标准 `.eprj3` 案例（`case1_clean_stm32`、`case2_fault_self_heal`、`case3_pin_migration`）的一键跨厂商评测框架。

---

## 1. 支持的模型厂商清单 (`pinbridge providers`)

`src/pinbridge/llm_adapter.py` 原生采用零三方依赖标准库 HTTP 实现 **OpenAI-Compatible**（`/v1/chat/completions`）与 **Anthropic**（`/v1/messages`）双协议兼容：

| Provider ID | 厂商 / 平台 | 默认模型 | 协议 | 环境变量 |
| :--- | :--- | :--- | :--- | :--- |
| `deepseek` | DeepSeek | `deepseek-chat` | OpenAI-Compat | `DEEPSEEK_API_KEY` |
| `qwen` | 阿里通义千问 DashScope | `qwen-plus` | OpenAI-Compat | `DASHSCOPE_API_KEY` |
| `glm` | 智谱 GLM | `glm-4-plus` | OpenAI-Compat | `ZHIPUAI_API_KEY` |
| `kimi` | Moonshot Kimi | `moonshot-v1-8k` | OpenAI-Compat | `MOONSHOT_API_KEY` |
| `doubao` | 火山引擎豆包 | `doubao-pro-32k` | OpenAI-Compat | `ARK_API_KEY` |
| `minimax` | MiniMax | `MiniMax-Text-01` | OpenAI-Compat | `MINIMAX_API_KEY` |
| `openai` | OpenAI GPT | `gpt-4o` | OpenAI-Compat | `OPENAI_API_KEY` |
| `claude` | Anthropic Claude | `claude-3-7-sonnet-latest` | Anthropic / OpenAI-Compat | `ANTHROPIC_API_KEY` |
| `gemini` | Google Gemini | `gemini-2.5-flash` | OpenAI-Compat | `GEMINI_API_KEY` |
| `ollama` | 本地 Ollama | `qwen2.5-coder:7b` | OpenAI-Compat | *(无需 Key)* |
| `custom` | 自定义 OpenAI-Compat 网关 | `PINBRIDGE_LLM_MODEL` | OpenAI-Compat | `PINBRIDGE_LLM_API_KEY` |
| `mock` | 离线确定性基线 | `pinbridge-mock-v1` | Mock | *(无需 Key)* |

---

## 2. 一键横评复现命令

```bash
# 1. 自动运行离线基线 + 当前环境已配置 API Key 的全部厂商
python3 scripts/run_benchmarks.py --providers auto --json-out build/benchmarks_latest.json

# 2. 指定多个厂商横向对比（需先导出对应环境变量）
python3 scripts/run_benchmarks.py --providers deepseek,qwen,glm,kimi,openai,claude,gemini --live-cli
```

---

## 3. 实测横评记录

> 说明：由于无外网密钥环境不伪造远端 API 跑分，以下仅记录本机实测跑通的结果；配置任意厂商 API Key 后运行 `scripts/run_benchmarks.py` 即可自动追加实测数据。

| Provider | Model | Case 1 (正常全流程) | Case 2 (异常审查与自愈) | Case 3 (跨平台迁移+编译自愈) | LLM 审查延迟 | Token 消耗 | 总耗时 | 状态 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `mock` | `pinbridge-mock-v1` | PASS (0 SCH / 0 PCB / ELF OK) | PASS (SCH 2→0 / PCB Highlight / ELF OK) | PASS (STM32→GD32 / 5 Pin Diff / 1 Iter Heal) | 0.01 ms | 4,063 | 10.97 s | ✅ PASS |
| `deepseek` | `deepseek-chat` | *(待配置 `DEEPSEEK_API_KEY` 后一键实测)* | - | - | - | - | - | ⏳ READY |
| `qwen` | `qwen-plus` | *(待配置 `DASHSCOPE_API_KEY` 后一键实测)* | - | - | - | - | - | ⏳ READY |
| `glm` | `glm-4-plus` | *(待配置 `ZHIPUAI_API_KEY` 后一键实测)* | - | - | - | - | - | ⏳ READY |
| `kimi` | `moonshot-v1-8k` | *(待配置 `MOONSHOT_API_KEY` 后一键实测)* | - | - | - | - | - | ⏳ READY |
| `doubao` | `doubao-pro-32k` | *(待配置 `ARK_API_KEY` 后一键实测)* | - | - | - | - | - | ⏳ READY |
| `minimax` | `MiniMax-Text-01` | *(待配置 `MINIMAX_API_KEY` 后一键实测)* | - | - | - | - | - | ⏳ READY |
| `openai` | `gpt-4o` | *(待配置 `OPENAI_API_KEY` 后一键实测)* | - | - | - | - | - | ⏳ READY |
| `claude` | `claude-3-7-sonnet-latest` | *(待配置 `ANTHROPIC_API_KEY` 后一键实测)* | - | - | - | - | - | ⏳ READY |
| `gemini` | `gemini-2.5-flash` | *(待配置 `GEMINI_API_KEY` 后一键实测)* | - | - | - | - | - | ⏳ READY |
