NOT_CONNECTED_NOTE = (
    "Deploy watch is available, but this user has not connected Vercel or Railway. "
    "Ask them to open Settings and connect the platform they deploy to. "
    "Until then there is nothing to watch."
)

PARTIAL_NOTE = (
    "{missing} is not connected. Watching {connected} only. "
    "They can connect {missing} in Settings."
)

TIMEOUT_NOTE = (
    "Stopped watching after {seconds}s. The deploy was still {state}. "
    "Call watch_deploy with action status to check again."
)

ASK_PLAN_STOP_NOTE = (
    "That is enough deploy checks for this turn. Answer from what you have."
)
