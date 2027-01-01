# 接入指南

> 换电脑，或给新的 AI 工具接入个人库时看这里。平时不需要读，也不用发给 AI。

## 有工作台

1. 把程序克隆到 `~/TapeData`。
2. 把你的个人库克隆到 `~/TapeData/library`。没有个人库可以跳过，首次启动会用空白模板建立。
3. 运行 `python3 ~/TapeData/workbench/server.py`，在左侧列表里点亮要用的工具。
4. 在那个工具里开一个新对话，问它「我的个人画像里写了什么」，能答出来就接好了。

也可以把这段话交给 AI 代劳：

```text
请把 https://github.com/CrazyGoudanli/TapeData.git 克隆到 ~/TapeData，再把我的个人库（我会给你地址）克隆到 ~/TapeData/library，然后在后台启动 python3 ~/TapeData/workbench/server.py，并告诉我网址。已有的目录不要覆盖，先告诉我。
```

## 没有工作台

工作台不支持的工具，把这段话加进它的全局说明里：

```text
我的个人资料在 ~/TapeData/library/memory/，任务涉及我的偏好或项目时先读相关文件，不要猜。
可用的技能在 ~/TapeData/library/skills/。未经我同意，不要修改这些文件。
```
