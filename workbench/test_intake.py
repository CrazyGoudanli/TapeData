import base64
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import intake
import library_engine
import repo_skills
import server


def batch(text):
    return {"agent": "codex", "files": [
        {"name": "notes.md", "data": base64.b64encode(text.encode()).decode()}
    ]}


class IntakeTests(unittest.TestCase):
    @patch("intake.shutil.which", return_value="/bin/pi")
    @patch("intake.run")
    def test_chat(self, run, which):
        draft = dict(kind="rule", name="example", description="简述", content="正文")
        run.return_value = 0, json.dumps(dict(reply="ok", draft=draft)).encode()
        body = dict(agent="pi", messages=[dict(role="user", content="帮我写一份规则")])
        self.assertEqual(intake.analyze(body, server.check_secrets)["draft"], draft)
        self.assertIn("--no-tools", run.call_args.args[0])
        body["messages"][0]["content"] = "sk-" + "x"*24
        with self.assertRaises(ValueError):
            intake.analyze(body, server.check_secrets)
        run.assert_called_once()

    @patch("intake.shutil.which", return_value="/bin/claude")
    @patch("intake.run")
    def test_edit_document(self, run, which):
        doc = "---\nname: demo\ndescription: 旧\n---\n\n# 演示\n\n- 一\n"
        body = dict(agent="claude", kind="skill", document=doc, messages=[dict(role="user", content="改一下")])
        def ask(content, **extra):
            run.return_value = 0, ("好的：\n" + json.dumps(dict(reply="改了", content=content))).encode()
            return intake.analyze({**body, **extra}, server.check_secrets)["content"]
        self.assertIsNone(ask(None))
        self.assertIsNone(ask(doc.strip()))
        self.assertEqual(ask("# 演示\n\n- 二"), "---\nname: demo\ndescription: 旧\n---\n\n# 演示\n\n- 二\n")
        self.assertEqual(ask(doc.replace("demo", "renamed").replace("旧", "新")), doc.replace("旧", "新"))
        self.assertIn("name: demo", ask("---\ndescription: 新\n---\n\n正文"))
        self.assertIn("旧", run.call_args.args[2])
        with self.assertRaises(ValueError):
            ask("   ")
        calls = run.call_count
        with self.assertRaises(ValueError):
            ask("x", document="sk-" + "x" * 24)
        self.assertEqual(run.call_count, calls)

    def test_stop_kills_agent(self):
        with tempfile.TemporaryDirectory() as folder:
            pid = Path(folder) / "pid"
            with self.assertRaisesRegex(ValueError, "已停止"):
                intake.run(["sh", "-c", "sleep 60 & echo $! > pid; wait"], folder, "x", 30, lambda: pid.exists())
            time.sleep(0.2)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid.read_text()), 0)

    def test_options(self):
        params = dict(model="sample-1", effort="high", timeout=300, limit=3, detail="detailed")
        for agent in intake.AGENTS:
            command, timeout, limit, detail = intake.options(agent, params)
            self.assertEqual(command[command.index("--model")+1], "sample-1")
            flag = {"pi":"--thinking","grok":"--reasoning-effort"}.get(agent,"--effort")
            self.assertEqual(command[command.index(flag)+1], "high")
            self.assertEqual((timeout, limit), (300, 3))
            self.assertIn("分点", detail)
            self.assertEqual(intake.options(agent, {})[0], intake.AGENTS[agent])

    @patch("intake.catalog", return_value={"models": {"test": ["low", "xhigh"]}})
    def test_model_levels(self, catalog):
        params = dict(model="test", effort="xhigh")
        self.assertIn("xhigh", intake.options("codex", params)[0])
        for change in (dict(model="--help"), dict(effort="high"), dict(timeout=0),
                       dict(limit=11), dict(limit=True), dict(detail="invalid")):
            with self.assertRaises(ValueError):
                intake.options("codex", {**params, **change})

    def archive(self, entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, text in entries:
                archive.writestr(name, text)
        return [{"name": "资料.zip", "data": base64.b64encode(buf.getvalue()).decode()}]

    def test_zip_paths(self):
        files = self.archive([("甲/记录.md", "一"), ("乙/记录.md", "二"),
                              ("../outside.txt", "skip"), ("/root.txt", "skip"),
                              ("__MACOSX/x.md", "skip"), ("secrets/x.txt", "skip"),
                              (".hidden.md", "skip"), ("nested.zip", "skip")])
        docs, skipped = intake.documents(files, server.check_secrets)
        self.assertEqual(skipped, 6)
        self.assertEqual([d["name"] for d in docs], ["资料.zip/甲/记录.md", "资料.zip/乙/记录.md"])

    def test_zip_limits(self):
        with patch.object(intake, "MAX_BYTES", 1024):
            with self.assertRaisesRegex(ValueError, "解压后"):
                intake.documents(self.archive([("a.txt", "a"*600), ("b.txt", "b"*600)]),
                                 server.check_secrets)
        with self.assertRaisesRegex(ValueError, "Token"):
            intake.documents(self.archive([("a.md", "sk-"+"x"*24)]), server.check_secrets)
        with self.assertRaisesRegex(ValueError, "无法读取 ZIP"):
            intake.documents([{"name": "bad.zip", "data": "AAAA"}], server.check_secrets)

    def test_docx(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("word/document.xml",
                             '<doc xmlns="word"><p><t>一</t><t>二</t></p><p><t>三</t></p></doc>')
        self.assertEqual(intake.extract("note.docx", buf.getvalue()), "一二\n三")

    @patch("intake.shutil.which", return_value="/bin/codex")
    @patch("intake.run")
    def test_reject_before_agent(self, run, which):
        for text in ("", "sk-" + "x"*20, "x"*60001, "a\0b"):
            with self.assertRaises(ValueError):
                intake.analyze(batch(text), server.check_secrets)
        with self.assertRaises(ValueError):
            intake.analyze(dict(batch("abc"), agent="bash"), server.check_secrets)
        run.assert_not_called()

    @patch("intake.shutil.which", return_value="/bin/codex")
    @patch("intake.run")
    def test_agent_response(self, run, which):
        draft = dict(name="习惯", description="协作偏好", content="先总结")
        output = json.dumps({"items": [draft]})
        run.return_value = 0, output.encode()
        self.assertEqual(intake.analyze(batch("正文"), server.check_secrets)["items"], [draft])
        self.assertIn("正文", run.call_args.args[2])
        run.return_value = 0, b'{"items":[{}]}'
        with self.assertRaises(ValueError):
            intake.analyze(batch("正文"), server.check_secrets)


class LibraryTests(unittest.TestCase):
    """在临时目录里真实写入，不接触本机工具配置。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name).resolve()
        self.lib = home / "library"
        for name in ("memory", "rules", "skills/demo", "inbox"):
            (self.lib / name).mkdir(parents=True)
        self.config = home / ".codex" / "AGENTS.md"
        self.write(self.config, "原有配置\n")
        self.write("memory/写作.md", "# 写作\n\n> 写文章时\n\n- 私密正文\n")
        self.write("memory/代码.md", "# 代码\n\n> 写代码时\n\n- 正文\n")
        self.write("rules/core.md", "# 核心\n\n> 要求\n\n- 全文要带上 [写作](../memory/写作.md)\n")
        self.write("skills/demo/SKILL.md", "---\nname: demo\ndescription: 示例\n---\n\n# demo\n")
        self.write("skills/demo/extra.txt", "附件")
        agents = [a for a in library_engine.agent_definitions(home) if a["id"] in ("codex", "cursor")]
        for a in agents:
            a["detect"] = True
        self.cursor = home / ".cursor" / "rules" / "tapedata.mdc"
        for target, value in (
            ("server.LIBRARY", self.lib), ("server.DB_PATH", home / "logs.db"), ("server.TRASH_DIR", home / "trash"),
            ("library_engine.LIBRARY", self.lib), ("library_engine.agent_definitions", lambda home=None: agents),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        server.init_db()

    def write(self, path, text):
        path = self.lib / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def read(self, path):
        return (self.lib / path).read_text(encoding="utf-8")

    def test_memories_share_one_block(self):
        rels = ("memory/写作.md", "memory/代码.md", "rules/core.md")
        for rel in rels:
            server.set_mounts(rel, ["codex", "cursor"], True)
            self.assertEqual(server.mounted_agents(rel), ["codex", "cursor"])
        text = self.read(self.config)
        self.assertEqual(text.count("TAPEDATA:START"), 1)
        self.assertTrue(text.startswith("原有配置"))
        self.assertIn("写文章时", text)
        self.assertNotIn("私密正文", text)
        self.assertIn("全文要带上", text)
        self.assertIn(f"]({self.lib}/memory/写作.md)", text)
        for rel in rels:
            server.set_mounts(rel, ["codex", "cursor"], False)
        self.assertEqual(self.read(self.config), "原有配置\n")
        self.assertFalse(self.cursor.exists())

    def test_refresh_follows_library(self):
        server.set_mounts("memory/写作.md", ["codex"], True)
        self.write("memory/写作.md", library_engine.with_front_matter(self.read("memory/写作.md"), "load", "always"))
        server.resync_mounted_asset("memory/写作.md")
        self.assertIn("私密正文", self.read(self.config))
        self.assertEqual(server.mounted_agents("memory/写作.md"), ["codex"])

    def test_front_matter(self):
        text = "# 标题\n\n正文\n"
        always = library_engine.with_front_matter(text, "load", "always")
        self.assertTrue(library_engine.is_always("memory/a.md", always))
        self.assertEqual(library_engine.with_front_matter(always, "load", None), text)
        self.assertFalse(library_engine.is_always("rules/a.md", library_engine.with_front_matter(text, "load", "on-demand")))

    def test_delete_and_restore(self):
        link = self.config.parent / "skills" / "demo"
        for rel, source in (("memory/写作.md", self.lib / "memory/写作.md"), ("skills/demo/SKILL.md", self.lib / "skills/demo")):
            server.set_mounts(rel, ["codex"], True)
            item = server.trash_asset(rel)
            self.assertFalse(source.exists())
            self.assertEqual(server.mounted_agents(rel), [])
            self.assertEqual(self.read(self.config), "原有配置\n")
            self.assertFalse(link.is_symlink())
            server.restore_trash(item)
            self.assertEqual(server.mounted_agents(rel), ["codex"])
            server.set_mounts(rel, ["codex"], False)
        self.assertEqual(self.read("skills/demo/extra.txt"), "附件")

    def test_inbox(self):
        head = "---\ntitle: 新主题\nnote: 某种情况\nfrom: Codex\n"
        self.write("inbox/a.md", head + "---\n内容")
        self.write("inbox/b.md", head + "update: memory/代码.md\n---\n- 新增")
        self.write("inbox/c.md", head + "replace: memory/../../x.md\n---\n越界")
        self.write("inbox/d.md", head + "update: memory/代码.md\n---\nsk-" + "x" * 24)
        new, update, outside, secret = server.list_inbox()
        rel, before, after, _ = server.draft_changes(new, {})[0]
        self.assertEqual((rel, before), ("memory/新主题.md", None))
        self.assertIn("> 某种情况", after.decode())
        rel, before, after, _ = server.draft_changes(update, {})[0]
        self.assertTrue(after.startswith(before.rstrip()) and after.endswith("- 新增\n".encode()))
        for item in (outside, secret):
            with self.assertRaises(ValueError):
                server.draft_changes(item, {})
        with self.assertRaises(ValueError):
            server.take_draft("a.md", "过期的校验值")

    def project(self):
        for body in ({"kind": "project", "name": "课程", "description": "做课程时"},
                     {"kind": "memory", "folder": "课程", "name": "规范", "description": "做课件时", "content": "- 细则\n- 见 [@写作](../../memory/写作.md)"}):
            server.apply_batch(server.creation_plan(body)[1])
        self.write("memory/代码.md", "# 代码\n\n> 写代码时\n\n[@规范](../projects/课程/规范.md)，另见 `projects/课程/规范.md`\n")

    def test_project_folder(self):
        self.project()
        head, child = "projects/课程/说明.md", "projects/课程/规范.md"
        server.set_mounts(head, ["codex"], True)
        text = self.read(self.config)
        self.assertIn(f"- 课程：做课程时 `{self.lib}/{head}`", text)
        self.assertNotIn("规范", text)
        self.assertIn("project: 文件夹名", text)
        self.assertEqual(server.mounted_agents(head), ["codex"])
        with self.assertRaises(ValueError):
            server.set_mounts(child, ["codex"], True)
        for folder in ("不存在", "../memory"):
            with self.assertRaises(ValueError):
                server.creation_plan({"kind": "memory", "folder": folder, "name": "a", "description": "b", "content": "c"})
        self.write(child, library_engine.with_front_matter(self.read(child), "load", "always"))
        self.assertFalse(library_engine.is_always(child, self.read(child)))
        item = server.trash_asset(head)
        self.assertFalse((self.lib / "projects/课程").exists())
        self.assertEqual(self.read(self.config), "原有配置\n")
        server.restore_trash(item)
        self.assertTrue((self.lib / child).is_file())
        self.assertEqual(server.mounted_agents(head), ["codex"])

    def test_project_rename(self):
        self.project()
        server.set_mounts("projects/课程/说明.md", ["codex"], True)
        before, config = {p: self.read(p) for p in ("memory/代码.md", "projects/课程/说明.md", "projects/课程/规范.md")}, self.read(self.config)
        moves = {f"projects/课程/{n}.md": f"projects/课 件/{n}.md" for n in ("说明", "规范")}
        change = server.move_assets(moves, self.lib / "projects/课程", self.lib / "projects/课 件", "改名")
        self.assertIn("(<../projects/课 件/规范.md>)，另见 `projects/课 件/规范.md`", self.read("memory/代码.md"))
        self.assertIn("# 课 件\n", self.read("projects/课 件/说明.md"))
        self.assertIn("projects/课 件/说明.md`", self.read(self.config))
        self.assertNotIn("课程/", self.read(self.config))
        docs, skills = server.collect_personal_files()
        self.assertEqual(server.reference_index(docs + skills)[1], [])
        server.undo_move(change)
        self.assertEqual({p: self.read(p) for p in before}, before)
        self.assertEqual(self.read(self.config), config)
        self.assertFalse((self.lib / "projects/课 件").exists())

    def test_move_memory(self):
        self.project()
        server.set_mounts("memory/写作.md", ["codex"], True)
        config, rule = self.read(self.config), self.read("rules/core.md")
        change = server.move_assets({"memory/写作.md": "projects/课程/写作.md"}, self.lib / "memory/写作.md", self.lib / "projects/课程/写作.md", "移动")
        self.assertEqual(self.read(self.config), "原有配置\n")
        self.assertIn("(../projects/课程/写作.md)", self.read("rules/core.md"))
        self.assertIn("[@写作](写作.md)", self.read("projects/课程/规范.md"))
        server.undo_move(change)
        self.assertEqual((self.read(self.config), self.read("rules/core.md")), (config, rule))
        server.set_mounts("projects/课程/说明.md", ["cursor"], True)
        server.move_assets({"projects/课程/规范.md": "memory/规范.md"}, self.lib / "projects/课程/规范.md", self.lib / "memory/规范.md", "移动")
        self.assertEqual(server.mounted_agents("memory/规范.md"), ["cursor"])
        self.assertIn("[@写作](写作.md)", self.read("memory/规范.md"))
        self.write("projects/课程/代码.md", "x")
        with self.assertRaises(ValueError):
            server.move_assets({"memory/代码.md": "projects/课程/代码.md"}, self.lib / "memory/代码.md", self.lib / "projects/课程/代码.md", "移动")

    def test_project_skill(self):
        self.project()
        head, child, skill = "projects/课程/说明.md", "projects/课程/规范.md", "projects/课程/skills/make-slides/SKILL.md"
        server.set_mounts(head, ["codex"], True)
        config, link = self.read(self.config), Path(server.library_engine.agent_map()["cursor"]["skill_dir"]) / "make-slides"
        before = {p: self.read(p) for p in ("memory/代码.md", child)}
        # 记忆改成技能：正文保留，引用跟着改，不进工具的技能目录
        change = server.move_assets({child: skill}, self.lib / child, self.lib / skill, "改", lambda t: server.as_skill(t, "make-slides"))
        text = self.read(skill)
        self.assertEqual(server.parse_skill_frontmatter(text, ""), ("make-slides", "做课件时"))
        self.assertIn("# 规范\n\n> 做课件时", text)
        self.assertIn("(../../../../memory/写作.md)", text)
        self.assertIn(f"`{skill}`", self.read("memory/代码.md"))
        docs, skills = server.collect_personal_files()
        self.assertEqual(server.reference_index(docs + skills)[1], [])
        self.assertEqual([d["category"] for d in docs if d["rel_path"] == skill], ["skill"])
        self.assertNotIn(skill, [s["rel_path"] for s in skills])
        self.assertEqual(self.read(self.config), config)
        with self.assertRaises(ValueError):
            server.set_mounts(skill, ["codex"], True)
        server.undo_move(change)
        self.assertEqual({p: self.read(p) for p in before}, before)
        self.assertFalse((self.lib / "projects/课程/skills").exists())
        # 通用技能移进项目会断开，移出来由用着这个项目的工具接手，都能撤销
        server.apply_batch(server.creation_plan({"kind": "skill", "name": "make-slides", "description": "d", "content": "c"})[1])
        plain = "skills/make-slides/SKILL.md"
        server.set_mounts(plain, ["cursor"], True)
        self.assertTrue(link.is_symlink())
        change = server.move_assets({plain: skill}, self.lib / "skills/make-slides", self.lib / "projects/课程/skills/make-slides", "移动")
        self.assertFalse(link.is_symlink())
        server.undo_move(change)
        self.assertEqual(server.mounted_agents(plain), ["cursor"])
        server.set_mounts(plain, ["cursor"], False)
        server.move_assets({plain: skill}, self.lib / "skills/make-slides", self.lib / "projects/课程/skills/make-slides", "移动")
        # 改名和删除带上技能
        moves = {p: p.replace("/课程/", "/课件/") for p in server.folder_files(self.lib / "projects/课程")}
        self.assertIn(skill, moves)
        server.undo_move(server.move_assets(moves, self.lib / "projects/课程", self.lib / "projects/课件", "改名"))
        item = server.trash_asset(head)
        self.assertIn(skill, item["rels"])
        server.restore_trash(item)
        change = server.move_assets({skill: plain}, self.lib / "projects/课程/skills/make-slides", self.lib / "skills/make-slides", "移动")
        self.assertEqual(server.mounted_agents(plain), ["codex"])
        server.undo_move(change)
        self.assertEqual(server.mounted_agents(plain), [])
        self.assertEqual(server.mounted_agents(head), ["codex"])

    def test_repo_skills(self):
        repo = Path(self.tmp.name).resolve() / "repo"
        git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)
        skill = "---\nname: %s\ndescription: 说明\n---\n\n%s\n"
        for path, text in {"skills/One Skill/SKILL.md": skill % ("one", "Bearer YOUR_TOKEN"), "skills/One Skill/scripts/a.sh": "echo",
                           ".claude/skills/one/SKILL.md": skill % ("one", "Bearer YOUR_TOKEN"), "skills/demo/SKILL.md": skill % ("demo", "x"),
                           "bad/SKILL.md": skill % ("bad", "ghp_" + "a" * 30), "other/big.txt": "无关"}.items():
            self.write(repo / path, text)
        (repo / "skills/One Skill/link").symlink_to("/etc/passwd")
        git("init", "-q", "-b", "main"); git("add", "-A"); git("commit", "-qm", "x"); git("branch", "feat/x")
        check = lambda t: server.check_secrets(t.replace("Bearer YOUR_TOKEN", "")) and "密钥"
        pull = lambda tail: repo_skills.fetch("x", {"demo"}, server.parse_skill_frontmatter, check)
        with patch.dict(repo_skills.ENV, {"GIT_ALLOW_PROTOCOL": "file"}):
            with patch("repo_skills.parse_url", return_value=("file://" + str(repo), [])):
                temp, url, found = pull([])
            with patch("repo_skills.parse_url", return_value=("file://" + str(repo), ["feat", "x", "skills", "demo"])):
                self.assertEqual([s["id"] for s in pull([])[2]], ["demo"])
            with patch("repo_skills.parse_url", return_value=("file://" + str(repo), ["main", "other"])), self.assertRaises(ValueError):
                pull([])
        by = {s["id"]: s for s in found}
        self.assertEqual(sorted(by), ["bad", "demo", "one"])
        self.assertTrue(by["bad"]["problem"] and by["demo"]["problem"] and not by["one"]["problem"])
        self.assertEqual((by["one"]["files"], by["one"]["scripts"]), (["SKILL.md", "scripts/a.sh"], ["scripts/a.sh"]))
        history = []
        fetched = {"temp": temp, "url": url, "skills": by}
        with self.assertRaises(ValueError):
            server.add_repo_skills(fetched, ["one", "demo"], history.append)
        self.assertFalse((self.lib / "skills/one").exists())
        server.add_repo_skills(fetched, ["one"], history.append)
        self.assertEqual(self.read("skills/one/scripts/a.sh"), "echo")
        self.assertEqual(server.mounted_agents("skills/one/SKILL.md"), [])
        self.assertEqual(history[0]["added"], ["skills/one/SKILL.md"])

    def test_repo_urls(self):
        home = "https://github.com/a/b"
        for text, want in {"a/b": (home, []), "github.com/a/b.git": (home + ".git", []), home + "/tree/main/skills/x?tab=1": (home, ["main", "skills", "x"]),
                           home + "/issues": (home, []), home + "/blob/main/SKILL.md": (home, ["main", "SKILL.md"]),
                           "https://raw.githubusercontent.com/a/b/main/s/SKILL.md": (home, ["main", "s", "SKILL.md"]),
                           "https://gitlab.com/g/h/r/-/tree/main/s": ("https://gitlab.com/g/h/r", ["main", "s"])}.items():
            self.assertEqual(repo_skills.parse_url(text), want)
        for text in ("", "http://github.com/a/b", "https://github.com/a", "file:///etc", "ext::sh -c x", "--upload-pack=x/y", "https://u:p@github.com/a/b", "https://github.com/a/../b"):
            with self.assertRaises(ValueError):
                repo_skills.parse_url(text)


if __name__ == "__main__":
    unittest.main()
