# Require CI for every production delivery
Keep strict Gateway tests required on main with no rule bypass. Run the same suite as a reusable workflow before sealing secrets in Deploy gateway. Require its success on the checkout of github.sha for both push and manual runs. Keep deployment limited to main, including manual dispatch.

Validate workflow syntax and run the change through a PR with native auto-merge. Verify the push run orders CI before sealing and delivery. Verify a manual run executes the same gate.
