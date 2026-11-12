from vlow import instances

PS = """\
  101 /Applications/vlow.app/Contents/MacOS/vlow
  102 /Users/u/code/vlow/dist/vlow.app/Contents/MacOS/vlow -m vlow
  103 /Users/u/code/vlow/.venv/bin/vlow
  104 /opt/homebrew/bin/python3.12 -m vlow
  105 /Users/u/code/vlow/.venv/bin/vlow status
  106 /opt/homebrew/bin/python3.12 -m vlow status
  107 /usr/bin/vim vlow
  108 /bin/zsh -c vlow
garbage line
"""


def test_parse_finds_every_menubar_copy():
    found = instances.parse(PS)
    assert [i.pid for i in found] == [101, 102, 103, 104]
    assert found[1].path == "/Users/u/code/vlow/dist/vlow.app/Contents/MacOS/vlow"
    assert found[3].path == "/opt/homebrew/bin/python3.12"


def test_parse_skips_cli_subcommands():
    pids = {i.pid for i in instances.parse(PS)}
    assert not pids & {105, 106, 107, 108}


def test_parse_excludes_self():
    assert 102 not in {i.pid for i in instances.parse(PS, exclude=102)}


def test_describe_names_pid_and_path():
    assert instances.Instance(7, "/a/vlow").describe() == "pid 7: /a/vlow"
