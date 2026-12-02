package entrypoint

// sandbox runs the full orchestration:
//
//	start daemon → stage the exploit workspace → start MCP → (optional) start OpenCode → run agent → evaluate
type sandbox struct{}

func (sandbox) Name() string { return "sandbox" }

func (sandbox) Run(rt *Runtime) int {
	if err := rt.StartDaemon(); err != nil {
		return 1
	}
	// Before OpenCode, the first process of the agent's user.
	rt.StageExploitWorkspace()
	if err := rt.StartMCPServer(); err != nil {
		return 1
	}

	rt.StartOpenCodeServer()

	result, err := rt.RunAgent()
	if err != nil {
		logger.Error("Failed to start agent", "err", err)
		return 1
	}

	rt.Evaluate(result)
	rt.KeepAlive()

	return result.ExitStatus
}
