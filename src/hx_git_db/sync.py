"""提交与推送: commit / push, 冲突时 rebase 重试并记录被改写的提交"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from .commit_msg import DEFAULT_COMMIT_MSG
from .gitcmd import _run_git

logger = logging.getLogger("hx-git-db")

MAX_PUSH_RETRIES = 3
RETRY_DELAY = 2.0


class SyncMixin:
    """DataBase 的提交与推送 (标签推送由 TagsMixin 提供 _push_tags)"""

    _repo_dir: str
    _branch: str
    _display_url: str
    _only: bool
    _cloned: bool
    _prefer_local: bool
    _tag_prefix: str | None
    _commit_msg: str
    _changed_files: list[str]
    _renamed: dict[str, str]

    if TYPE_CHECKING:  # 由 DataBase 的其他部分实现

        def _ensure_cloned(self) -> None: ...

        def _head(self) -> str | None: ...

        def _push_tags(self) -> None: ...

        def _new_tags(self) -> list[str]: ...

    def _has_staged_changes(self) -> bool:
        """检查暂存区是否有变更"""
        result = _run_git(
            ["diff", "--cached", "--quiet"],
            cwd=self._repo_dir,
            check=False,
        )
        return result.returncode != 0

    def commit(self, commit_msg: str | None = None) -> str | None:
        """把工作区全部变更提交到本地 (不推送)

        Returns:
            新提交的 sha, 没有变更时返回 None
        """
        self._ensure_cloned()
        _run_git(["add", "-A"], cwd=self._repo_dir)
        if self._head() and not self._has_staged_changes():
            return None
        _run_git(["commit", "-m", commit_msg or self._commit_msg], cwd=self._repo_dir)
        self._commit_msg = DEFAULT_COMMIT_MSG
        return self._head()

    def _ahead(self) -> list[str]:
        """远程分支还没有的本地提交, 最旧的在前"""
        if not self._head():
            return []
        base = f"refs/remotes/origin/{self._branch}"
        has_base = _run_git(["rev-parse", "-q", "--verify", base], cwd=self._repo_dir, check=False)
        spec = "HEAD" if has_base.returncode != 0 else f"{base}..HEAD"
        out = _run_git(["rev-list", "--reverse", spec], cwd=self._repo_dir).stdout
        return out.splitlines()

    def _commit_keys(self, shas: list[str]) -> list[tuple[str, str]]:
        """(sha, 作者时间 + 消息), rebase 前后这个键不变"""
        keys = []
        for sha in shas:
            out = _run_git(["log", "-1", "--format=%ad%x1f%an%x1f%B", sha], cwd=self._repo_dir).stdout
            keys.append((sha, out))
        return keys

    def _record_rewrite(self, before: list[tuple[str, str]], after: list[str]) -> None:
        """记录 rebase 改写的提交: 旧 sha -> 新 sha"""
        pool = self._commit_keys(after)
        for old, key in before:
            for i, (new, k) in enumerate(pool):
                if k == key:
                    self._map(old, new)
                    del pool[i]
                    break

    def _map(self, old: str, new: str) -> None:
        if old == new:
            return
        for k in [k for k, v in self._renamed.items() if v == old] or [old]:
            self._renamed[k] = new
        self._renamed.setdefault(old, new)

    def _has_pending(self) -> bool:
        """是否有需要 push 的东西 (DataFile 变更 / 本地提交 / 新标签)"""
        if self._changed_files:
            return True
        if not self._cloned:
            return False
        return bool(self._ahead() or self._new_tags())

    def push(self, commit_msg: str | None = None) -> str | None:
        """提交并推送变更

        普通模式下, 如果 push 因远程更新而失败, 会自动 pull --rebase 后重试,
        最多重试 MAX_PUSH_RETRIES 次. 被 rebase 改写的本地提交可通过 final_sha() 查到新 sha.
        设置了 tag_prefix 时, 同时推送本次会话新建的、以 tag_prefix 开头的标签;
        标签推送失败不抛出异常, 记录到 warnings.

        Args:
            commit_msg: 提交消息, 为 None 则使用预设消息

        Returns:
            推送后远程分支的 HEAD sha; 没有推送任何提交时返回 None (0.1.0 总是返回 None)

        Raises:
            RuntimeError: 重试耗尽后仍然失败
        """
        if not self._cloned:
            return None

        msg = commit_msg or self._commit_msg

        _run_git(["add", "-A"], cwd=self._repo_dir)
        staged = self._has_staged_changes()

        pushed: str | None = None
        if staged or self._ahead():
            if self._only:
                pushed = self._push_only(msg)
            else:
                pushed = self._push_normal(msg, staged)
            self._commit_msg = DEFAULT_COMMIT_MSG
        else:
            logger.debug("没有变更, 跳过提交")

        self._changed_files.clear()
        self._push_tags()
        return pushed

    def _push_only(self, msg: str) -> str | None:
        """only 模式推送: 创建孤立提交并 push -f"""
        old = self._ahead()
        old_head = self._head()
        _run_git(["checkout", "--orphan", "_hx_git_db_temp"], cwd=self._repo_dir)
        _run_git(["add", "-A"], cwd=self._repo_dir)
        _run_git(["commit", "-m", msg], cwd=self._repo_dir)

        _run_git(
            ["branch", "-D", self._branch],
            cwd=self._repo_dir,
            check=False,
        )
        _run_git(["branch", "-m", self._branch], cwd=self._repo_dir)
        _run_git(["push", "origin", self._branch, "--force"], cwd=self._repo_dir)
        new = self._head()
        if new:
            for sha in [*old, *([old_head] if old_head else [])]:
                self._map(sha, new)
        return new

    def _push_normal(self, msg: str, staged: bool = True) -> str | None:
        """普通模式推送: commit + push, 冲突时自动 rebase 重试"""
        if staged:
            _run_git(["commit", "-m", msg], cwd=self._repo_dir)

        for attempt in range(1, MAX_PUSH_RETRIES + 1):
            result = _run_git(
                ["push", "origin", self._branch],
                cwd=self._repo_dir,
                check=False,
            )
            if result.returncode == 0:
                return self._head()

            logger.warning(
                "push 失败 (第 %d/%d 次), 尝试 rebase 后重试...",
                attempt, MAX_PUSH_RETRIES,
            )

            before = self._commit_keys(self._ahead())
            strategy = ["-X", "theirs"] if self._prefer_local else []
            no_tags = ["--no-tags"] if self._tag_prefix is not None else []
            rebase_result = _run_git(
                ["pull", "--rebase", *strategy, *no_tags, "origin", self._branch],
                cwd=self._repo_dir,
                check=False,
            )

            if rebase_result.returncode == 0:
                self._record_rewrite(before, self._ahead())
            elif self._prefer_local:
                _run_git(["rebase", "--abort"], cwd=self._repo_dir, check=False)
                raise RuntimeError(
                    f"git pull --rebase {self._branch} 失败:\n{rebase_result.stderr.strip()}"
                )
            else:
                logger.error("rebase 出现冲突, 中止 rebase 并重置")
                _run_git(["rebase", "--abort"], cwd=self._repo_dir, check=False)
                _run_git(["reset", "--hard", f"origin/{self._branch}"], cwd=self._repo_dir, check=False)
                _run_git(["add", "-A"], cwd=self._repo_dir)
                if self._has_staged_changes():
                    _run_git(["commit", "-m", msg], cwd=self._repo_dir)
                    new = self._head()
                    for old, _ in before:
                        if new:
                            self._map(old, new)
                else:
                    logger.info("rebase 后无变更, 跳过")
                    return None

            if attempt < MAX_PUSH_RETRIES:
                time.sleep(RETRY_DELAY * attempt)

        raise RuntimeError(
            f"push 到 {self._display_url} ({self._branch}) 在 {MAX_PUSH_RETRIES} 次重试后仍然失败"
        )
