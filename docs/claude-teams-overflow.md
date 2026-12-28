# Claude Teams overflow workspaces

`cmux claude-teams` opens each named teammate in its own pane. Claude Code
stacks them in one column beside the lead, so with six or eight teammates every
pane is too short to read. Past a cap, cmux opens further teammates in companion
workspaces instead.

## Behavior

With the default cap of 4, a team of 10 opens as:

| Workspace | Contents |
| --- | --- |
| `<lead>` | the lead and teammates 1-4, in the usual column |
| `<lead> · team 2` | teammates 5-8, in two columns |
| `<lead> · team 3` | teammates 9-10 |

- New workspaces open in the background; focus stays on the lead.
- Team workspaces join the lead's sidebar group. If the lead has none, cmux
  creates one named after the lead's workspace, with the lead as its header, so
  the lead's sidebar row shows the group's name. The group stays after the team
  ends and is reused; right-click its header and choose Ungroup Workspaces to
  remove it.
- A free slot is reused before another workspace is opened. The cap counts every
  pane beside the lead, including ones you opened yourself.
- A team workspace closes when its last teammate exits. It stays open if you
  opened a pane of your own in it.

## Configuration

Set `CMUX_CLAUDE_TEAMS_MAX_PANES` before launching:

```sh
CMUX_CLAUDE_TEAMS_MAX_PANES=6 cmux claude-teams
```

| Value | Effect |
| --- | --- |
| unset, or not a number | 4 teammates per workspace |
| 1 or more | that many teammates per workspace |
| 0 or less | overflow off; every teammate opens beside the lead |

The setting applies only to `cmux claude-teams`, not to other launchers that use
the tmux shim.

To build and install the CLI from a clone, see
[cmux CLI for Claude teams](../scripts/claude-teams-cli/README.md).

## Design

Claude Code addresses a teammate only by its tmux pane id. cmux derives that id
from the pane, not the tab, so two teammates in tabs of one pane would share an
id and receive each other's commands. Pane ids already resolve across
workspaces, so separate workspaces need no change to addressing.

Messages and the shared task list go through files under `~/.claude/teams/`, so
they do not depend on where a pane is.

`list-panes` on the lead's window also reports its overflow panes. Claude Code
may use that list to decide whether a teammate still exists.

The shim records overflow workspaces and their teammates in
`~/.cmuxterm/tmux-compat-store.json` (`teamOverflowWorkspaces` and
`teamOverflowSurfaces`). Entries whose workspace or surface is gone are dropped
on the next overflow spawn.

## Limits

- Teammates spawned at the same instant can exceed the lead workspace's cap by
  one, because an ordinary split is not made under the store lock.
- As in the lead's workspace, cmux refuses `kill-pane` while the teammate's
  process is still running. The pane closes when the process exits.

Code: `CLI/CMUXCLI+ClaudeTeamsOverflow.swift`. Test:
`tests/test_cli_claude_teams_overflow_workspaces.py`.
