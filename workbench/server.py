#!/usr/bin/env python3
"""
为工作台读取本地文件、打开 Finder 并记录变更。启动后可在浏览器管理个人库。
启动方式：python3 workbench/server.py
"""

import argparse
import hashlib
import http.server
import json
import os
import posixpath
import re
import secrets
import select
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import urllib.parse
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import library_engine
import intake
import repo_skills

WORKBENCH_DIR = Path(__file__).resolve().parent
PROGRAM_ROOT = WORKBENCH_DIR.parent
LIBRARY = library_engine.LIBRARY
DB_PATH = WORKBENCH_DIR / "logs.db"
INDEX_HTML = WORKBENCH_DIR / "index.html"
TRASH_DIR = WORKBENCH_DIR / ".trash"
STATIC = {"/app.css": "text/css", "/app.js": "text/javascript"}

SECRET_VALUE_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{12,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9\-._~+/]+=*)"
)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def month_tag() -> str:
    return datetime.now().strftime("[%Y-%m]")


def format_mtime(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_db()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                target TEXT NOT NULL,
                category TEXT NOT NULL,
                action TEXT NOT NULL,
                summary TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'workbench'
            );

            CREATE TABLE IF NOT EXISTS file_snapshots (
                rel_path TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                mtime REAL NOT NULL,
                latest_item TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        library_engine.init_library_tables(conn)
        conn.commit()
    finally:
        conn.close()


def extract_latest_item(content: str) -> str:
    """提取文档中最近更新的一条有意义内容。"""
    lines = [ln.strip() for ln in content.splitlines()]
    # 1. 优先找带 [YYYY-MM] 或 [YYYY-MM-DD] 的条目（取最后一条）
    dated = [
        re.sub(r"^[-*+]\s*", "", ln)
        for ln in lines
        if re.search(r"\[\d{4}-\d{2}(?:-\d{2})?\]", ln)
        and not ln.startswith(">")
    ]
    if dated:
        return dated[-1]

    # 2. 其次找普通列表项（忽略占位提示）
    bullets = [
        re.sub(r"^[-*+]\s*", "", ln)
        for ln in lines
        if re.match(r"^[-*+]\s+.+", ln)
        and "待补充" not in ln
    ]
    if bullets:
        return bullets[-1]

    # 3. 退化为最后一个非空、非标题、非引用行
    meaningful = [
        ln
        for ln in lines
        if ln
        and not ln.startswith("#")
        and not ln.startswith(">")
        and not ln.startswith("---")
        and not ln.startswith("```")
    ]
    if meaningful:
        return meaningful[-1]
    return "（暂无内容）"


def file_note(content: str) -> str:
    """取标题附近的 Markdown 引用作为说明，不把正文里的示例当成用法。"""
    body = re.sub(r"\A---\n.*?\n---\n", "", content, count=1, flags=re.S)
    for line in body.strip().splitlines():
        line = line.strip()
        if not line or line.startswith("# "):
            continue
        return line[1:].strip()[:300] if line.startswith(">") else ""
    return ""


def reference_index(files, overrides=None):
    """只解析个人文档中能唯一定位的引用。箭头表示文档引用，不推断工具调用。"""
    assets = {f["rel_path"]: f for f in files if f["category"] != "system"}
    # 技能以目录为引用单位，阅读、反向引用和历史都归到同一个 SKILL.md 节点。
    skill_dirs = {posixpath.dirname(rel): rel for rel, f in assets.items() if f["category"] == "skill"}
    overrides = overrides or {}
    aliases = {}
    for rel, f in assets.items():
        if f["category"] not in ("skill", "mcp"):
            continue
        for name in (f.get("id"), f["name"], Path(rel).stem if f["category"] == "mcp" else None):
            if name:
                for alias in (name, f["category"] + ":" + name):
                    aliases.setdefault(alias, set()).add(rel)
    # Markdown 链接、反引号、双括号、库内裸路径，以及显式的 skill:名称 / mcp:名称。
    pattern = (
        r'(?:\[@[^\]\n]+)?\]\(\s*(?:<([^>\n]+)>|([^\s)]+))(?:\s+"[^"]*")?\s*\)'
        r'|`([^`\n]+)`|\[\[([^\]\n]+)\]\]'
        r'|(?<![a-zA-Z0-9_./-])((?:~/TapeData/(?:library/)?|(?:\.\.?/)*)?(?:memory|rules|projects|skills|mcp)/[^\s`<>\[\]，。；、()（）]+?\.md)(?![a-zA-Z0-9_.-])'
        r'|(?<![a-zA-Z0-9_./-])((?i:skill|mcp):[\w.-]+)'
    )
    # 唯一的技能标识（如 tapedata-sync）也可以出现在普通文字里。
    names = [n for n, paths in aliases.items() if len(paths) == 1 and
             re.fullmatch(r'[a-zA-Z0-9]+(?:[-_][a-zA-Z0-9]+)+', n)]
    if names:
        pattern += r'|(?<![a-zA-Z0-9_./-])(' + '|'.join(map(re.escape, names)) + r')(?![a-zA-Z0-9_./-])'
    token = re.compile(pattern)
    edges, missing, mentions = {}, set(), {}
    for src, f in assets.items():
        text = overrides.get(src)
        if text is None:
            text = Path(f["abs_path"]).read_text(encoding="utf-8", errors="ignore")
        for row, line in enumerate(text.split("\n")):
            for match in token.finditer(line):
                kind = match.lastindex
                raw = match.group(kind)
                raw = raw.split('|')[0] if kind == 4 else raw
                if raw.startswith(('http:', 'https:', '//', 'mailto:', '#')):
                    continue
                path = urllib.parse.unquote(raw.split('#')[0]).strip()
                path = re.sub(r'^~/TapeData/(?:library/)?', '', path).removeprefix(str(LIBRARY) + '/')
                path = re.sub(r'^(skill|mcp):', lambda m: m[0].lower(), path, flags=re.I)
                local = posixpath.normpath(posixpath.join(posixpath.dirname(src), path))
                root = posixpath.normpath(path)
                options = (local, root) if kind in (1, 2) else (root, local)
                dst = next((skill_dirs.get(p, p) for p in options if p in assets or p in skill_dirs), None)
                if not dst and kind not in (1, 2, 5) and len(aliases.get(path, ())) == 1:
                    dst = next(iter(aliases[path]))
                if not dst:
                    if f["category"] == "skill" and local.startswith(posixpath.dirname(src) + "/"):
                        companion = (LIBRARY / local).resolve()
                        if companion.is_relative_to(LIBRARY) and companion.is_file():
                            continue
                    explicit = kind in (1, 2, 4) or root.startswith(('memory/', 'rules/', 'skills/', 'mcp/'))
                    if (match[0].startswith('[@') or (explicit and path.endswith('.md') and '<' not in path and '*' not in path)
                            or re.match(r'^(skill|mcp):.', path)):
                        missing.add((src, path))
                    continue
                if dst == src:
                    continue
                # 把命中的原文位置交给阅读面板，避免浏览器另写一套路径解析。
                span = 0 if match[0].startswith('[@') else kind
                mentions.setdefault((src, dst), []).append([row, match.start(span), match[0] if span == 0 else raw])
                label = '引用'
                if re.search(r'(?:^|，)读取\s*`?' + re.escape(raw), line):
                    label = '读取'
                elif '接入' in line and assets[dst]['category'] == 'rule':
                    label = '接入'
                elif '复盘' in line and assets[dst]['category'] == 'skill':
                    label = '复盘'
                elif '参考' in line:
                    label = '参考'
                if (src, dst) not in edges or label != '引用':
                    edges[src, dst] = label
    return ([{"from": a, "to": b, "label": label, "mentions": mentions[a, b]}
             for (a, b), label in sorted(edges.items())],
            [{"from": a, "path": b} for a, b in sorted(missing)])


def parse_skill_frontmatter(content: str, fallback_name: str) -> Tuple[str, str]:
    """解析 SKILL.md 顶部的简单 YAML Frontmatter。"""
    name = fallback_name
    desc = ""
    if content.startswith("---"):
        parts = content.split("---", 2)
        if len(parts) >= 3:
            fm = parts[1]
            for line in fm.splitlines():
                stripped = line.strip()
                if stripped.startswith("name:"):
                    val = stripped.split(":", 1)[1].strip().strip("\"'")
                    if val:
                        name = val
                elif stripped.startswith("description:"):
                    val = stripped.split(":", 1)[1].strip().strip("\"'")
                    if val:
                        desc = val
    if not desc:
        desc = extract_latest_item(content)
    return name, desc


def skill_entry(skill_md: Path) -> Dict[str, Any]:
    text = skill_md.read_text(encoding="utf-8", errors="ignore")
    stat = skill_md.stat()
    name, desc = parse_skill_frontmatter(text, skill_md.parent.name)
    return {
        "id": skill_md.parent.name,
        "name": name,
        "description": desc,
        "preview": text[:650],
        "note": file_note(text) or desc,
        "latest_item": extract_latest_item(text),
        "rel_path": skill_md.relative_to(LIBRARY).as_posix(),
        "abs_path": str(skill_md),
        "category": "skill",
        "updated_at": format_mtime(stat.st_mtime),
        "mtime": stat.st_mtime,
        "lines": len(text.splitlines()),
        "sha256": sha256_text(text),
    }


def collect_personal_files() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """从磁盘收集个人文档、MCP 说明和技能。"""
    docs: List[Dict[str, Any]] = []
    skills: List[Dict[str, Any]] = []

    # 个人 MCP 只保存说明文档，不读取或执行客户端配置。
    for folder_name in ("rules", "memory", "projects", "mcp"):
        folder = LIBRARY / folder_name
        if not folder.exists():
            continue
        # 项目记忆只有一层文件夹。
        for path in sorted(folder.glob("*/*.md") if folder_name == "projects" else folder.rglob("*.md")):
            if not path.is_file() or path.resolve() != path or any(x.startswith(".") for x in path.relative_to(LIBRARY).parts):
                continue
            rel = path.relative_to(LIBRARY).as_posix()
            text = path.read_text(encoding="utf-8", errors="ignore")
            stat = path.stat()
            docs.append(
                {
                    "name": path.name,
                    "rel_path": rel,
                    "abs_path": str(path),
                    "category": document_category(rel),
                    "updated_at": format_mtime(stat.st_mtime),
                    "mtime": stat.st_mtime,
                    "size": stat.st_size,
                    "lines": len(text.splitlines()),
                    "preview": text[:650],
                    "latest_item": extract_latest_item(text),
                    "note": file_note(text),
                    "always": library_engine.is_always(rel, text),
                    "sha256": sha256_text(text),
                }
            )

    # Skills
    skills_dir = LIBRARY / "skills"
    if skills_dir.exists():
        for item in sorted(skills_dir.iterdir()):
            if not item.is_dir() or item.name.startswith(("_", ".")):
                continue
            skill_md = item / "SKILL.md"
            if not skill_md.is_file() or skill_md.resolve() != skill_md:
                continue
            skills.append(skill_entry(skill_md))

    # 项目里的技能跟着文件夹走，不单独接入，所以和项目记忆放在一起。
    for skill_md in sorted((LIBRARY / "projects").glob("*/skills/*/SKILL.md")):
        if skill_md.resolve() == skill_md and not any(x.startswith((".", "_")) for x in skill_md.relative_to(LIBRARY).parts):
            docs.append(skill_entry(skill_md))

    docs.sort(key=lambda d: (0 if d["category"] == "rule" else 1, -d["mtime"]))
    return docs, skills


def sync_external_snapshots(
    docs: List[Dict[str, Any]], skills: List[Dict[str, Any]]
) -> None:
    """比对本地快照，自动将外部编辑器/AI工具改动记录到 SQLite 日志。"""
    current: Dict[str, Dict[str, Any]] = {}
    for d in docs:
        current[d["rel_path"]] = {
            "category": d["category"],
            "sha256": d["sha256"],
            "mtime": d["mtime"],
            "latest_item": d["latest_item"],
        }
    for s in skills:
        current[s["rel_path"]] = {
            "category": "skill",
            "sha256": s["sha256"],
            "mtime": s["mtime"],
            "latest_item": s["description"],
        }

    conn = get_db()
    try:
        rows = conn.execute("SELECT * FROM file_snapshots").fetchall()
        existing = {r["rel_path"]: dict(r) for r in rows}
        first_init = len(existing) == 0

        if first_init:
            for rel, meta in current.items():
                conn.execute(
                    """
                    INSERT OR REPLACE INTO file_snapshots
                    (rel_path, category, sha256, mtime, latest_item, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rel,
                        meta["category"],
                        meta["sha256"],
                        meta["mtime"],
                        meta["latest_item"],
                        now_str(),
                    ),
                )
            log_count = conn.execute(
                "SELECT COUNT(*) AS c FROM activity_logs"
            ).fetchone()["c"]
            if log_count == 0:
                conn.execute(
                    """
                    INSERT INTO activity_logs (created_at, target, category, action, summary, source)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        now_str(),
                        "TapeData 工作台",
                        "memory",
                        "初始化",
                        f"已建立基线快照：收录 {len(docs)} 个文档、{len(skills)} 个技能",
                        "workbench",
                    ),
                )
            conn.commit()
            return

        # 检查新增与修改
        for rel, meta in current.items():
            old = existing.get(rel)
            if old is None:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO file_snapshots
                    (rel_path, category, sha256, mtime, latest_item, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rel,
                        meta["category"],
                        meta["sha256"],
                        meta["mtime"],
                        meta["latest_item"],
                        now_str(),
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO activity_logs (created_at, target, category, action, summary, source)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        now_str(),
                        rel,
                        meta["category"],
                        "外部新增",
                        f"检测到新文件：{meta['latest_item']}",
                        "external",
                    ),
                )
            elif old["sha256"] != meta["sha256"]:
                conn.execute(
                    """
                    UPDATE file_snapshots
                    SET sha256 = ?, mtime = ?, latest_item = ?, updated_at = ?
                    WHERE rel_path = ?
                    """,
                    (
                        meta["sha256"],
                        meta["mtime"],
                        meta["latest_item"],
                        now_str(),
                        rel,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO activity_logs (created_at, target, category, action, summary, source)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        now_str(),
                        rel,
                        meta["category"],
                        "外部更新",
                        f"最新内容：{meta['latest_item']}",
                        "external",
                    ),
                )

        # 检查删除
        for rel, old in existing.items():
            if rel not in current:
                conn.execute("DELETE FROM file_snapshots WHERE rel_path = ?", (rel,))
                conn.execute(
                    """
                    INSERT INTO activity_logs (created_at, target, category, action, summary, source)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        now_str(),
                        rel,
                        old["category"],
                        "外部删除",
                        "文件已从磁盘移除",
                        "external",
                    ),
                )

        conn.commit()
    finally:
        conn.close()


def is_allowed_path(target: Path) -> bool:
    return target.resolve().is_relative_to(LIBRARY)


def document_category(rel: str) -> str:
    if rel == "memory/mcp-notes.md":
        return "mcp"
    if rel.startswith("projects/") and rel.endswith("/SKILL.md"):
        return "skill"
    return {"rules": "rule", "skills": "skill", "mcp": "mcp"}.get(rel.split("/")[0], "memory")


def safe_repo_path(rel_path: str) -> Path:
    candidate = (LIBRARY / rel_path).resolve()
    canonical = candidate.relative_to(LIBRARY).as_posix()
    parts = canonical.split("/")
    document = parts[0] in ("memory", "rules", "mcp") and candidate.suffix == ".md"
    document = document or (len(parts) == 3 and parts[0] == "projects" and candidate.suffix == ".md")
    skill = (len(parts) == 3 and parts[0] == "skills" and not parts[1].startswith("_")
             and parts[2] == "SKILL.md")
    skill = skill or (len(parts) == 5 and parts[0] == "projects" and parts[2] == "skills"
                      and not parts[3].startswith("_") and parts[4] == "SKILL.md")
    if (canonical != rel_path or "\\" in rel_path or any(p.startswith(".") for p in parts)
            or not (document or skill)):
        raise ValueError("仅支持个人库中的 Markdown 文档")
    return candidate


def check_secrets(text: str) -> Optional[str]:
    m = SECRET_VALUE_RE.search(text)
    if m:
        return "检测到疑似明文密钥或 Token，已拦截写入（请替换为 ${VAR_NAME} 占位符后再试）。"
    return None


def normalized(raw):
    return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def project_folders() -> List[Dict[str, Any]]:
    root = LIBRARY / "projects"
    return [{"name": p.name, "ready": (p / library_engine.PROJECT_DOC).is_file()}
            for p in sorted(root.iterdir() if root.is_dir() else [])
            if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")]


def valid_name(name: str) -> str:
    if not re.fullmatch(r"[\w][\w. -]{0,79}", name) or name.endswith((".", " ")):
        raise ValueError("请填写名称，仅使用中文、字母、数字、空格、点、下划线或短横线。")
    return name


def memory_folder(folder: Any) -> str:
    """记忆存放的目录。folder 为空是通用记忆，否则是已有的项目文件夹。"""
    if not folder:
        return "memory"
    if not any(p["name"] == folder and p["ready"] for p in project_folders()):
        raise ValueError(f"找不到项目文件夹「{folder}」，请刷新后再试。")
    return f"projects/{folder}"


def skill_home(folder: Any) -> str:
    return f"{memory_folder(folder)}/skills" if folder else "skills"


def skill_name(name: str) -> str:
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) or len(name) > 80:
        raise ValueError("技能名称请使用小写英文或数字，单词间用短横线。")
    return name


def folder_files(folder: Path) -> List[str]:
    """项目文件夹里的全部记忆和技能。"""
    return [p.relative_to(LIBRARY).as_posix() for p in sorted(folder.glob("*.md")) + sorted(folder.glob("skills/*/SKILL.md"))]


def creation_plan(body):
    """从待保存的 Markdown 推导引用。新建只写当前文档，不改动引用双方的其他文件。"""
    kind = body.get("kind")
    name = str(body.get("name", "")).strip().removesuffix(".md")
    description = str(body.get("description", "")).strip()
    content = str(body.get("content", "")).strip()
    folders = {"memory": "memory", "rule": "rules", "skill": "skills", "mcp": "mcp", "project": "projects"}
    if body.get("readers") or body.get("uses"):
        raise ValueError("新建方式已更新，请先复制草稿，刷新后在正文中用 @ 引用。")
    if not isinstance(kind, str) or kind not in folders:
        raise ValueError("请选择文件类型。")
    valid_name(name)
    if (not content and kind != "project") or not description or "\n" in description or "\r" in description:
        raise ValueError("请填写一行简介和正文。")
    if kind == "skill":
        skill_name(name)
    home = {"memory": memory_folder, "skill": skill_home}.get(kind, lambda _: folders[kind])(body.get("folder"))
    rel = f"{home}/{name}" + {"skill": "/SKILL.md", "project": "/" + library_engine.PROJECT_DOC}.get(kind, ".md")
    if safe_repo_path(rel).exists():
        raise ValueError("文件已存在，请修改名称或编辑已有文件。")

    text = f"# {name}\n\n> {description}\n\n"
    if kind == "skill":
        text = f"---\nname: {name}\ndescription: {json.dumps(description, ensure_ascii=False)}\n---\n\n" + text
    if body.get("always") and home == "memory":
        text = "---\nload: always\n---\n\n" + text
    text = (text + content).rstrip() + "\n"
    warning = check_secrets(text)
    if warning:
        raise ValueError(warning)

    docs, skills = collect_personal_files()
    files = docs + skills
    files.append({"rel_path": rel, "category": document_category(rel), "name": name if kind == "skill" else name + ".md"})
    links, missing = reference_index(files, {rel: text})
    result = {
        "rel_path": rel,
        "text": text,
        "links": [e for e in links if rel in (e["from"], e["to"])],
        "missing": [m for m in missing if m["from"] == rel],
    }
    result["version"] = sha256_text(json.dumps(result, sort_keys=True))
    return result, [(rel, None, text.encode(), extract_latest_item(content or description))]


def record_write(conn, rel, path, raw, action, summary):
    category = document_category(rel)
    if raw is None:
        conn.execute("DELETE FROM file_snapshots WHERE rel_path=?", (rel,))
    else:
        text = normalized(raw)
        latest = parse_skill_frontmatter(text, "")[1] if category == "skill" else extract_latest_item(text)
        conn.execute("INSERT OR REPLACE INTO file_snapshots "
                     "(rel_path,category,sha256,mtime,latest_item,updated_at) VALUES (?,?,?,?,?,?)",
                     (rel, category, sha256_text(text), path.stat().st_mtime, latest, now_str()))
    conn.execute("INSERT INTO activity_logs (created_at,target,category,action,summary) VALUES (?,?,?,?,?)",
                 (now_str(), rel, category, action, summary[:300]))


def remove_empty_dirs(dirs):
    for folder in dirs:
        try:
            folder.rmdir()
        except OSError:
            pass  # 目录已有其它内容


def apply_batch(changes, undo=False):
    """写前核对整组，写入或日志失败时恢复原文。调用方持有工作台写锁。"""
    def check(rel, before):
        path = safe_repo_path(rel)
        if (path.read_bytes() if path.exists() else None) != before:
            raise ValueError(f"{rel} 已在其他地方更改，请重新核对。")
        return path

    for rel, before, _, _ in changes:
        check(rel, before)
    conn = get_db()
    written, dirs, records = [], [], []
    try:
        with conn:
            for rel, before, after, summary in changes:
                path = check(rel, before)
                if after is None:
                    path.unlink()
                    written.append((path, before))
                else:
                    for parent in path.parents:
                        if parent.exists():
                            break
                        dirs.append(parent)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb" if before is None else "wb") as out:
                        written.append((path, before))
                        out.write(after)
                        records.append((rel, before, hashlib.sha256(after).digest(), os.fstat(out.fileno()).st_ino))
                action = "撤销" if undo else ("新增" if before is None else "修改")
                record_write(conn, rel, path, after, action, summary)
    except Exception:
        for path, before in reversed(written):
            if before is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(before)
        remove_empty_dirs(dirs)
        raise
    finally:
        conn.close()
    return {"records": records, "dirs": dirs}


def resync_mounted_asset(rel: str) -> None:
    """当规则、记忆、技能或 MCP 文档保存或撤销后，将最新内容刷新至已挂载的工具（失败不阻塞原文保存）。"""
    cat = document_category(rel)
    if cat not in ("rule", "memory", "skill", "mcp"):
        return
    conn = get_db()
    try:
        docs, skills = collect_personal_files()
        amap = library_engine.agent_map()
        target = LIBRARY / rel
        if cat in ("rule", "memory"):
            library_engine.refresh_memories(conn, LIBRARY)
            conn.commit()
        elif cat == "skill":
            if not target.is_file():
                conn.execute("DELETE FROM applied_entries WHERE asset_rel = ?", (rel,))
            library_engine.resync_all_agent_skills(conn, skills, LIBRARY)
            conn.commit()
        elif cat == "mcp":
            mounted = conn.execute(
                "SELECT agent_id FROM applied_entries WHERE asset_rel = ? AND kind = 'mcp'",
                (rel,),
            ).fetchall()
            if mounted:
                if target.is_file():
                    info = library_engine.parse_mcp_doc(rel, target.read_text(encoding="utf-8", errors="ignore"))
                    if info["configurable"]:
                        for r in mounted:
                            ag = amap.get(r["agent_id"])
                            if ag and ag["detect"]:
                                try:
                                    library_engine.set_mcp_on_agent(conn, rel, info, ag, True)
                                except ValueError:
                                    pass
                else:
                    dummy = {"configurable": True, "server_key": Path(rel).stem, "spec": {"transport": "stdio", "command": "x"}}
                    for r in mounted:
                        ag = amap.get(r["agent_id"])
                        if ag and ag["detect"]:
                            library_engine.set_mcp_on_agent(conn, rel, dummy, ag, False)
                conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def restore_change(change):
    changes = []
    for rel, original, expected, inode in reversed(change["records"]):
        path = safe_repo_path(rel)
        if not path.is_file():
            raise ValueError(f"{rel} 已不在原处，无法撤销。")
        current = path.read_bytes()
        if path.stat().st_ino != inode or hashlib.sha256(current).digest() != expected:
            raise ValueError(f"{rel} 已有其他变动，未撤销任何文件。")
        changes.append((rel, current, original, change["label"]))
    apply_batch(changes, undo=True)
    remove_empty_dirs(change["dirs"])
    for rel, _, _, _ in changes:
        resync_mounted_asset(rel)


def mounted_agents(rel: str) -> List[str]:
    """从磁盘核对后，返回正在使用该文件的工具。"""
    if document_category(rel) in ("rule", "memory"):
        return [a["id"] for a in library_engine.agent_definitions()
                if a["detect"] and rel in library_engine.used_memories(a)]
    conn = get_db()
    try:
        docs, skills = collect_personal_files()
        library_engine.reconcile_existing_mounts(conn, docs, skills, LIBRARY)
        return [r["agent_id"] for r in conn.execute(
            "SELECT agent_id FROM applied_entries WHERE asset_rel = ?", (rel,))]
    finally:
        conn.close()


def set_mounts(rel: str, agent_ids: List[str], enable: bool) -> List[str]:
    """接入或断开。调用方持有工作台写锁。"""
    src_path = safe_repo_path(rel)
    if not src_path.is_file():
        raise ValueError(f"文件不存在：{rel}")
    if library_engine.project_doc(rel) not in ("", rel):
        raise ValueError("项目里的内容按文件夹开关，请在文件夹上操作。")
    cat = document_category(rel)
    amap = library_engine.agent_map()
    agents = []
    for aid in agent_ids:
        ag = amap.get(str(aid))
        if not ag or not ag["detect"]:
            raise ValueError(f"未检测到工具：{aid}")
        agents.append(ag)
    warnings: List[str] = []
    conn = get_db()
    try:
        docs, skills = collect_personal_files()
        library_engine.reconcile_existing_mounts(conn, docs, skills, LIBRARY)
        if cat in ("rule", "memory"):
            for ag in agents:
                library_engine.set_memory(conn, rel, ag, enable, LIBRARY)
        elif cat == "skill":
            sk_id = src_path.parent.name
            for ag in agents:
                if enable:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO applied_entries
                        (asset_rel, agent_id, kind, target_path, entry_key, applied_hash, applied_at)
                        VALUES (?, ?, 'skill', ?, ?, ?, ?)
                        """,
                        (
                            rel,
                            ag["id"],
                            str(ag["skill_dir"] / sk_id),
                            sk_id,
                            sha256_text(src_path.read_text(encoding="utf-8", errors="ignore")),
                            now_str(),
                        ),
                    )
                else:
                    conn.execute(
                        "DELETE FROM applied_entries WHERE asset_rel = ? AND agent_id = ?",
                        (rel, ag["id"]),
                    )
            warnings = library_engine.resync_all_agent_skills(conn, skills, LIBRARY)
        elif cat == "mcp":
            txt = src_path.read_text(encoding="utf-8", errors="ignore")
            mcp_info = library_engine.parse_mcp_doc(rel, txt)
            for ag in agents:
                library_engine.set_mcp_on_agent(conn, rel, mcp_info, ag, enable)

        names = "、".join(ag["name"] for ag in agents)
        summary = ("接入 " if enable else "断开 ") + names
        if warnings:
            summary += f"（注意：{'; '.join(warnings)}）"
        conn.execute(
            "INSERT INTO activity_logs (created_at,target,category,action,summary,source) VALUES (?,?,?,?,?,?)",
            (now_str(), rel, cat, "工具分发", summary[:300], "workbench"),
        )
        conn.commit()
    finally:
        conn.close()
    return warnings


def trash_asset(rel: str) -> Dict[str, Any]:
    """先从各工具断开，再移入本机回收目录，撤销时按原样放回。"""
    path = safe_repo_path(rel)
    if not path.is_file():
        raise ValueError(f"文件不存在：{rel}")
    used_by = mounted_agents(rel)
    if used_by:
        set_mounts(rel, used_by, False)
    whole = library_engine.project_doc(rel) == rel
    source = path.parent if whole or document_category(rel) == "skill" else path
    rels = folder_files(source) if whole else [rel]
    holder = TRASH_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    holder.mkdir(parents=True)
    kept = holder / source.name
    shutil.move(str(source), str(kept))
    conn = get_db()
    try:
        for each in rels:
            record_write(conn, each, LIBRARY / each, None, "删除", "移入回收站")
        conn.commit()
    finally:
        conn.close()
    return {"rel": rel, "source": source, "kept": kept, "agents": used_by, "rels": rels}


def restore_trash(item: Dict[str, Any]) -> None:
    if item["source"].exists() or not item["kept"].exists():
        raise ValueError(f"{item['rel']} 已存在同名内容或回收文件已被移走，未恢复。")
    item["source"].parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(item["kept"]), str(item["source"]))
    remove_empty_dirs([item["kept"].parent])
    conn = get_db()
    try:
        for rel in item["rels"]:
            path = safe_repo_path(rel)
            record_write(conn, rel, path, path.read_bytes(), "撤销", "恢复已删除的内容")
        conn.commit()
    finally:
        conn.close()
    if item["agents"]:
        set_mounts(item["rel"], item["agents"], True)


def relink(files, moves: Dict[str, str]) -> Dict[str, str]:
    """算出移动后仍能点开的引用，返回需要改写的正文。只动引用里的路径。"""
    edits: Dict[str, List[Tuple[int, int, str, str]]] = {}
    for link in reference_index(files)[0]:
        src, dst = link["from"], link["to"]
        if src not in moves and dst not in moves:
            continue
        new_dst = moves.get(dst, dst)
        for row, col, raw in link["mentions"]:
            whole = re.search(r"\]\(\s*<?([^>]+?)>?(?:\s+\"[^\"]*\")?\s*\)$", raw) if raw.startswith("[@") else None
            path = (whole[1] if whole else raw).split("#")[0].split("|")[0]
            plain = urllib.parse.unquote(path).strip()
            if plain.endswith(dst) and plain[:-len(dst)] in ("", "~/TapeData/", "~/TapeData/library/", str(LIBRARY) + "/"):
                fresh = plain[:-len(dst)] + new_dst
            elif posixpath.normpath(posixpath.join(posixpath.dirname(src), plain)) in (dst, posixpath.dirname(dst)):
                target = new_dst if plain.endswith(".md") else posixpath.dirname(new_dst)
                fresh = posixpath.relpath(target, posixpath.dirname(moves.get(src, src)))
            else:
                continue  # 按名称引用，与位置无关
            if fresh != plain:
                edits.setdefault(src, []).append((row, col + (whole.start(1) if whole else 0), path, fresh))
    result = {}
    for src, items in edits.items():
        lines = (LIBRARY / src).read_bytes().decode("utf-8").split("\n")
        for row, col, old, fresh in sorted(items, reverse=True):
            line = lines[row]
            before = line[col - 1:col]
            if before == "(" and re.search(r"[\s()]", fresh):
                fresh = f"<{fresh}>"
            elif before not in ("(", "<", "`", "[") and " " in fresh:
                fresh = f"`{fresh}`"
            lines[row] = line[:col] + fresh + line[col + len(old):]
        result[src] = "\n".join(lines)
    return result


def detach_skills(moves: Dict[str, str]) -> Dict[str, List[str]]:
    """通用技能靠链接接入，换位置前先断开。返回原先在用的工具。"""
    used = {rel: mounted_agents(rel) for rel in moves if rel.startswith("skills/")}
    for rel, agent_ids in used.items():
        if agent_ids:
            set_mounts(rel, agent_ids, False)
    return used


def rebind(moves: Dict[str, str], action: str, summary: str, detached: Dict[str, List[str]],
           before: Optional[Dict[str, List[str]]] = None):
    """文件换位置后，让改动记录和各工具跟上。返回各工具原先在用的内容，撤销时传回来。"""
    links: Dict[str, List[str]] = {}
    kept: Dict[str, List[str]] = {}
    conn = get_db()
    try:
        for old, new in moves.items():
            conn.execute("UPDATE OR REPLACE file_snapshots SET rel_path=? WHERE rel_path=?", (new, old))
            conn.execute("UPDATE activity_logs SET target=? WHERE target=?", (new, old))
            conn.execute("UPDATE file_snapshots SET category=? WHERE rel_path=?", (document_category(new), new))
            conn.execute("UPDATE OR REPLACE skill_prefs SET skill_rel=? WHERE skill_rel=?", (new, old))
        conn.execute("INSERT INTO activity_logs (created_at,target,category,action,summary) VALUES (?,?,?,?,?)",
                     (now_str(), (first := next(iter(moves.values()))), document_category(first), action, summary[:300]))
        for agent in library_engine.agent_definitions():
            if not agent["detect"]:
                continue
            rels = library_engine.used_memories(agent)
            kept[agent["id"]] = [r for r in moves if r in rels or agent["id"] in detached.get(r, ())]
            if before is not None:
                fresh = before.get(agent["id"], [])
            else:
                # 移进文件夹后由文件夹控制；移出来时，原来用文件夹的工具继续能用。
                fresh = [new for old, new in moves.items()
                         if (old in kept[agent["id"]] or library_engine.project_doc(old) in rels)
                         and library_engine.project_doc(new) in ("", new)]
            for rel in fresh:
                if document_category(rel) == "skill":
                    links.setdefault(rel, []).append(agent["id"])
            after = [r for r in rels if r not in moves] + [r for r in fresh if document_category(r) != "skill"]
            if set(after) != set(rels):
                library_engine.write_memories(conn, agent, after, LIBRARY, summary)
        library_engine.refresh_memories(conn, LIBRARY)
        conn.commit()
    finally:
        conn.close()
    for rel, agent_ids in links.items():
        set_mounts(rel, agent_ids, True)
    return kept


def as_skill(text: str, name: str) -> str:
    """给记忆补上技能需要的文件头，正文不变。"""
    meta, body = library_engine.front_matter(text)
    title = next((line[2:].strip() for line in body.splitlines() if line.startswith("# ")), name)
    description = file_note(text) or meta.get("description") or title
    for key, value in (("load", None), ("name", name), ("description", json.dumps(description, ensure_ascii=False))):
        text = library_engine.with_front_matter(text, key, value)
    return text


def move_assets(moves: Dict[str, str], source: Path, target: Path, label: str, edit=None) -> Dict[str, Any]:
    """移动文件或给文件夹改名，并修正所有引用。edit 用来顺便改写被移动的正文。调用方持有工作台写锁。"""
    if target.exists() and not target.samefile(source):
        raise ValueError(f"那里已经有同名的「{target.parent.name if target.name == 'SKILL.md' else target.stem}」了，请先改名。")
    docs, skills = collect_personal_files()
    texts = relink(docs + skills, moves)
    head = f"{source.relative_to(LIBRARY).as_posix()}/{library_engine.PROJECT_DOC}"
    if head in moves:
        text = texts.get(head) or (LIBRARY / head).read_bytes().decode("utf-8")
        texts[head] = re.sub(r"^# " + re.escape(source.name) + r"[ \t]*(?=\r?$)", lambda _: "# " + target.name, text, count=1, flags=re.M)
    if edit:
        rel = next(iter(moves))
        texts[rel] = edit(texts.get(rel) or normalized((LIBRARY / rel).read_bytes()))
    changes = []
    for rel, text in texts.items():
        before = (LIBRARY / rel).read_bytes()
        if text.encode() != before:
            changes.append((rel, before, text.encode(), label))
    change = dict(label=label, **apply_batch(changes))
    dirs = [p for p in target.parents if not p.exists()]
    detached = detach_skills(moves)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)
    except OSError:
        remove_empty_dirs(dirs)
        restore_change(change)
        for rel, agent_ids in detached.items():
            set_mounts(rel, agent_ids, True)
        raise
    change["moved"] = {"moves": moves, "source": source, "target": target, "dirs": dirs,
                       "agents": rebind(moves, "移动", label, detached)}
    return change


def undo_move(change: Dict[str, Any]) -> None:
    moved = change["moved"]
    if not moved["target"].exists() or (moved["source"].exists() and not moved["source"].samefile(moved["target"])):
        raise ValueError("内容已经又被移动过，无法撤销。")
    for rel, _, expected, _ in change["records"]:
        path = LIBRARY / moved["moves"].get(rel, rel)
        if not path.is_file() or hashlib.sha256(path.read_bytes()).digest() != expected:
            raise ValueError(f"{rel} 已有其他变动，未撤销。")
    detached = detach_skills({new: old for old, new in moved["moves"].items()})
    moved["source"].parent.mkdir(parents=True, exist_ok=True)
    moved["target"].rename(moved["source"])
    remove_empty_dirs(moved["dirs"])
    # 期间新加进文件夹的内容也要跟着回去。
    back = {new: old for old, new in moved["moves"].items()}
    if moved["source"].parent == LIBRARY / "projects":
        old_root, new_root = (p.relative_to(LIBRARY).as_posix() for p in (moved["source"], moved["target"]))
        for rel in folder_files(moved["source"]):
            back.setdefault(new_root + rel[len(old_root):], rel)
    rebind(back, "撤销", change["label"], detached, moved["agents"])
    restore_change(change)


def list_inbox() -> List[Dict[str, Any]]:
    """AI 投来的草稿。只读取收件箱里的普通 Markdown 文件，确认前不影响任何正式内容。"""
    items = []
    folder = LIBRARY / "inbox"
    folders = {p["name"] for p in project_folders() if p["ready"]}
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        if path.name.startswith(".") or path.is_symlink() or path.stat().st_size > 200_000:
            continue
        raw = path.read_bytes()
        meta, content = library_engine.front_matter(raw.decode("utf-8", errors="replace").replace("\r\n", "\n"))
        action = next((k for k in ("replace", "update") if meta.get(k)), "new")
        target = meta.get(action, "")
        item = {
            "id": path.name, "sha256": hashlib.sha256(raw).hexdigest(), "action": action, "target": target,
            "kind": "skill" if meta.get("type") == "skill" else "memory",
            "title": meta.get("title") or path.stem, "note": meta.get("note", ""), "from": meta.get("from", ""),
            "folder": meta.get("project", "") if meta.get("project") in folders else "",
            "always": meta.get("load") == "always", "content": content.strip(),
            "created_at": format_mtime(path.stat().st_mtime), "problem": "",
        }
        if action != "new":
            try:
                current = safe_repo_path(target)
                if not current.is_file():
                    raise ValueError
                if action == "replace":
                    item["before"] = current.read_text(encoding="utf-8")
            except ValueError:
                item["problem"] = f"找不到要修改的 {target}"
        items.append(item)
    return items


def take_draft(item_id: str, sha: str) -> Dict[str, Any]:
    item = next((i for i in list_inbox() if i["id"] == item_id), None)
    if not item or item["sha256"] != sha:
        raise ValueError("这份草稿已有变动，请刷新后再看一次。")
    return item


def shelve_draft(item_id: str) -> Tuple[Path, Path]:
    source = LIBRARY / "inbox" / item_id
    holder = TRASH_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    holder.mkdir(parents=True)
    shutil.move(str(source), str(holder / source.name))
    return source, holder / source.name


def draft_changes(item: Dict[str, Any], body: Dict[str, Any]) -> List[Tuple[str, Optional[bytes], bytes, str]]:
    if item["problem"]:
        raise ValueError(item["problem"])
    content = str(body.get("content", item["content"])).strip()
    if item["action"] == "new":
        kind = body.get("kind") if body.get("kind") in ("memory", "skill") else item["kind"]
        return creation_plan({"kind": kind, "name": body.get("title", item["title"]), "content": content,
                              "description": body.get("note", item["note"]), "always": body.get("always", item["always"]),
                              "folder": body.get("folder", item["folder"])})[1]
    warning = check_secrets(content)
    if warning:
        raise ValueError(warning)
    if not content:
        raise ValueError("正文是空的。")
    before = safe_repo_path(item["target"]).read_bytes()
    after = content if item["action"] == "replace" else normalized(before).rstrip() + "\n\n" + content
    return [(item["target"], before, (after + "\n").encode(), f"收下{item['from'] or ' AI '}的草稿：{item['title']}")]


def add_repo_skills(fetched: Dict[str, Any], ids: List[str], remember, folder: str = "") -> Dict[str, Any]:
    """把选中的技能放进个人库，不接入任何工具。中途失败时全部收回。"""
    root, done, home = Path(fetched["temp"].name).resolve(), [], skill_home(folder)
    for ident in ids:
        if fetched["skills"][ident]["problem"] or (LIBRARY / home / ident).exists():
            raise ValueError(f"{ident}：{fetched['skills'][ident]['problem'] or '库里已有同名技能'}")
    conn = get_db()
    try:
        with conn:
            for ident in ids:
                target = LIBRARY / home / ident
                done.append(target)
                repo_skills.copy_to(root, fetched["skills"][ident], target)
                path = target / "SKILL.md"
                record_write(conn, f"{home}/{ident}/SKILL.md", path, path.read_text(encoding="utf-8", errors="replace").encode(),
                             "新增", "来自 " + fetched["url"])
    except Exception:
        for target in done:
            shutil.rmtree(target, ignore_errors=True)
        raise
    finally:
        conn.close()
    rels = [f"{home}/{ident}/SKILL.md" for ident in ids]
    label = f"收进 {len(ids)} 个技能"
    return {"ok": True, "rel_path": rels[0], "undo": {"token": remember({"label": label, "added": rels}), "label": label, "paths": rels}}


class WorkbenchHandler(http.server.BaseHTTPRequestHandler):
    def _save(self, changes, label: str, draft: str = "") -> None:
        # 原文只在当前服务进程保留，浏览器只接收一次性撤销标识。
        change = dict(label=label, **apply_batch(changes))
        if draft:
            change["draft"] = shelve_draft(draft)
        token = self._remember(change)
        paths = [change[0] for change in changes]
        for rel in paths:
            resync_mounted_asset(rel)
        self._send_json({"ok": True, "rel_path": paths[0],
                         "undo": {"token": token, "label": label, "paths": paths}})

    def _remember(self, change) -> str:
        history = self.server.changes
        token = secrets.token_urlsafe(24)
        history[token] = change
        if len(history) > 20:
            del history[next(iter(history))]
        return token

    def log_message(self, format: str, *args: Any) -> None:
        # 保持终端输出干净
        return

    def parse_request(self) -> bool:
        # 只认本机地址，避免外部网页把自己的域名指向本机来读取个人库（DNS 重绑定）。
        if not super().parse_request():
            return False
        name = self.headers.get("Host", "").rsplit(":", 1)[0]
        if self.server.server_address[0] == "127.0.0.1" and name not in ("127.0.0.1", "localhost"):
            self.send_error(403, "Local access only")
            return False
        return True

    def _send_json(self, payload: Any, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _gone(self) -> bool:
        """浏览器是否已断开，例如点了停止或离开页面。"""
        try:
            return bool(select.select([self.connection], [], [], 0)[0]) and not self.connection.recv(1, socket.MSG_PEEK)
        except OSError:
            return True

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        try:
            if self.path.split("?")[0] in ("/api/personal", "/api/file", "/api/library/backups"):
                with self.server.write_lock:
                    self._get()
            else:
                self._get()
        except (OSError, ValueError, sqlite3.Error) as exc:
            self._send_json({"error": str(exc)}, 409)

    def _serve_html(self, html_path: Path) -> None:
        if not html_path.is_file():
            self.send_error(404, f"{html_path.name} not ready yet")
            return
        raw = html_path.read_text(encoding="utf-8", errors="ignore")
        if html_path == INDEX_HTML:
            widget = (WORKBENCH_DIR / "intake.html").read_text(encoding="utf-8")
            raw = raw.replace("</body>", widget + "\n</body>", 1)
        self._serve_bytes(raw.encode("utf-8"), "text/html")

    def _serve_bytes(self, data: bytes, mime: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _get(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            self._serve_html(INDEX_HTML)
            return
        if path in STATIC:
            self._serve_bytes((WORKBENCH_DIR / path[1:]).read_bytes(), STATIC[path])
            return

        if path == "/api/intake/agents":
            self._send_json({key: bool(shutil.which(key)) for key in intake.AGENTS})
            return

        if path == "/api/personal":
            # 编辑器可能在扫描和读取引用之间替换文件。先重读目录，再记录一致的快照。
            for attempt in range(2):
                try:
                    docs, skills = collect_personal_files()
                    links, missing = reference_index(docs + skills)
                    break
                except FileNotFoundError:
                    if attempt:
                        self._send_json({"error": "扫描期间目录发生变化，请刷新重试。"}, 409)
                        return
            sync_external_snapshots(docs, skills)
            conn = get_db()
            try:
                with self.server.write_lock:
                    library_engine.refresh_memories(conn, LIBRARY)
                    conn.commit()
                library_engine.reconcile_existing_mounts(conn, docs, skills, LIBRARY)
                lib_state = library_engine.build_library_state(
                    conn, docs, skills, parse_skill_frontmatter, LIBRARY
                )
            finally:
                conn.close()
            entries_compat = {
                rel: [
                    {"name": ag["name"], "path": ag["path"], "status": ag["status"]}
                    for ag in info.get("agents", [])
                ]
                for rel, info in lib_state["assets"].items()
            }
            self._send_json(
                {
                    "repo_root": str(LIBRARY),
                    "docs": docs,
                    "skills": skills,
                    "inbox": list_inbox(),
                    "projects": project_folders(),
                    "folders": [name for name in ("rules", "memory", "projects", "skills", "mcp", "workbench")
                                if (LIBRARY / name).is_dir()],
                    "entries": entries_compat,
                    "library": lib_state,
                    "links": links,
                    "missing": missing,
                    "refreshed_at": now_str(),
                }
            )
            return

        if path == "/api/file":
            abs_p = qs.get("path", [""])[0]
            if not abs_p:
                self._send_json({"error": "缺少路径参数"}, 400)
                return
            target = Path(abs_p).expanduser()
            if not target.exists() or not target.is_file() or not is_allowed_path(target):
                self._send_json({"error": "文件不存在或无权限访问"}, 403)
                return
            text = target.read_text(encoding="utf-8", errors="ignore")
            in_repo = False
            rel_path = target.name
            try:
                rel_path = target.resolve().relative_to(LIBRARY.resolve()).as_posix()
                in_repo = True
            except ValueError:
                pass
            self._send_json(
                {
                    "abs_path": str(target.resolve()),
                    "rel_path": rel_path,
                    "in_repo": in_repo,
                    "content": text,
                    "sha256": sha256_text(text),
                    "updated_at": format_mtime(target.stat().st_mtime),
                }
            )
            return

        if path == "/api/logs":
            target = qs.get("target", [""])[0]
            source = qs.get("source", [""])[0]
            category = qs.get("category", [""])[0].strip()
            action = qs.get("action", [""])[0].strip()
            keyword = qs.get("q", [""])[0].strip()
            limit = min(int(qs.get("limit", ["200"])[0] or "200"), 500)

            clauses = []
            params: List[Any] = []
            if target:
                clauses.append("target = ?")
                params.append(target)
            if source:
                clauses.append("source = ?")
                params.append(source)
            if category and category != "all":
                clauses.append("category = ?")
                params.append(category)
            if action and action != "all":
                clauses.append("action = ?")
                params.append(action)
            if keyword:
                clauses.append("(target LIKE ? OR summary LIKE ? OR source LIKE ?)")
                like = f"%{keyword}%"
                params.extend([like, like, like])

            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            conn = get_db()
            try:
                rows = conn.execute(
                    f"""
                    SELECT id, created_at, target, category, action, summary, source
                    FROM activity_logs
                    {where}
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (*params, limit),
                ).fetchall()
                total = conn.execute("SELECT COUNT(*) AS c FROM activity_logs").fetchone()[
                    "c"
                ]
            finally:
                conn.close()

            self._send_json(
                {
                    "total": total,
                    "logs": [dict(r) for r in rows],
                }
            )
            return

        if path == "/api/library/backups":
            conn = get_db()
            try:
                backups = library_engine.list_backups(conn, 40)
            finally:
                conn.close()
            self._send_json({"backups": backups})
            return

        self.send_error(404, "Not found")

    def do_POST(self) -> None:
        try:
            if self.path in ("/api/intake/analyze", "/api/intake/models", "/api/intake/repo"):
                self._post()  # Never hold the library lock during inference.
            else:
                with self.server.write_lock:
                    self._post()
        except (OSError, ValueError, sqlite3.Error) as exc:
            if not self._gone():
                self._send_json({"error": str(exc)}, 409)

    def _post(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        origin = self.headers.get("Origin")
        if (origin and urllib.parse.urlparse(origin).netloc != self.headers.get("Host")) or (
            self.headers.get_content_type() != "application/json"
        ):
            self._send_json({"error": "请从本机工作台执行操作"}, 403)
            return

        if path.startswith("/api/intake/"):
            if (not re.fullmatch(r"(127[.]0[.]0[.]1|localhost)(:[0-9]+)?", self.headers.get("Host", ""))
                    or self.client_address[0] != "127.0.0.1" or self.headers.get("X-TapeData") != "intake"):
                self._send_json({"error": "请从本机工作台导入"}, 403)
                return
            if int(self.headers.get("Content-Length", "0")) > 15 * 1024 * 1024:
                raise ValueError("请求过大，请分批导入")
        try:
            body = self._read_json_body()
            if not isinstance(body, dict):
                raise ValueError
        except Exception:
            self._send_json({"error": "无效的 JSON 请求体"}, 400)
            return

        if path == "/api/intake/models":
            self._send_json(intake.catalog(body.get("agent")))
            return

        if path == "/api/intake/analyze" and "messages" in body:
            self._send_json(intake.analyze(body, check_secrets, self._gone))
            return

        if path == "/api/intake/analyze":
            if not intake.BUSY.acquire(False):
                raise ValueError("已有文件正在分析，请稍后重试")
            try:
                self._send_json(intake.analyze(body, check_secrets, self._gone))
            finally:
                intake.BUSY.release()
            return

        if path == "/api/intake/repo":
            existing = {p.name for p in (LIBRARY / "skills").glob("*")}
            # 说明文档里常有 Bearer YOUR_TOKEN 这类示例，只拦真正像密钥的内容。
            check = lambda text: check_secrets(re.sub(r"Bearer\s+\S+", "", text)) and "里面有疑似密钥"
            temp, url, found = repo_skills.fetch(body.get("url"), existing, parse_skill_frontmatter, check, self._gone)
            token = secrets.token_urlsafe(16)
            if self.server.fetched:
                self.server.fetched["temp"].cleanup()
            self.server.fetched = {"token": token, "temp": temp, "url": url, "skills": {s["id"]: s for s in found}}
            self._send_json({"token": token, "url": url, "skills": [{k: s[k] for k in s if k != "folder"} for s in found]})
            return

        if path == "/api/intake/repo-save":
            fetched, ids = self.server.fetched, body.get("ids")
            if not fetched or fetched["token"] != body.get("token"):
                raise ValueError("这次拉取已过期，请重新拉取。")
            if not isinstance(ids, list) or not ids or any(i not in fetched["skills"] for i in ids):
                raise ValueError("请选择要收进来的技能。")
            self._send_json(add_repo_skills(fetched, list(dict.fromkeys(ids)), self._remember, str(body.get("folder") or "")))
            fetched["temp"].cleanup()
            self.server.fetched = None
            return

        if path == "/api/intake/save":
            items = body.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= 10:
                raise ValueError("请选择 1–10 条记忆")
            changes = []
            paths = set()
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("无效记忆")
                plan, change = creation_plan({**item, "kind": "memory"})
                key = plan["rel_path"].casefold()
                if key in paths or key == "memory/mcp-notes.md":
                    raise ValueError("名称重复或已保留，请修改：" + plan["rel_path"])
                paths.add(key)
                changes.extend(change)
            self._save(changes, f"导入 {len(changes)} 条记忆")
            return

        if path == "/api/undo":
            token = str(body.get("token", ""))
            change = self.server.changes.get(token)
            if not change:
                self._send_json({"error": "此操作已撤销或已过期"}, 410)
                return
            if "moved" in change:
                undo_move(change)
            elif "added" in change:
                for rel in change["added"]:
                    if safe_repo_path(rel).is_file():
                        trash_asset(rel)
            elif "trash" in change:
                restore_trash(change["trash"])
            elif "records" in change:
                restore_change(change)
            if "draft" in change:
                source, kept = change["draft"]
                if kept.exists() and not source.exists():
                    source.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(kept), str(source))
                    remove_empty_dirs([kept.parent])
            del self.server.changes[token]
            self._send_json({"ok": True})
            return

        if path == "/api/open":
            abs_p = str(body.get("path", "")).strip()
            reveal = bool(body.get("reveal", False))
            if not abs_p:
                self._send_json({"error": "缺少文件路径"}, 400)
                return
            target = Path(abs_p).expanduser()
            if not target.exists() or not is_allowed_path(target):
                self._send_json({"error": "路径不存在或不允许打开"}, 403)
                return
            try:
                if sys.platform == "darwin":
                    cmd = ["/usr/bin/open", "-R", str(target)] if reveal else ["/usr/bin/open", str(target)]
                    subprocess.run(cmd, check=True, capture_output=True, timeout=10)
                elif sys.platform.startswith("linux"):
                    subprocess.Popen(["xdg-open", str(target.parent if reveal else target)])
                elif reveal:
                    subprocess.Popen(["explorer", "/select,", str(target)])
                else:
                    os.startfile(str(target))
                self._send_json({"ok": True, "opened": str(target)})
            except Exception as e:
                self._send_json({"error": f"打开失败：{e}"}, 500)
            return

        if path in ("/api/create/preview", "/api/create"):
            plan, changes = creation_plan(body)
            if path.endswith("/preview"):
                self._send_json(plan)
                return
            if plan["version"] != body.get("version"):
                self._send_json({"error": "预览后文件或引用发生了变化，请返回上一步重新预览。"}, 409)
                return
            self._save(changes, "新建 " + plan["rel_path"])
            return

        if path == "/api/file/save":
            rel = str(body.get("rel_path", ""))
            content = str(body.get("content", ""))
            try:
                target = safe_repo_path(rel)
            except ValueError:
                self._send_json({"error": "仅可编辑个人库里的内容。"}, 403)
                return
            if body.get("create"):
                raise ValueError("新建文件请先预览关联。")
            summary = str(body.get("summary", "")).strip() or extract_latest_item(content)
            warning = check_secrets(content + "\n" + summary)
            if warning:
                raise ValueError(warning)
            before = target.read_bytes()
            if sha256_text(normalized(before)) != body.get("sha256"):
                raise ValueError("文件已在其他地方更改，请先复制草稿，再重新打开文件核对。")
            changes = [(rel, before, content.encode(), summary)]
            self._save(changes, "修改 " + rel)
            return

        if path == "/api/inbox/accept":
            item = take_draft(str(body.get("id", "")), str(body.get("sha256", "")))
            self._save(draft_changes(item, body), "收下 " + item["title"], draft=item["id"])
            return

        if path == "/api/inbox/drop":
            item = take_draft(str(body.get("id", "")), str(body.get("sha256", "")))
            label = "丢掉 " + item["title"]
            token = self._remember({"label": label, "draft": shelve_draft(item["id"])})
            self._send_json({"ok": True, "undo": {"token": token, "label": label, "paths": []}})
            return

        if path == "/api/memory/load":
            rel = str(body.get("rel_path", ""))
            target = safe_repo_path(rel)
            if document_category(rel) not in ("rule", "memory") or library_engine.project_doc(rel) or not target.is_file():
                raise ValueError("只有通用记忆可以设置读取方式。")
            before = target.read_bytes()
            text, always = normalized(before), bool(body.get("always"))
            value = "always" if always else "on-demand" if rel.startswith("rules/") else None
            after = library_engine.with_front_matter(text, "load", value)
            self._save([(rel, before, after.encode(), "改为" + ("每次都带" if always else "用到再读"))], "修改读取方式")
            return

        if path in ("/api/project/rename", "/api/file/move", "/api/file/to-skill"):
            edit = None
            if path == "/api/project/rename":
                old, new = str(body.get("folder", "")), valid_name(str(body.get("name", "")).strip())
                source, target = LIBRARY / memory_folder(old or "?"), LIBRARY / "projects" / new
                moves = {p: f"projects/{new}" + p[len(f"projects/{old}"):] for p in folder_files(source)}
                rel, label = f"projects/{old}/{library_engine.PROJECT_DOC}", f"文件夹「{old}」改名为「{new}」"
            else:
                rel, folder = str(body.get("rel_path", "")), str(body.get("folder", ""))
                source, category = safe_repo_path(rel), document_category(rel)
                if category == "mcp" or library_engine.project_doc(rel) == rel or not source.is_file():
                    raise ValueError("只有记忆和技能可以移动。")
                if path == "/api/file/to-skill":
                    if category == "skill":
                        raise ValueError("它已经是技能了。")
                    name = skill_name(str(body.get("name", "")).strip())
                    moves = {rel: f"{skill_home(rel.split('/')[1] if rel.startswith('projects/') else '')}/{name}/SKILL.md"}
                    target, label = safe_repo_path(moves[rel]), f"改成技能 {name}"
                    edit = lambda text: as_skill(text, name)
                elif category == "skill":
                    source = source.parent
                    moves = {rel: f"{skill_home(folder)}/{source.name}/SKILL.md"}
                    target, label = safe_repo_path(moves[rel]).parent, f"移到{'「' + folder + '」' if folder else '通用技能'}"
                else:
                    moves = {rel: f"{memory_folder(folder)}/{source.name}"}
                    target, label = safe_repo_path(moves[rel]), f"移到{'「' + folder + '」' if folder else '通用记忆'}"
            if source == target:
                raise ValueError("位置和名称都没有变化。")
            token = self._remember(move_assets(moves, source, target, label, edit))
            self._send_json({"ok": True, "rel_path": moves[rel], "undo": {"token": token, "label": label, "paths": [moves[rel]]}})
            return

        if path == "/api/file/delete":
            rel = str(body.get("rel_path", ""))
            label = "删除 " + rel
            token = self._remember({"label": label, "trash": trash_asset(rel)})
            self._send_json({"ok": True, "undo": {"token": token, "label": label, "paths": [rel]}})
            return

        if path == "/api/library/toggle":
            rel = str(body.get("rel_path", "")).strip()
            agent_ids = body.get("agents")
            enable = bool(body.get("enable", True))
            if not rel or not isinstance(agent_ids, list) or not agent_ids:
                raise ValueError("缺少目标文件或工具列表。")
            warnings = set_mounts(rel, agent_ids, enable)
            self._send_json({"ok": True, "warnings": warnings})
            return

        if path == "/api/library/router":
            enable = bool(body.get("enabled", False))
            raw_name = str(body.get("name", "")).strip() or library_engine.DEFAULT_ROUTER_NAME
            if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", raw_name) or len(raw_name) > 48:
                raise ValueError("路由目录技能名请使用小写字母、数字和短横线（不超过 48 字符）。")
            if (LIBRARY / "skills" / raw_name).exists():
                raise ValueError(f"路由名称不能与现有技能 {raw_name} 重名。")

            conn = get_db()
            try:
                docs, skills = collect_personal_files()
                library_engine.reconcile_existing_mounts(conn, docs, skills, LIBRARY)
                library_engine.set_setting(conn, "skill_router_enabled", "1" if enable else "0")
                library_engine.set_setting(conn, "skill_router_name", raw_name)
                warnings = library_engine.resync_all_agent_skills(conn, skills, LIBRARY)
                summary = (
                    f"已开启技能索引路由（入口技能：{raw_name}）"
                    if enable
                    else "已关闭技能索引路由，所有已勾选技能恢复直连软链"
                )
                conn.execute(
                    "INSERT INTO activity_logs (created_at,target,category,action,summary,source) VALUES (?,?,?,?,?,?)",
                    (now_str(), f"skills/{raw_name}", "skill", "技能路由", summary, "workbench"),
                )
                conn.commit()
            finally:
                conn.close()
            self._send_json({"ok": True, "warnings": warnings})
            return

        if path == "/api/library/skill-mode":
            rel = str(body.get("rel_path", "")).strip()
            mode = str(body.get("mode", "")).strip()
            if mode not in ("direct", "routed"):
                raise ValueError("技能模式仅支持 direct（直连）或 routed（索引）。")
            src_path = safe_repo_path(rel)
            if document_category(rel) != "skill" or not src_path.is_file():
                raise ValueError("目标技能不存在。")

            conn = get_db()
            try:
                docs, skills = collect_personal_files()
                library_engine.reconcile_existing_mounts(conn, docs, skills, LIBRARY)
                conn.execute(
                    "INSERT OR REPLACE INTO skill_prefs (skill_rel, route_mode) VALUES (?, ?)",
                    (rel, mode),
                )
                warnings = library_engine.resync_all_agent_skills(conn, skills, LIBRARY)
                label = "常驻直连（Direct）" if mode == "direct" else "按需索引（Routed）"
                conn.execute(
                    "INSERT INTO activity_logs (created_at,target,category,action,summary,source) VALUES (?,?,?,?,?,?)",
                    (now_str(), rel, "skill", "技能路由", f"切换加载方式为：{label}", "workbench"),
                )
                conn.commit()
            finally:
                conn.close()
            self._send_json({"ok": True, "warnings": warnings})
            return

        if path == "/api/library/import":
            kind = str(body.get("kind", "")).strip()
            item_id = str(body.get("id", "")).strip()
            if kind not in ("mcp", "skill") or not item_id:
                raise ValueError("缺少要收编的类型或标识。")

            conn = get_db()
            try:
                docs, skills = collect_personal_files()
                discovered = library_engine.discover_in_agents(
                    conn, docs, skills, parse_skill_frontmatter, LIBRARY
                )
                amap = library_engine.agent_map()

                if kind == "mcp":
                    found = next((m for m in discovered["mcps"] if m["id"] == item_id), None)
                    if not found:
                        raise ValueError(f"未在本地工具中找到待收编的 MCP：{item_id}")
                    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", item_id).strip("-").lower() or "mcp-server"
                    rel = f"mcp/{slug}.md"
                    dst = safe_repo_path(rel)
                    if dst.exists():
                        raise ValueError(f"{rel} 已存在，请直接编辑该文件。")
                    spec_json = json.dumps(found["sanitized_spec"], ensure_ascii=False, indent=2)
                    md = (
                        f"# {item_id}\n\n"
                        f"> 从本机工具收进来的 MCP 配置，密钥已换成占位符。\n\n"
                        f"- {month_tag()} 在正文中可用 `@` 关联此 MCP；需要给其他工具用时，在工作台设置里点亮对应图标。\n\n"
                        f"```json\n{spec_json}\n```\n"
                    )
                    warn = check_secrets(md)
                    if warn:
                        raise ValueError(warn)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_text(md, encoding="utf-8")
                    record_write(conn, rel, dst, md.encode(), "工具收编", f"从本机工具收编 MCP：{item_id}")
                    for aid in found["agents"]:
                        ag = amap.get(aid)
                        if ag:
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO applied_entries
                                (asset_rel, agent_id, kind, target_path, entry_key, applied_hash, applied_at)
                                VALUES (?, ?, 'mcp', ?, ?, ?, ?)
                                """,
                                (rel, aid, str(ag["mcp_path"]), item_id, sha256_text(md), now_str()),
                            )
                    conn.commit()
                    self._send_json({"ok": True, "rel_path": rel})
                    return

                # kind == "skill"
                found = next((s for s in discovered["skills"] if s["id"] == item_id), None)
                if not found:
                    raise ValueError(f"未在本地工具中找到待收编的技能：{item_id}")
                if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", item_id):
                    raise ValueError(f"技能目录名 {item_id} 不符合规范（需小写字母、数字和短横线）。")
                rel = f"skills/{item_id}/SKILL.md"
                dst_md = safe_repo_path(rel)
                dst_dir = dst_md.parent
                if dst_dir.exists():
                    raise ValueError(f"个人库中已存在 skills/{item_id}。")
                src_dir = Path(found["source_path"])
                shutil.copytree(
                    src_dir,
                    dst_dir,
                    ignore=lambda _d, names: [n for n in names if n in (".DS_Store", "__pycache__")],
                )
                md_bytes = dst_md.read_bytes()
                warn = check_secrets(normalized(md_bytes))
                if warn:
                    shutil.rmtree(dst_dir, ignore_errors=True)
                    raise ValueError(warn)
                record_write(conn, rel, dst_md, md_bytes, "工具收编", f"从本机工具收编技能：{item_id}")
                for aid in found["agents"]:
                    ag = amap.get(aid)
                    if ag:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO applied_entries
                            (asset_rel, agent_id, kind, target_path, entry_key, applied_hash, applied_at)
                            VALUES (?, ?, 'skill', ?, ?, ?, ?)
                            """,
                            (
                                rel,
                                aid,
                                str(ag["skill_dir"] / item_id),
                                item_id,
                                sha256_text(normalized(md_bytes)),
                                now_str(),
                            ),
                        )
                _, fresh_skills = collect_personal_files()
                warnings = library_engine.resync_all_agent_skills(conn, fresh_skills, LIBRARY)
                conn.commit()
                self._send_json({"ok": True, "rel_path": rel, "warnings": warnings})
                return
            finally:
                conn.close()

        if path == "/api/library/env":
            key = str(body.get("key", "")).strip()
            value = body.get("value")
            val_str = None if value is None else str(value).strip()
            library_engine.write_env_var(key, val_str)
            conn = get_db()
            try:
                action_desc = f"已更新本地环境变量 {key}" if val_str else f"已移除本地环境变量 {key}"
                conn.execute(
                    "INSERT INTO activity_logs (created_at,target,category,action,summary,source) VALUES (?,?,?,?,?,?)",
                    (now_str(), ".env", "mcp", "环境变量", action_desc, "workbench"),
                )
                conn.commit()
            finally:
                conn.close()
            self._send_json({"ok": True, "key": key})
            return

        if path == "/api/library/backups/restore":
            bid = int(body.get("id", 0))
            if bid <= 0:
                raise ValueError("无效的备份编号。")
            conn = get_db()
            try:
                restored = library_engine.restore_backup(conn, bid)
                conn.execute(
                    "INSERT INTO activity_logs (created_at,target,category,action,summary,source) VALUES (?,?,?,?,?,?)",
                    (
                        now_str(),
                        restored["target_path"],
                        "system",
                        "恢复备份",
                        f"已将配置文件恢复至备份 #{bid}",
                        "workbench",
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            self._send_json({"ok": True, **restored})
            return

        self.send_error(404, "Not found")


class ReusableTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *args: Any, **kwargs: Any):
        self.write_lock = threading.RLock()
        self.changes: Dict[str, Dict[str, Any]] = {}
        self.fetched: Optional[Dict[str, Any]] = None  # 最近一次拉取的技能，等用户挑选
        super().__init__(*args, **kwargs)


def prepare_library() -> None:
    """首次启动时用空白模板建立个人库。"""
    if not LIBRARY.exists():
        shutil.copytree(PROGRAM_ROOT / "starter", LIBRARY)
    (LIBRARY / "inbox").mkdir(exist_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="TapeData 本地可视化工作台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8787, help="起始监听端口（默认 8787，冲突自动顺延）")
    parser.add_argument("--no-browser", action="store_true", help="启动时不自动打开浏览器")
    args = parser.parse_args()

    prepare_library()
    init_db()
    docs, skills = collect_personal_files()
    sync_external_snapshots(docs, skills)

    httpd = None
    bound_port = args.port
    for candidate in range(args.port, args.port + 20):
        try:
            httpd = ReusableTCPServer((args.host, candidate), WorkbenchHandler)
            bound_port = candidate
            break
        except OSError:
            continue

    if httpd is None:
        raise RuntimeError(f"端口 {args.port}~{args.port + 19} 均被占用，请用 --port 指定空闲端口")

    url = f"http://{args.host}:{bound_port}"
    print(f"TapeData Workbench 已启动：{url}", flush=True)
    print(f"个人库：{LIBRARY}", flush=True)
    print(f"SQLite 日志库：{DB_PATH}", flush=True)
    print("按 Ctrl+C 退出。", flush=True)

    if not args.no_browser:
        webbrowser.open(url)

    with httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n工作台已关闭。")


if __name__ == "__main__":
    main()
