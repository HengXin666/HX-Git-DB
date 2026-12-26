"""提交历史条目"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class LogEntry:
    """一条提交记录

    Attributes:
        sha: 完整提交 sha
        date: 提交时间 (committer date), ISO 8601 格式, 带时区偏移
        subject: 提交消息首行
        author: 作者名
        files: 本次提交改动的文件路径 (传入 paths 过滤时只含匹配的路径)
    """

    sha: str
    date: str
    subject: str
    author: str
    files: list[str] = field(default_factory=list)
