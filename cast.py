#!/usr/bin/env python3
"""Local model roster, collaboration scenes, and fallback runner."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
from shlex import join as shlex_join
import shutil
import subprocess
import sys
import threading
import time


SCRIPT_DIR = Path(__file__).resolve().parent
SCENES_DIR = SCRIPT_DIR / "scenes"
RUNNERS = ("acp", "codex", "claude", "agy")
CACHE_TTL = 24 * 60 * 60
DIFF_LIMIT = 60 * 1024
ROUND_SEPARATOR = "\n=== 再来一轮 ===\n"
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
JSON_STRING = r'"(?:[^"\\]|\\.)*"'
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
EFFORT_SUFFIX = re.compile(r"^(.*)-(low|medium|high|xhigh|max)$", re.IGNORECASE)


def config_dir():
    if os.environ.get("AGENT_CAST_CONFIG_DIR"):
        return Path(os.environ["AGENT_CAST_CONFIG_DIR"]).expanduser()
    if (SCRIPT_DIR / "profiles.json").exists() or (SCRIPT_DIR / "config.json").exists():
        return SCRIPT_DIR
    return Path("~/.config/agent-cast").expanduser()


def cache_dir():
    default = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache") / "agent-cast"
    return Path(os.environ.get("AGENT_CAST_CACHE_DIR") or default).expanduser()


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def string_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def load_config(path):
    config = read_json(path, {})
    if not isinstance(config, dict):
        raise ValueError(f"配置必须是 JSON 对象：{path}")
    sources = config.get("sources", {})
    if not isinstance(sources, dict) or not string_list(sources.get("piModelsFiles", [])):
        raise ValueError("sources.piModelsFiles 必须是路径列表")
    if not string_list(config.get("extraModels", [])):
        raise ValueError("extraModels 必须是模型 ID 列表")
    members = config.get("members", {})
    if not isinstance(members, dict):
        raise ValueError("members 必须是 JSON 对象")
    for name, member in members.items():
        if (not isinstance(member, dict) or member.get("type") not in RUNNERS
                or not string_list(member.get("cmd")) or not member["cmd"] or not member["cmd"][0]
                or any(k in member and not isinstance(member[k], str) for k in ("model", "effort"))):
            raise ValueError(f"成员 {name} 配置无效；请核对 type、cmd、model 和 effort")
    return config


def parse_jsonc(text):
    # Match strings before looking for comments or commas, so their contents survive.
    text = re.sub(JSON_STRING + r"|//[^\r\n]*|/\*[\s\S]*?\*/",
                  lambda m: m[0] if m[0].startswith('"') else " ", text)
    return json.loads(re.sub(JSON_STRING + r"|,(?=\s*[}\]])",
                             lambda m: "" if m[0] == "," else m[0], text))


def pi_models(sources):
    paths = sources.get("piModelsFiles")
    if paths is None:
        paths = ["~/.pi/agent/models.json", "~/.pi/agent-headless/models.json"]
        if os.environ.get("PI_CODING_AGENT_DIR"):
            paths.insert(0, Path(os.environ["PI_CODING_AGENT_DIR"]) / "models.json")
    for path in dict.fromkeys(Path(p).expanduser().resolve() for p in paths):
        try:
            data = parse_jsonc(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        providers = data.get("providers") if isinstance(data, dict) else None
        if not isinstance(providers, dict):
            continue
        for provider, details in providers.items():
            models = details.get("models") if isinstance(details, dict) else None
            if not isinstance(models, list):
                continue
            for model in models:
                if isinstance(model, dict) and isinstance(model.get("id"), str) and model["id"]:
                    yield f"{provider}/{model['id']}"


def parse_agy_models(output):
    models = []
    for line in ANSI.sub("", output).split("\n"):
        # A carriage return replaces the spinner frame on the current line.
        fields = line.rstrip("\r").rsplit("\r", 1)[-1].split()
        if fields and "-" in fields[0] and re.fullmatch(r"[a-z0-9]+(?:[-._][a-z0-9]+)+", fields[0]):
            models.append(fields[0])
    return list(dict.fromkeys(models))


def agy_models(cache, refresh):
    if not refresh:
        try:
            if time.time() - cache.stat().st_mtime < CACHE_TTL:
                data = read_json(cache, None)
                if string_list(data):
                    return data
        except (OSError, ValueError):
            pass
    try:
        exe = shutil.which("agy") or str(Path("~/.local/bin/agy").expanduser())
        result = subprocess.run([exe, "models"], capture_output=True, check=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    models = parse_agy_models(result.stdout.decode("utf-8", errors="replace"))
    try:
        write_json(cache, models)
    except OSError:
        pass
    return models


def reachable_models(config, refresh):
    sources = config.get("sources", {})
    by_source = {}
    seen = set()

    def add(source, items):
        unique = sorted(set(items))
        if source in ("extra", "member"):
            unique = [model for model in unique if model not in seen]
        if unique:
            by_source[source] = unique
            seen.update(unique)

    add("pi", pi_models(sources))
    if sources.get("agy") is not False:
        add("agy", agy_models(cache_dir() / "agy-models.json", refresh))
    add("extra", config.get("extraModels", []))
    add("member", (m["model"] for m in config.get("members", {}).values() if m.get("model")))
    return by_source


def load_profiles(path):
    data = read_json(path, {})
    if not isinstance(data, dict) or not isinstance(data.get("models", []), list):
        raise ValueError(f"模型注解必须包含 models 列表：{path}")
    profiles = []
    for profile in data.get("models", []):
        if not isinstance(profile, dict) or not isinstance(profile.get("label"), str):
            raise ValueError(f"模型注解缺少 label：{path}")
        patterns = profile.get("match")
        if isinstance(patterns, str):
            patterns = [patterns]
        if not string_list(patterns):
            raise ValueError(f"模型注解 {profile['label']} 的 match 必须是正则表达式或列表")
        profiles.append((profile, [re.compile(pattern, re.IGNORECASE) for pattern in patterns]))
    return profiles


def matching_profile(model, profiles):
    return next((i for i, (_, patterns) in enumerate(profiles)
                 if any(pattern.search(model) for pattern in patterns)), None)


def join_profiles(models_by_source, profiles):
    groups = [{k: profile[k] for k in ("label", "strengths", "caution") if k in profile}
              for profile, _ in profiles]
    for group in groups:
        group["bySource"] = {}
    unprofiled_by_source = {}
    for source, models in models_by_source.items():
        for model in models:
            i = matching_profile(model, profiles)
            target = unprofiled_by_source if i is None else groups[i]["bySource"]
            target.setdefault(source, []).append(model)
    result_groups = []
    for group in groups:
        if not group["bySource"]:
            continue
        group["ids"] = sorted({m for ids in group["bySource"].values() for m in ids})
        result_groups.append(group)
    unprofiled = sorted({m for ids in unprofiled_by_source.values() for m in ids})
    return result_groups, unprofiled, unprofiled_by_source


def parse_scene(path):
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise ValueError(f"场景缺少 frontmatter：{path}")
    header, end, body = text[4:].partition("\n---\n")
    if not end:
        raise ValueError(f"场景缺少 frontmatter 结束行：{path}")
    scene = {key.strip(): value.strip() for key, value in
             (line.split(":", 1) for line in header.splitlines() if line.strip())}
    scene.setdefault("access", "read")
    if scene["access"] not in ("read", "write"):
        raise ValueError(f"场景 access 必须是 read 或 write：{path}")
    first, _, again = body.partition(ROUND_SEPARATOR)
    return {**scene, "id": path.stem, "no": int(scene.get("no", 999)),
            "first": first.strip(), "again": again.strip()}


def load_scenes(directory):
    files = {p.stem: p for folder in (SCENES_DIR, directory / "scenes") for p in folder.glob("*.md")}
    return sorted(map(parse_scene, files.values()), key=lambda s: (s["no"], s["id"]))


def get_scene(scenes, name, round_number):
    scene = next((s for s in scenes if s["id"] == name), None)
    if scene is None:
        scene = next((s for s in scenes if s.get("name") == name), None)
    if scene is None:
        raise ValueError(f"未知场景：{name}")
    prompt = scene["first" if round_number == 1 else "again"]
    if round_number == 2 and not prompt:
        raise ValueError(f"场景 {name} 没有第二轮提示词")
    return scene, prompt


def print_members(members):
    for name, member in sorted(members.items()):
        settings = "".join(f"  {k}={member[k]}" for k in ("model", "effort") if k in member)
        print(f"  {name} ({member['type']}): {shlex_join(member['cmd'])}{settings}")


def collapse_effort_variants(ids):
    buckets = {}
    order = []
    for model_id in ids:
        match = EFFORT_SUFFIX.match(model_id)
        if match:
            base, level = match.group(1), match.group(2).lower()
            if base not in buckets:
                buckets[base] = []
                order.append((True, base))
            buckets[base].append((level, model_id))
        else:
            order.append((False, model_id))
    collapsed = []
    for is_effort, value in order:
        if not is_effort:
            collapsed.append(value)
            continue
        entries = buckets[value]
        levels = sorted({lvl for lvl, _ in entries}, key=EFFORT_LEVELS.index)
        if len(levels) == 1:
            collapsed.append(entries[0][1])
        else:
            collapsed.append(f"{value}-{{{','.join(levels)}}}")
    return collapsed


def format_sourced_ids(by_source):
    return " | ".join(
        f"[{source}] {', '.join(collapse_effort_variants(ids))}"
        for source, ids in by_source.items() if ids
    )


def show(args, config, directory):
    path = directory / "profiles.json"
    groups, unprofiled, unprofiled_by_source = join_profiles(reachable_models(config, args.refresh), load_profiles(path))
    scenes = [{k: scene.get(k, "") for k in ("id", "name", "access", "gist")}
              for scene in load_scenes(directory)]
    members = config.get("members", {})
    hint = f"可将 profiles.example.json 复制或软链到 {SCRIPT_DIR / 'profiles.json'}（或 {path}），再填写个人模型注解。" if not path.exists() else ""
    if args.json:
        data = {"models": groups, "unprofiled": unprofiled, "unprofiledBySource": unprofiled_by_source, "scenes": scenes}
        if members:
            data["members"] = members
        if hint:
            data["hint"] = hint
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print("可用模型")
    for group in groups:
        listing = format_sourced_ids(group["bySource"])
        print(f"  {group['label']}：{listing}")
        if group.get("strengths"):
            print(f"    特长：{group['strengths']}")
        if group.get("caution"):
            print(f"    ⚠️ 注意：{group['caution']}")
    if unprofiled_by_source:
        print("  其他可用（未标注）：" + format_sourced_ids(unprofiled_by_source))
    if hint:
        print(hint)
    print("\n场景")
    for scene in scenes:
        print(f"  {scene['id']} · {scene['name']} [{scene['access']}]：{scene['gist']}")
    if members:
        print("\n回退成员")
        print_members(members)


def update_member(args, config, path):
    members = config.setdefault("members", {})
    if args.list or args.remove is not None:
        if args.name is not None:
            raise ValueError("--list 和 --remove 不接受成员命令")
        if args.list:
            print_members(members)
            return
        if args.remove not in members:
            raise ValueError(f"未知成员：{args.remove}")
        del members[args.remove]
    else:
        if not args.name or args.type is None:
            raise ValueError("用法：member <name> <acp|codex|claude|agy> [--] <cmd...>")
        cmd = args.cmd[:]
        if cmd[:1] == ["--"]:
            cmd.pop(0)
        member = {"type": args.type, "cmd": cmd}
        # Only trailing pairs are cast options; the rest belongs to the member command.
        while len(cmd) >= 2 and cmd[-2] in ("--model", "--effort"):
            member.setdefault(cmd[-2][2:], cmd[-1])
            del cmd[-2:]
        if not cmd or not cmd[0] or cmd[-1] in ("--model", "--effort"):
            raise ValueError("请提供成员命令及完整的 --model / --effort 参数")
        members[args.name] = member
    write_json(path, config)


def git_output(cwd, *args, limit=None):
    cmd = ["git", "--no-optional-locks", *args]
    try:
        if limit is None:
            result = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            return result.stdout if result.returncode == 0 else None
        with subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            output = proc.stdout.read(limit + 1)
            proc.stdout.close()
            return output if proc.wait() == 0 or len(output) > limit else None
    except FileNotFoundError:
        return None


def git_attachment(root):
    sections = ((b"git status --short", ("status", "--short")),
                (b"git diff", ("diff", "--no-ext-diff", "--no-textconv", "--no-color")),
                (b"git diff --cached", ("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--cached")))
    data = b""
    for title, cmd in sections:
        data += b"\n\n" + title + b":\n"
        if len(data) < DIFF_LIMIT:
            data += git_output(root, *cmd, limit=DIFF_LIMIT - len(data)) or b""
        if len(data) > DIFF_LIMIT:
            marker = b"\n[git output truncated]"
            return data[:DIFF_LIMIT - len(marker)].decode("utf-8", "ignore") + marker.decode()
    return data.decode("utf-8", "ignore")


def git_snapshot(root):
    status = git_output(root, "status", "--porcelain=v1", "-z", "--no-renames", "-uall")
    if status is None:
        return None
    # Status alone cannot detect another edit to a file that was already dirty.
    files = {}
    for entry in status.split(b"\0")[:-1]:
        relative = os.fsdecode(entry[3:])
        path = root / relative
        try:
            if path.is_symlink():
                files[relative] = os.readlink(path)
            elif path.is_file():
                digest = hashlib.sha256()
                with path.open("rb") as f:
                    for chunk in iter(lambda: f.read(65536), b""):
                        digest.update(chunk)
                files[relative] = digest.digest()
        except OSError:
            pass
    return status, files


class RpcError(ValueError):
    def __init__(self, method, error):
        super().__init__(f"ACP {method}: {error['message']}")
        self.code = error.get("code")


def permission(params, readonly, no_exec):
    kind = (params.get("toolCall") or {}).get("kind")
    denied = ((readonly and kind in {"write", "edit", "delete", "create", "move"})
              or (no_exec and kind in {"execute", "exec"}))
    prefix = "reject" if denied else "allow"
    options = {option["kind"]: option["optionId"] for option in params["options"]}
    option_id = options.get(prefix + "_once", options.get(prefix + "_always"))
    outcome = {"outcome": "selected", "optionId": option_id} if option_id is not None else {"outcome": "cancelled"}
    return {"outcome": outcome}


def acp_exchange(proc, cwd, prompt, resume, model, effort, scene_effort, readonly, no_exec):
    request_id = 0
    chunks = []

    def send(message):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        proc.stdin.flush()

    def request(method, params):
        nonlocal request_id
        request_id += 1
        send({"id": request_id, "method": method, "params": params})
        for line in proc.stdout:
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("method") == "session/request_permission" and "id" in msg:
                send({"id": msg["id"], "result": permission(msg["params"], readonly, no_exec)})
            elif msg.get("method") == "session/update":
                if method == "session/prompt" and msg["params"]["sessionId"] == params["sessionId"]:
                    update = msg["params"]["update"]
                    if update["sessionUpdate"] == "agent_message_chunk" and update["content"]["type"] == "text":
                        chunks.append(update["content"]["text"])
            elif "method" in msg and "id" in msg:
                send({"id": msg["id"], "error": {"code": -32601, "message": "Method not supported"}})
            elif "method" not in msg and msg.get("id") == request_id:
                if "error" in msg:
                    raise RpcError(method, msg["error"])
                return msg.get("result") or {}
        raise ValueError(f"ACP 进程在 {method} 完成前关闭了输出")

    init = request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
    params = {"cwd": str(cwd), "mcpServers": []}
    if resume:
        params["sessionId"] = resume
        caps = init.get("agentCapabilities", {})
        methods = caps.get("sessionCapabilities", {})
        method = "session/load" if caps.get("loadSession") and "resume" not in methods else "session/resume"
        try:
            session = request(method, params)
        except RpcError as e:
            if method != "session/resume" or e.code != -32601:
                raise
            session = request("session/load", params)
        session_id = resume
    else:
        session = request("session/new", params)
        session_id = session["sessionId"]

    options = session.get("configOptions") or []

    def option(*names):
        return next((o for o in options if o["id"] in names or o.get("category") in names), {})

    for key, value, aliases in (("model", model, ("model",)), ("effort", effort, ("effort", "thought_level"))):
        current = option(*aliases)
        if key == "effort" and not value and current:
            value = scene_effort
        if value and value != current.get("currentValue"):
            result = request("session/set_config_option", {"sessionId": session_id,
                             "configId": current.get("id", key), "value": value})
            options = result.get("configOptions", options)
    request("session/prompt", {"sessionId": session_id, "prompt": [{"type": "text", "text": prompt}]})
    return "".join(chunks), session_id, model or option("model").get("currentValue")


def run_acp(cmd, cwd, prompt, resume, model, effort, scene_effort, readonly, no_exec, timeout):
    with subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as proc:
        expired = threading.Event()

        def terminate_on_timeout():
            expired.set()
            proc.kill()

        timer = threading.Timer(timeout, terminate_on_timeout)
        timer.start()
        try:
            result = acp_exchange(proc, cwd, prompt, resume, model, effort, scene_effort, readonly, no_exec)
        except (ValueError, OSError):
            if expired.is_set():
                raise subprocess.TimeoutExpired(cmd, timeout) from None
            raise
        else:
            # Give the agent a chance to finish writing session state on stdin EOF.
            proc.stdin.close()
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
            return result
        finally:
            timer.cancel()
            proc.kill()


def run_cli(kind, cmd, cwd, prompt, resume, model, effort, timeout):
    cmd = cmd[:]
    if kind == "codex":
        cmd += ["exec", "--json", "--cd", str(cwd)]
        if model:
            cmd += ["-m", model]
        if resume:
            cmd += ["resume", resume]
        cmd += [prompt]
    else:
        cmd += ["-p", prompt, "--output-format", "json"]
        if model:
            cmd += ["--model", model]
        if kind == "agy" and effort and not re.search(r"-(low|medium|high|xhigh|max)$", model or ""):
            cmd += ["--effort", effort]
        if resume:
            cmd += ["--conversation" if kind == "agy" else "--resume", resume]
    result = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if result.returncode:
        detail = (result.stderr.strip() or result.stdout.strip())[-2000:]
        raise ValueError(f"{kind} 退出（{result.returncode}）: {detail}")
    if kind == "codex":
        response, session_id = None, resume
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if event["type"] == "thread.started":
                session_id = event["thread_id"]
            elif event["type"] == "item.completed" and event["item"]["type"] == "agent_message":
                response = event["item"]["text"]
        if response is None:
            raise ValueError("Codex 没有返回最终回复")
        return response, session_id, model
    data = json.loads(result.stdout)
    if not isinstance(data, dict):
        raise ValueError(f"{kind} 的输出必须是 JSON 对象")
    if data.get("is_error") or data.get("error"):
        raise ValueError(f"{kind}: {data.get('error') or data.get('result', result.stdout)}")
    response_key, id_key = ("response", "conversation_id") if kind == "agy" else ("result", "session_id")
    return data[response_key], data.get(id_key) or resume, model or data.get("model")


def run(args, config, directory):
    scene, body = get_scene(load_scenes(directory), args.scene, args.round)
    member = config.get("members", {}).get(args.to)
    if not member:
        raise ValueError(f"未知成员：{args.to}；请先用 member 配置")
    cwd = Path(args.cwd).expanduser().resolve()
    if not cwd.is_dir():
        raise ValueError(f"工作目录不存在：{cwd}")
    model = args.model or member.get("model")
    effort = args.effort or member.get("effort")
    readonly = scene["access"] == "read"
    no_exec = scene.get("exec", "").lower() == "false"
    include_diff = scene.get("diff", "").lower() == "true"
    root = None
    if readonly or include_diff:
        git_root = git_output(cwd, "rev-parse", "--show-toplevel")
        if git_root:
            root = Path(os.fsdecode(git_root.rstrip(b"\r\n")))
    policy = "只读：不要写入、编辑、移动或删除工作区文件。" if readonly else "可写：仅修改任务范围内的文件。"
    if no_exec:
        policy += " 不得执行 shell 命令或脚本。"
    task = sys.stdin.read() if args.task == "-" else args.task
    prompt = f"访问约束：{policy}\n\n{body}\n\n任务：\n{task}"
    if include_diff and root is not None:
        prompt += git_attachment(root)

    profiles = load_profiles(directory / "profiles.json")
    before = git_snapshot(root) if readonly and root is not None else None
    try:
        kind = member["type"]
        if kind == "acp":
            response, session_id, model = run_acp(member["cmd"], cwd, prompt, args.resume, model, effort,
                                                  scene.get("effort"), readonly, no_exec, args.timeout)
        else:
            response, session_id, model = run_cli(kind, member["cmd"], cwd, prompt, args.resume,
                                                  model, effort or scene.get("effort"), args.timeout)
        print(f"成员：{args.to}  模型：{model or '默认'}  会话 ID：{session_id or '—'}\n")
        print(response)
        if scene.get("after"):
            print(f"\n回收要点：{scene['after']}")
        i = matching_profile(model, profiles) if model else None
        if i is not None and profiles[i][0].get("caution"):
            print(f"\n⚠️ 注意：{profiles[i][0]['caution']}")
    finally:
        if before is not None and git_snapshot(root) != before:
            print("⚠️ 只读警告：工作区文件发生了变化，请检查 git status。", file=sys.stderr)


def positive_seconds(value):
    seconds = float(value)
    if not 0 < seconds < float("inf"):
        raise argparse.ArgumentTypeError("超时必须是正数（秒）")
    return seconds


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    roster = sub.add_parser("show", aliases=["roster"])
    roster.add_argument("--refresh", action="store_true")
    roster.add_argument("--json", action="store_true")
    scene = sub.add_parser("scene")
    scene.add_argument("scene")
    scene.add_argument("--round", type=int, choices=(1, 2), default=1)
    member = sub.add_parser("member", epilog="Trailing --model M and --effort E set member defaults.")
    mode = member.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--remove", metavar="NAME")
    member.add_argument("name", nargs="?")
    member.add_argument("type", nargs="?", choices=RUNNERS)
    member.add_argument("cmd", nargs=argparse.REMAINDER)
    runner = sub.add_parser("run")
    runner.add_argument("scene")
    runner.add_argument("--to", required=True)
    runner.add_argument("--task", required=True)
    runner.add_argument("--cwd", default=".")
    runner.add_argument("--model")
    runner.add_argument("--effort")
    runner.add_argument("--resume")
    runner.add_argument("--round", type=int, choices=(1, 2), default=1)
    runner.add_argument("--timeout", type=positive_seconds, default=600)
    args = parser.parse_args(argv)
    directory = config_dir()
    path = directory / "config.json"
    try:
        if args.action == "scene":
            data, prompt = get_scene(load_scenes(directory), args.scene, args.round)
            for key, label in (("name", "场景"), ("access", "访问"), ("task", "任务要素"), ("after", "回收要点")):
                print(f"{label}：{data.get(key, '')}")
            print(f"\n{prompt}")
        else:
            config = load_config(path)
            if args.action in ("show", "roster"):
                show(args, config, directory)
            elif args.action == "member":
                update_member(args, config, path)
            else:
                run(args, config, directory)
    except subprocess.TimeoutExpired as e:
        print(f"agent-cast: 执行超时（{e.timeout} 秒）", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, re.error) as e:
        print(f"agent-cast: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
