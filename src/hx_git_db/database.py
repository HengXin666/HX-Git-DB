"""核心数据库类, 将 Git 仓库作为轻量级数据存储"""

from __future__ import annotations

import logging
import os
import shutil

from .commit_msg import DEFAULT_COMMIT_MSG, MsgType
from .data_file import DataFile
from .gitcmd import BranchNotFoundError, _build_auth_url, _run_git, make_temp_dir
from .history import HistoryMixin
from .sync import SyncMixin
from .tags import TagsMixin

__all__ = ["BranchNotFoundError", "DataBase"]

logger = logging.getLogger("hx-git-db")


class DataBase(HistoryMixin, TagsMixin, SyncMixin):
    """Git 仓库数据库

    将一个 Git 仓库的指定分支作为轻量级数据存储.
    支持两种模式:
    - only 模式: 每次 push -f, 分支永远只有一个提交, 不保留历史
    - 普通模式: 正常 git 提交, 保留完整历史

    可选能力:
    - partial 模式: `--filter=blob:none` 部分克隆, 保留完整提交历史, 文件内容按需下载
    - 标签: 只同步 tag_prefix 下的标签, 其他标签不拉取也不推送
    - 历史读取: read_at / export / log / head

    GitHub Actions 适配:
    - 自动检测 GITHUB_ACTIONS 环境
    - 自动使用 GITHUB_TOKEN 认证
    - 自动配置 git user.name / user.email

    用法:
        db = make_database("https://github.com/user/repo.git", "data")
        db.pull()
        with db.open("config.json") as f:
            data = f.read_json()
            data["count"] = data.get("count", 0) + 1
            f.write_json(data)
        db.push()
    """

    def __init__(
        self,
        repo_url: str,
        branch: str = "main",
        *,
        only: bool = False,
        work_dir: str | None = None,
        token: str | None = None,
        git_user: str = "HX-Git-DB",
        git_email: str = "hx-git-db@noreply",
        partial: bool = False,
        tag_prefix: str | None = None,
        create: bool = True,
        prefer_local: bool = False,
        tmp_root: str | None = None,
    ) -> None:
        """
        Args:
            repo_url: 仓库地址 (支持 HTTPS / SSH)
            branch: 分支名
            only: 是否为 only 模式 (push -f, 永远只有一个提交)
            work_dir: 本地工作目录, 为 None 则使用临时目录
            token: 认证 token, 为 None 时自动从环境变量 GITHUB_TOKEN 读取
            git_user: git 提交用户名
            git_email: git 提交邮箱
            partial: 是否部分克隆 (--filter=blob:none, 保留完整历史)
            tag_prefix: 同步的标签前缀, 为 None 时不拉取也不推送任何标签
            create: 远程分支不存在时是否创建孤立分支, 为 False 时抛出 BranchNotFoundError
            prefer_local: push 冲突重试时使用 `pull --rebase -X theirs`, 冲突处以本地提交为准
            tmp_root: 临时目录 (work_dir 为 None 时) 的父目录, None 使用系统临时目录
        """
        self._branch = branch
        self._only = only
        self._commit_msg = DEFAULT_COMMIT_MSG
        self._changed_files: list[str] = []
        self._cloned = False
        self._git_user = git_user
        self._git_email = git_email
        self._partial = partial
        self._tag_prefix = tag_prefix
        self._create = create
        self._prefer_local = prefer_local
        self._known_tags: set[str] = set()
        self._renamed: dict[str, str] = {}
        self._warnings: list[str] = []

        token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token and repo_url.startswith("http"):
            self._repo_url = _build_auth_url(repo_url, token)
        else:
            self._repo_url = repo_url
        self._display_url = repo_url

        if work_dir:
            self._work_dir = os.path.abspath(work_dir)
            self._is_temp = False
        else:
            self._work_dir = make_temp_dir(tmp_root)
            self._is_temp = True

        self._repo_dir = os.path.join(self._work_dir, "repo")

    @property
    def repo_url(self) -> str:
        """仓库地址 (不含 token)"""
        return self._display_url

    @property
    def branch(self) -> str:
        return self._branch

    @property
    def only(self) -> bool:
        return self._only

    @only.setter
    def only(self, value: bool) -> None:
        self._only = value

    @property
    def partial(self) -> bool:
        return self._partial

    @property
    def tag_prefix(self) -> str | None:
        return self._tag_prefix

    @property
    def repo_dir(self) -> str:
        """本地仓库目录路径"""
        return self._repo_dir

    @property
    def warnings(self) -> list[str]:
        """不致命的问题 (如标签推送失败), 不会抛出异常"""
        return list(self._warnings)

    @property
    def renamed(self) -> dict[str, str]:
        """本次会话中被 rebase / only 模式改写的提交: 旧 sha -> 推送后的 sha"""
        return dict(self._renamed)

    def final_sha(self, sha: str | None) -> str | None:
        """本地提交在推送后的 sha (未被改写则原样返回)"""
        return self._renamed.get(sha, sha) if sha else sha

    def set_commit_msg(self, msg_type: MsgType, message: str) -> None:
        """设置下次提交的消息

        Args:
            msg_type: 消息类型 (MsgType.FEAT / MsgType.FIX)
            message: 消息内容
        """
        self._commit_msg = msg_type.format(message)

    def set_raw_commit_msg(self, message: str) -> None:
        """设置下次提交的原始消息 (不经过格式化)

        Args:
            message: 完整的提交消息
        """
        self._commit_msg = message

    def _configure_git(self) -> None:
        """配置 git user 信息"""
        _run_git(["config", "user.name", self._git_user], cwd=self._repo_dir)
        _run_git(["config", "user.email", self._git_email], cwd=self._repo_dir)

    def pull(self) -> None:
        """从远程拉取数据

        首次调用时 clone 仓库, 之后调用时 pull 更新.
        如果远程分支不存在, 会创建一个新的孤立分支 (create=False 时抛出 BranchNotFoundError).
        """
        if not self._cloned:
            self._clone()
        else:
            self._pull()
        self._fetch_tags()

    def _ensure_cloned(self) -> None:
        if not self._cloned:
            self.pull()

    def _check_remote_branch(self) -> None:
        """create=False 时确认远程分支存在"""
        result = _run_git(
            ["ls-remote", "--exit-code", "--heads", self._repo_url, f"refs/heads/{self._branch}"],
            cwd=self._work_dir,
            check=False,
        )
        if result.returncode == 2:
            raise BranchNotFoundError(f"{self._display_url} 上没有分支 {self._branch}")
        if result.returncode != 0:
            raise RuntimeError(f"连不上仓库 {self._display_url}:\n{result.stderr.strip()}")

    def _clone(self) -> None:
        """克隆仓库"""
        if os.path.exists(self._repo_dir):
            shutil.rmtree(self._repo_dir)
        if not self._create:
            self._check_remote_branch()

        args = ["clone", "--single-branch", "--branch", self._branch]
        if self._partial:
            args += ["--filter=blob:none"]
        else:
            args += ["--depth", "1"]
        if self._tag_prefix is not None:
            args += ["--no-tags"]
        result = _run_git(
            [*args, self._repo_url, "repo"],
            cwd=self._work_dir,
            check=False,
        )

        if result.returncode != 0:
            if not self._create:
                raise RuntimeError(
                    f"git clone {self._display_url} ({self._branch}) 失败:\n{result.stderr.strip()}"
                )
            logger.info("分支 '%s' 不存在, 创建孤立分支", self._branch)
            os.makedirs(self._repo_dir, exist_ok=True)
            _run_git(["init"], cwd=self._repo_dir)
            _run_git(["remote", "add", "origin", self._repo_url], cwd=self._repo_dir)
            if self._tag_prefix is not None:
                _run_git(["config", "remote.origin.tagOpt", "--no-tags"], cwd=self._repo_dir)
            _run_git(["checkout", "--orphan", self._branch], cwd=self._repo_dir)

        self._configure_git()
        self._cloned = True

    def _pull(self) -> None:
        """拉取更新"""
        no_tags = ["--no-tags"] if self._tag_prefix is not None else []
        if self._only:
            result = _run_git(
                ["fetch", *no_tags, "origin", self._branch, "--depth", "1"],
                cwd=self._repo_dir,
                check=False,
            )
            if result.returncode == 0:
                _run_git(["reset", "--hard", f"origin/{self._branch}"], cwd=self._repo_dir)
        else:
            _run_git(
                ["pull", "--rebase", *no_tags, "origin", self._branch],
                cwd=self._repo_dir,
                check=False,
            )

    def _fetch_tags(self) -> None:
        """只拉取 tag_prefix 下的标签; 拉到的标签不算本次会话新建"""
        if self._tag_prefix is None:
            return
        p = self._tag_prefix
        result = _run_git(
            ["fetch", "--no-tags", "origin", f"+refs/tags/{p}*:refs/tags/{p}*"],
            cwd=self._repo_dir,
            check=False,
        )
        if result.returncode != 0:
            logger.debug("拉取标签失败 (远程分支可能尚不存在): %s", result.stderr.strip())
        self._known_tags |= set(self._list_tags(p))

    def open(self, path: str) -> DataFile:
        """打开一个数据文件

        Args:
            path: 文件在仓库中的相对路径

        Returns:
            DataFile 对象, 支持上下文管理器
        """
        if not self._cloned:
            self.pull()
        return DataFile(self, path)

    def _mark_changed(self, path: str) -> None:
        """标记文件已变更 (由 DataFile 调用)"""
        if path not in self._changed_files:
            self._changed_files.append(path)

    def cleanup(self) -> None:
        """清理临时目录"""
        if self._is_temp and os.path.exists(self._work_dir):
            shutil.rmtree(self._work_dir)
            logger.debug("已清理临时目录: %s", self._work_dir)

    def __enter__(self) -> DataBase:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """退出时自动推送变更并清理

        没有异常时, 若有 DataFile 变更、commit() 产生的本地提交或新标签, 自动 push.
        """
        try:
            if exc_type is None and self._has_pending():
                self.push()
        finally:
            self.cleanup()

    def __repr__(self) -> str:
        mode = "only" if self._only else "normal"
        extra = ", partial=True" if self._partial else ""
        return f"DataBase({self._display_url!r}, branch={self._branch!r}, mode={mode}{extra})"
