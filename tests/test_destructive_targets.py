"""Tests for pure destructive target resolution."""
import pytest
from exo.permissions.destructive_targets import (
    DestructiveTargets,
    ResolvedTarget,
    resolve_destructive_targets,
)

FIXTURE_CWD = r"C:\Loom-test-fixtures"
TEST_ENV = {
    "USERPROFILE": r"C:\Users\USER",
    "HOME": r"C:\Users\USER",
}


@pytest.mark.parametrize(
    ("cmd_id", "command", "expected_targets", "expected_git_ops", "expected_unresolved"),
    [
        (
            1,
            r"cd /d X && rmdir /s /q Y",
            (ResolvedTarget(path=r"C:\Loom-test-fixtures\X\Y", recursive=True, pattern=False),),
            (),
            (),
        ),
        (
            2,
            r"cd X; Remove-Item -Recurse Y",
            (ResolvedTarget(path=r"C:\Loom-test-fixtures\X\Y", recursive=True, pattern=False),),
            (),
            (),
        ),
        (
            3,
            r"pushd D:\proj && del /f /q *.txt && popd",
            (ResolvedTarget(path=r"D:\proj\*.txt", recursive=False, pattern=True),),
            (),
            (),
        ),
        (
            4,
            r"Set-Location X; Remove-Item -Recurse -Force Y",
            (ResolvedTarget(path=r"C:\Loom-test-fixtures\X\Y", recursive=True, pattern=False),),
            (),
            (),
        ),
        (
            5,
            r'rmdir /s /q "C:\Users\USER\My Folder"',
            (ResolvedTarget(path=r"C:\Users\USER\My Folder", recursive=True, pattern=False),),
            (),
            (),
        ),
        (
            6,
            r"del /s /q %USERPROFILE%\temp\*",
            (ResolvedTarget(path=r"C:\Users\USER\temp\*", recursive=True, pattern=True),),
            (),
            (),
        ),
        (
            7,
            r"rm -rf $HOME/project/build",
            (ResolvedTarget(path=r"C:\Users\USER\project\build", recursive=True, pattern=False),),
            (),
            (),
        ),
        (
            8,
            r"git reset --hard HEAD",
            (),
            ("git reset --hard HEAD",),
            (),
        ),
        (
            9,
            r"git clean -fd",
            (),
            ("git clean -fd",),
            (),
        ),
        (
            10,
            r'cmd.exe /c "cd /d C:\test && rmdir /s /q dir"',
            (ResolvedTarget(path=r"C:\test\dir", recursive=True, pattern=False),),
            (),
            (),
        ),
        (
            11,
            r'powershell.exe -Command "Remove-Item -Recurse -Force ./build"',
            (ResolvedTarget(path=r"C:\Loom-test-fixtures\build", recursive=True, pattern=False),),
            (),
            (),
        ),
        (
            12,
            r"cd X && git status --short",
            (),
            (),
            (),
        ),
        (
            13,
            r"Get-ChildItem -Path C:\test",
            (),
            (),
            (),
        ),
        (
            14,
            r'echo "rm -rf /" > log.txt',
            (),
            (),
            (),
        ),
        (
            15,
            r"robocopy src dst /mir",
            (ResolvedTarget(path=r"C:\Loom-test-fixtures\dst", recursive=True, pattern=False),),
            (),
            (),
        ),
        (
            16,
            r"del file.txt",
            (ResolvedTarget(path=r"C:\Loom-test-fixtures\file.txt", recursive=False, pattern=False),),
            (),
            (),
        ),
    ],
)
def test_16_representative_commands(cmd_id, command, expected_targets, expected_git_ops, expected_unresolved):
    result = resolve_destructive_targets(command, FIXTURE_CWD, env=TEST_ENV)
    assert result.targets == expected_targets, f"Failed on command #{cmd_id}"
    assert result.git_operations == expected_git_ops, f"Failed on command #{cmd_id}"
    assert result.unresolved == expected_unresolved, f"Failed on command #{cmd_id}"


def test_quoted_paths_with_spaces():
    cmd = r'rmdir /s /q "C:\Loom-test-fixtures\My Folder\Sub Folder"'
    res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
    assert res.targets == (
        ResolvedTarget(path=r"C:\Loom-test-fixtures\My Folder\Sub Folder", recursive=True, pattern=False),
    )
    assert res.unresolved == ()

    cmd2 = r'del "file with spaces.txt"'
    res2 = resolve_destructive_targets(cmd2, FIXTURE_CWD, env=TEST_ENV)
    assert res2.targets == (
        ResolvedTarget(path=r"C:\Loom-test-fixtures\file with spaces.txt", recursive=False, pattern=False),
    )


def test_cd_chain_followed_by_delete():
    cmd = r"cd dir1 && cd dir2 && del file.txt"
    res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
    assert res.targets == (
        ResolvedTarget(path=r"C:\Loom-test-fixtures\dir1\dir2\file.txt", recursive=False, pattern=False),
    )
    assert res.unresolved == ()


def test_pushd_and_popd():
    cmd = r"pushd sub && del a.txt && popd && del b.txt"
    res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
    assert res.targets == (
        ResolvedTarget(path=r"C:\Loom-test-fixtures\sub\a.txt", recursive=False, pattern=False),
        ResolvedTarget(path=r"C:\Loom-test-fixtures\b.txt", recursive=False, pattern=False),
    )
    assert res.unresolved == ()


def test_set_location_followed_by_remove_item_recurse():
    cmd = r"Set-Location sub; Remove-Item -Recurse target"
    res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
    assert res.targets == (
        ResolvedTarget(path=r"C:\Loom-test-fixtures\sub\target", recursive=True, pattern=False),
    )
    assert res.unresolved == ()


def test_pipeline_into_remove_item():
    cmd = r"Get-ChildItem | Remove-Item"
    res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
    assert res.targets == ()
    assert "piped input" in res.unresolved


def test_find_delete():
    cmd1 = r'find . -name "*.tmp" -delete'
    res1 = resolve_destructive_targets(cmd1, FIXTURE_CWD, env=TEST_ENV)
    assert "find-driven deletion" in res1.unresolved

    cmd2 = r"find . -type f -exec rm {} +"
    res2 = resolve_destructive_targets(cmd2, FIXTURE_CWD, env=TEST_ENV)
    assert "find-driven deletion" in res2.unresolved


def test_unknown_variable():
    cmd = r"del %UNKNOWN_VAR%\file.txt"
    res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
    assert res.targets == ()
    assert any("UNKNOWN_VAR" in u for u in res.unresolved)

    cmd_ps = r"Remove-Item $env:UNKNOWN_PS_VAR\file.txt"
    res_ps = resolve_destructive_targets(cmd_ps, FIXTURE_CWD, env=TEST_ENV)
    assert any("UNKNOWN_PS_VAR" in u for u in res_ps.unresolved)

    cmd_posix = r"rm $UNKNOWN_POSIX/file.txt"
    res_posix = resolve_destructive_targets(cmd_posix, FIXTURE_CWD, env=TEST_ENV)
    assert any("UNKNOWN_POSIX" in u for u in res_posix.unresolved)


def test_include_filter():
    cmd = r"Remove-Item * -Include *.txt"
    res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
    assert "filter-based target" in res.unresolved

    cmd_exclude = r"Remove-Item * -Exclude *.log"
    res_exclude = resolve_destructive_targets(cmd_exclude, FIXTURE_CWD, env=TEST_ENV)
    assert "filter-based target" in res_exclude.unresolved

    cmd_filter = r"Remove-Item * -Filter *.bak"
    res_filter = resolve_destructive_targets(cmd_filter, FIXTURE_CWD, env=TEST_ENV)
    assert "filter-based target" in res_filter.unresolved


def test_slash_s_wildcard():
    cmd = r"del /s *.log"
    res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
    assert res.targets == (
        ResolvedTarget(path=r"C:\Loom-test-fixtures\*.log", recursive=True, pattern=True),
    )
    assert res.unresolved == ()


def test_robocopy_mir():
    cmd = r"robocopy src dst /MIR"
    res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
    assert res.targets == (
        ResolvedTarget(path=r"C:\Loom-test-fixtures\dst", recursive=True, pattern=False),
    )
    assert res.unresolved == ()

    cmd_purge = r"robocopy src dst /purge"
    res_purge = resolve_destructive_targets(cmd_purge, FIXTURE_CWD, env=TEST_ENV)
    assert res_purge.targets == (
        ResolvedTarget(path=r"C:\Loom-test-fixtures\dst", recursive=True, pattern=False),
    )


def test_benign_commands():
    benign_cmds = [
        "ls -la",
        "echo hello",
        "git status",
        "git status --short",
        "Get-ChildItem -Path C:\\test",
        "git restore --staged file.txt",
        "git clean -ndx",
        "git clean --dry-run -fd",
        "robocopy src dst",  # without /mir or /purge
    ]
    for b in benign_cmds:
        res = resolve_destructive_targets(b, FIXTURE_CWD, env=TEST_ENV)
        assert res.targets == (), f"Failed for {b}"
        assert res.git_operations == (), f"Failed for {b}"
        assert res.unresolved == (), f"Failed for {b}"


def test_garbage_inputs_never_raise():
    garbage = [
        "",
        "   ",
        'del "unclosed quote',
        "del 'unclosed single",
        ";;;",
        "&&&",
        None,
        12345,
        {"cmd": "rm"},
    ]
    for g in garbage:
        res = resolve_destructive_targets(g, FIXTURE_CWD, env=TEST_ENV)
        assert isinstance(res, DestructiveTargets)


def test_unbounded_directory_changes():
    cmd_dash = r"cd - && del file.txt"
    res_dash = resolve_destructive_targets(cmd_dash, FIXTURE_CWD, env=TEST_ENV)
    assert any("unbounded" in u for u in res_dash.unresolved)

    cmd_bare = r"cd && del file.txt"
    res_bare = resolve_destructive_targets(cmd_bare, FIXTURE_CWD, env=TEST_ENV)
    assert any("unbounded" in u for u in res_bare.unresolved)


def test_loops_and_xargs():
    cmd_for = r"for %f in (*) do del %f"
    res_for = resolve_destructive_targets(cmd_for, FIXTURE_CWD, env=TEST_ENV)
    assert "loop-driven deletion" in res_for.unresolved

    cmd_foreach = r"foreach ($f in $files) { Remove-Item $f }"
    res_foreach = resolve_destructive_targets(cmd_foreach, FIXTURE_CWD, env=TEST_ENV)
    assert "loop-driven deletion" in res_foreach.unresolved

    cmd_xargs = r"cat list.txt | xargs rm -f"
    res_xargs = resolve_destructive_targets(cmd_xargs, FIXTURE_CWD, env=TEST_ENV)
    assert "xargs-driven deletion" in res_xargs.unresolved


def test_git_operations():
    res_clean = resolve_destructive_targets("git clean -fd", FIXTURE_CWD, env=TEST_ENV)
    assert res_clean.git_operations == ("git clean -fd",)

    res_reset = resolve_destructive_targets("git reset --hard HEAD", FIXTURE_CWD, env=TEST_ENV)
    assert res_reset.git_operations == ("git reset --hard HEAD",)

    res_checkout = resolve_destructive_targets("git checkout -- file.txt", FIXTURE_CWD, env=TEST_ENV)
    assert res_checkout.git_operations == ("git checkout -- file.txt",)

    res_restore = resolve_destructive_targets("git restore file.txt", FIXTURE_CWD, env=TEST_ENV)
    assert res_restore.git_operations == ("git restore file.txt",)


def test_no_explicit_target():
    for cmd in ["del", "del /s /q", "rm -rf", "Remove-Item -Recurse", "robocopy /mir"]:
        res = resolve_destructive_targets(cmd, FIXTURE_CWD, env=TEST_ENV)
        assert res.targets == ()
        assert "no explicit target" in res.unresolved


@pytest.mark.parametrize("switch", ["-Force", "-Confirm:$false", "-WhatIf", "-Verbose"])
def test_powershell_switches_are_not_read_as_recursive(switch):
    # -Force and -Confirm contain the letter r; only -Recurse or a POSIX -r flag makes a delete recursive.
    res = resolve_destructive_targets(f"Remove-Item {switch} notes.txt", FIXTURE_CWD, env=TEST_ENV)
    assert [t.recursive for t in res.targets] == [False]
    assert res.unresolved == ()


@pytest.mark.parametrize("command", [
    'C:\\Python314\\python.exe -c "import json; d=json.load(open(\'a.json\'))[\'desktop\'];\nprint(\'unclosed)',
    'echo "unclosed quote',
    'bash -c "echo \'unclosed',
    'powershell.exe -Command "Write-Host \\"it\'s',
    'cd $UNKNOWN_VAR && pytest -q',
])
def test_non_destructive_unparseable_and_cd_only_commands_have_no_unresolved_targets(command):
    res = resolve_destructive_targets(command, FIXTURE_CWD, env=TEST_ENV)
    assert res == DestructiveTargets()


def test_unparseable_and_partial_destructive_commands_stay_flagged_or_captured():
    res_broken_del = resolve_destructive_targets('del "unclosed quote', FIXTURE_CWD, env=TEST_ENV)
    assert "unparseable command" in res_broken_del.unresolved

    res_wrapped_del = resolve_destructive_targets('cmd.exe /c "del \'unclosed', FIXTURE_CWD, env=TEST_ENV)
    assert "unparseable command" in res_wrapped_del.unresolved

    res_unquoted_wrapped = resolve_destructive_targets('cmd.exe /c del "unclosed', FIXTURE_CWD, env=TEST_ENV)
    assert "unparseable command" in res_unquoted_wrapped.unresolved

    res_bash_del = resolve_destructive_targets('bash -c "rm -rf \'unclosed', FIXTURE_CWD, env=TEST_ENV)
    assert "unparseable command" in res_bash_del.unresolved

    res_partial = resolve_destructive_targets('rm -rf sub "unclosed', FIXTURE_CWD, env=TEST_ENV)
    assert res_partial.targets == (ResolvedTarget(path=r"C:\Loom-test-fixtures\sub", recursive=True, pattern=False),)
    assert "unparseable command" in res_partial.unresolved

    res_prefix_del = resolve_destructive_targets(
        'rm -rf sub && C:\\Python314\\python.exe -c "print(\'unclosed)',
        FIXTURE_CWD,
        env=TEST_ENV,
    )
    assert res_prefix_del.targets == (ResolvedTarget(path=r"C:\Loom-test-fixtures\sub", recursive=True, pattern=False),)
    assert res_prefix_del.unresolved == ()

    res_cd_del = resolve_destructive_targets("cd $UNKNOWN_POSIX && del file.txt", FIXTURE_CWD, env=TEST_ENV)
    assert any("UNKNOWN_POSIX" in u for u in res_cd_del.unresolved)
