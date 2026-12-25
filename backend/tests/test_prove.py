"""`prove` on real, throwaway git repositories."""
import subprocess
import sys

import pytest

from app.lab.prove import FAIL, PASS, ProveError, Repo, main, minimize, prove


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True)

    def commit(name, text):
        (tmp_path / name).write_text(text)
        git("add", ".")
        git("commit", "-m", f"write {name}")

    git("init", "-q")
    commit("pool.py", "SIZE = 10\n")
    git("tag", "good")
    commit("notes.md", "hello\n")
    commit("pool.py", "SIZE = 2\n")
    commit("extra.py", "X = 1\n")
    commit("client.py", "TIMEOUT = None\n")
    commit("more.md", "bye\n")
    return tmp_path


# Fails only when the pool is small AND the client has no timeout.
PAIR = "import os, sys, pool; sys.exit(pool.SIZE < 5 and os.path.exists('client.py'))"
SETTING = "import os, sys; sys.exit(os.path.exists('client.py') and os.environ.get('SLOW') == '1')"


def _run(repo, code, settings=None):
    with Repo(str(repo), "good", "HEAD", [sys.executable, "-c", code], settings or {}) as r:
        return r, prove(r)


def test_finds_two_commits_that_only_fail_together(repo):
    r, result = _run(repo, PAIR)
    assert [r.subjects[c] for c in result["cause"]] == ["write pool.py", "write client.py"]
    assert result["confirmed"] and not result["other_cause"]


def test_finds_a_commit_that_needs_a_setting(repo):
    r, result = _run(repo, SETTING, {"SLOW": "1"})
    assert [r.subjects.get(c, c) for c in result["cause"]] == ["write client.py", "SLOW"]


def test_leaves_the_repository_as_it_was(repo):
    (repo / "pool.py").write_text("work in progress\n")
    _run(repo, PAIR)
    assert (repo / "pool.py").read_text() == "work in progress\n"
    listed = subprocess.run(["git", "worktree", "list"], cwd=repo, capture_output=True, text=True).stdout
    assert len(listed.splitlines()) == 1


def test_refuses_a_question_it_cannot_answer(repo, capsys):
    with pytest.raises(ProveError, match="must fail"):
        _run(repo, "pass")
    assert main(["--repo", str(repo), "--good", "nope", "--", "true"]) == 2
    assert "prove:" in capsys.readouterr().err


@pytest.mark.parametrize("needed", [{0}, {15}, {3, 11}, {0, 7, 15}])
def test_minimize_finds_exactly_what_is_needed(needed):
    names = [str(i) for i in range(16)]
    want = {str(i) for i in needed}
    assert set(minimize(names, lambda on: FAIL if want <= on else PASS)) == want
