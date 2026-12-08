# oh-my-skills

个人 Claude / Agent Skills 集合。每个 skill 是一个独立目录，遵循 `SKILL.md + references/ + scripts/` 结构。

## Skills

| Skill | 说明 |
| - | - |
| [`mianjing-hunter`](skills/mianjing-hunter/) | 面经猎手：按岗位关键词搜集全网（牛客网、小红书、脉脉、微信公众号、技术社区）近两年面经，自动剔除营销引流贴与题库稿，输出按公司分组的要点、高频考点排行、手撕代码题清单与可信度分级报告 |

## 安装

```bash
git clone git@github.com:Hankerlove/oh-my-skills.git /tmp/oh-my-skills

# 安装单个 skill
cp -R /tmp/oh-my-skills/skills/mianjing-hunter ~/.agents/skills/

# 或安装全部
cp -R /tmp/oh-my-skills/skills/* ~/.agents/skills/
```

安装后在会话里应能在可用 skill 列表中看到对应条目。

## License

MIT
