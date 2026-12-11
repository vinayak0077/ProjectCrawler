
"""project_crawler.py - map a project folder into one AI-friendly PROJECT_MAP.md.

Run:
    python project_crawler.py          # maps the folder this script lives in
    python project_crawler.py PATH     # maps PATH instead

Output: PROJECT_MAP.md inside the mapped folder (overwritten on every run). It has a
header (name, languages, entry points, counts, git hash, timestamp), a legend, and
line-oriented sections, each inside a fenced block:
    D folders      F files          A image assets      M manifest dependencies
    S symbols (with calls= / called_by=)   I imports   R relevance labels
A "?" after a number means "uncertain, verify in the source"; "dup" marks a name defined more than once.
Python is parsed exactly with ast; other languages use the LANGUAGES table below.
Standard library only (Python 3.8+).
"""

import ast
import bisect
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
from urllib.parse import quote, quote_plus

# ======================================================================
# Constants
# ======================================================================
OUTPUT_NAME = "PROJECT_MAP.md"
IGNORE_DIRS = {".git", "node_modules", "__pycache__", ".venv",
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
MAX_AMBIGUOUS = 8             # an ambiguous name defined in more files than this is not linked
CALL_RX = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
CALL_RX_BY_LANG = {      # Ruby: valid?(x) / save!(x);  Go: Foo[int](x) and Foo[Bar[int], string](x)
    "Ruby": re.compile(r"\b([A-Za-z_]\w*[?!]?)\s*\("),
    "Go": re.compile(r"\b([A-Za-z_]\w*)\s*(?:\[(?:[^\[\]()\n]|\[[^\[\]()\n]*\])*\]\s*)?\("),
}
_HS_WORD = re.compile(r"(?<![\w'])([a-z_][\w']*)")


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


_GEN = r"<(?:[^<>]|<(?:[^<>]|<[^<>]*>)*>)*>"
_TYPE = r"[\w.]+(?:" + _GEN + r"(?:\.\w+(?:" + _GEN + r")?)*)?(?:\[\])*\??"      # also `Outer<String>.Inner`
_JSX = r"(?:export\s+)?(?:default\s+)?"
_ACCESS = ("public", "private", "protected", "internal")
_JAVA = ("public", "private", "protected", "static", "final", "abstract", "sealed",
         "strictfp", "synchronized", "native", "default")
_CS = _ACCESS + ("static", "virtual", "override", "abstract", "async", "sealed", "extern",
                 "unsafe", "partial", "new", "readonly")
_C_FN = (r"^[A-Za-z_][\w \t\*&:<>,~]*?[ \t\*&](\w+)\s*\([^;]*$", "fn")
_DEF_TAIL = r"(?=\s*(?:\{|:(?!:)|final\b|//|/\*|$))"     # a definition, not a field or a forward use
_C_MACRO_FN = (r"^[A-Z_][A-Z0-9_]*\([^()]*\)[ \t\*]*(\w+)\s*\([^;]*$", "fn")    # `API(char *) name(...)`
_C_AGG = [(p + _DEF_TAIL, k) for p, k in _decls(r"(?:typedef\s+)?", "struct", "enum", "union")]
_C_INC = [(r'^\s*#\s*(?:include|import)\s*"([^"]+)"', "path"),
          (r"^\s*#\s*(?:include|import)\s*<([^>]+)>", "ext")]
# a balanced `(...)`, so `call(a, () => {` and `const x = (async () => {...})()` are not declarations
_PARAMS = r"\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
_JS_DECL = [
    (r"^\s*" + _JSX + r"(?:async\s+)?function\b\s*\*?\s*([\w$]+)", "fn"),
    (r"^\s*" + _JSX + r"(?:abstract\s+)?class\s+([\w$]+)", "class"),
    (r"^\s*" + _JSX + r"(?:const|let|var)\s+([\w$]+)\s*(?::[^=]+)?=\s*(?:async\s*)?"
     r"(?:" + _GEN + r"\s*)?(?:" + _PARAMS + r"|[\w$]+)\s*(?::[^=]+)?=>", "fn"),
    (r"^\s*" + _JSX + r"(?:const|let|var)\s+([\w$]+)\s*=\s*(?:async\s+)?function\b", "fn"),
    (r"^\s+(?:(?:public|private|protected|static|async|override|readonly|get|set)\s+)*\*?\s*#?"
     r"([\w$]+)\s*(?:" + _GEN + r")?\s*" + _PARAMS + r"\s*(?::\s*[^{;=]+)?\{", "method"),
]
_JS_IMP = [      # the span before `from` may not contain another import/export: keeps the scan linear
    (r"""\bimport\s+(?:(?:(?!\bimport\b)[^'";])*?\sfrom\s+)?['"]([^'"]+)['"]""", "spec"),
    (r"""\bexport\s+(?:(?!\bexport\b)[^'";])*?\sfrom\s+['"]([^'"]+)['"]""", "spec"),
    (r"""\brequire\(\s*['"]([^'"]+)['"]\s*\)""", "spec"),
    (r"""\bimport\(\s*['"]([^'"]+)['"]\s*\)""", "spec"),
]
_ANNO = r"(?:@[\w.]+(?![\w.])(?:\((?:[^()]|\([^()]*\))*\))?\s*)*"          # `@Test(timeout = 5) ` before a declaration
_JAVA_FN = (r"^\s*" + _ANNO + _mods(_JAVA, True) + r"(?:" + _GEN + r"\s*)?" + _TYPE + r"\s+(\w+)\s*\(", "fn")
_JAVA_FN_BARE = (r"^\s*(?!(?:return|new|throw|else|case|yield|assert|await|import|package|do)\b)" + _ANNO + r"(?:" + _GEN
                 + r"\s*)?" + _TYPE + r"\s+(\w+)\s*\([^=]*$", "fn")      # `void run() {` / `String name();`
_JAVA_IMP = [(r"^\s*import\s+(?:static\s+)?([\w.]+?(?:\.\*)?)\s*;", "dot")]
_GROOVY_IMP = [(r"^\s*import\s+(?:static\s+)?([\w.]+?(?:\.\*)?)(?:[ \t]+as[ \t]+\w+)?[ \t]*;?[ \t]*(?://.*)?$", "dot")]
_RS_GEN = _GEN.replace("[^<>]", "->|[^<>-]|-(?!>)")       # `<F: FnMut(&T) -> bool>`
_RS_VIS = r"(?:pub(?:\([^)]*\))?\s+)?"

LANGUAGES = {
    # ---------------------------------------------------------------- Tier 1
    "Python": {"ext": [".py", ".pyw"], "block": "indent", "lc": "#",   # ast is used first;
              "decl": [(r"^\s*(?:async\s+)?def\s+(\w+)", "fn"),         # this is the fallback
                       (r"^\s*class\s+(\w+)", "class")]},
    "JavaScript": {"ext": [".js", ".jsx", ".mjs", ".cjs"], "block": "brace",
                   "decl": _JS_DECL, "imp": _JS_IMP},
    "TypeScript": {"ext": [".ts", ".tsx"], "block": "brace", "imp": _JS_IMP, "typed": True,
                   "decl": _JS_DECL + _decls(_JSX, "interface", "enum")
                   + [(r"^\s*" + _JSX + r"type\s+([\w$]+)\s*(?:" + _GEN + r")?\s*=", "type")]},
    "Java": {"ext": [".java"], "block": "brace", "imp": _JAVA_IMP,
             "decl": _decls(_ANNO + _mods(_JAVA), "class", "interface", "enum", "record")
             + [(r"^\s*" + _ANNO + _mods(_JAVA) + r"@interface\s+(\w+)", "interface"), _JAVA_FN, _JAVA_FN_BARE]},
    "C": {"ext": [".c"], "block": "brace", "imp": _C_INC, "decl": [_C_FN, _C_MACRO_FN] + _C_AGG, "split_type": True},
    "C++": {"ext": [".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx", ".h"], "block": "brace", "split_type": True,
            "imp": _C_INC,   # note: .h files are treated as C++ (superset of the C patterns)
            "decl": [(r"^[A-Za-z_][\w \t\*&:<>,~]*?(?:\w+::)+(~?\w+)\s*\([^;]*$", "method"),
                     _C_FN, _C_MACRO_FN,
                     (r"^\s+(?:(?:virtual|static|inline|explicit|constexpr)\s+)*(?:[\w:<>\*&~,]+\s+)*?"
                      r"([~\w]+)\s*\([^;]*\)\s*(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?"
                      r"(?:final\s*)?\{\s*(?:\}\s*)?$", "method")]
            + [(p + _DEF_TAIL, k) for p, k in _decls(r"(?:template\s*<[^>]*>\s*|typedef\s+)?", "class", "struct")
               + [(r"^\s*(?:typedef\s+)?enum\s+(?:(?:class|struct)\s+)?(?!(?:class|struct)\b)(\w+)" + _DEF_TAIL, "enum")]   # `enum class X : int {`
               + [(p + _DEF_TAIL, k) for p, k in _decls(r"(?:typedef\s+)?", "union")]]
            + _decls("", "namespace")},
    "C#": {"ext": [".cs"], "block": "brace",
           "imp": [(r"^\s*using\s+(?:static\s+)?([\w.]+)\s*;", "dot")],
           "decl": _decls(_mods(_CS), "class", "struct", "interface", "enum", "record")
           + [(r"^\s*" + _mods(_CS, True) + _TYPE + r"\s+(\w+)\s*(?:<[^>]*>)?\s*\(", "fn")]},
    "Go": {"ext": [".go"], "block": "brace",   # imports handled specially in build_imports
           "decl": [(r"^func\s+\([^)]*\)\s*(\w+)", "method"), (r"^func\s+(\w+)", "fn"),
                    (r"^type\s+(\w+)\s+struct\b", "struct"),
                    (r"^type\s+(\w+)\s+interface\b", "interface")]},
    "Rust": {"ext": [".rs"], "block": "brace", "names": ("new",),
             "imp": [(r"^\s*" + _RS_VIS + r"mod\s+(\w+)\s*;", "dot"),
                     (r"^\s*" + _RS_VIS + r"use\s+(?:crate|self|super)::((?:\w+::)*\w+)", "rust"),
                     (r"^\s*" + _RS_VIS + r"use\s+(?!crate\b|self\b|super\b)(\w+)", "ext")],
             "decl": [(r'^\s*' + _RS_VIS + r'(?:(?:async|unsafe|const|extern(?:\s+"[^"]*")?)\s+)*fn\s+(\w+)', "fn"),
                      (r"^\s*" + _RS_VIS + r"struct\s+(\w+)", "struct"),
                      (r"^\s*" + _RS_VIS + r"enum\s+(\w+)", "enum"),
                      (r"^\s*" + _RS_VIS + r"(?:unsafe\s+)?trait\s+(\w+)", "trait"),
                      (r"^\s*(?:unsafe\s+)?impl(?:\s*" + _RS_GEN + r")?\s+(?:[\w:<>,\s&'\[\]()]+?\s+for\s+)?"
                       r"(?:&\s*(?:'\w+\s+)?(?:mut\s+)?)?(?:dyn\s+)?(?:\w+::)*(\w+)", "impl"),
                      (r"^\s*" + _RS_VIS + r"mod\s+(\w+)", "module")]},
    "PHP": {"ext": [".php"], "block": "brace",
            "imp": [(r"^\s*use\s+(?:function\s+|const\s+)?([\w\\]+)", "dot"),
                    (r"""\b(?:require|include)(?:_once)?\s*\(?\s*(?:__DIR__\s*\.\s*)?['"]([^'"]+)['"]""", "path")],
            "decl": [(r"^\s*(?:(?:public|private|protected|static|final|abstract)\s+)*function\s+&?(\w+)", "fn")]
            + _decls(r"(?:(?:abstract|final|readonly)\s+)*", "class")
            + _decls("", "interface", "trait", "enum")},
    # ---------------------------------------------------------------- Tier 2
    "Ruby": {"ext": [".rb", ".rake"], "block": "keyword", "lc": "#", "names": NOT_NAMES,
             "imp": [(r"""^\s*require_relative\s+['"]([^'"]+)['"]""", "path"),
                     (r"""^\s*require\s+['"]([^'"]+)['"]""", "path")],
             "decl": [(r"^\s*def\s+(?:[@$]*\w+\.)?(\w+[?!=]?|\[\][=?]?|<=>|===?|=~|<<|>>|[<>]=?|\*\*|[+\-!~]@?|[*/%^&|])", "fn"),
                      (r"^\s*class\s+(?:\w*::)*(\w+)", "class"), (r"^\s*module\s+(?:\w*::)*(\w+)", "module")]},
    "Swift": {"ext": [".swift"], "block": "brace", "expr": True,
              "imp": [(r"^\s*(?:@\w+\s+)?import\s+(\w+)", "ext")],
              "decl": [(r"^\s*" + _mods(_ACCESS + ("fileprivate", "open", "static", "class", "final",
                                                  "override", "mutating", r"@\w+")) + r"func\s+(\w+)", "fn")]
              + _decls(_mods(_ACCESS + ("fileprivate", "open", "final", r"@\w+")),
                       "class", "struct", "enum", "protocol", "extension", "actor")},
    "Kotlin": {"ext": [".kt", ".kts"], "block": "brace", "expr": True,
               "imp": [(r"^\s*import\s+([\w.]+\*?)", "dot")],
               "decl": [(r"^\s*" + _mods(_ACCESS + ("override", "suspend", "inline", "open", "abstract"))
                         + r"fun\s+(?:" + _GEN + r"\s*)?(?:[\w.]+(?:" + _GEN + r")?\??\.)?(\w+)\s*\(", "fn")]
               + _decls(_mods(_ACCESS + ("enum", "data", "sealed", "abstract", "open", "inner",
                                         "annotation", "value")), "class", "interface", "object")},
    "Scala": {"ext": [".scala", ".sc"], "block": "brace", "expr": True,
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
    "Shell": {"ext": [".sh", ".bash", ".zsh"], "block": "brace", "lc": "#", "esc": True,
              "names": ("try", "new", "match"),
              "imp": [(r"^\s*(?:source|\.)[ \t]+([^;&|#\n]+)", "shell")],
              "decl": [(r"^\s*function\s+([\w-]+)", "fn"),
                       (r"^\s*([\w-]+)\s*\(\)\s*(?:\{.*)?$", "fn")]},
    "Perl": {"ext": [".pl", ".pm"], "block": "brace", "lc": "#", "esc": True,
             "imp": [(r"^\s*(?:use|require)\s+([A-Z][\w:]*)", "dot")],
             "decl": [(r"^\s*sub\s+(\w+)", "fn"), (r"^\s*package\s+([\w:]+)", "module")]},
    "Elixir": {"ext": [".ex", ".exs"], "block": "keyword", "lc": "#",
               "imp": [(r"^\s*(?:alias|import|require|use)\s+([A-Z][\w.]*)", "dot")],
               "decl": [(r"^\s*defmodule\s+([\w.]+)", "module"), (r"^\s*defp?\s+(\w+[?!]?)", "fn"),
                        (r"^\s*defmacrop?\s+(\w+)", "fn")]},
    "Haskell": {"ext": [".hs"], "block": "indent", "lc": "--",   
                "imp": [(r"^import\s+(?:qualified\s+)?([\w.]+)", "dot")],
                "decl": [(r"^([a-z_][\w']*)\s*::", "fn"), (r"^(?:data|newtype|type)\s+([A-Z]\w*)", "type"),
                         (r"^class\s+(?:\([^)]*\)\s*=>\s*)?([A-Z]\w*)", "class")]},
    # ---------------------------------------------------------------- Tier 3
    "R": {"ext": [".r"], "block": "brace", "lc": "#",
          "imp": [(r"""\bsource\(\s*['"]([^'"]+)['"]""", "path"),
                  (r"""\b(?:library|require)\(\s*['"]?(\w[\w.]*)""", "ext")],
          "decl": [(r"^\s*([\w.]+)\s*(?:<-|=)\s*function\s*\(", "fn")]},
    "Objective-C": {"ext": [".m", ".mm"], "block": "brace", "imp": _C_INC, "split_type": True,
                    "decl": [(r"^[-+]\s*\([^)]*\)\s*(\w+)", "method"), _C_FN]},
    "Julia": {"ext": [".jl"], "block": "keyword", "lc": "#", "depth": True,
              "imp": [(r'\binclude\(\s*"([^"]+)"', "path"),
                      (r"^\s*(?:using|import)\s+([\w.]+)", "ext")],
              "decl": [(r"^\s*function\s+([\w.!]+)", "fn"), (r"^\s*(?:mutable\s+)?struct\s+(\w+)", "struct"),
                       (r"^\s*module\s+(\w+)", "module")]},
    "Groovy": {"ext": [".groovy", ".gradle"], "block": "brace", "imp": _GROOVY_IMP,
               "decl": _decls(_mods(_JAVA), "class", "interface", "enum", "trait")
               + [(r"^\s*" + _mods(_JAVA) + r"def\s+(\w+)\s*\(", "fn"), _JAVA_FN]},
}

EXT_MAP = {}
for _lang, _spec in LANGUAGES.items():
    _spec["rx"] = [(re.compile(p), k) for p, k in _spec["decl"]]
    # with re.M a leading `^\s*` runs across blank lines and rescans them from every line (quadratic)
    _spec["imp_rx"] = [(re.compile(p.replace(r"^\s*", r"^[^\S\n]*"), re.M), m) for p, m in _spec.get("imp", [])]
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


def detect_language(rel, text=""):
    ext = posixpath.splitext(rel)[1].lower()
    if not ext and re.match(r"#![^\n]*[/ \t](?:ba|z|da|k)?sh(?![\w.-])", text):
        return "Shell"                                   # an extensionless script
    return EXT_MAP.get(ext)


def _q(path):
    """Quote paths containing spaces so a program can split rows safely."""
    return json.dumps(path, ensure_ascii=False) if " " in path else path


def walk_project(cfg):
    """Return (text_files, image_assets), each sorted by (folder, name)."""
    root, files, assets = cfg["root"], [], []
    cfg["skipped"], cfg["skipped_files"] = [], []
    for dirpath, dirnames, filenames in os.walk(root):
        keep = []
        for d in sorted(dirnames):
            if d in IGNORE_DIRS or os.path.isfile(os.path.join(dirpath, d, "pyvenv.cfg")):
                cfg["skipped"].append(os.path.relpath(os.path.join(dirpath, d), root).replace(os.sep, "/") + "/")
            else:
                keep.append(d)
        dirnames[:] = keep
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
            if ext in BINARY_EXTS:
                continue
            try:
                with open(path, "rb") as fh:
                    enc = "utf-16" if fh.read(2) in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
            except OSError:
                enc = None
            reason = ("over 1 MB" if size > MAX_BYTES else "unreadable" if enc is None
                      else "binary" if enc != "utf-16" and is_binary(path) else "")
            if reason:
                cfg["skipped_files"].append("%s (%s)" % (_q(rel), reason))
                continue
            try:
                with open(path, "r", encoding=enc, errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            lines = text.splitlines()
            files.append({"rel": rel, "abs": path, "text": text, "lines": lines,
                          "n": len(lines), "lang": detect_language(rel, text)})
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
def _unparse38(node):
    """Minimal ast.unparse stand-in for Python 3.8 (names, dotted names, constants, subscripts, calls)."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _unparse38(node.value) + "." + node.attr
    if isinstance(node, ast.Constant):
        return "..." if node.value is Ellipsis else repr(node.value)
    if isinstance(node, ast.Subscript):
        sl = node.slice
        if type(sl).__name__ == "Index":          # 3.8 wraps subscripts in ast.Index
            sl = sl.value
        inner = _unparse38(sl)
        if isinstance(sl, ast.Tuple):
            inner = inner[1:-1].rstrip(",") if len(sl.elts) != 1 else inner[1:-1]
        return _unparse38(node.value) + "[" + inner + "]"
    if isinstance(node, (ast.Tuple, ast.List)):
        inner = ", ".join(_unparse38(e) for e in node.elts)
        if isinstance(node, ast.List):
            return "[" + inner + "]"
        return "(" + inner + ("," if len(node.elts) == 1 else "") + ")"
    if isinstance(node, ast.Call):
        args = [_unparse38(a) for a in node.args] + [(k.arg + "=" if k.arg else "**") + _unparse38(k.value)
                                                     for k in node.keywords]
        return _unparse38(node.func) + "(" + ", ".join(args) + ")"
    raise ValueError(type(node).__name__)


def _unparse(node):
    try:
        return ast.unparse(node) if hasattr(ast, "unparse") else _unparse38(node)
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


# Kotlin / Scala / Swift ("expr") need no `;`: a line at the declaration's indentation continues it only if it
# starts like the rest of an expression or header, or the line above stops mid-way.
_CONT_START = re.compile(r"\s*(?:\?[.:]|&&|\|\||[.+\-*/%|&^<>=:{)\]]|(?:else|catch|finally|where|extends|with|"
                         r"derives|and|or|xor|to|in|is|as|match|then|yield|throws|rethrows|async)\b)")
_CONT_END = re.compile(r"(?:[=+\-*/%&|.,:]|\?:|=>|->)\s*$")


def _scan_braces(lines, start, lc, block_comments, next_start=None, esc=False, expr=False, typed=False,
                 closers=None):
    """Line index where the braces opened at `start` balance, or None if unclear."""
    depth = paren = angle = square = type_depth = 0
    opened = in_comment = has_eq = False
    for ln in range(start, min(len(lines), start + MAX_SCAN_LINES)):
        if expr and ln > start and not depth and not paren and not in_comment and lines[ln].strip() \
                and _indent(lines[ln]) <= _indent(lines[start]) and not _CONT_START.match(lines[ln]) \
                and not _CONT_END.search(lines[_last_code(lines, start, ln)]):
            return _last_code(lines, start, ln)     # `fun f() = expr` ended on an earlier line
        if not opened and not has_eq and ln - start >= MAX_HEADER_LINES:
            return None
        if not opened and not has_eq and ln == next_start and ln > start and paren == 0:
            end = ln - 1
            while end > start and not lines[end].strip():
                end -= 1
            return end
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
            if esc and c == "\\":          # Perl / shell: \} is a literal brace, not a block end
                i += 2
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
            elif (not opened and paren == 0 and c == "<" and i and (s[i - 1].isalnum() or s[i - 1] in "_ ")
                  and s[i + 1:i + 2] not in ("<", "=", "(", " ") and not s[:i].rstrip().endswith("operator")):
                angle += 1
            elif angle and c == ">" and s[i - 1] not in "=-":
                angle -= 1
            elif angle:
                pass
            elif typed and paren == 0 and not opened and (c == "{" and s[:i].rstrip().endswith((":", "|", "&"))
                                                          or c in "{}" and type_depth):
                type_depth += 1 if c == "{" else -1     # `f(): { x: number } {` - not the body yet
            elif paren == 0 and c == "{":
                depth, opened = depth + 1, True
            elif paren == 0 and c == "}" and depth:
                depth -= 1
                if not depth and not has_eq:        # `= a.map {...}` may go on: `.sum()`
                    return ln
            elif paren == 0 and c == "}":     # the enclosing block closed: this declaration has no body
                return ln if s[:i].strip() else _last_code(lines, start, ln)
            elif expr and c == "=" and paren == 0 and not opened and s[i - 1:i] not in ("=", "!", "<", ">") \
                    and s[i + 1:i + 2] not in ("=", ">"):
                has_eq = True
            elif c in "[]" and not opened:
                square += 1 if c == "[" else -1      # `-> [u8; 4] {`
            elif paren == 0 and c == ";" and not opened and square <= 0 and not type_depth:
                return ln  # declaration only (prototype, forward decl, expression body)
            i += 1
        if closers and depth > closers[ln + 1]:     # too few `}` left to ever close: don't rescan to the end
            return None
    if has_eq and not depth and not paren and len(lines) <= start + MAX_SCAN_LINES:
        return _last_code(lines, start, len(lines))
    return None


def _last_code(lines, start, before):
    """Last non-blank line in [start, before)."""
    end = before - 1
    while end > start and not lines[end].strip():
        end -= 1
    return end


_ONELINER = re.compile(r"(?:;\s*end|,\s*do:.*|\bend)\s*$")


def _keyword_index(lines):
    """One pass per file for _scan_keyword: (indent per line, first later line that is less indented,
    {indent: lines that are a bare `end` at it}). Rescanning per declaration was O(declarations x 3000)."""
    n = len(lines)
    ind, smaller, stack, ends = [0] * n, [n] * n, [], defaultdict(list)
    for ln, s in enumerate(lines):
        if not s.strip():
            continue
        ind[ln] = _indent(s)
        while stack and ind[stack[-1]] > ind[ln]:
            smaller[stack.pop()] = ln
        stack.append(ln)
        if re.match(r"\s*end\b", s):
            ends[ind[ln]].append(ln)
    return ind, smaller, ends


def _scan_keyword(lines, start, index=None):
    """Line of the `end` at the declaration's indentation, or None."""
    if _ONELINER.search(lines[start]) or re.match(
            r"\s*def\s+(?:self\.)?\w+[?!]?(?:\([^)]*\))?\s+=\s", lines[start]):
        return start
    ind, smaller, ends = index or _keyword_index(lines)
    cands = ends.get(ind[start], ())
    k = bisect.bisect_right(cands, start)
    if k < len(cands) and cands[k] < smaller[start] and cands[k] < start + MAX_SCAN_LINES:
        return cands[k]
    return None


def _julia_ends(lines, starts):
    """{declaration line: its closing `end` line} in one stack pass (a per-declaration rescan was
    O(declarations x 3000)). Bracket nesting restarts at each declaration, as a rescan would."""
    starts, ends, stack, brackets = set(starts), {}, [], 0
    for ln, text in enumerate(lines):
        if ln in starts:
            brackets = 0
        for m in _JL_TOKEN.finditer(text):
            t = m.group()
            if t in "([{":
                brackets += 1
            elif t in ")]}":
                brackets = max(0, brackets - 1)
            elif brackets:          # a[end], generators: [x for x in y]
                continue
            elif t == "end":
                if stack:
                    opener = stack.pop()
                    if ln - opener < MAX_SCAN_LINES:
                        ends.setdefault(opener, ln)
            else:
                stack.append(ln)
    return ends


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


_JS_STMT = re.compile(r"\s*(?:export\s+)?(?:default\s+)?(?:const|let|var|type)\s")
_JS_MORE_END = re.compile(r"(?:(?<!\+)\+|(?<!-)-|[=*/%&|^.,:?<]|=>|\b(?:extends|keyof|typeof|new|await|as))\s*$")
_JS_MORE_START = re.compile(r"\s*(?:[?:.&|*/%^<>=]|\+(?!\+)|-(?!-)|(?:extends|instanceof|as)\b)")


def _scan_statement(lines, start):
    """Last line of a `const f = ... => expr` / `type T = ...` statement: brackets balanced and
    nothing carries it on to the next line. None if the brackets never balance."""
    depth = 0
    for ln in range(start, min(len(lines), start + MAX_SCAN_LINES)):
        s = lines[ln]
        depth += sum(map(s.count, "([{")) - sum(map(s.count, ")]}"))
        if depth > 0 or not s.strip():
            continue
        nxt = next((k for k in range(ln + 1, min(len(lines), ln + 50)) if lines[k].strip()), None)
        if nxt is None or not (_JS_MORE_END.search(s) or _JS_MORE_START.match(lines[nxt])):
            return ln
    return None


def find_block_end(spec, lines, start, next_start, closers=None):
    """Return (end_index, certain). Falls back to 'next declaration - 1' (uncertain)."""
    kind = spec["block"]
    if kind == "indent":
        end = _scan_indent(lines, start)
        m = re.match(r"([a-z_][\w']*)\s*::", lines[start])
        if m:    # Haskell signature: include the equations that follow
            for ln in range(end + 1, len(lines)):
                if re.match(re.escape(m.group(1)) + r"(?![\w'])", lines[ln]) or lines[ln][:1].isspace():
                    if lines[ln].strip():
                        end = ln
                elif lines[ln].strip():
                    break
    elif kind == "keyword":
        if spec.get("depth"):
            end = (closers if isinstance(closers, dict) else _julia_ends(lines, [start])).get(start)
        else:
            end = _scan_keyword(lines, start, closers if isinstance(closers, tuple) else None)
            if end is not None and next_start is not None and start < next_start <= end \
                    and _indent(lines[next_start]) <= _indent(lines[start]):
                end = None      # a sibling starts first, so this `end` is the sibling's: this block never closed
    else:
        lc = spec.get("lc", "//")
        end = None
        if spec.get("imp") is _JS_IMP and _JS_STMT.match(lines[start]):
            end = _scan_statement(lines, start)
        if end is None:
            end = _scan_braces(lines, start, lc, lc == "//", next_start, spec.get("esc", False),
                               spec.get("expr", False), spec.get("typed", False), closers)
    if end is not None:
        return end, True
    fallback = next_start - 1 if next_start is not None else len(lines) - 1
    while fallback > start and not lines[fallback].strip():
        fallback -= 1
    return max(start, fallback), False


_TYPE_LINE = re.compile(r"^[A-Za-z_][\w \t\*&:<>,~]*$")
_STMT_WORDS = {"return", "else", "do", "goto", "case", "default", "typedef", "new", "delete", "throw",
               "using", "namespace", "template", "public", "private", "protected"}


def _headers(spec, lines, visible, i):
    """The line itself, then longer versions of it for declarations split over several lines."""
    yield lines[i]
    v = visible[i] if i < len(visible) else ""
    if v.count("(") > v.count(")"):                 # the parameter list continues below
        joined, bal = lines[i], v.count("(") - v.count(")")
        for k in range(i + 1, min(len(lines), i + MAX_HEADER_LINES)):
            joined += " " + lines[k].strip()
            vk = visible[k] if k < len(visible) else ""
            bal += vk.count("(") - vk.count(")")
            if bal <= 0:
                yield joined
                break
    if spec.get("split_type") and i and _TYPE_LINE.match(lines[i - 1]) and not v[:1].isspace() \
            and not v.startswith("{") and lines[i - 1].split()[0] not in _STMT_WORDS:     # `static int *` / `name(args)`
        yield lines[i - 1].strip() + " " + lines[i]


def _java_ctors(found, lines, visible):
    """Constructors have no return type, so they need context: `Name(...) {` directly inside
    the body of the class, enum or record called Name."""
    types = {i: (name, kind) for i, name, kind, _ in found if kind in ("class", "enum", "record")}
    out, stack, pending, depth = [], [], None, 0      # stack: (name, kind, depth of its body)
    for i, v in enumerate(visible[:len(lines)]):
        if i in types:
            pending, parens = types[i], 0
        elif stack and stack[-1][2] == depth:
            name, kind, _ = stack[-1]
            m = re.match(r"\s*" + _ANNO + _mods(_ACCESS) + r"(?:" + _GEN + r"\s*)?" + re.escape(name)
                         + r"(?![\w$])\s*", v)
            if m:
                rest, open_ = "\n".join([v[m.end():]] + visible[i + 1:i + 30]), 0
                if rest.startswith("("):
                    for p in re.finditer(r"[()]", rest):
                        open_ += 1 if p.group() == "(" else -1
                        if not open_:
                            rest = rest[p.end():]
                            break
                elif kind != "record":              # only records have `Name {`
                    rest = ""
                if not open_ and re.match(r"\s*(?:throws\s+[\w.<>?, \t\n]+)?\{", rest):
                    out.append((i, name, "ctor", lines[i]))
        for c in re.findall(r"[(){}]", v):
            if c == "{":
                depth += 1
                if pending and not parens:
                    stack.append(pending + (depth,))
                    pending = None
            elif c == "}":
                depth -= 1
                while stack and stack[-1][2] > depth:
                    stack.pop()
            elif pending:
                parens += 1 if c == "(" else -1
    return out


_SH_QUOTING = re.compile(r"""\\[\s\S]|\$'(?:\\[\s\S]|[^'\\])*'|'[^']*'|\$\(|\$\{|[()}"`]|(?<![^\s;&|()])#[^\n]*""")


def _sh_blocks(text):
    """Shell source with quoted text and comments blanked, following `"a $(b "c") d"` nesting, so
    that only braces which are code remain. A multi-line '...' holding awk functions is kept."""
    out, stack, last = [], [], 0          # stack of open `"`, `$(`, `(`, `${`
    text = _blank_extras(text, "Shell")
    pos = 0
    while True:
        quoted = bool(stack) and stack[-1] == '"'
        m = _SH_QUOTING.search(text, pos)
        if not m:
            break
        t, a = m.group(), m.start()
        pos = m.end()
        if quoted and t[0] in "'#(})$" and t not in ("$(", "${"):
            pos = a + 1                   # plain text inside "..."
            continue
        if quoted:
            out.append(_blank(text[last:a]))
        else:
            out.append(text[last:a])
        if t == '"':
            stack.pop() if quoted else stack.append(t)
            t = " "
        elif t in ("$(", "(", "${"):
            stack.append(t)
        elif t == ")" and stack and stack[-1] in ("$(", "("):
            stack.pop()
        elif t == "}" and stack and stack[-1] == "${":
            stack.pop()
        elif t[0] == "'" or t[:2] == "$'":
            if not ("\n" in t and re.search(r"^\s*function\s+\w+\s*\(", t, re.M)):
                t = _blank(t)
        elif t[0] in "\\#":
            t = _blank(t)
        out.append(t)
        last = pos
    out.append(_blank(text[last:]) if stack and stack[-1] == '"' else text[last:])
    return "".join(out)


def extract_symbols_with_table(f):
    """Symbols for any language in LANGUAGES using its regex table."""
    spec, lines = LANGUAGES[f["lang"]], f["lines"]
    if lines and max(map(len, lines)) > 2000:   # minified / generated: not worth parsing
        return []
    lc = spec.get("lc", "//")
    found = []
    visible = (_sh_blocks("\n".join(lines)) if f["lang"] == "Shell"
               else strip_source("\n".join(lines), f["lang"])).split("\n")
    for i, line in enumerate(lines):
        st = line.lstrip()
        if len(line) > 400 or not st or st.startswith(lc):
            continue
        if i < len(visible) and not visible[i].strip():     # inside a comment, string or doc block
            continue
        done = False
        for text in _headers(spec, lines, visible, i):
            for rx, kind in spec["rx"]:
                m = rx.match(text)
                if not m:
                    continue
                parts = [p for p in re.split(r"[.:\\]+", m.group(1)) if p]
                if parts and (parts[-1] not in NOT_NAMES or parts[-1] in spec.get("names", ())):
                    found.append((i, parts[-1], kind, text))
                done = True
                break
            if done:
                break
    if f["lang"] == "Java":
        ctors = _java_ctors(found, lines, visible)       # replaces `public Name(` read as a method
        taken = {c[0] for c in ctors}
        found = sorted([x for x in found if x[0] not in taken] + ctors)
    clean = visible if spec["block"] == "brace" or spec.get("depth") else lines
    if f["lang"] == "Ruby":      # heredoc and =begin text must not count as indentation
        clean = ["" if v.lstrip().startswith("#{") else v for v in visible]
    if f["lang"] == "Rust":      # char literals are already blank, so any `'` left is a lifetime
        clean = [x.replace("'", " ") for x in clean]
    closers = [0] * (len(clean) + 1)                    # closers[i] = number of `}` from line i on
    for i in range(len(clean) - 1, -1, -1):
        closers[i] = closers[i + 1] + clean[i].count("}")
    if spec["block"] == "keyword" and found:             # per-file index instead of a rescan per declaration
        closers = _julia_ends(clean, [x[0] for x in found]) if spec.get("depth") else _keyword_index(clean)
    syms = []
    for k, (i, name, kind, line) in enumerate(found):
        nxt = found[k + 1][0] if k + 1 < len(found) else None
        end, certain = find_block_end(spec, clean, i, nxt, closers)
        if spec.get("split_type") and certain and kind in FUNC_KINDS \
                and re.search(r"\)[^(){}]*;\s*$", " ".join(clean[i:end + 1])):
            continue                                    # a prototype split over several lines
        sig = re.sub(r"\s+", " ", line.strip()).rstrip("{ ")
        ctor = kind == "ctor"
        syms.append(_make_symbol(f, name, "method" if ctor else kind, sig, i + 1, end + 1, not certain,
                                 name == "main" and kind in FUNC_KINDS))
        syms[-1]["ctor"] = ctor
    return syms


# ======================================================================
# Comment / string blanking
# ======================================================================
_JS_REGEX = re.compile(r"/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/")
_INTERP = re.compile(r"[$#]\{[^{}\n]*\}|\\\([^()\n]*(?:\([^()\n]*\))?\)")
_JL_CODE = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|#=|#[^\n]*')
_JL_CHAR = r"(?<![\w)\]}'])'(?:\\(?:'|[^'\n]*)|[^'\\\n])'"     # 'a' / '\n'; after a name or bracket a quote is a transpose
_BLOCKS = {"//": ("/*", "*/"), "--": ("{-", "-}")}
_JL_TOKEN = re.compile(r"[\[\](){}]|\b(?:abstract\s+type|primitive\s+type|function|macro|module|baremodule|struct|begin|"
                       r"let|try|quote|do|if|for|while)\b|\bend\b")


def _blank(s):
    return re.sub(r"[^\n]", " ", s)


def _blank_extras(text, lang):
    """Blank heredoc bodies and nested block comments, which one regex cannot follow."""
    if lang == "Perl":     # POD documentation: =head1 ... =cut
        text = re.sub(r"^=[a-zA-Z][\s\S]*?(?:^=cut\b[^\n]*|\Z)", lambda m: _blank(m.group()), text, flags=re.M)
    if lang in ("Shell", "Ruby", "Perl", "PHP"):
        lines, terminators = text.split("\n"), None
        opener = re.compile(r"(?<!<)<<(?:<|[-~])?[ \t]*(['\"]?)([A-Za-z_]\w*)\1")
        i = 0
        while i < len(lines):
            for m in opener.finditer(lines[i]):
                if lang == "Ruby" and re.match(r"<<[-~]?\s", m.group()):
                    continue                  # `class << self`, `list << item`
                word = m.group(2)
                if terminators is None:      # {word: lines that could end a heredoc of that word}
                    terminators = defaultdict(list)
                    for j, ln in enumerate(lines):
                        t = re.match(r"\s*(\w+)\b;?\s*[),]?;?\s*$", ln)
                        if t:
                            terminators[t.group(1)].append(j)
                k = bisect.bisect_right(terminators.get(word, ()), i)
                end = terminators[word][k] if word in terminators and k < len(terminators[word]) else None
                if end is not None:
                    for j in range(i + 1, end):
                        keep, last = "", 0
                        for x in _INTERP.finditer(lines[j]):
                            keep += " " * (x.start() - last) + x.group()
                            last = x.end()
                        lines[j] = keep + " " * (len(lines[j]) - last)
                    i = end
                    break
            i += 1
        return "\n".join(lines)
    if lang == "Julia":     # #= ... #= ... =# ... =# nests; quotes inside a comment are just text
        spans, depth, pos, start = [], 0, 0, 0
        code, inner = _JL_CODE, re.compile(r"#=|=#")
        while True:
            m = (inner if depth else code).search(text, pos)
            if not m:
                break
            pos = m.end()
            if m.group() == "#=":
                start = start if depth else m.start()
                depth += 1
            elif m.group() == "=#":
                depth -= 1
                if not depth:
                    spans.append((start, pos))
        if depth:
            spans.append((start, len(text)))
        for a, b in reversed(spans):
            text = text[:a] + _blank(text[a:b]) + text[b:]
        return text
    if lang in ("Swift", "Rust", "Kotlin", "Scala", "Dart"):
        depth, start, spans = 0, 0, []
        for m in re.finditer(r'\"\"\"[\s\S]*?\"\"\"|"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*|\*/', text):
            t = m.group()
            if t == "/*" or (depth and "/*" in t):
                start = m.start() if not depth else start
                depth += 1
            elif t == "*/" and depth:
                depth -= 1
                if not depth:
                    spans.append((start, m.end()))
        for a, b in reversed(spans):
            text = text[:a] + _blank(text[a:b]) + text[b:]
    return text


_CS_SPECIAL = re.compile(r"[/\"'{}$@]")
_CS_STR = re.compile(r'(\$*)"{3,}|([$@]{1,2})"|"')
_CS_CHAR = re.compile(r"'(?:\\[^'\n]*|[^'\\\n])'")


def _strip_csharp(text, strings=True):
    """C# comments and strings blanked. Knows verbatim @"..", interpolated $".. {expr} .." (whose
    holes are code and may hold strings of their own) and raw \"\"\"..\"\"\" strings."""
    n = len(text)
    keep = (lambda t: _blank(t)) if strings else (lambda t: t)

    def string(i, m):                  # m matched the opening quote(s) at i; -> (next index, text)
        if m.group(1):                                                   # raw interpolated: $$"""..{{expr}}.."""
            return raw_interp(i, m)
        if m.group(1) is not None:                                       # raw string
            q = '"' * m.group().count('"')
            j = text.find(q, m.end())
            body, end = (n, n) if j < 0 else (j, j + len(q))
            return end, text[i:m.end()] + keep(text[m.end():body]) + text[body:end]
        pre = m.group(2) or ""
        verbatim, interp = "@" in pre, "$" in pre
        out, j = [text[i:m.end()]], m.end()
        while j < n:
            c = text[j]
            if c == '"':
                if verbatim and text[j + 1:j + 2] == '"':
                    out.append(keep('""'))
                    j += 2
                    continue
                out.append('"')
                return j + 1, "".join(out)
            if c == "\n" and not verbatim:
                return j, "".join(out)            # unterminated: stop at the end of the line
            if c == "\\" and not verbatim:
                out.append(keep(text[j:j + 2]))
                j += 2
            elif interp and c == "{":
                if text[j + 1:j + 2] == "{":
                    out.append(keep("{{"))
                    j += 2
                    continue
                j, code = code_run(j + 1, True)
                out.append("{" + code + ("}" if j < n else ""))
                j += 1
            else:
                out.append(keep(c))
                j += 1
        return j, "".join(out)

    def raw_interp(i, m):
        """$$\"\"\"..\"\"\": a hole is k braces around code (k = number of $); longer brace runs are text."""
        k, q = len(m.group(1)), '"' * m.group().count('"')
        out, j = [text[i:m.end()]], m.end()
        while j < n:
            if text.startswith(q, j):
                out.append(q)
                return j + len(q), "".join(out)
            if text[j] != "{":
                out.append(keep(text[j]))
                j += 1
                continue
            run = len(text[j:]) - len(text[j:].lstrip("{"))
            if run < k:
                out.append(keep("{" * run))
                j += run
                continue
            out.append(keep("{" * (run - k)) + "{" * k)
            j, code = code_run(j + run, True)
            out.append(code)
            if j >= n:
                break
            close = len(text[j:j + k]) - len(text[j:j + k].lstrip("}"))
            out.append("}" * close)
            j += close
        return n, "".join(out)

    def code_run(i, hole):             # -> (index of the closing } of a hole or n, text)
        out, depth = [], 0
        while i < n:
            m = _CS_SPECIAL.search(text, i)
            if not m:
                out.append(text[i:])
                return n, "".join(out)
            j = m.start()
            out.append(text[i:j])
            c, two = text[j], text[j:j + 2]
            i = j + 1
            if two == "//":
                k = text.find("\n", j)
                k = n if k < 0 else k
                out.append(_blank(text[j:k]))
                i = k
            elif two == "/*":
                k = text.find("*/", j + 2)
                k = n if k < 0 else k + 2
                out.append(_blank(text[j:k]))
                i = k
            elif c in '"$@':
                sm = _CS_STR.match(text, j)
                if sm:
                    i, rendered = string(j, sm)
                    out.append(rendered)
                else:
                    out.append(c)
            elif c == "'":
                cm = _CS_CHAR.match(text, j)
                out.append("'" + keep(cm.group()[1:-1]) + "'" if cm else c)
                i = cm.end() if cm else i
            elif c == "{":
                depth += 1
                out.append(c)
            elif c == "}":
                if hole and depth == 0:
                    return j, "".join(out)
                depth = max(0, depth - 1)
                out.append(c)
            else:
                out.append(c)
        return n, "".join(out)

    return code_run(0, False)[1]


def strip_source(text, lang, strings=True):
    """Same length and lines as text, with comments (and string contents) turned into spaces."""
    if lang == "C#":
        return _strip_csharp(text, strings)
    lc = LANGUAGES[lang].get("lc", "//")
    block = ("--[[", "]]") if lang == "Lua" else ("#=", "=#") if lang == "Julia" else _BLOCKS.get(lc)
    parts = [r"(?P<str>\"\"\"[\s\S]*?\"\"\"|\'\'\'[\s\S]*?\'\'\'|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`|"
             + (r"'(?:\\.|[^'\\\n])'" if lang in ("Rust", "Haskell") else _JL_CHAR if lang == "Julia"
                else r"'(?:\\.|[^'\\\n])*'") + ")"]
    if block:
        parts.insert(0, "(?P<block>%s[\\s\\S]*?(?:%s|\\Z))" % tuple(map(re.escape, block)))
    line = re.escape(lc) + r"[^\n]*"
    if lc == "#":
        line = r"(?<!\S)" + line
    if lang == "PHP":
        line += r"|#(?!\[)[^\n]*"
    parts.append("(?P<line>%s)" % line)
    if lang == "Ruby":
        parts.insert(0, r"(?P<doc>^=begin[\s\S]*?^=end)")
    if lang in ("JavaScript", "TypeScript"):
        parts.append(r"(?P<re>(?:(?<=[=(,:\[!&|?;{}])|^)[ \t]*%s)" % _JS_REGEX.pattern)

    def repl(m):
        t = m.group()
        if m.lastgroup == "str":
            if not strings:
                return t
            out, last = [], 1
            for i in _INTERP.finditer(t):          # code inside "${...}" is still code
                out += [_blank(t[last:i.start()]), i.group()]
                last = i.end()
            return t[0] + "".join(out) + _blank(t[last:-1]) + t[-1]
        if m.lastgroup == "re":
            return _blank(t) if strings else t
        return _blank(t)

    return re.sub("|".join(parts), repl, _blank_extras(text, lang), flags=re.M)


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


# `(?![ \t])` pins a run of blanks: without it, adjacent patterns that also match blanks backtrack over every split
_HS_SIG = re.compile(r"^[ \t]*(?![ \t])[\w', ]*::.*(?:(?:(?<=->)|(?<==>))\n.*|\n[ \t]*(?:->|=>).*)*", re.M)
_HS_INNER = [re.compile(p, re.M) for p in (       # group 1 binds names for part of a clause
    r"\\(?!case\b)([^\n]*?)->",                                          # lambda
    r"(?:^[ \t]+(?![ \t])|\bof\b|\\case\b|;)[ \t]*(?![ \t])([^\n=|\\;]*?)(?:\|[^\n]*?)?->",        # case alternative
    r"(?:^|\bdo\b|;|\{|\||,)[ \t]*(?![ \t])([^\n=|;<\[]*?)<-",                         # do / guard / comprehension
    r"(?:\blet\b|;)[ \t{]*(?![ \t{])([^\n=|;]*?)=(?![=>])",                            # let
    r"^[ \t]+((?:[a-z_(!~]|[A-Z]\w*\{)[\w' \t(),\[\]{}@!~:]*?)=(?![=>])")]        # further let / where lines
_HS_WHERE = re.compile(r"(?:^[ \t]+(?![ \t])|\bwhere\b)[ \t]*(?![ \t])([a-z_][\w']*)[^\n=|]*(?:=(?!=)|\n[ \t]*\|)", re.M)


def _hs_pattern(clause):
    """The part of an equation before its first top-level `=` or guard `|`: the arguments."""
    depth = 0
    for m in re.finditer(r"[(\[{]|[)\]}]|[!#$%&*+./<=>?@\\^|~:-]+", clause):
        t = m.group()
        if t in "([{":
            depth += 1
        elif t in ")]}":
            depth -= 1
        elif depth <= 0 and t in ("=", "|"):
            return clause[:m.start()]
    return ""


def _haskell_calls(body, targets):
    """Words naming a project function, minus those bound locally. Scopes are approximated per
    equation: arguments and `where` names hide the whole equation; lambda, case, let and do
    binders hide what follows them, and an earlier use is only "?"."""
    body = _HS_SIG.sub(lambda m: _blank(m.group()), body)
    out = []
    for clause in re.split(r"\n(?=\S)", body):
        whole = set(_HS_WORD.findall(_hs_pattern(clause)))
        where = re.search(r"\bwhere\b", clause)
        if where:
            whole.update(_HS_WHERE.findall(clause, where.start()))
        inner = {}                                  # name -> where it is first bound
        for rx in _HS_INNER:
            for m in rx.finditer(clause):
                for w in _HS_WORD.finditer(m.group(1)):
                    pos = m.start(1) + w.start()
                    inner[w.group(1)] = min(pos, inner.get(w.group(1), pos))
        for m in _HS_WORD.finditer(clause):
            name = m.group(1)
            if name not in targets or targets[name][0]["kind"] not in FUNC_KINDS or name in whole:
                continue
            qualified = clause[m.start() - 1:m.start()] == "."
            if name not in inner:
                out.append((name, not qualified))
            elif m.start() < inner[name]:
                out.append((name, False))
    return out


# Shell: a function is called when its name is the command word, so the quoting and
# substitution structure has to be followed; a regex cannot tell `x; build` from "x; build".
_SH_TOKEN = re.compile(r"(?P<gap>\\\n|[ \t]+)|(?P<sq>\$?'[^']*')|(?P<arith>\$?\(\()|(?P<sub>\$\(|[<>]\()"
                       r"|(?P<param>\$\{)|(?P<redir>[0-9]*(?:<<<|<<-?|>>|<>|>&|<&|&>>?|>\||>|<))"
                       r"|(?P<sep>;;&|;;|;&|&&|\|\||\|&|[;&|\n])|(?P<punct>[()\"`])"
                       r"|(?P<word>(?:\\.|[^\s;&|()<>\"'`$\\])+|.)", re.S)
_SH_ASSIGN = re.compile(r"[A-Za-z_]\w*(?:\[[^\]]*\])?\+?=")
_SH_PREFIX = {"if", "then", "else", "elif", "while", "until", "do", "!", "{", "time", "coproc"}


def _sh_data(s, i, end, calls):
    """Skip a quote / ${..} / ((..)) / [[..]] / array up to `end`; only substitutions in it are code."""
    depth = 0
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 2
        elif not depth and s.startswith(end, i):
            return i + len(end)
        elif s.startswith("$(", i) and not s.startswith("$((", i):
            i = _sh_code(s, i + 2, ")", calls)
        elif c == "`":
            i = _sh_code(s, i + 1, "`", calls)
        elif end != '"' and c == '"':
            i = _sh_data(s, i + 1, '"', calls)
        elif end != '"' and c == "'":
            j = s.find("'", i + 1)
            i = j + 1 if j > 0 else len(s)
        else:
            if end != '"':
                depth += (c in "({") - (c in ")}")
            i += 1
    return i


def _sh_code(s, i, closer, calls):
    """Scan commands from s[i] up to `closer`, appending (name, certain) to calls."""
    word, cmd, redirect, trap = "", True, False, False
    cases = []                      # one state per open `case`: word -> in -> pattern <-> body

    def flush():
        nonlocal word, cmd, redirect, trap
        w, word = word, ""
        state = cases[-1] if cases else "body"
        if not w:
            return
        if redirect:
            redirect = False
        elif state == "word":
            cases[-1] = "in"
        elif state == "in":
            cases[-1] = "pattern" if w == "in" else "in"
        elif state == "pattern" or (cmd and w == "esac"):
            if w == "esac" and cases:
                cases.pop()
                cmd = False
        elif trap and w[0] != "-":                      # `trap cleanup EXIT` runs it later
            calls.append((w, False))
            trap = False
        elif cmd and not (w in _SH_PREFIX or _SH_ASSIGN.match(w)):
            cmd = False
            if w == "case":
                cases.append("word")
            elif w == "function":
                redirect = cmd = True                   # the next word is a name, not a command
            else:
                calls.append((w, True))
                trap = w == "trap"

    while i < len(s):
        m = _SH_TOKEN.match(s, i)
        kind, t, i = m.lastgroup, m.group(), m.end()
        if kind == "word":
            if t == "[[" and cmd and not word:
                i, cmd = _sh_data(s, i, "]]", calls), False
            else:
                word += t
        elif kind == "gap":
            flush()
        elif kind == "sq":
            if trap and not word:                       # `trap 'a; b' EXIT`
                inner = []
                _sh_code(t[t.index("'") + 1:-1], 0, None, inner)
                calls.extend((name, False) for name, _ in inner)
                trap = False
                redirect = True
            word += "'"
        elif kind == "arith":
            i, word = _sh_data(s, i, "))", calls), word + "$"
        elif kind == "param":
            i, word = _sh_data(s, i, "}", calls), word + "$"
        elif kind == "sub":
            i, word = _sh_code(s, i, ")", calls), word + "$"
        elif kind == "redir":
            flush()
            redirect = True
        elif kind == "sep":
            flush()
            state = cases[-1] if cases else "body"
            if t[:2] in (";;", ";&") and cases:
                cases[-1] = "pattern"
            if state not in ("word", "in", "pattern"):
                cmd, trap = True, False
        elif t == '"':
            i, word = _sh_data(s, i, '"', calls), word + '"'
        elif t == "`":
            if closer == "`":
                break
            i, word = _sh_code(s, i, "`", calls), word + "`"
        elif t == "(":
            if cases and cases[-1] == "pattern":
                continue                                # `(pat)` form
            if word.endswith("="):
                i = _sh_data(s, i, ")", calls)          # array literal
            elif s[i:].lstrip(" \t").startswith(")"):
                word, cmd = "", True                    # `name()` defines, it does not call
                i = s.index(")", i) + 1
            else:
                flush()
                i, cmd = _sh_code(s, i, ")", calls), False
        else:                                           # ")"
            flush()
            if cases and cases[-1] == "pattern":
                cases[-1], cmd = "body", True
            elif closer == ")":
                break
            else:
                cmd = True
    flush()
    return i


def _shell_calls(body):
    calls = []
    try:
        _sh_code(body, 0, None, calls)
    except RecursionError:                              # absurdly deep nesting: keep what we have
        pass
    return calls


# `[receiver selector...]`, nested groups already collapsed: \x01 = [..], \x02 = (..), \x03 = {..}
_OBJC_MSG = re.compile(r'\s*((?:\x02\s*)*?(?:@?[\x01\x02\x03]|@"\s*"|[A-Za-z_]\w*)(?:\s*(?:\.|->)\s*[A-Za-z_]\w*|[\x01\x02])*)'
                       r'(?:(?<=\x01)\s*|\s+)([A-Za-z_]\w*)\s*(?::|$)')


def _objc_calls(body):
    """[(selector's first part, certain)]. Brackets must be matched: in `[a x:[b y] z:1]`,
    `z` follows a `]` but belongs to the outer message."""
    out, stack = [], [["", "", False]]               # opener, content, may be a message
    for m in re.finditer(r"[\[\](){}]|[^\[\](){}]+", body):
        t = m.group()
        if t in "([{":
            before = body[max(0, m.start() - 7):m.start()]        # `a[i]`, `@[x]` are not messages
            stack.append([t, "", t == "[" and not re.search(r"(?:@|(?<!return)[\w\]])$", before)])
        elif t in ")]}":
            if len(stack) > 1 and stack[-1][0] == "([{"[")]}".index(t)]:
                _, content, message = stack.pop()
                hit = message and _OBJC_MSG.match(content)
                if hit:
                    out.append((hit.group(2), hit.group(1) in ("self", "super")))
                stack[-1][1] += {"]": "\x01", ")": "\x02", "}": "\x03"}[t]
        else:
            stack[-1][1] += t
    return out


_AWK_MEMO = [None, False]


def _awk_file(text):
    """True if the script declares `function name(args)`, i.e. embeds an awk program (cached per file)."""
    if _AWK_MEMO[0] is not text:
        _AWK_MEMO[0] = text
        _AWK_MEMO[1] = bool(re.search(r"^[^\S\n]*function\s+\w+\s*\([^)\n]*\w", text, re.M))
    return _AWK_MEMO[1]


def _bare_calls(lang, body, targets, text):
    """[(name, certain)] for calls that have no `name(` shape: shell commands, Haskell
    application, Objective-C messages."""
    out = []
    if lang == "Shell":
        # bash functions take no parameter list, so one means the script embeds an awk program
        if _awk_file(text) and re.match(r"\s*function\b", body):
            out = [(m.group(1), True) for m in CALL_RX.finditer(body)]
        else:
            out = _shell_calls(body)
    elif lang == "Objective-C":
        out = _objc_calls(body)
    elif lang == "Haskell":
        out = _haskell_calls(body, targets)
    return out


def _dotted(node):
    """'a.b.c' for a plain name/attribute chain, else ''."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id] + parts[::-1]) if isinstance(node, ast.Name) else ""


def _qualifier(body, m):
    """The `a.b` / `a::b` / `a->b` chain written right before a call, as 'a.b' ('' if none)."""
    pre = body[max(0, m.start() - 80):m.start()]
    q = re.search(r"((?:[\w$]+\s*(?:\.|::|->)\s*)+)$", pre)
    return re.sub(r"\s*(?:\.|::|->)\s*", ".", q.group(1)).strip(".") if q else ""


def _python_calls(text):
    """[(line, name, certain, qualifier)] for every real call, or None if the file does not parse."""
    try:
        tree = _parse_python(text)
    except Exception:
        return None
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            fn = n.func
            if isinstance(fn, ast.Name):
                out.append((n.lineno, fn.id, True, ""))
            elif isinstance(fn, ast.Attribute):
                v = fn.value.func if isinstance(fn.value, ast.Call) else fn.value
                out.append((n.lineno, fn.attr, isinstance(v, ast.Name) and v.id in ("self", "cls", "super"),
                            _dotted(fn.value)))
    return out


def find_calls(symbols, imports=None, extra=None):
    """Fill s['calls'] / s['called_by'] by matching `name(` against project symbol names.

    A name defined in several files is resolved per caller: same-file definitions win, then
    definitions in files the caller imports; anything still ambiguous is linked as uncertain.
    """
    imports = imports or {}
    alias_of, reexport_of = (extra or {}).get("alias", {}), (extra or {}).get("reexport", {})
    dropped = set()      # names called somewhere but defined in more than MAX_AMBIGUOUS places
    by_name = defaultdict(list)
    for s in symbols:
        s["dup"] = False
        if not s.get("ctor"):          # `new Name()` links to the class; a ctor is only a caller
            by_name[s["name"]].append(s)
    for group in by_name.values():
        for s in group:
            s["dup"] = len(group) > 1
    targets = by_name
    cache = {}

    def pick(s, group):
        """The definitions of this name the caller most likely means (never more than MAX_AMBIGUOUS:
        thousands of same-named definitions would link every caller to each of them)."""
        hit = pick_all(s, group)
        if len(hit) > MAX_AMBIGUOUS:
            dropped.add(s_name[0])
            return []
        return hit

    def pick_all(s, group):
        if len(group) == 1:
            return group
        same = [t for t in group if t["fid"] == s["fid"]]
        if same:
            return same
        imported = set(imports.get(s["f"]["rel"], {}).get("internal", ()))
        for rel in list(imported):          # one level of re-exports: pkg/__init__.py, `export * from`
            imported |= reexport_of.get(rel, set())
        hit = [t for t in group if t["f"]["rel"] in imported]
        if hit:
            return hit
        if len({t["fid"] for t in group}) == 1:
            return group
        if len(group) <= MAX_AMBIGUOUS:
            return group
        dropped.add(s_name[0])
        return []

    s_name = [""]

    def qualified(s, name, qual):
        """Definitions of `name` inside the project file(s) that `qual` is an alias for, or None."""
        files = set(alias_of.get(s["f"]["rel"], {}).get(qual, ()))
        for rel in list(files):
            files |= reexport_of.get(rel, set())
        if not files:
            return None
        return [t for t in targets[name] if t["f"]["rel"] in files]

    for s in symbols:
        if s["kind"] in CONTAINERS:
            continue   # containers would just echo every call made by their members
        f = s["f"]
        if s["fid"] not in cache:
            py = _python_calls(f["text"]) if f["lang"] == "Python" else None
            cache[s["fid"]] = (py, None if py is not None else
                                strip_source(f["text"], f["lang"], f["lang"] != "Shell").splitlines())
        py, clean = cache[s["fid"]]
        seen = {}
        if py is not None:
            for line, name, certain, qual in py:
                if s["start"] <= line <= s["end"] and name in targets:
                    seen[(name, qual)] = seen.get((name, qual), False) or certain
        else:
            lines = clean[s["start"] - 1:s["end"]]
            if not lines:
                continue
            first = re.sub(r"\b" + re.escape(s["name"]) + r"\b", "", lines[0], count=1)
            body = "\n".join([first] + lines[1:])
            for name, certain in _bare_calls(f["lang"], body, targets, f["text"]):
                if name in targets and name not in NOT_NAMES:
                    seen[(name, "")] = seen.get((name, ""), False) or certain
            call_rx = CALL_RX_BY_LANG.get(f["lang"], CALL_RX)     # no `name(` calls: handled above
            for m in call_rx.finditer("" if f["lang"] in ("Haskell", "Shell") else body):
                name = m.group(1)
                if name in targets and name not in NOT_NAMES:
                    ctx = _call_context(body, m)
                    if ctx is not None:
                        qual = _qualifier(body, m)
                        seen[(name, qual)] = seen.get((name, qual), False) or ctx
            if f["lang"] == "Ruby":
                for m in re.finditer(r"(?<![\w.:@$])(?<!def )([a-z_]\w*[?!]?)(?![\w(:?!]|[ \t]*=[^=])", body):
                    if m.group(1) in targets and targets[m.group(1)][0]["kind"] in FUNC_KINDS:
                        seen.setdefault((m.group(1), ""), False)
        for (name, qual), certain in seen.items():
            group = qualified(s, name, qual) if qual else None
            if group is not None:
                certain = True        # `alias.name()` through a known project module
            else:
                s_name[0] = name
                group = pick(s, targets[name])
            for t in group:
                if t is s:
                    continue
                unsure = (not certain) or len(group) > 1
                for src, dst, key in ((s, t, t["id"]), (t, s, s["id"])):
                    d = src["calls"] if src is s else src["called_by"]
                    d[key] = unsure if key not in d else (d[key] and unsure)
    return len(dropped)


# ======================================================================
# Imports
# ======================================================================
def _stem_name(rel):
    """The name a module is qualified by: `util` for pkg/util.py, `pkg` for pkg/__init__.py or pkg/index.ts."""
    stem = posixpath.splitext(posixpath.basename(rel))[0]
    return posixpath.basename(posixpath.dirname(rel)) if stem in ("__init__", "mod", "index") and "/" in rel else stem


def _bound_names(lang, text, m):
    """Names an import statement binds explicitly (`* as ns`, default import, `= require()`, `use .. as x`)."""
    out, stmt = set(), m.group()
    if lang in ("JavaScript", "TypeScript"):
        head = stmt.split("from")[0] if re.match(r"(?:import|export)\b", stmt) else ""
        out.update(re.findall(r"\*\s+as\s+([\w$]+)", head))
        d = re.match(r"import\s+(?:type\s+)?([\w$]+)\s*(?:,|$|\s)", head)
        if d and d.group(1) not in ("type", "from"):
            out.add(d.group(1))
        r = re.search(r"([\w$]+)\s*=\s*(?:await\s+)?$", text[max(0, m.start() - 60):m.start()])
        if r and stmt.startswith("require"):
            out.add(r.group(1))
    elif lang == "Rust":
        a = re.match(r"(?:::\w+)*\s+as\s+(\w+)", text[m.end():])
        if a:
            out.add(a.group(1))
    elif lang == "PHP":
        a = re.match(r"\s+as\s+(\w+)", text[m.end():])
        if a:
            out.add(a.group(1))
    return out


def build_imports(files, extra=None):
    """{rel: {'internal': [rel...], 'external': [name...]}} for every source file.

    `extra`, if given, is filled with {'alias': {rel: {name: {rel}}}, 'reexport': {rel: {rel}}}: the names a
    file binds to other project files (`import x as y`, `import * as ns`, `Mod::f`) and the files it re-exports.
    """
    byrel = {f["rel"]: f for f in files}
    extra = extra if extra is not None else {}
    alias_of, reexport_of = extra.setdefault("alias", {}), extra.setdefault("reexport", {})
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
        if name.endswith(".*"):
            d = name[:-2].replace(".", "/")
            hits = [f for f in files if f["lang"] == lang
                    and ("/" + posixpath.dirname(f["rel"])).endswith("/" + d)]
            return hits or by_dot(name[:-2], lang)
        if lang == "Elixir":     # Shop.UserCart lives in shop/user_cart.ex
            name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
        p = re.sub(r"::|\\|\.", "/", name).strip("/")
        if not p or lang not in LANGUAGES:
            return []
        ex = LANGUAGES[lang]["ext"]
        fold = str.lower if lang == "PHP" else str    # PSR-4: App\\ usually lives in app/
        return [f for stem, f in idx.get(p.split("/")[-1], [])
                if (fold(stem) == fold(p) or fold(stem).endswith("/" + fold(p)))
                and posixpath.splitext(f["rel"])[1].lower() in ex]

    stdlib = getattr(sys, "stdlib_module_names", None)   # None before Python 3.10

    def py_dot(name, here):
        """by_dot, but a stdlib name only matches a file beside the importer or at the root."""
        hits, top = by_dot(name, "Python"), name.split(".")[0]
        if stdlib is None or top in stdlib:
            ok = {posixpath.join(d, name.replace(".", "/")) + e
                  for d in (here, "") for e in (".py", "/__init__.py")}
            hits = [h for h in hits if h["rel"] in ok]
        return hits

    def by_path(spec, importer, lang):
        spec = spec.split("?")[0].split("#")[0]
        if spec.startswith("/"):             # already root-relative (alias target)
            spec, importer = spec[1:], ""
        ex = [""] + LANGUAGES[lang]["ext"]
        norm = posixpath.normpath(spec)
        here = posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
        bases = [here, norm]
        if lang == "TypeScript":
            bases += [re.sub(r"\.(js|jsx|mjs|cjs)$", "", b) for b in (here, norm)]
        for base in bases:
            for c in [base + e for e in ex] + [base + "/index" + e for e in ex[1:]]:
                if c in byrel:
                    return [byrel[c]]
        if not spec.startswith("."):
            for e in ex:
                for f in byname.get(posixpath.basename(norm) + e, []):
                    if f["rel"] == norm + e or f["rel"].endswith("/" + norm + e):
                        return [f]
        return []

    aliases = []     # (config folder, prefix, suffix, target pattern) from ts/jsconfig
    for f in files:
        if posixpath.basename(f["rel"]) in ("tsconfig.json", "jsconfig.json"):
            try:
                text = strip_source(f["text"], "JavaScript", strings=False)
                opts = json.loads(re.sub(r",(\s*[}\]])", r"\1", text)).get("compilerOptions", {})
                here = posixpath.dirname(f["rel"])
                base = posixpath.join(here, opts.get("baseUrl", "."))
                for key, targets in opts.get("paths", {}).items():
                    pre, _, post = key.partition("*")
                    aliases += [(here, pre, post, posixpath.join(base, t)) for t in targets]
            except (ValueError, AttributeError, TypeError):
                pass

    def resolve(f, spec, mode):
        if mode == "spec" and not spec.startswith("."):
            for here, pre, post, target in aliases:
                if f["rel"].startswith(here + "/" if here else "") and spec.startswith(pre) and spec.endswith(post):
                    mid = spec[len(pre):len(spec) - len(post)]
                    hits = by_path("/" + posixpath.normpath(target.replace("*", mid)), f["rel"], f["lang"])
                    if hits:
                        return hits
        if mode == "rust":
            parts = spec.split("::")
            while parts:
                hits = by_dot("::".join(parts), "Rust")
                if hits:
                    return hits
                parts.pop()
            return []
        if mode == "shell":
            spec = re.sub(r"^.*(?:\)|\}|\$\w+)[\"']?/", "", spec.strip()).strip("\"' ")
            return by_path(spec.split()[0], f["rel"], "Shell") if spec else []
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
        al = alias_of.setdefault(f["rel"], {})
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    hits = py_dot(a.name, here)
                    if hits:
                        al.setdefault(a.asname or a.name, set()).update(h["rel"] for h in hits)
                        if not a.asname and "." in a.name:      # `import pkg.mod` also binds `pkg`
                            top = [h["rel"] for h in py_dot(a.name.split(".")[0], here)]
                            al.setdefault(a.name.split(".")[0], set()).update(top)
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
                    for a in n.names:       # `from . import mod` binds a module
                        for c in ("%s/%s.py" % (p, a.name), "%s/%s/__init__.py" % (p, a.name)):
                            if c in byrel:
                                al.setdefault(a.asname or a.name, set()).add(c)
                else:
                    hits = py_dot(mod, here)
                    for a in n.names:
                        sub = py_dot(mod + "." + a.name, here)
                        if sub:                 # `from pkg import mod` binds a module
                            al.setdefault(a.asname or a.name, set()).update(h["rel"] for h in sub)
                        hits += sub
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
            text = strip_source(f["text"], f["lang"], strings=False)
            code = strip_source(f["text"], f["lang"])

            def real(m):   # the statement itself must not sit inside a string
                p = m.start() + len(m.group()) - len(m.group().lstrip())
                return code[p] == text[p]
            if f["lang"] == "Go":
                for m in re.finditer(r'(?m)^[^\S\n]*import\s*(?:\(([^)]*)\)|(?:[\w.]+\s+)?"([^"]+)")', text):
                    if not real(m):
                        continue
                    specs = re.findall(r'"([^"]+)"', m.group(1)) if m.group(1) is not None else [m.group(2)]
                    found += [(s, "godir") for s in specs]
            if f["lang"] == "Elixir":        # alias A.{B, C} -> two aliases
                def expand(m):
                    return "\n".join("%s %s.%s" % (m.group(1), m.group(2), x.strip())
                                     for x in m.group(3).split(",") if x.strip())
                pat = r"\b(alias|import|require|use)\s+([\w.]+)\.\{([^}]*)\}"
                text, code = re.sub(pat, expand, text), re.sub(pat, expand, code)
            names = {}      # (target, mode) -> explicit names the statement binds
            reex = set()
            for rx, mode in spec["imp_rx"]:
                for m in rx.finditer(text):
                    if real(m):
                        found.append((m.group(1).strip(), mode))
                        bound = _bound_names(f["lang"], text, m)
                        names.setdefault((m.group(1).strip(), mode), set()).update(bound)
                        if f["lang"] in ("JavaScript", "TypeScript") and re.match(r"export\b", m.group()):
                            reex.add((m.group(1).strip(), mode))
            al = alias_of.setdefault(f["rel"], {})
            for target, mode in found:
                hits = resolve(f, target, mode)
                if hits:
                    internal.update(h["rel"] for h in hits)
                    for h in hits:
                        for nm in names.get((target, mode), ()) or {_stem_name(h["rel"])}:
                            al.setdefault(nm, set()).add(h["rel"])
                        if (target, mode) in reex:
                            reexport_of.setdefault(f["rel"], set()).add(h["rel"])
                else:
                    external.add(external_name(target, mode))
        internal.discard(f["rel"])
        if f["lang"] == "Python" and posixpath.basename(f["rel"]) == "__init__.py" and internal:
            reexport_of[f["rel"]] = set(internal)       # a package facade re-exports what it imports
        if internal or external:
            result[f["rel"]] = {"internal": sorted(internal), "external": sorted(external)}
    return result


# ======================================================================
# Manifests and assets
# ======================================================================
_CARGO_SECTION = re.compile(r"""(?:(workspace)\.|target\.(?:"[^"]*"|'[^']*'|[^.\s]+)\.)?(dev-|build-)?dependencies"""
                            r"""(?:\.(?:"([^"]+)"|'([^']+)'|([^.\s]+)))?$""")


def _cargo_deps(lines):
    """[(name, constraint, scope)] from every Cargo dependency table: [dependencies], [dev-dependencies],
    [build-dependencies], [workspace.dependencies], [target.'cfg(..)'.<any of those>] and `[<table>.name]` forms.
    Scope: '' (normal), dev, build, workspace; a target table keeps the scope of its kind."""
    deps, index = [], {}
    scope, table, depth, last = None, None, 0, None

    def add(name, version=None):
        key = (scope, name)
        if key not in index:
            index[key] = len(deps)
            deps.append((name, "", scope))
        if version is not None:
            i = index[key]
            deps[i] = (name, version, scope)
        return index[key]

    for line in lines:
        s = line.strip()
        m = re.match(r"\[([^\[\]]+)\]\s*(?:#.*)?$", s)
        if m and depth == 0:
            t = _CARGO_SECTION.match(re.sub(r"\s*\.\s*(?=[\w\"'])", ".", m.group(1).strip()))
            scope = table = last = None
            if t:
                scope = "workspace" if t.group(1) else {"dev-": "dev", "build-": "build"}.get(t.group(2), "")
                table = t.group(3) or t.group(4) or t.group(5)
                if table:
                    last = add(table)
            continue
        if scope is None or not s or s.startswith("#"):
            continue
        plain = re.sub(r"\"[^\"]*\"|'[^']*'", "", s).split("#")[0]
        if depth:                                   # inside a multi-line inline table / array
            v = re.match(r"version\s*=\s*[\"']([^\"']*)", s)
            if v and last is not None and not deps[last][1]:
                deps[last] = (deps[last][0], v.group(1), scope)
        else:
            v = re.match(r"version\s*=\s*[\"']([^\"']*)", s)
            k = re.match(r"(?:\"([^\"]+)\"|'([^']+)'|([\w\-]+))\s*(?:\.\s*([\w\-]+)\s*)?=\s*(.*)$", s)
            if table and v:
                deps[last] = (deps[last][0], v.group(1), scope)
            elif k and not table:
                name, sub, val = k.group(1) or k.group(2) or k.group(3), k.group(4), k.group(5)
                ver = None
                if sub is None:
                    q = re.match(r"[\"']([^\"']*)[\"']", val)
                    inline = re.search(r"\bversion\s*=\s*[\"']([^\"']*)", val) if val.startswith("{") else None
                    ver = q.group(1) if q else inline.group(1) if inline else ""
                elif sub == "version":
                    q = re.match(r"[\"']([^\"']*)[\"']", val)
                    ver = q.group(1) if q else None
                last = add(name, ver)
        depth = max(0, depth + sum(plain.count(c) for c in "{[") - sum(plain.count(c) for c in "}]"))
    return deps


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
            section = ""
            for line in f["lines"]:
                m = re.match(r"\s*\[([^\]]+)\]\s*$", line)
                if m:
                    section = m.group(1)
                    continue
                p = re.match(r"\s*([\w.\-]+)\s*=\s*(.+?)\s*$", line)
                if p and p.group(1) != "python" and re.match(r"tool\.poetry\.(group\.[\w-]+\.|dev-)?dependencies$", section):
                    v = p.group(2)
                    ver = re.search(r"version\s*=\s*[\"']([^\"']+)", v)
                    deps.append((p.group(1), ver.group(1) if ver else v.strip("\"'"),
                                 "" if section == "tool.poetry.dependencies" else "dev"))
        elif base == "go.mod":
            inside = False
            for line in f["lines"]:
                t = line.strip()
                if t.startswith("require ("):
                    inside = True
                elif t == ")":
                    inside = False
                else:
                    m = re.match(r"(require\s+)?([^\s(]+)\s+(v\S+)(.*)$", t)
                    if m and (inside or m.group(1)):
                        deps.append((m.group(2), m.group(3), "indirect" if "indirect" in m.group(4) else ""))
        elif base == "pom.xml":
            for block in re.findall(r"<dependency>(.*?)</dependency>", re.sub(r"<!--[\s\S]*?-->", "", f["text"]), re.S):
                block = re.sub(r"<exclusions>[\s\S]*?</exclusions>", "", block)
                tag = dict(re.findall(r"<(groupId|artifactId|version|scope)>\s*([^<]*?)\s*<", block))
                if "artifactId" in tag:
                    name = ":".join(x for x in (tag.get("groupId"), tag["artifactId"]) if x)
                    deps.append((name, tag.get("version", ""), tag.get("scope", "")))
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
            deps = _cargo_deps(f["lines"])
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
    """{asset_id: [file_ids whose text contains the asset's filename]}.

    One pass per file: find the extensions, then check only the assets that could end there.
    A %-encoded spelling (ph%20oto.jpg, caf%C3%A9.png or caf%c3%a9.png) or a "+" for a space
    (ph+oto.jpg) counts as a use of "ph oto.jpg".
    """
    users = {a["id"]: [] for a in assets}
    index, exts = defaultdict(list), set()
    for a in assets:
        ext = posixpath.splitext(a["name"])[1]
        name = a["name"]
        for spelling in {name, quote(name), quote_plus(name), name.replace(" ", "+"), name.replace(" ", "%20")}:
            exts.add(ext)
            stem = spelling[:len(spelling) - len(ext)]
            rx = re.compile("".join("(?i:%s)" % p if re.fullmatch(r"%[0-9A-Fa-f]{2}", p) else re.escape(p)     # %c3 == %C3
                                    for p in re.split(r"(%[0-9A-Fa-f]{2})", stem))) if "%" in stem else None
            index[(ext, spelling[-len(ext) - 1:-len(ext)] if ext else spelling[-1:])].append((stem, a["id"], rx))
    if not exts:
        return users
    hit = re.compile("(?:%s)(?![\\w-])" % "|".join(re.escape(e) for e in sorted(exts, key=len, reverse=True)))
    for f in files:
        text, found = f["text"], set()
        for m in hit.finditer(text):
            pos = m.start()
            for stem, aid, rx in index.get((m.group(), text[pos - 1:pos]), ()):
                start = pos - len(stem)
                if start >= 0 and aid not in found and (rx.match(text, start) if rx else text.startswith(stem, start)) \
                        and (start == 0 or not re.match(r"[\w.+-]", text[start - 1])):
                    found.add(aid)
        for aid in sorted(found):
            users[aid].append(f["id"])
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


def write_map(cfg, files, assets, symbols, imports, manifests, frel, arel, asset_users, ambiguous=0):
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
            "- counts: %d folders, %d files, %d assets, %d symbols" % (len(folders), len(files), len(assets), len(symbols))]
    if ambiguous:
        out.append("- calls: %d ambiguous names not linked (defined in >%d files)" % (ambiguous, MAX_AMBIGUOUS))
    out += ["- legend: D folder, F file, A asset, S symbol, M manifest dependency, I import, R relevance; "
            "? after a number = uncertain (verify in source); dup = name defined more than once", ""]

    if cfg["skipped"]:
        more = len(cfg["skipped"]) - 20
        out.insert(-2, "- skipped folders (not mapped): " + ", ".join(cfg["skipped"][:20])
                   + (" +%d more" % more if more > 0 else ""))

    if cfg["skipped_files"]:
        more = len(cfg["skipped_files"]) - 20
        out.insert(-2, "- skipped files (not mapped): " + ", ".join(cfg["skipped_files"][:20])
                   + (" +%d more" % more if more > 0 else ""))

    def section(title, rows):
        out.extend(["## " + title, "```"] + (rows or ["(none)"]) + ["```", ""])

    section("Folders", ["D%d %s %s" % (n, _q(d + "/") if d else "./",
                                       ",".join(p for p in (_ranges("F", folders[d]["F"]), _ranges("A", folders[d]["A"])) if p))
                        for n, d in enumerate(sorted(folders), 1)])
    section("Files", ["F%d %s lines=%d%s" % (f["id"], _q(f["rel"]), f["n"], " lang=" + f["lang"] if f["lang"] else "")
                      for f in files])
    section("Assets", ["A%d %s%s used_by=%s" % (a["id"], _q(a["rel"]), " " + a["dims"] if a["dims"] else "",
                                               _ranges("F", asset_users[a["id"]]) or "none") for a in assets])
    section("Manifest dependencies", ["M F%d %s %s%s" % (m["fid"], m["name"], m["constraint"] or "*",
                                                        " " + m["scope"] if m["scope"] else "") for m in manifests])
    rows = []
    for s in symbols:
        parts = ["S%d" % s["id"], s["name"], s["kind"],
                 "F%d:%d-%d%s" % (s["fid"], s["start"], s["end"], "?" if s["fuzzy"] else ""), "`%s`" % s["sig"]]
        if s["entry"]:
            parts.append("entry")
        if s["dup"]:
            parts.append("dup")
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
    extra = {}
    imports = build_imports(files, extra)
    ambiguous = find_calls(symbols, imports, extra)
    manifests = read_manifests(files)
    asset_users = find_asset_users(files, assets)
    frel, arel = compute_relevance(files, assets, symbols, imports, asset_users)
    write_map(cfg, files, assets, symbols, imports, manifests, frel, arel, asset_users, ambiguous)
    print("Wrote %s (%d files, %d assets, %d symbols)" % (cfg["out"], len(files), len(assets), len(symbols)))


if __name__ == "__main__":
    main()
