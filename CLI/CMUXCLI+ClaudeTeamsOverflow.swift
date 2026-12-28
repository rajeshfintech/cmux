import Foundation

/// claude-teams overflow workspaces.
///
/// Claude Code stacks every teammate in one column beside the lead, so past a
/// handful of teammates each pane is too short to read. Once the lead's
/// workspace holds `CMUX_CLAUDE_TEAMS_MAX_PANES` teammate panes (default 4),
/// further teammates open in companion workspaces named "<lead> · team 2",
/// "· team 3", ..., laid out in two columns, in the lead's workspace group.
///
/// Claude Code addresses a teammate only by its tmux pane id, and pane ids
/// resolve in any workspace, so respawn-pane, send-keys and kill-pane keep
/// working. `list-panes` on the lead's window also reports the overflow panes
/// (see ``claudeTeamsOverflowPaneTargets(leadWorkspaceId:client:)``) so the
/// lead still sees every teammate it started.
extension CMUXCLI {
    static let claudeTeamsMaxPanesEnvironmentKey = "CMUX_CLAUDE_TEAMS_MAX_PANES"
    static let claudeTeamsDefaultMaxPanes = 4

    /// Teammate panes allowed per workspace, or nil when overflow is off:
    /// outside a claude-teams launch, or when the cap is set to 0 or less.
    func claudeTeamsOverflowCap(
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> Int? {
        guard let cmuxBin = environment["CMUX_CLAUDE_TEAMS_CMUX_BIN"], !cmuxBin.isEmpty else {
            return nil
        }
        let raw = environment[Self.claudeTeamsMaxPanesEnvironmentKey]?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard let value = Int(raw) else { return Self.claudeTeamsDefaultMaxPanes }
        return value > 0 ? value : nil
    }

    /// Places the next teammate in an overflow workspace when the lead's
    /// workspace is full. Returns nil when the teammate belongs in the lead's
    /// workspace, so the caller runs the ordinary split.
    func claudeTeamsOverflowSpawn(
        leadWorkspaceId: String,
        cap: Int,
        workingDirectory: String?,
        client: SocketClient
    ) throws -> (workspaceId: String, surfaceId: String, paneId: String)? {
        guard try claudeTeamsTeammatePaneCount(leadWorkspaceId: leadWorkspaceId, client: client) >= cap else {
            return nil
        }
        // Hold the store lock across the choice and the creation, so teammates
        // spawned together do not both create (or both fill) the same slot.
        return try withLockedTmuxCompatStore { store in
            let workspaces = try claudeTeamsWorkspaceTitles(client: client)
            var overflowIds = (store.teamOverflowWorkspaces[leadWorkspaceId] ?? [])
                .filter { workspaces[$0] != nil }
            for overflowId in Array(store.teamOverflowSurfaces.keys) where workspaces[overflowId] == nil {
                store.teamOverflowSurfaces.removeValue(forKey: overflowId)
            }

            var targetWorkspaceId: String?
            var surfaces: [String] = []
            for overflowId in overflowIds {
                let live = try claudeTeamsLiveSurfaces(
                    store.teamOverflowSurfaces[overflowId] ?? [],
                    workspaceId: overflowId,
                    client: client
                )
                store.teamOverflowSurfaces[overflowId] = live
                if !live.isEmpty, live.count < cap {
                    targetWorkspaceId = overflowId
                    surfaces = live
                    break
                }
            }

            let workspaceId: String
            let surfaceId: String
            var paneId: String?
            if let targetWorkspaceId {
                workspaceId = targetWorkspaceId
                // Two columns: the second teammate goes right of the first,
                // later ones under the teammate two places earlier.
                let anchor = surfaces.count == 1 ? surfaces[0] : surfaces[surfaces.count - 2]
                var params: [String: Any] = [
                    "workspace_id": workspaceId,
                    "surface_id": anchor,
                    "direction": surfaces.count == 1 ? "right" : "down",
                    "focus": false,
                ]
                if let workingDirectory { params["working_directory"] = workingDirectory }
                let created = try client.sendV2(method: "surface.split", params: params)
                guard let newSurfaceId = created["surface_id"] as? String else {
                    throw CLIError(message: "surface.split did not return surface_id")
                }
                surfaceId = newSurfaceId
                // Take the pane from the split reply: surface.list can lag
                // behind a split that just happened, and a missing pane id
                // would make -P report the focused pane instead (another
                // teammate's), sending this teammate's commands there.
                paneId = created["pane_id"] as? String
                _ = try? client.sendV2(method: "workspace.equalize_splits", params: [
                    "workspace_id": workspaceId
                ])
            } else {
                // A workspace whose recorded teammates all exited is dropped
                // rather than reused: its remaining pane belongs to the user.
                overflowIds.removeAll { (store.teamOverflowSurfaces[$0] ?? []).isEmpty }
                var params: [String: Any] = ["focus": false]
                if let workingDirectory { params["cwd"] = workingDirectory }
                // Grouping is cosmetic: without it the teammate still opens.
                if let groupId = try? claudeTeamsGroupId(
                    leadWorkspaceId: leadWorkspaceId,
                    leadTitle: workspaces[leadWorkspaceId] ?? "",
                    client: client
                ) {
                    params["group_id"] = groupId
                    params["group_placement"] = "end"
                }
                let created: [String: Any]
                do {
                    created = try client.sendV2(method: "workspace.create", params: params)
                } catch let error as CLIError where error.v2Code == "not_found" && params["group_id"] != nil {
                    // The group was removed after the lookup; nothing was created.
                    params["group_id"] = nil
                    params["group_placement"] = nil
                    created = try client.sendV2(method: "workspace.create", params: params)
                }
                guard let newWorkspaceId = created["workspace_id"] as? String else {
                    throw CLIError(message: "workspace.create did not return workspace_id")
                }
                workspaceId = newWorkspaceId
                let leadTitle = workspaces[leadWorkspaceId] ?? ""
                // Lowest number not in use: an earlier team may have closed
                // while a later one is still open.
                let openTitles = Set(overflowIds.compactMap { workspaces[$0] })
                var teamNumber = 2
                var title = claudeTeamsOverflowTitle(leadTitle: leadTitle, teamNumber: teamNumber)
                while openTitles.contains(title) {
                    teamNumber += 1
                    title = claudeTeamsOverflowTitle(leadTitle: leadTitle, teamNumber: teamNumber)
                }
                _ = try? client.sendV2(method: "workspace.rename", params: [
                    "workspace_id": workspaceId,
                    "title": title,
                ])
                // The new workspace's own terminal hosts the first teammate.
                guard let initialSurfaceId = try claudeTeamsSurfaceIds(workspaceId: workspaceId, client: client).first else {
                    throw CLIError(message: "workspace.create returned a workspace with no surface")
                }
                surfaceId = initialSurfaceId
                overflowIds.append(workspaceId)
                surfaces = []
            }
            store.teamOverflowSurfaces[workspaceId] = surfaces + [surfaceId]
            store.teamOverflowWorkspaces[leadWorkspaceId] = overflowIds
            if paneId == nil {
                paneId = try tmuxPaneIdForSurface(workspaceId: workspaceId, surfaceId: surfaceId, client: client)
            }
            guard let paneId else {
                throw CLIError(message: "Could not resolve the pane of the new teammate surface")
            }
            return (workspaceId, surfaceId, paneId)
        }
    }

    /// Closes an overflow workspace when `closingSurfaceId` is the last thing
    /// in it. cmux refuses to close a workspace's last surface, so without this
    /// the final teammate's pane would stay behind after shutdown.
    ///
    /// Only a recorded teammate that is alone in its workspace qualifies; a
    /// pane the user opened there keeps the workspace. Returns whether the
    /// workspace was closed.
    func claudeTeamsCloseFinishedOverflowWorkspace(
        workspaceId: String,
        closingSurfaceId: String,
        client: SocketClient
    ) throws -> Bool {
        guard try loadTmuxCompatStore().teamOverflowSurfaces[workspaceId]?.contains(closingSurfaceId) == true,
              try claudeTeamsSurfaceIds(workspaceId: workspaceId, client: client) == [closingSurfaceId] else {
            return false
        }
        _ = try client.sendV2(method: "workspace.close", params: ["workspace_id": workspaceId])
        try withLockedTmuxCompatStore { store in
            store.teamOverflowSurfaces.removeValue(forKey: workspaceId)
            for (leadId, overflowIds) in store.teamOverflowWorkspaces {
                let remaining = overflowIds.filter { $0 != workspaceId }
                store.teamOverflowWorkspaces[leadId] = remaining.isEmpty ? nil : remaining
            }
        }
        return true
    }

    /// The sidebar group that holds the lead's workspace, created around the
    /// lead when it has none. cmux names the group itself if the title is empty.
    private func claudeTeamsGroupId(
        leadWorkspaceId: String,
        leadTitle: String,
        client: SocketClient
    ) throws -> String? {
        // workspace_id routes both calls to the lead's window.
        let payload = try client.sendV2(method: "workspace.group.list", params: ["workspace_id": leadWorkspaceId])
        for group in payload["groups"] as? [[String: Any]] ?? []
            where (group["member_workspace_ids"] as? [String] ?? []).contains(leadWorkspaceId) {
            return group["id"] as? String
        }
        let created = try client.sendV2(method: "workspace.group.create", params: [
            "workspace_id": leadWorkspaceId,
            "name": leadTitle,
            "child_workspace_ids": [leadWorkspaceId],
        ])
        return (created["group"] as? [String: Any])?["id"] as? String
    }

    private func claudeTeamsOverflowTitle(leadTitle: String, teamNumber: Int) -> String {
        let number = String(teamNumber)
        guard !leadTitle.isEmpty else {
            return String(
                localized: "cli.claudeTeams.overflowWorkspace.untitled",
                defaultValue: "team \(number)"
            )
        }
        return String(
            localized: "cli.claudeTeams.overflowWorkspace.title",
            defaultValue: "\(leadTitle) · team \(number)"
        )
    }

    /// Overflow workspaces of `leadWorkspaceId` with live teammates, for
    /// `list-panes` on the lead's window.
    func claudeTeamsOverflowWorkspaceIds(leadWorkspaceId: String) -> [String] {
        guard let store = try? loadTmuxCompatStore() else { return [] }
        return (store.teamOverflowWorkspaces[leadWorkspaceId] ?? [])
            .filter { !(store.teamOverflowSurfaces[$0] ?? []).isEmpty }
    }

    /// Panes beside the lead in its workspace, including any the user opened.
    private func claudeTeamsTeammatePaneCount(leadWorkspaceId: String, client: SocketClient) throws -> Int {
        let payload = try client.sendV2(method: "pane.list", params: ["workspace_id": leadWorkspaceId])
        let panes = (payload["panes"] as? [[String: Any]] ?? []).filter {
            $0["dock_scope"] == nil && tmuxPaneHasTargetableSurface($0)
        }
        return max(0, panes.count - 1)
    }

    private func claudeTeamsWorkspaceTitles(client: SocketClient) throws -> [String: String] {
        let payload = try client.sendV2(method: "workspace.list", params: [:])
        var titles: [String: String] = [:]
        for workspace in payload["workspaces"] as? [[String: Any]] ?? [] {
            guard let id = workspace["id"] as? String else { continue }
            titles[id] = ((workspace["title"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return titles
    }

    private func claudeTeamsSurfaceIds(workspaceId: String, client: SocketClient) throws -> [String] {
        let payload = try client.sendV2(method: "surface.list", params: ["workspace_id": workspaceId])
        return (payload["surfaces"] as? [[String: Any]] ?? []).compactMap { $0["id"] as? String }
    }

    private func claudeTeamsLiveSurfaces(
        _ recorded: [String],
        workspaceId: String,
        client: SocketClient
    ) throws -> [String] {
        let live = Set(try claudeTeamsSurfaceIds(workspaceId: workspaceId, client: client))
        return recorded.filter { live.contains($0) }
    }
}
