"""DataBase 测试: 用本地裸仓库 (file://) 作为远程, 不访问网络"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hx_git_db import BranchNotFoundError, LogEntry, make_database
from hx_git_db import sync as syncmod

_ISOLATED_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GITHUB_TOKEN": "",
    "GH_TOKEN": "",
}


def git(cwd: Path | str, *args: str) -> str:
    p = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, capture_output=True, text=True, check=False,
    )
    if p.returncode:
        raise AssertionError(f"git {' '.join(args)}: {p.stderr}")
    return p.stdout.strip()


class GitDBTestCase(unittest.TestCase):
    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, _ISOLATED_ENV)
        env.start()
        self.addCleanup(env.stop)
        delay = mock.patch.object(syncmod, "RETRY_DELAY", 0)
        delay.start()
        self.addCleanup(delay.stop)

        self.root = Path(tempfile.mkdtemp(prefix="hx-git-db-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bare = self.root / "remote.git"
        git(self.root, "init", "-q", "--bare", "-b", "main", str(self.bare))
        git(self.bare, "config", "uploadpack.allowFilter", "true")
        self.url = self.bare.as_uri()
        # 模拟另一台机器的工作副本
        self.other = self.root / "other"
        git(self.root, "clone", "-q", self.url, str(self.other))
        git(self.other, "symbolic-ref", "HEAD", "refs/heads/main")

    def other_commit(self, files: dict[str, str | None], msg: str) -> str:
        for rel, text in files.items():
            p = self.other / rel
            if text is None:
                p.unlink()
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")
        git(self.other, "add", "-A")
        git(self.other, "commit", "-q", "-m", msg)
        git(self.other, "push", "-q", "origin", "HEAD:main")
        return git(self.other, "rev-parse", "HEAD")

    def remote_head(self, branch: str = "main") -> str:
        return git(self.bare, "rev-parse", f"refs/heads/{branch}")

    def remote_tags(self) -> list[str]:
        out = git(self.bare, "for-each-ref", "--format=%(refname:strip=2)", "refs/tags/")
        return sorted(out.splitlines())

    def remote_file(self, path: str, branch: str = "main") -> str:
        return git(self.bare, "show", f"{branch}:{path}")


class TestExistingBehaviour(GitDBTestCase):
    def test_context_manager_commits_pushes_and_cleans_up(self) -> None:
        self.other_commit({"a.txt": "1\n"}, "seed")
        with make_database(self.url, "main") as db:
            work = os.path.dirname(db.repo_dir)
            with db.open("data.json") as f:
                f.write_json({"n": 1})
        self.assertFalse(os.path.exists(work))
        self.assertIn('"n": 1', self.remote_file("data.json"))
        self.assertEqual(git(self.bare, "rev-list", "--count", "main"), "2")

    def test_exception_skips_push_and_removes_temp_dir(self) -> None:
        before = self.other_commit({"a.txt": "1\n"}, "seed")
        work = None
        with self.assertRaises(ValueError):
            with make_database(self.url, "main") as db:
                work = os.path.dirname(db.repo_dir)
                with db.open("a.txt") as f:
                    f.write("dirty\n")
                raise ValueError("boom")
        self.assertIsNotNone(work)
        self.assertFalse(os.path.exists(work))
        self.assertEqual(self.remote_head(), before)

    def test_missing_branch_creates_orphan(self) -> None:
        self.other_commit({"a.txt": "1\n"}, "seed")
        with make_database(self.url, "data") as db:
            with db.open("x.txt") as f:
                f.write("x\n")
        self.assertEqual(self.remote_file("x.txt", "data"), "x")
        self.assertEqual(git(self.bare, "rev-list", "--count", "data"), "1")

    def test_only_mode_keeps_single_commit(self) -> None:
        for i in range(3):
            with make_database(self.url, "data", only=True) as db:
                with db.open("log.txt") as f:
                    f.write(f"run {i}\n")
        self.assertEqual(git(self.bare, "rev-list", "--count", "data"), "1")
        self.assertEqual(self.remote_file("log.txt", "data"), "run 2")

    def test_push_without_changes_returns_none(self) -> None:
        self.other_commit({"a.txt": "1\n"}, "seed")
        db = make_database(self.url, "main")
        self.addCleanup(db.cleanup)
        db.pull()
        self.assertIsNone(db.push())

    def test_tmp_root_holds_private_temp_dir(self) -> None:
        self.other_commit({"a.txt": "1\n"}, "seed")
        root = self.root / "run" / "app"
        with make_database(self.url, "main", tmp_root=str(root)) as db:
            work = Path(db.repo_dir).parent
            self.assertEqual(work.parent, root)
            self.assertEqual(work.stat().st_mode & 0o777, 0o700)
            with db.open("t.txt") as f:
                f.write("t\n")
        self.assertFalse(work.exists())
        self.assertEqual(self.remote_file("t.txt"), "t")


class TestPartial(GitDBTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.v1 = self.other_commit({"a.txt": "v1\n", "dir/b.txt": "b1\n"}, "one")
        self.v2 = self.other_commit({"a.txt": "v2\n", "dir/b.txt": None}, "two")
        self.v3 = self.other_commit({"c.txt": "c\n"}, "three")
        self.db = make_database(self.url, "main", partial=True)
        self.addCleanup(self.db.cleanup)

    def test_partial_clone_reads_files(self) -> None:
        self.db.pull()
        self.assertEqual(self.db.git("config", "remote.origin.partialclonefilter"), "blob:none")
        missing = self.db.git("rev-list", "--objects", "--missing=print", "--all")
        self.assertIn("?", missing)  # 旧版本的文件内容还没下载
        with self.db.open("a.txt") as f:
            self.assertEqual(f.read(), "v2\n")
        self.assertEqual(self.db.head(), self.v3)

    def test_read_at_old_rev(self) -> None:
        self.assertEqual(self.db.read_at(self.v1, "a.txt"), b"v1\n")
        self.assertEqual(self.db.read_at("HEAD~2", "dir/b.txt"), b"b1\n")
        self.assertIsNone(self.db.read_at(self.v3, "dir/b.txt"))
        self.assertIsNone(self.db.read_at("0" * 40, "a.txt"))
        self.assertEqual(self.db.rev_parse("HEAD~1"), self.v2)
        self.assertIsNone(self.db.rev_parse("nope"))

    def test_export_old_rev(self) -> None:
        dest = self.root / "out"
        self.db.export(self.v1, dest)
        self.assertEqual((dest / "a.txt").read_text(), "v1\n")
        self.assertEqual((dest / "dir" / "b.txt").read_text(), "b1\n")
        self.assertFalse((dest / "c.txt").exists())
        self.assertEqual(sorted(self.db.ls_files(self.v1)), ["a.txt", "dir/b.txt"])
        with self.assertRaises(RuntimeError):
            self.db.export("no-such-rev", self.root / "bad")

    def test_log_with_paths(self) -> None:
        entries = self.db.log()
        self.assertEqual([e.subject for e in entries], ["three", "two", "one"])
        self.assertIsInstance(entries[0], LogEntry)
        self.assertEqual(entries[0].sha, self.v3)
        self.assertEqual(entries[0].author, "t")
        self.assertRegex(entries[0].date, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(Z|[+-]\d\d:\d\d)$")
        self.assertEqual(sorted(entries[1].files), ["a.txt", "dir/b.txt"])

        only_b = self.db.log(paths=["dir"])
        self.assertEqual([e.sha for e in only_b], [self.v2, self.v1])
        self.assertEqual(only_b[0].files, ["dir/b.txt"])
        self.assertEqual(len(self.db.log(n=1)), 1)
        self.assertEqual([e.sha for e in self.db.log(rev=self.v2)], [self.v2, self.v1])

    def test_log_on_empty_branch(self) -> None:
        db = make_database(self.url, "empty", partial=True)
        self.addCleanup(db.cleanup)
        self.assertEqual(db.log(), [])
        self.assertIsNone(db.head())


class TestTags(GitDBTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.v1 = self.other_commit({"a.txt": "1\n"}, "one")
        git(self.other, "tag", "-a", "app/v1", "-m", "v1")
        git(self.other, "tag", "other/x")
        git(self.other, "push", "-q", "origin", "--tags")

    def test_only_prefix_tags_are_fetched_and_pushed(self) -> None:
        with make_database(self.url, "main", partial=True, tag_prefix="app/") as db:
            self.assertEqual(db.tags(), ["app/v1"])
            self.assertEqual(db.tags_by_commit("app/"), {self.v1: ["app/v1"]})
            db.tag("app/v2")
            db.tag("other/local")
            db.tag("app/old", self.v1, date="2000-01-01T00:00:00+00:00")
            self.assertEqual(db.tags("app/"), ["app/v2", "app/v1", "app/old"])
            # 没有文件变更, 退出 with 时也要推送新标签
        self.assertEqual(
            self.remote_tags(), ["app/old", "app/v1", "app/v2", "other/x"]
        )

    def test_no_tag_prefix_means_no_tag_push(self) -> None:
        db = make_database(self.url, "main", partial=True)
        self.addCleanup(db.cleanup)
        db.pull()
        db.tag("app/local")
        with db.open("a.txt") as f:
            f.write("2\n")
        db.push()
        self.assertNotIn("app/local", self.remote_tags())

    def test_foreign_tags_not_fetched_on_pull(self) -> None:
        db = make_database(self.url, "main", tag_prefix="app/")
        self.addCleanup(db.cleanup)
        db.pull()
        git(self.other, "tag", "app/v9")
        git(self.other, "tag", "other/y")
        self.other_commit({"b.txt": "b\n"}, "two")
        git(self.other, "push", "-q", "origin", "--tags")
        db.pull()
        self.assertEqual(sorted(db.tags()), ["app/v1", "app/v9"])
        # 拉下来的标签不算本次新建, 不会被重新推送
        self.assertIsNone(db.push())
        self.assertEqual(db.warnings, [])


class TestPushRetry(GitDBTestCase):
    def test_conflict_retry_returns_rewritten_sha(self) -> None:
        self.other_commit({"a.txt": "1\n"}, "seed")
        db = make_database(self.url, "main", partial=True, tag_prefix="app/")
        self.addCleanup(db.cleanup)
        db.pull()
        with db.open("mine.txt") as f:
            f.write("mine\n")
        local = db.commit("local change")
        db.tag("app/mine", local)
        theirs = self.other_commit({"theirs.txt": "theirs\n"}, "remote change")

        pushed = db.push()
        self.assertEqual(pushed, self.remote_head())
        self.assertNotEqual(pushed, local)
        self.assertEqual(db.final_sha(local), pushed)
        self.assertEqual(db.renamed, {local: pushed})
        self.assertEqual(git(self.bare, "rev-parse", "main~1"), theirs)
        self.assertEqual(self.remote_file("mine.txt"), "mine")
        # 标签跟着提交移到了改写后的 sha
        self.assertEqual(git(self.bare, "rev-parse", "app/mine^{commit}"), pushed)

    def test_prefer_local_wins_same_hunk(self) -> None:
        self.other_commit({"a.txt": "base\n"}, "seed")
        db = make_database(self.url, "main", prefer_local=True)
        self.addCleanup(db.cleanup)
        db.pull()
        with db.open("a.txt") as f:
            f.write("local\n")
        self.other_commit({"a.txt": "remote\n"}, "remote edit")
        pushed = db.push("local edit")
        self.assertEqual(pushed, self.remote_head())
        self.assertEqual(self.remote_file("a.txt"), "local")

    def test_create_false_raises_for_missing_branch(self) -> None:
        self.other_commit({"a.txt": "1\n"}, "seed")
        db = make_database(self.url, "nope", create=False)
        self.addCleanup(db.cleanup)
        with self.assertRaises(BranchNotFoundError):
            db.pull()


if __name__ == "__main__":
    unittest.main()
