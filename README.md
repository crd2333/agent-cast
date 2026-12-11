# agent-cast

面向多模型协作的轻量通用 Skill：把**当前机器实际可达的模型**与**你的个人模型注解**做运行时交集，并结合标准化的多模型协作场景（独立出方案、看方案、派活、审改动、随口问）。

本 Skill 在设计上参考了 [KKKKhazix/khazix-skills (`agent-cast`)](https://github.com/KKKKhazix/khazix-skills/tree/main/agent-cast)（MIT License）的场景契约思想，并针对“宿主已有原生 subagent 体系 + 个人模型注解随 dotfiles 独立维护”的工作流做了精简重构：

- **优先宿主原生委派**：不绑定特定插件；当你的宿主（Pi、Antigravity、Claude Code 等）已有原生 subagent 工具时直接复用原生工具，只在无法原生触达目标模型时回退到内置的精简 CLI/ACP 脚本。
- **事实层与偏好层分离**：
  - **事实层（哪些模型可达）**：自动读取本机 Pi `models.json`、`agy models`（带本地缓存）或外部 CLI/ACP 成员配置，不重复手抄渠道列表。
  - **偏好层（个人模型注解）**：单独存放在 `~/.config/agent-cast/profiles.json`（可通过 `AGENT_CAST_CONFIG_DIR` 指定目录，方便放进 `~/dotfiles` 软链管理）。
  - **运行时交集**：只展示本机真实可达的模型；可达但未标注的模型仅列 ID 不编评价；已写过注解但当前不可达/已淘汰的模型自动隐藏。

## 快速开始

1. 将 Skill 目录软链到你的 Agent 技能目录（例如 `~/.gemini/config/skills/agent-cast` 或 `~/.pi/agent/skills/agent-cast`）。
2. 复制示例注解文件到配置目录（或软链自你的 `~/dotfiles`）：

```bash
mkdir -p ~/.config/agent-cast
cp profiles.example.json ~/.config/agent-cast/profiles.json
```

3. 运行查看当前生效的模型名录与场景：

```bash
python3 cast.py show
```

## 常用命令

```bash
# 查看本机可达模型（含个人注解交集）与所有协作场景
python3 cast.py show
python3 cast.py show --refresh   # 强制刷新 agy models 缓存
python3 cast.py show --json      # JSON 输出

# 查看某个场景的派发要素、子模型契约与回收要点（配合宿主原生 subagent 使用）
python3 cast.py scene review
python3 cast.py scene review --round 2

# （可选）配置外部 CLI/ACP 回退成员，仅在宿主没有原生委派渠道时需要
python3 cast.py member agy agy agy
python3 cast.py member kimi acp kimi acp
python3 cast.py member --remove kimi

# （可选）用内置回退脚本直接跑一次外部成员
python3 cast.py run review --to agy --cwd /path/to/repo --task "审查当前未提交改动"
```

## 自定义配置（`~/.config/agent-cast/`）

目录可通过 `AGENT_CAST_CONFIG_DIR` 覆盖，适合整体纳入 dotfiles：

- `profiles.json`：按模型正则记录 `strengths`（擅长方向）与可选的 `caution`（明确的高频短板与回收筛选要求）。
- `config.json`：可选，配置外部回退 `members`、额外的 `extraModels` 或 `sources` 开关。
- `scenes/<name>.md`：可选，覆盖内置场景或新增你自己的场景，升级 Skill 不会被覆盖。

## 协议

MIT License。场景契约与多模型复核纪律受 `KKKKhazix/khazix-skills/agent-cast` 启发。
