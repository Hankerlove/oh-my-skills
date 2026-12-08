# oh-my-skills

个人 Claude / Agent Skills 集合。每个 skill 是一个独立目录，遵循 `SKILL.md + references/ + scripts/` 结构。

## Skills

| Skill | 说明 |
| - | - |
| [`mianjing-hunter`](skills/mianjing-hunter/) | 面经猎手：按岗位关键词搜集全网（牛客网、小红书、脉脉、微信公众号、技术社区）近两年面经，自动剔除营销引流贴与题库稿，输出按公司分组的要点、高频考点排行、手撕代码题清单与可信度分级报告 |

## 安装

Skill 的存放位置取决于所使用的 agent 运行时。以 DSH / Claude 系 agent 为例，把 skill 目录放到用户级 skills 目录下即可被自动发现：

```bash
git clone git@github.com:Hankerlove/oh-my-skills.git /tmp/oh-my-skills

# 安装单个 skill
cp -R /tmp/oh-my-skills/skills/mianjing-hunter ~/.agents/skills/

# 或安装全部
cp -R /tmp/oh-my-skills/skills/* ~/.agents/skills/
```

安装后在会话里应能在可用 skill 列表中看到对应条目。

## 各 skill 的前置依赖

各 skill 的 `SKILL.md` 开头都有「前置依赖」章节，安装后先按其说明准备环境。例如 `mianjing-hunter` 需要：

```bash
npm install -g agent-browser   # 唯一抓取后端
agent-browser install          # 下载浏览器二进制
agent-browser --version        # 校验
```

并建议运行自检：

```bash
python3 ~/.agents/skills/mianjing-hunter/scripts/mianjing.py selfcheck
```

## 约定

- 所有 skill 自包含，不依赖本仓库外的相对路径
- 脚本优先使用标准库；需要额外依赖时在 SKILL.md 中显式声明
- 不在仓库中存放任何账号、Cookie 值、Token 等凭据

## License

MIT
