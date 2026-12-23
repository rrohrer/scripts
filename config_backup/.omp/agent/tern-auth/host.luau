-- Resolve this launch on the pane host, not in a window plugin: the window
-- may be a remote client with neither Python nor the plugin installed.
tern.on("spawn", function(spec)
    -- `tern split -- ...` is a launch of the login shell with -c.
    local pid = #spec.args == 2 and spec.args[1] == "-c" and spec.args[2]:match("^omp%-auth%-prompt (%d+)$")
    if not pid then
        return
    end
    spec.program = tern.plugin.dir .. "/.venv/bin/python3"
    spec.args = { "-IB", tern.plugin.dir .. "/prompt.py", pid }
    spec.cwd = tern.plugin.dir
    spec.env.TERN_TSP_RECORD = ""
    return spec
end)
