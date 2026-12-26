# HX-Git-DB

将 Git 仓库作为轻量级数据库, 支持 RAII 风格的文件读写与自动同步。

零依赖, 仅需系统安装 `git`。适用于 GitHub Actions 工作流中的数据持久化场景。

## 安装

```bash
# 从源码安装
pip install git+https://github.com/HengXin666/HX-Git-DB.git

# 或本地开发
git clone https://github.com/HengXin666/HX-Git-DB.git
cd HX-Git-DB
pip install -e .
```

## 快速开始

```python
from hx_git_db import make_database, MsgType

with make_database("https://github.com/user/repo.git", "data") as db:
    with db.open("config.json") as f:
        data = f.read_json()
        data["count"] = data.get("count", 0) + 1
        f.write_json(data)
    # 退出 with 时自动 commit + push + 清理临时目录
```

## 两种模式

### only 模式

分支永远只有一个提交, 每次 `push -f`, 不保留历史。适合存储不需要版本管理的数据(如缓存、状态快照)。

```python
db = make_database("https://github.com/user/repo.git", "data", only=True)
```

### 普通模式

标准 git 提交, 保留完整历史。push 冲突时自动 `pull --rebase` 重试(最多 3 次)。

```python
db = make_database("https://github.com/user/repo.git", "data")
db.pull()

db.set_commit_msg(MsgType.FEAT, "更新配置")

with db.open("config.json") as f:
    f.write_json({"version": "2.0"})

db.push()
db.cleanup()
```

## 部分克隆与历史读取

默认 `--depth 1` 浅克隆, 只能看到最新一个提交。传入 `partial=True` 改为 `--filter=blob:none` 部分克隆单个分支: 保留完整提交历史, 文件内容在读取时才下载, 适合历史很长、文件很大的数据仓库。

```python
with make_database("https://github.com/user/repo.git", "data", partial=True) as db:
    db.head()                               # 当前提交 sha, 空分支为 None
    db.read_at("HEAD~3", "config.json")     # 旧版本文件的 bytes, 不存在为 None
    db.ls_files("HEAD~3")                   # 旧版本的全部文件路径 (不下载内容)
    db.export("HEAD~3", "/tmp/snapshot")    # 把旧版本整棵目录树写到目录
    for e in db.log(n=20, paths=["config.json"]):
        print(e.sha[:8], e.date, e.author, e.subject, e.files)
```

`log()` 返回 `LogEntry` 列表 (最新在前), 字段为 `sha` / `date` (ISO 8601) / `subject` / `author` / `files`。传入 `paths` 时只返回改动了这些路径的提交, `files` 也只含匹配的路径。

## 标签

传入 `tag_prefix` 后, 只拉取该前缀下的标签, 仓库里其他程序的标签既不拉取也不推送。`push()` (以及退出 `with` 时的自动推送) 会推送本次会话新建的、以 `tag_prefix` 开头的标签。不传 `tag_prefix` (默认 `None`) 时不产生任何标签流量, 与 0.1.0 一致。

```python
with make_database("https://github.com/user/repo.git", "data",
                   partial=True, tag_prefix="app/") as db:
    db.tags("app/good/")        # 前缀下的标签, 创建时间最新在前
    db.tag("app/good/2026-01-01")  # 在 HEAD 上创建附注标签, 退出时推送
```

- 标签推送失败不会抛出异常, 原因记录在 `db.warnings` 中
- 如果标签指向的本地提交在推送时被 rebase 改写, 标签会自动移到改写后的提交上

## 本地提交与推送结果

`push()` 返回推送后远程分支的 HEAD sha, 没有推送任何提交时返回 `None` (0.1.0 总是返回 `None`, 原来不使用返回值的代码不受影响)。

普通模式下 push 冲突会 `pull --rebase` 后重试, 本地提交的 sha 会因此改变。用 `commit()` 先提交到本地拿到 sha, 推送后用 `final_sha()` 查改写后的 sha:

```python
db = make_database("https://github.com/user/repo.git", "data", partial=True)
db.pull()
with open(os.path.join(db.repo_dir, "result.json"), "w") as f:   # 也可以直接写 repo_dir
    f.write("{}")
sha = db.commit("[feat] 写入结果")   # 没有变更时返回 None
pushed = db.push()                   # 远程 HEAD
db.final_sha(sha)                    # sha 被 rebase 改写后的新 sha
db.cleanup()
```

- `prefer_local=True` (默认, 0.2.0 起): 重试时使用 `pull --rebase -X theirs`, 两边改了同一处时以本地提交为准; rebase 仍失败则中止并抛出 `RuntimeError`. 0.1.0 的做法是 reset 到远端, 本地改动会丢
- `create=False`: 远程分支不存在时抛出 `BranchNotFoundError`, 而不是创建孤立分支
- 退出 `with` 时, 除了 `open()` 的修改, `commit()` 产生的本地提交和新标签也会自动推送; 直接写入 `repo_dir` 但没有 `commit()` 的修改需要手动调用 `push()`

## GitHub Actions

在 workflow 中设置 `GITHUB_TOKEN` 环境变量, 库会自动检测并注入认证信息:

```yaml
jobs:
  sync-data:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - run: pip install git+https://github.com/HengXin666/HX-Git-DB.git

      - run: python sync.py
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

```python
# sync.py
from hx_git_db import make_database

with make_database("https://github.com/user/data-repo.git", "data", only=True) as db:
    with db.open("result.json") as f:
        f.write_json({"status": "success"})
```

也可以手动传入 token:

```python
db = make_database(
    "https://github.com/user/repo.git", "main",
    token="ghp_xxxx",
    git_user="my-bot",
    git_email="bot@example.com",
)
```

### 内置演示工作流

本仓库提供了两个可直接运行的 GitHub Actions 工作流, 分别演示 only 模式和普通模式:

| 工作流 | 文件 | 目标分支 | 模式 | 行为 |
|--------|------|----------|------|------|
| Demo Only Mode | `.github/workflows/demo-only.yml` | `example-only` | only | 每次运行写入 `[时间戳] only mode sync`, 分支永远只有一个提交 |
| Demo Normal Mode | `.github/workflows/demo-normal.yml` | `examples-no-only` | 普通 | 每次运行追加 `[时间戳] normal mode sync`, 保留完整提交历史 |

在仓库的 **Actions** 页面手动触发 (`workflow_dispatch`) 即可运行:

1. 进入 Actions 页面
2. 选择 **Demo Only Mode** 或 **Demo Normal Mode**
3. 点击 **Run workflow**
4. 运行完成后, 切换到对应分支查看 `log.txt` 文件

多次运行后对比两个分支:
- `example-only` 分支: `log.txt` 始终只有最新一行, git log 只有一个提交
- `examples-no-only` 分支: `log.txt` 逐行累积, git log 保留每次提交记录

## API

### `make_database(repo_url, branch, *, only, work_dir, token, git_user, git_email, partial, tag_prefix, create, prefer_local, tmp_root)`

创建数据库实例。

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `repo_url` | `str` | 必填 | 仓库地址 (HTTPS / SSH) |
| `branch` | `str` | `"main"` | 分支名 |
| `only` | `bool` | `False` | only 模式 |
| `work_dir` | `str \| None` | `None` | 本地工作目录, `None` 使用临时目录 |
| `token` | `str \| None` | `None` | 认证 token, `None` 自动读取 `GITHUB_TOKEN` |
| `git_user` | `str` | `"HX-Git-DB"` | git 提交用户名 |
| `git_email` | `str` | `"hx-git-db@noreply"` | git 提交邮箱 |
| `partial` | `bool` | `False` | `--filter=blob:none` 部分克隆, 保留完整历史 |
| `tag_prefix` | `str \| None` | `None` | 同步的标签前缀, `None` 不同步标签 |
| `create` | `bool` | `True` | 远程分支不存在时创建孤立分支, `False` 则抛出 `BranchNotFoundError` |
| `prefer_local` | `bool` | `True` | 冲突重试使用 `pull --rebase -X theirs`, 本地提交优先; 设 False 时冲突会 reset 到远端, 丢掉本地改动 (0.1.0 的行为) |
| `tmp_root` | `str \| None` | `None` | 临时目录 (权限 700) 的父目录, 如 `$XDG_RUNTIME_DIR`, 仍会自动清理 |

### `DataBase`

| 方法 | 说明 |
|------|------|
| `pull()` | 拉取远程数据(首次自动 clone) |
| `push(commit_msg=None) -> str \| None` | 提交并推送变更, 返回远程 HEAD sha |
| `commit(commit_msg=None) -> str \| None` | 只提交到本地, 返回新提交 sha |
| `open(path) -> DataFile` | 打开数据文件 |
| `head() -> str \| None` | 当前 HEAD sha |
| `rev_parse(rev) -> str \| None` | 解析为提交 sha |
| `read_at(rev, path) -> bytes \| None` | 读取旧版本文件 |
| `ls_files(rev="HEAD") -> list[str]` | 旧版本的文件路径 |
| `export(rev, dest)` | 导出旧版本整棵目录树 |
| `log(n=50, paths=None, *, rev="HEAD") -> list[LogEntry]` | 提交历史 |
| `tag(name, rev="HEAD", *, message=None, date=None)` | 创建附注标签 |
| `tags(prefix="") -> list[str]` | 本地标签, 最新在前 |
| `tags_by_commit(prefix="") -> dict[str, list[str]]` | 提交 sha -> 标签名 |
| `final_sha(sha) -> str \| None` | 本地提交推送后的 sha |
| `git(*args) -> str` | 在本地仓库执行任意 git 命令 |
| `repo_dir` / `warnings` / `renamed` | 本地仓库目录 / 不致命的问题 / 被改写的提交 |
| `set_commit_msg(MsgType, msg)` | 设置提交消息, 如 `[feat] xxx` |
| `set_raw_commit_msg(msg)` | 设置原始提交消息 |
| `cleanup()` | 清理临时目录 |

### `DataFile`

| 方法 | 说明 |
|------|------|
| `read() -> str` | 读取文本 |
| `read_bytes() -> bytes` | 读取二进制 |
| `read_json() -> Any` | 读取 JSON |
| `write(content)` | 写入文本 |
| `write_bytes(content)` | 写入二进制 |
| `write_json(data)` | 写入 JSON |
| `delete()` | 删除文件 |

### `MsgType`

| 值 | 格式化结果 |
|----|-----------|
| `MsgType.FEAT` | `[feat] message` |
| `MsgType.FIX` | `[fix] message` |

## 可靠性

- **push 冲突自动重试**: 普通模式下 push 失败时, 自动 `pull --rebase` 后重试, 最多 3 次
- **rebase 冲突兜底**: rebase 出现冲突时, 自动 abort 并 reset 到远程最新状态, 重新提交
- **git 命令超时**: 所有 git 操作默认 120 秒超时, 防止网络问题导致永久阻塞
- **异常安全**: `with` 语句中发生异常时不会自动 push, 避免推送脏数据
- **日志追踪**: 通过 `logging.getLogger("hx-git-db")` 获取详细的操作日志

## License

MIT
