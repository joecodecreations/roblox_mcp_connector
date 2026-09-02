-- Example scene script run via: python bridge.py run examples/hello.luau
-- or a payload step: { "op": "luau", "file": "examples/hello.luau" }

local baseplate = workspace:FindFirstChild("Baseplate")

return {
	place = game.Name,
	baseplate = if baseplate then baseplate.Name else nil,
	children = #workspace:GetChildren(),
}
