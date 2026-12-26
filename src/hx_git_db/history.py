"""历史读取: head / rev_parse / read_at / ls_files / export / log"""

from __future__ import annotations

import logging
import os
import subprocess
import tarfile
from collections.abc import Iterable
from typing import TYPE_CHECKING

from .gitcmd import GIT_TIMEOUT, _run_git, _run_git_bytes
from .log_entry import LogEntry

logger = logging.getLogger("hx-git-db")


class HistoryMixin:
    """DataBase 的只读历史接口 (需要 _repo_dir 与 _ensure_cloned)"""

    _repo_dir: str

    if TYPE_CHECKING:  # 由 DataBase 的其他部分实现

        def _ensure_cloned(self) -> None: ...

    def git(self, *args: str) -> str:
        """在本地仓库中执行任意 git 命令, 返回去掉首尾空白的 stdout

        Raises:
            RuntimeError: git 命令执行失败
        """
        self._ensure_cloned()
        return _run_git(list(args), cwd=self._repo_dir).stdout.strip()

    def head(self) -> str | None:
        """当前 HEAD 提交的 sha, 分支还没有提交时返回 None"""
        self._ensure_cloned()
        return self._head()

    def _head(self) -> str | None:
        result = _run_git(["rev-parse", "--verify", "-q", "HEAD"], cwd=self._repo_dir, check=False)
        return result.stdout.strip() or None

    def rev_parse(self, rev: str) -> str | None:
        """将 rev (sha / 标签 / HEAD~1 等) 解析为提交 sha, 不存在时返回 None"""
        self._ensure_cloned()
        result = _run_git(
            ["rev-parse", "--verify", "-q", f"{rev}^{{commit}}"],
            cwd=self._repo_dir,
            check=False,
        )
        return result.stdout.strip() or None if result.returncode == 0 else None

    def read_at(self, rev: str, path: str) -> bytes | None:
        """读取文件在 rev 时的内容

        partial 模式下只下载这一个文件.

        Returns:
            文件字节, rev 或文件不存在时返回 None
        """
        self._ensure_cloned()
        result = _run_git_bytes(["cat-file", "blob", f"{rev}:{path}"], cwd=self._repo_dir)
        return None if result.returncode != 0 else result.stdout

    def ls_files(self, rev: str = "HEAD") -> list[str]:
        """rev 时的全部文件路径 (只读目录树, partial 模式下不下载文件内容)"""
        self._ensure_cloned()
        out = _run_git(
            ["ls-tree", "-r", "--name-only", "--full-tree", rev],
            cwd=self._repo_dir,
        ).stdout
        return out.splitlines()

    def export(self, rev: str, dest: str | os.PathLike[str]) -> None:
        """将 rev 时的整棵目录树写入 dest (不存在则创建)

        使用 `git archive`, partial 模式下按需下载文件内容.

        Raises:
            RuntimeError: rev 不存在或导出失败
        """
        self._ensure_cloned()
        os.makedirs(dest, exist_ok=True)
        cmd = ["git", "archive", "--format=tar", rev]
        logger.debug("执行: %s (cwd=%s)", " ".join(cmd), self._repo_dir)
        proc = subprocess.Popen(
            cmd, cwd=self._repo_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        assert proc.stdout is not None and proc.stderr is not None
        tar_error: tarfile.TarError | None = None
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
                tf.extractall(dest, filter="data")
        except tarfile.TarError as e:
            tar_error = e
        finally:
            proc.stdout.close()
            try:
                stderr = proc.stderr.read().decode(errors="replace").strip()
                code = proc.wait(timeout=GIT_TIMEOUT)
            except subprocess.TimeoutExpired as e:
                proc.kill()
                raise TimeoutError(f"git archive {rev} 超时 ({GIT_TIMEOUT}s)") from e
            finally:
                proc.stderr.close()
        if code != 0:
            raise RuntimeError(f"git archive {rev} 失败 (code={code}):\n{stderr}")
        if tar_error is not None:
            raise RuntimeError(f"解包 {rev} 失败: {tar_error}") from tar_error

    def log(
        self,
        n: int = 50,
        paths: Iterable[str] | None = None,
        *,
        rev: str = "HEAD",
    ) -> list[LogEntry]:
        """提交历史, 最新的在前

        非 partial 模式默认是 --depth 1 浅克隆, 只能看到最新一个提交.

        Args:
            n: 最多返回的条数
            paths: 只看改动了这些路径的提交 (files 也只含匹配的路径)
            rev: 从哪个提交开始往回看, 默认 HEAD

        Returns:
            LogEntry 列表, 分支还没有提交时返回空列表
        """
        self._ensure_cloned()
        if self.rev_parse(rev) is None:
            return []
        args = ["log", f"-{n}", "--format=%x1e%H%x1f%cI%x1f%an%x1f%s", "--name-only", rev, "--"]
        args += list(paths or [])
        out = _run_git(args, cwd=self._repo_dir).stdout
        entries: list[LogEntry] = []
        for chunk in out.split("\x1e"):
            lines = [ln for ln in chunk.splitlines() if ln.strip()]
            if not lines:
                continue
            sha, date, author, subject = lines[0].split("\x1f", 3)
            entries.append(LogEntry(sha, date, subject, author, lines[1:]))
        return entries
