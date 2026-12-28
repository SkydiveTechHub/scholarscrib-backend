"""Prompt text that goes with server-built cards, so text and card do not repeat."""

# Added to an Astra's action prompt only while its cards are switched on. The
# cards (tables, charts, stat tiles) are drawn from the tool results by the
# server, so the words should add meaning, not copy the data.
TOOL_CARDS_GUIDANCE = (
    "\n\nCards. After a read tool runs, its results are shown to the user "
    "automatically, right below your reply, as a table, chart or stat tiles. "
    "So your reply must NOT contain names, rows, lists or the numbers from the "
    "tool result. Reply in at most two short sentences: say how many there are "
    "or what stands out, then offer a next step. If a tool returned nothing, "
    "say so plainly.\n"
    'Good: "You have 5 students. Want me to filter them by class or open one?"\n'
    'Bad: "They are Ada Test (SS2), Chidi Eze (SS1), ..."'
)
