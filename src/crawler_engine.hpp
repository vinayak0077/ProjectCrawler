#pragma once
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <vector>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif
namespace projectcrawler {
namespace {
using namespace std;
namespace fs = std::filesystem;
using Ids = set<int>;
using Strings = set<string>;
using Patterns = vector<pair<regex, string>>;
struct Language {
  Strings extensions;
  string block, comment;
  Patterns decl, imports;
};
#include "crawler_languages.inc"
fs::path fromUtf(const string &s) {
  return fs::path(u8string(s.begin(), s.end()));
}
string utf(const fs::path &p) {
  auto u = p.generic_u8string();
  return string(u.begin(), u.end());
}
string lower(string s) {
  for (auto &c : s)
    if (c >= 'A' && c <= 'Z')
      c += 32;
  return s;
}
string trim(const string &s) {
  auto i = s.find_first_not_of(" \t\r\n");
  return i == string::npos ? ""
                           : s.substr(i, s.find_last_not_of(" \t\r\n") - i + 1);
}
string quotePath(const string &s) {
  ostringstream o;
  if (s.find_first_of(" \"") == string::npos)
    return s;
  o << quoted(s);
  return o.str();
}
string join(const auto &items, string sep = ",", size_t cap = SIZE_MAX) {
  string r;
  size_t i = 0;
  for (auto &x : items) {
    if (i++ == cap)
      return r + " +" + to_string(items.size() - cap) + " more";
    if (i > 1)
      r += sep;
    r += x;
  }
  return r;
}
string ranges(string prefix, const Ids &ids) {
  vector<string> rows;
  for (auto i = ids.begin(); i != ids.end();) {
    int a = *i++, b = a;
    while (i != ids.end() && *i == b + 1)
      b = *i++;
    rows.push_back(prefix + to_string(a) +
                   (a == b ? "" : "-" + prefix + to_string(b)));
  }
  return join(rows);
}
struct Symbol {
  string name, kind, sig;
  int start, end;
  bool entry = false, fuzzy = false;
  Strings calls;
  int id = 0, file = 0;
  map<int, bool> to, from;
};
struct File {
  fs::path path;
  string rel, dir, base, lang, dims, reason;
  int id = 0, n = 0;
  bool asset = false;
  vector<Symbol> symbols;
  vector<pair<string, string>> imports;
  Strings external, refs;
  Ids internal, users, called;
  vector<string> deps;
};
string readBytes(const fs::path &p, size_t limit) {
  ifstream in(p, ios::binary);
  if (!in)
    return {};
  string s(limit, 0);
  in.read(s.data(), static_cast<streamsize>(limit));
  s.resize(static_cast<size_t>(in.gcount()));
  return s;
}
string decode(string s) {
  if (s.starts_with("\xef\xbb\xbf"))
    return s.substr(3);
  bool be = s.starts_with("\xfe\xff");
  if (!be && !s.starts_with("\xff\xfe"))
    return s;
  u16string u;
  for (size_t i = 2; i + 1 < s.size(); i += 2)
    u += char16_t((uint8_t(s[i + !be]) << 8) | uint8_t(s[i + be]));
  return utf(fs::path(u));
}
string dimensions(const fs::path &p) {
  auto s = readBytes(p, 65536);
  if (s.size() < 10)
    return {};
  auto b = [&](size_t i) -> unsigned {
    return i < s.size() ? uint8_t(s[i]) : 0;
  };
  auto le = [&](size_t i) { return b(i) + 256 * b(i + 1); };
  auto big = [&](size_t i) { return 256 * b(i) + b(i + 1); };
  unsigned w = 0, h = 0;
  if (s.starts_with("\x89PNG")) {
    w = big(16) * 65536 + big(18);
    h = big(20) * 65536 + big(22);
  } else if (s.starts_with("GIF")) {
    w = le(6);
    h = le(8);
  } else if (s.starts_with("BM")) {
    w = le(18);
    h = le(22);
  } else if (le(0) == 0 && le(2) == 1) {
    w = b(6) ? b(6) : 256;
    h = b(7) ? b(7) : 256;
  } else if (s.starts_with("\xff\xd8")) {
    for (size_t i = 2; i + 9 < s.size() && b(i) == 255;) {
      auto m = b(i + 1);
      if (m >= 192 && m <= 207 && m != 196 && m != 200 && m != 204) {
        h = big(i + 5);
        w = big(i + 7);
        break;
      }
      i += 2 + big(i + 2);
    }
  } else if (s.substr(8, 4) == "WEBP") {
    if (s.substr(12, 4) == "VP8X") {
      w = 1 + le(24) + 65536 * b(26);
      h = 1 + le(27) + 65536 * b(29);
    } else if (b(15) == 'L') {
      w = 1 + (le(21) & 16383);
      h = 1 + ((le(22) >> 6) + 256 * b(24) * 4) % 16384;
    } else {
      w = le(26) & 16383;
      h = le(28) & 16383;
    }
  }
  return w && h ? to_string(w) + "x" + to_string(h) : "";
}
bool ident(char c) {
  return isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '$';
}
// Mask literals and comments without changing column offsets.
string mask(string s, const string &lc, bool &block) {
  for (size_t i = 0; i < s.size();) {
    size_t a = i;
    if (block || (lc == "//" && s.compare(i, 2, "/*") == 0)) {
      auto j = s.find("*/", i + (block ? 0 : 2));
      block = j == string::npos;
      i = block ? s.size() : j + 2;
    } else if (s.compare(i, lc.size(), lc) == 0)
      i = s.size();
    else if (s[i] == '"' || s[i] == 39 || s[i] == 96) {
      char q = s[i++];
      while (i < s.size()) {
        char c = s[i++];
        if (c == '\\' && i < s.size())
          ++i;
        else if (c == q)
          break;
      }
    } else {
      ++i;
      continue;
    }
    fill(s.begin() + a, s.begin() + i, ' ');
  }
  return s;
}
void collectCalls(Symbol &s, string_view v) {
  for (size_t i = 0; i < v.size();) {
    if (!ident(v[i])) {
      ++i;
      continue;
    }
    auto a = i;
    while (i < v.size() && ident(v[i]))
      ++i;
    auto end = i;
    while (i < v.size() && isspace((unsigned char)v[i]))
      ++i;
    if (i < v.size() && v[i] == '(')
      s.calls.emplace(v.substr(a, end - a));
  }
}
pair<string, string> cppDecl(string t) {
  if (t.empty() || t[0] == '#')
    return {};
  for (auto k : {"public:", "private:", "protected:"})
    if (t.starts_with(k))
      t = trim(t.substr(string(k).size()));
  if (t.starts_with("template") && t.find('>') != string::npos)
    t = trim(t.substr(t.find('>') + 1));
  for (string k : {"namespace", "struct", "class", "enum", "union"})
    if (t.starts_with(k + " ")) {
      auto n = trim(t.substr(k.size()));
      if (n.starts_with("class "))
        n = n.substr(6);
      size_t i = 0;
      while (i < n.size() && ident(n[i]))
        ++i;
      if (i && n.find('(') == string::npos)
        return {n.substr(0, i), k};
    }
  auto p = t.find('(');
  if (p == string::npos || t.substr(0, p).find_first_of("=.[;") != string::npos)
    return {};
  auto pre = trim(t.substr(0, p));
  auto a = pre.size();
  while (a && ident(pre[a - 1]))
    --a;
  if (a && pre[a - 1] == '~')
    --a;
  auto name = pre.substr(a);
  if (name.empty() || NOT_NAMES.contains(name) || pre.starts_with("return "))
    return {};
  return {name, pre.substr(0, a).ends_with("::") ? "method" : "fn"};
}
void parse(File &f, const vector<string> &lines) {
  auto &l = registry().at(f.lang);
  bool cpp = f.lang == "C++" || f.lang == "C" || f.lang == "Objective-C";
  bool block = false;
  vector<string> code;
  vector<int> end(lines.size(), -1), stack;
  for (int i = 0; i < f.n; i++) {
    auto &s = lines[i];
    auto t = mask(s, l.comment, block);
    if (s.size() < 1024 && (!cpp || trim(t).starts_with("#"))) {
      for (auto &[rx, mode] : l.imports)
        for (sregex_iterator m(s.begin(), s.end(), rx), last; m != last; ++m)
          f.imports.emplace_back((*m)[1].str(), mode);
    }
    for (char c : t)
      if (c == '{')
        stack.push_back(i);
      else if (c == '}' && !stack.empty()) {
        end[stack.back()] = i;
        stack.pop_back();
      }
    code.push_back(std::move(t));
  }
  int bodyEnd = -1;
  for (int i = 0; i < f.n; i++) {
    auto t = trim(code[i]);
    if (t.empty() || t.size() > 768)
      continue;
    pair<string, string> d;
    if (cpp) {
      if (i <= bodyEnd)
        continue;
      d = cppDecl(trim(t.substr(0, t.find('{'))));
    } else if (f.lang == "Python" && t.starts_with("if __name__") &&
               lines[i].find("__main__") != string::npos)
      d = {"__main__", "fn"};
    else if (code[i].size() < 768) {
      smatch m;
      for (auto &[rx, k] : l.decl)
        if (regex_search(code[i], m, rx)) {
          d = {m[1].str(), k};
          break;
        }
    }
    auto [name, kind] = d;
    if (name.empty() || NOT_NAMES.contains(name))
      continue;
    bool fn = kind == "fn" || kind == "method";
    int open = i, last = i;
    bool fuzzy = false;
    string sig = trim(lines[i]);
    size_t offset = 0;
    if (l.block == "brace") {
      while (open + 1 < f.n && open - i < 7 &&
             code[open].find_first_of("{;") == string::npos) {
        if (!cpp && code[open].find("=>") != string::npos)
          break;
        ++open;
        if (!trim(lines[open]).empty())
          sig += " " + trim(lines[open]);
      }
      auto pos = code[open].find('{');
      if (pos == string::npos || code[open].find(';') < pos) {
        if (cpp)
          continue;
        open = i;
        sig = trim(lines[i]);
        fuzzy = true;
      } else {
        offset = pos + 1;
        last = end[open];
        if (last < 0) {
          last = open;
          fuzzy = true;
        }
        sig = trim(sig.substr(0, sig.find('{')));
      }
      if (fn)
        bodyEnd = last;
    } else {
      auto indent = code[i].find_first_not_of(" \t");
      for (int j = i + 1; j < f.n && j - i < 3000; j++) {
        auto depth = code[j].find_first_not_of(" \t");
        if (depth == string::npos)
          continue;
        if (depth <= indent) {
          if (l.block == "keyword" && trim(code[j]).starts_with("end"))
            last = j;
          break;
        }
        last = j;
      }
      offset = code[i].find(':') + 1;
      fuzzy = true;
    }
    Symbol sym{name,
               kind,
               sig.substr(0, 240),
               i + 1,
               last + 1,
               name == "main" || name == "__main__" || name == "WinMain" ||
                   name == "wWinMain",
               fuzzy};
    if (fn)
      for (int j = open; j <= last; j++)
        collectCalls(sym, string_view(code[j]).substr(j == open ? offset : 0));
    f.symbols.push_back(std::move(sym));
  }
}

void manifest(File &f, const string &s, const vector<string> &lines) {
  auto add = [&](string n, string v, string scope = "") {
    if (!n.empty())
      f.deps.push_back(n + " " + (v.empty() ? "*" : v) +
                       (scope.empty() ? "" : " " + scope));
  };
  if (f.base == "package.json") {
    regex section(R"rx("(dependencies|devDependencies)"\s*:\s*\{)rx"),
        dep(R"rx("([^"]{1,256})"\s*:\s*"([^"]{1,256})")rx");
    for (sregex_iterator m(s.begin(), s.end(), section), e; m != e; ++m) {
      auto a = m->position() + m->length();
      auto body = s.substr(a, s.find('}', a) - a);
      for (sregex_iterator j(body.begin(), body.end(), dep); j != e; ++j)
        add((*j)[1], (*j)[2], (*m)[1] == "dependencies" ? "" : "dev");
    }
  } else if (f.base == "pom.xml") {
    size_t a = 0;
    while ((a = s.find("<dependency>", a)) != string::npos) {
      auto b = s.find("</dependency>", a);
      if (b == string::npos)
        break;
      auto tag = [&](string k) {
        auto p = s.find("<" + k + ">", a);
        if (p >= b)
          return string();
        p += k.size() + 2;
        return trim(s.substr(p, s.find('<', p) - p));
      };
      auto g = tag("groupId");
      add((g.empty() ? "" : g + ":") + tag("artifactId"), tag("version"),
          tag("scope"));
      a = b;
    }
  } else if (f.base == "requirements.txt" || f.base == "pyproject.toml" ||
             f.base == "Cargo.toml" || f.base == "go.mod") {
    string section;
    bool array = false;
    regex req(R"(^([\w.-]+)(.*)$)"),
        quotedValue(R"rx(["']([^"']{1,256})["'])rx");
    for (auto t : lines) {
      t = trim(t.substr(0, t.find('#')));
      if (t.empty() || t.size() > 1024)
        continue;
      auto requirement = [&](string q) {
        smatch m;
        if (regex_match(q, m, req) && q[0] != '-')
          add(m[1], trim(m[2]));
      };
      if (f.base == "requirements.txt") {
        requirement(t);
        continue;
      }
      if (f.base == "go.mod") {
        istringstream in(t);
        string k, v;
        in >> k;
        if (k == "require")
          in >> k;
        in >> v;
        if (v.starts_with("v"))
          add(k, v, t.find("indirect") != string::npos ? "indirect" : "");
        continue;
      }
      if (t.starts_with("[")) {
        section = t;
        continue;
      }
      if (f.base == "pyproject.toml" &&
          (array ||
           (t.starts_with("dependencies") && t.find('[') != string::npos))) {
        for (sregex_iterator m(t.begin(), t.end(), quotedValue), e; m != e; ++m)
          requirement((*m)[1]);
        array = t.find(']') == string::npos;
        continue;
      }
      auto p = t.find('=');
      if (p == string::npos || !section.ends_with("dependencies]"))
        continue;
      auto k = trim(t.substr(0, p)), v = trim(t.substr(p + 1));
      smatch m;
      if (regex_search(v, m, quotedValue))
        v = m[1].str();
      if (k != "python")
        add(k, v,
            section.find("dev") != string::npos     ? "dev"
            : section.find("build") != string::npos ? "build"
                                                    : "");
    }
  }
}
void scan(File &f, const unordered_set<string> &images) {
  if (f.asset) {
    f.dims = dimensions(f.path);
    return;
  }
  auto size = fs::file_size(f.path);
  if (size > 1048576) {
    f.reason = "over 1 MB";
    return;
  }
  auto s = decode(readBytes(f.path, size));
  if (s.empty() && size > 3) {
    f.reason = "unreadable";
    return;
  }
  if (s.find('\0') < 8192) {
    f.reason = "binary";
    return;
  }
  if (f.path.extension().empty() && s.starts_with("#!") &&
      s.substr(0, s.find('\n')).find("sh") != string::npos)
    f.lang = "Shell";
  vector<string> lines;
  istringstream in(s);
  string line;
  while (getline(in, line)) {
    if (line.ends_with('\r'))
      line.pop_back();
    lines.push_back(std::move(line));
  }
  f.n = static_cast<int>(lines.size());
  if (!f.lang.empty())
    parse(f, lines);
  manifest(f, s, lines);
  for (size_t i = 0; i < s.size();) {
    auto a = i;
    while (i < s.size() && (ident(s[i]) || s[i] == '-' || s[i] == '.' ||
                            (unsigned char)s[i] >= 128))
      ++i;
    if (i > a && i - a < 512) {
      auto token = s.substr(a, i - a);
      if (images.contains(token))
        f.refs.insert(token);
    }
    ++i;
  }
}
string gitHead(const fs::path &root) {
  auto git = root / ".git";
  auto head = trim(readBytes(git / "HEAD", 256));
  if (head.starts_with("ref: refs/") && head.find("..") == string::npos)
    head = trim(readBytes(git / fromUtf(head.substr(5)), 128));
  return (head.size() == 40 || head.size() == 64) &&
                 head.find_first_not_of("0123456789abcdef") == string::npos
             ? head.substr(0, 7)
             : "";
}
void generate(fs::path root, fs::path output) {
  root = fs::canonical(root);
  output = fs::absolute(output).lexically_normal();
  string name = utf(root.filename());
  if (name.empty())
    name = "project";
  vector<File> all;
  vector<File *> files, assets;
  vector<string> skipped, bad;
  unordered_set<string> images;
  map<string, string> exts;
  for (auto &[lang, l] : registry())
    for (auto &e : l.extensions)
      exts[e] = lang;
  error_code ec;
  for (fs::recursive_directory_iterator it(root), e; it != e;
       it.increment(ec)) {
    auto p = it->path();
    auto rel = utf(p.lexically_relative(root)), base = utf(p.filename()),
         ext = lower(utf(p.extension()));
    bool link = it->is_symlink(ec);
#ifdef _WIN32
    link =
        link || (GetFileAttributesW(p.c_str()) & FILE_ATTRIBUTE_REPARSE_POINT);
#endif
    if (link || base.starts_with(".pc-tmp-")) {
      it.disable_recursion_pending();
      continue;
    }
    if (it->is_directory(ec)) {
      if (IGNORE_DIRS.contains(base) || base == "CMakeFiles" ||
          fs::is_regular_file(p / "CMakeCache.txt", ec) ||
          fs::is_regular_file(p / "pyvenv.cfg", ec)) {
        it.disable_recursion_pending();
        skipped.push_back(rel + "/");
      }
      continue;
    }
    if (!it->is_regular_file(ec) || p == output || base == name + "_MAP.md" ||
        base == "project_crawler.py" || base.starts_with(".pc-tmp-"))
      continue;
    bool image = IMAGE_EXTS.contains(ext);
    if (!image && (BINARY_EXTS.contains(ext) || ext == ".obj" ||
                   ext == ".pdb" || ext == ".iobj" || ext == ".lib"))
      continue;
    File f;
    f.path = p;
    f.base = base;
    f.rel = rel;
    f.dir = utf(p.parent_path().lexically_relative(root));
    if (f.dir == ".")
      f.dir.clear();
    f.asset = image;
    if (image)
      images.insert(base);
    if (exts.contains(ext))
      f.lang = exts.at(ext);
    all.push_back(std::move(f));
  }
  sort(skipped.begin(), skipped.end());
  sort(all.begin(), all.end(), [](auto &a, auto &b) {
    return tie(a.dir, a.base) < tie(b.dir, b.base);
  });
  atomic<size_t> next{0};
  auto work = [&] {
    for (;;) {
      auto i = next.fetch_add(1);
      if (i >= all.size())
        return;
      try {
        scan(all[i], images);
      } catch (const exception &) {
        all[i].reason = "read or parse error";
      }
    }
  };
  {
    vector<jthread> workers;
    auto count =
        min({size_t(8), size_t(thread::hardware_concurrency()), all.size()});
    for (size_t i = 1; i < count; i++)
      workers.emplace_back(work);
    work();
  }
  map<string, pair<Ids, Ids>> dirs;
  map<string, int> totals;
  int total = 0;
  unordered_map<string, File *> paths, unique;
  unordered_map<string, Ids> refs;
  unordered_map<string, vector<Symbol *>> names;
  vector<Symbol *> syms;
  for (auto &f : all) {
    if (!f.reason.empty()) {
      bad.push_back(quotePath(f.rel) + " (" + f.reason + ")");
      continue;
    }
    auto &v = f.asset ? assets : files;
    v.push_back(&f);
    f.id = static_cast<int>(v.size());
    auto &dir = dirs[f.dir];
    (f.asset ? dir.second : dir.first).insert(f.id);
    if (f.asset)
      continue;
    paths[f.rel] = &f;
    for (auto key : {f.base, utf(f.path.stem())}) {
      if (unique.contains(key) && unique[key] != &f)
        unique[key] = nullptr;
      else
        unique[key] = &f;
    }
    for (auto &r : f.refs)
      refs[r].insert(f.id);
    if (!f.lang.empty()) {
      totals[f.lang] += max(f.n, 1);
      total += max(f.n, 1);
    }
    for (auto &s : f.symbols) {
      syms.push_back(&s);
      s.id = static_cast<int>(syms.size());
      s.file = f.id;
      names[s.name].push_back(&s);
    }
  }
  for (auto *a : assets)
    a->users = refs[a->base];
  for (auto *f : files)
    for (auto &[raw, mode] : f->imports) {
      auto key = raw;
      File *dest = nullptr;
      if (mode != "ext" && (mode != "spec" || key.starts_with("."))) {
        if (mode == "dot") {
          while (key.starts_with("."))
            key.erase(0, 1);
          replace(key.begin(), key.end(), '.', '/');
        }
        auto path = fromUtf(key);
        for (auto base : {fromUtf(f->dir) / path, path}) {
          auto k = utf(base.lexically_normal());
          for (auto ext : {"", ".py", "/__init__.py", ".js", ".ts", ".tsx",
                           ".jsx", "/index.js", "/index.ts", ".rs"})
            if (paths.contains(k + ext)) {
              dest = paths.at(k + ext);
              break;
            }
          if (dest)
            break;
        }
        if (!dest)
          dest = unique[utf(path.filename())];
      }
      if (dest) {
        if (dest != f) {
          f->internal.insert(dest->id);
          dest->users.insert(f->id);
        }
      } else
        f->external.insert(raw);
    }
  Strings ambiguous;
  vector<string> entries;
  for (auto *s : syms) {
    if (s->entry)
      entries.push_back("S" + to_string(s->id) + " " + s->name + " (F" +
                        to_string(s->file) + ")");
    auto *f = files[s->file - 1];
    for (auto &call : s->calls) {
      auto it = names.find(call);
      if (it == names.end())
        continue;
      vector<Symbol *> targets;
      int best = 0;
      for (auto *t : it->second) {
        if (t == s)
          continue;
        int rank = t->file == s->file              ? 3
                   : f->internal.contains(t->file) ? 2
                                                   : 1;
        if (rank > best) {
          targets.clear();
          best = rank;
        }
        if (rank == best)
          targets.push_back(t);
      }
      if (targets.size() > 8) {
        ambiguous.insert(call);
        continue;
      }
      for (auto *t : targets) {
        s->to[t->id] = t->from[s->id] = targets.size() > 1;
        if (t->file != s->file)
          f->called.insert(t->file);
      }
    }
  }
  ostringstream out;
  auto now = time(nullptr);
  tm stamp{};
#ifdef _WIN32
  localtime_s(&stamp, &now);
#else
  localtime_r(&now, &stamp);
#endif
  out << "# PROJECT_MAP: " << name
      << "\n\n- generated: " << put_time(&stamp, "%Y-%m-%dT%H:%M:%S");
  auto hash = gitHead(root);
  if (!hash.empty())
    out << "\n- git commit: " << hash;
  vector<pair<int, string>> sorted;
  for (auto &[k, v] : totals)
    sorted.emplace_back(-v, k);
  sort(sorted.begin(), sorted.end());
  vector<string> langs;
  for (auto &[n, l] : sorted) {
    auto pct = -100. * n / total;
    langs.push_back(l + " " + (pct < 1 ? "<1" : to_string(lround(pct))) + "%");
  }
  out << "\n- languages: " << (langs.empty() ? "none" : join(langs, ", "))
      << "\n- entry points: "
      << (entries.empty() ? "none detected" : join(entries, ", ", 10))
      << "\n- counts: " << dirs.size() << " folders, " << files.size()
      << " files, " << assets.size() << " assets, " << syms.size()
      << " symbols\n";
  if (!ambiguous.empty())
    out << "- calls: " << ambiguous.size()
        << " ambiguous names not linked (>8 candidates)\n";
  if (!skipped.empty())
    out << "- skipped folders (not mapped): " << join(skipped, ", ", 20)
        << "\n";
  if (!bad.empty())
    out << "- skipped files (not mapped): " << join(bad, ", ", 20) << "\n";
  out << "- legend: D folder, F file, A asset, S symbol, M manifest "
         "dependency, I import, R relevance; ? = uncertain; dup = repeated "
         "name\n";
  auto section = [&](string title, auto emit) {
    out << "\n## " << title << "\n" << string(3, 96) << "\n";
    auto start = out.tellp();
    emit();
    if (start == out.tellp())
      out << "(none)\n";
    out << string(3, 96) << "\n";
  };
  section("Folders", [&] {
    int id = 0;
    for (auto &[k, d] : dirs)
      out << "D" << ++id << " " << quotePath(k.empty() ? "./" : k + "/") << " "
          << ranges("F", d.first)
          << (!d.first.empty() && !d.second.empty() ? "," : "")
          << ranges("A", d.second) << "\n";
  });
  section("Files", [&] {
    for (auto *f : files)
      out << "F" << f->id << " " << quotePath(f->rel) << " lines=" << f->n
          << (f->lang.empty() ? "" : " lang=" + f->lang) << "\n";
  });
  section("Assets", [&] {
    for (auto *a : assets)
      out << "A" << a->id << " " << quotePath(a->rel)
          << (a->dims.empty() ? "" : " " + a->dims)
          << " used_by=" << (a->users.empty() ? "none" : ranges("F", a->users))
          << "\n";
  });
  section("Manifest dependencies", [&] {
    for (auto *f : files)
      for (auto &d : f->deps)
        out << "M F" << f->id << " " << d << "\n";
  });
  section("Symbols", [&] {
    for (auto *s : syms) {
      out << "S" << s->id << " " << s->name << " " << s->kind << " F" << s->file
          << ":" << s->start << "-" << s->end << (s->fuzzy ? "?" : "") << " "
          << char(96) << s->sig << char(96) << (s->entry ? " entry" : "")
          << (names.at(s->name).size() > 1 ? " dup" : "");
      auto links = [&](string label, const auto &edges) {
        vector<string> v;
        for (auto &[i, q] : edges)
          v.push_back("S" + to_string(i) + (q ? "?" : ""));
        if (!v.empty())
          out << label << join(v);
      };
      links(" calls=", s->to);
      links(" called_by=", s->from);
      out << "\n";
    }
  });
  section("Imports", [&] {
    for (auto *f : files)
      if (!f->internal.empty() || !f->external.empty())
        out << "I F" << f->id
            << (f->internal.empty() ? ""
                                    : " internal=" + ranges("F", f->internal))
            << (f->external.empty() ? ""
                                    : " external=" + join(f->external, ",", 20))
            << "\n";
  });
  section("Relevance", [&] {
    for (auto *f : files)
      if (!f->lang.empty()) {
        bool entry = any_of(f->symbols.begin(), f->symbols.end(),
                            [](auto &s) { return s.entry; });
        out << "R F" << f->id << " "
            << (entry                                 ? "entry"
                : f->users.size() >= 2                ? "core"
                : f->rel.find("test") != string::npos ? "test"
                                                      : "support")
            << "; imports " << f->internal.size() + f->external.size()
            << "; imported_by " << f->users.size() << "; calls "
            << f->called.size() << " files\n";
      }
    for (auto *a : assets)
      out << "R A" << a->id << " "
          << (a->users.empty() ? "unreferenced" : "referenced") << "; used_by "
          << a->users.size() << "\n";
  });
  // Stage beside the destination so a failed write leaves the previous map
  // intact.
  auto tmp =
      output.parent_path() /
      (".pc-tmp-" +
       to_string(chrono::steady_clock::now().time_since_epoch().count()));
  if (!fs::create_directory(tmp))
    throw runtime_error("Cannot create staging directory");
  auto stage = tmp / "map";
  try {
    ofstream file;
    file.exceptions(ios::failbit | ios::badbit);
    file.open(stage, ios::binary);
    file << out.str();
    file.close();
    fs::rename(stage, output);
  } catch (...) {
    fs::remove(stage, ec);
    fs::remove(tmp, ec);
    throw;
  }
  fs::remove(tmp, ec);
}
} // namespace
} // namespace projectcrawler
