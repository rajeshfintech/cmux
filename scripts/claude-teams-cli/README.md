# cmux CLI for Claude teams

Builds the cmux command-line tool from this checkout and installs it beside the
cmux app, so `claude-teams` launches use the code on this branch. The app itself
is not rebuilt or changed.

What this branch adds: past a set number of teammates, new ones open in
"<lead> · team 2", "<lead> · team 3" and so on, instead of shrinking every pane.
See [Claude Teams overflow workspaces](../../docs/claude-teams-overflow.md).

## Requirements

- macOS 14 or later, with the cmux app installed
- Xcode 26, opened once or with its license accepted
  (`sudo xcodebuild -license accept`). The Command Line Tools alone are not enough.
- `git`, `python3`, and Claude Code (`claude`) on your `PATH`
- Network access for the first build, and about 8 GB of free disk

## Build

```sh
git clone --filter=blob:none --branch feat/claude-teams-overflow-workspaces \
  https://github.com/rajeshfintech/cmux.git
cd cmux
./scripts/claude-teams-cli/build.sh --check   # prerequisites only
./scripts/claude-teams-cli/build.sh
```

The script fetches the two dependencies the project needs, builds the CLI, runs
the claude-teams tests against it, and installs it to `~/bin/cmux-fixed` only if
they pass. Use `--output PATH` for another location. Logs and build products are
in `~/Library/Caches/cmux-claude-teams-cli`.

## Use

Run this in a terminal inside cmux:

```sh
CMUX_CLAUDE_TEAMS_MAX_PANES=8 "$HOME/bin/cmux-fixed" claude-teams
```

Or add a function to your shell profile:

```sh
cmux-teams() {
  CMUX_CLAUDE_TEAMS_MAX_PANES="${CMUX_CLAUDE_TEAMS_MAX_PANES:-8}" \
    "$HOME/bin/cmux-fixed" claude-teams "$@"
}
```

`CMUX_CLAUDE_TEAMS_MAX_PANES` is the most teammates per workspace: 4 when unset,
and `0` turns overflow off. It is read at launch, so restart a session to change
it. Every pane beside the lead counts, including ones you opened yourself.

If teammates do not open in panes, set `"teammateMode": "auto"` in
`~/.claude/settings.json`.

To try it, start a session with the cap at 4 and ask for "a demo team of 7
teammates". With no other panes open, four appear beside the lead and three in
"team 2".

## Update or go back

```sh
git pull && ./scripts/claude-teams-cli/build.sh   # update
mv ~/bin/cmux-fixed.previous ~/bin/cmux-fixed     # previous build
```

After a cmux app update, pull and build again if team launches start failing.
