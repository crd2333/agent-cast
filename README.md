# agent-cast

面向多模型协作的轻量通用 Skill：把**当前机器实际可达的模型**与**模型注解**做运行时交集，并结合标准化的多模型协作场景（独立出方案、看方案、派活、审改动、随口问），让 agent 调用 subagents 时**更好地选择和使用不同模型以及处理不同模型的不同任务结果**。

本 Skill 在设计上参考了 [KKKKhazix/khazix-skills (`agent-cast`)](https://github.com/KKKKhazix/khazix-skills/tree/main/agent-cast) 的场景契约思想，并针对“宿主已有原生 subagent 体系”的工作流做了精简重构，增加了对模型能力偏好的注解。

- **优先宿主原生委派**：不绑定特定插件；当你的宿主（Pi、Antigravity、Claude Code 等）已有原生 subagent 工具时直接复用原生工具，只在无法原生触达目标模型时回退到内置的精简 CLI/ACP 脚本。
- **事实层与偏好层分离**：
  - **事实层（哪些模型可达）**：自动读取本机 Pi `models.json`、`agy models`（带本地缓存）或外部 CLI/ACP 成员配置，不重复手抄渠道列表。
  - **偏好层（个人模型注解）**：对不同模型做出评价，使得 agent 在调用时能根据这些注解做出更合理的决策和处理，放在 Skill 目录内 `profiles.json`（已列入 `.gitignore`），或放在 `~/.config/agent-cast/profiles.json`）。
  - **运行时交集**：只展示本机真实可达的模型；可达但未标注的模型仅列 ID 不编评价；已写过注解但当前不可达/已淘汰的模型自动隐藏。

## 快速开始

将 skill 安装至宿主的 Skill 目录，复制示例配置文件。

```bash
cp -r agent-cast /path/to/host/skills/
cp profiles.json.example /path/to/host/skills/agent-cast/profiles.json
```

随后在 `profiles.json` 中填写自己对不同模型画像的描述。例如，对于 gpt-6.2 这种不说人话、审美差、防御性思维的模型，可以写：

```json
{
  "label": "GPT-6.2",
  "match": ["(^|/)gpt-6\\.2(?:-|$)"],
  "strengths": "后端复杂工程、状态机推演与边界严谨度非常突出。",
  "caution": "防御性堆砌严重、审美偏弱、表达生硬。不要把文案、文档润色或面向用户的说明交给它；回收它的代码改动或审查意见时，要从严筛选，果断砍掉内部可信链路的冗余防御、无意义兜底和过度边界假设，对外文字由主控自己重写。"
},
```

其中 strengths 简单描述模型本身的特点，caution (optional) 则是更强烈地提醒 main agent 在调用该模型时要注意的事项。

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

## 协议

MIT License。场景契约与多模型复核纪律受 `KKKKhazix/khazix-skills/agent-cast` 启发。
