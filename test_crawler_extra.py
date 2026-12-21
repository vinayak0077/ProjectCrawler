"""Extra regression tests for project_crawler.py.
Run:  python test_crawler_extra.py [path/to/project_crawler.py]     (needs test_crawler.py beside it)
"""
import os, re, shutil, subprocess, sys, tempfile, textwrap

from test_crawler import parse

HERE = os.path.dirname(os.path.abspath(__file__))
CRAWLER = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "project_crawler.py"))
RESULTS = []


def crawl(name, src):
    """-> ({symbol: [(start, end), ...]}, {"a>b": certain})"""
    root = tempfile.mkdtemp(prefix="extra_")
    try:
        with open(os.path.join(root, name), "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(src).lstrip("\n"))
        subprocess.run([sys.executable, CRAWLER, root], check=True, capture_output=True, timeout=60)
        with open(os.path.join(root, "PROJECT_MAP.md"), encoding="utf-8") as fh:
            md = fh.read()
    finally:
        shutil.rmtree(root)
    sec, _, syms, _ = parse(md)
    ranges, edges = {}, {}
    for s in syms.values():
        ranges.setdefault(s["name"], []).append((s["start"], s["end"]))
    for row in sec["Symbols"]:
        sid = int(row.split()[0][1:])
        tail = row.rsplit("`", 1)[1]
        for part in tail.split(" calls=")[1].split()[0].split(",") if " calls=" in tail else []:
            dst = syms[int(part.strip("?")[1:])]["name"]
            edges[syms[sid]["name"] + ">" + dst] = not part.endswith("?")
    return ranges, edges


def check(label, ok, got=""):
    RESULTS.append((label, bool(ok), got))


# ------------------------------------------------------------------ 1. Haskell
HS_LIB = '''
helper :: Int -> Int
helper n = n
size :: Int -> Int
size n = n
step :: Int -> Int
step n = n
'''


def hs(body):
    return crawl("A.hs", textwrap.dedent(HS_LIB) + textwrap.dedent(body))[1]


def test_haskell():
    e = hs('''
    run :: Int -> Int
    run x = helper (size x)
      where y = step x
    ''')
    check("hs: real calls stay certain", all(e.get("run>" + n) for n in ("helper", "size", "step")), e)
    for label, body in (
        ("argument", "run :: Int -> Int\nrun size = size + 1\n"),
        ("argument before paren", "run :: Int -> Int\nrun size = id size (1)\n"),
        ("tuple pattern", "run :: (Int, Int) -> Int\nrun (size, b) = size + b\n"),
        ("record pattern", "run :: R -> Int\nrun R{f = size} = size\n"),
        ("guards", "run :: Int -> Int\nrun size\n  | size > 0 = size\n  | otherwise = 0\n"),
        ("let", "run :: Int -> Int\nrun x =\n  let size = x\n  in size + 1\n"),
        ("let block", "run :: Int -> Int\nrun x =\n  let a = x\n      size = a\n  in size\n"),
        ("let function", "run :: Int -> Int\nrun x = let size a = a in size x\n"),
        ("where", "run :: Int -> Int\nrun x = size\n  where\n    size = x\n"),
        ("where argument", "run :: Int -> Int\nrun x = go x\n  where go size = size\n"),
        ("lambda", "run :: [Int] -> [Int]\nrun xs = map (\\size -> size + 1) xs\n"),
        ("case", "run :: Maybe Int -> Int\nrun m = case m of\n  Just size -> size\n  Nothing -> 0\n"),
        ("case one line", "run :: Maybe Int -> Int\nrun m = case m of Just size -> size\n"),
        ("do bind", "run :: IO ()\nrun = do\n  size <- readLn\n  print size\n"),
        ("comprehension", "run :: [Int] -> [Int]\nrun xs = [ y | size <- xs, let y = size ]\n"),
        ("type variable", "run :: size -> size\nrun x = x\n"),
    ):
        e = hs(body)
        check("hs: no link from local " + label, "run>size" not in e, e)
    e = hs("run :: Int -> Int\nrun 0 = size 1\nrun size = size\n")
    check("hs: other clause still links", e.get("run>size") is True, e)
    e = hs("run :: [Int] -> Int\nrun xs = size 1 + sum (map (\\size -> size) xs)\n")
    check("hs: use before inner binder is '?'", e.get("run>size") is False, e)


# ------------------------------------------------------------------ 2. Java
def test_java():
    r, e = crawl("A.java", '''
    class A {
        A() {
            helper();
        }
        @Inject public A(Dep d) {}
        A(int a,
          int b)
            throws Exception
        {
        }
        @Test(timeout = 10) void timed() {
        }
        @A @B({"x", "y"}) String two() { return null; }
        void helper() { new A(); }
    }
    @Entity(name = "r") record R(int a) {
        R {
        }
    }
    enum E {
        ONE(1) {
            int val() { return 1; }
        };
        E(int a) {}
    }
    ''')
    check("java: constructors without modifiers (and with)", r["A"] == [(1, 15), (2, 4), (5, 5), (6, 10)], r.get("A"))
    check("java: compact record and enum constructors",
          r["R"] == [(16, 19), (17, 18)] and r["E"] == [(20, 25), (24, 24)], r)
    check("java: annotations with arguments", r.get("timed") == [(11, 12)] and r.get("two") == [(13, 13)], r)
    check("java: constructor body calls are recorded", e.get("A>helper") is True, e)
    check("java: new A() still links certainly", e.get("helper>A") is True, e)
    r, _ = crawl("A.java", '''
    class A {
        A self =
            A(1);
        static A of(int x) {
            do spin(); while (x > 0);
            A(x);
            if (x > 0) {
                A(x);
            }
            Object o = new A() {
                A(int y) {}
            };
            Collections.<String>emptyList();
            String s = (String) o;
            list.forEach(v -> {
                handle(v);
            });
            label:
            for (;;) break label;
            var q = switch (x) {
                case 1 -> pick(1);
                default -> {
                    yield pick(2);
                }
            };
            stream()
                .map(v -> pick(v))
                .collect(toList());
            return x > 0
                ? pick(1)
                : pick(2);
        }
    }
    enum E {
        ONE(1) {
        },
        TWO(2);
    }
    ''')
    check("java: no false symbols from statements", sorted(r) == ["A", "E", "of"] and r["A"] == [(1, 33)], r)


# ------------------------------------------------------------------ 3. Kotlin / Scala "= expr"
def ranges_are(label, ext, src, want):
    r, _ = crawl("A" + ext, src)
    got = {n: v[0] for n, v in r.items() if n in want}
    check(label, got == want, got)


def test_expression_bodies():
    ranges_are("kt: operator and '.' continuation lines", ".kt", '''
    fun a(x: Int) = x
    + 1
    fun b(xs: List<Int>) = xs
    .map { it }
    ?.sum()
    ?: 0
    fun c() = 1
    ''', {"a": (1, 2), "b": (3, 6), "c": (7, 7)})
    ranges_are("kt: '=' at end of line, body below", ".kt", '''
    object O {
        fun a(): Int =
        compute()
        fun b() =

            2
    }
    ''', {"a": (2, 3), "b": (4, 6), "O": (1, 7)})
    ranges_are("kt: multi-line argument lists", ".kt", '''
    fun a(
        x: Int = 1,
        y: Int,
    ) = listOf(
        x,
        y,
    )
    fun b() = 2
    ''', {"a": (1, 7), "b": (8, 8)})
    ranges_are("kt: lambdas, if/else braces, chains after '}'", ".kt", '''
    fun a(xs: List<Int>) = xs.map { x ->
        x + 1
    }
        .filter {
            it > 0
        }
    fun b(f: Boolean) = if (f) {
        1
    } else {
        2
    }
    fun c() = run {
        3
    }
    ''', {"a": (1, 6), "b": (7, 11), "c": (12, 14)})
    ranges_are("kt: annotations and properties stay outside", ".kt", '''
    class A {
        fun a() = 1
        @Deprecated("x")
        fun b() = 2
        val p = 3
        private var q: Int = 4
        @JvmStatic
        fun c() = 3

        // trailing note
    }
    fun last() = 1
    ''', {"a": (2, 2), "b": (4, 4), "c": (8, 8), "A": (1, 11), "last": (12, 12)})
    ranges_are("kt: long chain is not cut off", ".kt",
               "fun a() = x\n" + "    .y()\n" * 20 + "fun b() = 1\n", {"a": (1, 21), "b": (22, 22)})
    ranges_are("scala: continuation, match, end-of-line '='", ".scala", '''
    object O {
      def a(x: Int) =
        x match {
          case 1 => 2
        }
      def b(xs: List[Int]) = xs
        .map { x => x }
        .sum
      val p = 1
      def c = p
      && true
      @inline
      def d = 4
    }
    ''', {"a": (2, 5), "b": (6, 8), "c": (10, 11), "d": (13, 13), "O": (1, 14)})
    ranges_are("kt: block bodies are unchanged", ".kt", '''
    fun a(): Int
    {
        val x = 1
        return x
    }
    fun b() {
        val y = 2
    }
    val z = 3
    ''', {"a": (1, 5), "b": (6, 8)})


# ------------------------------------------------------------------ 4. Bodyless declarations
def test_bodyless():
    ranges_are("swift: protocol requirement stops before a property", ".swift", '''
    protocol P {
        func a()
        func b(x: Int) -> Int
        var v: Int { get }
        func c()
    }
    ''', {"a": (2, 2), "b": (3, 3), "c": (5, 5), "P": (1, 6)})
    ranges_are("swift: split signatures keep their body", ".swift", '''
    class C {
        func g(
            a: Int
        )
        async throws
        -> Int
        {
            return 1
        }
        func h()
        {
        }
    }
    ''', {"g": (2, 9), "h": (10, 12), "C": (1, 13)})
    ranges_are("kt: abstract members and a bodied one after", ".kt", '''
    abstract class K {
        abstract fun e(): Int?
        private val z = 1
        abstract fun f()
        val w = 2
        fun g(a: Int)
            : Int
        {
            return a
        }
    }
    ''', {"e": (2, 2), "f": (4, 4), "g": (6, 10), "K": (1, 11)})
    ranges_are("ts: object / array return types keep the body", ".ts", '''
    class K {
      g(): { x: number; y: number } {
        return { x: 1, y: 2 }
      }
      h(): null | { x: number } {
        return null
      }
    }
    function f(a: string): void
    function f(a: any) {
    }
    ''', {"g": (2, 4), "h": (5, 7), "K": (1, 8)})
    r, _ = crawl("a.ts", "export function f(a: string): void\nexport function f(a: any) {\n}\n")
    check("ts: overload signature is one line", r["f"] == [(1, 1), (2, 3)], r)
    ranges_are("rust: '[T; N]' is not the end of a bodied fn", ".rs", '''
    fn a() -> [u8; 4] {
        [0; 4]
    }
    fn b(x: [u8; 4]) -> [u8; 4]
    {
        x
    }
    ''', {"a": (1, 3), "b": (4, 7)})
    ranges_are("rust: bodyless trait methods with '[T; N]'", ".rs", '''
    trait T {
        fn a(&self) -> [u8; 4];
        fn b(&self)
        where
            Self: Sized;
        fn c(&self) {
        }
    }
    ''', {"a": (2, 2), "b": (3, 5), "c": (6, 7), "T": (1, 8)})
    for ext, src, want in (
        (".java", "interface I {\n    void a();\n    default int b() {\n        return 1;\n    }\n}\n",
         {"a": (2, 2), "b": (3, 5), "I": (1, 6)}),
        (".cs", "public abstract class K\n{\n    public abstract int E();\n    public void G()\n    {\n    }\n}\n",
         {"E": (3, 3), "G": (4, 6), "K": (1, 7)}),
        (".scala", "trait T {\n  def a: Int\n  val v: Int\n  def b(x: Int): Int\n}\n",
         {"a": (2, 2), "b": (4, 4), "T": (1, 5)}),
        (".dart", "abstract class I {\n  void a();\n  int b() {\n    return 1;\n  }\n}\n",
         {"b": (3, 5), "I": (1, 6)}),
    ):
        ranges_are("bodyless vs bodied " + ext, ext, src, want)


# ------------------------------------------------------------------ 5. Shell and Objective-C calls
SH_LIB = "".join(n + "() { :; }\n" for n in "build deploy-all log check clean".split())


def sh(body):
    e = crawl("a.sh", SH_LIB + "run() {\n" + body + "\n}\n")[1]
    return {k[4:]: v for k, v in e.items() if k.startswith("run>")}


def test_shell():
    for body, want in (
        ('case "$1" in\n  build) log ;;\n  (clean|check) deploy-all ;;\nesac', {"log", "deploy-all"}),
        ('if ! check; then log; fi', {"check", "log"}),
        ('if build; then :; elif ! check; then :; fi', {"build", "check"}),
        ('check | log |& build', {"check", "log", "build"}),
        ('a="$(build)"; b=`check`; echo "at `log`"', {"build", "check", "log"}),
        ('X=1 build && Y=$(log) deploy-all || time check', {"build", "log", "deploy-all", "check"}),
        ('[[ -n $(check) ]] && x=(a $(log)) && cat <(build)', {"check", "log", "build"}),
        ('for f in *; do\n  deploy-all "$f" > log 2>&1 &\ndone', {"deploy-all"}),
    ):
        got = sh(body)
        check("sh: calls in " + repr(body), set(got) == want and all(got.values()), got)
    for body in (
        'local build=1 log; check=2; log+=x; clean[0]=1',
        'read -r build log; unset check; for clean in a; do :; done',
        'echo build log "; check" \\; clean',
        'echo "a\\nbuild\\n"\necho "two\nlog\nlines"',
        '[[ $a == (build|log) ]]; (( check > 1 )); echo $((clean+1)) ${x:-build} $log',
        'x=(build clean)\ny=(\n  log\n)',
        'echo one \\\n  build \\\n  log',
        'case $1 in\n  build|log)\n    :\n    ;;\n  check) :;;\nesac',
        './build; build.sh; my-build; deploy; sudo clean; command log',
    ):
        got = sh(body)
        check("sh: no call in " + repr(body), not got, got)
    got = sh("trap clean EXIT; trap 'log; exit' INT")
    check("sh: trap handlers are '?'", got == {"clean": False, "log": False}, got)


def test_embedded_awk():
    lib = "awk '\n  function yn(x) { return x }\n"
    e = crawl("a.sh", lib + "  function run() { return yn(1) }\n'\n")[1]
    check("sh: calls between embedded awk functions", e.get("run>yn") is True, e)
    e = crawl("a.sh", "yn() { :; }\nfunction run() {\n  echo 'yn(1)'\n}\n")[1]
    check("sh: a shell function() is not read as awk", "run>yn" not in e, e)


OC_LIB = "@implementation V\n" + "".join("- (void)%s {\n}\n" % n for n in
                                         "alloc init setup load render count value done add item".split())


def oc(body):
    e = crawl("a.m", OC_LIB + "- (void)run {\n" + body + "\n}\n@end\n")[1]
    return {k[4:]: v for k, v in e.items() if k.startswith("run>")}


def test_objc():
    for body, want in (
        ("[[Foo alloc] init]; [[Foo alloc]init];", {"alloc": False, "init": False}),
        ("[@[a] count];", {"count": False}),
        ("[self setup]; [[self load] render];", {"setup": True, "load": True, "render": False}),
        ("[self.view setup]; [(Foo *)x load]; [make() render]; [items[0] count];",
         {"setup": False, "load": False, "render": False, "count": False}),
        ("ASSERT([self load]); id a = @[ [self item] ]; x = (id)[self value];",
         {"load": True, "item": True, "value": True}),
        ("[UIView animate:1 block:^{ [self render]; } completion:^(BOOL ok) { [self done]; }];",
         {"render": True, "done": True}),
        ("[self add:[self item]\\n      value:1];", {"add": True, "item": True}),
    ):
        got = oc(body.replace("\\n", "\n"))
        check("objc: calls in " + body, got == want, got)
    for body in (
        "[self run:[self zz] value:2 count:3];",
        "NSArray *a = @[ item, value ]; NSArray *b = @[(id) count];",
        "x = a[count]; x = a[(int) count]; int y[load]; x = a[i ? done : value];",
        'LOG(@"[self render]"); // [self load]',
        "MyType item = {0}; typedef void (^B)(int value);",
    ):
        got = oc(body)
        check("objc: no call in " + body, not got, got)


# ------------------------------------------------------------------ call resolution across files
def tree(files):
    """-> (edges, md); edges = {"src_file:src>dst_file:dst": certain}"""
    root = tempfile.mkdtemp(prefix="extra_")
    try:
        for rel, src in files.items():
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(textwrap.dedent(src).lstrip("\n"))
        subprocess.run([sys.executable, CRAWLER, root], check=True, capture_output=True, timeout=60)
        with open(os.path.join(root, "PROJECT_MAP.md"), encoding="utf-8") as fh:
            md = fh.read()
    finally:
        shutil.rmtree(root)
    sec, _, syms, _ = parse(md)
    edges = {}
    for row in sec["Symbols"]:
        sid = int(row.split()[0][1:])
        tail = row.rsplit("`", 1)[1]
        for part in tail.split(" calls=")[1].split()[0].split(",") if " calls=" in tail else []:
            d = syms[int(part.strip("?")[1:])]
            edges["%s:%s>%s:%s" % (syms[sid]["file"], syms[sid]["name"], d["file"], d["name"])] = not part.endswith("?")
    return edges, md


def test_call_resolution():
    py = {"pkg/__init__.py": "from .impl import helper\n", "pkg/impl.py": "def helper():\n    pass\n",
          "other.py": "def helper():\n    pass\n"}
    e, _ = tree(dict(py, **{"main.py": "from pkg import helper\ndef run():\n    helper()\n"}))
    check("calls: py re-export via __init__ resolves", e.get("main.py:run>pkg/impl.py:helper") is True
          and not any(k.endswith("other.py:helper") for k in e), e)
    for label, head, call in (("import pkg", "import pkg", "pkg.helper()"),
                              ("import pkg.impl as m", "import pkg.impl as m", "m.helper()"),
                              ("import pkg.impl", "import pkg.impl", "pkg.impl.helper()"),
                              ("from pkg import impl", "from pkg import impl", "impl.helper()"),
                              ("from pkg import impl as q", "from pkg import impl as q", "q.helper()")):
        e, _ = tree(dict(py, **{"main.py": "%s\ndef run():\n    %s\n" % (head, call)}))
        check("calls: py qualified call, " + label, e.get("main.py:run>pkg/impl.py:helper") is True
              and not any(k.endswith("other.py:helper") for k in e), e)
    e, _ = tree(dict(py, **{"main.py": "import pkg\ndef run():\n    pkg.nothere()\n    obj.helper()\n"}))
    check("calls: py unknown receiver stays uncertain, module miss is not linked",
          not any(v for v in e.values()) and not any(k.endswith("nothere") for k in e), e)

    ts = {"lib/index.ts": "export { foo } from './foo'\nexport * from './bar'\n",
          "lib/foo.ts": "export function foo() {}\n", "lib/bar.ts": "export function bar() {}\n",
          "other.ts": "export function foo() {}\nexport function bar() {}\n"}
    e, _ = tree(dict(ts, **{"main.ts": "import { foo, bar } from './lib'\nexport function run() { foo(); bar() }\n"}))
    check("calls: ts export-from re-export resolves",
          e.get("main.ts:run>lib/foo.ts:foo") is True and e.get("main.ts:run>lib/bar.ts:bar") is True
          and not any(k.endswith("other.ts:foo") or k.endswith("other.ts:bar") for k in e), e)
    for label, head, call in (("namespace import", "import * as ns from './lib/foo'", "ns.foo()"),
                              ("barrel namespace", "import * as ns from './lib'", "ns.foo()"),
                              ("default alias", "import ns from './lib/foo'", "ns.foo()"),
                              ("require", "const ns = require('./lib/foo')", "ns.foo()")):
        e, _ = tree(dict(ts, **{"main.ts": "%s\nexport function run() { %s }\n" % (head, call)}))
        check("calls: ts qualified call, " + label, e.get("main.ts:run>lib/foo.ts:foo") is True
              and not any(k.endswith("other.ts:foo") for k in e), e)

    rs = {"util.rs": "pub fn go() {}\n", "other.rs": "pub fn go() {}\n"}
    e, _ = tree(dict(rs, **{"main.rs": "mod util;\nuse crate::util;\nfn main() {\n    util::go();\n}\n"}))
    check("calls: rust Module::name() through the module", e.get("main.rs:main>util.rs:go") is True
          and not any(k.endswith("other.rs:go") for k in e), e)
    e, _ = tree(dict(rs, **{"main.rs": "mod util;\nuse crate::util as u;\nfn main() {\n    u::go();\n}\n"}))
    check("calls: rust alias::name()", e.get("main.rs:main>util.rs:go") is True
          and not any(k.endswith("other.rs:go") for k in e), e)

    many = {"d%d.py" % i: "def dup():\n    pass\n" for i in range(9)}
    e, md = tree(dict(many, **{"caller.py": "def run():\n    dup()\n"}))
    note = "- calls: 1 ambiguous names not linked (defined in >8 files)"
    check("calls: header note for names over the cap", note in md.split("\n") and not any("caller.py:run" in k for k in e), md[:400])
    e, md = tree({"a.py": "def f():\n    pass\n", "b.py": "from a import f\ndef g():\n    f()\n"})
    check("calls: no header note when nothing was dropped", "ambiguous names" not in md, md[:400])


# ------------------------------------------------------------------ C/C++ type declarations
def test_cpp_types():
    r = crawl("a.cpp", """
        enum class Color : int {
          Red,
        };
        enum struct Shape {
          Sq,
        };
        struct Foo final {
          int x;
        };
        class Bar : public Base {
          int y;
        };
        class Baz final : public Base, private Other {
        };
        struct Fin final : Base {
        };
        enum class Brace
        {
          A,
        };
        struct Allman final
        {
        };
        enum class Fwd;
        class Fwd2;
    """)[0]
    for name, span in (("Color", (1, 3)), ("Shape", (4, 6)), ("Foo", (7, 9)), ("Bar", (10, 12)), ("Baz", (13, 14)),
                       ("Fin", (15, 16)), ("Brace", (17, 20)), ("Allman", (21, 23))):
        check("c++: %s is one symbol at %s" % (name, span), r.get(name) == [span], r.get(name))
    check("c++: enum class/struct never yields a symbol called class/struct",
          "class" not in r and "struct" not in r and "enum" not in r, sorted(r))
    check("c++: forward declarations are not symbols", "Fwd" not in r and "Fwd2" not in r, sorted(r))
    r = crawl("a.h", "namespace n {\n  enum class In : unsigned char { A, B };\n  struct S final {\n  };\n}\n")[0]
    check("c++: indented one-line enum class and struct final", r.get("In") == [(2, 2)] and r.get("S") == [(3, 4)], r)
    r = crawl("a.c", "enum Mode {\n  A,\n};\nstruct P {\n  int x;\n};\n")[0]
    check("c: plain enum and struct unchanged", r.get("Mode") == [(1, 3)] and r.get("P") == [(4, 6)], r)


# ------------------------------------------------------------------ Julia
def load_crawler():
    import importlib.util
    spec = importlib.util.spec_from_file_location("project_crawler_under_test", CRAWLER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_julia():
    r = crawl("a.jl", """
        #= top #= nested
        function fake()
        end
        =# still comment function fake2() end =#
        function real(A)
            B = A'
            C = x'*y'
            return B
        end
        #= "unterminated quote =# function ghost() end
        function after()
            z = A''
        end
        #= one #= two #= three =# =# =#
        function last()
        end
        #= never closed #= nested
        function swallowed()
        end
    """)[0]
    check("julia: nested #= =# comments hide declarations", sorted(r) == ["after", "last", "real"], sorted(r))
    check("julia: ranges around nested comments", r.get("real") == [(5, 9)] and r.get("after") == [(11, 13)]
          and r.get("last") == [(15, 16)], r)
    jl = load_crawler().strip_source
    for src, want in (("x = A'*B' + 'c'", "x = A'*B' + ' '"),
                      ("y = x'*y' # it's", "y = x'*y' " + " " * 6),
                      ("z = [1 2]' * f(x)' * A''", "z = [1 2]' * f(x)' * A''"),
                      ("s = \"a'b\"; t = v'", "s = \"   \"; t = v'"),
                      ("c = '\\n'; d = '\\u00e9'; e = '\\''", "c = '  '; d = '      '; e = '  '")):
        got = jl(src, "Julia")
        check("julia: strip %r" % src, got == want, got)
    src = "a = 1 #= x #= y =# z =# b = 2\n"
    check("julia: code after a nested comment survives", jl(src, "Julia") == "a = 1 " + " " * 17 + " b = 2\n", jl(src, "Julia"))


# ------------------------------------------------------------------ C# raw interpolated strings
def test_csharp_raw_interpolated():
    src = '''
        class A {
            public void Helper() { }
            public string Other(string s) { return s; }
            public string Run() {
                var a = $"""
                    { "json": {Helper2("}")} }
                    """;
                var b = $$"""
                    {"k": {{Other("""inner } {""")}}, "t": "{x}" }
                    """;
                var c = $"""plain {Helper()} text""";
                return a + b + c;
            }
            public void Helper2(string s) { }
            public void After() { }
        }
    '''
    r, e = crawl("A.cs", src)
    check("c#: raw interpolated strings keep the method ranges", r.get("Run") == [(4, 13)] and r.get("Helper2") == [(14, 14)]
          and r.get("After") == [(15, 15)], r)
    check("c#: calls inside raw interpolation holes are seen",
          e.get("Run>Helper2") is not None and e.get("Run>Other") is not None and e.get("Run>Helper") is not None, e)
    r, e = crawl("B.cs", '''
        class B {
            public void Fake() { }
            public string Run() {
                return $$"""
                    text Fake() {{ not a hole }} still text
                    {{{Real()}}} and {{Fake}} {Fake()}
                    """;
            }
            public void Real() { }
        }
    ''')
    check("c#: $$ strings: single braces are text, doubled are holes", e.get("Run>Real") is not None
          and "Run>Fake" not in e and r.get("Real") == [(9, 9)], (r, e))
    r, e = crawl("C.cs", 'class C {\n    public void F() {\n        var s = $"""unterminated {G(\n    }\n    public void G() { }\n}\n')
    check("c#: unterminated raw interpolation does not crash", "F" in r, r)
    c = load_crawler().strip_source
    got = c('var a = $"x {F("y")} z"; var b = """r {not} code""";', "C#")
    check("c#: non-raw interpolation and plain raw strings keep their behaviour",
          got == 'var a = $"  {F(" ")}  "; var b = """            """;', got)


# ------------------------------------------------------------------ Cargo manifests
def manifest(name, text):
    md = tree({name: text})[1]
    rows, on = {}, False
    for line in md.split("\n"):
        if line.startswith("## "):
            on = line == "## Manifest dependencies"
        elif on and line.startswith("M "):
            parts = line.split()
            rows[parts[2]] = (parts[3], parts[4] if len(parts) > 4 else "")
    return rows


def test_cargo():
    got = manifest("Cargo.toml", '''
        [package]
        name = "x"
        version = "0.1.0"

        [dependencies]
        tokio = { version = "1", features = ["full"] }
        anyhow = "1.0"   # trailing comment
        log.version = "0.4"
        log.features = ["std"]
        multi = {
            version = "2",
            features = [
                "a",
            ],
        }
        local = { path = "../local" }

        [dev-dependencies]
        criterion = "0.5"

        [build-dependencies]
        cc = "1.0"
        [build-dependencies.pkg-config]
        version = "0.3"

        [workspace.dependencies]
        shared = "3"
        [workspace.dependencies.big]
        version = "9"
        features = ["x"]

        [target.'cfg(unix)'.dependencies]
        libc = "0.2"
        [target.'cfg(windows)'.dev-dependencies]
        winapi = { version = "0.3", features = ["a"] }
        [target.'cfg(target_os = "linux")'.build-dependencies]
        pkg = "1"
        [target.x86_64-pc-windows-gnu.dependencies.winreg]
        version = "0.10"
        [target."cfg(unix)".dependencies]
        nix = "0.26"

        [features]
        default = ["x"]
        version = "not a dep"
    ''')
    for name, want in (("tokio", ("1", "")), ("anyhow", ("1.0", "")), ("log", ("0.4", "")), ("multi", ("2", "")),
                       ("local", ("*", "")), ("criterion", ("0.5", "dev")), ("cc", ("1.0", "build")),
                       ("pkg-config", ("0.3", "build")), ("shared", ("3", "workspace")), ("big", ("9", "workspace")),
                       ("libc", ("0.2", "")), ("winapi", ("0.3", "dev")), ("pkg", ("1", "build")),
                       ("winreg", ("0.10", "")), ("nix", ("0.26", ""))):
        check("cargo: %s -> %s" % (name, want), got.get(name) == want, got.get(name))
    check("cargo: nothing else is read as a dependency", set(got) == {"tokio", "anyhow", "log", "multi", "local", "criterion",
          "cc", "pkg-config", "shared", "big", "libc", "winapi", "pkg", "winreg", "nix"}, sorted(got))
    got = manifest("Cargo.toml", "[dependencies]\nserde = { version = \"1\" }\n[dependencies.rand]\nversion = \"0.8\"\n")
    check("cargo: inline-table and [dependencies.name] versions are extracted", got == {"serde": ("1", ""), "rand": ("0.8", "")}, got)


# ------------------------------------------------------------------ asset references
def asset_use(names, html, ext="html"):
    """-> {asset name: True if some file refers to it}"""
    import json as _json
    root = tempfile.mkdtemp(prefix="extra_")
    try:
        for n in names:
            path = os.path.join(root, "img", n)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"\x89PNG")
        with open(os.path.join(root, "page." + ext), "w", encoding="utf-8") as fh:
            fh.write(html)
        subprocess.run([sys.executable, CRAWLER, root], check=True, capture_output=True, timeout=60)
        with open(os.path.join(root, "PROJECT_MAP.md"), encoding="utf-8") as fh:
            md = fh.read()
    finally:
        shutil.rmtree(root)
    out, on = {}, False
    for line in md.split("\n"):
        if line.startswith("## "):
            on = line == "## Assets"
        elif on and line.startswith("A"):
            m = re.match(r'A\d+ ("(?:[^"\\]|\\.)*"|\S+)', line)
            path = _json.loads(m.group(1)) if m.group(1).startswith('"') else m.group(1)
            out[path.split("/")[-1]] = "used_by=none" not in line
    return out


def test_assets():
    names = ["ph oto.png", "café.png", "a b+c.png", "100%.png", "plain.png", "photo.png"]
    for label, ref, name in (
        ("%20", "img/ph%20oto.png", "ph oto.png"),
        ("+ as space", "img/ph+oto.png", "ph oto.png"),
        ("upper-case hex", "img/caf%C3%A9.png", "café.png"),
        ("lower-case hex", "img/caf%c3%a9.png", "café.png"),
        ("mixed-case hex", "img/caf%c3%A9.png", "café.png"),
        ("+ and hex", "img/a+b%2Bc.png", "a b+c.png"),
        ("%20 and a literal %2B", "img/a%20b%2bc.png", "a b+c.png"),
        ("raw non-ASCII with +", "img/a+b%2bc.png", "a b+c.png"),
        ("percent sign", "img/100%25.png", "100%.png"),
        ("raw name", "img/café.png", "café.png"),
    ):
        got = asset_use(names, '<img src="%s">' % ref)
        others = [n for n, used in got.items() if used and n != name]
        # "photo.png" is a suffix of "ph oto.png"? no: only the named asset may be marked
        check("assets: %s (%s)" % (label, ref), got.get(name) is True and not others, got)
    got = asset_use(names, '<img src="img/my+photo.png"><img src="x%20plain.png">')
    check("assets: a longer name ending in an asset's name is not a use of it", not got["photo.png"] and not got["plain.png"], got)
    got = asset_use(names, '<img src="img/caf%c4%a9.png">')
    check("assets: different bytes are not a match", not got["café.png"], got)
    got = asset_use(names, 'url(img/plain.png) and "img/photo.png"', "css")
    check("assets: plain references unchanged", got["plain.png"] and got["photo.png"] and not got["café.png"], got)


# ------------------------------------------------------------------ slow inputs
def test_timing():
    for label, name, src in (
        ("100k blank lines, shell", "a.sh", "\n" * 100000),
        ("100k blank lines, C", "a.c", "\n" * 100000),
        ("3000 unclosed shell functions", "a.sh", "function f() {\n" * 3000),
        ("haskell 2500 x 390 chars", "A.hs", (("f x = " + "g x + " * 64)[:390] + "\n") * 2500),
        ("haskell 2500 x 390, space-padded", "A.hs", "run :: Int\nrun = 1\n" + (" " * 389 + "g\n") * 2500),
    ):
        root = tempfile.mkdtemp(prefix="extra_")
        try:
            with open(os.path.join(root, name), "w", encoding="utf-8") as fh:
                fh.write(src)
            p = subprocess.run([sys.executable, CRAWLER, root], capture_output=True, timeout=10)
            check("timing: " + label, p.returncode == 0, p.stderr[-300:])
        except subprocess.TimeoutExpired:
            check("timing: " + label, False, "over 10 s")
        finally:
            shutil.rmtree(root)


# ------------------------------------------------------------------ Python 3.8: no ast.unparse
def test_py_signatures():
    md = tree({"a.py": "def g(a: Dict[str, int], b: 'x' = 1, c: Tuple[int, ...] = (), d: a.b.C = None) -> Tuple[int]:\n"
                       "    pass\nclass B(a.Base, Generic[T], Mixin(1)):\n    pass\n"})[1]
    check("py: annotations in signatures (also on 3.8)",
          "`def g(a: Dict[str, int], b: 'x', c: Tuple[int, ...], d: a.b.C) -> Tuple[int]`" in md, md[-600:])
    check("py: base classes in signatures (also on 3.8)", "`class B(a.Base, Generic[T], Mixin(1))`" in md, md[-600:])


# ------------------------------------------------------------------ `end` / depth block ends
def test_keyword_blocks():
    r, _ = crawl("a.rb", """
        class A
          def a
            if x
              y
            end
          end
          def b; 1; end
          def c(x)
            x
          end
        end
        def top
          1
        """)
    check("ruby: ends at the matching indentation, unclosed one stays '?'",
          r.get("A") == [(1, 11)] and r.get("a") == [(2, 6)] and r.get("b") == [(7, 7)] and r.get("c") == [(8, 10)], r)
    r, _ = crawl("a.lua", "function a()\n  local function b()\n  end\nend\nfunction c()\n  x = 1\n")
    check("lua: nested and unclosed functions", r.get("a") == [(1, 4)] and r.get("b") == [(2, 3)], r)
    r, _ = crawl("a.jl", """
        module M
        function f(x)
            for i in 1:3
                y = a[end]
            end
            if x
            end
        end
        struct S
            a::Int
        end
        function g()
        end
        end
        function lost()
            while true
        """)
    check("julia: matching `end`, a[end] ignored, unclosed stays open",
          r.get("M") == [(1, 14)] and r.get("f") == [(2, 8)] and r.get("S") == [(9, 11)] and r.get("g") == [(12, 13)], r)
    check("julia: unclosed declaration falls back to the end of the file", r.get("lost") == [(15, 16)], r)


# ------------------------------------------------------------------ same name defined over and over
def test_same_name_cap():
    for n, linked in ((8, True), (9, False)):
        e, md = tree({"a.py": "def dup():\n    pass\n" * n + "def run():\n    dup()\n"})
        got = [k for k in e if k.startswith("a.py:run>")]
        check("calls: %d same-file definitions of one name %s" % (n, "are linked" if linked else "are not linked"),
              bool(got) == linked, got)
        if not linked:
            check("calls: ... and the header says so", "1 ambiguous names not linked" in md, md[:300])
    e, md = tree({"a.js": "function f(x) { return f(1) }\n" * 3000})
    check("calls: 3000 same-named functions do not blow up the map", len(md) < 2_000_000, len(md))


# ------------------------------------------------------------------ more slow inputs (each run must stay under 10 s)
def run_timed(label, name, src, limit=10):
    import time
    root = tempfile.mkdtemp(prefix="extra_")
    try:
        with open(os.path.join(root, name), "w", encoding="utf-8", newline="") as fh:
            fh.write(src)
        t = time.time()
        p = subprocess.run([sys.executable, CRAWLER, root], capture_output=True, timeout=limit)
        check("timing: " + label, p.returncode == 0, p.stderr[-300:])
    except subprocess.TimeoutExpired:
        check("timing: " + label, False, "over %d s" % limit)
    finally:
        shutil.rmtree(root)


def test_timing_more():
    n = 4000
    for lang, name, decl, tail in (
        ("julia", "a.jl", "function f(x)\n", ""), ("lua", "a.lua", "function f(x)\n", ""),
        ("ruby", "a.rb", "def f(x)\n", ""), ("elixir", "a.ex", "def f(x) do\n", ""),
    ):
        run_timed("%d unclosed %s declarations" % (n, lang), name, decl * n)
        run_timed("%d %s declarations, calls inside, one `end` at the bottom" % (n, lang), name,
                  (decl + "  f(1)\n") * (n // 2) + "end\n")
    run_timed("4000 unclosed block comments + shell functions", "a.sh", "/*\nfunction f() {\n" * (n // 2))
    run_timed("4000 unclosed shell openers", "a.sh", "function f() {\n" * n)
    run_timed("4000 lines of one repeated keyword, ruby", "a.rb", "def\n" * n)
    run_timed("3000 same-named js functions that call themselves", "a.js", "function f(x) { return f(1) }\n" * 3000)
    run_timed("3000 same-named ruby methods that call themselves", "a.rb", "def f(x)\n  f(1)\nend\n" * 3000)
    run_timed("2400 ruby lines of ~400 chars, repeated keyword", "a.rb", ("def " * 100 + "\n") * 2400)
    run_timed("2400 julia lines of ~400 chars", "a.jl", ("function f(x) " + "a(b) + " * 55 + "\n") * 2400)
    run_timed("2400 shell lines of ~400 chars", "a.sh", ("function f() { " + "a(b) + " * 55 + "\n") * 2400)
    run_timed("2000 nested js declarations", "a.js", "".join(" " * min(i, 300) + "class C%d {\n" % i for i in range(2000)))
    run_timed("5000 mostly blank lines, julia", "a.jl", "\n" * 5000 + "function f()\n")
    run_timed("5000 unclosed heredocs, shell", "a.sh", "cat <<EOF\n" * 5000)
    run_timed("5000 unclosed strings, js", "a.js", '"abc\n' * 5000)


# ------------------------------------------------------------------ hostile input must never crash
def test_never_crashes():
    import random
    rnd = random.Random(1)
    mod = load_crawler()
    sample = "class C {\n  def f(x) {\n    foo(1)\n  end\n}\nfunction g() {\n}\n" * 10
    variants = {
        "empty": b"", "one_byte": b"{", "truncated": sample.encode()[:97], "open_braces": b"{" * 3000,
        "close_braces": b"}\nend\n" * 1500, "open_parens": b"(" * 5000, "crlf": sample.replace("\n", "\r\n").encode(),
        "cr": sample.replace("\n", "\r").encode(),
        "mixed": "".join(l + rnd.choice(["\n", "\r\n", "\r"]) for l in sample.split("\n")).encode(),
        "bom": b"\xef\xbb\xbf" + sample.encode(), "bom_crlf": b"\xef\xbb\xbf" + sample.replace("\n", "\r\n").encode(),
        "bom_only": b"\xef\xbb\xbf", "nul": sample.encode()[:40] + b"\x00\x01\xff\xfe" * 40 + sample.encode()[40:],
        "binary": bytes(rnd.randrange(256) for _ in range(20000)), "utf16": sample.encode("utf-16"),
        "line_1mb": b"x" * 1000000 + b"\n", "line_1mb_open": b"{" * 1000000, "line_1mb_parens": b"f(" * 400000,
        "line_1mb_quotes": b'"' * 1000000, "line_1mb_backslash": b"\\" * 1000000, "line_1mb_lt": b"<" * 1000000,
        "line_1mb_comment": b"/*" + b"x" * 999000, "line_1mb_decl": b"function f(" + b"a," * 450000 + b"\n",
    }
    root = tempfile.mkdtemp(prefix="extra_")
    try:
        exts = [e for spec in mod.LANGUAGES.values() for e in spec["ext"][:1]]
        for ext in exts:
            for vname, data in variants.items():
                with open(os.path.join(root, "%s_%s%s" % (ext[1:], vname, ext)), "wb") as fh:
                    fh.write(data)
        p = subprocess.run([sys.executable, CRAWLER, root], capture_output=True, timeout=120)
        check("robust: %d hostile files across %d languages, exit code 0" % (len(exts) * len(variants), len(exts)),
              p.returncode == 0 and os.path.exists(os.path.join(root, "PROJECT_MAP.md")), p.stderr[-400:])
        with open(os.path.join(root, "PROJECT_MAP.md"), "rb") as fh:
            raw = fh.read()
        check("robust: map keeps LF-only output and decodes as UTF-8", b"\r" not in raw and raw.decode("utf-8") != "", raw[:80])
    except subprocess.TimeoutExpired:
        check("robust: hostile files finish in 120 s", False, "timeout")
    finally:
        shutil.rmtree(root)


# ------------------------------------------------------------------ determinism: creation / listing order, hash seed
def test_determinism():
    files = {"pkg/__init__.py": "from .b import f\n", "pkg/b.py": "def f():\n    pass\n", "pkg/a.py": "def f():\n    pass\n",
             "main.py": "import os, sys\nfrom pkg import f\ndef main():\n    f()\n", "w/x.js": "import {g} from './y'\nfunction h() { g() }\n",
             "w/y.js": "export function g() {}\n", "w/i.png": "x", "w/j.gif": "x", "w/p.html": '<img src="i.png">',
             "package.json": '{"dependencies": {"b": "1", "a": "2"}}', "node_modules/z.js": "", "A.hs": "f :: Int\nf = g\ng :: Int\ng = f\n"}
    # shuffle what os.walk reports, so the result cannot depend on the filesystem's own order
    shim = ("import os,random,runpy,sys\nreal=os.walk\nrnd=random.Random(int(sys.argv[1]))\n"
            "def walk(*a,**k):\n    for d,ds,fs in real(*a,**k):\n        rnd.shuffle(ds); rnd.shuffle(fs); yield d,ds,fs\n"
            "os.walk=walk\nsys.argv=sys.argv[2:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
    maps = []
    for seed, names in enumerate((sorted(files), sorted(files, reverse=True), list(files))):
        top = tempfile.mkdtemp(prefix="extra_")
        root = os.path.join(top, "proj")
        try:
            for rel in names:
                path = os.path.join(root, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(files[rel])
            for _ in range(2):
                subprocess.run([sys.executable, "-c", shim, str(seed), CRAWLER, root], check=True, capture_output=True,
                               timeout=60, env=dict(os.environ, PYTHONHASHSEED=str(seed + _ * 7)))
                with open(os.path.join(root, "PROJECT_MAP.md"), encoding="utf-8") as fh:
                    maps.append(re.sub(r"(?m)^- generated:.*", "", fh.read()))
        finally:
            shutil.rmtree(top)
    check("determinism: creation order, listing order and hash seed do not matter", len(set(maps)) == 1, len(set(maps)))


# ------------------------------------------------------------------ found on real projects
def test_real_js_ts():
    r, _ = crawl("a.ts", """
        const a = (async () => {
          return 1
        })()
        function run() {
          ky('u', {hooks: {before: [() => {
          }]}})
        }
        const b = (x: number) => new Stream({
          start(c) {
          },
        })
        const c = <T>(v: T) =>
          isObject(v)
            ? v
            : null
        const d = (v: unknown): v is string => (
          typeof v === 'string'
        )
        export type E<T = unknown> = {
          x: T;
        }
        class K {
          #secret(cb: () => void) {
          }
        }
    """)
    want = {"run": (4, 7), "b": (8, 11), "c": (12, 15), "d": (16, 18), "E": (19, 21), "K": (22, 25), "secret": (23, 24)}
    for n, span in want.items():
        check("ts: %s at %s" % (n, span), r.get(n) == [span], r.get(n))
    check("ts: an IIFE value and a call are not functions", "a" not in r and "ky" not in r, sorted(r))
    run_timed("4000 unclosed arrow expressions", "a.js", "const f = (a) => (\n" * 4000)


def test_real_java_c():
    r, _ = crawl("A.java", "class A {\n  @interface Tag {}\n  static Box<String>.In<Long> make() {\n    return null;\n  }\n}\n")
    check("java: @interface and Outer<T>.Inner<U> return type", r.get("Tag") == [(2, 2)] and r.get("make") == [(3, 5)], r)
    r, _ = crawl("a.h", """
        void proto(int a,
                   int b);
        API(char *) made(int a)
        {
          return 0;
        }
        typedef struct node
        {
          int x;
        } node_t;
    """)
    check("c: split prototype is not a function", "proto" not in r, r)
    check("c: macro return type, typedef struct in .h", r.get("made") == [(3, 6)] and r.get("node") == [(7, 10)], r)


def test_real_rust_ruby_shell():
    r, _ = crawl("a.rs", """
        impl Sealed for crate::Meta {}
        impl<P: Fn(&u8) -> bool> Filter<P> {
            pub fn new<'a>(x: &'a Raw<'_>) -> &'a u8 {
                x.get()
            }
        }
        fn after() {}
    """)
    check("rust: impl name is the type, not `crate`", r.get("Meta") == [(1, 1)] and "crate" not in r, r)
    check("rust: `new`, lifetimes and `->` in generics", r.get("new") == [(3, 5)] and r.get("Filter") == [(2, 6)], r)
    r, _ = crawl("a.rb", """
        class Rack::Builder
          class << self
            def set(x)
            end
          end
          def self.[](*a)
          end
          def obj.flush(*) end
          T = <<-HTML
        <p>#{x}</p>
          HTML
        end
        self
    """)
    check("ruby: `class A::B` is B, heredoc text does not end it", r.get("Builder") == [(1, 12)] and "Rack" not in r, r)
    check("ruby: `class << self` is not a heredoc; operator and `def obj.x` names",
          r.get("set") == [(3, 4)] and r.get("[]") == [(6, 7)] and r.get("flush") == [(8, 8)] and "obj" not in r, r)
    r, _ = crawl("tool", """
        #!/usr/bin/env bash
        info() {
          X="$(which "${1}") ($(t | sed -e 's/^\\ *//g' -e "s/\\`|'//g"))"
          echo "}" "$(echo "{")" # }
        }
        try() { :; }
    """)
    check("sh: extensionless script; nested quotes keep the range", r.get("info") == [(2, 5)] and r.get("try") == [(6, 6)], r)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    bad = [r for r in RESULTS if not r[1]]
    print(f"{len(RESULTS) - len(bad)}/{len(RESULTS)} extra checks passed")
    for label, _, got in bad:
        print("   -", label, "| got:", got)
    sys.exit(1 if bad else 0)
