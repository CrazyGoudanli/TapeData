#!/usr/bin/env python3
"""
TapeData Library 分发与同步引擎（借鉴 Magpie Library / Skill Router 工程设计，零常驻依赖）
- Applied 账本：记录工作台写入各 AI 工具的每一项规则、技能软链与 MCP 节点，修改前自动备份，卸载时仅撤回自有条目。
- Skill Router：支持“直连（Direct）”与“索引路由（Routed）”分级，生成纯静态目录技能，关闭工作台后依然生效。
- MCP 原生分发：从 mcp/*.md 解析脱敏 JSON 配置块，结合本机 .env 注入密钥，按原生格式局部更新 Claude / Codex / Gemini / Cursor 配置。
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

WORKBENCH_DIR = Path(__file__).resolve().parent
PROGRAM_ROOT = WORKBENCH_DIR.parent
# 个人内容与程序分开存放，自成一个仓库。
LIBRARY = Path(os.environ.get("TAPEDATA_LIBRARY") or PROGRAM_ROOT / "library").expanduser().resolve()
ROUTER_BUILD_DIR = WORKBENCH_DIR / ".router"
ENV_FILE = PROGRAM_ROOT / ".env"

DEFAULT_ROUTER_NAME = "tapedata-skills"

SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|token|secret|password|passwd|auth|bearer|credential|private[_-]?key)",
    re.IGNORECASE,
)
SECRET_VALUE_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{12,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9\-._~+/]+=*)"
)
PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

# 工具内置或厂商托管的常见技能名（在“工具中发现”中排除或折叠，避免刷屏干扰）
VENDOR_BUILTIN_SKILLS: Set[str] = {
    "agent-sdk-create-agent",
    "autopilot",
    "canvas",
    "create-hook",
    "create-rule",
    "create-skill",
    "create-statusline",
    "create-subagent",
    "goal",
    "imagegen",
    "loop",
    "match-settings-to-the-task",
    "migrate-to-skills",
    "new-repo",
    "openai-docs",
    "origin",
    "rename-chat",
    "review",
    "review-agent",
    "review-bugbot",
    "review-security",
    "sdk",
    "share",
    "shell",
    "skill-creator",
    "skill-installer",
    "split-to-prs",
    "statusline",
    "update-cli-config",
    "update-cursor-settings",
}
INTERNAL_MCP_NAMES: Set[str] = {"node_repl"}


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def agent_definitions(home: Optional[Path] = None) -> List[Dict[str, Any]]:
    h = home or Path.home()
    defs = [
        {
            "id": "claude",
            "name": "Claude Code",
            "short": "Claude",
            "home_dir": h / ".claude",
            "detect": (h / ".claude").is_dir() or (h / ".claude.json").is_file(),
            "rule_mode": "marker",
            "rule_path": h / ".claude" / "CLAUDE.md",
            "skill_dir": h / ".claude" / "skills",
            "mcp_mode": "claude_json",
            "mcp_path": h / ".claude.json",
        },
        {
            "id": "codex",
            "name": "Codex",
            "short": "Codex",
            "home_dir": h / ".codex",
            "detect": (h / ".codex").is_dir(),
            "rule_mode": "marker",
            "rule_path": h / ".codex" / "AGENTS.md",
            "skill_dir": h / ".codex" / "skills",
            "mcp_mode": "codex_toml",
            "mcp_path": h / ".codex" / "config.toml",
        },
        {
            "id": "gemini",
            "name": "Gemini",
            "short": "Gemini",
            "home_dir": h / ".gemini",
            "detect": (h / ".gemini").is_dir(),
            "rule_mode": "marker",
            "rule_path": h / ".gemini" / "GEMINI.md",
            "skill_dir": h / ".gemini" / "config" / "skills",
            "mcp_mode": "standard_json",
            "mcp_path": h / ".gemini" / "config" / "mcp_config.json",
        },
        {
            "id": "cursor",
            "name": "Cursor",
            "short": "Cursor",
            "home_dir": h / ".cursor",
            "detect": (h / ".cursor").is_dir(),
            "rule_mode": "cursor_mdc",
            "rule_path": h / ".cursor" / "rules",
            "skill_dir": h / ".cursor" / "skills",
            "mcp_mode": "standard_json",
            "mcp_path": h / ".cursor" / "mcp.json",
        },
    ]
    pi = h / ".pi" / "agent"
    defs.append({
        "id": "pi", "name": "Pi Coding Agent", "short": "Pi",
        "home_dir": pi, "detect": pi.is_dir(),
        "rule_mode": "marker", "rule_path": pi / "AGENTS.md",
        "skill_dir": pi / "skills", "mcp_mode": "standard_json",
        "mcp_path": pi / "mcp.json",
    })
    if home is None:
        for entry in defs:
            app = entry["id"]
            commands = ("cursor", "cursor-agent") if app == "cursor" else (app,)
            bundle = {"cursor":"Cursor", "codex":"Codex", "gemini":"Gemini"}.get(app)
            entry["detect"] = any(shutil.which(cmd) or shutil.which(str(h / ".local/bin" / cmd))
                                  for cmd in commands) or bool(bundle and any(
                (folder / (bundle + ".app")).is_dir()
                for folder in (Path("/Applications"), h / "Applications")))
    return defs


def agent_map(home: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    return {a["id"]: a for a in agent_definitions(home)}


def init_library_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS applied_entries (
            asset_rel TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            target_path TEXT NOT NULL,
            entry_key TEXT NOT NULL DEFAULT '',
            applied_hash TEXT NOT NULL DEFAULT '',
            applied_at TEXT NOT NULL,
            PRIMARY KEY (asset_rel, agent_id)
        );

        CREATE TABLE IF NOT EXISTS workbench_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS skill_prefs (
            skill_rel TEXT PRIMARY KEY,
            route_mode TEXT NOT NULL DEFAULT 'routed'
        );

        CREATE TABLE IF NOT EXISTS config_backups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            target_path TEXT NOT NULL,
            reason TEXT NOT NULL,
            existed INTEGER NOT NULL,
            content BLOB
        );
        """
    )
    conn.execute(
        "INSERT OR IGNORE INTO workbench_settings (key, value) VALUES ('skill_router_enabled', '0')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO workbench_settings (key, value) VALUES ('skill_router_name', ?)",
        (DEFAULT_ROUTER_NAME,),
    )
    # 核心复盘技能默认保持直连（Direct），确保随时可直接调用
    conn.execute(
        "INSERT OR IGNORE INTO skill_prefs (skill_rel, route_mode) VALUES ('skills/tapedata-sync/SKILL.md', 'direct')"
    )
    conn.commit()


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute(
        "SELECT value FROM workbench_settings WHERE key = ?", (key,)
    ).fetchone()
    return str(row["value"]) if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO workbench_settings (key, value) VALUES (?, ?)",
        (key, value),
    )


def record_backup(
    conn: sqlite3.Connection, agent_id: str, target_path: Path, reason: str
) -> None:
    existed = 1 if target_path.is_file() else 0
    blob = target_path.read_bytes() if existed else None
    # 若与同一路径最近一次备份内容完全相同，不重复刷快照
    last = conn.execute(
        """
        SELECT existed, content FROM config_backups
        WHERE target_path = ? ORDER BY id DESC LIMIT 1
        """,
        (str(target_path),),
    ).fetchone()
    if last and last["existed"] == existed and last["content"] == blob:
        return
    conn.execute(
        """
        INSERT INTO config_backups (created_at, agent_id, target_path, reason, existed, content)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (now_str(), agent_id, str(target_path), reason[:200], existed, blob),
    )
    # 只保留最近 60 份配置备份，保持 logs.db 轻量
    conn.execute(
        """
        DELETE FROM config_backups
        WHERE id NOT IN (SELECT id FROM config_backups ORDER BY id DESC LIMIT 60)
        """
    )


def list_backups(conn: sqlite3.Connection, limit: int = 30) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, created_at, agent_id, target_path, reason, existed,
                COALESCE(LENGTH(content), 0) AS size
        FROM config_backups
        ORDER BY id DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def restore_backup(
    conn: sqlite3.Connection, backup_id: int, home: Optional[Path] = None
) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM config_backups WHERE id = ?", (backup_id,)
    ).fetchone()
    if not row:
        raise ValueError("找不到该备份记录。")
    target = Path(row["target_path"])
    h = (home or Path.home()).resolve()
    if not target.resolve().is_relative_to(h):
        raise ValueError("备份路径不在当前用户目录下，拒绝恢复。")
    record_backup(conn, row["agent_id"], target, f"恢复备份 #{backup_id} 前自动快照")
    if row["existed"] and row["content"] is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(row["content"])
    elif target.is_file():
        target.unlink()
    conn.commit()
    return {"target_path": str(target), "agent_id": row["agent_id"]}


# ---------------- 本地 .env 环境变量管理（密钥绝不入库） ----------------


def read_env_map(env_path: Optional[Path] = None) -> Dict[str, str]:
    p = env_path or ENV_FILE
    result: Dict[str, str] = {}
    if not p.is_file():
        return result
    for raw_line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
            v = v[1:-1]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            result[k] = v
    return result


def write_env_var(
    key: str, value: Optional[str], env_path: Optional[Path] = None
) -> None:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
        raise ValueError("环境变量名仅支持字母、数字与下划线，且不能以数字开头。")
    p = env_path or ENV_FILE
    lines = (
        p.read_text(encoding="utf-8", errors="ignore").splitlines()
        if p.is_file()
        else ["# TapeData 本地密钥配置（已被 .gitignore 忽略，绝不提交到 Git）"]
    )
    out: List[str] = []
    replaced = False
    for ln in lines:
        stripped = ln.strip()
        check = stripped[7:].strip() if stripped.startswith("export ") else stripped
        if not check.startswith("#") and "=" in check and check.split("=", 1)[0].strip() == key:
            if value is not None and value != "":
                escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
                out.append(f'{key}="{escaped}"')
                replaced = True
            continue
        out.append(ln)

    if value is not None and value != "" and not replaced:
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        out.append(f'{key}="{escaped}"')

    p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


# ---------------- Rules 标记块与 Cursor .mdc 读写 ----------------


# ---------------- 记忆 ----------------
# 每个工具只有一段由工作台生成的内容：每次都带的全文、按需读取的目录、投稿方式。
# 工具里的这段内容本身就是接入状态，不另记账。

BLOCK_START, BLOCK_END = "<!-- TAPEDATA:START -->", "<!-- TAPEDATA:END -->"
BLOCK_RE = re.compile(re.escape(BLOCK_START) + r"(.*?)" + re.escape(BLOCK_END), re.S)
FULL_RE = re.compile(r"^<!-- tapedata: (.+?) -->$", re.M)
INDEX_MARK = "<!-- tapedata-index -->"
PROJECT_DOC = "说明.md"
INDEX_RE = re.compile(r"^- .*`[^`\n]*?(projects/[^/`\n]+/" + re.escape(PROJECT_DOC) + r"|(?:memory|rules)/[^`\n]+\.md)`$", re.M)
FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n+", re.S)


def front_matter(text: str) -> Tuple[Dict[str, str], str]:
    match = FRONT_RE.match(text)
    if not match:
        return {}, text
    pairs = (line.split(":", 1) for line in match[1].splitlines() if ":" in line)
    return {k.strip(): v.strip().strip("\"'") for k, v in pairs}, text[match.end():]


def with_front_matter(text: str, key: str, value: Optional[str]) -> str:
    """只改动一个字段，保留其余字段原样。"""
    match = FRONT_RE.match(text)
    lines = [l for l in (match[1].splitlines() if match else []) if l.split(":", 1)[0].strip() != key]
    if value:
        lines.append(f"{key}: {value}")
    body = text[match.end():] if match else text
    return ("---\n" + "\n".join(lines) + "\n---\n\n" if lines else "") + body


def project_doc(rel: str) -> str:
    """项目里的记忆和技能以文件夹为单位接入，返回代表整个文件夹的说明文件；其他内容返回空。"""
    parts = rel.split("/")
    inside = len(parts) == 3 or (len(parts) == 5 and parts[2] == "skills" and parts[4] == "SKILL.md")
    return f"projects/{parts[1]}/{PROJECT_DOC}" if parts[0] == "projects" and inside else ""


def is_always(rel_path: str, text: str) -> bool:
    """每次都带，还是用到再读。rules/ 里的旧文件默认每次都带，项目记忆只能用到再读。"""
    if project_doc(rel_path):
        return False
    return front_matter(text)[0].get("load", "always" if rel_path.startswith("rules/") else "") == "always"


def short_path(path: Path) -> str:
    home = str(Path.home())
    return "~" + str(path)[len(home):] if str(path).startswith(home + os.sep) else str(path)


def memory_target(agent: Dict[str, Any]) -> Path:
    folder_mode = agent["rule_mode"] == "cursor_mdc"
    return agent["rule_path"] / "tapedata.mdc" if folder_mode else agent["rule_path"]


def read_block(agent: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    target = memory_target(agent)
    text = target.read_text(encoding="utf-8") if target.is_file() else ""
    match = BLOCK_RE.search(text)
    return text, match[1].strip() if match else None


def used_memories(agent: Dict[str, Any]) -> List[str]:
    block = read_block(agent)[1]
    if block is None:
        return []
    full, _, index = block.partition(INDEX_MARK)
    return FULL_RE.findall(full) + INDEX_RE.findall(index)


def render_block(rels: List[str], root: Path) -> str:
    full, index, projects = [], [], []
    for rel in sorted(set(rels)):
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        body = front_matter(text)[1].strip().replace("<!-- TAPEDATA", "<!-- TapeData").replace("<!-- tapedata", "<!-- TapeData")
        if is_always(rel, text):
            # 写进工具后相对链接会失效，换成本机路径。
            def absolute(match):
                linked = (path.parent / match[1]).resolve()
                return f"]({short_path(linked)})" if linked.is_relative_to(root) else match[0]
            full.append(f"<!-- tapedata: {rel} -->\n" + re.sub(r"\]\((?![a-z]+:|[/~#])([^)\s]+)\)", absolute, body))
            continue
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        title = next((line.lstrip("# ") for line in lines if line.startswith("# ")), path.stem)
        note = next((line.lstrip("> ") for line in lines if line.startswith(">")), "").replace("`", "")
        if project_doc(rel):
            projects.append(f"- {path.parent.name}：{note} `{short_path(path)}`")
        else:
            index.append(f"- {title}：{note} `{short_path(path)}`")
    if not full and not index and not projects:
        return ""
    parts = full + [INDEX_MARK]
    if index:
        parts.append("我的个人资料。任务与某一项相关时先读原文，不要猜：\n" + "\n".join(index))
    if projects:
        parts.append("做下面这几类项目时，先读对应的说明，再列出同一文件夹里的其他文件，用得上的也读（开头写着什么时候该读）。"
                     "其中 `skills/*/SKILL.md` 是这类项目的技能，做到对应的事时照着步骤执行。"
                     "无关的任务不用读：\n" + "\n".join(projects))
    parts.append(
        f"发现值得长期保留的偏好、方法或经验时，写一份草稿到 `{short_path(root / 'inbox')}/`，并告诉我一声，我会在工作台确认。"
        "每个主题一个 .md 文件，格式：\n"
        "```\n---\ntitle: 主题\nnote: 什么情况下应该读它\nfrom: 你的名称\n---\n正文\n```\n"
        "补充已有内容时，加一行 `update: memory/文件名.md`，正文只写新增部分。"
        "如果是一套可以照着做的操作步骤，加一行 `type: skill`，title 用小写英文和短横线。"
        + ("只对上面某一类项目有用的，加一行 `project: 文件夹名`。" if projects else "") +
        "不写密钥、单个项目的细节和临时任务。除此之外，未经我同意不要修改个人库。"
    )
    return "\n\n".join(parts)


def write_memories(conn: sqlite3.Connection, agent: Dict[str, Any], rels: List[str], root: Path, reason: str) -> bool:
    target = memory_target(agent)
    text, current = read_block(agent)
    body = render_block(rels, root)
    if body == (current or ""):
        return False
    block = f"{BLOCK_START}\n{body}\n{BLOCK_END}" if body else ""
    if current is not None:
        updated = BLOCK_RE.sub(lambda _: block, text, count=1)
    elif agent["rule_mode"] == "cursor_mdc":
        updated = f"---\ndescription: TapeData 个人记忆\nalwaysApply: true\n---\n\n{block}"
    else:
        updated = text.rstrip() + ("\n\n" if text.strip() else "") + block
    if not body and agent["rule_mode"] == "cursor_mdc":
        updated = ""
    updated = re.sub(r"\n{3,}\Z", "\n", updated).strip() if not body else updated.strip()
    record_backup(conn, agent["id"], target, reason)
    if updated:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(updated + "\n", encoding="utf-8")
    elif target.is_file():
        target.unlink()
    return True


def set_memory(conn: sqlite3.Connection, rel: str, agent: Dict[str, Any], enable: bool, root: Path) -> None:
    rels = [r for r in used_memories(agent) if r != rel] + ([rel] if enable else [])
    write_memories(conn, agent, rels, root, ("接入 " if enable else "断开 ") + rel)


def refresh_memories(conn: sqlite3.Connection, root: Optional[Path] = None) -> None:
    """让已接入的工具跟上个人库的最新内容，例如从其他电脑拉取更新之后。"""
    if not any(((root or LIBRARY) / name).is_dir() for name in ("memory", "rules", "projects")):
        return  # 个人库暂时不在原处时，不要清空工具里的内容。
    for agent in agent_definitions():
        if agent["detect"]:
            rels = used_memories(agent)
            if rels:
                write_memories(conn, agent, rels, root or LIBRARY, "同步最新内容")


# ---------------- Skills 与 Skill Router ----------------


def dir_bytes_signature(folder: Path) -> Dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file() and p.name != ".DS_Store"
    }


def is_our_skill_symlink(link: Path, skill_dir: Path) -> bool:
    if not link.is_symlink():
        return False
    try:
        return link.resolve() == skill_dir.resolve()
    except OSError:
        raw = os.readlink(link)
        return str(skill_dir) in raw


def is_our_router_symlink(link: Path, router_root: Path) -> bool:
    if not link.is_symlink():
        return False
    try:
        return link.resolve().is_relative_to(router_root.resolve())
    except OSError:
        raw = os.readlink(link)
        return str(router_root) in raw


def cleanup_shared_agents_dir(repo_skills_dir: Path, home: Optional[Path] = None) -> None:
    """清理 ~/.agents/skills 中指向 TapeData 的旧全局软链，避免绕过单工具开关或路由索引。"""
    shared = (home or Path.home()) / ".agents" / "skills"
    if not shared.is_dir():
        return
    for item in shared.iterdir():
        if not item.is_symlink():
            continue
        try:
            if item.resolve().is_relative_to(repo_skills_dir.resolve()):
                item.unlink()
        except OSError:
            pass


def build_router_skill_markdown(
    router_name: str, agent_name: str, routed_skills: List[Dict[str, Any]]
) -> str:
    names_preview = "、".join(s["id"] for s in routed_skills[:5])
    if len(routed_skills) > 5:
        names_preview += f" 等 {len(routed_skills)} 项"
    desc = (
        f"TapeData 个人技能按需索引（包含 {names_preview}）。"
        f"当任务涉及这些领域时，先查看本索引并按路径读取对应 SKILL.md 执行。"
    )
    lines = [
        "---",
        f"name: {router_name}",
        f"description: {json.dumps(desc, ensure_ascii=False)}",
        "---",
        "",
        f"# TapeData 按需技能目录（{agent_name}）",
        "",
        "> 本目录由 TapeData Skill Router 生成，用于避免大量低频技能同时常驻系统提示词。遇到匹配场景时，请直接读取下方对应的真实 `SKILL.md` 文件并遵循其步骤。",
        "",
    ]
    for sk in routed_skills:
        lines.extend(
            [
                f"## {sk['name']} (`{sk['id']}`)",
                f"- **适用场景**：{sk['description']}",
                f"- **技能路径**：`{sk['abs_path']}`",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def resync_all_agent_skills(
    conn: sqlite3.Connection,
    skills: List[Dict[str, Any]],
    repo_root: Optional[Path] = None,
    router_build_dir: Optional[Path] = None,
    home: Optional[Path] = None,
) -> List[str]:
    """根据 applied_entries + skill_prefs + skill_router_enabled 同步所有工具的技能目录。"""
    root = repo_root or LIBRARY
    r_dir = router_build_dir or ROUTER_BUILD_DIR
    agents = agent_definitions(home)

    router_on = get_setting(conn, "skill_router_enabled", "0") == "1"
    router_name = get_setting(conn, "skill_router_name", DEFAULT_ROUTER_NAME) or DEFAULT_ROUTER_NAME

    pref_rows = conn.execute("SELECT skill_rel, route_mode FROM skill_prefs").fetchall()
    prefs = {r["skill_rel"]: r["route_mode"] for r in pref_rows}

    app_rows = conn.execute(
        "SELECT asset_rel, agent_id FROM applied_entries WHERE kind = 'skill'"
    ).fetchall()
    enabled_pairs = {(r["asset_rel"], r["agent_id"]) for r in app_rows}

    cleanup_shared_agents_dir(root / "skills", home)

    warnings: List[str] = []
    for agent in agents:
        if not agent["detect"]:
            continue
        sdir: Path = agent["skill_dir"]
        aid = agent["id"]

        agent_skills = [s for s in skills if (s["rel_path"], aid) in enabled_pairs]
        if router_on:
            direct_list = [
                s
                for s in agent_skills
                if prefs.get(s["rel_path"], "direct" if s["id"] == "tapedata-sync" else "routed")
                == "direct"
            ]
            routed_list = [
                s
                for s in agent_skills
                if prefs.get(s["rel_path"], "direct" if s["id"] == "tapedata-sync" else "routed")
                != "direct"
            ]
        else:
            direct_list = list(agent_skills)
            routed_list = []

        if direct_list or routed_list:
            sdir.mkdir(parents=True, exist_ok=True)

        direct_ids = {s["id"] for s in direct_list}

        # 1. 处理每个技能的直连软链
        for sk in skills:
            slug = sk["id"]
            src_folder = root / "skills" / slug
            dst_link = sdir / slug
            if slug in direct_ids:
                if is_our_skill_symlink(dst_link, src_folder):
                    continue
                if dst_link.is_symlink() and not dst_link.exists():
                    dst_link.unlink()
                    dst_link.symlink_to(src_folder)
                elif not dst_link.exists() and not dst_link.is_symlink():
                    dst_link.symlink_to(src_folder)
                elif dst_link.is_dir() and not dst_link.is_symlink():
                    if dir_bytes_signature(dst_link) == dir_bytes_signature(src_folder):
                        shutil.rmtree(dst_link)
                        dst_link.symlink_to(src_folder)
                    else:
                        warnings.append(f"{agent['name']} 中已存在同名不同内容的技能目录：{dst_link}")
                else:
                    warnings.append(f"{agent['name']} 中存在同名技能冲突：{dst_link}")
            else:
                if is_our_skill_symlink(dst_link, src_folder):
                    dst_link.unlink()

        # 2. 清理旧路由软链（如改名或关闭路由后）
        if sdir.is_dir():
            for child in list(sdir.iterdir()):
                if is_our_router_symlink(child, r_dir) and (
                    not routed_list or child.name != router_name
                ):
                    child.unlink()

        # 3. 写入或更新当前工具的路由目录技能
        if routed_list:
            router_dst = sdir / router_name
            if (
                (router_dst.exists() or router_dst.is_symlink())
                and not is_our_router_symlink(router_dst, r_dir)
            ):
                warnings.append(
                    f"{agent['name']} 已存在用户同名技能 {router_name}，未覆盖，已回退为保持原状。"
                )
                continue
            built_folder = r_dir / aid / router_name
            built_folder.mkdir(parents=True, exist_ok=True)
            router_md = build_router_skill_markdown(router_name, agent["name"], routed_list)
            (built_folder / "SKILL.md").write_text(router_md, encoding="utf-8")
            if not is_our_router_symlink(router_dst, r_dir):
                if router_dst.is_symlink():
                    router_dst.unlink()
                router_dst.symlink_to(built_folder)

    return warnings


# ---------------- MCP 解析、TOML/JSON 局部更新 ----------------


def parse_mcp_doc(rel_path: str, text: str) -> Dict[str, Any]:
    """从 mcp/*.md 中提取第一个 ```json 代码块作为 MCP 服务模板。"""
    default_key = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(rel_path).stem).strip("_") or "mcp_server"
    m = re.search(r"```json\s*\n(.*?)\n```", text, re.S | re.I)
    if not m:
        return {
            "configurable": False,
            "server_key": default_key,
            "transport": "",
            "spec": None,
            "placeholders": [],
            "error": "",
        }
    raw_json = m.group(1).strip()
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        return {
            "configurable": False,
            "server_key": default_key,
            "transport": "",
            "spec": None,
            "placeholders": [],
            "error": f"JSON 配置块语法错误：{exc.msg}",
        }

    if not isinstance(parsed, dict):
        return {
            "configurable": False,
            "server_key": default_key,
            "transport": "",
            "spec": None,
            "placeholders": [],
            "error": "JSON 配置块必须是对象。",
        }

    # 兼容 {"mcpServers": {"foo": {...}}} 或 {"name": "foo", "command": ...}
    server_key = default_key
    spec = dict(parsed)
    if "mcpServers" in spec and isinstance(spec["mcpServers"], dict) and spec["mcpServers"]:
        first_k = next(iter(spec["mcpServers"]))
        if isinstance(spec["mcpServers"][first_k], dict):
            server_key = first_k
            spec = dict(spec["mcpServers"][first_k])
    elif isinstance(spec.get("name"), str) and spec["name"].strip():
        server_key = spec.pop("name").strip()

    url = spec.get("url") or spec.get("serverUrl") or ""
    command = spec.get("command") or ""
    if not url and not command:
        return {
            "configurable": False,
            "server_key": server_key,
            "transport": "",
            "spec": None,
            "placeholders": [],
            "error": "JSON 配置块需包含 command（本地进程）或 url（远程 HTTP）。",
        }

    transport = "http" if url else "stdio"
    placeholders = sorted(set(PLACEHOLDER_RE.findall(raw_json)))
    normalized_spec: Dict[str, Any] = {"transport": transport}
    if transport == "stdio":
        normalized_spec["command"] = str(command)
        args = spec.get("args") or []
        if not isinstance(args, list):
            raise ValueError(f"{rel_path} 的 args 必须是数组。")
        normalized_spec["args"] = [str(x) for x in args]
        env = spec.get("env") or {}
        if isinstance(env, dict) and env:
            normalized_spec["env"] = {str(k): str(v) for k, v in env.items()}
    else:
        normalized_spec["url"] = str(url)
        headers = spec.get("headers") or spec.get("http_headers") or {}
        if isinstance(headers, dict) and headers:
            normalized_spec["headers"] = {str(k): str(v) for k, v in headers.items()}

    return {
        "configurable": True,
        "server_key": server_key,
        "transport": transport,
        "spec": normalized_spec,
        "placeholders": placeholders,
        "error": "",
    }


def resolve_placeholders(obj: Any, env_map: Dict[str, str]) -> Tuple[Any, List[str]]:
    missing: Set[str] = set()

    def sub_str(val: str) -> str:
        def repl(match: re.Match) -> str:
            var = match.group(1)
            if var in env_map and env_map[var] != "":
                return env_map[var]
            if os.environ.get(var):
                return os.environ[var]
            missing.add(var)
            return match.group(0)

        return PLACEHOLDER_RE.sub(repl, val)

    def walk(node: Any) -> Any:
        if isinstance(node, str):
            return sub_str(node)
        if isinstance(node, list):
            return [walk(x) for x in node]
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        return node

    resolved = walk(obj)
    return resolved, sorted(missing)


def toml_key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k, ensure_ascii=False)


def toml_val(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(toml_val(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)


def strip_codex_mcp_section(toml_text: str, server_key: str) -> Tuple[str, bool]:
    """仅移除 [mcp_servers.<server_key>] 及其子表，100% 保留其余配置与注释。"""
    tk = toml_key(server_key)
    quoted = json.dumps(server_key, ensure_ascii=False)
    prefixes = {
        f"[mcp_servers.{tk}]",
        f"[mcp_servers.{tk}.",
        f"[mcp_servers.{quoted}]",
        f"[mcp_servers.{quoted}.",
    }

    out: List[str] = []
    skipping = False
    found = False
    for line in toml_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and not stripped.startswith("[["):
            header = stripped.split("#", 1)[0].strip()
            if any(
                header == p or (p.endswith(".") and header.startswith(p))
                for p in prefixes
            ):
                skipping = True
                found = True
                continue
            else:
                skipping = False
        if not skipping:
            out.append(line)

    cleaned = "\n".join(out)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).rstrip()
    return (cleaned + "\n" if cleaned else ""), found


def render_codex_mcp_section(server_key: str, spec: Dict[str, Any]) -> str:
    tk = toml_key(server_key)
    lines = [f"[mcp_servers.{tk}]"]
    if spec["transport"] == "stdio":
        lines.append(f"command = {toml_val(spec['command'])}")
        if spec.get("args"):
            lines.append(f"args = {toml_val(spec['args'])}")
        if spec.get("env"):
            lines.append("")
            lines.append(f"[mcp_servers.{tk}.env]")
            for ek, ev in spec["env"].items():
                lines.append(f"{toml_key(ek)} = {toml_val(ev)}")
    else:
        lines.append(f"url = {toml_val(spec['url'])}")
        if spec.get("headers"):
            lines.append("")
            lines.append(f"[mcp_servers.{tk}.http_headers]")
            for hk, hv in spec["headers"].items():
                lines.append(f"{toml_key(hk)} = {toml_val(hv)}")
    return "\n".join(lines)


def has_codex_mcp_server(toml_text: str, server_key: str) -> bool:
    _, found = strip_codex_mcp_section(toml_text, server_key)
    return found


def parse_codex_mcp_servers(toml_text: str) -> Dict[str, Dict[str, Any]]:
    """轻量读取 config.toml 中的 [mcp_servers.<name>] 列表（供状态检测与工具发现使用）。"""
    servers: Dict[str, Dict[str, Any]] = {}
    cur_server: Optional[str] = None
    cur_sub: Optional[str] = None

    header_re = re.compile(
        r'^\[mcp_servers\.(?:"([^"]+)"|([A-Za-z0-9_-]+))(?:\.([A-Za-z0-9_-]+))?\]'
    )
    for raw_ln in toml_text.splitlines():
        s = raw_ln.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("["):
            m = header_re.match(s)
            if m:
                cur_server = m.group(1) or m.group(2)
                cur_sub = m.group(3)
                servers.setdefault(cur_server, {})
            else:
                cur_server = None
                cur_sub = None
            continue
        if cur_server and "=" in s:
            k, v = s.split("=", 1)
            k = k.strip().strip('"')
            v = v.strip()
            try:
                parsed_v = json.loads(v)
            except Exception:
                parsed_v = v.strip("'\"")
            if cur_sub:
                sub_d = servers[cur_server].setdefault(cur_sub, {})
                if isinstance(sub_d, dict):
                    sub_d[k] = parsed_v
            else:
                servers[cur_server][k] = parsed_v
    return servers


def inspect_mcp_on_agent(server_key: str, agent: Dict[str, Any]) -> Dict[str, Any]:
    target: Path = agent["mcp_path"]
    if not target.is_file():
        return {"mounted": False, "status": "未挂载", "path": str(target)}
    try:
        raw = target.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return {"mounted": False, "status": "无法读取", "path": str(target)}
    if not raw:
        return {"mounted": False, "status": "未挂载", "path": str(target)}

    if agent["mcp_mode"] == "codex_toml":
        present = has_codex_mcp_server(raw, server_key)
    else:
        try:
            obj = json.loads(raw)
            servers = obj.get("mcpServers") if isinstance(obj, dict) else None
            present = isinstance(servers, dict) and server_key in servers
        except Exception:
            return {"mounted": False, "status": "格式异常", "path": str(target)}

    return {
        "mounted": present,
        "in_sync": present,
        "status": "已挂载" if present else "未挂载",
        "path": str(target),
    }


def set_mcp_on_agent(
    conn: sqlite3.Connection,
    rel_path: str,
    mcp_info: Dict[str, Any],
    agent: Dict[str, Any],
    enable: bool,
    env_path: Optional[Path] = None,
) -> str:
    if not mcp_info.get("configurable") or not mcp_info.get("spec"):
        raise ValueError(mcp_info.get("error") or "该 MCP 文档尚未包含可分发的 JSON 配置块。")

    server_key = mcp_info["server_key"]
    target: Path = agent["mcp_path"]

    if enable:
        env_map = read_env_map(env_path)
        resolved_spec, missing_vars = resolve_placeholders(mcp_info["spec"], env_map)
        if missing_vars:
            raise ValueError(
                f"缺少本地环境变量：{', '.join(missing_vars)}。请先在「本地变量 .env」中填入对应密钥。"
            )

        record_backup(conn, agent["id"], target, f"下发 MCP {server_key}")
        target.parent.mkdir(parents=True, exist_ok=True)

        if agent["mcp_mode"] == "codex_toml":
            existing = target.read_text(encoding="utf-8") if target.is_file() else ""
            stripped, _ = strip_codex_mcp_section(existing, server_key)
            section = render_codex_mcp_section(server_key, resolved_spec)
            sep = "\n" if stripped else ""
            target.write_text(stripped + sep + section + "\n", encoding="utf-8")
        else:
            raw = target.read_text(encoding="utf-8").strip() if target.is_file() else ""
            obj = json.loads(raw) if raw else {}
            if not isinstance(obj, dict):
                raise ValueError(f"{target} 顶层不是 JSON 对象，已停止写入。")
            servers = obj.setdefault("mcpServers", {})
            if not isinstance(servers, dict):
                raise ValueError(f"{target} 的 mcpServers 字段格式异常。")

            if resolved_spec["transport"] == "stdio":
                entry: Dict[str, Any] = {}
                if agent["mcp_mode"] == "claude_json":
                    entry["type"] = "stdio"
                entry["command"] = resolved_spec["command"]
                entry["args"] = resolved_spec.get("args", [])
                if resolved_spec.get("env"):
                    entry["env"] = resolved_spec["env"]
            else:
                entry = {}
                if agent["mcp_mode"] == "claude_json":
                    entry["type"] = "http"
                entry["url"] = resolved_spec["url"]
                if resolved_spec.get("headers"):
                    entry["headers"] = resolved_spec["headers"]

            servers[server_key] = entry
            target.write_text(
                json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )

        conn.execute(
            """
            INSERT OR REPLACE INTO applied_entries
            (asset_rel, agent_id, kind, target_path, entry_key, applied_hash, applied_at)
            VALUES (?, ?, 'mcp', ?, ?, ?, ?)
            """,
            (
                rel_path,
                agent["id"],
                str(target),
                server_key,
                sha256_bytes(json.dumps(mcp_info["spec"], sort_keys=True).encode()),
                now_str(),
            ),
        )
    else:
        row = conn.execute(
            "SELECT entry_key FROM applied_entries WHERE asset_rel = ? AND agent_id = ?",
            (rel_path, agent["id"]),
        ).fetchone()
        key_to_remove = row["entry_key"] if row and row["entry_key"] else server_key

        if target.is_file():
            if agent["mcp_mode"] == "codex_toml":
                existing = target.read_text(encoding="utf-8")
                stripped, found = strip_codex_mcp_section(existing, key_to_remove)
                if found:
                    record_backup(conn, agent["id"], target, f"移除 MCP {key_to_remove}")
                    target.write_text(stripped, encoding="utf-8")
            else:
                raw = target.read_text(encoding="utf-8").strip()
                if raw:
                    obj = json.loads(raw)
                    servers = obj.get("mcpServers") if isinstance(obj, dict) else None
                    if isinstance(servers, dict) and key_to_remove in servers:
                        record_backup(conn, agent["id"], target, f"移除 MCP {key_to_remove}")
                        del servers[key_to_remove]
                        target.write_text(
                            json.dumps(obj, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8",
                        )

        conn.execute(
            "DELETE FROM applied_entries WHERE asset_rel = ? AND agent_id = ?",
            (rel_path, agent["id"]),
        )
    return str(target)


# ---------------- 启动自检收编（Reconcile）与“工具中发现” ----------------


def reconcile_existing_mounts(
    conn: sqlite3.Connection,
    docs: List[Dict[str, Any]],
    skills: List[Dict[str, Any]],
    repo_root: Optional[Path] = None,
    home: Optional[Path] = None,
) -> None:
    """将磁盘上已存在的 TapeData 技能软链自动纳入 applied_entries 账本。"""
    root = repo_root or LIBRARY
    agents = [a for a in agent_definitions(home) if a["detect"]]

    for sk in skills:
        conn.execute(
            "INSERT OR IGNORE INTO skill_prefs (skill_rel, route_mode) VALUES (?, ?)",
            (sk["rel_path"], "direct" if sk["id"] == "tapedata-sync" else "routed"),
        )
        src_folder = root / "skills" / sk["id"]
        for ag in agents:
            link = ag["skill_dir"] / sk["id"]
            if is_our_skill_symlink(link, src_folder):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO applied_entries
                    (asset_rel, agent_id, kind, target_path, entry_key, applied_hash, applied_at)
                    VALUES (?, ?, 'skill', ?, ?, ?, ?)
                    """,
                    (
                        sk["rel_path"],
                        ag["id"],
                        str(link),
                        sk["id"],
                        sk["sha256"],
                        now_str(),
                    ),
                )
    conn.commit()


def sanitize_discovered_mcp(server_key: str, raw_entry: Dict[str, Any]) -> Dict[str, Any]:
    """将工具中发现的 MCP 配置脱敏为可安全存入 mcp/*.md 的标准 JSON 结构。"""
    prefix = re.sub(r"[^A-Za-z0-9]+", "_", server_key).upper().strip("_") or "MCP"
    url = raw_entry.get("url") or raw_entry.get("serverUrl")
    out: Dict[str, Any] = {"name": server_key}

    def clean_map(d: Dict[str, Any]) -> Dict[str, str]:
        res: Dict[str, str] = {}
        for k, v in d.items():
            sv = str(v)
            if SECRET_KEY_RE.search(str(k)) or SECRET_VALUE_RE.search(sv):
                var = re.sub(r"[^A-Za-z0-9]+", "_", f"{prefix}_{k}").upper().strip("_")
                res[str(k)] = f"${{{var}}}"
            else:
                res[str(k)] = sv
        return res

    if url:
        out["transport"] = "http"
        out["url"] = SECRET_VALUE_RE.sub(f"${{{prefix}_TOKEN}}", str(url))
        headers = raw_entry.get("headers") or raw_entry.get("http_headers")
        if isinstance(headers, dict) and headers:
            out["headers"] = clean_map(headers)
    else:
        out["transport"] = "stdio"
        out["command"] = str(raw_entry.get("command", ""))
        args = raw_entry.get("args") or []
        out["args"] = [str(a) for a in args] if isinstance(args, list) else []
        env = raw_entry.get("env")
        if isinstance(env, dict) and env:
            out["env"] = clean_map(env)
    return out


def discover_in_agents(
    conn: sqlite3.Connection,
    docs: List[Dict[str, Any]],
    skills: List[Dict[str, Any]],
    parse_frontmatter: Callable[[str, str], Tuple[str, str]],
    repo_root: Optional[Path] = None,
    router_build_dir: Optional[Path] = None,
    home: Optional[Path] = None,
) -> Dict[str, Any]:
    """扫描本机各工具中尚未纳入 TapeData 的自定义技能与 MCP 服务（对厂商包智能折叠）。"""
    root = repo_root or LIBRARY
    r_dir = router_build_dir or ROUTER_BUILD_DIR
    agents = [a for a in agent_definitions(home) if a["detect"]]

    known_skill_ids = {s["id"] for s in skills}
    router_name = get_setting(conn, "skill_router_name", DEFAULT_ROUTER_NAME) or DEFAULT_ROUTER_NAME

    known_mcp_keys: Set[str] = set()
    for d in docs:
        if d["category"] == "mcp":
            txt = (root / d["rel_path"]).read_text(encoding="utf-8", errors="ignore")
            info = parse_mcp_doc(d["rel_path"], txt)
            known_mcp_keys.add(info["server_key"])
            known_mcp_keys.add(Path(d["rel_path"]).stem)

    found_skills: Dict[str, Dict[str, Any]] = {}
    vendor_packs: Dict[str, Set[str]] = {}

    for ag in agents:
        sdir: Path = ag["skill_dir"]
        if not sdir.is_dir():
            continue
        for sub in sorted(sdir.iterdir()):
            if sub.name.startswith((".", "_")) or sub.name in known_skill_ids:
                continue
            if sub.name == router_name or is_our_router_symlink(sub, r_dir):
                continue
            if sub.name in VENDOR_BUILTIN_SKILLS:
                continue
            if sub.name.startswith("chatcut-"):
                vendor_packs.setdefault("ChatCut 客户端托管技能", set()).add(sub.name)
                continue
            sk_md = sub / "SKILL.md"
            if not sk_md.is_file():
                continue
            if sub.name not in found_skills:
                txt = sk_md.read_text(encoding="utf-8", errors="ignore")
                nm, desc = parse_frontmatter(txt, sub.name)
                found_skills[sub.name] = {
                    "kind": "skill",
                    "id": sub.name,
                    "name": nm,
                    "description": desc,
                    "source_path": str(sub.resolve()),
                    "agents": [],
                }
            found_skills[sub.name]["agents"].append(ag["id"])

    found_mcps: Dict[str, Dict[str, Any]] = {}
    for ag in agents:
        mp: Path = ag["mcp_path"]
        if not mp.is_file():
            continue
        raw = mp.read_text(encoding="utf-8", errors="ignore").strip()
        if not raw:
            continue
        entries: Dict[str, Any] = {}
        if ag["mcp_mode"] == "codex_toml":
            entries = parse_codex_mcp_servers(raw)
        else:
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict) and isinstance(obj.get("mcpServers"), dict):
                    entries = obj["mcpServers"]
            except Exception:
                entries = {}

        for skey, val in entries.items():
            if skey in INTERNAL_MCP_NAMES or skey in known_mcp_keys:
                continue
            if not isinstance(val, dict):
                continue
            if skey not in found_mcps:
                sanitized = sanitize_discovered_mcp(skey, val)
                cmd_or_url = sanitized.get("url") or sanitized.get("command") or ""
                found_mcps[skey] = {
                    "kind": "mcp",
                    "id": skey,
                    "name": skey,
                    "description": f"{sanitized['transport'].upper()} · {Path(cmd_or_url).name if sanitized['transport']=='stdio' else cmd_or_url}",
                    "sanitized_spec": sanitized,
                    "agents": [],
                }
            found_mcps[skey]["agents"].append(ag["id"])

    return {
        "skills": list(found_skills.values()),
        "mcps": list(found_mcps.values()),
        "vendor_packs": [
            {"label": k, "count": len(v)} for k, v in sorted(vendor_packs.items())
        ],
    }


def build_library_state(
    conn: sqlite3.Connection,
    docs: List[Dict[str, Any]],
    skills: List[Dict[str, Any]],
    parse_frontmatter: Callable[[str, str], Tuple[str, str]],
    repo_root: Optional[Path] = None,
    router_build_dir: Optional[Path] = None,
    env_path: Optional[Path] = None,
    home: Optional[Path] = None,
) -> Dict[str, Any]:
    """构建工作台 Library 视图与详情面板所需的完整分发状态。"""
    root = repo_root or LIBRARY
    r_dir = router_build_dir or ROUTER_BUILD_DIR
    all_agents = agent_definitions(home)
    agents_out = [
        {
            "id": a["id"],
            "name": a["name"],
            "short": a["short"],
            "installed": a["detect"],
            "rule_path": str(a["rule_path"]),
            "skill_dir": str(a["skill_dir"]),
            "mcp_path": str(a["mcp_path"]),
        }
        for a in all_agents
    ]
    installed_agents = [a for a in all_agents if a["detect"]]

    router_on = get_setting(conn, "skill_router_enabled", "0") == "1"
    router_name = get_setting(conn, "skill_router_name", DEFAULT_ROUTER_NAME) or DEFAULT_ROUTER_NAME

    pref_rows = conn.execute("SELECT skill_rel, route_mode FROM skill_prefs").fetchall()
    prefs = {r["skill_rel"]: r["route_mode"] for r in pref_rows}

    app_rows = conn.execute("SELECT * FROM applied_entries").fetchall()
    applied_by_pair = {(r["asset_rel"], r["agent_id"]): dict(r) for r in app_rows}

    env_map = read_env_map(env_path)
    all_referenced_vars: Set[str] = set()

    asset_states: Dict[str, Dict[str, Any]] = {}

    # 1. 记忆状态：直接读取工具里的内容
    using = {a["id"]: set(used_memories(a)) for a in installed_agents}
    for doc in docs:
        rel = doc["rel_path"]
        if doc["category"] not in ("rule", "memory") and not project_doc(rel):
            continue
        key = project_doc(rel) or rel
        asset_states[rel] = {"kind": "memory", "agents": [
            {
                "agent_id": ag["id"], "name": ag["name"], "short": ag["short"],
                "mounted": key in using[ag["id"]], "in_sync": True,
                "status": "已生效" if key in using[ag["id"]] else "未挂载",
                "path": str(memory_target(ag)), "owned": key in using[ag["id"]],
            }
            for ag in installed_agents
        ]}

    # 2. Skills 状态
    routed_total = 0
    direct_total = 0
    for sk in skills:
        rel = sk["rel_path"]
        mode = prefs.get(rel, "direct" if sk["id"] == "tapedata-sync" else "routed")
        if mode == "direct":
            direct_total += 1
        else:
            routed_total += 1
        src_folder = root / "skills" / sk["id"]
        per_agent = []
        for ag in installed_agents:
            aid = ag["id"]
            owned = (rel, aid) in applied_by_pair
            direct_link = ag["skill_dir"] / sk["id"]
            router_link = ag["skill_dir"] / router_name
            if router_on and mode != "direct":
                mounted = owned and is_our_router_symlink(router_link, r_dir)
                status = "索引路由" if mounted else ("待同步" if owned else "未挂载")
                t_path = str(router_link / "SKILL.md")
            else:
                mounted = is_our_skill_symlink(direct_link, src_folder)
                conflict = (direct_link.exists() or direct_link.is_symlink()) and not mounted
                status = "直连生效" if mounted else ("同名冲突" if conflict else "未挂载")
                t_path = str(direct_link / "SKILL.md")
            per_agent.append(
                {
                    "agent_id": aid,
                    "name": ag["name"],
                    "short": ag["short"],
                    "mounted": mounted,
                    "in_sync": mounted,
                    "status": status,
                    "path": t_path,
                    "owned": owned,
                }
            )
        asset_states[rel] = {
            "kind": "skill",
            "route_mode": mode,
            "effective_mode": mode if router_on else "direct",
            "agents": per_agent,
        }

    # 3. MCP 状态
    for doc in docs:
        if doc["category"] != "mcp":
            continue
        rel = doc["rel_path"]
        txt = (root / rel).read_text(encoding="utf-8", errors="ignore")
        mcp_info = parse_mcp_doc(rel, txt)
        req_vars = []
        for v in mcp_info["placeholders"]:
            all_referenced_vars.add(v)
            is_set = bool(env_map.get(v) or os.environ.get(v))
            req_vars.append({"name": v, "is_set": is_set})
        per_agent = []
        for ag in installed_agents:
            st = (
                inspect_mcp_on_agent(mcp_info["server_key"], ag)
                if mcp_info["configurable"]
                else {"mounted": False, "in_sync": False, "status": "仅说明", "path": str(ag["mcp_path"])}
            )
            per_agent.append(
                {
                    "agent_id": ag["id"],
                    "name": ag["name"],
                    "short": ag["short"],
                    "mounted": st["mounted"],
                    "in_sync": st.get("in_sync", False),
                    "status": st["status"],
                    "path": st["path"],
                    "owned": (rel, ag["id"]) in applied_by_pair,
                }
            )
        asset_states[rel] = {
            "kind": "mcp",
            "configurable": mcp_info["configurable"],
            "server_key": mcp_info["server_key"],
            "transport": mcp_info["transport"],
            "error": mcp_info["error"],
            "required_vars": req_vars,
            "agents": per_agent,
        }

    # 4. 本地 .env 摘要（绝不返回真实密钥明文）
    env_keys = sorted(set(env_map.keys()) | all_referenced_vars)
    env_summary = [
        {
            "name": k,
            "in_dotenv": k in env_map and bool(env_map[k]),
            "in_environ": bool(os.environ.get(k)),
            "length": len(env_map.get(k, "")),
            "referenced": k in all_referenced_vars,
        }
        for k in env_keys
    ]

    discovered = discover_in_agents(
        conn, docs, skills, parse_frontmatter, root, r_dir, home
    )

    total_skills = len(skills)
    saved_pct = (
        round((routed_total / total_skills) * 100)
        if router_on and total_skills > 0 and routed_total > 0
        else 0
    )

    return {
        "agents": agents_out,
        "router": {
            "enabled": router_on,
            "name": router_name,
            "total_skills": total_skills,
            "routed_skills": routed_total if router_on else 0,
            "direct_skills": direct_total if router_on else total_skills,
            "saved_pct": saved_pct,
        },
        "assets": asset_states,
        "discovered": discovered,
        "env_vars": env_summary,
        "backups_count": conn.execute("SELECT COUNT(*) AS c FROM config_backups").fetchone()["c"],
    }
