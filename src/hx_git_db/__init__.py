"""HX-Git-DB: 将 Git 仓库作为轻量级数据库

用法:
    from hx_git_db import make_database, MsgType

    with make_database("https://github.com/user/repo.git", "data") as db:
        with db.open("config.json") as f:
            data = f.read_json()
            data["count"] = data.get("count", 0) + 1
            f.write_json(data)
"""

from .commit_msg import DEFAULT_COMMIT_MSG, MsgType
from .data_file import DataFile
from .database import BranchNotFoundError, DataBase
from .log_entry import LogEntry


def make_database(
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
) -> DataBase:
    """创建数据库实例

    Args:
        repo_url: 仓库地址 (支持任何 Git 仓库, 不限于 GitHub)
        branch: 分支名, 默认 "main"
        only: 是否为 only 模式.
              为 True 时每次 push -f, 分支永远只有一个提交, 不保留历史.
              为 False 时正常 git 提交, 保留完整历史.
        work_dir: 本地工作目录, 为 None 则使用临时目录
        token: 认证 token, 为 None 时自动从环境变量 GITHUB_TOKEN / GH_TOKEN 读取
        git_user: git 提交用户名, 默认 "HX-Git-DB"
        git_email: git 提交邮箱, 默认 "hx-git-db@noreply"
        partial: 是否部分克隆. 为 True 时 `--filter=blob:none` 克隆单个分支,
                 保留完整提交历史 (log / read_at / export 可用), 文件内容按需下载.
                 为 False 时保持原来的 `--depth 1` 浅克隆.
        tag_prefix: 标签前缀, 如 "app/". 设置后只拉取该前缀下的标签,
                    push() 时推送本次会话新建的该前缀标签.
                    为 None 时不拉取也不推送标签 (0.1.0 行为).
        create: 远程分支不存在时是否创建孤立分支, 默认 True.
                为 False 时抛出 BranchNotFoundError.
        prefer_local: 普通模式 push 冲突重试时使用 `pull --rebase -X theirs`,
                      同一处被两边修改时以本地提交为准; rebase 仍失败则抛出 RuntimeError.
                      默认 False (0.1.0 行为).
        tmp_root: work_dir 为 None 时, 临时目录 (权限 700) 创建在这个目录下,
                  如 $XDG_RUNTIME_DIR; 退出 with / cleanup() 时同样自动删除.
                  为 None 时使用系统临时目录.

    Returns:
        DataBase 实例, 支持上下文管理器
    """
    return DataBase(
        repo_url,
        branch,
        only=only,
        work_dir=work_dir,
        token=token,
        git_user=git_user,
        git_email=git_email,
        partial=partial,
        tag_prefix=tag_prefix,
        create=create,
        prefer_local=prefer_local,
        tmp_root=tmp_root,
    )


__all__ = [
    "make_database",
    "DataBase",
    "BranchNotFoundError",
    "LogEntry",
    "DataFile",
    "MsgType",
    "DEFAULT_COMMIT_MSG",
]
