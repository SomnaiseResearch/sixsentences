"""Size budgets of a Writer turn: prompt context, agent reads and proposed edits."""

_MAX_PROJECT = 90_000
_MAX_FILE = 45_000
MAX_WRITER_EDITS = 24
_LOCAL_EDIT_HISTORY = 2
_LOCAL_EDIT_MAX_TOKENS = 900
_LOCAL_PROJECT_MAX = 18_000
# A selected rewrite only needs enough surrounding source to preserve the
# paragraph structure and produce a unique edit anchor. Sending tens of
# thousands of unrelated characters made simple rewrites wait behind a much
# larger prompt without improving the proposed edit.
_LOCAL_TARGET_BEFORE = 4_000
_LOCAL_TARGET_AFTER = 8_000
_AGENT_READ_MAX_LINES = 240
_AGENT_READ_MAX_CHARS = 18_000
_AGENT_SEARCH_MAX_RESULTS = 20
