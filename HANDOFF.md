# TapeData 跨设备续接交接文档（Handoff）

> 供更换电脑或切换新 AI Agent 继续开发本项目时快速对齐上下文。

---

## 1. 项目定位与当前已完成能力

**TapeData** 是基于纯文本 Markdown 的个人跨 AI 工具记忆、规则、技能与脱敏 MCP 模板管理框架，配套一个零外部依赖的本地可视化工作台与静态产品官网。

核心设计：
1. **程序与个人库分离**：个人内容在 `library/`（可用环境变量 `TAPEDATA_LIBRARY` 改位置），是独立仓库，被本仓库忽略。`starter/` 是空白模板。
2. **分发**（`workbench/library_engine.py`）：
   - 记忆：每个工具一段标记内容，由 `render_block` 整体生成，包含每次都带的全文、按需目录和投稿方式。这段内容本身就是接入状态，不另记账。
   - 读取方式写在文件开头的 `load: always`，`rules/` 里的文件默认每次都带。
   - 项目：`projects/<文件夹>/说明.md` 代表整个文件夹，只有它能接入，其余记忆和 `skills/<名称>/SKILL.md` 跟随（`project_doc`）。项目技能不建软链，由 AI 按需读取，`collect_personal_files` 把它们放在 docs 里，不进入技能分发。改名和移动走 `move_assets`，会用 `relink` 修正引用。
   - 技能用软链，MCP 按各工具原生格式写入，归属记在 `applied_entries`，写入前备份到 `config_backups`。
   - 从网址收技能在 `repo_skills.py`：先只取目录，再批量取技能文件夹，放在临时目录等用户挑选，绝不运行仓库内容。
   - **收件箱**：AI 只写 `library/inbox/`，收下时才变更正式内容。编辑和新建页共用 `app.js` 里的 `companion` 对话栏，AI 只改表单里的草稿，保存仍走原来的接口。MCP 服务形式的搜索和读取暂不做，等内容多到目录不够用再考虑。
3. **产品介绍官网**（`docs/index.html`）：
   - 单文件离线可用，全部采用虚构示例数据，通过 GitHub Pages（`main` 分支 `/docs` 目录）自动部署。

---

## 2. 新电脑拉取后如何启动与继续推进

### 快速启动
在新电脑克隆或拉取本仓库后，无需安装任何第三方依赖（仅需系统自带 Python 3），在仓库根目录运行：

```bash
python3 workbench/server.py
```

默认监听 `http://127.0.0.1:8787`（端口占用会自动顺延）。

### 工作台界面

`workbench/index.html`、`app.js`、`app.css` 是全部界面代码，导入弹窗在 `intake.html`。左侧列表始终在，由 `renderRack` 绘制；右边按地址栏切换：`#/`（宽屏打开上次看的内容，手机显示列表）、`#/graph`、`#/f/<路径>`、`#/new`、`#/settings`。

设计取舍：列表只做三件事，即管理内容、给工具用、看关联，用户只需要理解记忆和技能两种内容，两者都可以按项目文件夹管理。低频功能和 MCP 放进设置，不要加回列表。接入直接生效并提供撤销，不弹确认框。

测试：`cd workbench && python3 -m unittest test_intake`。涉及接入的手动测试请把 `HOME` 指向临时目录并使用仓库副本，避免改动本机工具配置。

## 3. 核心工程与隐私红线（务必遵守）

1. **保持极简与零外部依赖**：后端仅使用 Python 3 标准库 + 内置 `sqlite3`；前端保持无构建步骤、离线可运行的单文件结构；**关掉工作台后不能影响任何 AI 工具的正常独立运行**。
2. **严禁上传个人内容与密钥**：任何 API Key、Token、`.env`、本地 SQLite 日志（`workbench/logs.db`）、本地生成的路由目录（`workbench/.router/`）以及个人私有的业务记忆/专属课程或项目技能，严禁提交到本仓库。个人内容只进 `library/` 自己的私有仓库。
