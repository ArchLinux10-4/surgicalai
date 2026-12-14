/**
 * Diff-first Edit turns send the diff as soon as it is ready, with
 * `qa_status: "pending"`. The review verdicts and the heal then arrive as
 * `qa_note` frames, and the server saves the merged result before it sends
 * `done`. It does NOT send a second, final `smart_result`.
 *
 * The notes live in the stream store, and the store drops them when the stream
 * ends. So when the stream ends after only a pending frame, the live card has
 * nothing left to finish from and shows "Checking…" with Apply disabled until
 * the chat is reloaded. The fix is to take the saved, merged message from the
 * server at that point.
 */
export function needsSavedResultAfterStream(turn: {
  sawPendingFrame: boolean
  gotFinalResult: boolean
}): boolean {
  return turn.sawPendingFrame && !turn.gotFinalResult
}
