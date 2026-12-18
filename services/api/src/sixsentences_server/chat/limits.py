"""Tool-call, search, context and result budgets of a chat turn."""

ABSTRACT_CHARS = 600
# Row limits, not conversational pairs. Keep over 100 complete exchanges plus
# a separate bounded user-instruction window for older corrections/references.
HISTORY_TURNS = 240
HISTORY_USER_TURNS = 240
# A normal turn has generous room for multi-step inspection and may extend
# when observations expose a material gap. Research receives additional room
# for many actual search calls plus reads or artifacts.
# The search ceiling is enforced independently so the additional tool room
# can never turn into unbounded retrieval.
STANDARD_TOOL_CALLS = 12
STANDARD_TOOL_HARD_LIMIT = 32
DEEP_TOOL_CALLS = 20
DEEP_TOOL_HARD_LIMIT = 40
RESEARCH_SEARCH_MIN = 3
RESEARCH_SEARCH_MAX = 32
# Live-web calls are capped separately from index-backed scholarly
# query refinement. At Sonar's guarded USD 0.006 request ceiling this limits
# one agent turn to USD 0.036 of web-search fees before token costs.
WEB_SEARCH_MAX = 6
# Hydrate only the leading discovery hits when Sonar supplies no source text.
# These reads share the existing overall tool budget; they do not add searches.
WEB_METADATA_READ_MAX = 3
SEARCHES_WITHOUT_EVIDENCE_LIMIT = 2
FORCED_EVIDENCE_WINDOW_SECONDS = 60.0
FORCED_SEARCH_TIMEOUT_SECONDS = 10.0
FORCED_SEARCH_ATTEMPTS = 2
RESEARCH_TOOL_HARD_LIMIT = 48
TOOL_RESULTS = 8
ACADEMIC_TOOL_RESULTS = 24
_PAGE_EXCERPT_CHARS = 14_000  # enough page body for detailed, source-grounded answers
# adaptive context: follow the relevance curve inside a character budget
# instead of a user-picked source count
_CONTEXT_CHAR_BUDGET = 26_000
_CONTEXT_MIN_WORKS = 8
_CONTEXT_MAX_WORKS = 60
_CONTEXT_SCORE_FLOOR = 0.30  # fraction of the top score where relevance fades
