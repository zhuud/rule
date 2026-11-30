# 委托与验收表

**给 Agent 的一句话**：按【参考链接或原图】还原【页面/区域】。重点是【可省略】，保留【不可改变的部分，可省略】。请自行截图、回归并给出结论。

## 可复制的记录

场景：页面 / 参考版本与状态 / 实现版本 / 浏览器、视口和 DPR / 主题与固定数据。多端或多状态分别记，图和操作结果标到对应行。

| ID | 场景和范围 | 依据 → 判据 | 最终证据路径 | 状态 |
|---|---|---|---|---|
| T1 目标 | … | 指定参考 → 应变为什么 | 目标图、实拍、差异或尺寸 | 待验 |
| G1 保护 | … | 改前图或批准基线 → 应保持什么 | 基线、实拍、差异或交互记录 | 待验 |

“待验”只用于执行中。交付时按实际证据改为通过、未通过或未验证。

## 推演：列表要变，弹窗不能跟着变

已知桌面列表稿标注搜索框 32 CSS px；改前，同款输入框在弹窗里为 36 CSS px。数字仅用于本例，非通用阈值。

| ID | 必验项 | 第一版：改公共高度 | 第二版：只改列表变体，最终重测 |
|---|---|---|---|
| T1 目标 | 列表搜索框高 32，与按钮上沿齐平 | 32、齐平：通过 | 32、齐平：通过 |
| G1 保护 | 弹窗输入框仍高 36 | **32：未通过** | 36：通过 |
| G2 保护 | Tab 后弹窗输入框焦点可见 | 未操作：未验证 | 实际 Tab，焦点可见：通过 |

第一版不能交付：T1 对了不能抵消 G1 回退。用户若再调列表间距，只更新 T1 的要求；G1、G2 仍留在表内。第二版只有附上该版本的截图和操作记录，才可照右列判为通过。

**回执格式**：结论｜目标 T…、保护 G…｜关键对照图 / 测试记录｜剩余项、影响和解阻条件（如有）。

## 做法来源（选读，不是运行依赖）

[Figma：从设计到实现](https://github.com/figma/mcp-server-guide/blob/297819440ae7363d2c9c0d533d3222c460cabe3e/skills/figma-design-to-code/SKILL.md) · [Playwright：同环境快照](https://playwright.dev/docs/test-snapshots) · [Storybook：固定组件状态](https://storybook.js.org/docs/writing-stories) · [Vercel：界面审查](https://github.com/vercel-labs/agent-skills/blob/53b6e3ddf96b3fa83af97b1783ed805b582ad3a7/skills/web-design-guidelines/SKILL.md) · [Agent Skills 格式](https://agentskills.io/specification)。
