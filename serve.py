"""Do Things local server.

Serves the Do Things page at http://127.0.0.1:8765 and a small JSON API that
reads Things, applies the priority rules, moves, reorders, edits, completes
and reopens tasks, moves tasks to Things' Trash, resets a sequential project to one task in Today, opens
tasks and Things' own lists in Things, reads and saves the user's settings,
shows today's calendar events (read only) and opens them in Calendar, lists,
previews, saves and deletes the user's saved searches, and stores the Things
auth token on first run.

If the server is already running, starting it again just opens the page.

Version: 2.1.0

Change log:
- v2.1.0 (2026-12-10): GET serves the page's own files from STATIC_FILES: the
  page and its local GoatCounter script (/goatcounter.js).
- v2.0.2 (2026-11-10): Synchronized module version metadata.
- v2.0.1 (2026-11-10): Synchronized module version metadata.
- v2.0.0 (2026-11-10): Today's view (priority, project or all) and tag filter in
  /api/list (view, tag; the response carries view, tag, tags and each group's
  key, label, note and whether it takes moves); POST /api/drop replaces
  /api/move and /api/order (reorder or move per view, the group's full order
  worked out with place_among); the edit preview places the row in the view
  and tag shown.
- v1.9.2 (2026-11-10): Synchronized module version metadata.
- v1.9.1 (2026-11-10): Synchronized module version metadata.
- v1.9.0 (2026-11-10): Saved searches: /api/list takes "today" or a search id
  and every list response carries the sidebar's searches; a search's response
  carries its definition and summary; POST /api/searches/preview (read only),
  /api/searches/save and /api/searches/delete. Rows show priority pills in any
  search that can list more than one priority (PRIORITY_PILL_LISTS removed);
  the edit preview places a row in the search being shown.
- v1.8.0 (2026-11-10): Today's list response carries today's calendar events
  (when turned on in Settings) and the calendar access state; the settings
  response carries the calendars; POST /api/calendar/access asks macOS for
  calendar access (the only call that can show its prompt); POST
  /api/calendar/open opens one of today's events in Calendar.
- v1.7.1 (2026-11-10): Synchronized module version metadata.
- v1.7.0 (2026-11-10): Sequential projects are the ones with a tag listed in
  Settings (step_sequences, sequence_labels and Reset other tasks take the
  settings); records of projects not stepped are kept but not acted on; the
  list and settings responses send missing_sequence_tags; projects tagged with
  two listed tags are no longer changed (fix_sequence_tags removed).
- v1.6.0 (2026-11-10): GET and POST /api/settings (priority names, auto-assign
  P1, default priority for new Today tasks, and which P tags are missing); the
  rules use the saved settings; Today's group labels are the priority names;
  rows in lists that mix priorities carry their priority for a named pill, and
  P tags are never sent among a row's tags; fifth Today group (P5).
- v1.5.0 (2026-11-08): POST /api/trash moves an open task to Things' Trash.
- v1.4.0 (2026-11-08): Rows and the editor's When carry the reminder time
  (reminder_label, e.g. "2:30 PM"); the edit preview leaves it out when When changes.
- v1.3.1 (2026-11-08): Synchronized module version metadata.
- v1.3.0 (2026-11-08): Synchronized module version metadata.
- v1.2.0 (2026-11-08): Task detail sends sequence_project; POST
  /api/sequence/reset/preview and /api/sequence/reset for Reset other tasks;
  sequence starts no longer pass a kind.
- v1.1.0 (2026-11-08): step_sequences removes Next Up from projects also tagged
  Sequential and starts a Next Up task as P4; the list response sends the
  priorities; fourth Today group and P4 search.
- v1.0.3 (2026-11-07): Synchronized module version metadata.
- v1.0.2 (2026-11-07): Synchronized module version metadata.
- v1.0.1 (2026-11-07): Change log trimmed to v1.0.0 and later; earlier history is in git.
- v1.0.0 (2026-11-07): Synchronized module version metadata.
"""

import argparse
import errno
import json
import sqlite3
import time
import urllib.parse
import webbrowser
from dataclasses import replace
from datetime import date, timedelta
from datetime import time as dt_time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

from common import (
    GOATCOUNTER_JS_PATH,
    INDEX_HTML_PATH,
    PROJECT_VERSION,
    Pull,
    SERVER_HOST,
    SERVER_PORT,
    THINGS_LISTS,
    apply_change,
    build_calendar_event_url,
    build_show_url,
    count_completed,
    count_inbox,
    find_things_db_path,
    get_logger,
    is_valid_task_id,
    load_order,
    load_pulls,
    load_token,
    missing_priority_tags,
    missing_tags,
    move_to_trash,
    open_things_db,
    open_url,
    read_checklist_progress,
    read_edit_options,
    read_last_completed,
    read_calendar,
    read_list,
    read_sequential_projects,
    read_task,
    load_searches,
    load_settings,
    read_sidebar,
    save_order,
    save_pulls,
    save_searches,
    save_settings,
    save_token,
    start_of_day,
    today_local,
)
from calendar_check import (
    CalendarRead,
    Event,
    event_state,
    event_time_label,
    is_valid_event_id,
    visible_events,
)
from priority_check import (
    PRIORITIES,
    WHEN_KEYWORDS,
    Change,
    Settings,
    Task,
    TaskEdit,
    completed_last,
    current_priority,
    deadline_state,
    find_pulled,
    in_project_order,
    parse_settings,
    plan_completion,
    plan_edit,
    plan_move,
    plan_refresh,
    plan_sequence,
    plan_sequence_reset,
    plan_sequence_undo,
    is_order_key,
    predict,
    prune_order,
    required_priority,
    sequence_place,
    sequence_priority,
    today_counts,
    update_order,
)
from search_check import (
    SCOPE_TODAY,
    Search,
    describe,
    find_search,
    matches,
    new_search_id,
    parse_search,
    search_results,
    shows_priority_pills,
    with_search,
    without_search,
)
from view_check import (
    NO_PROJECT,
    PROJECT_ORDER_PREFIX,
    VIEW_PRIORITY,
    VIEW_PROJECT,
    VIEWS,
    ViewGroup,
    group_key,
    has_tag,
    place_among,
    place_in_view,
    tag_choices,
    view_groups,
)

PAGE_URL = f"http://{SERVER_HOST}:{SERVER_PORT}/"
# The page's own files: GET path -> (file, Content-Type). Nothing else on disk is served.
STATIC_FILES = {
    "/": (INDEX_HTML_PATH, "text/html; charset=utf-8"),
    "/goatcounter.js": (GOATCOUNTER_JS_PATH, "text/javascript; charset=utf-8"),
}
# Requests must name this server in the Host header (blocks DNS-rebinding attacks).
ALLOWED_HOSTS = {f"{SERVER_HOST}:{SERVER_PORT}", f"localhost:{SERVER_PORT}"}
# Every POST must carry this header. Other websites open in the browser cannot
# add custom headers to requests sent here, so they cannot trigger writes.
REQUIRED_POST_HEADER = "X-Do-Things"
MAX_BODY_BYTES = 64 * 1024
MAX_TITLE_CHARS = 1000
MAX_NOTES_CHARS = 20000
MAX_TAG_CHARS = 200  # Longest tag the tag bar can ask for.
# Fields the edit view may change, all optional in a POST /api/edit "changes" object.
EDIT_FIELDS = {"title", "notes", "when", "deadline", "priority", "tags", "list_id", "heading_id"}


class RefreshPause:
    """Whether automatic refresh writes are paused.

    Set when a refresh write isn't confirmed, so a broken setup (URLs off,
    wrong token) isn't retried and logged every 60 seconds. Cleared by Retry
    on the page, a new token, or restarting the server.
    """

    paused = False


class ApiError(Exception):
    """An error reported to the page as JSON with an HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def task_to_json(
    task: Task, today: date, priority_pill: bool = False, sequence: Optional[str] = None, context: bool = True
) -> Dict[str, Any]:
    """Convert a Task into the JSON shape the page renders, mirroring a Things row.

    `tags` never holds the P tags. With `priority_pill` (lists that mix
    priorities) `priority` is the task's P tag, which the page shows as a
    colored pill with the priority's name; elsewhere it is None, since
    Today's groups and searches of one priority already show the priority.
    `sequence` ("task 2 of 5") marks a task a sequential project started; the
    page shows it after the project name. Without `context` the project or
    area name is left out (Today's Project view, whose group header names it).
    """
    return {
        "id": task.uuid,
        "title": task.title,
        "context": task.context if context else "",
        "sequence": sequence,
        "tags": [t for t in task.tags if t not in PRIORITIES],
        "priority": current_priority(task.tags) if priority_pill else None,
        "deadline": task.deadline.isoformat() if task.deadline else None,
        "deadline_label": deadline_label(task.deadline, today),
        "deadline_state": deadline_state(task.deadline, today),
        "start_date": task.start_date.isoformat() if task.start_date else None,
        "start_label": start_label(task.start_date, today),
        "reminder_label": reminder_label(task.reminder),
        "has_notes": bool(task.notes.strip()),
        "has_checklist": task.has_checklist,
        "repeating": task.repeating,
        "completed": task.completed,
    }


def _plural(count: int, word: str) -> str:
    """Return e.g. '1 day' or '3 days'."""
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def deadline_label(deadline: Optional[date], today: date) -> Optional[str]:
    """Return the deadline as Things words it: '1 day ago', 'today' or '2 days left'."""
    if deadline is None:
        return None
    days = (deadline - today).days
    if days == 0:
        return "today"
    if days < 0:
        return f"{_plural(-days, 'day')} ago"
    return f"{_plural(days, 'day')} left"


def start_label(start: Optional[date], today: date) -> Optional[str]:
    """Return the badge Things shows for a later start: 'Mon' within a week, else 'Nov 14'.

    None for no start date or one of today or earlier (the task is in Today).
    """
    if start is None or start <= today:
        return None
    if (start - today).days < 7:
        return start.strftime("%a")
    label = f"{start.strftime('%b')} {start.day}"
    return label if start.year == today.year else f"{label}, {start.year}"


def reminder_label(reminder: Optional[dt_time]) -> Optional[str]:
    """Return a reminder time as shown after the title, e.g. '9:15 AM' or '12:00 PM' (None if unset)."""
    if reminder is None:
        return None
    hour = reminder.hour % 12 or 12  # 0:00 is 12 AM, 12:00 is 12 PM.
    return f"{hour}:{reminder.minute:02d} {'AM' if reminder.hour < 12 else 'PM'}"


def require_db_path() -> str:
    """Return the Things database path, or raise an ApiError if it is not found."""
    path = find_things_db_path()
    if path is None:
        raise ApiError(503, "Things database not found. Is Things 3 installed?")
    return path


def apply_refresh_rules(
    db_path: str, token: Optional[str], today: date, missing_tags: List[str], settings: Settings
) -> bool:
    """Apply the refresh rules. Returns True if a write failed.

    First the sequential projects are stepped (step_sequences), then every
    Today task, including any just started, gets the Today rules (plan_refresh). Skipped while any P tag is missing in Things:
    Things silently ignores unknown tags, so the write could never be
    confirmed and would look like a token problem. Stops at the first failed
    write so a bad token does not stall every refresh.
    """
    if token is None or missing_tags:
        return False
    if step_sequences(db_path, token, today, settings):
        return True
    with open_things_db(db_path) as conn:
        tasks = read_list(conn, "today", today)
    for task in tasks:
        change = plan_refresh(task, today, settings)
        if change is not None and not apply_change(change, token, db_path):
            return True
    return False


def step_sequences(db_path: str, token: str, today: date, settings: Settings) -> bool:
    """Start or undo the next task of each sequential project. Returns True if a write failed.

    A sequential project is an open project with one of the tags listed in
    Settings (settings.sequence_tags); every listed tag works the same way,
    and the started task gets its tag's priority from refresh rule 3.

    Each started task is recorded (sequence_pulls.json) with the date given
    and the task whose completion led to it, so only tasks Do Things started
    are ever put back to undated. While a recorded task is open with that
    date it is the one in progress and nothing else is started. If the task
    it followed is open again (unchecked), it returns to Anytime
    (plan_sequence_undo) and the reopened task is recorded as in progress
    instead; Things moves a reopened task to the bottom of the project, so
    position can't be relied on. With no task in progress, the next undated
    task is started (plan_sequence). A stepped project's record that no longer
    applies is dropped. Records of projects not stepped now (their tag was
    removed from Settings, or no open to-dos) are kept but not acted on, so a
    tag added back to Settings picks its task in progress up again.
    """
    with open_things_db(db_path) as conn:
        projects = read_sequential_projects(conn, settings.sequence_tag_names)
        last_done = read_last_completed(conn, projects)
    pulls = load_pulls()
    kept = dict(pulls)
    for project, tasks in projects.items():
        record = kept.get(project)
        pulled = find_pulled(tasks, record.task, record.started_on) if record else None
        if pulled is None:
            kept.pop(project, None)
            start = plan_sequence(tasks, today)
            if start is not None:
                if not apply_change(start, token, db_path):
                    return save_and_fail(kept, pulls)
                kept[project] = Pull(start.task_id, today, last_done.get(project))
            continue
        undo = plan_sequence_undo(tasks, pulled, record.after)
        if undo is None:
            continue  # The recorded task is in progress.
        if not apply_change(undo, token, db_path):
            return save_and_fail(kept, pulls)
        reopened = next(t for t in tasks if t.uuid == record.after)
        if reopened.start_date is not None:
            kept[project] = Pull(reopened.uuid, reopened.start_date, None)
        else:
            del kept[project]
    if kept != pulls:
        save_pulls(kept)
    return False


def save_and_fail(kept: Dict[str, Pull], pulls: Dict[str, Pull]) -> bool:
    """Save the records changed so far after a failed write, and report the failure."""
    if kept != pulls:
        save_pulls(kept)
    return True


def sequence_labels(conn: sqlite3.Connection, settings: Settings) -> Dict[str, str]:
    """Return {task id: "task N of M"} for each task a sequential project started.

    Only tasks still open with the start date Do Things gave them, in a project
    with a tag listed in Settings, count (find_pulled). N and M come from
    sequence_place.
    """
    projects = read_sequential_projects(conn, settings.sequence_tag_names)
    done = count_completed(conn, projects)
    labels = {}
    for project, record in load_pulls().items():
        tasks = projects.get(project, [])
        if find_pulled(tasks, record.task, record.started_on) is not None:
            place, total = sequence_place(tasks, record.task, done.get(project, 0))
            labels[record.task] = f"task {place} of {total}"
    return labels


class CalendarLog:
    """The last calendar read problem logged, so a lasting one is logged once, not every refresh."""

    last_problem = ""


def note_calendar_problem(read: CalendarRead) -> None:
    """Log a calendar read problem when it first appears (cleared once a read works)."""
    if read.problem and read.problem != CalendarLog.last_problem:
        get_logger().error("Could not read calendar events: %s", read.problem)
    CalendarLog.last_problem = read.problem


def calendar_read(request_access: bool = False) -> CalendarRead:
    """Read Calendar (asking for access first if `request_access`) and log a new problem."""
    read = read_calendar(request_access)
    note_calendar_problem(read)
    return read


def event_to_json(event: Event, day_start: float, day_end: float, now: float) -> Dict[str, Any]:
    """Return one calendar event as the page shows it above Today's groups."""
    return {
        "id": event.id,
        "title": event.title,
        "calendar": event.calendar,
        "color": event.color,
        "label": event_time_label(event, day_start, day_end),
        "state": event_state(event, now),  # "past", "now" or None.
    }


def calendar_json(settings: Settings, today: date) -> Optional[Dict[str, Any]]:
    """Return Today's calendar section: access state and today's events, or None while turned off.

    Turned off, Calendar isn't read at all. A plain read never asks for
    access, so a refresh can't show macOS's prompt.
    """
    if not settings.calendar_events:
        return None
    read = calendar_read()
    day_start, day_end = start_of_day(today), start_of_day(today + timedelta(days=1))
    now = time.time()
    events = visible_events(read.events, settings.hidden_calendars)
    return {"access": read.access, "events": [event_to_json(e, day_start, day_end, now) for e in events]}


def calendars_json(read: CalendarRead) -> Dict[str, Any]:
    """Return the access state and the calendars, for Settings › Calendar events."""
    return {
        "access": read.access,
        "calendars": [{"id": c.id, "title": c.title, "source": c.source, "color": c.color} for c in read.calendars],
    }


def read_today(conn: sqlite3.Connection, today: date) -> List[Task]:
    """Read Today as Do Things shows it: tasks of the same project in the project's manual order."""
    return in_project_order(read_list(conn, "today", today))


def sidebar_searches(searches: Tuple[Search, ...]) -> List[Dict[str, str]]:
    """Return the searches as the sidebar lists them: id and name, in saved order."""
    return [{"id": s.id, "name": s.name} for s in searches]


def search_list_titles(conn: sqlite3.Connection) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Return the builder's choices (tags, and projects and areas) and the project and area titles by id."""
    options = read_edit_options(conn)
    lists = [{"id": a["id"], "title": a["title"], "kind": "area"} for a in options["areas"]] + [
        {"id": p["id"], "title": p["title"], "kind": "project"} for p in options["projects"]
    ]
    return {"tags": options["tags"], "lists": lists}, {item["id"]: item["title"] for item in lists}


def search_tasks(conn: sqlite3.Connection, search: Search, today: date, today_tasks: List[Task]) -> List[Task]:
    """Return the tasks `search` lists. A Today search filters Today as Do Things shows it (project order)."""
    candidates = today_tasks if search.scope == SCOPE_TODAY else read_list(conn, "open", today)
    return search_results(candidates, search, today)


def search_rows(
    tasks: List[Task], search: Search, today: date, labels: Dict[str, str], hide_completed: bool
) -> List[Dict[str, Any]]:
    """Return a search's rows, completed tasks last (or left out with `hide_completed`)."""
    if hide_completed:
        tasks = [t for t in tasks if not t.completed]
    pills = shows_priority_pills(search)
    return [task_to_json(t, today, priority_pill=pills, sequence=labels.get(t.uuid)) for t in completed_last(tasks)]


def list_response(
    name: str, hide_completed: bool = False, view: str = VIEW_PRIORITY, tag: Optional[str] = None
) -> Dict[str, Any]:
    """Build the JSON for Today or a saved search (`name` is "today" or a search id), applying the refresh rules first.

    With `hide_completed`, tasks completed today are left out. Today is shown
    in `view` (priority, project or all), with only the tasks tagged `tag` if
    one is chosen. Every response also carries the sidebar counts and
    searches, so they stay current; a search's response also carries the
    search and its summary line.
    """
    if view not in VIEWS:
        raise ApiError(400, "Unknown view.")
    if tag is not None and (not tag or len(tag) > MAX_TAG_CHARS):
        raise ApiError(400, "Invalid tag.")
    searches = load_searches()
    search = None if name == "today" else find_search(searches, name)
    if name != "today" and search is None:
        raise ApiError(404, f"Unknown list: {name}")
    db_path = require_db_path()
    token = load_token()
    today = today_local()
    settings = load_settings()
    with open_things_db(db_path) as conn:
        missing = missing_priority_tags(conn)
        missing_sequence = missing_tags(conn, settings.sequence_tag_names)
    if not RefreshPause.paused and apply_refresh_rules(db_path, token, today, missing, settings):
        RefreshPause.paused = True
        get_logger().error("Automatic updates paused until Retry: Things didn't confirm a change.")
    with open_things_db(db_path) as conn:
        today_tasks = read_today(conn, today)
        counts = {"inbox": count_inbox(conn), "today": today_counts(today_tasks, today)}
        labels = sequence_labels(conn, settings)
        entries = read_sidebar(conn) if search is None and view == VIEW_PROJECT else []
        if search is not None:
            tasks = search_tasks(conn, search, today, today_tasks)
            _, titles = search_list_titles(conn)
    order = load_order()
    kept = prune_order(order, [t.uuid for t in today_tasks])  # Forget tasks that left Today.
    if sum(map(len, kept.values())) != sum(map(len, order.values())):
        save_order(kept)
    response: Dict[str, Any] = {
        "name": name,
        "token_set": token is not None,
        "refresh_paused": RefreshPause.paused,
        "missing_tags": missing,
        # Listed sequential-project tags not in Things: only their projects are skipped.
        "missing_sequence_tags": missing_sequence,
        "priorities": list(PRIORITIES),
        "priority_names": settings.names,
        "counts": counts,
        "searches": sidebar_searches(searches),
    }
    if search is None:
        tasks = [t for t in today_tasks if not (hide_completed and t.completed) and has_tag(t, tag)]
        response["calendar"] = calendar_json(settings, today)
        response["view"] = view
        response["tag"] = tag
        response["tags"] = tag_choices(today_tasks, tag)
        response["groups"] = [
            group_json(group, view, today, labels)
            for group in view_groups(view, tasks, kept, today, settings, entries)
        ]
    else:
        response["search"] = search.to_json()
        response["summary"] = describe(search, titles)
        response["tasks"] = search_rows(tasks, search, today, labels, hide_completed)
    return response


def group_json(group: ViewGroup, view: str, today: date, labels: Dict[str, str]) -> Dict[str, Any]:
    """Convert one group of a Today view into the JSON the page draws.

    The Project and All views mix priorities, so their rows show priority
    pills; the Project view leaves out the project name (the header has it).
    """
    return {
        "key": group.key,
        "label": group.label,
        "note": group.note,
        "list_id": group.list_id,
        "takes_moves": group.takes_moves,
        "tasks": [
            task_to_json(
                t, today, priority_pill=view != VIEW_PRIORITY, sequence=labels.get(t.uuid),
                context=view != VIEW_PROJECT,
            )
            for t in group.tasks
        ],
    }


def parse_search_body(body: Dict[str, Any], searches: Tuple[Search, ...]) -> Search:
    """Validate the builder's search; an empty id means a new search, which gets the next free id."""
    raw = body.get("search")
    search_id = raw.get("id") if isinstance(raw, dict) else None
    if not search_id:
        search_id = new_search_id(searches)
    elif find_search(searches, search_id) is None:
        raise ApiError(404, "That search no longer exists.")
    try:
        return parse_search(raw, search_id)
    except ValueError as error:
        raise ApiError(400, str(error))


def preview_search(body: Dict[str, Any]) -> Dict[str, Any]:
    """Show what a search in the builder lists, without saving or writing anything.

    Returns its rows and summary line, and the builder's choices (tags, and
    projects and areas from Things). The refresh rules are not run, so the
    preview never writes; the name isn't required yet.
    """
    raw = body.get("search")
    if isinstance(raw, dict) and not str(raw.get("name") or "").strip():
        raw = dict(raw, name="New search")  # The name is checked on Save, not while choosing.
    search = parse_search_body({"search": raw}, load_searches())
    today = today_local()
    settings = load_settings()
    with open_things_db(require_db_path()) as conn:
        today_tasks = read_today(conn, today)
        tasks = search_tasks(conn, search, today, today_tasks)
        labels = sequence_labels(conn, settings)
        choices, titles = search_list_titles(conn)
    return {
        "summary": describe(search, titles),
        "tasks": search_rows(tasks, search, today, labels, body.get("hide_completed") is True),
        "choices": choices,
    }


def save_search(body: Dict[str, Any]) -> Dict[str, Any]:
    """Add a new search or update one, and return it with the sidebar's searches."""
    searches = load_searches()
    search = parse_search_body(body, searches)
    try:
        searches = with_search(searches, search)
    except ValueError as error:
        raise ApiError(400, str(error))
    save_searches(searches)
    return {"search": search.to_json(), "searches": sidebar_searches(searches)}


def delete_search(body: Dict[str, Any]) -> Dict[str, Any]:
    """Delete the search the user confirmed, and return the sidebar's searches. Tasks aren't touched."""
    searches = load_searches()
    search_id = body.get("id")
    if find_search(searches, search_id) is None:
        raise ApiError(404, "That search no longer exists.")
    searches = without_search(searches, search_id)
    save_searches(searches)
    return {"searches": sidebar_searches(searches)}


def parse_drop(body: Dict[str, Any]) -> Tuple[str, str, str, List[str]]:
    """Validate a drop and return (view, group key, task id, the group's order as the page shows it)."""
    view, key, task_id, ids = body.get("view"), body.get("key"), body.get("id"), body.get("order")
    if view not in VIEWS:
        raise ApiError(400, "Unknown view.")
    if not is_order_key(key):
        raise ApiError(400, "Unknown group.")
    if not isinstance(ids, list) or not all(is_valid_task_id(i) for i in ids) or task_id not in ids:
        raise ApiError(400, "Invalid task order.")
    return view, key, task_id, ids


def load_task_for_write(task_id: object) -> Tuple[Task, str, str, List[str]]:
    """Check a write request and return (task, token, db_path, missing P tags).

    Raises an ApiError for a missing token, a bad id or an unknown task.
    """
    token = load_token()
    if token is None:
        raise ApiError(409, "The Things auth token is not set.")
    task, db_path, missing = load_task(task_id)
    return task, token, db_path, missing


def load_task(task_id: object) -> Tuple[Task, str, List[str]]:
    """Return (task, db_path, missing P tags) for a request naming a task.

    Raises an ApiError for a bad id or an unknown task.
    """
    if not is_valid_task_id(task_id):
        raise ApiError(400, "Invalid task id.")
    db_path = require_db_path()
    with open_things_db(db_path) as conn:
        task = read_task(conn, task_id)
        missing = missing_priority_tags(conn)
    if task is None:
        raise ApiError(404, "Task not found in Things.")
    return task, db_path, missing


def drop_task(body: Dict[str, Any]) -> Dict[str, Any]:
    """Save a drag in one of Today's views: a reorder within a group, or a move to another group.

    A move to another priority (Priority view) follows the move rules; a move
    to another project or area (Project view) is the editor's project change.
    Either is confirmed in Things before the new order is saved. The group's
    full order is worked out on the server (place_among), so tasks the page
    doesn't show (tag filter, Hide Completed) keep their places.
    """
    view, key, task_id, shown = parse_drop(body)
    db_path = require_db_path()
    today = today_local()
    settings = load_settings()
    with open_things_db(db_path) as conn:
        today_tasks = read_today(conn, today)
        entries = read_sidebar(conn) if view == VIEW_PROJECT else []
        missing = missing_priority_tags(conn)
        options = read_edit_options(conn) if view == VIEW_PROJECT else None
    task = next((t for t in today_tasks if t.uuid == task_id), None)
    if task is None:
        raise ApiError(404, "That task is no longer in Today.")
    if task.completed:
        raise ApiError(409, "Uncheck the task before moving it.")
    if key != group_key(task, view, today, settings):
        change = plan_drop_move(task, view, key, today, settings, missing, options)
        token = load_token()
        if token is None:
            raise ApiError(409, "The Things auth token is not set.")
        if not apply_change(change, token, db_path):
            # Order is only recorded after Things confirms the move.
            return {"ok": False, "write_failed": True}
    order = load_order()
    groups = view_groups(view, today_tasks, order, today, settings, entries)
    group_ids = next(([t.uuid for t in g.tasks] for g in groups if g.key == key), [])
    save_order(update_order(order, key, place_among(group_ids, shown, task_id)))
    return {"ok": True}


def plan_drop_move(
    task: Task,
    view: str,
    key: str,
    today: date,
    settings: Settings,
    missing: List[str],
    options: Optional[Dict[str, list]],
) -> Change:
    """Return the change for a task dropped into another group of `view` (group `key`).

    Raises an ApiError for a move Things can't make: any move in All (one
    list), a priority whose tag is missing, the No project group, or a
    project or area not in Things.
    """
    if view == VIEW_PRIORITY and key in PRIORITIES:
        if key in missing:
            # Things would silently drop the unknown tag, so the move could never be confirmed.
            raise ApiError(409, f"Create the {key} tag in Things first (Window › Tags), then try again.")
        return plan_move(task, key, today, settings)
    if view == VIEW_PROJECT and key.startswith(PROJECT_ORDER_PREFIX) and options is not None:
        list_id = key[len(PROJECT_ORDER_PREFIX):]
        if list_id == NO_PROJECT:
            raise ApiError(409, "Things can't take a task out of a project or area.")
        if list_id not in {item["id"] for item in options["areas"] + options["projects"]}:
            raise ApiError(400, "Unknown project or area.")
        change = plan_edit(task, TaskEdit(list_id=list_id), today, settings)
        if change is not None:
            return change
    raise ApiError(400, "That task can't be moved to this group.")


def complete_task(body: Dict[str, Any]) -> Dict[str, Any]:
    """Complete (`completed` true) or reopen a task in Things.

    Needs no P tags, so it works even while a priority tag is missing.
    """
    completed = body.get("completed")
    if not isinstance(completed, bool):
        raise ApiError(400, "`completed` must be true or false.")
    task, token, db_path, _ = load_task_for_write(body.get("id"))
    if task.completed == completed:
        return {"ok": True}  # Already in the requested state.
    if not apply_change(plan_completion(task, completed), token, db_path):
        return {"ok": False, "write_failed": True}
    return {"ok": True}


def trash_task(body: Dict[str, Any]) -> Dict[str, Any]:
    """Move an open task to Things' Trash (the user confirmed it in the editor).

    Uses AppleScript, so it needs no auth token; it needs the Automation
    permission instead, and reports `write_failed` if Things doesn't confirm.
    """
    task, db_path, _ = load_task(body.get("id"))
    if task.completed:
        raise ApiError(409, "Completed tasks can't be moved to the Trash from Do Things.")
    if not move_to_trash(task.uuid, db_path):
        return {"ok": False, "write_failed": True}
    return {"ok": True}


def when_json(task: Task, today: date) -> Dict[str, Optional[str]]:
    """Describe a task's When for the edit view: kind today/date/anytime/someday, the date and reminder time."""
    reminder = reminder_label(task.reminder)
    if task.someday:
        return {"kind": "someday", "date": None, "reminder": reminder}
    if task.start_date is None:
        return {"kind": "anytime", "date": None, "reminder": reminder}
    kind = "today" if task.start_date <= today else "date"
    return {"kind": kind, "date": task.start_date.isoformat(), "reminder": reminder}


def task_detail(task_id: object) -> Dict[str, Any]:
    """Return one task for the edit view, with the choices for its fields."""
    if not is_valid_task_id(task_id):
        raise ApiError(400, "Invalid task id.")
    today = today_local()
    with open_things_db(require_db_path()) as conn:
        task = read_task(conn, task_id)
        options = read_edit_options(conn)
        checklist = read_checklist_progress(conn, task_id)
    if task is None:
        raise ApiError(404, "Task not found in Things.")
    settings = load_settings()
    detail = task_to_json(task, today)
    detail.update(
        other_tags=[t for t in task.tags if t not in PRIORITIES],  # The editor shows priority separately.
        notes=task.notes,
        when=when_json(task, today),
        priority=required_priority(task, today, settings),
        list_id=task.list_id,
        heading_id=task.heading_id,
        checklist=checklist,
        # The project's name if it is a sequential project, so the editor offers "Reset other tasks".
        sequence_project=task.context if sequence_priority(task.project_tags, settings) else None,
    )
    return {"task": detail, "options": options, "today": today.isoformat()}


def _parse_date(value: object, field: str) -> date:
    """Parse a YYYY-MM-DD string or raise an ApiError naming the field."""
    message = f"{field} must be a date (YYYY-MM-DD)."
    if not isinstance(value, str):
        raise ApiError(400, message)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApiError(400, message)


def parse_edit(changes: object, task: Task, options: Dict[str, list], today: date) -> TaskEdit:
    """Validate the edit view's changes and return them as a TaskEdit.

    Everything is checked against Things' own data (existing tags, open
    projects and areas, headings of the chosen project), so only values Things
    can apply are sent.
    """
    if not isinstance(changes, dict) or not set(changes) <= EDIT_FIELDS:
        raise ApiError(400, "Invalid changes.")
    edit = TaskEdit()
    if "title" in changes:
        title = changes["title"]
        if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE_CHARS or "\n" in title:
            raise ApiError(400, "The title must be one line of text and can't be empty.")
        edit.title = title.strip()
    if "notes" in changes:
        if not isinstance(changes["notes"], str) or len(changes["notes"]) > MAX_NOTES_CHARS:
            raise ApiError(400, "Notes are too long.")
        edit.notes = changes["notes"]
    if "when" in changes:
        when = changes["when"]
        if when == "today":
            edit.when_date = today
        elif when in WHEN_KEYWORDS:
            edit.when_keyword = when
        else:
            edit.when_date = _parse_date(when, "When")
    if "deadline" in changes:
        if changes["deadline"] == "":
            edit.clear_deadline = True
        else:
            edit.deadline = _parse_date(changes["deadline"], "Deadline")
    if "priority" in changes:
        if changes["priority"] not in PRIORITIES:
            raise ApiError(400, "Unknown priority.")
        edit.priority = changes["priority"]
    if "tags" in changes:
        tags = changes["tags"]
        if not isinstance(tags, list) or not all(t in options["tags"] for t in tags):
            raise ApiError(400, "Tags must be existing Things tags.")
        if any("," in t for t in tags):
            raise ApiError(400, "Tags containing a comma can't be set from Do Things.")
        edit.other_tags = list(dict.fromkeys(tags))  # Drop duplicates, keep order.
    list_ids = {a["id"] for a in options["areas"]} | {p["id"] for p in options["projects"]}
    if "list_id" in changes:
        if changes["list_id"] not in list_ids:
            raise ApiError(400, "Unknown project or area.")
        edit.list_id = changes["list_id"]
    if "heading_id" in changes:
        project = edit.list_id or task.list_id
        headings = {h["id"] for h in options["headings"] if h["project"] == project}
        if changes["heading_id"] not in headings:
            raise ApiError(400, "That heading isn't in the chosen project.")
        edit.heading_id = changes["heading_id"]
    return edit


def plan_edit_request(
    body: Dict[str, Any], task: Task, db_path: str, today: date, settings: Settings
) -> Tuple[Optional[Change], Dict[str, list]]:
    """Validate an edit request for `task` and return (the planned change, the edit options)."""
    if task.completed:
        raise ApiError(409, "Uncheck the task before editing it.")
    with open_things_db(db_path) as conn:
        options = read_edit_options(conn)
    edit = parse_edit(body.get("changes"), task, options, today)
    return plan_edit(task, edit, today, settings), options


def preview_edit(body: Dict[str, Any]) -> Dict[str, Any]:
    """Show what an edit would do, without writing anything.

    Returns the When, deadline and priority the save would end up with (after
    the edit and refresh rules), the task's row as it will look, and where it
    will appear in the list `list` the page is showing (in Today, the key of
    its group in the view `view` with the tag filter `tag`; "list" in a
    search; None if it leaves the list). The page shows these instead of
    working out the rules itself.
    """
    name = body.get("list")
    view = body.get("view", VIEW_PRIORITY)
    tag = body.get("tag")
    if view not in VIEWS or not (tag is None or (isinstance(tag, str) and tag)):
        raise ApiError(400, "Unknown view.")
    search = None if name == "today" else find_search(load_searches(), name)
    if name != "today" and search is None:
        raise ApiError(400, "Unknown list.")
    task, db_path, _ = load_task(body.get("id"))
    today = today_local()
    settings = load_settings()
    change, options = plan_edit_request(body, task, db_path, today, settings)
    after = task if change is None else predict(task, change, today, settings)
    if (after.start_date, after.someday) != (task.start_date, task.someday):
        # Whether Things keeps a reminder when When changes through the URL
        # scheme is unconfirmed, so the preview leaves it out rather than
        # guess; the reloaded row shows what Things kept.
        after = replace(after, reminder=None)
    if change is not None and change.set_list_id is not None:
        titles = {item["id"]: item["title"] for item in options["areas"] + options["projects"]}
        after = replace(after, context=titles[change.set_list_id])
    sequence = None
    if after.start_date == task.start_date and after.list_id == task.list_id:
        # Still the started task of its sequential project (changing its date ends that).
        with open_things_db(db_path) as conn:
            sequence = sequence_labels(conn, settings).get(task.uuid)
    context = True
    if search is None:
        pills, place = view != VIEW_PRIORITY, place_in_view(after, view, today, settings, tag)
        context = view != VIEW_PROJECT
    else:
        pills, place = shows_priority_pills(search), "list" if matches(after, search, today) else None
    return {
        "when": when_json(after, today),
        "deadline": after.deadline.isoformat() if after.deadline else None,
        "priority": required_priority(after, today, settings),
        "row": task_to_json(after, today, priority_pill=pills, sequence=sequence, context=context),
        "place": place,
    }


def edit_task(body: Dict[str, Any]) -> Dict[str, Any]:
    """Apply an edit-view save to Things as one confirmed update."""
    task, token, db_path, missing = load_task_for_write(body.get("id"))
    today = today_local()
    settings = load_settings()
    change, _ = plan_edit_request(body, task, db_path, today, settings)
    if change is None:
        return {"ok": True}  # Nothing changed.
    blocked = [p for p in missing if change.tags is not None and p in change.tags]
    if blocked:
        # Things would silently drop the unknown tag, so the edit could never be confirmed.
        raise ApiError(409, f"Create the {blocked[0]} tag in Things first (Window › Tags), then try again.")
    if not apply_change(change, token, db_path):
        return {"ok": False, "write_failed": True}
    new_priority = body["changes"].get("priority")
    if new_priority and new_priority != required_priority(task, today, settings):
        # Put the task at the end of its new group, as a drag to the bottom would.
        order = load_order()
        ids = [i for i in order.get(new_priority, []) if i != task.uuid] + [task.uuid]
        save_order(update_order(order, new_priority, ids))
    return {"ok": True}


def plan_reset_request(body: Dict[str, Any]) -> Tuple[Task, List[Change], str, List[str]]:
    """Validate a "Reset other tasks" request and return (task, changes, db_path, missing P tags).

    The task must be open and in an open sequential project (one with a tag
    listed in Settings); the changes come from plan_sequence_reset.
    """
    task, db_path, missing = load_task(body.get("id"))
    if task.completed:
        raise ApiError(409, "Uncheck the task before resetting its project.")
    with open_things_db(db_path) as conn:
        projects = read_sequential_projects(conn, load_settings().sequence_tag_names)
    if task.project_id not in projects:
        raise ApiError(409, "This task isn't in a sequential project.")
    return task, plan_sequence_reset(projects[task.project_id], task, today_local()), db_path, missing


def preview_reset(body: Dict[str, Any]) -> Dict[str, Any]:
    """Show what "Reset other tasks" would do, without writing anything.

    Returns the project's name and the tasks that would go back to Anytime.
    """
    task, changes, db_path, _ = plan_reset_request(body)
    returned = [c.task_id for c in changes if c.task_id != task.uuid]
    with open_things_db(db_path) as conn:
        titles = {i: read_task(conn, i).title for i in returned}
    return {"project": task.context, "returned": [{"id": i, "title": titles[i]} for i in returned]}


def reset_sequence(body: Dict[str, Any]) -> Dict[str, Any]:
    """Leave the task as its sequential project's only task in Today.

    The task is recorded as the one in progress (with no task it followed, so
    unchecking another task never undoes it) once its own change, if any, is
    confirmed; then every other task plan_sequence_reset names goes back to
    Anytime. Stops at the first change Things doesn't confirm.
    """
    token = load_token()
    if token is None:
        raise ApiError(409, "The Things auth token is not set.")
    task, changes, db_path, missing = plan_reset_request(body)
    if missing:
        # Things would silently drop unknown tags, so the changes could never be confirmed.
        raise ApiError(409, f"Create the {missing[0]} tag in Things first (Window › Tags), then try again.")
    today = today_local()
    keep_change = changes[0] if changes and changes[0].task_id == task.uuid else None
    if keep_change is not None and not apply_change(keep_change, token, db_path):
        return {"ok": False, "write_failed": True}
    pulls = load_pulls()
    pulls[task.project_id] = Pull(task.uuid, today if keep_change else task.start_date, None)
    save_pulls(pulls)
    others = changes[1:] if keep_change else changes
    for change in others:
        if not apply_change(change, token, db_path):
            return {"ok": False, "write_failed": True}
    return {"ok": True, "returned": len(others)}


def open_task(body: Dict[str, Any]) -> Dict[str, Any]:
    """Open a task in Things for editing."""
    task_id = body.get("id")
    if not is_valid_task_id(task_id):
        raise ApiError(400, "Invalid task id.")
    return {"ok": open_url(build_show_url(task_id), background=False)}


def show_list(body: Dict[str, Any]) -> Dict[str, Any]:
    """Open one of Things' own lists (Inbox, Upcoming, ...) in Things."""
    name = body.get("name")
    if name not in THINGS_LISTS:
        raise ApiError(400, "Unknown Things list.")
    return {"ok": open_url(build_show_url(name), background=False)}


def request_calendar_access(body: Dict[str, Any]) -> Dict[str, Any]:
    """Ask macOS for calendar access (shows its prompt the first time), then return the calendars.

    Called only when the user turns calendar events on in Settings. The
    server waits for the answer (up to CALENDAR_REQUEST_TIMEOUT_SECONDS).
    """
    return calendars_json(calendar_read(request_access=True))


def open_event(body: Dict[str, Any]) -> Dict[str, Any]:
    """Open one of today's calendar events in Calendar.

    Only an event in today's read is opened, so nothing but what Today shows
    reaches the URL.
    """
    event_id = body.get("id")
    if not is_valid_event_id(event_id):
        raise ApiError(400, "Invalid event id.")
    if not any(e.id == event_id for e in calendar_read().events):
        raise ApiError(404, "That event isn't in today's calendar.")
    return {"ok": open_url(build_calendar_event_url(event_id), background=False)}


def set_token(body: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and save the Things auth token."""
    try:
        save_token(body.get("token"))
    except ValueError as error:
        raise ApiError(400, str(error))
    RefreshPause.paused = False  # A new token may be the fix; try automatic updates again.
    return {"ok": True}


def settings_response() -> Dict[str, Any]:
    """Return the saved settings, the priorities, which P tags and sequential-project tags are missing, and the calendars.

    Settings shows each priority and each sequential-project tag as found or
    missing in Things, and the calendars to choose from with the access state.
    """
    settings = load_settings()
    with open_things_db(require_db_path()) as conn:
        missing = missing_priority_tags(conn)
        missing_sequence = missing_tags(conn, settings.sequence_tag_names)
    return {
        "settings": settings.to_json(),
        "priorities": list(PRIORITIES),
        "missing_tags": missing,
        "missing_sequence_tags": missing_sequence,
        # Read without asking, so opening Settings never shows macOS's prompt.
        "calendar": calendars_json(calendar_read()),
    }


def update_settings(body: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and save the settings the page sends (the whole set), then return them as settings_response does."""
    try:
        settings = parse_settings(body.get("settings"))
    except ValueError as error:
        raise ApiError(400, str(error))
    save_settings(settings)
    return settings_response()


def retry_refresh(body: Dict[str, Any]) -> Dict[str, Any]:
    """Resume automatic updates; the page's next list request tries them again.

    `body` is unused: every POST route takes the request body.
    """
    RefreshPause.paused = False
    return {"ok": True}


POST_ROUTES = {
    "/api/drop": drop_task,
    "/api/complete": complete_task,
    "/api/trash": trash_task,
    "/api/edit": edit_task,
    "/api/edit/preview": preview_edit,
    "/api/refresh/retry": retry_refresh,
    "/api/sequence/reset": reset_sequence,
    "/api/sequence/reset/preview": preview_reset,
    "/api/open": open_task,
    "/api/show-list": show_list,
    "/api/settings": update_settings,
    "/api/searches/preview": preview_search,
    "/api/searches/save": save_search,
    "/api/searches/delete": delete_search,
    "/api/calendar/access": request_calendar_access,
    "/api/calendar/open": open_event,
    "/api/token": set_token,
}


class Handler(BaseHTTPRequestHandler):
    """Serves the page and the JSON API to the local browser only."""

    def handle(self) -> None:
        """Handle a request, ignoring a browser that disconnects before the reply.

        The page drops requests when it reloads or loses focus mid-request; that
        is normal and not an error worth a traceback or an errors.log entry.
        """
        try:
            super().handle()
        except ConnectionError:
            pass

    def do_GET(self) -> None:  # noqa: N802 (name required by http.server)
        """Serve the page and its script, the status, a task list, the settings, or one task for editing."""
        if not self._host_allowed():
            return
        path, _, query = self.path.partition("?")
        if path in STATIC_FILES:
            self._send_file(*STATIC_FILES[path])
        elif path == "/api/status":
            self._send_json(200, {"version": PROJECT_VERSION, "token_set": load_token() is not None})
        elif path == "/api/list":
            params = urllib.parse.parse_qs(query)
            name = params.get("name", [""])[0]
            hide_completed = params.get("hide_completed", [""])[0] == "1"
            view = params.get("view", [VIEW_PRIORITY])[0]
            tag = params.get("tag", [None])[0]
            self._run(lambda: list_response(name, hide_completed, view, tag))
        elif path == "/api/settings":
            self._run(settings_response)
        elif path == "/api/task":
            task_id = urllib.parse.parse_qs(query).get("id", [""])[0]
            self._run(lambda: task_detail(task_id))
        else:
            self._send_json(404, {"error": "Not found."})

    def do_POST(self) -> None:  # noqa: N802 (name required by http.server)
        """Run a write action after checking the request came from the Do Things page."""
        if not self._host_allowed():
            return
        route = POST_ROUTES.get(self.path)
        if route is None:
            self._send_json(404, {"error": "Not found."})
            return
        if self.headers.get(REQUIRED_POST_HEADER) != "1":
            self._send_json(403, {"error": "Forbidden."})
            return
        self._run(lambda: route(self._read_json_body()))

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Silence per-request logging; errors go to errors.log instead."""

    def _host_allowed(self) -> bool:
        """Reject requests whose Host header is not this server."""
        if self.headers.get("Host") in ALLOWED_HOSTS:
            return True
        self._send_json(403, {"error": "Forbidden."})
        return False

    def _read_json_body(self) -> Dict[str, Any]:
        """Read and parse the JSON request body."""
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            raise ApiError(413, "Request too large.")
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise ApiError(400, "Invalid JSON.")
        if not isinstance(body, dict):
            raise ApiError(400, "Invalid JSON.")
        return body

    def _run(self, action: Callable[[], Dict[str, Any]]) -> None:
        """Run an API action and send its result or error as JSON.

        The reply is sent outside the try block so that a browser disconnecting
        during the send is not mistaken for a failure to read Things.
        """
        try:
            status, payload = 200, action()
        except ApiError as error:
            status, payload = error.status, {"error": error.message}
        except (sqlite3.Error, OSError) as error:
            get_logger().error("Request %s %s failed: %s", self.command, self.path, error)
            status, payload = 500, {"error": "Could not read Things. See errors.log."}
        self._send_json(status, payload)

    def _send_file(self, file_path: str, content_type: str) -> None:
        """Send one of the page's own files (STATIC_FILES)."""
        with open(file_path, "rb") as handle:
            body = handle.read()
        self._send(200, content_type, body)

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        """Send a JSON response."""
        self._send(status, "application/json", json.dumps(payload).encode("utf-8"))

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        """Send a response with no caching."""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def run() -> None:
    """Start the server and open the page; if already running, just open the page."""
    parser = argparse.ArgumentParser(description="Run the Do Things local server.")
    parser.add_argument("--no-browser", action="store_true", help="do not open the page")
    args = parser.parse_args()
    try:
        # A single-threaded server handles one request at a time, so two
        # writes to Things or to the order file can never overlap.
        server = HTTPServer((SERVER_HOST, SERVER_PORT), Handler)
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        print(f"Do Things v{PROJECT_VERSION} already running at {PAGE_URL}")
        if not args.no_browser:
            webbrowser.open(PAGE_URL)
        return
    print(f"Do Things v{PROJECT_VERSION} serving at {PAGE_URL}", flush=True)
    if not args.no_browser:
        webbrowser.open(PAGE_URL)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    print(f"Do Things v{PROJECT_VERSION} complete: server stopped")


if __name__ == "__main__":
    run()
