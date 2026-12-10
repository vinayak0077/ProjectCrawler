
"""project_crawler.py - map a project folder into one AI-friendly PROJECT_MAP.md.

Run:
    python project_crawler.py          # maps the folder this script lives in
    python project_crawler.py PATH     # maps PATH instead

Output: PROJECT_MAP.md inside the mapped folder (overwritten on every run). It has a
header (name, languages, entry points, counts, git hash, timestamp), a legend, and
line-oriented sections, each inside a fenced block:
    D folders      F files          A image assets      M manifest dependencies
    S symbols (with calls= / called_by=)   I imports   R relevance labels
A trailing "?" always means "uncertain, verify in the source".
Python is parsed exactly with ast; other languages use the LANGUAGES table below.
Standard library only (Python 3.8+).
"""

import ast
import datetime
import json
import os
import posixpath
import re
import struct
import subprocess
import sys
import warnings
from collections import defaultdict

# ======================================================================
# Constants
# ======================================================================
OUTPUT_NAME = "PROJECT_MAP.md"
IGNORE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "env",
               "dist", "build", "target", ".idea", ".vscode"}
BINARY_EXTS = {".png", ".jpg", ".gif", ".ico", ".pdf", ".zip", ".exe", ".dll",
               ".so", ".pyc", ".lock", ".woff", ".woff2", ".ttf"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".bmp", ".webp", ".svg"}
MAX_BYTES = 1024 * 1024        # skip files larger than this
MAX_SCAN_LINES = 3000          # give up looking for a block end after this many lines
MAX_HEADER_LINES = 8           # a declaration must open its block within this many lines
CONTAINERS = {"class", "struct", "interface", "enum", "trait", "impl", "module", "namespace",
              "object", "protocol", "extension", "record", "mixin", "actor", "union", "type"}
FUNC_KINDS = {"fn", "method"}
NOT_NAMES = {"if", "for", "while", "switch", "catch", "return", "else", "elif", "function",
             "sizeof", "foreach", "using", "lock", "when", "with", "await", "new", "throw",
             "match", "do", "try", "except", "on", "unless", "until", "case", "defined"}
DECL_WORDS = {"def", "function", "fn", "func", "class", "sub", "fun", "defp", "defmacro",
              "interface", "struct", "enum", "trait", "impl"}
CALL_RX = re.compile(r"\b([A-Za-z_]\w{3,})\s*\(")


# ======================================================================
# Language registry
# ======================================================================
# HOW TO ADD A LANGUAGE: copy any entry below and change it.
#   ext   : file extensions (lowercase, with the dot)
#   block : how to find where a symbol ends
#           "brace"   count { and } (curly-brace languages)
#           "indent"  last line indented deeper than the declaration (Python-style)
#           "keyword" matching `end` at the same indentation (Ruby-style)
#   decl  : list of (regex, kind). Each regex is matched against ONE line from its
#           start and needs exactly ONE capture group: the symbol name.
#           The first matching regex wins; kind is a label such as fn, class, struct.
#   lc    : (optional) line-comment marker, default "//". "/* */" is only honoured
#           when lc is "//".
#   imp   : (optional) list of (regex, mode); group 1 is the imported thing.
#           mode "dot" = dotted/module name, "path" = file path, "spec" = JS-style
#           (only ./relative paths are internal), "ext" = always external.

def _mods(words, required=False):
    return r"(?:(?:" + "|".join(words) + r")\s+)" + ("+" if required else "*")


def _decls(mods, *kinds):
    return [(r"^\s*" + mods + k + r"\s+([\w$]+)", k) for k in kinds]


_TYPE = r"[\w.]+(?:<[^>]*>)?(?:\[\])*\??"
_JSX = r"(?:export\s+)?(?:default\s+)?"
_ACCESS = ("public", "private", "protected", "internal")
_JAVA = ("public", "private", "protected", "static", "final", "abstract", "sealed",
         "strictfp", "synchronized", "native", "default")
_CS = _ACCESS + ("static", "virtual", "override", "abstract", "async", "sealed", "extern",
                 "unsafe", "partial", "new", "readonly")
_C_FN = (r"^[A-Za-z_][\w \t\*&:<>,~]*?[ \t\*&](\w+)\s*\([^;]*$", "fn")
_C_AGG = _decls(r"(?:typedef\s+)?", "struct", "enum", "union")
_C_INC = [(r'^\s*#\s*(?:include|import)\s*"([^"]+)"', "path"),
          (r"^\s*#\s*(?:include|import)\s*<([^>]+)>", "ext")]
_JS_DECL = [
    (r"^\s*" + _JSX + r"(?:async\s+)?function\b\s*\*?\s*([\w$]+)", "fn"),
    (r"^\s*" + _JSX + r"(?:abstract\s+)?class\s+([\w$]+)", "class"),
    (r"^\s*" + _JSX + r"(?:const|let|var)\s+([\w$]+)\s*(?::[^=]+)?=\s*(?:async\s*)?"
     r"(?:\([^)]*\)|[\w$]+)\s*(?::[^=]+)?=>", "fn"),
    (r"^\s*" + _JSX + r"(?:const|let|var)\s+([\w$]+)\s*=\s*(?:async\s+)?function\b", "fn"),
    (r"^\s+(?:(?:public|private|protected|static|async|override|readonly|get|set)\s+)*\*?"
     r"([\w$]+)\s*(?:<[^>]*>)?\s*\([^)]*\)\s*(?::\s*[^{;=]+)?\{", "method"),
]
_JS_IMP = [
    (r"""\bimport\s+(?:[^'";]*?\sfrom\s+)?['"]([^'"]+)['"]""", "spec"),
    (r"""\bexport\s+[^'";]*?\sfrom\s+['"]([^'"]+)['"]""", "spec"),
    (r"""\brequire\(\s*['"]([^'"]+)['"]\s*\)""", "spec"),
    (r"""\bimport\(\s*['"]([^'"]+)['"]\s*\)""", "spec"),
]
_JAVA_FN = (r"^\s*" + _mods(_JAVA, True) + r"(?:<[^>]+>\s*)?" + _TYPE + r"\s+(\w+)\s*\(", "fn")
_JAVA_IMP = [(r"^\s*import\s+(?:static\s+)?([\w.]+?)(?:\.\*)?\s*;", "dot")]
_RS_VIS = r"(?:pub(?:\([^)]*\))?\s+)?"

LANGUAGES = {
    # ---------------------------------------------------------------- Tier 1
    "Python": {"ext": [".py", ".pyw"], "block": "indent", "lc": "#",   # ast is used first;
              "decl": [(r"^\s*(?:async\s+)?def\s+(\w+)", "fn"),         # this is the fallback
                       (r"^\s*class\s+(\w+)", "class")]},
    "JavaScript": {"ext": [".js", ".jsx", ".mjs", ".cjs"], "block": "brace",
                   "decl": _JS_DECL, "imp": _JS_IMP},
    "TypeScript": {"ext": [".ts", ".tsx"], "block": "brace", "imp": _JS_IMP,
                   "decl": _JS_DECL + _decls(_JSX, "interface", "enum")
                   + [(r"^\s*" + _JSX + r"type\s+([\w$]+)\s*(?:<[^=]*>)?\s*=", "type")]},
    "Java": {"ext": [".java"], "block": "brace", "imp": _JAVA_IMP,
             "decl": _decls(_mods(_JAVA), "class", "interface", "enum", "record") + [_JAVA_FN]},
    "C": {"ext": [".c"], "block": "brace", "imp": _C_INC, "decl": [_C_FN] + _C_AGG},
    "C++": {"ext": [".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".h"], "block": "brace",
            "imp": _C_INC,   # note: .h files are treated as C++ (superset of the C patterns)
            "decl": [(r"^[A-Za-z_][\w \t\*&:<>,~]*?(?:\w+::)+(~?\w+)\s*\([^;]*$", "method"),
                     _C_FN,
                     (r"^\s+(?:(?:virtual|static|inline|explicit|constexpr)\s+)*(?:[\w:<>\*&~,]+\s+)*?"
                      r"([~\w]+)\s*\([^;]*\)\s*(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?"
                      r"(?:final\s*)?\{\s*$", "method")]
            + _decls(r"(?:template\s*<[^>]*>\s*)?", "class", "struct")
            + _decls("", "namespace", "enum", "union")},
    "C#": {"ext": [".cs"], "block": "brace",
           "imp": [(r"^\s*using\s+(?:static\s+)?([\w.]+)\s*;", "dot")],
           "decl": _decls(_mods(_CS), "class", "struct", "interface", "enum", "record")
           + [(r"^\s*" + _mods(_CS, True) + _TYPE + r"\s+(\w+)\s*(?:<[^>]*>)?\s*\(", "fn")]},
    "Go": {"ext": [".go"], "block": "brace",   # imports handled specially in build_imports
           "decl": [(r"^func\s+\([^)]*\)\s*(\w+)", "method"), (r"^func\s+(\w+)", "fn"),
                    (r"^type\s+(\w+)\s+struct\b", "struct"),
                    (r"^type\s+(\w+)\s+interface\b", "interface")]},
    "Rust": {"ext": [".rs"], "block": "brace",
             "imp": [(r"^\s*" + _RS_VIS + r"mod\s+(\w+)\s*;", "dot"),
                     (r"^\s*" + _RS_VIS + r"use\s+(?:crate|self|super)::(\w+)", "dot"),
                     (r"^\s*" + _RS_VIS + r"use\s+(?!crate\b|self\b|super\b)(\w+)", "ext")],
             "decl": [(r'^\s*' + _RS_VIS + r'(?:(?:async|unsafe|const|extern(?:\s+"[^"]*")?)\s+)*fn\s+(\w+)', "fn"),
                      (r"^\s*" + _RS_VIS + r"struct\s+(\w+)", "struct"),
                      (r"^\s*" + _RS_VIS + r"enum\s+(\w+)", "enum"),
                      (r"^\s*" + _RS_VIS + r"(?:unsafe\s+)?trait\s+(\w+)", "trait"),
                      (r"^\s*(?:unsafe\s+)?impl(?:<[^>]*>)?\s+(?:[\w:<>,\s&]+?\s+for\s+)?(\w+)", "impl"),
                      (r"^\s*" + _RS_VIS + r"mod\s+(\w+)", "module")]},
    "PHP": {"ext": [".php"], "block": "brace",
            "imp": [(r"^\s*use\s+(?:function\s+|const\s+)?([\w\\]+)", "dot"),
                    (r"""\b(?:require|include)(?:_once)?\s*\(?\s*(?:__DIR__\s*\.\s*)?['"]([^'"]+)['"]""", "path")],
            "decl": [(r"^\s*(?:(?:public|private|protected|static|final|abstract)\s+)*function\s+&?(\w+)", "fn")]
            + _decls(r"(?:(?:abstract|final|readonly)\s+)*", "class")
            + _decls("", "interface", "trait", "enum")},
    # ---------------------------------------------------------------- Tier 2
    "Ruby": {"ext": [".rb", ".rake"], "block": "keyword", "lc": "#",
             "imp": [(r"""^\s*require_relative\s+['"]([^'"]+)['"]""", "path"),
                     (r"""^\s*require\s+['"]([^'"]+)['"]""", "path")],
             "decl": [(r"^\s*def\s+(?:self\.)?(\w+[?!=]?)", "fn"), (r"^\s*class\s+(\w+)", "class"),
                      (r"^\s*module\s+(\w+)", "module")]},
    "Swift": {"ext": [".swift"], "block": "brace",
              "imp": [(r"^\s*(?:@\w+\s+)?import\s+(\w+)", "ext")],
              "decl": [(r"^\s*" + _mods(_ACCESS + ("fileprivate", "open", "static", "class", "final",
                                                  "override", "mutating", r"@\w+")) + r"func\s+(\w+)", "fn")]
              + _decls(_mods(_ACCESS + ("fileprivate", "open", "final")),
                       "class", "struct", "enum", "protocol", "extension", "actor")},
    "Kotlin": {"ext": [".kt", ".kts"], "block": "brace",
               "imp": [(r"^\s*import\s+([\w.]+)", "dot")],
               "decl": [(r"^\s*" + _mods(_ACCESS + ("override", "suspend", "inline", "open", "abstract"))
                         + r"fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)\s*\(", "fn")]
               + _decls(_mods(_ACCESS + ("enum", "data", "sealed", "abstract", "open", "inner",
                                         "annotation", "value")), "class", "interface", "object")},
    "Scala": {"ext": [".scala", ".sc"], "block": "brace",
              "imp": [(r"^\s*import\s+([\w.]+)", "dot")],
              "decl": [(r"^\s*" + _mods(("private", "protected", "implicit", "override", "final", "lazy"))
                        + r"def\s+(\w+)", "fn")]
              + _decls(_mods(("case", "sealed", "abstract", "final", "private", "protected")),
                       "class", "object", "trait")},
    "Dart": {"ext": [".dart"], "block": "brace",
             "imp": [(r"""^\s*(?:import|export|part)\s+['"]([^'"]+)['"]""", "path")],
             "decl": _decls(_mods(("abstract", "base", "final", "sealed", "interface")),
                            "class", "mixin", "enum", "extension")
             + [(r"^\s*(?:(?:static|external)\s+)?(?:[\w<>?,\[\]]+\s+)+(\w+)\s*\([^;]*\)\s*"
                 r"(?:async\*?\s*|sync\*\s*)?(?:\{|=>)", "fn")]},
    "Lua": {"ext": [".lua"], "block": "keyword", "lc": "--",
            "imp": [(r"""\brequire\s*\(?\s*['"]([^'"]+)['"]""", "dot")],
            "decl": [(r"^\s*(?:local\s+)?function\s+([\w.:]+)", "fn"),
                     (r"^\s*(?:local\s+)?([\w.]+)\s*=\s*function\s*\(", "fn")]},
    "Shell": {"ext": [".sh", ".bash", ".zsh"], "block": "brace", "lc": "#",
              "imp": [(r"""^\s*(?:source|\.)\s+['"]?([^\s'";]+)""", "path")],
              "decl": [(r"^\s*function\s+([\w-]+)", "fn"),
                       (r"^\s*([\w-]+)\s*\(\)\s*(?:\{.*)?$", "fn")]},
    "Perl": {"ext": [".pl", ".pm"], "block": "brace", "lc": "#",
             "imp": [(r"^\s*(?:use|require)\s+([A-Z][\w:]*)", "dot")],
             "decl": [(r"^\s*sub\s+(\w+)", "fn"), (r"^\s*package\s+([\w:]+)", "module")]},
    "Elixir": {"ext": [".ex", ".exs"], "block": "keyword", "lc": "#",
               "imp": [(r"^\s*(?:alias|import|require|use)\s+([A-Z][\w.]*)", "dot")],
               "decl": [(r"^\s*defmodule\s+([\w.]+)", "module"), (r"^\s*defp?\s+(\w+[?!]?)", "fn"),
                        (r"^\s*defmacrop?\s+(\w+)", "fn")]},
    "Haskell": {"ext": [".hs"], "block": "indent", "lc": "--",   # range covers the signature only
                "imp": [(r"^import\s+(?:qualified\s+)?([\w.]+)", "dot")],
                "decl": [(r"^([a-z_][\w']*)\s*::", "fn"), (r"^(?:data|newtype|type)\s+([A-Z]\w*)", "type"),
                         (r"^class\s+(?:\([^)]*\)\s*=>\s*)?([A-Z]\w*)", "class")]},
    # ---------------------------------------------------------------- Tier 3
    "R": {"ext": [".r"], "block": "brace", "lc": "#",
          "imp": [(r"""\bsource\(\s*['"]([^'"]+)['"]""", "path"),
                  (r"""\b(?:library|require)\(\s*['"]?(\w[\w.]*)""", "ext")],
          "decl": [(r"^\s*([\w.]+)\s*(?:<-|=)\s*function\s*\(", "fn")]},
    "Objective-C": {"ext": [".m", ".mm"], "block": "brace", "imp": _C_INC,
                    "decl": [(r"^[-+]\s*\([^)]*\)\s*(\w+)", "method"), _C_FN]},
    "Julia": {"ext": [".jl"], "block": "keyword", "lc": "#",
              "imp": [(r'\binclude\(\s*"([^"]+)"', "path"),
                      (r"^\s*(?:using|import)\s+([\w.]+)", "ext")],
              "decl": [(r"^\s*function\s+([\w.!]+)", "fn"), (r"^\s*(?:mutable\s+)?struct\s+(\w+)", "struct"),
                       (r"^\s*module\s+(\w+)", "module")]},
    "Groovy": {"ext": [".groovy", ".gradle"], "block": "brace", "imp": _JAVA_IMP,
               "decl": _decls(_mods(_JAVA), "class", "interface", "enum", "trait")
               + [(r"^\s*" + _mods(_JAVA) + r"def\s+(\w+)\s*\(", "fn"), _JAVA_FN]},
}

EXT_MAP = {}
for _lang, _spec in LANGUAGES.items():
    _spec["rx"] = [(re.compile(p), k) for p, k in _spec["decl"]]
    _spec["imp_rx"] = [(re.compile(p, re.M), m) for p, m in _spec.get("imp", [])]
    for _ext in _spec["ext"]:
        EXT_MAP[_ext] = _lang


# ======================================================================
# Config, walking, small helpers
# ======================================================================
def load_config(argv):
    """Resolve the root folder (argument or script folder) and output path."""
    script = os.path.abspath(__file__)
    root = os.path.abspath(argv[1]) if len(argv) > 1 else os.path.dirname(script)
    if not os.path.isdir(root):
        sys.exit("Not a directory: " + root)
    return {"root": root, "script": script, "out": os.path.join(root, OUTPUT_NAME),
            "name": os.path.basename(root.rstrip(os.sep)) or root}


def is_binary(path):
    """True if the first 8 KB contain a null byte (or the file can't be read)."""
    try:
        with open(path, "rb") as fh:
            return b"\0" in fh.read(8192)
    except OSError:
        return True


def detect_language(rel):
    return EXT_MAP.get(posixpath.splitext(rel)[1].lower())


def walk_project(cfg):
    """Return (text_files, image_assets), each sorted by (folder, name)."""
    root, files, assets = cfg["root"], [], []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORE_DIRS)
        rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
        rel_dir = "" if rel_dir == "." else rel_dir
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            if os.path.abspath(path) == cfg["script"] or name == OUTPUT_NAME:
                continue
            rel = rel_dir + "/" + name if rel_dir else name
            ext = posixpath.splitext(name)[1].lower()
            if ext in IMAGE_EXTS:
                assets.append({"rel": rel, "abs": path, "name": name, "ext": ext})
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            if ext in BINARY_EXTS or size > MAX_BYTES or is_binary(path):
                continue
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            lines = text.splitlines()
            files.append({"rel": rel, "abs": path, "text": text, "lines": lines,
                          "n": len(lines), "lang": detect_language(rel)})
    order = lambda x: (posixpath.dirname(x["rel"]), posixpath.basename(x["rel"]))
    files.sort(key=order)
    assets.sort(key=order)
    return files, assets


def detect_languages(files):
    """[(language, percent of recognised-source lines)] sorted by share."""
    totals = defaultdict(int)
    for f in files:
        if f["lang"]:
            totals[f["lang"]] += max(f["n"], 1)
    whole = sum(totals.values()) or 1
    return sorted(((lang, 100.0 * n / whole) for lang, n in totals.items()),
                  key=lambda t: (-t[1], t[0]))


def get_git_hash(root):
    """Short commit hash, or '' if not a git repo / git missing (fails silently)."""
    try:
        res = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, timeout=5,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
        return res.stdout.strip() if res.returncode == 0 else ""
    except Exception:
        return ""


def _indent(s):
    t = s.expandtabs(4)
    return len(t) - len(t.lstrip())


def _make_symbol(f, name, kind, sig, start, end, fuzzy, entry):
    sig = re.sub(r"\s+", " ", sig).replace("`", "'").strip()
    return {"f": f, "fid": f["id"], "name": name, "kind": kind, "sig": sig[:120],
            "start": start, "end": max(start, end), "fuzzy": fuzzy, "entry": entry,
            "calls": {}, "called_by": {}, "dup": False}


# ======================================================================
# Symbol extraction: Python (exact, via ast)
# ======================================================================
def _unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return "..."


def _py_sig(n):
    a = n.args

    def fmt(arg):
        return arg.arg + (": " + _unparse(arg.annotation) if arg.annotation else "")

    parts = [fmt(x) for x in a.posonlyargs]
    if a.posonlyargs:
        parts.append("/")
    parts += [fmt(x) for x in a.args]
    if a.vararg:
        parts.append("*" + fmt(a.vararg))
    elif a.kwonlyargs:
        parts.append("*")
    parts += [fmt(x) for x in a.kwonlyargs]
    if a.kwarg:
        parts.append("**" + fmt(a.kwarg))
    ret = " -> " + _unparse(n.returns) if n.returns else ""
    prefix = "async def " if isinstance(n, ast.AsyncFunctionDef) else "def "
    return "%s%s(%s)%s" % (prefix, n.name, ", ".join(parts), ret)


def _is_main_guard(n):
    t = n.test
    if not isinstance(t, ast.Compare):
        return False
    nodes = [t.left] + list(t.comparators)
    return (any(isinstance(x, ast.Name) and x.id == "__name__" for x in nodes)
            and any(isinstance(x, ast.Constant) and x.value == "__main__" for x in nodes))


def _parse_python(text):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(text)


def extract_python_symbols(f):
    """Exact symbols for a Python file, or None if it does not parse."""
    try:
        tree = _parse_python(f["text"])
    except Exception:
        return None
    out = []

    def add(n, name, kind, sig, entry=False):
        end = getattr(n, "end_lineno", None) or n.lineno
        out.append(_make_symbol(f, name, kind, sig, n.lineno, end, False, entry))

    def walk(body, owner):
        for n in body:
            if isinstance(n, ast.ClassDef):
                bases = ", ".join(_unparse(b) for b in n.bases)
                add(n, n.name, "class", "class %s%s" % (n.name, "(%s)" % bases if bases else ""))
                walk(n.body, n.name)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(n, n.name, "method" if owner else "fn", _py_sig(n), entry=(not owner and n.name == "main"))
            elif isinstance(n, ast.If) and _is_main_guard(n):
                add(n, "__main__", "block", 'if __name__ == "__main__"', entry=True)
            else:  # descend into if/try/with/for/while bodies
                walk([c for c in ast.iter_child_nodes(n) if isinstance(c, (ast.stmt, ast.excepthandler))], owner)

    walk(tree.body, None)
    return out


# ======================================================================
# Symbol extraction: table driven
# ======================================================================
def _skip_string(s, i):
    """Index just after the string starting at s[i], or -1 if it doesn't close on this line."""
    q, j = s[i], i + 1
    while j < len(s):
        if s[j] == "\\":
            j += 2
            continue
        if s[j] == q:
            return j + 1
        j += 1
    return -1


def _scan_braces(lines, start, lc, block_comments):
    """Line index where the braces opened at `start` balance, or None if unclear."""
    depth = paren = 0
    opened = in_comment = False
    for ln in range(start, min(len(lines), start + MAX_SCAN_LINES)):
        if not opened and ln - start >= MAX_HEADER_LINES:
            return None
        s, i = lines[ln], 0
        while i < len(s):
            c = s[i]
            if in_comment:
                j = s.find("*/", i)
                if j < 0:
                    break
                in_comment, i = False, j + 2
                continue
            if lc and s.startswith(lc, i) and (lc != "#" or i == 0 or s[i - 1].isspace()):
                break
            if block_comments and s.startswith("/*", i):
                in_comment, i = True, i + 2
                continue
            if c in "\"'`":
                j = _skip_string(s, i)
                if j > 0:
                    i = j
                    continue
                if c == "`":
                    break
            elif c == "(":
                paren += 1
            elif c == ")":
                paren = max(0, paren - 1)
            elif paren == 0 and c == "{":
                depth, opened = depth + 1, True
            elif paren == 0 and c == "}" and opened:
                depth -= 1
                if depth <= 0:
                    return ln
            elif paren == 0 and c == ";" and not opened:
                return ln  # declaration only (prototype, forward decl, expression body)
            i += 1
    return None


_ONELINER = re.compile(r"(?:;\s*end|,\s*do:.*|\bend)\s*$")


def _scan_keyword(lines, start):
    """Line of the `end` at the declaration's indentation, or None."""
    if _ONELINER.search(lines[start]):
        return start
    ind = _indent(lines[start])
    for ln in range(start + 1, min(len(lines), start + MAX_SCAN_LINES)):
        s = lines[ln]
        if not s.strip():
            continue
        if _indent(s) < ind:
            return None
        if _indent(s) == ind and re.match(r"\s*end\b", s):
            return ln
    return None


def _scan_indent(lines, start):
    ind, end = _indent(lines[start]), start
    for ln in range(start + 1, len(lines)):
        if not lines[ln].strip():
            continue
        if _indent(lines[ln]) > ind:
            end = ln
        else:
            break
    return end


def find_block_end(spec, lines, start, next_start):
    """Return (end_index, certain). Falls back to 'next declaration - 1' (uncertain)."""
    kind = spec["block"]
    if kind == "indent":
        end = _scan_indent(lines, start)
    elif kind == "keyword":
        end = _scan_keyword(lines, start)
    else:
        lc = spec.get("lc", "//")
        end = _scan_braces(lines, start, lc, lc == "//")
    if end is not None:
        return end, True
    fallback = next_start - 1 if next_start is not None else len(lines) - 1
    while fallback > start and not lines[fallback].strip():
        fallback -= 1
    return max(start, fallback), False


def extract_symbols_with_table(f):
    """Symbols for any language in LANGUAGES using its regex table."""
    spec, lines = LANGUAGES[f["lang"]], f["lines"]
    if lines and max(map(len, lines)) > 2000:   # minified / generated: not worth parsing
        return []
    lc = spec.get("lc", "//")
    found = []
    for i, line in enumerate(lines):
        st = line.lstrip()
        if len(line) > 400 or not st or st.startswith(lc):
            continue
        if lc == "//" and (st.startswith("/*") or st[0] == "*"):
            continue
        for rx, kind in spec["rx"]:
            m = rx.match(line)
            if not m:
                continue
            parts = [p for p in re.split(r"[.:\\]+", m.group(1)) if p]
            if parts and parts[-1] not in NOT_NAMES:
                found.append((i, parts[-1], kind, line))
            break
    syms = []
    for k, (i, name, kind, line) in enumerate(found):
        nxt = found[k + 1][0] if k + 1 < len(found) else None
        end, certain = find_block_end(spec, lines, i, nxt)
        sig = re.sub(r"\s+", " ", line.strip()).rstrip("{ ")
        syms.append(_make_symbol(f, name, kind, sig, i + 1, end + 1, not certain,
                                 name == "main" and kind in FUNC_KINDS))
    return syms


# ======================================================================
# Calls
# ======================================================================
def _call_context(body, m):
    """None if this is a declaration, else True (certain call) / False (receiver unknown)."""
    pre = body[max(0, m.start() - 12):m.start()]
    w = re.search(r"(\w+)\s+$", pre)
    if w and w.group(1) in DECL_WORDS:
        return None
    a = re.search(r"(\w*)\s*(?:\.|->|::)\s*$", pre)
    if a:
        return a.group(1) in ("self", "this", "cls", "super")
    return True


def find_calls(symbols):
    """Fill s['calls'] / s['called_by'] by matching `name(` against project symbol names."""
    by_name = defaultdict(list)
    for s in symbols:
        by_name[s["name"]].append(s)
    for group in by_name.values():
        for s in group:
            s["dup"] = len(group) > 1
    targets = {n: g for n, g in by_name.items()
               if len(n) >= 4 and len({s["fid"] for s in g}) == 1}
    for s in symbols:
        if s["kind"] in CONTAINERS:
            continue   # containers would just echo every call made by their members
        lines = s["f"]["lines"][s["start"] - 1:s["end"]]
        if not lines:
            continue
        first = re.sub(r"\b" + re.escape(s["name"]) + r"\b", "", lines[0], count=1)
        body = "\n".join([first] + lines[1:])
        seen = {}
        for m in CALL_RX.finditer(body):
            if m.group(1) not in targets:
                continue
            ctx = _call_context(body, m)
            if ctx is not None:
                seen[m.group(1)] = seen.get(m.group(1), False) or ctx
        for name, certain in seen.items():
            group = targets[name]
            for t in group:
                if t is s:
                    continue
                unsure = (not certain) or len(group) > 1
                for src, dst, key in ((s, t, t["id"]), (t, s, s["id"])):
                    d = src["calls"] if src is s else src["called_by"]
                    d[key] = unsure if key not in d else (d[key] and unsure)


# ======================================================================
# Imports
# ======================================================================
def build_imports(files):
    """{rel: {'internal': [rel...], 'external': [name...]}} for every source file."""
    byrel = {f["rel"]: f for f in files}
    byname, idx, godirs = defaultdict(list), defaultdict(list), defaultdict(list)
    for f in files:
        byname[posixpath.basename(f["rel"])].append(f)
        stem = posixpath.splitext(f["rel"])[0]
        base = posixpath.basename(stem)
        idx[base].append((stem, f))
        if base in ("__init__", "mod", "index"):   # package dir counts as the module
            idx[posixpath.basename(posixpath.dirname(stem))].append((posixpath.dirname(stem), f))
        if f["lang"] == "Go":
            godirs[posixpath.dirname(f["rel"])].append(f)

    def by_dot(name, lang):
        p = re.sub(r"::|\\|\.", "/", name).strip("/")
        if not p or lang not in LANGUAGES:
            return []
        ex = LANGUAGES[lang]["ext"]
        return [f for stem, f in idx.get(p.split("/")[-1], [])
                if (stem == p or stem.endswith("/" + p)) and posixpath.splitext(f["rel"])[1].lower() in ex]

    def by_path(spec, importer, lang):
        spec = spec.split("?")[0].split("#")[0]
        ex = [""] + LANGUAGES[lang]["ext"]
        norm = posixpath.normpath(spec)
        here = posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
        for base in (here, norm):
            for c in [base + e for e in ex] + [base + "/index" + e for e in ex[1:]]:
                if c in byrel:
                    return [byrel[c]]
        if not spec.startswith("."):
            for e in ex:
                for f in byname.get(posixpath.basename(norm) + e, []):
                    if f["rel"] == norm + e or f["rel"].endswith("/" + norm + e):
                        return [f]
        return []

    def resolve(f, spec, mode):
        if mode == "ext" or (mode == "spec" and not spec.startswith(".")):
            return []
        if mode == "dot":
            return by_dot(spec, f["lang"])
        if mode == "godir":
            parts = spec.split("/")
            for k in range(len(parts) - 1):          # needs >= 2 path segments to count
                suf = "/".join(parts[k:])
                for d, fl in godirs.items():
                    if d == suf or d.endswith("/" + suf):
                        return fl
            return []
        if re.match(r"^[a-z]+:", spec):               # package:foo, dart:io ...
            return []
        return by_path(spec, f["rel"], f["lang"])

    def external_name(spec, mode):
        if mode == "spec":
            parts = spec.split("/")
            return "/".join(parts[:2]) if spec.startswith("@") else parts[0]
        return spec[:50]

    def python_imports(f):
        internal, external = set(), set()
        try:
            tree = _parse_python(f["text"])
        except Exception:
            return internal, external
        here = posixpath.dirname(f["rel"])
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    hits = by_dot(a.name, "Python")
                    internal.update(h["rel"] for h in hits) if hits else external.add(a.name.split(".")[0])
            elif isinstance(n, ast.ImportFrom):
                mod, names = n.module or "", [a.name for a in n.names]
                if n.level:
                    base = here
                    for _ in range(n.level - 1):
                        base = posixpath.dirname(base)
                    p = posixpath.join(base, mod.replace(".", "/")) if mod else base
                    cands = [p + ".py", p + "/__init__.py"] + ["%s/%s.py" % (p, x) for x in names]
                    internal.update(c for c in cands if c in byrel)
                else:
                    hits = by_dot(mod, "Python")
                    for x in names:
                        hits += by_dot(mod + "." + x, "Python")
                    internal.update(h["rel"] for h in hits) if hits else external.add(mod.split(".")[0])
        return internal, external

    result = {}
    for f in files:
        spec = LANGUAGES.get(f["lang"])
        if not spec:
            continue
        internal, external = set(), set()
        if f["lang"] == "Python":
            internal, external = python_imports(f)
        else:
            found = []
            if f["lang"] == "Go":
                for m in re.finditer(r'(?m)^\s*import\s*(?:\(([^)]*)\)|(?:[\w.]+\s+)?"([^"]+)")', f["text"]):
                    specs = re.findall(r'"([^"]+)"', m.group(1)) if m.group(1) is not None else [m.group(2)]
                    found += [(s, "godir") for s in specs]
            for rx, mode in spec["imp_rx"]:
                found += [(m.group(1).strip(), mode) for m in rx.finditer(f["text"])]
            for target, mode in found:
                hits = resolve(f, target, mode)
                if hits:
                    internal.update(h["rel"] for h in hits)
                else:
                    external.add(external_name(target, mode))
        internal.discard(f["rel"])
        if internal or external:
            result[f["rel"]] = {"internal": sorted(internal), "external": sorted(external)}
    return result


# ======================================================================
# Manifests and assets
# ======================================================================
def _parse_req(s):
    s = s.split(" #")[0].strip()
    if not s or s.startswith(("#", "-")):
        return None
    if "://" in s:
        return s, ""
    m = re.match(r"([A-Za-z0-9_.\-]+(?:\[[^\]]*\])?)\s*(.*)$", s)
    return (m.group(1), m.group(2).strip()) if m else (s, "")


def read_manifests(files):
    """[{fid, name, constraint, scope}] from requirements.txt, pyproject.toml, package.json, Cargo.toml."""
    out = []
    for f in files:
        base, deps = posixpath.basename(f["rel"]), []
        if base == "requirements.txt":
            deps = [_parse_req(line) + ("",) for line in f["lines"] if _parse_req(line)]
        elif base == "pyproject.toml":
            for m in re.finditer(r"(?ms)^\s*dependencies\s*=\s*\[(.*?)\]\s*$", f["text"]):
                for q in re.findall(r"[\"']([^\"']+)[\"']", m.group(1)):
                    if _parse_req(q):
                        deps.append(_parse_req(q) + ("",))
        elif base == "package.json":
            try:
                data = json.loads(f["text"])
            except ValueError:
                data = {}
            if isinstance(data, dict):
                for key, scope in (("dependencies", ""), ("devDependencies", "dev")):
                    if isinstance(data.get(key), dict):
                        deps += [(k, str(v), scope) for k, v in data[key].items()]
        elif base == "Cargo.toml":
            section = None
            for line in f["lines"]:
                s = line.strip()
                m = re.match(r"\[([^\]]+)\]\s*$", s)
                if m:
                    section = m.group(1).strip()
                elif section in ("dependencies", "dev-dependencies") and "=" in s and not s.startswith("#"):
                    k, v = s.split("=", 1)
                    deps.append((k.strip(), v.strip().strip('"'), "dev" if section.startswith("dev") else ""))
        out += [{"fid": f["id"], "name": n, "constraint": c, "scope": sc} for n, c, sc in deps]
    return out


def read_asset_dimensions(path):
    """'WxH' for PNG / GIF / JPEG, '' otherwise."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
            if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 24:
                w, h = struct.unpack(">II", head[16:24])
                return "%dx%d" % (w, h)
            if head[:6] in (b"GIF87a", b"GIF89a"):
                w, h = struct.unpack("<HH", head[6:10])
                return "%dx%d" % (w, h)
            if head[:2] == b"\xff\xd8":
                fh.seek(2)
                while True:
                    b = fh.read(1)
                    if not b:
                        return ""
                    if b != b"\xff":
                        continue
                    m = fh.read(1)
                    while m == b"\xff":
                        m = fh.read(1)
                    if not m:
                        return ""
                    mk = m[0]
                    if mk in (0x01, 0xd8) or 0xd0 <= mk <= 0xd7:
                        continue
                    if mk == 0xd9:
                        return ""
                    ln = fh.read(2)
                    if len(ln) < 2:
                        return ""
                    if mk in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf):
                        d = fh.read(5)
                        if len(d) < 5:
                            return ""
                        h, w = struct.unpack(">HH", d[1:5])
                        return "%dx%d" % (w, h)
                    fh.seek(struct.unpack(">H", ln)[0] - 2, 1)
    except (OSError, struct.error):
        pass
    return ""


def find_asset_users(files, assets):
    """{asset_id: [file_ids whose text contains the asset's filename]}."""
    users = {a["id"]: [] for a in assets}
    for f in files:
        for a in assets:
            if a["name"] in f["text"]:
                users[a["id"]].append(f["id"])
    return users


# ======================================================================
# Relevance
# ======================================================================
def _is_test(rel):
    return bool(re.search(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$", rel))


def compute_relevance(files, assets, symbols, imports, asset_users):
    """Return ({fid: (label, imports, imported_by, calls_files)}, {aid: label})."""
    imported_by, calls_files = defaultdict(set), defaultdict(set)
    for rel, d in imports.items():
        for t in d["internal"]:
            imported_by[t].add(rel)
    for s in symbols:
        for tid in s["calls"]:
            if symbols[tid - 1]["fid"] != s["fid"]:
                calls_files[s["fid"]].add(symbols[tid - 1]["fid"])
    frel = {}
    for f in files:
        if f["lang"] not in LANGUAGES:
            continue
        ib = len(imported_by[f["rel"]])
        d = imports.get(f["rel"], {"internal": [], "external": []})
        if any(s["entry"] for s in f["symbols"]):
            label = "entry"
        elif ib >= 2:
            label = "core"
        elif _is_test(f["rel"]):
            label = "test"
        else:
            label = "support"
        frel[f["id"]] = (label, len(d["internal"]) + len(d["external"]), ib, len(calls_files[f["id"]]))
    arel = {a["id"]: "referenced" if asset_users[a["id"]] else "unreferenced" for a in assets}
    return frel, arel


# ======================================================================
# Output
# ======================================================================
def _ranges(prefix, ids):
    ids, out, i = sorted(ids), [], 0
    while i < len(ids):
        j = i
        while j + 1 < len(ids) and ids[j + 1] == ids[j] + 1:
            j += 1
        out.append("%s%d" % (prefix, ids[i]) if i == j else "%s%d-%s%d" % (prefix, ids[i], prefix, ids[j]))
        i = j + 1
    return ",".join(out)


def _links(d):
    return ",".join("S%d%s" % (i, "?" if u else "") for i, u in sorted(d.items()))


def write_map(cfg, files, assets, symbols, imports, manifests, frel, arel, asset_users):
    byrel = {f["rel"]: f for f in files}
    langs = detect_languages(files)
    git = get_git_hash(cfg["root"])
    entries = ["S%d %s (F%d)" % (s["id"], s["name"], s["fid"]) for s in symbols if s["entry"]]
    folders = defaultdict(lambda: {"F": [], "A": []})
    for f in files:
        folders[posixpath.dirname(f["rel"])]["F"].append(f["id"])
    for a in assets:
        folders[posixpath.dirname(a["rel"])]["A"].append(a["id"])

    out = ["# PROJECT_MAP: " + cfg["name"], "",
           "- generated: " + datetime.datetime.now().isoformat(timespec="seconds")]
    if git:
        out.append("- git commit: " + git)
    out += ["- languages: " + (", ".join("%s %s" % (l, "%.0f%%" % p if p >= 1 else "<1%") for l, p in langs) or "none"),
            "- entry points: " + ((", ".join(entries[:10]) + (" +%d more" % (len(entries) - 10) if len(entries) > 10 else ""))
                                  or "none detected"),
            "- counts: %d folders, %d files, %d assets, %d symbols" % (len(folders), len(files), len(assets), len(symbols)),
            "- legend: D folder, F file, A asset, S symbol, M manifest dependency, I import, R relevance; "
            "? = uncertain (verify in source)", ""]

    def section(title, rows):
        out.extend(["## " + title, "```"] + (rows or ["(none)"]) + ["```", ""])

    section("Folders", ["D%d %s %s" % (n, (d + "/") if d else "./",
                                       ",".join(p for p in (_ranges("F", folders[d]["F"]), _ranges("A", folders[d]["A"])) if p))
                        for n, d in enumerate(sorted(folders), 1)])
    section("Files", ["F%d %s lines=%d%s" % (f["id"], f["rel"], f["n"], " lang=" + f["lang"] if f["lang"] else "")
                      for f in files])
    section("Assets", ["A%d %s%s used_by=%s" % (a["id"], a["rel"], " " + a["dims"] if a["dims"] else "",
                                               _ranges("F", asset_users[a["id"]]) or "none") for a in assets])
    section("Manifest dependencies", ["M F%d %s %s%s" % (m["fid"], m["name"], m["constraint"] or "*",
                                                        " " + m["scope"] if m["scope"] else "") for m in manifests])
    rows = []
    for s in symbols:
        parts = ["S%d" % s["id"], s["name"] + ("?" if s["dup"] else ""), s["kind"],
                 "F%d:%d-%d%s" % (s["fid"], s["start"], s["end"], "?" if s["fuzzy"] else ""), "`%s`" % s["sig"]]
        if s["entry"]:
            parts.append("entry")
        if s["calls"]:
            parts.append("calls=" + _links(s["calls"]))
        if s["called_by"]:
            parts.append("called_by=" + _links(s["called_by"]))
        rows.append(" ".join(parts))
    section("Symbols", rows)
    rows = []
    for rel, d in sorted(imports.items(), key=lambda kv: byrel[kv[0]]["id"]):
        parts = ["I F%d" % byrel[rel]["id"]]
        if d["internal"]:
            parts.append("internal=" + _ranges("F", [byrel[t]["id"] for t in d["internal"]]))
        if d["external"]:
            extra = len(d["external"]) - 20
            parts.append("external=" + ",".join(d["external"][:20]) + (" +%d more" % extra if extra > 0 else ""))
        rows.append(" ".join(parts))
    section("Imports", rows)
    rows = ["R F%d %s; imports %d; imported_by %d; calls %d files" % ((f["id"],) + frel[f["id"]])
            for f in files if f["id"] in frel]
    rows += ["R A%d %s; used_by %d" % (a["id"], arel[a["id"]], len(asset_users[a["id"]])) for a in assets]
    section("Relevance", rows)
    with open(cfg["out"], "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out))


# ======================================================================
# Main
# ======================================================================
def main(argv=None):
    cfg = load_config(sys.argv if argv is None else argv)
    files, assets = walk_project(cfg)
    for n, f in enumerate(files, 1):
        f["id"] = n
    for n, a in enumerate(assets, 1):
        a["id"] = n
        a["dims"] = read_asset_dimensions(a["abs"])
    symbols = []
    for f in files:
        syms = None
        try:
            if f["lang"] == "Python":
                syms = extract_python_symbols(f)
            if syms is None and f["lang"] in LANGUAGES:
                syms = extract_symbols_with_table(f)
        except Exception:
            syms = None
        f["symbols"] = syms or []
        symbols.extend(f["symbols"])
    for n, s in enumerate(symbols, 1):
        s["id"] = n
    find_calls(symbols)
    imports = build_imports(files)
    manifests = read_manifests(files)
    asset_users = find_asset_users(files, assets)
    frel, arel = compute_relevance(files, assets, symbols, imports, asset_users)
    write_map(cfg, files, assets, symbols, imports, manifests, frel, arel, asset_users)
    print("Wrote %s (%d files, %d assets, %d symbols)" % (cfg["out"], len(files), len(assets), len(symbols)))


if __name__ == "__main__":
    main()