"""git 命令执行与认证注入"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from urllib.parse import urlparse

logger = logging.getLogger("hx-git-db")

GIT_TIMEOUT = 120


def _run_git(
    args: list[str],
    cwd: str,
    *,
    timeout: int = GIT_TIMEOUT,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """执行 git 命令

    Args:
        args: git 子命令及参数
        cwd: 工作目录
        timeout: 超时秒数
        check: 是否在失败时抛出异常

    Returns:
        命令执行结果

    Raises:
        RuntimeError: git 命令执行失败 (仅 check=True)
        TimeoutError: git 命令超时
    """
    cmd_str = f"git {' '.join(args)}"
    logger.debug("执行: %s (cwd=%s)", cmd_str, cwd)

    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise TimeoutError(f"{cmd_str} 超时 ({timeout}s)") from e

    if check and result.returncode != 0:
        raise RuntimeError(
            f"{cmd_str} 失败 (code={result.returncode}):\n{result.stderr.strip()}"
        )

    logger.debug("返回: code=%d", result.returncode)
    return result


def _run_git_bytes(
    args: list[str],
    cwd: str,
    *,
    timeout: int = GIT_TIMEOUT,
) -> subprocess.CompletedProcess[bytes]:
    """执行 git 命令并以字节返回 stdout (用于读取二进制文件内容)

    Raises:
        TimeoutError: git 命令超时
    """
    cmd_str = f"git {' '.join(args)}"
    logger.debug("执行: %s (cwd=%s)", cmd_str, cwd)
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise TimeoutError(f"{cmd_str} 超时 ({timeout}s)") from e


class BranchNotFoundError(RuntimeError):
    """远程仓库上没有目标分支 (仅 create=False 时抛出)"""


def _is_github_actions() -> bool:
    """检测是否在 GitHub Actions 环境中运行"""
    return os.environ.get("GITHUB_ACTIONS") == "true"


def _build_auth_url(repo_url: str, token: str) -> str:
    """将 token 注入 HTTPS 仓库地址

    Args:
        repo_url: 原始仓库地址
        token: 认证 token

    Returns:
        带认证信息的仓库地址
    """
    parsed = urlparse(repo_url)
    if parsed.scheme not in ("http", "https"):
        return repo_url
    return f"{parsed.scheme}://x-access-token:{token}@{parsed.hostname}{parsed.path}"


def make_temp_dir(tmp_root: str | None = None) -> str:
    """创建库自用的临时目录 (权限 700)

    Args:
        tmp_root: 在哪个目录下创建, 不存在会以 700 权限创建; None 使用系统临时目录
    """
    if tmp_root:
        os.makedirs(tmp_root, mode=0o700, exist_ok=True)
    return tempfile.mkdtemp(prefix="hx-git-db-", dir=tmp_root or None)
