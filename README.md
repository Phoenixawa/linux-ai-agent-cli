# AI Agent CLI

一个基于 OpenAI 兼容 API 的终端 AI Agent。支持流式对话、思维链（thinking）、多轮工具自主执行，可读取/编辑文件、执行 bash 命令、联网搜索。

## 特性

- **思维链（Reasoning）**：流式输出思考过程摘要，完整思考可存档查看
- **多工具 Agent 循环**：AI 自主调用工具 -> 执行 -> 结果回传 -> 继续，直到任务完成
- **文件操作**：读取 / 列出 / 写入 / 编辑文件
- **联网搜索**：Bing 搜索互联网（`bing.py`）
- **bash 执行**：执行任意 shell 命令
- **安全确认**：所有 bash 命令与写操作均需用户确认（y/n/allyes），非交互环境默认拒绝
- **多会话 + 历史**：会话管理、历史记录（含思考内容）持久化存储
- **限流重试**：429/5xx 自动指数退避重试

## 依赖

- Python 3.10+
- `openai` Python 库
- `curl`（用于 Bing 搜索）

```bash
pip install openai
```

## 快速开始

1. 复制配置并填写你的 API 信息：

```bash
cp config.ini.example config.ini
# 编辑 config.ini，填入 api_key / base_url / model
```

2. 运行：

```bash
python3 ai.py "你好，介绍一下你自己"
```

## 用法

```bash
python3 ai.py <对话内容>        # 与 AI 对话（自动触发工具调用）
python3 ai.py -help             # 查看全部命令
```

### 命令一览

| 命令 | 说明 |
|------|------|
| `-l` | 列出所有会话 |
| `-r <会话名>` | 切换到指定会话 |
| `-w` | 输出当前会话名 |
| `-new [会话名]` | 新建会话 |
| `-nm <旧名> <新名>` | 重命名会话 |
| `-rm <会话名>` | 删除会话 |
| `-copy <旧名> <新名>` | 复制会话 |
| `-H [all\|数字] [-a]` | 查看历史（`-a` 显示思考内容） |
| `-D <轮次编号>` | 删除指定轮次对话 |
| `-help` | 显示帮助 |

## 可用工具

AI 会在需要时自动调用以下工具（在回复末尾输出 JSON 块）：

```json
{"tool": "read", "args": {"path": "file.py"}}
{"tool": "bash", "args": {"bash": "ls -la"}}
```

| 工具 | 参数 | 确认 | 说明 |
|------|------|:----:|------|
| `read` | path, offset?, limit? | 否 | 读取文件（支持分段） |
| `list` | path | 否 | 列出目录 |
| `search` | query, count? | 否 | Bing 联网搜索 |
| `write` | path, content | **是** | 写入文件 |
| `edit` | path, old, new | **是** | 编辑文件（old 必须唯一匹配） |
| `bash` | bash | **是** | 执行命令 |

## 安全模型

- **只读工具**（read/list/search）自动执行
- **写操作与 bash** 每次需用户确认：`y` 执行 / `n` 拒绝 / `allyes` 本次运行内全部放行
- **非交互环境**（重定向、管道）默认拒绝，防止误执行
- `edit` 要求 `old` 片段在文件中唯一匹配，避免误改

## 会话历史

历史记录保存在 `history/chat_history.json`（可通过 `config.ini` 修改路径）。每条 assistant 消息可附带 `reasoning` 字段（思考内容），查看历史时用 `-H all -a` 显示。

## 项目结构

```
ai.py              主程序
bing.py            Bing 搜索抓取器（被 search 工具调用）
config.ini         配置文件（需自行创建）
config.ini.example 配置示例
```

## License

MIT
