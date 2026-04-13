# Cyber Interviewer

[![Skill](https://img.shields.io/badge/OpenClaw-Skill-0ea5e9)](./SKILL.md)
[![Version](https://img.shields.io/badge/version-0.2.0-22c55e)](./manifest.yaml)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB)](./requirements.txt)
[![License](https://img.shields.io/badge/license-MIT-f59e0b)](./LICENSE)
[![Min OpenClaw](https://img.shields.io/badge/min%20OpenClaw-0.1.0-8b5cf6)](./manifest.yaml)

Cyber Interviewer 是一个面向 OpenClaw / ClawHub 的实战型技能包。它会读取你的本地简历 PDF、分析一个或多个 GitHub 仓库，结合最新的面试经验信号，为你生成一套更接近真实技术面试的高压模拟流程，而不是泛泛而谈的八股问答。

## 它能做什么

- 读取本地 PDF 简历，提取岗位方向、项目经历和可验证证据点。
- 仅提供 GitHub 用户名时，自动发现近期公开仓库；也支持手动传入仓库 URL。
- 克隆或复用本地仓库，对 Python / C++ 代码路径进行分析。
- 输出项目亮点、薄弱点以及面试官最可能追问的位置。
- 按目标岗位或公司搜索最新面经信号，优先使用牛客等面试讨论密集站点，而不是泛泛的搜索结果。
- 生成个性化避坑指南、递进式问题链，以及完整的面后总结报告。
- 面试时会优先顺着具体代码文件、函数、类和薄弱点继续追问，而不是停留在项目概述层。
- 对需要算法轮的岗位，自动追加更贴近岗位场景的算法题压测，而不是随机刷题式发问。

## 为什么它有用

很多“面试助手”只能围绕通用题库给建议，但真正的技术面通常会围绕你的简历和项目深挖。这个技能的重点正是把问题建立在真实材料上：

- 简历来自本地文件，不需要把隐私内容整段贴进网页聊天框。
- 项目分析基于仓库与代码路径，而不只是 README 的表面描述。
- 模拟提问更接近真实面试流程，而不是答一题点评一题的教学模式。

默认风格更偏“真实面试官”而不是“陪练教练”：

- 先问真实问题，再逐步加压
- 不会在每轮回答后立刻打断式点评，除非你明确要求
- 覆盖足够深度后自然收束
- 在面试阶段结束后再给出集中分析与建议

## 建议输入参数

- `resume_path`：本地 PDF 简历路径
- `github_username`：GitHub 用户名，用于自动发现公开仓库
- `repo_limit`：最多发现多少个仓库，可选，默认 `5`
- `repo_name`：结合 GitHub 用户名时可指定仓库名过滤，可重复传入
- `repo_url`：单个 GitHub 仓库 URL
- `repo_urls`：多个 GitHub 仓库 URL
- `local_repo_path`：单个本地仓库路径
- `local_repo_paths`：多个本地仓库路径
- `target_role`：目标岗位，例如 `backend engineer`、`ML engineer`、`quant developer`
- `target_company`：目标公司，可选
- `mode`：`report`、`interactive` 或 `both`
- `language`：输出语言，可选
- `output_format`：`json` 或 `markdown`
- `dry_run`：仅做输入归一化，不执行完整分析

## 使用示例

### 仅给 GitHub 用户名

只提供 GitHub 用户名，让技能自动发现近期公开仓库：

```powershell
python src/index.py `
  --resume-path "F:/resume/resume.pdf" `
  --github-username "llljjjwww333" `
  --target-role "backend engineer" `
  --language "zh-CN" `
  --output-format "markdown" `
  --mode "both"
```

如果你只想限制分析某几个仓库，可以重复传入 `--repo-name`：

```powershell
python src/index.py `
  --resume-path "F:/resume/resume.pdf" `
  --github-username "llljjjwww333" `
  --repo-name "ZPblog" `
  --repo-name "StockDashboard" `
  --target-role "backend engineer" `
  --language "zh-CN" `
  --output-format "markdown" `
  --mode "both"
```

### 多仓库分析

通过重复 CLI 参数传入多个 GitHub 仓库：

```powershell
python src/index.py `
  --resume-path "F:/resume/resume.pdf" `
  --repo-url "https://github.com/llljjjwww333/ZPblog" `
  --repo-url "https://github.com/llljjjwww333/StockDashboard" `
  --target-role "backend engineer" `
  --language "zh-CN" `
  --output-format "markdown" `
  --mode "both"
```

也可以通过标准输入传入 JSON 数组：

```powershell
@'
{"resume_path":"F:/resume/resume.pdf","repo_urls":["https://github.com/llljjjwww333/ZPblog","https://github.com/llljjjwww333/StockDashboard"],"target_role":"backend engineer","mode":"both","language":"zh-CN"}
'@ | python src/index.py
```

## 交互式启动

如果你不想手写 CLI 参数，可以直接使用 PowerShell 包装脚本：

```powershell
.\run.ps1
```

## 项目结构

- [SKILL.md](./SKILL.md)：技能主说明与触发描述
- [manifest.yaml](./manifest.yaml)：技能元信息与运行配置
- [agents/openai.yaml](./agents/openai.yaml)：支持相关环境的 UI 元数据
- [references/workflow.md](./references/workflow.md)：完整工作流与降级策略
- [references/rubric.md](./references/rubric.md)：简历、项目、面试表现评分标准
- [references/output-templates.md](./references/output-templates.md)：输出模板与报告结构
- [src/index.py](./src/index.py)：主执行入口，负责发现输入、分析仓库并生成结果
- [run.ps1](./run.ps1)：Windows PowerShell 交互式启动脚本
- [requirements.txt](./requirements.txt)：Python 依赖列表
- [tests/test_bundle.py](./tests/test_bundle.py)：技能包结构与运行时冒烟测试

## 本地校验

运行内置 skill 校验器：

```powershell
python C:\Users\junwe\.codex\skills\.system\skill-creator\scripts\quick_validate.py E:\research\cyber-interviewer
```

运行冒烟测试：

```powershell
python -m unittest discover -s tests -p "test_*.py"
```

运行示例输入：

```powershell
python src/index.py --example
```

## 发布前检查清单

- 如果你的 ClawHub 用户名与当前配置不同，请更新 [manifest.yaml](./manifest.yaml) 中的 `author` 字段。
- 如果后续要上架展示，可以再补充品牌图标与封面素材。
- 正式发布前，建议至少用一份真实简历 PDF 和 2 到 3 个仓库做完整前测。
- 如果部署环境需要联网，请确认其允许执行网页搜索逻辑。

## 支持这个项目

如果这个项目对你有帮助，或者它帮你更高效地准备了一次技术面试，欢迎给仓库点一个 Star。这会让我更有动力继续完善面试分析链路、输出模板和整体使用体验。
