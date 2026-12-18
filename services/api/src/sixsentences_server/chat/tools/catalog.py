"""Descriptions of the chat tools and the rules that offer them."""

from sixsentences_server.config import get_settings

_TOOL_DESCRIPTIONS = {
    "web_search": "web_search: live web search for current developments, grey "
    "literature, standards and industry sources",
    "find_papers": "find_papers: search scholarly sources for additional "
    "peer-reviewed papers beyond the material already collected",
    "show_chart": "show_chart: render an interactive chart of this run's data "
    "(works_by_year, verdicts, top_venues, top_cited, prisma_funnel)",
    "read_paper": "read_paper: retrieve and parse one work's legal open-access "
    "full text so the answer can use evidence beyond its abstract; report a "
    "clear unavailable result when no legal full text can be retrieved",
    "cite": "cite: hand the user a ready-to-paste citation card (BibTeX, "
    "RIS for Zotero, APA) for one work, with verified metadata",
    "show_paper": "show_paper: open a work's PDF in a reader next to the "
    "chat and highlight the passages that answer the user (needs an "
    "open-access or uploaded PDF)",
    "save_paper": "save_paper: download a work's legal open-access full text "
    "and keep it in the workspace Library (file it into the current project "
    "when there is one); use only when the user asks to save/add it",
    "clarify": "clarify: show the user short clarifying questions with "
    "clickable options instead of guessing an ambiguous request",
    "suggest_followups": "suggest_followups: when the user asks what to "
    "explore next, offer clickable follow-up questions",
    "read_webpage": "read_webpage: open one web page (or PDF link) and read "
    "its actual content — after a web_search hit worth more than its "
    "snippet, or when the user shares a URL",
    "citation_graph": "citation_graph: walk one hop through the citation "
    "network of a work — who cites it (newer research building on it) or "
    "what it cites (its foundations)",
    "author_lookup": "author_lookup: find an author and their most-cited "
    "works ('what else has this group published')",
    "search_in_document": "search_in_document: exact text search inside the "
    "attached/stored PDFs, returning the matching passages with page "
    "numbers — surer than memory for 'where does it say X'",
    "search_library": "search_library: search the current user's private "
    "workspace Library by topic and return only papers actually stored there. "
    "Use for inventory questions such as 'which LLM papers are in my Library'; "
    "never substitute a public scholarly search",
    "recall_history": "recall_history: search the user's own past searches "
    "and chats in this workspace and link them",
    "export_works": "export_works: hand the user a download card for this "
    "run's works as a citation file (BibTeX, RIS or CSL)",
    "compare_papers": "compare_papers: pull the full details of 2-3 works "
    "side by side to answer a comparison question deeply",
    "extract_data": "extract_data: build a structured comparison table across "
    "several works (one row per paper, columns like method, sample size, "
    "dataset, metric, result) — for an evidence/extraction table AND for a "
    "multi-paper overview, landscape or research map where structure is more "
    "useful than a prose list, even when the user does not say 'table'; cells "
    "not in the material "
    "read 'not reported', never invented",
    "edit_table": "edit_table: apply the user's requested changes to an "
    "existing persisted research table, including cells, rows, columns and "
    "its title. This changes the saved workspace artifact; use only when the "
    "current user message explicitly requests the edit",
    "edit_pdf_comment": "edit_pdf_comment: create, update or delete a durable "
    "comment in a paper's PDF reader. Quoted highlights must be verbatim and "
    "deletion requires an explicit delete request in the current message",
    "translate_passage": "translate_passage: faithfully translate a passage "
    "(the marked passage, or given text) into a target language — for a "
    "non-English paper the user wants to read; a translation, not a summary",
    "start_search": "start_search: propose a full systematic search "
    "(protocol, exhaustive retrieval, screening) as a card the user can "
    "start with one click — for questions that deserve an audit-grade "
    "answer; never starts by itself",
    "verify_claim": "verify_claim: verify one concrete scholarly claim against "
    "the available papers and additional academic evidence, explicitly "
    "separating supporting, contradicting and insufficient evidence. For "
    "software behaviour, current facts or a request restricted to official "
    "documentation, use web_search plus read_webpage instead",
    "workspace_action": "workspace_action: prepare a confirmation card that "
    "hands work to another SixSentences_ feature. Supported proposal types "
    "and fields: create_visual {title,prompt,kind,aspect_ratio,resolution,"
    "review_passes}; create_survey {title,description,questions:[{title,"
    "description,type,required,options,min,max}]}; create_ai_interview "
    "{title,language,research_goal,sections:[{title,question,probes,"
    "must_cover}]}; "
    "create_manuscript {title,objective}; start_review {title,question,query}; "
    "create_project {title,description}; open_data_hub {title,instructions}; "
    "open_library {title,instructions}; upload_interview {title,instructions}. "
    "set_theme {title,theme}; set_language {title,language}; "
    "update_assistant_preferences {title,preferences:{detail?,tone?,format?,"
    "custom_instructions?}}; open_settings {title,section}; "
    "connect_reference_manager {title,provider}. "
    "It only prepares an editable "
    "proposal. Return a proposals array with up to four cards for a connected "
    "multi-step workflow. The user must confirm each card and existing "
    "permissions and quota apply. When the user gives a number of survey or "
    "interview questions, populate exactly that many concrete nested entries "
    "checks remain authoritative",
}


def _available_tools(*, has_works: bool = True, has_documents: bool = False) -> dict[str, str]:
    """Tools the assistant may call, keyed by name (gated on configured keys)."""
    settings = get_settings()
    tools: dict[str, str] = {}
    if settings.websearch_enabled:
        tools["web_search"] = _TOOL_DESCRIPTIONS["web_search"]
    tools["find_papers"] = _TOOL_DESCRIPTIONS["find_papers"]
    tools["read_webpage"] = _TOOL_DESCRIPTIONS["read_webpage"]
    tools["citation_graph"] = _TOOL_DESCRIPTIONS["citation_graph"]
    tools["author_lookup"] = _TOOL_DESCRIPTIONS["author_lookup"]
    tools["search_library"] = _TOOL_DESCRIPTIONS["search_library"]
    tools["recall_history"] = _TOOL_DESCRIPTIONS["recall_history"]
    tools["start_search"] = _TOOL_DESCRIPTIONS["start_search"]
    # translation works on a marked passage or any text the model passes in,
    # so it needs no run data
    tools["translate_passage"] = _TOOL_DESCRIPTIONS["translate_passage"]
    tools["verify_claim"] = _TOOL_DESCRIPTIONS["verify_claim"]
    if has_documents:  # exact passage search needs stored full texts
        tools["search_in_document"] = _TOOL_DESCRIPTIONS["search_in_document"]
    if has_works:  # charts, deep reads, citations and the reader need run data
        tools["show_chart"] = _TOOL_DESCRIPTIONS["show_chart"]
        tools["read_paper"] = _TOOL_DESCRIPTIONS["read_paper"]
        tools["cite"] = _TOOL_DESCRIPTIONS["cite"]
        tools["show_paper"] = _TOOL_DESCRIPTIONS["show_paper"]
        tools["save_paper"] = _TOOL_DESCRIPTIONS["save_paper"]
        tools["export_works"] = _TOOL_DESCRIPTIONS["export_works"]
        tools["compare_papers"] = _TOOL_DESCRIPTIONS["compare_papers"]
        tools["extract_data"] = _TOOL_DESCRIPTIONS["extract_data"]
    tools["clarify"] = _TOOL_DESCRIPTIONS["clarify"]
    tools["suggest_followups"] = _TOOL_DESCRIPTIONS["suggest_followups"]
    return tools


def _enable_work_tools(tools: dict[str, str]) -> None:
    """Expose paper actions as soon as a live search discovers a paper."""
    for name in (
        "show_chart",
        "read_paper",
        "cite",
        "show_paper",
        "save_paper",
        "export_works",
        "compare_papers",
        "extract_data",
    ):
        tools[name] = _TOOL_DESCRIPTIONS[name]
