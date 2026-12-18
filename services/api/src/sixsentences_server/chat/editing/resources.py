"""Editable chat resources and their table and PDF comment mutations."""

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sixsentences_server.acquisition.pdf import extract_page_texts
from sixsentences_server.acquisition.store import LocalDocumentStore
from sixsentences_server.chat.editing.annotation import _locate_quote
from sixsentences_server.chat.sources.context import _thread_numbering
from sixsentences_server.chat.sources.reader import _latest_reader_work_id
from sixsentences_server.chat.turns import _chat_message_payload
from sixsentences_server.chat.ui import data_table
from sixsentences_server.config import get_settings
from sixsentences_server.core.db import (
    ChatMessageRow,
    DocumentAnnotationRow,
    DocumentRow,
    Run,
    WorkRow,
)


def _table_from_message(
    message: ChatMessageRow,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Return the mutable payload and current table from one tool message."""
    if message.role != "tool":
        return None
    payload = dict(message.payload or {})
    table = payload.get("table")
    if not isinstance(table, dict):
        results = payload.get("results")
        if isinstance(results, list) and results and isinstance(results[0], dict):
            candidate = results[0]
            if isinstance(candidate.get("columns"), list) and isinstance(
                candidate.get("rows"), list
            ):
                table = {
                    "title": candidate.get("title") or payload.get("query") or "Research table",
                    "columns": candidate["columns"],
                    "rows": candidate["rows"],
                }
    if not isinstance(table, dict):
        return None
    columns = table.get("columns")
    rows = table.get("rows")
    if not isinstance(columns, list) or not isinstance(rows, list):
        return None
    return payload, {
        "title": str(table.get("title") or "Research table"),
        "columns": [str(value) for value in columns],
        "rows": [[str(value) for value in row] for row in rows if isinstance(row, list)],
    }


def _editable_resource_state(session: Session, run: Run) -> dict[str, list[dict[str, Any]]]:
    """Compact, org-scoped state exposed only to the routing model.

    The answer model never receives these internal identifiers. Table rows are
    a preview; mutation operations resolve selectors against the complete
    persisted table.
    """
    tables: list[dict[str, Any]] = []
    messages = session.scalars(
        select(ChatMessageRow)
        .where(
            ChatMessageRow.run_id == run.id,
            ChatMessageRow.org_id == run.org_id,
            ChatMessageRow.role == "tool",
        )
        .order_by(ChatMessageRow.id.desc())
        .limit(40)
    ).all()
    for message in messages:
        resolved = _table_from_message(message)
        if resolved is None:
            continue
        payload, table = resolved
        tables.append(
            {
                "message_id": message.id,
                "revision": int(payload.get("table_revision") or 0),
                "title": table["title"],
                "columns": table["columns"],
                "row_count": len(table["rows"]),
                "row_preview": table["rows"][:12],
            }
        )
        if len(tables) >= 6:
            break

    documents = list(
        session.scalars(
            select(DocumentRow)
            .where(
                DocumentRow.run_id == run.id,
                DocumentRow.org_id == run.org_id,
                DocumentRow.status == "retrieved",
                DocumentRow.checksum.is_not(None),
            )
            .order_by(DocumentRow.id.desc())
            .limit(12)
        ).all()
    )
    work_ids = [document.work_id for document in documents]
    work_titles = {
        work.id: work.title
        for work in session.scalars(select(WorkRow).where(WorkRow.id.in_(work_ids))).all()
    }
    annotation_rows = (
        session.scalars(
            select(DocumentAnnotationRow)
            .where(
                DocumentAnnotationRow.org_id == run.org_id,
                DocumentAnnotationRow.document_id.in_([document.id for document in documents]),
            )
            .order_by(DocumentAnnotationRow.id.desc())
            .limit(60)
        ).all()
        if documents
        else []
    )
    by_document: dict[int, list[dict[str, Any]]] = {}
    for annotation in annotation_rows:
        by_document.setdefault(annotation.document_id, []).append(
            {
                "annotation_id": annotation.id,
                "state": _annotation_state(annotation),
                "page": annotation.page,
                "quote": annotation.quote[:500],
                "note": annotation.note[:500],
                "color": annotation.color,
                "source": annotation.source,
            }
        )
    latest_reader = _latest_reader_work_id(session, run.id)
    documents.sort(key=lambda document: document.work_id == latest_reader, reverse=True)
    document_resources = [
        {
            "document_id": document.id,
            "work_id": document.work_id,
            "title": work_titles.get(document.work_id, "Stored paper"),
            "recently_opened": document.work_id == latest_reader,
            "comments": by_document.get(document.id, [])[:20],
        }
        for document in documents
    ]
    return {"tables": tables, "documents": document_resources}


def _annotation_state(annotation: DocumentAnnotationRow) -> str:
    """Short optimistic-lock token for one persisted PDF annotation."""
    serialized = json.dumps(
        {
            "page": annotation.page,
            "quote": annotation.quote,
            "note": annotation.note,
            "color": annotation.color,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(serialized.encode()).hexdigest()[:16]


def _column_index(columns: list[str], selector: Any) -> int:
    if isinstance(selector, int):
        if 1 <= selector <= len(columns):
            return selector - 1
        raise ValueError(f"column {selector} is outside the table")
    wanted = " ".join(str(selector or "").casefold().split())
    matches = [
        index
        for index, column in enumerate(columns)
        if " ".join(column.casefold().split()) == wanted
    ]
    if len(matches) != 1:
        raise ValueError(f'column "{selector}" was not found uniquely')
    return matches[0]


def _row_index(rows: list[list[str]], columns: list[str], operation: dict[str, Any]) -> int:
    raw_index = operation.get("row")
    if raw_index not in (None, ""):
        try:
            index = int(raw_index) - 1
        except (TypeError, ValueError) as exc:
            raise ValueError("row must be a 1-based integer") from exc
        if not 0 <= index < len(rows):
            raise ValueError(f"row {raw_index} is outside the table")
        return index
    match_column = operation.get("match_column")
    match_value = " ".join(str(operation.get("match_value") or "").casefold().split())
    if match_column in (None, "") or not match_value:
        raise ValueError("a row number or exact match_column/match_value is required")
    column = _column_index(columns, match_column)
    matches = [
        index
        for index, row in enumerate(rows)
        if " ".join(row[column].casefold().split()) == match_value
    ]
    if len(matches) != 1:
        raise ValueError("the row selector did not match exactly one row")
    return matches[0]


def _validate_mutated_table(table: dict[str, Any]) -> dict[str, Any]:
    title = str(table.get("title") or "").strip()
    columns = [str(value).strip() for value in table.get("columns") or []]
    rows = [[str(cell) for cell in row] for row in table.get("rows") or []]
    if not title or len(title) > 240:
        raise ValueError("the table title must contain 1 to 240 characters")
    if not 1 <= len(columns) <= 40 or any(not column for column in columns):
        raise ValueError("the table must have 1 to 40 named columns")
    normalized = [" ".join(column.casefold().split()) for column in columns]
    if len(normalized) != len(set(normalized)):
        raise ValueError("column names must be unique")
    if any(len(column) > 240 for column in columns):
        raise ValueError("column names are limited to 240 characters")
    if len(rows) > 500:
        raise ValueError("tables are limited to 500 rows")
    for row in rows:
        if len(row) != len(columns):
            raise ValueError("every row must contain one cell per column")
        if any(len(cell) > 4000 for cell in row):
            raise ValueError("table cells are limited to 4,000 characters")
    return {"title": title, "columns": columns, "rows": rows}


def _apply_table_mutation(
    session: Session,
    run: Run,
    *,
    message_id: int | None,
    expected_revision: int | None,
    operations: list[dict[str, Any]],
    allow_delete: bool,
) -> dict[str, Any]:
    candidates = session.scalars(
        select(ChatMessageRow)
        .where(
            ChatMessageRow.run_id == run.id,
            ChatMessageRow.org_id == run.org_id,
            ChatMessageRow.role == "tool",
        )
        .order_by(ChatMessageRow.id.desc())
        .limit(40)
    ).all()
    message: ChatMessageRow | None = None
    resolved: tuple[dict[str, Any], dict[str, Any]] | None = None
    for candidate in candidates:
        if message_id is not None and candidate.id != message_id:
            continue
        candidate_table = _table_from_message(candidate)
        if candidate_table is not None:
            message = candidate
            resolved = candidate_table
            break
    if message is None or resolved is None:
        raise ValueError("the requested table is not available in this conversation")
    payload, current = resolved
    revision = int(payload.get("table_revision") or 0)
    if expected_revision is not None and expected_revision != revision:
        raise ValueError("the table changed since it was read; inspect it again before editing")
    if not operations or len(operations) > 20:
        raise ValueError("provide between 1 and 20 table operations")
    working = {
        "title": current["title"],
        "columns": list(current["columns"]),
        "rows": [list(row) for row in current["rows"]],
    }
    summaries: list[str] = []
    for raw_operation in operations:
        if not isinstance(raw_operation, dict):
            raise ValueError("every table operation must be an object")
        operation = str(raw_operation.get("operation") or "").strip()
        columns = working["columns"]
        rows = working["rows"]
        if operation == "set_title":
            working["title"] = str(raw_operation.get("value") or "").strip()
            summaries.append("renamed the table")
        elif operation == "set_cell":
            row = _row_index(rows, columns, raw_operation)
            column = _column_index(columns, raw_operation.get("column"))
            rows[row][column] = str(raw_operation.get("value") or "")
            summaries.append(f"updated row {row + 1}, {columns[column]}")
        elif operation == "add_row":
            values = raw_operation.get("values")
            if isinstance(values, dict):
                normalized_values = {
                    " ".join(str(key).casefold().split()): str(value)
                    for key, value in values.items()
                }
                known = {" ".join(column.casefold().split()) for column in columns}
                if set(normalized_values) - known:
                    raise ValueError("the new row contains an unknown column")
                row_values = [
                    normalized_values.get(" ".join(column.casefold().split()), "")
                    for column in columns
                ]
            elif isinstance(values, list):
                row_values = [str(value) for value in values]
            else:
                raise ValueError("add_row requires values as a column map or list")
            if len(row_values) != len(columns):
                raise ValueError("the new row must contain one value per column")
            raw_position = raw_operation.get("row")
            position = len(rows) if raw_position in (None, "") else int(raw_position) - 1
            if not 0 <= position <= len(rows):
                raise ValueError("the new row position is outside the table")
            rows.insert(position, row_values)
            summaries.append(f"added row {position + 1}")
        elif operation == "delete_row":
            if not allow_delete:
                raise ValueError("deleting a row requires an explicit delete request")
            row_index = _row_index(rows, columns, raw_operation)
            rows.pop(row_index)
            summaries.append(f"deleted row {row_index + 1}")
        elif operation == "add_column":
            column_name = str(raw_operation.get("column") or "").strip()
            if not column_name:
                raise ValueError("add_column requires a column name")
            columns.append(column_name)
            default = str(raw_operation.get("default") or "")
            for row in rows:
                row.append(default)
            summaries.append(f"added column {column_name}")
        elif operation == "rename_column":
            column = _column_index(columns, raw_operation.get("column"))
            replacement = str(raw_operation.get("value") or "").strip()
            if not replacement:
                raise ValueError("rename_column requires the new name in value")
            old = columns[column]
            columns[column] = replacement
            summaries.append(f"renamed column {old} to {replacement}")
        elif operation == "delete_column":
            if not allow_delete:
                raise ValueError("deleting a column requires an explicit delete request")
            if len(columns) == 1:
                raise ValueError("the table must keep at least one column")
            column = _column_index(columns, raw_operation.get("column"))
            removed = columns.pop(column)
            for row in rows:
                row.pop(column)
            summaries.append(f"deleted column {removed}")
        else:
            raise ValueError(f'unsupported table operation "{operation}"')
    updated = _validate_mutated_table(working)
    if "table_original" not in payload:
        payload["table_original"] = current
    payload["table"] = updated
    results = list(payload.get("results") or [])
    if results and isinstance(results[0], dict):
        results[0] = {**results[0], **updated}
    else:
        results = [dict(updated)]
    payload["results"] = results
    payload["table_revision"] = revision + 1
    if payload.get("resource"):
        payload["resource"] = data_table(
            updated["title"],
            updated["columns"],
            updated["rows"],
            run.id,
            numbering=_thread_numbering(session, run.id),
        ).payload()["resource"]
    message.payload = _chat_message_payload(payload)
    session.flush()
    return {
        "message_id": message.id,
        "title": updated["title"],
        "revision": payload["table_revision"],
        "row_count": len(updated["rows"]),
        "column_count": len(updated["columns"]),
        "changes": summaries,
    }


def _apply_pdf_comment_mutation(
    session: Session,
    run: Run,
    *,
    operation: str,
    document_id: int,
    annotation_id: int | None,
    expected_state: str,
    page: Any,
    quote: str,
    note: str | None,
    color: str,
    allow_delete: bool,
) -> dict[str, Any]:
    document = session.get(DocumentRow, document_id)
    if (
        document is None
        or document.org_id != run.org_id
        or document.run_id != run.id
        or document.status != "retrieved"
    ):
        raise ValueError("the requested paper is not available in this conversation")
    work = session.get(WorkRow, document.work_id)
    document_title = work.title if work is not None else "Paper"
    if color and color not in {"moss", "amber", "rose", "blue"}:
        raise ValueError("comment color must be moss, amber, rose or blue")
    if operation == "create":
        try:
            resolved_page = int(page)
        except (TypeError, ValueError) as exc:
            raise ValueError("a page number is required for a new PDF comment") from exc
        if not 1 <= resolved_page <= 2000:
            raise ValueError("the page number is outside the supported range")
        clean_quote = quote.strip()
        clean_note = (note or "").strip()
        if len(clean_quote) > 4000 or len(clean_note) > 4000:
            raise ValueError("comments and highlighted passages are limited to 4,000 characters")
        if not clean_quote and not clean_note:
            raise ValueError("a comment or highlighted passage is required")
        if clean_quote:
            if len(clean_quote) < 3 or not document.checksum:
                raise ValueError("a highlighted passage must contain text from the PDF")
            blob = LocalDocumentStore(get_settings().documents_dir).get(document.checksum)
            if blob is None:
                raise ValueError("the PDF is no longer available")
            try:
                pages = extract_page_texts(blob)
            except Exception as exc:  # noqa: BLE001 - malformed stored files stay contained
                raise ValueError("the PDF text could not be verified") from exc
            located = _locate_quote(clean_quote, pages, resolved_page)
            if located is None or located != resolved_page:
                raise ValueError("the highlighted passage is not verbatim on that page")
        created_annotation = DocumentAnnotationRow(
            org_id=run.org_id,
            document_id=document.id,
            user_id=None,
            source="assistant",
            page=resolved_page,
            quote=clean_quote,
            note=clean_note,
            color=color or "moss",
        )
        session.add(created_annotation)
        session.flush()
        return {
            "operation": "created",
            "document_id": document.id,
            "annotation_id": created_annotation.id,
            "title": document_title,
            "page": created_annotation.page,
            "note": created_annotation.note,
            "color": created_annotation.color,
        }
    if annotation_id is None:
        raise ValueError("annotation_id is required to update or delete a PDF comment")
    annotation = session.get(DocumentAnnotationRow, annotation_id)
    if (
        annotation is None
        or annotation.org_id != run.org_id
        or annotation.document_id != document.id
    ):
        raise ValueError("the requested PDF comment was not found")
    if not expected_state or expected_state != _annotation_state(annotation):
        raise ValueError(
            "the PDF comment changed since it was read; inspect it again before editing"
        )
    if operation == "update":
        if note is not None and len(note) > 4000:
            raise ValueError("comments are limited to 4,000 characters")
        if note is not None:
            annotation.note = note.strip()
        if color:
            annotation.color = color
        session.flush()
        return {
            "operation": "updated",
            "document_id": document.id,
            "annotation_id": annotation.id,
            "title": document_title,
            "page": annotation.page,
            "note": annotation.note,
            "color": annotation.color,
        }
    if operation == "delete":
        if not allow_delete:
            raise ValueError("deleting a comment requires an explicit delete request")
        deleted = {
            "operation": "deleted",
            "document_id": document.id,
            "annotation_id": annotation.id,
            "title": document_title,
            "page": annotation.page,
            "note": annotation.note,
            "color": annotation.color,
        }
        session.delete(annotation)
        session.flush()
        return deleted
    raise ValueError(f'unsupported PDF comment operation "{operation}"')
