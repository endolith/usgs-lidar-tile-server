import os
import subprocess

import pytest

from scripts import check_secrets


def _diff(added_line):
    return (
        "diff --git a/example.txt b/example.txt\n"
        "--- a/example.txt\n"
        "+++ b/example.txt\n"
        "@@ -0,0 +1 @@\n"
        f"+{added_line}\n"
    )


@pytest.mark.parametrize(
    "added_line",
    [
        "MY_AKIAQWERTYUIOPASDFGH",
        "TOKEN_ghp_" + "a" * 36,
        "_xoxb-1234567890",
        '_AIza' + "A" * 34 + '-"',
        "_sk_live_" + "a" * 24,
    ],
)
def test_find_secrets_detects_underscore_adjacent_tokens(added_line):
    assert list(check_secrets.find_secrets(_diff(added_line)))


def test_placeholder_exemption_requires_an_exact_known_value():
    assert not list(
        check_secrets.find_secrets(_diff("AKIAIOSFODNN7EXAMPLE"))
    )
    assert list(check_secrets.find_secrets(_diff("AKIAEXAMPLE123456789")))


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
def test_main_scans_a_tracked_symlink_replaced_by_a_regular_file(
    tmp_path, monkeypatch
):
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test User")
    (tmp_path / "target").write_text("not a credential\n")
    staged = tmp_path / "credential"
    staged.symlink_to("target")
    git("add", "credential")
    git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "add symlink")

    staged.unlink()
    staged.write_text("MY_AKIAQWERTYUIOPASDFGH\n")
    git("add", "credential")

    assert check_secrets.main() == 1


@pytest.mark.parametrize(
    "header, expected_path",
    [
        (b'+++ "b/unicod\\303\\251"\n', "unicodé"),
        (b"+++ b/two words\t\n", "two words"),
    ],
)
def test_find_secrets_decodes_git_paths(header, expected_path):
    """Quoted escapes and space-path tab delimiters must not leak into reports."""
    diff = (
        b"diff --git a/example b/example\n"
        b"--- /dev/null\n"
        + header
        + b"@@ -0,0 +1 @@\n"
        b"+MY_AKIAQWERTYUIOPASDFGH\n"
    )

    assert list(check_secrets.find_secrets(diff)) == [
        (expected_path, 1, "AWS access key ID")
    ]


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_main_scans_utf16_encoded_credentials(tmp_path, monkeypatch, encoding):
    """Staged UTF-16 content must still expose and block credential tokens."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    (tmp_path / "encoded.txt").write_bytes(
        "MY_AKIAQWERTYUIOPASDFGH\n".encode(encoding)
    )
    git("add", "encoded.txt")

    assert check_secrets.main() == 1


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_main_maps_utf16_diagnostics_to_decoded_source_lines(
    tmp_path, monkeypatch, capsys, encoding
):
    """Embedded LF bytes must not shift a UTF-16 credential's reported line."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    (tmp_path / "encoded.txt").write_bytes(
        "上\n中AKIAQWERTYUIOPASDFGH\n".encode(encoding)
    )
    git("add", "encoded.txt")

    assert check_secrets.main() == 1
    captured = capsys.readouterr()
    assert "encoded.txt:2: AWS access key ID" in captured.err
