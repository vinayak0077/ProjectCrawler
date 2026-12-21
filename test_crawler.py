"""Torture test for project_crawler.py.  Run:  python test_crawler.py [path/to/project_crawler.py]

Fixture markers (stripped before writing): «name:kind = symbol starts here, »name = ends here.
"""
import json, os, re, shutil, struct, subprocess, sys, tempfile, time
from collections import defaultdict

CRAWLER = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else
                          os.path.join(os.path.dirname(__file__), "project_crawler.py"))
FILES, WANT = {}, {}
RESULTS = defaultdict(lambda: [0, []])


def check(group, ok, msg):
    RESULTS[group][0] += 1
    if not ok:
        RESULTS[group][1].append(msg)


def fx(path, src, group=None):
    lines, syms, open_ = [], [], {}
    for n, line in enumerate(src.strip("\n").split("\n"), 1):
        for name, kind in re.findall(r"«([\w?!~]+):(\w+)", line):
            open_[name] = (name, kind, n)
        for name in re.findall(r"»([\w?!~]+)", line):
            s = open_.pop(name)
            syms.append(s + (n,))
        lines.append(re.sub(r"\s*[«»].*$", "", line))
    assert not open_, (path, open_)
    FILES[path] = "\n".join(lines) + "\n"
    if group:
        WANT[path] = {"group": group, "syms": syms}


def want(path, calls=(), nocalls=(), internal=(), external=()):
    WANT[path].update(calls=calls, nocalls=nocalls, internal=internal, external=external)


# ---------------------------------------------------------------- 24 languages
fx("py/pkg/__init__.py", "")
fx("py/pkg/util.py", '''
def py_helper(a, /, b: int = 1, *args, c, **kw) -> dict[str, int]:  «py_helper:fn
    s = "def fake(): py_ghost()"
    return {}  »py_helper
def py_ghost():  «py_ghost:fn
    pass  »py_ghost
''', "Python")
fx("py/app.py", '''
import os
from pkg.util import py_helper
from .pkg import util
import requests

class PyService(object):  «PyService:class
    @property
    async def py_run(self):  «py_run:method
        def inner(): pass
        return py_helper(1, c=2) + self.py_stop()  »py_run
    def py_stop(self):  «py_stop:method
        # py_ghost()
        return f"{py_helper(2, c=3)}"  »py_stop  »PyService

if __name__ == "__main__":  «__main__:block
    PyService().py_run()  »__main__
''', "Python")
want("py/app.py", calls=("py_run>py_helper", "py_run>py_stop", "py_stop>py_helper", "__main__>py_run"),
     nocalls=("py_stop>py_ghost",), internal=("py/pkg/util.py",), external=("os", "requests"))

fx("js/lib/math.js", '''
export function jsAdd(a, b) {  «jsAdd:fn
  const re = /}\\/{/g; const s = "}}}";
  const t = `nested ${a} } {`;
  /* function jsGhost() { */
  return a + b;
}  »jsAdd
export const jsMul = (a, b) => {  «jsMul:fn
  return jsAdd(a, b);
};  »jsMul
''', "JavaScript")
fx("js/index.js", '''
import { jsAdd, jsMul } from "./lib/math";
const fs = require("fs");
import React from 'react';
import x from "@scope/pkg/deep";
// import nope from "commented-out";
const str = "require('in-a-string')";

export default class JsApp extends React.Component {  «JsApp:class
  async jsLoad({ id, opts = {} }) {  «jsLoad:method
    await import("./lazy.js");
    return jsMul(id, 2);
  }  »jsLoad
}  »JsApp
async function jsBoot() {  «jsBoot:fn
  new JsApp().jsLoad({});
}  »jsBoot
''', "JavaScript")
fx("js/lazy.js", "export default 1")
want("js/index.js", calls=("jsLoad>jsMul", "jsBoot>jsLoad"), internal=("js/lib/math.js", "js/lazy.js"),
     external=("fs", "react", "@scope/pkg"))

fx("ts/tsconfig.json", '{ // comment\n "compilerOptions": { "baseUrl": "src", "paths": { "@/*": ["*"], }, }, }')
fx("ts/src/types.ts", '''
export interface TsUser<T = Map<string, number[]>> {  «TsUser:interface
  id: T;
}  »TsUser
export type TsId = string | number;  «TsId:type»TsId
export enum TsRole { Admin, Guest }  «TsRole:enum»TsRole
''', "TypeScript")
fx("ts/src/svc.tsx", '''
import type { TsUser } from "@/types";
export abstract class TsRepo<T extends { id: string }> {  «TsRepo:class
  private async tsFind<K extends keyof T>(key: K): Promise<T | null> {  «tsFind:method
    return null;
  }  »tsFind
  tsSave(  «tsSave:method
    item: T,
    force = false,
  ): void {
    this.tsFind("id");
  }  »tsSave
}  »TsRepo
export const tsView = <T,>(props: TsUser<T>): JSX.Element => {  «tsView:fn
  return <div>{"}"}</div>;
};  »tsView
''', "TypeScript")
want("ts/src/svc.tsx", calls=("tsSave>tsFind",), internal=("ts/src/types.ts",))

fx("java/com/acme/JvDao.java", '''
package com.acme;
public record JvDao(String id) {}  «JvDao:record»JvDao
''', "Java")
fx("java/com/acme/JvMain.java", '''
package com.acme;
import com.acme.JvDao;
import java.util.*;

@SuppressWarnings("unused")
public class JvMain<T extends Comparable<? super T>> {  «JvMain:class
    private static final String S = """
        void jvGhost() { }
        """;
    public static <K, V> Map<K, List<V>> jvGroup(  «jvGroup:fn
            Map<K, V> in) {
        char c = '}';
        return null;
    }  »jvGroup
    public static void main(String[] args) {  «main:fn
        jvGroup(null);
    }  »main
    void jvPackagePrivate() {  «jvPackagePrivate:fn
    }  »jvPackagePrivate
}  »JvMain
''', "Java")
want("java/com/acme/JvMain.java", calls=("main>jvGroup",), internal=("java/com/acme/JvDao.java",), external=("java.util.*",))

fx("c/c_util.h", "int c_sum(int a, int b);", "C++")
WANT["c/c_util.h"]["syms"] = []
fx("c/c_main.c", '''
#include <stdio.h>
#include "c_util.h"
#define C_OPEN {
typedef struct c_node {  «c_node:struct
    struct c_node *next;
} c_node_t;  »c_node
static int *
c_alloc(size_t n)  «c_alloc:fn
{
    return 0;
}  »c_alloc
int c_sum(int a,  «c_sum:fn
          int b)
{
    printf("{ %d", '{');  // }
    return a + b;
}  »c_sum
int main(void) {  «main:fn
    c_alloc(1);
    return c_sum(1, 2);
}  »main
''', "C")
want("c/c_main.c", calls=("main>c_sum", "main>c_alloc"), internal=("c/c_util.h",), external=("stdio.h",))

fx("cpp/engine.cpp", '''
#include <vector>
namespace cppns {  «cppns:namespace
template <typename T, int N = (1 << 2)>
class CppEngine {  «CppEngine:class
public:
    explicit CppEngine(int x) : x_(x) {}  «CppEngine_ctor:method»CppEngine_ctor
    virtual ~CppEngine() {}  «~CppEngine:method»~CppEngine
    bool operator<(const CppEngine& o) const { return x_ < o.x_; }
    void cppStart() const noexcept {  «cppStart:method
        const char* r = R"(} void cppGhost() { )";
    }  »cppStart
    int x_;
};  »CppEngine
}  »cppns
std::vector<std::vector<int>> cppns::CppEngine::cppSolve(int a) {  «cppSolve:method
    cppStart();
    return {};
}  »cppSolve
''', "C++")
WANT["cpp/engine.cpp"]["syms"] = [("CppEngine" if s[0] == "CppEngine_ctor" else s[0],) + s[1:] for s in WANT["cpp/engine.cpp"]["syms"]]
want("cpp/engine.cpp", calls=("cppSolve>cppStart",), external=("vector",))

fx("cs/Svc.cs", '''
using System;
using System.Collections.Generic;
namespace Acme.Web
{
    public sealed partial class CsSvc<T> where T : class  «CsSvc:class
    {
        string p = @"C:\\dir\\";
        public async Task<Dictionary<string, List<T>>> CsFetchAsync<TKey>(TKey k)  «CsFetchAsync:fn
        {
            var s = $"{{ {CsNorm("}")} ";
            return null;
        }  »CsFetchAsync
        private static string CsNorm(string x) => x.Trim();  «CsNorm:fn»CsNorm
        public int CsAge { get; set; }
    }  »CsSvc
}
''', "C#")
want("cs/Svc.cs", calls=("CsFetchAsync>CsNorm",), external=("System",))

fx("go/go.mod", "module github.com/acme/shop\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.9.1\n\tgolang.org/x/sys v0.1.0 // indirect\n)")
fx("go/internal/store/store.go", '''
package store
type GoStore struct {  «GoStore:struct
    m map[string]struct{}
}  »GoStore
func (s *GoStore) GoGet(k string) (v int, err error) {  «GoGet:method
    return
}  »GoGet
func GoMap[K comparable, V any](m map[K]V) []K {  «GoMap:fn
    _ = `raw } {`
    return nil
}  »GoMap
''', "Go")
fx("go/main.go", '''
package main
import (
    "fmt"
    st "github.com/acme/shop/internal/store"
)
func main() {  «main:fn
    s := &st.GoStore{}
    s.GoGet("a")
    st.GoMap[string, int](nil)
    fmt.Println()
}  »main
''', "Go")
want("go/main.go", calls=("main>GoGet", "main>GoMap"), internal=("go/internal/store/store.go",), external=("fmt",))

fx("rs/src/rs_db.rs", '''
pub struct RsDb<'a> {  «RsDb:struct
    name: &'a str,
}  »RsDb
pub(crate) unsafe fn rs_open<'a>(c: char) -> RsDb<'a> {  «rs_open:fn
    let _x = '{'; let r = r#"fn rs_ghost() { "#;
    /* outer /* nested } */ still comment { */
    todo!()
}  »rs_open
''', "Rust")
fx("rs/src/main.rs", '''
mod rs_db;  «rs_db:module»rs_db
use crate::rs_db::{RsDb, rs_open};
use serde::Deserialize;
trait RsRun {  «RsRun:trait
    fn rs_go(&self);  «rs_go:fn»rs_go
}  »RsRun
impl<'a> RsRun for RsDb<'a> {  «RsDb:impl
    fn rs_go(&self) {  «rs_go2:fn
        rs_open('a');
    }  »rs_go2
}  »RsDb
fn main() {  «main:fn
    rs_open('x').rs_go();
}  »main
''', "Rust")
WANT["rs/src/main.rs"]["syms"] = [("rs_go" if s[0] == "rs_go2" else s[0],) + s[1:] for s in WANT["rs/src/main.rs"]["syms"]]
want("rs/src/main.rs", calls=("main>rs_open", "main>rs_go"), internal=("rs/src/rs_db.rs",), external=("serde",))

fx("php/app/Models/PhpUser.php", '''
<?php
namespace App\\Models;
final class PhpUser {  «PhpUser:class
    public static function &phpFind($id) {  «phpFind:fn
        $q = <<<SQL
        } function php_ghost() {
        SQL;
        # }
        return $q;
    }  »phpFind
}  »PhpUser
''', "PHP")
fx("php/index.php", '''
<?php
use App\\Models\\PhpUser;
use Illuminate\\Support\\Str;
require_once __DIR__ . '/php_boot.php';
function php_main() {  «php_main:fn
    return PhpUser::phpFind(1);
}  »php_main
''', "PHP")
fx("php/php_boot.php", "<?php\n")
want("php/index.php", calls=("php_main>phpFind",), internal=("php/app/Models/PhpUser.php", "php/php_boot.php"),
     external=("Illuminate\\Support\\Str",))

fx("rb/rb_helper.rb", '''
module RbHelper  «RbHelper:module
  def self.rb_valid?(x)  «rb_valid?:fn
    x
  end  »rb_valid?
end  »RbHelper
''', "Ruby")
fx("rb/rb_app.rb", '''
require_relative 'rb_helper'
require 'json'
=begin
def rb_ghost
end
=end
class RbApp < Base  «RbApp:class
  def rb_run  «rb_run:fn
    sql = <<~SQL
      end
    SQL
    [1].each do |i|
      rb_log "hi #{i}" if RbHelper.rb_valid?(i)
    end
  end  »rb_run
  def rb_log(m) = puts(m)  «rb_log:fn»rb_log
end  »RbApp
''', "Ruby")
want("rb/rb_app.rb", calls=("rb_run>rb_valid?", "rb_run>rb_log"), internal=("rb/rb_helper.rb",), external=("json",))

fx("swift/App.swift", '''
import Foundation
public protocol SwRunnable {  «SwRunnable:protocol
    func swRun()  «swRun:fn»swRun
}  »SwRunnable
@MainActor final class SwApp: SwRunnable {  «SwApp:class
    func swRun() {  «swRun2:fn
        let s = """
        } func swGhost() {
        """
        swHelp(n: 1)
    }  »swRun2
    private mutating func swHelp<T>(n: T) {  «swHelp:fn
    }  »swHelp
}  »SwApp
''', "Swift")
WANT["swift/App.swift"]["syms"] = [("swRun" if s[0] == "swRun2" else s[0],) + s[1:] for s in WANT["swift/App.swift"]["syms"]]
want("swift/App.swift", calls=("swRun>swHelp",), external=("Foundation",))

fx("kt/KtApp.kt", '''
import kotlinx.coroutines.*
data class KtUser(val id: Int, val tags: List<String> = listOf())  «KtUser:class»KtUser
object KtRepo {  «KtRepo:object
    suspend fun <T> List<T>.ktFirst(): T? = firstOrNull()  «ktFirst:fn»ktFirst
    internal fun ktLoad(x: Int): String {  «ktLoad:fn
        return "${ktFmt(x)} }"
    }  »ktLoad
    private fun ktFmt(x: Int) = x.toString()  «ktFmt:fn»ktFmt
}  »KtRepo
''', "Kotlin")
want("kt/KtApp.kt", calls=("ktLoad>ktFmt",), external=("kotlinx.coroutines.*",))

fx("scala/ScApp.scala", '''
import scala.concurrent.Future
sealed trait ScShape  «ScShape:trait»ScShape
case class ScCircle(r: Double) extends ScShape  «ScCircle:class»ScCircle
object ScApp {  «ScApp:object
  def scArea(s: ScShape): Double = s match {  «scArea:fn
    case ScCircle(r) => r
  }  »scArea
  override def scTwice[A](a: A): Double = scArea(null) * 2  «scTwice:fn»scTwice
}  »ScApp
''', "Scala")
want("scala/ScApp.scala", calls=("scTwice>scArea",), external=("scala.concurrent.Future",))

fx("dart/dt_model.dart", "mixin DtLog {}  «DtLog:mixin»DtLog", "Dart")
fx("dart/main.dart", '''
import 'dart:io';
import 'package:flutter/material.dart';
import 'dt_model.dart';
class DtApp extends StatelessWidget with DtLog {  «DtApp:class
  @override
  Widget dtBuild(BuildContext c) {  «dtBuild:fn
    return dtTitle();
  }  »dtBuild
  Widget dtTitle() => Text('}');  «dtTitle:fn»dtTitle
}  »DtApp
void main() async {  «main:fn
  DtApp().dtBuild(null);
}  »main
''', "Dart")
want("dart/main.dart", calls=("dtBuild>dtTitle", "main>dtBuild"), internal=("dart/dt_model.dart",),
     external=("dart:io", "package:flutter/material.dart"))

fx("lua/lu_util.lua", '''
local M = {}
function M.lu_trim(s)  «lu_trim:fn
  --[[ function lu_ghost() end ]]
  for i = 1, 2 do
  end
  return s
end  »lu_trim
return M
''', "Lua")
fx("lua/lu_main.lua", '''
local u = require("lu_util")
local lu_go = function(x)  «lu_go:fn
  return u.lu_trim("end")
end  »lu_go
''', "Lua")
want("lua/lu_main.lua", calls=("lu_go>lu_trim",), internal=("lua/lu_util.lua",))

fx("sh/lib.sh", '''
sh_log() { echo "$1"; }  «sh_log:fn»sh_log
''', "Shell")
fx("sh/run.sh", '''
#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
function sh_deploy {  «sh_deploy:fn
  cat <<EOF
}
sh_ghost() {
EOF
  echo ${#1} $#
  sh_log "start"
}  »sh_deploy
''', "Shell")
want("sh/run.sh", calls=("sh_deploy>sh_log",), internal=("sh/lib.sh",))

fx("pl/PlUtil.pm", '''
package PlUtil;  «PlUtil:module»PlUtil
sub pl_clean {  «pl_clean:fn
  my $x = shift; $x =~ s/\\}//g;
  return $x;
}  »pl_clean
=head1 DOC
sub pl_ghost {
=cut
''', "Perl")
fx("pl/main.pl", '''
use strict;
use PlUtil;
sub pl_main {  «pl_main:fn
  PlUtil::pl_clean("{");
}  »pl_main
''', "Perl")
want("pl/main.pl", calls=("pl_main>pl_clean",), internal=("pl/PlUtil.pm",))

fx("ex/shop/user_cart.ex", '''
defmodule Shop.UserCart do  «UserCart:module
  @doc """
  def ex_ghost do
  """
  def ex_total(items), do: ex_sum(items)  «ex_total:fn»ex_total
  defp ex_sum(items) do  «ex_sum:fn
    Enum.reduce(items, 0, fn x, a -> x + a end)
  end  »ex_sum
end  »UserCart
''', "Elixir")
fx("ex/shop/web.ex", '''
defmodule Shop.Web do  «Web:module
  alias Shop.{UserCart}
  def ex_show(c) do  «ex_show:fn
    UserCart.ex_total(c)
  end  »ex_show
end  »Web
''', "Elixir")
want("ex/shop/web.ex", calls=("ex_show>ex_total",), internal=("ex/shop/user_cart.ex",))

fx("hs/Main.hs", '''
module Main where
import qualified Data.Map as M
{- hsGhost :: Int -}
data HsTree a = Leaf | Node a  «HsTree:type»HsTree
hsDepth :: HsTree a -> Int  «hsDepth:fn
hsDepth Leaf = 0
hsDepth (Node _) = 1  »hsDepth
main :: IO ()  «main:fn
main = print (hsDepth Leaf)  »main
''', "Haskell")
want("hs/Main.hs", calls=("main>hsDepth",), external=("Data.Map",))

fx("r/an.r", '''
library(dplyr)
r.clean <- function(df) {  «clean:fn
  # }
  df
}  »clean
r_run = function(df) {  «r_run:fn
  r.clean(df)
}  »r_run
''', "R")
want("r/an.r", calls=("r_run>clean",), external=("dplyr",))

fx("objc/OcView.m", '''
#import <UIKit/UIKit.h>
@implementation OcView
- (void)ocRender:(int)x {  «ocRender:method
    [self ocClear];
}  »ocRender
- (void)ocClear {  «ocClear:method
    NSLog(@"}");
}  »ocClear
@end
''', "Objective-C")
want("objc/OcView.m", calls=("ocRender>ocClear",), external=("UIKit/UIKit.h",))

fx("jl/jl_geo.jl", '''
module JlGeo  «JlGeo:module
using LinearAlgebra
mutable struct JlPoint  «JlPoint:struct
    x::Float64
end  »JlPoint
function jl_norm!(p)  «jl_norm!:fn
    #= end
    function jl_ghost()
    =#
    jl_sq(p.x)
end  »jl_norm!
function jl_sq(x)  «jl_sq:fn
    x^2
end  »jl_sq
end  »JlGeo
''', "Julia")
want("jl/jl_geo.jl", calls=("jl_norm!>jl_sq",), external=("LinearAlgebra",))

fx("gv/Build.groovy", '''
import groovy.json.JsonSlurper
class GvBuild {  «GvBuild:class
    def gvRun() {  «gvRun:fn
        gvLog("${1} }")
    }  »gvRun
    static void gvLog(String m) {  «gvLog:fn
    }  »gvLog
}  »GvBuild
''', "Groovy")
want("gv/Build.groovy", calls=("gvRun>gvLog",), external=("groovy.json.JsonSlurper",))

# ---------------------------------------------------------------- project-level data
fx("m/requirements.txt", "# c\nflask==2.0  # web\nuvicorn[standard]>=0.2\n-r other.txt\ngit+https://x.test/r.git")
fx("m/package.json", json.dumps({"dependencies": {"react": "^18"}, "devDependencies": {"jest": "29"}}))
fx("m/pyproject.toml", '[project]\ndependencies = [\n  "httpx>=1",\n  "pydantic[email]",\n]\n[tool.poetry.dev-dependencies]\npytest = "^8"')
fx("m/Cargo.toml", '[dependencies]\ntokio = { version = "1", features = ["full"] }\n[dev-dependencies]\ncriterion = "0.5"\n[dependencies.serde]\nversion = "1"')
fx("m/pom.xml", "<project><!-- <dependency><artifactId>no</artifactId></dependency> --><dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4</version><scope>test</scope></dependency></project>")
fx("web/page.html", '<img src="img/logo.png"><img src="img/ph%20oto.jpg">')


def run(root, *extra):
    t = time.time()
    p = subprocess.run([sys.executable, CRAWLER, root, *extra], capture_output=True, text=True, timeout=60)
    return p, time.time() - t


def write(root, rel, data):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode())


def parse(md):
    sec, cur = defaultdict(list), None
    for line in md.split("\n"):
        if line.startswith("## "):
            cur = line[3:]
        elif cur and line and line not in ("```", "(none)"):
            sec[cur].append(line)
    paths, syms, imps = {}, {}, {}
    for r in sec["Files"]:
        m = re.match(r'F(\d+) ("(?:[^"\\]|\\.)*"|\S+) lines', r)
        paths[int(m[1])] = json.loads(m[2]) if m[2][0] == '"' else m[2]
    for r in sec["Symbols"]:
        m = re.match(r"S(\d+) (\S+) (\w+) F(\d+):(\d+)-(\d+)\??", r)
        name = m[2]
        c = re.search(r" calls=(\S+)", r.rsplit("`", 1)[1])
        syms[int(m[1])] = {"name": name, "kind": m[3], "file": paths[int(m[4])], "start": int(m[5]),
                           "end": int(m[6]), "calls": [int(x) for x in re.findall(r"S(\d+)", c[1])] if c else []}
    for r in sec["Imports"]:
        fid = int(re.match(r"I F(\d+)", r)[1])
        i = re.search(r"internal=(\S+)", r)
        inside = set()
        for part in (i[1].split(",") if i else []):
            a, _, b = part.partition("-")
            inside |= {paths[n] for n in range(int(a[1:]), int((b or a)[1:]) + 1)}
        e = re.search(r"external=(.*)$", r)
        imps[paths[fid]] = (inside, set(e[1].split(",")) if e else set())
    return sec, paths, syms, imps


def main():
    root = tempfile.mkdtemp(prefix="crawl_")
    for rel, src in FILES.items():
        write(root, rel, src)
    png = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 640, 480) + b"\0" * 8
    write(root, "web/img/logo.png", png)
    write(root, "web/img/anim.gif", b"GIF89a" + struct.pack("<HH", 3, 4) + b"\0" * 30)
    write(root, "web/img/ph oto.jpg", b"\xff\xd8\xff\xe0\0\x04ab\xff\xc0\0\x11\x08" + struct.pack(">HH", 20, 10) + b"\0" * 20)
    write(root, "web/img/broken.png", b"\x89PNG")
    write(root, "edge/syntax_error.py", "def ok_one():\n    pass\n\ndef broken(:\n")
    write(root, "edge/utf16.py", "def wide():\n    pass\n".encode("utf-16"))
    write(root, "edge/bom.js", "\ufefffunction bomFn() {}\n")
    write(root, "edge/latin1.py", b"# caf\xe9\ndef latin():\n    pass\n")
    write(root, "edge/blob.dat", b"a\0b")
    write(root, "edge/huge.js", "//" + "x" * (1024 * 1024 + 5))
    write(root, "edge/empty.py", "")
    write(root, "edge/uni \u00e9/my file.py", "def spaced():\n    pass\n")
    write(root, "edge/a,b.py", "def comma():\n    pass\n")
    write(root, "node_modules/x/i.js", "function ignored(){}")
    write(root, "myenv/pyvenv.cfg", "")
    write(root, "myenv/lib.py", "def venv_fn(): pass")

    p, secs = run(root)
    check("run", p.returncode == 0, p.stderr[-1500:])
    if p.returncode:
        return report()
    with open(os.path.join(root, "PROJECT_MAP.md"), encoding="utf-8") as fh:
        md = fh.read()
    sec, paths, syms, imps = parse(md)

    for rel, w in WANT.items():
        g = w["group"]
        got = [s for s in syms.values() if s["file"] == rel]
        left = list(got)
        for name, kind, start, end in w["syms"]:
            hit = next((s for s in left if s["name"] == name and s["start"] == start), None)
            check(g, hit is not None, f"{rel}: MISSING {kind} {name} (line {start})")
            if hit:
                left.remove(hit)
                check(g, hit["end"] == end, f"{rel}: {name} range {start}-{hit['end']}, expected {start}-{end}")
                check(g, hit["kind"] == kind or {hit["kind"], kind} <= {"fn", "method"},
                      f"{rel}: {name} kind {hit['kind']}, expected {kind}")
        for s in left:   # anything unexpected is a false positive
            if s["name"] != "inner":
                check(g, False, f"{rel}: UNEXPECTED {s['kind']} {s['name']} (line {s['start']})")
        edges = {f"{s['name']}>{syms[t]['name']}" for s in got for t in s["calls"]}
        for e in w.get("calls", ()):
            check(g, e in edges, f"{rel}: missing call {e}")
        for e in w.get("nocalls", ()):
            check(g, e not in edges, f"{rel}: false call {e}")
        inside, outside = imps.get(rel, (set(), set()))
        for x in w.get("internal", ()):
            check(g, x in inside, f"{rel}: internal import not resolved: {x} (got {sorted(inside)}, ext {sorted(outside)})")
        for x in w.get("external", ()):
            check(g, x in outside, f"{rel}: external import missing: {x} (got {sorted(outside)})")
        for x in outside:
            check(g, x not in ("commented-out", "in-a-string"), f"{rel}: fake import {x}")

    deps = {r.split()[2] for r in sec["Manifest dependencies"]}
    for d in ("flask", "uvicorn[standard]", "git+https://x.test/r.git", "react", "jest", "httpx", "pydantic[email]",
              "pytest", "tokio", "criterion", "serde", "junit:junit", "github.com/gin-gonic/gin", "golang.org/x/sys"):
        check("manifests", d in deps, "missing dependency " + d)
    check("manifests", "no" not in deps, "commented-out maven dep reported")

    assets = "\n".join(sec["Assets"])
    for pat in (r"logo\.png 640x480 used_by=F", r"anim\.gif 3x4 used_by=none", r'ph oto\.jpg" 10x20', r"broken\.png used_by"):
        check("assets", re.search(pat, assets), "asset row missing: " + pat)
    check("assets", re.search(r'ph oto\.jpg".*used_by=F', assets), "URL-encoded reference (ph%20oto.jpg) not counted as a use")

    names = {s["name"] for s in syms.values()}
    for n in ("ok_one", "wide", "bomFn", "latin", "spaced", "comma"):
        check("edge", n in names, "symbol lost: " + n)
    check("edge", not {"ignored", "venv_fn"} & names, "ignored folders were scanned")
    for s in ("blob.dat (binary)", "huge.js (over 1 MB)"):
        check("edge", s in md, "skip not reported: " + s)

    run(root)
    with open(os.path.join(root, "PROJECT_MAP.md"), encoding="utf-8") as fh:
        md2 = fh.read()
    strip = lambda t: re.sub(r"- generated:.*", "", t)
    check("determinism", strip(md) == strip(md2), "two runs differ")
    check("cli", run(os.path.join(root, "nope"))[0].returncode != 0, "bad path accepted")
    empty = tempfile.mkdtemp()
    check("cli", run(empty)[0].returncode == 0, "empty folder crashes")
    print(f"main project: {len(paths)} files, {len(syms)} symbols, {secs:.2f}s")

    # -------- stress: speed and hostile input
    def timed(label, files, limit=10):
        d = tempfile.mkdtemp()
        for rel, src in files.items():
            write(d, rel, src)
        try:
            p, t = run(d)
            check("stress", p.returncode == 0 and t < limit, f"{label}: {t:.1f}s rc={p.returncode} {p.stderr[-300:]}")
            print(f"stress {label}: {t:.2f}s")
        except subprocess.TimeoutExpired:
            check("stress", False, label + ": still running after 60s")
        shutil.rmtree(d)

    timed("500 small files", {f"p{i%20}/m{i}.py": f"from m{i-1} import f{i-1}\ndef f{i}():\n    f{i-1}()\n" for i in range(500)})
    timed("one py file, 5000 functions", {"a.py": "".join(f"def f{i}():\n    f{i-1}()\n" for i in range(5000))})
    timed("one js file, 5000 functions", {"a.js": "".join(f"function f{i}() {{ f{i-1}(); }}\n" for i in range(5000))})
    timed("1000 files + 500 images", {**{f"s/f{i}.js": "var a = 1;\n" * 200 for i in range(1000)},
                                      **{f"i/p{i}.png": png for i in range(500)}}, 20)
    timed("5000 unclosed heredocs", {"a.sh": "cat <<NOPE\n" * 5000})
    timed("huge python expression", {"a.py": "x = " + "+".join("1" * 100000) + "\ndef f(): pass\n"})
    timed("300 long C lines", {"a.c": ("int " + "a " * 190 + "\n") * 300})
    timed("300 long Java lines", {"A.java": ("public " + "static " * 50 + "x<<<<\n") * 300})
    timed("2000 'import' lines in TS", {"a.ts": ("import " * 50 + "\n") * 2000})

    d = tempfile.mkdtemp()
    write(d, "a.py", "def save():\n    pass\n")
    write(d, "b.py", "def save():\n    pass\n")
    write(d, "c.py", "from a import save\ndef go():\n    save()\n")
    run(d)
    with open(os.path.join(d, "PROJECT_MAP.md"), encoding="utf-8") as fh:
        got = parse(fh.read())[2]
    check("calls across duplicate names", any(s["name"] == "go" and s["calls"] for s in got.values()),
          "c.py imports save from a.py and calls it, but no call link is recorded")
    shutil.rmtree(d)
    timed("2000 exports, no semicolons", {"a.ts": "export const a = 1\n" * 2000})

    shutil.rmtree(root)
    shutil.rmtree(empty)
    report()


def report():
    total = sum(n for n, _ in RESULTS.values())
    bad = sum(len(f) for _, f in RESULTS.values())
    print(f"\n{total - bad}/{total} checks passed")
    for g, (n, fails) in sorted(RESULTS.items(), key=lambda kv: -len(kv[1][1])):
        print(f"\n[{g}] {n - len(fails)}/{n}")
        for f in fails:
            print("   -", f)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
