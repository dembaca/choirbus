"""Tool-call remnants in a field's text (RT-6.14 step 11).

A model that writes a tool call badly can leave a field open: its value then holds
`</recommendation>` and the next argument as `<parameter name="decision">…`. The server
took such a value as it came and an ask reached the owner with the markup in its text
(#992). The tools that post text check every text field with `find` first and refuse
the call, naming the field. Markup in a fenced or inline code span is quoted on purpose
and passes.
"""

import re
from collections.abc import Mapping

# Only a closed span hides markup: a fence or a backtick left open is what a spilled field
# looks like and must not hide what follows. An inline span stays on one line.
_FENCE = re.compile(r"(`{3,}|~{3,}).*?\1", re.S)
_INLINE = re.compile(r"(`+)(?!`)[^\n]*?(?<!`)\1(?!`)")
# The call's own tags, also with a namespace prefix before the tag name as some models write them.
_NS = r"(?:[\w-]+:)?"
_CALL = re.compile(rf"<\s*{_NS}(?:parameter|invoke)\s+name\s*=|"
                   rf"</\s*{_NS}(?:parameter|invoke|function_calls)\s*>", re.I)


def _outside_code(text: str) -> str:
    return _INLINE.sub(" ", _FENCE.sub(" ", text))


def _texts(value: object) -> list[str]:
    """Every string in a value (a goal's fields are nested lists and objects)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [t for v in value.values() for t in _texts(v)]
    if isinstance(value, (list, tuple)):
        return [t for v in value for t in _texts(v)]
    return []


def find(fields: Mapping[str, object], names: tuple[str, ...] | None = None) -> str:
    """Why the call is refused, '' when no field holds a remnant. `fields`: the tool's
    text fields by name; `names`: the tool's argument names for the closing-tag test
    (default the keys of `fields`)."""
    closing = re.compile(r"</\s*(?:%s)\s*>" % "|".join(re.escape(n) for n in names or tuple(fields)), re.I)
    for name, value in fields.items():
        for text in _texts(value):
            plain = _outside_code(text)
            if hit := (_CALL.search(plain) or closing.search(plain)):
                return (f"{name}: holds tool-call markup (`{hit.group(0)}`) outside a code span, so the call "
                        "was malformed (a field not closed); nothing is posted. Send the call again with "
                        "each field on its own; to quote such markup, put it in a code span")
    return ""
