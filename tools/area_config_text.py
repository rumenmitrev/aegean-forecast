"""Pure text-splicing helpers for area.json (JSON with `//` line comments).

Saving from the editor must not regenerate the file: every comment, every other
key and all other formatting stay byte-identical.  Only the value of the
top-level "spots" array and of "routing"."stops" is rewritten.  Points that did
not change keep their original line verbatim (so e.g. `"lat": 36.90` survives).
Comments *inside* those two arrays are not preserved (there are none today).

Stdlib only; no import of aegean_forecast (which loads area.json at import).
"""
import json

SPOT_KEYS = ("name", "lat", "lon", "short", "short_mobile")
STOP_KEYS = ("name", "lat", "lon", "depart")

STOPS_COMMENT = (
    "Route stops: the harbours/anchorages the boat sails between (each\n"
    "consecutive pair is one leg; optional \"depart\" = ISO date the leg\n"
    "starting at that stop leaves; last == first makes a circular route).\n"
    "Not to be confused with \"spots\" below, which are FORECAST points where\n"
    "weather is sampled."
)
ROUTING_COMMENT = "---- Routing (route stops; see below) ----"


def strip_json_comments(text):
    """Same behaviour as aegean_forecast.strip_json_comments (kept local so the
    editor works even when area.json is currently broken)."""
    out, in_string, escape, i, n = [], False, False, 0, len(text)
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_string = False
            i += 1
            continue
        if c == '"':
            in_string = True
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def parse(text):
    return json.loads(strip_json_comments(text))


# ---- tiny scanner ---------------------------------------------------------

def _skip_ws(text, i):
    n = len(text)
    while i < n:
        if text[i] in " \t\r\n":
            i += 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        else:
            break
    return i


def _string_end(text, i):
    """i at opening quote -> index just past the closing quote."""
    i += 1
    while text[i] != '"':
        i += 2 if text[i] == "\\" else 1
    return i + 1


def _value_end(text, i):
    c = text[i]
    if c == '"':
        return _string_end(text, i)
    if c in "[{":
        depth = 0
        while True:
            c = text[i]
            if c == '"':
                i = _string_end(text, i)
                continue
            if text.startswith("//", i):
                i = _skip_ws(text, i)
                continue
            if c in "[{":
                depth += 1
            elif c in "]}":
                depth -= 1
                if depth == 0:
                    return i + 1
            i += 1
    while i < len(text) and text[i] not in ",]} \t\r\n/":
        i += 1
    return i


def _members(text, start, end):
    """Members of the object whose '{' is at `start` and '}' at end-1.
    Returns dict key -> (key_start, value_start, value_end)."""
    out = {}
    i = _skip_ws(text, start + 1)
    while i < end - 1:
        if text[i] != '"':
            raise ValueError("unexpected character in object at %d" % i)
        ks = i
        ke = _string_end(text, i)
        key = json.loads(text[ks:ke])
        i = _skip_ws(text, ke)
        if text[i] != ":":
            raise ValueError("expected ':' after key %r" % key)
        vs = _skip_ws(text, i + 1)
        ve = _value_end(text, vs)
        out.setdefault(key, (ks, vs, ve))
        i = _skip_ws(text, ve)
        if i < len(text) and text[i] == ",":
            i = _skip_ws(text, i + 1)
    return out


def _items(text, start, end):
    """Value spans of the elements of the array text[start:end]."""
    spans = []
    i = _skip_ws(text, start + 1)
    while i < end - 1:
        ve = _value_end(text, i)
        spans.append((i, ve))
        i = _skip_ws(text, ve)
        if i < len(text) and text[i] == ",":
            i = _skip_ws(text, i + 1)
    return spans


def _top(text):
    i = _skip_ws(text, 0)
    if text[i] != "{":
        raise ValueError("area.json must be an object")
    return i, _value_end(text, i)


def _line_indent(text, pos):
    ls = text.rfind("\n", 0, pos) + 1
    seg = text[ls:pos]
    return seg if not seg.strip() else ""


# ---- formatting -----------------------------------------------------------

def fmt_num(v):
    v = round(float(v), 4)
    return repr(v)


def fmt_point(p, keys):
    parts = []
    for k in keys:
        if k in ("lat", "lon"):
            parts.append('"%s": %s' % (k, fmt_num(p[k])))
        elif k in p and p[k] not in (None, ""):
            parts.append('"%s": %s' % (k, json.dumps(p[k], ensure_ascii=False)))
        elif k not in ("depart",):
            parts.append('"%s": %s' % (k, json.dumps(p.get(k, ""), ensure_ascii=False)))
    return "{" + ", ".join(parts) + "}"


def _norm(p, keys):
    d = {k: p[k] for k in keys if k in p and p[k] not in (None, "")}
    for k in ("lat", "lon"):
        if k in d:
            d[k] = round(float(d[k]), 4)
    return d


def _render_array(text, vs, ve, points, keys, indent):
    """Array text for `points`, reusing the original line of unchanged items."""
    old = {}
    if text[vs] == "[":
        for a, b in _items(text, vs, ve):
            try:
                d = json.loads(strip_json_comments(text[a:b]))
            except ValueError:
                continue
            old.setdefault(json.dumps(_norm(d, keys), sort_keys=True), text[a:b])
    if not points:
        return "[]"
    lines = []
    for p in points:
        raw = old.get(json.dumps(_norm(p, keys), sort_keys=True))
        lines.append(indent + "  " + (raw if raw is not None else fmt_point(p, keys)))
    return "[\n" + ",\n".join(lines) + "\n" + indent + "]"


# ---- public ---------------------------------------------------------------

def splice_stops(text, stops):
    ts, te = _top(text)
    top = _members(text, ts, te)
    if "routing" in top:
        ks, vs, ve = top["routing"]
        if text[vs] != "{":
            raise ValueError('"routing" is not an object')
        rkey_indent = _line_indent(text, ks)
        mem = _members(text, vs, ve)
        if "stops" in mem:
            sks, svs, sve = mem["stops"]
            ind = _line_indent(text, sks) or rkey_indent + "  "
            return text[:svs] + _render_array(text, svs, sve, stops, STOP_KEYS, ind) + text[sve:]
        if not stops:
            return text
        ind = rkey_indent + "  "
        block = "".join(ind + "// " + l + "\n" for l in STOPS_COMMENT.split("\n"))
        arr = _render_array(text, 0, 0, stops, STOP_KEYS, ind)
        if mem:
            ins = "\n" + block + ind + '"stops": ' + arr + ",\n"
            # existing text after '{' already starts with a newline
            return text[:vs + 1] + ins.rstrip("\n") + text[vs + 1:]
        return text[:vs + 1] + "\n" + block + ind + '"stops": ' + arr + "\n" + rkey_indent + text[vs + 1:].lstrip(" \t\r\n")
    if not stops:
        return text
    if "spots" not in top:
        raise ValueError('area.json has no "spots" key to anchor a "routing" section')
    sks = top["spots"][0]
    ind = _line_indent(text, sks)
    # insert above the comment block that directly precedes "spots"
    pos = text.rfind("\n", 0, sks) + 1
    while pos > 0:
        prev = text.rfind("\n", 0, pos - 1) + 1
        if text[prev:pos].strip().startswith("//"):
            pos = prev
        else:
            break
    inner = ind + "  "
    block = "".join(inner + "// " + l + "\n" for l in STOPS_COMMENT.split("\n"))
    arr = _render_array(text, 0, 0, stops, STOP_KEYS, inner)
    new = (ind + "// " + ROUTING_COMMENT + "\n" + ind + '"routing": {\n' + block
           + inner + '"stops": ' + arr + "\n" + ind + "},\n\n")
    return text[:pos] + new + text[pos:]


def splice_spots(text, spots):
    ts, te = _top(text)
    top = _members(text, ts, te)
    if "spots" not in top:
        raise ValueError('area.json has no "spots" key')
    ks, vs, ve = top["spots"]
    if text[vs] != "[":
        raise ValueError('"spots" is not an array')
    ind = _line_indent(text, ks)
    return text[:vs] + _render_array(text, vs, ve, spots, SPOT_KEYS, ind) + text[ve:]


def splice_config(text, spots=None, stops=None):
    """Return text with spots and/or stops replaced (None = leave alone)."""
    if stops is not None:
        text = splice_stops(text, stops)
    if spots is not None:
        text = splice_spots(text, spots)
    return text


def extract_points(text):
    """(spots, stops) as currently stored in the text."""
    cfg = parse(text)
    return cfg.get("spots", []), (cfg.get("routing") or {}).get("stops", [])
