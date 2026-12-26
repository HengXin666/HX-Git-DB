"""标签: 创建 / 列出 / 推送 tag_prefix 下的标签, 提交被改写时移动标签"""

from __future__ import annotations

import logging
import os
import subprocess
from typing import TYPE_CHECKING

from .gitcmd import GIT_TIMEOUT, _run_git

logger = logging.getLogger("hx-git-db")


class TagsMixin:
    """DataBase 的标签接口"""

    _repo_dir: str
    _tag_prefix: str | None
    _cloned: bool
    _known_tags: set[str]
    _renamed: dict[str, str]
    _warnings: list[str]

    if TYPE_CHECKING:  # 由 DataBase 的其他部分实现

        def _ensure_cloned(self) -> None: ...

    def _list_tags(self, prefix: str) -> list[str]:
        out = _run_git(
            ["for-each-ref", "--sort=-refname", "--sort=-creatordate",
             "--format=%(refname:strip=2)", "refs/tags/"],
            cwd=self._repo_dir,
        ).stdout
        return [t for t in out.splitlines() if t.startswith(prefix)]

    def tags(self, prefix: str = "") -> list[str]:
        """本地以 prefix 开头的标签, 创建时间最新的在前 (同时间按名字倒序)"""
        self._ensure_cloned()
        return self._list_tags(prefix)

    def tags_by_commit(self, prefix: str = "") -> dict[str, list[str]]:
        """提交 sha -> 指向它的标签名 (附注标签会解引用到提交)"""
        self._ensure_cloned()
        out = _run_git(
            ["for-each-ref", "--sort=refname",
             "--format=%(refname:strip=2)%09%(objectname)%09%(*objectname)", "refs/tags/"],
            cwd=self._repo_dir,
        ).stdout
        found: dict[str, list[str]] = {}
        for line in out.splitlines():
            name, obj, peeled = (line.split("\t") + ["", ""])[:3]
            if name.startswith(prefix):
                found.setdefault(peeled or obj, []).append(name)
        return found

    def tag(
        self,
        name: str,
        rev: str = "HEAD",
        *,
        message: str | None = None,
        date: str | None = None,
    ) -> None:
        """在 rev 上创建附注标签

        只有名字以 tag_prefix 开头的标签才会在 push() 时推送;
        tag_prefix 为 None 时标签只留在本地.

        Args:
            name: 标签名
            rev: 目标提交, 默认 HEAD
            message: 标签消息, 默认与标签名相同
            date: 标签时间 (GIT_COMMITTER_DATE 格式), 默认当前时间

        Raises:
            RuntimeError: 标签已存在或 rev 不存在
        """
        self._ensure_cloned()
        if self._tag_prefix is None or not name.startswith(self._tag_prefix):
            logger.info("标签 %s 不在 tag_prefix 下, 只保存在本地", name)
        self._make_tag(name, rev, message or name, date)

    def _make_tag(self, name: str, rev: str, message: str, date: str | None, force: bool = False) -> None:
        cmd = ["git", "tag", *(["-f"] if force else []), "-a", name, "-m", message, rev]
        env = {**os.environ, "GIT_COMMITTER_DATE": date} if date else None
        logger.debug("执行: %s (cwd=%s)", " ".join(cmd), self._repo_dir)
        result = subprocess.run(
            cmd, cwd=self._repo_dir, capture_output=True, text=True, env=env,
            timeout=GIT_TIMEOUT, check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git tag {name} 失败:\n{result.stderr.strip()}")

    def _new_tags(self) -> list[str]:
        """本次会话新建且需要推送的标签"""
        if self._tag_prefix is None or not self._cloned:
            return []
        return [t for t in self._list_tags(self._tag_prefix) if t not in self._known_tags]

    def _retarget_tags(self, tags: list[str]) -> None:
        """把指向被改写提交的新标签移到新 sha 上"""
        for name in tags:
            out = _run_git(
                ["for-each-ref", "--format=%(objecttype)%09%(*objectname)%09%(objectname)",
                 f"refs/tags/{name}"],
                cwd=self._repo_dir,
            ).stdout.strip()
            kind, peeled, obj = (out.split("\t") + ["", "", ""])[:3]
            target = peeled or obj
            new = self._renamed.get(target)
            if not new:
                continue
            if kind == "tag":
                fmt = "--format=%(contents)%1f%(creatordate:iso-strict)"
                info = _run_git(["for-each-ref", fmt, f"refs/tags/{name}"], cwd=self._repo_dir).stdout
                message, _, date = info.rstrip("\n").rpartition("\x1f")
                self._make_tag(name, new, message.strip() or name, date or None, force=True)
            else:
                _run_git(["tag", "-f", name, new], cwd=self._repo_dir)

    def _push_tags(self) -> None:
        new = self._new_tags()
        if not new:
            return
        self._retarget_tags(new)
        result = _run_git(
            ["push", "origin", *(f"refs/tags/{t}:refs/tags/{t}" for t in new)],
            cwd=self._repo_dir,
            check=False,
        )
        if result.returncode != 0:
            warning = f"推送标签失败: {result.stderr.strip() or 'push 失败'}"
            logger.warning(warning)
            self._warnings.append(warning)
            return
        self._known_tags |= set(new)
