# -*- coding: utf-8 -*-
"""
AI Agent CLI —— 流式对话 + 思维链 + 多工具自主执行

支持工具：search(联网搜索) / read / list / write / edit / bash
所有 bash 与写操作均需用户确认（y/n/allyes）。
"""
import copy
import json
import os
import re
import subprocess
import sys
import time
from configparser import ConfigParser

# ============================================================
# 配置加载（config.ini，与 ai.py 同目录）
# ============================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")

_cfg = ConfigParser()
_cfg.read(CONFIG_PATH, encoding="utf-8")


def _cfg_get(section, key, default=""):
    try:
        return _cfg.get(section, key)
    except Exception:
        return default


def _cfg_int(section, key, default=0):
    try:
        return _cfg.getint(section, key)
    except Exception:
        return default


def _cfg_bool(section, key, default=False):
    try:
        return _cfg.getboolean(section, key)
    except Exception:
        return default


API_KEY = _cfg_get("api", "api_key")
BASE_URL = _cfg_get("api", "base_url")
MODEL = _cfg_get("api", "model")

HISTORY_DIR = _cfg_get("paths", "history_dir")
if not HISTORY_DIR:
    HISTORY_DIR = os.path.join(BASE_DIR, "history")
HISTORY_FILE = os.path.join(HISTORY_DIR, "chat_history.json")

MAX_RETRIES = _cfg_int("runtime", "max_retries", default=5)
RETRY_BASE_DELAY = _cfg_int("runtime", "retry_base_delay", default=2)
MAX_TOOL_ROUNDS = _cfg_int("runtime", "max_tool_rounds", default=15)
CMD_TIMEOUT = _cfg_int("runtime", "cmd_timeout", default=120)
SEARCH_TIMEOUT = _cfg_int("runtime", "search_timeout", default=40)
MAX_READ_BYTES = _cfg_int("files", "max_read_bytes", default=200 * 1024)
MAX_READ_LINES = _cfg_int("files", "max_read_lines", default=1000)

# ---------- 系统提示词（仅请求时拼接，不写入历史） ----------
SYSTEM_PROMPT = """你是一个资深的编程助手，帮助用户进行编程。

如果你需要执行外部操作，请在你回复的最后（可多个），每个工具调用单独占一行输出 JSON 块，格式如下：

{"tool": "工具名", "args": {"参数": "值"}}

多个工具调用依次执行。除此之外不要输出任何额外文字。如果不需要执行工具，就正常作答。

工具的执行结果会在第二轮会话发送给你。

你可以使用的工具列表如下：

工具名    参数                    值      解释
read      path, offset?, limit?  string  读取文件内容，默认读前 1000 行。offset 从第几行开始(0开头)，limit 最大读取行数。能读文件时优先用 read 而非 bash(cat/head/tail)。
                                      文件过大时程序会返回文件大小和总行数，此时你需要用 offset/limit 参数分段继续读取，直至完成当前任务。
search    query, count?          string  用 Bing 搜索互联网，返回前 count 条(默认5)结果的标题/URL/简介。需要外部信息/实时信息时使用。
list      path                   string  列出目录下的条目（文件/子目录）。
write     path, content          string  写入/覆盖文件（需用户确认）。
edit      path, old, new         string  替换文件中指定内容（需用户确认）。old 必须唯一匹配，若重复需提供更长上下文。
bash      bash                   bash    执行bash指令，所需路径请用完整路径而非相对路径。需用户确认后执行。仅当文件工具（read/list/search）无法满足需求时才用 bash。"""

os.makedirs(HISTORY_DIR, exist_ok=True)

from openai import OpenAI  # noqa: E402
client = OpenAI(api_key=API_KEY, base_url=BASE_URL)

# ============================================================
# 历史记录
# ============================================================
def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError):
            print("警告: 历史文件损坏，将创建新文件", file=sys.stderr)
            backup = HISTORY_FILE + ".bak"
            try:
                os.rename(HISTORY_FILE, backup)
                print(f"已将损坏文件备份为 {backup}", file=sys.stderr)
            except Exception:
                pass
    return {"current_session": "", "sessions": {}}


def save_history(data):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def get_current_session(data):
    return data.get("current_session", "")


def set_current_session(data, name):
    data["current_session"] = name


def add_message(data, role, content, reasoning=None, save=True):
    """向当前会话追加消息；reasoning 为 assistant 的思考内容。"""
    name = get_current_session(data) or "default"
    if name not in data["sessions"]:
        data["sessions"][name] = []
        if not get_current_session(data):
            set_current_session(data, name)
    msg = {"role": role, "content": content}
    if reasoning:
        msg["reasoning"] = reasoning
    data["sessions"][name].append(msg)
    if save:
        save_history(data)


def strip_reasoning(messages):
    return [{"role": m["role"], "content": m["content"]} for m in messages]


# ============================================================
# 用户确认
# ============================================================
def confirm(action_desc, auto_allow):
    """y/yes 放行，n/no 拒绝，allyes 放行本次运行剩余所有。非交互默认拒绝。"""
    if auto_allow:
        print(f"[allyes 放行] {action_desc}")
        return True, auto_allow
    while True:
        try:
            ans = input(f"[需要确认] {action_desc}\n执行吗？(y/n/allyes): ").strip().lower()
        except EOFError:
            ans = "n"
        if ans == "allyes":
            auto_allow = True
            print("[已开启 allyes，本次运行内放行全部操作]")
            return True, auto_allow
        if ans in ("y", "yes"):
            return True, auto_allow
        if ans in ("n", "no"):
            print("[已拒绝]")
            return False, auto_allow
        print("请输入 y / n / allyes")


# ============================================================
# 工具执行
# ============================================================
def extract_json_blocks(text):
    """提取文本中所有 JSON 工具调用块（平衡花括号扫描，支持嵌套）。"""
    blocks = []
    i, n = 0, len(text)
    while i < n:
        start = text.find("{", i)
        if start == -1:
            break
        depth, in_str = 0, False
        j = start
        while j < n:
            ch = text[j]
            if in_str:
                if ch == "\\":
                    j += 1
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(text[start:j + 1])
                            if isinstance(obj, dict) and "tool" in obj:
                                blocks.append(obj)
                        except json.JSONDecodeError:
                            pass
                        break
            j += 1
        if j >= n:
            break
        i = j + 1
    return blocks


def run_cmd(cmd, timeout=CMD_TIMEOUT):
    """执行 bash 命令，返回 (退出码, 输出文本)。"""
    try:
        result = subprocess.run(
            ["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout,
        )
        out = result.stdout
        if result.stderr:
            out += result.stderr
        out += f"\n[退出码: {result.returncode}]"
        return result.returncode, out.strip()
    except FileNotFoundError:
        print("[错误] 未找到 bash，请在支持 bash 的环境运行")
        return 1, ""
    except subprocess.TimeoutExpired:
        return 1, "[命令执行超时]"
    except Exception as e:
        return 1, f"[执行失败: {type(e).__name__}: {e}]"


def tool_bash(cmd, auto_allow):
    """bash 工具：需确认后执行。"""
    if not cmd.strip():
        return True, auto_allow, "[参数错误] bash 需要命令"
    ok, auto_allow = confirm(f"执行命令: {cmd}", auto_allow)
    if not ok:
        return False, auto_allow, ""
    code, out = run_cmd(cmd)
    if out:
        print(out)
    return True, auto_allow, out


def tool_read(path, offset=0, limit=MAX_READ_LINES):
    """读取文件；超大文件返回概述提示分段读取。"""
    try:
        has_section = (offset != 0 or limit < MAX_READ_LINES)
        with open(path, "r", encoding="utf-8") as f:
            if not has_section:
                file_size = os.path.getsize(path)
                total_lines = sum(1 for _ in f)
                f.seek(0)
                if file_size > MAX_READ_BYTES or total_lines > MAX_READ_LINES:
                    return (
                        f"[文件过大] {path}（{file_size} 字节 / {total_lines} 行）\n"
                        f"如需继续读取，请用 read 带参数重新调用：\n"
                        f'{{"tool": "read", "args": {{"path": "{path}", "offset": {offset}, "limit": 200}}}}\n'
                        f"offset 从第几行开始读（0 表示开头），limit 为要读取的行数。"
                    )
            lines = []
            for i, line in enumerate(f):
                if i < offset:
                    continue
                if i >= offset + limit:
                    break
                lines.append(line)
            return "".join(lines)
    except UnicodeDecodeError:
        with open(path, "rb") as f:
            data = f.read(512)
        return f"[二进制文件，前 {len(data)} 字节] {data[:256]!r}"
    except FileNotFoundError:
        return f"[文件不存在] {path}"
    except Exception as e:
        return f"[读取失败] {type(e).__name__}: {e}"


def tool_list(path):
    """列出目录内容。"""
    try:
        lines = []
        for name in sorted(os.listdir(path)):
            full = os.path.join(path, name)
            if os.path.isdir(full):
                lines.append(f"[目录] {name}")
            else:
                lines.append(f"[文件] {name} ({os.path.getsize(full)} 字节)")
        return "\n".join(lines) if lines else "(空目录)"
    except FileNotFoundError:
        return f"[目录不存在] {path}"
    except NotADirectoryError:
        return f"[不是目录] {path}"
    except Exception as e:
        return f"[列目录失败] {type(e).__name__}: {e}"


def tool_write(path, content):
    """写入/覆盖文件。"""
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return f"[已写入] {path}（{len(content)} 字符）"
    except Exception as e:
        return f"[写入失败] {type(e).__name__}: {e}"


def tool_edit(path, old, new):
    """替换文件中指定内容；old 必须唯一匹配。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        count = content.count(old)
        if count == 0:
            return f"[编辑失败] 文件中未找到要替换的内容: {old[:60]!r}"
        if count > 1:
            return (
                f"[编辑失败] 要替换的内容在文件中出现 {count} 次，不唯一，拒绝执行。\n"
                f"请提供更长的上下文片段（包含前后相邻行）以确保唯一匹配。"
            )
        with open(path, "w", encoding="utf-8") as f:
            f.write(content.replace(old, new, 1))
        return f"[已替换] {path}"
    except FileNotFoundError:
        return f"[文件不存在] {path}"
    except Exception as e:
        return f"[编辑失败] {type(e).__name__}: {e}"


def tool_search(query, count=5):
    """Bing 搜索（复用同目录 bing.py）。"""
    bing_py = os.path.join(BASE_DIR, "bing.py")
    try:
        result = subprocess.run(
            ["python3", bing_py, query, str(count)],
            capture_output=True, text=True, timeout=SEARCH_TIMEOUT,
        )
        if result.returncode != 0:
            return f"[搜索失败] {result.stderr.strip()[:200]}"
        return result.stdout.strip()
    except FileNotFoundError:
        return "[错误] 未找到 python3"
    except subprocess.TimeoutExpired:
        return "[错误] 搜索超时"
    except Exception as e:
        return f"[搜索异常] {type(e).__name__}: {e}"


AUTO_TOOLS = {"search", "read", "list"}
CONFIRM_TOOLS = {"write", "edit"}


def execute_file_tool(tool, args, auto_allow):
    """执行文件类工具。返回 (继续标志, auto_allow, 结果文本)。"""
    if tool == "search":
        query = args.get("query", "")
        if not query:
            return True, auto_allow, "[参数错误] search 需要 query"
        count = max(1, min(10, int(args.get("count", 0) or 5)))
        print(f"[自动执行] search: {query} (count={count})")
        return True, auto_allow, tool_search(query, count)

    if tool == "read":
        path = args.get("path", "")
        if not path:
            return True, auto_allow, "[参数错误] read 需要 path"
        offset = max(0, int(args.get("offset", 0) or 0))
        limit = max(1, int(args.get("limit", 0) or MAX_READ_LINES))
        print(f"[自动执行] read: {path} (offset={offset}, limit={limit})")
        return True, auto_allow, tool_read(path, offset, limit)

    if tool == "list":
        path = args.get("path", "") or "."
        print(f"[自动执行] list: {path}")
        return True, auto_allow, tool_list(path)

    if tool == "write":
        path, content = args.get("path", ""), args.get("content", "")
        if not path:
            return True, auto_allow, "[参数错误] write 需要 path 和 content"
        ok, auto_allow = confirm(f"写入文件: {path}（{len(content)} 字符）", auto_allow)
        if not ok:
            return False, auto_allow, ""
        return True, auto_allow, tool_write(path, content)

    if tool == "edit":
        path, old, new = args.get("path", ""), args.get("old", ""), args.get("new", "")
        if not path or not old:
            return True, auto_allow, "[参数错误] edit 需要 path 和 old"
        ok, auto_allow = confirm(f"编辑文件: {path}，替换片段 {old[:40]!r}", auto_allow)
        if not ok:
            return False, auto_allow, ""
        return True, auto_allow, tool_edit(path, old, new)

    return True, auto_allow, f"[未知工具] {tool}"


# ============================================================
# Agent 核心
# ============================================================
def call_model_once(messages):
    """一次流式请求。返回 (正文, 思考内容)。

    思考流式不打印，结束时打印摘要；完整思考通过 `-H -a` 查看。
    429/5xx 自动指数退避重试。
    """
    for attempt in range(MAX_RETRIES + 1):
        try:
            print("-----thinking-----")
            stream = client.chat.completions.create(
                model=MODEL, messages=messages, stream=True,
                extra_body={"thinking": {"type": "enabled"}},
            )
            break
        except Exception as e:
            err_str = str(e)
            is_rate = "429" in err_str or "rate_limit" in err_str.lower()
            is_5xx = any(f" {c}" in err_str or f"Error code: {c}" in err_str
                         for c in ["500", "502", "503", "504"])
            if attempt >= MAX_RETRIES or not (is_rate or is_5xx):
                raise
            delay = RETRY_BASE_DELAY * (2 ** attempt)
            print(f"\n[限流/服务错误] 第 {attempt+1}/{MAX_RETRIES} 次重试，等待 {delay:.0f}s... ({err_str[:80]})")
            time.sleep(delay)

    full = ""
    reasoning = ""
    has_reasoning = False
    content_started = False
    reasoning_len = 0

    for chunk in stream:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if getattr(delta, "reasoning_content", None):
            text = delta.reasoning_content
            if text:
                has_reasoning = True
                reasoning += text
                reasoning_len += len(text)
        if delta.content:
            text = delta.content
            if text:
                if not content_started:
                    if has_reasoning:
                        head = reasoning.replace("\n", " ").strip()
                        if len(head) > 80:
                            head = head[:80] + "..."
                        print(f"[思考 {reasoning_len} 字符] {head}")
                    print("-----output-----")
                    content_started = True
                sys.stdout.write(text)
                full += text
                sys.stdout.flush()

    if has_reasoning and not content_started:
        print(f"\n[思考 {reasoning_len} 字符，无正文输出]\n-----output-----")
        print(reasoning.strip())
    else:
        print()
    return full, reasoning


def chat(data, user_input):
    """Agent 循环：AI 输出工具调用 -> 执行 -> 结果回传，直到不再输出工具调用。"""
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + strip_reasoning(
        data["sessions"].get(get_current_session(data), []))
    messages.append({"role": "user", "content": user_input})

    auto_allow = False
    final_answer = None

    try:
        add_message(data, "user", user_input, save=False)

        for _ in range(MAX_TOOL_ROUNDS + 1):
            full_content, reasoning_content = call_model_once(messages)
            if not full_content and not reasoning_content:
                break

            valid_calls = []
            for tc in extract_json_blocks(full_content):
                t = tc.get("tool")
                if t == "bash" and tc.get("args", {}).get("bash"):
                    valid_calls.append((t, tc["args"]["bash"]))
                elif t in (AUTO_TOOLS | CONFIRM_TOOLS) and isinstance(tc.get("args"), dict):
                    valid_calls.append((t, tc["args"]))

            if not valid_calls:
                final_answer = full_content if full_content else f"[思考过程]\n{reasoning_content}"
                add_message(data, "assistant", final_answer,
                            reasoning=reasoning_content, save=False)
                save_history(data)
                break

            add_message(data, "assistant", full_content,
                        reasoning=reasoning_content, save=False)
            messages.append({"role": "assistant", "content": full_content})

            stopped = False
            for tool, args in valid_calls:
                if tool == "bash":
                    print(f"\n[工具调用] bash: {args}")
                    continue_loop, auto_allow, result_text = tool_bash(args, auto_allow)
                    label = f"命令: {args}"
                else:
                    desc = {k: (v[:40] + "..." if isinstance(v, str) and len(v) > 40 else v)
                            for k, v in args.items()}
                    print(f"\n[工具调用] {tool}: {desc}")
                    continue_loop, auto_allow, result_text = execute_file_tool(tool, args, auto_allow)
                    label = f"{tool}: {args.get('path', '')}"
                if not continue_loop:
                    stopped = True
                    break
                result_msg = f"[工具执行结果] {label}\n{result_text}"
                add_message(data, "user", result_msg, save=False)
                messages.append({"role": "user", "content": result_msg})

            save_history(data)
            if stopped:
                break

    except Exception as e:
        print(f"\n错误: {e}")


# ============================================================
# 会话管理
# ============================================================
def list_sessions(data):
    sessions = data["sessions"]
    if not sessions:
        print("No sessions.")
    else:
        for name, msgs in sessions.items():
            print(f"{name} ({len(msgs)} messages)")


def switch_session(data, name):
    if name not in data["sessions"]:
        print(f"Session '{name}' not found.")
    else:
        set_current_session(data, name)
        save_history(data)
        print(f"Switched to session '{name}'.")


def show_current(data):
    print(get_current_session(data) or "No current session.")


def new_session(data, name=None):
    if name is None:
        name = input("请输入新会话名称: ").strip()
        if not name:
            print("名称不能为空.")
            return
    if name in data["sessions"]:
        print(f"Session '{name}' already exists.")
    else:
        data["sessions"][name] = []
        set_current_session(data, name)
        save_history(data)
        print(f"Created and switched to session '{name}'.")


def rename_session(data, old, new):
    if old not in data["sessions"]:
        print(f"Session '{old}' not found.")
        return
    if new in data["sessions"]:
        print(f"Session '{new}' already exists.")
        return
    data["sessions"][new] = data["sessions"].pop(old)
    if data.get("current_session") == old:
        data["current_session"] = new
    save_history(data)
    print(f"Renamed '{old}' to '{new}'.")


def remove_session(data, name):
    if name not in data["sessions"]:
        print(f"Session '{name}' not found.")
        return
    confirm = input(f"确认删除会话 '{name}' 吗？(Y/N): ").strip().upper()
    if confirm == "Y":
        del data["sessions"][name]
        if data.get("current_session") == name:
            data["current_session"] = ""
        save_history(data)
        print(f"Session '{name}' deleted.")
    else:
        print("Deletion cancelled.")


def copy_session(data, old_name, new_name):
    if old_name not in data["sessions"]:
        print(f"Session '{old_name}' not found.")
        return
    if new_name in data["sessions"]:
        print(f"Session '{new_name}' already exists.")
        return
    data["sessions"][new_name] = copy.deepcopy(data["sessions"][old_name])
    save_history(data)
    print(f"Session '{old_name}' copied to '{new_name}'.")


# ============================================================
# 历史查看与删除
# ============================================================
def get_rounds(msgs):
    """将消息列表按轮分组（user+assistant 为一轮）。"""
    rounds, i = [], 0
    while i < len(msgs):
        if msgs[i]["role"] == "user":
            round_msgs = [msgs[i]]
            i += 1
            if i < len(msgs) and msgs[i]["role"] == "assistant":
                round_msgs.append(msgs[i])
                i += 1
            rounds.append(round_msgs)
        else:
            rounds.append([msgs[i]])
            i += 1
    return rounds


def show_history(data, arg=None, show_reasoning=False):
    current = get_current_session(data)
    if not current:
        print("当前没有会话")
        return
    msgs = data["sessions"].get(current, [])
    if not msgs:
        print(f"会话 '{current}' 暂无消息")
        return
    rounds = get_rounds(msgs)
    total = len(rounds)
    if arg is None:
        limit = 10
    elif arg == "all":
        limit = total
    else:
        try:
            limit = int(arg)
            if limit <= 0:
                print("数字必须大于0")
                return
        except ValueError:
            print("无效参数，请输入 'all' 或数字")
            return
    subset = rounds[max(0, total - limit):]
    print(f"总共 {total} 轮")
    print("----------")
    for idx, round_msgs in enumerate(subset, start=total - len(subset) + 1):
        print(f"第{idx}轮")
        for msg in round_msgs:
            if msg["role"] == "user":
                print(f"用户: {msg['content']}")
            else:
                print(f"ai: {msg['content']}")
                if show_reasoning and msg.get("reasoning"):
                    print(f"思考: {msg['reasoning']}")
        print()


def delete_round(data, round_num):
    current = get_current_session(data)
    if not current:
        print("当前没有会话")
        return
    msgs = data["sessions"].get(current, [])
    if not msgs:
        print(f"会话 '{current}' 暂无消息")
        return
    rounds = get_rounds(msgs)
    total = len(rounds)
    if round_num < 1 or round_num > total:
        print(f"无效轮次编号，有效范围 1-{total}")
        return
    start_idx = sum(len(r) for r in rounds[:round_num - 1])
    end_idx = start_idx + len(rounds[round_num - 1])
    del msgs[start_idx:end_idx]
    save_history(data)
    print(f"已删除第{round_num}轮对话，剩余 {len(get_rounds(msgs))} 轮")


# ============================================================
# 命令行入口
# ============================================================
HELP_TEXT = """用法: ai.py [命令] [参数]
命令:
  -l                    列出所有会话
  -r <会话名>           切换到指定会话
  -w                    输出当前会话名
  -new [会话名]         新建会话，若不指定名称则交互输入
  -nm <旧名> <新名>     重命名会话
  -rm <会话名>          删除会话（需确认）
  -copy <旧名> <新名>   复制会话为新名称
  -H [all|数字]         查看当前会话历史（按轮显示），默认最后10轮
                        -H 后加 -a 同时显示思考内容，如: -H all -a
  -D <轮次编号>         删除当前会话中指定轮次的对话
  -help                 显示此帮助
  不带命令直接输入文本   向当前会话发送消息
"""


def main():
    data = load_history()
    args = sys.argv[1:]
    if not args:
        print(HELP_TEXT)
        return
    cmd = args[0]
    if cmd == "-l":
        list_sessions(data)
    elif cmd == "-r":
        if len(args) < 2:
            print("缺少会话名")
        else:
            switch_session(data, args[1])
    elif cmd == "-w":
        show_current(data)
    elif cmd == "-new":
        new_session(data, args[1] if len(args) > 1 else None)
    elif cmd == "-nm":
        if len(args) < 3:
            print("需要旧名和新名")
        else:
            rename_session(data, args[1], args[2])
    elif cmd == "-rm":
        if len(args) < 2:
            print("缺少会话名")
        else:
            remove_session(data, args[1])
    elif cmd == "-copy":
        if len(args) < 3:
            print("需要旧名和新名")
        else:
            copy_session(data, args[1], args[2])
    elif cmd == "-H":
        rest = [a for a in args[1:] if a != "-a"]
        show_history(data, rest[0] if rest else None, "-a" in args[1:])
    elif cmd == "-D":
        if len(args) < 2:
            print("需要指定轮次编号")
        else:
            try:
                delete_round(data, int(args[1]))
            except ValueError:
                print("轮次编号必须是数字")
    elif cmd == "-help":
        print(HELP_TEXT)
    else:
        chat(data, " ".join(args))


if __name__ == "__main__":
    main()
