from __future__ import annotations

import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from bot.models import SearchFilters, SearchResponse


@dataclass(slots=True)
class SearchSession:
    session_id: str
    user_id: int
    response: SearchResponse
    page: int = 0
    created_at: float = field(default_factory=time.monotonic)


class BotStateStore:
    """In-memory per-user filter store and bounded search session cache."""

    def __init__(self, max_sessions: int = 300) -> None:
        self._max_sessions = max_sessions
        self._user_filters: dict[int, SearchFilters] = {}
        self._sessions: OrderedDict[str, SearchSession] = OrderedDict()
        # Maps user_id -> session_id (or "0" if opened from standalone /filters)
        self._awaiting_year_input: dict[int, str] = {}

    def get_filters(self, user_id: int) -> SearchFilters:
        if user_id not in self._user_filters:
            self._user_filters[user_id] = SearchFilters()
        return self._user_filters[user_id]

    def set_filters(self, user_id: int, filters: SearchFilters) -> None:
        self._user_filters[user_id] = filters.clone()

    def save_session(self, user_id: int, response: SearchResponse, session_id: str | None = None) -> SearchSession:
        sid = session_id or secrets.token_hex(4)
        session = SearchSession(session_id=sid, user_id=user_id, response=response, page=0)
        self._sessions[sid] = session
        self._sessions.move_to_end(sid)
        while len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)
        return session

    def get_session(self, session_id: str) -> SearchSession | None:
        session = self._sessions.get(session_id)
        if session is not None:
            self._sessions.move_to_end(session_id)
        return session

    def set_awaiting_year(self, user_id: int, session_id: str) -> None:
        self._awaiting_year_input[user_id] = session_id

    def pop_awaiting_year(self, user_id: int) -> str | None:
        return self._awaiting_year_input.pop(user_id, None)

    def is_awaiting_year(self, user_id: int) -> bool:
        return user_id in self._awaiting_year_input
