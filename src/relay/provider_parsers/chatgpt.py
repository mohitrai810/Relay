"""Best-effort parser for server-rendered ChatGPT share-page message nodes."""

from html.parser import HTMLParser
import json
import re

from relay.normalization import NormalizedConversation, NormalizedMessage
from relay.provider_parsers.base import ProviderParseError


class ChatGPTParseError(ProviderParseError):
    """The saved page did not contain recognizable ChatGPT message nodes."""


_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_BLOCK_TAGS = frozenset(
    {"address", "article", "blockquote", "div", "h1", "h2", "h3", "li", "ol", "p", "pre", "section", "ul"}
)


class _MessageHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.open_tags: list[str] = []
        self.active: dict | None = None
        self.messages: list[NormalizedMessage] = []
        self.document_title: list[str] = []
        self.og_title: str | None = None
        self.in_title = False
        self.ignored_tags: list[str] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        depth = len(self.open_tags)

        if tag == "title":
            self.in_title = True
        if tag == "meta":
            prop = (attributes.get("property") or "").lower()
            if prop == "og:title":
                self.og_title = attributes.get("content")

        role = (attributes.get("data-message-author-role") or "").lower()
        # Browser-saved rendered ChatGPT pages use these stable message markers
        # even when the server response contains only the application shell.
        if role not in {"user", "assistant"}:
            testid = (attributes.get("data-testid") or "").lower()
            if testid in {"user-message", "assistant-message"}:
                role = testid.removesuffix("-message")
        if role in {"user", "assistant"}:
            if self.active is not None:
                self._finish_message()
            self.active = {
                "tag": tag,
                "depth": depth,
                "role": role,
                "chunks": [],
                "provider_id": attributes.get("data-message-id"),
                "parent_id": attributes.get("data-parent-message-id"),
            }

        if tag in {"script", "style"}:
            self.ignored_tags.append(tag)
        elif self.active is not None and tag in _BLOCK_TAGS:
            self._append_newline()

        if tag not in _VOID_TAGS:
            self.open_tags.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

        if tag in {"script", "style"}:
            for index in range(len(self.ignored_tags) - 1, -1, -1):
                if self.ignored_tags[index] == tag:
                    del self.ignored_tags[index]
                    break

        if (
            self.active is not None
            and self.active["tag"] == tag
            and len(self.open_tags) == self.active["depth"] + 1
        ):
            self._finish_message()
        elif self.active is not None and tag in _BLOCK_TAGS:
            self._append_newline()

        for index in range(len(self.open_tags) - 1, -1, -1):
            if self.open_tags[index] == tag:
                del self.open_tags[index:]
                break

    def handle_data(self, data):
        if self.in_title:
            self.document_title.append(data)
        if self.active is not None and not self.ignored_tags:
            self.active["chunks"].append(data)

    def _append_newline(self):
        if self.active is not None:
            chunks = self.active["chunks"]
            if chunks and not chunks[-1].endswith("\n"):
                chunks.append("\n")

    def _finish_message(self):
        active = self.active
        if active is None:
            return
        raw_text = "".join(active["chunks"])
        lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in raw_text.splitlines()]
        content = "\n".join(line for line in lines if line)
        if content:
            self.messages.append(
                NormalizedMessage(
                    role=active["role"],
                    content=content,
                    sequence=len(self.messages),
                    provider_message_id=active["provider_id"],
                    parent_provider_message_id=active["parent_id"],
                    metadata={
                        "extraction": "data-message-author-role"
                        if active["provider_id"] is not None
                        else "data-testid-rendered-message",
                    },
                )
            )
        self.active = None


def parse_chatgpt_share_page(body: bytes) -> NormalizedConversation:
    """Parse user/assistant text from explicit role-marked server HTML nodes.

    This intentionally does not execute scripts or infer conversation text
    from arbitrary page content. Client-rendered pages without these nodes fail
    with a clear error and need a provider-specific adapter update.
    """
    stripped = body.lstrip()
    if stripped.startswith(b"{"):
        return _parse_chatgpt_share_json(stripped)
    parser = _MessageHTMLParser()
    parser.feed(body.decode("utf-8-sig", errors="replace"))
    parser.close()
    if parser.active is not None:
        parser._finish_message()
    if not parser.messages:
        raise ChatGPTParseError(
            "No transcript markup was present in the fetched HTML; the share response "
            "may contain only page metadata or require client-side rendering. Relay "
            "does not execute page scripts or bypass access controls. Use a public "
            "share page that returns transcript HTML or import a local export JSON file."
        )

    title = (parser.og_title or " ".join(parser.document_title)).strip()
    if title.lower() in {"chatgpt", "chatgpt - openai"}:
        title = ""
    return NormalizedConversation(title=title or None, messages=tuple(parser.messages))


def _parse_chatgpt_share_json(body: bytes) -> NormalizedConversation:
    """Parse the public ``backend-api/share/<id>`` response."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ChatGPTParseError("ChatGPT share endpoint returned invalid JSON.") from exc
    nodes = payload.get("linear_conversation") or list((payload.get("mapping") or {}).values())
    messages = []
    for node in nodes:
        message = node.get("message") if isinstance(node, dict) else None
        if not message or not message.get("content"):
            continue
        role = (message.get("author") or {}).get("role")
        if role not in {"user", "assistant"}:
            continue
        content = message.get("content") or {}
        parts = content.get("parts") or []
        text_parts = [part for part in parts if isinstance(part, str) and part.strip()]
        if not text_parts and isinstance(content.get("text"), str):
            text_parts = [content["text"]]
        text = "\n\n".join(text_parts).strip()
        if not text:
            continue
        messages.append(NormalizedMessage(
            role=role,
            content=text,
            sequence=len(messages),
            provider_message_id=message.get("id"),
            metadata={"extraction": "chatgpt-backend-api-share"},
        ))
    if not messages:
        raise ChatGPTParseError("ChatGPT share endpoint returned no visible messages.")
    return NormalizedConversation(title=(payload.get("title") or None), messages=tuple(messages))
