"""Pictures, charts and other display components in the Assistant's chat messages.

A chat message may carry ``components``: a list of :mod:`hani2.tools.ui` components the page
renders under the message's text. Only display components are kept (no buttons or inputs: a
question with answer buttons is :meth:`~hani2.assistant.Assistant.ask_user`). Pictures become
``data:`` URLs when they are files or Matplotlib figures, so a recording keeps them.
"""

from __future__ import annotations

import base64
import io
import mimetypes
from pathlib import Path
from typing import Any

from hani2.tools import ui

__all__ = ["components", "chart_figure", "DISPLAY_TYPES", "MAX_IMAGE_BYTES", "MAX_COMPONENTS"]

#: component types a chat message may carry
DISPLAY_TYPES = frozenset({"markdown", "text", "heading", "alert", "badge", "stat", "stats", "kv", "html", "image",
                           "figure", "divider", "legend", "progress", "outcome", "plot", "table", "row", "column",
                           "grid", "card"})
#: the largest picture (bytes) a message may carry
MAX_IMAGE_BYTES = 2_000_000
#: the most media (bytes of JSON) one session's chat may hold: every state push carries the chat
MAX_SESSION_MEDIA = 8_000_000
MAX_COMPONENTS = 8
#: the most series and points of a chart from the language model's send_chart
MAX_SERIES, MAX_POINTS = 12, 500
_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/svg+xml", "image/webp"}


def _data_url(kind: str, data: bytes) -> str:
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"the picture is larger than {MAX_IMAGE_BYTES // 1_000_000} MB")
    return f"data:{kind};base64," + base64.b64encode(data).decode()


def _image_src(image: Any) -> str:
    """A ``data:`` URL for ``image``: a picture file, a Matplotlib figure, PNG bytes or a ``data:``
    URL. Pictures are embedded, never fetched from elsewhere: a page that loaded an outside URL would
    tell that server who the participant is."""
    if hasattr(image, "savefig"):  # a Matplotlib figure
        buf = io.BytesIO()
        image.savefig(buf, format="png", bbox_inches="tight", dpi=110)
        return _data_url("image/png", buf.getvalue())
    if isinstance(image, (bytes, bytearray)):
        return _data_url("image/png", bytes(image))
    text = str(image).strip()
    if text.startswith("data:image/"):
        if len(text) > MAX_IMAGE_BYTES * 4 // 3 + 100:
            raise ValueError(f"the picture is larger than {MAX_IMAGE_BYTES // 1_000_000} MB")
        return text
    if text.startswith(("http://", "https://")):
        raise ValueError("pictures are embedded, not loaded from a URL: download it and pass the file")
    path = Path(text).expanduser()
    if not path.is_file():
        raise ValueError(f"image must be a picture file, a data: URL or a Matplotlib figure, not {text[:80]!r}")
    kind = mimetypes.guess_type(path.name)[0] or ""
    if kind not in _IMAGE_TYPES:
        raise ValueError(f"{path.name} is not a PNG, JPEG, GIF, SVG or WebP picture")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(f"{path.name} is larger than {MAX_IMAGE_BYTES // 1_000_000} MB")
    return _data_url(kind, path.read_bytes())


def _display_only(c: Any) -> dict | None:
    if not isinstance(c, dict) or c.get("type") not in DISPLAY_TYPES:
        return None
    out = dict(c)
    if isinstance(out.get("children"), list):
        out["children"] = [x for x in (_display_only(y) for y in out["children"]) if x is not None]
    if out.get("type") == "figure" and _display_only(out.get("image")) is None:
        return None
    if out.get("type") == "image" and not str(out.get("src") or "").startswith("data:image/"):
        return None  # embedded pictures only (see _image_src)
    if out.get("type") == "image" and out.get("dark_src") and not str(out["dark_src"]).startswith("data:image/"):
        out["dark_src"] = None
    if out.get("type") == "table":
        out.pop("on_select", None)
    return out


def components(*, image: Any = None, chart: Any = None, caption: str | None = None,
               components: list | None = None) -> list[dict]:
    """The components of one chat message (raises ``ValueError`` for a picture it cannot read)."""
    out: list[dict] = []
    if image is not None:
        out.append(ui.image(_image_src(image), alt=caption or "", max_height=360))
    if chart is not None:
        if hasattr(chart, "savefig"):
            out.append(ui.image(_image_src(chart), alt=caption or "chart", max_height=360))
        else:
            c = ui.plot(chart, height=260)
            layout = c["figure"].setdefault("layout", {}) if isinstance(c.get("figure"), dict) else {}
            if isinstance(layout, dict):  # a chat bubble is small: Plotly's default margins would leave it half empty
                title = layout.get("title")
                layout.setdefault("margin", {"l": 50, "r": 10, "t": 36 if title else 12, "b": 44})
            out.append(c)
    for c in components or []:
        d = _display_only(c)
        if d is not None:
            out.append(d)
    if caption and out:
        out.append(ui.markdown(f"*{caption}*"))
    return out[:MAX_COMPONENTS]


def chart_figure(kind: str, series: list[dict], *, title: str = "", x_label: str = "",
                 y_label: str = "") -> dict:
    """A Plotly figure dict from a plain description (what the language model's ``send_chart``
    gives): ``kind`` is ``bar``, ``line``, ``scatter`` or ``pie``; each series is
    ``{"name", "x": [...], "y": [...]}`` (for ``pie``: ``labels`` / ``values`` or ``x`` / ``y``)."""
    kind = kind if kind in ("bar", "line", "scatter", "pie") else "bar"
    data = []
    for s in (series or [])[:MAX_SERIES]:
        if not isinstance(s, dict):
            continue
        x = list(s.get("x") or s.get("labels") or [])[:MAX_POINTS]
        y = list(s.get("y") or s.get("values") or [])[:MAX_POINTS]
        if kind == "pie":
            data.append({"type": "pie", "labels": x, "values": y, "name": str(s.get("name") or ""), "hole": 0.35})
        elif kind == "bar":
            data.append({"type": "bar", "x": x, "y": y, "name": str(s.get("name") or "")})
        else:
            data.append({"type": "scatter", "mode": "lines+markers" if kind == "line" else "markers",
                         "x": x, "y": y, "name": str(s.get("name") or "")})
    layout: dict[str, Any] = {"margin": {"l": 40, "r": 10, "t": 30 if title else 10, "b": 40},
                              "showlegend": len(data) > 1 or kind == "pie"}
    if title:
        layout["title"] = {"text": str(title), "font": {"size": 13}}
    if x_label:
        layout["xaxis"] = {"title": {"text": str(x_label)}}
    if y_label:
        layout["yaxis"] = {"title": {"text": str(y_label)}}
    return {"data": data, "layout": layout}
