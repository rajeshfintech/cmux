#!/usr/bin/env python3
"""
Regression test: `cmux claude-teams` caps the teammate panes in the lead's
workspace and puts further teammates in overflow workspaces.

With CMUX_CLAUDE_TEAMS_MAX_PANES=2 and five teammates spawned through the tmux
shim (`split-window -t $TMUX_PANE -h -d -P -F '#{pane_id}'`):

  lead workspace "demo-team":       [Lead] [T1]
                                           [T2]
  overflow "demo-team · team 2":    [T3] [T4]        (T3 reuses the initial surface)
  overflow "demo-team · team 3":    [T5]

`list-panes` on the lead's window also reports the overflow teammate panes, so
Claude Code keeps seeing every teammate. With the cap at 0, or outside a
claude-teams launch (no CMUX_CLAUDE_TEAMS_CMUX_BIN), every teammate still
splits into the lead workspace.
"""

from __future__ import annotations

import json
import os
import socketserver
import subprocess
import tempfile
import threading
from pathlib import Path

from claude_teams_test_utils import resolve_cmux_cli, socket_request_method, stable_tmux_numeric_id
from fake_socket_env import cli_environment, unwrap_capability

LEAD_WORKSPACE_ID = "11111111-1111-4111-8111-111111111111"
WINDOW_ID = "22222222-2222-4222-8222-222222222222"
LEAD_PANE_ID = "33333333-3333-4333-8333-333333333333"
LEAD_SURFACE_ID = "44444444-4444-4444-8444-444444444444"
TAB_ID = "55555555-5555-4555-8555-555555555555"


def tmux_pane_id(pane_uuid: str) -> str:
    return f"%{stable_tmux_numeric_id(pane_uuid)}"


class FakeCmuxState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.counter = 0
        self.requests: list[str] = []
        self.unsupported: list[str] = []
        self.split_calls: list[dict] = []
        self.create_calls: list[dict] = []
        self.rename_calls: list[dict] = []
        self.equalize_calls: list[dict] = []
        self.send_text_calls: list[dict] = []
        self.groups: list[dict] = []
        self.group_create_calls: list[dict] = []
        self.groups_supported = True
        self.group_vanishes_before_create = False
        self.workspaces: list[dict] = [
            {"id": LEAD_WORKSPACE_ID, "ref": "workspace:1", "index": 1, "title": "demo-team"}
        ]
        self.panes: list[dict] = [
            {"id": LEAD_PANE_ID, "ref": "pane:1", "index": 1,
             "workspace_id": LEAD_WORKSPACE_ID, "surface_ids": [LEAD_SURFACE_ID]}
        ]
        self.surfaces: list[dict] = [
            {"id": LEAD_SURFACE_ID, "ref": "surface:1", "pane_id": LEAD_PANE_ID,
             "workspace_id": LEAD_WORKSPACE_ID, "title": "leader"}
        ]
        self.current_workspace_id = LEAD_WORKSPACE_ID
        self.current_pane_id = LEAD_PANE_ID
        self.current_surface_id = LEAD_SURFACE_ID

    # ---- id helpers -------------------------------------------------------
    def _new_ids(self) -> tuple[str, str, int]:
        self.counter += 1
        n = self.counter
        pane_id = f"aa{n:06d}-0000-4000-8000-{n:012d}"
        surface_id = f"bb{n:06d}-0000-4000-8000-{n:012d}"
        return pane_id, surface_id, n

    def _workspace(self, handle: object) -> dict:
        key = str(handle or self.current_workspace_id)
        for ws in self.workspaces:
            if key in (ws["id"], ws["ref"], str(ws["index"])):
                return ws
        raise KeyError(f"Unknown workspace: {key}")

    def _pane(self, handle: str) -> dict:
        for p in self.panes:
            if handle in (p["id"], p["ref"]):
                return p
        raise KeyError(f"Unknown pane: {handle}")

    def _surface(self, handle: str) -> dict:
        for s in self.surfaces:
            if handle in (s["id"], s["ref"]):
                return s
        raise KeyError(f"Unknown surface: {handle}")

    def _add_pane(self, workspace_id: str, title: str) -> tuple[dict, dict]:
        pane_id, surface_id, n = self._new_ids()
        pane = {"id": pane_id, "ref": f"pane:{n + 1}", "index": n + 1,
                "workspace_id": workspace_id, "surface_ids": [surface_id]}
        surface = {"id": surface_id, "ref": f"surface:{n + 1}", "pane_id": pane_id,
                   "workspace_id": workspace_id, "title": title}
        self.panes.append(pane)
        self.surfaces.append(surface)
        return pane, surface

    def panes_in(self, workspace_id: str) -> list[dict]:
        return [p for p in self.panes if p["workspace_id"] == workspace_id]

    def add_group(self, name: str, members: list[str]) -> dict:
        index = len(self.groups) + 1
        group = {"id": f"dd{index:06d}-0000-4000-8000-{index:012d}", "name": name,
                 "anchor_workspace_id": members[0], "member_workspace_ids": list(members)}
        self.groups.append(group)
        return group

    def initial_surface_of(self, workspace_id: str) -> str:
        return self.panes_in(workspace_id)[0]["surface_ids"][0]

    # ---- protocol ---------------------------------------------------------
    def handle(self, method: str, params: dict) -> dict:
        with self.lock:
            self.requests.append(method)
            if method == "system.identify":
                ws = self._workspace(self.current_workspace_id)
                return {
                    "socket_path": str(params.get("socket_path", "")),
                    "focused": {
                        "workspace_id": ws["id"], "workspace_ref": ws["ref"],
                        "window_id": WINDOW_ID, "window_ref": "window:1",
                        "pane_id": self.current_pane_id,
                        "pane_ref": self._pane(self.current_pane_id)["ref"],
                        "surface_id": self.current_surface_id,
                        "surface_ref": self._surface(self.current_surface_id)["ref"],
                        "tab_id": TAB_ID, "tab_ref": "tab:1",
                        "surface_type": "terminal", "is_browser_surface": False,
                    },
                }
            if method == "workspace.current":
                ws = self._workspace(self.current_workspace_id)
                return {"workspace_id": ws["id"], "workspace_ref": ws["ref"]}
            if method == "workspace.list":
                return {"workspaces": [
                    {"id": ws["id"], "ref": ws["ref"], "index": ws["index"], "title": ws["title"],
                     "selected": ws["id"] == self.current_workspace_id}
                    for ws in self.workspaces
                ]}
            if method == "window.list":
                return {"windows": [{"id": WINDOW_ID, "ref": "window:1",
                                     "workspace_id": self.current_workspace_id,
                                     "workspace_ref": self._workspace(self.current_workspace_id)["ref"]}]}
            if method.startswith("workspace.group.") and not self.groups_supported:
                raise LookupError(f"Unsupported fake cmux method: {method}")
            if method == "workspace.group.list":
                return {"groups": [dict(g) for g in self.groups]}
            if method == "workspace.group.create":
                self.group_create_calls.append(dict(params))
                return {"group": self.add_group(params["name"], params["child_workspace_ids"]),
                        "created": True}
            if method == "workspace.create":
                self.create_calls.append(dict(params))
                group = None
                if params.get("group_id") is not None:
                    if self.group_vanishes_before_create:
                        self.groups = []
                    group = next((g for g in self.groups if g["id"] == params["group_id"]), None)
                    if group is None:
                        raise LookupError("not_found: Group not found")
                index = len(self.create_calls) + 1  # never reused after a close
                ws_id = f"cc{index:06d}-0000-4000-8000-{index:012d}"
                ws = {"id": ws_id, "ref": f"workspace:{index}", "index": index, "title": "Terminal"}
                self.workspaces.append(ws)
                if group is not None:
                    group["member_workspace_ids"].append(ws_id)
                pane, surface = self._add_pane(ws_id, "shell")
                if params.get("focus") is True:
                    self.current_workspace_id = ws_id
                return {"workspace_id": ws_id, "workspace_ref": ws["ref"],
                        "pane_id": pane["id"], "surface_id": surface["id"]}
            if method == "workspace.rename":
                self.rename_calls.append(dict(params))
                self._workspace(params.get("workspace_id"))["title"] = str(params.get("title", ""))
                return {"ok": True}
            if method == "pane.list":
                ws = self._workspace(params.get("workspace_id"))
                panes = self.panes_in(ws["id"])
                return {
                    "panes": [
                        {
                            "id": p["id"], "ref": p["ref"], "index": p["index"],
                            "surface_ids": list(p["surface_ids"]),
                            "selected_surface_id": p["surface_ids"][0],
                            "focused": p["id"] == self.current_pane_id,
                            "columns": 100, "rows": 40,
                            "cell_width_points": 10, "cell_height_points": 20,
                            "pixel_frame": {"x": 0 if i == 0 else 600, "y": 100 * i,
                                            "width": 600, "height": 800},
                        }
                        for i, p in enumerate(panes)
                    ],
                    "container_frame": {"width": 1400, "height": 800},
                }
            if method == "pane.surfaces":
                pane = self._pane(str(params.get("pane_id") or ""))
                return {"surfaces": [{"id": sid, "selected": i == 0}
                                     for i, sid in enumerate(pane["surface_ids"])]}
            if method == "surface.current":
                ws = self._workspace(params.get("workspace_id"))
                if ws["id"] == self.current_workspace_id:
                    pane_id, surface_id = self.current_pane_id, self.current_surface_id
                else:
                    first = self.panes_in(ws["id"])[0]
                    pane_id, surface_id = first["id"], first["surface_ids"][0]
                return {"workspace_id": ws["id"], "workspace_ref": ws["ref"],
                        "pane_id": pane_id, "pane_ref": self._pane(pane_id)["ref"],
                        "surface_id": surface_id, "surface_ref": self._surface(surface_id)["ref"]}
            if method == "surface.list":
                ws = self._workspace(params.get("workspace_id"))
                listed = [s for s in self.surfaces if s["workspace_id"] == ws["id"]]
                # The live app's surface.list can lag behind a split that just
                # returned: hide a freshly split surface from its first listing,
                # so the CLI must take the new pane id from the split reply.
                visible = [s for s in listed if not s.pop("lagging", False)]
                return {"surfaces": [
                    {"id": s["id"], "ref": s["ref"], "title": s["title"], "pane_id": s["pane_id"],
                     "pane_ref": self._pane(s["pane_id"])["ref"], "type": "terminal"}
                    for s in visible
                ]}
            if method == "surface.split":
                source = self._surface(str(params.get("surface_id", "")))
                pane, surface = self._add_pane(source["workspace_id"], "teammate")
                surface["lagging"] = True
                self.split_calls.append({
                    "workspace_id": source["workspace_id"],
                    "surface_id": source["id"],
                    "direction": str(params.get("direction", "")),
                    "focus": params.get("focus"),
                    "new_pane_id": pane["id"],
                    "new_surface_id": surface["id"],
                })
                if params.get("focus") is True:
                    self.current_pane_id, self.current_surface_id = pane["id"], surface["id"]
                return {"surface_id": surface["id"], "pane_id": pane["id"]}
            if method == "surface.close":
                surface = self._surface(str(params.get("surface_id", "")))
                siblings = [s for s in self.surfaces if s["workspace_id"] == surface["workspace_id"]]
                if len(siblings) == 1:
                    # What the live app answers; only workspace.close removes it.
                    raise LookupError("invalid_state: Cannot close the last surface")
                self.surfaces.remove(surface)
                self.panes = [p for p in self.panes if p["id"] != surface["pane_id"]]
                return {"ok": True}
            if method == "workspace.close":
                ws = self._workspace(params.get("workspace_id"))
                self.workspaces.remove(ws)
                self.surfaces = [s for s in self.surfaces if s["workspace_id"] != ws["id"]]
                self.panes = [p for p in self.panes if p["workspace_id"] != ws["id"]]
                return {"ok": True}
            if method == "surface.send_text":
                self.send_text_calls.append(dict(params))
                return {"ok": True}
            if method == "workspace.equalize_splits":
                self.equalize_calls.append(dict(params))
                return {"ok": True}
            if method in ("pane.resize", "surface.focus", "pane.focus"):
                return {"ok": True}
            self.unsupported.append(method)
            raise LookupError(f"Unsupported fake cmux method: {method}")


class FakeCmuxUnixServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True

    def __init__(self, socket_path: str, state: FakeCmuxState) -> None:
        self.state = state
        super().__init__(socket_path, FakeCmuxHandler)


class FakeCmuxHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        while True:
            line = self.rfile.readline()
            if not line:
                return
            request = json.loads(unwrap_capability(line.decode("utf-8")))
            method = socket_request_method(request)
            if method is None:
                self.wfile.write(b"ERROR: malformed request\n")
                self.wfile.flush()
                continue
            try:
                response = {"ok": True, "id": request.get("id"),
                            "result": self.server.state.handle(method, request.get("params", {}))}
            except (KeyError, LookupError) as exc:
                response = {"ok": False, "id": request.get("id"),
                            "error": {"code": "not_found", "message": str(exc)}}
            self.wfile.write((json.dumps(response) + "\n").encode("utf-8"))
            self.wfile.flush()


class Scenario:
    """One fake app, one test-owned HOME, and a runner for tmux shim calls."""

    def __init__(self, root: Path, cli_path: str, extra_env: dict[str, str]) -> None:
        self.cli_path = cli_path
        self.home = root / "home"
        self.home.mkdir(parents=True)
        self.cwd = root / "project"
        self.cwd.mkdir()
        self.state = FakeCmuxState()
        socket_path = root / "fake-cmux.sock"
        self.server = FakeCmuxUnixServer(str(socket_path), self.state)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.env = cli_environment(socket_path, home=self.home)
        self.env["CMUX_WORKSPACE_ID"] = LEAD_WORKSPACE_ID
        self.env["CMUX_SURFACE_ID"] = LEAD_SURFACE_ID
        self.env["TMUX_PANE"] = tmux_pane_id(LEAD_PANE_ID)
        for key in ("CMUX_CLAUDE_TEAMS_CMUX_BIN", "CMUX_CLAUDE_TEAMS_MAX_PANES"):
            self.env.pop(key, None)
        self.env.update(extra_env)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def tmux(self, *args: str) -> str:
        proc = subprocess.run([self.cli_path, "__tmux-compat", *args], capture_output=True,
                              text=True, check=False, env=self.env, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"tmux {' '.join(args)} exited {proc.returncode}: "
                                 f"stdout={proc.stdout.strip()!r} stderr={proc.stderr.strip()!r}")
        return proc.stdout.strip()

    def spawn_teammate(self) -> str:
        return self.tmux("split-window", "-t", tmux_pane_id(LEAD_PANE_ID), "-h", "-d",
                         "-c", str(self.cwd), "-P", "-F", "#{pane_id}", "cat")

    def store(self) -> dict:
        path = self.home / ".cmuxterm" / "tmux-compat-store.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def check(condition: bool, message: str, failures: list[str]) -> None:
    if not condition:
        failures.append(message)


def run_overflow_case(root: Path, cli_path: str) -> list[str]:
    failures: list[str] = []
    sc = Scenario(root, cli_path, {"CMUX_CLAUDE_TEAMS_CMUX_BIN": cli_path,
                                   "CMUX_CLAUDE_TEAMS_MAX_PANES": "2"})
    try:
        ids = [sc.spawn_teammate() for _ in range(5)]
        window_target = sc.tmux("display-message", "-t", tmux_pane_id(LEAD_PANE_ID), "-p",
                                "#{session_name}:#{window_index}")
        listed = sc.tmux("list-panes", "-t", window_target, "-F", "#{pane_id}").splitlines()
    except AssertionError as exc:
        sc.close()
        return [f"overflow case: {exc}"]
    sc.close()
    st = sc.state

    lead_splits = [c for c in st.split_calls if c["workspace_id"] == LEAD_WORKSPACE_ID]
    check(len(lead_splits) == 2,
          f"expected 2 splits in the lead workspace (cap 2), got {len(lead_splits)}: {lead_splits}", failures)
    if len(lead_splits) >= 2:
        check(lead_splits[0]["surface_id"] == LEAD_SURFACE_ID and lead_splits[0]["direction"] == "right",
              f"T1 should split right of the lead: {lead_splits[0]}", failures)
        check(lead_splits[1]["surface_id"] == lead_splits[0]["new_surface_id"]
              and lead_splits[1]["direction"] == "down",
              f"T2 should stack down from T1 (main-vertical): {lead_splits[1]}", failures)

    check(len(st.create_calls) == 2, f"expected 2 workspace.create calls, got {st.create_calls}", failures)
    for call in st.create_calls:
        check(call.get("focus") is False, f"overflow workspace.create must pass focus=false: {call}", failures)
        cwd = call.get("cwd")
        check(cwd in (str(sc.cwd), os.path.realpath(sc.cwd)),
              f"overflow workspace.create should carry the teammate cwd {sc.cwd}: {call}", failures)
    titles = [c.get("title") for c in st.rename_calls]
    check(titles == ["demo-team · team 2", "demo-team · team 3"],
          f"expected overflow titles ['demo-team · team 2', 'demo-team · team 3'], got {titles}", failures)

    overflow_ws = [ws["id"] for ws in st.workspaces if ws["id"] != LEAD_WORKSPACE_ID]
    if len(overflow_ws) != 2:
        failures.append(f"expected 2 overflow workspaces, got {overflow_ws}")
        return [f"overflow case: {f}" for f in failures]
    ws_a, ws_b = overflow_ws
    a_initial_surface = st.initial_surface_of(ws_a)
    a_initial_pane = st.panes_in(ws_a)[0]["id"]
    b_initial_surface = st.initial_surface_of(ws_b)
    b_initial_pane = st.panes_in(ws_b)[0]["id"]

    a_splits = [c for c in st.split_calls if c["workspace_id"] == ws_a]
    b_splits = [c for c in st.split_calls if c["workspace_id"] == ws_b]
    check(len(a_splits) == 1 and a_splits[0]["surface_id"] == a_initial_surface
          and a_splits[0]["direction"] == "right" and a_splits[0]["focus"] is False,
          f"T4 should split right of team 2's first teammate with focus=false: {a_splits}", failures)
    check(b_splits == [], f"T5 should reuse team 3's initial surface without a split: {b_splits}", failures)

    expected_ids = [None, None, tmux_pane_id(a_initial_pane),
                    tmux_pane_id(a_splits[0]["new_pane_id"]) if a_splits else None,
                    tmux_pane_id(b_initial_pane)]
    lead_new = [tmux_pane_id(c["new_pane_id"]) for c in lead_splits]
    expected_ids[0:2] = (lead_new + [None, None])[:2]
    check(ids == expected_ids, f"printed pane ids {ids} != expected {expected_ids}", failures)

    sent_to = [c.get("surface_id") for c in st.send_text_calls]
    check(a_initial_surface in sent_to and b_initial_surface in sent_to,
          f"placeholder text should go to the reused initial surfaces {a_initial_surface}, "
          f"{b_initial_surface}; send_text targets were {sent_to}", failures)

    a_equalize = [c for c in st.equalize_calls if c.get("workspace_id") == ws_a]
    check(any("orientation" not in c for c in a_equalize),
          f"team 2 should be equalized in both orientations: {st.equalize_calls}", failures)

    store = sc.store()
    check(store.get("teamOverflowWorkspaces", {}).get(LEAD_WORKSPACE_ID) == [ws_a, ws_b],
          f"store teamOverflowWorkspaces wrong: {store.get('teamOverflowWorkspaces')}", failures)
    a_new_surface = a_splits[0]["new_surface_id"] if a_splits else None
    check(store.get("teamOverflowSurfaces", {}).get(ws_a) == [a_initial_surface, a_new_surface]
          and store.get("teamOverflowSurfaces", {}).get(ws_b) == [b_initial_surface],
          f"store teamOverflowSurfaces wrong: {store.get('teamOverflowSurfaces')}", failures)
    lead_layout = store.get("mainVerticalLayouts", {}).get(LEAD_WORKSPACE_ID, {})
    if len(lead_splits) >= 2:
        check(lead_layout.get("lastColumnSurfaceId") == lead_splits[1]["new_surface_id"],
              f"overflow spawns must not move the lead's main-vertical column: {lead_layout}", failures)

    expected_listing = [tmux_pane_id(LEAD_PANE_ID), *lead_new, *[i for i in expected_ids[2:] if i]]
    check(listed == expected_listing,
          f"list-panes on the lead window should include overflow teammates: {listed} != {expected_listing}",
          failures)
    return [f"overflow case: {f}" for f in failures]


def run_no_overflow_case(root: Path, cli_path: str, label: str, extra_env: dict[str, str]) -> list[str]:
    sc = Scenario(root, cli_path, extra_env)
    try:
        for _ in range(5):
            sc.spawn_teammate()
    except AssertionError as exc:
        sc.close()
        return [f"{label}: {exc}"]
    sc.close()
    failures: list[str] = []
    st = sc.state
    lead_splits = [c for c in st.split_calls if c["workspace_id"] == LEAD_WORKSPACE_ID]
    check(len(lead_splits) == 5, f"expected all 5 teammates split in the lead workspace, got {len(lead_splits)}",
          failures)
    check(st.create_calls == [], f"expected no workspace.create, got {st.create_calls}", failures)
    check("teamOverflowWorkspaces" not in sc.store() or not sc.store()["teamOverflowWorkspaces"],
          f"expected no overflow store state, got {sc.store().get('teamOverflowWorkspaces')}", failures)
    return [f"{label}: {f}" for f in failures]


def run_teardown_case(root: Path, cli_path: str) -> list[str]:
    """Killing the last teammate closes its overflow workspace, and only then."""
    failures: list[str] = []
    sc = Scenario(root, cli_path, {"CMUX_CLAUDE_TEAMS_CMUX_BIN": cli_path,
                                   "CMUX_CLAUDE_TEAMS_MAX_PANES": "2"})
    st = sc.state

    def titles() -> list[str]:
        return [ws["title"] for ws in st.workspaces]

    try:
        ids = [sc.spawn_teammate() for _ in range(5)]
        team2, team3 = "demo-team · team 2", "demo-team · team 3"
        sc.tmux("kill-pane", "-t", ids[2])
        check(titles() == ["demo-team", team2, team3],
              f"team 2 must stay open while T4 is alive: {titles()}", failures)
        sc.tmux("kill-pane", "-t", ids[3])
        check(titles() == ["demo-team", team3],
              f"killing team 2's last teammate should close it: {titles()}", failures)
        sc.spawn_teammate()
        check(titles() == ["demo-team", team3], f"next teammate should fill team 3: {titles()}", failures)
        reopened = sc.spawn_teammate()
        check(titles() == ["demo-team", team3, team2],
              f"a new overflow workspace should take the free number 2: {titles()}", failures)
        # A pane the user opened there keeps the workspace alive.
        with st.lock:
            st._add_pane(st.workspaces[-1]["id"], "user shell")
        sc.tmux("kill-pane", "-t", reopened)
        check(titles() == ["demo-team", team3, team2],
              f"a workspace holding the user's own pane must not be closed: {titles()}", failures)
    except AssertionError as exc:
        failures.append(str(exc))
    sc.close()
    return [f"teardown case: {f}" for f in failures]


def run_group_case(root: Path, cli_path: str, label: str, setup) -> list[str]:
    """Overflow workspaces share the lead's group, whoever made the group."""
    failures: list[str] = []
    sc = Scenario(root, cli_path, {"CMUX_CLAUDE_TEAMS_CMUX_BIN": cli_path,
                                   "CMUX_CLAUDE_TEAMS_MAX_PANES": "1"})
    st = sc.state
    setup(st)
    groups_before = len(st.groups)
    try:
        ids = [sc.spawn_teammate() for _ in range(3)]
    except AssertionError as exc:
        sc.close()
        return [f"{label}: {exc}"]
    sc.close()

    overflow_ws = [ws["id"] for ws in st.workspaces if ws["id"] != LEAD_WORKSPACE_ID]
    check(len(set(ids)) == 3 and len(overflow_ws) == 2,
          f"expected 3 teammates and 2 overflow workspaces, got {ids} in {overflow_ws}", failures)
    if st.group_vanishes_before_create:
        return [f"{label}: {f}" for f in failures]
    if not st.groups_supported:
        check(all("group_id" not in c for c in st.create_calls),
              f"no group to name in workspace.create: {st.create_calls}", failures)
        return [f"{label}: {f}" for f in failures]

    check(all(c.get("group_placement") == "end" and c.get("focus") is False for c in st.create_calls),
          f"grouped workspaces should open last and unfocused: {st.create_calls}", failures)
    check(len(st.group_create_calls) == (0 if groups_before else 1),
          f"unexpected workspace.group.create calls: {st.group_create_calls}", failures)
    check(len(st.groups) == 1, f"expected one group, got {st.groups}", failures)
    if st.groups:
        check(st.groups[0]["member_workspace_ids"] == [LEAD_WORKSPACE_ID, *overflow_ws],
              f"group should hold the lead, then its overflow workspaces: {st.groups[0]}", failures)
    if st.group_create_calls:
        check(st.group_create_calls[0]["name"] == "demo-team",
              f"group should take the lead's title: {st.group_create_calls[0]}", failures)
    return [f"{label}: {f}" for f in failures]


def main() -> int:
    try:
        cli_path = resolve_cmux_cli()
    except Exception as exc:
        print(f"FAIL: {exc}")
        return 1

    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="cmux-claude-teams-overflow-") as td:
        root = Path(td)
        (root / "a").mkdir()
        (root / "b").mkdir()
        (root / "c").mkdir()
        (root / "d").mkdir()
        for name in ("e", "f", "g", "h"):
            (root / name).mkdir()
        failures += run_overflow_case(root / "a", cli_path)
        failures += run_teardown_case(root / "d", cli_path)
        failures += run_group_case(root / "e", cli_path, "ungrouped lead", lambda st: None)
        failures += run_group_case(root / "f", cli_path, "lead already grouped",
                                   lambda st: st.add_group("mine", [LEAD_WORKSPACE_ID]))
        failures += run_group_case(root / "g", cli_path, "groups unavailable",
                                   lambda st: setattr(st, "groups_supported", False))
        failures += run_group_case(root / "h", cli_path, "group removed mid-spawn",
                                   lambda st: setattr(st, "group_vanishes_before_create", True))
        failures += run_no_overflow_case(root / "b", cli_path, "cap 0 disables overflow",
                                         {"CMUX_CLAUDE_TEAMS_CMUX_BIN": cli_path,
                                          "CMUX_CLAUDE_TEAMS_MAX_PANES": "0"})
        failures += run_no_overflow_case(root / "c", cli_path, "outside claude-teams",
                                         {"CMUX_CLAUDE_TEAMS_MAX_PANES": "2"})

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1
    print("PASS: claude-teams caps lead-workspace teammate panes and overflows into team workspaces")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
