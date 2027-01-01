"""从 Git 仓库网址里找出技能，放到临时目录等用户挑选。不运行仓库里的任何内容。"""
import os
import re
import shutil
import tempfile
import urllib.parse
from pathlib import Path, PurePosixPath

import intake

MAX_FILES, MAX_BYTES = 2000, 50 * 1024 * 1024
TEXT = {".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv", ".html", ".css", ".xml", ".xsd", ".svg"}
SCRIPTS = {".py", ".sh", ".js", ".ts", ".mjs", ".rb", ".pl", ".ps1", ".bash", ".zsh", ".command", ".bat"}
# 只允许网络协议，不弹出登录窗口，不触发用户或仓库的钩子。
ENV = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_LFS_SKIP_SMUDGE": "1",
       "GIT_LITERAL_PATHSPECS": "1", "GIT_ALLOW_PROTOCOL": "https:ssh"}


def parse_url(text):
    """返回 (仓库地址, 分支和路径的各段)。支持仓库主页、目录页、文件页和 owner/repo 简写。"""
    text = str(text or "").strip()
    if re.fullmatch(r"[\w.-]+/[\w.-]+", text) and not text.startswith((".", "-")):
        text = "https://github.com/" + text
    if re.match(r"(www\.)?github\.com/", text):
        text = "https://" + text
    url = urllib.parse.urlsplit(text)
    parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
    if url.scheme != "https" or not url.hostname or url.username or url.password or re.search(r"[\s\x00-\x1f]", text):
        raise ValueError("请粘贴以 https:// 开头的仓库网址")
    if any(p in (".", "..") for p in parts):
        raise ValueError("网址里的路径无效")
    host = url.hostname.removeprefix("www.")
    tail = []
    if host == "raw.githubusercontent.com" and len(parts) > 3:
        host, parts, tail = "github.com", parts[:2], parts[2:]
        if tail[:2] == ["refs", "heads"]:
            tail = tail[2:]
    elif host == "github.com":
        tail = parts[3:] if len(parts) > 3 and parts[2] in ("tree", "blob") else []
        parts = parts[:2]
    else:
        # GitLab 等站点用 /-/tree/ 分隔。
        for mark in (["-", "tree"], ["-", "blob"]):
            at = next((i for i in range(len(parts)) if parts[i:i + 2] == mark), None)
            if at is not None:
                parts, tail = parts[:at], parts[at + 2:]
    if len(parts) < 2:
        raise ValueError("请粘贴具体的仓库网址，例如 https://github.com/用户名/仓库名")
    netloc = host + (f":{url.port}" if url.port else "")
    return f"https://{netloc}/" + "/".join(urllib.parse.quote(p) for p in parts), tail


def git(folder, *args, data="", timeout=90, gone=lambda: False):
    command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.symlinks=false", "-c", "core.fsmonitor=false", *args]
    code, output = intake.run(command, folder, data, timeout, gone, ENV)
    if code:
        raise ValueError("拉取失败，请检查网址和网络。私有仓库需要先在本机登录 Git 账号")
    return output.decode("utf-8", errors="replace")


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:64].strip("-")


def fetch(text, existing, parse_frontmatter, check, gone=lambda: False):
    """返回 (临时目录, 技能列表)。临时目录由调用方保留到用户选完。"""
    if not shutil.which("git"):
        raise ValueError("需要先安装 Git")
    url, tail = parse_url(text)
    temp = tempfile.TemporaryDirectory(prefix="tapedata-")
    root = Path(temp.name).resolve()
    try:
        git(root, "init", "-q", gone=gone)
        git(root, "remote", "add", "origin", url, gone=gone)
        ref, prefix = "HEAD", ""
        if tail:
            ref, prefix = tail[0], "/".join(tail[1:])
            if len(tail) > 1:  # 分支名里可能有斜线，以远端实际存在的为准。
                names = {line.split("\t")[1].split("/", 2)[2]
                         for line in git(root, "ls-remote", "--heads", "--tags", "origin", gone=gone).splitlines() if "\t" in line}
                for n in range(len(tail), 0, -1):
                    if "/".join(tail[:n]) in names:
                        ref, prefix = "/".join(tail[:n]), "/".join(tail[n:])
                        break
            if ref.startswith("-") or ":" in ref:
                raise ValueError("网址里的分支名无效")
        # 先只取目录，再取技能所在文件夹的内容，大仓库也不用整个下载。
        git(root, "fetch", "-q", "--depth=1", "--no-tags", "--filter=blob:none", "origin", ref, gone=gone)
        commit = git(root, "rev-parse", "FETCH_HEAD", gone=gone).strip()
        entries = {}
        for row in git(root, "ls-tree", "-r", "-z", commit, gone=gone).split("\0"):
            meta, _, path = row.partition("\t")
            if path and meta.startswith("100") and ".git" not in path.lower().split("/"):  # 跳过软链和子模块
                entries[path] = meta.split()[2]
        if prefix.endswith("SKILL.md"):
            prefix = str(PurePosixPath(prefix).parent).lstrip(".")
        inside = lambda path, folder: not folder or path.startswith(folder + "/")
        folders = [str(PurePosixPath(p).parent) for p in entries if PurePosixPath(p).name == "SKILL.md" and inside(p, prefix)]
        folders = ["" if f == "." else f for f in folders]
        if not folders:
            raise ValueError("这个网址里没有找到技能。技能文件夹里应该有一个 SKILL.md")
        groups = {f: [p for p in entries if inside(p, f)] for f in folders}
        wanted = sorted({p for paths in groups.values() for p in paths})
        if len(wanted) > MAX_FILES:
            raise ValueError(f"技能文件超过 {MAX_FILES} 个，请打开其中一个技能的文件夹，粘贴那一页的网址")
        try:  # 一次取回全部内容，否则 git 会逐个文件联网。
            git(root, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "--no-tags", "--no-write-fetch-head",
                "--filter=blob:none", "--stdin", "origin", data="\n".join(sorted({entries[p] for p in wanted})) + "\n",
                timeout=180, gone=gone)
        except ValueError:
            if gone():
                raise
        git(root, "checkout", "-q", commit, "--pathspec-from-file=-", "--pathspec-file-nul",
            data="\0".join(wanted), timeout=180, gone=gone)
        if sum((root / p).stat().st_size for p in wanted) > MAX_BYTES:
            raise ValueError("技能文件合计超过 50 MB，请粘贴单个技能文件夹的网址")

        found, seen = [], {}
        repo = slug(url.rsplit("/", 1)[1].removesuffix(".git"))
        for folder in sorted(folders, key=lambda f: (any(p.startswith(".") for p in f.split("/")), f)):
            text = (root / folder / "SKILL.md").read_text(encoding="utf-8", errors="replace")
            name, note = parse_frontmatter(text, PurePosixPath(folder).name or repo)
            ident = slug(name) or slug(PurePosixPath(folder).name) or repo
            if text in seen.get(ident, []):
                continue  # 同一个技能给不同工具各放了一份
            seen.setdefault(ident, []).append(text)
            if len(seen[ident]) > 1:
                ident += f"-{len(seen[ident])}"
            files = [p[len(folder) + 1:] if folder else p for p in groups[folder]]
            problem = ("库里已有同名技能" if ident in existing else
                       next((w for w in (check((root / p).read_text(encoding="utf-8", errors="replace"))
                                         for p in groups[folder] if PurePosixPath(p).suffix in TEXT | SCRIPTS) if w), ""))
            found.append({"id": ident, "note": note, "folder": folder, "files": files, "text": text[:60000],
                          "scripts": [f for f in files if PurePosixPath(f).suffix.lower() in SCRIPTS
                                      or os.access(root / folder / f, os.X_OK)], "problem": problem})
        return temp, url, found
    except BaseException:
        temp.cleanup()
        raise


def copy_to(root, skill, target):
    for name in skill["files"]:
        place = target / name
        place.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / skill["folder"] / name, place, follow_symlinks=False)
