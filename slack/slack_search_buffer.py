from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, List, Optional, Set

import weechat

from slack.shared import shared
from slack.slack_buffer import SlackBuffer
from slack.slack_conversation import create_conversation_for_users
from slack.slack_emoji import get_emoji
from slack.slack_user import name_from_user_info
from slack.slack_workspace import SlackWorkspace
from slack.task import run_async
from slack.util import with_color
from slack.weechat_buffer import buffer_new

if TYPE_CHECKING:
    from slack_api.slack_conversations_info import SlackConversationsInfoPublic
    from slack_api.slack_users_info import SlackUserInfo
    from typing_extensions import Literal, assert_never

    SearchType = Literal["channels", "users", "messages", "join"]


def fuzzy_score(query: str, text: str) -> Optional[int]:
    """Lower is better; None if query isn't a subsequence of text."""
    query, text = query.lower(), text.lower()
    if query in text:
        return text.index(query)
    pos, gaps = -1, 0
    for c in query:
        found = text.find(c, pos + 1)
        if found < 0:
            return None
        gaps += found - pos - 1
        pos = found
    return len(text) + gaps


def format_columns(
    rows: List[Dict[str, str]], columns: List[str], separator: str
) -> List[str]:
    widths = {c: max((len(r.get(c, "")) for r in rows), default=0) for c in columns}
    return [
        separator.join(
            r.get(c, "") if i == len(columns) - 1 else r.get(c, "").ljust(widths[c])
            for i, c in enumerate(columns)
        ).rstrip()
        for r in rows
    ]


@dataclass
class BufferLine:
    type: SearchType
    fields: Dict[str, str]
    content_id: str
    content: str = ""


class SlackSearchBuffer(SlackBuffer):
    def __init__(
        self,
        workspace: SlackWorkspace,
        search_type: SearchType,
        query: Optional[str] = None,
    ):
        super().__init__()
        self._workspace = workspace
        self.search_type: SearchType = search_type
        self._query = query or ""
        self._lines: List[BufferLine] = []
        self._marked_lines: Set[int] = set()
        self._selected_line = 0
        self._join_channels: Optional[List[SlackConversationsInfoPublic]] = None
        run_async(self.open_buffer(switch=True, query=query))

    @property
    def workspace(self) -> SlackWorkspace:
        return self._workspace

    @property
    def selected_line(self) -> int:
        return self._selected_line

    @selected_line.setter
    def selected_line(self, value: int):
        old_line = self._selected_line
        if value < 0:
            self._selected_line = len(self._lines) - 1
        elif value >= len(self._lines):
            self._selected_line = 0
        else:
            self._selected_line = value
        self.print(old_line)
        self.print(self._selected_line)

    async def open_buffer(
        self,
        switch: bool = False,
        query: Optional[str] = None,
    ):
        if self._buffer_pointer is None:
            buffer_name = (
                f"{shared.SCRIPT_NAME}.search.{self.workspace.name}.{self.search_type}"
            )
            buffer_props = {
                "type": "free",
                "display": "1",
                "key_bind_up": "/slack search -up",
                "key_bind_down": "/slack search -down",
                "key_bind_ctrl-j": "/slack search -join_channel",
                "key_bind_meta-comma": "/slack search -mark",
                "key_bind_shift-up": "/slack search -up; /slack search -mark",
                "key_bind_shift-down": "/slack search -mark; /slack search -down",
            }
            if self.search_type == "join":
                buffer_props["input_get_empty"] = "1"

            self._buffer_pointer = buffer_new(
                buffer_name,
                buffer_props,
                self._buffer_input_cb,
                self._buffer_close_cb,
            )
            shared.buffers[self._buffer_pointer] = self

        if switch:
            weechat.buffer_set(self._buffer_pointer, "display", "1")

        if query is not None:
            self._query = query
            await self.search()

    def update_title(self, searching: bool = False):
        if self.buffer_pointer is None:
            return

        matches = (
            "Searching"
            if searching
            else f"First {len(self._lines)} matching {self.search_type}"
        )
        join_key = "enter(empty)/ctrl+j" if self.search_type == "join" else "ctrl+j"
        title = f"{matches} | Filter: {self._query or '*'} | Key(input): {join_key}=join channel, ($)=refresh, (q)=close buffer"
        weechat.buffer_set(self.buffer_pointer, "title", title)

    def mark_line(self, y: int):
        if y < 0 or y >= len(self._lines):
            return
        if y in self._marked_lines:
            self._marked_lines.remove(y)
        else:
            self._marked_lines.add(y)
        self.print(y)

    def print(self, y: int):
        if self.buffer_pointer is None:
            return
        if y < 0 or y >= len(self._lines):
            return

        line_is_selected = y == self.selected_line
        line_is_marked = y in self._marked_lines
        marked_color = (
            shared.config.color.search_marked_selected.value
            if line_is_selected
            else shared.config.color.search_marked.value
        )
        selected_color_bg = (
            shared.config.color.search_line_selected_bg.value
            if line_is_selected
            else shared.config.color.search_line_marked_bg.value
            if line_is_marked
            else None
        )

        marked = with_color(marked_color, "* ") if line_is_marked else "  "
        line = with_color(
            f",{selected_color_bg}" if selected_color_bg is not None else None,
            f"{marked}{self._lines[y].content}",
        )
        weechat.prnt_y(self.buffer_pointer, y, line)

    def format_channel(
        self, channel_info: SlackConversationsInfoPublic, member_channels: List[str]
    ) -> Dict[str, str]:
        prefix = "&" if channel_info["is_private"] else "#"
        # TODO: Resolve refs
        return {
            "name": f"{prefix}{channel_info['name']}",
            "joined": "joined" if channel_info["id"] in member_channels else "",
            "purpose": channel_info["purpose"]["value"].replace("\n", " "),
        }

    def format_user(self, user_info: SlackUserInfo) -> Dict[str, str]:
        status_emoji_name = user_info["profile"].get("status_emoji", "")
        status_emoji = (
            get_emoji(status_emoji_name.strip(":")) if status_emoji_name else ""
        )
        status_text = user_info["profile"].get("status_text", "") or ""
        return {
            "name": name_from_user_info(self.workspace, user_info),
            "real_name": user_info["profile"].get("real_name", "") or "",
            "title": user_info["profile"].get("title", "") or "",
            "status": f"{status_emoji} {status_text}".strip(),
        }

    def _render_lines(self):
        look = shared.config.look
        option = {
            "channels": look.search_columns_channels,
            "join": look.search_columns_channels,
            "users": look.search_columns_users,
            "messages": look.search_columns_messages,
        }[self.search_type]
        columns = [c.strip() for c in option.value.split(",") if c.strip()]
        contents = format_columns(
            [line.fields for line in self._lines],
            columns,
            look.search_column_separator.value,
        )
        for line, content in zip(self._lines, contents):
            line.content = content

    async def search(self, query: Optional[str] = None):
        if self.buffer_pointer is None:
            return
        if query is not None:
            self._query = query

        self.update_title(searching=True)

        marked_lines = [self._lines[line] for line in self._marked_lines]
        marked_lines_ids = {line.content_id for line in marked_lines}
        weechat.buffer_clear(self.buffer_pointer)
        self._selected_line = 0
        weechat.prnt_y(self.buffer_pointer, 0, f'Searching for "{self._query}"...')

        if self.search_type == "channels":
            results = await self.workspace.api.edgeapi.fetch_channels_search(
                self._query
            )
            self._lines = marked_lines + [
                BufferLine(
                    "channels",
                    self.format_channel(channel, results.get("member_channels", [])),
                    channel["id"],
                )
                for channel in results["results"]
                if channel["id"] not in marked_lines_ids
            ]
        elif self.search_type == "join":
            if self._join_channels is None:
                response = await self.workspace.api.fetch_conversations_list_public(
                    limit=None
                )
                self._join_channels = [
                    c for c in response["channels"] if not c.get("is_member")
                ]
            scored = [
                (score, channel)
                for channel in self._join_channels
                if channel["id"] not in marked_lines_ids
                for score in [fuzzy_score(self._query, channel["name"])]
                if score is not None
            ]
            scored.sort(key=lambda x: (x[0], x[1]["name"]))
            self._lines = marked_lines + [
                BufferLine("join", self.format_channel(channel, []), channel["id"])
                for _, channel in scored
            ]
        elif self.search_type == "users":
            results = await self.workspace.api.edgeapi.fetch_users_search(self._query)
            self._lines = marked_lines + [
                BufferLine("users", self.format_user(user), user["id"])
                for user in results["results"]
                if user["id"] not in marked_lines_ids
            ]
        elif self.search_type == "messages":
            results = await self.workspace.api.fetch_search_messages(self._query)
            self._lines = marked_lines + [
                BufferLine(
                    "messages",
                    {
                        "channel": f"#{m['channel'].get('name', '?')}",
                        "user": m.get("username", "?"),
                        "text": m.get("text", "").replace("\n", " "),
                    },
                    m["channel"]["id"],
                )
                for m in results["messages"]["matches"]
            ]
        else:
            assert_never(self.search_type)
        self._marked_lines = set(range(len(marked_lines)))
        self._render_lines()

        self.update_title()

        if not self._lines:
            weechat.prnt_y(self.buffer_pointer, 0, "No results found.")
            return

        for i in range(len(self._lines)):
            self.print(i)

    async def join_channel(self):
        marked_lines = (
            self._marked_lines if self._marked_lines else {self.selected_line}
        )
        if not self._lines:
            return
        if self.search_type in ("channels", "join"):
            for line in marked_lines:
                channel_id = self._lines[line].content_id
                conversation = await self.workspace.conversations[channel_id]
                await conversation.api.conversations_join(conversation.id)
                await conversation.open_buffer(switch=True)
        elif self.search_type == "users":
            user_ids = [self._lines[line].content_id for line in marked_lines]
            await create_conversation_for_users(self.workspace, user_ids)
        elif self.search_type == "messages":
            for channel_id in {self._lines[line].content_id for line in marked_lines}:
                conversation = await self.workspace.conversations[channel_id]
                await conversation.open_buffer(switch=True)
        else:
            assert_never(self.search_type)

    def _buffer_input_cb(self, data: str, buffer: str, input_data: str) -> int:
        if input_data == "q":
            weechat.buffer_close(buffer)
            return weechat.WEECHAT_RC_OK
        elif input_data == "$":
            self._join_channels = None
            run_async(self.search())
            return weechat.WEECHAT_RC_OK
        elif input_data == "" and self.search_type == "join":
            run_async(self.join_channel())
            return weechat.WEECHAT_RC_OK

        query = "" if input_data == "*" else input_data
        run_async(self.search(query))
        return weechat.WEECHAT_RC_OK

    def _buffer_close_cb(self, data: str, buffer: str) -> int:
        del self.workspace.search_buffers[self.search_type]

        if self.buffer_pointer in shared.buffers:
            del shared.buffers[self.buffer_pointer]

        self._buffer_pointer = None

        return weechat.WEECHAT_RC_OK
