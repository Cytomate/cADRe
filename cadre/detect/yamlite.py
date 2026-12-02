"""A small, strict YAML subset: enough for detection rules, stdlib only.

cADRe has no dependencies, and Python has no YAML parser, so rule files are read with this.
It understands the parts of YAML that rules use and refuses the rest with the file and line:

    key: value                 block mappings (nested by indentation, spaces only)
    - item                     block sequences, also "- key: value" (a mapping in a list)
    [a, 'b', {c: 1}]           flow sequences and mappings, on one line
    'single' "double\\n"       quoted strings, on one line ('' is a quote in single quotes)
    plain words                plain scalars: true/false, null/~, integers, floats, else a string
    |  |-  >  >-               block scalars (literal keeps newlines, folded joins lines)
    # comment                  comments (after whitespace, outside quotes)

Not supported (an error, never a guess): anchors and aliases (& *), tags (!), several
documents in one file, multi-line quoted or plain scalars, tabs in indentation. A date like
2026-11-10 stays a string. Duplicate keys are an error.
"""
import re

__all__ = ["YAMLError", "load", "load_file"]


class YAMLError(ValueError):
    def __init__(self, msg, line=None, source=None):
        self.msg, self.line, self.source = msg, line, source
        where = "%s:%s: " % (source or "<yaml>", line) if line else ("%s: " % source if source else "")
        super().__init__(where + msg)


_INT = re.compile(r"[-+]?[0-9]+\Z")
_FLOAT = re.compile(r"[-+]?(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?\Z")
_ESC = {"\\": "\\", '"': '"', "/": "/", "n": "\n", "t": "\t", "r": "\r", "0": "\0", " ": " ",
        "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "v": "\v"}
_HEX = {"x": 2, "u": 4, "U": 8}


def plain(s):
    """The value of a plain (unquoted) scalar."""
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT.match(s):
        return int(s)
    if _FLOAT.match(s):
        return float(s)
    return s


def _comment_at(s, start=0):
    """Index where a comment starts in s (outside quotes), or len(s)."""
    q = None
    i = start
    while i < len(s):
        c = s[i]
        if q:
            if q == '"' and c == "\\" or q == "'" and s[i:i + 2] == "''":
                i += 2
                continue
            if c == q:
                q = None
        elif c in "'\"" and (i == 0 or s[i - 1] in " \t[{,:"):
            q = c
        elif c == "#" and (i == 0 or s[i - 1] in " \t"):
            return i
        i += 1
    return len(s)


def _strip(s):
    return s[:_comment_at(s)].rstrip()


class _Parser:
    def __init__(self, text, source):
        if text.startswith("﻿"):
            text = text[1:]
        self.lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.source = source
        self.i = 0
        self.started = False

    def err(self, msg, line=None):
        return YAMLError(msg, (line if line is not None else self.i) + 1, self.source)

    # -- lines -----------------------------------------------------------------------------
    def _blank(self, k):
        s = self.lines[k].strip()
        return not s or s.startswith("#")

    def skip(self):
        """Move to the next line with content; its (indent, text) or None at the end."""
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            if not self._blank(self.i):
                body = raw.lstrip(" ")
                if body.startswith("\t"):
                    raise self.err("tab in indentation (use spaces)")
                mark = body.rstrip()
                if mark in ("---", "...") and raw == body:
                    if mark == "---" and not self.started or mark == "..." and self._rest_blank():
                        self.i += 1
                        continue
                    raise self.err("one document per file")
                self.started = True
                return len(raw) - len(body), body
            self.i += 1
        return None

    def _rest_blank(self):
        return all(self._blank(k) for k in range(self.i + 1, len(self.lines)))

    # -- document --------------------------------------------------------------------------
    def document(self):
        nxt = self.skip()
        if nxt is None:
            return None
        ind, body = nxt
        if ind:
            raise self.err("the document must start at column 1")
        if not _is_seq(body) and _key_colon(body) is None:
            v = self.scalar_line(_strip(body), ind)
            self.i += 1
            if self.skip() is not None:
                raise self.err("unexpected content after a single value")
            return v
        v = self.block(0)
        if self.skip() is not None:
            raise self.err("unexpected indentation")
        return v

    def block(self, ind):
        _, body = self.skip()
        return self.seq(ind) if _is_seq(body) else self.mapping(ind)

    def mapping(self, ind):
        out = {}
        while True:
            nxt = self.skip()
            if nxt is None:
                return out
            n, body = nxt
            if n < ind:
                return out
            if n > ind:
                raise self.err("unexpected indentation")
            if _is_seq(body):
                raise self.err("a list item where a key was expected")
            c = _key_colon(body)
            if c is None:
                raise self.err("expected 'key: value'")
            key = _key(body[:c], self.err)
            if key in out:
                raise self.err("duplicate key %r" % key)
            rest = _strip(body[c + 1:]).strip()
            line = self.i
            self.i += 1
            out[key] = self.value(rest, ind, line, allow_seq_same_indent=True)

    def seq(self, ind):
        out = []
        while True:
            nxt = self.skip()
            if nxt is None:
                return out
            n, body = nxt
            if n < ind or (n == ind and not _is_seq(body)):
                return out
            if n > ind:
                raise self.err("unexpected indentation")
            rest = body[1:]
            item = rest.lstrip(" ")
            if not item or item.startswith("#"):
                line = self.i
                self.i += 1
                out.append(self.value("", ind, line))
                continue
            col = ind + 1 + len(rest) - len(item)
            if _is_seq(item) or _key_colon(item) is not None:
                # "- key: v" / "- - x": the item is a block that starts at this column
                self.lines[self.i] = " " * col + item
                out.append(self.block(col))
            else:
                line = self.i
                self.i += 1
                out.append(self.value(_strip(item).strip(), ind, line, col=col))

    def value(self, rest, ind, line, allow_seq_same_indent=False, col=None):
        """The value after 'key:' or '- ' (rest is what followed on the same line)."""
        if rest and rest[0] in "|>":
            return self.block_scalar(rest, ind, line)
        if rest:
            self.i, here = line, self.i
            v = self.scalar_line(rest, ind)
            self.i = here
            return v
        nxt = self.skip()
        if nxt is None:
            return None
        n, body = nxt
        if n > ind:
            return self.block(n)
        if n == ind and allow_seq_same_indent and _is_seq(body):
            return self.seq(ind)
        return None

    def block_scalar(self, head, ind, line):
        m = re.match(r"([|>])([-+]?)\Z", head)
        if not m:
            raise self.err("block scalar header must be |, |-, |+, >, >- or >+", line)
        style, chomp = m.groups()
        lines, content_ind = [], None
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            if not raw.strip():
                lines.append("")
                self.i += 1
                continue
            n = len(raw) - len(raw.lstrip(" "))
            if raw[n:n + 1] == "\t" and content_ind is None:
                raise self.err("tab in indentation (use spaces)")
            if content_ind is None:
                if n <= ind:
                    break
                content_ind = n
            if n < content_ind:
                break
            lines.append(raw[content_ind:])
            self.i += 1
        body_lines = lines
        while body_lines and body_lines[-1] == "":
            body_lines = body_lines[:-1]
        trailing = len(lines) - len(body_lines)
        if style == "|":
            text = "\n".join(body_lines)
        else:
            paras, cur = [], []
            for s in body_lines:
                if s == "":
                    paras.append(" ".join(cur))
                    cur = []
                else:
                    cur.append(s)
            paras.append(" ".join(cur))
            text, k = paras[0], 1
            while k < len(paras):          # n blank lines in folded text = n newlines
                gap = 1
                while k < len(paras) and paras[k] == "" and k + 1 < len(paras):
                    gap += 1
                    k += 1
                text += "\n" * gap + paras[k]
                k += 1
        if not body_lines:
            return ""
        if chomp == "-":
            return text
        if chomp == "+":
            return text + "\n" * (1 + trailing)
        return text + "\n"

    def scalar_line(self, s, ind):
        if not s:
            return None
        c = s[0]
        if c in "[{":
            v, k = _Flow(s, self.err).value(0)
            if s[k:].strip():
                raise self.err("unexpected text after %s" % ("]" if c == "[" else "}"))
            return v
        if c in "'\"":
            v, k = _quoted(s, 0, self.err)
            if s[k:].strip():
                raise self.err("unexpected text after a quoted string")
            return v
        if c in "&*!%@`":
            raise self.err("%r is not supported in cADRe rule files (no anchors, aliases or tags)" % c)
        if c in "|>":
            raise self.err("block scalar header not allowed here")
        if c in "-?:" and s[1:2] in ("", " "):
            raise self.err("unexpected %r" % c)
        self._no_plain_continuation(ind)
        return plain(s)

    def _no_plain_continuation(self, ind):
        k = self.i + 1
        while k < len(self.lines) and self._blank(k):
            k += 1
        if k < len(self.lines):
            raw = self.lines[k]
            n = len(raw) - len(raw.lstrip(" "))
            body = raw.lstrip(" ")
            if n > ind and not _is_seq(body) and _key_colon(body) is None:
                raise self.err("a plain value can't continue on the next line (quote it, or use | or >)", k)


def _is_seq(body):
    return body == "-" or body.startswith("- ") or body.rstrip() == "-"


def _key_colon(body):
    """Index of the colon that ends a mapping key on this line, or None."""
    if body[:1] in "'\"":
        try:
            _, k = _quoted(body, 0, lambda m: YAMLError(m))
        except YAMLError:
            return None
        rest = body[k:]
        if rest.startswith(":") and (len(rest) == 1 or rest[1] in " \t"):
            return k
        return None
    if body[:1] in "[{#|>&*!%@`":
        return None
    end = _comment_at(body)
    for i in range(end):
        if body[i] == ":" and (i + 1 == end or body[i + 1] in " \t"):
            return i
    return None


def _key(s, err):
    s = s.strip()
    if s[:1] in "'\"":
        v, _ = _quoted(s, 0, err)
        return v
    if not s:
        raise err("empty key")
    v = plain(s)
    return v if isinstance(v, str) else s


def _quoted(s, i, err):
    """(value, index after the closing quote) for a quoted string starting at s[i]."""
    q = s[i]
    out = []
    k = i + 1
    while k < len(s):
        c = s[k]
        if q == "'":
            if c == "'":
                if s[k + 1:k + 2] == "'":
                    out.append("'")
                    k += 2
                    continue
                return "".join(out), k + 1
            out.append(c)
            k += 1
        else:
            if c == '"':
                return "".join(out), k + 1
            if c == "\\":
                e = s[k + 1:k + 2]
                if e in _ESC:
                    out.append(_ESC[e])
                    k += 2
                elif e in _HEX:
                    h = s[k + 2:k + 2 + _HEX[e]]
                    if not re.fullmatch(r"[0-9A-Fa-f]{%d}" % _HEX[e], h):
                        raise err("bad \\%s escape" % e)
                    out.append(chr(int(h, 16)))
                    k += 2 + _HEX[e]
                else:
                    raise err("unknown escape \\%s in a double-quoted string (regexes go in single quotes)" % e)
                continue
            out.append(c)
            k += 1
    raise err("unterminated %s string (quoted strings stay on one line; use | for longer text)"
              % ("single-quoted" if q == "'" else "double-quoted"))


class _Flow:
    """[a, b] and {k: v} on one line."""

    def __init__(self, s, err):
        self.s, self.err = s, err

    def ws(self, k):
        while k < len(self.s) and self.s[k] in " \t":
            k += 1
        if k < len(self.s) and self.s[k] == "#":
            raise self.err("comment inside [ ] or { }")
        return k

    def value(self, k):
        k = self.ws(k)
        if k >= len(self.s):
            raise self.err("unterminated [ ] or { } (keep it on one line)")
        c = self.s[k]
        if c == "[":
            out = []
            k = self.ws(k + 1)
            while True:
                if k >= len(self.s):
                    raise self.err("unterminated [ ] (keep it on one line)")
                if self.s[k] == "]":
                    return out, k + 1
                v, k = self.value(k)
                out.append(v)
                k = self.ws(k)
                if k < len(self.s) and self.s[k] == ",":
                    k = self.ws(k + 1)
                elif k < len(self.s) and self.s[k] != "]":
                    raise self.err("expected , or ] in a list")
        if c == "{":
            out = {}
            k = self.ws(k + 1)
            while True:
                if k >= len(self.s):
                    raise self.err("unterminated { } (keep it on one line)")
                if self.s[k] == "}":
                    return out, k + 1
                if self.s[k] in "'\"":
                    key, k = _quoted(self.s, k, self.err)
                else:
                    m = re.compile(r"[^,:{}\[\]]*?(?=:(?:\s|[,}])|[,}])").match(self.s, k)
                    if not m or not m.group(0).strip():
                        raise self.err("expected a key in { }")
                    key, k = m.group(0).strip(), m.end()
                k = self.ws(k)
                if self.s[k:k + 1] != ":":
                    raise self.err("expected : after key %r" % key)
                if key in out:
                    raise self.err("duplicate key %r" % key)
                v, k = self.value(k + 1)
                out[key] = v
                k = self.ws(k)
                if k < len(self.s) and self.s[k] == ",":
                    k = self.ws(k + 1)
                elif k < len(self.s) and self.s[k] != "}":
                    raise self.err("expected , or } in a mapping")
        if c in "'\"":
            return _quoted(self.s, k, self.err)
        if c in "&*!%@`|>":
            raise self.err("%r is not supported here" % c)
        m = re.compile(r"[^,\[\]{}]*").match(self.s, k)
        text = m.group(0).rstrip()
        return plain(text), k + len(text)


def load(text, source=None):
    """Parse a YAML document (the subset above). Raises YAMLError with the line number."""
    return _Parser(text, source).document()


_DOC_START = re.compile(r"---[ \t]*(?:#.*)?\Z")


def load_all(text, source=None):
    """Every document in a file whose documents are separated by '---' lines (a Sigma
    correlation and its base rules). Line numbers in errors count from the top of the file."""
    if text.startswith("﻿"):
        text = text[1:]
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    docs, start = [], 0
    for i, line in enumerate(lines + ["---"]):
        if _DOC_START.match(line):
            chunk = lines[start:i]
            if any(s.strip() and not s.strip().startswith("#") for s in chunk):
                p = _Parser("\n".join([""] * start + chunk), source)
                p.started = True              # a '---' inside a chunk is an error, not a start
                docs.append(p.document())
            start = i + 1
    return docs


def load_file(path):
    with open(path, encoding="utf-8") as f:
        return load(f.read(), path)
